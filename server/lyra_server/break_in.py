# =============================================================================
# break_in.py: What a break-in does, when it may stop the agent, and how Working
# Details continue across it (Task #463).
# =============================================================================
#
# A sender has at most one open stop request (agent_steer row) per agent. A break-in sent while that request is
# still unread gets no row of its own: `request_id` is null and it is read by priority, right after or together
# with the first one. Once the agent has started on a break-in, the Owner's next one stops it again. A Senator's or
# Consul's is read next.

import contextlib
import secrets

from .db import dumps, loads
from .events import ApiError
from .progress import enforce_packet_full_text_budget
from .work_inspector import plain_snippet

OPEN_STEERS = "('queued', 'interrupting', 'fallback_queued', 'running')"
UNREAD_STEERS = "('queued', 'interrupting', 'fallback_queued')"
FOLLOWUP_MAX = 10          # unread break-ins a Senator or Consul may have waiting for one agent
CARRIED_STEPS = 24         # steps kept from the stopped turn
STOP_NOTE = 'Break in'     # title and only step a connector reports while it stops a turn

# Connectors confirm a message before they download its files and hand it to the model. A stop in that gap would lose
# the message while the board says "Agent read", so the server keeps the stop back until the gap has passed.
STOP_SETTLE_SEC = 1.5      # from the confirmation, or the last file, to the model
STOP_FILE_BYTES_SEC = 1e6  # a proxy may still be passing on the end of a file
STOP_FILE_WAIT_SEC = 20.0  # no download started or finished for this long: stop waiting for it
STOP_HOLD_MAX_SEC = 60.0   # hard limit after the confirmation

# The break-in that stopped the turn is read first, even if an older one waits in another chat. Takes the agent id.
_CLAIM_ORDER_SQL = (
  "priority DESC, EXISTS (SELECT 1 FROM agent_steer s WHERE s.message_id=msg_id AND s.principal_id=? "
  "AND s.status IN ('queued', 'interrupting')) DESC, created_at, msg_id"
)
# Open Working Details of one agent in one chat or comment thread. Takes agent, agent, conversation, thread.
_OPEN_CARDS_SQL = """
  SELECT * FROM (
    SELECT p.message_id, p.summary, p.bullets, p.updated_at, x.delivered_at, x.conversation_id, x.comment_thread_id
    FROM message_progress p JOIN messages x ON x.id=p.message_id
    WHERE p.phase!='done' AND x.recipient_id=?
      AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=x.id)
    UNION ALL
    SELECT p.message_id, p.summary, p.bullets, p.updated_at, d.delivered_at, x.conversation_id, x.comment_thread_id
    FROM delivery_progress p JOIN messages x ON x.id=p.message_id
    JOIN message_deliveries d ON d.message_id=p.message_id AND d.recipient_id=p.recipient_id
    WHERE p.phase!='done' AND p.recipient_id=?
  ) WHERE conversation_id=? AND comment_thread_id IS ?"""


def is_stop_note(row):
  """The connector's own "Break in" step. The typed break_in row says the same with the message and time."""
  text = row.get('text')
  return not row.get('tag') and not row.get('kind') and isinstance(text, str) and (
    text == STOP_NOTE or text.startswith(STOP_NOTE + ' \u2014 '))


def stopped_steps(rows):
  """The steps of a stopped turn. The unfinished one is marked as stopped."""
  return [{**b, 'state': 'done', 'stopped': True} if b.get('state') == 'active' else b
          for b in rows or () if not is_stop_note(b)]


def with_carried(kept, rows):
  """A connector reports only its own turn. Put the steps carried over from earlier turns back in front."""
  cut = max((i for i, b in enumerate(kept or ()) if b.get('kind') == 'break_in'), default=-1)
  return rows if cut < 0 else enforce_packet_full_text_budget(
    kept[:cut + 1] + [b for b in rows or () if not is_stop_note(b)])


