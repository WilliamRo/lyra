"""Projects, membership and task assignments share one transaction per mutation."""

from collections import Counter
import json
import re
import unicodedata

from .db import loads
from .events import ApiError
from .registry import can_read_all, clean_avatar, clean_usage, pool_usage_stale


PROJECT_STATES = ('active', 'paused', 'completed', 'archived')
TASK_STATES = ('open', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled')
STATUS_LABELS = {'open': 'Open', 'in_progress': 'In progress', 'in_review': 'In review', 'blocked': 'Blocked',
                 'done': 'Done', 'cancelled': 'Cancelled'}
# v7 task timeline: every row is one event in a task's life; the newest one is its current work.
HISTORY_KINDS = ('created', 'status', 'blocked', 'assignees', 'handoff', 'milestone', 'note')
POSTED_KINDS = ('milestone', 'status', 'note')
SUMMARY_MAX = 240
DETAIL_MAX = 2000
WORKERS_MAX = 8
HISTORY_SELECT = (
  "SELECT h.id, h.task_id, CASE WHEN h.kind='status_change' THEN 'status' ELSE h.kind END AS kind, "
  'h.summary, h.detail, h.status, h.actor_principal_id, h.created_at, h.worker_ids, h.handoff, '
  'p.id AS actor_id, p.handle AS actor_handle, p.display_name AS actor_name, p.avatar AS actor_avatar, '
  'p.role AS actor_role, p.status AS actor_status '
  'FROM task_history h LEFT JOIN principals p ON p.id = h.actor_principal_id')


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
    "SELECT id, kind, handle, display_name, avatar, role, status FROM principals "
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


def _entry(row, people=None):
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
  return {'id': row['id'], 'task_id': row['task_id'], 'kind': row['kind'], 'summary': row['summary'],
          'detail': row['detail'], 'status': row['status'], 'actor': actor, 'workers': workers,
          'handoff': handoff, 'created_at': row['created_at']}


def _entries(c, rows):
  """Timeline rows to entries, with every worker resolved in one query."""
  rows = list(rows)
  people = _people(c, [i for r in rows for i in (_worker_ids(r) or [])] + [i for r in rows for i in (_handoff_ids(r) or ())])
  return [_entry(r, people) for r in rows]


def _assignee_summary(c, assignees, leader_id):
  """"Assignees: Dario (lead), Kimi": the leader first, then by name."""
  ids = tuple(assignees)
  names = {r['id']: r['display_name'] for r in c.execute(
    f"SELECT id, display_name FROM principals WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
  order = sorted(ids, key=lambda i: (i != leader_id, (names.get(i) or '').casefold(), i))
  return 'Assignees: ' + ', '.join(names.get(i, f'#{i}') + (' (lead)' if i == leader_id else '') for i in order)


def _record(c, task_id, kind, summary, detail, status, actor_id, now, worker_ids=None, handoff=None):
  """A timeline row; who did the work defaults to its poster. handoff=(from, to) records an active-worker
  change as data of its own, so neither a note nor a long summary can drop or cut it."""
  workers = list(dict.fromkeys(worker_ids)) if worker_ids else ([actor_id] if actor_id is not None else [])
  return c.execute(
    'INSERT INTO task_history(task_id, kind, summary, detail, status, actor_principal_id, created_at, worker_ids, handoff) '
    'VALUES (?,?,?,?,?,?,?,?,?)',
    (task_id, kind, _clip(summary, SUMMARY_MAX), detail[:DETAIL_MAX] if detail else None, status, actor_id, now,
     json.dumps(workers) if workers else None,
     json.dumps({'from': handoff[0], 'to': handoff[1]}) if handoff else None),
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


class ProjectsMixin:
  def _ensure_group_conversation(self, c, kind, key, project_id, task_id, member_ids, now):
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
    c.executemany('INSERT OR IGNORE INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)',
                  ((cid, pid) for pid in wanted - existing))
    if removed:
      c.executemany('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                    ((cid, pid) for pid in removed))
      marks = c.execute(
        f'SELECT md.id, md.message_id FROM message_deliveries md JOIN messages m ON m.id=md.message_id '
        f"WHERE m.conversation_id=? AND md.state='waiting' AND md.recipient_id IN ({','.join('?' * len(removed))})",
        (cid, *removed),
      ).fetchall()
      for d in marks:
        c.execute("UPDATE message_deliveries SET state='cancelled', state_reason='removed from chat', "
                  'cancelled_at=?, lease_id=NULL, lease_until=NULL WHERE id=?', (now, d['id']))
        self._sync_group_message_state(c, d['message_id'], now)
    return cid

  def task_now(self, task_chats, board_agents=None):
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
        "SELECT summary FROM delivery_progress WHERE message_id=? AND recipient_id=? AND phase!='done' "
        "UNION ALL SELECT mp.summary FROM message_progress mp JOIN messages m ON m.id=mp.message_id "
        "WHERE mp.message_id=? AND m.recipient_id=? AND mp.phase!='done' "
        "AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)", (mid, pid, mid, pid)).fetchone()
      summary = progress['summary'] if progress and (progress['summary'] or '').strip() else None
      sender = work.get('from')
      replying_to = {'display_name': sender['display_name'] or sender['handle']} if sender and not summary else None
      result.setdefault(tid, []).append({'agent': person, 'summary': summary, 'since': work['since'], 'replying_to': replying_to})
    for workers in result.values():
      workers.sort(key=lambda w: (-w['since'], w['agent']['id']))
    return result

  def _block_updates(self, tids):
    # Older 'status' rows represented both edits and notes. Credit one only if
    # its predecessor proves a transition. New edits record their origin.
    rows = self._batched(HISTORY_SELECT + """
      WHERE h.id IN (SELECT MAX(b.id) FROM task_history b WHERE b.task_id IN ({marks})
        AND b.status='blocked' AND (b.kind IN ('created','blocked','status_change') OR (b.kind='status' AND 'blocked' != (
          SELECT prev.status FROM task_history prev WHERE prev.task_id=b.task_id AND prev.id<b.id
          ORDER BY prev.id DESC LIMIT 1))) GROUP BY b.task_id)""", tids)
    return {e['task_id']: {'actor': e['actor'], 'at': e['created_at']} for e in _entries(self.db.conn, rows)}

  def projects_view(self, project_id=None, board_agents=None, actor=None, admin=False):
    with self.db.lock:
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
      if actor is not None and not can_read_all(actor, admin):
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
          '(SELECT id FROM tasks WHERE project_id=?) GROUP BY task_id)', (pid,)).fetchall())}
        task_rows = c.execute('SELECT * FROM tasks WHERE project_id=? ORDER BY id', (pid,)).fetchall()
        active = _people(c, [t['active_worker_principal_id'] for t in task_rows])
        blocked = self._block_updates([t['id'] for t in task_rows if t['status'] == 'blocked'])
        history_counts = {r[0]: r[1] for r in c.execute(
          'SELECT task_id, COUNT(*) FROM task_history WHERE task_id IN (SELECT id FROM tasks WHERE project_id=?) '
          'GROUP BY task_id', (pid,))}
        tasks = []
        for t in task_rows:
          assignees = _principals(c, 'task_assignees', 'task_id', t['id'])
          leader = next((p for p in assignees if p['id'] == t['leader_principal_id']), None)
          if not leader and t['leader_principal_id']:
            lr = c.execute('SELECT id, handle, display_name, kind, role, avatar FROM principals WHERE id=?',
                           (t['leader_principal_id'],)).fetchone()
            leader = _person(lr) if lr else None
          tasks.append({
            **dict(t),
            'assignees': assignees,
            'leader': ({k: leader[k] for k in ('id', 'handle', 'display_name', 'role', 'avatar')} if leader else None),
            'conversation_id': task_convs.get(t['id']),
            'current_work': latest.get(t['id']),
            'now': live.get(t['id'], []), 'blocked_update': blocked.get(t['id']),
            'history_count': history_counts.get(t['id'], 0),
            'active_worker': active.get(t['active_worker_principal_id']),
          })
        counts = {'total': len(tasks), **{s: 0 for s in TASK_STATES}}
        for t in tasks:
          if t['status'] in counts:
            counts[t['status']] += 1
        result.append({
          **dict(project), 'avatar': loads(project['avatar']), 'members': members, 'tasks': tasks, 'task_counts': counts,
          'conversation_id': proj_convs.get(pid),
          'pm': {k: pm[k] for k in ('id', 'handle', 'display_name', 'role', 'avatar')} if pm else None,
        })
      return result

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
      'SELECT a.id, a.handle, a.display_name, p.id AS pool_id, p.provider, p.label AS pool_label, '
      'p.subscription, p.usage, p.reported_at, p.reporter_principal_id FROM principals a '
      'LEFT JOIN pools p ON p.id=a.pool_id '
      f"WHERE a.kind='agent' AND a.status='admitted' AND a.id IN ({roster}) ORDER BY a.id", params)
    members, pools = [], {}
    now = self.now()
    for row in rows:
      pid, pool_id = row['id'], row['pool_id']
      presence = self.presence_view(pid)
      if pool_id is not None and pool_id not in pools:
        reporter = row['reporter_principal_id']
        online = self.presence_view(reporter)['online'] if reporter is not None else False
        pools[pool_id] = {
          'id': pool_id, 'provider': row['provider'], 'label': row['pool_label'], 'subscription': row['subscription'],
          'usage': _scoped_usage(loads(row['usage'], None)), 'reported_at': row['reported_at'],
          'stale': pool_usage_stale(online, row['reported_at'], now), 'member_ids': [],
        }
      pool = pools.get(pool_id)
      if pool is not None:
        pool['member_ids'].append(pid)
      members.append({
        'principal_id': pid, 'handle': row['handle'], 'display_name': row['display_name'],
        'online': presence['online'], 'effective_status': presence['effective_status'],
        'pool_id': pool_id, 'provider': row['provider'], 'pool_label': row['pool_label'],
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

  def _project_access(self, c, actor, admin, project, action, task_id=None):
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
        c.execute('UPDATE projects SET name=?, description=?, status=?, pm_principal_id=?, avatar=?, updated_at=? '
                  'WHERE id=?', (name, description, status, pm, avatar, now, pid))
      else:
        slug = data.get('slug')
        if slug is None:
          slug = re.sub(r'[^\w]+', '-', unicodedata.normalize('NFKC', name).casefold()).strip('-')
        if not isinstance(slug, str) or not re.fullmatch(r'[\w]+(?:-[\w]+)*', slug) or len(slug) > 128:
          raise ApiError(422, 'bad_slug', 'provide a slug with words separated by hyphens')
        if c.execute('SELECT 1 FROM projects WHERE slug=?', (slug,)).fetchone():
          raise ApiError(409, 'slug_exists', 'project slug already exists')
        pid = c.execute('INSERT INTO projects(slug,name,description,status,pm_principal_id,avatar,created_at,updated_at) '
                        'VALUES (?,?,?,?,?,?,?,?)', (slug, name, description, status, pm, avatar, now, now)).lastrowid
      # Removing members drops them from unfinished tasks and may promote another lead: keep a before
      # picture, so each task whose assignees or lead changed gets an "assignees" timeline row.
      before = {t['id']: ({r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (t['id'],))},
                          t['leader_principal_id'], t['status'])
                for t in c.execute('SELECT id, leader_principal_id, status FROM tasks WHERE project_id=?', (pid,)).fetchall()}
      self._set_members(c, pid, pm, data.get('member_ids'), now)
      proj_members = {r[0] for r in c.execute('SELECT principal_id FROM project_members WHERE project_id=?', (pid,))}
      cid = self._ensure_group_conversation(c, 'project', f'project:{pid}', pid, None, proj_members, now)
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
                  was[2], actor['id'], now, handoff=(was_active, None) if gone else None)
          self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid, action='task_history')
        task_members = set(assignees) | ({pm} if pm is not None else set())
        t_cid = self._ensure_group_conversation(c, 'task', f'task:{tid}', pid, tid, task_members, now)
        self.events.append(c, 'conversation', id=t_cid, conversation_id=t_cid, project_id=pid, task_id=tid)
      self.events.append(c, 'project', id=pid, project_id=pid)
      self.events.append(c, 'conversation', id=cid, conversation_id=cid, project_id=pid)
      self._questions_touch(c, project_id=pid)
      project = self.projects_view(pid, actor=actor, admin=admin)[0]
    self.events.notify()
    return {'project': project}

  def _record_task_save(self, c, tid, old, status, blocked_reason, assignees, current, leader_id, note, detail,
                        actor, now, active_id=None):
    """One timeline row per save at most: creation always; an edit only with an explicit note or when the
    status, the blocked reason (while blocked), the assignees and leader, or the active worker change (a
    handoff, Task #21, the owner's choice: a row each time). Title, description and priority edits alone
    add nothing."""
    if not old:
      return _record(c, tid, 'created', note or 'Task created', detail, status, actor['id'], now,
                     handoff=(None, active_id) if active_id is not None else None)
    kinds, parts = [], []
    was_reason = old['blocked_reason'] if old['status'] == 'blocked' else None
    reason_changed = status == 'blocked' and bool(blocked_reason) and blocked_reason != was_reason
    # Still blocked, but the reason was removed: the old reason must not stay the current work.
    reason_cleared = status == 'blocked' and old['status'] == 'blocked' and bool(was_reason) and not blocked_reason
    if old['status'] != status:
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
    if note:
      return _record(c, tid, kinds[0] if kinds else 'note', note, detail, status, actor['id'], now, handoff=handoff)
    elif kinds:
      return _record(c, tid, kinds[0], '; '.join(parts), detail or (blocked_reason if reason_changed else None), status,
              actor['id'], now, handoff=handoff)

  def task_history(self, tid, include_people=True):
    """The full timeline of one task, oldest first."""
    with self.db.lock:
      c = self.db.conn
      if not c.execute('SELECT 1 FROM tasks WHERE id=?', (tid,)).fetchone():
        raise ApiError(404, 'no_task', 'unknown task')
      rows = c.execute(HISTORY_SELECT + ' WHERE h.task_id=? ORDER BY h.id', (tid,)).fetchall()
      result = {'task_id': tid, 'history': _entries(c, rows)}
      if include_people:
        result['people'] = _all_people(c)
      return result

  def add_task_history(self, actor, admin, tid, data):
    """A milestone (or status or note) line posted by someone who may edit the task."""
    now = self.now()
    with self.db.tx() as c:
      task = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
      if not task:
        raise ApiError(404, 'no_task', 'unknown task')
      pid = task['project_id']
      project = c.execute('SELECT * FROM projects WHERE id=?', (pid,)).fetchone()
      self._project_access(c, actor, admin, project, 'edit_task', tid)
      if not isinstance(data, dict):
        raise ApiError(422, 'bad_body', 'expected a JSON object')
      summary = _history_text(data.get('summary'), 'summary', SUMMARY_MAX, required=True)
      detail = _history_text(data.get('detail'), 'detail', DETAIL_MAX)
      # Omitted or null means a milestone; anything else (false, 0, [], {} included) must name a kind.
      kind = data.get('kind')
      if kind is None:
        kind = 'milestone'
      elif not isinstance(kind, str) or kind not in POSTED_KINDS:
        raise ApiError(422, 'bad_kind', 'kind must be milestone, status or note')
      workers = None
      if data.get('worker_ids') is not None:
        allowed = {r[0] for r in c.execute('SELECT principal_id FROM task_assignees WHERE task_id=?', (tid,))}
        workers = _worker_list(data['worker_ids'], allowed | {actor['id']})
      hid = _record(c, tid, kind, summary, detail, task['status'], actor['id'], now, workers)
      c.execute('UPDATE tasks SET updated_at=? WHERE id=?', (now, tid))
      c.execute('UPDATE projects SET updated_at=? WHERE id=?', (now, pid))
      self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid, action='task_history')
      entry = _entries(c, [c.execute(HISTORY_SELECT + ' WHERE h.id=?', (hid,)).fetchone()])[0]
      view = next(t for t in self.projects_view(pid, actor=actor, admin=admin)[0]['tasks'] if t['id'] == tid)
    self.events.notify()
    return {'entry': entry, 'task': view}

  def save_task(self, actor, admin, data, pid=None, tid=None):
    now = self.now()
    with self.db.tx() as c:
      old = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone() if tid is not None else None
      if tid is not None and not old:
        raise ApiError(404, 'no_task', 'unknown task')
      pid = old['project_id'] if old else pid
      project = c.execute('SELECT * FROM projects WHERE id=?', (pid,)).fetchone()
      if not project:
        raise ApiError(404, 'no_project', 'unknown project')
      self._project_access(c, actor, admin, project, 'edit_task' if old else 'create_task', tid)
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
      status = _state(fields.get('status', 'open'), TASK_STATES)
      # An explicit timeline line for this save ("current_work" is accepted as an alias).
      note_key = 'history_note' if 'history_note' in data else 'current_work'
      note = _history_text(data.get(note_key), note_key, SUMMARY_MAX)
      note_detail = _history_text(data.get('history_detail'), 'history_detail', DETAIL_MAX)
      raw_reason = data['blocked_reason'] if 'blocked_reason' in data else data.get('reason')
      if 'blocked_reason' in data or 'reason' in data:
        blocked_reason = _text(raw_reason, 'blocked_reason')
        blocked_reason = blocked_reason[:400] if blocked_reason else None
      elif status != 'blocked':
        blocked_reason = None
      else:
        blocked_reason = old['blocked_reason'] if old else None
      priority = fields.get('priority', 0)
      if type(priority) is not int or not -(2**63) <= priority < 2**63:
        raise ApiError(422, 'bad_priority', 'priority must be an integer')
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
        status_changed = old['status'] != status
        status_changed_at = now if status_changed else old['status_changed_at']
        started_at = old['started_at'] or (now if status == 'in_progress' else None)
        if status in ('done', 'cancelled'):
          completed_at = old['completed_at'] or now
        else:
          completed_at = None
        c.execute('UPDATE tasks SET title=?, description=?, status=?, priority=?, leader_principal_id=?, '
                  'blocked_reason=?, status_changed_at=?, started_at=?, completed_at=?, active_worker_principal_id=?, '
                  'version=version+1, updated_at=? WHERE id=?',
                  (title, description, status, priority, leader_id, blocked_reason,
                   status_changed_at, started_at, completed_at, active_id, now, tid))
      else:
        status_changed_at = now
        started_at = now if status == 'in_progress' else None
        completed_at = now if status in ('done', 'cancelled') else None
        tid = c.execute('INSERT INTO tasks(project_id,title,description,status,priority,created_by_principal_id,'
                        'leader_principal_id,version,status_changed_at,started_at,completed_at,blocked_reason,'
                        'active_worker_principal_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (pid, title, description, status, priority, actor['id'], leader_id,
                         1, status_changed_at, started_at, completed_at, blocked_reason, active_id, now, now)).lastrowid
      c.executemany('DELETE FROM task_assignees WHERE task_id=? AND principal_id=?',
                    ((tid, p) for p in current - assignees))
      c.executemany('INSERT INTO task_assignees VALUES (?, ?, ?)', ((tid, p, now) for p in assignees - current))
      history_id = self._record_task_save(c, tid, old, status, blocked_reason, assignees, current, leader_id,
                                          auto_note or note, None if auto_note and note else note_detail,
                                          actor, now, active_id)
      if auto_note and note:
        _record(c, tid, 'note', note, note_detail, status, actor['id'], now)
      c.execute('UPDATE projects SET updated_at=? WHERE id=?', (now, pid))
      task_members = set(assignees)
      if project['pm_principal_id']:
        task_members.add(project['pm_principal_id'])
      cid = self._ensure_group_conversation(c, 'task', f'task:{tid}', pid, tid, task_members, now)
      self.events.append(c, 'project', id=pid, project_id=pid, task_id=tid,
                         **({'action': 'task_history'} if history_id else {}))
      self._questions_touch(c, project_id=pid)
      self.events.append(c, 'conversation', id=cid, conversation_id=cid, project_id=pid, task_id=tid)
      pv = self.projects_view(pid, actor=actor, admin=admin)[0]
      task = next(t for t in pv['tasks'] if t['id'] == tid)
    self.events.notify()
    return {'task': task}
