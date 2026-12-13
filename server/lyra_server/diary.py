# =============================================================================
# diary.py: Private, unbounded chronological Agent Diary (Task #184, schema v28).
# =============================================================================
"""Episodic personal reflection journal ("Agent Diary") for admitted agents.

Strictly private to Self + Owner ONLY: Consuls, Senators, peer agents, and Guests
receive HTTP 403 on all endpoints. Entries allow up to 1,500 chars each with no total
character/entry cap, carry monotonic D<id> references, and are NEVER injected into
`/api/v1/memory/snapshot` or `/api/v1/memory/citations`.

Owner curation policy (#11019 Choice 4 = A):
  - Agent self: autonomous CRUD (GET, POST, PATCH, DELETE) on own diary.
  - Owner: Read + Delete ONLY (`POST` and `PATCH` return HTTP 403).
"""

from datetime import datetime, timezone
import math
import re
import unicodedata

from .db import dumps, loads
from .events import ApiError
from .memory import secret_like
from .registry import is_senator


DIARY_ENTRY_MAX = 1500
DIARY_MAX_TAGS = 5
DIARY_TAG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,23}$')
DIARY_PAGE_MAX = 10
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def clean_diary_body(raw):
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_diary_body', 'expected text')
  normalized = raw.replace('\r\n', '\n').replace('\r', '\n')
  if any(unicodedata.category(ch) == 'Cc' and ch not in '\n\t' for ch in normalized):
    raise ApiError(422, 'bad_diary_body', 'remove control characters')
  body = normalized.strip()
  if not body:
    raise ApiError(422, 'empty_diary', 'the diary entry is empty')
  if len(body) > DIARY_ENTRY_MAX:
    raise ApiError(422, 'diary_too_long', f'keep each diary entry to {DIARY_ENTRY_MAX} characters',
                   max=DIARY_ENTRY_MAX)
  collapsed = ' '.join(body.split())
  if secret_like(body) or secret_like(collapsed) or any(secret_like(ln) for ln in body.split('\n') if ln.strip()):
    raise ApiError(422, 'secret_rejected', 'this looks like a credential; diary never stores secrets')
  return body


def clean_diary_tags(raw):
  if raw is None:
    return []
  if not isinstance(raw, list):
    raise ApiError(422, 'bad_tags', 'tags must be an array of short strings')
  cleaned = []
  seen = set()
  for item in raw:
    if not isinstance(item, str):
      raise ApiError(422, 'bad_tags', 'each tag must be a string')
    tag = item.strip().lower()
    if not tag or not DIARY_TAG_RE.fullmatch(tag):
      raise ApiError(422, 'bad_tags', 'tags must be 1 to 24 chars of a-z, 0-9, _ or -')
    if tag not in seen:
      seen.add(tag)
      cleaned.append(tag)
  if len(cleaned) > DIARY_MAX_TAGS:
    raise ApiError(422, 'bad_tags', f'keep at most {DIARY_MAX_TAGS} tags per entry')
  return cleaned


def _parse_diary_bound(raw, *, is_end=False):
  if raw is None:
    return None
  if isinstance(raw, bool):
    raise ApiError(422, 'bad_date', 'date filter must be YYYY-MM-DD or a Unix timestamp')
  if isinstance(raw, (int, float)):
    val = float(raw)
    if not math.isfinite(val):
      raise ApiError(422, 'bad_date', 'invalid timestamp filter')
    return val
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_date', 'date filter must be YYYY-MM-DD or a Unix timestamp')
  s = raw.strip()
  if not s:
    return None
  if _DATE_RE.fullmatch(s):
    try:
      dt = datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError as exc:
      raise ApiError(422, 'bad_date', f'invalid calendar date: {s}') from exc
    if is_end:
      dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt.timestamp()
  try:
    val = float(s)
  except ValueError as exc:
    raise ApiError(422, 'bad_date', 'date filter must be YYYY-MM-DD or a Unix timestamp') from exc
  if not math.isfinite(val):
    raise ApiError(422, 'bad_date', 'invalid timestamp filter')
  return val


def _diary_id_high(c):
  live = c.execute('SELECT COALESCE(MAX(id), 0) FROM agent_diary').fetchone()[0]
  row = c.execute("SELECT value FROM meta WHERE key='diary_id_high'").fetchone()
  saved = int(row[0]) if row and str(row[0]).isdigit() else 0
  return max(live, saved)


def _track_diary_ids(c, *, allocate=False):
  high = _diary_id_high(c) + int(allocate)
  c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('diary_id_high', ?)", (str(high),))
  return high