class BreakInMixin:

  CLAIM_ORDER_SQL = _CLAIM_ORDER_SQL

  def _init_break_in(self):
    self._reads_together = {}   # agent id -> its last claim asked for several messages of one chat at once
    self._file_reads = {}       # (agent id, attachment id) -> [started, finished or None]

  # --- Sending -------------------------------------------------------------

  def _prepare_steer_in_tx(self, c, sender, target, new_priority, sender_tier, now, *, started=False, capped=True):
    """Decide what a break-in does. status None: no stop request of its own, the message is only read by priority.

    started: the agent has just begun its turn, which its presence does not show yet. capped: limit how many break-ins a
    Senator or Consul stacks up. It applies to sending, not to a waiting one that moves up."""
    is_owner = sender['kind'] == 'owner'
    info = {'priority': new_priority, 'sender_tier': sender_tier, 'did_interrupt': 0, 'status': None}
    if capped and not is_owner and self._unread_break_ins(c, sender['id'], target['id']) >= FOLLOWUP_MAX:
      raise ApiError(409, 'steer_already_open', f'{FOLLOWUP_MAX} of your break-ins to this agent are still unread')
    open_row = c.execute(
      f'SELECT id, status FROM agent_steer WHERE sender_id=? AND principal_id=? AND status IN {OPEN_STEERS}',
      (sender['id'], target['id']),
    ).fetchone()
    if open_row and not (is_owner and open_row['status'] == 'running'):
      return info

    pres_row = c.execute('SELECT online, capabilities FROM presence WHERE principal_id=?', (target['id'],)).fetchone()
    caps = loads(pres_row['capabilities'], {}) if pres_row else {}
    supports_steer = bool(pres_row and pres_row['online'] and caps.get('steer') is True)
    busy_elsewhere = c.execute(
      "SELECT 1 FROM agent_compact WHERE principal_id=? AND status='applying' "
      "UNION ALL SELECT 1 FROM agent_model_config WHERE principal_id=? AND status='applying' LIMIT 1",
      (target['id'], target['id']),
    ).fetchone() is not None
    # The sender's own unread break-ins do not stand in the way of a stop.
    outranked = c.execute(
      f"SELECT 1 FROM ({self.WAITING_CANDIDATES_SQL}) WHERE attempts < ? AND priority >= ? "
      "AND NOT (mode='steer' AND sender_id=?) LIMIT 1",
      (target['id'], now, target['id'], now, self.settings.max_attempts, new_priority, sender['id']),
    ).fetchone() is not None

    pres_view = self.presence_view(target['id'])
    in_turn = started or self._in_turn(pres_view)
    active_priority = 0
    if in_turn and not is_owner:     # nothing outranks the Owner, who may also stop work on their own break-in
      work = self.current_work(c, target['id'], pres_view, now)
      wrow = c.execute('SELECT priority FROM messages WHERE id=?', (work['message_id'],)).fetchone() if work else None
      active_priority = int(wrow['priority']) if wrow else 0
      for sr in c.execute(
        "SELECT priority FROM agent_steer WHERE principal_id=? AND status IN ('queued', 'interrupting', 'running')",
        (target['id'],),
      ).fetchall():
        active_priority = max(active_priority, int(sr['priority']))

    stops = (supports_steer and in_turn and not busy_elsewhere and not outranked
             and (is_owner or new_priority > active_priority))
    if open_row:
      if not stops:
        return info
      c.execute("UPDATE agent_steer SET status='applied', updated_at=? WHERE id=?", (now, open_row['id']))
    return {**info, 'did_interrupt': int(stops), 'status': 'queued' if stops else 'fallback_queued'}

  def _insert_steer_in_tx(self, c, sender_id, target_id, conv_id, message_id, info, now):
    if info['status'] is None:
      return None
    rid = 'st_' + secrets.token_hex(16)
    c.execute(
      'INSERT INTO agent_steer(request_id, principal_id, sender_id, sender_tier, message_id, '
      'conversation_id, priority, status, did_interrupt, requested_at, updated_at) '
      'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
      (rid, target_id, sender_id, info['sender_tier'], message_id, conv_id,
       info['priority'], info['status'], info['did_interrupt'], now, now),
    )
    self.events.append(c, 'principal', id=target_id, action='steer_updated', request_id=rid, status=info['status'])
    row = dict(c.execute('SELECT * FROM agent_steer WHERE request_id=?', (rid,)).fetchone())
    row['did_interrupt'] = bool(row['did_interrupt'])
    return row

  @staticmethod
  def _unread_break_ins(c, sender_id, target_id):
    return c.execute(
      "SELECT (SELECT COUNT(*) FROM messages m WHERE m.sender_id=? AND m.recipient_id=? AND m.mode='steer' "
      "        AND m.state='waiting' AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=m.id)) "
      "     + (SELECT COUNT(*) FROM message_deliveries d JOIN messages m ON m.id=d.message_id "
      "        WHERE m.sender_id=? AND d.recipient_id=? AND d.mode='steer' AND d.state='waiting')",
      (sender_id, target_id, sender_id, target_id)).fetchone()[0]

  # --- What the board and API show for a break-in without its own request ----

  def _rowless_steer_status(self, c, mids):
    """{message id: 'joined' | 'fallback_queued'}. 'joined' is read in one turn with the sender's earlier break-in in
    the same chat. That needs an agent that takes several messages at once. Otherwise it is simply read next."""
    out = dict.fromkeys(mids, 'fallback_queued')
    if not mids:
      return out
    for r in self._batched("SELECT id FROM messages WHERE state='delivered' AND id IN ({marks})", mids, c=c):
      out[r['id']] = 'joined'
    for r in self._batched(
      'SELECT m.id, s.principal_id FROM messages m JOIN agent_steer s ON s.sender_id=m.sender_id '
      'AND s.conversation_id=m.conversation_id AND s.message_id<m.id AND s.status IN ' + UNREAD_STEERS + ' '
      'JOIN messages f ON f.id=s.message_id AND f.comment_thread_id IS m.comment_thread_id '
      "WHERE m.id IN ({marks}) AND m.state='waiting' AND (s.principal_id=m.recipient_id OR EXISTS "
      '(SELECT 1 FROM message_deliveries d WHERE d.message_id=m.id AND d.recipient_id=s.principal_id))', mids, c=c):
      if self._reads_together.get(r['principal_id']):
        out[r['id']] = 'joined'
    return out

  # --- Follow-ups ----------------------------------------------------------

  def _open_followup_steer(self, c, sender_id, target_id, now, *, chat=None, stopping=False):
    """Give the sender's oldest unread break-in without a request its own one.

    chat: (conversation, thread) of a break-in the agent has just started on. Only the Owner's next one there stops it.
    stopping: it takes over from a withdrawn break-in the agent is already stopping for."""
    sender = c.execute('SELECT * FROM principals WHERE id=?', (sender_id,)).fetchone()
    if chat is not None and sender['kind'] != 'owner':
      return
    same_chat = '' if chat is None else 'AND conversation_id=? AND comment_thread_id IS ? AND msg_id>? '
    nxt = c.execute(
      f'SELECT msg_id, conversation_id, priority FROM ({self.WAITING_CANDIDATES_SQL}) w '
      "WHERE attempts < ? AND sender_id=? AND mode='steer' "
      f'AND NOT EXISTS (SELECT 1 FROM agent_steer s WHERE s.message_id=w.msg_id) {same_chat}'
      'ORDER BY created_at, msg_id LIMIT 1',
      (target_id, now, target_id, now, self.settings.max_attempts, sender_id, *(chat or ())),
    ).fetchone()
    if nxt is None:
      return
    tier = 'owner' if sender['kind'] == 'owner' else 'senator'
    if stopping:
      info = {'priority': int(nxt['priority']), 'sender_tier': tier, 'did_interrupt': 1, 'status': 'interrupting'}
    else:
      target = c.execute('SELECT * FROM principals WHERE id=?', (target_id,)).fetchone()
      info = self._prepare_steer_in_tx(c, sender, target, int(nxt['priority']), tier, now,
                                       started=chat is not None, capped=False)
    if self._insert_steer_in_tx(c, sender_id, target_id, nxt['conversation_id'], nxt['msg_id'], info, now):
      self._touch_break_in(c, nxt['msg_id'], nxt['conversation_id'])

  def _touch_break_in(self, c, mid, conv_id):
    """Its label changes from "Queued next" to "Break in", so boards need to read the message again."""
    m = c.execute('SELECT state, recipient_id, comment_thread_id FROM messages WHERE id=?', (mid,)).fetchone()
    self.events.append(c, 'message_state', id=mid, state=m['state'], reason=None, conversation_id=conv_id,
                       recipient_id=m['recipient_id'], **self._comment_ev_meta(c, m['comment_thread_id']))

  def _break_in_started(self, c, agent, m, now):
    """The agent has confirmed break-in `m`."""
    pid = agent['id']
    c.execute(f"UPDATE agent_steer SET status='running', updated_at=? WHERE principal_id=? AND message_id=? "
              f'AND status IN {UNREAD_STEERS}', (now, pid, m['id']))
    if m['mode'] != 'steer':
      return
    if not c.execute(f'SELECT 1 FROM agent_steer WHERE message_id=? OR (sender_id=? AND principal_id=? AND status IN {OPEN_STEERS})',
                     (m['id'], m['sender_id'], pid)).fetchone():
      # Read on its own, after an earlier one: from here on it is the sender's open break-in.
      tier = 'owner' if int(m['priority']) == 3 else 'senator'
      self._insert_steer_in_tx(c, m['sender_id'], pid, m['conversation_id'], m['id'], {
        'priority': int(m['priority']), 'sender_tier': tier, 'did_interrupt': 0, 'status': 'running'}, now)
    self._open_followup_steer(c, m['sender_id'], pid, now, chat=(m['conversation_id'], m['comment_thread_id'], m['id']))

  def _expire_open_steers_for_msg(self, c, mid, now, *, status='expired', reason=None, recipient_id=None):
    """A message was withdrawn, expired, or could not be delivered. Close its stop request, hand the stop to the sender's next unread
    break-in, and settle the card that waited for it."""
    only, args = ('', ()) if recipient_id is None else (' AND principal_id=?', (recipient_id,))
    closing = c.execute(f'SELECT sender_id, principal_id, status FROM agent_steer WHERE message_id=?{only} '
                        f'AND status IN {OPEN_STEERS}', (mid, *args)).fetchall()
    c.execute(f'UPDATE agent_steer SET status=?, updated_at=?, note=? WHERE message_id=?{only} AND status IN {OPEN_STEERS}',
              (status, now, reason[:240] if reason else None, mid, *args))
    for r in closing:
      if r['status'] != 'running':
        self._open_followup_steer(c, r['sender_id'], r['principal_id'], now, stopping=r['status'] == 'interrupting')
      if r['status'] == 'interrupting':
        m = c.execute('SELECT conversation_id, comment_thread_id FROM messages WHERE id=?', (mid,)).fetchone()
        self._settle_stopped_card(c, r['principal_id'], m, now)
    return len(closing)

  # --- Holding back a stop until the agent has the message -------------------

  def _steer_request(self, c, pid):
    """(stop request, seconds until the agent may see it)."""
    row = c.execute(
      """SELECT s.request_id, s.message_id, s.conversation_id, s.priority, s.sender_tier, s.status, s.requested_at
         FROM agent_steer s
         JOIN messages m ON m.id = s.message_id
         WHERE s.principal_id=? AND s.status IN ('queued', 'interrupting')
           AND (m.state='waiting' OR EXISTS (
             SELECT 1 FROM message_deliveries md
             WHERE md.message_id=m.id AND md.recipient_id=s.principal_id AND md.state='waiting'
           ))
         ORDER BY s.priority DESC, s.requested_at ASC, s.id ASC LIMIT 1""",
      (pid,),
    ).fetchone()
    if row is None:
      return None, 0.0
    # Connectors stop a turn only for a higher priority, and the Owner may stop work on their own break-in.
    req = {**dict(row), 'priority': row['priority'] + (row['sender_tier'] == 'owner')}
    return req, self._stop_hold(c, pid) if row['status'] == 'queued' else 0.0

  def steer_control(self, c, pid):
    """Latest active interrupt-tier steer control signal for an agent (IDs/status only, never body)."""
    req, hold = self._steer_request(c, pid)
    return {'request': req if hold <= 0 else None}

  def _stop_hold(self, c, pid):
    """Seconds until the agent surely has every message it confirmed lately. A finished turn needs no protection."""
    now = self.now()
    rows = c.execute(
      """SELECT r.id, r.mode, r.delivered_at, a.id AS aid, a.mime_type, a.size_bytes FROM (
           SELECT m.id, m.mode, m.delivered_at FROM messages m WHERE m.recipient_id=? AND m.state='delivered'
             AND m.delivered_at>? AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=m.id)
             AND NOT EXISTS (SELECT 1 FROM message_progress p WHERE p.message_id=m.id AND p.phase='done')
           UNION ALL
           SELECT m.id, m.mode, d.delivered_at FROM message_deliveries d JOIN messages m ON m.id=d.message_id
             WHERE d.recipient_id=? AND d.state='delivered' AND d.delivered_at>? AND NOT EXISTS (SELECT 1
               FROM delivery_progress p WHERE p.message_id=m.id AND p.recipient_id=d.recipient_id AND p.phase='done')
         ) r LEFT JOIN message_attachments ma ON ma.message_id=r.id LEFT JOIN attachments a ON a.id=ma.attachment_id""",
      (pid, now - STOP_HOLD_MAX_SEC, pid, now - STOP_HOLD_MAX_SEC),
    ).fetchall()
    if not rows:
      return 0.0
    pres = c.execute('SELECT capabilities FROM presence WHERE principal_id=?', (pid,)).fetchone()
    caps = loads(pres['capabilities'], {}) if pres else {}
    free_at = 0.0
    messages = {}
    for r in rows:
      _mode, _at, files = messages.setdefault(r['id'], (r['mode'], r['delivered_at'], []))
      # Connectors do not download a kind of file their model cannot take.
      if r['aid'] is not None and caps.get('images' if r['mime_type'].startswith('image/') else 'files') is not False:
        files.append((r['aid'], r['size_bytes']))
    for mode, at, files in messages.values():
      if mode == 'steer':
        free_at = max(free_at, at + STOP_SETTLE_SEC)
      if not files:
        continue
      reads = [self._file_reads.get((pid, aid)) for aid, _size in files]
      if all(r and r[1] for r in reads):
        done = max(r[1] for r in reads)
        wait = done + STOP_SETTLE_SEC + sum(size for _aid, size in files) / STOP_FILE_BYTES_SEC
      elif any(r and not r[1] for r in reads):
        wait = at + STOP_HOLD_MAX_SEC            # one is on its way
      else:
        wait = max([at, *(r[1] for r in reads if r)]) + STOP_FILE_WAIT_SEC
      free_at = max(free_at, min(wait, at + STOP_HOLD_MAX_SEC))
    return max(0.0, free_at - now)

  @contextlib.contextmanager
  def agent_file_read(self, pid, aid):
    """Track an agent's download, so that a stop does not cut it off."""
    now = self.now()
    for key in [k for k, (start, _end) in list(self._file_reads.items()) if start < now - 2 * STOP_HOLD_MAX_SEC]:
      self._file_reads.pop(key, None)
    entry = self._file_reads[(pid, aid)] = [now, None]
    try:
      yield
    finally:
      entry[1] = self.now()
      self._notify_control_waiters(pid)

  # --- Working Details across a break-in ---------------------------------------

  def _stopped_here(self, c, pid, m, mid):
    """A break-in in this chat is stopping the turn on message `mid`, and the agent has not read it yet."""
    return c.execute(
      'SELECT 1 FROM agent_steer s JOIN messages n ON n.id=s.message_id WHERE s.principal_id=? AND s.conversation_id=? '
      "AND n.comment_thread_id IS ? AND s.message_id>? AND s.did_interrupt=1 AND s.status='interrupting' LIMIT 1",
      (pid, m['conversation_id'], m['comment_thread_id'], mid)).fetchone() is not None

  def _carry_steps(self, c, agent, msgs, now):
    """First rows of a break-in's Working Details: the stopped turn's steps, then one break_in row per message that is
    read now. Closes the stopped card. None when this break-in did not stop a turn in the same chat."""
    msgs = sorted(msgs, key=lambda m: m['id'])
    ids = [m['id'] for m in msgs]
    chat = (msgs[0]['conversation_id'], msgs[0]['comment_thread_id'])
    old = c.execute(_OPEN_CARDS_SQL + ' AND message_id<? ORDER BY updated_at DESC, message_id DESC LIMIT 1',
                    (agent['id'], agent['id'], *chat, ids[0])).fetchone()
    if old is None:
      return None
    marks = ','.join('?' for _ in ids)
    if old['summary'] != STOP_NOTE and not c.execute(
        f'SELECT 1 FROM agent_steer WHERE principal_id=? AND did_interrupt=1 AND message_id IN ({marks})',
        (agent['id'], *ids)).fetchone():
      return None
    rows = stopped_steps(loads(old['bullets']))
    since = next((b['since'] for b in rows if b.get('kind') == 'break_in'), old['delivered_at'])
    files = self.attachment_excerpts(ids, c)
    rows = rows[-CARRIED_STEPS:] + [{
      'kind': 'break_in', 'state': 'done', 'text': plain_snippet(m['body'], 140, files.get(m['id'])) or STOP_NOTE,
      'message_id': m['id'], 'at': m['created_at'], 'since': since,
    } for m in msgs]
    self._close_conversation_progress(c, agent['id'], *chat, now, up_to_id=ids[0] - 1)
    return enforce_packet_full_text_budget(rows)

  def _settle_stopped_card(self, c, pid, m, now):
    """Close Working Details that were kept open for a break-in, once none is left to read in that chat."""
    chat = (m['conversation_id'], m['comment_thread_id'])
    held = c.execute(_OPEN_CARDS_SQL + ' AND summary=? ORDER BY message_id DESC LIMIT 1',
                     (pid, pid, *chat, STOP_NOTE)).fetchone()
    if held is None or c.execute(
        f"SELECT 1 FROM ({self.WAITING_CANDIDATES_SQL}) WHERE mode='steer' AND conversation_id=? "
        'AND comment_thread_id IS ? AND msg_id>? LIMIT 1', (pid, now, pid, now, *chat, held['message_id'])).fetchone():
      return
    self._close_conversation_progress(c, pid, *chat, now, up_to_id=held['message_id'])

  def _other_chat_break_ins(self, c, pid, conv_id, msgs, files):
    """Work Inspector: break_in rows of a turn that stopped work in another chat. That chat's steps stay there."""
    ids = [m['id'] for m in msgs]
    marks = ','.join('?' for _ in ids)
    if not c.execute(f'SELECT 1 FROM agent_steer WHERE principal_id=? AND did_interrupt=1 AND message_id IN ({marks})',
                     (pid, *ids)).fetchone():
      return []
    was = c.execute(
      """WITH got AS (
           SELECT id, conversation_id, delivered_at FROM messages x WHERE recipient_id=?
             AND NOT EXISTS (SELECT 1 FROM message_deliveries d WHERE d.message_id=x.id)
           UNION ALL SELECT x.id, x.conversation_id, d.delivered_at FROM message_deliveries d
             JOIN messages x ON x.id=d.message_id WHERE d.recipient_id=?)
         SELECT v.id, v.kind, coalesce(t.title, pr.name) AS name FROM got JOIN conversations v ON v.id=got.conversation_id
         LEFT JOIN tasks t ON t.id=v.task_id LEFT JOIN projects pr ON pr.id=v.project_id
         WHERE got.delivered_at < (SELECT delivered_at FROM got WHERE id=?)
         ORDER BY got.delivered_at DESC, got.id DESC LIMIT 1""", (pid, pid, ids[0])).fetchone()
    if was is None or was['id'] == conv_id:
      return []
    rows = [{'kind': 'break_in', 'status': 'done', 'message_id': m['id'], 'at': m['created_at'],
             'text': plain_snippet(m['body'], 140, files.get(m['id'])) or STOP_NOTE} for m in msgs]
    rows[0]['from'] = was['name'] or ('your direct message' if was['kind'] == 'owner_agent' else 'a direct message')
    return rows

  @staticmethod
  def _with_break_ins(breaks, rows):
    """Put break_in rows in front of a turn that did not carry any steps over."""
    if any(b.get('kind') for b in rows or ()):
      return rows
    return breaks + [b for b in rows or () if not is_stop_note(b)]
