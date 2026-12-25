"""Commit 2 tests for Task #465 Step 2: worker lifecycle, crash recovery, streaming reads, cache & lockout."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from lyra_server import config, external_store, large_files, web, webdav
from lyra_server.core import Lyra
from lyra_server.web import LyraHTTPServer

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_server import Client, Clock
from webdav_stub import StandInWebDav


MP4 = b'\x00\x00\x00\x18ftypmp42' + bytes(16)
PDF = b'%PDF-1.7\n'


class Step2Base(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.data = Path(self.tmp.name) / 'data'
    self.dav_dir = Path(self.tmp.name) / 'dav'
    self.dav = StandInWebDav(self.dav_dir, username='lyra', password='pw1')
    self.clock = Clock()
    self.settings = config.Settings(
      bind='127.0.0.1', port=0, data_dir=str(self.data),
      external_store_loopback_port=self.dav.port,
    )
    self.app = Lyra(self.settings, clock=self.clock)
    self.app.init_admin('owner', 'owner-password-1', display_name='Owner')
    # Small part/block sizes for fast deterministic multi-part tests (2 blocks/part, 3 parts = 384 KiB).
    self.app._ext_block_bytes = 64 * 1024
    self.app._ext_part_bytes = 128 * 1024
    self.app._ext_move_grace_sec = 86400.0
    self.srv = LyraHTTPServer(self.app)
    self.port = self.srv.server_address[1]
    self.settings.port = self.port
    self.srv_thread = threading.Thread(target=self.srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    self.srv_thread.start()
    self.base = f'http://127.0.0.1:{self.port}'
    self.owner = Client(self.base)
    self.assertEqual(self.owner.call('POST', '/api/v1/auth/login', {
      'username': 'owner', 'password': 'owner-password-1', 'remember': True,
    })[0], 200)
    self.dav_url = f'http://127.0.0.1:{self.dav.port}/lyra/'

  def tearDown(self):
    self.app.stop()
    self.srv.shutdown()
    self.srv.server_close()
    self.srv_thread.join(timeout=2)
    self.app.db.close()
    self.dav.close()
    self.tmp.cleanup()

  def connect_store(self, move_over_bytes=1024, cache_bytes=10 * 1024 * 1024):
    st, res = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.dav_url, 'username': 'lyra', 'password': 'pw1',
      'move_over_bytes': move_over_bytes, 'cache_bytes': cache_bytes,
    })
    self.assertEqual(st, 202, res)
    tid = res['test_id']
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
      t = self.app.get_external_store_test(tid)['test']
      if t['state'] != 'running':
        self.assertEqual(t['state'], 'passed', t)
        return self.app._store_row()
      time.sleep(0.02)
    raise AssertionError('setup test timed out')

  def make_chat(self):
    st, proj = self.owner.call('POST', '/api/v1/projects', {'name': 'Clips', 'member_ids': []})
    self.assertEqual(st, 200, proj)
    return proj['project']['id'], proj['project']['conversation_id']

  def upload_large(self, data, filename='clip.mp4', cid=None):
    body = {'filename': filename, 'size_bytes': len(data)}
    if cid is not None:
      body['conversation_id'] = cid
    st, up = self.owner.call('POST', '/api/v1/attachments/uploads', body)
    self.assertEqual(st, 201, up)
    uid = up['upload']['id']
    st, fin = self.owner.call('PUT', f'/api/v1/attachments/uploads/{uid}?offset=0', data)
    self.assertEqual(st, 200, fin)
    return fin['attachment']

  def send_att(self, cid, att_ids):
    st, res = self.owner.call('POST', f'/api/v1/conversations/{cid}/messages', {'attachment_ids': att_ids})
    self.assertEqual(st, 200, res)
    return res['message']

  def move_to_remote(self, cid, data, filename='clip.mp4'):
    att = self.upload_large(data, filename=filename, cid=cid)
    self.send_att(cid, [att['id']])
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (att['sha256'],))[0], 'checked')
    self.clock.advance(86401)
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (att['sha256'],))[0], 'moved')
    rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (att['id'],))[0]
    self.assertFalse((self.settings.attachments_path / rel).exists())
    return att

  def raw_get(self, client, path, headers=None):
    hdrs = dict(headers or {})
    if client.token:
      hdrs['Authorization'] = f'Bearer {client.token}'
    else:
      hdrs['Cookie'] = '; '.join(f'{c.name}={c.value}' for c in client.jar)
    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
    try:
      conn.request('GET', path, headers=hdrs)
      res = conn.getresponse()
      data = res.read()
      return res.status, data, dict(res.getheaders())
    finally:
      conn.close()


# =============================================================================
# 1. Worker lifecycle, crash recovery, missing parts, duplicates, re-uploads
# =============================================================================

class WorkerLifecycleTests(Step2Base):
  def test_full_move_crash_resume_and_missing_part_reupload_rule_3a_3b(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(384 * 1024 - len(MP4))  # 3 parts of 128 KiB, 6 blocks of 64 KiB
    att = self.upload_large(data, 'video.mp4', cid=cid)
    self.send_att(cid, [att['id']])
    sha = att['sha256']
    obj = external_store.object_name(store['folder_id'], sha)

    # Simulate crash after uploading part 0 (fail PUT of part 0001 once).
    self.dav.force_status = {('PUT', '/0001'): 503}
    self.assertFalse(self.app.external_store_worker_step())
    rrow = self.app.db.one('SELECT state, parts_done FROM remote_files WHERE sha256=?', (sha,))
    self.assertEqual((rrow['state'], rrow['parts_done']), ('copying', 1))
    self.dav.force_status = None
    with self.app._ext_state_lock:
      self.app._ext_down_until = 0.0
      self.app._ext_offline_reason = ''

    # Resume: must NOT re-PUT part 0000; finishes 0001, 0002 -> 'checked'.
    self.dav.clear_requests()
    self.assertTrue(self.app.external_store_worker_step())
    put_paths = [r['path'] for r in self.dav.requests if r['method'] == 'PUT']
    self.assertFalse(any(p.endswith('/0000') for p in put_paths), put_paths)
    self.assertTrue(any(p.endswith('/0001') for p in put_paths), put_paths)
    self.assertTrue(any(p.endswith('/0002') for p in put_paths), put_paths)
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (sha,))[0], 'checked')

    # Claude Rule 3a: delete MIDDLE part (0001) between step iv and step v -> step v catches it and resets to parts_done=1!
    (self.dav_dir / 'lyra' / obj / '0001').unlink()
    self.clock.advance(86401)
    self.assertTrue(self.app.external_store_worker_step())
    rrow = self.app.db.one('SELECT state, parts_done, checked_at FROM remote_files WHERE sha256=?', (sha,))
    self.assertEqual((rrow['state'], rrow['parts_done'], rrow['checked_at']), ('copying', 1, None))
    # Local copy MUST still be intact!
    rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (att['id'],))[0]
    self.assertTrue((self.settings.attachments_path / rel).is_file())

    # Clear per-file backoff, re-upload from part 1 -> checked -> 1 day later -> moved & local copy deleted.
    self.app._clear_file_backoff(sha)
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (sha,))[0], 'checked')
    self.clock.advance(86401)
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (sha,))[0], 'moved')
    self.assertFalse((self.settings.attachments_path / rel).exists())

    # Claude Rule 3b: a file whose server copy fails SHA-256 gets per-file backoff and does NOT block the next file!
    bad_data = MP4 + os.urandom(140 * 1024)
    good_data = MP4 + os.urandom(140 * 1024)
    a_bad = self.upload_large(bad_data, 'corrupt.mp4', cid=cid)
    a_good = self.upload_large(good_data, 'healthy.mp4', cid=cid)
    self.send_att(cid, [a_bad['id'], a_good['id']])
    bad_rel = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a_bad['id'],))[0]
    (self.settings.attachments_path / bad_rel).write_bytes(b'corrupted' + bad_data[9:])
    self.assertTrue(self.app.external_store_worker_step())
    self.assertIsNone(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (a_bad['sha256'],)))
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (a_good['sha256'],))[0], 'checked')

  def test_part_disappears_between_step_iii_and_iv(self):
    """Claude Rule 3a: if part 2 disappears between PUT (iii) and full verify (iv), resets to parts_done=2."""
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(320 * 1024 - len(MP4))  # 3 parts
    att = self.upload_large(data, 'three.mp4', cid=cid)
    self.send_att(cid, [att['id']])
    sha = att['sha256']
    obj = external_store.object_name(store['folder_id'], sha)

    # Intercept first GET of /0002 to simulate it missing right after PUTs finished.
    hit = [False]
    def vanish_once(method, path, _headers):
      if method == 'GET' and path.endswith(f'/{obj}/0002') and not hit[0]:
        hit[0] = True
        return 404
      return None
    self.dav.force_status = vanish_once
    self.assertTrue(self.app.external_store_worker_step())
    self.dav.force_status = None
    rrow = self.app.db.one('SELECT state, parts_done FROM remote_files WHERE sha256=?', (sha,))
    self.assertEqual((rrow['state'], rrow['parts_done']), ('copying', 2))

  def test_same_file_twice_unsent_and_reupload_in_moved_and_lost_states_rule_5(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(200 * 1024 - len(MP4))
    a_sent = self.upload_large(data, 'dup.mp4', cid=cid)
    a_unsent = self.upload_large(data, 'draft.mp4', cid=cid)
    self.send_att(cid, [a_sent['id']])

    # Move a_sent -> 'moved': a_sent leaves disk, a_unsent STAYS on disk!
    self.assertTrue(self.app.external_store_worker_step())
    self.clock.advance(86401)
    self.assertTrue(self.app.external_store_worker_step())
    rel_sent = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a_sent['id'],))[0]
    rel_unsent = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a_unsent['id'],))[0]
    self.assertFalse((self.settings.attachments_path / rel_sent).exists())
    self.assertTrue((self.settings.attachments_path / rel_unsent).is_file())

    # Now corrupt the remote copy on WebDAV and send the SAME file again (a_unsent -> sent)!
    # Claude Rule 5: FIRST give a_sent its own local copy so old card stays open, THEN reset row to 'copying'!
    obj = external_store.object_name(store['folder_id'], a_sent['sha256'])
    (self.dav_dir / 'lyra' / obj / '0000').write_bytes(b'\x00' * (128 * 1024))
    self.send_att(cid, [a_unsent['id']])
    self.assertTrue(self.app.external_store_worker_step())
    # Row is back to 'copying', AND old attachment a_sent has its own local copy immediately!
    self.assertEqual(self.app.db.one('SELECT state, parts_done FROM remote_files WHERE sha256=?', (a_sent['sha256'],))[:], ('copying', 0))
    self.assertTrue((self.settings.attachments_path / rel_sent).is_file())
    st, body, _ = self.raw_get(self.owner, a_sent['url'])
    self.assertEqual((st, body), (200, data))

    # Now test "sent again while 'lost'" EVEN WITH NO STORAGE CONNECTED (Claude Smaller Point 3)!
    with self.app.db.tx() as c:
      c.execute("UPDATE remote_files SET state='lost' WHERE sha256=?", (a_sent['sha256'],))
      c.execute('DELETE FROM external_store')
    (self.settings.attachments_path / rel_sent).unlink(missing_ok=True)
    (self.settings.attachments_path / rel_unsent).unlink(missing_ok=True)
    self.assertEqual(self.raw_get(self.owner, a_sent['url'])[0], 410)

    a_again = self.upload_large(data, 'reborn.mp4', cid=cid)
    self.send_att(cid, [a_again['id']])
    # Old cards work again AND 'lost' row is gone!
    self.assertIsNone(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (a_sent['sha256'],)))
    self.assertEqual(self.raw_get(self.owner, a_sent['url'])[:2], (200, data))
    self.assertEqual(self.raw_get(self.owner, a_unsent['url'])[:2], (200, data))

  def test_unmounted_folder_writes_nothing_and_carries_on_and_delete_sweep(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(180 * 1024 - len(MP4))
    att = self.move_to_remote(cid, data)
    obj = external_store.object_name(store['folder_id'], att['sha256'])
    self.assertTrue((self.dav_dir / 'lyra' / obj).is_dir())

    # Remove the attachment -> hourly sweep queues store_deletes.
    st, _ = self.owner.call('DELETE', f'/api/v1/attachments/{att["id"]}')
    self.assertEqual(st, 200)
    self.clock.advance(3601)

    # Unmount disk before delete runs -> nothing written/deleted/forgotten!
    self.dav.empty_folder = True
    self.dav.clear_requests()
    self.assertFalse(self.app.external_store_worker_step())
    self.assertEqual(self.dav.unmounted_writes, [])
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes WHERE object_name=?', (obj,))[0], 1)
    self.assertEqual(self.app.external_store_view()['status'], 'offline')
    self.assertEqual(self.app.external_store_view()['offline_reason'], 'marker_missing')

    # Mount disk again -> 60 s probe recovers automatically and executes DELETE!
    self.dav.empty_folder = False
    self.app._ext_last_offline_probe_mono = 0.0
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 0)
    self.assertFalse((self.dav_dir / 'lyra' / obj).exists())
    self.assertEqual(self.app.external_store_view()['status'], 'connected')

  def test_bring_files_back_survives_restart_and_daniela_removal_race(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    d1 = MP4 + os.urandom(180 * 1024 - len(MP4))
    d2 = MP4 + os.urandom(180 * 1024 - len(MP4))
    a1 = self.move_to_remote(cid, d1, 'one.mp4')
    a2 = self.move_to_remote(cid, d2, 'two.mp4')

    st, res = self.owner.call('POST', '/api/v1/admin/external-store/return', {})
    self.assertEqual((st, res['status']), (200, 'returning'))

    # Bring first file back (simulate crash/restart before second file by only calling 1 step).
    self.assertTrue(self.app.external_store_worker_step())
    self.assertEqual(self.app.db.one("SELECT count(*) FROM remote_files WHERE state != 'lost'")[0], 1)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 1)

    # On second file, remove a2 while download is in flight (Daniela's rule: no orphan .bin left!).
    rem_sha = self.app.db.one("SELECT sha256 FROM remote_files WHERE state != 'lost'")[0]
    rem_att = a1 if a1['sha256'] == rem_sha else a2
    real_dl = self.app._download_verified_to_path
    def dl_then_remove(st_row, rrow, dst, aid):
      ok = real_dl(st_row, rrow, dst, aid)
      return ok
    # Remove attachment right before os.replace finishes by intercepting os.replace once.
    real_replace = os.replace
    triggered = [False]
    def race_replace(src, dst):
      real_replace(src, dst)
      if not triggered[0] and str(dst).endswith('.bin'):
        triggered[0] = True
        with self.app.db.tx() as c:
          c.execute('UPDATE attachments SET removed_at=?, removed_by=1 WHERE id=?', (self.app.now(), rem_att['id']))
    with mock.patch.object(external_store.os, 'replace', race_replace):
      self.assertTrue(self.app.external_store_worker_step())
    rel_rem = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (rem_att['id'],))[0]
    self.assertFalse((self.settings.attachments_path / rel_rem).exists())
    # Mode automatically switches to 'paused' once all files returned!
    self.assertEqual(self.app._store_row()['mode'], 'paused')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 2)

  def test_two_servers_writer_conflict_stops_writes_but_keeps_reads(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    d1 = MP4 + os.urandom(180 * 1024 - len(MP4))
    a1 = self.move_to_remote(cid, d1, 'first.mp4')

    # Second server writes a new writer into lyra-store.json!
    marker = self.dav_dir / 'lyra' / external_store.MARKER_NAME
    marker.write_bytes(external_store.build_marker(store['folder_id'], secrets.token_hex(16), part_bytes=128 * 1024))

    # New file queued: old server detects different writer, sets problem='writer', stops moving...
    d2 = MP4 + os.urandom(180 * 1024 - len(MP4))
    a2 = self.upload_large(d2, 'second.mp4', cid=cid)
    self.send_att(cid, [a2['id']])
    self.app.external_store_worker_step()
    self.assertEqual(self.app._store_row()['problem'], 'writer')
    self.assertIsNone(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (a2['sha256'],)))
    # ...while reading already-moved file STILL WORKS!
    st, body, _ = self.raw_get(self.owner, a1['url'])
    self.assertEqual((st, body), (200, d1))

  def test_monthly_readback_repairs_from_backup_or_marks_damaged(self):
    store = self.connect_store(move_over_bytes=1024)
    _pid, cid = self.make_chat()
    d1 = MP4 + os.urandom(180 * 1024 - len(MP4))
    a1 = self.move_to_remote(cid, d1, 'rb.mp4')
    obj = external_store.object_name(store['folder_id'], a1['sha256'])

    # Corrupt part 0 on WebDAV, place valid backup copy -> monthly read-back repairs it!
    (self.dav_dir / 'lyra' / obj / '0000').write_bytes(b'\xAA' * (128 * 1024))
    bk = self.data / 'backups' / 'files' / a1['sha256'][:2] / a1['sha256']
    bk.parent.mkdir(parents=True, exist_ok=True)
    bk.write_bytes(d1)
    self.assertTrue(self.app.external_store_worker_step())
    rrow = self.app.db.one('SELECT read_back_at, damaged_at FROM remote_files WHERE sha256=?', (a1['sha256'],))
    self.assertIsNotNone(rrow['read_back_at'])
    self.assertIsNone(rrow['damaged_at'])
    self.assertEqual((self.dav_dir / 'lyra' / obj / '0000').read_bytes(), d1[:128 * 1024])

    # Remove backup copy, advance 31 days, corrupt part 0 again -> marks damaged_at!
    bk.unlink()
    self.clock.advance(31 * 86400)
    (self.dav_dir / 'lyra' / obj / '0000').write_bytes(b'\xBB' * (128 * 1024))
    self.assertTrue(self.app.external_store_worker_step())
    self.assertIsNotNone(self.app.db.one('SELECT damaged_at FROM remote_files WHERE sha256=?', (a1['sha256'],))[0])


# =============================================================================
# 2. Streaming reads, cache, paused players, lockout protection, privacy
# =============================================================================

class StreamingCacheAndLockoutTests(Step2Base):
  def test_step1_download_parity_cache_backup_fallback_and_midstream_reconnect(self):
    store = self.connect_store(move_over_bytes=1024, cache_bytes=10 * 1024 * 1024)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(300 * 1024 - len(MP4))  # 3 parts, 5 blocks
    att = self.move_to_remote(cid, data, 'talk.mp4')
    n = len(data)

    # Full GET 200 + headers match Step 1.
    st, body, h = self.raw_get(self.owner, att['url'])
    self.assertEqual((st, body, h['Content-Type'], h['Accept-Ranges'], h['X-Accel-Buffering']),
                     (200, data, 'video/mp4', 'bytes', 'no'))
    etag = h['ETag']

    # Second GET hits cache with ZERO WebDAV requests!
    self.dav.clear_requests()
    st, body, _ = self.raw_get(self.owner, att['url'])
    self.assertEqual((st, body), (200, data))
    self.assertEqual(self.dav.requests, [])
    # Cache permissions: 0700 dir, 0600 file.
    cdir = self.data / 'cache' / 'external' / att['sha256']
    self.assertEqual(os.stat(cdir).st_mode & 0o777, 0o700)
    self.assertEqual(os.stat(cdir / '0').st_mode & 0o777, 0o600)

    # Corrupt cache block 0 -> automatically deleted and refetched from WebDAV!
    (cdir / '0').write_bytes(b'X' * (64 * 1024))
    st, body, _ = self.raw_get(self.owner, att['url'], {'Range': 'bytes=0-99'})
    self.assertEqual((st, body), (206, data[:100]))
    self.assertEqual(len(self.dav.requests), 1)

    # Cross-part range, tail range, 416, 304, If-Range!
    self.app._clear_external_cache()
    st, body, h = self.raw_get(self.owner, att['url'], {'Range': f'bytes={128 * 1024 - 10}-{128 * 1024 + 9}'})
    self.assertEqual((st, body, h['Content-Range']), (206, data[128 * 1024 - 10:128 * 1024 + 10],
                                                       f'bytes {128 * 1024 - 10}-{128 * 1024 + 9}/{n}'))
    self.assertEqual(self.raw_get(self.owner, att['url'], {'Range': f'bytes={n}-'})[0], 416)
    self.assertEqual(self.raw_get(self.owner, att['url'], {'If-None-Match': etag})[0], 304)
    self.assertEqual(self.raw_get(self.owner, att['url'], {'Range': 'bytes=0-9', 'If-Range': etag})[0], 206)
    self.assertEqual(self.raw_get(self.owner, att['url'], {'Range': 'bytes=0-9', 'If-Range': '"other"'})[:2], (200, data))

    # Mid-stream cut_off after block 0 -> reconnects ONCE at block 1 and completes!
    self.app._clear_external_cache()
    cut_once = [True]
    def cut_first(method, path):
      if method == 'GET' and path.endswith('/0000') and cut_once[0]:
        cut_once[0] = False
        return 70 * 1024  # sends full block 0 (64 KiB), cuts off mid-block 1!
      return None
    self.dav.cut_off = cut_first
    st, body, _ = self.raw_get(self.owner, att['url'])
    self.dav.cut_off = None
    self.assertEqual((st, body), (200, data))

    # Corrupt byte from WebDAV twice -> 502 attachment_damaged BEFORE headers sent!
    self.app._clear_external_cache()
    self.dav.wrong_byte = True
    st, raw, _ = self.raw_get(self.owner, att['url'])
    self.dav.wrong_byte = False
    self.assertEqual((st, json.loads(raw)['error']), (502, 'attachment_damaged'))

    # Full disk / OSError on cache write NEVER stops a read!
    self.app._clear_external_cache()
    with mock.patch.object(external_store.os, 'open', side_effect=OSError('no space')):
      st, body, _ = self.raw_get(self.owner, att['url'])
    self.assertEqual((st, body), (200, data))

    # Backup copy fallback: even when storage is offline, verified backup copy serves 200 and message is NOT 'away'!
    self.app._clear_external_cache()
    bk = self.data / 'backups' / 'files' / att['sha256'][:2] / att['sha256']
    bk.parent.mkdir(parents=True, exist_ok=True)
    bk.write_bytes(data)
    self.app._mark_down('unreachable')
    st, msgs = self.owner.call('GET', f'/api/v1/conversations/{cid}/messages')
    self.assertEqual(st, 200)
    self.assertNotIn('away', msgs['messages'][-1]['attachments'][0])
    st, body, _ = self.raw_get(self.owner, att['url'])
    self.assertEqual((st, body), (200, data))
    bk.unlink()
    # Without backup copy while offline, message view DOES get away=True!
    st, msgs = self.owner.call('GET', f'/api/v1/conversations/{cid}/messages')
    self.assertTrue(msgs['messages'][-1]['attachments'][0].get('away'))

  def test_15_readers_password_change_fewer_than_5_wrong_signins_and_rule_2b_single_file_401(self):
    store = self.connect_store(move_over_bytes=1024, cache_bytes=0)
    _pid, cid = self.make_chat()
    d1 = MP4 + os.urandom(140 * 1024 - len(MP4))
    d2 = MP4 + os.urandom(140 * 1024 - len(MP4))
    a1 = self.move_to_remote(cid, d1, 'f1.mp4')
    a2 = self.move_to_remote(cid, d2, 'f2.mp4')

    # Claude Rule 2b: password is RIGHT, ONLY a1 returns 401 -> ONLY a1 fails (502), a2 succeeds, store stays connected!
    obj1 = external_store.object_name(store['folder_id'], a1['sha256'])
    self.dav.force_status = {('GET', f'/{obj1}/'): 401}
    st1, body1, _ = self.raw_get(self.owner, a1['url'])
    st2, body2, _ = self.raw_get(self.owner, a2['url'])
    self.dav.force_status = None
    self.assertEqual((st1, json.loads(body1)['error']), (502, 'attachment_damaged'))
    self.assertEqual((st2, body2), (200, d2))
    self.assertEqual(self.app.external_store_view()['status'], 'connected')

    # Claude Rule 2a: 500 on one file while marker is 200 -> only that file fails; 500 on marker -> Offline!
    self.dav.force_status = {('GET', f'/{obj1}/'): 500}
    self.assertEqual(self.raw_get(self.owner, a1['url'])[0], 503)
    self.assertEqual(self.app.external_store_view()['status'], 'connected')
    self.dav.force_status = {('GET', ''): 500}
    self.assertEqual(self.raw_get(self.owner, a1['url'])[0], 503)
    self.assertEqual(self.app.external_store_view()['status'], 'offline')
    self.dav.force_status = None
    with self.app._ext_state_lock:
      self.app._ext_down_until = 0.0
      self.app._ext_offline_reason = ''

    # Now change the WebDAV password and fire 15 concurrent readers right after a proven read!
    # MUST send strictly < 5 wrong sign-ins (max 3 readers -> 3 wrong sign-ins)!
    self.dav.openlist_lockout = True
    self.dav.lockout_limit = 5
    self.assertEqual(self.raw_get(self.owner, a2['url'])[0], 200)  # auth is now proven!
    self.dav.password = 'changed-password'
    self.dav.clear_requests()

    self.app._ext_reader_slot_wait_sec = 5.0
    barrier = threading.Barrier(15)
    results = []
    # Use 15 distinct principal IDs so per-person cap (4) doesn't mask concurrency.
    def reader_task(idx):
      barrier.wait()
      try:
        with self.app._reader_storage_slot(1000 + idx):
          self.app._ext_open(self.app._store_row(), 'GET', f'{obj1}/0000', byte_range=(0, 65535), is_worker=False)
        results.append('ok')
      except (webdav.WebDavError, Exception) as exc:
        results.append(getattr(exc, 'reason', type(exc).__name__))
    threads = [threading.Thread(target=reader_task, args=(i,)) for i in range(15)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(timeout=15)

    wrong_signins = [r for r in self.dav.requests if r['status'] == 401]
    self.assertGreaterEqual(len(wrong_signins), 1)
    self.assertLess(len(wrong_signins), 5, f'too many wrong sign-ins: {len(wrong_signins)}')
    self.assertEqual(len([r for r in self.dav.requests if r['status'] == 429]), 0)
    self.assertEqual(self.app.external_store_view()['offline_reason'], 'auth_retry')

    # Advance 10 minutes -> worker retries ONCE -> fails 401 -> escalates to Needs you ('password')!
    self.clock.advance(601)
    self.app.external_store_worker_step()
    self.assertEqual(self.app._store_row()['problem'], 'password')
    self.assertEqual(self.app.external_store_view()['status'], 'needs_you')

  def test_single_missing_file_isolated_and_guest_agent_privacy(self):
    store = self.connect_store(move_over_bytes=1024, cache_bytes=0)
    pid, cid = self.make_chat()
    d1 = MP4 + os.urandom(140 * 1024 - len(MP4))
    d2 = MP4 + os.urandom(140 * 1024 - len(MP4))
    a1 = self.move_to_remote(cid, d1, 'gone.mp4')
    a2 = self.move_to_remote(cid, d2, 'ok.mp4')

    # Create an agent in this project to verify zero host/path/storage words leak to non-Owners!
    st, inv = self.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'Viewer', 'handle': 'viewer'})
    ag = Client(self.base, origin=None)
    st, j = ag.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'ck-viewer-0123456789abcdef',
      'handle': 'viewer', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
    })
    ag.token = j['token']
    st_m, _ = self.owner.call('PATCH', f'/api/v1/projects/{pid}', {'member_ids': [j['principal']['id']]})
    self.assertEqual(st_m, 200)

    # Delete ONLY a1 on WebDAV while marker stays present -> a1 returns 502, a2 still returns 200!
    obj1 = external_store.object_name(store['folder_id'], a1['sha256'])
    shutil.rmtree(self.dav_dir / 'lyra' / obj1)
    st_o, body_o, _ = self.raw_get(self.owner, a1['url'])
    st_a, body_a, _ = self.raw_get(ag, a1['url'])
    self.assertEqual(st_o, 502)
    self.assertEqual((st_o, body_o), (st_a, body_a))
    for forbidden in ('storage', 'external', 'webdav', '127.0.0.1', '/lyra/'):
      self.assertNotIn(forbidden, body_a.decode('utf-8').lower())
    self.assertEqual(self.raw_get(ag, a2['url'])[:2], (200, d2))

    # ?metadata=1 reflects 502 for missing a1 and 200 for healthy a2, and 503 when offline (zero storage words!).
    self.assertEqual(self.raw_get(ag, a1['url'] + '?metadata=1')[0], 502)
    self.assertEqual(self.raw_get(ag, a2['url'] + '?metadata=1')[0], 200)
    self.app._mark_down('unreachable')
    st_m, body_m, _ = self.raw_get(ag, a2['url'] + '?metadata=1')
    self.assertEqual(st_m, 503)
    for forbidden in ('storage', 'external', 'webdav', '127.0.0.1', '/lyra/'):
      self.assertNotIn(forbidden, body_m.decode('utf-8').lower())

  def test_15_paused_players_release_connections_for_new_reader(self):
    """Spec 3.6: 15 paused players stall and release their WebDAV connections & slots; a 16th reader succeeds."""
    self.connect_store(move_over_bytes=1024, cache_bytes=0)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(384 * 1024 - len(MP4))  # 6 blocks
    att = self.move_to_remote(cid, data, 'movie.mp4')
    self.app._ext_client_stall_sec = 0.15
    self.app._ext_reader_slot_wait_sec = 5.0

    # Simulate 15 paused players occupying all 15 reader slots by stalling on _write_to_client_with_stall_release.
    unpause = threading.Event()
    stalled_count = [0]
    stalled_lock = threading.Lock()
    all_released = threading.Event()

    class StallingSock:
      def __init__(self):
        self.t = None
        self.first = True
      def gettimeout(self):
        return self.t
      def settimeout(self, val):
        self.t = val
      def send(self, buf):
        if self.first:
          self.first = False
          raise socket.timeout('paused browser')
        unpause.wait(5.0)
        return len(buf)

    class FakeWFile:
      def flush(self):
        pass
      def write(self, _b):
        pass

    rrow = self.app.db.one('SELECT * FROM remote_files WHERE sha256=?', (att['sha256'],))
    store = self.app._store_row()
    row = self.app.db.one('SELECT * FROM attachments WHERE id=?', (att['id'],))

    def paused_reader(idx):
      fake_h = type('H', (), {'connection': StallingSock(), 'wfile': FakeWFile(), 'close_connection': False})()
      fake_ctx = type('C', (), {'h': fake_h, 'principal': {'id': 2000 + idx}})()
      def note_stall_orig(h, d, on_stall):
        def wrapped_on_stall():
          on_stall()
          with stalled_lock:
            stalled_count[0] += 1
            if stalled_count[0] == 15:
              all_released.set()
        return external_store.ExternalStoreMixin._write_to_client_with_stall_release(self.app, h, d, wrapped_on_stall)
      with mock.patch.object(self.app, '_write_to_client_with_stall_release', side_effect=note_stall_orig):
        self.app.stream_external_file(fake_ctx, row, 0, len(data) - 1, lambda: None, lambda: None, 30.0)

    threads = [threading.Thread(target=paused_reader, args=(i,), daemon=True) for i in range(15)]
    for t in threads:
      t.start()
    self.assertTrue(all_released.wait(10.0), f'only {stalled_count[0]} released')
    self.assertEqual(self.app._ext_readers_active, 0)

    # 16th reader opens immediately and gets the full verified file!
    st, body, _ = self.raw_get(self.owner, att['url'])
    self.assertEqual((st, body), (200, data))

    unpause.set()
    for t in threads:
      t.join(timeout=5)

  def test_access_revoked_mid_external_stream_cuts_off(self):
    self.connect_store(move_over_bytes=1024, cache_bytes=0)
    pid, cid = self.make_chat()
    data = MP4 + os.urandom(384 * 1024 - len(MP4))  # 6 blocks of 64 KiB
    att = self.move_to_remote(cid, data, 'secret.mp4')

    st, inv = self.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'CutMe', 'handle': 'cutme'})
    ag = Client(self.base, origin=None)
    st, j = ag.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'ck-cutme-0123456789abcdef',
      'handle': 'cutme', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
    })
    ag.token = j['token']
    ag_pid = j['principal']['id']
    st_m, _ = self.owner.call('PATCH', f'/api/v1/projects/{pid}', {'member_ids': [ag_pid]})
    self.assertEqual(st_m, 200)

    revoked = [False]
    real_recheck = web._recheck_download
    def revoke_on_first(*args):
      if not revoked[0]:
        revoked[0] = True
        self.app.revoke(ag_pid)
      return real_recheck(*args)

    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
    with mock.patch.object(web, 'STREAM_RECHECK_SEC', 0), mock.patch.object(web, '_recheck_download', revoke_on_first):
      conn.request('GET', att['url'], headers={'Authorization': f'Bearer {ag.token}'})
      res = conn.getresponse()
      try:
        got = len(res.read())
      except http.client.IncompleteRead as exc:
        got = len(exc.partial)
    conn.close()
    self.assertEqual(res.status, 200)
    self.assertLess(got, len(data))

  def test_429_escalation_1_min_then_6_min_and_slot_wait_not_tripped_by_3_turns(self):
    store = self.connect_store(move_over_bytes=1024, cache_bytes=0)
    _pid, cid = self.make_chat()
    data = MP4 + os.urandom(140 * 1024 - len(MP4))
    att = self.move_to_remote(cid, data, 'turns.mp4')
    obj = external_store.object_name(store['folder_id'], att['sha256'])

    # Smaller Point 1: 15 concurrent readers with slow headers (0.12 s each -> 5 batches of 3 = ~0.6 s total)
    # and short slot wait (0.2 s) MUST ALL SUCCEED because header-turn waiting does not count toward slot wait!
    self.app._ext_reader_slot_wait_sec = 0.2
    self.assertEqual(self.raw_get(self.owner, att['url'])[0], 200)  # prove auth
    real_open = webdav.open_request
    def slow_open(*a, **kw):
      time.sleep(0.12)
      return real_open(*a, **kw)
    barrier = threading.Barrier(15)
    statuses = []
    def one_reader(idx):
      barrier.wait()
      with self.app._reader_storage_slot(3000 + idx):
        s = self.app._ext_open(self.app._store_row(), 'GET', f'{obj}/0000', byte_range=(0, 65535), is_worker=False)
        with s:
          statuses.append(s.status)
    with mock.patch.object(webdav, 'open_request', side_effect=slow_open):
      ts = [threading.Thread(target=one_reader, args=(i,)) for i in range(15)]
      for t in ts:
        t.start()
      for t in ts:
        t.join(timeout=15)
    self.assertEqual(statuses, [206] * 15)

    # Smaller Point 2: 429 waits 1 min first consecutive time, then 6 min, and caps Retry-After at 1 hour.
    t0 = self.clock()
    u1 = self.app._record_rate_limit(None)
    self.assertAlmostEqual(u1 - t0, 60.0, delta=0.5)
    u2 = self.app._record_rate_limit(None)
    self.assertAlmostEqual(u2 - t0, 360.0, delta=0.5)
    u3 = self.app._record_rate_limit(7200)  # capped at 1 hour
    self.assertAlmostEqual(u3 - t0, 3600.0, delta=0.5)


if __name__ == '__main__':
  unittest.main()
