"""Owner-issued guest invitations, assignments and account recovery."""

from . import security
from .accounts import PASSWORD_MIN
from .events import ApiError
from .registry import HANDLE_RE, RESERVED_HANDLES


class GuestsMixin:
  def _guest_expiry(self, data):
    now = self.now()
    expires = data.get('expires_at', now + self.settings.invite_ttl_sec)
    if type(expires) not in (int, float) or not now < expires <= 253402300799:
      raise ApiError(422, 'bad_expiry', 'expiry must be a future timestamp')
    return expires

  def _guest_assignments(self, c, invite_id, data):
    for key, source, grants, column in (
        ('project_ids', 'projects', 'guest_projects', 'project_id'),
        ('task_ids', 'tasks', 'guest_tasks', 'task_id')):
      if key not in data:
        continue
      ids = data[key]
      if not isinstance(ids, list) or any(type(i) is not int or not 0 < i < 2**63 for i in ids):
        raise ApiError(422, 'bad_assignment', f'{key} requires a list of IDs')
      c.execute(f'DELETE FROM {grants} WHERE invite_id=?', (invite_id,))
      for ident in set(ids):
        if not c.execute(f'SELECT 1 FROM {source} WHERE id=?', (ident,)).fetchone():
          raise ApiError(422, 'bad_assignment', f'unknown {column}')
        c.execute(f'INSERT INTO {grants}(invite_id, {column}) VALUES (?,?)', (invite_id, ident))

  def new_guest_invite(self, data):
    label = data.get('label', '')
    if not isinstance(label, str) or len(label.strip()) > 160:
      raise ApiError(422, 'bad_label', 'label must fit in 160 characters')
    expires = self._guest_expiry(data)
    code = security.new_token('lyra-guest')
    with self.db.tx() as c:
      iid = c.execute('INSERT INTO guest_invites(code_hash,label,created_at,expires_at) VALUES (?,?,?,?)',
                      (security.token_hash(code), label.strip(), self.now(), expires)).lastrowid
      self._guest_assignments(c, iid, data)
    return {'invite_id': iid, 'code': code, 'expires_at': expires}

  def guest_accounts(self):
    with self.db.lock:
      rows = self.db.all(
        'SELECT i.id AS invite_id,i.label,i.created_at,i.expires_at,i.redeemed_at,i.guest_id,u.username,u.status '
        'FROM guest_invites i LEFT JOIN users u ON u.principal_id=i.guest_id ORDER BY i.id DESC')
      items = {r['invite_id']: {**dict(r), 'project_ids': [], 'task_ids': []} for r in rows}
      for table, column in (('guest_projects', 'project_id'), ('guest_tasks', 'task_id')):
        for r in self.db.all(f'SELECT invite_id,{column} FROM {table} ORDER BY invite_id,{column}'):
          items[r['invite_id']][column + 's'].append(r[column])
    return {'invites': [i for i in items.values() if i['guest_id'] is None],
            'guests': [i for i in items.values() if i['guest_id'] is not None]}

  def change_guest_assignments(self, guest_id, data):
    with self.db.tx() as c:
      row = c.execute('SELECT id FROM guest_invites WHERE guest_id=?', (guest_id,)).fetchone()
      if not row:
        raise ApiError(404, 'no_guest', 'unknown guest')
      self._guest_assignments(c, row['id'], data)
    return {'updated': True}

  def new_guest_reset(self, guest_id, data):
    expires = self._guest_expiry(data)
    code = security.new_token('lyra-reset')
    with self.db.tx() as c:
      u = c.execute("SELECT id FROM users WHERE principal_id=? AND role='guest' AND status='active'",
                    (guest_id,)).fetchone()
      if not u:
        raise ApiError(404, 'no_guest', 'unknown active guest')
      c.execute('INSERT INTO guest_reset_codes(user_id,code_hash,expires_at) VALUES (?,?,?) '
                'ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash, expires_at=excluded.expires_at',
                (u['id'], security.token_hash(code), expires))
    return {'code': code, 'expires_at': expires}

  def disable_guest(self, guest_id):
    with self.db.tx() as c:
      u = c.execute("SELECT id FROM users WHERE principal_id=? AND role='guest'", (guest_id,)).fetchone()
      if not u:
        raise ApiError(404, 'no_guest', 'unknown guest')
      c.execute("UPDATE users SET status='disabled' WHERE id=?", (u['id'],))
      c.execute("UPDATE principals SET status='revoked',revoked_at=COALESCE(revoked_at,?) WHERE id=?",
                (self.now(), guest_id))
      c.execute('DELETE FROM web_sessions WHERE user_id=?', (u['id'],))
      c.execute('DELETE FROM guest_reset_codes WHERE user_id=?', (u['id'],))
    return {'disabled': True}

  def redeem_guest_code(self, data, client_ip, reset=False):
    keys = [f'guest-code-ip:{client_ip}']
    wait = self.throttle.retry_after(keys)
    if wait:
      raise ApiError(429, 'too_many_attempts', 'try again later', retry_after=wait)
    code = data.get('code')
    digest = security.token_hash(code) if isinstance(code, str) else ''
    if reset:
      query = ("SELECT u.id FROM guest_reset_codes r JOIN users u ON u.id=r.user_id "
               "WHERE r.code_hash=? AND r.expires_at>? AND u.role='guest' AND u.status='active'")
    else:
      query = 'SELECT id FROM guest_invites WHERE code_hash=? AND expires_at>? AND redeemed_at IS NULL'

    def invalid_code():
      self.throttle.fail(keys)
      return ApiError(400, 'invalid_code', 'invalid or expired code')

    if not self.db.one(query, (digest, self.now())):
      raise invalid_code()
    password = data.get('password')
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= 1024:
      raise ApiError(422, 'weak_password', f'password must be {PASSWORD_MIN} to 1024 characters')
    username = data.get('username')
    if not reset:
      username = username.strip().lower() if isinstance(username, str) else ''
      if not HANDLE_RE.fullmatch(username) or username in RESERVED_HANDLES:
        raise ApiError(422, 'bad_username', 'choose an available agent-style handle')
    password_hash = security.hash_password(password)
    with self.db.tx() as c:
      now = self.now()
      row = c.execute(query, (digest, now)).fetchone()
      if not row:
        raise invalid_code()
      if reset:
        c.execute('UPDATE users SET password_hash=? WHERE id=?', (password_hash, row['id']))
        c.execute('DELETE FROM guest_reset_codes WHERE user_id=?', (row['id'],))
        c.execute('DELETE FROM web_sessions WHERE user_id=?', (row['id'],))
        return {'reset': True}
      if (c.execute('SELECT 1 FROM users WHERE username=? COLLATE NOCASE', (username,)).fetchone()
          or c.execute('SELECT 1 FROM principals WHERE handle=? COLLATE NOCASE', (username,)).fetchone()):
        raise ApiError(409, 'username_taken', 'choose another username')
      pid = c.execute("INSERT INTO principals(kind,handle,display_name,status,created_at,admitted_at) "
                      "VALUES ('guest',?,?,'admitted',?,?)", (username, username, now, now)).lastrowid
      uid = c.execute("INSERT INTO users(username,password_hash,role,status,principal_id,created_at) "
                      "VALUES (?,?,'guest','active',?,?)", (username, password_hash, pid, now)).lastrowid
      c.execute('UPDATE guest_invites SET guest_id=?,redeemed_at=? WHERE id=?', (pid, now, row['id']))
      user = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
      return self._issue_session(c, user, bool(data.get('remember')))
