"""Task #465 step 1: large files over HTTP. Upload in parts, streamed downloads, removal and the guards around them."""

import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_guest_federation_b1 import _GuestFederationBase, TRUSTED_HOME
from test_mcp_task253 import PNG
from test_server import Client, ServerCase
from lyra_server import attachments, config, large_files, web
from lyra_server.large_files import PART_BYTES, clean_name, move_file, parse_range, stored_type

MIB = 1024 * 1024
MP4 = b'\x00\x00\x00\x18ftypmp42' + bytes(16)
HTML = b'<!doctype html><script>alert(1)</script>'
UPLOADS = 'attachments/uploads'


class NameTypeAndRangeTests(unittest.TestCase):
  def test_the_name_and_the_first_bytes_must_agree(self):
    for name, head, mime in [
      ('a.mp4', MP4, 'video/mp4'), ('A.MP4', MP4, 'video/mp4'), ('a.m4a', MP4, 'audio/mp4'),
      ('a.mov', b'\0\0\0\x08wide', 'video/quicktime'), ('a.webm', b'\x1aE\xdf\xa3', 'video/webm'),
      ('a.mp3', b'ID3\x04', 'audio/mpeg'), ('a.mp3', b'\xff\xfb\x90', 'audio/mpeg'), ('a.wav', b'RIFF\0\0\0\0WAVEfmt ', 'audio/wav'),
      ('a.ogg', b'OggS', 'audio/ogg'), ('a.flac', b'fLaC', 'audio/flac'), ('a.pdf', b'%PDF-1.7', 'application/pdf'),
    ]:
      self.assertEqual(stored_type(name, head), mime, name)
    for name, head in [('a.mp4', HTML), ('a.pdf', HTML), ('a.mp3', b'\xff'), ('a.wav', b'RIFF\0\0\0\0WEBP'), ('a.html', HTML),
                       ('a.svg', b'<svg'), ('a.h5', b'\x89HDF\r\n\x1a\n'), ('a.png', b'\x89PNG\r\n\x1a\n'), ('mp4', MP4), ('a.zip', b'PK'),
                       ('a.mp4', b''), ('a.mp3', b'')]:
      self.assertEqual(stored_type(name, head), 'application/octet-stream', name)

  def test_names_keep_their_extension_and_lose_everything_else(self):
    for raw, clean in [
      ('talk.mp4', 'talk.mp4'), ('../../etc/pass wd.zip', 'pass wd.zip'), ('C:\\Users\\x\\set.h5', 'set.h5'),
      ('實驗 100%.mp4', '實驗 100_.mp4'), ('a\nb"<>.pdf', 'a_b___.pdf'), ('\u202efdp.exe', '_fdp.exe'), ('...', 'file'), ('/', 'file'),
      ('x' * 200 + '.mp4', 'x' * 116 + '.mp4'), ('.hidden', 'hidden'), ('noext', 'noext'), ('a.' + 'e' * 200, 'a.' + 'e' * 118),
      ('Re\u0301sume\u0301.pdf', 'R\u00e9sum\u00e9.pdf'), ('தமிழ் பாடம்.zip',) * 2, ('हिन्दी.h5',) * 2, ('ไฟล์ที่หนึ่ง.mp4',) * 2,
    ]:
      self.assertEqual(clean_name(raw), clean, raw)

  def test_ranges(self):
    for header, want in [
      ('bytes=0-', (0, 99)), ('bytes=0-0', (0, 0)), ('bytes=90-200', (90, 99)), ('bytes=-10', (90, 99)), ('bytes=-500', (0, 99)),
      ('Bytes = 5 - 9', (5, 9)), ('bytes=100-', False), ('bytes=-0', False), ('bytes=0-1,5-6', None), ('bytes=9-5', None),
      ('items=0-5', None), ('bytes=-', None), ('bytes=a-b', None), ('bytes=' + '9' * 30 + '-', None), ('', None), (None, None),
    ]:
      self.assertEqual(parse_range(header, 100), want, header)

  def test_settings_are_checked(self):
    good = {'LYRA_DATA_DIR': '/nonexistent'}
    loaded = config.validate(config.load(env=good))
    self.assertEqual((loaded.max_large_file_bytes, loaded.upload_ttl_sec, loaded.storage_reserve_gb, loaded.backup_release_keep),
                     (2 * 1024 * MIB, 7200, 2.0, 10))
    for key, value in [('LYRA_MAX_LARGE_FILE_BYTES', '-1'), ('LYRA_UPLOAD_TTL_SEC', '5'), ('LYRA_STORAGE_RESERVE_GB', '-1'),
                       ('LYRA_BACKUP_RELEASE_KEEP', '-1')]:
      with self.assertRaises(Exception, msg=key):
        config.validate(config.load(env={**good, key: value}))


