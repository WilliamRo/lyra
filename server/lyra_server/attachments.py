"""Disk-backed message attachments. Only authenticated attachment routes expose their contents."""

import hashlib
import io
import os
import re
import secrets
import stat
import tempfile

from .events import ApiError


FILE_TYPES = {'bundle': 'application/x-git-bundle', 'patch': 'text/x-patch', 'txt': 'text/plain'}
FILE_TYPE_HINT = 'Only .bundle, .patch and .txt files'
IMAGE_TYPES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp')
SHELL_TYPE_HINT = 'expected PNG, JPEG, GIF, WebP, UTF-8 .txt or .patch'
SHELL_PENDING_FILES = 16
SHELL_PENDING_BYTES = 80 * 1024 * 1024
WIDGET_GUEST_MAX_FILES = 16
WIDGET_GUEST_MAX_BYTES = 64 * 1024 * 1024
THUMB_WIDTH = 240
THUMB_HEIGHT = 144
THUMB_MAX_PIXELS = 40_000_000
THUMB_QUALITY = 80
VIEW_MAX_EDGE = 2048
VIEW_QUALITY = 85
WHOLE_FILE_MAX = 64 * 1024 * 1024
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


def file_extension(name):
  leaf = (name or '').replace(chr(92), '/').rsplit('/', 1)[-1]
  return leaf.rpartition('.')[2].lower() if '.' in leaf else ''


def validate_file(data, ext, declared, *, hint=FILE_TYPE_HINT):
  if declared != FILE_TYPES[ext]:
    raise ApiError(415, 'unsupported_media_type', hint)
  if ext == 'bundle':
    if data.partition(b'\n')[0] not in (b'# v2 git bundle', b'# v3 git bundle'):
      raise ApiError(415, 'unsupported_media_type', hint)
  else:
    try:
      data.decode('utf-8')
    except UnicodeDecodeError:
      raise ApiError(415, 'unsupported_media_type', hint) from None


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


def _normalize_webp_mode(opened, img):
  """Convert image to RGB or RGBA before resizing, preserving PNG tRNS keyed transparency."""
  opened_info = getattr(opened, 'info', None) or {}
  img_info = getattr(img, 'info', None) or {}
  trns = opened_info.get('transparency')
  if trns is None:
    trns = img_info.get('transparency')
  has_trns = (
    bool(getattr(opened, 'has_transparency_data', False))
    or bool(getattr(img, 'has_transparency_data', False))
    or trns is not None
  )
  mode = img.mode
  if mode in ('RGBA', 'LA', 'PA', 'RGBa', 'La'):
    return img if mode == 'RGBA' else img.convert('RGBA')
  if has_trns:
    if mode == 'P':
      if trns is not None and 'transparency' not in img_info:
        img.info['transparency'] = trns
      return img.convert('RGBA')
    if mode == 'L' and type(trns) is int and 0 <= trns <= 255:
      alpha = img.point([0 if i == trns else 255 for i in range(256)])
      rgba = img.convert('RGBA')
      rgba.putalpha(alpha)
      return rgba
    if mode == 'RGB' and isinstance(trns, tuple) and len(trns) == 3 \
        and all(type(v) is int and 0 <= v <= 255 for v in trns):
      from PIL import ImageChops
      r, g, b = img.split()
      mr = r.point([0 if i == trns[0] else 255 for i in range(256)])
      mg = g.point([0 if i == trns[1] else 255 for i in range(256)])
      mb = b.point([0 if i == trns[2] else 255 for i in range(256)])
      alpha = ImageChops.lighter(ImageChops.lighter(mr, mg), mb)
      rgba = img.convert('RGBA')
      rgba.putalpha(alpha)
      return rgba
    return None
  return img if mode == 'RGB' else img.convert('RGB')


