# =============================================================================
# work_inspector.py: Owner-only agent live work & waiting queue inspection.
# =============================================================================

import re

from .db import loads
from .events import ApiError
from .progress import (
  clean_bullet_full_text, clean_bullet_summary, enforce_packet_full_text_budget,
)
from .registry import WORKING_STATUSES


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


def _body_preview(body, limit=2000):
  """Bounded plain-readable message preview preserving paragraph structure."""
  text = (body or '').replace('\r\n', '\n').replace('\r', '\n').strip()
  if not text:
    return ''
  if len(text) > limit:
    return text[: max(1, limit - 1)].rstrip() + '…'
  return text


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
    entry.update({k: b[k] for k in ('kind', 'stopped', 'message_id', 'at', 'since') if k in b})
    sm = clean_bullet_summary(b.get('summary'))
    if isinstance(sm, str):
      entry['summary'] = sm
    ft = clean_bullet_full_text(b.get('full_text'), entry['text'])
    if isinstance(ft, str):
      entry['full_text'] = ft
    out.append(entry)
  return enforce_packet_full_text_budget(out)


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
           WHERE m.mode!='screen_notice' AND m.sender_id = ?
           UNION ALL
           SELECT m.id AS mid, m.conversation_id, m.delivered_at AS at
           FROM messages m
           WHERE m.mode!='screen_notice' AND m.recipient_id = ? AND m.delivered_at IS NOT NULL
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
        'SELECT runtime, connector, provider, status, capabilities, last_checkin_at, '
        'last_activity_at, turn_started_at FROM presence WHERE principal_id=?',
        (pid,),
      ).fetchone()
      connector = pr_row['connector'] if pr_row else None
      is_mcp = connector == 'mcp'
      last_act = pr_row['last_activity_at'] if pr_row else None
      st_json = loads(pr_row['status'], {}) if pr_row else {}
      pres_caps = loads(pr_row['capabilities'], {}) if pr_row else {}
      owd = c.execute('SELECT * FROM owner_work_detail WHERE principal_id=?', (pid,)).fetchone()
      compact_row = self._compact_row(c, pid)
      mc_row = c.execute('SELECT * FROM agent_model_config WHERE principal_id=?', (pid,)).fetchone()

      # i. Waiting queue: exact _try_claim_batch UNION & order (CLAIM_ORDER_SQL),
      #    excluding leased rows and exhausted rows (attempts >= max_attempts).
      waiting_sql = """
        SELECT 0 AS is_deliv, m.id AS msg_id, NULL AS deliv_id, m.conversation_id,
               m.sender_id, m.mode, m.priority, m.attempts, m.created_at, m.body,
               m.state, m.lease_until
        FROM messages m
        WHERE m.mode!='screen_notice' AND m.recipient_id = ?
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
        f'SELECT * FROM ({waiting_sql}) ORDER BY {self.CLAIM_ORDER_SQL} LIMIT ?',
        waiting_params + (pid, lim),
      ).fetchall()

      # ii. Delivering: actively leased waiting rows (including final attempt where attempts == max_attempts)
      #     plus unconfirmed rows (non-reorderable).
      delivering_sql = """
        SELECT 0 AS is_deliv, m.id AS msg_id, NULL AS deliv_id, m.conversation_id,
               m.sender_id, m.mode, m.priority, m.attempts, m.created_at, m.body,
               m.state, m.lease_until
        FROM messages m
        WHERE m.mode!='screen_notice' AND m.recipient_id = ?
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

      # iii. Current live work via registry.current_work + per-agent progress row + Owner-only detail.
      eff = pres['effective_status']
      work = self.current_work(c, pid, pres, now)
      now_msg = None
      now_deliv = None
      now_prog = None
      active_mid = None
      verified_active_mid = None
      if eff in WORKING_STATUSES and owd and owd['active_message_id']:
        verified_mid = self._verify_delivered_msg_ids(c, pid, [owd['active_message_id']])
        if verified_mid:
          verified_active_mid = verified_mid[0]
          if not self._msg_progress_is_done(c, pid, verified_active_mid):
            active_mid = verified_active_mid
      if active_mid is None and work:
        active_mid = work['message_id']
      if active_mid is None and verified_active_mid is not None:
        active_mid = verified_active_mid
      if active_mid is not None:
        now_msg = c.execute(
          "SELECT id, conversation_id, sender_id, body, mode, created_at, delivered_at FROM messages "
          "WHERE id=? AND mode!='screen_notice'",
          (active_mid,),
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

      batch_rows = []
      if now_msg and owd and owd['active_batch_ids']:
        batch_ids = self._verify_delivered_msg_ids(c, pid, loads(owd['active_batch_ids'], []))
        if len(batch_ids) > 1 and now_msg['id'] in batch_ids:
          marks = ','.join('?' for _ in batch_ids)
          batch_rows = c.execute(
            f'SELECT id, sender_id, body, created_at FROM messages WHERE id IN ({marks}) '
            'ORDER BY created_at ASC, id ASC',
            tuple(batch_ids),
          ).fetchall()

      next_batch_raw = self._next_coalesce_batch(c, pid, now)
      all_rows = list(delivering_rows) + list(waiting_rows)
      conv_ids = [r['conversation_id'] for r in all_rows] + [r['conversation_id'] for r in next_batch_raw[:1]]
      sender_ids = [r['sender_id'] for r in all_rows] + [r['sender_id'] for r in batch_rows]
      msg_ids = [r['msg_id'] for r in all_rows] + [r['id'] for r in batch_rows]
      if now_msg:
        conv_ids.append(now_msg['conversation_id'])
        sender_ids.append(now_msg['sender_id'])
        msg_ids.append(now_msg['id'])

      conv_map = self._conv_meta_map(c, conv_ids)
      sender_map = self._principal_brief_map(c, sender_ids)
      att_map = self.attachment_excerpts(msg_ids) if msg_ids else {}

      steer_msg_ids = sorted({
        *(r['msg_id'] for r in all_rows if r['mode'] == 'steer'),
        *([now_msg['id']] if now_msg and now_msg['mode'] == 'steer' else []),
      })
      steer_by_msg = {}
      if steer_msg_ids:
        marks = ','.join('?' for _ in steer_msg_ids)
        for sr in c.execute(
          f'SELECT request_id, message_id, sender_tier, priority, status, did_interrupt, requested_at, updated_at '
          f'FROM agent_steer WHERE principal_id=? AND message_id IN ({marks})',
          (pid, *steer_msg_ids),
        ).fetchall():
          d = dict(sr)
          d['did_interrupt'] = bool(d['did_interrupt'])
          steer_by_msg[sr['message_id']] = d
      rowless = self._rowless_steer_status(c, [i for i in steer_msg_ids if i not in steer_by_msg])

      telemetry = {
        'model': st_json.get('model'),
        'effort': st_json.get('effort'),
        'context_pct': st_json.get('context_pct'),
        'runtime': pr_row['runtime'] if pr_row else None,
        'connector': pr_row['connector'] if pr_row else None,
        'provider': pr_row['provider'] if pr_row else None,
        'last_activity_at': last_act,
        'turn_started_at': pr_row['turn_started_at'] if pr_row else None,
        'last_checkin_at': pr_row['last_checkin_at'] if pr_row else None,
        'phase': now_prog['phase'] if now_prog else None,
      }

      owner_prog = None
      if now_msg and owd and owd['owner_progress_message_id'] == now_msg['id'] and owd['owner_progress_phase'] != 'done':
        op_ref = owd['owner_progress_updated_at'] or now
        if isinstance(last_act, (int, float)) and last_act > op_ref:
          op_ref = last_act
        owner_prog = {
          'phase': owd['owner_progress_phase'],
          'summary': owd['owner_progress_summary'],
          'bullets': _normalize_bullets(loads(owd['owner_progress_bullets'])),
          'updated_at': owd['owner_progress_updated_at'],
          'stale': bool(now - op_ref > stale_sec),
        }

      if now_msg and now_msg['mode'] == 'steer':
        divider = self._other_chat_break_ins(c, pid, now_msg['conversation_id'], batch_rows or [now_msg], att_map)
        for prog in (now_prog, owner_prog):
          if prog and divider:
            prog['bullets'] = self._with_break_ins(divider, prog['bullets'])

      now_view = None
      if now_msg and (work or eff in WORKING_STATUSES):
        started_at = (
          now_deliv['delivered_at'] if (now_deliv and now_deliv['delivered_at'] is not None)
          else now_msg['delivered_at'] if now_msg['delivered_at'] is not None
          else (work['since'] if work else telemetry['turn_started_at'])
        )
        batch_view = None
        if len(batch_rows) > 1:
          batch_view = [{
            'message_id': br['id'],
            'sender': sender_map.get(br['sender_id']),
            'created_at': br['created_at'],
            'snippet': plain_snippet(br['body'], 140, att_map.get(br['id'])),
          } for br in batch_rows]
        now_view = {
          'message_id': now_msg['id'],
          'delivery_id': now_deliv['id'] if now_deliv else None,
          'conversation': conv_map.get(now_msg['conversation_id']),
          'sender': sender_map.get(now_msg['sender_id']),
          'snippet': plain_snippet(now_msg['body'], 140, att_map.get(now_msg['id'])),
          'body_preview': _body_preview(now_msg['body'], 2000),
          'started_at': started_at,
          'progress': now_prog,
          'owner_progress': owner_prog,
          'batch': batch_view,
          'mode': now_msg['mode'],
          'steer': steer_by_msg.get(now_msg['id']),
          'telemetry': telemetry,
        }

      external_work = None
      if now_view is None and eff in WORKING_STATUSES:
        ext_bullets = (_normalize_bullets(loads(owd['activity_bullets'])) if owd else None) or []
        if compact_row and compact_row['status'] == 'applying':
          pct = compact_row['before_pct']
          ext_kind = 'compacting'
          ext_summary = f'Compacting context ({round(pct)}%)' if pct is not None else 'Compacting context'
          ext_since = compact_row['updated_at'] or compact_row['requested_at'] or telemetry['turn_started_at']
          ext_avail = True
        elif mc_row and mc_row['status'] == 'applying':
          ext_kind = 'switching_model'
          target = ' '.join(x for x in (mc_row['desired_model'], mc_row['desired_effort']) if x)
          ext_summary = f'Switching model to {target}' if target else 'Switching model'
          ext_since = mc_row['updated_at'] or mc_row['requested_at'] or telemetry['turn_started_at']
          ext_avail = True
        elif owd and (owd['activity_summary'] or ext_bullets):
          ext_kind = owd['activity_kind'] or 'local_session'
          ext_summary = owd['activity_summary'] or 'Working outside a board message'
          ext_since = owd['activity_since'] or telemetry['turn_started_at'] or pres.get('effective_since')
          ext_avail = True
        else:
          ext_kind = 'unknown_external'
          ext_summary = 'Working outside a board message'
          ext_since = telemetry['turn_started_at'] or pres.get('effective_since')
          ext_avail = False
        external_work = {
          'kind': ext_kind,
          'source': owd['activity_source'] if owd else None,
          'summary': ext_summary,
          'bullets': ext_bullets,
          'started_at': ext_since,
          'last_activity_at': last_act,
          'telemetry_available': ext_avail,
          'telemetry': telemetry,
        }

      def fmt_item(r, position=None):
        st_info = steer_by_msg.get(r['msg_id']) if r['mode'] == 'steer' else None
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
          **({'steer_status': st_info['status'], 'steer_tier': st_info['sender_tier'],
              'steer_interrupted': st_info['did_interrupt']} if st_info else
             {'steer_status': rowless[r['msg_id']], 'steer_tier': 'owner' if r['priority'] == 3 else 'senator',
              'steer_interrupted': False} if r['msg_id'] in rowless else {}),
        }

      delivering = [fmt_item(r, position=None) for r in delivering_rows]
      waiting = [fmt_item(r, position=idx) for idx, r in enumerate(waiting_rows, start=1)]

      next_batch = None
      if len(next_batch_raw) >= 2:
        last_b = next_batch_raw[-1]
        next_batch = {
          'count': len(next_batch_raw),
          'conversation': conv_map.get(last_b['conversation_id']),
          'anchor_message_id': last_b['msg_id'],
          'anchor_item_key': f"d:{last_b['deliv_id']}" if last_b['is_deliv'] else f"m:{last_b['msg_id']}",
          'item_keys': [f"d:{r['deliv_id']}" if r['is_deliv'] else f"m:{r['msg_id']}" for r in next_batch_raw],
          'message_ids': [r['msg_id'] for r in next_batch_raw],
        }

      steer_events = [
        {
          'request_id': sr['request_id'],
          'message_id': sr['message_id'],
          'conversation_id': sr['conversation_id'],
          'sender_tier': sr['sender_tier'],
          'priority': int(sr['priority']),
          'status': sr['status'],
          'did_interrupt': True,
          'requested_at': sr['requested_at'],
          'updated_at': sr['updated_at'],
        }
        for sr in c.execute(
          'SELECT request_id, message_id, conversation_id, sender_tier, priority, status, '
          'requested_at, updated_at FROM agent_steer WHERE principal_id=? AND did_interrupt=1 '
          'ORDER BY id DESC LIMIT 5',
          (pid,),
        ).fetchall()
      ]

      idle_since = pres.get('effective_since') if eff == 'idle' else None
      last_conv = self._last_conversation_for(c, pid) if (now_view is None and external_work is None) else None

      return {
        'server_now': now,
        'agent': {
          'id': p['id'],
          'handle': p['handle'],
          'display_name': p['display_name'],
          'connector': connector,
          'is_mcp': is_mcp,
          'last_activity_at': last_act,
          'effective_status': eff,
          'online': bool(pres['online']),
          'hold': p['hold_since'] is not None,
          'hold_since': p['hold_since'],
          'hold_reason': p['hold_reason'] if p['hold_since'] is not None else None,
          'avatar': loads(p['avatar']),
        },
        'now': now_view,
        'external_work': external_work,
        'idle_since': idle_since,
        'last_conversation': last_conv,
        'delivering': delivering,
        'waiting': waiting,
        'waiting_total': int(waiting_total),
        'next_batch': next_batch,
        'steer_events': steer_events,
        'capabilities': {
          'can_clear_pending': is_mcp,
          'can_front': False,
          'can_priority': False,
          'can_cancel': False,
          'can_steer': bool(p['status'] == 'admitted'),
          'supports_live_interrupt': bool(pres['online'] and pres_caps.get('steer') is True),
        },
      }