class LargeFileCase(ServerCase):
  """Parts of 1 KB keep the tests small. The size itself is only a constant."""

  overrides = {'LYRA_STORAGE_RESERVE_GB': '0'}

  def setUp(self):
    self.o = self.owner()
    self.data = MP4 + os.urandom(4000)

  def tearDown(self):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM attachment_uploads')
    self.app.sweep_uploads()
    self.assertEqual(self.parts, [])

  def raw(self, client, method, path, body=None, headers=None):
    st, res = client.call(method, '/api/v1/' + path, body, headers)
    return st, res

  def start(self, client, name='talk.mp4', size=None, expected=201, **extra):
    st, res = self.raw(client, 'POST', UPLOADS, {'filename': name, 'size_bytes': len(self.data) if size is None else size, **extra})
    self.assertEqual(st, expected, res)
    return res['upload'] if expected == 201 else res

  def put(self, client, uid, offset, data, expected=200):
    st, res = self.raw(client, 'PUT', f'{UPLOADS}/{uid}?offset={offset}', data, {'Content-Type': 'application/octet-stream'})
    self.assertEqual(st, expected, res)
    return res

  def upload(self, client, data=None, name='talk.mp4', step=1000, **extra):
    data = self.data if data is None else data
    up = self.start(client, name, len(data), **extra)
    for at in range(0, len(data), step):
      res = self.put(client, up['id'], at, data[at:at + step])
    return res['attachment']

  def send(self, client, to, ids, expected=200):
    st, res = self.raw(client, 'POST', 'messages', {'to': to, 'attachment_ids': ids, 'client_msg_id': os.urandom(8).hex()})
    self.assertEqual(st, expected, res)
    return res['message'] if expected == 200 else res

  def path(self, aid):
    return self.settings.attachments_path / self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (aid,))[0]

  @property
  def parts(self):
    folder = self.settings.data_path / 'incoming'
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# =============================================================================
# Uploads
# =============================================================================

