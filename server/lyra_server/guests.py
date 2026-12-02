"""Owner-issued guest invitations, assignments and account recovery."""

import sqlite3

from . import security
from .accounts import PASSWORD_MIN
from .db import loads
from .projects import HISTORY_SELECT, TASK_STATES, _entries
from .events import ApiError
from .registry import HANDLE_RE, RESERVED_HANDLES


# Project and task grants share this query across the board, chat, images and events.
GUEST_CHATS = """SELECT cv.id,cv.project_id,cv.task_id,cv.kind FROM conversations cv
  JOIN guest_invites i ON i.guest_id=?
  JOIN users u ON u.principal_id=i.guest_id AND u.role='guest' AND u.status='active'
  WHERE cv.kind IN ('project','task') AND (
    EXISTS (SELECT 1 FROM guest_projects gp WHERE gp.invite_id=i.id AND gp.project_id=cv.project_id)
    OR (cv.kind='task' AND EXISTS (SELECT 1 FROM guest_tasks gt
      WHERE gt.invite_id=i.id AND gt.task_id=cv.task_id)))"""


# The same current grants govern avatar downloads, profile refreshes and principal events.
GUEST_VISIBLE_PEOPLE = """WITH granted AS (""" + GUEST_CHATS + """), visible(id) AS (
  SELECT id FROM principals WHERE kind='owner' OR id=?
  UNION SELECT p.id FROM principals p JOIN conversation_members cm ON cm.principal_id=p.id
    JOIN granted ON granted.id=cm.conversation_id WHERE p.kind='agent' AND p.status='admitted'
  UNION SELECT DISTINCT m.sender_id FROM messages m JOIN principals p ON p.id=m.sender_id
    WHERE p.kind='guest' AND m.conversation_id IN (SELECT id FROM granted)) """


def guest_chat_allowed(c, guest_id, cid):
  return c.execute('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE id=?', (guest_id, cid)).fetchone() is not None


def guest_person(person):
  if person is None:
    return None
  return {k: person[k] for k in ('id', 'display_name', 'handle', 'kind', 'avatar') if k in person}


