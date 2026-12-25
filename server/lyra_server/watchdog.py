# =============================================================================
# watchdog.py: the opt-in task stall watchdog (Task #260, Layer 3).
# =============================================================================
#
# A task owner (Owner, a Consul or the project's PM) can switch a watchdog on for one task. When the task is in progress
# or in review, nobody is working on it and nothing has happened for `watchdog_idle_sec`, the built-in Lyra principal
# (kind 'system') posts a nudge in the task chat that @mentions whoever should act, then once more to the Consuls, and
# the third interval trips a fuse: no more messages, and the task shows up in the Owner's "Needs you".
#
#   - all state lives in the tasks table, so a restart loses nothing;
#   - the check is a timer inside the existing sweeper (at most once a minute) and costs nothing while no task has the
#     watchdog on (an in-memory flag; not one SQL statement runs);
#   - a nudge is an ordinary group-chat message, so the mentioned agent wakes through normal routing: detecting a stall
#     spends no model tokens;
#   - any real activity (a message from someone but Lyra, progress, a task edit, a status change, an agent at work) puts
#     the count back to zero and clears the fuse.

import logging

from .events import ApiError

log = logging.getLogger('lyra')

IDLE_CHOICES = (600, 900, 1800, 3600, 7200)
DEFAULT_IDLE_SEC = 900
WATCHED_STATUSES = ('in_progress', 'in_review')
MAX_NUDGES = 2
FIELDS = ('watchdog_enabled', 'watchdog_idle_sec', 'watchdog_nudges', 'watchdog_last_nudge_at',
          'watchdog_tripped_at', 'watchdog_dismissed_at')
SETTABLE = ('watchdog_enabled', 'watchdog_idle_sec')
BUSY_PHASES_SQL = "phase!='done'"


def watchdog_state(task):
  if not task['watchdog_enabled']:
    return 'off'
  if task['watchdog_tripped_at'] is not None:
    return 'tripped'
  return 'nudged' if task['watchdog_nudges'] else 'armed'


def watchdog_view(task):
  """What the board shows to someone who may see the watchdog. Never sent to guests or plain members."""
  state = watchdog_state(task)
  tripped, dismissed = task['watchdog_tripped_at'], task['watchdog_dismissed_at']
  return {
    'enabled': bool(task['watchdog_enabled']), 'idle_sec': task['watchdog_idle_sec'], 'state': state,
    'nudges': task['watchdog_nudges'], 'last_nudge_at': task['watchdog_last_nudge_at'],
    'tripped_at': tripped, 'dismissed_at': dismissed,
    'needs_you': state == 'tripped' and not (dismissed is not None and dismissed >= tripped),
  }


def _bad(code, message):
  return ApiError(422, code, message)


def clean_watchdog_fields(data, current=None):
  """Validated (enabled, idle_sec) from a save, falling back to `current` (a task row) or the defaults."""
  enabled = data['watchdog_enabled'] if 'watchdog_enabled' in data else (
    current['watchdog_enabled'] if current is not None else 0)
  if isinstance(enabled, bool):
    enabled = int(enabled)
  if type(enabled) is not int or enabled not in (0, 1):
    raise _bad('bad_watchdog', 'watchdog_enabled must be true or false')
  idle = data['watchdog_idle_sec'] if 'watchdog_idle_sec' in data else (
    current['watchdog_idle_sec'] if current is not None else DEFAULT_IDLE_SEC)
  if type(idle) is not int or idle not in IDLE_CHOICES:
    raise _bad('bad_watchdog', 'watchdog_idle_sec must be one of ' + ', '.join(map(str, IDLE_CHOICES)))
  return enabled, idle