class UploadTests(LargeFileCase):
  def test_a_file_in_parts_becomes_an_attachment(self):
    up = self.start(self.o, '../talk 1.mp4')
    self.assertEqual({k: up[k] for k in ('filename', 'size_bytes', 'received_bytes', 'part_bytes')},
                     {'filename': 'talk 1.mp4', 'size_bytes': len(self.data), 'received_bytes': 0, 'part_bytes': 8 * MIB})
    self.assertEqual(self.put(self.o, up['id'], 0, self.data[:1500])['upload']['received_bytes'], 1500)
    self.assertEqual(self.parts, [up['id'] + '.part'])
    if os.name == 'posix':
      self.assertEqual((self.settings.data_path / 'incoming' / self.parts[0]).stat().st_mode & 0o777, 0o600)
    att = self.put(self.o, up['id'], 1500, self.data[1500:])['attachment']
    self.assertEqual((att['kind'], att['available'], att['mime_type'], att['size_bytes'], att['sha256'], att['filename']),
                     ('file', True, 'video/mp4', len(self.data), hashlib.sha256(self.data).hexdigest(), 'talk 1.mp4'))
    self.assertEqual((self.parts, self.app.db.one('SELECT count(*) FROM attachment_uploads')[0]), ([], 0))
    self.assertRegex(self.path(att['id']).name, r'^[0-9a-f]{48}\.bin$')
    self.assertEqual(self.o.call('GET', att['url']), (200, self.data))
    # The answer to the last part can get lost: asking again, in any way, names the same attachment.
    for res in (self.put(self.o, up['id'], 1500, self.data[1500:]), self.api(self.o, 'GET', f'{UPLOADS}/{up["id"]}')):
      self.assertEqual(res['attachment']['id'], att['id'])

  def test_continues_after_a_lost_answer_a_restart_and_lost_bytes(self):
    up = self.start(self.o)
    self.put(self.o, up['id'], 0, self.data[:1000])
    for offset in (0, 500, 2000):
      self.assertEqual(self.put(self.o, up['id'], offset, b'x' * 10, 409),
                       {'error': 'upload_offset', 'message': 'continue from received_bytes', 'received_bytes': 1000})
    self.assertEqual(self.put(self.o, up['id'], 1000, b'', 422)['error'], 'empty_part')
    self.assertEqual(self.put(self.o, up['id'], 1000, bytes(len(self.data)), 422)['error'], 'upload_too_long')
    self.assertEqual(self.raw(self.o, 'PUT', f'{UPLOADS}/{up["id"]}?offset=-1', b'x')[1]['error'], 'bad_offset')
    # A restart forgets the hash so far, and a cut-off write leaves bytes the row does not count.
    self.app._upload_hashes.clear()
    part = self.settings.data_path / 'incoming' / f'{up["id"]}.part'
    with open(part, 'ab') as f:
      f.write(b'half a part')
    self.assertEqual(self.api(self.o, 'GET', f'{UPLOADS}/{up["id"]}')['upload']['received_bytes'], 1000)
    self.put(self.o, up['id'], 1000, self.data[1000:2000])
    # A power cut can also lose bytes the row does count.
    os.truncate(part, 700)
    self.app._upload_hashes.clear()
    self.assertEqual(self.put(self.o, up['id'], 2000, self.data[2000:], 409)['received_bytes'], 700)
    att = self.put(self.o, up['id'], 700, self.data[700:])['attachment']
    self.assertEqual(att['sha256'], hashlib.sha256(self.data).hexdigest())
    self.assertEqual(self.o.call('GET', att['url'])[1], self.data)

  def test_what_is_refused_before_the_first_byte(self):
    limit = self.settings.max_large_file_bytes
    for name, size, status, code in [
      ('a.mp4', 0, 422, 'empty_attachment'), ('a.mp4', -1, 422, 'bad_size'), ('a.mp4', '5', 422, 'bad_size'), ('a.mp4', True, 422, 'bad_size'),
      ('a.mp4', 1.5, 422, 'bad_size'), ('', 5, 422, 'bad_filename'), (None, 5, 422, 'bad_filename'), ('a.mp4', limit + 1, 413, 'attachment_too_large'),
      ('a.txt', 5, 415, 'unsupported_media_type'), ('a.PATCH', 5, 415, 'unsupported_media_type'), ('a.bundle', 5, 415, 'unsupported_media_type'),
    ]:
      st, res = self.raw(self.o, 'POST', UPLOADS, {'filename': name, 'size_bytes': size})
      self.assertEqual((st, res['error']), (status, code), (name, size))
    self.assertEqual(self.start(self.o, expected=422, conversation_id='1')['error'], 'bad_conversation')
    with mock.patch.object(self.settings, 'max_large_file_bytes', 0):
      self.assertEqual(self.start(self.o, expected=413)['error'], 'attachment_too_large')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM attachment_uploads')[0], 0)
    anonymous = Client(self.base)
    self.assertEqual(self.raw(anonymous, 'POST', UPLOADS, {'filename': 'a.mp4', 'size_bytes': 5})[0], 401)
    self.assertEqual(self.raw(self.o, 'PUT', f'{UPLOADS}/{"0" * 48}?offset=0', bytes(8))[0], 404)

  def test_uploads_are_private_limited_and_can_be_cancelled(self):
    a, b = self.agent(self.o, 'up-a'), self.agent(self.o, 'up-b')
    ups = [self.start(a) for _ in range(large_files.MAX_UNFINISHED)]
    self.assertEqual(self.start(a, expected=409)['error'], 'too_many_uploads')
    uid = ups[0]['id']
    self.put(a, uid, 0, self.data[:10])
    for other in (b, self.o):
      self.assertEqual(self.raw(other, 'GET', f'{UPLOADS}/{uid}')[0], 404)
      self.put(other, uid, 10, self.data[10:20], 404)
      self.assertEqual(self.api(other, 'DELETE', f'{UPLOADS}/{uid}'), {'cancelled': False})
    self.assertEqual(self.api(a, 'GET', f'{UPLOADS}/{uid}')['upload']['received_bytes'], 10)
    self.assertEqual(self.api(a, 'DELETE', f'{UPLOADS}/{uid}'), {'cancelled': True})
    self.assertEqual((self.parts, self.raw(a, 'GET', f'{UPLOADS}/{uid}')[0]), ([], 404))
    for up in ups[1:]:
      self.api(a, 'DELETE', f'{UPLOADS}/{up["id"]}')
    att = self.upload(a)
    self.assertEqual(self.raw(b, 'GET', att['url'][8:])[0], 403)          # not sent yet: only its uploader
    done = f'{UPLOADS}/{self.path(att["id"]).stem}'
    self.assertEqual([self.raw(who, 'GET', done)[0] for who in (a, b, self.o)], [200, 404, 404])
    self.assertEqual(self.send(self.o, a.pid, [att['id']], 403)['error'], 'attachment_forbidden')

  def test_a_chat_the_uploader_lost_stops_the_upload(self):
    up = self.start(self.o)
    refused = large_files.ApiError(403, 'attachment_forbidden', 'you are not in this conversation')
    with mock.patch.object(self.app, '_require_upload_chat', side_effect=refused):
      self.assertEqual(self.start(self.o, expected=403)['error'], 'attachment_forbidden')
      self.put(self.o, up['id'], 0, self.data, 403)
    self.assertEqual(self.app.db.one('SELECT count(*) FROM attachments WHERE storage_relpath LIKE ?', (f'%{up["id"]}%',))[0], 0)

  def test_room_counts_both_copies_other_uploads_and_the_reserve(self):
    def view(quota, total=1000, free=10 ** 9):
      return mock.patch.object(self.app, 'storage_view',
                               lambda: {'host_disk': {'free_bytes': free}, 'quota_bytes': quota, 'total_bytes': total})
    db = self.app.db
    owed = sum(r[0] for r in db.all('SELECT size_bytes FROM attachments WHERE removed_at IS NULL GROUP BY sha256'))
    with view(1000 + owed + 2 * 500):
      up = self.start(self.o, size=500)                                   # exactly enough for two copies
      self.assertEqual(self.start(self.o, size=1, expected=507)['error'], 'storage_full')      # the first file has room announced
      self.api(self.o, 'DELETE', f'{UPLOADS}/{up["id"]}')
      res = self.start(self.o, size=501, expected=507)
      self.assertEqual((res['error'], res['needed_bytes'], res['free_bytes']), ('storage_full', 1002, 1000))
    with view(10 ** 9, free=owed + 1000 + 3 * 1024 ** 3), mock.patch.object(self.settings, 'storage_reserve_gb', 3.0):
      self.start(self.o, size=501, expected=507)
      self.api(self.o, 'DELETE', f'{UPLOADS}/{self.start(self.o, size=500)["id"]}')

  def test_simultaneous_starts_do_not_share_the_last_room(self):
    people, got, real = [self.agent(self.o, f'room-{n}') for n in range(3)], [], self.app._require_room
    owed = sum(r[0] for r in self.app.db.all('SELECT size_bytes FROM attachments WHERE removed_at IS NULL GROUP BY sha256'))
    figures = {'host_disk': {'free_bytes': 10 ** 9}, 'quota_bytes': 1000 + owed + 2 * 500, 'total_bytes': 1000}

    def slow(size):
      real(size)
      time.sleep(0.05)                                                    # the others ask in the meantime
    with mock.patch.object(self.app, 'storage_view', lambda: figures), mock.patch.object(self.app, '_require_room', slow):
      threads = [threading.Thread(target=lambda c=c: got.append(self.raw(c, 'POST', UPLOADS, {'filename': 'a.h5', 'size_bytes': 500})[0]))
                 for c in people]
      for t in threads:
        t.start()
      for t in threads:
        t.join()
    self.assertEqual(sorted(got), [201, 507, 507])

  def test_a_part_over_the_limit_is_refused_before_it_is_read(self):
    a = self.agent(self.o, 'big-part')
    up = self.start(a, size=4 * PART_BYTES)
    conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
    conn.putrequest('PUT', f'/api/v1/{UPLOADS}/{up["id"]}?offset=0')
    for name, value in (('Authorization', f'Bearer {a.token}'), ('Content-Length', str(PART_BYTES + 1))):
      conn.putheader(name, value)
    conn.endheaders()                                                     # not one byte of the body is sent
    self.assertEqual(conn.getresponse().status, 413)
    conn.close()

  def test_a_full_disk_says_so_and_keeps_what_arrived(self):
    up = self.start(self.o)
    self.put(self.o, up['id'], 0, self.data[:1000])
    with mock.patch.object(large_files.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'full')):
      self.assertEqual(self.put(self.o, up['id'], 1000, self.data[1000:2000], 507)['error'], 'storage_full')
    self.assertEqual(self.put(self.o, up['id'], 1000, self.data[1000:])['attachment']['sha256'], hashlib.sha256(self.data).hexdigest())

  def test_a_failed_move_leaves_no_attachment_and_can_be_tried_again(self):
    up = self.start(self.o)
    for code, status in ((errno.EIO, 500), (errno.ENOSPC, 507)):
      with mock.patch.object(large_files, 'move_file', side_effect=OSError(code, 'broken')):
        self.put(self.o, up['id'], 0, self.data, status)
      self.assertEqual((self.parts, self.app.db.one('SELECT count(*) FROM attachments WHERE storage_relpath LIKE ?', (f'%{up["id"]}%',))[0]),
                       ([up['id'] + '.part'], 0))
      self.assertEqual(self.api(self.o, 'GET', f'{UPLOADS}/{up["id"]}')['upload']['received_bytes'], len(self.data))
    att = self.put(self.o, up['id'], 0, self.data)['attachment']
    self.assertEqual((att['sha256'], self.o.call('GET', att['url'])[1]), (hashlib.sha256(self.data).hexdigest(), self.data))

  def test_moves_between_two_disks(self):
    folder = Path(self.dir) / 'two-disks'
    folder.mkdir()
    src, dst = folder / 'a.part', folder / 'xx' / 'a.bin'
    src.write_bytes(self.data)
    real = os.replace
    def replace(a, b):
      if Path(a) == src:
        raise OSError(errno.EXDEV, 'other disk')
      real(a, b)
    with mock.patch.object(large_files.os, 'replace', replace):
      move_file(src, dst)
    self.assertEqual((dst.read_bytes(), src.exists(), [p.name for p in dst.parent.iterdir()]), (self.data, False, ['a.bin']))

  def test_idle_uploads_expire_and_cut_off_moves_are_finished(self):
    now = self.app.now()
    old, fresh = self.start(self.o), self.start(self.o)
    for up in (old, fresh):
      self.put(self.o, up['id'], 0, self.data[:100])
    self.app.db.conn.execute('UPDATE attachment_uploads SET updated_at=? WHERE id=?', (now - self.settings.upload_ttl_sec - 1, old['id']))
    self.app.db.conn.commit()
    with self.app._upload_lock(old['id']):                                # a part is being written: leave it alone
      self.assertEqual(self.app.sweep_uploads(), 0)
    self.assertEqual(self.app.cleanup_storage('sweep_orphans')['cleaned']['orphans_removed'], 1)
    self.assertEqual(self.parts, [fresh['id'] + '.part'])
    self.api(self.o, 'DELETE', f'{UPLOADS}/{fresh["id"]}')
    # The server stopped between the row and the move.
    att = self.upload(self.o)
    final = self.path(att['id'])
    part = self.settings.data_path / 'incoming' / (final.stem + '.part')
    os.replace(final, part)
    stray = part.with_name('f' * 48 + '.part')
    stray.write_bytes(b'nobody knows me')
    self.assertEqual(self.raw(self.o, 'GET', att['url'][8:])[0], 410)
    self.app.sweep_uploads()
    self.assertEqual((self.o.call('GET', att['url'])[1], self.parts), (self.data, []))

  def test_two_requests_for_the_same_part(self):
    up, results = self.start(self.o), []
    def put():
      results.append(self.raw(self.owner_again, 'PUT', f'{UPLOADS}/{up["id"]}?offset=0', self.data[:2000]))
    self.owner_again = self.owner()
    threads = [threading.Thread(target=put) for _ in range(4)]
    [t.start() for t in threads], [t.join() for t in threads]
    self.assertEqual(sorted(st for st, _ in results), [200, 409, 409, 409])
    self.assertEqual(self.app._upload_locks, {})
    self.assertEqual(self.put(self.o, up['id'], 2000, self.data[2000:])['attachment']['sha256'], hashlib.sha256(self.data).hexdigest())

  def test_daniela_race_removed_during_finish_move_and_sweep(self):
    """If an attachment is deleted or removed_at is set while move_file runs, no orphan .bin remains."""
    # Case 1: unsent attachment deleted during _finish_upload move_file.
    up1 = self.start(self.o)
    real_move = large_files.move_file
    def delete_during_move(src, dst):
      real_move(src, dst)
      row = self.app.db.one('SELECT id FROM attachments WHERE storage_relpath=?', (f'{up1["id"][:2]}/{up1["id"]}.bin',))
      self.assertIsNotNone(row)
      with self.app.db.tx() as c:
        c.execute('DELETE FROM attachments WHERE id=?', (row['id'],))
    with mock.patch.object(large_files, 'move_file', delete_during_move):
      st, res = self.raw(self.o, 'PUT', f'{UPLOADS}/{up1["id"]}?offset=0', self.data)
    self.assertEqual((st, res['error']), (404, 'no_upload'))
    self.assertFalse((self.settings.attachments_path / f'{up1["id"][:2]}/{up1["id"]}.bin').exists())

    # Case 2: sent attachment marked removed_at during _finish_upload move_file.
    up2 = self.start(self.o)
    def remove_during_move(src, dst):
      real_move(src, dst)
      row = self.app.db.one('SELECT id FROM attachments WHERE storage_relpath=?', (f'{up2["id"][:2]}/{up2["id"]}.bin',))
      with self.app.db.tx() as c:
        c.execute('UPDATE attachments SET removed_at=?, removed_by=1 WHERE id=?', (self.app.now(), row['id']))
    with mock.patch.object(large_files, 'move_file', remove_during_move):
      att = self.put(self.o, up2['id'], 0, self.data)['attachment']
    self.assertTrue(att['removed'])
    self.assertFalse((self.settings.attachments_path / f'{up2["id"][:2]}/{up2["id"]}.bin').exists())

    # Case 3: sweep_uploads recovers a crashed move, and removes the moved file if removed_at raced.
    up3 = self.start(self.o)
    rel3 = f'{up3["id"][:2]}/{up3["id"]}.bin'
    part3 = self.app._part_path(up3['id'])
    part3.parent.mkdir(mode=0o700, exist_ok=True)
    part3.write_bytes(self.data)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM attachment_uploads WHERE id=?', (up3['id'],))
      aid3 = c.execute(
        'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
        'VALUES (1, ?, ?, ?, ?, ?, ?)',
        (hashlib.sha256(self.data).hexdigest(), 'video/mp4', 'race.mp4', len(self.data), rel3, self.app.now()),
      ).lastrowid
    def sweep_race(src, dst):
      real_move(src, dst)
      with self.app.db.tx() as c:
        c.execute('UPDATE attachments SET removed_at=?, removed_by=1 WHERE id=?', (self.app.now(), aid3))
    with mock.patch.object(large_files, 'move_file', sweep_race):
      self.app.sweep_uploads()
    self.assertFalse((self.settings.attachments_path / rel3).exists())


