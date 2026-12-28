# =============================================================================
# accounts.py: Browser accounts, password verification and session cookies.
# =============================================================================

import hmac
import json
import secrets

from . import security
from .db import loads
from .events import ApiError
from .guest_tokens import guest_shell_session_hash


COOKIE_NAME = 'lyra_session'
USERNAME_MAX = 64
PASSWORD_MIN = 10


class AccountsMixin:
  """The Owner and guests share session machinery and have separate sign-in routes."""

  # --- provisioning --------------------------------------------------------

  def admin_exists(self):
    return self.db.one("SELECT 1 FROM users WHERE role='admin'") is not None

  def init_admin(self, username, password, display_name=None):
    username = (username or '').strip()
    if not username or len(username) > USERNAME_MAX:
      raise ApiError(422, 'bad_username', 'username must be 1 to 64 characters')
    if len(password or '') < PASSWORD_MIN:
      raise ApiError(422, 'weak_password', f'password must be at least {PASSWORD_MIN} characters')
    if self.admin_exists():
      raise ApiError(409, 'admin_exists', 'an administrator already exists; use reset-password')
    now = self.now()
    pw = security.hash_password(password)
    with self.db.tx() as c:
      cur = c.execute(
        "INSERT INTO principals(kind, handle, display_name, status, created_at, admitted_at) "
        "VALUES ('owner', 'owner', ?, 'admitted', ?, ?)",
        (display_name or username, now, now),
      )
      c.execute(
        "INSERT INTO users(username, password_hash, role, status, principal_id, created_at) "
        "VALUES (?, ?, 'admin', 'active', ?, ?)",
        (username, pw, cur.lastrowid, now),
      )
    return {'username': username}

  def reset_password(self, username, password):
    if len(password or '') < PASSWORD_MIN:
      raise ApiError(422, 'weak_password', f'password must be at least {PASSWORD_MIN} characters')
    with self.db.tx() as c:
      row = c.execute('SELECT id, role FROM users WHERE username=?', (username,)).fetchone()
      if not row:
        raise ApiError(404, 'no_user', 'unknown username')
      c.execute('UPDATE users SET password_hash=? WHERE id=?',
                (security.hash_password(password), row['id']))
      hashes = [r[0] for r in c.execute('SELECT id_hash FROM web_sessions WHERE user_id=?', (row['id'],)).fetchall()]
      c.execute('DELETE FROM web_sessions WHERE user_id=?', (row['id'],))
    if row['role'] == 'admin':
      self.screen.invalidate()
    self._clear_shell_touches(hashes)
    self.events.notify_sessions()
    return {'username': username, 'sessions_cleared': True}

  # --- sign-in -------------------------------------------------------------

  def login(self, username, password, remember, client_ip, guest=False):
    username = username.strip()[:USERNAME_MAX] if isinstance(username, str) else ''
    prefix = ''
    if guest:
      username = username.lower()
      prefix = 'guest-'
    keys = [f'{prefix}u:{username.lower()}', f'{prefix}ip:{client_ip}']
    wait = self.throttle.retry_after(keys)
    if wait:
      raise ApiError(429, 'too_many_attempts', 'too many failed sign-ins; try again later',
                     retry_after=wait)
    row = self.db.one("SELECT * FROM users WHERE username=? AND status='active'", (username,))
    if row and (row['role'] == 'guest') != guest:
      row = None
    stored = row['password_hash'] if row else security.hash_password(secrets.token_hex(8))
    if not security.verify_password(password if isinstance(password, str) else '', stored) or not row:
      self.throttle.fail(keys)
      raise ApiError(401, 'bad_credentials', 'wrong username or password')
    with self.db.tx() as c:
      # A password reset or disable may have committed during password verification.
      if not c.execute("SELECT 1 FROM users WHERE id=? AND password_hash=? AND status='active'",
                       (row['id'], stored)).fetchone():
        raise ApiError(401, 'bad_credentials', 'wrong username or password')
      result = self._issue_session(c, row, remember)
    self.throttle.clear(keys[0])
    return result

  # --- one-time sign-in links (Task #462) ------------------------------------
  # Two separate places, so the setup script's own sign-in never cancels a link the Owner hasn't opened yet:
  #   signin_link        opened in the Owner's browser: 10 minutes, then an ordinary remembered session
  #   signin_link_setup  spent by scripts/quickstart.py itself: 1 minute, then a 10-minute session it signs out of
  SIGNIN_LINKS = {'signin_link': (600, None), 'signin_link_setup': (60, 600)}

  def new_signin_link(self, conversation_id=None, *, setup=False):
    """One link of each kind at a time. Only its hash is kept; the caller shows the token once."""
    if not self.settings.this_computer_only():
      raise ApiError(409, 'public_board', 'sign-in links work only on a board without a public address or proxy; sign in with the password')
    key = 'signin_link_setup' if setup else 'signin_link'
    ttl = self.SIGNIN_LINKS[key][0]
    token = security.new_token('lyra_in')
    with self.db.tx() as c:
      if not c.execute("SELECT 1 FROM users WHERE role='admin' AND status='active'").fetchone():
        raise ApiError(409, 'no_admin', 'create the administrator first')
      c.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)',
                (key, json.dumps({'hash': security.token_hash(token), 'expires_at': self.now() + ttl, 'conversation_id': conversation_id})))
    return {'token': token, 'expires_in': ttl}

  def redeem_signin_link(self, token):
    # No throttle: the token is 256 random bits, and wrong guesses must not lock out the real link.
    digest = security.token_hash(token) if isinstance(token, str) and token.isascii() else ''
    with self.db.tx() as c:
      for key, (_, session_sec) in self.SIGNIN_LINKS.items():
        row = c.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        link = json.loads(row['value']) if row else {}
        if not hmac.compare_digest(link.get('hash') or '-', digest):
          continue
        fresh = link['expires_at'] >= self.now()
        # One use, also when it is too old. `used` tells the waiting script that the browser got in.
        c.execute('UPDATE meta SET value=? WHERE key=?', (json.dumps({'used': digest} if fresh else {}), key))
        if fresh:
          user = c.execute("SELECT * FROM users WHERE role='admin' AND status='active' ORDER BY id LIMIT 1").fetchone()
          if user:
            return self._issue_session(c, user, True, session_sec), link.get('conversation_id')
        break
    raise ApiError(401, 'bad_link', 'this link was already used or has expired')

  def _issue_session(self, c, row, remember, session_sec=None):
    now = self.now()
    token = security.new_token('lyra_ws')
    if session_sec:
      expires = now + session_sec
    elif remember:
      expires = now + self.settings.remember_me_days * 86400
    else:
      expires = now + self.settings.session_idle_hours * 3600
    c.execute(
      'INSERT INTO web_sessions(id_hash, user_id, persistent, created_at, last_seen_at, '
      'expires_at) VALUES (?, ?, ?, ?, ?, ?)',
      (security.token_hash(token), row['id'], 1 if remember else 0, now, now, expires),
    )
    max_age = session_sec or (self.settings.remember_me_days * 86400 if remember else None)
    return token, max_age, self._user_view(row)

  def logout(self, token):
    if token:
      pid = None
      with self.db.tx() as c:
        row = c.execute(
          'SELECT u.principal_id FROM web_sessions s JOIN users u ON u.id=s.user_id WHERE s.id_hash=?',
          (security.token_hash(token),),
        ).fetchone()
        if row:
          pid = row['principal_id']
        c.execute('DELETE FROM web_sessions WHERE id_hash=?', (security.token_hash(token),))
      if pid is not None:
        self.screen.logout(security.token_hash(token))
        self._drop_audio_sessions_for_viewer(pid, reason='signed_out')
      self.events.notify_sessions()

  def guest_shell_login(self, username, password, remember, client_ip, origin):
    from .guests import guest_can_message_agents, guest_live_widget_enabled, guest_widget_edit_flags
    approved = self.is_trusted_guest_origin(origin)
    if not approved:
      raise ApiError(403, 'origin_not_allowed', 'origin is not allowed for guest shell sign-in')
    uname = username.strip()[:USERNAME_MAX].lower() if isinstance(username, str) else ''
    keys = [f'guest-u:{uname}', f'guest-ip:{client_ip}']
    wait = self.throttle.retry_after(keys)
    if wait:
      raise ApiError(429, 'too_many_attempts', 'too many failed sign-ins; try again later',
                     retry_after=wait)
    row = self.db.one(
      "SELECT u.*, p.status AS principal_status, p.display_name, p.handle, p.avatar "
      "FROM users u JOIN principals p ON p.id=u.principal_id "
      "WHERE u.username=? AND u.status='active' AND u.role='guest' AND p.kind='guest'",
      (uname,),
    )
    if row and row['principal_status'] != 'admitted':
      row = None
    stored = row['password_hash'] if row else security.hash_password(secrets.token_hex(8))
    if not security.verify_password(password if isinstance(password, str) else '', stored) or not row:
      self.throttle.fail(keys)
      raise ApiError(401, 'bad_credentials', 'wrong username or password')
    token = security.new_token('lygs')
    sid_hash = guest_shell_session_hash(approved, token)
    remember_days = min(int(self.settings.guest_shell_remember_days), 90)
    with self.db.tx() as c:
      fresh = c.execute(
        "SELECT u.id, u.username, u.role, u.principal_id, p.display_name, p.handle, p.avatar "
        "FROM users u JOIN principals p ON p.id=u.principal_id "
        "WHERE u.id=? AND u.password_hash=? AND u.status='active' AND p.kind='guest' AND p.status='admitted'",
        (row['id'], stored),
      ).fetchone()
      if not fresh:
        raise ApiError(401, 'bad_credentials', 'wrong username or password')
      if not self.guest_origin_allowed(c, fresh['principal_id'], approved):
        raise ApiError(403, 'origin_not_allowed', 'origin is not allowed for guest shell sign-in')
      now = self.now()
      expires = now + (remember_days * 86400 if remember else min(self.settings.session_idle_hours * 3600, remember_days * 86400))
      c.execute(
        'INSERT INTO web_sessions(id_hash, user_id, persistent, created_at, last_seen_at, '
        'expires_at) VALUES (?, ?, ?, ?, ?, ?)',
        (sid_hash, fresh['id'], 1 if remember else 0, now, now, expires),
      )
      can_agents = guest_can_message_agents(c, fresh['principal_id'])
      edit_flags = guest_widget_edit_flags(c, {'id': fresh['principal_id']})
      can_live = guest_live_widget_enabled(c, {'id': fresh['principal_id'], 'kind': 'guest', 'shell_session_hash': sid_hash})
      org = self.org_name(c)
    self.throttle.clear(keys[0])
    user = {
      'username': fresh['username'],
      'role': fresh['role'],
      'principal_id': fresh['principal_id'],
      'handle': fresh['handle'] or fresh['username'],
      'display_name': fresh['display_name'] or fresh['username'],
      'avatar': loads(fresh['avatar']),
      'can_message_agents': can_agents,
      'can_create_live_widget': can_live,
      **edit_flags,
    }
    return {
      'token': token,
      'expires_at': expires,
      'persistent': bool(remember),
      'user': user,
      'org_name': org,
      'federation_version': 1,
      'capabilities': self.guest_capabilities(shell=True),
    }

  def guest_shell_logout(self, guest):
    sid_hash = guest.get('shell_session_hash')
    if sid_hash:
      with self.db.tx() as c:
        if c.execute('DELETE FROM web_sessions WHERE id_hash=?', (sid_hash,)).rowcount:
          c.execute('DELETE FROM widget_private_states WHERE principal_id=?', (guest['id'],))
      self._clear_shell_touches([sid_hash])
      self.events.notify_sessions()
    return {'ok': True}

  def user_for_cookie(self, token, *, touch=True):
    """Validate a session. Passive callers leave the idle deadline unchanged."""
    if not token:
      return None
    h = security.token_hash(token)
    now = self.now()
    row = self.db.one(
      'SELECT s.persistent, s.expires_at, u.* FROM web_sessions s JOIN users u ON u.id = s.user_id '
      "JOIN principals p ON p.id=u.principal_id WHERE s.id_hash=? AND u.status='active' "
      "AND (u.role!='guest' OR p.status='admitted')",
      (h,),
    )
    if not row or row['expires_at'] < now:
      return None
    if touch and not row['persistent']:
      with self.db.tx() as c:
        c.execute('UPDATE web_sessions SET last_seen_at=?, expires_at=? WHERE id_hash=?',
                  (now, now + self.settings.session_idle_hours * 3600, h))
    return row

  def _user_view(self, row):
    principal = self.db.one('SELECT display_name,handle FROM principals WHERE id=?', (row['principal_id'],))
    return {
      'username': row['username'], 'role': row['role'],
      'principal_id': row['principal_id'], 'handle': principal['handle'] if principal else row['username'],
      'display_name': principal['display_name'] if principal else row['username'],
    }

  def prune_sessions(self, conn, now):
    conn.execute('DELETE FROM web_sessions WHERE expires_at < ?', (now,))
