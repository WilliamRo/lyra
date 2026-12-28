# =============================================================================
# widget_shares.py: Owner-managed public read-only widget shares (Task #556).
# =============================================================================

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import unicodedata
import zlib
from urllib.parse import parse_qs, quote, urlsplit

from .attachments import _SHA256_RE, thumbnail_filename
from .db import loads
from .events import ApiError
from .large_files import parse_range
from .security import LoginThrottle, SCRYPT_N, SCRYPT_P, SCRYPT_R
from .widgets import bundle_path, checked_html


# Unambiguous readable alphabet (excludes 0, O, 1, I, l).
PASSCODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
PASSCODE_MIN_LEN = 4
PASSCODE_MAX_LEN = 32
GENERATED_PASSCODE_LEN = 8
DEFAULT_EXPIRY_SEC = 7 * 86400
MAX_EXPIRY_SEC = 10 * 365 * 86400
EXPIRY_PRESETS = {
  '24h': 86400,
  '7d': 7 * 86400,
  '30d': 30 * 86400,
  'never': None,
}
MAX_ACTIVE_SHARES_PER_WIDGET = 50

SHARE_COOKIE_NAME = 'lyra_ws_share'
SHARE_COOKIE_TTL_SEC = 7 * 86400
UNLOCK_MAX_FAILURES = 5
UNLOCK_WINDOW_SEC = 900
UNLOCK_MAX_BUCKETS = 4096
UNLOCK_BODY_LIMIT = 4096

# Parent CSP for the anonymous /s/{slug} shell. Author code executes inside
# /static/widget-frame.html (sandbox="allow-scripts", WIDGET_FRAME_CSP).
WIDGET_SHARE_CSP = (
  "default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self'; "
  "style-src-attr 'unsafe-inline'; img-src 'self' blob:; connect-src 'self'; font-src 'self'; "
  "frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
  "object-src 'none'; media-src 'none'"
)

_PUBLIC_PAGE_RE = re.compile(r'^/s/([A-Za-z0-9_-]{1,128})$')
_PUBLIC_UNLOCK_RE = re.compile(r'^/s/([A-Za-z0-9_-]{1,128})/unlock$')
_PUBLIC_DATA_RE = re.compile(r'^/s/([A-Za-z0-9_-]{1,128})/data$')
_PUBLIC_MEDIA_RE = re.compile(r'^/s/([A-Za-z0-9_-]{1,128})/media/([A-Za-z0-9_-]{1,32})$')

_B64URL_RE = re.compile(r'^[A-Za-z0-9_-]+$')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')

# Active-share media guard reused by orphan attachment GC and storage accounting.
ACTIVE_SHARE_MEDIA_NOT_EXISTS_SQL = (
  'AND NOT EXISTS ('
  'SELECT 1 FROM widget_share_media wsm '
  'JOIN widget_shares ws ON ws.id=wsm.share_id '
  'WHERE wsm.attachment_id=a.id '
  'AND ws.revoked_at IS NULL '
  'AND (ws.expires_at IS NULL OR ws.expires_at > ?))'
)


def generate_passcode(length=GENERATED_PASSCODE_LEN):
  return ''.join(secrets.choice(PASSCODE_ALPHABET) for _ in range(length))


def validate_passcode(raw):
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_passcode', 'passcode must be a string')
  if not (PASSCODE_MIN_LEN <= len(raw) <= PASSCODE_MAX_LEN):
    raise ApiError(
      422, 'bad_passcode',
      f'passcode must be between {PASSCODE_MIN_LEN} and {PASSCODE_MAX_LEN} characters',
    )
  if raw != raw.strip():
    raise ApiError(422, 'bad_passcode', 'passcode must not have leading or trailing whitespace')
  for ch in raw:
    if not ch.isprintable() or unicodedata.category(ch) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp'):
      raise ApiError(422, 'bad_passcode', 'passcode must contain printable characters only')
  return raw


def hash_passcode(passcode):
  salt = secrets.token_bytes(16)
  dk = hashlib.scrypt(
    passcode.encode('utf-8'),
    salt=salt,
    n=SCRYPT_N,
    r=SCRYPT_R,
    p=SCRYPT_P,
    maxmem=64 * 1024 * 1024,
    dklen=32,
  )
  salt_b64 = base64.b64encode(salt).decode('ascii')
  dk_b64 = base64.b64encode(dk).decode('ascii')
  return f'scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${dk_b64}', salt_b64


def verify_passcode(passcode, stored_hash, stored_salt):
  try:
    algo, n, r, p, dk_b64 = stored_hash.split('$')
    if algo != 'scrypt':
      return False
    salt = base64.b64decode(stored_salt)
    want = base64.b64decode(dk_b64)
    if len(salt) < 8 or len(want) < 16:
      return False
    got = hashlib.scrypt(
      passcode.encode('utf-8'),
      salt=salt,
      n=int(n),
      r=int(r),
      p=int(p),
      maxmem=64 * 1024 * 1024,
      dklen=len(want),
    )
    return hmac.compare_digest(got, want)
  except (ValueError, TypeError):
    return False


# Precomputed dummy hash so missing, expired, or revoked slugs still execute scrypt.
_DUMMY_HASH, _DUMMY_SALT = hash_passcode('dummy-passcode-timing-parity')


def _canon_json(raw):
  val = loads(raw, {})
  return json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _positive_id(raw, code='bad_widget_share'):
  if type(raw) is not int or not 0 < raw < 2**63:
    raise ApiError(422, code, 'invalid identifier')
  return raw


