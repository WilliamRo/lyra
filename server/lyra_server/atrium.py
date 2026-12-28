# =============================================================================
# atrium.py: Atrium (中庭) pinned widget launcher, folders, governance & audit.
# =============================================================================

import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata
from urllib.parse import urlsplit

from .attachments import _normalize_webp_mode
from .db import dumps, loads
from .events import ApiError
from .guest_redact import reject_secrets
from .guests import GUEST_CONVS, guest_conv_allowed
from .security import LoginThrottle


ATRIUM_MAX_ITEMS = 64
ATRIUM_MAX_REMOTE_ITEMS = 32
ATRIUM_GUEST_MAX_ITEMS = 24
ATRIUM_MAX_FOLDERS = 16
ATRIUM_MAX_ITEMS_PER_FOLDER = 24
ATRIUM_MAX_OPS_PER_BATCH = 32
ATRIUM_TEXT_MAX = 40
ATRIUM_CACHED_TITLE_MAX = 80
ATRIUM_CLIENT_OP_ID_MAX = 128
ATRIUM_TEMP_ID_MAX = 64
ATRIUM_SORT_STEP = 1024
_CALENDAR_REF = ('native', 'calendar')
ATRIUM_OWNER_RATE_PER_MIN = 120
ATRIUM_CURATOR_RATE_PER_MIN = 30
ATRIUM_GUEST_RATE_PER_MIN = 30

ATRIUM_ICON_MIN_DIM = 32
ATRIUM_ICON_MAX_DIM = 4096
ATRIUM_ICON_MAX_PIXELS = 16_000_000
ATRIUM_ICON_OUT_SIZE = 256
ATRIUM_ICON_MAX_OUT_BYTES = 65536
ATRIUM_ICON_ALPHA_THRESHOLD = 250
ATRIUM_ICON_CONTAIN_EDGE_RATIO = 0.06
ATRIUM_ICON_ORPHAN_GRACE_SEC = 3600
ATRIUM_ICON_ALLOWED_MIMES = frozenset({'image/png', 'image/jpeg', 'image/webp'})
ATRIUM_ICON_WEBP_QUALITIES = (90, 82, 74, 65, 55, 45, 35)
_PIL_MIN_VERSION = (10, 0, 1)

# Monochrome glyph catalog: 25 domain glyphs + spark fallback (26 total).
ATRIUM_GLYPHS = (
  'cards', 'dice', 'board', 'trophy',
  'note', 'radio', 'camera',
  'chart', 'trend', 'pulse', 'poll',
  'checklist', 'calendar', 'timer', 'chat',
  'doc', 'book', 'map', 'globe',
  'flask', 'code', 'term', 'palette',
  'traffic', 'server',
  'spark',
)
ATRIUM_GLYPH_SET = frozenset(ATRIUM_GLYPHS)

# Dario's 12 muted editorial tones: 11 pickable (hashed mod 11 for auto) + graphite fallback.
ATRIUM_PICKABLE_TONES = (
  'slate', 'ink', 'dusk', 'plum', 'rose', 'clay',
  'ochre', 'olive', 'sage', 'teal', 'harbour',
)
ATRIUM_FALLBACK_TONE = 'graphite'
ATRIUM_TONES = ATRIUM_PICKABLE_TONES + (ATRIUM_FALLBACK_TONE,)
ATRIUM_TONE_SET = frozenset(ATRIUM_TONES)

# First-rule-wins deterministic keyword table from Dario's Round 1/2 visual spec.
ATRIUM_ICON_KEYWORDS = (
  (('poker', "hold'em", 'card'), 'cards'),
  (('dice', 'roll'), 'dice'),
  (('chess', 'board', 'grid'), 'board'),
  (('score', 'leaderboard'), 'trophy'),
  (('music', 'audio', 'player', 'playlist', 'song'), 'note'),
  (('radio', 'stream', 'broadcast'), 'radio'),
  (('photo', 'image', 'gallery', 'camera'), 'camera'),
  (('chart', 'stats', 'bar'), 'chart'),
  (('trend', 'forecast', 'growth'), 'trend'),
  (('monitor', 'status', 'vitals', 'eeg'), 'pulse'),
  (('poll', 'vote', 'survey'), 'poll'),
  (('todo', 'checklist', 'tasks'), 'checklist'),
  (('calendar', 'schedule'), 'calendar'),
  (('timer', 'pomodoro', 'countdown', 'clock'), 'timer'),
  (('chat', 'thread'), 'chat'),
  (('report', 'doc', 'spec'), 'doc'),
  (('book', 'reading', 'paper'), 'book'),
  (('map', 'route', 'location'), 'map'),
  (('world', 'translate', 'globe'), 'globe'),
  (('lab', 'experiment'), 'flask'),
  (('code', 'diff', 'snippet'), 'code'),
  (('terminal', 'shell', 'log'), 'term'),
  (('draw', 'design', 'colour', 'palette'), 'palette'),
)
_ATRIUM_KEYWORD_RULES = tuple(
  (
    tuple(re.compile(r'(?<![a-z0-9])' + re.escape(kw) + r'(?:s)?(?![a-z0-9])') for kw in keywords),
    glyph,
  )
  for keywords, glyph in ATRIUM_ICON_KEYWORDS
)

_GLYPH_REF_RE = re.compile(r'^glyph:([a-z][a-z0-9-]{0,31}):([a-z][a-z0-9-]{0,15})$')
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_SHA256_REF_RE = re.compile(r'^sha256:([0-9a-f]{64})$')
_BIDI_CHARS = frozenset({
  '\u061c', '\u200e', '\u200f',
  '\u202a', '\u202b', '\u202c', '\u202d', '\u202e',
  '\u2066', '\u2067', '\u2068', '\u2069',
})

_OP_ALLOWED_KEYS = {
  'native': frozenset({'op', 'id', 'pinned', 'header', 'mobile'}),
  'pin': frozenset({'op', 'widget_message_id', 'label', 'icon_ref', 'folder_id', 'before'}),
  'unpin': frozenset({'op', 'item_id'}),
  'move': frozenset({'op', 'target', 'folder_id', 'before'}),
  'set_label': frozenset({'op', 'item_id', 'label'}),
  'set_icon': frozenset({'op', 'item_id', 'icon_ref'}),
  'folder_create': frozenset({'op', 'name', 'before', 'temp_id'}),
  'folder_rename': frozenset({'op', 'folder_id', 'name'}),
  'folder_delete': frozenset({'op', 'folder_id', 'items'}),
  'lock': frozenset({'op', 'target', 'locked'}),
  'remote_pin': frozenset({
    'op', 'saved_guest_org_id', 'remote_conv_id', 'remote_message_id',
    'cached_title', 'label', 'icon_ref', 'folder_id', 'before',
  }),
  'remote_unpin': frozenset({'op', 'remote_item_id'}),
  'remote_set_label': frozenset({'op', 'remote_item_id', 'label'}),
  'remote_set_icon': frozenset({'op', 'remote_item_id', 'icon_ref'}),
}
_REMOTE_ONLY_OPS = frozenset({'remote_pin', 'remote_unpin', 'remote_set_label', 'remote_set_icon'})
_GUEST_ALLOWED_OPS = frozenset({'pin', 'unpin', 'move', 'set_label', 'set_icon'})


def _org_display_name(memo_name, server_url):
  """Safe display label for a joined org: memo_name or hostname only (never credentials/username)."""
  cleaned = str(memo_name or '').strip()
  if cleaned:
    return cleaned
  try:
    host = urlsplit(str(server_url or '')).hostname
  except ValueError:
    host = None
  return host or 'Joined org'


def _remote_auto_icon_seed(saved_guest_org_id, remote_message_id):
  return f'org:{saved_guest_org_id}:msg:{remote_message_id}'


def _ops_touch_native(ops):
  return any(op['op'] == 'native' or any(
    isinstance(op.get(key), dict) and op[key].get('kind') == 'native' for key in ('target', 'before')
  ) for op in ops)


def _ops_touch_remote(ops):
  for op in ops:
    if not isinstance(op, dict):
      continue
    if op.get('op') in _REMOTE_ONLY_OPS:
      return True
    for ref_key in ('target', 'before'):
      ref = op.get(ref_key)
      if isinstance(ref, dict) and ref.get('kind') == 'remote_item':
        return True
  return False


def fnv1a_32(value):
  """Standard 32-bit FNV-1a hash over UTF-8 bytes of str(value)."""
  h = 0x811C9DC5
  for b in str(value).encode('utf-8'):
    h ^= b
    h = (h * 0x01000193) & 0xFFFFFFFF
  return h


def resolve_auto_icon_ref(message_id, title):
  """Deterministically resolve 'auto' to an explicit glyph:<id>:<tone>."""
  text = (title or '').lower()
  glyph = 'spark'
  for patterns, candidate in _ATRIUM_KEYWORD_RULES:
    if any(rx.search(text) for rx in patterns):
      glyph = candidate
      break
  tone = ATRIUM_PICKABLE_TONES[fnv1a_32(message_id) % len(ATRIUM_PICKABLE_TONES)]
  return f'glyph:{glyph}:{tone}'


def _parse_pil_version(raw):
  parts = []
  for tok in str(raw or '').split('.')[:3]:
    m = re.match(r'^(\d+)', tok)
    if not m:
      break
    parts.append(int(m.group(1)))
  while len(parts) < 3:
    parts.append(0)
  return tuple(parts[:3])


def _pillow_webp():
  """Require Pillow >= 10.0.1 with WebP encoding support; fail closed with 503 otherwise."""
  try:
    import PIL
    from PIL import Image, ImageOps, features
  except ImportError:
    raise ApiError(503, 'image_processing_unavailable', 'Icon uploads are unavailable on this server.') from None
  ver = _parse_pil_version(getattr(PIL, '__version__', ''))
  has_webp = False
  try:
    has_webp = bool(features.check('webp'))
  except Exception:
    has_webp = False
  if ver < _PIL_MIN_VERSION or not has_webp:
    raise ApiError(503, 'image_processing_unavailable', 'Icon uploads are unavailable on this server.')
  return Image, ImageOps


def _detect_icon_mime(data):
  if data.startswith(b'\x89PNG\r\n\x1a\n'):
    return 'image/png'
  if data.startswith(b'\xff\xd8\xff'):
    return 'image/jpeg'
  if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
    return 'image/webp'
  return None


def _edge_alpha_fit(rgba):
  w, h = rgba.size
  alpha = rgba.getchannel('A')
  chunks = [alpha.crop((0, 0, w, 1)).tobytes()]
  if h > 1:
    chunks.append(alpha.crop((0, h - 1, w, h)).tobytes())
  if h > 2:
    chunks.append(alpha.crop((0, 1, 1, h - 1)).tobytes())
    if w > 1:
      chunks.append(alpha.crop((w - 1, 1, w, h - 1)).tobytes())
  total = sum(len(ch) for ch in chunks)
  transparent = sum(1 for ch in chunks for b in ch if b < ATRIUM_ICON_ALPHA_THRESHOLD)
  return 'contain' if (total > 0 and (transparent / total) > ATRIUM_ICON_CONTAIN_EDGE_RATIO) else 'cover'


