# =============================================================================
# work_inspector.py: Owner-only agent live work & waiting queue inspection.
# =============================================================================

import re

from .db import loads
from .events import ApiError


_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\([^)]+\)')
_MD_MARK_RE = re.compile(r'(?:^|\s)[#>*_~`]+|[*_~`]+')
_WS_RE = re.compile(r'\s+')


def plain_snippet(body, limit=140, att_summary=None):
  """Compact plain-text one-line snippet for queue and inspector cards."""
  text = (body or '').strip()
  if text:
    text = _MD_LINK_RE.sub(r'\1', text)
    text = text.replace('```', ' ')
    text = _MD_MARK_RE.sub(' ', text)
    text = _WS_RE.sub(' ', text).strip()
    if len(text) > limit:
      return text[: max(1, limit - 1)].rstrip() + '…'
    return text
  if att_summary:
    count, first_file = att_summary
    if first_file:
      raw = '[File] ' + first_file
      return raw[: max(1, limit - 1)].rstrip() + '…' if len(raw) > limit else raw
    if count == 1:
      return '[Image]'
    if count:
      return f'[Image x{count}]'
  return ''


def _normalize_bullets(raw):
  if not isinstance(raw, list):
    return None
  out = []
  for b in raw:
    if not isinstance(b, dict) or not isinstance(b.get('text'), str) or not b['text'].strip():
      continue
    st = b.get('status') or b.get('state') or 'pending'
    if st not in ('done', 'active', 'pending'):
      st = 'pending'
    entry = {'text': b['text'][:200], 'status': st}
    if isinstance(b.get('tag'), str) and b['tag']:
      entry['tag'] = b['tag']
    out.append(entry)
  return out


