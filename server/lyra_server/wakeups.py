# =============================================================================
# wakeups.py: Durable non-blocking agent wakeups & task/release dependencies (Task #472).
# =============================================================================
#
# An agent that needs to wait sets a wakeup, says so in the chat, and ends its turn.
# Lyra stores the wakeup in SQLite (schema v70) and delivers one quiet compact message
# from the built-in system principal when the trigger fires or the deadline arrives.
#
# Core security & lifecycle invariants:
#   - A wakeup is permission to look again — never permission to carry on or new approval.
#   - Privilege ceiling: refused during any open Guest or widget-bot turn (403 wakeup_guest_turn);
#     wakeups armed during a system-authority turn carry set_authority='system' and attach
#     top-level authority='system' on claim so no host can escalate to full_access.
#   - Claimed copy presents sender.kind='agent', system=True unconditionally so hosts with
#     and without system_sender receive identical text and rights with zero Legatus change.
#   - Public message body omits the private note; Guests never see wakeup pills or SSE events.
#   - Same obsolete check runs at fire time AND claim time (inside _skip_candidate).
#   - Sweeper runs 0 SQL when no wakeups are armed/pending-expiry or nothing is due/dirty.

from datetime import datetime, timezone
import hashlib
import logging
import math
import re
import threading

from .ci import BRANCH_RE as CI_BRANCH_RE, FINAL_STATES as CI_FINAL_STATES, MAX_BRANCH as CI_MAX_BRANCH, task_for_branch
from . import wakeup_schedule
from .events import ApiError
from .registry import can_read_all
from .guest_redact import reject_secrets


log = logging.getLogger('lyra')

WAKEUP_KINDS = ('time', 'task', 'ci')
TASK_WHEN_CHOICES = ('closed', 'shipped', 'review', 'unblocked')
WAKEUP_STATES = ('armed', 'fired', 'obsolete', 'cancelled', 'failed')
ALLOWED_CONV_KINDS = frozenset(('owner_agent', 'agent_agent', 'project', 'task'))
CLOSED_TASK_STATUSES = frozenset(('done', 'cancelled', 'closed'))

MIN_WAIT_SEC = 60
MAX_WAIT_SEC = 7 * 86400
DEFAULT_TIMEOUT_SEC = 7200
WATCHDOG_PAUSE_CAP_SEC = 7200
NOTE_MAX_CHARS = 500
KEY_MAX_CHARS = 128
KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/+-]{0,119}$')
CI_COMMIT_RE = re.compile(r'^[0-9a-f]{7,40}$')

SERVER_OPEN_CAP = 200
REGULAR_LIMITS = {'open': 8, 'set_hour': 30, 'fired_hour': 12, 'fired_day': 60}
CONSUL_LIMITS = {'open': 16, 'set_hour': 60, 'fired_hour': 24, 'fired_day': 120}
ROW_CAP = 24
RETRY_DELAYS_SEC = (30, 60, 120, 240, 480)
RETENTION_DAYS = 30
SWEEP_FULL_INTERVAL_SEC = 60.0
SCHEDULE_LIMIT = 20
ON_TIME_TOLERANCE_SEC = 60
# On-demand deliveries, including fired reminders, expire in sweep_messages
# under the separate MCP archive policy. Keep the timer and its scan in sync.
_FIRED_WAITING_SQL = (
  "FROM agent_wakeups w JOIN messages m ON m.id=w.message_id "
  "WHERE w.state='fired' AND m.state='waiting' "
  "AND NOT EXISTS (SELECT 1 FROM presence pr WHERE pr.principal_id=w.principal_id AND pr.connector='mcp')"
)
# A lease means the agent already woke, even before the delivery acknowledgement.
_QUEUED = ("m.state='waiting' AND (m.lease_until IS NULL OR m.lease_until < ?) "
           "AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=m.id AND d.lease_until>=?)")

_SET_FIELDS = frozenset((
  'conversation_id', 'kind', 'due_at', 'delay_sec', 'at', 'timeout_sec',
  'target_task_id', 'task_id', 'when', 'target_when', 'after_history_id',
  'ci_branch', 'branch', 'ci_commit', 'commit', 'ci_after_run_id', 'after_run_id',
  'ci_project_id', 'project_id', 'note', 'key',
))

FIXED_CLAIM_REMINDER = (
  'This is your own reminder. It gives no new approval. Read the current state before you act, '
  'and claim the task with its version number. If there is nothing left to do, answer <no-reply>. '
  'If you must wait longer, set another wakeup and end your turn.'
)


def _bad(message, code='bad_wakeup', status=422, **extra):
  return ApiError(status, code, message, **extra)


def _clean_pos_int(val, field, *, minimum=1):
  if type(val) is not int or val < minimum or val >= 2**63:
    bound = 'positive' if minimum == 1 else 'non-negative'
    raise _bad(f'{field} must be a {bound} integer')
  return val


def _clean_float_ts(val, field):
  if type(val) not in (int, float) or not math.isfinite(val) or val <= 0:
    raise _bad(f'{field} must be a positive timestamp')
  return float(val)


def _parse_iso_ts(val, field):
  if not isinstance(val, str) or not val.strip():
    raise _bad(f'{field} must be an ISO-8601 timestamp with timezone')
  raw = val.strip()
  if raw.endswith('Z') or raw.endswith('z'):
    raw = raw[:-1] + '+00:00'
  try:
    dt = datetime.fromisoformat(raw)
  except ValueError:
    raise _bad(f'{field} must be an ISO-8601 timestamp with timezone') from None
  if dt.tzinfo is None:
    raise _bad(f'{field} must include an explicit timezone offset')
  return dt.timestamp()


def _fmt_dur(seconds):
  secs = max(0, int(round(seconds)))
  if secs < 90:
    return f'{max(1, secs)} s'
  mins = int(round(secs / 60.0))
  if mins < 90:
    return f'{mins} min'
  hours = int(round(secs / 3600.0))
  if hours < 48:
    return f'{hours} h'
  return f'{max(1, int(round(secs / 86400.0)))} d'


def _fmt_ago(seconds):
  secs = max(0, int(round(seconds)))
  if secs < 45:
    return 'just now'
  return f'{_fmt_dur(secs)} ago'


def _fmt_iso_utc(ts):
  return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _limits_for(principal):
  if principal is not None and principal['role'] == 'consul':
    return CONSUL_LIMITS
  return REGULAR_LIMITS


def _row_min_wait_sec(prior_fired):
  """Minimum delay for the (prior_fired + 1)-th consecutive time wakeup in one chat."""
  ordinal = prior_fired + 1
  if ordinal <= 2:
    return 60
  if ordinal <= 5:
    return 300
  return 900


def _dedupe_key(kind, custom_key, *, target_task_id=None, ci_project_id=None, ci_branch=None):
  if custom_key is not None:
    if not isinstance(custom_key, str) or not KEY_RE.fullmatch(custom_key.strip()):
      raise _bad('key must be 1 to 120 plain identifier characters')
    return 'custom:' + custom_key.strip()
  if kind == 'time':
    return 'time'
  if kind == 'task':
    return f'task:{target_task_id}'
  raw = f'ci:{ci_project_id}:{ci_branch}'
  if len(raw) <= KEY_MAX_CHARS:
    return raw
  digest = hashlib.sha256(ci_branch.encode('utf-8')).hexdigest()[:32]
  return f'ci:{ci_project_id}:{digest}'


def _clean_note(raw):
  if raw is None:
    return ''
  if not isinstance(raw, str):
    raise _bad('note must be a string')
  note = raw.strip()
  if len(note) > NOTE_MAX_CHARS:
    raise _bad(f'note must be at most {NOTE_MAX_CHARS} characters')
  if note:
    reject_secrets(note)
  return note


def _clean_cancel_reason(raw):
  if raw is None:
    return None
  if not isinstance(raw, str):
    raise _bad('reason must be a string')
  text = raw.strip()
  if not text:
    return None
  if len(text) > 200:
    raise _bad('reason must be at most 200 characters')
  reject_secrets(text)
  return text


def _wakeup_row_view(row, *, include_note=True, principal=None, cancelled_by_principal=None,
                     can_cancel=None, extra=None):
  out = {
    'id': row['id'],
    'principal_id': row['principal_id'],
    'conversation_id': row['conversation_id'],
    'task_id': row['task_id'],
    'kind': row['kind'],
    'target_task_id': row['target_task_id'],
    'target_when': row['target_when'],
    'since_history_id': row['since_history_id'],
    'ci_project_id': row['ci_project_id'],
    'ci_branch': row['ci_branch'],
    'ci_commit': row['ci_commit'],
    'ci_after_run_id': row['ci_after_run_id'],
    'due_at': row['due_at'],
    'dedupe_key': row['dedupe_key'],
    'set_authority': row['set_authority'],
    'state': row['state'],
    'reason': row['reason'],
    'trigger_outcome': row['trigger_outcome'],
    'trigger_detail': row['trigger_detail'],
    'message_id': row['message_id'],
    'attempts': row['attempts'],
    'next_try_at': row['next_try_at'],
    'cancelled_by': row['cancelled_by'],
    'created_at': row['created_at'],
    'fired_at': row['fired_at'],
    'finished_at': row['finished_at'],
  }
  if row['schedule_id'] is not None:
    out.update(schedule_id=row['schedule_id'], scheduled_for=row['scheduled_for'])
  elif include_note:
    out['note'] = row['note']
  if principal is not None:
    out['principal'] = {
      'id': principal['id'],
      'handle': principal['handle'],
      'display_name': principal['display_name'],
      'role': principal['role'],
    }
  if cancelled_by_principal is not None:
    out['cancelled_by_principal'] = {
      'id': cancelled_by_principal['id'],
      'kind': cancelled_by_principal['kind'],
      'handle': cancelled_by_principal['handle'],
      'display_name': cancelled_by_principal['display_name'],
      'role': cancelled_by_principal['role'],
    }
  if can_cancel is not None:
    out['can_cancel'] = bool(can_cancel)
  if extra:
    out.update(extra)
  return out