def _parse_expiry(data, now, *, default_on_missing):
  has_in = 'expires_in' in data
  has_at = 'expires_at' in data
  if has_in and has_at:
    raise ApiError(422, 'bad_expiry', 'specify either expires_in or expires_at, not both')
  if not has_in and not has_at:
    if default_on_missing:
      return True, now + DEFAULT_EXPIRY_SEC
    return False, None
  if has_in:
    val = data['expires_in']
    if val is None or val == 'never':
      return True, None
    if isinstance(val, str):
      if val in EXPIRY_PRESETS:
        sec = EXPIRY_PRESETS[val]
        return True, (None if sec is None else now + sec)
      raise ApiError(422, 'bad_expiry', 'expires_in must be 24h, 7d, 30d, never, or positive seconds')
    if type(val) in (int, float) and math.isfinite(val) and 1 <= val <= MAX_EXPIRY_SEC:
      return True, now + float(val)
    raise ApiError(422, 'bad_expiry', 'expires_in must be 24h, 7d, 30d, never, or positive seconds')
  val = data['expires_at']
  if val is None:
    return True, None
  if type(val) in (int, float) and math.isfinite(val):
    if val <= now:
      raise ApiError(422, 'bad_expiry', 'expires_at must be in the future')
    if val > now + MAX_EXPIRY_SEC:
      raise ApiError(422, 'bad_expiry', 'expires_at is too far in the future')
    return True, float(val)
  raise ApiError(422, 'bad_expiry', 'expires_at must be a future Unix timestamp or null')


def _sign_share_cookie(secret_bytes, slug, share_id, code_version, exp):
  payload = json.dumps(
    {'sid': int(share_id), 'cv': int(code_version), 'exp': int(exp)},
    separators=(',', ':'),
  ).encode('utf-8')
  payload_b64 = base64.urlsafe_b64encode(payload).rstrip(b'=').decode('ascii')
  mac = hmac.new(
    secret_bytes,
    f'lyra-widget-share-v1\n{slug}\n{payload_b64}'.encode('utf-8'),
    hashlib.sha256,
  ).hexdigest()
  return f'{payload_b64}.{mac}'


def _verify_share_cookie(secret_bytes, slug, raw_val, now):
  if not isinstance(raw_val, str) or not raw_val or len(raw_val) > 512:
    return None
  payload_b64, sep, sig = raw_val.partition('.')
  if not sep or not _B64URL_RE.fullmatch(payload_b64) or not _HEX64_RE.fullmatch(sig):
    return None
  expected = hmac.new(
    secret_bytes,
    f'lyra-widget-share-v1\n{slug}\n{payload_b64}'.encode('utf-8'),
    hashlib.sha256,
  ).hexdigest()
  if not hmac.compare_digest(sig, expected):
    return None
  try:
    padded = payload_b64 + ('=' * ((-len(payload_b64)) % 4))
    obj = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
  except (ValueError, UnicodeDecodeError):
    return None
  if not isinstance(obj, dict) or set(obj) != {'sid', 'cv', 'exp'}:
    return None
  sid, cv, exp = obj['sid'], obj['cv'], obj['exp']
  if type(sid) is not int or type(cv) is not int or type(exp) is not int:
    return None
  if sid <= 0 or cv < 1 or exp <= now:
    return None
  return sid, cv, exp


def _extract_share_cookies(cookie_header):
  vals = []
  for part in (cookie_header or '').split(';'):
    k, sep, v = part.strip().partition('=')
    if sep and k == SHARE_COOKIE_NAME:
      vals.append(v.strip())
  return vals


def _format_share_cookie(slug, value, max_age, *, secure):
  attrs = [
    f'{SHARE_COOKIE_NAME}={value}',
    f'Path=/s/{slug}',
    'HttpOnly',
    'SameSite=Lax',
  ]
  if secure:
    attrs.append('Secure')
  attrs.append(f'Max-Age={max(0, int(max_age))}')
  return '; '.join(attrs)


def _locked_page_html():
  """Uniform locked HTML document for GET/HEAD /s/{slug}.

  Never takes slug, title, author, or share state so valid, nonexistent,
  expired, and revoked links return byte-identical HTML.
  """
  from .web import static_asset

  head_links = []
  fav = static_asset('favicon.svg')
  if fav is not None:
    head_links.append(f'<link rel="icon" href="/static/favicon.svg?v={fav[1]}" type="image/svg+xml">')
  css = static_asset('widget-share.css')
  if css is not None:
    head_links.append(f'<link rel="stylesheet" href="/static/widget-share.css?v={css[1]}">')
  js = static_asset('widget-share.js')
  if js is not None:
    head_links.append(f'<script src="/static/widget-share.js?v={js[1]}" defer></script>')
  return (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<title>Shared Widget · Lyra</title>'
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
    '<meta name="robots" content="noindex, nofollow">'
    '<meta name="referrer" content="no-referrer">'
    '<meta name="color-scheme" content="light dark">'
    + ''.join(head_links)
    + '</head><body class="ws-page"><main id="ws-app"><div id="ws-root"></div></main></body></html>'
  )


