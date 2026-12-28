"""Files that are too big, or of the wrong type, for a normal upload (Task #465).

They arrive in parts, are stored under a neutral .bin name, go out in pieces, and can be taken out of a sent message.
Nothing here ever holds a whole file in memory, and nothing reads or writes file bytes while it holds the database lock.
"""

from contextlib import contextmanager
import errno
import hashlib
import logging
import os
import re
import secrets
import shutil
import threading
import unicodedata

from .attachments import FILE_TYPES, attachment_view, file_extension, is_large_row
from .backup import shared_names
from .events import ApiError


log = logging.getLogger('lyra.files')

PART_BYTES = 8 * 1024 * 1024
COPY_CHUNK = 1024 * 1024
MAX_UNFINISHED = 8                     # per person
OPEN_DOWNLOADS = 8                     # per person at the same time
OPEN_DOWNLOADS_TOTAL = 48
UPLOAD_ID = re.compile(r'[0-9a-f]{48}')
PART_NAME = re.compile(r'([0-9a-f]{48})\.part')

# A browser may open these itself. The name and the first bytes must agree; everything else is only ever saved.
OPENABLE = {
  'mp4': 'video/mp4', 'm4v': 'video/mp4', 'mov': 'video/quicktime', 'webm': 'video/webm',
  'm4a': 'audio/mp4', 'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'ogg': 'audio/ogg', 'oga': 'audio/ogg',
  'opus': 'audio/ogg', 'flac': 'audio/flac', 'pdf': 'application/pdf',
}
OPENABLE_TYPES = frozenset(OPENABLE.values())
DOWNLOAD_ONLY = 'application/octet-stream'


def stored_type(name, head):
  """The type a finished file is served with, from its name and its first bytes."""
  mime = OPENABLE.get(file_extension(name))
  if mime in ('video/mp4', 'audio/mp4'):
    ok = head[4:8] == b'ftyp'
  elif mime == 'video/quicktime':
    ok = head[4:8] in (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip')
  elif mime == 'video/webm':
    ok = head.startswith(b'\x1aE\xdf\xa3')
  elif mime == 'audio/mpeg':
    ok = head.startswith(b'ID3') or (len(head) > 1 and head[0] == 0xff and head[1] & 0xe0 == 0xe0)
  elif mime == 'audio/wav':
    ok = head.startswith(b'RIFF') and head[8:12] == b'WAVE'
  elif mime == 'audio/ogg':
    ok = head.startswith(b'OggS')
  elif mime == 'audio/flac':
    ok = head.startswith(b'fLaC')
  elif mime == 'application/pdf':
    ok = head.startswith(b'%PDF-')
  else:
    ok = False
  return mime if ok else DOWNLOAD_ONLY


def clean_name(name):
  """The sender's own file name, without folders or characters that could mislead. Its extension stays."""
  leaf = unicodedata.normalize('NFC', name or '').replace(chr(92), '/').rsplit('/', 1)[-1]        # macOS splits accents off

  def keep(hit):
    return hit[0] if unicodedata.category(hit[0]) in ('Mn', 'Mc') else '_'                          # vowel signs of many scripts
  leaf = re.sub(r'[^\w .()+@=,-]', keep, leaf).strip(' .')
  stem, dot, ext = leaf.rpartition('.')
  if not dot or not stem or len(ext) > 16:
    return leaf[:120].strip(' .') or 'file'
  return (stem[:119 - len(ext)].rstrip(' .') or 'file') + '.' + ext


def parse_range(header, size):
  """(start, end) for one usable range, None to send the whole file, or False when the range lies outside it."""
  hit = re.fullmatch(r'\s*bytes\s*=\s*([0-9]{0,18})\s*-\s*([0-9]{0,18})\s*', header or '', re.IGNORECASE)
  if not hit or not (hit[1] or hit[2]):
    return None                        # several ranges, another unit or nonsense: RFC 9110 lets us ignore it
  if not hit[1]:
    n = min(int(hit[2]), size)
    return (size - n, size - 1) if n else False
  start = int(hit[1])
  end = min(int(hit[2]), size - 1) if hit[2] else size - 1
  if hit[2] and int(hit[2]) < start:
    return None
  return (start, end) if start < size else False


def move_file(src, dst):
  """Rename, or copy when the two folders are on different disks. dst never shows up half written."""
  dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  try:
    os.replace(src, dst)
    return
  except OSError as exc:
    if exc.errno != errno.EXDEV:
      raise
  tmp = dst.with_name(dst.name + '.tmp')
  try:
    with open(src, 'rb') as a, open(tmp, 'wb') as b:
      shutil.copyfileobj(a, b, COPY_CHUNK)
      b.flush()
      os.fsync(b.fileno())
    os.replace(tmp, dst)
  finally:
    tmp.unlink(missing_ok=True)
  src.unlink(missing_ok=True)


def _no_room(exc):
  """The answer to a disk that filled up in the meantime. Any other disk error stays what it is."""
  if exc.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)):
    return ApiError(507, 'storage_full', 'There is not enough space on the Lyra server for this file')
  return exc