class WatchdogMixin:
  def _init_watchdog(self):
    self._watchdog_next = 0.0
    # Whether any task has the watchdog on. While False the sweep runs no SQL at all.
    self._watchdog_armed = bool(self.db.one('SELECT 1 FROM tasks WHERE watchdog_enabled=1 LIMIT 1'))

  def ensure_system_principal(self, c, now):
    """The Lyra watchdog principal, created on first use on a database that did not get it from a migration."""
    from .db import seed_system_principal
    seed_system_principal(c, now)
    return c.execute("SELECT * FROM principals WHERE kind='system' LIMIT 1").fetchone()

  # --- who may touch it -----------------------------------------------------------------------------------------

  def watchdog_manager(self, c, actor, admin, project):
    """Owner, an admitted Consul, or the project's PM. Senators, assignees and guests may not."""
    if admin or (actor is not None and actor['kind'] == 'owner'):
      return True
    if actor is None or actor['kind'] != 'agent':
      return False
    row = c.execute("SELECT role FROM principals WHERE id=? AND status='admitted'", (actor['id'],)).fetchone()
    if row is None:
      return False
    return row['role'] == 'consul' or (project is not None and project['pm_principal_id'] == actor['id'])

  def watchdog_gate(self, c, actor, admin, project, data, allowed=SETTABLE):
    """403 watchdog_forbidden if the save touches a watchdog field without the right to; 422 for a field that is not settable."""
    keys = [k for k in data if isinstance(k, str) and k.startswith('watchdog')]
    if not keys:
      return
    if not self.watchdog_manager(c, actor, admin, project):
      raise ApiError(403, 'watchdog_forbidden', 'only the Owner, a Consul or the project PM can change the watchdog')
    unknown = [k for k in keys if k not in allowed]
    if unknown:
      raise _bad('bad_watchdog', 'not a settable watchdog field: ' + ', '.join(sorted(unknown)))

  def watchdog_note_enabled(self, enabled):
    if enabled:
      self._watchdog_armed = True

  # --- the sweep ------------------------------------------------------------------------------------------------

  def sweep_watchdog(self):
    """Called from the sweeper. Returns True if something changed (the caller wakes the board and any agent)."""
    if not self._watchdog_armed:
      return False
    now = self.now()
    if now < self._watchdog_next:
      return False
    self._watchdog_next = now + max(0, int(self.settings.watchdog_tick_sec))
    sent = []
    changed = False
    with self.db.tx() as c:
      tasks = c.execute(
        'SELECT t.*, p.pm_principal_id AS pm_id, cv.id AS conv_id FROM tasks t '
        'JOIN projects p ON p.id=t.project_id '
        "JOIN conversations cv ON cv.task_id=t.id AND cv.kind='task' WHERE t.kind='task' AND t.watchdog_enabled=1 ORDER BY t.id").fetchall()
      if not tasks:
        self._watchdog_armed = False
        return False
      owner = self.owner_principal()
      open_chats = self.open_question_counts(owner) if owner else {}
      lyra = c.execute("SELECT * FROM principals WHERE kind='system' AND status='admitted' LIMIT 1").fetchone()
      for t in tasks:
        try:
          outcome = self._watchdog_check(c, t, now, open_chats, lyra)
        except Exception:  # noqa: BLE001 - one task must not stop the others
          log.exception('watchdog check failed for task %s', t['id'])
          continue
        if outcome:
          changed = True
          if outcome is not True:
            sent.append(outcome)
    if changed:
      self.events.notify()
    for res in sent:
      if not res['to_owner']:
        self.delivery_cv_notify()
    return changed

  def _watchdog_reset(self, c, t):
    c.execute('UPDATE tasks SET watchdog_nudges=0, watchdog_last_nudge_at=NULL, watchdog_tripped_at=NULL, '
              'watchdog_dismissed_at=NULL WHERE id=?', (t['id'],))
    self._watchdog_event(c, t)

  def _watchdog_event(self, c, t):
    self.events.append(c, 'project', id=t['project_id'], project_id=t['project_id'], task_id=t['id'])

  def _watchdog_activity(self, c, t):
    """The newest sign of life on the task: a message from anyone but Lyra, progress, a task edit or timeline entry."""
    cid = t['conv_id']
    stamps = [t['updated_at']]
    row = c.execute("SELECT MAX(created_at) FROM messages WHERE conversation_id=? AND sender_id NOT IN "
                    "(SELECT id FROM principals WHERE kind='system')", (cid,)).fetchone()
    stamps.append(row[0])
    for table in ('delivery_progress', 'message_progress'):
      row = c.execute(
        f'SELECT MAX(x.updated_at) FROM {table} x JOIN messages m ON m.id=x.message_id '
        'WHERE m.conversation_id=? '
        "AND NOT EXISTS (SELECT 1 FROM message_compact_meta cm WHERE cm.message_id=m.id AND cm.compact_kind='wakeup')",
        (cid,),
      ).fetchone()
      stamps.append(row[0])
    stamps.append(c.execute('SELECT MAX(created_at) FROM task_history WHERE task_id=?', (t['id'],)).fetchone()[0])
    return max(s for s in stamps if s is not None)

  def _watchdog_busy(self, c, t, now):
    """An agent is at work on this chat, or the newest message waits for one that is online and busy."""
    cid = t['conv_id']
    fresh = now - self.settings.checkin_ttl_sec
    for table in ('delivery_progress', 'message_progress'):
      if c.execute(
        f'SELECT 1 FROM {table} x JOIN messages m ON m.id=x.message_id '
        "WHERE m.conversation_id=? AND x.phase!='done' AND x.updated_at>? "
        "AND NOT EXISTS (SELECT 1 FROM message_compact_meta cm WHERE cm.message_id=m.id AND cm.compact_kind='wakeup') "
        'LIMIT 1',
        (cid, fresh),
      ).fetchone():
        return True
    newest = c.execute("SELECT id, recipient_id, state FROM messages WHERE conversation_id=? AND sender_id NOT IN "
                       "(SELECT id FROM principals WHERE kind='system') AND state!='cancelled' "
                       'ORDER BY id DESC LIMIT 1', (cid,)).fetchone()
    if newest is None:
      return False
    waiting = [r['recipient_id'] for r in c.execute(
      "SELECT recipient_id FROM message_deliveries WHERE message_id=? AND state='waiting'", (newest['id'],))]
    if not waiting and newest['state'] == 'waiting':
      waiting = [newest['recipient_id']]
    for rid in waiting:
      view = self.presence_view(rid)
      if view['online'] and view['effective_status'] in ('working', 'stale', 'stalled', 'needs_input'):
        return True                         # queued behind work it is doing: not a stall
    return False

  def _watchdog_check(self, c, t, now, open_chats, lyra):
    """One task. Returns False (nothing changed), True (state changed), or the send result of a nudge."""
    started = t['watchdog_nudges'] or t['watchdog_tripped_at'] is not None
    if t['status'] not in WATCHED_STATUSES:
      if started:
        self._watchdog_reset(c, t)
        return True
      return False
    activity = self._watchdog_activity(c, t)
    busy = self._watchdog_busy(c, t, now)
    if started and (busy or activity >= (t['watchdog_last_nudge_at'] or 0)):
      self._watchdog_reset(c, t)                         # somebody did something since the last nudge
      return True
    if t['watchdog_tripped_at'] is not None or busy or t['conv_id'] in open_chats:
      return False
    idle = t['watchdog_idle_sec']
    if now - activity < idle:
      return False
    pause_until = self._watchdog_wakeup_pause_until(c, t, activity)
    if pause_until is not None and now < pause_until:
      return False
    if t['watchdog_last_nudge_at'] is not None and now - t['watchdog_last_nudge_at'] < idle:
      return False
    if t['watchdog_nudges'] >= MAX_NUDGES:
      c.execute('UPDATE tasks SET watchdog_tripped_at=? WHERE id=?', (now, t['id']))
      self._watchdog_event(c, t)
      return True
    return self._watchdog_nudge(c, t, now, activity, lyra)

  def _watchdog_members(self, c, t):
    return {r['id']: r for r in c.execute(
      'SELECT p.id, p.handle, p.role FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
      "WHERE cm.conversation_id=? AND p.kind='agent' AND p.status='admitted' AND p.handle IS NOT NULL "
      'ORDER BY p.id', (t['conv_id'],))}

  def _watchdog_targets(self, c, t, nudge):
    """Who the nudge wakes. Only admitted agents in this chat can be reached by a mention, so only they qualify."""
    members = self._watchdog_members(c, t)
    consuls = [m for m in members.values() if m['role'] == 'consul']
    if nudge == 2:
      return consuls
    for pid in (t['active_worker_principal_id'], t['leader_principal_id'], t['pm_id']):
      if pid in members:
        return [members[pid]]
    return consuls

  def _watchdog_nudge(self, c, t, now, activity, lyra):
    nudge = t['watchdog_nudges'] + 1
    targets = self._watchdog_targets(c, t, nudge)
    if targets and lyra is None:
      lyra = self.ensure_system_principal(c, now)
    if lyra is None or not targets:
      # Nobody the chat can wake: go straight to the Owner rather than post into silence.
      c.execute('UPDATE tasks SET watchdog_nudges=?, watchdog_last_nudge_at=?, watchdog_tripped_at=? WHERE id=?',
                (MAX_NUDGES, now, now, t['id']))
      self._watchdog_event(c, t)
      return True
    last = c.execute("SELECT id FROM messages WHERE conversation_id=? AND sender_id NOT IN "
                     "(SELECT id FROM principals WHERE kind='system') ORDER BY id DESC LIMIT 1", (t['conv_id'],)).fetchone()
    ref = f' (last message #{last["id"]})' if last else ''
    mins = max(1, int((now - activity) // 60))
    who = ' '.join('@' + m['handle'] for m in targets)
    if nudge == 1:
      body = (f'Lyra watchdog: nothing has happened on this task for {mins} min{ref}. {who}, please hand the baton on, '
              'post your blocker, or say what you are waiting for. This is an automatic status prompt, not an '
              'instruction from the Owner.')
    else:
      body = (f'Lyra watchdog, last automatic nudge: still nothing after {mins} min{ref}. {who}, please step in or '
              'reassign the work. If nothing happens within the next quiet period the task goes to the Owner\'s '
              'Needs you and Lyra stops nudging.')
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (t['conv_id'],)).fetchone()
    res = self._send_in_tx(c, lyra, body=body, conv=conv, now=now)
    c.execute('UPDATE tasks SET watchdog_nudges=?, watchdog_last_nudge_at=? WHERE id=?', (nudge, now, t['id']))
    self._watchdog_event(c, t)
    return res

  # --- dismiss --------------------------------------------------------------------------------------------------

  def watchdog_dismiss(self, actor, admin, tid):
    """Hide the stalled task's Needs-you card. The fuse stays tripped until real activity resets it."""
    now = self.now()
    with self.db.tx() as c:
      t = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
      if t is None:
        raise ApiError(404, 'no_task', 'unknown task')
      project = c.execute('SELECT * FROM projects WHERE id=?', (t['project_id'],)).fetchone()
      if not self.watchdog_manager(c, actor, admin, project):
        raise ApiError(403, 'watchdog_forbidden', 'only the Owner, a Consul or the project PM can dismiss it')
      if not t['watchdog_enabled'] or t['watchdog_tripped_at'] is None:
        raise ApiError(409, 'watchdog_not_stalled', 'this task has no stalled watchdog to dismiss')
      c.execute('UPDATE tasks SET watchdog_dismissed_at=? WHERE id=?', (now, tid))
      self._watchdog_event(c, t)
      row = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
    self.events.notify()
    return {'task_id': tid, 'dismissed': True, 'watchdog': watchdog_view(row)}
