# =============================================================================
# guest_stream.py: what one guest SSE connection sends for a batch of events (Task #259 B).
#
# The guest loop used to take the global db.lock on every wake: it re-read the session, ran guest_event_updates
# for every event and recomputed guest_task_now for most batches. GuestStream keeps per-connection caches so that
# events which cannot concern this guest cost no lock at all:
#   - the session is re-read at connect, when session_seq changes, when a batch names this guest, and at least
#     every AUTH_EVERY seconds;
#   - the guest's scope (granted chats, their projects and tasks, people-to-people chats, the agents in the task
#     chats) is cached and reloaded before any batch that can change it;
#   - guest_event_updates (the deciding check) runs only for events that pass the scope prefilter, so the prefilter
#     only drops events it would already drop;
#   - guest_task_now is recomputed only when an event names a guest task chat or an agent in one.
# =============================================================================

import time

from .guest_redact import projection
from .progress import GUEST_CHATS

AUTH_EVERY = 30.0
# Event kinds that can change a guest task chat's live work projection (the old loop's trigger list).
TASK_NOW_TYPES = frozenset(('presence', 'message', 'message_state', 'message_progress', 'guest_scope', 'project',
                            'principal'))
# Event kinds that guest_event_updates can turn into something for a guest; every other kind gives nothing.
UPDATE_TYPES = frozenset(('favorite', 'guest_atrium', 'principal', 'guest_scope', 'question', 'message', 'reaction',
                          'conversation', 'comment', 'pin', 'widget', 'widget_action', 'widget_chat', 'widget_lease',
                          'project', 'task_history'))
CONV_TYPES = frozenset(('message', 'reaction', 'comment', 'pin', 'widget', 'widget_action', 'widget_chat',
                        'widget_lease'))
VISIBLE_PRINCIPAL_ACTIONS = (None, 'updated', 'admitted', 'revoked')


def _named_ids(payload):
  ids = {payload.get('sender_id'), payload.get('recipient_id'), payload.get('principal_id')}
  ids.update(payload.get('recipient_ids') or ())
  ids.discard(None)
  return ids