class LargeFilesMixin:
  def _init_large_files(self):
    self._upload_guard = threading.Lock()
    self._room_lock = threading.Lock()            # from the look at the free space until the new row is in
    self._upload_locks = {}
    self._upload_hashes = {}                      # upload id: (bytes hashed so far, hashlib object)
    self._open_downloads = {}

  @property
  def _incoming(self):
    return self.settings.data_path / 'incoming'

  def incoming_bytes(self):
    total = 0
    for path in (self._incoming.iterdir() if self._incoming.is_dir() else ()):
      try:
        total += path.stat().st_size
      except FileNotFoundError:
        continue                                  # it was finished a moment ago
    return total

  def _part_path(self, uid):
    return self._incoming / f'{uid}.part'

  @contextmanager
  def _upload_lock(self, uid, *, wait=True):
    """One request at a time per upload. Yields False when wait is off and somebody else holds it."""
    with self._upload_guard:
      entry = self._upload_locks.setdefault(uid, [threading.Lock(), 0])
      entry[1] += 1
    held = False
    try:
      held = entry[0].acquire(blocking=wait)
      yield held
    finally:
      if held:
        entry[0].release()
      with self._upload_guard:
        entry[1] -= 1
        if not entry[1]:
          self._upload_locks.pop(uid, None)

  # --- room ----------------------------------------------------------------

  def _require_room(self, size):
    """Refuse a file before its first byte. Every local file is counted twice: once here and once in the backups.

    Moved/lost external files need no second copy on this server; the external read cache counts as free room
    and is evicted oldest-first whenever an upload needs that space (Spec sections 5 & 6).
    """
    with self.db.read() as c:
      announced, received = c.execute(
        'SELECT coalesce(sum(size_bytes),0), coalesce(sum(received_bytes),0) FROM attachment_uploads').fetchone()
      stored = {r['sha256']: r['size_bytes'] for r in c.execute(
        'SELECT DISTINCT sha256, size_bytes FROM attachments WHERE removed_at IS NULL')}
      ext_done = {r[0] for r in c.execute("SELECT sha256 FROM remote_files WHERE state IN ('moved', 'lost')")}
    saved = shared_names(self.settings.db_path.parent / 'backups')
    not_backed_up = sum(n for sha, n in stored.items() if sha not in saved and sha not in ext_done)
    to_come = 2 * (size + announced) - received + not_backed_up
    view = self.storage_view()
    cache = view.get('cache_bytes', 0)
    disk = view['host_disk']['free_bytes']
    room_no_evict = view['quota_bytes'] - view['total_bytes']
    if disk is not None:
      room_no_evict = min(room_no_evict, disk - int(float(self.settings.storage_reserve_gb) * 1024 ** 3))
    room_with_evict = room_no_evict + cache
    if to_come > room_with_evict:
      raise ApiError(507, 'storage_full', 'There is not enough space on the Lyra server for this file',
                     needed_bytes=2 * size, free_bytes=max(0, room_with_evict - (to_come - 2 * size)))
    if to_come > room_no_evict and cache > 0:
      self.evict_external_cache_bytes(to_come - room_no_evict)

  # --- upload in parts -------------------------------------------------------

  def _large_uploader(self, uploader):
    if uploader['kind'] not in ('owner', 'agent'):
      raise ApiError(403, 'attachment_forbidden', 'large files are not available to this account')

  def _upload_view(self, row):
    return {'id': row['id'], 'filename': row['filename'], 'size_bytes': row['size_bytes'],
            'received_bytes': row['received_bytes'], 'part_bytes': PART_BYTES,
            'expires_at': row['updated_at'] + self.settings.upload_ttl_sec}

  def start_upload(self, uploader, filename, size, conversation_id=None):
    self._large_uploader(uploader)
    limit = self.settings.max_large_file_bytes
    if type(size) is not int or size < 1:
      raise ApiError(422, 'empty_attachment' if size == 0 else 'bad_size', 'size_bytes must be the size of the file in bytes')
    if not isinstance(filename, str) or not filename.strip():
      raise ApiError(422, 'bad_filename', 'filename is required')
    if file_extension(filename) in FILE_TYPES:
      raise ApiError(415, 'unsupported_media_type',
                     '.bundle, .patch and .txt files go through the normal upload and keep its size limit. '
                     'Put a larger one in a .zip file')
    if size > limit:
      raise ApiError(413, 'attachment_too_large', 'attachment exceeds the upload limit', max_bytes=limit)
    if conversation_id is not None and type(conversation_id) is not int:
      raise ApiError(422, 'bad_conversation', 'conversation_id must be a number')
    with self._room_lock:
      self._require_room(size)
      uid, now = secrets.token_hex(24), self.now()
      with self.db.tx() as c:
        self._require_upload_chat(c, uploader, conversation_id)
        if c.execute('SELECT count(*) FROM attachment_uploads WHERE uploader_id=?', (uploader['id'],)).fetchone()[0] >= MAX_UNFINISHED:
          raise ApiError(409, 'too_many_uploads', 'finish or cancel another upload first')
        c.execute('INSERT INTO attachment_uploads(id, uploader_id, conversation_id, filename, size_bytes, created_at, updated_at) '
                  'VALUES (?,?,?,?,?,?,?)', (uid, uploader['id'], conversation_id, clean_name(filename), size, now, now))
        row = c.execute('SELECT * FROM attachment_uploads WHERE id=?', (uid,)).fetchone()
    return {'upload': self._upload_view(row)}

  def _finished_upload(self, uploader, uid):
    """The answer to the last part may get lost, so a finished upload can still be asked for its attachment."""
    row = self.db.one('SELECT * FROM attachments WHERE storage_relpath=? AND uploader_id=?',
                      (f'{uid[:2]}/{uid}.bin', uploader['id']))
    if row is None:
      raise ApiError(404, 'no_upload', 'this upload was cancelled or has expired')
    return {'attachment': attachment_view(row, self.settings.attachments_path)}

  def upload_state(self, uploader, uid):
    self._large_uploader(uploader)
    row = self.db.one('SELECT * FROM attachment_uploads WHERE id=? AND uploader_id=?', (uid, uploader['id']))
    return {'upload': self._upload_view(row)} if row else self._finished_upload(uploader, uid)

  def cancel_upload(self, uploader, uid):
    self._large_uploader(uploader)
    with self._upload_lock(uid):
      with self.db.tx() as c:
        gone = c.execute('DELETE FROM attachment_uploads WHERE id=? AND uploader_id=?', (uid, uploader['id'])).rowcount
      if gone:
        self._drop_part(uid)
    return {'cancelled': bool(gone)}

  def _drop_part(self, uid):
    self._upload_hashes.pop(uid, None)
    try:
      self._part_path(uid).unlink(missing_ok=True)
    except OSError:
      pass                                        # open elsewhere (Windows): the sweeper tries again

  def _upload_hash(self, uid, offset):
    """A hash over the first `offset` bytes. After a restart it is read back from the disk once."""
    done, digest = self._upload_hashes.get(uid, (0, None))
    if digest is not None and done == offset:
      return digest.copy()
    digest = hashlib.sha256()
    if offset:
      left = offset
      with open(self._part_path(uid), 'rb') as f:
        while left:
          data = f.read(min(COPY_CHUNK, left))
          if not data:
            raise ApiError(500, 'internal', 'stored part is shorter than expected')
          digest.update(data)
          left -= len(data)
    return digest

  def upload_part(self, uploader, uid, offset, data):
    self._large_uploader(uploader)
    with self._upload_lock(uid):
      row = self.db.one('SELECT * FROM attachment_uploads WHERE id=? AND uploader_id=?', (uid, uploader['id']))
      if row is None:
        return self._finished_upload(uploader, uid)
      path = self._part_path(uid)
      have = min(row['received_bytes'], path.stat().st_size if path.exists() else 0)
      if have != row['received_bytes']:           # the disk lost bytes the row counts: continue from what is there
        with self.db.tx() as c:
          c.execute('UPDATE attachment_uploads SET received_bytes=? WHERE id=?', (have, uid))
      if have == row['size_bytes']:               # only the finish is missing: a restart or an error came between
        return self._finish_upload(uploader, row, self._upload_hash(uid, have).hexdigest())
      if offset != have:
        raise ApiError(409, 'upload_offset', 'continue from received_bytes', received_bytes=have)
      if not data:
        raise ApiError(422, 'empty_part', 'a part needs at least one byte')
      end = offset + len(data)
      if end > row['size_bytes']:
        raise ApiError(422, 'upload_too_long', 'more bytes than announced', received_bytes=have)
      digest = self._upload_hash(uid, offset)
      digest.update(data)
      try:
        self._incoming.mkdir(mode=0o700, exist_ok=True)
        with open(path, 'r+b' if path.exists() else 'xb') as f:
          if hasattr(os, 'fchmod'):
            os.fchmod(f.fileno(), 0o600)
          f.seek(offset)                          # anything beyond the counted bytes is a part that was cut off
          f.write(data)
          f.truncate(end)
          f.flush()
          os.fsync(f.fileno())
      except OSError as exc:
        raise _no_room(exc)
      with self.db.tx() as c:
        c.execute('UPDATE attachment_uploads SET received_bytes=?, updated_at=? WHERE id=?', (end, self.now(), uid))
      self._upload_hashes[uid] = (end, digest)
      if end < row['size_bytes']:
        return {'upload': self._upload_view({**dict(row), 'received_bytes': end, 'updated_at': self.now()})}
      return self._finish_upload(uploader, row, digest.hexdigest())

  def _finish_upload(self, uploader, row, digest):
    uid = row['id']
    part, rel = self._part_path(uid), f'{uid[:2]}/{uid}.bin'
    with open(part, 'rb') as f:
      mime = stored_type(row['filename'], f.read(64))
    with self.db.tx() as c:
      self._require_upload_chat(c, uploader, row['conversation_id'])
      c.execute('DELETE FROM attachment_uploads WHERE id=?', (uid,))
      aid = c.execute('INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
                      'VALUES (?,?,?,?,?,?,?)',
                      (uploader['id'], digest, mime, row['filename'], row['size_bytes'], rel, self.now())).lastrowid
    # The row comes first. If the server stops here, the sweeper finds the row and finishes the move.
    dst = self.settings.attachments_path / rel
    try:
      move_file(part, dst)
    except OSError as exc:
      with self.db.tx() as c:                     # nothing is lost: sending the last part again tries the move again
        c.execute('DELETE FROM attachments WHERE id=?', (aid,))
        c.execute('INSERT INTO attachment_uploads(id, uploader_id, conversation_id, filename, size_bytes, received_bytes, created_at, '
                  'updated_at) VALUES (?,?,?,?,?,?,?,?)', (uid, uploader['id'], row['conversation_id'], row['filename'], row['size_bytes'],
                                                           row['size_bytes'], row['created_at'], self.now()))
      raise _no_room(exc)
    self._upload_hashes.pop(uid, None)
    # Daniela's race fix (Task #465): if removed while move_file was in flight, delete the moved file right away.
    current = self.db.one('SELECT * FROM attachments WHERE id=?', (aid,))
    if current is None or current['removed_at'] is not None:
      try:
        dst.unlink(missing_ok=True)
      except OSError:
        pass
      if current is None:
        raise ApiError(404, 'no_upload', 'this upload was cancelled or has expired')
    return {'attachment': attachment_view(current, self.settings.attachments_path)}

  # --- removal -----------------------------------------------------------------

  def remove_attachment(self, actor, aid, unsent_only=False):
    """The sender or the Owner takes a large file away. The message stays; its card says the file was removed.

    unsent_only: for a file leaving a draft. A draft can be older than the message that took its file along."""
    self._large_uploader(actor)
    root = self.settings.attachments_path
    with self.db.tx() as c:
      row = self._attachment_row(actor, aid, actor['kind'] == 'owner')
      if row['uploader_id'] != actor['id'] and actor['kind'] != 'owner':
        raise ApiError(403, 'attachment_forbidden', 'only the sender or the Owner can remove this file')
      if not is_large_row(row):
        raise ApiError(422, 'not_removable', 'only files sent as large files can be removed')
      sent = c.execute('SELECT message_id FROM message_attachments WHERE attachment_id=?', (aid,)).fetchone()
      if c.execute('SELECT 1 FROM calendar_entry_attachments WHERE attachment_id=?', (aid,)).fetchone():
        raise ApiError(409, 'attachment_in_use', 'This file is in use')
      if sent and unsent_only:
        raise ApiError(409, 'attachment_in_use', 'this file has already been sent')
      if not sent:
        # The file goes first: without its row, nothing would ever look for it again.
        try:
          (root / row['storage_relpath']).unlink(missing_ok=True)
          c.execute('DELETE FROM attachments WHERE id=?', (aid,))
        except OSError:
          pass                                    # open elsewhere (Windows): the sweeper of unsent files tries again
        return {'attachment': None}
      if row['removed_at'] is None:
        c.execute('UPDATE attachments SET removed_at=?, removed_by=? WHERE id=?', (self.now(), actor['id'], aid))
        self.events.append(c, 'reaction', message_id=sent[0], conversation_id=row['conversation_id'], attachments=True)
    self.events.notify()
    try:
      (root / row['storage_relpath']).unlink(missing_ok=True)
    except OSError:
      pass                                        # open elsewhere (Windows): the sweeper tries again
    return {'attachment': attachment_view(self.db.one('SELECT * FROM attachments WHERE id=?', (aid,)), root)}

  # --- downloads ----------------------------------------------------------------

  @contextmanager
  def download_slot(self, pid):
    """Each running download keeps a thread busy, so nobody can open an unlimited number of them."""
    with self._upload_guard:
      mine = self._open_downloads.get(pid, 0)
      if mine >= OPEN_DOWNLOADS or sum(self._open_downloads.values()) >= OPEN_DOWNLOADS_TOTAL:
        raise ApiError(429, 'too_many_downloads', 'too many downloads at the same time', retry_after=5)
      self._open_downloads[pid] = mine + 1
    try:
      yield
    finally:
      with self._upload_guard:
        self._open_downloads[pid] -= 1
        if not self._open_downloads[pid]:
          del self._open_downloads[pid]

  # --- housekeeping ----------------------------------------------------------------

  def sweep_uploads(self, now=None):
    """Drop uploads nobody continued, finish moves a restart cut off, and retry files that could not be deleted."""
    now = self.now() if now is None else now
    idle = self.db.all('SELECT id FROM attachment_uploads WHERE updated_at < ?', (now - self.settings.upload_ttl_sec,))
    dropped = 0
    for row in idle:
      with self._upload_lock(row['id'], wait=False) as held:
        if not held:
          continue
        with self.db.tx() as c:
          gone = c.execute('DELETE FROM attachment_uploads WHERE id=? AND updated_at < ?',
                           (row['id'], now - self.settings.upload_ttl_sec)).rowcount
        if gone:
          self._drop_part(row['id'])
          dropped += 1
    root = self.settings.attachments_path
    for path in (list(self._incoming.iterdir()) if self._incoming.is_dir() else ()):
      hit = PART_NAME.fullmatch(path.name)
      if not hit or self.db.one('SELECT 1 FROM attachment_uploads WHERE id=?', (hit[1],)):
        continue
      with self._upload_lock(hit[1], wait=False) as held:
        if not held or self.db.one('SELECT 1 FROM attachment_uploads WHERE id=?', (hit[1],)):
          continue
        rel = f'{hit[1][:2]}/{hit[1]}.bin'
        row = self.db.one('SELECT size_bytes, removed_at FROM attachments WHERE storage_relpath=?', (rel,))
        try:
          if row and row['removed_at'] is None and not (root / rel).exists() and path.stat().st_size == row['size_bytes']:
            move_file(path, root / rel)
            again = self.db.one('SELECT removed_at FROM attachments WHERE storage_relpath=?', (rel,))
            if again is None or again['removed_at'] is not None:
              (root / rel).unlink(missing_ok=True)
          else:
            path.unlink(missing_ok=True)
        except OSError:
          log.warning('could not clear an unfinished upload', exc_info=True)
    for row in self.db.all('SELECT storage_relpath FROM attachments WHERE removed_at > ?', (now - 7 * 86400,)):
      try:
        (root / row['storage_relpath']).unlink(missing_ok=True)
      except OSError:
        pass
    return dropped
