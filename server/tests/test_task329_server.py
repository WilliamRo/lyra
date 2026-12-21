"""Task #329 (Batch C): server stability.

Covers schema v46 and its offline downgrade; bounded event pruning and clearing finished progress payloads (rows,
phase and updated_at stay); the read-only WAL connection pool and its per-thread rules; the write-through SSE tick
under a stream of events the viewer cannot see; the presence offline grace and deferred clears; the boot-time and
paused-connector guards against a false 'detached'; check-ins that notify only after writing an event; the cached
owner SSE session check that a sign-out still ends at once; and the listen backlog.
"""

import http.client
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1]
for _p in (str(TESTS.parent), str(TESTS), str(ROOT / 'scripts')):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import config, guest_stream, registry, web  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.events import EventLog  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
import downgrade_v46  # noqa: E402
from schema_fixtures import as_v47
import downgrade_v47  # noqa: E402
import test_server as ts  # noqa: E402  (module import: its TestCases do not run twice)

V46_INDEXES = ['ix_delivery_progress_done_updated', 'ix_events_ts', 'ix_message_progress_done_updated']


def indexes(conn):
  return [r[0] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type='index' AND name IN (?, ?, ?) ORDER BY name", V46_INDEXES)]


class SchemaV46Tests(unittest.TestCase):

  def setUp(self):
    self.dir = Path(ts.tmpdir())
    self.addCleanup(shutil.rmtree, self.dir, True)
    self.path = self.dir / 'lyra.sqlite'

  def run_script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = downgrade_v46.main([str(self.path), *args])
    return code, out.getvalue() + err.getvalue()

  def test_fresh_migrated_and_rolled_back_databases(self):
    self.assertEqual(SCHEMA_VERSION, 62)
    db = Database(self.path)
    self.assertEqual(indexes(db.conn), V46_INDEXES)
    db.close()
    as_v47(self.path)
    self.assertEqual(downgrade_v47.main([str(self.path), '--yes']), 0)
    # The dry run reads only; --yes drops the indexes and reverts to v45 with integrity intact.
    code, text = self.run_script('--dry-run')
    self.assertEqual((code, '3 of 3 v46 indexes present' in text), (0, True), text)
    self.assertEqual(self.run_script('--yes'), (0, ''))
    with sqlite3.connect(self.path) as c:
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '45')
      self.assertEqual(indexes(c), [])
      self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
    code, text = self.run_script('--yes')
    self.assertEqual((code, 'Expected schema 46' in text), (2, True), text)
    # A v45 database migrates forward again.
    db = Database(self.path)
    self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '62')
    self.assertEqual(indexes(db.conn), V46_INDEXES)
    db.close()
    as_v47(self.path)
    self.assertEqual(downgrade_v47.main([str(self.path), '--yes']), 0)
    proc = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'downgrade_v46.py'), str(self.path), '--dry-run'],
                          capture_output=True, text=True, timeout=30)
    self.assertEqual(proc.returncode, 0, proc.stderr)