class WorkInspectorMixin:

  @staticmethod
  def _conv_meta_map(c, conv_ids):
    ids = sorted({int(i) for i in conv_ids if i is not None})
    if not ids:
      return {}
    marks = ','.join('?' for _ in ids)
    rows = c.execute(
      f"""SELECT cv.id, cv.kind, cv.project_id AS cv_project_id, cv.task_id,
                 tk.title AS task_title, tk.project_id AS task_project_id,
                 pr.name AS project_name
          FROM conversations cv
          LEFT JOIN tasks tk ON tk.id = cv.task_id
          LEFT JOIN projects pr ON pr.id = COALESCE(cv.project_id, tk.project_id)
          WHERE cv.id IN ({marks})""",
      tuple(ids),
    ).fetchall()
    out = {}
    for r in rows:
      project_id = r['cv_project_id'] if r['cv_project_id'] is not None else r['task_project_id']
      title = r['task_title'] if r['kind'] == 'task' else (r['project_name'] if r['kind'] == 'project' else None)
      out[r['id']] = {
        'id': r['id'],
        'kind': r['kind'],
        'title': title,
        'project_id': project_id,
        'project_name': r['project_name'],
        'task_id': r['task_id'],
      }
    return out

  @staticmethod
  def _principal_brief_map(c, principal_ids):
    ids = sorted({int(i) for i in principal_ids if i is not None})
    if not ids:
      return {}
    marks = ','.join('?' for _ in ids)
    rows = c.execute(
      f'SELECT id, kind, handle, display_name, avatar FROM principals WHERE id IN ({marks})',
      tuple(ids),
    ).fetchall()
    return {
      r['id']: {
        'id': r['id'],
        'kind': r['kind'],
        'handle': r['handle'],
        'display_name': r['display_name'],
        'avatar': loads(r['avatar']),
      }
      for r in rows
    }

  def _last_conversation_for(self, c, pid):
    row = c.execute(
      """SELECT mid, conversation_id, at FROM (
           SELECT m.id AS mid, m.conversation_id, m.created_at AS at
           FROM messages m
           WHERE m.sender_id = ?
           UNION ALL
           SELECT m.id AS mid, m.conversation_id, m.delivered_at AS at
           FROM messages m
           WHERE m.recipient_id = ? AND m.delivered_at IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
           UNION ALL
           SELECT md.message_id AS mid, m.conversation_id, md.delivered_at AS at
           FROM message_deliveries md
           JOIN messages m ON m.id = md.message_id
           WHERE md.recipient_id = ? AND md.delivered_at IS NOT NULL
         ) ORDER BY at DESC, mid DESC LIMIT 1""",
      (pid, pid, pid),
    ).fetchone()
    if not row:
      return None
    meta = self._conv_meta_map(c, [row['conversation_id']]).get(row['conversation_id'])
    if not meta:
      return None
    return {**meta, 'message_id': row['mid'], 'at': row['at']}

  def principal_work(self, pid, limit=50):
    """Owner-only live work, delivering, and waiting queue snapshot for one agent."""
    if limit is None or limit == '':
      lim = 50
    else:
      if isinstance(limit, bool):
        raise ApiError(422, 'bad_limit', 'limit must be an integer')
      try:
        lim = int(limit)
      except (TypeError, ValueError):
        raise ApiError(422, 'bad_limit', 'limit must be an integer')
      lim = max(1, min(200, lim))

    with self.db.lock:
      c = self.db.conn
      now = self.now()
      max_attempts = int(self.settings.max_attempts)
      stale_sec = self.settings.progress_stale_sec

      p = c.execute("SELECT * FROM principals WHERE id=? AND kind='agent'", (pid,)).fetchone()
      if not p:
        raise ApiError(404, 'no_principal', 'unknown agent')

      pres = self.presence_view(pid)
      pr_row = c.execute(
        'SELECT last_activity_at FROM presence WHERE principal_id=?', (pid,),
      ).fetchone()
      last_act = pr_row['last_activity_at'] if pr_row else None

      # i. Waiting queue: exact _try_claim_batch UNION & priority DESC, created_at, msg_id order,
      #    excluding leased rows and exhausted rows (attempts >= max_attempts).
      waiting_sql = """
        SELECT 0 AS is_deliv, m.id AS msg_id, NULL AS deliv_id, m.conversation_id,
               m.sender_id, m.mode, m.priority, m.attempts, m.created_at, m.body,
               m.state, m.lease_until
        FROM messages m
        WHERE m.recipient_id = ?
          AND m.state = 'waiting'
          AND (m.lease_until IS NULL OR m.lease_until < ?)
          AND m.attempts < ?
          AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
        UNION ALL
        SELECT 1 AS is_deliv, md.message_id AS msg_id, md.id AS deliv_id, m.conversation_id,
               m.sender_id, md.mode, md.priority, md.attempts, md.created_at, m.body,
               md.state, md.lease_until
        FROM message_deliveries md
        JOIN messages m ON m.id = md.message_id
        WHERE md.recipient_id = ?
          AND md.state = 'waiting'
          AND (md.lease_until IS NULL OR md.lease_until < ?)
          AND md.attempts < ?
      """
      waiting_params = (pid, now, max_attempts, pid, now, max_attempts)
      waiting_total = c.execute(
        f'SELECT COUNT(*) FROM ({waiting_sql})', waiting_params,
      ).fetchone()[0]
      waiting_rows = c.execute(
        f'SELECT * FROM ({waiting_sql}) ORDER BY priority DESC, created_at ASC, msg_id ASC LIMIT ?',
        waiting_params + (lim,),
      ).fetchall()

      # ii. Delivering: actively leased waiting rows (including final attempt where attempts == max_attempts)
      #     plus unconfirmed rows (non-reorderable).
      delivering_sql = """
        SELECT 0 AS is_deliv, m.id AS msg_id, NULL AS deliv_id, m.conversation_id,
               m.sender_id, m.mode, m.priority, m.attempts, m.created_at, m.body,
               m.state, m.lease_until
        FROM messages m
        WHERE m.recipient_id = ?
          AND ((m.state = 'waiting' AND m.lease_until IS NOT NULL AND m.lease_until >= ?)
               OR m.state = 'unconfirmed')
          AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
        UNION ALL
        SELECT 1 AS is_deliv, md.message_id AS msg_id, md.id AS deliv_id, m.conversation_id,
               m.sender_id, md.mode, md.priority, md.attempts, md.created_at, m.body,
               md.state, md.lease_until
        FROM message_deliveries md
        JOIN messages m ON m.id = md.message_id
        WHERE md.recipient_id = ?
          AND ((md.state = 'waiting' AND md.lease_until IS NOT NULL AND md.lease_until >= ?)
               OR md.state = 'unconfirmed')
      """
      delivering_rows = c.execute(
        f'SELECT * FROM ({delivering_sql}) ORDER BY priority DESC, created_at ASC, msg_id ASC',
        (pid, now, pid, now),
      ).fetchall()

      # iii. Current live work via registry.current_work + per-agent progress row.
      work = self.current_work(c, pid, pres, now)
      now_msg = None
      now_deliv = None
      now_prog = None
      if work:
        now_msg = c.execute(
          'SELECT id, conversation_id, sender_id, body, created_at, delivered_at FROM messages WHERE id=?',
          (work['message_id'],),
        ).fetchone()
        if now_msg:
          now_deliv = c.execute(
            'SELECT id, delivered_at FROM message_deliveries WHERE message_id=? AND recipient_id=?',
            (now_msg['id'], pid),
          ).fetchone()
          if now_deliv:
            prow = c.execute(
              'SELECT phase, summary, bullets, updated_at FROM delivery_progress '
              'WHERE message_id=? AND recipient_id=?',
              (now_msg['id'], pid),
            ).fetchone()
          else:
            prow = c.execute(
              'SELECT phase, summary, bullets, updated_at FROM message_progress WHERE message_id=?',
              (now_msg['id'],),
            ).fetchone()
          if prow and prow['phase'] != 'done':
            ref = prow['updated_at']
            if isinstance(last_act, (int, float)) and last_act > ref:
              ref = last_act
            now_prog = {
              'phase': prow['phase'],
              'summary': prow['summary'],
              'bullets': _normalize_bullets(loads(prow['bullets'])),
              'updated_at': prow['updated_at'],
              'stale': bool(now - ref > stale_sec),
            }

      all_rows = list(delivering_rows) + list(waiting_rows)
      conv_ids = [r['conversation_id'] for r in all_rows]
      sender_ids = [r['sender_id'] for r in all_rows]
      msg_ids = [r['msg_id'] for r in all_rows]
      if now_msg:
        conv_ids.append(now_msg['conversation_id'])
        sender_ids.append(now_msg['sender_id'])
        msg_ids.append(now_msg['id'])

      conv_map = self._conv_meta_map(c, conv_ids)
      sender_map = self._principal_brief_map(c, sender_ids)
      att_map = self.attachment_excerpts(msg_ids) if msg_ids else {}

      now_view = None
      if work and now_msg:
        started_at = (
          now_deliv['delivered_at'] if (now_deliv and now_deliv['delivered_at'] is not None)
          else now_msg['delivered_at'] if now_msg['delivered_at'] is not None
          else work['since']
        )
        now_view = {
          'message_id': now_msg['id'],
          'delivery_id': now_deliv['id'] if now_deliv else None,
          'conversation': conv_map.get(now_msg['conversation_id']),
          'sender': sender_map.get(now_msg['sender_id']),
          'snippet': plain_snippet(now_msg['body'], 140, att_map.get(now_msg['id'])),
          'started_at': started_at,
          'progress': now_prog,
        }

      def fmt_item(r, position=None):
        return {
          'item_key': f"d:{r['deliv_id']}" if r['is_deliv'] else f"m:{r['msg_id']}",
          'position': position,
          'message_id': r['msg_id'],
          'delivery_id': r['deliv_id'],
          'conversation': conv_map.get(r['conversation_id']),
          'sender': sender_map.get(r['sender_id']),
          'mode': r['mode'],
          'priority': int(r['priority']),
          'attempts': int(r['attempts']),
          'created_at': r['created_at'],
          'snippet': plain_snippet(r['body'], 140, att_map.get(r['msg_id'])),
          'state': r['state'],
          'leased': bool(r['state'] == 'waiting' and r['lease_until'] is not None and r['lease_until'] >= now),
        }

      delivering = [fmt_item(r, position=None) for r in delivering_rows]
      waiting = [fmt_item(r, position=idx) for idx, r in enumerate(waiting_rows, start=1)]

      eff = pres['effective_status']
      idle_since = pres.get('effective_since') if eff == 'idle' else None
      last_conv = self._last_conversation_for(c, pid) if now_view is None else None

      return {
        'server_now': now,
        'agent': {
          'id': p['id'],
          'handle': p['handle'],
          'display_name': p['display_name'],
          'effective_status': eff,
          'online': bool(pres['online']),
          'hold': p['hold_since'] is not None,
          'hold_since': p['hold_since'],
          'hold_reason': p['hold_reason'] if p['hold_since'] is not None else None,
          'avatar': loads(p['avatar']),
        },
        'now': now_view,
        'idle_since': idle_since,
        'last_conversation': last_conv,
        'delivering': delivering,
        'waiting': waiting,
        'waiting_total': int(waiting_total),
        'capabilities': {
          'can_front': False,
          'can_priority': False,
          'can_cancel': False,
        },
      }
