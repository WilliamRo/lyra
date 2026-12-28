"""One Owner-approved tab. No commands, page reports or grants survive a restart."""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
import re
import secrets
import threading
import unicodedata

from . import drafts, read_scope, screen_access as access
from .db import loads
from .events import ApiError
from .registry import is_senator

ASK_TTL = 60
GRANT_TTL = 1800
COMMAND_TTL = 5
PRIVATE = {'at': 'private'}
FIELDS = {'chat': 'conversation_id', 'message': 'message_id', 'task': 'task_id',
          'project': 'project_id', 'widget': 'message_id'}


def _id(x):
  return type(x) is int and 0 < x < 2**63


def _nonce():
  return secrets.token_urlsafe(18)


def _actor(app, c, pid):
  row = app._principal(c, pid) if _id(pid) else None
  if row and row['status'] == 'admitted' and (row['kind'] == 'owner' or row['kind'] == 'agent' and is_senator(row)):
    return row


def _person(row):
  return {'id': row['id'], 'display_name': row['display_name'], 'avatar': loads(row['avatar'])}


def _target(app, c, actor, raw):
  """Return the authorized target and its unjoined chat IDs, or None. Checks alone never log a read."""
  if not isinstance(raw, dict) or not isinstance(raw.get('kind'), str):
    return None
  kind = raw['kind']
  if kind == 'comment_thread':
    keys = set(raw) - {'kind'}
    if not keys or keys - {'message_id', 'comment_thread_id'} or not all(_id(raw[k]) for k in keys):
      return None
    # A parent alone must identify one unambiguous, accessible thread.
    sql = ("SELECT id, parent_message_id, conversation_id FROM comment_threads "
           "WHERE dismissed_at IS NULL AND anchor_kind IN ('body','widget') AND ")
    if 'comment_thread_id' in raw:
      rows = c.execute(sql + 'id=?', (raw['comment_thread_id'],)).fetchall()
    else:
      rows = c.execute(sql + 'parent_message_id=? LIMIT 2', (raw['message_id'],)).fetchall()
    if len(rows) != 1:
      return None
    tid, mid, cid = rows[0]
    if raw.get('message_id', mid) != mid:
      return None
    parent = _target(app, c, actor, {'kind': 'message', 'message_id': mid})
    if not parent or parent[0]['conversation_id'] != cid:
      return None
    return dict(raw, comment_thread_id=tid, message_id=mid, conversation_id=cid), parent[1]
  if kind == 'calendar':
    if 'view' in raw and raw['view'] not in ('day', '3day', '7day', 'month', 'coming_up'):
      return None
    if 'entry_id' in raw and raw.get('view') in ('month', 'coming_up'):
      return None
    day = raw.get('day')
    if set(raw) - {'kind', 'day', 'entry_id', 'view'} or not isinstance(day, str):
      return None
    try:
      if date.fromisoformat(day).isoformat() != day:
        return None
    except ValueError:
      return None
    if 'entry_id' in raw:
      eid = raw['entry_id']
      # Even an Owner tab must not disclose a private part or its locked parent.
      if not _id(eid):
        return None
      row = c.execute(
        "SELECT e.kind, e.day_date FROM calendar_entries e LEFT JOIN calendar_entries p ON p.id=e.parent_id "
        "WHERE e.id=? AND e.locked=0 AND e.status!='cancelled' "
        "AND (e.parent_id IS NULL OR (p.locked=0 AND p.status='open'))", (eid,)).fetchone()
      if not row:
        return None
      if row['kind'] == 'birthday':
        # The parsed date above also rules out a February 29 occurrence in non-leap years.
        if day[5:] != row['day_date'][5:]:
          return None
      elif day != row['day_date']:
        return None
    return dict(raw), set()
  key = FIELDS.get(kind)
  allowed = {'kind', key}
  if kind == 'widget':
    allowed.add('state')
    if raw.get('state', 'expand') not in ('open', 'expand', 'close'):
      return None
  if kind in ('task', 'project'):
    allowed.add('view')
    if kind == 'task' and 'tab' in raw:
      if 'view' in raw:
        return None
      raw = dict(raw)
      raw['view'] = raw.pop('tab')
    views = ('timeline', 'chat', 'details') if kind == 'task' else ('chat', 'details')
    if 'view' in raw and raw['view'] not in views:
      return None
  if not key or set(raw) - allowed or not _id(raw.get(key)):
    return None
  value = raw[key]
  owner = actor['kind'] == 'owner'
  all_chats = owner or app.mcp_read_all_effective(actor['id'], c)
  if kind == 'project':
    project = c.execute("SELECT cv.id FROM projects p JOIN conversations cv ON cv.project_id=p.id "
                        "AND cv.kind='project' WHERE p.id=? AND p.status!='archived' AND "
                        "(? OR EXISTS (SELECT 1 FROM project_members WHERE project_id=p.id AND principal_id=?))",
                        (value, all_chats, actor['id'])).fetchone()
    if not project:
      return None
    cid = project[0]
  elif kind == 'task':
    task = c.execute("SELECT t.*, cv.id AS conversation_id FROM tasks t JOIN projects p ON p.id=t.project_id "
                     "JOIN conversations cv ON cv.task_id=t.id AND cv.kind='task' "
                     "WHERE t.id=? AND p.status!='archived'", (value,)).fetchone()
    if not task or not (all_chats or app._wakeup_can_read_task(c, actor, task, allow_read_all=False)):
      return None
    cid = task['conversation_id']
  else:
    cid = value
    if kind != 'chat':
      row = c.execute('SELECT conversation_id FROM messages WHERE id=? AND comment_thread_id IS NULL', (value,)).fetchone()
      if not row or (kind == 'widget' and not c.execute(
          'SELECT 1 FROM widget_states WHERE message_id=?', (value,)).fetchone()):
        return None
      if not owner and value in app._hidden_quiet_ids(c, actor, [value]):
        return None
      cid = row[0]
    chat = c.execute('SELECT kind FROM conversations WHERE id=?', (cid,)).fetchone()
    if not chat or chat[0] not in ('owner_agent', 'agent_agent', 'project', 'task'):
      return None
    if not all_chats and not app._can_chat(c, cid, actor):
      return None
    raw = dict(raw, conversation_id=cid)
  if kind in ('project', 'task') and raw.get('view') == 'chat':
    return _target(app, c, actor, {'kind': 'chat', 'conversation_id': cid})
  unjoined = all_chats and not owner and not app._is_member(c, cid, actor['id'])
  return dict(raw), {cid} if unjoined else set()