class ReadPoolTests(unittest.TestCase):

  def setUp(self):
    self.dir = Path(ts.tmpdir())
    self.addCleanup(shutil.rmtree, self.dir, True)
    self.db = Database(self.dir / 'lyra.sqlite')
    self.addCleanup(self.db.close)
    self.db.conn.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)')

  def count(self):
    return self.db.one('SELECT COUNT(*) FROM t')[0]

  def test_reads_run_beside_an_open_write_and_see_only_committed_rows(self):
    started, finish = threading.Event(), threading.Event()

    def writer():
      with self.db.tx() as c:
        c.execute("INSERT INTO t(v) VALUES ('pending')")
        self.assertEqual(self.db.one('SELECT COUNT(*) FROM t')[0], 1)   # its own uncommitted write
        started.set()
        finish.wait(10)

    th = threading.Thread(target=writer)
    th.start()
    self.assertTrue(started.wait(10))
    t0 = time.monotonic()
    self.assertEqual(self.count(), 0)                    # no db.lock needed, and the open write is not visible
    with self.db.read() as c:
      self.assertEqual(c.execute('SELECT COUNT(*) FROM t').fetchone()[0], 0)
    self.assertLess(time.monotonic() - t0, 1.0)
    finish.set()
    th.join(10)
    self.assertEqual(self.count(), 1)

  def test_a_read_is_one_snapshot_on_a_read_only_connection(self):
    with self.db.read() as c:
      self.assertIs(self.db.conn, c)
      with self.db.read() as inner:                      # nested: the same connection and snapshot
        self.assertIs(inner, c)
      self.assertEqual(self.db.one('SELECT COUNT(*) FROM t')[0], 0)
      th = threading.Thread(target=lambda: self.db.conn.execute("INSERT INTO t(v) VALUES ('later')"))
      th.start()
      th.join(10)
      self.assertEqual(self.db.all('SELECT * FROM t'), [])       # committed after the snapshot began
      with self.assertRaises(sqlite3.OperationalError):
        c.execute("INSERT INTO t(v) VALUES ('nope')")
      with self.assertRaises(RuntimeError):
        with self.db.tx():
          pass
    self.assertEqual(self.count(), 1)
    self.assertIsNot(self.db.conn, c)

  def test_a_thread_holding_the_lock_or_in_a_write_reads_its_own_connection(self):
    with self.db.tx() as w:
      w.execute("INSERT INTO t(v) VALUES ('mine')")
      with self.db.read() as c:
        self.assertIs(c, w)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM t').fetchone()[0], 1)
    with self.db.lock:
      self.db.conn.execute("INSERT INTO t(v) VALUES ('autocommit')")
      self.assertEqual(self.count(), 2)
      with self.db.read() as c:
        self.assertIs(c, self.db.conn)

  def test_reads_do_not_wait_for_another_thread_holding_the_lock(self):
    held, done = threading.Event(), threading.Event()

    def holder():
      with self.db.lock:
        held.set()
        done.wait(10)

    th = threading.Thread(target=holder)
    th.start()
    self.assertTrue(held.wait(10))
    t0 = time.monotonic()
    with self.db.read() as c:
      c.execute('SELECT COUNT(*) FROM t').fetchone()
    self.assertEqual(self.count(), 0)
    self.assertLess(time.monotonic() - t0, 1.0)
    done.set()
    th.join(10)

  def test_idle_readers_never_pin_the_wal_and_close_shuts_every_one(self):
    for i in range(50):
      self.db.conn.execute('INSERT INTO t(v) VALUES (?)', (str(i),))
    errors = []

    def reader():
      try:
        for _ in range(20):
          with self.db.read() as c:
            c.execute('SELECT COUNT(*) FROM t').fetchone()
          self.db.all('SELECT * FROM t LIMIT 5')
      except Exception as exc:  # noqa: BLE001
        errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(6)]
    for th in threads:
      th.start()
    for th in threads:
      th.join(30)
    self.assertEqual(errors, [])
    opened, idle = self.db.read_pool_size()
    self.assertGreaterEqual(opened, 1)
    self.assertEqual(opened, idle)
    with self.db.lock:
      busy = self.db.conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]
    self.assertEqual(busy, 0)
    readers = list(self.db._read_all)
    self.db.close()
    self.assertEqual(self.db.read_pool_size(), (0, 0))
    for c in readers:
      with self.assertRaises(sqlite3.ProgrammingError):
        c.execute('SELECT 1')
    self.db = Database(self.dir / 'lyra.sqlite')      # for the cleanup

  def test_a_reader_that_cannot_roll_back_is_dropped_and_the_error_kept(self):
    with self.db.read() as c:
      c.execute('SELECT 1').fetchone()
    opened, _ = self.db.read_pool_size()
    with self.assertRaises(ValueError):
      with self.db.read() as c:
        c.execute('COMMIT')                      # the snapshot ends early, so the closing ROLLBACK fails
        raise ValueError('the body fails')
    self.assertEqual(self.db.read_pool_size(), (opened - 1, opened - 1))
    with self.assertRaises(sqlite3.ProgrammingError):
      c.execute('SELECT 1')                      # closed, never pooled again
    self.assertEqual(self.count(), 0)

  def test_close_waits_for_leased_readers(self):
    leased, release, closed = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def reader():
      with self.db.read() as c:
        leased.set()
        release.wait(10)
        seen.append(c.execute('SELECT COUNT(*) FROM t').fetchone()[0])

    th = threading.Thread(target=reader)
    th.start()
    self.assertTrue(leased.wait(10))
    closer = threading.Thread(target=lambda: (self.db.close(), closed.set()))
    closer.start()
    self.assertFalse(closed.wait(0.2))           # the lease is still out
    release.set()
    th.join(10)
    self.assertTrue(closed.wait(10))
    self.assertEqual(seen, [0])
    self.assertEqual(self.db.read_pool_size(), (0, 0))
    self.db = Database(self.dir / 'lyra.sqlite')      # for the cleanup

  def test_a_reader_still_out_after_the_drain_finishes_its_work(self):
    leased, go, done = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def reader():
      with self.db.read() as c:
        leased.set()
        go.wait(10)
        seen.append(c.execute('SELECT COUNT(*) FROM t').fetchone()[0])   # no ProgrammingError after close()
      done.set()

    th = threading.Thread(target=reader)
    th.start()
    self.assertTrue(leased.wait(10))
    self.db.close(drain_timeout=0.01)              # gives up waiting; the leased reader stays open
    self.assertEqual(self.db.read_pool_size()[1], 0)
    go.set()
    self.assertTrue(done.wait(10))
    th.join(10)
    self.assertEqual((seen, self.db.read_pool_size()), ([0], (0, 0)))   # closed on its way back
    self.db = Database(self.dir / 'lyra.sqlite')      # for the cleanup

  def test_a_fully_pruned_log_wakes_no_reader(self):
    clock = time.time
    log = EventLog(self.db, clock)
    with self.db.tx() as c:
      for _ in range(5):
        c.execute("INSERT INTO events(ts, type, payload) VALUES (?, 'old', '{}')", (clock() - 9 * 86400,))
    log.notify()
    self.assertEqual(log.refresh(), self.db.one('SELECT MAX(id) FROM events')[0])
    with self.db.tx() as c:
      self.assertEqual(log.prune(c, clock(), limit=100), 5)
    log.after_prune()
    t0 = time.monotonic()
    self.assertFalse(log.wait(0, 0.3))           # no stale top: the reader sleeps instead of spinning
    self.assertGreaterEqual(time.monotonic() - t0, 0.25)
    self.assertEqual(log.since(0, cached=True), [])
    with self.db.tx() as c:
      log.append(c, 'new')
    log.notify()
    self.assertTrue(log.wait(0, 2))
    self.assertEqual([e['type'] for e in log.since(0, cached=True)], ['new'])

  def test_temporary_storage_stays_in_memory_and_a_failed_write_keeps_its_own_error(self):
    self.assertEqual(self.db._write_conn.execute('PRAGMA temp_store').fetchone()[0], 2)
    with self.db.read() as c:
      self.assertEqual(c.execute('PRAGMA temp_store').fetchone()[0], 2)
    # SQLite can end a transaction itself (a disk I/O error, a full disk): the error raised is the original one.
    with self.assertRaises(ValueError) as caught:
      with self.db.tx() as c:
        c.execute("INSERT INTO t(v) VALUES ('rolled back by sqlite')")
        c.execute('ROLLBACK')
        raise ValueError('the original error')
    self.assertEqual(str(caught.exception), 'the original error')
    self.assertFalse(self.db._write_conn.in_transaction)
    self.assertEqual(self.count(), 0)
    with self.db.tx() as c:                       # the connection is fine afterwards
      c.execute("INSERT INTO t(v) VALUES ('after')")
    self.assertEqual(self.count(), 1)

  def flaky_rollback(self, failures):
    """Wrap the write connection so its next `failures` ROLLBACKs are refused (the rest pass through)."""
    real = self.db._write_conn

    class Flaky:
      def __init__(self):
        self.failures, self.closed = failures, False

      def execute(self, sql, *args):
        if sql.strip().upper() == 'ROLLBACK' and self.failures:
          self.failures -= 1
          raise sqlite3.OperationalError('injected rollback failure')
        return real.execute(sql, *args)

      def close(self):
        self.closed = True
        return real.close()

      def __getattr__(self, name):
        return getattr(real, name)

    flaky = Flaky()
    self.db._write_conn = flaky
    return flaky

  def assert_no_pending_row(self):
    self.assertEqual(self.count(), 0)                          # the read pool
    with self.db.lock:
      self.assertEqual(self.db.conn.execute('SELECT COUNT(*) FROM t').fetchone()[0], 0)   # the write connection
    with self.db.tx() as c:                                    # and the next write starts cleanly
      c.execute("INSERT INTO t(v) VALUES ('next')")
    self.assertEqual(self.count(), 1)

  def test_a_rollback_refused_once_is_retried_and_the_error_kept(self):
    flaky = self.flaky_rollback(1)
    with self.assertRaises(ValueError) as caught:
      with self.db.tx() as c:
        c.execute("INSERT INTO t(v) VALUES ('never committed')")
        raise ValueError('the original error')
    self.assertEqual(str(caught.exception), 'the original error')
    self.assertEqual((flaky.failures, flaky.closed, self.db._write_conn is flaky), (0, False, True))
    self.assertFalse(self.db._write_conn.in_transaction)
    self.assert_no_pending_row()

  def test_a_rollback_that_keeps_failing_replaces_the_write_connection(self):
    flaky = self.flaky_rollback(10 ** 6)
    with self.assertLogs('lyra_server.db', level='ERROR'), self.assertRaises(ValueError) as caught:
      with self.db.tx() as c:
        c.execute("INSERT INTO t(v) VALUES ('never committed')")
        raise ValueError('the original error')
    self.assertEqual(str(caught.exception), 'the original error')
    self.assertTrue(flaky.closed)                              # closing discarded the open transaction
    self.assertIsNot(self.db._write_conn, flaky)
    fresh = self.db._write_conn
    self.assertEqual([fresh.execute(f'PRAGMA {p}').fetchone()[0] for p in ('journal_mode', 'foreign_keys', 'synchronous', 'busy_timeout', 'temp_store')],
                     ['wal', 1, 1, 5000, 2])
    self.assert_no_pending_row()

  def test_migration_and_rollback_need_no_writable_temp_or_working_directory(self):
    path = self.dir / 'v45.sqlite'
    Database(path).close()
    as_v47(path)
    self.assertEqual(downgrade_v47.main([str(path), '--yes']), 0)
    self.assertEqual(downgrade_v46.main([str(path), '--yes']), 0)
    with sqlite3.connect(path) as c:
      c.executemany("INSERT INTO events(ts, type, payload) VALUES (?, 'qa', ?)",
                    [(1000.0 + i, '{"n": %d}' % i) for i in range(3000)])
    locked = self.dir / 'readonly-cwd'
    locked.mkdir()
    locked.chmod(0o500)
    self.addCleanup(locked.chmod, 0o700)
    env = {**os.environ, 'SQLITE_TMPDIR': str(self.dir / 'no-such-dir'), 'TMPDIR': str(self.dir / 'no-such-dir')}
    code = ('import sys\nsys.path[:0] = [sys.argv[2], sys.argv[3], sys.argv[4]]\nfrom lyra_server.db import Database\nimport downgrade_v46, downgrade_v47\n'
            'db = Database(sys.argv[1])\nprint(db.one("SELECT value FROM meta WHERE key=\'schema_version\'")[0])\n'
            'print(db.one("SELECT COUNT(*) FROM sqlite_master WHERE name=\'ix_events_ts\'")[0])\ndb.close()\n'
            "from schema_fixtures import as_v47\nas_v47(sys.argv[1])\n"
            "assert downgrade_v47.main([sys.argv[1], '--yes']) == 0\n"
            "sys.exit(downgrade_v46.main([sys.argv[1], '--yes']))\n")
    proc = subprocess.run([sys.executable, '-B', '-c', code, str(path), str(TESTS.parent), str(ROOT / 'scripts'), str(TESTS)],
                          cwd=locked, env=env, capture_output=True, text=True, timeout=60)
    self.assertEqual((proc.returncode, proc.stdout.split()), (0, ['62', '1']), proc.stderr)
    with sqlite3.connect(path) as c:
      self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '45')
      self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE type='qa'").fetchone()[0], 3000)

  def test_an_in_memory_database_reads_through_its_one_connection(self):
    db = Database(':memory:')
    try:
      with db.read() as c:
        self.assertIs(c, db.conn)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '62')
      self.assertEqual(db.read_pool_size(), (0, 0))
    finally:
      db.close()


