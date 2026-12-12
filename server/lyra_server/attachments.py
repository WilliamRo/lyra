"""Disk-backed message attachments. Only authenticated attachment routes expose their contents."""

import hashlib
import io
import os
import re
import secrets
import tempfile

from .events import ApiError


FILE_TYPES = {'bundle': 'application/x-git-bundle', 'patch': 'text/x-patch', 'txt': 'text/plain'}
FILE_TYPE_HINT = 'Only .bundle, .patch and .txt files'
THUMB_WIDTH = 240
THUMB_HEIGHT = 144
THUMB_MAX_PIXELS = 40_000_000
THUMB_QUALITY = 80
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


def file_extension(name):
  leaf = (name or '').replace(chr(92), '/').rsplit('/', 1)[-1]
  return leaf.rpartition('.')[2].lower() if '.' in leaf else ''


def validate_file(data, ext, declared):
  if declared != FILE_TYPES[ext]:
    raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT)
  if ext == 'bundle':
    if data.partition(b'\n')[0] not in (b'# v2 git bundle', b'# v3 git bundle'):
      raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT)
  else:
    try:
      data.decode('utf-8')
    except UnicodeDecodeError:
      raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT) from None


def image_type(data):
  if data.startswith(b'\x89PNG\r\n\x1a\n'):
    return 'image/png', 'png'
  if data.startswith(b'\xff\xd8\xff'):
    return 'image/jpeg', 'jpg'
  if data.startswith((b'GIF87a', b'GIF89a')):
    return 'image/gif', 'gif'
  if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
    return 'image/webp', 'webp'
  raise ApiError(415, 'unsupported_media_type', 'expected a PNG, JPEG, GIF, or WebP image')


def safe_filename(name, ext):
  leaf = (name or '').replace('\\', '/').rsplit('/', 1)[-1]
  stem = leaf.rsplit('.', 1)[0] if '.' in leaf else leaf
  stem = re.sub(r'[^\w .()-]', '_', stem)[:120].strip(' .')
  if ext in FILE_TYPES:
    stem = stem[:119 - len(ext)].rstrip(' .') or 'file'
  return f'{stem or "image"}.{ext}'


def thumbnail_filename(name):
  return safe_filename(name, 'webp')


def _render_webp_thumbnail(raw):
  """Generate a 240x144 WebP thumbnail using optional Pillow; return None to fall back cleanly."""
  try:
    from PIL import Image, ImageOps
  except ImportError:
    return None
  try:
    if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS > THUMB_MAX_PIXELS:
      Image.MAX_IMAGE_PIXELS = THUMB_MAX_PIXELS
    with Image.open(io.BytesIO(raw)) as opened:
      if opened.width <= 0 or opened.height <= 0 or (opened.width * opened.height) > THUMB_MAX_PIXELS:
        return None
      if getattr(opened, 'is_animated', False) or getattr(opened, 'n_frames', 1) > 1:
        opened.seek(0)
      img = ImageOps.exif_transpose(opened)
      has_alpha = img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)
      if has_alpha:
        if img.mode != 'RGBA':
          img = img.convert('RGBA')
      elif img.mode != 'RGB':
        img = img.convert('RGB')
      resampling = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')
      if img.width > THUMB_WIDTH or img.height > THUMB_HEIGHT:
        if img.width >= THUMB_WIDTH and img.height >= THUMB_HEIGHT:
          img = ImageOps.fit(img, (THUMB_WIDTH, THUMB_HEIGHT), method=resampling)
        else:
          img.thumbnail((THUMB_WIDTH, THUMB_HEIGHT), resampling)
      buf = io.BytesIO()
      # Strip EXIF/ICC metadata by omitting exif/icc_profile kwargs.
      img.save(buf, format='WEBP', quality=THUMB_QUALITY, method=4)
      return buf.getvalue()
  except Exception:
    return None