class WidgetSharesMixin:
  def _init_widget_shares(self):
    # Dedicated bounded throttle so public share brute-force can never lock out Owner sign-in
    # or grow memory unboundedly across random slugs/IPs.
    self._widget_share_throttle = LoginThrottle(
      max_failures=UNLOCK_MAX_FAILURES,
      window_sec=UNLOCK_WINDOW_SEC,
      clock=self.now,
      max_keys=UNLOCK_MAX_BUCKETS,
    )

  def _require_share_owner(self, c, actor):
    if not actor or 'id' not in actor.keys() or actor['kind'] != 'owner':
      raise ApiError(403, 'forbidden', 'only the Owner can manage public widget shares')
    if 'shell_session_hash' in actor.keys() or 'guest_digest' in actor.keys():
      raise ApiError(403, 'forbidden', 'only the Owner can manage public widget shares')
    live = c.execute('SELECT * FROM principals WHERE id=?', (actor['id'],)).fetchone()
    if not live or live['kind'] != 'owner' or live['status'] != 'admitted':
      raise ApiError(403, 'forbidden', 'only the Owner can manage public widget shares')
    return live

  @staticmethod
  def _widget_share_secret(c):
    row = c.execute("SELECT value FROM meta WHERE key='widget_share_secret'").fetchone()
    if not row or not row[0]:
      raise RuntimeError('meta.widget_share_secret is missing')
    raw = row[0]
    try:
      return bytes.fromhex(raw)
    except ValueError:
      return raw.encode('utf-8')

  def _share_url(self, slug, base_url=None):
    base = (self.settings.public_url or '').strip().rstrip('/')
    if not base and base_url:
      base = base_url.strip().rstrip('/')
    return f'{base}/s/{slug}' if base else f'/s/{slug}'

  @staticmethod
  def _share_status(row, now):
    if row['revoked_at'] is not None:
      return 'revoked'
    if row['expires_at'] is not None and row['expires_at'] <= now:
      return 'expired'
    return 'active'

  def _live_widget_snapshot(self, c, mid):
    return c.execute(
      'SELECT w.message_id, w.bundle_sha256, w.public_json, w.title, w.height_hint, '
      'wn.name AS custom_name, m.conversation_id, m.state AS msg_state '
      'FROM widget_states w '
      'JOIN messages m ON m.id=w.message_id '
      'LEFT JOIN widget_names wn ON wn.message_id=w.message_id '
      'WHERE w.message_id=?',
      (mid,),
    ).fetchone()

  @staticmethod
  def _live_widget_media_rows(c, mid):
    return c.execute(
      'SELECT wa.attachment_id, a.filename, a.mime_type, a.size_bytes, wa.position '
      'FROM widget_attachments wa '
      'JOIN attachments a ON a.id=wa.attachment_id '
      'WHERE wa.widget_message_id=? '
      'ORDER BY wa.position ASC, wa.attachment_id ASC',
      (mid,),
    ).fetchall()

  @staticmethod
  def _pinned_media_rows(c, share_id):
    return c.execute(
      'SELECT media_key, attachment_id, filename, mime_type, size_bytes, position '
      'FROM widget_share_media '
      'WHERE share_id=? '
      'ORDER BY position ASC, media_key ASC',
      (share_id,),
    ).fetchall()

  def _snapshot_incomplete(self, c, row):
    """True when pinned media or bundle data is no longer intact (e.g. orphan-cleaned after expiry)."""
    if row['snapshot_media_lost']:
      return True
    sha = row['bundle_sha256']
    if not c.execute('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)).fetchone():
      return True
    if not (self.settings.attachments_path / bundle_path(sha)).is_file():
      return True
    media_rows = c.execute(
      'SELECT a.removed_at, a.storage_relpath '
      'FROM widget_share_media wsm LEFT JOIN attachments a ON a.id=wsm.attachment_id '
      'WHERE wsm.share_id=?',
      (row['id'],),
    ).fetchall()
    for m in media_rows:
      if m['storage_relpath'] is None or m['removed_at'] is not None:
        return True
      if not (self.settings.attachments_path / m['storage_relpath']).is_file():
        return True
    return False

  def _share_view(self, c, row, now, *, base_url=None):
    mid = row['widget_message_id']
    live = self._live_widget_snapshot(c, mid)
    pinned_media = self._pinned_media_rows(c, row['id'])
    widget_cancelled = (live is None) or (live['msg_state'] == 'cancelled')
    live_title = (live['custom_name'] or live['title']) if live is not None else row['title_snapshot']
    snapshot_incomplete = self._snapshot_incomplete(c, row)
    stale = False
    if not widget_cancelled:
      live_media = self._live_widget_media_rows(c, mid)
      pinned_sig = [(m['attachment_id'], m['filename'], m['mime_type'], m['size_bytes']) for m in pinned_media]
      live_sig = [(m['attachment_id'], m['filename'], m['mime_type'], m['size_bytes']) for m in live_media]
      stale = (
        snapshot_incomplete
        or row['bundle_sha256'] != live['bundle_sha256']
        or _canon_json(row['public_json']) != _canon_json(live['public_json'])
        or row['title_snapshot'] != (live_title or 'Widget')
        or row['height_hint'] != live['height_hint']
        or pinned_sig != live_sig
      )
    slug = row['slug']
    return {
      'id': row['id'],
      'slug': slug,
      'url': self._share_url(slug, base_url=base_url),
      'path': f'/s/{slug}',
      'widget_message_id': mid,
      'conversation_id': live['conversation_id'] if live is not None else None,
      'title_snapshot': row['title_snapshot'],
      'live_title': live_title,
      'bundle_sha256': row['bundle_sha256'],
      'height_hint': row['height_hint'],
      'code_version': row['code_version'],
      'status': self._share_status(row, now),
      'stale_snapshot': stale,
      'snapshot_incomplete': snapshot_incomplete,
      'widget_cancelled': widget_cancelled,
      'media_count': len(pinned_media),
      'expires_at': row['expires_at'],
      'revoked_at': row['revoked_at'],
      'created_by': row['created_by'],
      'created_at': row['created_at'],
      'updated_at': row['updated_at'],
      'snapshot_updated_at': row['snapshot_updated_at'],
      'view_count': row['view_count'],
      'last_accessed_at': row['last_accessed_at'],
    }

  def _pin_share_media_in_tx(self, c, share_id, mid):
    c.execute('DELETE FROM widget_share_media WHERE share_id=?', (share_id,))
    rows = self._live_widget_media_rows(c, mid)
    for idx, r in enumerate(rows, 1):
      c.execute(
        'INSERT INTO widget_share_media(share_id, media_key, attachment_id, filename, mime_type, size_bytes, position) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)',
        (share_id, f'm{idx}', r['attachment_id'], r['filename'], r['mime_type'], r['size_bytes'], idx - 1),
      )

  # --- Owner management APIs -------------------------------------------------

  def create_widget_share(self, actor, mid, data, *, base_url=None):
    _positive_id(mid, 'bad_widget_id')
    if data is None:
      data = {}
    if not isinstance(data, dict):
      raise ApiError(400, 'bad_json', 'request body must be a JSON object')
    unknown = set(data) - {'passcode', 'expires_in', 'expires_at'}
    if unknown:
      raise ApiError(422, 'bad_widget_share', 'unknown field(s): ' + ', '.join(sorted(unknown)))

    raw_code = data.get('passcode')
    generated = raw_code is None
    passcode = generate_passcode() if generated else validate_passcode(raw_code)
    now_pre = self.now()
    _has_exp, _exp_pre = _parse_expiry(data, now_pre, default_on_missing=True)

    # Validate caller + widget before running scrypt.
    with self.db.read() as c:
      self._require_share_owner(c, actor)
      w = self._widget(c, actor, mid, include_all=True)
      if w['msg_state'] == 'cancelled':
        raise ApiError(404, 'no_widget', 'widget is unavailable')
      sha = w['bundle_sha256']
      if not c.execute('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)).fetchone():
        raise ApiError(410, 'widget_bundle_unavailable')
    # Verify bundle file exists and matches hash off-lock before computing scrypt.
    try:
      checked_html((self.settings.attachments_path / bundle_path(sha)).read_bytes(), sha)
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(410, 'widget_bundle_unavailable') from None

    passcode_hash, passcode_salt = hash_passcode(passcode)

    with self.db.tx() as c:
      owner = self._require_share_owner(c, actor)
      now = self.now()
      _has_exp, expires_at = _parse_expiry(data, now, default_on_missing=True)
      w = self._widget(c, actor, mid, include_all=True)
      if w['msg_state'] == 'cancelled':
        raise ApiError(404, 'no_widget', 'widget is unavailable')
      active_count = c.execute(
        'SELECT COUNT(*) FROM widget_shares '
        'WHERE widget_message_id=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)',
        (mid, now),
      ).fetchone()[0]
      if active_count >= MAX_ACTIVE_SHARES_PER_WIDGET:
        raise ApiError(409, 'share_limit', 'too many active shares for this widget')
      slug = secrets.token_urlsafe(16)
      title_snapshot = (w['custom_name'] or w['title'] or 'Widget')
      cur = c.execute(
        'INSERT INTO widget_shares('
        'slug, widget_message_id, bundle_sha256, public_json, title_snapshot, height_hint, '
        'passcode_hash, passcode_salt, code_version, expires_at, revoked_at, created_by, '
        'created_at, updated_at, snapshot_updated_at, view_count, last_accessed_at'
        ') VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, NULL, ?, ?, ?, ?, 0, NULL)',
        (
          slug, mid, w['bundle_sha256'], w['public_json'], title_snapshot, w['height_hint'],
          passcode_hash, passcode_salt, expires_at, owner['id'], now, now, now,
        ),
      )
      share_id = cur.lastrowid
      self._pin_share_media_in_tx(c, share_id, mid)
      row = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      view = self._share_view(c, row, now, base_url=base_url)
    out = {'share': view}
    if generated:
      out['passcode'] = passcode
    return out

  def list_widget_shares(self, actor, *, widget_message_id=None, status='all', base_url=None):
    if status not in ('all', 'active', 'expired', 'revoked'):
      raise ApiError(422, 'bad_query', 'status must be all, active, expired, or revoked')
    if widget_message_id is not None:
      _positive_id(widget_message_id, 'bad_widget_id')
    with self.db.read() as c:
      self._require_share_owner(c, actor)
      now = self.now()
      if widget_message_id is not None:
        # Allow listing shares even after a widget is cancelled so Owner can inspect/revoke them.
        self._widget(c, actor, widget_message_id, include_all=True)
        rows = c.execute(
          'SELECT * FROM widget_shares WHERE widget_message_id=? ORDER BY id DESC',
          (widget_message_id,),
        ).fetchall()
      else:
        rows = c.execute('SELECT * FROM widget_shares ORDER BY id DESC').fetchall()
      shares = []
      for row in rows:
        if status != 'all' and self._share_status(row, now) != status:
          continue
        shares.append(self._share_view(c, row, now, base_url=base_url))
    return {'shares': shares, 'now': now}

  def update_widget_share(self, actor, share_id, data, *, base_url=None):
    _positive_id(share_id)
    if not isinstance(data, dict) or not data:
      raise ApiError(422, 'bad_widget_share', 'specify passcode, generate_passcode, expires_in, or expires_at')
    unknown = set(data) - {'passcode', 'generate_passcode', 'expires_in', 'expires_at'}
    if unknown:
      raise ApiError(422, 'bad_widget_share', 'unknown field(s): ' + ', '.join(sorted(unknown)))
    if 'passcode' in data and 'generate_passcode' in data:
      raise ApiError(422, 'bad_passcode', 'specify either passcode or generate_passcode, not both')
    gen_code = data.get('generate_passcode', False)
    if type(gen_code) is not bool:
      raise ApiError(422, 'bad_passcode', 'generate_passcode must be true or false')

    rotating = ('passcode' in data) or gen_code
    new_code = None
    if 'passcode' in data:
      new_code = validate_passcode(data['passcode'])
    elif gen_code:
      new_code = generate_passcode()

    now_pre = self.now()
    has_exp, _exp_pre = _parse_expiry(data, now_pre, default_on_missing=False)
    if not rotating and not has_exp:
      raise ApiError(422, 'bad_widget_share', 'no changes requested')

    with self.db.read() as c:
      self._require_share_owner(c, actor)
      existing = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      if not existing:
        raise ApiError(404, 'no_widget_share', 'widget share not found')
      if existing['revoked_at'] is not None:
        raise ApiError(409, 'share_revoked', 'cannot update a revoked share')
      was_expired_pre = existing['expires_at'] is not None and existing['expires_at'] <= now_pre
      if was_expired_pre and has_exp and (_exp_pre is None or _exp_pre > now_pre) and self._snapshot_incomplete(c, existing):
        raise ApiError(
          409, 'share_snapshot_incomplete',
          'Pinned media was cleaned up after expiry. Refresh the published snapshot before renewing this share.',
        )

    new_hash = new_salt = None
    if rotating:
      new_hash, new_salt = hash_passcode(new_code)

    slug_to_clear = None
    with self.db.tx() as c:
      self._require_share_owner(c, actor)
      now = self.now()
      has_exp, expires_at = _parse_expiry(data, now, default_on_missing=False)
      row = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_widget_share', 'widget share not found')
      if row['revoked_at'] is not None:
        raise ApiError(409, 'share_revoked', 'cannot update a revoked share')
      was_expired = row['expires_at'] is not None and row['expires_at'] <= now
      renews_from_expired = was_expired and has_exp and (expires_at is None or expires_at > now)
      if renews_from_expired and self._snapshot_incomplete(c, row):
        raise ApiError(
          409, 'share_snapshot_incomplete',
          'Pinned media was cleaned up after expiry. Refresh the published snapshot before renewing this share.',
        )
      sets = ['updated_at=?']
      params = [now]
      # Rotating passcode OR renewing an expired share invalidates all prior visitor sessions atomically.
      if rotating or renews_from_expired:
        sets.append('code_version=code_version+1')
        slug_to_clear = row['slug']
      if rotating:
        sets.extend(('passcode_hash=?', 'passcode_salt=?'))
        params.extend((new_hash, new_salt))
      if has_exp:
        sets.append('expires_at=?')
        params.append(expires_at)
      params.append(share_id)
      c.execute(f"UPDATE widget_shares SET {', '.join(sets)} WHERE id=?", tuple(params))
      updated = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      view = self._share_view(c, updated, now, base_url=base_url)

    if slug_to_clear is not None:
      self._widget_share_throttle.clear(f'slug:{slug_to_clear}')
    out = {'share': view}
    if gen_code:
      out['passcode'] = new_code
    return out

  def refresh_widget_share(self, actor, share_id, *, base_url=None):
    _positive_id(share_id)
    with self.db.read() as c:
      self._require_share_owner(c, actor)
      row = c.execute('SELECT widget_message_id, revoked_at FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_widget_share', 'widget share not found')
      if row['revoked_at'] is not None:
        raise ApiError(409, 'share_revoked', 'cannot refresh a revoked share')
      w = self._widget(c, actor, row['widget_message_id'], include_all=True)
      if w['msg_state'] == 'cancelled':
        raise ApiError(409, 'widget_cancelled', 'cannot refresh snapshot for a cancelled widget')
      sha = w['bundle_sha256']
      if not c.execute('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)).fetchone():
        raise ApiError(410, 'widget_bundle_unavailable')
    try:
      checked_html((self.settings.attachments_path / bundle_path(sha)).read_bytes(), sha)
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(410, 'widget_bundle_unavailable') from None

    with self.db.tx() as c:
      self._require_share_owner(c, actor)
      now = self.now()
      row = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_widget_share', 'widget share not found')
      if row['revoked_at'] is not None:
        raise ApiError(409, 'share_revoked', 'cannot refresh a revoked share')
      w = self._widget(c, actor, row['widget_message_id'], include_all=True)
      if w['msg_state'] == 'cancelled':
        raise ApiError(409, 'widget_cancelled', 'cannot refresh snapshot for a cancelled widget')
      title_snapshot = (w['custom_name'] or w['title'] or 'Widget')
      c.execute(
        'UPDATE widget_shares SET bundle_sha256=?, public_json=?, title_snapshot=?, height_hint=?, '
        'snapshot_media_lost=0, snapshot_updated_at=?, updated_at=? WHERE id=?',
        (w['bundle_sha256'], w['public_json'], title_snapshot, w['height_hint'], now, now, share_id),
      )
      self._pin_share_media_in_tx(c, share_id, row['widget_message_id'])
      updated = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      view = self._share_view(c, updated, now, base_url=base_url)
    return {'share': view}

  def revoke_widget_share(self, actor, share_id, *, base_url=None):
    _positive_id(share_id)
    slug_to_clear = None
    with self.db.tx() as c:
      self._require_share_owner(c, actor)
      now = self.now()
      row = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_widget_share', 'widget share not found')
      if row['revoked_at'] is None:
        c.execute('UPDATE widget_shares SET revoked_at=?, updated_at=? WHERE id=?', (now, now, share_id))
        row = c.execute('SELECT * FROM widget_shares WHERE id=?', (share_id,)).fetchone()
      slug_to_clear = row['slug']
      view = self._share_view(c, row, now, base_url=base_url)
    if slug_to_clear is not None:
      self._widget_share_throttle.clear(f'slug:{slug_to_clear}')
    return {'share': view}

  # --- Public anonymous share operations ------------------------------------

  def unlock_public_widget_share(self, slug, passcode, ip):
    ip_key = f'ip:{ip}'
    slug_key = f'slug:{slug}'
    wait = self._widget_share_throttle.retry_after([ip_key, slug_key])
    if wait:
      raise ApiError(
        429, 'too_many_attempts',
        'Too many attempts. Try again later.',
        retry_after=wait,
      )
    with self.db.read() as c:
      now = self.now()
      row = c.execute(
        'SELECT id, slug, passcode_hash, passcode_salt, code_version, expires_at, revoked_at '
        'FROM widget_shares WHERE slug=?',
        (slug,),
      ).fetchone()
      secret_bytes = self._widget_share_secret(c)
    is_live = (
      row is not None
      and row['revoked_at'] is None
      and (row['expires_at'] is None or row['expires_at'] > now)
    )
    if is_live and isinstance(passcode, str) and passcode:
      ok = verify_passcode(passcode, row['passcode_hash'], row['passcode_salt'])
    else:
      verify_passcode(passcode if isinstance(passcode, str) else '', _DUMMY_HASH, _DUMMY_SALT)
      ok = False
    if not ok:
      self._widget_share_throttle.fail([ip_key, slug_key])
      raise ApiError(401, 'invalid_access_code', 'Invalid access code or link unavailable.')
    # Re-verify live status/code_version after scrypt in case Owner rotated or revoked concurrently.
    with self.db.read() as c:
      now2 = self.now()
      fresh = c.execute(
        'SELECT id, code_version, expires_at, revoked_at FROM widget_shares WHERE id=? AND slug=?',
        (row['id'], slug),
      ).fetchone()
    if (
      not fresh
      or fresh['revoked_at'] is not None
      or (fresh['expires_at'] is not None and fresh['expires_at'] <= now2)
      or fresh['code_version'] != row['code_version']
    ):
      raise ApiError(401, 'invalid_access_code', 'Invalid access code or link unavailable.')
    self._widget_share_throttle.clear(ip_key)
    self._widget_share_throttle.clear(slug_key)
    exp = now2 + SHARE_COOKIE_TTL_SEC
    if fresh['expires_at'] is not None:
      exp = min(exp, fresh['expires_at'])
    exp_int = max(int(now2) + 1, int(math.ceil(exp)))
    max_age = max(1, int(math.ceil(exp - now2)))
    cookie_val = _sign_share_cookie(secret_bytes, slug, fresh['id'], fresh['code_version'], exp_int)
    return cookie_val, max_age

  def _verify_public_share_session(self, c, slug, cookie_values, now):
    secret_bytes = self._widget_share_secret(c)
    for raw_val in cookie_values:
      parsed = _verify_share_cookie(secret_bytes, slug, raw_val, now)
      if parsed is None:
        continue
      sid, cv, _exp = parsed
      row = c.execute(
        'SELECT * FROM widget_shares WHERE id=? AND slug=?',
        (sid, slug),
      ).fetchone()
      if (
        row is not None
        and row['revoked_at'] is None
        and (row['expires_at'] is None or row['expires_at'] > now)
        and row['code_version'] == cv
      ):
        return row
    return None

  def check_public_widget_share_session(self, slug, cookie_values):
    """Lightweight live-DB liveness check for HEAD /s/{slug}/data without incrementing view_count."""
    with self.db.read() as c:
      now = self.now()
      row = self._verify_public_share_session(c, slug, cookie_values, now)
      if row is None:
        raise ApiError(401, 'share_locked', 'Access code required.')
      if not c.execute('SELECT 1 FROM widget_bundles WHERE sha256=?', (row['bundle_sha256'],)).fetchone():
        raise ApiError(410, 'widget_bundle_unavailable')
    return True

  def read_public_widget_share_data(self, slug, cookie_values):
    with self.db.read() as c:
      now = self.now()
      row = self._verify_public_share_session(c, slug, cookie_values, now)
      if row is None:
        raise ApiError(401, 'share_locked', 'Access code required.')
      share_id = row['id']
      code_version = row['code_version']
      sha = row['bundle_sha256']
      if not c.execute('SELECT 1 FROM widget_bundles WHERE sha256=?', (sha,)).fetchone():
        raise ApiError(410, 'widget_bundle_unavailable')
      media_rows = c.execute(
        'SELECT media_key, filename, mime_type, size_bytes '
        'FROM widget_share_media WHERE share_id=? ORDER BY position ASC, media_key ASC',
        (share_id,),
      ).fetchall()
    # Read and verify bundle off-lock.
    try:
      html = checked_html((self.settings.attachments_path / bundle_path(sha)).read_bytes(), sha)
    except (ValueError, OSError, EOFError, zlib.error):
      raise ApiError(410, 'widget_bundle_unavailable') from None

    # Increment view_count + last_accessed_at only if share is still active at matching code_version.
    with self.db.tx() as c:
      now2 = self.now()
      cur = c.execute(
        'UPDATE widget_shares SET view_count=view_count+1, last_accessed_at=? '
        'WHERE id=? AND slug=? AND code_version=? AND revoked_at IS NULL '
        'AND (expires_at IS NULL OR expires_at > ?)',
        (now2, share_id, slug, code_version, now2),
      )
      if cur.rowcount == 0:
        raise ApiError(401, 'share_locked', 'Access code required.')

    return {
      'title': row['title_snapshot'],
      'html': html,
      'public': loads(row['public_json'], {}),
      'height_hint': row['height_hint'],
      'media': [
        {
          'key': m['media_key'],
          'filename': m['filename'],
          'mime_type': m['mime_type'],
          'size_bytes': m['size_bytes'],
        }
        for m in media_rows
      ],
    }

  def read_public_widget_share_media(self, slug, media_key, cookie_values, *, variant='orig', raw_path=None):
    with self.db.read() as c:
      now = self.now()
      share = self._verify_public_share_session(c, slug, cookie_values, now)
      if share is None:
        raise ApiError(401, 'share_locked', 'Access code required.')
      if raw_path is not None:
        variant = _parse_media_variant(raw_path)
      row = c.execute(
        'SELECT a.id, a.sha256, a.mime_type, a.size_bytes, a.storage_relpath, a.removed_at, '
        'wsm.filename AS share_filename '
        'FROM widget_share_media wsm '
        'JOIN attachments a ON a.id=wsm.attachment_id '
        'WHERE wsm.share_id=? AND wsm.media_key=?',
        (share['id'], media_key),
      ).fetchone()
      if not row or row['removed_at'] is not None:
        raise ApiError(404, 'not_found', 'media not found')
      path = self.settings.attachments_path / row['storage_relpath']
    # Release DB snapshot before disk/WebP I/O.
    if not path.is_file():
      raise ApiError(410, 'attachment_gone', 'No longer available')
    if variant == 'thumb':
      _, data, is_webp = self._serve_attachment_thumbnail_row(row)
    elif variant in ('view', 'img'):
      _, data, is_webp = self._serve_attachment_viewer_row(row)
    else:
      data, is_webp = self._read_whole(row), False
    return row, data, is_webp, variant


# --- Public /s/* HTTP dispatcher ---------------------------------------------

def _public_extra(extra=None):
  hdrs = {'X-Robots-Tag': 'noindex, nofollow'}
  if extra:
    hdrs.update(extra)
  return hdrs


def _check_public_unlock_origin(ctx):
  sec_fetch = (ctx.h.headers.get('Sec-Fetch-Site') or '').strip().lower()
  if sec_fetch == 'cross-site':
    raise ApiError(403, 'bad_origin', 'request origin is not allowed')
  origins = [v.strip() for v in (ctx.h.headers.get_all('Origin') or []) if v.strip()]
  if len(origins) > 1:
    raise ApiError(403, 'bad_origin', 'request origin is not allowed')
  origin = origins[0].lower().rstrip('/') if origins else ''
  if not origin:
    return
  if ctx.settings.public_url:
    allowed = ctx.settings.allowed_origins()
  else:
    host = (ctx.h.headers.get('Host') or '').strip().lower()
    allowed = {f'{ctx.request_scheme()}://{host}'} | ctx.settings.allowed_origins()
  if origin not in allowed:
    raise ApiError(403, 'bad_origin', 'request origin is not allowed')


def _parse_media_variant(raw_path):
  q = parse_qs(urlsplit(raw_path).query, keep_blank_values=True)
  if not q:
    return 'orig'
  allowed_keys = {'thumb', 'view', 'img', 'variant'}
  if set(q) - allowed_keys or any(len(vals) != 1 for vals in q.values()):
    raise ApiError(422, 'bad_query', 'invalid media query parameters')
  if len(q) > 1:
    raise ApiError(422, 'bad_query', 'media variant parameters cannot be combined')
  if 'thumb' in q:
    if q['thumb'][0] != '1':
      raise ApiError(422, 'bad_query', 'thumb must be 1')
    return 'thumb'
  if 'view' in q:
    if q['view'][0] != '1':
      raise ApiError(422, 'bad_query', 'view must be 1')
    return 'view'
  if 'img' in q:
    if q['img'][0] != '1':
      raise ApiError(422, 'bad_query', 'img must be 1')
    return 'img'
  variant = q['variant'][0]
  if variant not in ('orig', 'thumb', 'view', 'img'):
    raise ApiError(422, 'bad_query', 'variant must be orig, img, view, or thumb')
  return variant


def serve_public(ctx, method, path):
  """Serve anonymous /s/* public widget share routes completely isolated from Lyra auth."""
  secure = ctx.settings.secure_cookies() or ctx.request_scheme() == 'https'

  def send_json(status, obj, extra=None, cache='no-store'):
    hdrs = _public_extra(extra)
    if method == 'HEAD':
      data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
      ctx.h._headers(status, 'application/json; charset=utf-8', len(data), hdrs,
                     cache=cache, csp=WIDGET_SHARE_CSP, referrer_policy='no-referrer', frame_options='DENY')
      return
    ctx.h._json(status, obj, extra=hdrs, cache=cache, csp=WIDGET_SHARE_CSP)

  def send_api_error(exc, *, clear_slug=None):
    hdrs = {}
    if exc.status == 429 and exc.extra.get('retry_after'):
      hdrs['Retry-After'] = str(exc.extra['retry_after'])
    if clear_slug is not None:
      hdrs['Set-Cookie'] = _format_share_cookie(clear_slug, '', 0, secure=secure)
    send_json(exc.status, exc.body(), extra=hdrs)

  m_page = _PUBLIC_PAGE_RE.match(path)
  if m_page:
    if method not in ('GET', 'HEAD'):
      return send_json(405, {'error': 'method_not_allowed'}, extra={'Allow': 'GET, HEAD'})
    data = _locked_page_html().encode('utf-8')
    ctx.h._headers(
      200, 'text/html; charset=utf-8', len(data),
      _public_extra(),
      cache='no-store',
      csp=WIDGET_SHARE_CSP,
      referrer_policy='no-referrer',
      frame_options='DENY',
    )
    if method != 'HEAD':
      ctx.h.wfile.write(data)
    return

  m_unlock = _PUBLIC_UNLOCK_RE.match(path)
  if m_unlock:
    if method != 'POST':
      return send_json(405, {'error': 'method_not_allowed'}, extra={'Allow': 'POST'})
    slug = m_unlock.group(1)
    try:
      _check_public_unlock_origin(ctx)
      body = ctx.body(limit=UNLOCK_BODY_LIMIT, unique_fields=True)
      unknown = set(body) - {'passcode'}
      if unknown or 'passcode' not in body or not isinstance(body['passcode'], str):
        raise ApiError(422, 'bad_passcode', 'passcode string is required')
      cookie_val, max_age = ctx.app.unlock_public_widget_share(slug, body['passcode'], ctx.client_ip())
      cookie_hdr = _format_share_cookie(slug, cookie_val, max_age, secure=secure)
      return send_json(200, {'ok': True}, extra={'Set-Cookie': cookie_hdr, 'Vary': 'Origin'})
    except ApiError as exc:
      return send_api_error(exc)

  m_data = _PUBLIC_DATA_RE.match(path)
  if m_data:
    if method not in ('GET', 'HEAD'):
      return send_json(405, {'error': 'method_not_allowed'}, extra={'Allow': 'GET, HEAD'})
    slug = m_data.group(1)
    cookie_values = _extract_share_cookies(ctx.h.headers.get('Cookie'))
    try:
      if method == 'HEAD':
        ctx.app.check_public_widget_share_session(slug, cookie_values)
        ctx.h._headers(
          200, 'application/json; charset=utf-8', 0,
          _public_extra({'Vary': 'Cookie'}),
          cache='no-store',
          csp=WIDGET_SHARE_CSP,
          referrer_policy='no-referrer',
          frame_options='DENY',
        )
        return
      payload = ctx.app.read_public_widget_share_data(slug, cookie_values)
      return send_json(200, payload, extra={'Vary': 'Cookie'}, cache='no-store')
    except ApiError as exc:
      clear_slug = slug if (exc.status == 401 and cookie_values) else None
      return send_api_error(exc, clear_slug=clear_slug)

  m_media = _PUBLIC_MEDIA_RE.match(path)
  if m_media:
    if method not in ('GET', 'HEAD'):
      return send_json(405, {'error': 'method_not_allowed'}, extra={'Allow': 'GET, HEAD'})
    slug, media_key = m_media.group(1), m_media.group(2)
    cookie_values = _extract_share_cookies(ctx.h.headers.get('Cookie'))
    try:
      row, raw, is_webp, variant = ctx.app.read_public_widget_share_media(
        slug, media_key, cookie_values, raw_path=ctx.h.path,
      )
    except ApiError as exc:
      clear_slug = slug if (exc.status == 401 and cookie_values) else None
      return send_api_error(exc, clear_slug=clear_slug)

    from .web import etag_matches

    name = thumbnail_filename(row['share_filename']) if is_webp else row['share_filename']
    mime = 'image/webp' if is_webp else row['mime_type']
    fallback = name.encode('ascii', 'replace').decode('ascii')
    disposition = f'inline; filename="{fallback}"; filename*=UTF-8\'\'{quote(name)}'
    if variant == 'thumb':
      etag_variant = 'thumb-webp' if is_webp else 'thumb-fallback'
    elif variant in ('view', 'img'):
      etag_variant = 'view-webp' if is_webp else 'view-fallback'
    else:
      etag_variant = 'orig'

    extra = _public_extra({
      'Content-Disposition': disposition,
      'Vary': 'Cookie',
      'Accept-Ranges': 'bytes',
    })
    digest = row['sha256'] or ''
    etag = f'"{digest}-{etag_variant}"' if _SHA256_RE.fullmatch(digest) else None
    if etag is not None:
      extra['ETag'] = etag
    inm = ctx.h.headers.get('If-None-Match')
    range_hdr = ctx.h.headers.get('Range')
    if etag is not None and inm and not range_hdr and etag_matches(inm, etag):
      ctx.h._headers(304, mime, None, extra, cache='private, no-store', csp=WIDGET_SHARE_CSP)
      return

    size = len(raw)
    if_range = (ctx.h.headers.get('If-Range') or '').strip()
    use_range = bool(range_hdr) and (not if_range or (etag is not None and if_range == etag))
    if use_range:
      parsed = parse_range(range_hdr, size)
      if parsed is False:
        extra['Content-Range'] = f'bytes */{size}'
        ctx.h._headers(416, mime, 0, extra, cache='private, no-store', csp=WIDGET_SHARE_CSP)
        return
      if parsed is not None:
        start, end = parsed
        chunk = raw[start:end + 1]
        extra['Content-Range'] = f'bytes {start}-{end}/{size}'
        ctx.h._headers(206, mime, len(chunk), extra, cache='private, no-store', csp=WIDGET_SHARE_CSP)
        if method != 'HEAD':
          ctx.h.wfile.write(chunk)
        return

    ctx.h._headers(200, mime, size, extra, cache='private, no-store', csp=WIDGET_SHARE_CSP)
    if method != 'HEAD':
      ctx.h.wfile.write(raw)
    return

  return send_json(404, {'error': 'not_found', 'message': 'not found'})
