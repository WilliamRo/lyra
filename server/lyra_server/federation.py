"""Owner-side saved external guest org bookmarks and isolated Web Worker host."""

from importlib import resources
import math
import os
import secrets
import threading

from .config import normalize_trusted_origin
from .db import dumps
from .events import ApiError
from .mcp_events import SecretBox


SAVED_ORG_CAP = 16
ALLOWED_CRED_KINDS = ('none', 'shell_token')
FEDERATION_ENC_DOMAIN = b'lyra/federation/enc/v1'
FEDERATION_MAC_DOMAIN = b'lyra/federation/mac/v1'
MAX_MEMO_LEN = 120
MAX_USERNAME_LEN = 80
MAX_TOKEN_LEN = 512

_WORKER_CACHE = None


def _federation_aad(row_id, server_url, username, cred_kind):
  return dumps([int(row_id), str(server_url), str(username), str(cred_kind)])


def _clean_text(raw, field, max_len, error_code):
  if raw is None:
    return ''
  if not isinstance(raw, str):
    raise ApiError(422, error_code, f'{field} must be a string')
  val = raw.strip()
  if len(val) > max_len or any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
    raise ApiError(422, error_code, f'{field} is too long or contains invalid characters')
  return val


def _clean_shell_token(raw_token):
  if not isinstance(raw_token, str):
    raise ApiError(422, 'bad_token', 'token is required when cred_kind is shell_token')
  trimmed = raw_token.strip()
  if (not trimmed or not trimmed.startswith('lygs_') or len(trimmed) > MAX_TOKEN_LEN
      or any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed)):
    raise ApiError(422, 'bad_token', 'token must be a valid lygs_ shell session token')
  return trimmed.encode('utf-8')


def _clean_expires_at(raw):
  if raw is None:
    return None
  if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw <= 0:
    raise ApiError(422, 'bad_expires_at', 'cred_expires_at must be a positive timestamp')
  return float(raw)


def _clean_sort_order(raw):
  if isinstance(raw, bool) or not isinstance(raw, int):
    raise ApiError(422, 'bad_sort_order', 'sort_order must be an integer')
  return int(raw)


def _clean_collapsed(raw):
  if isinstance(raw, bool):
    return 1 if raw else 0
  if raw in (0, 1):
    return int(raw)
  raise ApiError(422, 'bad_collapsed', 'collapsed must be a boolean')


def federation_worker_bytes():
  """Read packaged federation_worker.js with mtime/size-keyed in-memory cache."""
  global _WORKER_CACHE
  res = resources.files('lyra_server').joinpath('federation_worker.js')
  try:
    st = res.stat()
    key = (str(res), st.st_mtime_ns, st.st_size)
  except (OSError, AttributeError):
    key = None
  if key is not None and _WORKER_CACHE is not None and _WORKER_CACHE[0] == key:
    return _WORKER_CACHE[1]
  data = res.read_bytes()
  if key is not None:
    _WORKER_CACHE = (key, data)
  return data


