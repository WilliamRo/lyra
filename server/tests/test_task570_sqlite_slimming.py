"""Task #570 (A1 + A2): SQLite storage slimming & maintenance regression tests.

Covers:
  - A1: compact widget_bot_events writes when idempotency_key is None, preserved live idempotency replays
    & conflict detection, bounded stale replay stripping on revoked/expired/aged/legacy-NULL patch rows,
    bot_event_seq MAX(id) monotonicity, defensive 409 idempotency_key_expired, and strict preservation
    of non-patch event kinds ('wake', 'action_provenance', 'issued', 'revoked', 'bot_offline').
  - A2: PRAGMA journal_size_limit=16777216 on writer open, PRAGMA auto_vacuum=INCREMENTAL on brand-new
    DBs (without altering existing auto_vacuum=NONE DBs), bounded multi-page PRAGMA incremental_vacuum
    reclamation, non-blocking PRAGMA wal_checkpoint(PASSIVE) under concurrent readers, PRAGMA optimize,
    and 15-minute throttling in sweep_maintenance.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
if str(TESTS.parent) not in sys.path:
  sys.path.insert(0, str(TESTS.parent))
if str(TESTS) not in sys.path:
  sys.path.insert(0, str(TESTS))

from lyra_server.db import (  # noqa: E402
  Database,
  INCREMENTAL_VACUUM_STEP_PAGES,
  INCREMENTAL_VACUUM_THRESHOLD_PAGES,
  READ_POOL_MAX,
  SCHEMA_VERSION,
  SQLITE_MAINTENANCE_INTERVAL_SEC,
  WAL_JOURNAL_SIZE_LIMIT,
)
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.widgets import BOT_OWNER_MAX_TTL  # noqa: E402
import test_server as ts  # noqa: E402


class Task570WidgetBotEventSlimmingTests(ts.ServerCase):
  _serial = 0

  def _setup_live_widget_and_bot(self, *, ttl=3600):
    type(self)._serial += 1
    tag = str(type(self)._serial)
    owner = self.owner()
    ctrl = self.agent(owner, f'ctrl570_{tag}')
    proj = self.api(owner, 'POST', 'projects', {'name': f'Proj570_{tag}', 'member_ids': [ctrl.pid]})['project']
    conv = proj['conversation_id']
    mid = self.api(ctrl, 'POST', f'conversations/{conv}/widgets', {
      'body': 'Widget',
      'mode': 'live',
      'title': 'Game',
      'summary': 'Ready',
      'html': '<!doctype html><div id="app">hi</div>',
      'public': {'turn': 0},
    }, 201)['message']['id']
    issued = self.api(owner, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'GameBot',
      'scopes': ['read_state', 'write_public', 'consume_actions', 'wake_agents'],
      'delivery_mode': 'bot_strict',
      'ttl_seconds': ttl,
    }, 201)
    bot_row = self.app.db.one('SELECT * FROM widget_bot_tokens WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,))
    return owner, ctrl, conv, mid, issued['token'], bot_row

  def test_null_idempotency_key_stores_compact_detail_and_preserves_sse_fast_path(self):
    _owner, _ctrl, _conv, mid, _tok, bot = self._setup_live_widget_and_bot()
    big_public = {'board': 'x' * 6000, 'turn': 1}
    ev1 = self.app.widget_bot_patch(bot, mid, {'expected_rev': 1, 'public': big_public})
    ev2 = self.app.widget_bot_patch(bot, mid, {'expected_rev': 2, 'public': {'board': 'y' * 6000, 'turn': 2}})

    self.assertGreater(ev2['bot_event_seq'], ev1['bot_event_seq'])
    self.assertEqual(ev1['public'], big_public)

    rows = self.app.db.all(
      "SELECT id, idempotency_key, detail_json FROM widget_bot_events "
      "WHERE widget_message_id=? AND event_kind='patch' ORDER BY id ASC",
      (mid,),
    )
    self.assertEqual(len(rows), 2)
    for expected_rev, row in zip((2, 3), rows):
      self.assertIsNone(row['idempotency_key'])
      self.assertEqual(json.loads(row['detail_json']), {'rev': expected_rev})
      self.assertLess(len(row['detail_json']), 32)
      self.assertNotIn('response', row['detail_json'])
      self.assertNotIn('request_hash', row['detail_json'])

    # Live SSE event still carries 'public' fast-path for browser rendering without extra GET.
    sse_row = self.app.db.one("SELECT payload FROM events WHERE type='widget' ORDER BY id DESC LIMIT 1")
    sse_payload = json.loads(sse_row['payload'])
    self.assertEqual(sse_payload['public']['turn'], 2)

  def test_live_idempotency_replay_preserved_and_stale_replays_stripped(self):
    owner, _ctrl, _conv, mid, _tok, bot = self._setup_live_widget_and_bot(ttl=3600)
    payload = {'expected_rev': 1, 'public': {'data': 'z' * 4000}, 'idempotency_key': 'idem-live-1'}
    first = self.app.widget_bot_patch(bot, mid, payload)
    # Exact replay returns identical cached response without bumping rev.
    replay = self.app.widget_bot_patch(bot, mid, payload)
    self.assertEqual(replay, first)
    # Mismatched payload on same idempotency_key raises 409 conflict.
    with self.assertRaises(ApiError) as ctx:
      self.app.widget_bot_patch(bot, mid, {
        'expected_rev': 1, 'public': {'data': 'different'}, 'idempotency_key': 'idem-live-1',
      })
    self.assertEqual(ctx.exception.code, 'idempotency_key_conflict')

    # Inject legacy pre-upgrade bloated NULL-idem row on the same live token + non-patch rows that MUST stay intact.
    now = self.clock()
    legacy_detail = json.dumps({'rev': 2, 'request_hash': 'oldhash', 'response': {'rev': 2, 'public': 'p' * 3000}})
    wake_detail = json.dumps({'rev': 2, 'guest_origins': [99], 'woken': [2], 'response': 'not-a-patch'})
    prov_detail = json.dumps({'action_id': 77, 'guest_origins': [99], 'wake_revs': [2]})
    with self.app.db.tx() as c:
      legacy_id = c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
        "VALUES(?,?,?,'patch',NULL,?,?)",
        (mid, bot['id'], 'GameBot', legacy_detail, now),
      ).lastrowid
      wake_id = c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
        "VALUES(?,?,?,'wake',NULL,?,?)",
        (mid, bot['id'], 'GameBot', wake_detail, now - 10 * 86400),
      ).lastrowid
      prov_id = c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
        "VALUES(?,0,'','action_provenance','action_provenance:77',?,?)",
        (mid, prov_detail, now - 10 * 86400),
      ).lastrowid

    seq_before = self.app.db.one('SELECT MAX(id) FROM widget_bot_events WHERE widget_message_id=?', (mid,))[0]

    # Sweep while token is still live: legacy NULL-idem row is stripped, live idem-live-1 stays intact!
    self.app.sweep_maintenance()
    legacy_after = json.loads(self.app.db.one('SELECT detail_json FROM widget_bot_events WHERE id=?', (legacy_id,))[0])
    self.assertEqual(legacy_after, {'rev': 2})
    # Live replay STILL works after maintenance sweep.
    self.assertEqual(self.app.widget_bot_patch(bot, mid, payload), first)

    # Revoke the token; next sweep strips idem-live-1's cached response while keeping row id & metadata.
    self.api(owner, 'DELETE', f'messages/{mid}/widget/bot')
    seq_after_revoke = self.app.db.one('SELECT MAX(id) FROM widget_bot_events WHERE widget_message_id=?', (mid,))[0]
    self.app.sweep_maintenance()

    idem_row = self.app.db.one(
      'SELECT id, idempotency_key, detail_json FROM widget_bot_events WHERE widget_message_id=? AND idempotency_key=?',
      (mid, 'idem-live-1'),
    )
    self.assertIsNotNone(idem_row)
    idem_detail = json.loads(idem_row['detail_json'])
    self.assertEqual(idem_detail.get('rev'), first['rev'])
    self.assertIn('request_hash', idem_detail)
    self.assertTrue(idem_detail.get('replay_pruned'))
    self.assertNotIn('response', idem_detail)
    self.assertLess(len(idem_row['detail_json']), 200)

    # MAX(id) / bot_event_seq never regresses, and non-patch rows remain bit-for-bit identical.
    seq_after_prune = self.app.db.one('SELECT MAX(id) FROM widget_bot_events WHERE widget_message_id=?', (mid,))[0]
    self.assertEqual(seq_after_prune, seq_after_revoke)
    self.assertGreaterEqual(seq_after_prune, seq_before)
    self.assertEqual(self.app.db.one('SELECT detail_json FROM widget_bot_events WHERE id=?', (wake_id,))[0], wake_detail)
    self.assertEqual(self.app.db.one('SELECT detail_json FROM widget_bot_events WHERE id=?', (prov_id,))[0], prov_detail)

  def test_expired_aged_and_bounded_batch_stripping_plus_expired_replay_guard(self):
    _owner, _ctrl, _conv, mid, _tok, bot = self._setup_live_widget_and_bot(ttl=BOT_OWNER_MAX_TTL)
    # Create one real idem patch, then age its created_at past BOT_OWNER_MAX_TTL while artificially extending expires_at.
    patch_body = {'expected_rev': 1, 'public': {'v': 'a' * 2000}, 'idempotency_key': 'aged-key'}
    self.app.widget_bot_patch(bot, mid, patch_body)

    now = self.clock()
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_bot_tokens SET expires_at=? WHERE id=?', (now + 30 * 86400, bot['id']))
      c.execute(
        "UPDATE widget_bot_events SET created_at=? WHERE widget_message_id=? AND idempotency_key='aged-key'",
        (now - BOT_OWNER_MAX_TTL - 10, mid),
      )
      # Add 4 more eligible rows (orphan token id 999999) + 1 malformed JSON row (must never loop!).
      for i in range(4):
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
          "VALUES(?,999999,'Ghost','patch',?,?,?)",
          (mid, f'orphan-{i}', json.dumps({'rev': 10 + i, 'request_hash': f'h{i}', 'response': {'k': 'v' * 500}}), now),
        )
      c.execute(
        'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
        "VALUES(?,999999,'Ghost','patch','corrupt-json',?,?)",
        (mid, '{"response": broken', now),
      )

    # 5 eligible valid rows total -> batch_limit=2 drains in 2, 2, 1 with more=[True, True, False].
    r1 = self.app.sweep_maintenance(batch_limit=2)
    r2 = self.app.sweep_maintenance(batch_limit=2)
    r3 = self.app.sweep_maintenance(batch_limit=2)
    r4 = self.app.sweep_maintenance(batch_limit=2)
    self.assertEqual([r1['more'], r2['more'], r3['more'], r4['more']], [True, True, False, False])

    # Verify aged-key replay fails cleanly with 409 idempotency_key_expired (never KeyError 500).
    fresh_bot = self.app.db.one('SELECT * FROM widget_bot_tokens WHERE id=?', (bot['id'],))
    with self.assertRaises(ApiError) as ctx:
      self.app.widget_bot_patch(fresh_bot, mid, patch_body)
    self.assertEqual(ctx.exception.code, 'idempotency_key_expired')

    # Verify idle pass executes zero write transactions when nothing is eligible.
    with mock.patch.object(self.app.db, 'tx', wraps=self.app.db.tx) as tx_spy:
      self.assertEqual(self.app.prune_stale_bot_event_replays(), 0)
      self.assertEqual(tx_spy.call_count, 0)

  def test_pruner_skips_when_read_pool_exhausted_and_bounds_scan_window(self):
    _owner, _ctrl, _conv, mid, _tok, bot = self._setup_live_widget_and_bot(ttl=3600)
    now = self.clock()
    # Seed 15 compact rows followed by 10 stale bloated rows (orphan token) so we can verify bounded PK-window cursoring.
    self.app._bot_replay_scan_after_id = 0
    start_max = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM widget_bot_events')[0]
    with self.app.db.tx() as c:
      for i in range(15):
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
          "VALUES(?,?,?,'patch',NULL,?,?)",
          (mid, bot['id'], 'GameBot', json.dumps({'rev': 100 + i}), now),
        )
      for i in range(10):
        c.execute(
          'INSERT INTO widget_bot_events(widget_message_id,bot_token_id,bot_label,event_kind,idempotency_key,detail_json,created_at) '
          "VALUES(?,999998,'Ghost','patch',?,?,?)",
          (mid, f'win-{i}', json.dumps({'rev': 200 + i, 'request_hash': f'wh{i}', 'response': {'big': 'z' * 400}}), now),
        )

    # 1. Occupy ALL READ_POOL_MAX readers AND hold db.lock simultaneously: pruner must skip immediately
    #    without falling back to the write connection or blocking on db.lock.
    readers_ready = [threading.Event() for _ in range(READ_POOL_MAX)]
    lock_ready = threading.Event()
    release = threading.Event()
    worker_errors = []

    def hold_reader(idx):
      try:
        with self.app.db.read() as rc:
          rc.execute('SELECT 1').fetchone()
          readers_ready[idx].set()
          release.wait(10)
      except Exception as exc:  # noqa: BLE001
        worker_errors.append(exc)

    def hold_write_lock():
      try:
        with self.app.db.lock:
          lock_ready.set()
          release.wait(10)
      except Exception as exc:  # noqa: BLE001
        worker_errors.append(exc)

    threads = [threading.Thread(target=hold_reader, args=(i,)) for i in range(READ_POOL_MAX)]
    lock_th = threading.Thread(target=hold_write_lock)
    for th in threads:
      th.start()
    lock_th.start()
    for ev in readers_ready:
      self.assertTrue(ev.wait(10))
    self.assertTrue(lock_ready.wait(10))
    try:
      t0 = time.monotonic()
      pruned = self.app.prune_stale_bot_event_replays(limit=10, scan_limit=10)
      elapsed = time.monotonic() - t0
      self.assertEqual(pruned, 0)
      self.assertLess(elapsed, 0.5)
    finally:
      release.set()
      for th in threads:
        th.join(10)
      lock_th.join(10)
    self.assertEqual(worker_errors, [])

    # 2. Bounded scan window: start cursor at start_max, scan_limit=10 -> pass 1 only inspects the first 10 compact rows
    #    (updates 0, leaves all 10 trailing bloated rows untouched), then passes 2 & 3 drain 5 + 5 rows.
    self.app._bot_replay_scan_after_id = start_max
    self.assertEqual(self.app.prune_stale_bot_event_replays(limit=10, scan_limit=10), 0)
    still_bloated = self.app.db.one(
      "SELECT COUNT(*) FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=999998 AND instr(detail_json, '\"response\":') > 0",
      (mid,),
    )[0]
    self.assertEqual(still_bloated, 10)
    self.assertEqual(self.app.prune_stale_bot_event_replays(limit=10, scan_limit=10), 5)
    self.assertEqual(self.app.prune_stale_bot_event_replays(limit=10, scan_limit=10), 5)
    self.assertEqual(self.app._bot_replay_scan_after_id, 0)
    still_bloated_after = self.app.db.one(
      "SELECT COUNT(*) FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=999998 AND instr(detail_json, '\"response\":') > 0",
      (mid,),
    )[0]
    self.assertEqual(still_bloated_after, 0)


class Task570SqliteMaintenanceTests(unittest.TestCase):

  def setUp(self):
    self.dir = Path(ts.tmpdir())
    self.addCleanup(shutil.rmtree, self.dir, True)

  def test_fresh_db_sets_journal_limit_and_incremental_auto_vacuum(self):
    path = self.dir / 'fresh.sqlite'
    db = Database(path)
    self.addCleanup(db.close)
    with db.lock:
      self.assertEqual(db.conn.execute('PRAGMA auto_vacuum').fetchone()[0], 2)
      self.assertEqual(db.conn.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'wal')
      self.assertEqual(db.conn.execute('PRAGMA journal_size_limit').fetchone()[0], WAL_JOURNAL_SIZE_LIMIT)
      self.assertEqual(db.conn.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
    self.assertEqual(SCHEMA_VERSION, 80)

  def test_existing_none_auto_vacuum_db_preserved_and_maintained_safely(self):
    path = self.dir / 'legacy_none.sqlite'
    # Build a valid Schema 80 DB with auto_vacuum=0 (simulating existing pre-Task-570 production DB).
    tmp_db = Database(path)
    tmp_db.close()
    raw = sqlite3.connect(str(path), isolation_level=None)
    raw.execute('PRAGMA auto_vacuum=NONE')
    raw.execute('VACUUM')
    self.assertEqual(raw.execute('PRAGMA auto_vacuum').fetchone()[0], 0)
    raw.close()

    db = Database(path)
    self.addCleanup(db.close)
    with db.lock:
      self.assertEqual(db.conn.execute('PRAGMA auto_vacuum').fetchone()[0], 0)
      self.assertEqual(db.conn.execute('PRAGMA journal_size_limit').fetchone()[0], WAL_JOURNAL_SIZE_LIMIT)
    res = db.maintain_sqlite()
    self.assertEqual(res['auto_vacuum'], 0)
    self.assertEqual(res['pages_reclaimed'], 0)
    self.assertIsNotNone(res['wal_checkpoint'])
    self.assertTrue(res['optimized'])

  def test_bounded_incremental_vacuum_and_nonblocking_passive_checkpoint(self):
    path = self.dir / 'vacuum.sqlite'
    db = Database(path)
    self.addCleanup(db.close)

    # Create > 350 freelist pages (> threshold of 256) by inserting & deleting large event payloads.
    big_payload = json.dumps({'blob': 'q' * 3800})
    with db.tx() as c:
      c.executemany(
        'INSERT INTO events(ts, type, payload) VALUES (?, ?, ?)',
        [(100.0 + i, 'bulk_test', big_payload) for i in range(420)],
      )
    with db.tx() as c:
      c.execute("DELETE FROM events WHERE type='bulk_test'")

    with db.lock:
      pc0 = db.conn.execute('PRAGMA page_count').fetchone()[0]
      fl0 = db.conn.execute('PRAGMA freelist_count').fetchone()[0]
    self.assertGreater(fl0, INCREMENTAL_VACUUM_THRESHOLD_PAGES + 100)

    # First pass reclaims a bounded step of INCREMENTAL_VACUUM_STEP_PAGES (256), not the entire freelist.
    r1 = db.maintain_sqlite()
    with db.lock:
      pc1 = db.conn.execute('PRAGMA page_count').fetchone()[0]
      fl1 = db.conn.execute('PRAGMA freelist_count').fetchone()[0]
    self.assertEqual(r1['auto_vacuum'], 2)
    self.assertEqual(r1['pages_reclaimed'], INCREMENTAL_VACUUM_STEP_PAGES)
    # PRAGMA optimize may consume 1-2 freelist pages for sqlite_stat1 right after incremental_vacuum.
    self.assertGreaterEqual(fl0 - fl1, INCREMENTAL_VACUUM_STEP_PAGES)
    self.assertLessEqual(pc1, pc0 - INCREMENTAL_VACUUM_STEP_PAGES)
    self.assertTrue(r1['optimized'])

    # Remaining freelist is below threshold -> maintain_sqlite skips incremental_vacuum.
    self.assertLessEqual(fl1, INCREMENTAL_VACUUM_THRESHOLD_PAGES)
    r2 = db.maintain_sqlite()
    self.assertEqual(r2['pages_reclaimed'], 0)

    # Active concurrent read snapshot never causes maintain_sqlite's PASSIVE checkpoint to block.
    started, release = threading.Event(), threading.Event()
    errors = []

    def reader():
      try:
        with db.read() as rc:
          rc.execute('SELECT COUNT(*) FROM events').fetchone()
          started.set()
          release.wait(10)
      except Exception as exc:  # noqa: BLE001
        errors.append(exc)

    th = threading.Thread(target=reader)
    th.start()
    self.assertTrue(started.wait(10))
    try:
      r3 = db.maintain_sqlite(freelist_threshold=0, vacuum_pages=16)
      self.assertIsNotNone(r3['wal_checkpoint'])
      self.assertTrue(r3['optimized'])
    finally:
      release.set()
      th.join(10)
    self.assertEqual(errors, [])

  def test_maintain_sqlite_returns_immediately_under_external_writer_contention(self):
    path = self.dir / 'contended.sqlite'
    db = Database(path)
    self.addCleanup(db.close)

    big_payload = json.dumps({'blob': 'k' * 3800})
    with db.tx() as c:
      c.executemany(
        'INSERT INTO events(ts, type, payload) VALUES (?, ?, ?)',
        [(100.0 + i, 'contend', big_payload) for i in range(320)],
      )
    with db.tx() as c:
      c.execute("DELETE FROM events WHERE type='contend'")

    # Hold an external SQLite write lock across another connection.
    ext = sqlite3.connect(str(path), isolation_level=None, timeout=5)
    self.addCleanup(ext.close)
    ext.execute('BEGIN IMMEDIATE')
    try:
      t0 = time.monotonic()
      res = db.maintain_sqlite()
      elapsed = time.monotonic() - t0
    finally:
      ext.execute('ROLLBACK')

    # Scoped busy_timeout=0 returns immediately (well below 5000 ms) and restores busy_timeout=5000.
    self.assertLess(elapsed, 0.5)
    self.assertTrue(res['busy'])
    self.assertEqual(res['pages_reclaimed'], 0)
    with db.lock:
      self.assertEqual(db.conn.execute('PRAGMA busy_timeout').fetchone()[0], 5000)

    # Once external writer releases, maintenance succeeds normally and reclaims bounded pages.
    res_ok = db.maintain_sqlite()
    self.assertFalse(res_ok['busy'])
    self.assertEqual(res_ok['pages_reclaimed'], INCREMENTAL_VACUUM_STEP_PAGES)
    self.assertTrue(res_ok['optimized'])


class Task570MaintenanceThrottleTests(ts.ServerCase):

  def test_sweep_maintenance_throttles_sqlite_maintenance_to_15_minutes(self):
    with mock.patch.object(self.app.db, 'maintain_sqlite', wraps=self.app.db.maintain_sqlite) as spy:
      # Before 15 minutes: skipped.
      self.clock.t += SQLITE_MAINTENANCE_INTERVAL_SEC - 1
      self.app.sweep_maintenance()
      self.assertEqual(spy.call_count, 0)

      # At 15 minutes: runs once.
      self.clock.t += 1
      self.app.sweep_maintenance()
      self.assertEqual(spy.call_count, 1)

      # Immediate follow-up drain pass: throttled.
      self.clock.t += 1
      self.app.sweep_maintenance()
      self.assertEqual(spy.call_count, 1)

      # Backward clock jump resets anchor cleanly without firing early.
      self.clock.t -= 500
      self.app.sweep_maintenance()
      self.assertEqual(spy.call_count, 1)

      # Advancing 15 minutes from new anchor fires again.
      self.clock.t += SQLITE_MAINTENANCE_INTERVAL_SEC
      self.app.sweep_maintenance()
      self.assertEqual(spy.call_count, 2)


if __name__ == '__main__':
  unittest.main()