def attachment_view(row, root):
  view = {k: row[k] for k in ('id', 'mime_type', 'filename', 'size_bytes', 'sha256', 'created_at')}
  view['url'] = f'/api/v1/attachments/{row["id"]}'
  if row['mime_type'] in FILE_TYPES.values():
    view.update(kind='file', available=(root / row['storage_relpath']).is_file())
  return view


def file_upload(name, declared):
  # Older image clients send raw bytes with an arbitrary name and a generic content type.
  if declared in ('image/png', 'image/jpeg', 'image/gif', 'image/webp'):
    return False
  return declared in FILE_TYPES.values() or (file_extension(name) in FILE_TYPES
      and declared not in (None, 'application/octet-stream', 'application/json'))



class AttachmentMixin:
  def upload_attachment(self, uploader, data, filename=None, conversation_id=None, declared_type=None):
    ext = file_extension(filename)
    is_file = file_upload(filename, declared_type)
    limit = self.settings.max_file_attachment_bytes if is_file else self.settings.max_attachment_bytes
    if len(data) > limit:
      raise ApiError(413, 'attachment_too_large', 'attachment exceeds the upload limit')
    if is_file:
      if ext not in FILE_TYPES:
        raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT)
      mime = FILE_TYPES[ext]
      validate_file(data, ext, declared_type)
    else:
      if not data:
        raise ApiError(422, 'empty_attachment', 'image is empty')
      try:
        mime, ext = image_type(data)
      except ApiError:
        if ext in FILE_TYPES:
          raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT) from None
        raise
    filename = safe_filename(filename, ext)
    digest = hashlib.sha256(data).hexdigest()
    token = secrets.token_hex(24)
    rel = f'{token[:2]}/{token}.{ext}'
    root = self.settings.attachments_path
    root.mkdir(mode=0o700, exist_ok=True)
    path = root / rel
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
      with os.fdopen(fd, 'wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
      with self.db.tx() as c:
        if uploader['kind'] == 'guest' and not self._can_chat(c, conversation_id, uploader):
          raise ApiError(403, 'attachment_forbidden', 'choose an assigned chat for this attachment')
        if conversation_id is not None:
          conv = c.execute('SELECT kind FROM conversations WHERE id=?', (conversation_id,)).fetchone()
          if conv and conv['kind'] == 'human_dm':
            if uploader['kind'] not in ('owner', 'guest') or not self._is_member(c, conversation_id, uploader['id']):
              raise ApiError(403, 'attachment_forbidden', 'you are not in this conversation')
            from .guests import human_dm_peer_status
            other = c.execute('SELECT principal_id FROM conversation_members WHERE conversation_id=? AND principal_id != ?',
                              (conversation_id, uploader['id'])).fetchone()
            peer = self._principal(c, other['principal_id']) if other else None
            ok, reason = human_dm_peer_status(c, uploader, peer)
            if not ok:
              if reason == 'recipient_inactive':
                raise ApiError(409, 'recipient_not_admitted', 'recipient is revoked')
              raise ApiError(403, 'no_shared_scope', 'you no longer share a project or task with this person')
        os.replace(tmp, path)
        cur = c.execute('INSERT INTO attachments(uploader_id, sha256, mime_type, filename, '
                        'size_bytes, storage_relpath, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (uploader['id'], digest, mime, filename, len(data), rel, self.now()))
        if uploader['kind'] == 'guest':
          c.execute('INSERT INTO guest_upload_chats VALUES (?,?)', (cur.lastrowid, conversation_id))
        row = c.execute('SELECT * FROM attachments WHERE id=?', (cur.lastrowid,)).fetchone()
    except BaseException:
      path.unlink(missing_ok=True)
      raise
    finally:
      if os.path.exists(tmp):
        os.unlink(tmp)
    return attachment_view(row, self.settings.attachments_path)

  def read_attachment(self, viewer, aid, include_all=False, *, metadata_only=False):
    with self.db.lock:
      row = self.db.one('SELECT a.*, m.conversation_id, cv.kind AS conversation_kind FROM attachments a '
                        'LEFT JOIN message_attachments ma ON ma.attachment_id=a.id '
                        'LEFT JOIN messages m ON m.id=ma.message_id '
                        'LEFT JOIN conversations cv ON cv.id=m.conversation_id WHERE a.id=?', (aid,))
      if not row:
        raise ApiError(404, 'no_attachment', 'unknown attachment')
      cid = row['conversation_id']
      if cid is None:
        allowed = row['uploader_id'] == viewer['id']
      elif row['conversation_kind'] == 'human_dm':
        allowed = viewer['kind'] in ('owner', 'guest') and self._is_member(self.db.conn, cid, viewer['id'])
      else:
        allowed = include_all or self._can_chat(self.db.conn, cid, viewer)
      if cid is None and allowed and viewer['kind'] == 'guest':
        staged = self.db.one('SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?', (aid,))
        allowed = staged and self._can_chat(self.db.conn, staged[0], viewer)
      if not allowed:
        raise ApiError(403, 'attachment_forbidden', 'attachment is private')
      try:
        path = self.settings.attachments_path / row['storage_relpath']
        if metadata_only:
          path.stat()
          return row, None
        data = path.read_bytes()
      except FileNotFoundError:
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
      return row, data

  def read_attachment_thumbnail(self, viewer, aid, include_all=False):
    """Return (row, bytes, is_webp_thumb) after exact read_attachment auth/scope & existence checks."""
    row, _ = self.read_attachment(viewer, aid, include_all=include_all, metadata_only=True)
    orig_path = self.settings.attachments_path / row['storage_relpath']
    if row['mime_type'] in FILE_TYPES.values():
      try:
        return row, orig_path.read_bytes(), False
      except FileNotFoundError:
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
    digest = row['sha256'] or ''
    cache_path = None
    if _SHA256_RE.fullmatch(digest):
      thumbs_dir = self.settings.thumbs_path
      cache_path = thumbs_dir / f'{digest}_{THUMB_WIDTH}x{THUMB_HEIGHT}.webp'
      try:
        if cache_path.is_file():
          cached = cache_path.read_bytes()
          if cached.startswith(b'RIFF') and cached[8:12] == b'WEBP':
            return row, cached, True
      except OSError:
        pass
    try:
      raw = orig_path.read_bytes()
    except FileNotFoundError:
      raise ApiError(410, 'attachment_gone', 'No longer available') from None
    thumb = _render_webp_thumbnail(raw)
    if thumb is None:
      return row, raw, False
    if cache_path is not None:
      tmp = None
      try:
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache_path.parent, suffix='.tmp')
        with os.fdopen(fd, 'wb') as out:
          out.write(thumb)
        os.replace(tmp, cache_path)
        tmp = None
      except OSError:
        pass
      finally:
        if tmp and os.path.exists(tmp):
          try:
            os.unlink(tmp)
          except OSError:
            pass
    return row, thumb, True

  def prune_orphan_thumbs(self, c=None):
    """Delete cached thumbnails whose content hash is no longer referenced by any attachment."""
    thumbs_dir = self.settings.thumbs_path
    if not thumbs_dir.is_dir():
      return 0
    if c is not None:
      live = {r[0] for r in c.execute('SELECT DISTINCT sha256 FROM attachments')}
    else:
      with self.db.lock:
        live = {r[0] for r in self.db.conn.execute('SELECT DISTINCT sha256 FROM attachments')}
    removed = 0
    for p in list(thumbs_dir.glob('*_*.webp')):
      if not p.is_file():
        continue
      digest = p.name.partition('_')[0]
      if _SHA256_RE.fullmatch(digest) and digest not in live:
        try:
          p.unlink(missing_ok=True)
          removed += 1
        except OSError:
          pass
    return removed

  def validate_attachment_ids(self, ids):
    if ids is None:
      return []
    if (not isinstance(ids, list) or len(ids) > self.settings.max_attachments_per_message
        or any(type(i) is not int or not 0 < i < 2**63 for i in ids) or len(set(ids)) != len(ids)):
      raise ApiError(422, 'bad_attachment_ids', 'expected an ordered list of unique attachment IDs within the limit')
    return ids

  def bind_attachments(self, c, ids, mid, sender_id):
    for position, aid in enumerate(ids):
      row = c.execute('SELECT uploader_id FROM attachments WHERE id=?', (aid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_attachment', 'unknown attachment')
      if row['uploader_id'] != sender_id:
        raise ApiError(403, 'attachment_forbidden', 'only the uploader can send this attachment')
      staged = c.execute('SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?', (aid,)).fetchone()
      if staged and not c.execute('SELECT 1 FROM messages WHERE id=? AND conversation_id=?', (mid, staged[0])).fetchone():
        raise ApiError(403, 'attachment_forbidden', 'attachment belongs to another chat')
      if c.execute('SELECT 1 FROM message_attachments WHERE attachment_id=?', (aid,)).fetchone():
        raise ApiError(409, 'attachment_in_use', 'attachment already belongs to a message')
      c.execute('INSERT INTO message_attachments VALUES (?, ?, ?)', (mid, aid, position))

  def message_attachments(self, mid):
    rows = self.db.all('SELECT a.* FROM message_attachments ma JOIN attachments a '
                       'ON ma.attachment_id=a.id WHERE ma.message_id=? ORDER BY ma.position', (mid,))
    return [attachment_view(row, self.settings.attachments_path) for row in rows]

  def attachment_excerpts(self, ids, c=None):
    summaries = {}
    for row in self._batched(
        'SELECT ma.message_id, a.filename, a.mime_type FROM message_attachments ma '
        'JOIN attachments a ON a.id=ma.attachment_id WHERE ma.message_id IN ({marks}) '
        'ORDER BY ma.message_id, ma.position', ids, c=c):
      mid = row['message_id']
      count, first_file = summaries.get(mid, (0, None))
      if first_file is None and row['mime_type'] in FILE_TYPES.values():
        first_file = row['filename']
      summaries[mid] = (count + 1, first_file)
    return summaries

  def excerpt(self, row, limit, summary=None, mask=None):
    if row['body'].strip():
      return (mask.text(row['body']) if mask else row['body'])[:limit]
    if summary is None:
      summary = self.attachment_excerpts([row['id']]).get(row['id'], (0, None))
    count, first_file = summary
    if first_file:
      return ('[File] ' + (mask.text(first_file) if mask else first_file))[:limit]
    return '[Image]' if count == 1 else f'[Image x{count}]' if count else ''

  def attachment_capabilities(self, c, ids, sender_id):
    if not ids:
      return set()
    rows = c.execute('SELECT uploader_id, mime_type FROM attachments WHERE id IN (' +
                     ','.join('?' for _ in ids) + ')', ids).fetchall()
    if len(rows) != len(ids):
      raise ApiError(404, 'no_attachment', 'unknown attachment')
    if any(r['uploader_id'] != sender_id for r in rows):
      raise ApiError(403, 'attachment_forbidden', 'only the uploader can send this attachment')
    return {'files' if r['mime_type'] in FILE_TYPES.values() else 'images' for r in rows}

  def check_attachment_support(self, target, required):
    if required:
      caps = self.presence_view(target['id'])['capabilities']
      for key in sorted(required):
        if not caps[key]:
          kind = 'file' if key == 'files' else 'image'
          raise ApiError(422, 'recipient_no_' + key,
                         f"{target['display_name']} does not support {kind} attachments")

  def sweep_orphan_attachments(self, c, now):
    rows = c.execute('SELECT id, storage_relpath FROM attachments a WHERE created_at < ? '
                     'AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id)',
                     (now - self.settings.orphan_attachment_ttl_sec,)).fetchall()
    for row in rows:
      try:
        (self.settings.attachments_path / row['storage_relpath']).unlink(missing_ok=True)
      except OSError:
        # A file in use on Windows can be retried on the next sweep.
        continue
      c.execute('DELETE FROM attachments WHERE id=?', (row['id'],))
    if rows:
      self.prune_orphan_thumbs(c)
