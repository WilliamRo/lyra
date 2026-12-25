"""Quote-anchored inline comment follow-up threads (Task #172)."""

import hashlib
import re

from .db import loads
from .registry import is_senator
from .events import ApiError
from .guest_redact import reject_secrets
from .guest_tokens import guest_not_found
from .guests import guest_conv_allowed, guest_one_way, human_dm_peer_status
from .messaging import _extract_mentions

COLORS = ('amber', 'peach', 'rose', 'lilac', 'sky', 'mint')


def _color(value):
  if value not in COLORS:
    raise ApiError(422, 'bad_highlight_color', 'unknown comment color')
  return value


def _coordinates(data):
  prefix, suffix = data.get('quote_prefix'), data.get('quote_suffix')
  for text in (prefix, suffix):
    if text is not None:
      if not isinstance(text, str) or len(text) > 32 or '\0' in text:
        raise ApiError(422, 'bad_anchor', 'quote context must be at most 32 characters')
      reject_secrets(text)
  occurrence = data.get('quote_occurrence')
  if occurrence is not None and (type(occurrence) is not int or not 0 <= occurrence < 2**31):
    raise ApiError(422, 'bad_anchor', 'invalid quote occurrence')
  return prefix, suffix, occurrence


MAX_QUOTE_CHARS = 500
MAX_ANCHOR_SECTION_CHARS = 80
MAX_THREADS_PER_PARENT = 50
ALLOWED_ANCHOR_KINDS = ('body', 'question_card', 'widget')
_WIDGET_SHA_RE = re.compile(r'^[0-9a-f]{64}$')

_THREAD_BASE_SQL = """
  SELECT ct.id, ct.conversation_id, ct.parent_message_id, ct.quote_text, ct.anchor_kind,
         ct.created_by, ct.default_target_id, ct.dismissed_at, ct.dismissed_by,
         ct.created_at, ct.updated_at, ct.highlight_color,
         ct.quote_prefix, ct.quote_suffix, ct.quote_occurrence, ct.parent_body_sha,
         ct.anchor_section,
         cb.id AS cb_id, cb.display_name AS cb_display_name, cb.handle AS cb_handle,
         cb.kind AS cb_kind, cb.role AS cb_role, cb.avatar AS cb_avatar,
         dt.id AS dt_id, dt.display_name AS dt_display_name, dt.handle AS dt_handle,
         dt.kind AS dt_kind, dt.role AS dt_role, dt.avatar AS dt_avatar,
         db.id AS db_id, db.display_name AS db_display_name, db.handle AS db_handle,
         db.kind AS db_kind, db.role AS db_role, db.avatar AS db_avatar
  FROM comment_threads ct
  JOIN principals cb ON cb.id = ct.created_by
  LEFT JOIN principals dt ON dt.id = ct.default_target_id
  LEFT JOIN principals db ON db.id = ct.dismissed_by
"""


def _comment_person(row, prefix=''):
  if row is None:
    return None
  pid = row[f'{prefix}id']
  if pid is None:
    return None
  return {
    'id': pid,
    'display_name': row[f'{prefix}display_name'],
    'handle': row[f'{prefix}handle'],
    'kind': row[f'{prefix}kind'],
    'role': row[f'{prefix}role'],
    'avatar': loads(row[f'{prefix}avatar']),
  }


def _clean_quote(raw):
  if not isinstance(raw, str):
    raise ApiError(422, 'bad_quote', 'quote_text must be a non-empty string')
  quote = raw.replace('\r\n', '\n').replace('\r', '\n').strip()
  if not quote:
    raise ApiError(422, 'bad_quote', 'quote_text must not be empty')
  if len(quote) > MAX_QUOTE_CHARS:
    raise ApiError(422, 'quote_too_long', f'quote_text must be at most {MAX_QUOTE_CHARS} characters')
  return quote


def _clean_anchor_kind(raw):
  if raw is None:
    return None
  if raw not in ALLOWED_ANCHOR_KINDS:
    raise ApiError(422, 'bad_anchor_kind', "anchor_kind must be 'body', 'question_card', or 'widget'")
  return raw


def _clean_anchor_section(raw):
  if raw is None:
    return None
  if not isinstance(raw, str) or '\0' in raw:
    raise ApiError(422, 'bad_anchor', 'anchor_section must be a string')
  val = re.sub(r'\s+', ' ', raw).strip()
  if not val:
    return None
  if len(val) > MAX_ANCHOR_SECTION_CHARS:
    raise ApiError(422, 'bad_anchor', f'anchor_section must be at most {MAX_ANCHOR_SECTION_CHARS} characters')
  reject_secrets(val)
  return val


def _clean_widget_sha(raw):
  if raw is None:
    return None
  if not isinstance(raw, str) or not _WIDGET_SHA_RE.fullmatch(raw):
    raise ApiError(422, 'bad_anchor', 'invalid parent_body_sha')
  return raw