class GuestStream:
  """One guest SSE connection: session check, scope cache, the update filter and the live task projection."""

  def __init__(self, app, guest, token, resume2, *, auth_mode='cookie'):
    self.app = app
    self.guest = guest
    self.gid = None
    self.token = token
    self.resume2 = resume2
    self.auth_mode = auth_mode
    self.active = False
    self.auth_seq = None
    self.auth_at = float('-inf')
    self.scope = None
    self.live_tasks = None

  # --- caches (callers hold a db.read() snapshot) ---------------------------------------------------------------

  def prime(self, s_seq):
    """At connect, inside db.read(): session, scope and the live task projection."""
    self._auth(s_seq)
    if self.active:
      self._load_scope()
      self.live_tasks = self.app.guest_task_now(self.guest)

  def _auth(self, s_seq):
    if self.auth_mode == 'shell_bearer':
      self.active = self.app.guest_shell_session_valid(self.app.db.conn, self.guest)
    elif self.auth_mode == 'guest_token':
      try:
        self.app.guest_ceiling_now(self.app.db.conn, self.guest)
        self.active = True
      except Exception:  # noqa: BLE001
        self.active = False
    else:
      self.active = bool(self.app.user_for_cookie(self.token, touch=False))
    self.auth_seq = s_seq
    self.auth_at = time.monotonic()

  def _load_scope(self):
    self.gid = gid = self.guest['id']
    db = self.app.db
    rows = db.all('SELECT id, project_id, task_id, kind FROM (' + GUEST_CHATS + ')', (gid,))
    chats = {r['id'] for r in rows}
    task_chats = {r['id'] for r in rows if r['kind'] == 'task'}
    dms = {r['id'] for r in db.all("SELECT cv.id FROM conversations cv JOIN conversation_members cm "
                                   "ON cm.conversation_id=cv.id WHERE cv.kind IN ('human_dm','agent_guest') AND cm.principal_id=?", (gid,))}
    agents = set()
    if task_chats:
      marks = ','.join('?' * len(task_chats))
      agents = {r['principal_id'] for r in db.all(
        f"SELECT cm.principal_id FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id "
        f"WHERE p.kind='agent' AND cm.conversation_id IN ({marks})", tuple(task_chats))}
    self.scope = {
      'chats': chats, 'convs': chats | dms, 'task_chats': task_chats, 'agents': agents,
      'projects': {r['project_id'] for r in rows},
      'pairs': {(r['project_id'], r['task_id']) for r in rows},
    }

  # --- lock-free decisions ------------------------------------------------------------------------------------

  def _names_me(self, ev):
    p = ev['payload']
    return ((ev['type'] == 'principal' and p.get('id') == self.gid)
            or (ev['type'] == 'guest_scope' and p.get('guest_id') == self.gid))

  def _changes_scope(self, ev):
    t, p = ev['type'], ev['payload']
    if t in ('guest_scope', 'project', 'conversation'):
      return True
    if t == 'principal':
      return p.get('action') in ('admitted', 'revoked')
    # A people-to-people chat this guest is in but has not cached yet.
    return (t in CONV_TYPES and p.get('conversation_kind') in ('human_dm', 'agent_guest') and p.get('conversation_id') not in self.scope['convs']
            and self.gid in (p.get('member_ids') or (self.gid,)))

  def _wants(self, ev):
    """False only for events guest_event_updates would turn into nothing (the cache is current for this batch)."""
    t, p, sc = ev['type'], ev['payload'], self.scope
    if t not in UPDATE_TYPES:
      return False
    if t in ('favorite', 'guest_atrium'):
      return p.get('principal_id') == self.gid
    if t == 'guest_scope':
      return p.get('guest_id') == self.gid
    if t == 'principal':
      return p.get('action') in VISIBLE_PRINCIPAL_ACTIONS
    if t in CONV_TYPES or t == 'conversation':
      if t == 'message' and p.get('wakeup'):
        return False
      return p.get('conversation_id') in sc['convs']
    if t == 'question':
      if p.get('op') == 'refresh':
        return p.get('project_id') is None or p.get('project_id') in sc['projects']
      return p.get('conversation_id') in sc['chats']
    # project, task_history
    if p.get('visibility') == 'internal' or (t == 'task_history' and p.get('task_id') is None):
      return False
    if p.get('task_id') is None:
      return p.get('project_id') in sc['projects']
    return (p.get('project_id'), p.get('task_id')) in sc['pairs']

  def _task_now_due(self, batch):
    sc = self.scope
    for ev in batch:
      t, p = ev['type'], ev['payload']
      if t not in TASK_NOW_TYPES:
        continue
      if t == 'message' and p.get('wakeup'):
        continue
      # A principal event can rename whoever a worker is replying to, so it always recomputes (it is rare).
      if t in ('guest_scope', 'project', 'principal') or p.get('conversation_id') in sc['task_chats']:
        return True
      ids = _named_ids(p)
      if t == 'presence':
        ids.add(p.get('id'))
      if ids & sc['agents'] or not ids:
        return True                   # names a task chat agent, or no one (a cancellation, say)
    return False

  # --- one batch ----------------------------------------------------------------------------------------------

  def process(self, batch, s_seq):
    """Return (active, [(event id, kind, payload)]) for a batch, taking db.lock only when something needs it."""
    auth_due = (s_seq != self.auth_seq or time.monotonic() - self.auth_at >= AUTH_EVERY
                or any(self._names_me(ev) for ev in batch))
    scope_due = self.scope is None or any(self._changes_scope(ev) for ev in batch)
    if not (auth_due or scope_due) and not any(self._wants(ev) for ev in batch) and not self._task_now_due(batch):
      return True, []
    app = self.app
    with app.db.read():               # Task #329: a read snapshot, no longer the global db.lock
      if auth_due:
        self._auth(s_seq)
      if not self.active:
        return False, []
      if scope_due:
        self._load_scope()
        if self.live_tasks is None:
          self.live_tasks = app.guest_task_now(self.guest)
      # Project only the payload. Frame names and replay cursors are protocol fields.
      with projection(app.db) as mask:
        updates = [(ev['id'], kind, mask.project(payload)) for ev in batch if self._wants(ev)
                   for kind, payload in app.guest_event_updates(self.guest, ev)]
      # Work can leave a shared task for a private chat. Send only an empty refresh,
      # and only when the guest's own task projection has actually changed.
      if batch and self._task_now_due(batch):
        current = app.guest_task_now(self.guest)
        if current != self.live_tasks:
          if self.resume2:
            if not any(kind == 'workspace' for _, kind, _ in updates):
              changed_ids = sorted(tid for tid in (set(self.live_tasks) | set(current))
                                   if self.live_tasks.get(tid) != current.get(tid))
              updates.append((batch[-1]['id'], 'task_work', {'task_ids': changed_ids}))
          elif not updates:
            updates.append((batch[-1]['id'], 'workspace', {}))
          self.live_tasks = current
    return True, updates