# MCP and browser commands share one closed vocabulary. A tab receives only
# normalized values, never arbitrary arguments or a free-form navigation path.
_ACTION_FIELDS = {
  'composer_read': ('conversation_id',), 'composer_edit': ('conversation_id', 'rev', 'old_text', 'new_text'),
  'ask': (), 'look': (), 'show': ('target',), 'point': ('target',),
  'arrange': ('panel', 'state'), 'find': ('surface', 'query'),
}


def _command(app, c, actor, action, raw, binding=None):
  if action == 'point':
    if not isinstance(raw, dict) or raw.get('kind') not in ('message', 'task', 'calendar'):
      return None
    if 'view' in raw or 'tab' in raw or (raw['kind'] == 'calendar' and 'entry_id' not in raw):
      return None
  if action in ('point', 'show'):
    return _target(app, c, actor, raw)
  if action == 'arrange':
    panel = raw['panel']
    if panel not in ('sidebar', 'work_drawer', 'comment_panel', 'calendar_sidebar', 'calendar_span'):
      return None
    if raw['state'] not in (('3day', '7day') if panel == 'calendar_span' else ('open', 'closed')):
      return None
    return _relative(app, c, actor, raw, binding)
  if action == 'find':
    query = raw['query']
    if raw['surface'] not in ('quick_switcher', 'chat_search') or not isinstance(query, str) or len(query) > 160:
      return None
    query = ''.join(ch for ch in query if unicodedata.category(ch)[0] != 'C' and ch not in '\u2028\u2029').strip()
    if not query or query.startswith(('/', '\\')) or re.search(
        r'(?ai)(?:[a-z][a-z0-9+.-]*://|(?<![a-z0-9])www\.|(?<![a-z])(?:javascript|data|mailto):)', query):
      return None
    return _relative(app, c, actor, dict(raw, query=query), binding)


