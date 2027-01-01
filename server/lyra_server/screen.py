"""One Owner-approved window. Only an opt-in lease survives a restart."""
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
import re
import secrets
import threading
import unicodedata

from . import drafts, read_scope, screen_access as access, screen_ops as ops
from . import screen_capture, screen_interact as interact, screen_picture as pictures, screen_run as runs
from . import screen_scene as scene
from .db import loads
from .events import ApiError
from .registry import is_senator
from .security import token_hash

ASK_TTL = 60
LIVE_ASK_TTL = 900
DECLINE_TTL = 3600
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
  run: runs.Run = None
  shot: pictures.Shot = None
  interrupted: bool = False
  revision: int = None
  result: dict = field(default_factory=lambda: {'status': 'unknown'})

  @property
  def interruptible(self):
    return self.run is not None or self.action in access.COMPOSER


@dataclass(frozen=True)
class PendingRequest:
  pid: int
  id: str
  until: float
  reason: str
  agent: dict


@dataclass
class Lease:
  """Only the grant and its binding survive. A new document invalidates all pending work."""
  binding: str
  granted: float
  activity: float
  epoch: int = 1
  restarting: bool = False
  must_reobserve: bool = False
  interactions: bool = False
  question: tuple = None
  receipts: OrderedDict = field(default_factory=OrderedDict)
  retired: deque = field(default_factory=lambda: deque(maxlen=32))


