"""Projects, membership and task assignments share one transaction per mutation."""

from collections import Counter
import json
import re
import unicodedata

from .attachments import attachment_view
from .db import loads
from .events import ApiError
from .guest_redact import guest_output, reject_secrets
from .ci import latest_ci_by_task, latest_ci_for_task
from .watchdog import FIELDS as WATCHDOG_FIELDS, clean_watchdog_fields, watchdog_view
from .progress import AGENT_SHARED_GUESTS, GUEST_CHATS, PHASE_LABELS
from .registry import (
  can_read_all, clean_avatar, clean_usage, extract_local_info, is_local_pool_row, pool_usage_stale,
)
from .timeline import (
  compute_timeline_metrics, default_timeline_summary, infer_legacy_stage, infer_save_stage_verdict,
  load_gantt_timeline, parse_artifact_refs, validate_artifact_refs, validate_idempotency_key,
  validate_message_ref, validate_stage, validate_verdict, validate_visibility,
)


PROJECT_STATES = ('active', 'paused', 'completed', 'archived')
TASK_STATES = ('open', 'planning', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled')
THREAD_STATES = ('open', 'closed')
RESTORE_FIELDS = ('status', 'priority', 'blocked_reason', 'watchdog_enabled', 'watchdog_idle_sec')
STATUS_LABELS = {'closed': 'Closed', 'open': 'Open', 'planning': 'Planning', 'in_progress': 'In progress', 'in_review': 'In review', 'blocked': 'Blocked',
                 'done': 'Done', 'cancelled': 'Cancelled'}
# v7 task timeline: every row is one event in a task's life; the newest one is its current work.
HISTORY_KINDS = ('created', 'status', 'blocked', 'assignees', 'handoff', 'milestone', 'note')
POSTED_KINDS = ('milestone', 'status', 'note')
SUMMARY_MAX = 240
DETAIL_MAX = 2000
WORKERS_MAX = 8
HISTORY_SELECT = (
  "SELECT h.id, h.task_id, CASE WHEN h.kind='status_change' THEN 'status' ELSE h.kind END AS kind, h.kind AS stored_kind, "
  # A blocked edit may have copied the former reason into both fields. Keep the event and its
  # attribution, but mask the text on every history surface while the task is a Thread.
  "CASE WHEN ht.kind='thread' AND h.kind='blocked' THEN 'Blocked' ELSE h.summary END AS summary, "
  "CASE WHEN ht.kind='thread' AND h.kind='blocked' THEN NULL ELSE h.detail END AS detail, "
  'h.status, h.actor_principal_id, h.created_at, h.worker_ids, h.handoff, '
  "h.stage, h.verdict, h.source_message_id, h.artifact_refs, COALESCE(h.visibility, 'shared') AS visibility, "
  'm_src.conversation_id AS source_conversation_id, '
  'p.id AS actor_id, p.handle AS actor_handle, p.display_name AS actor_name, p.avatar AS actor_avatar, '
  'p.role AS actor_role, p.status AS actor_status '
  'FROM task_history h JOIN tasks ht ON ht.id=h.task_id '
  'LEFT JOIN principals p ON p.id = h.actor_principal_id '
  'LEFT JOIN messages m_src ON m_src.id = h.source_message_id')


def _scoped_usage(usage):
  report = clean_usage(usage)
  if report is None:
    return None
  fields = ('name', 'used_pct', 'remaining_pct', 'resets_at', 'unit')
  return {'metrics': [{k: metric[k] for k in fields if k in metric} for metric in report['metrics']]}


def _text(value, field, required=False):
  if value is None and not required:
    return None
  if not isinstance(value, str) or (required and not value.strip()):
    raise ApiError(422, 'bad_' + field, 'invalid ' + field)
  reject_secrets(value)
  return value.strip()


def _ids(values, field):
  if not isinstance(values, list) or any(type(v) is not int or not 0 < v < 2**63 for v in values):
    raise ApiError(422, 'bad_' + field, 'expected a list of principal IDs')
  return set(values)


def _intake_options(value):
  if not isinstance(value, dict) or value.keys() - {'pool_id', 'provider', 'count', 'allow_hot_fallback'}:
    raise ApiError(422, 'bad_auto_assign', 'expected an auto_assign object with supported fields')
  options = dict(value)
  if 'pool_id' in options and (type(options['pool_id']) is not int or not 0 < options['pool_id'] < 2**63):
    raise ApiError(422, 'bad_auto_assign', 'pool_id must be a positive integer')
  if 'provider' in options:
    provider = options['provider']
    if not isinstance(provider, str) or not 1 <= len(provider.strip()) <= 40:
      raise ApiError(422, 'bad_auto_assign', 'provider must be a nonempty provider name up to 40 characters')
    options['provider'] = provider.strip()
  if type(options.get('count', 1)) is not int or not 1 <= options.get('count', 1) <= 3:
    raise ApiError(422, 'bad_auto_assign', 'count must be an integer from 1 to 3')
  if type(options.get('allow_hot_fallback', False)) is not bool:
    raise ApiError(422, 'bad_auto_assign', 'allow_hot_fallback must be a boolean')
  return options


def _state(value, allowed):
  if value not in allowed:
    raise ApiError(422, 'bad_status', 'unknown status')
  return value


def _person(row):
  return {**dict(row), 'avatar': loads(row['avatar'])}


def _one_line(text):
  return ' '.join(text.split())


def _clip(text, limit):
  text = _one_line(text)
  return text if len(text) <= limit else text[:limit - 1].rstrip() + '\u2026'


def _history_text(value, field, limit, required=False):
  """A summary or detail: a string of at most `limit` characters once trimmed; empty means absent."""
  if value is None:
    if required:
      raise ApiError(422, 'bad_' + field, field + ' is required')
    return None
  if not isinstance(value, str):
    raise ApiError(422, 'bad_' + field, field + ' must be a string')
  reject_secrets(value)
  value = value.strip()
  if len(value) > limit:
    raise ApiError(422, 'bad_' + field, f'{field} must be at most {limit} characters')
  if required and not value:
    raise ApiError(422, 'bad_' + field, field + ' is required')
  return value or None


def _people(c, ids):
  """{id: {id, handle, display_name, avatar, role, status}} for those principals, in one query."""
  ids = tuple(dict.fromkeys(i for i in ids if i is not None))
  if not ids:
    return {}
  rows = c.execute(f"SELECT id, handle, display_name, avatar, role, status FROM principals WHERE id IN ({','.join('?' * len(ids))})", ids)
  return {r['id']: {'id': r['id'], 'handle': r['handle'], 'display_name': r['display_name'],
                    'avatar': loads(r['avatar']), 'role': r['role'], 'status': r['status']}
          for r in rows}


def _all_people(c):
  """All principals (admitted and revoked) with latest avatar and status for timeline lookups."""
  rows = c.execute(
    "SELECT id, kind, handle, display_name, avatar, role, status FROM principals WHERE kind != 'system' "
    "ORDER BY CASE WHEN status='admitted' THEN 0 ELSE 1 END, "
    "CASE WHEN status='admitted' THEN id ELSE -id END"
  ).fetchall()
  return [{'id': r['id'], 'kind': r['kind'], 'handle': r['handle'], 'display_name': r['display_name'],
           'avatar': loads(r['avatar']), 'role': r['role'], 'status': r['status']}
          for r in rows]


def _worker_ids(row):
  """The ids stored on a timeline row (v9), or None for an older row (its poster did the work)."""
  try:
    ids = json.loads(row['worker_ids']) if row['worker_ids'] else None
  except ValueError:
    ids = None
  return [i for i in ids if type(i) is int] if isinstance(ids, list) else None


def _handoff_ids(row):
  """(from, to) of the active-worker change a row records (v9), or None."""
  try:
    raw = json.loads(row['handoff']) if row['handoff'] else None
  except ValueError:
    raw = None
  if not isinstance(raw, dict):
    return None
  ids = [raw.get('from'), raw.get('to')]
  return tuple(i if type(i) is int else None for i in ids)


def _attachment_views(c, rows, attachments_root):
  if attachments_root is None:
    return None
  aids = []
  for r in rows:
    parsed = parse_artifact_refs(r['artifact_refs']) if 'artifact_refs' in r.keys() else None
    if parsed:
      aids.extend(parsed.get('attachment_ids') or ())
  aids = tuple(dict.fromkeys(aids))
  if not aids:
    return {}
  found = c.execute(
    f"SELECT a.*, rf.state AS remote_state FROM attachments a "
    f"LEFT JOIN remote_files rf ON rf.sha256=a.sha256 WHERE a.id IN ({','.join('?' * len(aids))})",
    aids,
  ).fetchall()
  return {a['id']: attachment_view(a, attachments_root) for a in found}


def _entry(row, people=None, attachments=None, *, structured=False):
  keys = row.keys()
  actor = None
  if row['actor_id'] is not None:
    actor = {'id': row['actor_id'], 'handle': row['actor_handle'], 'display_name': row['actor_name'],
             'avatar': loads(row['actor_avatar']), 'role': row['actor_role'], 'status': row['actor_status']}
  ids = _worker_ids(row)
  workers = [people[i] for i in ids if i in people] if ids and people else []
  if not workers and actor:
    workers = [actor]                     # older rows, or workers since removed: the poster did the work
  handoff = None
  pair = _handoff_ids(row)
  if pair:
    person = lambda i: None if i is None else ((people or {}).get(i) or {'id': i, 'handle': None, 'display_name': f'#{i}',
                                                                        'avatar': None, 'role': None, 'status': 'revoked'})
    handoff = {'from': person(pair[0]), 'to': person(pair[1])}
  out = {'id': row['id'], 'task_id': row['task_id'], 'kind': row['kind'], 'summary': row['summary'],
         'detail': row['detail'], 'status': row['status'], 'actor': actor, 'workers': workers,
         'handoff': handoff, 'created_at': row['created_at']}
  if not structured:
    return out
  raw_stage = row['stage'] if 'stage' in keys else None
  stage, stage_inferred = infer_legacy_stage(row['kind'], row['status'], raw_stage)
  stored = row['stored_kind'] if 'stored_kind' in keys else row['kind']
  out.update({
    'stage': stage,
    'stage_inferred': stage_inferred,
    # True for a line somebody posted (milestone, note, or a status line they wrote); False for the rows a save writes
    # (a card move, an assignee change, a handoff). The kind above hides the difference: both read as "status".
    'posted': stored in ('milestone', 'note', 'status'),
    'verdict': row['verdict'] if 'verdict' in keys else None,
    'visibility': (row['visibility'] if 'visibility' in keys else None) or 'shared',
    'source_message_id': row['source_message_id'] if 'source_message_id' in keys else None,
    'source_conversation_id': row['source_conversation_id'] if 'source_conversation_id' in keys else None,
    'artifact_refs': parse_artifact_refs(row['artifact_refs'], attachments) if 'artifact_refs' in keys else None,
  })
  return out


def _entries(c, rows, attachments_root=None, *, structured=False):
  """Timeline rows to entries, with every worker and attachment resolved in batched queries."""
  rows = list(rows)
  people = _people(c, [i for r in rows for i in (_worker_ids(r) or [])] + [i for r in rows for i in (_handoff_ids(r) or ())])
  attachments = _attachment_views(c, rows, attachments_root) if structured else None
  return [_entry(r, people, attachments, structured=structured) for r in rows]


def _assignee_summary(c, assignees, leader_id):
  """"Assignees: Dario (lead), Kimi": the leader first, then by name."""
  ids = tuple(assignees)
  names = {r['id']: r['display_name'] for r in c.execute(
    f"SELECT id, display_name FROM principals WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
  order = sorted(ids, key=lambda i: (i != leader_id, (names.get(i) or '').casefold(), i))
  return 'Assignees: ' + ', '.join(names.get(i, f'#{i}') + (' (lead)' if i == leader_id else '') for i in order)


def _record(c, task_id, kind, summary, detail, status, actor_id, now, worker_ids=None, handoff=None,
            *, stage=None, verdict=None, source_message_id=None, artifact_refs=None,
            visibility='shared', idempotency_key=None):
  """A timeline row; who did the work defaults to its poster. handoff=(from, to) records an active-worker
  change as data of its own, so neither a note nor a long summary can drop or cut it."""
  workers = list(dict.fromkeys(worker_ids)) if worker_ids else ([actor_id] if actor_id is not None else [])
  return c.execute(
    'INSERT INTO task_history(task_id, kind, summary, detail, status, actor_principal_id, created_at, '
    'worker_ids, handoff, stage, verdict, source_message_id, artifact_refs, visibility, idempotency_key) '
    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
    (task_id, kind, _clip(summary, SUMMARY_MAX), detail[:DETAIL_MAX] if detail else None, status, actor_id, now,
     json.dumps(workers) if workers else None,
     json.dumps({'from': handoff[0], 'to': handoff[1]}) if handoff else None,
     stage, verdict, source_message_id, artifact_refs, visibility or 'shared', idempotency_key),
  ).lastrowid


def _handoff_summary(c, before, after):
  """"Handoff: Claude → Sama" ("nobody" on either side) for a change of the task's active worker."""
  names = {r['id']: r['display_name'] for r in c.execute(
    'SELECT id, display_name FROM principals WHERE id IN (?, ?)', (before, after))}
  who = lambda i: names.get(i, f'#{i}') if i is not None else 'nobody'
  return f'Handoff: {who(before)} → {who(after)}'


def _worker_list(value, allowed):
  """worker_ids on a posted line: 1 to 8 distinct principal ids, each one of `allowed`."""
  if not isinstance(value, list) or not 0 < len(value) <= WORKERS_MAX or any(
      type(v) is not int or not 0 < v < 2**63 for v in value) or len(set(value)) != len(value):
    raise ApiError(422, 'bad_worker_ids', f'worker_ids must be 1 to {WORKERS_MAX} distinct principal IDs')
  if not set(value) <= allowed:
    raise ApiError(422, 'bad_worker_ids', 'workers must be current assignees of the task (or the poster)')
  return value


def _principals(c, relation, key, rid):
  # The relation and join column come only from the two call sites below.
  extra = ', x.role AS project_role, x.joined_at' if relation == 'project_members' else ', x.assigned_at'
  return [_person(row) for row in c.execute(
    'SELECT p.id, p.handle, p.display_name, p.kind, p.role, p.avatar' + extra +
    f' FROM {relation} x JOIN principals p ON p.id=x.principal_id WHERE x.{key}=? '
    'ORDER BY p.display_name, p.id', (rid,))]


def _task_item(c, t, cid, work, live, blocked, count, worker, can_watch):
  """Shared record for the project list and single-task reads. Guests use a separate allowlist."""
  assignees = _principals(c, 'task_assignees', 'task_id', t['id'])
  leader = next((p for p in assignees if p['id'] == t['leader_principal_id']), None)
  if not leader and t['leader_principal_id']:
    lr = c.execute('SELECT id, handle, display_name, kind, role, avatar FROM principals WHERE id=?',
                   (t['leader_principal_id'],)).fetchone()
    leader = _person(lr) if lr else None
  item = dict(t)
  raw = {k: item.pop(k, None) for k in WATCHDOG_FIELDS}
  if item['kind'] == 'thread':
    item['priority'] = None
  elif can_watch:
    item['watchdog'] = watchdog_view(raw)
  return {
    **item, 'assignees': assignees,
    'leader': ({k: leader[k] for k in ('id', 'handle', 'display_name', 'role', 'avatar')} if leader else None),
    'conversation_id': cid, 'current_work': work, 'now': live, 'blocked_update': blocked,
    'history_count': count, 'active_worker': worker,
  }


class ProjectsMixin:
  def _ensure_group_conversation(self, c, kind, key, project_id, task_id, member_ids, now,
                                 *, return_removed=False):
    row = c.execute('SELECT * FROM conversations WHERE dm_pair_key=?', (key,)).fetchone()
    if not row:
      cid = c.execute(
        'INSERT INTO conversations(kind, dm_pair_key, project_id, task_id, created_at) VALUES (?,?,?,?,?)',
        (kind, key, project_id, task_id, now),
      ).lastrowid
    else:
      cid = row['id']
    owner = c.execute("SELECT id FROM principals WHERE kind='owner' AND status='admitted' LIMIT 1").fetchone()
    wanted = set(member_ids)
    if owner:
      wanted.add(owner['id'])
    existing = {r[0] for r in c.execute('SELECT principal_id FROM conversation_members WHERE conversation_id=?', (cid,))}
    removed = existing - wanted
    wakeups_changed = False
    c.executemany('INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)',
                  ((cid, pid) for pid in wanted - existing))
    if removed:
      c.executemany('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                    ((cid, pid) for pid in removed))
      removed_marks = ','.join('?' * len(removed))
      # A rejoin must not restore an individual allow or bypass a deny under Everyone.
      c.execute("DELETE FROM widget_collaborators WHERE effect='allow' AND message_id IN "
                f"(SELECT id FROM messages WHERE conversation_id=?) AND principal_id IN ({removed_marks})",
                (cid, *removed))
      marks = c.execute(
        'SELECT md.id, md.message_id FROM message_deliveries md JOIN messages m ON m.id=md.message_id '
        f"WHERE m.conversation_id=? AND md.state='waiting' AND md.recipient_id IN ({removed_marks})",
        (cid, *removed),
      ).fetchall()
      synced = []
      for d in marks:
        c.execute("UPDATE message_deliveries SET state='cancelled', state_reason='removed from chat', "
                  'cancelled_at=?, lease_id=NULL, lease_until=NULL WHERE id=?', (now, d['id']))
        if d['message_id'] not in synced:
          synced.append(d['message_id'])
      for mid in synced:
        self._sync_group_message_state(c, mid, now)
      self._revoke_widget_bots_for_removed_members_in_tx(c, cid, removed, now)
      wakeups_changed = self._retire_removed_schedules(c, cid, removed, now)
    return (cid, sorted(removed), wakeups_changed) if return_removed else cid

  def task_now(self, task_chats, board_agents=None, *, guest=False):
    """Project live, message-specific work into just the requested task chats."""
    c = self.db.conn
    members = {}
    for row in self._batched(
        "SELECT cm.conversation_id,p.id,p.handle,p.display_name,p.avatar FROM conversation_members cm "
        "JOIN principals p ON p.id=cm.principal_id JOIN presence pr ON pr.principal_id=p.id "
        "WHERE p.kind='agent' AND p.status='admitted' AND pr.online=1 AND cm.conversation_id IN ({marks})",
        task_chats.values(), c=c):
      _, chats = members.setdefault(row['id'], (
        {k: row[k] for k in ('id', 'handle', 'display_name')} | {'avatar': loads(row['avatar'])}, set()))
      chats.add(row['conversation_id'])
    now = self.now()
    result = {}
    for pid, (person, chats) in members.items():
      work = (board_agents.get(pid) if board_agents is not None else self.current_work(c, pid, self.presence_view(pid), now))
      if not work or not work['task']:
        continue
      tid, cid = work['task']['id'], work['conversation_id']
      if cid != task_chats.get(tid) or cid not in chats:
        continue
      mid = work['message_id']
      progress = c.execute(
        "SELECT phase,summary FROM delivery_progress WHERE message_id=? AND recipient_id=? AND phase!='done' "
        "UNION ALL SELECT mp.phase,mp.summary FROM message_progress mp JOIN messages m ON m.id=mp.message_id "
        "WHERE mp.message_id=? AND m.recipient_id=? AND mp.phase!='done' "
        "AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)", (mid, pid, mid, pid)).fetchone()
      summary = progress['summary'] if progress and (progress['summary'] or '').strip() else None
      sender = work.get('from')
      if progress and guest:
        summary = PHASE_LABELS[progress['phase']]
      replying_to = {'display_name': sender['display_name'] or sender['handle']} if sender and not summary else None
      result.setdefault(tid, []).append({'agent': person, 'summary': summary, 'since': work['since'], 'replying_to': replying_to})
    for workers in result.values():
      workers.sort(key=lambda w: (-w['since'], w['agent']['id']))
    return result

  def _block_updates(self, tids, *, shared_only=False):
    # Older 'status' rows represented both edits and notes. Credit one only if
    # its predecessor proves a transition. New edits record their origin.
    vis_clause = " AND COALESCE(b.visibility, 'shared')='shared'" if shared_only else ''
    rows = self._batched(HISTORY_SELECT + f"""
      WHERE h.id IN (SELECT MAX(b.id) FROM task_history b WHERE b.task_id IN ({{marks}})
        AND b.status='blocked'{vis_clause} AND (b.kind IN ('created','blocked','status_change') OR (b.kind='status' AND 'blocked' != (
          SELECT prev.status FROM task_history prev WHERE prev.task_id=b.task_id AND prev.id<b.id
          ORDER BY prev.id DESC LIMIT 1))) GROUP BY b.task_id)""", tids)
    return {e['task_id']: {'actor': e['actor'], 'at': e['created_at']} for e in _entries(self.db.conn, rows)}

  def projects_view(self, project_id=None, board_agents=None, actor=None, admin=False, *, allow_read_all=True):
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      query = 'SELECT * FROM projects'
      rows = c.execute(query + (' WHERE id=?' if project_id is not None else '') + ' ORDER BY id',
                       (project_id,) if project_id is not None else ())
      proj_convs = {r['project_id']: r['id'] for r in c.execute(
        "SELECT id, project_id FROM conversations WHERE kind='project' AND project_id IS NOT NULL")}
      task_convs = {r['task_id']: r['id'] for r in c.execute(
        "SELECT id, task_id FROM conversations WHERE kind='task' AND task_id IS NOT NULL" +
        (' AND project_id=?' if project_id is not None else ''), (project_id,) if project_id is not None else ())}
      live_chats = task_convs
      if actor is not None and (not allow_read_all or not can_read_all(actor, admin)):
        allowed = {r[0] for r in c.execute('SELECT conversation_id FROM conversation_members WHERE principal_id=?',
                                            (actor['id'],))}
        live_chats = {tid: cid for tid, cid in task_convs.items() if cid in allowed}
      live = self.task_now(live_chats, board_agents)
      result = []
      for project in rows:
        pid = project['id']
        members = _principals(c, 'project_members', 'project_id', pid)
        pm = next((p for p in members if p['id'] == project['pm_principal_id']), None)
        # The newest timeline row of each task (its current work) and the row count; never the full list.
        latest = {e['task_id']: e for e in _entries(c, c.execute(
          HISTORY_SELECT + ' WHERE h.id IN (SELECT MAX(id) FROM task_history WHERE task_id IN '
          '(SELECT id FROM tasks WHERE project_id=?) GROUP BY task_id)', (pid,)).fetchall(),
          attachments_root=self.settings.attachments_path)}
        task_rows = c.execute('SELECT * FROM tasks WHERE project_id=? ORDER BY id', (pid,)).fetchall()
        active = _people(c, [t['active_worker_principal_id'] for t in task_rows])
        blocked = self._block_updates([t['id'] for t in task_rows if t['status'] == 'blocked'])
        history_counts = {r[0]: r[1] for r in c.execute(
          'SELECT task_id, COUNT(*) FROM task_history WHERE task_id IN (SELECT id FROM tasks WHERE project_id=?) '
          'GROUP BY task_id', (pid,))}
        can_watch = actor is None or admin or self.watchdog_manager(c, actor, admin, project)
        tasks = [_task_item(c, t, task_convs.get(t['id']), latest.get(t['id']), live.get(t['id'], []),
                            blocked.get(t['id']), history_counts.get(t['id'], 0),
                            active.get(t['active_worker_principal_id']), can_watch) for t in task_rows]
        # Task #262: the newest CI run per task, for the Owner and the project's own agents; a task with no run
        # carries no `ci` key at all, and guests never reach this code (guest_projects_view).
        if actor is None or admin or actor['kind'] == 'owner' or (
            actor['kind'] == 'agent' and any(m['id'] == actor['id'] for m in members)):
          by_id = {t['id']: t for t in tasks}
          for tid, summary in latest_ci_by_task(c, pid, now=self.now()).items():
            if tid in by_id:
              by_id[tid]['ci'] = summary
        counts = dict.fromkeys(('total', *TASK_STATES), 0)
        for t in tasks:
          if t['kind'] == 'task':
            counts['total'] += 1
            counts[t['status']] += 1
        if actor is not None and actor['kind'] == 'agent':
          self._scrub_agent_task_views(
            c, actor, tasks,
            include_all=allow_read_all and can_read_all(actor, admin),
            allow_read_all=allow_read_all,
          )
        project_row = dict(project)
        wd_default = bool(project_row.pop('watchdog_default', 0))
        result.append({
          **project_row, **({'watchdog_default': wd_default} if can_watch else {}),
          'avatar': loads(project['avatar']), 'members': members, 'tasks': tasks, 'task_counts': counts,
          'conversation_id': proj_convs.get(pid),
          'pm': {k: pm[k] for k in ('id', 'handle', 'display_name', 'role', 'avatar')} if pm else None,
        })
      return result

  def task_detail(self, tid, actor):
    """Browser detail: authorize and resolve one task, including its latest visible work, in one snapshot."""
    with self.db.read() as c:
      guest = actor['kind'] == 'guest'
      if guest:
        chat = c.execute(GUEST_CHATS + " AND cv.kind='task' AND cv.task_id=?", (actor['id'], tid)).fetchone()
      elif actor['kind'] == 'owner':
        chat = c.execute("SELECT id FROM conversations WHERE kind='task' AND task_id=?", (tid,)).fetchone()
      else:
        raise ApiError(404, 'no_task', 'unknown task')
      if guest and not chat:
        raise ApiError(404, 'no_task', 'unknown task')
      t = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
      if not t:
        raise ApiError(404, 'no_task', 'unknown task')
      cid = chat['id'] if chat else None
      visible = " AND COALESCE(visibility, 'shared')='shared'" if guest else ''
      stats = c.execute('SELECT MAX(id), COUNT(*) FROM task_history WHERE task_id=?' + visible, (tid,)).fetchone()
      latest = _entries(c, c.execute(HISTORY_SELECT + ' WHERE h.id=?', (stats[0],)),
                        attachments_root=self.settings.attachments_path)
      work = latest[0] if latest else None
      live = self.task_now({tid: cid}, guest=guest).get(tid, []) if cid else []
      blocked = self._block_updates([tid], shared_only=guest).get(tid) if t['status'] == 'blocked' else None
      if guest:
        return self._guest_task_item(c, actor, t, cid, work, live, blocked, stats[1])
      worker = t['active_worker_principal_id']
      item = _task_item(c, t, cid, work, live, blocked, stats[1], _people(c, [worker]).get(worker), True)
      ci_summary = latest_ci_for_task(c, tid, now=self.now())
      if ci_summary:
        item['ci'] = ci_summary
      if t['kind'] == 'thread':  # Only the Owner can reach this branch of the detail endpoint.
        saved = c.execute('SELECT * FROM task_restore_settings WHERE task_id=?', (tid,)).fetchone()
        item['restore_preview'] = ({**{k: saved[k] for k in RESTORE_FIELDS},
                                    'watchdog_enabled': bool(saved['watchdog_enabled'])} if saved else None)
      return item

  @guest_output
  def _guest_task_item(self, c, guest, t, cid, work, live, blocked, count):
    # Match guest_projects_view without walking unrelated conversations or projecting an owner record.
    people = self._guest_task_people(c, cid)
    # Guest assignees retain the conversation member order, including the Owner when assigned.
    assigned = c.execute('SELECT p.id FROM task_assignees a JOIN principals p ON p.id=a.principal_id '
                         'WHERE a.task_id=? ORDER BY p.kind DESC, p.display_name, p.id', (t['id'],))
    return {
      'priority': None if t['kind'] == 'thread' else t['priority'],
      **{k: t[k] for k in ('id', 'kind', 'project_id', 'title', 'description', 'status', 'blocked_reason',
                            'created_at', 'updated_at')},
      'conversation_id': cid, 'assignees': [people[p['id']] for p in assigned if p['id'] in people],
      'leader': people.get(t['leader_principal_id']), 'active_worker': people.get(t['active_worker_principal_id']),
      'now': live, 'history_count': count,
      'blocked_update': {'at': blocked['at'], 'actor': people.get((blocked['actor'] or {}).get('id'))} if blocked else None,
      'current_work': self._guest_entry(c, guest['id'], work, people) if work else None,
    }

  def scoped_quotas(self, actor, admin, kind, scope_id):
    """Read leadership, membership and pool data under the same database lock."""
    with self.db.lock:
      c = self.db.conn
      # A role, assignment or admission may have changed since HTTP authentication.
      caller = c.execute("SELECT kind, role FROM principals WHERE id=? AND status='admitted'",
                         (actor['id'],)).fetchone()
      if actor['status'] != 'admitted' or not caller or caller['kind'] not in ('agent', 'owner'):
        raise ApiError(403, 'quota_forbidden', 'quota access requires an admitted leader')
      if kind == 'project':
        scope = c.execute('SELECT id, name AS title, pm_principal_id, NULL AS leader_principal_id '
                          'FROM projects WHERE id=?', (scope_id,)).fetchone()
        roster = 'SELECT principal_id FROM project_members WHERE project_id=? UNION SELECT ?'
      else:
        scope = c.execute('SELECT t.id, t.title, p.pm_principal_id, t.leader_principal_id, t.active_worker_principal_id '
                          'FROM tasks t JOIN projects p ON p.id=t.project_id WHERE t.id=?', (scope_id,)).fetchone()
        roster = 'SELECT principal_id FROM task_assignees WHERE task_id=? UNION SELECT ? UNION SELECT ?'
      if not scope:
        raise ApiError(404, 'no_' + kind, 'unknown ' + kind)
      scope_id = scope['id']
      owner = admin and caller['kind'] == 'owner'
      consul = caller['kind'] == 'agent' and caller['role'] == 'consul'
      if not (owner or consul or actor['id'] in (scope['pm_principal_id'], scope['leader_principal_id'])):
        raise ApiError(403, 'quota_forbidden', 'quota access requires leadership of this scope')
      ids = ((scope_id, scope['pm_principal_id']) if kind == 'project' else
             (scope_id, scope['leader_principal_id'], scope['active_worker_principal_id']))
      members, pools = self._quota_roster(c, roster, ids)
      return {'scope': {'kind': kind, 'id': scope_id, 'title': scope['title']}, 'members': members, 'pools': pools}

  def _quota_roster(self, c, roster, params):
    rows = c.execute(
      'SELECT a.id, a.handle, a.display_name, p.id AS pool_id, p.provider, COALESCE(p.name, p.label) AS pool_label, '
      'p.subscription, p.account_key, p.usage, p.reported_at, p.reporter_principal_id FROM principals a '
      'LEFT JOIN pools p ON p.id=a.pool_id '
      f"WHERE a.kind='agent' AND a.status='admitted' AND a.id IN ({roster}) ORDER BY a.id", params)
    members, pools = [], {}
    now = self.now()
    for row in rows:
      pid, pool_id = row['id'], row['pool_id']
      presence = self.presence_view(pid)
      if pool_id is not None and pool_id not in pools:
        is_local = is_local_pool_row(row)
        pools[pool_id] = {
          'id': pool_id, 'provider': row['provider'], 'label': row['pool_label'], 'subscription': row['subscription'],
          **({'pool_kind': 'local', 'local_info': extract_local_info(row['usage'])} if is_local else {}),
          'usage': None if is_local else _scoped_usage(loads(row['usage'], None)),
          'reported_at': row['reported_at'],
          'stale': self._pool_is_stale(c, pool_id, row['reporter_principal_id'], row['reported_at'], is_local, now),
          'member_ids': [],
        }
      pool = pools.get(pool_id)
      if pool is not None:
        pool['member_ids'].append(pid)
      members.append({
        'principal_id': pid, 'handle': row['handle'], 'display_name': row['display_name'],
        'online': presence['online'], 'effective_status': presence['effective_status'],
        'pool_id': pool_id, 'provider': row['provider'], 'pool_label': row['pool_label'],
        **({'pool_kind': 'local', 'local_info': pool['local_info']} if pool and pool.get('pool_kind') == 'local' else {}),
        'subscription': row['subscription'], 'usage': pool['usage'] if pool else None,
        'reported_at': row['reported_at'], 'stale': pool['stale'] if pool else None,
      })
    return members, list(pools.values())

  def task_candidates(self, actor, admin, scope, scope_id, query):
    with self.db.lock:
      c = self.db.conn
      excluded = ()
      if scope == 'task':
        task = c.execute('SELECT project_id,leader_principal_id FROM tasks WHERE id=?', (scope_id,)).fetchone()
        if not task:
          raise ApiError(404, 'no_task', 'unknown task')
        scope_id = task['project_id']
      project = c.execute('SELECT * FROM projects WHERE id=?', (scope_id,)).fetchone()
      if not project:
        raise ApiError(404, 'no_project', 'unknown project')
      self._project_access(c, actor, admin, project, 'create_task')
      options = {k: query[k] for k in ('pool_id', 'provider') if k in query}
      if 'pool_id' in options:
        try:
          options['pool_id'] = int(options['pool_id'])
        except ValueError:
          raise ApiError(422, 'bad_auto_assign', 'pool_id must be a positive integer') from None
      for flag in ('exclude_current', 'allow_hot_fallback'):
        if flag in query and query[flag] not in ('0', '1'):
          raise ApiError(422, 'bad_auto_assign', f'{flag} must be 0 or 1')
      if scope == 'task' and query.get('exclude_current', '1') == '1':
        excluded = (task['leader_principal_id'],)
      options['allow_hot_fallback'] = query.get('allow_hot_fallback') == '1'
      return {'candidates': self._intake_candidates(c, project['id'], exclude_principal_ids=excluded,
                                                     **_intake_options(options))}

  def _project_access(self, c, actor, admin, project, action, task_id=None, *, allow_read_all=True):
    if not allow_read_all and not admin:
      if not project or not c.execute(
          'SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
          (project['id'], actor['id']),
      ).fetchone():
        raise ApiError(403, 'project_forbidden', 'project membership required')
    if admin or c.execute("SELECT 1 FROM principals WHERE id=? AND role IN ('senator','consul') AND status='admitted'",
                          (actor['id'],)).fetchone():
      return
    if project and project['pm_principal_id'] == actor['id'] and c.execute(
        "SELECT 1 FROM principals WHERE id=? AND status='admitted'", (actor['id'],)).fetchone():
      return
    if action == 'edit_task' and c.execute(
        'SELECT 1 FROM task_assignees WHERE task_id=? AND principal_id=?', (task_id, actor['id'])).fetchone():
      return
    raise ApiError(403, 'project_forbidden', 'insufficient project permissions')

  def _set_members(self, c, pid, pm, member_ids, now):
    existing = {r[0] for r in c.execute('SELECT principal_id FROM project_members WHERE project_id=?', (pid,))}
    wanted = existing.copy() if member_ids is None else _ids(member_ids, 'members')
    if pm is not None:
      wanted.update(_ids([pm], 'members'))
    for person in wanted - existing:
      if not c.execute("SELECT 1 FROM principals WHERE id=? AND status='admitted' "
                       "AND kind IN ('owner','agent')", (person,)).fetchone():
        raise ApiError(422, 'bad_members', 'members must be the Owner or admitted agents')
      c.execute('INSERT INTO project_members(project_id, principal_id, joined_at) VALUES (?, ?, ?)',
                (pid, person, now))
    removed = existing - wanted
    if removed:
      c.executemany('DELETE FROM project_members WHERE project_id=? AND principal_id=?',
                    ((pid, person) for person in removed))
      # Validate the final set even when one update removes several co-assignees.
      if c.execute("""SELECT 1 FROM tasks t WHERE project_id=? AND status NOT IN ('done','cancelled') AND NOT EXISTS
          (SELECT 1 FROM task_assignees a JOIN project_members m ON m.principal_id=a.principal_id
           WHERE a.task_id=t.id AND m.project_id=t.project_id) LIMIT 1""", (pid,)).fetchone():
        raise ApiError(409, 'member_has_sole_task', 'reassign unfinished tasks before removing members')
      c.executemany("""DELETE FROM task_assignees WHERE principal_id=? AND task_id IN
          (SELECT id FROM tasks WHERE project_id=? AND status NOT IN ('done','cancelled'))""", ((p, pid) for p in removed))
    c.execute("UPDATE project_members SET role=CASE WHEN principal_id=? THEN 'pm' ELSE 'member' END "
              'WHERE project_id=?', (pm, pid))

  def _project_avatar(self, admin, old, data):
    """The stored avatar after a save (Task #24): the owner's choice, in the principals.avatar format
    (null clears it, back to initials and a stable color). Only the owner (admin) changes it; anyone else,
    even the project's manager, gets 403, except for sending back the current value, a no-op."""
    current = old['avatar'] if old else None
    if 'avatar' not in data:
      return current
    if not admin:
      if data['avatar'] != loads(current):
        raise ApiError(403, 'project_avatar_forbidden', 'only the owner can change a project avatar')
      return current
    return clean_avatar(data['avatar'])

  def upload_project_avatar(self, pid, data):
    """An uploaded picture for a project (owner only, like principals): stored the same way, the project
    keeps its icon and color, only `image` changes, and a `project` event refreshes the boards."""
    def saved(c):
      c.execute('UPDATE projects SET updated_at=? WHERE id=?', (self.now(), pid))
      self.events.append(c, 'project', id=pid, project_id=pid)
    return self._store_avatar(data, 'projects', pid, ApiError(404, 'no_project', 'unknown project'), saved)

  def save_project(self, actor, admin, data, pid=None):
    now = self.now()
    with self.db.tx() as c:
      old = c.execute('SELECT * FROM projects WHERE id=?', (pid,)).fetchone() if pid is not None else None
      if pid is not None and not old:
        raise ApiError(404, 'no_project', 'unknown project')
      self._project_access(c, actor, admin, old, 'edit_project')
      self.watchdog_gate(c, actor, admin, old, data, ('watchdog_default',))
      if 'watchdog_default' in data and type(data['watchdog_default']) is not bool:
        raise ApiError(422, 'bad_watchdog', 'watchdog_default must be true or false')
      wd_default = int(data['watchdog_default']) if 'watchdog_default' in data else (old['watchdog_default'] if old else 0)
      fields = {**(dict(old) if old else {}), **data}
      name = _text(fields.get('name'), 'name', required=True)
      description = _text(fields.get('description'), 'description')
      status = _state(fields.get('status', 'active'), PROJECT_STATES)
      pm = fields.get('pm_principal_id')
      if pm is not None:
        _ids([pm], 'members')
        if not c.execute("SELECT 1 FROM principals WHERE id=? AND status='admitted' "
                         "AND kind IN ('owner','agent')", (pm,)).fetchone():
          raise ApiError(422, 'bad_members', 'the project manager must be the Owner or an admitted agent')
      if 'member_ids' in data and data['member_ids'] is None:
        raise ApiError(422, 'bad_members', 'expected a list of principal IDs')
      avatar = self._project_avatar(admin, old, data)
      if old:
        c.execute('UPDATE projects SET name=?, description=?, status=?, pm_principal_id=?, avatar=?, watchdog_default=?, '
                  'updated_at=? WHERE id=?', (name, description, status, pm, avatar, wd_default, now, pid))
        if status == 'archived' and old['status'] != 'archived':
          self._revoke_widget_bots_for_project_in_tx(c, pid, now, reason='conversation_archived')
      else:
        slug = data.get('slug')
        if slug is None:
          slug = re.sub(r'[^\w]+', '-', unicodedata.normalize('NFKC', name).casefold()).strip('-')
        if not isinstance(slug, str) or not re.fullmatch(r'[\w]+(?:-[\w]+)*', slug) or len(slug) > 128:
          raise ApiError(422, 'bad_slug', 'provide a slug with words separated by hyphens')
        if c.execute('SELECT 1 FROM projects WHERE slug=?', (slug,)).fetchone():
          raise ApiError(409, 'slug_exists', 'project slug already exists')
        pid = c.execute('INSERT INTO projects(slug,name,description,status,pm_principal_id,avatar,created_at,updated_at,'
                        'watchdog_default) VALUES (?,?,?,?,?,?,?,?,?)',
                        (slug, name, description, status, pm, avatar, now, now, wd_default)).lastrowid
      # Removing members drops them from unfinished tasks and may promote another lead: keep a before
      # picture, so each task whose assignees or lead changed gets an "assignees" timeline row.
      before = {t['id']: ({r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (t['id'],))},
                          t['leader_principal_id'], t['status'])
                for t in c.execute('SELECT id, leader_principal_id, status FROM tasks WHERE project_id=?', (pid,)).fetchall()}
      self._set_members(c, pid, pm, data.get('member_ids'), now)
      proj_members = {r[0] for r in c.execute('SELECT principal_id FROM project_members WHERE project_id=?', (pid,))}
      cid, proj_removed, wakeups_changed = self._ensure_group_conversation(
        c, 'project', f'project:{pid}', pid, None, proj_members, now, return_removed=True,
      )
      for t in c.execute('SELECT id, leader_principal_id FROM tasks WHERE project_id=?', (pid,)).fetchall():
        tid = t['id']
        assignees = {r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (tid,))}
        leader = t['leader_principal_id']
        if assignees and leader not in assignees:
          leader = min(assignees)
          c.execute('UPDATE tasks SET leader_principal_id=? WHERE id=?', (leader, tid))
        was = before.get(tid)
        if was and assignees and (assignees != was[0] or leader != was[1]):
          # A structural change like any edit: a new version (so an older task view never wins a tie), a
          # timeline row, and a task-level event so an open History dialog for it refreshes. Someone who
          # left the task is no longer working on it.
          was_active = c.execute('SELECT active_worker_principal_id FROM tasks WHERE id=?', (tid,)).fetchone()[0]
          c.execute('UPDATE tasks SET version=version+1, updated_at=?, active_worker_principal_id=CASE WHEN '
                    f"active_worker_principal_id IN ({','.join('?' * len(assignees))}) THEN active_worker_principal_id "
                    'ELSE NULL END WHERE id=?', (now, *assignees, tid))
          gone = was_active is not None and was_active not in assignees
          _record(c, tid, 'assignees', _assignee_summary(c, assignees, leader), 'After a project membership change.',
                  was[2], actor['id'], now, handoff=(was_active, None) if gone else None, stage='note')
          self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid, action='task_history')
        task_members = set(assignees) | ({pm} if pm is not None else set())
        t_cid, t_removed, retired = self._ensure_group_conversation(
          c, 'task', f'task:{tid}', pid, tid, task_members, now, return_removed=True,
        )
        wakeups_changed |= retired
        self.events.append(c, 'conversation', id=t_cid, conversation_id=t_cid, project_id=pid, task_id=tid,
                           **({'removed_member_ids': t_removed} if t_removed else {}))
      self.events.append(c, 'project', id=pid, project_id=pid)
      self.events.append(c, 'conversation', id=cid, conversation_id=cid, project_id=pid,
                         **({'removed_member_ids': proj_removed} if proj_removed else {}))
      self._questions_touch(c, project_id=pid)
      if wakeups_changed:
        self.events.append(c, 'wakeup')
      project = self.projects_view(pid, actor=actor, admin=admin)[0]
    if wakeups_changed:
      self._refresh_committed_wakeups()
    self.events.notify()
    self._widget_bot_notify()
    return {'project': project}

  def _record_task_save(self, c, tid, old, status, blocked_reason, assignees, current, leader_id, note, detail,
                        actor, now, active_id=None, *, task_kind, stage=None, verdict=None, source_message_id=None,
                        artifact_refs=None, visibility='shared', idempotency_key=None):
    """One timeline row per save at most: creation always; an edit only with an explicit note, structured
    timeline metadata, or when the status, the blocked reason (while blocked), the assignees and leader,
    or the active worker change (a handoff, Task #21: a row each time)."""
    converting = old is not None and old['kind'] != task_kind
    if idempotency_key is not None and c.execute(
        'SELECT 1 FROM task_history WHERE task_id=? AND idempotency_key=?', (tid, idempotency_key)).fetchone():
      if converting or (old and task_kind == 'thread' and old['status'] != status):
        raise ApiError(409, 'idempotency_conflict', 'use a fresh key for a lifecycle change')
      return None
    if not old:
      eff_stage, eff_verdict = infer_save_stage_verdict(c, tid, None, status, False, stage, verdict)
      return _record(c, tid, 'created', note or ('Thread created' if task_kind == 'thread' else 'Task created'), detail, status, actor['id'], now,
                     handoff=(None, active_id) if active_id is not None else None,
                     stage=eff_stage, verdict=eff_verdict, source_message_id=source_message_id,
                     artifact_refs=artifact_refs, visibility=visibility, idempotency_key=idempotency_key)
    kinds, parts = [], []
    was_reason = old['blocked_reason'] if old['status'] == 'blocked' else None
    reason_changed = not converting and status == 'blocked' and bool(blocked_reason) and blocked_reason != was_reason
    # Still blocked, but the reason was removed: the old reason must not stay the current work.
    reason_cleared = status == 'blocked' and old['status'] == 'blocked' and bool(was_reason) and not blocked_reason
    if converting:
      kinds.append('status_change')
      parts.append(f"Converted {old['kind'].title()} to {task_kind.title()} ({STATUS_LABELS[status]})")
    elif old['status'] != status:
      kinds.append('status_change')
      parts.append(f"Status: {STATUS_LABELS.get(old['status'], old['status'])} \u2192 {STATUS_LABELS.get(status, status)}")
    if reason_changed:
      kinds.insert(0, 'blocked')
      parts.append('Blocked: ' + blocked_reason)
    elif reason_cleared:
      kinds.insert(0, 'blocked')
      parts.append('Blocked reason cleared')
    if assignees != current or leader_id != old['leader_principal_id']:
      kinds.append('assignees')
      parts.append(_assignee_summary(c, assignees, leader_id))
    handoff = None
    if active_id != old['active_worker_principal_id']:
      handoff = (old['active_worker_principal_id'], active_id)
      kinds.append('handoff')
      if not parts:                     # a handoff alone: its own words are the summary (and the card's line)
        parts.append(_handoff_summary(c, *handoff))
    has_structured = any(x is not None for x in (stage, verdict, source_message_id, artifact_refs))
    if converting:
      # Reinstating a prior status is neither a new release nor an unblock.
      eff_stage, eff_verdict = stage or 'note', verdict
    else:
      eff_stage, eff_verdict = infer_save_stage_verdict(c, tid, old, status, reason_changed, stage, verdict)
    if note and (converting or (task_kind == 'thread' and old['status'] != status)):
      note = parts[0] + ': ' + note
    if note:
      return _record(c, tid, kinds[0] if kinds else 'note', note, detail, status, actor['id'], now, handoff=handoff,
                     stage=eff_stage, verdict=eff_verdict, source_message_id=source_message_id,
                     artifact_refs=artifact_refs, visibility=visibility, idempotency_key=idempotency_key)
    elif kinds:
      return _record(c, tid, kinds[0], '; '.join(parts), detail or (blocked_reason if reason_changed else None), status,
                     actor['id'], now, handoff=handoff, stage=eff_stage, verdict=eff_verdict,
                     source_message_id=source_message_id, artifact_refs=artifact_refs,
                     visibility=visibility, idempotency_key=idempotency_key)
    elif has_structured:
      return _record(c, tid, 'milestone', default_timeline_summary(eff_stage, eff_verdict), detail, status,
                     actor['id'], now, stage=eff_stage, verdict=eff_verdict,
                     source_message_id=source_message_id, artifact_refs=artifact_refs,
                     visibility=visibility, idempotency_key=idempotency_key)

  def _people_for_task_viewer(self, c, viewer):
    if viewer is None or viewer['kind'] != 'agent':
      return _all_people(c)
    rows = c.execute(
      'SELECT id, kind, handle, display_name, avatar, role, status FROM principals '
      "WHERE (kind != 'guest' AND kind != 'system') OR id IN (" + AGENT_SHARED_GUESTS + ') '
      "ORDER BY CASE WHEN status='admitted' THEN 0 ELSE 1 END, "
      'CASE WHEN status=\'admitted\' THEN id ELSE -id END',
      (viewer['id'],),
    ).fetchall()
    return [{'id': r['id'], 'kind': r['kind'], 'handle': r['handle'], 'display_name': r['display_name'],
             'avatar': loads(r['avatar']), 'role': r['role'], 'status': r['status']}
            for r in rows]

  def _agent_can_view_conv(self, c, viewer, cid, conv_kind=None, *, include_all=None, allow_read_all=True):
    if cid is None:
      return False
    if conv_kind is None:
      row = c.execute('SELECT kind FROM conversations WHERE id=?', (cid,)).fetchone()
      conv_kind = row['kind'] if row else None
    if conv_kind is None:
      return False
    read_all = (
      False if not allow_read_all
      else (can_read_all(viewer, False) if include_all is None else bool(include_all))
    )
    return self._agent_spectator(c, viewer, read_all) or (
      conv_kind not in ('human_dm', 'agent_guest') and self._can_chat(c, cid, viewer))

  def task_history(self, tid, include_people=True, viewer=None):
    """The full timeline of one task, oldest first."""
    with self.db.read() as c:
      if not c.execute('SELECT 1 FROM tasks WHERE id=?', (tid,)).fetchone():
        raise ApiError(404, 'no_task', 'unknown task')
      rows = c.execute(HISTORY_SELECT + ' WHERE h.task_id=? ORDER BY h.id', (tid,)).fetchall()
      result = {'task_id': tid, 'history': _entries(c, rows, attachments_root=self.settings.attachments_path)}
      if include_people:
        result['people'] = self._people_for_task_viewer(c, viewer)
      return result

  def _origin_view(self, c, origin_message_id):
    if origin_message_id is None:
      return None
    row = c.execute(
      'SELECT m.id, m.conversation_id, m.created_at, '
      'p.id AS actor_id, p.handle AS actor_handle, p.display_name AS actor_name, '
      'p.kind AS actor_kind, p.avatar AS actor_avatar, p.role AS actor_role, p.status AS actor_status '
      'FROM messages m LEFT JOIN principals p ON p.id=m.sender_id WHERE m.id=?',
      (origin_message_id,),
    ).fetchone()
    if not row:
      return None
    actor = None
    if row['actor_id'] is not None:
      actor = {'id': row['actor_id'], 'kind': row['actor_kind'], 'handle': row['actor_handle'],
               'display_name': row['actor_name'], 'avatar': loads(row['actor_avatar']),
               'role': row['actor_role'], 'status': row['actor_status']}
    return {'message_id': row['id'], 'conversation_id': row['conversation_id'],
            'created_at': row['created_at'], 'actor': actor}

  def _scrub_agent_timeline(self, c, viewer, entries, origin=None, task_meta=None,
                            *, include_all=None, allow_read_all=True):
    if not viewer or viewer['kind'] != 'agent':
      return origin, entries
    read_all = (
      False if not allow_read_all
      else (can_read_all(viewer, False) if include_all is None else bool(include_all))
    )

    conv_ids = [e.get('source_conversation_id') for e in entries if e.get('source_conversation_id') is not None]
    if origin and origin.get('conversation_id') is not None:
      conv_ids.append(origin['conversation_id'])
    conv_kinds = {}
    uniq = tuple(dict.fromkeys(conv_ids))
    if uniq:
      rows = c.execute(f"SELECT id, kind FROM conversations WHERE id IN ({','.join('?' * len(uniq))})", uniq).fetchall()
      conv_kinds = {r['id']: r['kind'] for r in rows}
    refs = [e.get('source_message_id') for e in entries]
    if origin:
      refs.append(origin.get('message_id'))
    hidden = self._hidden_quiet_ids(c, viewer, refs)
    if origin and (origin.get('message_id') in hidden or not self._agent_can_view_conv(
        c, viewer, origin.get('conversation_id'), conv_kinds.get(origin.get('conversation_id')),
        include_all=read_all, allow_read_all=allow_read_all)):
      origin = None
      if task_meta is not None:
        task_meta['origin_message_id'] = None
    elif origin is None and not allow_read_all and task_meta is not None:
      task_meta['origin_message_id'] = None
    aids = set()
    for e in entries:
      art = e.get('artifact_refs')
      if not isinstance(art, dict):
        continue
      for aid in art.get('attachment_ids') or ():
        if type(aid) is int:
          aids.add(aid)
      for att in art.get('attachments') or ():
        if isinstance(att, dict) and type(att.get('id')) is int:
          aids.add(att['id'])
    allowed_att = set()
    if aids:
      read_all = self._agent_spectator(c, viewer, read_all)
      rows = c.execute(
        f'WITH resolved AS ('
        f'  SELECT a.id, a.uploader_id, '
        f'    COALESCE(m.conversation_id, '
        f'      (SELECT wm.conversation_id FROM widget_attachments wa '
        f'       JOIN messages wm ON wm.id=wa.widget_message_id '
        f'       WHERE wa.attachment_id=a.id ORDER BY wa.widget_message_id ASC LIMIT 1)'
        f'    ) AS resolved_cid '
        f'  FROM attachments a '
        f'  LEFT JOIN message_attachments ma ON ma.attachment_id=a.id '
        f'  LEFT JOIN messages m ON m.id=ma.message_id '
        f'  WHERE a.id IN ({",".join("?" * len(aids))})'
        f') '
        f'SELECT resolved.id, resolved.uploader_id, resolved.resolved_cid AS conversation_id, '
        f'cv.kind AS conv_kind FROM resolved LEFT JOIN conversations cv ON cv.id=resolved.resolved_cid',
        tuple(aids),
      ).fetchall()
      by_id = {}
      for r in rows:
        by_id.setdefault(r['id'], []).append(r)
      for aid, group in by_id.items():
        attached = [r for r in group if r['conversation_id'] is not None]
        if not attached:
          if group[0]['uploader_id'] == viewer['id']:
            allowed_att.add(aid)
        elif read_all or (all(r['conv_kind'] not in ('human_dm', 'agent_guest') for r in attached)
                          and any(self._can_chat(c, r['conversation_id'], viewer) for r in attached)):
          allowed_att.add(aid)
    out = []
    for e in entries:
      src_cid = e.get('source_conversation_id')
      src_mid = e.get('source_message_id')
      if src_mid in hidden or ((src_cid is not None or src_mid is not None) and not self._agent_can_view_conv(
          c, viewer, src_cid, conv_kinds.get(src_cid), include_all=read_all, allow_read_all=allow_read_all)):
        src_cid = None
        src_mid = None
      art = e.get('artifact_refs')
      new_art = art
      if isinstance(art, dict):
        kept_aids = [aid for aid in (art.get('attachment_ids') or ()) if aid in allowed_att]
        kept_atts = [a for a in (art.get('attachments') or ()) if a.get('id') in allowed_att] if 'attachments' in art else None
        candidate = {'commit': art.get('commit'), 'branch': art.get('branch'), 'tag': art.get('tag'), 'attachment_ids': kept_aids}
        if kept_atts is not None:
          candidate['attachments'] = kept_atts
        new_art = candidate if any((candidate['commit'], candidate['branch'], candidate['tag'],
                                    candidate['attachment_ids'], candidate.get('attachments'))) else None
      if src_cid != e.get('source_conversation_id') or src_mid != e.get('source_message_id') or new_art is not art:
        out.append({**e, 'source_message_id': src_mid, 'source_conversation_id': src_cid, 'artifact_refs': new_art})
      else:
        out.append(e)
    return origin, out

  def _scrub_agent_task_views(self, c, viewer, tasks, *, include_all=None, allow_read_all=True):
    """Strip hidden/unpermitted origin/current_work metadata from task summaries for agent viewers."""
    if not viewer or viewer['kind'] != 'agent' or not tasks:
      return tasks
    read_all = (
      False if not allow_read_all
      else (can_read_all(viewer, False) if include_all is None else bool(include_all))
    )
    origin_ids = tuple(dict.fromkeys(
      t['origin_message_id'] for t in tasks if type(t.get('origin_message_id')) is int
    ))
    readable_origins = set()
    seen_rows = set()
    if origin_ids:
      rows = c.execute(
        f'SELECT m.id, m.conversation_id, cv.kind AS conv_kind FROM messages m '
        f'JOIN conversations cv ON cv.id=m.conversation_id '
        f"WHERE m.id IN ({','.join('?' * len(origin_ids))})",
        origin_ids,
      ).fetchall()
      seen_rows = {r['id'] for r in rows}
      readable_origins = {
        r['id'] for r in rows
        if self._agent_can_view_conv(
          c, viewer, r['conversation_id'], r['conv_kind'],
          include_all=read_all, allow_read_all=allow_read_all,
        )
      }
      readable_origins.difference_update(self._hidden_quiet_ids(c, viewer, readable_origins))
    for t in tasks:
      oid = t.get('origin_message_id')
      if type(oid) is int and ((oid in seen_rows or not allow_read_all) and oid not in readable_origins):
        t['origin_message_id'] = None
      for key in ('current_work', 'blocked_update'):
        update = t.get(key)
        if isinstance(update, dict):
          _, [t[key]] = self._scrub_agent_timeline(
            c, viewer, [update], include_all=read_all, allow_read_all=allow_read_all,
          )
    return tasks

  def task_timeline(self, tid, viewer=None, *, include_all=None, require_membership=False, allow_read_all=True,
                    mcp_read_all=False, _turns=None):
    """Structured execution timeline, phase durations, and audit metrics for one task."""
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      row = c.execute(
        'SELECT t.*, p.name AS project_name, cv.id AS conversation_id '
        'FROM tasks t JOIN projects p ON p.id=t.project_id '
        "LEFT JOIN conversations cv ON cv.kind='task' AND cv.task_id=t.id "
        'WHERE t.id=?',
        (tid,),
      ).fetchone()
      if not row:
        raise ApiError(404, 'no_task', 'unknown task')
      if require_membership and (
        viewer is None
        or c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                     (row['project_id'], viewer['id'])).fetchone() is None
      ):
        raise ApiError(403, 'project_forbidden', 'project membership required')
      task_meta = {
        'id': row['id'], 'project_id': row['project_id'], 'project_name': row['project_name'],
        'kind': row['kind'], 'title': row['title'], 'status': row['status'],
        'priority': None if row['kind'] == 'thread' else row['priority'],
        'conversation_id': row['conversation_id'], 'origin_message_id': row['origin_message_id'],
        'blocked_reason': row['blocked_reason'],
        'created_at': row['created_at'], 'started_at': row['started_at'],
        'completed_at': row['completed_at'], 'updated_at': row['updated_at'],
      }
      origin = self._origin_view(c, row['origin_message_id'])
      rows = c.execute(HISTORY_SELECT + ' WHERE h.task_id=? ORDER BY h.id', (tid,)).fetchall()
      entries = _entries(c, rows, attachments_root=self.settings.attachments_path, structured=True)
      # Task #242: an opted-in Remote MCP Senator reads like a local Senator, but never through the shared cache.
      scrub_allow = allow_read_all or mcp_read_all
      eff_read_all = True if mcp_read_all else (
        False if not allow_read_all
        else (can_read_all(viewer, False) if include_all is None else bool(include_all))
      )
      origin, entries = self._scrub_agent_timeline(
        c, viewer, entries, origin=origin, task_meta=task_meta,
        include_all=eff_read_all, allow_read_all=scrub_allow,
      )
      now = self.now()
      metrics = compute_timeline_metrics(task_meta, origin, entries, now)
      if viewer and viewer['kind'] == 'agent':
        viewer_scope = f"{'agent' if allow_read_all and not mcp_read_all else 'mcp-agent'}:{viewer['id']}"
      else:
        viewer_scope = 'owner'
      people = self._people_for_task_viewer(c, viewer)
      visible_people_ids = ({p['id'] for p in people}
                            if viewer and viewer['kind'] == 'agent' else None)
      gantt_cid = row['conversation_id']
      if viewer and viewer['kind'] == 'agent' and gantt_cid is not None:
        if not self._agent_can_view_conv(
            c, viewer, gantt_cid, 'task', include_all=eff_read_all, allow_read_all=scrub_allow):
          gantt_cid = None
      ci_projects = self._ci_visible_projects(c, viewer, viewer is None)     # None: the Owner, every project
      gantt = load_gantt_timeline(
        c, task_meta, origin, entries, metrics, now,
        conversation_id=gantt_cid,
        viewer_scope=viewer_scope,
        cache_ns=getattr(self.db, 'cache_token', None) if allow_read_all and not mcp_read_all else None,
        visible_people_ids=visible_people_ids,
        allow_release_ref=True,
        include_ci=ci_projects is None or row['project_id'] in ci_projects,
        turn_sink=_turns,
      )
      # Check evidence against current membership even on a cache hit. Span marks never contain evidence.
      if viewer and viewer['kind'] == 'agent' and gantt.get('corrections'):
        permitted = set()
        for e in c.execute('SELECT DISTINCT m.id, m.conversation_id, cv.kind FROM task_gantt_corrections gc '
                           'JOIN messages m ON m.id=gc.evidence_message_id JOIN conversations cv ON cv.id=m.conversation_id '
                           'WHERE gc.task_id=?', (tid,)):
          if self._agent_can_view_conv(c, viewer, e['conversation_id'], e['kind'],
                                       include_all=eff_read_all, allow_read_all=scrub_allow):
            permitted.add(e['id'])
        permitted.difference_update(self._hidden_quiet_ids(c, viewer, permitted))
        for entry in gantt['corrections']:
          if entry.get('evidence_message_id') not in permitted:
            entry.pop('evidence_message_id', None)
      return {
        'task': task_meta,
        'origin': origin,
        **metrics,
        'gantt': gantt,
        'entries': entries,
        'people': people,
      }

  def add_task_history(self, actor, admin, tid, data, *, allow_read_all=True):
    """A milestone (or status or note) line posted by someone who may edit the task."""
    now = self.now()
    with self.db.tx() as c:
      task = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
      if not task:
        raise ApiError(404, 'no_task', 'unknown task')
      pid = task['project_id']
      project = c.execute('SELECT * FROM projects WHERE id=?', (pid,)).fetchone()
      self._project_access(c, actor, admin, project, 'edit_task', tid, allow_read_all=allow_read_all)
      if not isinstance(data, dict):
        raise ApiError(422, 'bad_body', 'expected a JSON object')
      idem_key = validate_idempotency_key(data.get('idempotency_key'))
      if idem_key is not None:
        existing = c.execute(HISTORY_SELECT + ' WHERE h.task_id=? AND h.idempotency_key=?', (tid, idem_key)).fetchone()
        if existing:
          entry = _entries(c, [existing])[0]
          t_entry = _entries(c, [existing], attachments_root=self.settings.attachments_path, structured=True)[0]
          _, [t_entry] = self._scrub_agent_timeline(c, actor, [t_entry], allow_read_all=allow_read_all)
          view = next(t for t in self.projects_view(
            pid, actor=actor, admin=admin, allow_read_all=allow_read_all,
          )[0]['tasks'] if t['id'] == tid)
          if not allow_read_all:
            self._scrub_agent_task_views(c, actor, [view], allow_read_all=False)
          return {'entry': entry, 'timeline_entry': t_entry, 'task': view, 'idempotent': True}
      summary = _history_text(data.get('summary'), 'summary', SUMMARY_MAX, required=True)
      detail = _history_text(data.get('detail'), 'detail', DETAIL_MAX)
      # Omitted or null means a milestone; anything else (false, 0, [], {} included) must name a kind.
      kind = data.get('kind')
      if kind is None:
        kind = 'milestone'
      elif not isinstance(kind, str) or kind not in POSTED_KINDS:
        raise ApiError(422, 'bad_kind', 'kind must be milestone, status or note')
      stage = validate_stage(data.get('stage'))
      verdict = validate_verdict(data.get('verdict'))
      visibility = validate_visibility(data.get('visibility'))
      source_message_id = validate_message_ref(
        c, self, actor, admin, data.get('source_message_id'), 'source_message_id', allow_read_all=allow_read_all,
      )
      artifact_refs = validate_artifact_refs(c, self, actor, admin, data.get('artifact_refs'))
      allowed_assignees = {r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (tid,))}
      workers = None
      if data.get('worker_ids') is not None:
        workers = _worker_list(data['worker_ids'], allowed_assignees | {actor['id']})
      handoff = None
      if 'handoff_to' in data:
        target = data['handoff_to']
        if target is not None:
          if task['kind'] == 'thread':
            raise ApiError(422, 'bad_thread', 'a Thread cannot carry an active workflow')
          if type(target) is not int or not 0 < target < 2**63:
            raise ApiError(422, 'bad_handoff_to', 'handoff_to must be a principal ID or null')
          if target not in allowed_assignees:
            raise ApiError(422, 'bad_active_worker', 'the active worker must be one of the task assignees')
        if target != task['active_worker_principal_id']:
          handoff = (task['active_worker_principal_id'], target)
          c.execute('UPDATE tasks SET active_worker_principal_id=?, version=version+1, updated_at=? WHERE id=?',
                    (target, now, tid))
      hid = _record(c, tid, kind, summary, detail, task['status'], actor['id'], now, workers, handoff=handoff,
                    stage=stage, verdict=verdict, source_message_id=source_message_id,
                    artifact_refs=artifact_refs, visibility=visibility, idempotency_key=idem_key)
      c.execute('UPDATE tasks SET updated_at=? WHERE id=?', (now, tid))
      c.execute('UPDATE projects SET updated_at=? WHERE id=?', (now, pid))
      self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid,
                         action='task_history', visibility=visibility)
      row = c.execute(HISTORY_SELECT + ' WHERE h.id=?', (hid,)).fetchone()
      entry = _entries(c, [row])[0]
      t_entry = _entries(c, [row], attachments_root=self.settings.attachments_path, structured=True)[0]
      _, [t_entry] = self._scrub_agent_timeline(c, actor, [t_entry], allow_read_all=allow_read_all)
      view = next(t for t in self.projects_view(
        pid, actor=actor, admin=admin, allow_read_all=allow_read_all,
      )[0]['tasks'] if t['id'] == tid)
      if not allow_read_all:
        self._scrub_agent_task_views(c, actor, [view], allow_read_all=False)
    self.events.notify()
    self.note_wakeup_signal()
    return {'entry': entry, 'timeline_entry': t_entry, 'task': view}

  def _task_settings(self, c, actor, admin, project, old, data, kind):
    """Resolve protected settings once under the save transaction, including implicit changes."""
    converting = old is not None and old['kind'] != kind
    self.watchdog_gate(c, actor, admin, project, data)
    if any(k.startswith(('restore', 'saved_', 'snapshot', 'thread_', 'task_restore')) for k in data):
      raise ApiError(422, 'bad_restore', 'restore settings are managed by the server')
    if (kind == 'thread' or converting) and any(
        k in data for k in ('active_worker_id', 'active_worker_principal_id', 'handoff_to', 'auto_assign')):
      raise ApiError(422, 'bad_thread', 'a Thread cannot carry an active workflow')
    saved = None
    if kind == 'thread':
      if any(k in data for k in ('priority', 'blocked_reason', 'reason', 'watchdog_enabled', 'watchdog_idle_sec')):
        raise ApiError(422, 'bad_thread', 'omit task-only fields on a Thread')
      default = old['status'] if old else 'open'
      if converting:
        default = 'closed' if old['status'] in ('done', 'cancelled') else 'open'
      status = _state(data.get('status', default), THREAD_STATES)
      priority, blocked_reason = 0, None
      wd_enabled, wd_idle = clean_watchdog_fields({})
    else:
      if converting:
        saved = c.execute('SELECT * FROM task_restore_settings WHERE task_id=?', (old['id'],)).fetchone()
      # A direct Thread has no prior task. Its first task edit starts from normal creation defaults.
      base = None if converting else old
      status = _state(data.get('status', base['status'] if base else 'open'), TASK_STATES)
      priority = data.get('priority', base['priority'] if base else 0)
      if type(priority) is not int or not -(2**63) <= priority < 2**63:
        raise ApiError(422, 'bad_priority', 'priority must be an integer')
      if 'blocked_reason' in data or 'reason' in data:
        raw = _text(data.get('blocked_reason', data.get('reason')), 'blocked_reason')
        blocked_reason = raw[:400] if raw else None
      else:
        blocked_reason = base['blocked_reason'] if base and status == 'blocked' else None
      if base is None and 'watchdog_enabled' not in data:
        wd_enabled, wd_idle = clean_watchdog_fields({**data, 'watchdog_enabled': project['watchdog_default']})
      else:
        wd_enabled, wd_idle = clean_watchdog_fields(data, base)
      # Validate submitted fields normally, but never reconstruct or compare the private
      # settings against a client payload. A prior task always resumes its exact settings.
      if saved:
        status, priority, blocked_reason, wd_enabled, wd_idle = (saved[k] for k in RESTORE_FIELDS)
    if converting and (wd_enabled, wd_idle) != (old['watchdog_enabled'], old['watchdog_idle_sec']):
      self.watchdog_gate(c, actor, admin, project, {'watchdog_enabled': wd_enabled})
    return status, priority, blocked_reason, wd_enabled, wd_idle, saved

  def save_task(self, actor, admin, data, pid=None, tid=None, *, allow_read_all=True):
    now = self.now()
    with self.db.tx() as c:
      old = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone() if tid is not None else None
      if tid is not None and not old:
        raise ApiError(404, 'no_task', 'unknown task')
      pid = old['project_id'] if old else pid
      project = c.execute('SELECT * FROM projects WHERE id=?', (pid,)).fetchone()
      if not project:
        raise ApiError(404, 'no_project', 'unknown project')
      self._project_access(c, actor, admin, project, 'edit_task' if old else 'create_task', tid,
                           allow_read_all=allow_read_all)
      if not isinstance(data, dict):
        raise ApiError(422, 'bad_body', 'expected a JSON object')
      kind = data.get('kind', old['kind'] if old else 'task')
      if kind not in ('task', 'thread'):
        raise ApiError(422, 'bad_kind', 'kind must be task or thread')
      converting = old is not None and kind != old['kind']
      if converting and 'expected_version' not in data:
        raise ApiError(422, 'bad_version', 'expected_version is required for conversion')
      if 'auto_assign' in data and (old or 'assignee_ids' in data or data.get('leader_principal_id') is not None):
        raise ApiError(422, 'bad_auto_assign', 'auto_assign is for new tasks without explicit assignments')
      options = _intake_options(data['auto_assign']) if 'auto_assign' in data else None
      if old and 'expected_version' in data:
        ev = data['expected_version']
        if type(ev) is not int:
          raise ApiError(422, 'bad_version', 'expected_version must be an integer')
        if ev != old['version']:
          raise ApiError(409, 'version_conflict', 'task was modified concurrently',
                         current_version=old['version'])
      fields = {**(dict(old) if old else {}), **data}
      title = _text(fields.get('title'), 'title', required=True)
      description = _text(fields.get('description'), 'description')
      status, priority, blocked_reason, wd_enabled, wd_idle, saved = self._task_settings(
        c, actor, admin, project, old, data, kind)
      # An explicit timeline line for this save ("current_work" is accepted as an alias).
      note_key = 'history_note' if 'history_note' in data else 'current_work'
      note = _history_text(data.get(note_key), note_key, SUMMARY_MAX)
      note_detail = _history_text(data.get('history_detail'), 'history_detail', DETAIL_MAX)
      if 'origin_message_id' in data:
        origin_message_id = validate_message_ref(
          c, self, actor, admin, data.get('origin_message_id'), 'origin_message_id', allow_read_all=allow_read_all,
        )
      else:
        origin_message_id = old['origin_message_id'] if old else None
      ev_stage = validate_stage(data.get('stage'))
      ev_verdict = validate_verdict(data.get('verdict'))
      ev_vis = validate_visibility(data.get('visibility'))
      ev_src_msg = validate_message_ref(
        c, self, actor, admin, data.get('source_message_id'), 'source_message_id', allow_read_all=allow_read_all,
      )
      ev_art = validate_artifact_refs(c, self, actor, admin, data.get('artifact_refs'))
      ev_idem = validate_idempotency_key(data.get('idempotency_key'))
      current = {r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (tid,))}
      auto_note = None
      if options is not None:
        count = options.pop('count', 1)
        ranked = self._intake_candidates(c, pid, **options)
        selected = [row for row in ranked if row['eligible']][:count]
        if not selected:
          reasons = dict(Counter(row['reason'] for row in ranked))
          raise ApiError(409, 'no_eligible_candidate', 'no eligible project agent matches these filters',
                         matched=len(ranked), skip_reasons=reasons)
        data = {**data, 'assignee_ids': [row['id'] for row in selected], 'leader_principal_id': selected[0]['id']}
        auto_note = 'Auto-assigned ' + ', '.join('@' + row['handle'] for row in selected) + ' (leader first)'
      assignees = _ids(data['assignee_ids'], 'assignees') if 'assignee_ids' in data else current
      members = {r[0] for r in c.execute('SELECT principal_id FROM project_members WHERE project_id=?', (pid,))}
      if not assignees or not assignees <= members:
        raise ApiError(422, 'bad_assignees', 'assign at least one current project member')
      if 'leader_principal_id' in data:
        leader_id = data['leader_principal_id']
        if leader_id is not None:
          _ids([leader_id], 'leader_principal_id')
          if leader_id not in assignees:
            raise ApiError(422, 'bad_leader', 'task leader must be one of the task assignees')
        else:
          leader_id = min(assignees)
      else:
        prev_leader = old['leader_principal_id'] if old else None
        leader_id = prev_leader if prev_leader in assignees else min(assignees)
      # Who is working on it right now (set at each handoff; null clears). Only a current assignee can be,
      # and someone taken off the task stops being it.
      if 'active_worker_id' in data:
        active_id = data['active_worker_id']
        if active_id is not None:
          _ids([active_id], 'active_worker_id')
          if active_id not in assignees:
            raise ApiError(422, 'bad_active_worker', 'the active worker must be one of the task assignees')
      else:
        prev_active = old['active_worker_principal_id'] if old else None
        active_id = prev_active if prev_active in assignees else None
      if old:
        if converting:
          active_id = None
          if kind == 'thread':
            c.execute('INSERT INTO task_restore_settings '
                      '(task_id,status,priority,blocked_reason,watchdog_enabled,watchdog_idle_sec,started_at,completed_at) '
                      'SELECT id,status,priority,blocked_reason,watchdog_enabled,watchdog_idle_sec,started_at,completed_at '
                      'FROM tasks WHERE id=?', (tid,))
          elif saved:
            c.execute('DELETE FROM task_restore_settings WHERE task_id=?', (tid,))
        status_changed = converting or old['status'] != status
        status_changed_at = now if status_changed else old['status_changed_at']
        started_at = old['started_at'] or (now if status == 'in_progress' else None)
        if status in ('done', 'cancelled'):
          completed_at = old['completed_at'] or now
        else:
          completed_at = None
        if kind == 'thread':
          started_at = completed_at = None
        elif saved:
          started_at, completed_at = saved['started_at'], saved['completed_at']
        c.execute('UPDATE tasks SET kind=?, title=?, description=?, status=?, priority=?, leader_principal_id=?, '
                  'blocked_reason=?, status_changed_at=?, started_at=?, completed_at=?, active_worker_principal_id=?, '
                  'origin_message_id=?, watchdog_enabled=?, watchdog_idle_sec=?, version=version+1, updated_at=? WHERE id=?',
                  (kind, title, description, status, priority, leader_id, blocked_reason,
                   status_changed_at, started_at, completed_at, active_id, origin_message_id, wd_enabled, wd_idle, now, tid))
        if converting or wd_enabled != old['watchdog_enabled'] or wd_idle != old['watchdog_idle_sec']:
          # Switching it off, on, or changing the quiet period starts the count over.
          c.execute('UPDATE tasks SET watchdog_nudges=0, watchdog_last_nudge_at=NULL, watchdog_tripped_at=NULL, '
                    'watchdog_dismissed_at=NULL WHERE id=?', (tid,))
      else:
        status_changed_at = now
        started_at = now if status == 'in_progress' else None
        completed_at = now if status in ('done', 'cancelled') else None
        tid = c.execute('INSERT INTO tasks(project_id,title,description,status,priority,created_by_principal_id,'
                        'leader_principal_id,version,status_changed_at,started_at,completed_at,blocked_reason,'
                        'active_worker_principal_id,origin_message_id,created_at,updated_at,'
                        'watchdog_enabled,watchdog_idle_sec,kind) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (pid, title, description, status, priority, actor['id'], leader_id,
                         1, status_changed_at, started_at, completed_at, blocked_reason, active_id,
                         origin_message_id, now, now, wd_enabled, wd_idle, kind)).lastrowid
      c.executemany('DELETE FROM task_assignees WHERE task_id=? AND principal_id=?',
                    ((tid, p) for p in current - assignees))
      c.executemany('INSERT INTO task_assignees VALUES (?, ?, ?)', ((tid, p, now) for p in assignees - current))
      history_id = self._record_task_save(c, tid, old, status, blocked_reason, assignees, current, leader_id,
                                          auto_note or note, None if auto_note and note else note_detail,
                                          actor, now, active_id, task_kind=kind, stage=ev_stage, verdict=ev_verdict,
                                          source_message_id=ev_src_msg, artifact_refs=ev_art,
                                          visibility=ev_vis, idempotency_key=ev_idem)
      if auto_note and note:
        _record(c, tid, 'note', note, note_detail, status, actor['id'], now, visibility=ev_vis)
      c.execute('UPDATE projects SET updated_at=? WHERE id=?', (now, pid))
      task_members = set(assignees)
      if project['pm_principal_id']:
        task_members.add(project['pm_principal_id'])
      cid, removed, wakeups_changed = self._ensure_group_conversation(
        c, 'task', f'task:{tid}', pid, tid, task_members, now, return_removed=True,
      )
      shared_changed = (
        not old or converting
        or title != old['title']
        or description != old['description']
        or status != old['status']
        or priority != old['priority']
        or leader_id != old['leader_principal_id']
        or blocked_reason != old['blocked_reason']
        or active_id != old['active_worker_principal_id']
        or assignees != current
        or origin_message_id != old['origin_message_id']
      )
      if history_id and ev_vis == 'internal':
        self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid,
                           action='task_history', visibility='internal')
        if shared_changed:
          self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid)
      else:
        self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid,
                           **({'action': 'task_history', 'visibility': ev_vis} if history_id else {}))
      self._questions_touch(c, project_id=pid)
      self.events.append(c, 'conversation', id=cid, conversation_id=cid, project_id=pid, task_id=tid,
                         **({'removed_member_ids': removed} if removed else {}))
      pv = self.projects_view(pid, actor=actor, admin=admin, allow_read_all=allow_read_all)[0]
      task = next(t for t in pv['tasks'] if t['id'] == tid)
      if not allow_read_all:
        self._scrub_agent_task_views(c, actor, [task], allow_read_all=False)
      if wakeups_changed:
        self.events.append(c, 'wakeup')
    if wakeups_changed:
      self._refresh_committed_wakeups()
    self.watchdog_note_enabled(wd_enabled)
    self.events.notify()
    self.note_wakeup_signal()
    return {'task': task}