def sanitize_atrium_icon(raw, declared_mime):
  """Validate and re-encode a static PNG/JPEG/WebP upload into a canonical 256x256 WebP (<= 64 KiB)."""
  if not raw:
    raise ApiError(422, 'empty_icon', 'Image is empty.')
  Image, ImageOps = _pillow_webp()
  detected = _detect_icon_mime(raw)
  norm_declared = (declared_mime or '').split(';', 1)[0].strip().lower()
  if detected not in ATRIUM_ICON_ALLOWED_MIMES or norm_declared != detected:
    raise ApiError(415, 'unsupported_media_type', 'Use a PNG, JPEG or WebP image.')
  bomb_exc = getattr(Image, 'DecompressionBombError', ValueError)
  resampling = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS')
  try:
    # Explicit header dimension/pixel checks (32..4096 px, <= 16 MP) run before opened.load(),
    # so we catch DecompressionBombError directly without mutating global MAX_IMAGE_PIXELS or
    # process-wide warning filters (warnings.catch_warnings() is not thread-safe).
    with Image.open(io.BytesIO(raw), formats=['PNG', 'JPEG', 'WEBP']) as opened:
      expected_fmt = {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WEBP'}.get(detected)
      if (getattr(opened, 'format', '') or '').upper() != expected_fmt:
        raise ApiError(415, 'unsupported_media_type', 'Use a PNG, JPEG or WebP image.')
      w, h = opened.size
      if w < ATRIUM_ICON_MIN_DIM or h < ATRIUM_ICON_MIN_DIM:
        raise ApiError(422, 'icon_dimensions', 'Use an image at least 32 \u00d7 32 px.')
      if w > ATRIUM_ICON_MAX_DIM or h > ATRIUM_ICON_MAX_DIM or (w * h) > ATRIUM_ICON_MAX_PIXELS:
        raise ApiError(422, 'icon_dimensions', 'Use an image up to 4096 \u00d7 4096 px.')
      if getattr(opened, 'is_animated', False) or getattr(opened, 'n_frames', 1) > 1:
        raise ApiError(422, 'icon_animated', "Animated images aren't supported.")
      opened.load()
      img = ImageOps.exif_transpose(opened)
      tw, th = img.size
      if tw < ATRIUM_ICON_MIN_DIM or th < ATRIUM_ICON_MIN_DIM:
        raise ApiError(422, 'icon_dimensions', 'Use an image at least 32 \u00d7 32 px.')
      if tw > ATRIUM_ICON_MAX_DIM or th > ATRIUM_ICON_MAX_DIM or (tw * th) > ATRIUM_ICON_MAX_PIXELS:
        raise ApiError(422, 'icon_dimensions', 'Use an image up to 4096 \u00d7 4096 px.')
      if img.mode in ('I;16', 'I;16L', 'I;16B', 'I;16N', 'I'):
        rgba = img.convert('I').point(lambda v: v * (1 / 256)).convert('L').convert('RGBA')
      elif img.mode == 'CMYK':
        rgba = img.convert('RGB').convert('RGBA')
      else:
        norm = _normalize_webp_mode(opened, img)
        rgba = img.convert('RGBA') if norm is None else (norm if norm.mode == 'RGBA' else norm.convert('RGBA'))
  except ApiError:
    raise
  except bomb_exc:
    raise ApiError(422, 'icon_dimensions', 'Use an image up to 4096 \u00d7 4096 px.') from None
  except Exception:
    raise ApiError(422, 'bad_icon_image', 'Could not read that image.') from None

  fit = _edge_alpha_fit(rgba)
  if fit == 'contain':
    cw, ch = rgba.size
    scale = ATRIUM_ICON_OUT_SIZE / float(max(cw, ch))
    nw = max(1, min(ATRIUM_ICON_OUT_SIZE, int(round(cw * scale))))
    nh = max(1, min(ATRIUM_ICON_OUT_SIZE, int(round(ch * scale))))
    scaled = rgba.resize((nw, nh), resampling)
    out_img = Image.new('RGBA', (ATRIUM_ICON_OUT_SIZE, ATRIUM_ICON_OUT_SIZE), (0, 0, 0, 0))
    out_img.paste(scaled, ((ATRIUM_ICON_OUT_SIZE - nw) // 2, (ATRIUM_ICON_OUT_SIZE - nh) // 2), scaled)
  else:
    out_img = ImageOps.fit(rgba, (ATRIUM_ICON_OUT_SIZE, ATRIUM_ICON_OUT_SIZE), method=resampling)
    if out_img.getchannel('A').getextrema()[0] == 255:
      out_img = out_img.convert('RGB')

  for quality in ATRIUM_ICON_WEBP_QUALITIES:
    buf = io.BytesIO()
    # Omit exif, icc_profile, and xmp so all source metadata is stripped.
    out_img.save(buf, format='WEBP', quality=quality, method=4)
    out_bytes = buf.getvalue()
    if out_bytes and len(out_bytes) <= ATRIUM_ICON_MAX_OUT_BYTES:
      return out_bytes, hashlib.sha256(out_bytes).hexdigest(), fit, ATRIUM_ICON_OUT_SIZE, ATRIUM_ICON_OUT_SIZE
  raise ApiError(422, 'icon_too_complex', 'That image is too detailed. Try a simpler one.')


def _write_atrium_icon_file(dest, out_bytes):
  dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix='.upload-')
  try:
    with os.fdopen(fd, 'wb') as fh:
      fh.write(out_bytes)
      fh.flush()
      os.fsync(fh.fileno())
    os.replace(tmp, dest)
  finally:
    Path(tmp).unlink(missing_ok=True)


def _clean_uploaded_icon_name(explicit_name, filename):
  if explicit_name is not None:
    return _clean_atrium_text(explicit_name, 'name')
  leaf = (filename or '').replace('\\', '/').rsplit('/', 1)[-1]
  stem = leaf.rsplit('.', 1)[0] if '.' in leaf else leaf
  candidate = stem[:ATRIUM_TEXT_MAX].strip()
  if not candidate:
    return 'Custom icon'
  try:
    return _clean_atrium_text(candidate, 'name')
  except ApiError:
    return 'Custom icon'


def validate_icon_ref(raw, *, c=None, message_id=None, title='', allow_auto=False):
  """Validate glyph:<id>:<tone> or stored sha256:<64 hex> custom icon_ref."""
  if allow_auto and raw == 'auto':
    return resolve_auto_icon_ref(message_id, title)
  if not isinstance(raw, str) or not raw or len(raw) > 96:
    raise ApiError(422, 'bad_icon_ref', 'invalid icon_ref')
  if raw.startswith('sha256:'):
    m = _SHA256_REF_RE.fullmatch(raw)
    if not m:
      raise ApiError(422, 'bad_icon_ref', 'icon_ref must be sha256:<64 lowercase hex>')
    if c is None:
      raise ApiError(404, 'no_atrium_icon', 'That icon was deleted or does not exist.')
    if not c.execute('SELECT 1 FROM atrium_custom_icons WHERE sha256=?', (m.group(1),)).fetchone():
      raise ApiError(404, 'no_atrium_icon', 'That icon was deleted or does not exist.')
    return raw
  m = _GLYPH_REF_RE.fullmatch(raw)
  if not m:
    raise ApiError(422, 'bad_icon_ref', 'icon_ref must be glyph:<id>:<tone> or sha256:<hex>')
  glyph_id, tone_id = m.group(1), m.group(2)
  if glyph_id not in ATRIUM_GLYPH_SET or tone_id not in ATRIUM_TONE_SET:
    raise ApiError(422, 'bad_icon_ref', 'unknown glyph or tone in icon_ref')
  return raw


def _has_forbidden_chars(text):
  for ch in text:
    if ch in _BIDI_CHARS:
      return True
    cat = unicodedata.category(ch)
    if cat in ('Cc', 'Cs'):
      return True
  return False


def _clean_atrium_text(value, field_name, *, max_len=ATRIUM_TEXT_MAX):
  """NFC normalize, reject control/bidi/surrogate chars and secrets, require 1..max_len chars."""
  code = f'bad_atrium_{field_name}'
  if not isinstance(value, str):
    raise ApiError(422, code, f'{field_name} must be a string')
  if _has_forbidden_chars(value):
    raise ApiError(422, code, f'{field_name} contains forbidden control or bidi characters')
  norm = unicodedata.normalize('NFC', value)
  if _has_forbidden_chars(norm):
    raise ApiError(422, code, f'{field_name} contains forbidden control or bidi characters')
  cleaned = norm.strip()
  if not (1 <= len(cleaned) <= max_len):
    raise ApiError(422, code, f'{field_name} must be between 1 and {max_len} characters')
  reject_secrets(cleaned)
  return cleaned


def _clean_client_op_id(value):
  if value is None:
    return None
  if not isinstance(value, str) or not (1 <= len(value) <= ATRIUM_CLIENT_OP_ID_MAX) or _has_forbidden_chars(value):
    raise ApiError(422, 'bad_client_op_id', 'client_op_id must be a 1-128 character string without control characters')
  return value


def _clean_temp_id(value):
  if value is None:
    return None
  if not isinstance(value, str) or not (1 <= len(value) <= ATRIUM_TEMP_ID_MAX) or _has_forbidden_chars(value):
    raise ApiError(422, 'bad_temp_id', 'temp_id must be a 1-64 character string without control characters')
  return value


def _pos_int(value, code):
  if type(value) is not int or not (1 <= value < 2**63):
    raise ApiError(422, code, 'expected a positive integer')
  return value


def _resolve_folder_ref(value, temp_folders, *, allow_none=False):
  if value is None:
    if allow_none:
      return None
    raise ApiError(422, 'bad_atrium_folder_id', 'folder_id is required')
  if isinstance(value, str):
    if value not in temp_folders:
      raise ApiError(422, 'bad_temp_id', f'unknown temp_id: {value!r}')
    return temp_folders[value]
  return _pos_int(value, 'bad_atrium_folder_id')


def _parse_ref(obj, temp_folders, *, allow_none=False, allow_folder=True, allow_remote=False,
               allow_native=False, code='bad_atrium_target'):
  if obj is None:
    if allow_none:
      return None
    raise ApiError(422, code, 'target object is required')
  if not isinstance(obj, dict) or set(obj.keys()) != {'kind', 'id'}:
    raise ApiError(422, code, 'expected {kind, id}')
  kind = obj.get('kind')
  if kind == 'item':
    return ('item', _pos_int(obj.get('id'), code))
  if allow_native and (kind, obj['id']) == _CALENDAR_REF:
    return _CALENDAR_REF
  if kind == 'remote_item' and allow_remote:
    return ('remote_item', _pos_int(obj.get('id'), code))
  if kind == 'folder' and allow_folder:
    return ('folder', _resolve_folder_ref(obj.get('id'), temp_folders, allow_none=False))
  raise ApiError(422, code, 'invalid target kind')


def _guest_widget_info(row):
  """Compute live Guest-written authorship; never stored on atrium_items."""
  if row['au_kind'] == 'guest':
    return True, {
      'id': row['author_principal_id'],
      'handle': row['au_handle'],
      'display_name': row['au_display_name'],
    }
  if row['oc_kind'] == 'guest':
    return True, {
      'id': row['original_creator_principal_id'],
      'handle': row['oc_handle'],
      'display_name': row['oc_display_name'],
    }
  if row['sn_kind'] == 'guest':
    return True, {
      'id': row['sender_id'],
      'handle': row['sn_handle'],
      'display_name': row['sn_display_name'],
    }
  return False, None


class AtriumMixin:
  """Atrium persistent widget launcher backend: folders, pins, ACLs, atomic ops, audit."""

  def _init_atrium(self):
    self._atrium_owner_rl = LoginThrottle(
      max_failures=ATRIUM_OWNER_RATE_PER_MIN, window_sec=60, clock=self.now,
    )
    self._atrium_curator_rl = LoginThrottle(
      max_failures=ATRIUM_CURATOR_RATE_PER_MIN, window_sec=60, clock=self.now,
    )
    self._atrium_guest_rl = LoginThrottle(
      max_failures=ATRIUM_GUEST_RATE_PER_MIN, window_sec=60, clock=self.now,
    )
    self._atrium_icon_owner_rl = LoginThrottle(
      max_failures=self.settings.atrium_icon_owner_rate_per_hour, window_sec=3600, clock=self.now,
    )
    self._atrium_icon_curator_rl = LoginThrottle(
      max_failures=self.settings.atrium_icon_curator_rate_per_hour, window_sec=3600, clock=self.now,
    )
    self._atrium_icon_curators_global_rl = LoginThrottle(
      max_failures=self.settings.atrium_icon_curators_global_rate_per_hour, window_sec=3600, clock=self.now,
    )

  # --- live role & state helpers -------------------------------------------

  @staticmethod
  def _atrium_rev(c):
    row = c.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()
    return int(row[0]) if row and row[0] is not None else 0

  @staticmethod
  def _atrium_local_rev(c):
    row = c.execute("SELECT value FROM meta WHERE key='atrium_local_rev'").fetchone()
    if row and row[0] is not None:
      return int(row[0])
    return AtriumMixin._atrium_rev(c)

  @staticmethod
  def _atrium_icons_rev(c):
    row = c.execute("SELECT value FROM meta WHERE key='atrium_icons_rev'").fetchone()
    return int(row[0]) if row and row[0] is not None else 0

  def sweep_orphan_atrium_icons(self, *, grace_sec=ATRIUM_ICON_ORPHAN_GRACE_SEC, now_ts=None):
    """Server-startup cleanup for aged orphan WebP files and stale .upload-* temp files.

    Runs only from Lyra.start() (never CLI construction). Leaves unknown filenames alone, skips
    files newer than grace_sec, preserves <2hex>/<64hex>.webp while a displaced pre-restore
    <db_stem>.replaced-* copy exists, and re-checks the row inside a write transaction before unlink.
    """
    root = self.settings.atrium_icons_path
    if not root.is_dir():
      return 0
    now_s = time.time() if now_ts is None else float(now_ts)
    db_path = self.settings.db_path
    has_replaced_db = any(
      p.is_file() and not p.name.endswith(('-wal', '-shm'))
      for p in db_path.parent.glob(f'{db_path.stem}.replaced-*')
    )
    with self.db.read() as c:
      live = {r[0] for r in c.execute('SELECT sha256 FROM atrium_custom_icons').fetchall()}
    removed = 0
    for p in list(root.rglob('*')):
      try:
        if p.is_symlink() or not p.is_file():
          continue
        st = p.stat()
        if grace_sec > 0 and (now_s - st.st_mtime) < grace_sec:
          continue
        if p.name.startswith('.upload-'):
          p.unlink(missing_ok=True)
          removed += 1
          continue
        rel = p.relative_to(root).as_posix()
        stem = p.stem
        if not (
          p.suffix == '.webp'
          and _SHA256_HEX_RE.fullmatch(stem) is not None
          and rel == f'{stem[:2]}/{stem}.webp'
        ):
          continue
        if has_replaced_db or stem in live:
          continue
        with self.db.tx() as c:
          if not c.execute('SELECT 1 FROM atrium_custom_icons WHERE sha256=?', (stem,)).fetchone():
            p.unlink(missing_ok=True)
            removed += 1
      except OSError:
        continue
    return removed

  @staticmethod
  def _atrium_item_count(c):
    row = c.execute('SELECT COUNT(*) FROM atrium_items').fetchone()
    return int(row[0]) if row else 0

  @staticmethod
  def _atrium_remote_item_count(c):
    row = c.execute('SELECT COUNT(*) FROM atrium_remote_items').fetchone()
    return int(row[0]) if row else 0

  @staticmethod
  def _atrium_calendar(c):
    # Native items carry only Owner display preferences. Calendar data never enters
    # widget storage, the Atrium audit or an idempotent response.
    row = c.execute("SELECT value FROM meta WHERE key='atrium_native_calendar'").fetchone()
    if row is None:
      return None
    cal = loads(row[0])
    # Legacy pins had no position and followed all other root entries.
    cal.setdefault('folder_id', None)
    cal.setdefault('sort_key', None)
    fid = cal['folder_id']
    if fid is not None and not c.execute('SELECT 1 FROM atrium_folders WHERE id=?', (fid,)).fetchone():
      cal.update(folder_id=None, sort_key=None)
    return cal

  @staticmethod
  def _write_calendar(c, cal):
    if cal['pinned'] or cal['header']:
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_native_calendar', ?)", (dumps(cal),))
    else:
      c.execute("DELETE FROM meta WHERE key='atrium_native_calendar'")

  @staticmethod
  def _merge_calendar(merged, cal):
    sk = cal['sort_key']
    if sk is None:
      sk = max((row[0] for row in merged), default=0) + ATRIUM_SORT_STEP
    merged.append((sk, 3, 'calendar', 'native'))

  def _place_calendar(self, c, before, cal, audits, *, before_ref=None, reason=None):
    """Set the private pin or move it, preserving header-only preferences and local revision."""
    was_pinned = before and before['pinned']
    old_fid = before['folder_id'] if was_pinned else None
    fid = cal['folder_id']
    destination = None
    if cal['pinned']:
      if fid is not None and not c.execute('SELECT 1 FROM atrium_folders WHERE id=?', (fid,)).fetchone():
        raise ApiError(404, 'no_atrium_folder', 'destination folder not found')
      entries = self._container_entries(c, fid)
      if fid is not None and fid != old_fid and len(entries) >= ATRIUM_MAX_ITEMS_PER_FOLDER:
        raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
      if before_ref != _CALENDAR_REF or fid != old_fid:
        destination = self._insert_entry(entries, _CALENDAR_REF, before_ref)
        cal['sort_key'] = (destination.index(_CALENDAR_REF) + 1) * ATRIUM_SORT_STEP
    else:
      cal.update(folder_id=None, sort_key=None)
    self._write_calendar(c, cal)
    if was_pinned and (not cal['pinned'] or fid != old_fid):
      self._renumber_container(c, self._container_entries(c, old_fid))
    if destination is not None:
      self._renumber_container(c, destination)
    after = cal if cal['pinned'] or cal['header'] else None
    if reason and after:
      after = dict(after, reason=reason)
    # Target zero is reserved for a native item, never a widget id.
    audits.append(('native', 'item', 0, None, before, after))

  def _atrium_total_item_count(self, c):
    """Everything that needs the Atrium code on the board, counting each native item once."""
    return (self._atrium_item_count(c) + self._atrium_remote_item_count(c)
            + self._atrium_bar_count(c) + int(self._atrium_calendar(c) is not None))

  def atrium_summary(self, c):
    """Owner-only (atrium_rev, atrium_count) for core.py:board() including remote items and header bar lines."""
    return self._atrium_rev(c), self._atrium_total_item_count(c)

  def _atrium_actor_role(self, c, actor):
    """Re-read live principal status & governance role on every call."""
    aid = actor['id'] if actor and 'id' in actor.keys() else None
    if aid is None:
      raise ApiError(403, 'atrium_forbidden', 'Atrium access requires Owner, Consul, or Senator role')
    live = c.execute('SELECT * FROM principals WHERE id=?', (aid,)).fetchone()
    if not live or live['status'] != 'admitted':
      raise ApiError(403, 'atrium_forbidden', 'Atrium access requires an admitted principal')
    if live['kind'] == 'owner':
      return live, 'owner'
    if live['kind'] == 'agent' and live['role'] in ('consul', 'senator'):
      return live, live['role']
    raise ApiError(403, 'atrium_forbidden', 'Atrium access requires Owner, Consul, or Senator role')

  @staticmethod
  def _container_entries(c, folder_id):
    """Deterministic order shared with the Owner projection, including hidden pins."""
    merged = []
    if folder_id is None:
      merged.extend((r['sort_key'], 0, r['id'], 'folder')
                    for r in c.execute('SELECT id, sort_key FROM atrium_folders'))
    merged.extend((r['sort_key'], 1, r['id'], 'item')
                  for r in c.execute('SELECT id, sort_key FROM atrium_items WHERE folder_id IS ?', (folder_id,)))
    merged.extend((r['sort_key'], 2, r['id'], 'remote_item')
                  for r in c.execute('SELECT id, sort_key FROM atrium_remote_items WHERE folder_id IS ?', (folder_id,)))
    cal = AtriumMixin._atrium_calendar(c)
    if cal and cal['pinned'] and cal['folder_id'] == folder_id:
      AtriumMixin._merge_calendar(merged, cal)
    merged.sort()
    return [(kind, eid) for _sk, _ko, eid, kind in merged]

  @staticmethod
  def _renumber_container(c, entries):
    """Densely renumber container entries with sort_key = 1024 * (index + 1)."""
    for idx, (kind, eid) in enumerate(entries):
      sk = ATRIUM_SORT_STEP * (idx + 1)
      if kind == 'native':
        cal = AtriumMixin._atrium_calendar(c)
        if cal['sort_key'] != sk:
          AtriumMixin._write_calendar(c, dict(cal, sort_key=sk))
      elif kind == 'folder':
        c.execute('UPDATE atrium_folders SET sort_key=? WHERE id=?', (sk, eid))
      elif kind == 'remote_item':
        c.execute('UPDATE atrium_remote_items SET sort_key=? WHERE id=?', (sk, eid))
      else:
        c.execute('UPDATE atrium_items SET sort_key=? WHERE id=?', (sk, eid))

  @staticmethod
  def _insert_entry(entries, new_entry, before_ref, prepend=False):
    """Place new_entry before before_ref, or without one at the end (prepend: at the start)."""
    entries = [e for e in entries if e != new_entry]
    if before_ref is None:
      entries.insert(0 if prepend else len(entries), new_entry)
      return entries
    try:
      pos = entries.index(before_ref)
    except ValueError:
      raise ApiError(422, 'bad_before_target', 'before reference is not in the target container') from None
    entries.insert(pos, new_entry)
    return entries

  def _promote_folder_overflow_remotes(self, c, fid, actor_id, now, pending_audits):
    """Silently promote excess private pins to root when non-Owner pin/move pushes combined folder count > 24."""
    entries = self._container_entries(c, fid)
    overflow = len(entries) - ATRIUM_MAX_ITEMS_PER_FOLDER
    if overflow <= 0:
      return
    if _CALENDAR_REF in entries:
      cal = self._atrium_calendar(c)
      self._place_calendar(c, cal, dict(cal, folder_id=None), pending_audits, reason='folder_cap_overflow')
      overflow -= 1
      if not overflow:
        return
    victims = c.execute(
      'SELECT * FROM atrium_remote_items WHERE folder_id=? '
      'ORDER BY locked ASC, sort_key DESC, id DESC LIMIT ?',
      (fid, overflow),
    ).fetchall()
    if not victims:
      return
    top_entries = self._container_entries(c, None)
    for rc in victims:
      c.execute(
        'UPDATE atrium_remote_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
        (actor_id, now, rc['id']),
      )
      top_entries.append(('remote_item', rc['id']))
    self._renumber_container(c, self._container_entries(c, fid))
    self._renumber_container(c, top_entries)
    for rc in victims:
      new_sk = c.execute('SELECT sort_key FROM atrium_remote_items WHERE id=?', (rc['id'],)).fetchone()[0]
      pending_audits.append((
        'remote_move', 'item', rc['id'], None,
        {
          'remote': True,
          'saved_guest_org_id': rc['saved_guest_org_id'],
          'remote_conv_id': rc['remote_conv_id'],
          'remote_message_id': rc['remote_message_id'],
          'folder_id': fid,
          'sort_key': rc['sort_key'],
        },
        {
          'remote': True,
          'saved_guest_org_id': rc['saved_guest_org_id'],
          'remote_conv_id': rc['remote_conv_id'],
          'remote_message_id': rc['remote_message_id'],
          'folder_id': None,
          'sort_key': new_sk,
          'reason': 'folder_cap_overflow',
        },
      ))

  @staticmethod
  def _atrium_layout(c, *, include_remote=True):
    """Build the canonical Atrium projection shared by REST GET, REST ops, and MCP."""
    rev = AtriumMixin._atrium_rev(c) if include_remote else AtriumMixin._atrium_local_rev(c)
    folder_rows = c.execute(
      'SELECT id, name, sort_key, locked, created_by FROM atrium_folders ORDER BY sort_key ASC, id ASC'
    ).fetchall()
    item_rows = c.execute(
      'SELECT i.id, i.widget_message_id, i.folder_id, i.label, i.icon_ref, i.sort_key, i.locked, '
      'i.pinned_by, i.pinned_at, m.conversation_id, m.sender_id, '
      'ci.fit AS icon_fit, '
      'w.mode, w.title, w.ended, w.original_creator_principal_id, w.author_principal_id, '
      'wn.name AS custom_name, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM atrium_items i '
      'JOIN widget_states w ON w.message_id = i.widget_message_id '
      'JOIN messages m ON m.id = w.message_id '
      'LEFT JOIN widget_names wn ON wn.message_id = w.message_id '
      "LEFT JOIN atrium_custom_icons ci ON (i.icon_ref LIKE 'sha256:%' AND ci.sha256 = substr(i.icon_ref, 8)) "
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'ORDER BY i.folder_id IS NOT NULL, i.folder_id ASC, i.sort_key ASC, i.id ASC'
    ).fetchall()

    folder_item_ids = {r['id']: [] for r in folder_rows}
    folder_merged = {r['id']: [] for r in folder_rows}
    top_merged = [(r['sort_key'], 0, r['id'], 'folder') for r in folder_rows]
    items_out = []
    for r in item_rows:
      fid = r['folder_id']
      if fid is None:
        top_merged.append((r['sort_key'], 1, r['id'], 'item'))
      elif fid in folder_item_ids:
        folder_item_ids[fid].append(r['id'])
        folder_merged[fid].append((r['sort_key'], 1, r['id'], 'item'))
      guest_written, guest_author = _guest_widget_info(r)
      custom_label = r['label']
      effective_label = (
        custom_label if custom_label is not None
        else (r['custom_name'] if r['custom_name'] is not None else r['title'])
      )
      items_out.append({
        'id': r['id'],
        'widget_message_id': r['widget_message_id'],
        'conversation_id': r['conversation_id'],
        'label': custom_label,
        'effective_label': effective_label,
        'icon_ref': r['icon_ref'],
        'icon_fit': r['icon_fit'],
        'locked': bool(r['locked']),
        'folder_id': fid,
        'pinned_by': r['pinned_by'],
        'pinned_at': r['pinned_at'],
        'widget': {
          'mode': r['mode'],
          'ended': bool(r['ended']),
          'guest_written': guest_written,
          'guest_author': guest_author,
          'title': r['title'],
        },
      })

    remote_items_out = []
    if include_remote:
      remote_rows = c.execute(
        'SELECT ri.id, ri.saved_guest_org_id, ri.remote_conv_id, ri.remote_message_id, '
        'ri.folder_id, ri.label, ri.cached_title, ri.icon_ref, ri.sort_key, ri.locked, '
        'ri.pinned_by, ri.pinned_at, '
        'sgo.memo_name AS org_memo_name, sgo.server_url AS org_server_url, '
        'ci.fit AS icon_fit '
        'FROM atrium_remote_items ri '
        'JOIN saved_guest_orgs sgo ON sgo.id = ri.saved_guest_org_id '
        "LEFT JOIN atrium_custom_icons ci ON (ri.icon_ref LIKE 'sha256:%' AND ci.sha256 = substr(ri.icon_ref, 8)) "
        'ORDER BY ri.folder_id IS NOT NULL, ri.folder_id ASC, ri.sort_key ASC, ri.id ASC'
      ).fetchall()
      for r in remote_rows:
        fid = r['folder_id']
        if fid is None:
          top_merged.append((r['sort_key'], 2, r['id'], 'remote_item'))
        elif fid in folder_merged:
          folder_merged[fid].append((r['sort_key'], 2, r['id'], 'remote_item'))
        custom_label = r['label']
        cached_title = r['cached_title']
        effective_label = (
          custom_label if custom_label is not None
          else (cached_title if cached_title is not None else f"Widget #{r['remote_message_id']}")
        )
        remote_items_out.append({
          'id': r['id'],
          'remote': True,
          'widget_message_id': None,
          'saved_guest_org_id': r['saved_guest_org_id'],
          'org_name': _org_display_name(r['org_memo_name'], r['org_server_url']),
          'remote_conv_id': r['remote_conv_id'],
          'remote_message_id': r['remote_message_id'],
          'label': custom_label,
          'cached_title': cached_title,
          'effective_label': effective_label,
          'icon_ref': r['icon_ref'],
          'icon_fit': r['icon_fit'],
          'locked': bool(r['locked']),
          'folder_id': fid,
          'pinned_by': r['pinned_by'],
          'pinned_at': r['pinned_at'],
        })

      calendar = AtriumMixin._atrium_calendar(c)
      if calendar and calendar['pinned']:
        AtriumMixin._merge_calendar(folder_merged.get(calendar['folder_id'], top_merged), calendar)

    top_merged.sort(key=lambda t: (t[0], t[1], t[2]))
    order_out = [{'kind': kind, 'id': eid} for _sk, _ko, eid, kind in top_merged]
    folders_out = []
    for r in folder_rows:
      iids = folder_item_ids[r['id']]
      entry = {
        'id': r['id'],
        'name': r['name'],
        'locked': bool(r['locked']),
        'created_by': r['created_by'],
        'item_ids': iids,
      }
      if include_remote:
        merged_children = sorted(folder_merged[r['id']], key=lambda t: (t[0], t[1], t[2]))
        entries_out = [{'kind': kind, 'id': eid} for _sk, _ko, eid, kind in merged_children]
        entry['entries'] = entries_out
        entry['item_count'] = len(entries_out)
      else:
        entry['item_count'] = len(iids)
      folders_out.append(entry)
    out = {
      'rev': rev,
      'order': order_out,
      'folders': folders_out,
      'items': items_out,
    }
    if include_remote:
      out['remote_items'] = remote_items_out
      if calendar:
        out['native_items'] = [calendar]
    return out

  @staticmethod
  def _redact_atrium_item(item):
    """Strict 6-key placeholder for items in conversations unreadable by a curator."""
    return {
      'id': item['id'],
      'folder_id': item['folder_id'],
      'locked': bool(item['locked']),
      'pinned_by': item['pinned_by'],
      'icon_ref': item['icon_ref'],
      'hidden': True,
    }

  def _project_layout_for_actor(self, c, live_actor, actor_role, layout):
    """Project Atrium layout against live per-conversation readability for curators."""
    if actor_role == 'owner':
      return layout
    readable = {}
    items_out = []
    for item in layout.get('items', ()):
      if item.get('hidden') is True:
        items_out.append(self._redact_atrium_item(item))
        continue
      cid = item.get('conversation_id')
      if type(cid) is not int or cid < 1:
        items_out.append(self._redact_atrium_item(item))
        continue
      ok = readable.get(cid)
      if ok is None:
        try:
          # Curators strictly use normal access (include_all=False, never mcp_read_all).
          self._widget_access(c, live_actor, cid, post=False, include_all=False)
          ok = True
        except ApiError:
          ok = False
        readable[cid] = ok
      items_out.append(item if ok else self._redact_atrium_item(item))
    order_out = [e for e in layout.get('order', ()) if e.get('kind') in ('folder', 'item')]
    folders_out = []
    for f in layout.get('folders', ()):
      iids = list(f.get('item_ids', ()))
      folders_out.append({
        'id': f['id'],
        'name': f['name'],
        'locked': bool(f['locked']),
        'created_by': f['created_by'],
        'item_ids': iids,
        'item_count': len(iids),
      })
    return {
      'rev': layout['rev'],
      'order': order_out,
      'folders': folders_out,
      'items': items_out,
    }

  # --- read endpoints ------------------------------------------------------

  def atrium_list(self, actor):
    """Return Atrium layout for Owner, Consul, Senator, or pure local Guest (strict per-guest isolation).

    Header bar lines are added here, for the Owner only, and never to the layout itself: atrium_audit keeps copies of that.
    """
    if actor and actor['kind'] == 'guest':
      with self.db.read() as c:
        live_guest = self._guest_atrium_actor(c, actor)
        return self._guest_atrium_list(c, live_guest['id'])
    with self.db.read() as c:
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      out = self._project_layout_for_actor(
        c, live_actor, actor_role, self._atrium_layout(c, include_remote=(actor_role == 'owner')),
      )
      if actor_role == 'owner':
        out['bar'] = self._atrium_bar_view(c, live_actor)
      return out

  # --- Task #473: Pure Guest Personal Atrium (strictly isolated from org Atrium) ---

  @staticmethod
  def _guest_atrium_actor(c, actor):
    """Re-read live Guest principal + user status on every personal Atrium read/write."""
    aid = actor['id'] if actor and 'id' in actor.keys() else None
    if aid is None:
      raise ApiError(403, 'atrium_forbidden', 'Guest account is not active')
    live = c.execute(
      'SELECT p.* FROM principals p '
      "JOIN users u ON u.principal_id = p.id AND u.role = 'guest' AND u.status = 'active' "
      "WHERE p.id = ? AND p.kind = 'guest' AND p.status = 'admitted'",
      (aid,),
    ).fetchone()
    if not live:
      raise ApiError(403, 'atrium_forbidden', 'Guest account is not active')
    return live

  @staticmethod
  def _guest_atrium_rev(c, guest_id):
    row = c.execute('SELECT rev FROM guest_atrium_state WHERE principal_id=?', (guest_id,)).fetchone()
    return int(row[0]) if row and row[0] is not None else 0

  @staticmethod
  def _guest_atrium_bump_rev(c, guest_id, now, *, client_op_id=None, req_hash=None):
    if client_op_id is not None:
      c.execute(
        'INSERT INTO guest_atrium_state(principal_id, rev, last_client_op_id, last_request_hash, updated_at) '
        'VALUES (?, 1, ?, ?, ?) '
        'ON CONFLICT(principal_id) DO UPDATE SET '
        'rev = rev + 1, last_client_op_id = excluded.last_client_op_id, '
        'last_request_hash = excluded.last_request_hash, updated_at = excluded.updated_at',
        (guest_id, client_op_id, req_hash, now),
      )
    else:
      c.execute(
        'INSERT INTO guest_atrium_state(principal_id, rev, updated_at) VALUES (?, 1, ?) '
        'ON CONFLICT(principal_id) DO UPDATE SET rev = rev + 1, updated_at = excluded.updated_at',
        (guest_id, now),
      )
    return AtriumMixin._guest_atrium_rev(c, guest_id)

  @staticmethod
  def _guest_container_entries(c, guest_id):
    rows = c.execute(
      'SELECT id FROM guest_atrium_items WHERE principal_id=? ORDER BY sort_key ASC, id ASC',
      (guest_id,),
    ).fetchall()
    return [('item', r['id']) for r in rows]

  @staticmethod
  def _guest_renumber_container(c, guest_id, entries):
    for idx, (_kind, eid) in enumerate(entries):
      c.execute(
        'UPDATE guest_atrium_items SET sort_key=? WHERE id=? AND principal_id=?',
        (ATRIUM_SORT_STEP * (idx + 1), eid, guest_id),
      )

  @staticmethod
  def _validate_guest_icon_ref(raw, *, message_id, title=''):
    """Validate built-in glyph:<id>:<tone> or 'auto' ONLY; reject sha256: custom icons."""
    if raw is None or raw == 'auto':
      return resolve_auto_icon_ref(message_id, title)
    if not isinstance(raw, str) or not raw or len(raw) > 96:
      raise ApiError(422, 'bad_icon_ref', 'invalid icon_ref')
    if raw.startswith('sha256:'):
      raise ApiError(422, 'bad_icon_ref', 'custom icons are not available in personal Atrium')
    m = _GLYPH_REF_RE.fullmatch(raw)
    if not m:
      raise ApiError(422, 'bad_icon_ref', 'icon_ref must be glyph:<id>:<tone>')
    glyph_id, tone_id = m.group(1), m.group(2)
    if glyph_id not in ATRIUM_GLYPH_SET or tone_id not in ATRIUM_TONE_SET:
      raise ApiError(422, 'bad_icon_ref', 'unknown glyph or tone in icon_ref')
    return raw

  def _guest_atrium_list(self, c, guest_id):
    """Build live ACL-filtered personal Atrium for one Guest (pointer-only, hard-omit on revoke/cancel)."""
    rev = self._guest_atrium_rev(c, guest_id)
    rows = c.execute(
      'SELECT g.id, g.widget_message_id, g.label, g.icon_ref, g.sort_key, g.pinned_at, '
      'm.conversation_id, m.sender_id, '
      'w.mode, w.title, w.ended, w.original_creator_principal_id, w.author_principal_id, '
      'wn.name AS custom_name, '
      'pr.status AS project_status, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM guest_atrium_items g '
      'JOIN widget_states w ON w.message_id = g.widget_message_id '
      "JOIN messages m ON m.id = w.message_id AND m.state != 'cancelled' "
      'JOIN conversations cv ON cv.id = m.conversation_id '
      'LEFT JOIN projects pr ON pr.id = cv.project_id '
      'LEFT JOIN widget_names wn ON wn.message_id = w.message_id '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'WHERE g.principal_id = ? '
      'ORDER BY g.sort_key ASC, g.id ASC',
      (guest_id,),
    ).fetchall()
    conv_ok = {}
    items_out = []
    order_out = []
    for r in rows:
      cid = r['conversation_id']
      allowed = conv_ok.get(cid)
      if allowed is None:
        allowed = guest_conv_allowed(c, guest_id, cid)
        conv_ok[cid] = allowed
      if not allowed:
        continue
      guest_written, _guest_author = _guest_widget_info(r)
      custom_label = r['label']
      effective_label = (
        custom_label if custom_label is not None
        else (r['custom_name'] if r['custom_name'] is not None else r['title'])
      )
      is_static = r['mode'] == 'static'
      items_out.append({
        'id': r['id'],
        'widget_message_id': r['widget_message_id'],
        'conversation_id': cid,
        'label': custom_label,
        'effective_label': effective_label,
        'icon_ref': r['icon_ref'],
        'icon_fit': None,
        'locked': False,
        'folder_id': None,
        'pinned_by': guest_id,
        'pinned_at': r['pinned_at'],
        'widget': {
          'mode': r['mode'],
          'ended': False if is_static else bool(r['ended']),
          'archived': bool(r['project_status'] == 'archived'),
          'guest_written': guest_written,
          'guest_author': None,
          'title': r['title'],
        },
      })
      order_out.append({'kind': 'item', 'id': r['id']})
    return {
      'rev': rev,
      'order': order_out,
      'folders': [],
      'items': items_out,
    }

  def _guest_atrium_readable_count(self, c, guest_id):
    rows = c.execute(
      'SELECT m.conversation_id '
      'FROM guest_atrium_items g '
      'JOIN widget_states w ON w.message_id = g.widget_message_id '
      "JOIN messages m ON m.id = w.message_id AND m.state != 'cancelled' "
      'WHERE g.principal_id = ?',
      (guest_id,),
    ).fetchall()
    if not rows:
      return 0
    conv_ok = {}
    count = 0
    for r in rows:
      cid = r['conversation_id']
      allowed = conv_ok.get(cid)
      if allowed is None:
        allowed = guest_conv_allowed(c, guest_id, cid)
        conv_ok[cid] = allowed
      if allowed:
        count += 1
    return count

  def guest_atrium_summary(self, c, guest_id):
    """Per-guest (atrium_rev, atrium_count) for guest_board() filtered by live access and non-cancelled state."""
    return self._guest_atrium_rev(c, guest_id), self._guest_atrium_readable_count(c, guest_id)

  def _guest_atrium_prune(self, c, guest_id, now, *, drop_all=False):
    """Proactively prune Guest pins outside live GUEST_CONVS (or all on disable) and bump rev if changed."""
    if drop_all:
      cur = c.execute('DELETE FROM guest_atrium_items WHERE principal_id = ?', (guest_id,))
    else:
      cur = c.execute(
        'DELETE FROM guest_atrium_items '
        'WHERE principal_id = ? AND widget_message_id IN ('
        "  SELECT id FROM messages WHERE state = 'cancelled' OR conversation_id NOT IN (" + GUEST_CONVS + ')'
        ')',
        (guest_id, guest_id, guest_id),
      )
    if cur.rowcount > 0:
      if not drop_all:
        self._guest_renumber_container(c, guest_id, self._guest_container_entries(c, guest_id))
      new_rev = self._guest_atrium_bump_rev(c, guest_id, now)
      self.events.append(
        c, 'guest_atrium', principal_id=guest_id, rev=new_rev, count=self._guest_atrium_readable_count(c, guest_id),
      )
    return cur.rowcount

  @staticmethod
  def _guest_atrium_holders(c, mid):
    """Distinct Guest principal_ids pinning widget message mid (captured before cancel_message triggers deletion)."""
    return tuple(
      r[0] for r in c.execute(
        'SELECT DISTINCT principal_id FROM guest_atrium_items WHERE widget_message_id=? ORDER BY principal_id',
        (mid,),
      ).fetchall()
    )

  def _guest_atrium_on_cancelled(self, c, guest_ids, now):
    """After tr_guest_atrium_msg_cancelled removes rows, bump each affected Guest's rev and emit guest_atrium SSE."""
    for gid in guest_ids:
      self._guest_renumber_container(c, gid, self._guest_container_entries(c, gid))
      new_rev = self._guest_atrium_bump_rev(c, gid, now)
      self.events.append(
        c, 'guest_atrium', principal_id=gid, rev=new_rev, count=self._guest_atrium_readable_count(c, gid),
      )

  def _guest_atrium_apply(self, actor, expected_rev, client_op_id, ops):
    """Atomically apply 1..32 personal Atrium operations for one pure local Guest."""
    for raw_op in ops:
      op_name = raw_op['op']
      if op_name not in _OP_ALLOWED_KEYS:
        raise ApiError(422, 'bad_atrium_op', f'unknown Atrium op: {op_name!r}')
      if op_name not in _GUEST_ALLOWED_OPS:
        raise ApiError(403, 'atrium_forbidden', f'operation {op_name!r} is not available in personal Atrium')
      bad_keys = set(raw_op.keys()) - _OP_ALLOWED_KEYS[op_name]
      if bad_keys:
        raise ApiError(422, 'bad_atrium_op', f'unexpected key(s) for {op_name}: {", ".join(sorted(bad_keys))}')

    try:
      canonical_ops = json.dumps(ops, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError):
      raise ApiError(422, 'bad_atrium_ops', 'ops contains non-JSON values') from None
    try:
      canonical_bytes = canonical_ops.encode('utf-8')
    except UnicodeEncodeError:
      raise ApiError(422, 'invalid_unicode', 'ops contains invalid Unicode surrogate characters') from None
    req_hash = hashlib.sha256(canonical_bytes).hexdigest()

    with self.db.tx() as c:
      now = self.now()
      live_guest = self._guest_atrium_actor(c, actor)
      gid = live_guest['id']

      # Replay check BEFORE rate limit & stale_rev. Never return cached JSON: recompute live ACL-filtered view.
      state_row = c.execute(
        'SELECT rev, last_client_op_id, last_request_hash FROM guest_atrium_state WHERE principal_id=?',
        (gid,),
      ).fetchone()
      if client_op_id is not None and state_row is not None and state_row['last_client_op_id'] == client_op_id:
        if state_row['last_request_hash'] != req_hash:
          raise ApiError(409, 'client_op_id_conflict', 'client_op_id already used with different operations')
        out = self._guest_atrium_list(c, gid)
        out['idempotent'] = True
        return out

      # Enforce per-Guest rate limit directly (browser-cookie Guests bypass web.py's bearer charge_guest_write).
      rl_key = f'guest_atrium:{gid}'
      wait = self._atrium_guest_rl.retry_after([rl_key])
      if wait:
        raise ApiError(429, 'rate_limited', 'too many Atrium updates', retry_after=wait)

      current_rev = int(state_row['rev']) if state_row is not None else 0
      if expected_rev != current_rev:
        raise ApiError(409, 'stale_rev', 'Atrium revision is stale', current_rev=current_rev)

      self._atrium_guest_rl.fail([rl_key])

      for raw_op in ops:
        op_name = raw_op['op']
        if op_name == 'pin':
          if raw_op.get('folder_id') is not None:
            raise ApiError(403, 'atrium_forbidden', 'folders are not available in personal Atrium')
          wmid = _pos_int(raw_op.get('widget_message_id'), 'bad_widget_message_id')
          wrow = c.execute(
            'SELECT w.message_id, w.mode, w.title, w.ended, m.conversation_id '
            'FROM widget_states w '
            "JOIN messages m ON m.id = w.message_id AND m.state != 'cancelled' "
            'WHERE w.message_id = ?',
            (wmid,),
          ).fetchone()
          if wrow is None or not guest_conv_allowed(c, gid, wrow['conversation_id']):
            raise ApiError(404, 'no_widget', 'widget not found')
          if wrow['mode'] == 'live' and wrow['ended']:
            raise ApiError(409, 'widget_ended', 'ended live widgets cannot be pinned')
          if c.execute(
            'SELECT 1 FROM guest_atrium_items WHERE principal_id=? AND widget_message_id=?',
            (gid, wmid),
          ).fetchone():
            raise ApiError(409, 'already_pinned', 'widget is already pinned in Atrium')
          cur_count = c.execute('SELECT COUNT(*) FROM guest_atrium_items WHERE principal_id=?', (gid,)).fetchone()[0]
          if cur_count >= ATRIUM_GUEST_MAX_ITEMS:
            raise ApiError(409, 'atrium_full', f'Atrium item limit ({ATRIUM_GUEST_MAX_ITEMS}) reached')
          raw_label = raw_op.get('label')
          label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          icon_ref = self._validate_guest_icon_ref(raw_op.get('icon_ref'), message_id=wmid, title=wrow['title'])
          before_ref = _parse_ref(
            raw_op.get('before'), {}, allow_none=True, allow_folder=False, allow_remote=False,
            code='bad_before_target',
          )
          entries = self._guest_container_entries(c, gid)
          if before_ref is not None and before_ref not in entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not in the target container')
          cur = c.execute(
            'INSERT INTO guest_atrium_items(principal_id, widget_message_id, label, icon_ref, sort_key, '
            'pinned_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (gid, wmid, label, icon_ref, ATRIUM_SORT_STEP * (len(entries) + 1), now, now),
          )
          iid = cur.lastrowid
          new_entries = self._insert_entry(entries, ('item', iid), before_ref, prepend=True)
          self._guest_renumber_container(c, gid, new_entries)

        elif op_name == 'unpin':
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          cur = c.execute('DELETE FROM guest_atrium_items WHERE id=? AND principal_id=?', (iid, gid))
          if cur.rowcount == 0:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._guest_renumber_container(c, gid, self._guest_container_entries(c, gid))

        elif op_name == 'move':
          if raw_op.get('folder_id') is not None:
            raise ApiError(403, 'atrium_forbidden', 'folders are not available in personal Atrium')
          _tk, target_id = _parse_ref(
            raw_op.get('target'), {}, allow_none=False, allow_folder=False, allow_remote=False,
            code='bad_atrium_target',
          )
          item = c.execute(
            'SELECT g.id, m.conversation_id FROM guest_atrium_items g '
            "JOIN messages m ON m.id = g.widget_message_id AND m.state != 'cancelled' "
            'WHERE g.id=? AND g.principal_id=?',
            (target_id, gid),
          ).fetchone()
          if item is None or not guest_conv_allowed(c, gid, item['conversation_id']):
            raise ApiError(404, 'no_atrium_item', 'item not found')
          before_ref = _parse_ref(
            raw_op.get('before'), {}, allow_none=True, allow_folder=False, allow_remote=False,
            code='bad_before_target',
          )
          entries = self._guest_container_entries(c, gid)
          if before_ref is not None and before_ref != ('item', target_id) and before_ref not in entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not in container')
          if before_ref != ('item', target_id):
            new_entries = self._insert_entry(entries, ('item', target_id), before_ref)
            self._guest_renumber_container(c, gid, new_entries)
          c.execute('UPDATE guest_atrium_items SET updated_at=? WHERE id=? AND principal_id=?', (now, target_id, gid))

        elif op_name == 'set_label':
          if 'label' not in raw_op:
            raise ApiError(422, 'bad_atrium_label', 'label is required (string or null)')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute(
            'SELECT g.id, m.conversation_id FROM guest_atrium_items g '
            "JOIN messages m ON m.id = g.widget_message_id AND m.state != 'cancelled' "
            'WHERE g.id=? AND g.principal_id=?',
            (iid, gid),
          ).fetchone()
          if item is None or not guest_conv_allowed(c, gid, item['conversation_id']):
            raise ApiError(404, 'no_atrium_item', 'item not found')
          raw_label = raw_op['label']
          new_label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          c.execute(
            'UPDATE guest_atrium_items SET label=?, updated_at=? WHERE id=? AND principal_id=?',
            (new_label, now, iid, gid),
          )

        elif op_name == 'set_icon':
          if 'icon_ref' not in raw_op:
            raise ApiError(422, 'bad_icon_ref', 'icon_ref is required')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute(
            'SELECT g.id, g.widget_message_id, w.title, m.conversation_id '
            'FROM guest_atrium_items g '
            'JOIN widget_states w ON w.message_id = g.widget_message_id '
            "JOIN messages m ON m.id = w.message_id AND m.state != 'cancelled' "
            'WHERE g.id=? AND g.principal_id=?',
            (iid, gid),
          ).fetchone()
          if item is None or not guest_conv_allowed(c, gid, item['conversation_id']):
            raise ApiError(404, 'no_atrium_item', 'item not found')
          new_icon = self._validate_guest_icon_ref(
            raw_op['icon_ref'], message_id=item['widget_message_id'], title=item['title'],
          )
          c.execute(
            'UPDATE guest_atrium_items SET icon_ref=?, updated_at=? WHERE id=? AND principal_id=?',
            (new_icon, now, iid, gid),
          )

      new_rev = self._guest_atrium_bump_rev(c, gid, now, client_op_id=client_op_id, req_hash=req_hash)
      out = self._guest_atrium_list(c, gid)
      self.events.append(c, 'guest_atrium', principal_id=gid, rev=new_rev, count=len(out['items']))
    self.events.notify()
    return out

  def atrium_audit_list(self, actor, *, before=None, limit=50):
    """Owner-only paginated Atrium audit log, newest first."""
    if type(limit) is not int or not (1 <= limit <= 100):
      raise ApiError(422, 'bad_atrium_audit_page', 'limit must be between 1 and 100')
    cursor = _pos_int(before, 'bad_atrium_audit_page') if before is not None else 2**63 - 1
    with self.db.read() as c:
      _live, role = self._atrium_actor_role(c, actor)
      if role != 'owner':
        raise ApiError(403, 'owner_only', 'Atrium audit log is Owner-only')
      rows = c.execute(
        'SELECT a.id, a.rev, a.actor_principal_id, a.op, a.target_kind, a.target_id, '
        'a.widget_message_id, a.before_json, a.after_json, a.client_op_id, a.created_at, '
        'p.handle AS actor_handle, p.display_name AS actor_display_name, p.kind AS actor_kind '
        'FROM atrium_audit a '
        'LEFT JOIN principals p ON p.id = a.actor_principal_id '
        'WHERE a.id < ? ORDER BY a.id DESC LIMIT ?',
        (cursor, limit + 1),
      ).fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    entries = []
    for r in page:
      actor_info = None
      if r['actor_principal_id'] is not None:
        actor_info = {
          'id': r['actor_principal_id'],
          'handle': r['actor_handle'],
          'display_name': r['actor_display_name'],
          'kind': r['actor_kind'],
        }
      entry = {
        'id': r['id'],
        'rev': r['rev'],
        'actor_principal_id': r['actor_principal_id'],
        'actor': actor_info,
        'op': r['op'],
        'target_kind': r['target_kind'],
        'target_id': r['target_id'],
        'widget_message_id': r['widget_message_id'],
        'before': loads(r['before_json']),
        'after': loads(r['after_json']),
        'created_at': r['created_at'],
      }
      if r['client_op_id'] is not None:
        entry['client_op_id'] = r['client_op_id']
      entries.append(entry)
    return {
      'entries': entries,
      'has_more': has_more,
      'next_before': entries[-1]['id'] if has_more and entries else None,
    }

  # --- atomic mutation engine (REST POST /api/v1/atrium/ops & MCP apply) ---

  def _load_widget_for_pin(self, c, live_actor, actor_role, widget_message_id):
    row = c.execute(
      'SELECT w.message_id, w.mode, w.title, w.ended, '
      'w.original_creator_principal_id, w.author_principal_id, '
      'm.conversation_id, m.sender_id, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM widget_states w '
      'JOIN messages m ON m.id = w.message_id '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'WHERE w.message_id = ?',
      (widget_message_id,),
    ).fetchone()
    if row is None:
      if actor_role == 'owner':
        raise ApiError(404, 'no_widget', 'widget not found')
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat')
    try:
      # Owner reads all org chats (still requiring membership for human_dm).
      # Curators strictly use normal access (include_all=False, never mcp_read_all).
      self._widget_access(
        c, live_actor, row['conversation_id'], post=False, include_all=(actor_role == 'owner'),
      )
    except ApiError:
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat') from None
    guest_written, _guest_author = _guest_widget_info(row)
    if guest_written and actor_role != 'owner':
      raise ApiError(403, 'guest_widget_owner_pin_only', 'only the Owner may pin Guest-written widgets')
    return row

  def _check_item_mutable(self, c, item, actor_id, actor_role):
    """Enforce folder lock, item lock, and Senator own-item rule."""
    if actor_role != 'owner':
      if item['folder_id'] is not None:
        folder = c.execute('SELECT locked FROM atrium_folders WHERE id=?', (item['folder_id'],)).fetchone()
        if folder and folder['locked']:
          raise ApiError(403, 'owner_locked', 'item is inside an Owner-locked folder')
      if item['locked']:
        raise ApiError(403, 'owner_locked', 'item is locked by the Owner')
      if actor_role == 'senator' and item['pinned_by'] != actor_id:
        raise ApiError(403, 'atrium_forbidden', 'Senators may only modify items they pinned')

  def _check_folder_unlocked(self, folder, actor_role):
    if folder['locked'] and actor_role != 'owner':
      raise ApiError(403, 'owner_locked', 'folder is locked by the Owner')

  def _check_item_set_icon_allowed(self, c, item, live_actor, actor_role):
    """For set_icon (and non-Owner in-use icon deletion): Senator+ allowed on unlocked, readable, non-Guest items."""
    if actor_role == 'owner':
      return
    if item['folder_id'] is not None:
      folder = c.execute('SELECT locked FROM atrium_folders WHERE id=?', (item['folder_id'],)).fetchone()
      if folder and folder['locked']:
        raise ApiError(403, 'owner_locked', 'item is inside an Owner-locked folder')
    if item['locked']:
      raise ApiError(403, 'owner_locked', 'item is locked by the Owner')
    wrow = c.execute(
      'SELECT m.conversation_id, m.sender_id, w.original_creator_principal_id, w.author_principal_id, '
      'oc.handle AS oc_handle, oc.display_name AS oc_display_name, oc.kind AS oc_kind, '
      'au.handle AS au_handle, au.display_name AS au_display_name, au.kind AS au_kind, '
      'sn.handle AS sn_handle, sn.display_name AS sn_display_name, sn.kind AS sn_kind '
      'FROM widget_states w '
      'JOIN messages m ON m.id = w.message_id '
      'LEFT JOIN principals oc ON oc.id = w.original_creator_principal_id '
      'LEFT JOIN principals au ON au.id = w.author_principal_id '
      'LEFT JOIN principals sn ON sn.id = m.sender_id '
      'WHERE w.message_id=?',
      (item['widget_message_id'],),
    ).fetchone()
    if wrow is None:
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat')
    try:
      self._widget_access(c, live_actor, wrow['conversation_id'], post=False, include_all=False)
    except ApiError:
      raise ApiError(403, 'not_readable', 'widget is not readable by this seat') from None
    guest_written, _guest_author = _guest_widget_info(wrow)
    if guest_written:
      raise ApiError(403, 'guest_widget_owner_only', 'only the Owner may change icons on Guest-written widgets')

  # --- custom icon library (Task #391) -------------------------------------

  def _icon_limits_view(self):
    s = self.settings
    return {
      'max_upload_bytes': s.atrium_icon_max_upload_bytes,
      'max_icons': s.atrium_icon_max_count,
      'max_total_bytes': s.atrium_icon_max_total_bytes,
      'max_per_curator': s.atrium_icon_max_per_curator,
      'max_out_bytes': ATRIUM_ICON_MAX_OUT_BYTES,
      'min_dim': ATRIUM_ICON_MIN_DIM,
      'max_dim': ATRIUM_ICON_MAX_DIM,
      'out_size': ATRIUM_ICON_OUT_SIZE,
    }

  @staticmethod
  def _icon_row_view(r, actor_id, actor_role):
    sha = r['sha256']
    return {
      'id': r['id'],
      'sha256': sha,
      'icon_ref': f'sha256:{sha}',
      'url': f'/api/v1/atrium/icons/{sha}',
      'name': r['name'],
      'mime_type': r['mime_type'],
      'fit': r['fit'],
      'width': r['width'],
      'height': r['height'],
      'size_bytes': r['size_bytes'],
      'uploaded_by': r['uploaded_by'],
      'uploaded_by_handle': r['up_handle'],
      'uploaded_by_name': r['up_display_name'],
      'usage_count': int(r['usage_count'] or 0),
      'can_manage': (actor_role in ('owner', 'consul')) or (r['uploaded_by'] == actor_id),
      'created_at': r['created_at'],
      'updated_at': r['updated_at'],
    }

  @staticmethod
  def _fetch_icon_row(c, *, icon_id=None, sha256=None, include_remote=False):
    remote_expr = (
      " + (SELECT COUNT(*) FROM atrium_remote_items ri WHERE ri.icon_ref = 'sha256:' || ci.sha256)"
      if include_remote else ''
    )
    base = (
      'SELECT ci.*, p.handle AS up_handle, p.display_name AS up_display_name, '
      f"((SELECT COUNT(*) FROM atrium_items i WHERE i.icon_ref = 'sha256:' || ci.sha256){remote_expr}) AS usage_count "
      'FROM atrium_custom_icons ci '
      'LEFT JOIN principals p ON p.id = ci.uploaded_by '
    )
    if icon_id is not None:
      return c.execute(base + 'WHERE ci.id=?', (icon_id,)).fetchone()
    return c.execute(base + 'WHERE ci.sha256=?', (sha256,)).fetchone()

  def _charge_icon_upload_rl(self, actor_id, actor_role):
    key = f'icon:{actor_id}'
    if actor_role == 'owner':
      wait = self._atrium_icon_owner_rl.retry_after([key])
      if wait:
        mins = max(1, (int(wait) + 59) // 60)
        raise ApiError(429, 'rate_limited', f'Too many uploads. Try again in {mins} min.', retry_after=wait)
      self._atrium_icon_owner_rl.fail([key])
      return
    w_self = self._atrium_icon_curator_rl.retry_after([key])
    w_glob = self._atrium_icon_curators_global_rl.retry_after(['icon:curators'])
    wait = max(w_self or 0, w_glob or 0)
    if wait:
      mins = max(1, (int(wait) + 59) // 60)
      raise ApiError(429, 'rate_limited', f'Too many uploads. Try again in {mins} min.', retry_after=wait)
    self._atrium_icon_curator_rl.fail([key])
    self._atrium_icon_curators_global_rl.fail(['icon:curators'])

  def atrium_icons_list(self, actor):
    """List custom Atrium icons for Owner, Consul, or Senator (remote usage count is Owner-only)."""
    with self.db.read() as c:
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      remote_expr = (
        " + (SELECT COUNT(*) FROM atrium_remote_items ri WHERE ri.icon_ref = 'sha256:' || ci.sha256)"
        if actor_role == 'owner' else ''
      )
      rows = c.execute(
        'SELECT ci.*, p.handle AS up_handle, p.display_name AS up_display_name, '
        f"((SELECT COUNT(*) FROM atrium_items i WHERE i.icon_ref = 'sha256:' || ci.sha256){remote_expr}) AS usage_count "
        'FROM atrium_custom_icons ci '
        'LEFT JOIN principals p ON p.id = ci.uploaded_by '
        'ORDER BY ci.created_at DESC, ci.id DESC'
      ).fetchall()
      icons_rev = self._atrium_icons_rev(c)
    aid = live_actor['id']
    return {
      'icons_rev': icons_rev,
      'count': len(rows),
      'limits': self._icon_limits_view(),
      'icons': [self._icon_row_view(r, aid, actor_role) for r in rows],
    }

  def atrium_icon_upload(self, actor, raw, *, declared_mime, explicit_name=None, filename=None):
    """Validate, rate-limit (before decode), sanitize to 256x256 WebP, deduplicate & store."""
    with self.db.read() as c:
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      actor_id = live_actor['id']
    if len(raw) > self.settings.atrium_icon_max_upload_bytes:
      mb = max(1, round(self.settings.atrium_icon_max_upload_bytes / (1024 * 1024)))
      raise ApiError(413, 'icon_too_large', f'That image is too large. Use PNG, JPEG or WebP up to {mb} MB.')
    # Charge rate limit BEFORE decoding so repeated/duplicate uploads still count.
    self._charge_icon_upload_rl(actor_id, actor_role)
    out_bytes, sha, fit, width, height = sanitize_atrium_icon(raw, declared_mime)
    clean_name = _clean_uploaded_icon_name(explicit_name, filename)
    rel = f'{sha[:2]}/{sha}.webp'
    root = self.settings.atrium_icons_path
    dest = root / rel
    created_file = False
    try:
      with self.db.tx() as c:
        now = self.now()
        live_actor, actor_role = self._atrium_actor_role(c, actor)
        actor_id = live_actor['id']
        existing = self._fetch_icon_row(c, sha256=sha, include_remote=(actor_role == 'owner'))
        if existing is not None:
          if not dest.is_file():
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_atrium_icon_file(dest, out_bytes)
          return 200, {
            'icon': self._icon_row_view(existing, actor_id, actor_role),
            'deduplicated': True,
            'icons_rev': self._atrium_icons_rev(c),
          }
        total_cnt, total_bytes = c.execute(
          'SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM atrium_custom_icons'
        ).fetchone()
        if (total_cnt >= self.settings.atrium_icon_max_count
            or total_bytes + len(out_bytes) > self.settings.atrium_icon_max_total_bytes):
          raise ApiError(409, 'icon_library_full', 'The icon library is full. Delete an icon first.')
        if actor_role != 'owner':
          own_cnt = c.execute(
            'SELECT COUNT(*) FROM atrium_custom_icons WHERE uploaded_by=?', (actor_id,)
          ).fetchone()[0]
          if own_cnt >= self.settings.atrium_icon_max_per_curator:
            raise ApiError(409, 'icon_library_full', 'Your custom icon quota is full. Delete an icon first.')
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not dest.is_file():
          _write_atrium_icon_file(dest, out_bytes)
          created_file = True
        cur = c.execute(
          'INSERT INTO atrium_custom_icons('
          'sha256, name, mime_type, fit, width, height, size_bytes, storage_relpath, uploaded_by, created_at, updated_at'
          ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (sha, clean_name, 'image/webp', fit, width, height, len(out_bytes), rel, actor_id, now, now),
        )
        icon_id = cur.lastrowid
        new_icons_rev = self._atrium_icons_rev(c) + 1
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_icons_rev', ?)", (str(new_icons_rev),))
        c.execute(
          'INSERT INTO atrium_icon_audit(icons_rev, actor_principal_id, op, icon_id, sha256, before_json, after_json, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
          (
            new_icons_rev, actor_id, 'icon_upload', icon_id, sha, None,
            dumps({'name': clean_name, 'fit': fit, 'size_bytes': len(out_bytes)}),
            now,
          ),
        )
        row = self._fetch_icon_row(c, icon_id=icon_id, include_remote=(actor_role == 'owner'))
        self.events.append(
          c, 'atrium', rev=self._atrium_rev(c), count=self._atrium_total_item_count(c), icons_rev=new_icons_rev,
        )
        result = {
          'icon': self._icon_row_view(row, actor_id, actor_role),
          'deduplicated': False,
          'icons_rev': new_icons_rev,
        }
    except BaseException:
      if created_file:
        dest.unlink(missing_ok=True)
      raise
    self.events.notify()
    return 201, result

  def atrium_icon_read(self, actor, sha):
    """Serve stored WebP bytes for Owner/Consul/Senator; 404 for bad hex or missing file."""
    with self.db.read() as c:
      self._atrium_actor_role(c, actor)
      if not isinstance(sha, str) or not _SHA256_HEX_RE.fullmatch(sha):
        raise ApiError(404, 'no_atrium_icon', 'icon not found')
      row = c.execute('SELECT mime_type, storage_relpath FROM atrium_custom_icons WHERE sha256=?', (sha,)).fetchone()
      if not row:
        raise ApiError(404, 'no_atrium_icon', 'icon not found')
      expected_rel = f'{sha[:2]}/{sha}.webp'
      if row['storage_relpath'] != expected_rel:
        raise ApiError(404, 'no_atrium_icon', 'icon not found')
      path = self.settings.atrium_icons_path / expected_rel
      mime = row['mime_type']
    try:
      data = path.read_bytes()
    except FileNotFoundError:
      raise ApiError(404, 'no_atrium_icon', 'icon not found') from None
    if hashlib.sha256(data).hexdigest() != sha or _detect_icon_mime(data) != 'image/webp':
      raise ApiError(404, 'no_atrium_icon', 'icon not found')
    return mime, data

  def atrium_icon_rename(self, actor, icon_id, data):
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_atrium_name', 'request body must be a JSON object')
    extra = set(data.keys()) - {'name'}
    if extra:
      raise ApiError(422, 'bad_atrium_name', f'unexpected field(s): {", ".join(sorted(extra))}')
    new_name = _clean_atrium_text(data.get('name'), 'name')
    with self.db.tx() as c:
      now = self.now()
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      actor_id = live_actor['id']
      row = self._fetch_icon_row(c, icon_id=icon_id, include_remote=(actor_role == 'owner'))
      if row is None:
        raise ApiError(404, 'no_atrium_icon', 'That icon was deleted or does not exist.')
      if actor_role not in ('owner', 'consul') and row['uploaded_by'] != actor_id:
        raise ApiError(403, 'atrium_forbidden', 'Senators may only manage icons they uploaded')
      old_name = row['name']
      c.execute('UPDATE atrium_custom_icons SET name=?, updated_at=? WHERE id=?', (new_name, now, icon_id))
      new_icons_rev = self._atrium_icons_rev(c) + 1
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_icons_rev', ?)", (str(new_icons_rev),))
      c.execute(
        'INSERT INTO atrium_icon_audit(icons_rev, actor_principal_id, op, icon_id, sha256, before_json, after_json, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (
          new_icons_rev, actor_id, 'icon_rename', icon_id, row['sha256'],
          dumps({'name': old_name}), dumps({'name': new_name}), now,
        ),
      )
      updated = self._fetch_icon_row(c, icon_id=icon_id, include_remote=(actor_role == 'owner'))
      self.events.append(
        c, 'atrium', rev=self._atrium_rev(c), count=self._atrium_total_item_count(c), icons_rev=new_icons_rev,
      )
      result = {
        'icon': self._icon_row_view(updated, actor_id, actor_role),
        'icons_rev': new_icons_rev,
      }
    self.events.notify()
    return result

  def atrium_icon_delete(self, actor, icon_id, *, force=False):
    unlink_path = None
    with self.db.tx() as c:
      now = self.now()
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      actor_id = live_actor['id']
      row = c.execute('SELECT * FROM atrium_custom_icons WHERE id=?', (icon_id,)).fetchone()
      if row is None:
        raise ApiError(404, 'no_atrium_icon', 'That icon was deleted or does not exist.')
      if actor_role not in ('owner', 'consul') and row['uploaded_by'] != actor_id:
        raise ApiError(403, 'atrium_forbidden', 'Senators may only manage icons they uploaded')
      icon_ref = f"sha256:{row['sha256']}"
      refs = c.execute(
        "SELECT i.*, COALESCE(w.title, '') AS widget_title "
        'FROM atrium_items i LEFT JOIN widget_states w ON w.message_id = i.widget_message_id '
        'WHERE i.icon_ref=? ORDER BY i.id ASC',
        (icon_ref,),
      ).fetchall()
      remote_refs = c.execute(
        'SELECT * FROM atrium_remote_items WHERE icon_ref=? ORDER BY id ASC',
        (icon_ref,),
      ).fetchall()
      visible_ref_count = (len(refs) + len(remote_refs)) if actor_role == 'owner' else len(refs)
      if visible_ref_count and not force:
        raise ApiError(
          409, 'icon_in_use',
          f'Icon is currently used by {visible_ref_count} Atrium app(s).',
          usage_count=visible_ref_count,
        )
      if actor_role != 'owner':
        for ref_item in refs:
          self._check_item_set_icon_allowed(c, ref_item, live_actor, actor_role)
      cur_rev = self._atrium_rev(c)
      cur_local_rev = self._atrium_local_rev(c)
      reset_ids = []
      reset_remote_ids = []
      if refs or remote_refs:
        new_rev = cur_rev + 1
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', ?)", (str(new_rev),))
        if refs:
          new_local_rev = cur_local_rev + 1
          c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_local_rev', ?)", (str(new_local_rev),))
        else:
          new_local_rev = cur_local_rev
        for ref_item in refs:
          fallback = resolve_auto_icon_ref(ref_item['widget_message_id'], ref_item['widget_title'])
          c.execute(
            'UPDATE atrium_items SET icon_ref=?, updated_by=?, updated_at=? WHERE id=?',
            (fallback, actor_id, now, ref_item['id']),
          )
          c.execute(
            'INSERT INTO atrium_audit(rev, actor_principal_id, op, target_kind, target_id, '
            'widget_message_id, before_json, after_json, client_op_id, request_hash, response_json, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)',
            (
              new_rev, actor_id, 'set_icon', 'item', ref_item['id'], ref_item['widget_message_id'],
              dumps({'icon_ref': icon_ref}),
              dumps({'icon_ref': fallback, 'reason': 'icon_deleted'}),
              now,
            ),
          )
          reset_ids.append(ref_item['id'])
        for ref_rem in remote_refs:
          fallback = resolve_auto_icon_ref(
            _remote_auto_icon_seed(ref_rem['saved_guest_org_id'], ref_rem['remote_message_id']),
            ref_rem['cached_title'] or '',
          )
          c.execute(
            'UPDATE atrium_remote_items SET icon_ref=?, updated_by=?, updated_at=? WHERE id=?',
            (fallback, actor_id, now, ref_rem['id']),
          )
          c.execute(
            'INSERT INTO atrium_audit(rev, actor_principal_id, op, target_kind, target_id, '
            'widget_message_id, before_json, after_json, client_op_id, request_hash, response_json, created_at) '
            'VALUES (?, ?, ?, ?, ?, NULL, ?, ?, NULL, NULL, NULL, ?)',
            (
              new_rev, actor_id, 'remote_set_icon', 'item', ref_rem['id'],
              dumps({
                'remote': True,
                'saved_guest_org_id': ref_rem['saved_guest_org_id'],
                'remote_conv_id': ref_rem['remote_conv_id'],
                'remote_message_id': ref_rem['remote_message_id'],
                'icon_ref': icon_ref,
              }),
              dumps({
                'remote': True,
                'saved_guest_org_id': ref_rem['saved_guest_org_id'],
                'remote_conv_id': ref_rem['remote_conv_id'],
                'remote_message_id': ref_rem['remote_message_id'],
                'icon_ref': fallback,
                'reason': 'icon_deleted',
              }),
              now,
            ),
          )
          reset_remote_ids.append(ref_rem['id'])
      else:
        new_rev = cur_rev
        new_local_rev = cur_local_rev
      c.execute('DELETE FROM atrium_custom_icons WHERE id=?', (icon_id,))
      new_icons_rev = self._atrium_icons_rev(c) + 1
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_icons_rev', ?)", (str(new_icons_rev),))
      c.execute(
        'INSERT INTO atrium_icon_audit(icons_rev, actor_principal_id, op, icon_id, sha256, before_json, after_json, created_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (
          new_icons_rev, actor_id, 'icon_delete', icon_id, row['sha256'],
          dumps({'name': row['name'], 'fit': row['fit'], 'size_bytes': row['size_bytes'], 'uploaded_by': row['uploaded_by']}),
          dumps({'reset_item_ids': reset_ids}),
          now,
        ),
      )
      self.events.append(
        c, 'atrium', rev=new_rev, count=self._atrium_total_item_count(c), icons_rev=new_icons_rev,
      )
      deleted_sha = row['sha256']
      expected_rel = f"{deleted_sha[:2]}/{deleted_sha}.webp"
      if row['storage_relpath'] == expected_rel:
        unlink_path = self.settings.atrium_icons_path / expected_rel
    if unlink_path is not None:
      with self.db.tx() as c:
        if not c.execute('SELECT 1 FROM atrium_custom_icons WHERE sha256=?', (deleted_sha,)).fetchone():
          try:
            unlink_path.unlink(missing_ok=True)
          except OSError:
            pass
    self.events.notify()
    return {
      'ok': True,
      'deleted_id': icon_id,
      'reset_count': (len(reset_ids) + len(reset_remote_ids)) if actor_role == 'owner' else len(reset_ids),
      'rev': new_rev if actor_role == 'owner' else new_local_rev,
      'icons_rev': new_icons_rev,
    }

  def atrium_apply(self, actor, data):
    """Atomically apply 1..32 Atrium operations in one transaction with single rev bump."""
    if not isinstance(data, dict):
      raise ApiError(422, 'bad_atrium_ops', 'request body must be a JSON object')
    extra = set(data.keys()) - {'expected_rev', 'client_op_id', 'ops'}
    if extra:
      raise ApiError(422, 'bad_atrium_ops', f'unexpected field(s): {", ".join(sorted(extra))}')
    expected_rev = data.get('expected_rev')
    if type(expected_rev) is not int or expected_rev < 0 or expected_rev >= 2**63:
      raise ApiError(422, 'bad_expected_rev', 'expected_rev must be a non-negative integer')
    client_op_id = _clean_client_op_id(data.get('client_op_id'))
    ops = data.get('ops')
    if not isinstance(ops, list) or not (1 <= len(ops) <= ATRIUM_MAX_OPS_PER_BATCH):
      raise ApiError(422, 'bad_atrium_ops', f'ops must contain 1 to {ATRIUM_MAX_OPS_PER_BATCH} operations')
    for op in ops:
      if not isinstance(op, dict) or not isinstance(op.get('op'), str):
        raise ApiError(422, 'bad_atrium_op', 'each operation must be an object with a string op')

    if actor and actor['kind'] == 'guest':
      if _ops_touch_native(ops):
        raise ApiError(403, 'atrium_forbidden', 'operation is not available in personal Atrium')
      return self._guest_atrium_apply(actor, expected_rev, client_op_id, ops)

    with self.db.tx() as c:
      now = self.now()
      live_actor, actor_role = self._atrium_actor_role(c, actor)
      actor_id = live_actor['id']

      # Owner-only gate runs BEFORE unicode hashing, idempotency replay, rate limit, stale_rev, or target lookup.
      if _ops_touch_remote(ops) and actor_role != 'owner':
        raise ApiError(403, 'owner_only', 'only the Owner may manage remote Atrium items')
      if actor_role != 'owner' and _ops_touch_native(ops):
        raise ApiError(403, 'owner_only', 'only the Owner may manage native Atrium items')

      try:
        canonical_ops = json.dumps(ops, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
      except (TypeError, ValueError):
        raise ApiError(422, 'bad_atrium_ops', 'ops contains non-JSON values') from None
      try:
        canonical_bytes = canonical_ops.encode('utf-8')
      except UnicodeEncodeError:
        raise ApiError(422, 'invalid_unicode', 'ops contains invalid Unicode surrogate characters') from None
      req_hash = hashlib.sha256(canonical_bytes).hexdigest()

      # Actor-scoped idempotency check BEFORE rate limit and stale_rev check.
      if client_op_id is not None:
        existing = c.execute(
          'SELECT request_hash, response_json FROM atrium_audit '
          'WHERE actor_principal_id=? AND client_op_id=? LIMIT 1',
          (actor_id, client_op_id),
        ).fetchone()
        if existing is not None:
          if existing['request_hash'] != req_hash:
            raise ApiError(409, 'client_op_id_conflict', 'client_op_id already used with different operations')
          return self._project_layout_for_actor(c, live_actor, actor_role, loads(existing['response_json']))

      rl = self._atrium_owner_rl if actor_role == 'owner' else self._atrium_curator_rl
      rl_key = f'atrium:{actor_id}'
      wait = rl.retry_after([rl_key])
      if wait:
        raise ApiError(429, 'rate_limited', 'too many Atrium updates', retry_after=wait)

      current_rev = self._atrium_rev(c)
      current_local_rev = self._atrium_local_rev(c)
      expected_current = current_rev if actor_role == 'owner' else current_local_rev
      if expected_rev != expected_current:
        raise ApiError(409, 'stale_rev', 'Atrium revision is stale', current_rev=expected_current)

      # Charge rate limit after idempotency & stale_rev check (bounds probing and rapid writes).
      rl.fail([rl_key])

      temp_folders = {}
      pending_audits = []
      touched_local = False
      owner_refs = actor_role == 'owner'

      for raw_op in ops:
        op_name = raw_op['op']
        allowed_keys = _OP_ALLOWED_KEYS.get(op_name)
        if allowed_keys is None:
          raise ApiError(422, 'bad_atrium_op', f'unknown Atrium op: {op_name!r}')
        bad_keys = set(raw_op.keys()) - allowed_keys
        if bad_keys:
          raise ApiError(422, 'bad_atrium_op', f'unexpected key(s) for {op_name}: {", ".join(sorted(bad_keys))}')

        if op_name == 'native':
          flags = ('pinned', 'header', 'mobile')
          if raw_op.get('id') != 'calendar' or any(type(raw_op.get(k)) is not bool for k in flags):
            raise ApiError(422, 'bad_atrium_op', 'calendar requires pinned, header and mobile booleans')
          if raw_op['mobile'] and not raw_op['header']:
            raise ApiError(422, 'bad_atrium_op', 'mobile requires the header bar')
          before = self._atrium_calendar(c)
          cal = dict(kind='native', id='calendar', folder_id=None, sort_key=None)
          if before:
            cal.update(before)
          cal.update({k: raw_op[k] for k in flags})
          # Toggling header visibility must leave an existing pin exactly where it was.
          preserve = before and before['pinned'] and cal['pinned']
          self._place_calendar(c, before, cal, pending_audits, before_ref=_CALENDAR_REF if preserve else None)

        elif op_name == 'folder_create':
          touched_local = True
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may create folders')
          f_count = c.execute('SELECT COUNT(*) FROM atrium_folders').fetchone()[0]
          if f_count >= ATRIUM_MAX_FOLDERS:
            raise ApiError(409, 'atrium_full', f'Atrium folder limit ({ATRIUM_MAX_FOLDERS}) reached')
          name = _clean_atrium_text(raw_op.get('name'), 'name')
          temp_id = _clean_temp_id(raw_op.get('temp_id'))
          if temp_id is not None and temp_id in temp_folders:
            raise ApiError(422, 'duplicate_temp_id', f'duplicate temp_id: {temp_id!r}')
          before_ref = _parse_ref(
            raw_op.get('before'), temp_folders, allow_none=True, allow_folder=True,
            allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
          )
          top_entries = self._container_entries(c, None)
          if before_ref is not None and before_ref not in top_entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not at top level')
          cur = c.execute(
            'INSERT INTO atrium_folders(name, sort_key, locked, created_by, created_at, updated_at) '
            'VALUES (?, ?, 0, ?, ?, ?)',
            (name, ATRIUM_SORT_STEP * (len(top_entries) + 1), actor_id, now, now),
          )
          fid = cur.lastrowid
          new_entries = self._insert_entry(top_entries, ('folder', fid), before_ref)
          self._renumber_container(c, new_entries)
          if temp_id is not None:
            temp_folders[temp_id] = fid
          sk = c.execute('SELECT sort_key FROM atrium_folders WHERE id=?', (fid,)).fetchone()[0]
          pending_audits.append((
            'folder_create', 'folder', fid, None, None,
            {'id': fid, 'name': name, 'locked': False, 'sort_key': sk},
          ))

        elif op_name == 'folder_rename':
          touched_local = True
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may rename folders')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders)
          folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
          if folder is None:
            raise ApiError(404, 'no_atrium_folder', 'folder not found')
          self._check_folder_unlocked(folder, actor_role)
          name = _clean_atrium_text(raw_op.get('name'), 'name')
          old_name = folder['name']
          c.execute('UPDATE atrium_folders SET name=?, updated_at=? WHERE id=?', (name, now, fid))
          pending_audits.append((
            'folder_rename', 'folder', fid, None,
            {'name': old_name}, {'name': name},
          ))

        elif op_name == 'folder_delete':
          touched_local = True
          if actor_role not in ('owner', 'consul'):
            raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may delete folders')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders)
          disposition = raw_op.get('items')
          if disposition == 'promote':
            disposition = 'move_to_top'
          elif disposition == 'remove':
            disposition = 'unpin'
          if disposition not in ('move_to_top', 'unpin'):
            raise ApiError(422, 'bad_folder_delete_mode', 'items must be "move_to_top" or "unpin"')
          folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
          if folder is None:
            raise ApiError(404, 'no_atrium_folder', 'folder not found')
          self._check_folder_unlocked(folder, actor_role)
          children = c.execute(
            'SELECT * FROM atrium_items WHERE folder_id=? ORDER BY sort_key ASC, id ASC',
            (fid,),
          ).fetchall()
          remote_children = c.execute(
            'SELECT * FROM atrium_remote_items WHERE folder_id=? ORDER BY sort_key ASC, id ASC',
            (fid,),
          ).fetchall()
          if actor_role != 'owner':
            for ch in children:
              if ch['locked']:
                raise ApiError(403, 'owner_locked', 'folder contains an Owner-locked item')
          top_entries = self._container_entries(c, None)
          folder_pos = top_entries.index(('folder', fid))
          remaining_top = [e for e in top_entries if e != ('folder', fid)]
          child_ids = [ch['id'] for ch in children]
          if actor_role == 'owner':
            merged_children = [
              (ch['sort_key'], 1, ch['id'], 'item', ch) for ch in children
            ]
            merged_children.extend(
              (rc['sort_key'], 2, rc['id'], 'remote_item', rc) for rc in remote_children
            )
            merged_children.sort(key=lambda t: (t[0], t[1], t[2]))
            if disposition == 'move_to_top':
              for offset, (_sk, _ko, cid_row, ckind, row_obj) in enumerate(merged_children):
                if ckind == 'item':
                  c.execute(
                    'UPDATE atrium_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
                    (actor_id, now, cid_row),
                  )
                else:
                  c.execute(
                    'UPDATE atrium_remote_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
                    (actor_id, now, cid_row),
                  )
                remaining_top.insert(folder_pos + offset, (ckind, cid_row))
            else:
              for _sk, _ko, cid_row, ckind, row_obj in merged_children:
                if ckind == 'item':
                  c.execute('DELETE FROM atrium_items WHERE id=?', (cid_row,))
                else:
                  c.execute('DELETE FROM atrium_remote_items WHERE id=?', (cid_row,))
                  pending_audits.append((
                    'remote_unpin', 'item', cid_row, None,
                    {
                      'remote': True,
                      'id': cid_row,
                      'saved_guest_org_id': row_obj['saved_guest_org_id'],
                      'remote_conv_id': row_obj['remote_conv_id'],
                      'remote_message_id': row_obj['remote_message_id'],
                      'folder_id': fid,
                      'label': row_obj['label'],
                      'cached_title': row_obj['cached_title'],
                      'icon_ref': row_obj['icon_ref'],
                      'locked': bool(row_obj['locked']),
                    },
                    None,
                  ))
          else:
            # Non-Owner curator: never fail or delete Owner's hidden remote pins; auto-promote to root.
            promoted_entries = []
            if disposition == 'move_to_top':
              for ch in children:
                c.execute(
                  'UPDATE atrium_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
                  (actor_id, now, ch['id']),
                )
                promoted_entries.append(('item', ch['id']))
            else:
              for ch_id in child_ids:
                c.execute('DELETE FROM atrium_items WHERE id=?', (ch_id,))
            for rc in remote_children:
              c.execute(
                'UPDATE atrium_remote_items SET folder_id=NULL, updated_by=?, updated_at=? WHERE id=?',
                (actor_id, now, rc['id']),
              )
              promoted_entries.append(('remote_item', rc['id']))
              pending_audits.append((
                'remote_move', 'item', rc['id'], None,
                {
                  'remote': True,
                  'saved_guest_org_id': rc['saved_guest_org_id'],
                  'remote_conv_id': rc['remote_conv_id'],
                  'remote_message_id': rc['remote_message_id'],
                  'folder_id': fid,
                  'sort_key': rc['sort_key'],
                },
                {
                  'remote': True,
                  'saved_guest_org_id': rc['saved_guest_org_id'],
                  'remote_conv_id': rc['remote_conv_id'],
                  'remote_message_id': rc['remote_message_id'],
                  'folder_id': None,
                  'reason': 'folder_deleted',
                },
              ))
            for offset, ent in enumerate(promoted_entries):
              remaining_top.insert(folder_pos + offset, ent)
          cal = self._atrium_calendar(c)
          c.execute('DELETE FROM atrium_folders WHERE id=?', (fid,))
          self._renumber_container(c, remaining_top)
          if cal and cal['pinned'] and cal['folder_id'] == fid:
            # Curators cannot remove a private pin, even when removing local children.
            keep = actor_role != 'owner' or disposition == 'move_to_top'
            self._place_calendar(c, cal, dict(cal, pinned=keep, folder_id=None), pending_audits,
                                 reason='folder_deleted')
          pending_audits.append((
            'folder_delete', 'folder', fid, None,
            {
              'id': fid, 'name': folder['name'], 'locked': bool(folder['locked']),
              'disposition': disposition, 'disposed_item_ids': child_ids,
            },
            None,
          ))

        elif op_name == 'pin':
          touched_local = True
          wmid = _pos_int(raw_op.get('widget_message_id'), 'bad_widget_message_id')
          wrow = self._load_widget_for_pin(c, live_actor, actor_role, wmid)
          if c.execute('SELECT 1 FROM atrium_items WHERE widget_message_id=?', (wmid,)).fetchone():
            raise ApiError(409, 'already_pinned', 'widget is already pinned in Atrium')
          if self._atrium_item_count(c) >= ATRIUM_MAX_ITEMS:
            raise ApiError(409, 'atrium_full', f'Atrium item limit ({ATRIUM_MAX_ITEMS}) reached')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders, allow_none=True)
          if fid is not None:
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            self._check_folder_unlocked(folder, actor_role)
            in_folder = (
              len(self._container_entries(c, fid)) if actor_role == 'owner'
              else c.execute('SELECT COUNT(*) FROM atrium_items WHERE folder_id=?', (fid,)).fetchone()[0]
            )
            if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
              raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
          raw_label = raw_op.get('label')
          label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          raw_icon = raw_op.get('icon_ref')
          if raw_icon is None:
            raw_icon = 'auto'
          icon_ref = validate_icon_ref(raw_icon, c=c, message_id=wmid, title=wrow['title'], allow_auto=True)
          before_ref = _parse_ref(
            raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(fid is None),
            allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
          )
          entries = self._container_entries(c, fid)
          if before_ref is not None and before_ref not in entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not in the target container')
          cur = c.execute(
            'INSERT INTO atrium_items(widget_message_id, folder_id, label, icon_ref, sort_key, locked, '
            'pinned_by, pinned_at, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)',
            (wmid, fid, label, icon_ref, ATRIUM_SORT_STEP * (len(entries) + 1), actor_id, now, actor_id, now),
          )
          iid = cur.lastrowid
          # Task #430: a new top-level app goes to the left; inside a folder it goes last.
          new_entries = self._insert_entry(entries, ('item', iid), before_ref, prepend=fid is None)
          self._renumber_container(c, new_entries)
          overflow_audits = []
          if actor_role != 'owner' and fid is not None:
            self._promote_folder_overflow_remotes(c, fid, actor_id, now, overflow_audits)
          sk = c.execute('SELECT sort_key FROM atrium_items WHERE id=?', (iid,)).fetchone()[0]
          pending_audits.append((
            'pin', 'item', iid, wmid, None,
            {'id': iid, 'widget_message_id': wmid, 'folder_id': fid, 'label': label, 'icon_ref': icon_ref,
             'sort_key': sk},
          ))
          pending_audits.extend(overflow_audits)

        elif op_name == 'unpin':
          touched_local = True
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_mutable(c, item, actor_id, actor_role)
          old_fid = item['folder_id']
          c.execute('DELETE FROM atrium_items WHERE id=?', (iid,))
          self._renumber_container(c, self._container_entries(c, old_fid))
          pending_audits.append((
            'unpin', 'item', iid, item['widget_message_id'],
            {'id': iid, 'widget_message_id': item['widget_message_id'], 'folder_id': old_fid,
             'label': item['label'], 'icon_ref': item['icon_ref'], 'locked': bool(item['locked'])},
            None,
          ))

        elif op_name == 'move':
          target_kind, target_id = _parse_ref(
            raw_op.get('target'), temp_folders, allow_none=False, allow_folder=True,
            allow_remote=owner_refs, allow_native=owner_refs, code='bad_atrium_target',
          )
          dest_fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders, allow_none=True)
          if target_kind == 'folder':
            touched_local = True
            if actor_role not in ('owner', 'consul'):
              raise ApiError(403, 'atrium_forbidden', 'only Owner or Consul may reorder folders')
            if dest_fid is not None:
              raise ApiError(422, 'nested_folder_unsupported', 'folders cannot be placed inside folders')
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (target_id,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            self._check_folder_unlocked(folder, actor_role)
            before_ref = _parse_ref(
              raw_op.get('before'), temp_folders, allow_none=True, allow_folder=True,
              allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
            )
            entries = self._container_entries(c, None)
            old_sk = folder['sort_key']
            if before_ref != ('folder', target_id):
              entries = self._insert_entry(entries, ('folder', target_id), before_ref)
              self._renumber_container(c, entries)
            c.execute('UPDATE atrium_folders SET updated_at=? WHERE id=?', (now, target_id))
            new_sk = c.execute('SELECT sort_key FROM atrium_folders WHERE id=?', (target_id,)).fetchone()[0]
            pending_audits.append((
              'move', 'folder', target_id, None,
              {'sort_key': old_sk}, {'sort_key': new_sk},
            ))
          elif target_kind == 'native':
            cal = self._atrium_calendar(c)
            if not cal or not cal['pinned']:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            before_ref = _parse_ref(
              raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(dest_fid is None),
              allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
            )
            self._place_calendar(c, cal, dict(cal, folder_id=dest_fid), pending_audits, before_ref=before_ref)
          elif target_kind == 'remote_item':
            item = c.execute('SELECT * FROM atrium_remote_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            old_fid = item['folder_id']
            old_sk = item['sort_key']
            if dest_fid is not None:
              dest_folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (dest_fid,)).fetchone()
              if dest_folder is None:
                raise ApiError(404, 'no_atrium_folder', 'destination folder not found')
              if dest_fid != old_fid:
                in_folder = len(self._container_entries(c, dest_fid))
                if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
                  raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
            before_ref = _parse_ref(
              raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(dest_fid is None),
              allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
            )
            if dest_fid != old_fid:
              dest_entries = self._container_entries(c, dest_fid)
              if before_ref is not None and before_ref not in dest_entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in destination container')
              c.execute(
                'UPDATE atrium_remote_items SET folder_id=?, updated_by=?, updated_at=? WHERE id=?',
                (dest_fid, actor_id, now, target_id),
              )
              self._renumber_container(c, self._container_entries(c, old_fid))
              dest_entries = self._insert_entry(dest_entries, ('remote_item', target_id), before_ref)
              self._renumber_container(c, dest_entries)
            else:
              entries = self._container_entries(c, old_fid)
              if before_ref is not None and before_ref != ('remote_item', target_id) and before_ref not in entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in container')
              if before_ref != ('remote_item', target_id):
                entries = self._insert_entry(entries, ('remote_item', target_id), before_ref)
                self._renumber_container(c, entries)
              c.execute('UPDATE atrium_remote_items SET updated_by=?, updated_at=? WHERE id=?', (actor_id, now, target_id))
            new_sk = c.execute('SELECT sort_key FROM atrium_remote_items WHERE id=?', (target_id,)).fetchone()[0]
            pending_audits.append((
              'remote_move', 'item', target_id, None,
              {
                'remote': True,
                'saved_guest_org_id': item['saved_guest_org_id'],
                'remote_conv_id': item['remote_conv_id'],
                'remote_message_id': item['remote_message_id'],
                'folder_id': old_fid, 'sort_key': old_sk,
              },
              {
                'remote': True,
                'saved_guest_org_id': item['saved_guest_org_id'],
                'remote_conv_id': item['remote_conv_id'],
                'remote_message_id': item['remote_message_id'],
                'folder_id': dest_fid, 'sort_key': new_sk,
              },
            ))
          else:
            touched_local = True
            item = c.execute('SELECT * FROM atrium_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            self._check_item_mutable(c, item, actor_id, actor_role)
            old_fid = item['folder_id']
            old_sk = item['sort_key']
            if dest_fid is not None:
              dest_folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (dest_fid,)).fetchone()
              if dest_folder is None:
                raise ApiError(404, 'no_atrium_folder', 'destination folder not found')
              self._check_folder_unlocked(dest_folder, actor_role)
              if dest_fid != old_fid:
                in_folder = (
                  len(self._container_entries(c, dest_fid)) if actor_role == 'owner'
                  else c.execute('SELECT COUNT(*) FROM atrium_items WHERE folder_id=?', (dest_fid,)).fetchone()[0]
                )
                if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
                  raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
            before_ref = _parse_ref(
              raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(dest_fid is None),
              allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
            )
            overflow_audits = []
            if dest_fid != old_fid:
              dest_entries = self._container_entries(c, dest_fid)
              if before_ref is not None and before_ref not in dest_entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in destination container')
              c.execute(
                'UPDATE atrium_items SET folder_id=?, updated_by=?, updated_at=? WHERE id=?',
                (dest_fid, actor_id, now, target_id),
              )
              self._renumber_container(c, self._container_entries(c, old_fid))
              dest_entries = self._insert_entry(dest_entries, ('item', target_id), before_ref)
              self._renumber_container(c, dest_entries)
              if actor_role != 'owner' and dest_fid is not None:
                self._promote_folder_overflow_remotes(c, dest_fid, actor_id, now, overflow_audits)
            else:
              entries = self._container_entries(c, old_fid)
              if before_ref is not None and before_ref != ('item', target_id) and before_ref not in entries:
                raise ApiError(422, 'bad_before_target', 'before reference is not in container')
              if before_ref != ('item', target_id):
                entries = self._insert_entry(entries, ('item', target_id), before_ref)
                self._renumber_container(c, entries)
              c.execute('UPDATE atrium_items SET updated_by=?, updated_at=? WHERE id=?', (actor_id, now, target_id))
            new_sk = c.execute('SELECT sort_key FROM atrium_items WHERE id=?', (target_id,)).fetchone()[0]
            pending_audits.append((
              'move', 'item', target_id, item['widget_message_id'],
              {'folder_id': old_fid, 'sort_key': old_sk},
              {'folder_id': dest_fid, 'sort_key': new_sk},
            ))
            pending_audits.extend(overflow_audits)

        elif op_name == 'set_label':
          touched_local = True
          if 'label' not in raw_op:
            raise ApiError(422, 'bad_atrium_label', 'label is required (string or null)')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_mutable(c, item, actor_id, actor_role)
          raw_label = raw_op['label']
          new_label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          old_label = item['label']
          c.execute(
            'UPDATE atrium_items SET label=?, updated_by=?, updated_at=? WHERE id=?',
            (new_label, actor_id, now, iid),
          )
          pending_audits.append((
            'set_label', 'item', iid, item['widget_message_id'],
            {'label': old_label}, {'label': new_label},
          ))

        elif op_name == 'set_icon':
          touched_local = True
          if 'icon_ref' not in raw_op:
            raise ApiError(422, 'bad_icon_ref', 'icon_ref is required')
          iid = _pos_int(raw_op.get('item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_items WHERE id=?', (iid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          self._check_item_set_icon_allowed(c, item, live_actor, actor_role)
          w_title = c.execute(
            'SELECT title FROM widget_states WHERE message_id=?', (item['widget_message_id'],)
          ).fetchone()
          title_str = w_title['title'] if w_title else ''
          new_icon = validate_icon_ref(
            raw_op['icon_ref'], c=c, message_id=item['widget_message_id'], title=title_str, allow_auto=True,
          )
          old_icon = item['icon_ref']
          c.execute(
            'UPDATE atrium_items SET icon_ref=?, updated_by=?, updated_at=? WHERE id=?',
            (new_icon, actor_id, now, iid),
          )
          pending_audits.append((
            'set_icon', 'item', iid, item['widget_message_id'],
            {'icon_ref': old_icon}, {'icon_ref': new_icon},
          ))

        elif op_name == 'remote_pin':
          org_id = _pos_int(raw_op.get('saved_guest_org_id'), 'bad_saved_guest_org_id')
          rcid = _pos_int(raw_op.get('remote_conv_id'), 'bad_remote_conv_id')
          rmid = _pos_int(raw_op.get('remote_message_id'), 'bad_remote_message_id')
          if not c.execute('SELECT 1 FROM saved_guest_orgs WHERE id=?', (org_id,)).fetchone():
            raise ApiError(404, 'no_saved_org', 'saved org not found')
          if c.execute(
            'SELECT 1 FROM atrium_remote_items WHERE saved_guest_org_id=? AND remote_message_id=?',
            (org_id, rmid),
          ).fetchone():
            raise ApiError(409, 'already_pinned', 'widget is already pinned in Atrium')
          if self._atrium_remote_item_count(c) >= ATRIUM_MAX_REMOTE_ITEMS:
            raise ApiError(409, 'atrium_full', f'Atrium remote item limit ({ATRIUM_MAX_REMOTE_ITEMS}) reached')
          fid = _resolve_folder_ref(raw_op.get('folder_id'), temp_folders, allow_none=True)
          if fid is not None:
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (fid,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            in_folder = len(self._container_entries(c, fid))
            if in_folder >= ATRIUM_MAX_ITEMS_PER_FOLDER:
              raise ApiError(409, 'atrium_full', f'folder item limit ({ATRIUM_MAX_ITEMS_PER_FOLDER}) reached')
          raw_label = raw_op.get('label')
          label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          raw_title = raw_op.get('cached_title')
          cached_title = (
            _clean_atrium_text(raw_title, 'cached_title', max_len=ATRIUM_CACHED_TITLE_MAX)
            if raw_title is not None else None
          )
          raw_icon = raw_op.get('icon_ref')
          if raw_icon is None:
            raw_icon = 'auto'
          icon_ref = validate_icon_ref(
            raw_icon, c=c,
            message_id=_remote_auto_icon_seed(org_id, rmid),
            title=cached_title or '',
            allow_auto=True,
          )
          before_ref = _parse_ref(
            raw_op.get('before'), temp_folders, allow_none=True, allow_folder=(fid is None),
            allow_remote=owner_refs, allow_native=owner_refs, code='bad_before_target',
          )
          entries = self._container_entries(c, fid)
          if before_ref is not None and before_ref not in entries:
            raise ApiError(422, 'bad_before_target', 'before reference is not in the target container')
          cur = c.execute(
            'INSERT INTO atrium_remote_items('
            'saved_guest_org_id, remote_conv_id, remote_message_id, folder_id, label, cached_title, '
            'icon_ref, sort_key, locked, pinned_by, pinned_at, updated_by, updated_at'
            ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)',
            (org_id, rcid, rmid, fid, label, cached_title, icon_ref,
             ATRIUM_SORT_STEP * (len(entries) + 1), actor_id, now, actor_id, now),
          )
          riid = cur.lastrowid
          new_entries = self._insert_entry(entries, ('remote_item', riid), before_ref, prepend=fid is None)
          self._renumber_container(c, new_entries)
          sk = c.execute('SELECT sort_key FROM atrium_remote_items WHERE id=?', (riid,)).fetchone()[0]
          pending_audits.append((
            'remote_pin', 'item', riid, None, None,
            {
              'remote': True, 'id': riid, 'saved_guest_org_id': org_id,
              'remote_conv_id': rcid, 'remote_message_id': rmid,
              'folder_id': fid, 'label': label, 'cached_title': cached_title,
              'icon_ref': icon_ref, 'sort_key': sk,
            },
          ))

        elif op_name == 'remote_unpin':
          riid = _pos_int(raw_op.get('remote_item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_remote_items WHERE id=?', (riid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          old_fid = item['folder_id']
          c.execute('DELETE FROM atrium_remote_items WHERE id=?', (riid,))
          self._renumber_container(c, self._container_entries(c, old_fid))
          pending_audits.append((
            'remote_unpin', 'item', riid, None,
            {
              'remote': True, 'id': riid,
              'saved_guest_org_id': item['saved_guest_org_id'],
              'remote_conv_id': item['remote_conv_id'],
              'remote_message_id': item['remote_message_id'],
              'folder_id': old_fid, 'label': item['label'], 'cached_title': item['cached_title'],
              'icon_ref': item['icon_ref'], 'locked': bool(item['locked']),
            },
            None,
          ))

        elif op_name == 'remote_set_label':
          if 'label' not in raw_op:
            raise ApiError(422, 'bad_atrium_label', 'label is required (string or null)')
          riid = _pos_int(raw_op.get('remote_item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_remote_items WHERE id=?', (riid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          raw_label = raw_op['label']
          new_label = _clean_atrium_text(raw_label, 'label') if raw_label is not None else None
          old_label = item['label']
          c.execute(
            'UPDATE atrium_remote_items SET label=?, updated_by=?, updated_at=? WHERE id=?',
            (new_label, actor_id, now, riid),
          )
          pending_audits.append((
            'remote_set_label', 'item', riid, None,
            {
              'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
              'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
              'label': old_label,
            },
            {
              'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
              'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
              'label': new_label,
            },
          ))

        elif op_name == 'remote_set_icon':
          if 'icon_ref' not in raw_op:
            raise ApiError(422, 'bad_icon_ref', 'icon_ref is required')
          riid = _pos_int(raw_op.get('remote_item_id'), 'bad_atrium_item_id')
          item = c.execute('SELECT * FROM atrium_remote_items WHERE id=?', (riid,)).fetchone()
          if item is None:
            raise ApiError(404, 'no_atrium_item', 'item not found')
          new_icon = validate_icon_ref(
            raw_op['icon_ref'], c=c,
            message_id=_remote_auto_icon_seed(item['saved_guest_org_id'], item['remote_message_id']),
            title=item['cached_title'] or '',
            allow_auto=True,
          )
          old_icon = item['icon_ref']
          c.execute(
            'UPDATE atrium_remote_items SET icon_ref=?, updated_by=?, updated_at=? WHERE id=?',
            (new_icon, actor_id, now, riid),
          )
          pending_audits.append((
            'remote_set_icon', 'item', riid, None,
            {
              'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
              'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
              'icon_ref': old_icon,
            },
            {
              'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
              'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
              'icon_ref': new_icon,
            },
          ))

        elif op_name == 'lock':
          if actor_role != 'owner':
            raise ApiError(403, 'owner_only', 'only the Owner may lock or unlock Atrium entries')
          locked = raw_op.get('locked')
          if type(locked) is not bool:
            raise ApiError(422, 'bad_lock_flag', 'locked must be a boolean')
          target_kind, target_id = _parse_ref(
            raw_op.get('target'), temp_folders, allow_none=False, allow_folder=True,
            allow_remote=True, code='bad_atrium_target',
          )
          if target_kind == 'folder':
            touched_local = True
            folder = c.execute('SELECT * FROM atrium_folders WHERE id=?', (target_id,)).fetchone()
            if folder is None:
              raise ApiError(404, 'no_atrium_folder', 'folder not found')
            old_locked = bool(folder['locked'])
            c.execute(
              'UPDATE atrium_folders SET locked=?, updated_at=? WHERE id=?',
              (1 if locked else 0, now, target_id),
            )
            pending_audits.append((
              'lock', 'folder', target_id, None,
              {'locked': old_locked}, {'locked': locked},
            ))
          elif target_kind == 'remote_item':
            item = c.execute('SELECT * FROM atrium_remote_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            old_locked = bool(item['locked'])
            c.execute(
              'UPDATE atrium_remote_items SET locked=?, updated_by=?, updated_at=? WHERE id=?',
              (1 if locked else 0, actor_id, now, target_id),
            )
            pending_audits.append((
              'remote_lock', 'item', target_id, None,
              {
                'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
                'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
                'locked': old_locked,
              },
              {
                'remote': True, 'saved_guest_org_id': item['saved_guest_org_id'],
                'remote_conv_id': item['remote_conv_id'], 'remote_message_id': item['remote_message_id'],
                'locked': locked,
              },
            ))
          else:
            touched_local = True
            item = c.execute('SELECT * FROM atrium_items WHERE id=?', (target_id,)).fetchone()
            if item is None:
              raise ApiError(404, 'no_atrium_item', 'item not found')
            old_locked = bool(item['locked'])
            c.execute(
              'UPDATE atrium_items SET locked=?, updated_by=?, updated_at=? WHERE id=?',
              (1 if locked else 0, actor_id, now, target_id),
            )
            pending_audits.append((
              'lock', 'item', target_id, item['widget_message_id'],
              {'locked': old_locked}, {'locked': locked},
            ))

      # Bump meta.atrium_rev exactly once per batch; bump atrium_local_rev only when local state changed.
      new_rev = current_rev + 1
      c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', ?)", (str(new_rev),))
      if touched_local:
        new_local_rev = current_local_rev + 1
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_local_rev', ?)", (str(new_local_rev),))

      # Build the layout response (projected per actor readability) before inserting audit rows.
      full_layout = self._atrium_layout(c, include_remote=(actor_role == 'owner'))
      result = self._project_layout_for_actor(c, live_actor, actor_role, full_layout)
      resp_json = dumps(result) if client_op_id is not None else None

      for idx, (op_name, t_kind, t_id, wmid, before_obj, after_obj) in enumerate(pending_audits):
        c.execute(
          'INSERT INTO atrium_audit(rev, actor_principal_id, op, target_kind, target_id, '
          'widget_message_id, before_json, after_json, client_op_id, request_hash, response_json, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (
            new_rev, actor_id, op_name, t_kind, t_id, wmid,
            dumps(before_obj) if before_obj is not None else None,
            dumps(after_obj) if after_obj is not None else None,
            client_op_id if idx == 0 else None,
            req_hash if idx == 0 else None,
            resp_json if idx == 0 else None,
            now,
          ),
        )

      # Single Owner-only SSE event carrying {rev, count, icons_rev}.
      self.events.append(
        c, 'atrium', rev=new_rev, count=self._atrium_total_item_count(c), icons_rev=self._atrium_icons_rev(c),
      )

    self.events.notify()
    return result