def _relative(app, c, actor, target, data):
  """Bind current-chat controls at claim time. Never trust an ambient chat ID."""
  panel = target.get('panel')
  if data is None or (target.get('surface') != 'chat_search' and
                      panel not in ('sidebar', 'comment_panel', 'work_drawer')):
    return target, set()
  cid = data.get('conversation_id')
  if cid is None and panel:
    return target, set()  # no applicable chat
  chat = _target(app, c, actor, dict(kind='chat', conversation_id=cid))
  if not chat:
    return None
  out = dict(target, conversation_id=cid)
  if panel == 'comment_panel' and data.get('comment_thread_id') is not None:
    thread = _target(app, c, actor, dict(kind='comment_thread', comment_thread_id=data['comment_thread_id']))
    if not thread or thread[0]['conversation_id'] != cid:
      return None
    out.update(thread[0])
  return out, chat[1]


def _page(app, c, actor, page):
  # Never echo browser data, even from the bound tab. Validate each disclosed ID.
  if not isinstance(page, dict) or not isinstance(page.get('at'), str):
    return PRIVATE, set()
  at = page['at']
  if at in ('agents', 'projects'):
    return {'at': at}, set()
  key = FIELDS.get(at)
  if at == 'calendar':
    raw = {k: page[k] for k in ('day', 'entry_id') if k in page}
  elif at == 'comment_thread':
    raw = {k: page.get(k) for k in ('comment_thread_id', 'message_id')}
  elif key:
    raw = {key: page.get(key)}
  else:
    return PRIVATE, set()
  checked = _target(app, c, actor, dict(raw, kind=at))
  if not checked:
    return PRIVATE, set()
  out = dict(raw, at=at)
  if at == 'chat':
    ids = page.get('message_ids')
    if not isinstance(ids, list):
      ids = []
    ids = list(dict.fromkeys(mid for mid in ids[:20] if _id(mid)))
    hidden = app._hidden_quiet_ids(c, actor, ids) if actor['kind'] != 'owner' else set()
    out['message_ids'] = [mid for mid in ids if mid not in hidden and c.execute(
      'SELECT 1 FROM messages WHERE conversation_id=? AND id=? AND comment_thread_id IS NULL',
      (raw['conversation_id'], mid)).fetchone()]
    if 'composer' in page:
      state = page['composer']
      out['composer'] = state if state in ('empty', 'agent_draft') else 'in_use'
  return out, checked[1]


@dataclass
class Command:
  action: str
  target: object
  deadline: float
  id: str = field(default_factory=_nonce)
  done: threading.Event = field(default_factory=threading.Event)
  claimed: bool = False
  binding: dict = field(default_factory=dict)
  revision: int = None
  result: dict = field(default_factory=lambda: {'status': 'unknown'})


@dataclass
class ScreenSession:
  auth: str
  tab: str
  agent: int
  until: float
  id: str = field(default_factory=_nonce)
  shows: deque = field(default_factory=deque)
  command: object = None
  full: access.Grant = None