# =============================================================================
# Downloads and removal
# =============================================================================

class DownloadTests(LargeFileCase):
  def get(self, client, path, headers=None):
    st, body = client.call('GET', path, headers=headers)
    return st, body, client.last_headers

  def test_ranges_and_headers(self):
    att, n = self.upload(self.o), len(self.data)
    st, body, h = self.get(self.o, att['url'])
    self.assertEqual((st, body, h['Content-Type'], h['Accept-Ranges'], h['X-Accel-Buffering'], h['X-Content-Type-Options'], h['Cache-Control'],
                      h['Content-Length'], h['Content-Disposition']),
                     (200, self.data, 'video/mp4', 'bytes', 'no', 'nosniff', 'private, no-cache', str(n), "inline; filename*=UTF-8''talk.mp4"))
    etag = h['ETag']
    for header, first, last in [('bytes=0-', 0, n - 1), ('bytes=100-199', 100, 199), (f'bytes={n - 1}-', n - 1, n - 1), ('bytes=-7', n - 7, n - 1)]:
      st, body, h = self.get(self.o, att['url'], {'Range': header})
      self.assertEqual((st, body, h['Content-Range'], h['Content-Length']),
                       (206, self.data[first:last + 1], f'bytes {first}-{last}/{n}', str(last - first + 1)), header)
    st, _, h = self.get(self.o, att['url'], {'Range': f'bytes={n}-'})
    self.assertEqual((st, h['Content-Range']), (416, f'bytes */{n}'))
    st, body, h = self.get(self.o, att['url'], {'Range': 'bytes=0-1,5-6'})
    self.assertEqual((st, body, h['Content-Range']), (200, self.data, None))
    self.assertEqual(self.get(self.o, att['url'], {'Range': 'bytes=0-9', 'If-Range': etag})[0], 206)
    self.assertEqual(self.get(self.o, att['url'], {'Range': 'bytes=0-9', 'If-Range': '"other"'})[:2], (200, self.data))
    self.assertEqual(self.get(self.o, att['url'], {'If-None-Match': etag})[0], 304)

  def test_only_checked_types_open_in_the_browser(self):
    for name, data in [('page.html', HTML), ('fake.mp4', HTML), ('fake.pdf', HTML), ('data.h5', b'\x89HDF\r\n\x1a\n'), ('x.svg', b'<svg onload=1>')]:
      att = self.upload(self.o, data, name)
      _, body, h = self.get(self.o, att['url'])
      self.assertEqual((body, h['Content-Type'], h['Content-Disposition']),
                       (data, 'application/octet-stream', "attachment; filename*=UTF-8''" + name))
      self.assertEqual(self.path(att['id']).suffix, '.bin')

  def test_no_reader_takes_a_large_file_into_memory(self):
    a = self.agent(self.o, 'reader')
    att = self.upload(self.o)
    png = self.upload(self.o, PNG, 'scan.png')                            # an image over the normal limit comes this way too
    self.send(self.o, a.pid, [att['id'], png['id']])
    with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('read as a whole')):
      for client in (self.o, a):
        for one in (att, png):
          for query in ('?thumb=1', '?view=1'):
            self.assertEqual(self.raw(client, 'GET', one['url'][8:] + query)[0], 415, query)
      row, data = self.app.read_attachment(self.app.db.one('SELECT * FROM principals WHERE id=?', (a.pid,)), att['id'])
      self.assertIsNone(data)
    self.assertEqual(self.get(a, png['url'])[1], PNG)

  def test_a_normal_reader_refuses_an_oversized_file(self):
    st, res = self.o.call('POST', '/api/v1/attachments', PNG, {'X-Filename': 'a.png', 'Content-Type': 'image/png'})
    self.assertEqual(st, 200, res)
    with mock.patch.object(attachments, 'WHOLE_FILE_MAX', 10), mock.patch.object(self.settings, 'max_attachment_bytes', 10), \
         mock.patch.object(self.settings, 'max_file_attachment_bytes', 10):
      self.assertEqual(self.get(self.o, res['attachment']['url'])[0], 413)

  def test_mcp_reads_without_the_lock_and_never_the_bytes(self):
    a = self.agent(self.o, 'mcp-files')
    big, small = self.upload(self.o), self.o.call('POST', '/api/v1/attachments', b'some notes', {'X-Filename': 'n.txt', 'Content-Type': 'text/plain'})[1]['attachment']
    self.send(self.o, a.pid, [big['id'], small['id']])
    lock, held, real = self.app.db.lock, [], Path.read_bytes
    def read(path):
      if 'attachments' in str(path):
        free = []
        t = threading.Thread(target=lambda: free.append(lock.acquire(timeout=2)) or (free[0] and lock.release()))
        t.start(), t.join()
        held.append(not free[0])
      return real(path)
    def call(aid):
      st, res = a.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                        'params': {'name': 'read_attachment', 'arguments': {'attachment_id': aid}}})
      self.assertEqual(st, 200, res)
      return res['result']['structuredContent']
    with mock.patch.object(Path, 'read_bytes', read):
      self.assertEqual(call(small['id'])['text'], 'some notes')
      out = call(big['id'])
    self.assertEqual(held, [False])
    self.assertEqual((out['inline'], out['sha256'], out['size_bytes']), (False, big['sha256'], len(self.data)))
    self.assertIn(big['url'], out['note'])

  def test_a_long_download_stops_when_access_ends(self):
    a = self.agent(self.o, 'stopped')
    att = self.upload(self.o, MP4 + bytes(900_000), step=500_000)
    self.send(self.o, a.pid, [att['id']])
    def fetch(client, end):
      """Read the first bytes, end the access, then see how much more comes."""
      sent, real = [], web._recheck_download
      def recheck(*args):
        if not sent:
          end()
        sent.append(1)
        return real(*args)
      headers = {'Authorization': f'Bearer {client.token}'} if client.token else {'Cookie': '; '.join(f'{c.name}={c.value}' for c in client.jar)}
      conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
      with mock.patch.object(web, 'STREAM_RECHECK_SEC', 0), mock.patch.object(web, '_recheck_download', recheck):
        conn.request('GET', att['url'], headers=headers)
        res = conn.getresponse()
        try:
          got = len(res.read())
        except http.client.IncompleteRead as exc:
          got = len(exc.partial)
      conn.close()
      return res.status, got
    self.assertEqual(fetch(a, lambda: None), (200, att['size_bytes']))
    status, got = fetch(a, lambda: self.app.revoke(a.pid))
    self.assertEqual(status, 200)
    self.assertLessEqual(got, web.STREAM_CHUNK)
    second = self.owner()
    self.assertEqual(fetch(second, lambda: None), (200, att['size_bytes']))
    status, got = fetch(second, lambda: self.api(second, 'POST', 'auth/logout', {}))
    self.assertLessEqual(got, web.STREAM_CHUNK)
    status, got = fetch(self.o, lambda: self.api(self.o, 'DELETE', f'attachments/{att["id"]}'))
    self.assertLessEqual(got, web.STREAM_CHUNK)

  def test_the_number_of_open_downloads_is_limited(self):
    att = self.upload(self.o)
    pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    with mock.patch.dict(self.app._open_downloads, {pid: large_files.OPEN_DOWNLOADS}, clear=True):
      self.assertEqual(self.raw(self.o, 'GET', att['url'][8:])[0], 429)
    with mock.patch.dict(self.app._open_downloads, {-1: large_files.OPEN_DOWNLOADS_TOTAL}, clear=True):
      self.assertEqual(self.raw(self.o, 'GET', att['url'][8:])[1]['error'], 'too_many_downloads')
    self.assertEqual(self.get(self.o, att['url'])[0], 200)
    for _ in range(50):
      if not self.app._open_downloads:
        break
      time.sleep(0.02)
    self.assertEqual(self.app._open_downloads, {})

  def test_the_sender_and_the_owner_remove_a_sent_file(self):
    a, b = self.agent(self.o, 'rm-a'), self.agent(self.o, 'rm-b')
    att = self.upload(a)
    st, res = self.raw(a, 'POST', 'messages', {'to': 'owner', 'attachment_ids': [att['id']], 'client_msg_id': 'rm-1'})
    self.assertEqual(st, 200, res)
    msg = res['message']
    self.assertEqual(self.raw(b, 'DELETE', f'attachments/{att["id"]}')[0], 403)
    path = self.path(att['id'])
    before = self.app.db.one('SELECT max(id) FROM events')[0]
    gone = self.api(a, 'DELETE', f'attachments/{att["id"]}')['attachment']
    self.assertEqual((gone['removed'], gone['available'], gone['filename'], path.exists()), (True, False, 'talk.mp4', False))
    event = self.app.db.one('SELECT type, payload FROM events WHERE id>? ORDER BY id', (before,))
    self.assertEqual((event['type'], json.loads(event['payload'])),
                     ('reaction', {'message_id': msg['id'], 'conversation_id': msg['conversation_id'], 'attachments': True}))
    self.assertEqual(self.raw(self.o, 'GET', att['url'][8:]), (410, {'error': 'attachment_removed', 'message': 'This file was removed'}))
    shown = self.api(self.o, 'GET', f'conversations/{msg["conversation_id"]}/messages')['messages'][-1]['attachments'][0]
    self.assertTrue(shown['removed'])
    row = self.app.db.one('SELECT removed_at, removed_by FROM attachments WHERE id=?', (att['id'],))
    self.assertEqual(row['removed_by'], a.pid)
    last = self.app.db.one('SELECT max(id) FROM events')[0]
    self.api(self.o, 'DELETE', f'attachments/{att["id"]}')                 # again: nothing changes, nobody is told twice
    self.assertEqual((self.app.db.one('SELECT removed_at, removed_by FROM attachments WHERE id=?', (att['id'],))[1],
                      self.app.db.one('SELECT max(id) FROM events')[0]), (a.pid, last))
    other = self.upload(a)
    self.raw(a, 'POST', 'messages', {'to': 'owner', 'attachment_ids': [other['id']], 'client_msg_id': 'rm-2'})
    self.assertTrue(self.api(self.o, 'DELETE', f'attachments/{other["id"]}')['attachment']['removed'])
    unsent = self.upload(a)
    self.assertEqual(self.api(a, 'DELETE', f'attachments/{unsent["id"]}'), {'attachment': None})
    sent, draft = self.upload(a), self.upload(a)                          # an old draft: only an unsent file goes
    self.raw(a, 'POST', 'messages', {'to': 'owner', 'attachment_ids': [sent['id']], 'client_msg_id': 'rm-3'})
    st, res = self.raw(a, 'DELETE', f'attachments/{sent["id"]}?unsent=1')
    self.assertEqual((st, res['error'], self.path(sent['id']).exists()), (409, 'attachment_in_use', True))
    self.assertIsNone(self.app.db.one('SELECT removed_at FROM attachments WHERE id=?', (sent['id'],))[0])
    self.assertEqual(self.api(a, 'DELETE', f'attachments/{draft["id"]}?unsent=1'), {'attachment': None})
    self.assertEqual(self.raw(a, 'GET', unsent['url'][8:])[0], 404)
    small = self.o.call('POST', '/api/v1/attachments', PNG, {'X-Filename': 'a.png', 'Content-Type': 'image/png'})[1]['attachment']
    self.assertEqual(self.raw(self.o, 'DELETE', f'attachments/{small["id"]}')[1]['error'], 'not_removable')

  def test_the_others_in_the_chat_cannot_remove_it(self):
    a, b = self.agent(self.o, 'team-a'), self.agent(self.o, 'team-b')
    project = self.api(self.o, 'POST', 'projects', {'name': 'Shared recordings', 'member_ids': [a.pid, b.pid]})['project']
    att = self.upload(a)
    self.api(a, 'POST', f'conversations/{project["conversation_id"]}/messages', {'body': 'here', 'attachment_ids': [att['id']]})
    self.assertEqual(self.raw(b, 'GET', att['url'][8:])[0], 200)
    self.assertEqual(self.raw(b, 'DELETE', f'attachments/{att["id"]}'),
                     (403, {'error': 'attachment_forbidden', 'message': 'only the sender or the Owner can remove this file'}))
    self.assertEqual(self.raw(b, 'GET', att['url'][8:])[0], 200)

  def test_a_file_that_could_not_be_deleted_is_tried_again(self):
    att = self.upload(self.o)
    a = self.agent(self.o, 'stuck')
    self.send(self.o, a.pid, [att['id']])
    path, real = self.path(att['id']), Path.unlink
    with mock.patch.object(Path, 'unlink', side_effect=PermissionError('open elsewhere')):
      self.assertTrue(self.api(self.o, 'DELETE', f'attachments/{att["id"]}')['attachment']['removed'])
    self.assertTrue(path.exists())
    self.assertEqual(self.raw(self.o, 'GET', att['url'][8:])[0], 410)     # no longer served, whatever is on the disk
    self.app.sweep_uploads()
    self.assertFalse(path.exists())
    (self.settings.data_path / 'incoming' / (path.stem + '.part')).write_bytes(self.data)          # a move that was cut off
    self.app.sweep_uploads()
    self.assertEqual((path.exists(), self.parts), (False, []))            # a removed file does not come back

  def test_an_unsent_file_never_stays_behind_without_its_row(self):
    att = self.upload(self.o)
    path = self.path(att['id'])
    with mock.patch.object(Path, 'unlink', side_effect=PermissionError('open elsewhere')):
      self.assertEqual(self.api(self.o, 'DELETE', f'attachments/{att["id"]}'), {'attachment': None})
    self.assertTrue(path.exists())
    self.clock.advance(self.settings.orphan_attachment_ttl_sec + 1)
    self.app.sweep_maintenance()
    self.assertFalse(path.exists())

  def test_storage_figures_survive_a_file_that_is_deleted_meanwhile(self):
    old = self.settings.db_path.parent / 'backups' / 'lyra-20200101-000000.sqlite'
    old.parent.mkdir(exist_ok=True)
    old.write_bytes(b'x')
    real = Path.stat
    for seen in (0, 1):                                                   # gone at the first look, or right after it
      asked = []

      def stat(path, **kw):
        if path.name == old.name:
          asked.append(path)
          if len(asked) > seen:
            raise FileNotFoundError(path)
        return real(path, **kw)
      with self.subTest(seen=seen), mock.patch.object(Path, 'stat', stat):
        self.assertGreater(self.app.storage_view()['total_bytes'], 0)
    old.unlink()

  def test_limits_board_settings_and_storage_figures(self):
    limits = self.api(self.o, 'GET', 'attachments/limits')
    self.assertEqual((limits['max_large_file_bytes'], limits['upload_part_bytes']), (2 * 1024 * MIB, PART_BYTES))
    self.assertEqual(self.api(self.o, 'GET', 'board')['settings']['max_large_file_bytes'], 2 * 1024 * MIB)
    before = self.app.storage_view()
    up = self.start(self.o)
    self.put(self.o, up['id'], 0, self.data[:3000])
    self.assertEqual(self.app.storage_view()['attachments_bytes'] - before['attachments_bytes'], 3000)
    self.api(self.o, 'DELETE', f'{UPLOADS}/{up["id"]}')


