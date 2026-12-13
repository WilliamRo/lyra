"""Browser-managed Guest credentials. No agent seats, OAuth grants or session cookies are minted here."""

from . import security
from .events import ApiError


def invalid_guest_token():
  return ApiError(401, 'guest_token_invalid', 'invalid Guest credential')


def guest_not_found():
  return ApiError(404, 'not_found', 'resource not found')


def guest_api_error(exc):
  # Do not distinguish an invisible resource from a nonexistent one.
  if exc.status == 404 or exc.code in ('not_member', 'attachment_forbidden'):
    return guest_not_found()
  return exc


def guest_identity(guest):
  return {'id': guest['id'], 'name': guest['display_name'], 'ceiling': guest['ceiling']}


def _metadata(row):
  return {'enabled': bool(row['enabled']), 'ceiling': row['ceiling'],
          'has_token': row['token_hash'] is not None, 'prefix': row['token_prefix'],
          'rotated_at': row['rotated_at'], 'last_used_at': row['last_used_at']}


class GuestTokensMixin:
  def _init_guest_limits(self):
    self._guest_invalid = security.LoginThrottle(10, 60, self.now)
    self._guest_reads = security.LoginThrottle(60, 60, self.now)

  def guest_bearer(self, token, ip, *, allowed=True):
    # Shared with MCP. Dispatch checks again after reading a body, under the resource lock.
    with self.db.lock:
      row = self.db.one(
        "SELECT p.*, t.ceiling, t.last_used_at, t.token_hash AS guest_digest FROM guest_tokens t JOIN principals p ON p.id=t.principal_id "
        "JOIN users u ON u.principal_id=p.id AND u.role='guest' AND u.status='active' "
        "WHERE t.token_hash=? AND t.enabled=1 AND t.ceiling!='disabled' AND p.kind='guest' AND p.status='admitted'",
        (security.token_hash(token),))
      if not row:
        wait = self._guest_invalid.retry_after([ip])
        if wait:
          raise ApiError(429, 'rate_limited', 'too many attempts', retry_after=wait)
        self._guest_invalid.fail([ip])
        raise invalid_guest_token()
      if not allowed:
        raise invalid_guest_token()
      now = self.now()
      if row['last_used_at'] is None or now - row['last_used_at'] >= 60:
        self.db.conn.execute('UPDATE guest_tokens SET last_used_at=? WHERE principal_id=?', (now, row['id']))
      return row

  @staticmethod
  def guest_ceiling_now(c, guest):
    # The request body may have arrived after a rotation, pause or change of ceiling.
    row = c.execute("SELECT ceiling FROM guest_tokens t JOIN users u ON u.principal_id=t.principal_id "
                    "JOIN principals p ON p.id=t.principal_id WHERE t.principal_id=? AND token_hash=? "
                    "AND enabled=1 AND ceiling!='disabled' AND u.status='active' AND p.status='admitted'",
                    (guest['id'], guest['guest_digest'])).fetchone()
    if not row:
      raise invalid_guest_token()
    return row[0]

  def charge_guest_read(self, guest):
    with self.db.lock:
      key = [guest['id']]
      wait = self._guest_reads.retry_after(key)
      if wait:
        raise ApiError(429, 'rate_limited', 'too many reads', retry_after=wait)
      self._guest_reads.fail(key)

  def _guest_ceiling(self, c, gid, ceiling, actor_id):
    if ceiling not in ('disabled', 'read_only', 'read_post'):
      raise ApiError(422, 'bad_ceiling', 'invalid Guest API ceiling')
    c.execute('UPDATE guest_tokens SET ceiling=?, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
              (ceiling, self.now(), actor_id, gid))
    if ceiling == 'disabled':
      self._clear_guest_token(c, gid, actor_id)

  def _clear_guest_token(self, c, gid, actor_id):
    c.execute('UPDATE guest_tokens SET enabled=0, token_hash=NULL, token_prefix=NULL, updated_at=?, '
              'updated_by_principal_id=? WHERE principal_id=?', (self.now(), actor_id, gid))

  def guest_token_control(self, actor, gid, action, data=None):
    with self.db.tx() as c:
      owner = actor['kind'] == 'owner'
      if not (owner or (actor['kind'] == 'guest' and actor['id'] == gid and action != 'revoke')):
        raise ApiError(403, 'forbidden', 'Guest account access denied')
      row = c.execute(
        "SELECT t.*, u.status AS user_status, p.status FROM guest_tokens t "
        "JOIN principals p ON p.id=t.principal_id JOIN users u ON u.principal_id=p.id "
        "WHERE t.principal_id=? AND p.kind='guest' AND u.role='guest'", (gid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_guest', 'unknown guest')
      if action == 'revoke':
        self._clear_guest_token(c, gid, actor['id'])
      else:
        if row['status'] != 'admitted' or row['user_status'] != 'active' or (
            action != 'get' and row['ceiling'] == 'disabled'):
          raise ApiError(409 if owner else 403, 'guest_token_disabled', 'Guest API access is disabled')
        if action == 'get':
          return _metadata(row)
        if action == 'toggle':
          if set(data) != {'enabled'} or type(data['enabled']) is not bool:
            raise ApiError(422, 'bad_enabled', 'expected enabled boolean')
          if not data['enabled'] or row['token_hash']:
            c.execute('UPDATE guest_tokens SET enabled=?, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
                      (int(data['enabled']), self.now(), actor['id'], gid))
          else:
            action = 'rotate'
        if action == 'rotate':
          token = security.new_token('lyg')
          now = self.now()
          c.execute('UPDATE guest_tokens SET token_hash=?, token_prefix=?, enabled=1, rotated_at=?, '
                    'last_used_at=NULL, updated_at=?, updated_by_principal_id=? WHERE principal_id=?',
                    (security.token_hash(token), token[:10], now, now, actor['id'], gid))
      view = _metadata(c.execute('SELECT * FROM guest_tokens WHERE principal_id=?', (gid,)).fetchone())
      if action == 'rotate':
        view['token'] = token
      return view