class GuestsMixin:
  def guest_conversations(self, guest):
    groups = self.conversations_for(guest)
    leads = {r['id']: r['lead'] for r in self.db.all(
      'SELECT s.id, COALESCE(t.leader_principal_id, p.pm_principal_id) AS lead FROM (' + GUEST_CHATS + ') s '
      'JOIN projects p ON p.id=s.project_id LEFT JOIN tasks t ON t.id=s.task_id', (guest['id'],))}
    for group in groups:
      group['members'] = [guest_person(p) for p in group['members'] if p['status'] == 'admitted']
      group['default_lead'] = next((p for p in group['members'] if p['kind'] == 'agent' and
                                    p['id'] == leads.get(group['id'])), None)
    return groups

  def guest_board(self, guest):
    with self.db.lock:
      groups = self.guest_conversations(guest)
      agents = {p['id']: p for group in groups for p in group['members'] if p['kind'] == 'agent'}
      owner = self.owner_principal()
      return {
        'viewer': {'role': 'guest', 'principal_id': guest['id'], 'handle': guest['handle'],
                   'display_name': guest['display_name'], 'avatar': loads(guest['avatar'])},
        'guest_faces': self.guest_faces(guest['id']),
        'owner': {'id': owner['id'], 'display_name': owner['display_name'], 'avatar': loads(owner['avatar'])},
        'agents': sorted(agents.values(), key=lambda p: (p['display_name'], p['id'])),
        'projects': self.guest_projects_view(guest, groups), 'conversations': groups,
        'settings': {'max_attachment_bytes': self.settings.max_attachment_bytes,
                     'max_attachments_per_message': self.settings.max_attachments_per_message},
        'hosts': [], 'pools': [], 'needs': [], 'server_storage': None, 'last_event_id': self.events.latest_id(),
      }

  def guest_projects_view(self, guest, groups=None):
    with self.db.lock:
      if groups is None:
        groups = self.guest_conversations(guest)
      members = {g['id']: {p['id']: p for p in g['members']} for g in groups}
      rows = self.db.all('SELECT s.*, p.name,p.avatar,p.description AS project_description,p.status AS project_status,'
                         'p.pm_principal_id,t.title,t.description,t.status,t.priority,t.blocked_reason,'
                         't.leader_principal_id,t.active_worker_principal_id,t.created_at,t.updated_at FROM (' + GUEST_CHATS + ') s '
                         'JOIN projects p ON p.id=s.project_id LEFT JOIN tasks t ON t.id=s.task_id '
                         'ORDER BY p.id,s.task_id', (guest['id'],))
      tids = [r['task_id'] for r in rows if r['task_id'] is not None]
      live = self.task_now({r['task_id']: r['id'] for r in rows if r['kind'] == 'task'})
      blocked = self._block_updates([r['task_id'] for r in rows if r['status'] == 'blocked'])
      stats = self._batched('SELECT task_id,MAX(id) AS latest,COUNT(*) AS n FROM task_history '
                            'WHERE task_id IN ({marks}) GROUP BY task_id', tids)
      counts = {r['task_id']: r['n'] for r in stats}
      latest = self._batched(HISTORY_SELECT + ' WHERE h.id IN ({marks})', [s['latest'] for s in stats])
      work = {entry['task_id']: entry for entry in _entries(self.db.conn, latest)}
      assigned = {}
      for r in self._batched('SELECT task_id,principal_id FROM task_assignees WHERE task_id IN ({marks})', tids):
        assigned.setdefault(r['task_id'], set()).add(r['principal_id'])
      project_members = {}
      for m in self._batched('SELECT project_id,principal_id FROM project_members WHERE project_id IN ({marks})',
                             [r['project_id'] for r in rows if r['kind'] == 'project']):
        project_members.setdefault(m['project_id'], set()).add(m['principal_id'])
      projects = {}
      for r in rows:
        project = projects.setdefault(r['project_id'], {
          'id': r['project_id'], 'name': r['name'], 'avatar': loads(r['avatar']), 'access': 'task',
          'conversation_id': None, 'members': [], 'pm': None, 'tasks': [],
          'task_counts': dict.fromkeys(('total', *TASK_STATES), 0)})
        people = members[r['id']]
        if r['kind'] == 'project':
          project.update(access='project', conversation_id=r['id'], description=r['project_description'],
                         status=r['project_status'], pm=people.get(r['pm_principal_id']),
                         members=[p for p in people.values() if p['id'] in project_members.get(r['project_id'], ())])
          continue
        tid = r['task_id']
        update = blocked.get(tid)
        project['task_counts']['total'] += 1
        project['task_counts'][r['status']] += 1
        project['tasks'].append({
          'id': tid, 'project_id': r['project_id'], 'conversation_id': r['id'],
          **{k: r[k] for k in ('title', 'description', 'status', 'priority', 'blocked_reason', 'created_at', 'updated_at')},
          'assignees': [p for p in people.values() if p['id'] in assigned.get(tid, ())],
          'leader': people.get(r['leader_principal_id']), 'active_worker': people.get(r['active_worker_principal_id']),
          'now': live.get(tid, []),
          'blocked_update': {'at': update['at'], 'actor': people.get((update['actor'] or {}).get('id'))} if update else None,
          'current_work': self._guest_entry(work[tid], people) if tid in work else None, 'history_count': counts.get(tid, 0)})
      return list(projects.values())

  @staticmethod
  def _guest_entry(entry, people):
    def visible(person):
      return people.get(person['id']) if person else None
    return {**entry, 'actor': visible(entry['actor']),
            'workers': [people[p['id']] for p in entry['workers'] if p['id'] in people],
            'handoff': {k: visible(p) for k, p in entry['handoff'].items()} if entry['handoff'] else None}

  def guest_task_now(self, guest):
    chats = self.db.all('SELECT task_id,id FROM (' + GUEST_CHATS + ") WHERE kind='task'", (guest['id'],))
    return self.task_now({r['task_id']: r['id'] for r in chats})

  def guest_task_history(self, guest, tid):
    with self.db.lock:
      group = self.db.one('SELECT id FROM (' + GUEST_CHATS + ') WHERE task_id=?', (guest['id'], tid))
      if not group:
        raise ApiError(404, 'no_task', 'unknown task')
      rows = self.db.all("SELECT p.id,p.handle,p.display_name,p.kind,p.avatar FROM conversation_members cm "
                         "JOIN principals p ON p.id=cm.principal_id WHERE cm.conversation_id=? AND p.status='admitted'",
                         (group['id'],))
      people = {p['id']: {**dict(p), 'avatar': loads(p['avatar'])} for p in rows}
      result = self.task_history(tid, include_people=False)
      return {'task_id': tid, 'history': [self._guest_entry(entry, people) for entry in result['history']]}

  def guest_faces(self, viewer_id=None):
    query = "SELECT id,kind,display_name,handle,avatar FROM principals WHERE kind='guest'"
    params = ()
    if viewer_id is not None:
      query = GUEST_VISIBLE_PEOPLE + query + ' AND id IN (SELECT id FROM visible)'
      params = (viewer_id, viewer_id)
    return [{**dict(p), 'avatar': loads(p['avatar'])} for p in self.db.all(query, params)]

  def guest_event_visible(self, guest, event):
    payload = event['payload']
    kind = event['type']
    if kind == 'principal':
      return self.db.one(GUEST_VISIBLE_PEOPLE + 'SELECT 1 FROM visible WHERE id=?',
                         (guest['id'], guest['id'], payload.get('id'))) is not None
    if kind == 'guest_scope':
      return payload.get('guest_id') == guest['id']
    if kind == 'question':
      from .questions import audience_allows      # local: questions imports this module
      if payload.get('op') == 'refresh':
        pid = payload.get('project_id')
        return pid is None or self.db.one('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE project_id=?',
                                          (guest['id'], pid)) is not None
      return (guest_chat_allowed(self.db.conn, guest['id'], payload.get('conversation_id'))
              and audience_allows(payload.get('audience'), guest))
    if kind in ('message', 'reaction', 'conversation'):
      return guest_chat_allowed(self.db.conn, guest['id'], payload.get('conversation_id'))
    if kind == 'task_history' and payload.get('task_id') is None:
      return False
    if kind in ('project', 'task_history'):
      return self.db.one('SELECT 1 FROM (' + GUEST_CHATS + ') WHERE project_id=? '
                         'AND (task_id=? OR ? IS NULL)',
                         (guest['id'], payload.get('project_id'), payload.get('task_id'), payload.get('task_id'))) is not None
    return False

  def guest_event_updates(self, guest, event):
    if event['type'] == 'favorite':
      if event['payload'].get('principal_id') == guest['id']:
        return [('favorite', {'type': 'favorite', **event['payload']})]
      return []
    if not self.guest_event_visible(guest, event):
      return []
    kind, data = event['type'], event['payload']
    if kind == 'guest_scope':
      return [('workspace', {})]
    if kind == 'principal':
      return [('principal', {'id': data['id']})]
    fields = {'conversation': ('id', 'conversation_id', 'project_id', 'task_id'),
              'message': ('id', 'conversation_id'), 'reaction': ('message_id', 'conversation_id'),
              'project': ('id', 'project_id', 'task_id', 'action'), 'task_history': ('project_id', 'task_id'),
              'question': ('op', 'conversation_id', 'message_id', 'card_index', 'project_id')}
    safe = {k: data[k] for k in fields[kind] if k in data}
    updates = [(kind, {'type': kind, **safe})]
    if kind == 'project' and data.get('action') == 'task_history' and data.get('task_id'):
      updates.append(('task_history', {'type': 'task_history', 'project_id': data['project_id'], 'task_id': data['task_id']}))
    return updates

  def guest_avatar(self, guest, name):
    with self.db.lock:
      avatars = self.db.all(GUEST_VISIBLE_PEOPLE +
        'SELECT avatar FROM principals WHERE id IN (SELECT id FROM visible) '
        'UNION ALL SELECT avatar FROM projects WHERE id IN (SELECT project_id FROM granted)',
        (guest['id'], guest['id']))
      for row in avatars:
        avatar = loads(row['avatar'])
        if isinstance(avatar, dict) and avatar.get('image') == '/api/v1/avatars/' + name:
          return self.read_avatar(name)
    raise ApiError(404, 'no_avatar', 'unknown avatar')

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

  def cancel_guest_invite(self, invite_id):
    with self.db.tx() as c:
      updated = c.execute('UPDATE guest_invites SET expires_at=min(expires_at,?) '
                          'WHERE id=? AND guest_id IS NULL AND redeemed_at IS NULL',
                          (self.now(), invite_id))
      if not updated.rowcount:
        raise ApiError(404, 'no_unused_invite', 'unused invitation not found')
    return {'cancelled': True}

  def guest_accounts(self):
    with self.db.lock:
      rows = self.db.all(
        'SELECT i.id AS invite_id,i.label,i.created_at,i.expires_at,i.redeemed_at,i.guest_id,u.username,u.status, '
        "CASE WHEN u.status='disabled' THEN p.revoked_at END AS disabled_at "
        'FROM guest_invites i LEFT JOIN users u ON u.principal_id=i.guest_id '
        'LEFT JOIN principals p ON p.id=i.guest_id ORDER BY i.id DESC')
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
      self.events.append(c, 'guest_scope', guest_id=guest_id)
    self.events.notify()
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
      self.events.append(c, 'guest_scope', guest_id=guest_id)
    self.events.notify()
    return {'disabled': True}

  def enable_guest(self, guest_id):
    with self.db.tx() as c:
      guest = c.execute("SELECT u.id,u.status,p.handle FROM users u JOIN principals p ON p.id=u.principal_id "
                        "WHERE u.principal_id=? AND u.role='guest'", (guest_id,)).fetchone()
      if not guest:
        raise ApiError(404, 'no_guest', 'unknown guest')
      if guest['status'] == 'active':
        return {'enabled': True}
      conflict = ApiError(409, 'handle_taken', 'the guest handle is already in use')
      if c.execute("SELECT 1 FROM principals WHERE handle=? COLLATE NOCASE AND status='admitted' AND id!=?",
                   (guest['handle'], guest_id)).fetchone():
        raise conflict
      try:
        c.execute("UPDATE principals SET status='admitted',revoked_at=NULL WHERE id=?", (guest_id,))
      except sqlite3.IntegrityError as exc:
        raise conflict from exc
      c.execute("UPDATE users SET status='active' WHERE id=?", (guest['id'],))
      self.events.append(c, 'guest_scope', guest_id=guest_id)
    self.events.notify()
    return {'enabled': True}

  def redeem_guest_code(self, data, client_ip, reset=False):
    keys = [f'guest-code-ip:{client_ip}']
    wait = self.throttle.retry_after(keys)
    if wait:
      raise ApiError(429, 'too_many_attempts', 'try again later', retry_after=wait)
    code = data.get('code')
    digest = security.token_hash(code) if isinstance(code, str) else ''
    if reset:
      query = ("SELECT u.id,u.principal_id,u.username FROM guest_reset_codes r JOIN users u ON u.id=r.user_id "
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
        self.events.append(c, 'guest_scope', guest_id=row['principal_id'])
        self.throttle.clear('guest-u:' + row['username'].lower())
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