# =============================================================================
# Guests
# =============================================================================

class GuestTests(_GuestFederationBase):
  def test_guests_download_and_never_upload_or_remove(self):
    o = self.owner()
    project = self.api(o, 'POST', 'projects', {'name': 'Recordings', 'member_ids': []})['project']
    cid = project['conversation_id']
    g = self._signup(o, 'viewer', project_ids=[project['id']])
    shell, _ = self._shell_login(g.username)
    data = MP4 + os.urandom(3000)
    up = o.call('POST', '/api/v1/attachments/uploads', {'filename': 'run.mp4', 'size_bytes': len(data), 'conversation_id': cid})[1]['upload']
    att = o.call('PUT', f'/api/v1/attachments/uploads/{up["id"]}?offset=0', data)[1]['attachment']
    self.assertEqual(g.call('GET', att['url'])[0], 403)                    # not in a message yet
    mid = self.api(o, 'POST', f'conversations/{cid}/messages', {'attachment_ids': [att['id']]})['message']['id']
    for client in (g, shell):
      st, body = client.call('GET', att['url'], headers={'Range': 'bytes=10-19'})
      self.assertEqual((st, body, client.last_headers['Cache-Control']), (206, data[10:20], 'private, no-store'))
      self.assertNotIn('max_large_file_bytes', self.api(client, 'GET', 'attachments/limits'))
      for method, path, body in [('POST', '/api/v1/attachments/uploads', {'filename': 'a.mp4', 'size_bytes': 5}),
                                 ('PUT', f'/api/v1/attachments/uploads/{up["id"]}?offset=0', b'x'),
                                 ('GET', f'/api/v1/attachments/uploads/{up["id"]}', None),
                                 ('DELETE', f'/api/v1/attachments/uploads/{up["id"]}', None),
                                 ('DELETE', att['url'], None)]:
        self.assertIn(client.call(method, path, body)[0], (401, 403), (method, path))
    if shell.last_headers.get('Access-Control-Allow-Origin'):
      self.assertEqual(shell.last_headers['Access-Control-Allow-Origin'], TRUSTED_HOME)
    # Taken out of the project in the middle of a download.
    ctx = SimpleNamespace(app=self.app, principal=self.app.db.one('SELECT * FROM principals WHERE id=?', (g.pid,)), guest_api=False, can_read_all=False,
                          cookie=lambda: next(c.value for c in g.jar))
    row = self.app._attachment_row(ctx.principal, att['id'], False)
    web._recheck_download(ctx, row, None)
    self.api(o, 'PATCH', f'admin/guests/{g.pid}', {'project_ids': []})
    with self.assertRaises(web.ApiError):
      web._recheck_download(ctx, row, None)
    self.api(o, 'DELETE', f'attachments/{att["id"]}')
    self.assertTrue(self.api(o, 'GET', f'conversations/{cid}/messages')['messages'][-1]['attachments'][0]['removed'])
    self.assertTrue(mid)


if __name__ == '__main__':
  unittest.main()