class FederationMixin:
  """Manage Owner's saved external guest org bookmarks and sealed shell tokens."""

  def _init_federation(self):
    self._federation_box_lock = threading.Lock()
    self._federation_box_cache = None

  def _federation_master_key(self, *, create=True):
    configured = (self.settings.federation_key or '').strip()
    if configured:
      try:
        raw = bytes.fromhex(configured)
      except ValueError:
        raise RuntimeError('LYRA_FEDERATION_KEY must be hexadecimal') from None
      if len(raw) < 32:
        raise RuntimeError('LYRA_FEDERATION_KEY must be at least 64 hex characters')
      return raw
    path = self.settings.data_path / 'federation.key'
    if not create and not path.exists():
      return None
    try:
      fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
      pass
    else:
      with os.fdopen(fd, 'w') as fh:
        fh.write(secrets.token_hex(32) + '\n')
    try:
      os.chmod(path, 0o600)
    except OSError:
      pass
    try:
      raw = bytes.fromhex(path.read_text().strip())
    except ValueError:
      raise RuntimeError('federation.key is damaged') from None
    if len(raw) < 32:
      raise RuntimeError('federation.key is damaged')
    return raw

  def _federation_secret_box(self, *, create=True):
    with self._federation_box_lock:
      raw = self._federation_master_key(create=create)
      if raw is None:
        self._federation_box_cache = None
        return None
      cached = getattr(self, '_federation_box_cache', None)
      if cached is not None and cached[0] == raw:
        return cached[1]
      box = SecretBox(raw, enc_domain=FEDERATION_ENC_DOMAIN, mac_domain=FEDERATION_MAC_DOMAIN)
      self._federation_box_cache = (raw, box)
      return box

  def _try_federation_secret_box(self):
    try:
      return self._federation_secret_box(create=False)
    except (RuntimeError, OSError):
      return None

  @staticmethod
  def _row_token_locked(row, box):
    if row['cred_kind'] != 'shell_token' or not row['cred_box']:
      return False
    if box is None:
      return True
    try:
      box.open(row['cred_box'], _federation_aad(row['id'], row['server_url'], row['username'], row['cred_kind']))
      return False
    except ValueError:
      return True

  @classmethod
  def _saved_org_view(cls, row, box=None):
    return {
      'id': row['id'],
      'memo_name': row['memo_name'],
      'server_url': row['server_url'],
      'username': row['username'],
      'cred_kind': row['cred_kind'],
      'cred_expires_at': row['cred_expires_at'],
      'has_secret': bool(row['cred_box']),
      'token_locked': cls._row_token_locked(row, box),
      'sort_order': row['sort_order'],
      'collapsed': bool(row['collapsed']),
      'created_at': row['created_at'],
      'updated_at': row['updated_at'],
    }

  def has_saved_orgs(self, conn=None):
    if conn is not None:
      return bool(conn.execute('SELECT 1 FROM saved_guest_orgs LIMIT 1').fetchone())
    return bool(self.db.one('SELECT 1 FROM saved_guest_orgs LIMIT 1'))

  def resolve_worker_origin(self, org_id, raw_origin):
    has_id = org_id is not None
    has_origin = raw_origin not in (None, '')
    if has_id == has_origin:
      raise ApiError(422, 'bad_worker_target', 'provide either org_id or origin')
    if has_id:
      if not isinstance(org_id, int) or org_id <= 0:
        raise ApiError(422, 'bad_org_id', 'org_id must be a positive integer')
      row = self.db.one('SELECT id, server_url FROM saved_guest_orgs WHERE id=?', (org_id,))
      if not row:
        raise ApiError(404, 'no_saved_org', 'saved org not found')
      try:
        return normalize_trusted_origin(row['server_url'])
      except ValueError:
        raise ApiError(422, 'bad_server_url', 'saved org has invalid server_url') from None
    try:
      return normalize_trusted_origin(raw_origin)
    except ValueError as exc:
      raise ApiError(422, 'bad_origin', str(exc)) from None

  def list_saved_orgs(self):
    box = self._try_federation_secret_box()
    rows = self.db.all(
      'SELECT id, memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
      'sort_order, collapsed, created_at, updated_at '
      'FROM saved_guest_orgs ORDER BY sort_order ASC, id ASC'
    )
    return {'orgs': [self._saved_org_view(r, box) for r in rows]}

  def save_saved_org(self, data):
    if not isinstance(data, dict):
      raise ApiError(400, 'bad_json', 'request body must be a JSON object')
    allowed = {'memo_name', 'server_url', 'username', 'cred_kind', 'token', 'cred_expires_at', 'sort_order', 'collapsed'}
    unknown = set(data) - allowed
    if unknown:
      raise ApiError(422, 'unknown_fields', 'unexpected fields: ' + ', '.join(sorted(unknown)))
    try:
      server_url = normalize_trusted_origin(data.get('server_url'))
    except ValueError as exc:
      raise ApiError(422, 'bad_server_url', str(exc)) from None
    cred_kind = data.get('cred_kind', 'none')
    if cred_kind not in ALLOWED_CRED_KINDS:
      raise ApiError(422, 'bad_cred_kind', "cred_kind must be 'none' or 'shell_token'")
    memo_name = _clean_text(data.get('memo_name'), 'memo_name', MAX_MEMO_LEN, 'bad_memo_name')
    username = _clean_text(data.get('username'), 'username', MAX_USERNAME_LEN, 'bad_username')
    sort_order = _clean_sort_order(data.get('sort_order', 0))
    collapsed = _clean_collapsed(data.get('collapsed', 0))
    raw_token = data.get('token')
    token_bytes = None
    cred_expires_at = None
    if cred_kind == 'shell_token':
      token_bytes = _clean_shell_token(raw_token)
      cred_expires_at = _clean_expires_at(data.get('cred_expires_at'))
    elif raw_token not in (None, ''):
      raise ApiError(422, 'secret_not_allowed', 'cred_kind none cannot store a shell token')

    box = self._federation_secret_box(create=True) if token_bytes is not None else self._try_federation_secret_box()
    now = self.now()
    with self.db.tx() as c:
      existing = c.execute(
        'SELECT id FROM saved_guest_orgs WHERE server_url=? AND username=?',
        (server_url, username),
      ).fetchone()
      if existing:
        row_id = existing['id']
        blob = box.seal(token_bytes, _federation_aad(row_id, server_url, username, cred_kind)) if token_bytes is not None else None
        c.execute(
          'UPDATE saved_guest_orgs SET memo_name=?, cred_kind=?, cred_box=?, cred_expires_at=?, '
          'sort_order=?, collapsed=?, updated_at=? WHERE id=?',
          (memo_name, cred_kind, blob, cred_expires_at, sort_order, collapsed, now, row_id),
        )
        created = False
      else:
        count = c.execute('SELECT COUNT(*) FROM saved_guest_orgs').fetchone()[0]
        if count >= SAVED_ORG_CAP:
          raise ApiError(422, 'too_many_saved_orgs', f'at most {SAVED_ORG_CAP} saved orgs allowed')
        cur = c.execute(
          'INSERT INTO saved_guest_orgs(memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
          'sort_order, collapsed, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (memo_name, server_url, username, cred_kind, None, cred_expires_at, sort_order, collapsed, now, now),
        )
        row_id = cur.lastrowid
        if token_bytes is not None:
          blob = box.seal(token_bytes, _federation_aad(row_id, server_url, username, cred_kind))
          c.execute('UPDATE saved_guest_orgs SET cred_box=? WHERE id=?', (blob, row_id))
        created = True
      row = c.execute(
        'SELECT id, memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
        'sort_order, collapsed, created_at, updated_at FROM saved_guest_orgs WHERE id=?',
        (row_id,),
      ).fetchone()
    return {'org': self._saved_org_view(row, box), 'created': created}

  def update_saved_org(self, org_id, data):
    if not isinstance(org_id, int) or org_id <= 0:
      raise ApiError(422, 'bad_org_id', 'org_id must be a positive integer')
    if not isinstance(data, dict):
      raise ApiError(400, 'bad_json', 'request body must be a JSON object')
    allowed = {'memo_name', 'cred_kind', 'token', 'cred_expires_at', 'sort_order', 'collapsed'}
    unknown = set(data) - allowed
    if unknown:
      raise ApiError(422, 'unknown_fields', 'unexpected fields: ' + ', '.join(sorted(unknown)))
    if not data:
      raise ApiError(422, 'empty_patch', 'no fields to update')

    need_seal = 'token' in data and data.get('token') not in (None, '')
    seal_box = self._federation_secret_box(create=True) if need_seal else self._try_federation_secret_box()
    now = self.now()
    with self.db.tx() as c:
      row = c.execute(
        'SELECT id, memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
        'sort_order, collapsed, created_at, updated_at FROM saved_guest_orgs WHERE id=?',
        (org_id,),
      ).fetchone()
      if not row:
        raise ApiError(404, 'no_saved_org', 'saved org not found')
      memo_name = _clean_text(data['memo_name'], 'memo_name', MAX_MEMO_LEN, 'bad_memo_name') if 'memo_name' in data else row['memo_name']
      sort_order = _clean_sort_order(data['sort_order']) if 'sort_order' in data else row['sort_order']
      collapsed = _clean_collapsed(data['collapsed']) if 'collapsed' in data else row['collapsed']
      cred_kind = data.get('cred_kind', row['cred_kind'])
      if cred_kind not in ALLOWED_CRED_KINDS:
        raise ApiError(422, 'bad_cred_kind', "cred_kind must be 'none' or 'shell_token'")
      if cred_kind == 'none':
        if data.get('token') not in (None, ''):
          raise ApiError(422, 'secret_not_allowed', 'cred_kind none cannot store a shell token')
        cred_box = None
        cred_expires_at = None
      else:
        if 'token' in data:
          token_bytes = _clean_shell_token(data['token'])
          cred_box = seal_box.seal(token_bytes, _federation_aad(org_id, row['server_url'], row['username'], cred_kind))
          cred_expires_at = _clean_expires_at(data.get('cred_expires_at', row['cred_expires_at']))
        elif row['cred_kind'] == 'shell_token' and row['cred_box']:
          cred_box = row['cred_box']
          cred_expires_at = (_clean_expires_at(data['cred_expires_at'])
                             if 'cred_expires_at' in data else row['cred_expires_at'])
        else:
          raise ApiError(422, 'bad_token', 'token is required when cred_kind is shell_token')
      c.execute(
        'UPDATE saved_guest_orgs SET memo_name=?, cred_kind=?, cred_box=?, cred_expires_at=?, '
        'sort_order=?, collapsed=?, updated_at=? WHERE id=?',
        (memo_name, cred_kind, cred_box, cred_expires_at, sort_order, collapsed, now, org_id),
      )
      updated = c.execute(
        'SELECT id, memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
        'sort_order, collapsed, created_at, updated_at FROM saved_guest_orgs WHERE id=?',
        (org_id,),
      ).fetchone()
    return {'org': self._saved_org_view(updated, seal_box)}

  def delete_saved_org(self, org_id):
    if not isinstance(org_id, int) or org_id <= 0:
      raise ApiError(422, 'bad_org_id', 'org_id must be a positive integer')
    notify_atrium = False
    with self.db.tx() as c:
      rev_before = self._atrium_rev(c)
      had_remote = bool(
        c.execute('SELECT 1 FROM atrium_remote_items WHERE saved_guest_org_id=? LIMIT 1', (org_id,)).fetchone()
      )
      cur = c.execute('DELETE FROM saved_guest_orgs WHERE id=?', (org_id,))
      if cur.rowcount > 0 and had_remote:
        new_rev = self._atrium_rev(c)
        if new_rev <= rev_before:
          new_rev = rev_before + 1
          c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', ?)", (str(new_rev),))
        self.events.append(
          c, 'atrium', rev=new_rev, count=self._atrium_total_item_count(c), icons_rev=self._atrium_icons_rev(c),
        )
        notify_atrium = True
    if cur.rowcount == 0:
      raise ApiError(404, 'no_saved_org', 'saved org not found')
    if notify_atrium:
      self.events.notify()
    return {'ok': True, 'id': org_id}

  def unlock_saved_org(self, org_id):
    if not isinstance(org_id, int) or org_id <= 0:
      raise ApiError(422, 'bad_org_id', 'org_id must be a positive integer')
    row = self.db.one(
      'SELECT id, memo_name, server_url, username, cred_kind, cred_box, cred_expires_at, '
      'sort_order, collapsed, created_at, updated_at FROM saved_guest_orgs WHERE id=?',
      (org_id,),
    )
    if not row:
      raise ApiError(404, 'no_saved_org', 'saved org not found')
    if row['cred_kind'] != 'shell_token' or not row['cred_box']:
      raise ApiError(409, 'no_saved_secret', 'no shell token stored for this org')
    box = self._try_federation_secret_box()
    if box is None:
      raise ApiError(409, 'federation_key_mismatch', 'federation key is missing or damaged')
    aad = _federation_aad(row['id'], row['server_url'], row['username'], row['cred_kind'])
    try:
      secret_bytes = box.open(row['cred_box'], aad)
    except ValueError:
      raise ApiError(409, 'federation_key_mismatch', 'stored shell token could not be decrypted with this federation key') from None
    return {'org': self._saved_org_view(row, box), 'token': secret_bytes.decode('utf-8')}

  @staticmethod
  def federation_worker_bytes():
    return federation_worker_bytes()