def _render_webp(raw, *, size, quality, fit_exact=False, reject_animated=False, require_smaller=False):
  """Generate a resized WebP rendition using optional Pillow; return None to fall back cleanly."""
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
        if reject_animated:
          return None
        opened.seek(0)
      img = _normalize_webp_mode(opened, ImageOps.exif_transpose(opened))
      if img is None:
        return None
      resampling = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')
      max_w, max_h = size
      if img.width > max_w or img.height > max_h:
        if fit_exact and img.width >= max_w and img.height >= max_h:
          img = ImageOps.fit(img, (max_w, max_h), method=resampling)
        else:
          img.thumbnail((max_w, max_h), resampling)
      buf = io.BytesIO()
      # Strip EXIF/ICC metadata by omitting exif/icc_profile kwargs.
      img.save(buf, format='WEBP', quality=quality, method=4)
      out = buf.getvalue()
      if require_smaller and (not out or len(out) >= len(raw)):
        return None
      return out
  except Exception:
    return None


def _render_webp_thumbnail(raw):
  """Generate a 240x144 WebP thumbnail using optional Pillow; return None to fall back cleanly."""
  return _render_webp(raw, size=(THUMB_WIDTH, THUMB_HEIGHT), quality=THUMB_QUALITY, fit_exact=True)


def _render_webp_viewer(raw):
  """Generate a <=2048px WebP viewer rendition using optional Pillow; return None to fall back cleanly."""
  return _render_webp(raw, size=(VIEW_MAX_EDGE, VIEW_MAX_EDGE), quality=VIEW_QUALITY,
                      reject_animated=True, require_smaller=True)


def is_large_row(row):
  """Task #465: these came in through the large-file upload, whatever their size. They are only ever streamed."""
  return row['storage_relpath'].endswith('.bin')


def attachment_view(row, root, *, store_down=False):
  view = {k: row[k] for k in ('id', 'mime_type', 'filename', 'size_bytes', 'sha256', 'created_at')}
  view['url'] = f'/api/v1/attachments/{row["id"]}'
  if row['mime_type'] not in IMAGE_TYPES:
    on_disk = (root / row['storage_relpath']).is_file()
    rstate = row['remote_state'] if 'remote_state' in row.keys() else None
    remote_ok = rstate in ('checked', 'moved')
    view.update(kind='file', available=row['removed_at'] is None and (on_disk or remote_ok))
    if row['removed_at'] is None and not on_disk and remote_ok and store_down:
      sha = row['sha256'] or ''
      bk_here = bool(sha and (root.parent / 'backups' / 'files' / sha[:2] / sha).is_file())
      if not bk_here:
        view['away'] = True
  if row['removed_at'] is not None:
    view['removed'] = True
  return view


def file_upload(name, declared):
  # Older image clients send raw bytes with an arbitrary name and a generic content type.
  if declared in IMAGE_TYPES:
    return False
  return declared in FILE_TYPES.values() or (file_extension(name) in FILE_TYPES
      and declared not in (None, 'application/octet-stream', 'application/json'))


def shell_attachment_limits(settings):
  """The remote may configure stricter limits than the joined-chat protocol."""
  return {
    'max_attachment_bytes': min(settings.max_attachment_bytes, 10 * 1024 * 1024),
    'max_file_attachment_bytes': min(settings.max_file_attachment_bytes, 2 * 1024 * 1024),
    'max_attachments_per_message': min(settings.max_attachments_per_message, 8),
    'max_attachments_per_widget': min(settings.max_attachments_per_widget, WIDGET_GUEST_MAX_FILES),
    'max_widget_media_bytes': min(settings.max_widget_media_bytes, WIDGET_GUEST_MAX_BYTES),
    'max_pending_attachments': SHELL_PENDING_FILES,
    'max_pending_attachment_bytes': SHELL_PENDING_BYTES,
  }


def shell_upload_limit(settings, name, mime):
  limits = shell_attachment_limits(settings)
  ext = file_extension(name)
  if ext in ('txt', 'patch') and mime == FILE_TYPES[ext]:
    return limits['max_file_attachment_bytes']
  if ext not in FILE_TYPES and mime in IMAGE_TYPES:
    return limits['max_attachment_bytes']
  raise ApiError(415, 'unsupported_media_type', SHELL_TYPE_HINT)