def _load_key(data):
  load = data.get('load_id')
  if load is None:
    return ''
  if not isinstance(load, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', load):
    raise ApiError(422, 'invalid_load', 'Use a new page identifier on each load.')
  return token_hash(load)


def _credential(c, pid, now):
  return c.execute("SELECT id FROM credentials WHERE principal_id=? AND status='active' "
                   "AND (expires_at IS NULL OR expires_at>?)", (pid, now)).fetchone()


@dataclass
class ScreenSession:
  auth: str
  tab: str
  agent: int
  until: float
  id: str = field(default_factory=_nonce)
  shows: deque = field(default_factory=deque)
  shots: deque = field(default_factory=deque)
  pictures: bool = False    # the Owner allowed them with this grant
  command: object = None
  full: access.Grant = None
  lease: Lease = None
  limited_cap: float = None


class Screen(access.FullAccess, screen_capture.Capture, pictures.Pictures):
  def __init__(self, app):
    self.app = app
    self.active = self.pending = None
    self.cooldown = {}
    self.seq = 0
    self.pokes = deque(maxlen=64)
    self.boot = _nonce()
    self.contributions = {}
    self.crops = {}
    self.enabled = getattr(app.settings, 'screen_control_v2', False)
    self.loads = OrderedDict()
    # A crash can leave a start without a stop. Exclude only the revalidated lease.
    with app.db.tx() as c:
      self._restore(c, app.now())
      if not self.active:
        c.execute("DELETE FROM meta WHERE key GLOB 'screen_run:*'")
      c.execute("DELETE FROM meta WHERE key GLOB 'screen_picture:*' AND key!=?",
                (pictures.consent(self.active.id if self.active else ''),))
      for r in c.execute("SELECT principal_id,session_ref FROM screen_access_audit "
                         "WHERE created_at>? AND event_kind IN ('start','stop') "
                         "GROUP BY principal_id,session_ref HAVING sum(event_kind='stop')=0",
                         (app.now() - access.RETENTION,)).fetchall():
        if self.active and self.active.full.ref == r[1] and self.active.agent == r[0]:
          continue
        access.audit(c, app.now(), r[0], 'stop', r[1], reason='restart')

  def _restore(self, c, now):
    row = c.execute('SELECT * FROM screen_leases WHERE slot=1').fetchone()
    if not row:
      return
    if not self.enabled:
      # A rollback of the switch must not leave a grant that can come back later.
      c.execute('DELETE FROM screen_leases')
      return
    lease = Lease(row['binding_hash'], row['granted_at'], row['last_owner_activity_at'],
                  row['grant_epoch'], restarting=True, must_reobserve=True)
    # A new document (or new server) cannot silently expand an older grant.
    lease.interactions = bool(c.execute(
      "SELECT 1 FROM screen_access_audit WHERE session_ref=? AND principal_id=? "
      "AND event_kind='start' AND reason=?", (row['session_ref'], row['agent_id'], interact.CONSENT)).fetchone())
    grant = access.Grant(row['credential_id'], min(row['expires_at'], lease.activity + ops.IDLE),
                         ref=row['session_ref'])
    # Reattached writers must advance past the last credited revision, even after a restart.
    last = c.execute("SELECT max(revision) FROM screen_access_audit WHERE session_ref=? AND event_kind!='run'",
                     (grant.ref,)).fetchone()[0]
    if last is not None:
      grant.rev = last
    self.active = ScreenSession(row['auth_hash'], row['tab_id'], row['agent_id'], row['expires_at'],
                                id=grant.ref, full=grant, lease=lease)
    self.active.pictures = bool(c.execute('SELECT 1 FROM meta WHERE key=?', (pictures.consent(grant.ref),)).fetchone())
    self._expire(c, now)

  def _persist(self, c, s):
    lease = s.lease
    c.execute("""INSERT INTO screen_leases(slot,agent_id,credential_id,auth_hash,tab_id,binding_hash,
                 session_ref,grant_epoch,granted_at,expires_at,last_owner_activity_at)
                 VALUES(1,?,?,?,?,?,?,?,?,?,?)
                 ON CONFLICT(slot) DO UPDATE SET binding_hash=excluded.binding_hash,
                   grant_epoch=excluded.grant_epoch, last_owner_activity_at=excluded.last_owner_activity_at
                 WHERE session_ref=excluded.session_ref""",
              (s.agent, s.full.credential, s.auth, s.tab, lease.binding, s.full.ref, lease.epoch,
               lease.granted, s.until, lease.activity))

  def _new_lease(self, c, now, auth, tab, pid, data):
    duration = data.get('duration_sec', GRANT_TTL)
    if type(duration) is not int or duration not in ops.DURATIONS:
      raise ApiError(422, 'invalid_duration', 'Choose 15, 30, 60 or 120 minutes.')
    key = _credential(c, pid, now)
    if not key or not is_senator(_actor(self.app, c, pid)):
      raise ApiError(403, 'forbidden', 'Choose an admitted Senator or Consul with an active credential.')
    version = data.get('interaction_version', 0)
    if type(version) is not int or version not in (0, interact.VERSION):
      raise ApiError(422, 'invalid_version', 'Unknown interaction consent version.')
    binding = _load_key(data) or self.loads.get((auth, tab), '')
    grant = access.Grant(key[0], now + ops.IDLE)
    # Only a page with the words about pictures on its card says so.
    return ScreenSession(auth, tab, pid, now + duration, id=grant.ref, full=grant,
                         lease=Lease(binding, now, now, interactions=version == interact.VERSION),
                         pictures=data.get('pictures') is True)

  def _decision_target(self, c, op, data):
    if op == 'start':
      pid = data.get('agent_id')
      actor = _actor(self.app, c, pid)
      if not actor or not is_senator(actor):
        raise ApiError(403, 'forbidden', 'Choose an admitted Senator or Consul.')
      return pid
    if not self.pending or data.get('request_id') != self.pending.id:
      raise ApiError(409, 'stale_request', 'The request has ended.')
    return self.pending.pid

  @staticmethod
  def _allowed_notice(session, tab_kind):
    # The tab hint is descriptive only. Never forward request text, a tab ID
    # or any other free-form input in a message attributed to the Owner.
    if tab_kind not in ('desktop', 'phone', 'tablet', 'mobile', 'pwa'):
      tab_kind = 'browser'
    scope = 'scope=look_and_show'
    if session.lease:
      scope = f'scope=unified lease_id={session.id} must_reobserve=false'
    return (f'Lyra screen control allowed by the Owner. {scope} until={session.until} tab_kind={tab_kind}. '
            'Use screen look first. Only the Owner can send.')

  def _decide_live(self, auth, tab, op, data):
    queued = False
    with self._locked() as (c, now):
      owner = self._valid(c, auth, now)
      if not owner:
        raise ApiError(401, 'login_required', 'Please sign in.')
      mode = data.get('mode', 'limited')
      if mode not in ('limited', 'unified'):
        raise ApiError(422, 'invalid_mode', 'Choose a supported screen mode.')
      pid = self._decision_target(c, op, data)
      old = self.active
      declined = op == 'decline'
      if declined:
        until = now + DECLINE_TTL
      elif mode == 'unified':
        grant = self._new_lease(c, now, auth, tab, pid, data)
      else:
        # Old tabs cannot send activity pulses. Keep going can renew up to the cap.
        grant = ScreenSession(auth, tab, pid, now + ops.IDLE, limited_cap=now + max(ops.DURATIONS))

      # Only the signed-in Owner's action can queue these private notices.
      # Commit the decision and its deliveries together, then publish in memory.
      with self.app.db.tx():
        sender = self.app._principal(c, owner['id'])

        def notify(recipient, body):
          nonlocal queued
          self.app._queue_screen_notice(c, sender, to=recipient, body=body, now=now)
          queued = True

        if declined:
          access.audit(c, now, pid, 'decline')
          notify(pid, 'Lyra screen control declined by the Owner. Wait one hour before asking again. '
                      f'cooldown_until={until}')
        else:
          if old:
            self._record_end(c, now, old, 'replaced')
          if grant.lease:
            if old:
              access.audit(c, now, pid, 'handover', grant.full.ref)
            self._persist(c, grant)
            if grant.pictures:
              c.execute("INSERT INTO meta(key,value) VALUES(?,'1')", (pictures.consent(grant.id),))
            if 'duration_sec' in data:
              c.execute("INSERT INTO meta(key,value) VALUES('screen_default_duration',?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(data['duration_sec']),))
            access.audit(c, now, pid, 'start', grant.full.ref,
                         reason=interact.CONSENT if grant.lease.interactions else '')
          if self.pending and self.pending.pid == pid:
            notify(pid, self._allowed_notice(grant, data.get('tab_kind')))
          if old and old.agent != pid:
            notify(old.agent, 'Lyra screen control ended. The Owner handed over this window. No reply needed.')

      if declined:
        self.cooldown[pid] = ('declined', until)
      else:
        if old:
          self._release_command(old)
          self._drop_placement_hints(old)
          self.crops.clear()
        self.active = grant
        self.cooldown.pop(pid, None)
      self.pending = None
      self._poke()
      result = self._status(c, now, auth, tab)
    if queued:
      self.app.delivery_cv_notify()
    return result

  def _page_status(self, c, now, auth, tab, data):
    s = self.active
    if not self.enabled:
      # A legacy Full Access tab must never recover its in-memory capability.
      if s and s.full and (s.auth, s.tab) == (auth, tab) and data.get('session_id') != s.id:
        self._end('reload')
      return self._status(c, now, auth, tab)
    key = _load_key(data)
    if s and s.lease and (s.auth, s.tab) == (auth, tab):
      lease = s.lease
      if not key or key in lease.retired:
        return self._status(c, now, auth, tab, hide_session=True)
      if lease.restarting or key != lease.binding:
        # A dropped pagehide packet cannot strand the lease. Only a signed-in
        # Owner on the bound tab can announce the next document.
        if lease.binding and key != lease.binding:
          lease.retired.append(lease.binding)
        if lease.restarting or lease.binding:
          self._finish()
          self._drop_placement_hints(s)
          s.full.clear_snapshot()
          self.crops.clear()
          lease.question = None
          lease.epoch += 1
          lease.must_reobserve = True
          access.audit(c, now, s.agent, 'attach', s.full.ref)
        lease.binding = key
        lease.restarting = False
        self._persist(c, s)
        self._poke()
    if key:
      # Bind a subsequent Allow even when only GET carries the load identifier.
      self.loads[(auth, tab)] = key
      self.loads.move_to_end((auth, tab))
      if len(self.loads) > 64:
        self.loads.popitem(last=False)
    return self._status(c, now, auth, tab)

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

  @staticmethod
  def _record_command(c, now, s):
    cmd = s.command
    if cmd and s.full:
      access.audit(c, now, s.agent, cmd.action, s.full.ref,
                   s.full.cid if cmd.action in access.COMPOSER else None, cmd.revision, cmd.result['status'],
                   reason=cmd.result.get('blocked_reason', 'picture' if cmd.shot and cmd.shot.image else ''))

  @staticmethod
  def _release_command(s):
    if s.command:
      cmd, s.command = s.command, None
      cmd.done.set()

  def _finish(self, result=None):
    s = self.active
    if s.command:
      if result is not None:
        s.command.result = result
      cmd = s.command
      if cmd.run:
        if result is None:
          s.lease.must_reobserve = True
          s.lease.question = None
          s.full.clear_snapshot()
          self._drop_placement_hints(s)
          self._poke()
        if cmd.action in access.COMPOSER or result is None:
          cmd.run.record(cmd.result['status'], cmd.result.get('blocked_reason'))
        cmd.result.update(runs.receipt(s, cmd.run, cmd.result['status']))
      self._record_command(self.app.db.conn, self.app.now(), s)
      self._release_command(s)

  def _record_end(self, c, now, s, reason):
    self._record_command(c, now, s)
    if s.lease:
      c.execute("DELETE FROM meta WHERE key GLOB ?", (f'screen_run:{s.id}:*',))
      c.execute('DELETE FROM meta WHERE key=?', (pictures.consent(s.id),))
      c.execute('DELETE FROM screen_leases WHERE session_ref=?', (s.full.ref,))
    if s.full:
      access.audit(c, now, s.agent, 'stop', s.full.ref, reason=reason)

  def _end(self, reason='owner'):
    s = self.active
    self._record_end(self.app.db.conn, self.app.now(), s, reason)
    self._release_command(s)
    self.active = None
    self.crops.clear()
    if s.lease:
      self._drop_placement_hints(s)
    self._poke()

  @staticmethod
  def _valid(c, auth, now):
    return c.execute("SELECT p.id FROM web_sessions s JOIN users u ON u.id=s.user_id "
                     "JOIN principals p ON p.id=u.principal_id WHERE s.id_hash=? AND s.expires_at>? "
                     "AND u.status='active' AND p.kind='owner' AND p.status='admitted'", (auth, now)).fetchone()

  def _expire(self, c, now):
    if self.crops:
      self._prune_crops(now)
    if self.pending:
      pid, until = self.pending.pid, self.pending.until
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
        if s.lease:
          key = _credential(c, s.agent, now)
          if not key or key[0] != s.full.credential or not c.execute(
              'SELECT 1 FROM screen_leases WHERE session_ref=? AND grant_epoch=?',
              (s.full.ref, s.lease.epoch)).fetchone():
            return self._end('revoked')
        elif access.credential(c, s.agent, now) != s.full.credential:
          return self._end('revoked')
        if s.full.cid and not (s.lease and s.command and s.command.action in access.COMPOSER) and \
            not drafts.live_writable(self.app, c, s.agent, s.full.cid):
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
      if self.pending and (pid is None or self.pending.pid == pid):
        self.pending = None
        self._poke()
      if self.active and (pid is None or self.active.agent == pid):
        self._end('revoked')
      if pid is None:
        self.contributions.clear()

  def _drop_placement_hints(self, s):
    # Lagging SSE readers must not pick up a placement from a retired document.
    self.pokes = deque((p for p in self.pokes
                        if 'draft_id' not in p[3] or p[3].get('session_id') != s.id),
                       maxlen=self.pokes.maxlen)

  def placement_key(self, pid):
    """Capture the eligible session and document under the database lock."""
    s = self.active
    if not s or s.agent != pid:
      return None
    if s.lease:
      if s.lease.must_reobserve or s.lease.restarting or not s.lease.binding:
        return None
      return s.id, s.lease.epoch
    if not s.full:
      return s.id, None  # Legacy Limited Mode.

  def proposal(self, pid, cid, draft_id, version, placement):
    with self._locked():
      if not placement or placement != self.placement_key(pid):
        return
      s = self.active
      hint = dict(tab_id=s.tab, session_id=s.id, conversation_id=cid, draft_id=draft_id, version=version)
      if s.lease:
        hint['grant_epoch'] = s.lease.epoch
      self._poke('screen_session', s.auth, **hint)

  def _gate(self, pid, name, now):
    """Discovery and dispatch share this snapshot under the same DB lock.
    Specific IDs, CAS and page state are always checked again at claim and ACK.
    """
    op = ops.OPS[name]
    s = self.active if self.active and self.active.agent == pid else None
    available = self.enabled or op.legacy
    granted = name in ('ask', 'discover') or bool(s)
    if self.enabled and s and not s.lease and name not in ('discover', 'ask', 'look', 'show', 'stop'):
      granted = False
    needs_consent = name in ops.INTERACTIVE and s and s.lease and not s.lease.interactions
    if needs_consent:
      granted = False
    if name == 'stop' and self.pending and self.pending.pid == pid:
      granted = True
    if self.enabled and op.composer and s and not s.full:
      granted = False

    def state(reason=None, clears=None, fix=None):
      result = dict(available=available, granted=granted, usable_now=not reason,
                    blocked_reason=reason, clears=clears)
      if fix:
        result['fix_step'] = fix
      return result

    if not available:
      return state('disabled', 'owner')
    if name == 'discover':
      return state()
    if name == 'ask':
      if not s:
        reason, until = self.cooldown.get(pid, (None, 0))
        if now < until:
          return state(reason, 'wait')
        if (self.active and not self.enabled) or self.pending and self.pending.pid != pid:
          return state('request_pending', 'wait')
      return state()
    if not granted:
      if needs_consent:
        return state('consent_required', 'owner')
      if s:
        return state('limited', 'owner')
      if self.pending and self.pending.pid == pid:
        return state('awaiting_owner', 'owner')
      return state('inactive', 'agent', 'ask')
    if name == 'stop':
      return state()
    if s.lease:
      if s.lease.restarting or not s.lease.binding:
        return state('reconnecting', 'wait')
    if s.full and not s.lease and s.full.paused:
      return state('paused', 'owner')
    if s.command:
      return state('command_pending', 'wait')
    if s.lease and s.lease.must_reobserve and name != 'look':
      return state('must_reobserve', 'agent', 'look')
    if s.lease and name == 'composer_edit' and not s.full.snapshot:
      return state('read_required', 'agent', 'composer_read')
    if op.control or name == 'run':
      while s.shows and now - s.shows[0] >= ops.WINDOW:
        s.shows.popleft()
      if len(s.shows) >= ops.RATE or s.shows and now - s.shows[-1] < 1:
        return state('rate_limited', 'wait')
    return state()

  @staticmethod
  def _denied(s, reason, legacy='unavailable'):
    if not s.lease:
      return {'status': legacy}
    return dict(ops.blocked(reason), status='blocked', available=True, granted=True)

  def _discover(self, pid, now, op, reply=None):
    s = self.active if self.active and self.active.agent == pid else None
    state = 'active' if s else 'pending' if self.pending and self.pending.pid == pid else 'inactive'
    out = dict(state=state, operations={}, limits=dict(duration_sec=list(ops.DURATIONS),
               default_sec=GRANT_TTL, idle_sec=ops.IDLE, controls_per_minute=ops.RATE, steps=ops.MAX_STEPS,
               run_sec=ops.RUN_TTL, elements=scene.MAX_ELEMENTS))
    if self.enabled:
      out['limits']['picture'] = dict(pictures.LIMITS)
    if s:
      out['window'] = dict(scope='unified' if s.lease else 'look_and_show', until=s.until,
                           must_reobserve=bool(s.lease and s.lease.must_reobserve))
      if s.lease:
        out['window'].update(grant_epoch=s.lease.epoch, idle_until=s.full.idle_until, pictures=s.pictures,
                             interaction_version=int(s.lease.interactions))
    # Only concrete page operations go over the wire. 'run' illustrates go,
    # which the page implements as show. Owner approval and Stop stay local.
    requested = {}
    for name in [op] if op else ops.OPS:
      info = self._gate(pid, name, now)
      if op:
        info.update(ops.describe(name))
      else:
        info['example'] = dict(action=name, **ops.OPS[name].example)
      out['operations'][name] = info
      if (s and s.lease and info['usable_now'] and
          (name in ('look', 'run') or name in ops.RUN_OPS)):
        requested[name] = 'show' if name in ('go', 'run') else name
    if requested and reply is None:
      return 'discover', list(dict.fromkeys(requested.values()))
    for name, page_op in requested.items():
      reason = reply.get('ops', {}).get(page_op, reply.get('blocked_reason', 'unavailable'))
      if reason:
        out['operations'][name].update(ops.blocked(reason))
    if reply and reply.get('step_ack') is False:
      # Pre-Stage 3 pages iterate only the initial claim. Preserve their
      # operation catalog while keeping every unsupported reason inspectable.
      out['limits']['steps'] = 1
      if not op:
        unsupported = {k: out['operations'].pop(k) for k in ops.PRESENT
                       if out['operations'][k]['blocked_reason'] == 'unsupported'}
        if unsupported:
          out['unsupported_operations'] = unsupported
    return out

  def _dispatch(self, actor, args, c, now):
    pid = actor['id']
    name, fields = ops.parse(args, self.enabled)
    if name == 'discover':
      return self._discover(pid, now, fields.get('op'))
    batch = name == 'run'
    if batch and self.active and self.active.agent == pid and self.active.lease:
      previous = runs.replay(c, self.active, fields)
      if previous:
        return previous
    gate = self._gate(pid, args['action'], now)
    if args['action'] == 'run' and gate['usable_now']:
      for step in fields['steps'] if batch else [{'op': name}]:
        gate = self._gate(pid, step['op'], now)
        if not gate['usable_now']:
          break
    if not gate['usable_now']:
      reason = gate['blocked_reason']
      if self.enabled:
        return dict(gate, status=reason)
      if reason == 'rate_limited':
        raise ApiError(429, 'rate_limited', 'Wait before showing another page.')
      if reason in ('command_pending', 'request_pending'):
        reason = 'busy'
      return {'status': reason}
    wanted = ops.picture(fields['steps'][-1] if batch else fields if name == 'look' else {})
    if wanted and wanted['format'] == 'image':
      reason = self._picture_gate(self.active, now)
      if reason:
        # Nothing has been done yet, so the same run_id can be used again.
        return dict(gate, status=reason, usable_now=False, blocked_reason=reason,
                    clears='owner' if reason == 'limited' else 'wait')
    if name == 'ask':
      reason = fields.get('reason', '')
      if not isinstance(reason, str) or len(reason) > 240 or any(unicodedata.category(ch)[0] == 'C' for ch in reason):
        raise ApiError(422, 'invalid_params', 'Use up to 240 plain text characters.')
      return self._ask(actor, now, reason.strip())
    if name == 'stop':
      if self.pending and self.pending.pid == pid:
        self.pending = None
        self._poke()
      if self.active and self.active.agent == pid:
        self._end('agent')
      return {'status': 'stopped'}
    if name in ops.PRESENT or name in ops.INTERACTIVE:
      return 'run', dict(run_id=_nonce(), steps=[dict(op=name, **fields)])
    return ('show' if name == 'go' else name), fields.get('target', fields)

  def _ask(self, actor, now, reason):
    pid = actor['id']
    if self.active and self.active.agent == pid:
      return {'status': 'allowed'}
    if not self.pending:
      agent = dict(_person(actor), role=actor['role']) if self.enabled else None
      ttl = LIVE_ASK_TTL if self.enabled else ASK_TTL
      self.pending = PendingRequest(pid, _nonce(), now + ttl, reason, agent)
      if self.enabled:
        access.audit(self.app.db.conn, now, pid, 'ask')
      self._poke('screen_ask')
    return {'status': 'pending'}

  def tool(self, principal, args):
    with self._locked() as (c, now):
      read_scope.check_mcp_credential(self.app, principal)
      actor = _actor(self.app, c, principal['id'])
      if not actor:
        raise ApiError(403, 'forbidden', 'Screen access denied.')
      if self.enabled and actor['kind'] != 'agent':
        raise ApiError(403, 'forbidden', 'A Senator or Consul credential is required.')
      decision = self._dispatch(actor, args, c, now)
      if isinstance(decision, dict):
        return decision
      action, raw = decision
      wanted = ops.picture(raw['steps'][-1] if action == 'run' else raw if action == 'look' else {})
      s = self.active
      grant_epoch = s.lease.epoch if s.lease else None
      run = None
      if action == 'run':
        # A standalone presentation also has a run ID for replay, but it does not name a drawing.
        run = runs.Run.prepare(self.app, c, actor, raw, standalone='steps' not in args)
        if not run:
          return self._denied(s, 'unavailable')
        if run.current[0] in access.COMPOSER:
          action, raw = run.current
          if 'expected_rev' in raw:
            raw['rev'] = raw.pop('expected_rev')
      if action in access.COMPOSER:
        denied = self._prepare(c, s, action, raw)
        if denied:
          if s.full:
            access.audit(c, now, s.agent, action, s.full.ref, s.full.cid, outcome=denied)
          return self._denied(s, 'target_changed', denied)
      elif action not in ('look', 'discover', 'run'):
        checked = _command(self.app, c, actor, action, raw)
        if not checked or self.enabled and not scene.safe_target(self.app, c, actor, checked[0]):
          return self._denied(s, 'unavailable')
        if action == 'find':
          raw = checked[0]
        elif action == 'show' and raw['kind'] == 'comment_thread':
          # Pin both IDs so a replacement thread cannot take over a pending show.
          raw = dict(raw, comment_thread_id=checked[0]['comment_thread_id'], message_id=checked[0]['message_id'])
        if s.full and action in ('show', 'find'):
          self._disarm(s, 'navigation')
        s.shows.append(now)
      epoch = s.full.epoch if s.full else None
      if run:
        c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (runs.key(s, run.id), '1'))
        s.lease.receipts[run.id] = (run.digest, dict(status='pending', run_id=run.id))
        s.shows.append(now)
      ttl = ops.RUN_TTL if run else COMMAND_TTL
      shot = self._wanted(s, now, wanted) if wanted else None
      if shot and not run:
        ttl = pictures.TTL
      cmd = s.command = Command(action, raw, min(s.until, now + ttl, s.full.idle_until if s.lease else s.until), run=run,
                                shot=shot)
      self._poke('screen_cmd', s.auth, tab_id=s.tab, command_id=cmd.id)
    cmd.done.wait(max(0, min(ttl, cmd.deadline - self.app.now())))
    with self._locked() as (c, now):
      if self.active is s and s.command is cmd:
        self._finish()
      if self.active is not s or s.lease and s.lease.epoch != grant_epoch:
        return {'status': 'unknown'}
      read_scope.check_mcp_credential(self.app, principal)
      if action == 'discover':
        return self._discover(actor['id'], now, args.get('op'), cmd.result)
      if action in access.COMPOSER and cmd.result['status'] == 'ok' and (
          s.full.paused or s.full.epoch != epoch or s.full.cid != raw['conversation_id'] or
          not drafts.live_writable(self.app, c, s.agent, s.full.cid)):
        return self._denied(s, 'target_changed', 'changed')
      if s.lease and action in access.COMPOSER and 'rev' in cmd.result:
        cmd.result['data_rev'] = cmd.result['rev']
      if run and 'scene' in cmd.result:
        page, unjoined = scene.project(self.app, c, _actor(self.app, c, s.agent), cmd.result['scene'])
        page, seen, more = self._deliver(c, s, cmd, page)
        if 'image_error' in seen and cmd.shot.format == 'image':
          return self._withheld(s, run, seen['image_error'])
        if unjoined | more:
          self.app.note_mcp_read_all(s.agent, unjoined | more, 'screen')
        return dict(cmd.result, scene=page, **seen)
      if not cmd.result.get('page'):
        return cmd.result
      actor = _actor(self.app, c, s.agent)
      project = scene.project if self.enabled else _page
      page, unjoined = project(self.app, c, actor, cmd.result['page'])
      # A control may land on a different page. Audit each chat once, at disclosure.
      if action != 'look':
        checked = _command(self.app, c, actor, action, cmd.target, cmd.binding)
        if not checked or self.enabled and not scene.safe_target(self.app, c, actor, checked[0]):
          return self._denied(s, 'unavailable')
        unjoined.update(checked[1])
      page, seen, more = self._deliver(c, s, cmd, page)
      if 'image_error' in seen and cmd.shot.format == 'image':
        return self._denied(s, seen['image_error'])
      unjoined |= more
      if unjoined:
        self.app.note_mcp_read_all(actor['id'], unjoined, 'screen')
      return dict(page, **seen) if action == 'look' else {'status': 'ok', 'page': page}

  def _interrupt(self, s):
    # Invalidate the grant's observation immediately, even while the tab is
    # finishing an instruction. An ACK can never revive the old snapshot.
    if not s.command.interrupted:
      s.command.interrupted = True
      s.lease.must_reobserve = True
      s.lease.question = None
      s.full.clear_snapshot()
      self._drop_placement_hints(s)
      access.audit(self.app.db.conn, self.app.now(), s.agent, 'interrupt', s.id)
      self._poke()

  def _halt(self, s, reason):
    cmd = s.command
    result = self._denied(s, reason)
    if cmd.run and cmd.run.current[0] == 'question_draft' and reason in ('stale', 'target_changed'):
      s.lease.question = None
      result['fix_step'] = 'question_draft'
    if reason == 'interrupted' and cmd.interruptible:
      self._interrupt(s)
      result['status'] = 'interrupted'
    # Solo composer receipts are recorded in _finish, including blocked ones.
    if cmd.action == 'run' and (cmd.run.sent or reason != 'interrupted'):
      cmd.run.record(result['status'], reason)
    self._finish(result)
    return dict(now=self.app.now(), next=False)

  def _advance(self, c, now, s, cmd, op, data, protected, image=None):
    # One round trip grants one instruction. No future step is ever buffered
    # by the page, even if the user interrupts in the middle of an animation.
    run = cmd.run
    out = dict(now=now, next=False)
    actor = _actor(self.app, c, s.agent)
    raw = data.get('page')
    if op == 'claim' and not isinstance(raw, dict) and data.get('step_ack') is not True:
      # An older tab cannot consume ACK continuations. Don't even issue
      # the first action, since a partial run could change the visible page.
      self._halt(s, 'unsupported')
      return dict(out, steps=[], command_id=cmd.id, deadline=cmd.deadline)
    page = PRIVATE if protected else scene.project(self.app, c, actor, raw)[0]
    # Only report a hot reload when the caller may still see this widget.
    # A protected or unauthorized surface gets the same generic refusal.
    if (not protected and page['at'] == 'private' and isinstance(raw, dict) and raw.get('at') == 'widget'
        and raw.get('protected') is False and _id(raw.get('message_id')) and 'frame' in raw
        and scene.widget(self.app, c, actor, raw['message_id'])):
      return self._halt(s, 'stale')
    context = {} if protected else runs.context(self.app, c, actor, data, page)
    if context is None:
      return self._halt(s, 'unavailable')
    if op == 'ack':
      if data.get('status') != 'ok':
        raise ApiError(422, 'invalid_status', 'Expected an ok or blocked result.')
      if protected and run.current[0] != 'look':
        return self._halt(s, 'protected')
      reason = run.confirm(self.app, c, actor, page, context, s.lease, data)
      if reason:
        return self._halt(s, reason)
      if run.current[0] == 'find':
        page = PRIVATE
      if run.n == len(run.steps) and self._take(c, s, cmd, page, data, image):
        return self._halt(s, cmd.shot.error)
      result = None
      if run.interaction:
        result = run.interaction.result(s.lease, data)
        if result is None:
          return self._halt(s, 'stale')
        run.interaction.audit(c, now, s, 'ok', result.get('rev'))
      run.record('ok', result=result)
    if run.n > len(run.steps):
      self._finish(dict(status='ok', scene=page))
      return out
    if protected and run.current[0] != 'look':
      return self._halt(s, 'protected')
    if run.current[0] in ('draw', 'widget_nav') and (not isinstance(raw, dict) or raw.get('protected') is not False):
      return self._halt(s, 'unavailable')
    reason = run.issue(self.app, c, actor, context, page, s.lease, data)
    if reason:
      return self._halt(s, reason)
    if run.interaction:
      run.interaction.audit(c, now, s, 'issued')
    if run.current[0] in ('show', 'find', 'key', 'window'):
      s.lease.question = None
      self._disarm(s, 'navigation')
    if cmd.shot and run.n == len(run.steps):
      run.sent['args'] = cmd.shot.args
    cmd.claimed = True
    return dict(now=now, command_id=cmd.id, run_id=run.id, deadline=cmd.deadline,
                next=True, steps=[run.sent])

  def _status(self, c, now, auth, tab, *, hide_session=False):
    out = {'boot': self.boot, 'now': now}
    if self.enabled:
      out['screen_control_v2'] = True
      out['interaction_version'] = interact.VERSION
      saved = c.execute("SELECT value FROM meta WHERE key='screen_default_duration'").fetchone()
      out['duration_sec'] = next((n for n in ops.DURATIONS if saved and str(n) == saved[0]), GRANT_TTL)
    if self.pending:
      req = self.pending
      agent = req.agent if self.enabled else _person(_actor(self.app, c, req.pid))
      out['ask'] = {'id': req.id, 'agent': agent, 'until': req.until}
      if self.enabled:
        out['ask'].update(reason=req.reason, handover=bool(self.active))
    s = self.active
    if s and not hide_session and (auth, tab) == (s.auth, s.tab):
      out['session'] = {'id': s.id, 'agent': _person(_actor(self.app, c, s.agent)), 'until': s.until,
                        'scope': 'look_and_show'}
      if s.lease:
        out['session'].update(scope='unified', grant_epoch=s.lease.epoch, must_reobserve=s.lease.must_reobserve,
                              idle_until=s.full.idle_until, session_ref=s.full.ref,
                              interaction_version=int(s.lease.interactions))
      elif s.full:
        out['session'].update(s.full.public())
      if s.command and not s.command.claimed:
        out['command_id'] = s.command.id
        if s.full:
          out['command_action'] = s.command.action
    elif s and s.lease:
      out['elsewhere'] = dict(session_id=s.id, agent=_person(_actor(self.app, c, s.agent)), until=s.until)
    return out

  def browser(self, auth, op, data, image=None):
    tab = data.get('tab_id')
    if not isinstance(tab, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{16,96}', tab):
      raise ApiError(422, 'invalid_tab', 'This tab needs a valid ID.')
    if self.enabled and op in ('start', 'allow', 'decline'):
      return self._decide_live(auth, tab, op, data)
    with self._locked() as (c, now):
      if not self._valid(c, auth, now):
        raise ApiError(401, 'login_required', 'Please sign in.')
      s = self.active
      if op == 'status':
        return self._page_status(c, now, auth, tab, data)
      if op in ('start', 'allow', 'decline'):
        full = op == 'start' and data.get('mode') == 'full'
        if not full and data.get('mode', 'limited') != 'limited':
          raise ApiError(422, 'invalid_mode', 'Only the Owner can start Full Access directly.')
        pid = self._decision_target(c, op, data)
        if full:
          key = access.credential(c, pid, now)
          if not key:
            raise ApiError(403, 'forbidden', 'Choose an eligible Senator with an active credential.')
        self.pending = None
        if op == 'decline':
          self.cooldown[pid] = ('declined', now + DECLINE_TTL)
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
      if s and s.lease and op == 'stop' and s.id == data.get('session_id'):
        # A session reference authorizes Stop only after Owner cookie and
        # origin validation, even from another device. It conveys no read right.
        self.pending = None  # Owner Stop also withdraws a pending handover.
        self._end()
        return dict(self._status(c, now, auth, tab), stopped=True)
      if not s or (auth, tab, data.get('session_id')) != (s.auth, s.tab, s.id):
        raise ApiError(409, 'stale_session', 'Session ended.')
      if s.lease:
        if s.lease.restarting or not s.lease.binding:
          raise ApiError(409, 'stale_session', 'Refresh this window first.')
        if op in ('claim', 'ack') or 'grant_epoch' in data:
          if type(data.get('grant_epoch')) is not int or data['grant_epoch'] != s.lease.epoch:
            raise ApiError(409, 'stale_session', 'Page load changed.')
        if op == 'activity':
          if data.get('interrupt') is True and s.command and s.command.interruptible:
            if data.get('command_id') != s.command.id or 'grant_epoch' not in data:
              raise ApiError(409, 'stale_command', 'Command unavailable.')
            if s.command.claimed:
              self._interrupt(s)
            else:
              self._halt(s, 'interrupted')
          s.lease.activity = now
          s.full.idle_until = min(s.until, now + ops.IDLE)
          self._persist(c, s)
          return self._status(c, now, auth, tab)
        if op not in ('claim', 'ack'):
          raise ApiError(409, 'unified_control', 'This control is unavailable for a unified session.')
      if op in ('activity', 'pause', 'resume', 'share', 'unshare'):
        return self._control(c, now, s, op, data)
      if op == 'stop':
        reason = data.get('reason')
        if self.enabled:
          self.pending = None
        self._end(reason if reason in ('closed','reload','ownership_lost') else 'owner')
        return {'stopped': True}
      if op == 'extend':
        if s.full or (s.limited_cap is not None and s.until >= s.limited_cap):
          raise ApiError(409, 'fixed_lease', 'Start a new session after this one ends.')
        if s.until - now > 120:
          raise ApiError(409, 'too_early', 'Extend in the last two minutes.')
        s.until = now + GRANT_TTL if s.limited_cap is None else min(s.limited_cap, now + ops.IDLE)
        self._poke()
        return self._status(c, now, auth, tab)
      cmd = s.command
      if not cmd or cmd.id != data.get('command_id') or cmd.claimed != (op == 'ack'):
        raise ApiError(409, 'stale_command', 'Command unavailable.')
      protected = False
      if s.lease:
        if op == 'ack':
          numbers = (0, 1) if cmd.action == 'discover' or cmd.action in access.COMPOSER else (1,)
          if cmd.action == 'run':
            numbers = (cmd.run.n,)
          if type(data.get('n')) is not int or data['n'] not in numbers:
            raise ApiError(422, 'invalid_step', 'Acknowledge only the outstanding step.')
        if 'interrupted' in data and type(data['interrupted']) is not bool:
          raise ApiError(422, 'invalid_step', 'Expected a boolean interrupt flag.')
        # Interruption takes precedence over a hot reload, a block, or any
        # composer payload, even though solo runs use the composer action name.
        if cmd.interrupted or data.get('interrupted'):
          return self._halt(s, 'interrupted')
        if data.get('status') == 'blocked':
          if cmd.action in access.COMPOSER and data.get('reason') == 'target_changed':
            s.full.snapshot = None
          return self._halt(s, data.get('reason'))
        raw = data.get('page')
        protected = (data.get('protected', False) is not False or
                     isinstance(raw, dict) and raw.get('protected', False) is not False)
        if cmd.action == 'run':
          return self._advance(c, now, s, cmd, op, data, protected, image)
        if protected and cmd.action not in ('look', 'discover'):
          return self._halt(s, 'protected')
        envelope = dict(now=now, command_id=cmd.id, deadline=cmd.deadline)
        if cmd.action == 'discover':
          if op == 'claim':
            cmd.claimed = True
            cmd.binding['step_ack'] = data.get('step_ack') is True or isinstance(data.get('page'), dict)
            return dict(envelope, ops=cmd.target)
          answers = data.get('ops')
          if (data.get('status', 'ok') != 'ok' or not isinstance(answers, dict) or
              set(answers) != set(cmd.target)):
            raise ApiError(422, 'invalid_ops', 'Answer each requested operation once.')
          for reason in answers.values():
            if reason is not None:
              ops.blocked(reason)  # enforce the closed vocabulary
          self._finish(dict(status='ok', ops=answers, step_ack=cmd.binding['step_ack']))
          return {'now': now, 'next': False}
      if cmd.action in access.COMPOSER:
        response = self._composer(c, now, s, cmd, op, data)
        if s.lease:
          if op == 'claim':
            response.update(envelope)
          else:
            response.update(now=now, next=False)
        return response
      actor = _actor(self.app, c, s.agent)
      target = None
      if cmd.action != 'look':
        checked = _command(self.app, c, actor, cmd.action, cmd.target, data if op == 'claim' else cmd.binding)
        if checked:
          target = checked[0]
          if op == 'claim' and cmd.action in ('arrange', 'find'):
            # Pin only authorized IDs. An ack cannot change the scope of a relative control.
            cmd.binding = {k: target[k] for k in ('conversation_id', 'comment_thread_id') if k in target}
      if self.enabled and target and not scene.safe_target(self.app, c, actor, target):
        target = None
      if cmd.action != 'look' and not target:
        self._finish(self._denied(s, 'unavailable'))
        raise ApiError(409, 'stale_command', 'Command unavailable.')
      if op == 'claim':
        cmd.claimed = True
        if s.lease:
          return dict(envelope, steps=[dict(n=1, op=cmd.action, args=cmd.shot.args if cmd.shot else target or {})])
        return {'action': cmd.action, 'target': target,
                'remaining_ms': int(1000 * (cmd.deadline - now))}
      status = data.get('status')
      if status not in (('ok',) if s.lease else ('ok', 'asleep', 'busy', 'unavailable', 'unknown')):
        raise ApiError(422, 'invalid_status', 'Invalid result.')
      result = {'status': status}
      if status == 'ok':
        # Both search surfaces are private, even if a stale tab reports the underlying chat.
        project = scene.project if self.enabled else _page
        result['page'] = (PRIVATE if cmd.action == 'find' or protected else
                          project(self.app, c, actor, data.get('page'))[0])
        if self.enabled and not s.lease:
          result['page'].pop('elements', None)
          result['page'].pop('frame', None)
        if cmd.action in ('point', 'arrange') and result['page']['at'] == 'chat':
          result['page'].pop('composer', None)
        if self._take(c, s, cmd, result['page'], data, image):
          return self._halt(s, cmd.shot.error)
      self._finish(result)
      if s.lease:
        if cmd.action == 'look' and status == 'ok' and not protected:
          s.lease.must_reobserve = False
        return {'now': now, 'next': False}
      if s.full:
        page = result.get('page', {})
        if status == 'asleep' or page.get('at') == 'private':
          self._control(c, now, s, 'pause', {'reason': 'hidden' if status == 'asleep' else 'private'})
        elif page and (page.get('at') != 'chat' or page.get('conversation_id') != s.full.cid):
          self._disarm(s, 'navigation')
      return {'acknowledged': True}
