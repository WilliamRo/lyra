"""Targeted regression tests for Task #465 Step 2 R2 (Boris Half 1 review #5699, P1 #1-#5, P2 #6-#9, P3 polish)."""

import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent.parent
for _p in (TESTS.parent, TESTS):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from lyra_server import backup, db as db_mod, external_store, web, webdav  # noqa: E402
from lyra_server.config import Settings  # noqa: E402
from lyra_server.core import ApiError, Lyra  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Client  # noqa: E402
from webdav_stub import StandInWebDav  # noqa: E402


KIB = 1024


class _DummyHandler:
  """Minimal handler stub for direct stream_external_file() tests."""

  def __init__(self):
    self.wfile = io.BytesIO()
    self.close_connection = False
    self.connection = None


class _DummyCtx:
  def __init__(self, principal, handler):
    self.principal = principal
    self.h = handler


class _FakeSocket:
  """In-memory socket returning scripted raw HTTP/1.1 bytes for WebDavStream parser tests."""

  def __init__(self, raw):
    self._data = memoryview(raw)
    self._pos = 0
    self.closed = False

  def recv(self, n):
    if self._pos >= len(self._data):
      return b''
    out = bytes(self._data[self._pos:self._pos + n])
    self._pos += len(out)
    return out

  def settimeout(self, _timeout):
    pass

  def close(self):
    self.closed = True


class Task465Step2R2Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.root = Path(self.tmp.name)
    self.data = self.root / 'data'
    self.data.mkdir(parents=True, exist_ok=True)
    self.dav = StandInWebDav(self.root / 'dav', username='lyra', password='pw1')
    self.addCleanup(self.dav.close)

    self.now_val = [1_700_000_000.0]
    self.settings = Settings(
      bind='127.0.0.1',
      port=0,
      data_dir=str(self.data),
      external_store_loopback_port=self.dav.port,
      storage_reserve_gb=0,
    )
    self.app = Lyra(self.settings, clock=lambda: self.now_val[0])
    self.app.init_admin('owner', 'owner-password-1', display_name='Owner')
    self.app._ext_block_bytes = 64 * KIB
    self.app._ext_part_bytes = 128 * KIB
    self.app._ext_move_grace_sec = 0.0
    self.app._ext_read_back_interval_sec = 30 * 86400
    self.app._ext_auth_proven_sec = 5.0
    self.app._ext_auth_retry_sec = 600.0
    self.app._ext_down_fast_fail_sec = 60.0
    self.addCleanup(self.app.stop)

    self.srv = LyraHTTPServer(self.app)
    self.port = self.srv.server_address[1]
    self.base = f'http://127.0.0.1:{self.port}'
    self.srv_thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
    self.srv_thread.start()
    self.addCleanup(self.srv.server_close)
    self.addCleanup(self.srv.shutdown)

    self.owner = Client(self.base)
    st, _ = self.owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': 'owner-password-1'})
    self.assertEqual(st, 200)
    self.owner_p = dict(self.app.db.one("SELECT * FROM principals WHERE kind='owner'"))
    st, pdata = self.owner.call('POST', '/api/v1/projects', {'name': 'R2 Test'})
    self.assertIn(st, (200, 201), pdata)
    self.conv_id = pdata['project']['conversation_id']
    self.dav_url = f'http://127.0.0.1:{self.dav.port}/lyra/'

  def _connect_store(self, move_over_bytes=1024):
    st, res = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.dav_url,
      'username': 'lyra',
      'password': 'pw1',
      'move_over_bytes': move_over_bytes,
      'cache_bytes': 10 * 1024 * 1024,
    })
    self.assertEqual(st, 202, res)
    tid = res['test_id']
    for _ in range(300):
      t = self.app.get_external_store_test(tid)['test']
      if t['state'] in ('passed', 'failed', 'cancelled'):
        return t
      time.sleep(0.02)
    self.fail('setup test timed out')

  def _upload_sent_file(self, name, data):
    up = self.app.start_upload(self.owner_p, name, len(data), self.conv_id)['upload']
    att = self.app.upload_part(self.owner_p, up['id'], 0, data)['attachment']
    st, msg = self.owner.call('POST', f'/api/v1/conversations/{self.conv_id}/messages', {
      'body': f'file {name}', 'attachment_ids': [att['id']],
    })
    self.assertIn(st, (200, 201), msg)
    return att

  def _move_file(self, name, data):
    att = self._upload_sent_file(name, data)
    self.assertTrue(self.app.external_store_worker_step())
    self.assertTrue(self.app.external_store_worker_step())
    row = self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (att['sha256'],))
    self.assertIsNotNone(row)
    self.assertEqual(row['state'], 'moved')
    return att