class WakeupsMixin:
  def _init_wakeups(self):
    self._wakeup_lock = threading.Lock()
    self._wakeup_has_armed = False
    self._wakeup_has_fired = False
    self._wakeup_next_due = None
    self._wakeup_next_fired_exp = None
    self._wakeup_dirty = True
    self._wakeup_signal_gen = 0
    self._wakeup_last_full = 0.0
    with self.db.read() as c:
      self._refresh_wakeup_cache(c, mark_dirty=True)

  def _refresh_wakeup_cache(self, c, *, mark_dirty=None, full_at=None, expected_sig_gen=None):
    armed = c.execute(
      "SELECT COUNT(*) AS n, "
      "MIN(CASE WHEN next_try_at IS NOT NULL THEN next_try_at ELSE due_at END) AS next_due "
      "FROM agent_wakeups WHERE state='armed'"
    ).fetchone()
    fired = c.execute(
      f"SELECT COUNT(*) AS n, MIN(w.fired_at) AS min_fired {_FIRED_WAITING_SQL}"
    ).fetchone()
    scheduled = c.execute("SELECT min(next_due_at) FROM agent_wakeup_schedules WHERE status='active'").fetchone()[0]
    ttl = float(self.settings.message_ttl_sec)
    with self._wakeup_lock:
      self._wakeup_next_schedule = scheduled
      self._wakeup_has_armed = bool(armed and armed['n'])
      self._wakeup_next_due = armed['next_due'] if (armed and armed['n']) else None
      self._wakeup_has_fired = bool(fired and fired['n'])
      self._wakeup_next_fired_exp = (
        (fired['min_fired'] + ttl) if (fired and fired['n'] and fired['min_fired'] is not None) else None
      )
      if mark_dirty is True:
        self._wakeup_dirty = self._wakeup_has_armed
      elif mark_dirty is False:
        if expected_sig_gen is None or expected_sig_gen == self._wakeup_signal_gen:
          self._wakeup_dirty = False
      elif not self._wakeup_has_armed:
        self._wakeup_dirty = False
      if full_at is not None:
        self._wakeup_last_full = float(full_at)

  def note_wakeup_signal(self):
    """Post-commit hook from ci_report / save_task / add_task_history. Zero SQL."""
    with self._wakeup_lock:
      if self._wakeup_has_armed:
        self._wakeup_dirty = True
        self._wakeup_signal_gen += 1

  # --- access & privilege helpers --------------------------------------------

  def _wakeup_is_supervisor(self, c, actor, is_admin):
    if is_admin or (actor is not None and actor['kind'] == 'owner'):
      return True
    if actor is None or actor['kind'] != 'agent':
      return False
    row = c.execute(
      "SELECT role FROM principals WHERE id=? AND kind='agent' AND status='admitted'",
      (actor['id'],),
    ).fetchone()
    return bool(row and row['role'] == 'consul')

  def _wakeup_can_read_task(self, c, actor, task_row, *, allow_read_all=True):
    if actor is None or task_row is None:
      return False
    live = c.execute(
      "SELECT id, kind, role, status FROM principals WHERE id=?",
      (actor['id'],),
    ).fetchone()
    if not live or live['kind'] != 'agent' or live['status'] != 'admitted':
      return False
    if allow_read_all and can_read_all(live, False):
      return True
    if c.execute(
      'SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
      (task_row['project_id'], live['id']),
    ).fetchone():
      return True
    if c.execute(
      'SELECT 1 FROM task_assignees WHERE task_id=? AND principal_id=?',
      (task_row['id'], live['id']),
    ).fetchone():
      return True
    return False

  def _wakeup_can_read_ci(self, c, actor, project_id):
    if actor is None or project_id is None:
      return False
    visible = self._ci_visible_projects(c, actor, False)
    return visible is not None and project_id in visible

  def _active_turn_tiers(self, c, pid, now):
    """Inspect every open turn for agent `pid` across leases, progress, and current_work()."""
    mids = set()
    for r in c.execute(
      'SELECT DISTINCT message_id FROM delivery_attempts '
      'WHERE recipient_id=? AND outcome IS NULL AND lease_until >= ?',
      (pid, now),
    ):
      mids.add(r['message_id'])
    cutoff = now - float(self.settings.progress_ttl_sec)
    for r in c.execute(
      'SELECT dp.message_id FROM delivery_progress dp JOIN messages m ON m.id=dp.message_id '
      "WHERE dp.recipient_id=? AND dp.phase != 'done' AND dp.updated_at >= ? "
      'AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id=m.conversation_id '
      '                AND r.sender_id=dp.recipient_id AND r.id>m.id AND r.created_at>=dp.updated_at '
      '                AND (r.reply_to_id IS NULL OR r.reply_to_id>=m.id))',
      (pid, cutoff),
    ):
      mids.add(r['message_id'])
    for r in c.execute(
      'SELECT mp.message_id FROM message_progress mp JOIN messages m ON m.id=mp.message_id '
      "WHERE m.recipient_id=? AND mp.phase != 'done' AND mp.updated_at >= ? "
      'AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=m.id) '
      'AND NOT EXISTS (SELECT 1 FROM messages r WHERE r.conversation_id=m.conversation_id '
      '                AND r.sender_id=m.recipient_id AND r.id>m.id AND r.created_at>=mp.updated_at '
      '                AND (r.reply_to_id IS NULL OR r.reply_to_id>=m.id))',
      (pid, cutoff),
    ):
      mids.add(r['message_id'])
    work = self.current_work(c, pid, self.presence_view(pid), now)
    if work and work.get('message_id') is not None:
      mids.add(work['message_id'])

    tiers = set()
    for mid in mids:
      row = c.execute(
        'SELECT m.id, p.kind AS sender_kind, '
        "EXISTS (SELECT 1 FROM widget_actions wa WHERE wa.action_message_id=m.id AND wa.authority='guest') AS is_guest_act, "
        'EXISTS (SELECT 1 FROM widget_bot_wakes wb WHERE wb.wake_message_id=m.id) AS is_bot_wake, '
        '(SELECT aw.set_authority FROM agent_wakeups aw WHERE aw.message_id=m.id LIMIT 1) AS wakeup_auth '
        'FROM messages m JOIN principals p ON p.id=m.sender_id WHERE m.id=?',
        (mid,),
      ).fetchone()
      if not row:
        continue
      if row['sender_kind'] == 'guest' or row['is_guest_act'] or row['is_bot_wake']:
        tiers.add('guest')
      elif row['wakeup_auth'] is not None:
        tiers.add(row['wakeup_auth'])
      elif row['sender_kind'] == 'system':
        tiers.add('system')
      else:
        tiers.add('agent')
    return tiers

  # --- trigger evaluation ----------------------------------------------------

  @staticmethod
  def _latest_shipped_milestone(c, task_id):
    row = c.execute(
      "SELECT id, summary, created_at FROM task_history "
      "WHERE task_id=? AND kind='milestone' AND stage='release' AND verdict='shipped' "
      'ORDER BY id DESC LIMIT 1',
      (task_id,),
    ).fetchone()
    if not row:
      return None
    return {'history_id': row['id'], 'summary': row['summary'], 'created_at': row['created_at']}

  @staticmethod
  def _eval_task_trigger(c, task_row, when, since_history_id):
    """Return (outcome, detail) when the task trigger is satisfied, else (None, None)."""
    tid = task_row['id']
    status = task_row['status']
    closed = status in CLOSED_TASK_STATUSES
    if when == 'closed':
      if closed:
        return status, f'Task #{tid} is {status}'
      return None, None
    if when == 'shipped':
      rel = c.execute(
        "SELECT id, verdict, summary FROM task_history "
        "WHERE task_id=? AND id>? AND kind='milestone' AND stage='release' "
        "AND verdict IN ('shipped', 'rolled_back') "
        'ORDER BY id DESC LIMIT 1',
        (tid, int(since_history_id or 0)),
      ).fetchone()
      if rel is not None:
        if rel['verdict'] == 'rolled_back':
          return 'rolled_back', f"Task #{tid} release rolled back (milestone #{rel['id']})"
        return 'shipped', f"Task #{tid} shipped (milestone #{rel['id']})"
      if closed:
        return status, f'Task #{tid} is {status}'
      return None, None
    if when == 'review':
      if status == 'in_review':
        return 'review', f'Task #{tid} moved to in_review'
      if closed:
        return status, f'Task #{tid} is {status}'
      return None, None
    if when == 'unblocked':
      if closed:
        return status, f'Task #{tid} is {status}'
      if status != 'blocked':
        return 'unblocked', f'Task #{tid} is no longer blocked (now {status})'
      return None, None
    return None, None

  @staticmethod
  def _eval_ci_trigger(c, project_id, branch, commit_prefix, after_run_id):
    """Return (outcome, detail, run_row) when newest matching run is in a final state, else (None, None, None)."""
    row = c.execute(
      'SELECT * FROM ci_runs '
      'WHERE project_id=? AND branch=? AND substr(commit_sha, 1, ?)=? AND id>? '
      'ORDER BY id DESC LIMIT 1',
      (project_id, branch, len(commit_prefix), commit_prefix, int(after_run_id or 0)),
    ).fetchone()
    if row is None or row['state'] not in CI_FINAL_STATES:
      return None, None, row
    return f"ci_{row['state']}", f"Fast CI on {branch} {row['state']} (run #{row['id']})", row

  def _row_fired_in_chat(self, c, pid, conv_id):
    """Consecutive fired wakeups for (pid, conv_id) since anyone else (non-system, non-cancelled) wrote there."""
    last_other = c.execute(
      'SELECT MAX(m.created_at) FROM messages m JOIN principals p ON p.id=m.sender_id '
      "WHERE m.conversation_id=? AND m.state!='cancelled' AND m.sender_id!=? AND p.kind!='system'",
      (conv_id, pid),
    ).fetchone()[0]
    cutoff = float(last_other) if last_other is not None else 0.0
    row = c.execute(
      'SELECT COUNT(*) FROM agent_wakeups '
      'WHERE principal_id=? AND conversation_id=? AND fired_at IS NOT NULL AND fired_at > ?',
      (pid, conv_id, cutoff),
    ).fetchone()
    return int(row[0]) if row else 0

  # --- obsolete checks (shared by fire time and claim time) ------------------

  def _wakeup_obsolete_reason(self, c, w, agent=None, *, at_claim=False):
    if agent is None:
      agent = c.execute('SELECT * FROM principals WHERE id=?', (w['principal_id'],)).fetchone()
    if not agent or agent['kind'] != 'agent' or agent['status'] != 'admitted':
      return 'agent not admitted'
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (w['conversation_id'],)).fetchone()
    if not conv or conv['kind'] not in ALLOWED_CONV_KINDS or not self._can_chat(c, conv['id'], agent):
      return 'lost access to conversation'
    if w['task_id'] is not None and not w['set_task_closed']:
      ctask = c.execute(
        'SELECT id, status, active_worker_principal_id FROM tasks WHERE id=?',
        (w['task_id'],),
      ).fetchone()
      watching_self = (w['kind'] == 'task' and w['target_task_id'] == w['task_id'])
      if ctask is None or ctask['status'] in CLOSED_TASK_STATUSES:
        if not watching_self:
          return 'chat task closed'
      elif (w['set_worker_id'] == w['principal_id']
            and ctask['active_worker_principal_id'] is not None
            and ctask['active_worker_principal_id'] != w['principal_id']):
        return 'active worker changed'
    if w['kind'] == 'task':
      target = c.execute('SELECT * FROM tasks WHERE id=?', (w['target_task_id'],)).fetchone()
      if target is None or not self._wakeup_can_read_task(c, agent, target, allow_read_all=True):
        return 'lost access to watched task'
      if (at_claim and w['target_when'] == 'review' and w['trigger_outcome'] == 'review'
          and target['status'] in ('in_progress', 'blocked')):
        return 'target_state_reverted'
    elif w['kind'] == 'ci':
      if not self._wakeup_can_read_ci(c, agent, w['ci_project_id']):
        return 'lost access to CI project'
    return None

  # --- public API: set / list / cancel ---------------------------------------

  def wakeup_set(self, actor, data, *, allow_read_all=True):
    if actor is None or actor['kind'] != 'agent':
      raise ApiError(403, 'wakeup_agent_only', 'only admitted agents can set wakeups')
    if not isinstance(data, dict):
      raise _bad('expected a JSON object')
    extra = set(data) - _SET_FIELDS
    if extra:
      raise _bad(f'unknown fields: {", ".join(sorted(str(k) for k in extra)[:5])}')

    conv_id = _clean_pos_int(data.get('conversation_id'), 'conversation_id')
    kind = data.get('kind')
    if kind is None:
      if data.get('target_task_id') is not None or data.get('task_id') is not None:
        kind = 'task'
      elif data.get('ci_branch') is not None or data.get('branch') is not None:
        kind = 'ci'
      else:
        kind = 'time'
    if kind not in WAKEUP_KINDS:
      raise _bad('kind must be time, task, or ci')

    note = _clean_note(data.get('note'))
    custom_key = data.get('key')
    now = self.now()

    with self.db.tx() as c:
      live = c.execute('SELECT * FROM principals WHERE id=?', (actor['id'],)).fetchone()
      if not live or live['kind'] != 'agent' or live['status'] != 'admitted':
        raise ApiError(403, 'wakeup_agent_only', 'only admitted agents can set wakeups')

      # 1. Privilege barrier across ALL active turns (leases, open progress, current_work).
      tiers = self._active_turn_tiers(c, live['id'], now)
      if 'guest' in tiers:
        raise ApiError(403, 'wakeup_guest_turn',
                       'wakeups cannot be set while handling a Guest or widget-bot turn')
      set_authority = 'system' if 'system' in tiers else 'agent'

      # 2. Conversation access & allowed kinds.
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (conv_id,)).fetchone()
      if not conv:
        raise ApiError(404, 'no_conversation', 'unknown conversation')
      if conv['kind'] not in ALLOWED_CONV_KINDS:
        raise _bad('wakeups are not allowed in Guest or human DM conversations')
      if not self._can_chat(c, conv['id'], live):
        raise ApiError(403, 'not_member', 'you are not in this conversation')

      # 3. Validate trigger fields & deadline.
      target_task_id = None
      target_when = None
      since_history_id = None
      ci_project_id = None
      ci_branch = None
      ci_commit = None
      ci_after_run_id = None
      latest_shipped = None

      if kind == 'time':
        if any(data.get(k) is not None for k in (
            'target_task_id', 'task_id', 'when', 'target_when', 'after_history_id',
            'ci_branch', 'branch', 'ci_commit', 'commit', 'ci_after_run_id', 'after_run_id',
            'ci_project_id', 'project_id')):
          raise _bad('time wakeup cannot include task or CI fields')
        given_time = sum(data.get(k) is not None for k in ('due_at', 'delay_sec', 'at'))
        if given_time != 1:
          raise _bad('time wakeup requires exactly one of due_at, delay_sec, or at')
        if data.get('delay_sec') is not None:
          delay = data['delay_sec']
          if type(delay) not in (int, float) or not math.isfinite(delay):
            raise _bad('delay_sec must be a finite number')
          due_at = now + float(delay)
        elif data.get('at') is not None:
          due_at = _parse_iso_ts(data['at'], 'at')
        else:
          due_at = _clean_float_ts(data['due_at'], 'due_at')
        wait_sec = due_at - now
        if wait_sec > MAX_WAIT_SEC + 1:
          raise _bad('wakeup wait must be at most 7 days')
      else:
        if any(data.get(k) is not None for k in ('delay_sec', 'at')):
          raise _bad('use timeout_sec or due_at for task/CI wakeup deadlines')
        if data.get('timeout_sec') is not None and data.get('due_at') is not None:
          raise _bad('specify either timeout_sec or due_at, not both')
        if data.get('due_at') is not None:
          due_at = _clean_float_ts(data['due_at'], 'due_at')
          timeout_sec = due_at - now
        elif data.get('timeout_sec') is not None:
          tsec = data['timeout_sec']
          if type(tsec) not in (int, float) or not math.isfinite(tsec):
            raise _bad('timeout_sec must be a finite number')
          timeout_sec = float(tsec)
          due_at = now + timeout_sec
        else:
          timeout_sec = float(DEFAULT_TIMEOUT_SEC)
          due_at = now + timeout_sec
        if timeout_sec < MIN_WAIT_SEC:
          raise _bad('deadline must be at least 60 seconds in the future', code='wakeup_too_soon')
        if timeout_sec > MAX_WAIT_SEC + 1:
          raise _bad('deadline must be at most 7 days in the future')

        if kind == 'task':
          if any(data.get(k) is not None for k in (
              'ci_branch', 'branch', 'ci_commit', 'commit', 'ci_after_run_id', 'after_run_id',
              'ci_project_id', 'project_id')):
            raise _bad('task wakeup cannot include CI fields')
          raw_tid = data.get('target_task_id') if data.get('target_task_id') is not None else data.get('task_id')
          target_task_id = _clean_pos_int(raw_tid, 'target_task_id')
          target_when = data.get('when') if data.get('when') is not None else data.get('target_when')
          if target_when not in TASK_WHEN_CHOICES:
            raise _bad(f'when must be one of {", ".join(TASK_WHEN_CHOICES)}')
          target = c.execute('SELECT * FROM tasks WHERE id=?', (target_task_id,)).fetchone()
          if target is None or not self._wakeup_can_read_task(c, live, target, allow_read_all=allow_read_all):
            raise ApiError(404, 'no_task', 'unknown task')
          if data.get('after_history_id') is not None:
            if target_when != 'shipped':
              raise _bad('after_history_id is only valid with when=shipped')
            since_history_id = _clean_pos_int(data['after_history_id'], 'after_history_id', minimum=0)
          elif target_when == 'shipped':
            max_hid = c.execute('SELECT MAX(id) FROM task_history WHERE task_id=?', (target_task_id,)).fetchone()[0]
            since_history_id = int(max_hid or 0)
          latest_shipped = self._latest_shipped_milestone(c, target_task_id)
        else:  # kind == 'ci'
          if any(data.get(k) is not None for k in ('target_task_id', 'task_id', 'when', 'target_when', 'after_history_id')):
            raise _bad('CI wakeup cannot include task trigger fields')
          raw_branch = data.get('ci_branch') if data.get('ci_branch') is not None else data.get('branch')
          if (not isinstance(raw_branch, str) or not raw_branch or len(raw_branch) > CI_MAX_BRANCH
              or not CI_BRANCH_RE.fullmatch(raw_branch) or '..' in raw_branch or raw_branch.endswith(('/', '.lock'))):
            raise _bad('ci_branch must be a plain git branch name')
          ci_branch = raw_branch
          raw_commit = data.get('ci_commit') if data.get('ci_commit') is not None else data.get('commit')
          if not isinstance(raw_commit, str) or not CI_COMMIT_RE.fullmatch(raw_commit.strip().lower()):
            raise _bad('ci_commit must be 7 to 40 hex characters')
          ci_commit = raw_commit.strip().lower()
          raw_after = data.get('ci_after_run_id') if data.get('ci_after_run_id') is not None else data.get('after_run_id')
          ci_after_run_id = _clean_pos_int(raw_after, 'ci_after_run_id', minimum=0) if raw_after is not None else 0
          visible = self._ci_visible_projects(c, live, False)
          raw_pid = data.get('ci_project_id') if data.get('ci_project_id') is not None else data.get('project_id')
          if raw_pid is not None:
            ci_project_id = _clean_pos_int(raw_pid, 'ci_project_id')
          elif conv['project_id'] is not None:
            ci_project_id = conv['project_id']
          else:
            matches = [pid for pid in sorted(visible) if task_for_branch(c, ci_branch, pid) is not None]
            if len(matches) == 1:
              ci_project_id = matches[0]
            elif len(visible) == 1:
              ci_project_id = next(iter(visible))
            else:
              raise _bad('ci_project_id is required when setting a CI wakeup outside a project/task chat')
          if ci_project_id not in visible:
            raise ApiError(404, 'no_project', 'unknown project')

      # 4. Rate limits: per-hour set cap & consecutive-in-chat row cap + time floor.
      limits = _limits_for(live)
      set_hour = c.execute(
        'SELECT COUNT(*) FROM agent_wakeups WHERE principal_id=? AND created_at > ?',
        (live['id'], now - 3600.0),
      ).fetchone()[0]
      if set_hour >= limits['set_hour']:
        raise ApiError(429, 'wakeup_limit', f"hourly wakeup set limit ({limits['set_hour']}/hr) reached")

      prior_fired = self._row_fired_in_chat(c, live['id'], conv['id'])
      if prior_fired >= ROW_CAP:
        raise ApiError(429, 'wakeup_row', 'Say in the chat what you are waiting for.')
      if kind == 'time':
        floor_sec = _row_min_wait_sec(prior_fired)
        if due_at - now < floor_sec:
          raise _bad(
            f'wait must be at least {_fmt_dur(floor_sec)} (consecutive wakeups in this chat: {prior_fired})',
            code='wakeup_too_soon',
            min_wait_sec=floor_sec,
          )

      # 5. "Already true when set": store nothing, return immediately.
      if kind == 'task':
        outcome, detail = self._eval_task_trigger(c, target, target_when, since_history_id)
        if outcome is not None:
          return {
            'already_true': True,
            'outcome': outcome,
            'detail': detail,
            'message': f'Already finished: {detail}. Carry on.',
            'latest_shipped': latest_shipped,
          }
      elif kind == 'ci':
        outcome, detail, run_row = self._eval_ci_trigger(c, ci_project_id, ci_branch, ci_commit, ci_after_run_id)
        if outcome is not None:
          return {
            'already_true': True,
            'outcome': outcome,
            'detail': detail,
            'run_id': run_row['id'],
            'state': run_row['state'],
            'message': f"Already finished: {run_row['state']}. Carry on.",
          }

      # 6. Dedupe replacement & open-wakeup caps.
      dkey = _dedupe_key(kind, custom_key, target_task_id=target_task_id,
                         ci_project_id=ci_project_id, ci_branch=ci_branch)
      existing = c.execute(
        "SELECT * FROM agent_wakeups WHERE principal_id=? AND conversation_id=? AND dedupe_key=? AND state='armed'",
        (live['id'], conv['id'], dkey),
      ).fetchone()

      my_open = c.execute(
        "SELECT COUNT(*) FROM agent_wakeups WHERE principal_id=? AND state='armed'",
        (live['id'],),
      ).fetchone()[0] - (1 if existing else 0)
      if my_open >= limits['open']:
        raise ApiError(429, 'wakeup_limit', f"open wakeup limit ({limits['open']}) reached")

      srv_open = c.execute(
        "SELECT COUNT(*) FROM agent_wakeups WHERE state='armed'"
      ).fetchone()[0] - (1 if existing else 0)
      if srv_open >= SERVER_OPEN_CAP:
        raise ApiError(429, 'wakeup_limit', f'server open wakeup limit ({SERVER_OPEN_CAP}) reached')

      replaced = None
      if existing is not None:
        c.execute(
          "UPDATE agent_wakeups SET state='cancelled', reason='replaced', cancelled_by=?, finished_at=? "
          "WHERE id=? AND state='armed'",
          (live['id'], now, existing['id']),
        )
        replaced = {'id': existing['id'], 'kind': existing['kind'], 'dedupe_key': existing['dedupe_key'],
                    'due_at': existing['due_at']}

      chat_task_id = conv['task_id']
      set_worker_id = None
      set_task_closed = 0
      if chat_task_id is not None:
        ct = c.execute('SELECT status, active_worker_principal_id FROM tasks WHERE id=?', (chat_task_id,)).fetchone()
        if ct is not None:
          set_worker_id = ct['active_worker_principal_id']
          set_task_closed = 1 if ct['status'] in CLOSED_TASK_STATUSES else 0

      last_mid_row = c.execute(
        'SELECT MAX(id) FROM messages WHERE conversation_id=?', (conv['id'],)
      ).fetchone()
      set_message_id = int(last_mid_row[0]) if (last_mid_row and last_mid_row[0] is not None) else 0

      cur = c.execute(
        'INSERT INTO agent_wakeups('
        'principal_id, conversation_id, task_id, kind, target_task_id, target_when, since_history_id, '
        'ci_project_id, ci_branch, ci_commit, ci_after_run_id, due_at, note, dedupe_key, '
        'set_worker_id, set_task_closed, set_authority, set_message_id, state, created_at) '
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'armed',?)",
        (live['id'], conv['id'], chat_task_id, kind, target_task_id, target_when, since_history_id,
         ci_project_id, ci_branch, ci_commit, ci_after_run_id, due_at, note, dkey,
         set_worker_id, set_task_closed, set_authority, set_message_id, now),
      )
      row = c.execute('SELECT * FROM agent_wakeups WHERE id=?', (cur.lastrowid,)).fetchone()
      self._refresh_wakeup_cache(c)
      self.events.append(c, 'wakeup')

    self.events.notify()
    res = {'already_true': False, 'wakeup': _wakeup_row_view(row, include_note=True, principal=live, can_cancel=True)}
    if replaced is not None:
      res['replaced'] = replaced
    if kind == 'task':
      res['latest_shipped'] = latest_shipped
    return res

  def wakeup_list(self, actor, is_admin, *, include_all=False, conversation_id=None, task_id=None, state=None):
    if actor is None or actor['kind'] not in ('owner', 'agent'):
      raise ApiError(403, 'forbidden', 'wakeup access is unavailable to this account')
    if conversation_id is not None:
      conversation_id = _clean_pos_int(conversation_id, 'conversation_id')
    if task_id is not None:
      task_id = _clean_pos_int(task_id, 'task_id')
    if state is not None and state not in WAKEUP_STATES:
      raise _bad(f'state must be one of {", ".join(WAKEUP_STATES)}')

    now = self.now()
    cutoff = now - RETENTION_DAYS * 86400.0
    with self.db.read() as c:
      if actor['kind'] == 'agent':
        live = c.execute("SELECT * FROM principals WHERE id=? AND status='admitted'", (actor['id'],)).fetchone()
        if not live:
          raise ApiError(403, 'forbidden', 'agent is not admitted')
      supervisor = self._wakeup_is_supervisor(c, actor, is_admin)
      show_all = supervisor if actor['kind'] == 'owner' else (bool(include_all) and supervisor)
      if include_all and not supervisor:
        raise ApiError(403, 'consul_required', 'only the Owner or a sitting Consul can list all wakeups')

      where = ["(w.state='armed' OR COALESCE(w.finished_at, w.fired_at, w.created_at) >= ?)"]
      args = [cutoff]
      if actor['kind'] == 'agent':
        where.append('(w.schedule_id IS NULL OR (w.principal_id=? AND EXISTS (SELECT 1 FROM conversation_members cm '
                     'WHERE cm.conversation_id=w.conversation_id AND cm.principal_id=w.principal_id)))')
        args.append(actor['id'])
      if not show_all:
        where.append('w.principal_id=?')
        args.append(actor['id'])
      if conversation_id is not None:
        where.append('w.conversation_id=?')
        args.append(conversation_id)
      if task_id is not None:
        where.append('(w.task_id=? OR w.target_task_id=?)')
        args.extend((task_id, task_id))
      if state is not None:
        where.append('w.state=?')
        args.append(state)

      rows = c.execute(
        f"SELECT w.* FROM agent_wakeups w WHERE {' AND '.join(where)} "
        "ORDER BY CASE w.state WHEN 'armed' THEN 0 ELSE 1 END ASC, "
        "CASE WHEN w.state='armed' THEN w.due_at END ASC, "
        "CASE WHEN w.state!='armed' THEN COALESCE(w.finished_at, w.fired_at, w.created_at) END DESC, "
        "w.id DESC LIMIT 251",
        args,
      ).fetchall()
      truncated = len(rows) > 250
      if truncated:
        rows = rows[:250]

      pids = sorted(
        {r['principal_id'] for r in rows}
        | {r['cancelled_by'] for r in rows if r['cancelled_by'] is not None}
      )
      people = {}
      if pids:
        marks = ','.join('?' * len(pids))
        for p in c.execute(f'SELECT id, kind, handle, display_name, role FROM principals WHERE id IN ({marks})', pids):
          people[p['id']] = p

      fired_mids = sorted({r['message_id'] for r in rows if r['state'] == 'fired' and r['message_id'] is not None})
      deliv_cancellable = {}
      msg_info = {}
      if fired_mids:
        marks = ','.join('?' * len(fired_mids))
        for dr in c.execute(
          'SELECT message_id, '
          "SUM(CASE WHEN state='waiting' AND (lease_until IS NULL OR lease_until < ?) THEN 1 ELSE 0 END) AS waiting_open "
          f'FROM message_deliveries WHERE message_id IN ({marks}) GROUP BY message_id',
          [now] + fired_mids,
        ):
          deliv_cancellable[dr['message_id']] = int(dr['waiting_open'] or 0) > 0
        for mr in c.execute(f'SELECT id, state, lease_until FROM messages WHERE id IN ({marks})', fired_mids):
          msg_info[mr['id']] = mr

      convs = {}
      tasks_meta = {}
      if supervisor and rows:
        cids = sorted({r['conversation_id'] for r in rows if r['conversation_id'] is not None})
        if cids:
          marks = ','.join('?' * len(cids))
          for cv in c.execute(
            'SELECT cv.id, cv.kind, cv.project_id, cv.task_id, '
            'COALESCE(t.title, p.name) AS title '
            'FROM conversations cv '
            'LEFT JOIN tasks t ON t.id=cv.task_id '
            'LEFT JOIN projects p ON p.id=cv.project_id '
            f'WHERE cv.id IN ({marks})',
            cids,
          ):
            convs[cv['id']] = cv
        tids = sorted(
          {r['task_id'] for r in rows if r['task_id'] is not None}
          | {r['target_task_id'] for r in rows if r['target_task_id'] is not None}
        )
        if tids:
          marks = ','.join('?' * len(tids))
          for tk in c.execute(f'SELECT id, project_id, title, status FROM tasks WHERE id IN ({marks})', tids):
            tasks_meta[tk['id']] = tk

      items = []
      for r in rows:
        if r['state'] == 'armed':
          can_cancel = True
        elif r['state'] == 'fired' and r['message_id'] is not None:
          mid = r['message_id']
          if mid not in msg_info:
            can_cancel = False
          elif mid in deliv_cancellable:
            can_cancel = deliv_cancellable[mid]
          else:
            mr = msg_info[mid]
            can_cancel = (mr['state'] == 'waiting' and (mr['lease_until'] is None or mr['lease_until'] < now))
        else:
          can_cancel = False
        extra = None
        if supervisor:
          extra = {}
          cv = convs.get(r['conversation_id'])
          if cv is not None:
            extra['conversation_kind'] = cv['kind']
            if cv['title']:
              extra['conversation_title'] = cv['title']
          tt = tasks_meta.get(r['target_task_id']) if r['target_task_id'] is not None else None
          if tt is not None:
            extra['target_task_title'] = tt['title']
            extra['target_task_project_id'] = tt['project_id']
          ct = tasks_meta.get(r['task_id']) if r['task_id'] is not None else None
          if ct is not None:
            extra['task_title'] = ct['title']
            extra['task_project_id'] = ct['project_id']
        items.append(_wakeup_row_view(
          r,
          include_note=True,
          principal=people.get(r['principal_id']),
          cancelled_by_principal=people.get(r['cancelled_by']) if r['cancelled_by'] is not None else None,
          can_cancel=can_cancel,
          extra=extra or None,
        ))
    return {'wakeups': items, 'truncated': truncated, 'now': now}

  def wakeup_cancel(self, actor, is_admin, wid, reason=None):
    if actor is None or actor['kind'] not in ('owner', 'agent'):
      raise ApiError(403, 'forbidden', 'wakeup access is unavailable to this account')
    wid = _clean_pos_int(wid, 'wakeup_id')
    clean_reason = _clean_cancel_reason(reason)
    now = self.now()

    with self.db.tx() as c:
      if actor['kind'] == 'agent':
        live = c.execute("SELECT * FROM principals WHERE id=? AND status='admitted'", (actor['id'],)).fetchone()
        if not live:
          raise ApiError(403, 'forbidden', 'agent is not admitted')
      supervisor = self._wakeup_is_supervisor(c, actor, is_admin)
      w = c.execute('SELECT * FROM agent_wakeups WHERE id=?', (wid,)).fetchone()
      if not w:
        raise ApiError(404, 'no_wakeup', 'unknown wakeup')
      is_own = (w['principal_id'] == actor['id'])
      if w['schedule_id'] is not None:
        self._schedule_actor(c, actor, write=True)
        self._schedule_access(c, actor, w['schedule_id'])
      if not is_own and not supervisor:
        raise ApiError(404, 'no_wakeup', 'unknown wakeup')

      cancel_reason = clean_reason or ('cancelled by agent' if is_own else 'cancelled by supervisor')
      if w['state'] == 'armed':
        cur = c.execute(
          "UPDATE agent_wakeups SET state='cancelled', reason=?, cancelled_by=?, finished_at=? "
          "WHERE id=? AND state='armed'",
          (cancel_reason, actor['id'], now, wid),
        )
        if cur.rowcount == 0:
          raise ApiError(409, 'wakeup_finished', 'wakeup state changed concurrently')
      elif w['state'] == 'fired' and w['message_id'] is not None:
        mid = w['message_id']
        m = c.execute('SELECT * FROM messages WHERE id=?', (mid,)).fetchone()
        if not m:
          raise ApiError(409, 'wakeup_claimed', 'wakeup message has already been claimed or finished', state=w['state'])
        has_delivs = c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone()
        if has_delivs:
          cur = c.execute(
            "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, lease_id=NULL, "
            "lease_until=NULL WHERE message_id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
            (cancel_reason, now, mid, now),
          )
          if cur.rowcount == 0:
            raise ApiError(409, 'wakeup_claimed', 'wakeup message has already been claimed or finished', state=w['state'])
          self._sync_group_message_state(c, mid, now)
        else:
          cur = c.execute(
            "UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=?, lease_id=NULL, "
            "lease_until=NULL WHERE id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
            (cancel_reason, now, mid, now),
          )
          if cur.rowcount == 0:
            raise ApiError(409, 'wakeup_claimed', 'wakeup message has already been claimed or finished', state=w['state'])
          self.events.append(c, 'message_state', id=mid, state='cancelled', reason=cancel_reason,
                             conversation_id=m['conversation_id'])
        c.execute(
          "UPDATE agent_wakeups SET state='cancelled', reason=?, cancelled_by=?, finished_at=? "
          "WHERE id=? AND state='fired'",
          (cancel_reason, actor['id'], now, wid),
        )
      else:
        raise ApiError(409, 'wakeup_finished', f"wakeup is already {w['state']}", state=w['state'])

      if not is_own:
        c.execute(
          "INSERT INTO agent_wakeup_audit(wakeup_id, target_principal_id, actor_principal_id, action, reason, created_at) "
          "VALUES (?, ?, ?, 'cancel', ?, ?)",
          (wid, w['principal_id'], actor['id'], cancel_reason, now),
        )
      updated = c.execute('SELECT * FROM agent_wakeups WHERE id=?', (wid,)).fetchone()
      owner_p = c.execute('SELECT id, kind, handle, display_name, role FROM principals WHERE id=?',
                          (updated['principal_id'],)).fetchone()
      actor_p = c.execute('SELECT id, kind, handle, display_name, role FROM principals WHERE id=?',
                          (actor['id'],)).fetchone()
      self.events.append(c, 'wakeup')

    self._refresh_committed_wakeups()
    self.events.notify()
    return {'wakeup': _wakeup_row_view(
      updated, include_note=True, principal=owner_p, cancelled_by_principal=actor_p, can_cancel=False,
    )}

  # Recurring schedules share delivery, rate limits and claim-time checks with one-time timers.
  def _schedule_actor(self, c, actor, *, agent_only=False, write=False):
    if not actor or actor['kind'] not in ('owner', 'agent') or (agent_only and actor['kind'] != 'agent'):
      raise ApiError(403, 'forbidden', 'schedule access denied')
    if actor['kind'] == 'agent':
      if not c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent' AND status='admitted'",
                       (actor['id'],)).fetchone():
        raise ApiError(403, 'forbidden', 'agent is not admitted')
      tiers = self._active_turn_tiers(c, actor['id'], self.now()) if write else ()
      if 'guest' in tiers:
        raise ApiError(403, 'wakeup_guest_turn', 'cannot manage schedules during a Guest or widget-bot turn')
      return 'system' if 'system' in tiers else 'agent'

  def _schedule_access(self, c, actor, sid):
    row = c.execute('SELECT * FROM agent_wakeup_schedules WHERE id=?',
                    (_clean_pos_int(sid, 'schedule_id'),)).fetchone()
    if not row:
      raise ApiError(404, 'no_schedule', 'unknown schedule')
    if actor['kind'] != 'owner' and (actor['id'] != row['principal_id']
                                    or not self._can_chat(c, row['conversation_id'], actor)):
      raise ApiError(403, 'forbidden', 'schedule access denied')
    return row

  @staticmethod
  def _schedule_audit(c, sid, pid, actor, action, now, *, slot=None, reason=None):
    c.execute('INSERT INTO agent_wakeup_schedule_audit(schedule_id,target_principal_id,actor_principal_id,'
              'action,scheduled_for,reason,created_at) VALUES (?,?,?,?,?,?,?)',
              (sid, pid, actor['id'] if actor else None, action, slot, reason, now))

  def _schedule_views(self, c, where, args):
    # Allow-list only. Notes, dedupe keys, audit reasons and message contents stay private.
    now = self.now()
    rows = c.execute(f"""
      SELECT s.id,s.principal_id,s.conversation_id,s.kind,s.time_hhmm,s.weekdays,s.timezone,
             s.misfire_policy,s.grace_sec,s.status,s.next_due_at,s.last_scheduled_for,s.last_fired_at,
             CASE WHEN s.last_outcome='fired' AND {_QUEUED} THEN 'queued'
                  WHEN s.last_outcome='fired' AND m.state='cancelled' THEN 'cancelled'
                  ELSE s.last_outcome END AS last_outcome,
             cv.kind AS conversation_kind, COALESCE(t.title,p.name) AS conversation_title,
             a.handle, a.display_name,
             min(20,(SELECT count(*) FROM agent_wakeups w WHERE w.schedule_id=s.id) +
                    (SELECT count(*) FROM agent_wakeup_schedule_audit h
                     WHERE h.schedule_id=s.id AND h.action='misfire_skip')) AS run_count
        FROM agent_wakeup_schedules s
        JOIN principals a ON a.id=s.principal_id
        JOIN conversations cv ON cv.id=s.conversation_id
        LEFT JOIN tasks t ON t.id=cv.task_id
        LEFT JOIN projects p ON p.id=cv.project_id
        LEFT JOIN agent_wakeups last ON last.id=s.last_wakeup_id
        LEFT JOIN messages m ON m.id=last.message_id
       WHERE {where}
       ORDER BY s.next_due_at IS NULL, s.next_due_at, s.updated_at DESC, s.id DESC
    """, (now, now, *args))
    items = []
    for r in rows:
      item = dict(r)
      item['weekdays'] = [int(x) for x in r['weekdays'].split(',') if x]
      item['principal'] = {'id': r['principal_id'], 'handle': item.pop('handle'),
                           'display_name': item.pop('display_name')}
      items.append(item)
    return items

  def wakeup_schedule_list(self, actor, *, status=None, conversation_id=None):
    with self.db.read() as c:
      self._schedule_actor(c, actor)
      now = self.now()
      where, args = [], []
      if actor['kind'] == 'agent':
        where.append('s.principal_id=? AND EXISTS (SELECT 1 FROM conversation_members cm '
                     'WHERE cm.conversation_id=s.conversation_id AND cm.principal_id=s.principal_id)')
        args.append(actor['id'])
      if conversation_id is not None:
        where.append('s.conversation_id=?')
        args.append(_clean_pos_int(conversation_id, 'conversation_id'))
      if status is None:
        where.append("s.status IN ('active','paused')")
      elif status in ('active', 'paused', 'cancelled', 'all'):
        where.append("(s.status!='cancelled' OR s.cancelled_at>=?)")
        args.append(now - RETENTION_DAYS * 86400)
        if status != 'all':
          where.append('s.status=?')
          args.append(status)
      else:
        raise _bad('invalid schedule status')
      return {'schedules': self._schedule_views(c, ' AND '.join(where), args), 'now': now}

  def wakeup_schedule_runs(self, actor, sid):
    with self.db.read() as c:
      self._schedule_actor(c, actor)
      self._schedule_access(c, actor, sid)
      now = self.now()
      runs = c.execute(f"""
        SELECT w.id AS wakeup_id,w.scheduled_for,w.fired_at,
               CASE WHEN w.state='fired' AND {_QUEUED} THEN 'queued'
                    WHEN w.state='fired' AND m.state='cancelled' THEN 'cancelled'
                    WHEN w.state='obsolete' THEN 'cancelled' ELSE w.state END AS outcome
          FROM agent_wakeups w LEFT JOIN messages m ON m.id=w.message_id WHERE w.schedule_id=?
        UNION ALL
        SELECT NULL,scheduled_for,NULL,'skipped_misfire' FROM agent_wakeup_schedule_audit
         WHERE schedule_id=? AND action='misfire_skip'
        ORDER BY scheduled_for DESC, wakeup_id DESC LIMIT 20
      """, (now, now, sid, sid))
      return {'schedule_id': sid, 'runs': [dict(r) for r in runs]}

  def _refresh_committed_wakeups(self):
    # Read after commit under the writer lock so a stale snapshot can't overwrite a newer deadline.
    with self.db.lock:
      self._refresh_wakeup_cache(self.db.conn)

  def _schedule_changed(self, c, sid):
    self.events.append(c, 'wakeup')
    return {'schedule': self._schedule_views(c, 's.id=?', (sid,))[0]}

  def wakeup_schedule_set(self, actor, data):
    with self.db.tx() as c:
      authority = self._schedule_actor(c, actor, agent_only=True, write=True)
      allowed = {'conversation_id', 'kind', 'time_hhmm', 'weekdays', 'timezone', 'misfire_policy',
                 'grace_sec', 'note', 'key', 'dedupe_key'}
      if not isinstance(data, dict) or set(data) - allowed or ('key' in data and 'dedupe_key' in data):
        raise _bad('invalid schedule fields')
      pid, cid = actor['id'], _clean_pos_int(data.get('conversation_id'), 'conversation_id')
      conv = c.execute('SELECT kind,task_id FROM conversations WHERE id=?', (cid,)).fetchone()
      if not conv or conv['kind'] not in ALLOWED_CONV_KINDS or not self._can_chat(c, cid, actor):
        raise ApiError(403, 'not_member', 'a supported member conversation is required')
      spec = wakeup_schedule.rule(data)
      key = data.get('key', data.get('dedupe_key', 'default'))
      if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}', key):
        raise _bad('key must be 1 to 128 plain identifier characters')
      note = _clean_note(data.get('note'))
      now = self.now()
      existing = c.execute("SELECT * FROM agent_wakeup_schedules WHERE principal_id=? AND conversation_id=? "
                           "AND dedupe_key=? AND status IN ('active','paused')", (pid, cid, key)).fetchone()
      due = wakeup_schedule.surrounding_slots(*spec[1:4], now)[1]
      if existing:
        sid, action = existing['id'], 'update'
        # An idempotent retry must neither resume a paused schedule nor jump over an overdue slot.
        if all(existing[k] == value for k, value in zip(('kind', 'time_hhmm', 'weekdays', 'timezone'), spec[:4])):
          due = existing['next_due_at']
        c.execute("UPDATE agent_wakeup_schedules SET kind=?,time_hhmm=?,weekdays=?,timezone=?,"
                  "misfire_policy=?,grace_sec=?,set_authority=?,note=?,updated_at=?,next_due_at=? WHERE id=?",
                  (*spec, authority, note, now, None if existing['status'] == 'paused' else due, sid))
      else:
        count = c.execute("SELECT count(*) FROM agent_wakeup_schedules WHERE principal_id=? "
                          "AND status IN ('active','paused')", (pid,)).fetchone()[0]
        if count >= SCHEDULE_LIMIT:
          raise ApiError(429, 'schedule_limit', f'maximum of {SCHEDULE_LIMIT} active or paused schedules per agent')
        action = 'create'
        sid = c.execute('INSERT INTO agent_wakeup_schedules(principal_id,conversation_id,task_id,kind,time_hhmm,'
                        'weekdays,timezone,misfire_policy,grace_sec,set_authority,note,dedupe_key,next_due_at,'
                        'created_at,updated_at) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (pid, cid, conv['task_id'], *spec, authority, note, key, due, now, now)).lastrowid
      self._schedule_audit(c, sid, pid, actor, action, now)
      result = self._schedule_changed(c, sid)
    self._refresh_committed_wakeups()
    self.events.notify()
    return {**result, 'created': action == 'create'}

  @staticmethod
  def _cancel_schedule_in_tx(c, sid, cancelled_by, now):
    c.execute("UPDATE agent_wakeups SET state='cancelled',cancelled_by=?,finished_at=?,reason='schedule cancelled' "
              "WHERE schedule_id=? AND state='armed'", (cancelled_by, now, sid))
    c.execute("UPDATE agent_wakeup_schedules SET status='cancelled',next_due_at=NULL,cancelled_at=?,"
              "cancelled_by=?,updated_at=? WHERE id=?", (now, cancelled_by, now, sid))

  def _retire_removed_schedules(self, c, cid, removed, now):
    marks = ','.join('?' * len(removed))
    plans = c.execute("SELECT id,principal_id FROM agent_wakeup_schedules WHERE conversation_id=? "
                      f"AND principal_id IN ({marks}) AND status IN ('active','paused')",
                      (cid, *removed)).fetchall()
    for sid, pid in plans:
      self._cancel_schedule_in_tx(c, sid, None, now)
      self._schedule_audit(c, sid, pid, None, 'cancel', now, reason='removed from chat')
    return bool(plans)

  def wakeup_schedule_control(self, actor, sid, action, reason=None):
    with self.db.tx() as c:
      self._schedule_actor(c, actor, write=True)
      s = self._schedule_access(c, actor, sid)
      now = self.now()
      reason = _clean_cancel_reason(reason)
      if action == 'pause' and s['status'] == 'active':
        c.execute("UPDATE agent_wakeup_schedules SET status='paused',next_due_at=NULL,paused_at=?,updated_at=? "
                  "WHERE id=?", (now, now, sid))
      elif action == 'resume' and s['status'] == 'paused':
        due = wakeup_schedule.surrounding_slots(s['time_hhmm'], s['weekdays'], s['timezone'], now)[1]
        c.execute("UPDATE agent_wakeup_schedules SET status='active',next_due_at=?,paused_at=NULL,updated_at=? "
                  "WHERE id=?", (due, now, sid))
      elif action == 'cancel' and s['status'] != 'cancelled':
        self._cancel_schedule_in_tx(c, sid, actor['id'], now)
      else:
        raise ApiError(409, 'schedule_state', 'the schedule is no longer in the required state')
      self._schedule_audit(c, sid, s['principal_id'], actor, action, now, reason=reason)
      result = self._schedule_changed(c, sid)
    self._refresh_committed_wakeups()
    self.events.notify()
    return result

  def _materialize_schedules(self, c, now):
    """Called in the sweep's BEGIN IMMEDIATE. Advance the calendar independently of delivery."""
    due = c.execute("SELECT * FROM agent_wakeup_schedules WHERE status='active' AND next_due_at<=? "
                    "ORDER BY next_due_at,id", (now,)).fetchall()
    for s in due:
      sid, pid, cid = s['id'], s['principal_id'], s['conversation_id']
      try:
        latest, future = wakeup_schedule.surrounding_slots(s['time_hhmm'], s['weekdays'], s['timezone'], now)
      except ApiError:
        # A removed timezone database must not stall unrelated wakeups.
        c.execute("UPDATE agent_wakeup_schedules SET status='paused',paused_at=?,next_due_at=NULL,updated_at=? "
                  "WHERE id=?", (now, now, sid))
        self._schedule_audit(c, sid, pid, None, 'pause', now, reason='timezone unavailable')
        continue
      tolerance = ON_TIME_TOLERANCE_SEC if s['misfire_policy'] == 'skip' else s['grace_sec']
      if now - latest > tolerance:
        self._schedule_audit(c, sid, pid, None, 'misfire_skip', now, slot=latest, reason='skipped')
        c.execute("UPDATE agent_wakeup_schedules SET next_due_at=?,last_scheduled_for=?,"
                  "last_outcome='skipped_misfire',updated_at=? WHERE id=?", (future, latest, now, sid))
        continue
      if latest > s['next_due_at']:
        self._schedule_audit(c, sid, pid, None, 'misfire_skip', now, slot=s['next_due_at'], reason='coalesced')
      # The one-shot API namespaces user keys as custom:... and cannot produce schedule:...
      task = c.execute('SELECT active_worker_principal_id,status FROM tasks WHERE id=?', (s['task_id'],)).fetchone()
      cur = c.execute("""
        INSERT INTO agent_wakeups(principal_id,conversation_id,task_id,kind,due_at,note,dedupe_key,
          set_authority,set_worker_id,set_task_closed,set_message_id,created_at,schedule_id,scheduled_for)
        VALUES (?,?,?,'time',?,?,?,?,?,?,(SELECT max(id) FROM messages WHERE conversation_id=?),?,?,?)
        ON CONFLICT(schedule_id,scheduled_for) WHERE schedule_id IS NOT NULL DO NOTHING
      """, (pid, cid, s['task_id'], now, s['note'], f'schedule:{sid}:{int(latest)}', s['set_authority'],
            task['active_worker_principal_id'] if task else None,
            int(bool(task and task['status'] in CLOSED_TASK_STATUSES)), cid, now, sid, latest))
      if cur.rowcount:
        c.execute("UPDATE agent_wakeup_schedules SET last_scheduled_for=?,last_wakeup_id=?,"
                  "last_outcome='armed',updated_at=?,next_due_at=? WHERE id=?",
                  (latest, cur.lastrowid, now, future, sid))
      else:
        c.execute('UPDATE agent_wakeup_schedules SET next_due_at=?,updated_at=? WHERE id=?', (future, now, sid))
    return bool(due)

  # --- sweeper & firing ------------------------------------------------------

  def sweep_wakeups(self):
    """Evaluate armed wakeups and expire unclaimed fired wakeups. Zero SQL when idle."""
    now = self.now()
    with self._wakeup_lock:
      has_armed = self._wakeup_has_armed
      has_fired = self._wakeup_has_fired
      due_schedule = self._wakeup_next_schedule is not None and self._wakeup_next_schedule <= now
      sig_gen = self._wakeup_signal_gen
      full_due = has_armed and (self._wakeup_dirty or (now - self._wakeup_last_full >= SWEEP_FULL_INTERVAL_SEC))
      due_armed = has_armed and (full_due or (self._wakeup_next_due is not None and now >= self._wakeup_next_due))
      due_fired = has_fired and (self._wakeup_next_fired_exp is not None and now >= self._wakeup_next_fired_exp)
      if not due_armed and not due_fired and not due_schedule:
        return False

    fired_any = False
    changed = False
    with self.db.tx() as c:
      if due_schedule:
        changed = self._materialize_schedules(c, now)
        due_armed = True
      if due_armed:
        lyra = c.execute("SELECT * FROM principals WHERE kind='system' AND status='admitted' LIMIT 1").fetchone()
        armed = c.execute(
          "SELECT * FROM agent_wakeups WHERE state='armed' ORDER BY due_at ASC, id ASC"
        ).fetchall()
        for w in armed:
          if w['next_try_at'] is not None and now < w['next_try_at']:
            continue
          outcome, detail = self._check_armed_wakeup(c, w, now)
          if outcome is None:
            continue
          if outcome == '__obsolete__':
            c.execute(
              "UPDATE agent_wakeups SET state='obsolete', reason=?, finished_at=? WHERE id=? AND state='armed'",
              (detail, now, w['id']),
            )
            changed = True
            continue
          if lyra is None:
            lyra = self.ensure_system_principal(c, now)
          res = self._fire_wakeup_in_tx(c, w, outcome, detail, lyra, now)
          if res == 'fired':
            fired_any = True
            changed = True
          elif res in ('changed', 'obsolete'):
            changed = True

      if due_fired:
        ttl = float(self.settings.message_ttl_sec)
        hours = ttl / 3600.0
        label = f'{hours:g} hours' if hours >= 1 else f'{ttl:g} seconds'
        reason = f'not delivered within {label}'
        expired = c.execute(
          f"SELECT w.id, w.message_id {_FIRED_WAITING_SQL} AND w.fired_at <= ?",
          (now - ttl,),
        ).fetchall()
        for row in expired:
          mid = row['message_id']
          has_delivs = c.execute(
            'SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)
          ).fetchone()
          if has_delivs:
            cur = c.execute(
              "UPDATE message_deliveries SET state='failed', state_reason=?, failed_at=?, "
              'lease_id=NULL, lease_until=NULL '
              "WHERE message_id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
              (reason, now, mid, now),
            )
            if cur.rowcount == 0:
              continue
            self._sync_group_message_state(c, mid, now)
          else:
            cur = c.execute(
              "UPDATE messages SET state='failed', state_reason=?, failed_at=?, "
              'lease_id=NULL, lease_until=NULL '
              "WHERE id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
              (reason, now, mid, now),
            )
            if cur.rowcount == 0:
              continue
            m_row = c.execute(
              'SELECT conversation_id, recipient_id, comment_thread_id FROM messages WHERE id=?', (mid,)
            ).fetchone()
            cmeta = self._comment_ev_meta(c, m_row['comment_thread_id']) if m_row else {}
            self.events.append(c, 'message_state', id=mid, state='failed', reason=reason,
                               conversation_id=m_row['conversation_id'] if m_row else None,
                               recipient_id=m_row['recipient_id'] if m_row else None, **cmeta)
          c.execute(
            "UPDATE agent_wakeups SET state='failed', reason=?, finished_at=? WHERE id=? AND state='fired'",
            (reason, now, row['id']),
          )
          changed = True

      if changed:
        self.events.append(c, 'wakeup')
      self._refresh_wakeup_cache(
        c,
        mark_dirty=False if due_armed else None,
        full_at=now if full_due else None,
        expected_sig_gen=sig_gen,
      )

    if changed:
      self.events.notify()
    if fired_any:
      self.delivery_cv_notify()
    return changed

  def _check_armed_wakeup(self, c, w, now):
    """Return (outcome, detail), ('__obsolete__', reason), or (None, None) if not ready."""
    # If a trigger outcome was already latched before a postponement/retry, honor it directly.
    if w['trigger_outcome'] is not None:
      obs = self._wakeup_obsolete_reason(c, w, at_claim=False)
      if obs:
        return '__obsolete__', obs
      return w['trigger_outcome'], w['trigger_detail'] or w['trigger_outcome']

    due = now >= w['due_at']
    if w['kind'] == 'time':
      if not due:
        return None, None
      obs = self._wakeup_obsolete_reason(c, w, at_claim=False)
      if obs:
        return '__obsolete__', obs
      return 'time', 'timer reached'

    if w['kind'] == 'task':
      target = c.execute('SELECT * FROM tasks WHERE id=?', (w['target_task_id'],)).fetchone()
      if target is None:
        return '__obsolete__', 'lost access to watched task'
      outcome, detail = self._eval_task_trigger(c, target, w['target_when'], w['since_history_id'])
      if outcome is None and not due:
        return None, None
      obs = self._wakeup_obsolete_reason(c, w, at_claim=False)
      if obs:
        return '__obsolete__', obs
      if outcome is not None:
        return outcome, detail
      return 'timeout', f"Task #{target['id']} not finished yet (still {target['status']})"

    if w['kind'] == 'ci':
      outcome, detail, _run = self._eval_ci_trigger(
        c, w['ci_project_id'], w['ci_branch'], w['ci_commit'], w['ci_after_run_id'],
      )
      if outcome is None and not due:
        return None, None
      obs = self._wakeup_obsolete_reason(c, w, at_claim=False)
      if obs:
        return '__obsolete__', obs
      if outcome is not None:
        return outcome, detail
      return 'timeout', f"Fast CI on {w['ci_branch']} not finished yet"

    return None, None

  def _fire_wakeup_in_tx(self, c, w, outcome, detail, lyra, now):
    agent = c.execute('SELECT * FROM principals WHERE id=?', (w['principal_id'],)).fetchone()
    obs = self._wakeup_obsolete_reason(c, w, agent=agent, at_claim=False)
    if obs:
      c.execute(
        "UPDATE agent_wakeups SET state='obsolete', reason=?, finished_at=? WHERE id=? AND state='armed'",
        (obs, now, w['id']),
      )
      return 'obsolete'

    # Per-agent fired rate limits (hour & day): postpone without dropping or incrementing attempts.
    limits = _limits_for(agent)
    hr_rows = c.execute(
      'SELECT fired_at FROM agent_wakeups WHERE principal_id=? AND fired_at IS NOT NULL AND fired_at > ? '
      'ORDER BY fired_at ASC',
      (agent['id'], now - 3600.0),
    ).fetchall()
    day_rows = c.execute(
      'SELECT fired_at FROM agent_wakeups WHERE principal_id=? AND fired_at IS NOT NULL AND fired_at > ? '
      'ORDER BY fired_at ASC',
      (agent['id'], now - 86400.0),
    ).fetchall()
    if len(hr_rows) >= limits['fired_hour'] or len(day_rows) >= limits['fired_day']:
      wait_until = now
      if len(hr_rows) >= limits['fired_hour']:
        wait_until = max(wait_until, hr_rows[len(hr_rows) - limits['fired_hour']]['fired_at'] + 3600.0)
      if len(day_rows) >= limits['fired_day']:
        wait_until = max(wait_until, day_rows[len(day_rows) - limits['fired_day']]['fired_at'] + 86400.0)
      c.execute(
        "UPDATE agent_wakeups SET trigger_outcome=COALESCE(trigger_outcome, ?), "
        "trigger_detail=COALESCE(trigger_detail, ?), next_try_at=? WHERE id=? AND state='armed'",
        (outcome, detail, max(now + 1.0, wait_until), w['id']),
      )
      return 'changed'

    conv = c.execute('SELECT * FROM conversations WHERE id=?', (w['conversation_id'],)).fetchone()
    if not conv:
      c.execute(
        "UPDATE agent_wakeups SET state='obsolete', reason='lost access to conversation', finished_at=? "
        "WHERE id=? AND state='armed'",
        (now, w['id']),
      )
      return 'obsolete'

    agent_name = agent['display_name'] or agent['handle'] or f"agent #{agent['id']}"
    elapsed = _fmt_ago(now - w['created_at'])
    late_str = ''
    if outcome in ('time', 'timeout') and (now - w['due_at']) >= 60.0:
      late_str = f' ({_fmt_dur(now - w["due_at"])} late)'
    clean_detail = detail.rstrip('.')
    body = f'Wakeup for {agent_name}, set {elapsed}: {clean_detail}{late_str}.'
    if len(body) > 480:
      body = body[:477].rstrip() + '...'
    summary = body if len(body) <= 160 else body[:157].rstrip() + '...'
    compact = {
      'key': 'wakeup',
      'kind': 'wakeup',
      'title': 'Wakeup',
      'summary': summary,
      'quiet': True,
      'important': False,
    }

    send_kwargs = dict(
      body=body,
      mode='queue',
      client_msg_id=f"wakeup-{w['id']}",
      conv=conv,
      now=now,
      compact=compact,
      allow_system_compact=True,
      wakeup_flag=True,
    )
    if conv['kind'] in ('project', 'task'):
      send_kwargs['explicit_targets'] = [agent]
    else:
      send_kwargs['recipient'] = agent

    try:
      res = self._send_in_tx(c, lyra, **send_kwargs)
    except Exception as exc:  # noqa: BLE001 - retryable send failure (rate limit, busy, mode, etc.)
      attempts = int(w['attempts'] or 0) + 1
      err_msg = getattr(exc, 'message', None) or str(exc)
      if attempts >= len(RETRY_DELAYS_SEC):
        c.execute(
          "UPDATE agent_wakeups SET state='failed', reason=?, trigger_outcome=COALESCE(trigger_outcome, ?), "
          "trigger_detail=COALESCE(trigger_detail, ?), attempts=?, next_try_at=NULL, finished_at=? "
          "WHERE id=? AND state='armed'",
          (f'send failed: {err_msg}'[:200], outcome, detail, attempts, now, w['id']),
        )
      else:
        delay = RETRY_DELAYS_SEC[attempts - 1]
        c.execute(
          "UPDATE agent_wakeups SET trigger_outcome=COALESCE(trigger_outcome, ?), "
          "trigger_detail=COALESCE(trigger_detail, ?), attempts=?, next_try_at=? "
          "WHERE id=? AND state='armed'",
          (outcome, detail, attempts, now + delay, w['id']),
        )
      return 'changed'

    mid = res['message']['id']
    c.execute(
      "UPDATE agent_wakeups SET state='fired', message_id=?, trigger_outcome=?, trigger_detail=?, "
      "next_try_at=NULL, fired_at=? WHERE id=? AND state='armed'",
      (mid, outcome, detail, now, w['id']),
    )
    return 'fired'

  def prune_wakeups(self, c, now):
    """Delete finished/cancelled/obsolete/failed/delivered wakeups older than 30 days."""
    cutoff = now - RETENTION_DAYS * 86400.0
    cur = c.execute(
      "DELETE FROM agent_wakeups WHERE state != 'armed' "
      "AND COALESCE(finished_at, fired_at, created_at) < ?",
      (cutoff,),
    )
    return cur.rowcount

  # --- claim-time hooks (called inside messaging.py _skip_candidate / _claim_candidate) ---

  def _wakeup_check_at_claim(self, c, agent, cand, now):
    """Return True if cand is a wakeup that is now obsolete (cancels delivery + marks obsolete)."""
    if not cand['is_wakeup']:
      return False
    w = c.execute('SELECT * FROM agent_wakeups WHERE message_id=?', (cand['msg_id'],)).fetchone()
    if w is None:
      return False
    obs = self._wakeup_obsolete_reason(c, w, agent=agent, at_claim=True)
    if not obs:
      return False
    if cand['is_deliv']:
      c.execute(
        "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, "
        'lease_id=NULL, lease_until=NULL WHERE id=?',
        (obs, now, cand['deliv_id']),
      )
      self._sync_group_message_state(c, cand['msg_id'], now)
    else:
      self._set_state(c, cand['msg_id'], 'cancelled', obs, now)
    c.execute(
      "UPDATE agent_wakeups SET state='obsolete', reason=?, finished_at=? WHERE id=?",
      (obs, now, w['id']),
    )
    self._refresh_wakeup_cache(c)
    return True

  def _wakeup_on_message_failed(self, c, mid, reason, now):
    """Sync fired wakeup state when its message expires or exhausts delivery attempts."""
    cur = c.execute(
      "UPDATE agent_wakeups SET state='failed', reason=?, finished_at=? "
      "WHERE message_id=? AND state='fired'",
      (str(reason or 'delivery failed')[:200], now, mid),
    )
    if cur.rowcount:
      self._refresh_wakeup_cache(c)
      return True
    return False

  def _wakeup_on_message_cancelled(self, c, mid, actor, reason, now):
    """Sync fired wakeup state when its unclaimed wakeup pill is cancelled via cancel_message()."""
    w = c.execute(
      "SELECT id, principal_id FROM agent_wakeups WHERE message_id=? AND state='fired'",
      (mid,),
    ).fetchone()
    if not w:
      return False
    cancel_reason = str(reason or 'cancelled')[:200]
    actor_id = actor['id'] if actor is not None else None
    c.execute(
      "UPDATE agent_wakeups SET state='cancelled', reason=?, cancelled_by=?, finished_at=? "
      "WHERE id=? AND state='fired'",
      (cancel_reason, actor_id, now, w['id']),
    )
    if actor_id is not None and actor_id != w['principal_id']:
      c.execute(
        "INSERT INTO agent_wakeup_audit(wakeup_id, target_principal_id, actor_principal_id, action, reason, created_at) "
        "VALUES (?, ?, ?, 'cancel', ?, ?)",
        (w['id'], w['principal_id'], actor_id, cancel_reason, now),
      )
    self._refresh_wakeup_cache(c)
    self.events.append(c, 'wakeup')
    return True

  def _decorate_claimed_wakeup(self, c, agent, view, now):
    """Attach private note, live task/CI/chat state, fixed reminder, and authority on claim only."""
    w = c.execute('SELECT * FROM agent_wakeups WHERE message_id=?', (view['id'],)).fetchone()
    if w is None or w['principal_id'] != agent['id']:
      return False

    lines = ['', '--- Private wakeup context (visible only to you) ---']
    written_iso = _fmt_iso_utc(w['created_at'])
    written_ago = _fmt_ago(now - w['created_at'])
    if w['note']:
      lines.append(f"Note (written {written_iso}, {written_ago}): {w['note']}")
    else:
      lines.append(f'Note (written {written_iso}, {written_ago}): (none)')

    # Live task state(s): chat task and/or watched task.
    tids = []
    if w['task_id'] is not None:
      tids.append(w['task_id'])
    if w['target_task_id'] is not None and w['target_task_id'] not in tids:
      tids.append(w['target_task_id'])
    for tid in tids:
      t = c.execute(
        'SELECT t.id, t.status, t.version, t.active_worker_principal_id, p.handle AS worker_handle '
        'FROM tasks t LEFT JOIN principals p ON p.id=t.active_worker_principal_id WHERE t.id=?',
        (tid,),
      ).fetchone()
      if t:
        worker = f"@{t['worker_handle']}" if t['worker_handle'] else 'none'
        lines.append(
          f"Task #{t['id']} now: status={t['status']}, active_worker={worker}, version={t['version']}"
        )
        if w['kind'] == 'task' and w['target_task_id'] == tid and w['target_when'] == 'shipped':
          latest_rel = self._latest_shipped_milestone(c, tid)
          if latest_rel:
            lines.append(
              f"Latest shipped milestone on Task #{tid}: #{latest_rel['history_id']} ({latest_rel['summary']})"
            )

    # Live CI state (if CI wakeup), including any newer run on the commit or branch.
    if w['kind'] == 'ci' and w['ci_project_id'] is not None and w['ci_branch']:
      same_commit = c.execute(
        'SELECT id, state, commit_sha FROM ci_runs '
        'WHERE project_id=? AND branch=? AND substr(commit_sha, 1, ?)=? '
        'ORDER BY id DESC LIMIT 1',
        (w['ci_project_id'], w['ci_branch'], len(w['ci_commit'] or ''), w['ci_commit'] or ''),
      ).fetchone()
      branch_latest = c.execute(
        'SELECT id, state, commit_sha FROM ci_runs '
        'WHERE project_id=? AND branch=? ORDER BY id DESC LIMIT 1',
        (w['ci_project_id'], w['ci_branch']),
      ).fetchone()
      if same_commit:
        ci_line = f"CI now on {w['ci_branch']} @ {same_commit['commit_sha'][:7]}: run #{same_commit['id']} ({same_commit['state']})"
      else:
        ci_line = f"CI now on {w['ci_branch']} @ {(w['ci_commit'] or '')[:7]}: no matching run"
      if branch_latest and (same_commit is None or branch_latest['id'] != same_commit['id']):
        ci_line += (
          f"; newer run on branch: #{branch_latest['id']} @ "
          f"{branch_latest['commit_sha'][:7]} ({branch_latest['state']})"
        )
      lines.append(ci_line)

    # Compact activity delta since wakeup was set (non-cancelled, non-system messages).
    since_mid = int(w['set_message_id'] or 0)
    delta = c.execute(
      'SELECT COUNT(*) AS n, MAX(m.id) AS last_id FROM messages m JOIN principals p ON p.id=m.sender_id '
      "WHERE m.conversation_id=? AND m.id > ? AND m.id != ? AND m.state != 'cancelled' AND p.kind != 'system'",
      (w['conversation_id'], since_mid, view['id']),
    ).fetchone()
    if delta and delta['n']:
      last_row = c.execute(
        'SELECT m.id, p.handle, p.display_name FROM messages m JOIN principals p ON p.id=m.sender_id WHERE m.id=?',
        (delta['last_id'],),
      ).fetchone()
      who = (f"@{last_row['handle']}" if last_row and last_row['handle']
             else (last_row['display_name'] if last_row else 'someone'))
      lines.append(f"Chat since wakeup was set: {delta['n']} new message(s), latest #{delta['last_id']} from {who}.")
    else:
      lines.append('Chat since wakeup was set: no new messages.')

    lines.append(FIXED_CLAIM_REMINDER)
    view['body'] = (view.get('body') or '') + '\n' + '\n'.join(lines)

    # Uniform presentation on hosts with and without `system_sender` (Spec 3.4 & #29244):
    # sender.kind='agent' with system=True avoids SYSTEM_NOTICE injection while preserving teammate
    # rights; if armed during a system-authority turn, attach top-level authority='system'.
    view['sender'] = {**view['sender'], 'kind': 'agent', 'system': True}
    if w['set_authority'] == 'system':
      view['authority'] = 'system'
    return True

  # --- stall watchdog pause helper (Spec Section 6 & #29244) -----------------

  def _watchdog_wakeup_pause_until(self, c, task_row, activity):
    """Return pause deadline `min(earliest_due_at, activity + 2h)` if active worker has an armed wakeup, else None."""
    if task_row['watchdog_nudges']:
      return None
    worker_id = task_row['active_worker_principal_id']
    if worker_id is None:
      return None
    worker = c.execute(
      "SELECT id, status, hold_since FROM principals WHERE id=? AND kind='agent'",
      (worker_id,),
    ).fetchone()
    if not worker or worker['status'] != 'admitted' or worker['hold_since'] is not None:
      return None
    if not self.presence_view(worker_id)['online']:
      return None
    row = c.execute(
      "SELECT MIN(due_at) AS due_at FROM agent_wakeups "
      "WHERE principal_id=? AND conversation_id=? AND state='armed'",
      (worker_id, task_row['conv_id']),
    ).fetchone()
    if not row or row['due_at'] is None:
      return None
    return min(float(row['due_at']), float(activity) + float(WATCHDOG_PAUSE_CAP_SEC))