class Screen(access.FullAccess):
  def __init__(self, app):
    self.app = app
    self.active = self.pending = None
    self.cooldown = {}
    self.seq = 0
    self.pokes = deque(maxlen=64)
    self.boot = _nonce()
    self.contributions = {}
    # A crash can leave a start without a stop. Never restore a grant on startup.
    with app.db.tx() as c:
      for r in c.execute("SELECT principal_id,session_ref FROM screen_access_audit "
                         "WHERE created_at>? AND event_kind IN ('start','stop') "
                         "GROUP BY principal_id,session_ref HAVING sum(event_kind='stop')=0",
                         (app.now() - access.RETENTION,)).fetchall():
        access.audit(c, app.now(), r[0], 'stop', r[1], reason='restart')

  @contextmanager
  def _locked(self):
    # Serialize checks with logout, revocation and ACL edits. Never hold the
    # database lock while waking SSE readers or waiting for a browser.
    before = self.seq
    try:
      with self.app.db.lock:
        c = self.app.db.conn
        now = self.app.now()
        self._expire(c, now)
        yield c, now
    finally:
      if self.seq != before:
        self.app.events.notify_sessions()

  def _poke(self, event='screen_session', auth=None, **data):
    self.pokes.append((self.seq + 1, auth, event, data))
    self.seq += 1

  def since(self, seq, auth):
    with self.app.db.lock:
      return self.seq, [(name, data) for n, scope, name, data in self.pokes
                        if n > seq and scope in (None, auth)]

  def _finish(self, result=None):
    cmd = self.active.command
    if cmd:
      self.active.command = None
      if result is not None:
        cmd.result = result
      s = self.active
      if s.full:
        access.audit(self.app.db.conn, self.app.now(), s.agent, cmd.action, s.full.ref,
                     s.full.cid if cmd.action in access.COMPOSER else None, cmd.revision, cmd.result['status'])
      cmd.done.set()

  def _end(self, reason='owner'):
    s = self.active
    self._finish()
    self.active = None
    if s.full:
      access.audit(self.app.db.conn, self.app.now(), s.agent, 'stop', s.full.ref, reason=reason)
    self._poke()

  @staticmethod
  def _valid(c, auth, now):
    return c.execute("SELECT 1 FROM web_sessions s JOIN users u ON u.id=s.user_id "
                     "JOIN principals p ON p.id=u.principal_id WHERE s.id_hash=? AND s.expires_at>? "
                     "AND u.status='active' AND p.kind='owner' AND p.status='admitted'", (auth, now)).fetchone()

  def _expire(self, c, now):
    if self.pending:
      pid, _, until = self.pending
      if until <= now or not _actor(self.app, c, pid):
        if until <= now:
          self.cooldown[pid] = ('timed_out', until + 600)
        self.pending = None
        self._poke()
    s = self.active
    if s:
      if now >= s.until:
        return self._end('expired')
      if not self._valid(c, s.auth, now) or not _actor(self.app, c, s.agent):
        return self._end('revoked')
      if s.full:
        if now >= s.full.idle_until:
          return self._end('idle')
        if access.credential(c, s.agent, now) != s.full.credential:
          return self._end('revoked')
        if s.full.cid and not drafts.live_writable(self.app, c, s.agent, s.full.cid):
          self._disarm(s, 'membership')
      if s.command and s.command.deadline <= now:
        self._finish()

  def logout(self, auth):
    with self._locked():
      if self.active and self.active.auth == auth:
        self._end('logout')
      self.contributions = {k: v for k, v in self.contributions.items() if v.auth != auth}

  def invalidate(self, pid=None):
    """After an agent loses access, or the Owner resets credentials, wake waiters immediately."""
    with self._locked():
      if self.pending and (pid is None or self.pending[0] == pid):
        self.pending = None
        self._poke()
      if self.active and (pid is None or self.active.agent == pid):
        self._end('revoked')
      if pid is None:
        self.contributions.clear()

  def proposal(self, pid, cid, draft_id, version):
    if self.active:
      with self._locked():
        s = self.active
        if s and s.agent == pid and not s.full:
          self._poke('screen_session', s.auth, tab_id=s.tab, session_id=s.id, conversation_id=cid,
                     draft_id=draft_id, version=version)

  def _ask(self, pid, now):
    if self.active and self.active.agent == pid:
      return {'status': 'allowed'}
    status, until = self.cooldown.get(pid, (None, 0))
    if now < until:
      return {'status': status}
    if self.active or self.pending and self.pending[0] != pid:
      return {'status': 'busy'}
    if not self.pending:
      self.pending = (pid, _nonce(), now + ASK_TTL)
      self._poke('screen_ask')
    return {'status': 'pending'}

  def tool(self, principal, args):
    with self._locked() as (c, now):
      read_scope.check_mcp_credential(self.app, principal)
      actor = _actor(self.app, c, principal['id'])
      if not actor:
        raise ApiError(403, 'forbidden', 'Screen access denied.')
      action = args.get('action')
      if (not isinstance(action, str) or action not in _ACTION_FIELDS or
          set(args) != {'action', *_ACTION_FIELDS[action]} and
          not (action == 'composer_read' and set(args) == {'action'})):
        raise ApiError(422, 'invalid_params', 'Expected a typed screen action and its exact fields.')
      if action == 'ask':
        return self._ask(actor['id'], now)
      s = self.active
      if not s or s.agent != actor['id']:
        return {'status': 'inactive'}
      if s.full and s.full.paused:
        return {'status': 'paused'}
      if s.command:
        return {'status': 'busy'}
      raw = args['target'] if 'target' in args else {k: args[k] for k in _ACTION_FIELDS[action] if k in args}
      if action in access.COMPOSER:
        denied = self._prepare(c, s, action, raw)
        if denied:
          if s.full:
            access.audit(c, now, s.agent, action, s.full.ref, s.full.cid, outcome=denied)
          return {'status': denied}
      elif action != 'look':
        while s.shows and now - s.shows[0] >= 60:
          s.shows.popleft()
        if len(s.shows) >= 20 or s.shows and now - s.shows[-1] < 1:
          raise ApiError(429, 'rate_limited', 'Wait before showing another page.')
        checked = _command(self.app, c, actor, action, raw)
        if not checked:
          return {'status': 'unavailable'}
        if action == 'find':
          raw = checked[0]
        elif action == 'show' and raw['kind'] == 'comment_thread':
          # Pin both IDs so a replacement thread cannot take over a pending show.
          raw = dict(raw, comment_thread_id=checked[0]['comment_thread_id'], message_id=checked[0]['message_id'])
        if s.full and action in ('show', 'find'):
          self._disarm(s, 'navigation')
        s.shows.append(now)
      epoch = s.full.epoch if s.full else None
      cmd = s.command = Command(action, raw, min(s.until, now + COMMAND_TTL))
      self._poke('screen_cmd', s.auth, tab_id=s.tab, command_id=cmd.id)
    cmd.done.wait(max(0, min(COMMAND_TTL, cmd.deadline - self.app.now())))
    with self._locked() as (c, now):
      if self.active is s and s.command is cmd:
        self._finish()
      if self.active is not s:
        return {'status': 'unknown'}
      read_scope.check_mcp_credential(self.app, principal)
      if action in access.COMPOSER and cmd.result['status'] == 'ok' and (
          s.full.paused or s.full.epoch != epoch or s.full.cid != raw['conversation_id']):
        return {'status': 'changed'}
      if not cmd.result.get('page'):
        return cmd.result
      actor = _actor(self.app, c, s.agent)
      page, unjoined = _page(self.app, c, actor, cmd.result['page'])
      # A control may land on a different page. Audit each chat once, at disclosure.
      if action != 'look':
        checked = _command(self.app, c, actor, action, cmd.target, cmd.binding)
        if not checked:
          return {'status': 'unavailable'}
        unjoined.update(checked[1])
      if unjoined:
        self.app.note_mcp_read_all(actor['id'], unjoined, 'screen')
      return page if action == 'look' else {'status': 'ok', 'page': page}

  def _status(self, c, now, auth, tab):
    out = {'boot': self.boot, 'now': now}
    if self.pending:
      pid, key, until = self.pending
      out['ask'] = {'id': key, 'agent': _person(_actor(self.app, c, pid)), 'until': until}
    s = self.active
    if s and (auth, tab) == (s.auth, s.tab):
      out['session'] = {'id': s.id, 'agent': _person(_actor(self.app, c, s.agent)), 'until': s.until,
                        'scope': 'look_and_show'}
      if s.full:
        out['session'].update(s.full.public())
      if s.command and not s.command.claimed:
        out['command_id'] = s.command.id
        if s.full:
          out['command_action'] = s.command.action
    return out

  def browser(self, auth, op, data):
    tab = data.get('tab_id')
    if not isinstance(tab, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{16,96}', tab):
      raise ApiError(422, 'invalid_tab', 'This tab needs a valid ID.')
    with self._locked() as (c, now):
      if not self._valid(c, auth, now):
        raise ApiError(401, 'login_required', 'Please sign in.')
      s = self.active
      if op == 'status':
        # A reloaded document may inherit sessionStorage and its tab id. It must
        # never recover the in-memory capability from the discovery endpoint.
        if s and s.full and (s.auth, s.tab) == (auth, tab) and data.get('session_id') != s.id:
          self._end('reload')
        return self._status(c, now, auth, tab)
      if op in ('start', 'allow', 'decline'):
        full = op == 'start' and data.get('mode') == 'full'
        if not full and data.get('mode', 'limited') != 'limited':
          raise ApiError(422, 'invalid_mode', 'Only the Owner can start Full Access directly.')
        if op == 'start':
          pid = data.get('agent_id')
          if not (_actor(self.app, c, pid) and is_senator(self.app._principal(c, pid))):
            raise ApiError(403, 'forbidden', 'Choose an admitted Senator or Consul.')
        else:
          if not self.pending or data.get('request_id') != self.pending[1]:
            raise ApiError(409, 'stale_request', 'The request has ended.')
          pid = self.pending[0]
        if full:
          key = access.credential(c, pid, now)
          if not key:
            raise ApiError(403, 'forbidden', 'Choose an eligible Senator with an active credential.')
        self.pending = None
        if op == 'decline':
          self.cooldown[pid] = ('declined', now + 3600)
        else:
          if s:
            self._end('replaced')
          self.cooldown.pop(pid, None)
          if full:
            grant = access.Grant(key, now + access.IDLE)
            access.audit(c, now, pid, 'start', grant.ref)
            self.active = ScreenSession(auth, tab, pid, now + access.LIFETIME, full=grant)
          else:
            self.active = ScreenSession(auth, tab, pid, now + GRANT_TTL)
        self._poke()
        return self._status(c, now, auth, tab)
      if not s or (auth, tab, data.get('session_id')) != (s.auth, s.tab, s.id):
        raise ApiError(409, 'stale_session', 'Session ended.')
      if op in ('activity', 'pause', 'resume', 'share', 'unshare'):
        return self._control(c, now, s, op, data)
      if op == 'stop':
        reason = data.get('reason')
        self._end(reason if reason in ('closed','reload','ownership_lost') else 'owner')
        return {'stopped': True}
      if op == 'extend':
        if s.full:
          raise ApiError(409, 'fixed_lease', 'Start a new session after this one ends.')
        if s.until - now > 120:
          raise ApiError(409, 'too_early', 'Extend in the last two minutes.')
        s.until = now + GRANT_TTL
        self._poke()
        return self._status(c, now, auth, tab)
      cmd = s.command
      if not cmd or cmd.id != data.get('command_id') or cmd.claimed != (op == 'ack'):
        raise ApiError(409, 'stale_command', 'Command unavailable.')
      if cmd.action in access.COMPOSER:
        return self._composer(c, now, s, cmd, op, data)
      actor = _actor(self.app, c, s.agent)
      target = None
      if cmd.action != 'look':
        checked = _command(self.app, c, actor, cmd.action, cmd.target, data if op == 'claim' else cmd.binding)
        if checked:
          target = checked[0]
          if op == 'claim' and cmd.action in ('arrange', 'find'):
            # Pin only authorized IDs. An ack cannot change the scope of a relative control.
            cmd.binding = {k: target[k] for k in ('conversation_id', 'comment_thread_id') if k in target}
      if cmd.action != 'look' and not target:
        self._finish({'status': 'unavailable'})
        raise ApiError(409, 'stale_command', 'Command unavailable.')
      if op == 'claim':
        cmd.claimed = True
        return {'action': cmd.action, 'target': target,
                'remaining_ms': int(1000 * (cmd.deadline - now))}
      status = data.get('status')
      if status not in ('ok', 'asleep', 'busy', 'unavailable', 'unknown'):
        raise ApiError(422, 'invalid_status', 'Invalid result.')
      result = {'status': status}
      if status == 'ok':
        # Both search surfaces are private, even if a stale tab reports the underlying chat.
        result['page'] = PRIVATE if cmd.action == 'find' else _page(self.app, c, actor, data.get('page'))[0]
        if cmd.action in ('point', 'arrange') and result['page']['at'] == 'chat':
          result['page'].pop('composer', None)
      self._finish(result)
      if s.full:
        page = result.get('page', {})
        if status == 'asleep' or page.get('at') == 'private':
          self._control(c, now, s, 'pause', {'reason': 'hidden' if status == 'asleep' else 'private'})
        elif page and (page.get('at') != 'chat' or page.get('conversation_id') != s.full.cid):
          self._disarm(s, 'navigation')
      return {'acknowledged': True}