class Task465Step2R2Regressions(Task465Step2R2Base):
  # --- P1 #1: backup.py _has_table NameError ---
  def test_p1_1_backup_with_external_files_and_legacy_no_attachments(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    self._move_file('ext.bin', secrets.token_bytes(160 * KIB))

    snap = self.data / 'backups' / 'ext-snap.sqlite'
    info = backup.backup(self.settings.db_path, snap)
    self.assertEqual(info['external_files'], 1)
    self.assertEqual(info['external_bytes'], 160 * KIB)

    # Legacy DB without attachments table must also back up cleanly.
    legacy_dir = self.root / 'legacy'
    legacy_dir.mkdir()
    legacy_db = legacy_dir / 'lyra.sqlite'
    c = sqlite3.connect(legacy_db)
    c.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    c.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    c.commit()
    c.close()
    legacy_snap = legacy_dir / 'backups' / 'legacy.sqlite'
    linfo = backup.backup(legacy_db, legacy_snap)
    self.assertEqual(linfo['external_files'], 0)
    self.assertEqual(linfo['external_bytes'], 0)

  # --- P1 #2: self-perpetuating store_deletes & ValueError in _snapshot_referenced_objects ---
  def test_p1_2_store_deletes_not_self_perpetuating_and_bad_folder_id_fails_closed(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    att = self._move_file('gone.bin', secrets.token_bytes(160 * KIB))
    store = self.app._store_row()
    obj = external_store.object_name(store['folder_id'], att['sha256'])
    dav_obj_dir = self.dav.root / 'lyra' / obj
    self.assertTrue(dav_obj_dir.is_dir())

    # Remove attachment and sweep into store_deletes (0 attachments, 0 remote_files).
    self.app.remove_attachment(self.owner_p, att['id'])
    self.app.db.conn.execute('DELETE FROM remote_files WHERE sha256=?', (att['sha256'],))
    self.app.db.conn.execute(
      'INSERT OR IGNORE INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?,?,?,0)',
      (obj, att['size_bytes'], self.now_val[0]),
    )
    self.app.db.conn.commit()

    # Run several nightly backups + prune(keep=1) while object sits in store_deletes.
    bdir = self.data / 'backups'
    for i in range(3):
      backup.backup(self.settings.db_path, bdir / f'snap-{i}.sqlite')
      backup.prune_backups(bdir, keep=1)

    # Worker must delete the unreferenced object from WebDAV and clear store_deletes!
    self.app._ext_last_delete_sweep = 0.0
    self.now_val[0] += 7200
    did = self.app.external_store_worker_step()
    self.assertTrue(did)
    self.assertFalse(dav_obj_dir.exists(), 'object was kept on WebDAV by self-perpetuating store_deletes')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 0)

    # Snapshot with corrupt/non-hex folder_id causing object_name() ValueError must fail closed (None).
    bad_snap = bdir / 'bad-fid.sqlite'
    c = sqlite3.connect(bad_snap)
    c.execute('CREATE TABLE external_store (id INTEGER PRIMARY KEY, folder_id TEXT)')
    c.execute("INSERT INTO external_store VALUES (1, 'not-valid-hex!')")
    c.execute('CREATE TABLE backup_external_files (attachment_id INTEGER PRIMARY KEY, sha256 TEXT, state TEXT)')
    c.execute("INSERT INTO backup_external_files VALUES (1, ?, 'moved')", ('a' * 64,))
    c.commit()
    c.close()
    self.assertIsNone(self.app._snapshot_referenced_objects(bdir, store['folder_id']))

  # --- P1 #3: _ext_open() BaseException deadlock & vanished local file during worker PUT ---
  def test_p1_3_ext_open_non_webdav_exception_and_vanished_local_file_no_deadlock(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    # 2-part file (192 KiB with 128 KiB part size).
    att = self._upload_sent_file('vanish.bin', secrets.token_bytes(192 * KIB))
    rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (att['id'],))[0]
    local_path = self.settings.attachments_path / rel

    # Delete local file right after part 0000 PUT succeeds so part 0001 _iter_part() hits FileNotFoundError.
    orig_open = webdav.open_request
    def spy_open(method, *a, **kw):
      res = orig_open(method, *a, **kw)
      if method == 'PUT' and a[3].endswith('/0000'):
        local_path.unlink(missing_ok=True)
      return res

    with mock.patch.object(webdav, 'open_request', side_effect=spy_open):
      # Must NOT raise unhandled FileNotFoundError and must release all gate counters.
      self.app.external_store_worker_step()

    with self.app._ext_auth_lock:
      self.assertEqual(self.app._ext_inflight, 0)
      self.assertFalse(self.app._ext_probing_auth)
      self.assertEqual(self.app._ext_reader_head_waiting, 0)

    # Also verify arbitrary non-WebDavError out of webdav.open_request releases gate cleanly.
    store = self.app._store_row()
    with self.app._ext_auth_lock:
      self.app._ext_auth_proven_until = 0.0
    with mock.patch.object(webdav, 'open_request', side_effect=RuntimeError('boom')):
      with self.assertRaises(RuntimeError):
        self.app._ext_open(store, 'GET', external_store.MARKER_NAME, is_worker=False)
    with self.app._ext_auth_lock:
      self.assertEqual(self.app._ext_inflight, 0)
      self.assertFalse(self.app._ext_probing_auth)
      self.assertEqual(self.app._ext_reader_head_waiting, 0)

    # Next call must succeed promptly (not deadlock!).
    done = threading.Event()
    def probe():
      st = self.app._check_marker(store, is_worker=False)
      if st == 'ok':
        done.set()
    th = threading.Thread(target=probe, daemon=True)
    th.start()
    self.assertTrue(done.wait(timeout=3.0), '_ext_open deadlocked after non-WebDavError')

  # --- P1 #4: mid-stream abort stops immediately (no corrupt shift, no post-revocation leak) ---
  def test_p1_4_mid_stream_corrupt_block_and_revoked_access_stop_immediately(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    blk = self.app._ext_block_bytes
    b0 = b'A' * blk
    b1 = b'B' * blk
    b2 = b'C' * blk
    att = self._move_file('three.bin', b0 + b1 + b2)
    row = dict(self.app.db.one('SELECT * FROM attachments WHERE id=?', (att['id'],)))
    store = self.app._store_row()
    obj = external_store.object_name(store['folder_id'], att['sha256'])

    # Case A: Corrupt block 1 inside part 0000; stream must abort after block 0 and NEVER deliver/cache block 2!
    self.app._clear_external_cache()
    part0 = self.dav.root / 'lyra' / obj / '0000'
    orig_p0 = part0.read_bytes()
    part0.write_bytes(orig_p0[:blk] + (b'X' * blk))
    h1 = _DummyHandler()
    ctx1 = _DummyCtx(self.owner_p, h1)
    headers_sent = []
    self.app.stream_external_file(
      ctx1, row, 0, len(b0 + b1 + b2) - 1,
      on_first_ready=lambda: headers_sent.append(True),
      recheck_fn=lambda: None,
      recheck_sec=60.0,
    )
    self.assertTrue(headers_sent)
    self.assertTrue(h1.close_connection)
    self.assertEqual(h1.wfile.getvalue(), b0, 'corrupt block 1 must abort stream without delivering block 2')
    self.assertFalse(self.app._cache_block_path(att['sha256'], 2).exists(), 'block 2 must not be fetched/cached after abort')
    part0.write_bytes(orig_p0)

    # Case B: Revocation mid-stream (recheck_fn raises ApiError 403 after block 0) must NOT leak block 2!
    self.app._clear_external_cache()
    h2 = _DummyHandler()
    ctx2 = _DummyCtx(self.owner_p, h2)
    def revoke():
      raise ApiError(403, 'not_member', 'revoked')
    self.app.stream_external_file(
      ctx2, row, 0, len(b0 + b1 + b2) - 1,
      on_first_ready=lambda: None,
      recheck_fn=revoke,
      recheck_sec=0.0,
    )
    self.assertTrue(h2.close_connection)
    self.assertEqual(h2.wfile.getvalue(), b0, 'revoked stream must stop immediately without leaking block 2')
    self.assertNotIn(b2[:16], h2.wfile.getvalue())

  # --- P1 #5: stale-row 401 escalation storm & 503 classify before wake ---
  def test_p1_5_stale_row_401_escalation_and_503_classify_before_wake(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    store_snapshot = dict(self.app._store_row())
    self.assertEqual(store_snapshot['problem'], '')

    # Simulate 1st 401 strike already occurred and 10-min retry window just opened; password changed on NAS.
    self.dav.password = 'new-secret'
    with self.app._ext_state_lock:
      self.app._ext_auth_failures = 1
      self.app._ext_auth_retry_at = self.now_val[0] - 1.0
    with self.app._ext_auth_lock:
      self.app._ext_auth_proven_until = 0.0
    self.dav.requests.clear()

    # 5 concurrent readers all holding the stale pre-escalation store_snapshot!
    barrier = threading.Barrier(5)
    errs = []
    def reader():
      barrier.wait()
      try:
        self.app._ext_open(store_snapshot, 'GET', external_store.MARKER_NAME, is_worker=False, is_marker=True)
      except webdav.WebDavError as exc:
        errs.append(exc.reason)

    threads = [threading.Thread(target=reader) for _ in range(5)]
    for th in threads:
      th.start()
    for th in threads:
      th.join(timeout=10)
    self.assertEqual(len(errs), 5)
    self.assertEqual(self.app._store_row()['problem'], 'password')
    req_401 = [r for r in self.dav.requests if r['status'] == 401]
    self.assertLessEqual(len(req_401), 4, f'exceeded OpenList 5-attempt lockout: sent {len(req_401)} 401 requests')

    # Part B: HTTP 503 must NOT extend auth_proven or reset auth_failures/rate_limit_strikes,
    # and woken waiters must see offline immediately without hitting WebDAV!
    self.dav.password = 'pw1'
    self.app._set_store_problem('')
    with self.app._ext_state_lock:
      self.app._ext_auth_failures = 1
      self.app._ext_rate_limit_strikes = 1
      self.app._ext_down_until = 0.0
      self.app._ext_offline_reason = ''
    with self.app._ext_auth_lock:
      self.app._ext_auth_proven_until = 0.0
    self.dav.requests.clear()

    fresh_row = dict(self.app._store_row())
    def slow_503(method, path, headers):
      time.sleep(0.08)
      return 503
    self.dav.force_status = slow_503

    b2 = threading.Barrier(3)
    errs2 = []
    def r503():
      b2.wait()
      try:
        self.app._ext_open(fresh_row, 'GET', external_store.MARKER_NAME, is_worker=False, is_marker=True)
      except webdav.WebDavError as exc:
        errs2.append(exc.reason)

    ts2 = [threading.Thread(target=r503) for _ in range(3)]
    for th in ts2:
      th.start()
    for th in ts2:
      th.join(timeout=10)
    self.dav.force_status = None
    self.assertEqual(len(errs2), 3)
    self.assertEqual(len(self.dav.requests), 1, f'503 woke waiters before _mark_down: {len(self.dav.requests)} hits')
    with self.app._ext_auth_lock:
      self.assertEqual(self.app._ext_auth_proven_until, 0.0)
    with self.app._ext_state_lock:
      self.assertEqual(self.app._ext_auth_failures, 1)
      self.assertEqual(self.app._ext_rate_limit_strikes, 1)

  # --- P2 #6: read-back head-of-line starvation & Rule 5 read_back_at reset ---
  def test_p2_6_read_back_no_hol_starvation_and_rule5_clears_read_back_at(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    att_a = self._move_file('fileA.bin', secrets.token_bytes(160 * KIB))
    self.now_val[0] += 10
    att_b = self._move_file('fileB.bin', secrets.token_bytes(160 * KIB))
    store = self.app._store_row()
    obj_a = external_store.object_name(store['folder_id'], att_a['sha256'])

    # Corrupt fileA on WebDAV (no local/backup copy to repair from).
    p0 = self.dav.root / 'lyra' / obj_a / '0000'
    raw = bytearray(p0.read_bytes())
    raw[0] ^= 0xFF
    p0.write_bytes(bytes(raw))

    # Step 1: marks fileA damaged + backs off fileA. Step 2: MUST NOT starve fileB!
    self.assertTrue(self.app.external_store_worker_step())
    self.assertTrue(self.app.external_store_worker_step())
    ra = self.app.db.one('SELECT damaged_at, read_back_at FROM remote_files WHERE sha256=?', (att_a['sha256'],))
    rb = self.app.db.one('SELECT damaged_at, read_back_at FROM remote_files WHERE sha256=?', (att_b['sha256'],))
    self.assertIsNotNone(ra['damaged_at'])
    self.assertIsNotNone(rb['read_back_at'], 'damaged fileA starved fileB of read-back')

    # Case B: moved file with stale read_back_at < moved_at MUST be read back immediately,
    # and Rule 5 reset must clear read_back_at = NULL.
    self.now_val[0] += 10
    moved_t = self.now_val[0]
    self.app.db.conn.execute(
      'UPDATE remote_files SET moved_at=?, read_back_at=? WHERE sha256=?',
      (moved_t, moved_t - 50.0, att_b['sha256']),
    )
    self.app.db.conn.commit()
    self.assertTrue(self.app.external_store_worker_step())
    rb2 = self.app.db.one('SELECT read_back_at FROM remote_files WHERE sha256=?', (att_b['sha256'],))
    self.assertGreaterEqual(rb2['read_back_at'], moved_t, 'stale read_back_at < moved_at was not re-read')

    # Now re-send fileB later while its remote copy is damaged -> Rule 5 resets to 'copying' with read_back_at IS NULL.
    self.now_val[0] += 5
    obj_b = external_store.object_name(store['folder_id'], att_b['sha256'])
    p0b = self.dav.root / 'lyra' / obj_b / '0000'
    orig_b = p0b.read_bytes()
    # We need exact original bytes for re-send: reconstruct from both parts before corrupting.
    p1b = self.dav.root / 'lyra' / obj_b / '0001'
    full_b = orig_b + p1b.read_bytes()
    self._upload_sent_file('fileB-again.bin', full_b)
    corrupt_b = bytearray(orig_b)
    corrupt_b[0] ^= 0xFF
    p0b.write_bytes(bytes(corrupt_b))
    # Run worker step: _worker_handle_moved_local_copies triggers Rule 5 reset.
    self.assertTrue(self.app._worker_handle_moved_local_copies(store))
    rb3 = self.app.db.one('SELECT state, read_back_at FROM remote_files WHERE sha256=?', (att_b['sha256'],))
    self.assertEqual(rb3['state'], 'copying')
    self.assertIsNone(rb3['read_back_at'], 'Rule 5 reset must clear read_back_at=NULL')

  # --- P2 #7: setup test failure deletes _lyra_test_* orphan (and skips DELETE on auth errors) ---
  def test_p2_7_setup_test_failure_cleans_up_test_folder_and_skips_on_auth_error(self):
    # Case A: Step 5 fails (200 on Range) -> _lyra_test_* must be DELETED!
    self.dav.status_200_on_range = True
    self.dav.requests.clear()
    t = self._connect_store()
    self.assertEqual(t['state'], 'failed')
    self.dav.status_200_on_range = False
    del_reqs = [r for r in self.dav.requests if r['method'] == 'DELETE' and '_lyra_test_' in r['path']]
    self.assertGreaterEqual(len(del_reqs), 1, 'setup test failure did not DELETE _lyra_test_*')
    leftover = [p.name for p in (self.dav.root / 'lyra').glob('_lyra_test_*')]
    self.assertEqual(leftover, [], f'orphan test folder left behind: {leftover}')

    # Case B: Unauthorized during Step 5 -> MUST NOT send extra cleanup DELETE!
    self.dav.requests.clear()
    def fail_401_on_range(method, path, headers):
      if method == 'GET' and 'range' in {k.lower() for k in headers}:
        return 401
      return None
    self.dav.force_status = fail_401_on_range
    t2 = self._connect_store()
    self.dav.force_status = None
    self.assertEqual(t2['state'], 'failed')
    del_reqs2 = [r for r in self.dav.requests if r['method'] == 'DELETE' and '_lyra_test_' in r['path']]
    self.assertEqual(del_reqs2, [], 'cleanup DELETE should be skipped on unauthorized failure')

  # --- P2 #8: downgrade_v68 allows already-local files (missing_dsts == []) without --force ---
  def test_p2_8_downgrade_v68_already_local_files_succeed_without_force(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    att = self._move_file('back.bin', secrets.token_bytes(160 * KIB))
    # Place a backup blob so the first failed downgrade restores it onto disk before failing on symlink --export.
    snap = self.data / 'backups' / 'b1.sqlite'
    # Copy file into backups/files/<sha[:2]>/<sha>
    store = self.app._store_row()
    obj = external_store.object_name(store['folder_id'], att['sha256'])
    raw = (self.dav.root / 'lyra' / obj / '0000').read_bytes() + (self.dav.root / 'lyra' / obj / '0001').read_bytes()
    bk_blob = self.data / 'backups' / 'files' / att['sha256'][:2] / att['sha256']
    bk_blob.parent.mkdir(parents=True, exist_ok=True)
    bk_blob.write_bytes(raw)
    self.app.stop()

    from schema_fixtures import as_v71
    as_v71(self.settings.db_path)
    # 1) First attempt with symlink export path fails after writing local copy & rolling back DB.
    target = self.root / 'target.json'
    target.write_text('x', encoding='utf-8')
    sym = self.root / 'export-link.json'
    sym.symlink_to(target)
    r1 = subprocess.run(
      [sys.executable, str(ROOT / 'scripts' / 'downgrade_v70.py'), str(self.settings.db_path), '--yes', '--export', str(sym)],
      capture_output=True, text=True,
    )
    self.assertEqual(r1.returncode, 2)

    # 2) Retry with valid export path WITHOUT --force MUST succeed now that the local file is intact!
    exp = self.root / 'export-ok.json'
    r2 = subprocess.run(
      [sys.executable, str(ROOT / 'scripts' / 'downgrade_v70.py'), str(self.settings.db_path), '--yes', '--export', str(exp)],
      capture_output=True, text=True,
    )
    self.assertEqual(r2.returncode, 0, f'stdout={r2.stdout}\nstderr={r2.stderr}')
    exported = json.loads(exp.read_text(encoding='utf-8'))
    self.assertEqual(len(exported['store_deletes']), 1)
    self.assertEqual(exported['store_deletes'][0]['object_name'], obj)
    c = sqlite3.connect(self.settings.db_path)
    self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 70)
    c.close()

  # --- P2 #9: check_external_availability enforces _reader_storage_slot(pid) ---
  def test_p2_9_check_external_availability_enforces_reader_storage_slot(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    att = self._move_file('slot.bin', secrets.token_bytes(160 * KIB))
    self.app._clear_external_cache()
    self.app._ext_reader_slot_wait_sec = 0.15
    self.dav.requests.clear()

    # Occupy all 4 per-person slots for the Owner.
    pid = self.owner_p['id']
    with self.app._ext_pool_cond:
      self.app._ext_readers_active = 4
      self.app._ext_readers_by_pid[pid] = 4
    try:
      st, body = self.owner.call('GET', f'/api/v1/attachments/{att["id"]}?metadata=1')
      self.assertEqual(st, 503, f'expected 503 when per-person slots full, got {st}: {body}')
      self.assertEqual(self.dav.requests, [], 'check_external_availability bypassed _reader_storage_slot')
    finally:
      with self.app._ext_pool_cond:
        self.app._ext_readers_active = 0
        self.app._ext_readers_by_pid.clear()
        self.app._ext_pool_cond.notify_all()

  # --- P3 polish: reject negative/signed hex chunk sizes ---
  def test_p3_negative_and_signed_chunk_hex_rejected(self):
    for bad in (b'-1\r\nabc\r\n0\r\n\r\n', b'+4\r\nabcd\r\n0\r\n\r\n', b'0x4\r\nabcd\r\n0\r\n\r\n'):
      stream = webdav.WebDavStream(_FakeSocket(bad), 200, {'transfer-encoding': 'chunked'}, b'')
      with self.assertRaises(webdav.WebDavError) as cm:
        stream.read_chunk()
      self.assertEqual(cm.exception.reason, 'protocol_error', f'bad chunk header accepted: {bad!r}')

  # --- P3 polish: reset _ext_auth_failures & _ext_rate_limit_strikes on save and resume ---
  def test_p3_auth_failures_and_rate_limit_strikes_reset_on_save_and_resume(self):
    with self.app._ext_state_lock:
      self.app._ext_auth_failures = 2
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    with self.app._ext_state_lock:
      self.assertEqual(self.app._ext_auth_failures, 0)

    # Set non-zero auth_failures and rate_limit_strikes, then call resume -> both must reset to 0!
    with self.app._ext_state_lock:
      self.app._ext_auth_failures = 1
      self.app._ext_rate_limit_strikes = 2
      self.app._ext_rate_limit_until = 0.0
    st, res = self.owner.call('POST', '/api/v1/admin/external-store/resume', {})
    self.assertEqual(st, 200, res)
    with self.app._ext_state_lock:
      self.assertEqual(self.app._ext_auth_failures, 0)
      self.assertEqual(self.app._ext_rate_limit_strikes, 0)

  # --- R3 (Boris #5714 P2): DELETE still runs when problem='full', while MKCOL/PUT stay blocked & DELETE 403 sets write_refused ---
  def test_r3_delete_runs_when_full_and_403_sets_write_refused(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    att = self._move_file('del-when-full.bin', secrets.token_bytes(160 * KIB))
    store = self.app._store_row()
    obj = external_store.object_name(store['folder_id'], att['sha256'])
    dav_obj_dir = self.dav.root / 'lyra' / obj
    self.assertTrue(dav_obj_dir.is_dir())

    # Remove attachment and queue object for deletion, then mark storage full (HTTP 507).
    self.app.remove_attachment(self.owner_p, att['id'])
    self.app.db.conn.execute('DELETE FROM remote_files WHERE sha256=?', (att['sha256'],))
    self.app.db.conn.execute(
      'INSERT OR IGNORE INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES (?,?,?,0)',
      (obj, att['size_bytes'], self.now_val[0]),
    )
    self.app.db.conn.commit()
    self.app._set_store_problem('full')

    # MKCOL/PUT must remain blocked when problem='full'.
    store_full = self.app._store_row()
    with self.assertRaises(webdav.WebDavError) as cm:
      self.app._ext_open(store_full, 'PUT', 'probe/0000', body=b'x', body_len=1, is_worker=True)
    self.assertEqual(cm.exception.reason, 'full')

    # Priority 4 DELETE MUST still run when problem='full' to free space!
    self.app._ext_last_delete_sweep = 0.0
    self.now_val[0] += 7200
    did = self.app.external_store_worker_step()
    self.assertTrue(did, 'DELETE was wrongly blocked while problem=full')
    self.assertFalse(dav_obj_dir.exists())
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 0)

    # DELETE returning HTTP 403 must still set problem='write_refused'.
    self.app._set_store_problem('')
    store_ok = self.app._store_row()
    self.dav.force_status = lambda m, p, h: 403 if m == 'DELETE' else None
    try:
      with self.assertRaises(webdav.WebDavError) as cm2:
        self.app._ext_open(store_ok, 'DELETE', f'{obj}/', is_worker=True)
      self.assertEqual(cm2.exception.reason, 'write_refused')
    finally:
      self.dav.force_status = None
    self.assertEqual(self.app._store_row()['problem'], 'write_refused')

  # --- R3 (Sergey #5722 P2): Panel 7 returning progress counters advance cumulatively & survive restart ---
  def test_r3_return_progress_counters_advance_and_survive_restart(self):
    t = self._connect_store()
    self.assertEqual(t['state'], 'passed')
    sz = 160 * KIB
    self._move_file('ret1.bin', secrets.token_bytes(sz))
    self._move_file('ret2.bin', secrets.token_bytes(sz))

    st, res = self.owner.call('POST', '/api/v1/admin/external-store/return', {})
    self.assertEqual(st, 200, res)
    w0 = res['worker']
    self.assertEqual((w0['activity'], w0['files_done'], w0['files_total'], w0['bytes_done'], w0['bytes_total']),
                     ('returning', 0, 2, 0, 2 * sz))

    # Bring back file 1 -> files_done=1, bytes_done=160 KiB, files_total=2, bytes_total=320 KiB!
    self.assertTrue(self.app.external_store_worker_step())
    st1, view1 = self.owner.call('GET', '/api/v1/admin/external-store')
    self.assertEqual(st1, 200)
    w1 = view1['worker']
    self.assertEqual((w1['files_done'], w1['files_total'], w1['bytes_done'], w1['bytes_total']),
                     (1, 2, sz, 2 * sz))

    # Simulate restart mid-return (worker status reset to idle) -> next returning step finishes cleanly.
    self.app._set_worker_status(activity='idle', current_filename='', current_done_bytes=0, current_total_bytes=0,
                                files_done=0, files_total=0, bytes_done=0, bytes_total=0)
    self.assertTrue(self.app.external_store_worker_step())
    st2, view2 = self.owner.call('GET', '/api/v1/admin/external-store')
    self.assertEqual(st2, 200)
    self.assertEqual(view2['store']['mode'], 'paused')
    self.assertEqual(view2['worker']['activity'], 'idle')


if __name__ == '__main__':
  unittest.main()