class AttachmentMixin:
  def _read_whole(self, row):
    """The only way attachment bytes get into memory: images and the small text types, up to a fixed size."""
    if is_large_row(row) or row['mime_type'] not in (*IMAGE_TYPES, *FILE_TYPES.values()):
      raise ApiError(415, 'unsupported_media_type', 'this file has no preview; download it instead')
    limit = max(WHOLE_FILE_MAX, self.settings.max_attachment_bytes, self.settings.max_file_attachment_bytes)
    try:
      path = self.settings.attachments_path / row['storage_relpath']      # a stored file never changes
      if path.stat().st_size > limit:
        raise ApiError(413, 'attachment_too_large', 'this file is too large to open here')
      return path.read_bytes()
    except FileNotFoundError:
      raise ApiError(410, 'attachment_gone', 'No longer available') from None

  def _require_upload_chat(self, c, uploader, conversation_id):
    if conversation_id is None:
      return
    conv = c.execute('SELECT kind FROM conversations WHERE id=?', (conversation_id,)).fetchone()
    if conv and conv['kind'] == 'agent_guest':
      if uploader['kind'] == 'guest':
        from .guests import guest_one_way
        raise guest_one_way()
      if not self._is_member(c, conversation_id, uploader['id']):
        raise ApiError(403, 'attachment_forbidden', 'you are not in this conversation')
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

  def upload_attachment(self, uploader, data, filename=None, conversation_id=None, declared_type=None):
    if 'guest_digest' in uploader.keys():
      from .guest_tokens import invalid_guest_token
      raise invalid_guest_token()
    ext = file_extension(filename)
    is_file = file_upload(filename, declared_type)
    shell = 'shell_session_hash' in uploader.keys()
    if shell:
      limit = shell_upload_limit(self.settings, filename, declared_type)
    else:
      limit = self.settings.max_file_attachment_bytes if is_file else self.settings.max_attachment_bytes
    if len(data) > limit:
      raise ApiError(413, 'attachment_too_large', 'attachment exceeds the upload limit')
    if is_file:
      if ext not in FILE_TYPES:
        raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT)
      mime = FILE_TYPES[ext]
      validate_file(data, ext, declared_type, hint=SHELL_TYPE_HINT if shell else FILE_TYPE_HINT)
    else:
      if not data:
        raise ApiError(422, 'empty_attachment', 'image is empty')
      try:
        mime, ext = image_type(data)
      except ApiError:
        if ext in FILE_TYPES:
          raise ApiError(415, 'unsupported_media_type', FILE_TYPE_HINT) from None
        raise
      if shell and mime != declared_type:
        raise ApiError(415, 'unsupported_media_type', 'image does not match Content-Type')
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
        if shell:
          self.require_guest_post_chat(c, uploader, conversation_id)
          # Count all outstanding files for this guest across sessions and chats.
          # Serialize the check with insertion so concurrent uploads cannot overbook.
          count, used = c.execute(
            'SELECT count(*), coalesce(sum(size_bytes), 0) FROM attachments a WHERE uploader_id=? '
            'AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id) '
            'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
            'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
            'AND NOT EXISTS (SELECT 1 FROM widget_share_media wsm JOIN widget_shares ws ON ws.id=wsm.share_id '
            'WHERE wsm.attachment_id=a.id AND ws.revoked_at IS NULL AND (ws.expires_at IS NULL OR ws.expires_at > ?))',
            (uploader['id'], self.now())).fetchone()
          if count >= SHELL_PENDING_FILES or used + len(data) > SHELL_PENDING_BYTES:
            raise ApiError(409, 'pending_attachment_limit', 'too many pending attachments or bytes')
        elif uploader['kind'] == 'guest' and not self._can_chat(c, conversation_id, uploader):
          raise ApiError(403, 'attachment_forbidden', 'choose an assigned chat for this attachment')
        if not shell:
          self._require_upload_chat(c, uploader, conversation_id)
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

  def _attachment_row(self, viewer, aid, include_all):
    # Caller holds a read snapshot or db.lock. Also used to recheck after file / preview I/O.
    if 'shell_session_hash' in viewer.keys():
      self.guest_shell_session_now(self.db.conn, viewer)
    elif 'guest_digest' in viewer.keys():
      self.guest_ceiling_now(self.db.conn, viewer)
    row = self.db.one(
      'WITH resolved AS ('
      '  SELECT a.*, '
      '    m.id AS msg_id, '
      '    m.message_kind AS msg_kind, '
      '    m.comment_thread_id AS msg_comment_thread_id, '
      '    m.conversation_id AS msg_cid, '
      '    COALESCE(m.conversation_id, '
      '      (SELECT wm.conversation_id FROM widget_attachments wa '
      '       JOIN messages wm ON wm.id=wa.widget_message_id '
      '       WHERE wa.attachment_id=a.id ORDER BY wa.widget_message_id ASC LIMIT 1)'
      '    ) AS resolved_cid '
      '  FROM attachments a '
      '  LEFT JOIN message_attachments ma ON ma.attachment_id=a.id '
      '  LEFT JOIN messages m ON m.id=ma.message_id '
      '  WHERE a.id=?'
      ') '
      'SELECT resolved.*, resolved.resolved_cid AS conversation_id, cv.kind AS conversation_kind, '
      '  (resolved.msg_cid IS NULL AND resolved.resolved_cid IS NOT NULL) AS widget_only '
      'FROM resolved LEFT JOIN conversations cv ON cv.id=resolved.resolved_cid',
      (aid,),
    )
    if not row:
      raise ApiError(404, 'no_attachment', 'unknown attachment')
    cid = row['conversation_id']
    if cid is None:
      allowed = (row['uploader_id'] == viewer['id']
                 and 'guest_digest' not in viewer.keys()
                 and 'shell_session_hash' not in viewer.keys())
    else:
      owner_dm = row['conversation_kind'] == 'agent_guest' and viewer['kind'] == 'owner'
      allowed = (self._can_chat(self.db.conn, cid, viewer)
                 or self._can_observe(self.db.conn, viewer, row['conversation_kind'], include_all or owner_dm))
    # A Calendar grant is independent of chat membership. A bound upload
    # is no longer a draft, even if the viewer originally uploaded it.
    if cid is None or not allowed:
      links = self.db.one(
        'SELECT count(*), max(e.locked=0 AND coalesce(p.locked,0)=0) '
        'FROM calendar_entry_attachments ca JOIN calendar_entries e ON e.id=ca.entry_id '
        'LEFT JOIN calendar_entries p ON p.id=e.parent_id WHERE ca.attachment_id=?', (aid,))
      if links[0]:
        from .calendar import calendar_allowed
        live = self.db.one('SELECT * FROM principals WHERE id=?', (viewer['id'],))
        allowed = (calendar_allowed(live) and live['kind'] == viewer['kind']
                   and (live['kind'] == 'owner' or links[1]))
    if cid is None and allowed and viewer['kind'] == 'guest':
      staged = self.db.one('SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?', (aid,))
      allowed = staged and self._can_chat(self.db.conn, staged[0], viewer)
    if not allowed:
      raise ApiError(403, 'attachment_forbidden', 'attachment is private')
    if row['msg_id'] is not None and self._is_hidden_quiet_action(
      self.db.conn,
      {'id': row['msg_id'], 'message_kind': row['msg_kind'], 'comment_thread_id': row['msg_comment_thread_id']},
      viewer,
    ):
      raise ApiError(404, 'no_attachment', 'unknown attachment')
    return row

  def read_attachment(self, viewer, aid, include_all=False, *, metadata_only=False):
    with self.db.read():
      row = self._attachment_row(viewer, aid, include_all)
      path = self.settings.attachments_path / row['storage_relpath']
    if row['removed_at'] is not None:
      raise ApiError(410, 'attachment_removed', 'This file was removed')
    # Release the snapshot before touching the disk so attachment I/O never stalls API or SSE traffic.
    # Large files come back without bytes: the caller streams them.
    if metadata_only or is_large_row(row):
      try:
        path.stat()
        return row, None
      except FileNotFoundError:
        if is_large_row(row):
          rrow = self.db.one('SELECT state FROM remote_files WHERE sha256=?', (row['sha256'],))
          if rrow is not None and rrow['state'] in ('checked', 'moved'):
            return row, None
          if rrow is not None and rrow['state'] == 'copying':
            bk = self.settings.db_path.parent / 'backups' / 'files' / row['sha256'][:2] / row['sha256']
            if bk.is_file():
              return row, None
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
    return row, self._read_whole(row)

  def _serve_cached_webp_for_row(self, row, suffix, renderer, *, require_smaller=False):
    """Render/read a content-addressed WebP rendition for an already-authorized attachment row."""
    if row['mime_type'] not in IMAGE_TYPES:
      return row, self._read_whole(row), False
    digest = row['sha256'] or ''
    cache_path = None
    if _SHA256_RE.fullmatch(digest):
      cache_path = self.settings.thumbs_path / f'{digest}_{suffix}.webp'
      try:
        if cache_path.is_file():
          cached = cache_path.read_bytes()
          if cached.startswith(b'RIFF') and cached[8:12] == b'WEBP':
            return row, cached, True
      except OSError:
        pass
    raw = self._read_whole(row)
    rendered = renderer(raw)
    if rendered is None or (require_smaller and len(rendered) >= len(raw)):
      return row, raw, False
    if cache_path is not None:
      tmp = None
      try:
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache_path.parent, suffix='.tmp')
        with os.fdopen(fd, 'wb') as out:
          out.write(rendered)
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
    return row, rendered, True

  def _serve_attachment_thumbnail_row(self, row):
    return self._serve_cached_webp_for_row(row, f'{THUMB_WIDTH}x{THUMB_HEIGHT}', _render_webp_thumbnail)

  def _serve_attachment_viewer_row(self, row):
    return self._serve_cached_webp_for_row(
      row, f'view_{VIEW_MAX_EDGE}', _render_webp_viewer, require_smaller=True,
    )

  def read_attachment_thumbnail(self, viewer, aid, include_all=False):
    """Return (row, bytes, is_webp_thumb) after exact read_attachment auth/scope & existence checks."""
    row, _ = self.read_attachment(viewer, aid, include_all=include_all, metadata_only=True)
    return self._serve_attachment_thumbnail_row(row)

  def read_attachment_viewer(self, viewer, aid, include_all=False):
    """Return (row, bytes, is_webp_view) after exact read_attachment auth/scope & existence checks."""
    row, _ = self.read_attachment(viewer, aid, include_all=include_all, metadata_only=True)
    return self._serve_attachment_viewer_row(row)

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

  def bind_attachments(self, c, ids, mid, sender_id, *, shell=False):
    large_sent = False
    for position, aid in enumerate(ids):
      row = c.execute('SELECT uploader_id, sha256, storage_relpath, filename, mime_type, size_bytes, created_at '
                      'FROM attachments WHERE id=?', (aid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_attachment', 'unknown attachment')
      if row['uploader_id'] != sender_id:
        raise ApiError(403, 'attachment_forbidden', 'only the uploader can send this attachment')
      staged = c.execute('SELECT conversation_id FROM guest_upload_chats WHERE attachment_id=?', (aid,)).fetchone()
      if shell and not staged:
        raise ApiError(403, 'attachment_forbidden', 'attachment has no assigned chat')
      if staged and not c.execute('SELECT 1 FROM messages WHERE id=? AND conversation_id=?', (mid, staged[0])).fetchone():
        raise ApiError(403, 'attachment_forbidden', 'attachment belongs to another chat')
      if c.execute('SELECT 1 FROM calendar_entry_attachments WHERE attachment_id=?', (aid,)).fetchone():
        raise ApiError(409, 'attachment_in_use', 'This file is already in use')
      if c.execute('SELECT 1 FROM message_attachments WHERE attachment_id=?', (aid,)).fetchone():
        raise ApiError(409, 'attachment_in_use', 'attachment already belongs to a message')
      if c.execute('SELECT 1 FROM widget_attachments WHERE attachment_id=? LIMIT 1', (aid,)).fetchone():
        raise ApiError(409, 'attachment_in_use', 'attachment already belongs to a widget')
      if c.execute(
        'SELECT 1 FROM widget_share_media wsm JOIN widget_shares ws ON ws.id=wsm.share_id '
        'WHERE wsm.attachment_id=? AND ws.revoked_at IS NULL AND (ws.expires_at IS NULL OR ws.expires_at > ?) LIMIT 1',
        (aid, self.now()),
      ).fetchone():
        raise ApiError(409, 'attachment_in_use', 'attachment belongs to an active widget share')
      if shell:
        # A guest may also have staged a file via the local cookie client.
        if row['size_bytes'] > shell_upload_limit(self.settings, row['filename'], row['mime_type']):
          raise ApiError(413, 'attachment_too_large', 'attachment exceeds the upload limit')
        if row['created_at'] < self.now() - self.settings.orphan_attachment_ttl_sec:
          raise ApiError(410, 'attachment_gone', 'No longer available')
      # A lost file can leave a live row. Check only after authorization and
      # reject the entire send before binding a broken attachment.
      src_path = self.settings.attachments_path / row['storage_relpath']
      try:
        info = src_path.stat()
      except FileNotFoundError:
        raise ApiError(410, 'attachment_gone', 'No longer available') from None
      if shell and (not stat.S_ISREG(info.st_mode) or info.st_size != row['size_bytes']):
        raise ApiError(410, 'attachment_gone', 'No longer available')
      if is_large_row(row):
        large_sent = True
        self._resurrect_lost_on_send(c, row['sha256'], src_path)
      c.execute('INSERT INTO message_attachments VALUES (?, ?, ?)', (mid, aid, position))
    if large_sent:
      self._wake_external_worker()

  def message_attachments(self, mid):
    rows = self.db.all('SELECT a.*, rf.state AS remote_state FROM message_attachments ma JOIN attachments a '
                       'ON ma.attachment_id=a.id LEFT JOIN remote_files rf ON rf.sha256=a.sha256 '
                       'WHERE ma.message_id=? ORDER BY ma.position', (mid,))
    down = self.external_store_down()
    return [attachment_view(row, self.settings.attachments_path, store_down=down) for row in rows]

  def attachment_excerpts(self, ids, c=None):
    summaries = {}
    for row in self._batched(
        'SELECT ma.message_id, a.filename, a.mime_type FROM message_attachments ma '
        'JOIN attachments a ON a.id=ma.attachment_id WHERE ma.message_id IN ({marks}) '
        'ORDER BY ma.message_id, ma.position', ids, c=c):
      mid = row['message_id']
      count, first_file = summaries.get(mid, (0, None))
      if first_file is None and row['mime_type'] not in IMAGE_TYPES:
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

  def sweep_orphan_attachments(self, c, now):
    rows = c.execute('SELECT id, storage_relpath FROM attachments a WHERE created_at < ? '
                     'AND NOT EXISTS (SELECT 1 FROM message_attachments ma WHERE ma.attachment_id=a.id) '
                     'AND NOT EXISTS (SELECT 1 FROM calendar_entry_attachments ca WHERE ca.attachment_id=a.id) '
                     'AND NOT EXISTS (SELECT 1 FROM widget_attachments wa WHERE wa.attachment_id=a.id) '
                     'AND NOT EXISTS (SELECT 1 FROM widget_share_media wsm JOIN widget_shares ws ON ws.id=wsm.share_id '
                     'WHERE wsm.attachment_id=a.id AND ws.revoked_at IS NULL '
                     'AND (ws.expires_at IS NULL OR ws.expires_at > ?))',
                     (now - self.settings.orphan_attachment_ttl_sec, now)).fetchall()
    for row in rows:
      try:
        (self.settings.attachments_path / row['storage_relpath']).unlink(missing_ok=True)
      except OSError:
        # A file in use on Windows can be retried on the next sweep.
        continue
      c.execute('DELETE FROM attachments WHERE id=?', (row['id'],))
    if rows:
      self.prune_orphan_thumbs(c)