def _validate_diary_refs(c, who, task_id, message_id, *, allow_read_all=True):
  if task_id is not None:
    if type(task_id) is not int or task_id <= 0:
      raise ApiError(422, 'bad_ref', 'task_id must be a positive integer')
    task = c.execute('SELECT id, project_id FROM tasks WHERE id=?', (task_id,)).fetchone()
    visible = task and (
      (allow_read_all and is_senator(who))
      or c.execute('SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
                   (task['project_id'], who['id'])).fetchone() is not None
    )
    if not visible:
      raise ApiError(404, 'no_task', 'unknown task')
  if message_id is not None:
    if type(message_id) is not int or message_id <= 0:
      raise ApiError(422, 'bad_ref', 'message_id must be a positive integer')
    msg = c.execute(
      'SELECT m.id, cv.id AS conv_id, cv.kind FROM messages m '
      'JOIN conversations cv ON cv.id=m.conversation_id WHERE m.id=?',
      (message_id,),
    ).fetchone()
    visible = msg and msg['kind'] not in ('human_dm', 'agent_guest') and (
      c.execute('SELECT 1 FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                (msg['conv_id'], who['id'])).fetchone() is not None
      or (allow_read_all and is_senator(who))
    )
    if not visible:
      raise ApiError(404, 'no_message', 'unknown message')


class DiaryMixin:

  @staticmethod
  def _diary_actor(c, actor):
    if actor is None:
      raise ApiError(403, 'diary_forbidden', 'agent diary is private')
    who = c.execute('SELECT id, kind, status, role FROM principals WHERE id=?', (actor['id'],)).fetchone()
    if not who or who['kind'] == 'guest' or who['status'] != 'admitted':
      raise ApiError(403, 'diary_forbidden', 'agent diary is unavailable')
    return who

  def _diary_views(self, c, rows, *, viewer=None, allow_read_all=True):
    if not rows:
      return []
    restrict = bool(not allow_read_all and viewer is not None and viewer['kind'] == 'agent')
    task_ids = sorted({r['task_id'] for r in rows if r['task_id'] is not None})
    msg_ids = sorted({r['message_id'] for r in rows if r['message_id'] is not None})
    tasks_by_id = {}
    if task_ids:
      marks = ','.join('?' * len(task_ids))
      member_projs = None
      if restrict:
        member_projs = {
          p['project_id'] for p in c.execute(
            'SELECT project_id FROM project_members WHERE principal_id=?', (viewer['id'],),
          )
        }
      for t in c.execute(
        f'SELECT t.id, t.project_id, t.title, cv.id AS conversation_id '
        f"FROM tasks t LEFT JOIN conversations cv ON cv.task_id=t.id AND cv.kind='task' "
        f'WHERE t.id IN ({marks})',
        task_ids,
      ):
        if restrict and t['project_id'] not in member_projs:
          continue
        tcid = t['conversation_id']
        if restrict and tcid is not None and not self._can_chat(c, tcid, viewer):
          tcid = None
        tasks_by_id[t['id']] = {'title': t['title'], 'conversation_id': tcid}
    msgs_by_id = {}
    if msg_ids:
      marks = ','.join('?' * len(msg_ids))
      for m in c.execute(
        f'SELECT m.id, m.conversation_id, cv.kind FROM messages m '
        f'JOIN conversations cv ON cv.id=m.conversation_id WHERE m.id IN ({marks})',
        msg_ids,
      ):
        if restrict and (m['kind'] in ('human_dm', 'agent_guest') or not self._can_chat(c, m['conversation_id'], viewer)):
          continue
        msgs_by_id[m['id']] = m['conversation_id']
    out = []
    for r in rows:
      vis_tid = r['task_id'] if (not restrict or r['task_id'] in tasks_by_id) else None
      tinfo = tasks_by_id.get(vis_tid) or {}
      vis_mid = r['message_id'] if (not restrict or r['message_id'] in msgs_by_id) else None
      out.append({
        'id': r['id'],
        'ref': f"D{r['id']}",
        'principal_id': r['principal_id'],
        'body': r['body'],
        'tags': loads(r['tags'], []),
        'task_id': vis_tid,
        'task_title': tinfo.get('title'),
        'task_conversation_id': tinfo.get('conversation_id'),
        'message_id': vis_mid,
        'message_conversation_id': msgs_by_id.get(vis_mid),
        'version': r['version'],
        'created_at': r['created_at'],
        'updated_at': r['updated_at'],
      })
    return out

  def diary_list(self, actor, admin, *, agent_id=None, q=None, tag=None, task_id=None,
                 since=None, until=None, page=1, limit=DIARY_PAGE_MAX, allow_read_all=True):
    with self.db.lock:
      c = self.db.conn
      who = self._diary_actor(c, actor)
      is_owner = bool(admin or who['kind'] == 'owner')
      if is_owner:
        if type(agent_id) is not int or agent_id <= 0:
          raise ApiError(422, 'bad_agent', 'agent_id is required when viewing an agent diary')
        if not c.execute("SELECT 1 FROM principals WHERE id=? AND kind='agent'", (agent_id,)).fetchone():
          raise ApiError(404, 'no_principal', 'unknown agent')
        target_id = agent_id
      elif who['kind'] == 'agent':
        if agent_id is not None:
          if type(agent_id) is not int or agent_id <= 0:
            raise ApiError(422, 'bad_agent', 'agent_id must be a positive integer')
          if agent_id != who['id']:
            raise ApiError(403, 'diary_forbidden', 'agents may only read their own diary')
        target_id = who['id']
      else:
        raise ApiError(403, 'diary_forbidden', 'agent diary is private')

      if type(page) is not int or page < 1:
        raise ApiError(422, 'bad_page', 'page must be a positive integer')
      if type(limit) is not int or limit < 1:
        raise ApiError(422, 'bad_limit', 'limit must be a positive integer')
      page_limit = min(limit, DIARY_PAGE_MAX)

      if task_id is not None and (type(task_id) is not int or task_id <= 0):
        raise ApiError(422, 'bad_ref', 'task_id must be a positive integer')
      since_ts = _parse_diary_bound(since, is_end=False)
      until_ts = _parse_diary_bound(until, is_end=True)
      norm_tag = tag.strip().lower() if isinstance(tag, str) and tag.strip() else None
      if norm_tag and not DIARY_TAG_RE.fullmatch(norm_tag):
        raise ApiError(422, 'bad_tags', 'invalid tag filter')
      query = q.strip().lower() if isinstance(q, str) and q.strip() else None

      all_tag_rows = c.execute('SELECT tags FROM agent_diary WHERE principal_id=?', (target_id,)).fetchall()
      total_all = len(all_tag_rows)
      tag_counts = {}
      for r in all_tag_rows:
        for t in (loads(r['tags'], []) or []):
          if isinstance(t, str):
            tag_counts[t] = tag_counts.get(t, 0) + 1
      available_tags = sorted(tag_counts)

      sql = ['SELECT * FROM agent_diary WHERE principal_id=?']
      args = [target_id]
      if task_id is not None:
        if not allow_read_all and who['kind'] == 'agent':
          trow = c.execute('SELECT project_id FROM tasks WHERE id=?', (task_id,)).fetchone()
          if not trow or not c.execute(
              'SELECT 1 FROM project_members WHERE project_id=? AND principal_id=?',
              (trow['project_id'], who['id']),
          ).fetchone():
            sql.append('AND 1=0')
        sql.append('AND task_id=?')
        args.append(task_id)
      if since_ts is not None:
        sql.append('AND created_at >= ?')
        args.append(since_ts)
      if until_ts is not None:
        sql.append('AND created_at <= ?')
        args.append(until_ts)
      sql.append('ORDER BY created_at DESC, id DESC')
      rows = c.execute(' '.join(sql), args).fetchall()

      if norm_tag or query:
        filtered = []
        for r in rows:
          rtags = loads(r['tags'], []) or []
          if norm_tag and norm_tag not in rtags:
            continue
          if query:
            if (query not in r['body'].lower()
                and not any(query in t.lower() for t in rtags)
                and query != f"d{r['id']}"):
              continue
          filtered.append(r)
        rows = filtered

      total = len(rows)
      pages = max(1, (total + page_limit - 1) // page_limit)
      cur_page = min(page, pages)
      offset = (cur_page - 1) * page_limit
      page_rows = rows[offset:offset + page_limit]
      return {
        'agent_id': target_id,
        'entries': self._diary_views(c, page_rows, viewer=who, allow_read_all=allow_read_all),
        'page': cur_page,
        'limit': page_limit,
        'pages': pages,
        'total': total,
        'total_all': total_all,
        'available_tags': available_tags,
        'tag_counts': tag_counts,
        'can_write': not is_owner,
        'can_delete': True,
      }

  def diary_add(self, actor, admin, data, *, allow_read_all=True):
    now = self.now()
    with self.db.tx() as c:
      who = self._diary_actor(c, actor)
      if admin or who['kind'] == 'owner':
        raise ApiError(403, 'diary_forbidden', 'owner inspection on agent diary is read-only (+ delete)')
      if who['kind'] != 'agent':
        raise ApiError(403, 'diary_forbidden', 'only an agent can write to its diary')
      if 'agent_id' in data and data.get('agent_id') not in (None, who['id']):
        raise ApiError(403, 'diary_forbidden', 'agents may only write to their own diary')

      body = clean_diary_body(data.get('body'))
      tags = clean_diary_tags(data.get('tags'))
      task_id = data.get('task_id')
      message_id = data.get('message_id')
      _validate_diary_refs(c, who, task_id, message_id, allow_read_all=allow_read_all)

      did = _track_diary_ids(c, allocate=True)
      c.execute(
        'INSERT INTO agent_diary(id, principal_id, body, tags, task_id, message_id, version, created_at, updated_at) '
        'VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)',
        (did, who['id'], body, dumps(tags), task_id, message_id, now, now),
      )
      row = c.execute('SELECT * FROM agent_diary WHERE id=?', (did,)).fetchone()
      self.events.append(c, 'diary', id=did, principal_id=who['id'], action='added', version=1)
      view = self._diary_views(c, [row], viewer=who, allow_read_all=allow_read_all)[0]
    self.events.notify()
    return {'entry': view}

  def diary_patch(self, actor, admin, eid, data, *, allow_read_all=True):
    now = self.now()
    with self.db.tx() as c:
      who = self._diary_actor(c, actor)
      if admin or who['kind'] == 'owner':
        raise ApiError(403, 'diary_forbidden', 'owner inspection on agent diary is read-only (+ delete)')
      row = c.execute('SELECT * FROM agent_diary WHERE id=?', (eid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_diary', 'unknown diary entry')
      if who['kind'] != 'agent' or row['principal_id'] != who['id']:
        raise ApiError(403, 'diary_forbidden', 'you cannot edit another agent diary entry')

      expected = data.get('expected_version')
      if type(expected) is not int:
        raise ApiError(422, 'bad_version', 'expected_version must be an integer')
      if expected != row['version']:
        raise ApiError(409, 'version_conflict', 'the diary entry changed since you read it',
                       current_version=row['version'])

      has_body = 'body' in data
      has_tags = 'tags' in data
      has_task = 'task_id' in data
      has_msg = 'message_id' in data
      if not (has_body or has_tags or has_task or has_msg):
        raise ApiError(422, 'bad_diary_body', 'provide body, tags, task_id, or message_id to update')

      new_body = clean_diary_body(data.get('body')) if has_body else row['body']
      new_tags = dumps(clean_diary_tags(data.get('tags'))) if has_tags else row['tags']
      new_task = data.get('task_id') if has_task else row['task_id']
      new_msg = data.get('message_id') if has_msg else row['message_id']
      _validate_diary_refs(c, who, new_task if has_task else None, new_msg if has_msg else None,
                           allow_read_all=allow_read_all)

      if (new_body == row['body'] and new_tags == row['tags']
          and new_task == row['task_id'] and new_msg == row['message_id']):
        return {'entry': self._diary_views(c, [row], viewer=who, allow_read_all=allow_read_all)[0]}

      c.execute(
        'UPDATE agent_diary SET body=?, tags=?, task_id=?, message_id=?, version=version+1, updated_at=? WHERE id=?',
        (new_body, new_tags, new_task, new_msg, now, eid),
      )
      updated = c.execute('SELECT * FROM agent_diary WHERE id=?', (eid,)).fetchone()
      self.events.append(c, 'diary', id=eid, principal_id=updated['principal_id'],
                         action='updated', version=updated['version'])
      view = self._diary_views(c, [updated], viewer=who, allow_read_all=allow_read_all)[0]
    self.events.notify()
    return {'entry': view}

  def diary_delete(self, actor, admin, eid, expected_version):
    with self.db.tx() as c:
      who = self._diary_actor(c, actor)
      row = c.execute('SELECT * FROM agent_diary WHERE id=?', (eid,)).fetchone()
      if not row:
        raise ApiError(404, 'no_diary', 'unknown diary entry')
      is_owner = bool(admin or who['kind'] == 'owner')
      if not is_owner and (who['kind'] != 'agent' or row['principal_id'] != who['id']):
        raise ApiError(403, 'diary_forbidden', 'you cannot delete another agent diary entry')
      if type(expected_version) is not int:
        raise ApiError(422, 'bad_version', 'expected_version must be an integer')
      if expected_version != row['version']:
        raise ApiError(409, 'version_conflict', 'the diary entry changed since you read it',
                       current_version=row['version'])
      _track_diary_ids(c)
      c.execute('DELETE FROM agent_diary WHERE id=?', (eid,))
      self.events.append(c, 'diary', id=eid, principal_id=row['principal_id'],
                         action='removed', version=row['version'])
    self.events.notify()
    return {'removed': True}