class CommentsMixin:
  """Backend CRUD, routing, unread tracking, and hydration for inline comment threads."""

  def _comment_observer(self, c, principal):
    if not is_senator(principal) or principal['kind'] != 'agent':
      return False
    seat = c.execute('SELECT connector FROM presence WHERE principal_id=?', (principal['id'],)).fetchone()
    return not seat or seat[0] != 'mcp' or self.mcp_read_all_effective(principal['id'], c)

  def _comment_writable(self, c, conv):
    if conv['kind'] not in ('project', 'task'):
      return True
    row = c.execute("SELECT status FROM projects WHERE id=COALESCE(?, (SELECT project_id FROM tasks WHERE id=?))",
                    (conv['project_id'], conv['task_id'])).fetchone()
    return row is not None and row[0] != 'archived'

  def _comment_participant(self, c, actor, conv, tid):
    if not tid or actor['kind'] != 'agent' or conv['kind'] not in ('project', 'task', 'owner_agent'):
      return False
    return bool(self._comment_observer(c, self._principal(c, actor['id'])) and self._comment_writable(c, conv)
                and c.execute('SELECT 1 FROM comment_thread_participants cp JOIN comment_threads ct ON ct.id=cp.thread_id '
                              'WHERE cp.thread_id=? AND cp.principal_id=? AND ct.conversation_id=? AND ct.dismissed_at IS NULL',
                              (tid, actor['id'], conv['id'])).fetchone())

  def _comment_candidates(self, c, actor, conv):
    """Single live audience projection for discovery, mention resolution and delivery."""
    if conv['kind'] not in ('project', 'task', 'owner_agent', 'agent_agent') or not self._comment_writable(c, conv):
      return []
    if actor['kind'] == 'owner' and conv['kind'] == 'agent_agent':
      return []
    observers = (actor['kind'] == 'owner' and conv['kind'] in ('owner_agent', 'project', 'task')
                 or actor['kind'] == 'agent' and conv['kind'] in ('project', 'task')
                 and self._is_member(c, conv['id'], actor['id']))
    rows = c.execute(
      "SELECT p.*, CASE WHEN cm.principal_id IS NULL THEN 'observer' ELSE 'member' END AS relation "
      "FROM principals p LEFT JOIN conversation_members cm ON cm.principal_id=p.id AND cm.conversation_id=? "
      "WHERE p.status='admitted' AND p.kind='agent' AND p.id!=? AND p.handle IS NOT NULL "
      "AND (cm.principal_id IS NOT NULL OR (? AND p.role IN ('senator','consul'))) ORDER BY relation, p.handle",
      (conv['id'], actor['id'], observers))
    return [r for r in rows if (r['relation'] == 'member' or self._comment_observer(c, r))
            and (actor['kind'] != 'guest' or self.guest_can_wake(c, actor['id'], conv['id'], r['id']))]

  def comment_mention_candidates(self, actor, cid, *, guest_api=False):
    with self.db.read() as c:
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()
      if guest_api:
        self._guest_api_scope(c, actor, conv, write=False)
      self._require_comment_conv(c, actor, conv)
      return [{**{k: r[k] for k in ('id', 'handle', 'display_name', 'relation')}, 'avatar': loads(r['avatar'])}
              for r in self._comment_candidates(c, actor, conv)]

  def _comment_targets(self, c, conv, actor, handles):
    by_handle = {r['handle'].lower(): r for r in self._comment_candidates(c, actor, conv)}
    return [by_handle[h] for h in handles if h in by_handle]

  def _require_comment_conv(self, c, actor, conv, *, write=False, include_all=False, reply_tid=None):
    if conv is None:
      raise ApiError(404, 'no_conversation', 'unknown conversation')
    if conv['kind'] == 'agent_guest':
      if not self._can_chat(c, conv['id'], actor) and actor['kind'] != 'owner':
        raise guest_not_found()
      if actor['kind'] == 'guest':
        raise guest_one_way()
      raise ApiError(403, 'read_only', 'comments unavailable in this chat')
    if not write:
      if not (self._can_chat(c, conv['id'], actor)
              or self._can_observe(c, actor, conv['kind'], include_all or actor['kind'] == 'owner')):
        raise ApiError(403, 'forbidden', 'you do not have access to this conversation')
      return

    if actor['kind'] == 'agent' and self._principal(c, actor['id'])['status'] != 'admitted':
      raise ApiError(403, 'forbidden', 'inactive sender')
    if not self._comment_writable(c, conv):
      raise ApiError(403, 'conversation_archived', 'conversation is not writable')
    if not self._can_chat(c, conv['id'], actor):
      if self._comment_participant(c, actor, conv, reply_tid):
        return
      if actor['kind'] == 'owner' and conv['kind'] == 'agent_agent':
        raise ApiError(403, 'read_only', 'agent-to-agent conversations are read-only for the owner')
      raise ApiError(403, 'forbidden', 'you cannot post in this conversation')
    if conv['kind'] == 'human_dm':
      peer = c.execute(
        'SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
        'WHERE cm.conversation_id=? AND cm.principal_id != ? LIMIT 1',
        (conv['id'], actor['id']),
      ).fetchone()
      ok, reason = human_dm_peer_status(c, actor, peer)
      if not ok:
        raise ApiError(403, 'peer_inactive', reason)

  def _admitted_agent_member(self, c, conv_id, pid, *, exclude_id=None):
    if pid is None or pid == exclude_id:
      return None
    return c.execute(
      'SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
      "WHERE cm.conversation_id=? AND p.id=? AND p.kind='agent' AND p.status='admitted'",
      (conv_id, pid),
    ).fetchone()

  def _parse_target_override(self, c, conv, sender, target_principal_id):
    if target_principal_id is None:
      return None
    if type(target_principal_id) is not int or not (0 < target_principal_id < 2**63):
      raise ApiError(422, 'bad_target', 'target_principal_id must be a positive integer')
    if conv['kind'] == 'human_dm':
      raise ApiError(422, 'bad_target', 'human direct messages cannot target an agent')
    target = self._admitted_agent_member(c, conv['id'], target_principal_id, exclude_id=sender['id'])
    if not target:
      raise ApiError(422, 'bad_target', 'target_principal_id must be another admitted agent in this conversation')
    return target

  def _fallback_group_comment_target(self, c, conv, parent_msg, exclude_id=None):
    if parent_msg is not None:
      parent_author = self._admitted_agent_member(c, conv['id'], parent_msg['sender_id'], exclude_id=exclude_id)
      if parent_author:
        return parent_author
    leader_id = None
    if conv['kind'] == 'task' and conv['task_id']:
      trow = c.execute('SELECT leader_principal_id, project_id FROM tasks WHERE id=?',
                       (conv['task_id'],)).fetchone()
      if trow:
        leader_id = trow['leader_principal_id']
        if leader_id is None:
          prow = c.execute('SELECT pm_principal_id FROM projects WHERE id=?',
                           (trow['project_id'],)).fetchone()
          leader_id = prow['pm_principal_id'] if prow else None
    elif conv['kind'] == 'project' and conv['project_id']:
      prow = c.execute('SELECT pm_principal_id FROM projects WHERE id=?',
                       (conv['project_id'],)).fetchone()
      leader_id = prow['pm_principal_id'] if prow else None
    if leader_id is not None:
      return self._admitted_agent_member(c, conv['id'], leader_id, exclude_id=exclude_id)
    return None

  def _resolve_comment_default_target(self, c, conv, parent_msg, sender, *, thread=None):
    if conv['kind'] == 'human_dm':
      return None
    if conv['kind'] == 'owner_agent':
      return c.execute(
        'SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
        "WHERE cm.conversation_id=? AND p.kind='agent' AND p.status='admitted' AND p.id != ? "
        'ORDER BY cm.principal_id LIMIT 1',
        (conv['id'], sender['id']),
      ).fetchone()
    if thread is not None:
      last_agent = c.execute(
        'SELECT p.* FROM messages m '
        'JOIN conversation_members cm ON cm.conversation_id = m.conversation_id AND cm.principal_id = m.sender_id '
        'JOIN principals p ON p.id = m.sender_id '
        "WHERE m.comment_thread_id=? AND p.kind='agent' AND p.status='admitted' AND p.id != ? "
        'ORDER BY m.id DESC LIMIT 1',
        (thread['id'], sender['id']),
      ).fetchone()
      if last_agent:
        return last_agent
      if thread['default_target_id'] is not None:
        stored = self._admitted_agent_member(c, conv['id'], thread['default_target_id'], exclude_id=sender['id'])
        if stored:
          return stored
    return self._fallback_group_comment_target(c, conv, parent_msg, exclude_id=sender['id'])

  def _hydrate_comment_threads(self, c, thread_rows):
    if not thread_rows:
      return []
    tids = [r['id'] for r in thread_rows]
    stats_rows = self._batched(
      'SELECT comment_thread_id, COUNT(*) AS message_count, MAX(id) AS latest_message_id '
      'FROM messages WHERE comment_thread_id IN ({marks}) GROUP BY comment_thread_id',
      tids, c=c,
    )
    stats_by_tid = {r['comment_thread_id']: r for r in stats_rows}
    latest_ids = [r['latest_message_id'] for r in stats_rows if r['latest_message_id'] is not None]
    latest_by_id = {}
    if latest_ids:
      latest_rows = self._batched(
        'SELECT m.id, m.body, m.created_at, '
        'p.id AS s_id, p.display_name AS s_display_name, p.handle AS s_handle, '
        'p.kind AS s_kind, p.role AS s_role, p.avatar AS s_avatar '
        'FROM messages m JOIN principals p ON p.id = m.sender_id WHERE m.id IN ({marks})',
        latest_ids, c=c,
      )
      latest_by_id = {r['id']: r for r in latest_rows}

    out = []
    for r in thread_rows:
      st = stats_by_tid.get(r['id'])
      latest_id = st['latest_message_id'] if st else None
      latest = latest_by_id.get(latest_id) if latest_id is not None else None
      out.append({
        'id': r['id'],
        'conversation_id': r['conversation_id'],
        'parent_message_id': r['parent_message_id'],
        'quote_text': r['quote_text'],
        'anchor_kind': r['anchor_kind'],
        'highlight_color': r['highlight_color'],
        'quote_prefix': r['quote_prefix'], 'quote_suffix': r['quote_suffix'],
        'quote_occurrence': r['quote_occurrence'], 'parent_body_sha': r['parent_body_sha'],
        'anchor_section': r['anchor_section'],
        'created_by': _comment_person(r, 'cb_'),
        'default_target': _comment_person(r, 'dt_'),
        'dismissed_at': r['dismissed_at'],
        'dismissed_by': _comment_person(r, 'db_'),
        'created_at': r['created_at'],
        'updated_at': r['updated_at'],
        'message_count': st['message_count'] if st else 0,
        'latest_message_id': latest_id,
        'latest_sender': _comment_person(latest, 's_') if latest else None,
        'latest_body': latest['body'] if latest else None,
        'latest_created_at': latest['created_at'] if latest else None,
      })
    return out

  def comment_thread_summary(self, c, tid):
    row = c.execute(_THREAD_BASE_SQL + ' WHERE ct.id=?', (tid,)).fetchone()
    if not row:
      return None
    return self._hydrate_comment_threads(c, [row])[0]

  def comment_threads_for_parents(self, c, parent_ids):
    if not parent_ids:
      return {}
    rows = self._batched(
      _THREAD_BASE_SQL + ' WHERE ct.parent_message_id IN ({marks}) ORDER BY ct.id ASC',
      parent_ids, c=c,
    )
    by_parent = {}
    for view in self._hydrate_comment_threads(c, rows):
      by_parent.setdefault(view['parent_message_id'], []).append(view)
    return by_parent

  def unread_comments_map(self, c, viewer_id, conv_ids, *, is_guest=False):
    if not viewer_id or not conv_ids:
      return {}
    guest_filter = (
      "AND NOT EXISTS (SELECT 1 FROM message_compact_meta cm_w "
      "WHERE cm_w.message_id=ct.parent_message_id AND cm_w.compact_kind='wakeup') "
      if is_guest else ''
    )
    rows = self._batched(
      'SELECT m.conversation_id, m.comment_thread_id, ct.parent_message_id, '
      'EXISTS (SELECT 1 FROM message_mentions mm WHERE mm.message_id=m.id AND mm.principal_id=?) AS mentioned '
      'FROM conversations cv '
      'LEFT JOIN conversation_reads cr ON cr.conversation_id = cv.id AND cr.principal_id = ? '
      'JOIN messages m INDEXED BY ix_messages_conv_comments ON m.conversation_id = cv.id '
      'AND m.comment_thread_id IS NOT NULL AND m.id > COALESCE(cr.last_read_message_id, 0) '
      'JOIN comment_threads ct ON ct.id = m.comment_thread_id '
      'WHERE cv.id IN ({marks}) '
      'AND ct.dismissed_at IS NULL '
      + guest_filter +
      'AND m.sender_id != ? '
      'ORDER BY m.id ASC',
      conv_ids, head=(viewer_id, viewer_id), tail=(viewer_id,), c=c,
    )
    result = {}
    for r in rows:
      cid = r['conversation_id']
      entry = result.get(cid)
      if entry is None:
        result[cid] = {
          'count': 1, 'mention_count': r['mentioned'],
          'thread_id': r['comment_thread_id'],
          'parent_id': r['parent_message_id'],
        }
      else:
        entry['count'] += 1
        entry['mention_count'] += r['mentioned']
    return result

  def owner_comment_needs(self, c, owner_id):
    if not owner_id:
      return []
    rows = c.execute(
      'SELECT m.id AS message_id, m.conversation_id, m.comment_thread_id, m.sender_id, '
      'm.body, m.created_at, '
      'ct.parent_message_id, ct.quote_text, ct.anchor_kind, ct.updated_at, '
      'cv.kind AS conversation_kind, '
      "CASE WHEN cv.kind='task' THEN t.title WHEN cv.kind='project' THEN p.name ELSE NULL END AS conversation_title, "
      'cv.project_id, cv.task_id, '
      's.id AS s_id, s.display_name AS s_display_name, s.handle AS s_handle, '
      's.kind AS s_kind, s.role AS s_role, s.avatar AS s_avatar, '
      'p.name AS project_name, t.title AS task_title '
      'FROM comment_threads ct '
      'JOIN messages m INDEXED BY ix_messages_comment_thread ON m.comment_thread_id = ct.id '
      'JOIN conversations cv ON cv.id = ct.conversation_id '
      'JOIN principals s ON s.id = m.sender_id '
      'LEFT JOIN projects p ON p.id = cv.project_id '
      'LEFT JOIN tasks t ON t.id = cv.task_id '
      'LEFT JOIN conversation_reads cr ON cr.conversation_id = cv.id AND cr.principal_id = ? '
      'WHERE ct.dismissed_at IS NULL '
      'AND m.comment_thread_id IS NOT NULL '
      "AND cv.kind != 'agent_agent' "
      "AND (cv.kind != 'human_dm' OR EXISTS (SELECT 1 FROM conversation_members cm "
      'WHERE cm.conversation_id = cv.id AND cm.principal_id = ?)) '
      'AND m.sender_id != ? '
      'AND m.id > COALESCE(cr.last_read_message_id, 0) '
      'ORDER BY m.id DESC',
      (owner_id, owner_id, owner_id),
    ).fetchall()
    by_thread = {}
    ordered = []
    for r in rows:
      tid = r['comment_thread_id']
      if tid not in by_thread:
        if len(ordered) >= 50:
          continue
        item = {
          'thread_id': tid,
          'conversation_id': r['conversation_id'],
          'conversation_kind': r['conversation_kind'],
          'conversation_title': r['conversation_title'],
          'project_id': r['project_id'],
          'project_name': r['project_name'],
          'task_id': r['task_id'],
          'task_title': r['task_title'],
          'parent_message_id': r['parent_message_id'],
          'message_id': r['message_id'],
          'sender_id': r['sender_id'],
          'sender': _comment_person(r, 's_'),
          'quote_text': r['quote_text'],
          'anchor_kind': r['anchor_kind'],
          'body': r['body'],
          'created_at': r['created_at'],
          'unread_count': 1,
        }
        by_thread[tid] = item
        ordered.append(item)
      else:
        by_thread[tid]['unread_count'] += 1
    return ordered

  # --- Task #353: a Guest API caller (a Home's guest shell) ---------------------------------------------------------
  # Its session is checked first (401 once revoked, even mid-request), then its grant: a chat it may not see answers
  # exactly as an id that does not exist (404 not_found), so nothing tells them apart. Writes then take its posting
  # rules (one-way chats, the read-and-post ceiling) and, for a new message only, the Guest message limits, which
  # count comment messages with chat messages (source 'guest_api'). Its comments are queued like its messages.

  def _guest_api_input(self, data):
    if data.get('mode') not in (None, 'queue') or data.get('awaiting_owner'):
      raise ApiError(422, 'bad_body', 'guest comments are queued: mode and awaiting_owner are not accepted')
    ids = data.get('attachment_ids')
    if ids is not None:
      from .attachments import shell_attachment_limits
      limit = shell_attachment_limits(self.settings)['max_attachments_per_message']
      if not isinstance(ids, list) or len(ids) > limit:
        raise ApiError(422, 'bad_attachment_ids', 'expected a list of attachment IDs within the limit')

  def _guest_api_scope(self, c, actor, conv, *, write):
    if 'shell_session_hash' in actor.keys():
      self.guest_shell_session_now(c, actor)
    else:
      self.guest_ceiling_now(c, actor)
    if conv is None or not guest_conv_allowed(c, actor['id'], conv['id']):
      raise guest_not_found()
    if write:
      self.require_guest_post_chat(c, actor, conv['id'])

  def create_comment_thread(self, actor, parent_mid, data, *, source=None):
    if source:
      self._guest_api_input(data)
    quote_text = _clean_quote(data.get('quote_text'))
    reject_secrets(quote_text)
    raw_anchor_kind = _clean_anchor_kind(data.get('anchor_kind'))
    anchor_section = _clean_anchor_section(data.get('anchor_section'))
    client_sha = _clean_widget_sha(data.get('parent_body_sha'))
    color = _color(data.get('highlight_color', 'amber'))
    prefix, suffix, occurrence = _coordinates(data)
    body = str(data.get('body') or '')
    attachment_ids = self.validate_attachment_ids(data.get('attachment_ids'))
    if not body.strip() and not attachment_ids:
      raise ApiError(422, 'empty_body', 'message body is empty')
    raw_cmid = data.get('client_msg_id')
    client_msg_id = (str(raw_cmid)[:64] if raw_cmid else None)
    now = self.now()

    with self.db.tx() as c:
      parent_msg = c.execute('SELECT * FROM messages WHERE id=?', (parent_mid,)).fetchone()
      if not parent_msg:
        raise guest_not_found() if source else ApiError(404, 'no_message', 'unknown message')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (parent_msg['conversation_id'],)).fetchone()
      if source:
        self._guest_api_scope(c, actor, conv, write=True)
      self._require_comment_conv(c, actor, conv, write=True)
      if self._is_hidden_quiet_action(c, parent_msg, actor):
        raise guest_not_found() if source else ApiError(404, 'no_message', 'unknown message')
      if parent_msg['comment_thread_id'] is not None:
        raise ApiError(422, 'nested_comment_unsupported', 'comments cannot be nested inside another comment thread')
      ws = c.execute('SELECT bundle_sha256 FROM widget_states WHERE message_id=?', (parent_mid,)).fetchone()
      is_widget = (parent_msg['message_kind'] == 'widget' and ws is not None)
      if raw_anchor_kind is None:
        anchor_kind = 'widget' if (is_widget and quote_text not in (parent_msg['body'] or '')) else 'body'
      else:
        anchor_kind = raw_anchor_kind
      if anchor_kind == 'widget' and not is_widget:
        raise ApiError(422, 'bad_anchor_kind', "anchor_kind 'widget' is valid only on widget messages")
      if anchor_kind != 'widget' and anchor_section is not None:
        raise ApiError(422, 'bad_anchor', 'anchor_section is only valid for widget comments')
      parent_body_sha = (
        (client_sha or ws['bundle_sha256']) if anchor_kind == 'widget'
        else hashlib.sha256(parent_msg['body'].encode('utf8')).hexdigest()
      )

      if client_msg_id:
        dup = c.execute('SELECT * FROM messages WHERE sender_id=? AND client_msg_id=?',
                        (actor['id'], client_msg_id)).fetchone()
        if dup:
          if dup['comment_thread_id'] is None:
            raise ApiError(409, 'client_msg_id_conflict',
                           'client_msg_id already used with different message content')
          dthread = c.execute('SELECT * FROM comment_threads WHERE id=?',
                              (dup['comment_thread_id'],)).fetchone()
          if (not dthread or dthread['parent_message_id'] != parent_mid
              or dthread['quote_text'] != quote_text or dthread['anchor_kind'] != anchor_kind
              or dthread['anchor_section'] != anchor_section
              or (prefix, suffix, occurrence) != (dthread['quote_prefix'], dthread['quote_suffix'], dthread['quote_occurrence'])
              or dup['body'] != body):
            raise ApiError(409, 'client_msg_id_conflict',
                           'client_msg_id already used with different message content')
          return {
            'thread': self.comment_thread_summary(c, dthread['id']),
            'message': self.message_view(dup['id'], c=c, viewer=actor),
            'duplicate': True,
          }

      if source:
        self._check_guest_post_limits(c, actor, conv['id'], now)   # a new message only (a replay returned above)
      existing_count = c.execute('SELECT COUNT(*) FROM comment_threads WHERE parent_message_id=?',
                                 (parent_mid,)).fetchone()[0]
      if existing_count >= MAX_THREADS_PER_PARENT:
        raise ApiError(409, 'comment_limit_reached',
                       f'a message can have at most {MAX_THREADS_PER_PARENT} comment threads')

      target_override = self._parse_target_override(c, conv, actor, data.get('target_principal_id'))
      if actor['kind'] == 'guest' and target_override is not None:
        if not self.guest_can_wake(c, actor['id'], conv['id'], target_override['id']):
          target_override = None
      default_target_id = None
      if conv['kind'] in ('project', 'task'):
        mentions = _extract_mentions(body)
        mention_targets = self._comment_targets(c, conv, actor, mentions) if mentions else []
        if actor['kind'] == 'guest' and mention_targets:
          mention_targets = [t for t in mention_targets if self.guest_can_wake(c, actor['id'], conv['id'], t['id'])]
        if mention_targets and mention_targets[0]['relation'] == 'member':
          default_target_id = mention_targets[0]['id']
        elif target_override is not None:
          default_target_id = target_override['id']
        elif actor['kind'] == 'agent':
          default_target_id = actor['id']
        else:
          fallback = self._resolve_comment_default_target(c, conv, parent_msg, actor)
          default_target_id = fallback['id'] if fallback else None
      elif conv['kind'] == 'owner_agent':
        agent_row = c.execute(
          'SELECT p.id FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
          "WHERE cm.conversation_id=? AND p.kind='agent' AND p.status='admitted' LIMIT 1",
          (conv['id'],),
        ).fetchone()
        default_target_id = agent_row['id'] if agent_row else None

      cur = c.execute(
        'INSERT INTO comment_threads(conversation_id, parent_message_id, quote_text, anchor_kind, '
        'created_by, default_target_id, created_at, updated_at, highlight_color, quote_prefix, quote_suffix, '
        'quote_occurrence, parent_body_sha, anchor_section) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (conv['id'], parent_mid, quote_text, anchor_kind, actor['id'], default_target_id, now, now,
         color, prefix, suffix, occurrence, parent_body_sha, anchor_section),
      )
      tid = cur.lastrowid
      cm_parent = c.execute(
        'SELECT run_anchor_id, coalescable FROM message_compact_meta WHERE message_id=?',
        (parent_mid,),
      ).fetchone()
      if cm_parent is not None and cm_parent['coalescable']:
        old_anchor = cm_parent['run_anchor_id']
        c.execute(
          'UPDATE message_compact_meta SET coalescable=0, run_anchor_id=? WHERE message_id=?',
          (parent_mid, parent_mid),
        )
        next_row = c.execute(
          'SELECT message_id FROM message_compact_meta '
          'WHERE conversation_id=? AND run_anchor_id=? AND coalescable=1 AND message_id>? '
          'ORDER BY message_id ASC LIMIT 1',
          (conv['id'], old_anchor, parent_mid),
        ).fetchone()
        if next_row is not None:
          c.execute(
            'UPDATE message_compact_meta SET run_anchor_id=? '
            'WHERE conversation_id=? AND run_anchor_id=? AND coalescable=1 AND message_id>?',
            (next_row['message_id'], conv['id'], old_anchor, parent_mid),
          )
      thread_row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      res = self._send_in_tx(
        c, actor, body=body, mode='queue' if source else data.get('mode'), client_msg_id=client_msg_id,
        attachment_ids=attachment_ids, client_sent_at=data.get('client_sent_at'),
        awaiting_owner=False if source else data.get('awaiting_owner', False),
        conv=conv, comment_thread_id=tid, comment_op='thread_created',
        comment_target_override=target_override, parent_msg=parent_msg, thread_row=thread_row, now=now,
        **({'source': source} if source else {}),
      )
      summary = self.comment_thread_summary(c, tid)
    return {'thread': summary, **self._finish_send(res)}

  def get_comment_thread(self, actor, tid, *, include_all=False, guest_api=False):
    with self.db.read() as c:
      thread_row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      if not thread_row:
        raise guest_not_found() if guest_api else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (thread_row['conversation_id'],)).fetchone()
      if guest_api:
        self._guest_api_scope(c, actor, conv, write=False)
      self._require_comment_conv(c, actor, conv, write=False, include_all=include_all)
      if self._hidden_quiet_ids(c, actor, [thread_row['parent_message_id']]):
        raise guest_not_found() if guest_api else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      summary = self.comment_thread_summary(c, tid)
      mids = [r[0] for r in c.execute('SELECT id FROM messages WHERE comment_thread_id=? ORDER BY id ASC',
                                      (tid,)).fetchall()]
      return {'thread': summary, 'messages': self.message_views(mids, c=c, viewer=actor)}

  def post_comment_message(self, actor, tid, data, *, source=None):
    if source:
      self._guest_api_input(data)
    raw_reply = data.get('reply_to_id')
    if raw_reply is not None and (type(raw_reply) is not int or raw_reply <= 0):
      raise ApiError(422, 'bad_reply_target', 'reply_to_id must be a positive integer')
    body = str(data.get('body') or '')
    now = self.now()
    with self.db.tx() as c:
      thread_row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      if not thread_row:
        raise guest_not_found() if source else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (thread_row['conversation_id'],)).fetchone()
      if source:
        self._guest_api_scope(c, actor, conv, write=True)
      self._require_comment_conv(c, actor, conv, write=True, reply_tid=tid)
      if self._hidden_quiet_ids(c, actor, [thread_row['parent_message_id']]):
        raise guest_not_found() if source else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      parent_msg = c.execute('SELECT * FROM messages WHERE id=?',
                             (thread_row['parent_message_id'],)).fetchone()
      if raw_reply is not None:
        rm = c.execute('SELECT id, conversation_id, comment_thread_id FROM messages WHERE id=?',
                       (raw_reply,)).fetchone()
        if (not rm or rm['conversation_id'] != conv['id']
            or rm['comment_thread_id'] not in (tid, None)
            or (rm['comment_thread_id'] is None and rm['id'] != thread_row['parent_message_id'])):
          raise ApiError(422, 'bad_reply_target', 'reply_to_id must belong to this comment thread')
      # A replay of a message already sent (same client_msg_id) changes nothing here and is not charged: the send
      # below returns it (or refuses different content) before any limit or default-target update.
      cmid = data.get('client_msg_id')
      replay = bool(cmid) and c.execute('SELECT 1 FROM messages WHERE sender_id=? AND client_msg_id=?',
                                        (actor['id'], str(cmid)[:64])).fetchone() is not None
      target_override = (
        None if replay
        else self._parse_target_override(c, conv, actor, data.get('target_principal_id'))
      )
      if actor['kind'] == 'guest' and target_override is not None:
        if not self.guest_can_wake(c, actor['id'], conv['id'], target_override['id']):
          target_override = None
      if target_override is not None and conv['kind'] in ('project', 'task') and actor['kind'] in ('owner', 'guest'):
        mentions = _extract_mentions(body)
        if not mentions:
          c.execute('UPDATE comment_threads SET default_target_id=? WHERE id=?', (target_override['id'], tid))
          thread_row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      if source and not replay:
        self._check_guest_post_limits(c, actor, conv['id'], now)

      res = self._send_in_tx(
        c, actor, body=body, mode='queue' if source else data.get('mode'), client_msg_id=data.get('client_msg_id'),
        reply_to_id=raw_reply, attachment_ids=data.get('attachment_ids'),
        client_sent_at=data.get('client_sent_at'),
        awaiting_owner=False if source else data.get('awaiting_owner', False),
        conv=conv, comment_thread_id=tid, comment_op='message',
        comment_target_override=target_override, parent_msg=parent_msg, thread_row=thread_row, now=now,
        **({'source': source} if source else {}),
      )
      summary = self.comment_thread_summary(c, tid)
    result = self._finish_send(res)
    return result if result.get('suppressed') else {'thread': summary, **result}

  def set_comment_color(self, actor, tid, value, *, guest_api=False):
    color = _color(value)
    changed = False
    with self.db.tx() as c:
      row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      if not row:
        raise guest_not_found() if guest_api else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (row['conversation_id'],)).fetchone()
      if guest_api:
        self._guest_api_scope(c, actor, conv, write=True)
      self._require_comment_conv(c, actor, conv, write=True)
      if self._hidden_quiet_ids(c, actor, [row['parent_message_id']]):
        raise guest_not_found() if guest_api else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      if actor['kind'] != 'owner' and actor['id'] != row['created_by']:
        raise ApiError(403, 'forbidden', 'only the creator or Owner can change the highlight')
      if row['highlight_color'] != color:
        changed = True
        c.execute('UPDATE comment_threads SET highlight_color=?, updated_at=? WHERE id=?', (color, self.now(), tid))
        extra = {}
        if conv['kind'] == 'human_dm':
          extra['member_ids'] = [r[0] for r in c.execute(
            'SELECT principal_id FROM conversation_members WHERE conversation_id=?', (conv['id'],))]
        self.events.append(c, 'comment', op='update', thread_id=tid, parent_message_id=row['parent_message_id'],
                           conversation_id=conv['id'], conversation_kind=conv['kind'], sender_id=actor['id'],
                           actor_id=actor['id'], highlight_color=color, **extra)
      view = self.comment_thread_summary(c, tid)
    if changed:
      self.events.notify()
    return {'thread': view}

  def set_comment_thread_dismissed(self, actor, tid, dismissed, *, source=None):
    if type(dismissed) is not bool:
      raise ApiError(422, 'bad_dismissed', 'dismissed must be a boolean')
    now = self.now()
    changed = False
    with self.db.tx() as c:
      thread_row = c.execute('SELECT * FROM comment_threads WHERE id=?', (tid,)).fetchone()
      if not thread_row:
        raise guest_not_found() if source else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (thread_row['conversation_id'],)).fetchone()
      if source:
        self._guest_api_scope(c, actor, conv, write=True)
      self._require_comment_conv(c, actor, conv, write=True)
      if self._hidden_quiet_ids(c, actor, [thread_row['parent_message_id']]):
        raise guest_not_found() if source else ApiError(404, 'no_comment_thread', 'unknown comment thread')
      if actor['kind'] == 'guest' and thread_row['created_by'] != actor['id']:
        raise ApiError(403, 'forbidden', 'guests may only dismiss or reopen comment threads they created')

      currently_dismissed = thread_row['dismissed_at'] is not None
      if dismissed and not currently_dismissed:
        c.execute('DELETE FROM comment_thread_participants WHERE thread_id=?', (tid,))
        c.execute(
          'UPDATE comment_threads SET dismissed_at=?, dismissed_by=?, updated_at=? WHERE id=?',
          (now, actor['id'], now, tid),
        )
        changed = True
      elif not dismissed and currently_dismissed:
        c.execute(
          'UPDATE comment_threads SET dismissed_at=NULL, dismissed_by=NULL, updated_at=? WHERE id=?',
          (now, tid),
        )
        changed = True

      if changed:
        extra = {}
        if conv['kind'] == 'human_dm':
          extra['member_ids'] = [r[0] for r in c.execute(
            'SELECT principal_id FROM conversation_members WHERE conversation_id=?', (conv['id'],),
          ).fetchall()]
        self.events.append(
          c, 'comment',
          op='dismissed' if dismissed else 'reopened',
          thread_id=tid,
          parent_message_id=thread_row['parent_message_id'],
          conversation_id=conv['id'],
          conversation_kind=conv['kind'],
          dismissed=dismissed,
          sender_id=actor['id'],
          actor_id=actor['id'],
          **extra,
        )
      summary = self.comment_thread_summary(c, tid)
    if changed:
      self.events.notify()
    return {'thread': summary}