class Task329ServerTests(ts.ServerCase):

  def wait_until(self, pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not pred():
      self.assertLess(time.monotonic(), deadline, 'timed out')
      time.sleep(0.01)

  def raw_sse(self, client):
    """A raw /events stream (owner or guest cookie); returns (connection, response)."""
    cookie = '; '.join(f'{c.name}={c.value}' for c in client.jar)
    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
    conn.request('GET', '/api/v1/events?resume=2', headers={'Cookie': cookie, 'Origin': self.base,
                                                            'Accept': 'text/event-stream'})
    resp = conn.getresponse()
    self.assertEqual(resp.status, 200)
    self.addCleanup(conn.close)
    return conn, resp

  def read_frames(self, resp, seconds, out):
    """Collect event names from the stream for `seconds` (a background reader)."""
    def run():
      deadline = time.monotonic() + seconds
      try:
        while time.monotonic() < deadline:
          line = resp.fp.readline()
          if not line:
            break
          if line.startswith(b'event: '):
            out.append((time.monotonic(), line[7:].strip().decode()))
      except OSError:
        pass
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th

  # --- N1 ---------------------------------------------------------------------------------------------------------

  def test_defaults_and_bounded_event_pruning(self):
    s = config.Settings()
    self.assertEqual((s.event_retention_days, s.progress_payload_retention_sec, s.checkin_offline_grace_sec),
                     (2, 86400, -1))
    with self.assertRaises(config.ConfigError):
      config.validate(config.load(env={'LYRA_DATA_DIR': self.dir, 'LYRA_EVENT_RETENTION_DAYS': '0'}))
    now = self.clock()
    old = now - 3 * 86400
    with self.app.db.tx() as c:
      c.executemany('INSERT INTO events(ts, type, payload) VALUES (?, ?, ?)', [(old - i, 'qa_old', '{}') for i in range(2500)])
      c.execute("INSERT INTO events(ts, type, payload) VALUES (?, 'qa_new', '{}')", (now,))
      plan = ' '.join(r[-1] for r in c.execute(
        'EXPLAIN QUERY PLAN SELECT id FROM events WHERE ts < ? ORDER BY ts LIMIT 10', (now,)))
    self.assertIn('ix_events_ts', plan)
    # The 2 s sweep leaves old rows alone; each maintenance pass deletes at most one batch, oldest first.
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM events WHERE type='qa_old'")[0], 2500)
    counts = [self.app.sweep_maintenance(batch_limit=1000) for _ in range(4)]
    self.assertEqual([c['events_pruned'] for c in counts], [1000, 1000, 500, 0])
    self.assertEqual([c['more'] for c in counts], [True, True, False, False])
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM events WHERE type IN ('qa_old', 'qa_new')")[0], 1)
    # cleanup_storage defaults to the retention setting and still honours an explicit day count.
    with self.app.db.tx() as c:
      c.execute("INSERT INTO events(ts, type, payload) VALUES (?, 'qa_mid', '{}')", (now - 1.5 * 86400,))
    self.app.cleanup_storage(action='prune_events')
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM events WHERE type='qa_mid'")[0], 1)
    self.app.cleanup_storage(action='prune_events', event_days=1)
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM events WHERE type='qa_mid'")[0], 0)

  def test_finished_progress_loses_its_payload_but_keeps_its_row(self):
    owner = self.owner()
    a = self.agent(owner, 'pruneprog')
    now = self.clock()
    old, fresh = now - 2 * 86400, now - 3600
    mids = [self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': f'progress {i}'})['message']['id'] for i in range(4)]
    with self.app.db.tx() as c:
      rows = [(mids[0], 'done', old), (mids[1], 'done', fresh), (mids[2], 'working', old), (mids[3], 'done', old)]
      for mid, phase, at in rows:
        c.execute("INSERT INTO message_progress(message_id, phase, summary, bullets, updated_at) VALUES (?, ?, 'sum', '[]', ?)",
                  (mid, phase, at))
        c.execute("INSERT INTO delivery_progress(message_id, recipient_id, phase, summary, bullets, updated_at) "
                  "VALUES (?, ?, ?, 'sum', '[]', ?)", (mid, a.pid, phase, at))
    before = {t: self.app.db.all(f'SELECT message_id, phase, updated_at FROM {t} ORDER BY message_id')
              for t in ('message_progress', 'delivery_progress')}
    out = self.app.sweep_maintenance(batch_limit=1)            # one row per table per pass
    self.assertEqual(out['progress_cleared'], 2)
    self.assertTrue(out['more'])
    self.app.sweep_maintenance()
    for table in ('message_progress', 'delivery_progress'):
      got = {r['message_id']: (r['summary'], r['bullets']) for r in self.app.db.all(f'SELECT * FROM {table}')}
      self.assertEqual(got, {mids[0]: (None, None), mids[1]: ('sum', '[]'), mids[2]: ('sum', '[]'), mids[3]: (None, None)})
      after = self.app.db.all(f'SELECT message_id, phase, updated_at FROM {table} ORDER BY message_id')
      self.assertEqual([tuple(r) for r in after], [tuple(r) for r in before[table]])    # rows, phase, updated_at kept

  def test_the_background_loop_runs_housekeeping_on_its_own_cadence(self):
    app = Lyra(self.settings, clock=self.clock)
    calls = {'sweep': [], 'maint': 0}
    real_sweep = app.sweep_once

    def sweep(*, maintenance=True):
      calls['sweep'].append(maintenance)
      return real_sweep(maintenance=maintenance)

    results = iter([{'more': True}, {'more': True}, {'more': False}])
    times, fourth = [], threading.Event()

    def maint(**_kw):
      times.append(time.monotonic())
      if len(times) == 4:
        fourth.set()
      return next(results, {'more': False})

    self.addCleanup(app.db.close)
    with mock.patch.object(app, 'sweep_once', side_effect=sweep), mock.patch.object(app, 'sweep_maintenance', side_effect=maint):
      t0 = time.monotonic()
      app.start(interval=0.01, maintenance_interval=0.2)
      self.assertTrue(fourth.wait(5))
      app.stop()                                  # joins the sweeper: nothing runs after it returns
      self.assertFalse(app._sweeper.is_alive())
      after = (len(calls['sweep']), len(times))
    time.sleep(0.05)
    self.assertEqual((len(calls['sweep']), len(times)), after)
    self.assertGreaterEqual(len(calls['sweep']), 3)
    self.assertEqual(set(calls['sweep']), {False})
    self.assertGreaterEqual(times[0] - t0, 0.15)          # no housekeeping at start
    self.assertLess(times[2] - times[0], 0.5)            # a full batch steps again at once
    self.assertGreaterEqual(times[3] - times[2], 0.15)   # then the cadence
    self.assertEqual(app.sweep_maintenance(), {'events_pruned': 0, 'progress_cleared': 0, 'more': False})

  # --- N6 / N7 ----------------------------------------------------------------------------------------------------

  def presence(self, pid):
    return self.app.db.one('SELECT online, derived_status FROM presence WHERE principal_id=?', (pid,))

  def test_offline_grace_then_deferred_clears(self):
    owner = self.owner()
    a = self.agent(owner, 'graceful')
    ttl, interval = self.settings.checkin_ttl_sec, self.settings.checkin_interval_sec
    self.assertEqual(self.app.offline_after_sec(), ttl + interval)
    t0 = self.app.db.one('SELECT last_checkin_at FROM presence WHERE principal_id=?', (a.pid,))[0]
    with self.app.db.tx() as c:
      self.app.note_busy(a.pid, t0, c)
      c.execute('INSERT INTO owner_work_detail(principal_id, activity_kind, activity_since, updated_at) VALUES (?, ?, ?, ?)',
                (a.pid, 'tool', t0, t0))
    key = f'presence_busy_at:{a.pid}'
    self.clock.t = t0 + ttl + 2                 # past the TTL, inside the grace: still online, nothing cleared
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.presence(a.pid)['online'], 1)
    self.clock.t = t0 + ttl + interval + 1      # past the grace: offline, the work state is kept
    self.app.sweep_once(maintenance=False)
    self.assertEqual(tuple(self.presence(a.pid)), (0, 'offline'))
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM meta WHERE key=?', (key,)))
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM owner_work_detail WHERE principal_id=?', (a.pid,)))
    self.clock.t = t0 + 2 * ttl + 1             # twice the TTL: cleared
    self.app.sweep_once(maintenance=False)
    self.assertIsNone(self.app.db.one('SELECT 1 FROM meta WHERE key=?', (key,)))
    self.assertIsNone(self.app.db.one('SELECT 1 FROM owner_work_detail WHERE principal_id=?', (a.pid,)))
    self.checkin(a)
    self.assertEqual(self.presence(a.pid)['online'], 1)

  def test_restart_and_paused_connectors_are_not_detached(self):
    owner = self.owner()
    a = self.agent(owner, 'restarted')
    stale = self.settings.consumer_stale_sec
    # A server that just started has seen no claims yet: that is not a stopped consumer.
    self.app._last_claim_at.pop(a.pid, None)
    boot = self.app._started_at
    self.assertTrue(self.app.is_consumer_active(a.pid, boot + stale - 1))
    self.assertFalse(self.app.is_consumer_active(a.pid, boot + stale + 1))
    # A connector holding claims on purpose keeps checking in: not detached while a message waits.
    self.clock.t = boot + stale + 5
    self.checkin(a, status={'claim_paused': True})
    row = self.app.db.one('SELECT * FROM presence WHERE principal_id=?', (a.pid,))
    self.assertNotEqual(self.app._derive_presence(row, self.clock(), None, stale_waiting=True)[1], 'detached')
    self.checkin(a, status={'claim_paused': 'yes'})        # only a real true counts
    row = self.app.db.one('SELECT * FROM presence WHERE principal_id=?', (a.pid,))
    self.assertNotIn('claim_paused', json.loads(row['status']))
    self.assertEqual(self.app._derive_presence(row, self.clock(), None, stale_waiting=True)[1], 'detached')

  # --- N8 ---------------------------------------------------------------------------------------------------------

  def test_a_quiet_check_in_wakes_no_stream(self):
    owner = self.owner()
    a = self.agent(owner, 'quietbeat')
    calls = []
    real = self.app.events.notify
    with mock.patch.object(self.app.events, 'notify', side_effect=lambda: (calls.append(1), real())[1]):
      self.checkin(a)
      self.checkin(a)
      quiet = len(calls)
      self.checkin(a, status={'busy': True})
    self.assertEqual((quiet, len(calls)), (0, 1))

  def test_the_owner_stream_caches_its_session_and_a_sign_out_still_ends_it_at_once(self):
    owner = self.owner()
    seen = []
    real = self.app.user_for_cookie

    def counted(*args, **kw):
      seen.append(time.monotonic())
      return real(*args, **kw)

    with mock.patch.object(self.app, 'user_for_cookie', side_effect=counted), mock.patch.object(web, 'SSE_AUTH_EVERY', 100.0):
      _conn, resp = self.raw_sse(owner)
      frames = []
      self.read_frames(resp, 8, frames)
      self.wait_until(lambda: any(name == 'replay_end' for _, name in frames))
      # With an empty replay, the handler flushes replay_end before its first loop session check.
      self.wait_until(lambda: len(seen) >= 2)
      base = len(seen)                               # the request's own sign-in check and the stream's first
      self.assertEqual(base, 2)
      for _ in range(12):                            # events keep waking the loop
        with self.app.db.tx() as c:
          self.app.events.append(c, 'favorite', principal_id=0)
        self.app.events.notify()
        time.sleep(0.04)
      checks = len(seen)
      self.app.events.notify_sessions()
      self.wait_until(lambda: len(seen) > checks)
      self.assertEqual(checks, base, 'the session was re-read on every wake')
      self.assertEqual(len(seen), base + 1)
      t0 = time.monotonic()
      self.assertEqual(owner.call('POST', '/api/v1/auth/logout', {})[0], 200)
      self.app.events.notify_sessions()
      self.wait_until(lambda: any(name == 'signed-out' for _, name in frames))
    got = [at for at, name in frames if name == 'signed-out']
    self.assertTrue(got, frames)
    self.assertLess(got[0] - t0, 1.5)

  # --- N2 ---------------------------------------------------------------------------------------------------------

  def test_the_owner_stream_ticks_while_hidden_events_keep_it_awake(self):
    owner = self.owner()
    with mock.patch.object(web, 'OWNER_TICK_SEC', 0.2):
      _conn, resp = self.raw_sse(owner)
      frames = []
      reader = self.read_frames(resp, 1.1, frames)
      deadline = time.monotonic() + 1.0
      while time.monotonic() < deadline:             # someone else's favourites: never sent to the owner
        with self.app.db.tx() as c:
          self.app.events.append(c, 'favorite', principal_id=0)
        self.app.events.notify()
        time.sleep(0.03)
      reader.join(5)
    names = [name for _, name in frames]
    self.assertNotIn('favorite', names)
    self.assertGreaterEqual(names.count('tick'), 3, names)

  # --- N9 ---------------------------------------------------------------------------------------------------------

  def test_listen_backlog(self):
    self.assertEqual(LyraHTTPServer.request_queue_size, 128)
    self.assertEqual(self.httpd.request_queue_size, 128)

  # --- rework (#2557, #2558) --------------------------------------------------------------------------------------

  def test_a_guest_signing_out_while_its_stream_starts_hears_signed_out(self):
    owner = self.owner()
    a = self.agent(owner, 'guestrace')
    project = self.api(owner, 'POST', 'projects', {'name': 'Race project', 'member_ids': [a.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {'title': 'Race task', 'assignee_ids': [a.pid]})['task']
    st, code = owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Racer', 'task_ids': [task['id']]})
    self.assertEqual(st, 200, code)
    guest = ts.Client(self.base)
    st, data = guest.call('POST', '/api/v1/auth/guest/signup', {'code': code['code'], 'username': 'racer',
                                                               'password': ts.PASSWORD, 'remember': True})
    self.assertEqual(st, 200, data)
    real_prime, calls = guest_stream.GuestStream.prime, []

    def prime(stream, s_seq):
      calls.append(s_seq)
      if len(calls) == 1:                        # the snapshot is open: the guest signs out on another thread now
        out = threading.Thread(target=lambda: guest.call('POST', '/api/v1/auth/logout', {}))
        out.start()
        out.join(10)
      return real_prime(stream, s_seq)

    with mock.patch.object(guest_stream.GuestStream, 'prime', prime):
      _conn, resp = self.raw_sse(guest)
      frames = []
      reader = self.read_frames(resp, 3, frames)
      reader.join(5)
    self.assertEqual(len(calls), 2)               # the moved session sequence made it take the snapshot again
    self.assertEqual([name for _, name in frames], ['signed-out'])

  def test_board_conversations_and_timelines_read_beside_an_open_write(self):
    owner = self.owner()
    a = self.agent(owner, 'concurrent')
    project = self.api(owner, 'POST', 'projects', {'name': 'Concurrent', 'member_ids': [a.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {'title': 'Side by side', 'assignee_ids': [a.pid]})['task']
    owner_row = self.app.owner_principal()
    held, release = threading.Event(), threading.Event()

    def writer():
      with self.app.db.tx():
        held.set()
        release.wait(15)

    w = threading.Thread(target=writer)
    w.start()
    self.assertTrue(held.wait(10))
    done = {}

    def reads():
      done['board'] = self.app.board()
      done['convs'] = self.app.conversations_for(owner_row)
      done['timeline'] = self.app.task_timeline(task['id'], viewer=owner_row, include_all=True)
      done['slice'] = self.app.board_slice('presence')

    r = threading.Thread(target=reads)
    r.start()
    r.join(5)
    finished = not r.is_alive()
    release.set()
    w.join(10)
    r.join(10)
    self.assertTrue(finished, 'a read waited for the writer')
    self.assertEqual(set(done), {'board', 'convs', 'timeline', 'slice'})

  def steer_row(self, a, owner):
    mid = self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'steer me'})['message']
    now = self.clock()
    with self.app.db.tx() as c:
      c.execute("INSERT INTO agent_steer(request_id, principal_id, sender_id, sender_tier, message_id, conversation_id, "
                "priority, status, requested_at, updated_at) VALUES (?, ?, ?, 'owner', ?, ?, 2, 'running', ?, ?)",
                (f'req-{a.handle}', a.pid, self.app.owner_principal()['id'], mid['id'], mid['conversation_id'], now, now))
      self.app.note_busy(a.pid, now, c)
      c.execute('INSERT INTO owner_work_detail(principal_id, activity_kind, activity_since, updated_at) VALUES (?, ?, ?, ?)',
                (a.pid, 'tool', now, now))

  def work_state(self, pid):
    return (self.app.db.one("SELECT status FROM agent_steer WHERE principal_id=?", (pid,))[0],
            self.app.db.one('SELECT COUNT(*) FROM meta WHERE key=?', (f'presence_busy_at:{pid}',))[0],
            self.app.db.one('SELECT COUNT(*) FROM owner_work_detail WHERE principal_id=?', (pid,))[0])

  def test_a_replacement_connector_does_not_inherit_the_old_turn(self):
    owner = self.owner()
    a = self.agent(owner, 'replaced')
    self.steer_row(a, owner)
    self.clock.advance(71)                        # offline, inside the deferred-clear window
    self.app.sweep_once(maintenance=False)
    self.assertEqual(self.work_state(a.pid), ('running', 1, 1))
    # A new instance reporting work of its own: the old turn's steer and work detail go (its busy mark is new).
    st, r = a.call('POST', '/api/v1/checkin', {'instance_id': 'inst-replacement', 'modes': ['queue'], 'status': {'busy': True}})
    self.assertEqual(st, 200, r)
    self.assertEqual(self.work_state(a.pid)[::2], ('applied', 0))
    b = self.agent(owner, 'resumed')              # the same instance coming back mid-turn keeps its turn
    self.steer_row(b, owner)
    self.clock.advance(71)
    self.app.sweep_once(maintenance=False)
    self.checkin(b, status={'busy': True})
    self.assertEqual(self.work_state(b.pid), ('running', 1, 1))

  def test_an_append_beside_a_quiet_check_in_does_not_make_it_notify(self):
    owner = self.owner()
    a = self.agent(owner, 'overlap')
    calls, real_clip, real_notify = [], registry._clip, self.app.events.notify

    def clip(*args, **kw):                        # runs inside checkin before its transaction opens
      if not calls:
        calls.append('append')
        with self.app.db.tx() as c:
          self.app.events.append(c, 'favorite', principal_id=0)
      return real_clip(*args, **kw)

    notes = []
    with mock.patch.object(registry, '_clip', side_effect=clip), \
        mock.patch.object(self.app.events, 'notify', side_effect=lambda: (notes.append(1), real_notify())[1]):
      self.checkin(a)
    self.assertEqual((calls, notes), (['append'], []))

  def test_admin_cleanup_defaults_to_the_retention_setting(self):
    owner = self.owner()
    now = self.clock()
    with self.app.db.tx() as c:
      c.execute("INSERT INTO events(ts, type, payload) VALUES (?, 'qa_keep', '{}')", (now - 1.5 * 86400,))
      c.execute("INSERT INTO events(ts, type, payload) VALUES (?, 'qa_drop', '{}')", (now - 2.5 * 86400,))
    self.api(owner, 'POST', 'admin/cleanup', {'action': 'prune_events'})
    kinds = {r[0] for r in self.app.db.all("SELECT type FROM events WHERE type LIKE 'qa_%'")}
    self.assertIn('qa_keep', kinds)
    self.assertNotIn('qa_drop', kinds)

  # --- final rework (#2564) ---------------------------------------------------------------------------------------

  def run_beside_a_writer(self, calls):
    """Run calls on a thread while another thread holds db.tx(); returns (finished in time, results)."""
    held, release, done, out = threading.Event(), threading.Event(), threading.Event(), {}

    def writer():
      with self.app.db.tx():
        held.set()
        release.wait(15)

    def reads():
      for name, fn in calls:
        out[name] = fn()
      done.set()

    w = threading.Thread(target=writer)
    w.start()
    self.assertTrue(held.wait(10))
    r = threading.Thread(target=reads)
    r.start()
    finished = done.wait(5)
    release.set()
    w.join(10)
    r.join(10)
    return finished, out

  def test_saved_chat_bootstrap_and_conversation_deltas_read_beside_an_open_write(self):
    owner = self.owner(remember=True)            # a remembered session: no sliding-expiry write on each request
    a = self.agent(owner, 'deltas')
    conv = self.api(owner, 'POST', 'messages', {'to': a.pid, 'body': 'saved chat'})['message']['conversation_id']
    self.api(a, 'POST', 'messages', {'to': 'owner', 'body': 'a reply in the saved chat'})
    since = self.app.events.latest_id() - 1
    finished, out = self.run_beside_a_writer([
      ('bootstrap', lambda: owner.call('GET', f'/api/v1/bootstrap?compact=1&conv_id={conv}')),
      ('delta', lambda: owner.call('GET', f'/api/v1/conversations?since_event={since}')),
      ('page', lambda: owner.call('GET', f'/api/v1/conversations/{conv}/messages')),
    ])
    self.assertTrue(finished, 'a read waited for the writer')
    self.assertEqual({k: v[0] for k, v in out.items()}, {'bootstrap': 200, 'delta': 200, 'page': 200})

  def test_reads_at_the_withdrawal_cursor_never_show_the_withdrawn_card_open(self):
    owner = self.owner(remember=True)            # a remembered session: no sliding-expiry write while the lock is held
    a = self.agent(owner, 'withdrawer')
    card = lambda title: '```lyra-questions\n' + json.dumps(
      {'title': title, 'questions': [{'id': 'c', 'label': 'Which?', 'type': 'choice', 'options': ['A', 'B']}]}) + '\n```'
    msg = self.api(a, 'POST', 'messages', {'to': 'owner', 'body': card('Pick one') + '\n\n' + card('Pick another')})['message']
    mid, conv = msg['id'], msg['conversation_id']
    owner_row = self.app.owner_principal()
    self.assertEqual({(q['message_id'], q['card_index']) for q in self.app.open_questions(owner_row)} & {(mid, 0), (mid, 1)},
                     {(mid, 0), (mid, 1)})
    paused, release = threading.Event(), threading.Event()
    real_close = self.app._questions_close

    def close(key, entry, reason, emit):
      if reason == 'withdrawn':                  # committed; the in-memory index still says open
        paused.set()
        release.wait(10)
      return real_close(key, entry, reason, emit)

    def states_in(found):
      hits = []
      def walk(x):
        if isinstance(x, dict):
          if x.get('id') == mid and 'question_states' in x:
            hits.append(x['question_states'])
          for v in x.values():
            walk(v)
        elif isinstance(x, list):
          for v in x:
            walk(v)
      walk(found)
      return hits

    with mock.patch.object(self.app, '_questions_close', side_effect=close):
      w = threading.Thread(target=lambda: self.app.withdraw_question(owner_row, mid, 0))
      w.start()
      self.assertTrue(paused.wait(10))
      with self.app.db.read():
        cursor = self.app.events.latest_id()
        cards = {(q['message_id'], q['card_index']) for q in self.app.open_questions(owner_row)}
        page = self.app.conversation_messages(owner_row, conv)
      st, boot = owner.call('GET', f'/api/v1/bootstrap?conv_id={conv}')
      withdrawn_at = self.app.db.one("SELECT MAX(id) FROM events WHERE type='question'")[0]
      release.set()
      w.join(10)
    self.assertGreaterEqual(cursor, withdrawn_at)
    self.assertNotIn((mid, 0), cards)                       # board: gone, its sibling still open
    self.assertIn((mid, 1), cards)
    self.assertEqual(st, 200, boot)
    for found in (page, boot):                              # transcript page and saved-chat bootstrap
      self.assertEqual(states_in(found), [{'0': 'withdrawn', '1': 'open'}])

  def test_a_guest_stream_whose_session_never_settles_sends_nothing(self):
    owner = self.owner()
    a = self.agent(owner, 'unsettled')
    project = self.api(owner, 'POST', 'projects', {'name': 'Unsettled', 'member_ids': [a.pid]})['project']
    task = self.api(owner, 'POST', f"projects/{project['id']}/tasks", {'title': 'Moving', 'assignee_ids': [a.pid]})['task']
    st, code = owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Mover', 'task_ids': [task['id']]})
    self.assertEqual(st, 200, code)
    guest = ts.Client(self.base)
    self.assertEqual(guest.call('POST', '/api/v1/auth/guest/signup', {'code': code['code'], 'username': 'mover',
                                                                       'password': ts.PASSWORD, 'remember': True})[0], 200)
    real_prime, calls = guest_stream.GuestStream.prime, []

    def prime(stream, s_seq):
      calls.append(s_seq)
      if len(calls) == 5:                        # the fifth change is the sign-out itself
        out = threading.Thread(target=lambda: guest.call('POST', '/api/v1/auth/logout', {}))
        out.start()
        out.join(10)
      else:
        self.app.events.notify_sessions()
      return real_prime(stream, s_seq)

    cookie = '; '.join(f'{c.name}={c.value}' for c in guest.jar)
    with mock.patch.object(guest_stream.GuestStream, 'prime', prime):
      conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
      self.addCleanup(conn.close)
      conn.request('GET', '/api/v1/events?resume=2', headers={'Cookie': cookie, 'Origin': self.base})
      resp = conn.getresponse()
      body = resp.read()
    self.assertEqual(len(calls), 5)
    self.assertEqual((resp.status, resp.getheader('Retry-After')), (503, '1'))
    for frame in (b'replay_end', b'reset', b'workspace', b'event:'):
      self.assertNotIn(frame, body)


if __name__ == '__main__':
  unittest.main()
