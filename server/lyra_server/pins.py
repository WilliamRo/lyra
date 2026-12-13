"""Per-conversation pinned messages (Task #181)."""

from .db import loads
from .events import ApiError
from .guest_redact import for_viewer
from .guests import human_dm_peer_status

MAX_PINS_PER_CONVERSATION = 20
PIN_EXCERPT_LIMIT = 240


def _pin_person(row, prefix=''):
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


def _pin_event_extra(c, conv):
  if conv is not None and conv['kind'] == 'human_dm':
    members = [
      r['principal_id']
      for r in c.execute(
        'SELECT principal_id FROM conversation_members WHERE conversation_id=? ORDER BY principal_id',
        (conv['id'],),
      ).fetchall()
    ]
    return {'conversation_kind': 'human_dm', 'member_ids': members}
  return {}


class PinsMixin:
  """Read, pin, unpin, and clean up per-conversation pinned messages."""

  def _can_pin_in_conv(self, c, conv, actor):
    if conv is None or actor is None:
      return False, 'forbidden', 'not allowed'
    if actor['status'] != 'admitted':
      return False, 'revoked', 'account access revoked'
    if conv['kind'] == 'agent_guest':
      return False, 'read_only', 'pinning unavailable in this chat'
    if actor['kind'] == 'guest':
      return False, 'pin_forbidden', 'guests cannot pin or unpin messages'
    if conv['kind'] == 'human_dm':
      if actor['kind'] != 'owner':
        return False, 'not_member', 'you are not in this conversation'
      if not self._is_member(c, conv['id'], actor['id']):
        return False, 'read_only', 'this conversation is read-only'
      other = c.execute(
        'SELECT principal_id FROM conversation_members WHERE conversation_id=? AND principal_id != ? LIMIT 1',
        (conv['id'], actor['id']),
      ).fetchone()
      peer = self._principal(c, other['principal_id']) if other else None
      ok, _reason = human_dm_peer_status(c, actor, peer)
      if not ok:
        return False, 'read_only', 'this conversation is read-only'
      return True, None, None
    if not self._can_chat(c, conv['id'], actor):
      if actor['kind'] == 'owner' and conv['kind'] == 'agent_agent':
        return False, 'read_only', 'agent-to-agent conversations are read-only for the owner'
      return False, 'not_member', 'you are not in this conversation'
    return True, None, None

  def _require_pin_conv(self, c, conv_id, viewer, *, write=False, include_all=False):
    conv = c.execute('SELECT * FROM conversations WHERE id=?', (conv_id,)).fetchone()
    if conv is None:
      raise ApiError(404, 'no_conversation', 'unknown conversation')
    if not write:
      if conv['kind'] == 'human_dm':
        if viewer['kind'] not in ('owner', 'guest') or not self._is_member(c, conv_id, viewer['id']):
          raise ApiError(403, 'not_member', 'you are not in this conversation')
      member = self._can_chat(c, conv_id, viewer)
      if not member and (not include_all or (conv['kind'] == 'agent_guest' and viewer['kind'] != 'owner')):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      return conv
    ok, code, msg = self._can_pin_in_conv(c, conv, viewer)
    if not ok:
      raise ApiError(403, code, msg)
    return conv

  def _conversation_pins(self, c, conv_id, mask=None):
    rows = c.execute(
      """SELECT pm.conversation_id, pm.message_id, pm.pinned_at,
                m.body AS msg_body, m.created_at AS msg_created_at,
                pb.id AS pb_id, pb.display_name AS pb_display_name, pb.handle AS pb_handle,
                pb.kind AS pb_kind, pb.role AS pb_role, pb.avatar AS pb_avatar,
                ms.id AS ms_id, ms.display_name AS ms_display_name, ms.handle AS ms_handle,
                ms.kind AS ms_kind, ms.role AS ms_role, ms.avatar AS ms_avatar
         FROM pinned_messages pm
         JOIN messages m ON m.id = pm.message_id AND m.conversation_id = pm.conversation_id
         JOIN principals pb ON pb.id = pm.pinned_by
         JOIN principals ms ON ms.id = m.sender_id
         WHERE pm.conversation_id = ? AND m.state != 'cancelled'
         ORDER BY pm.pinned_at DESC, pm.message_id DESC""",
      (conv_id,),
    ).fetchall()
    if not rows:
      return []
    empty_ids = [r['message_id'] for r in rows if not r['msg_body'].strip()]
    summaries = self.attachment_excerpts(empty_ids, c=c) if empty_ids else {}
    pins = []
    for row in rows:
      mid = row['message_id']
      excerpt = self.excerpt(
        {'id': mid, 'body': row['msg_body']},
        PIN_EXCERPT_LIMIT, mask=mask,
        summary=summaries.get(mid, (0, None)),
      )
      pins.append({
        'conversation_id': row['conversation_id'],
        'message_id': mid,
        'pinned_at': row['pinned_at'],
        'pinned_by': _pin_person(row, 'pb_'),
        'message': {
          'id': mid,
          'conversation_id': row['conversation_id'],
          'created_at': row['msg_created_at'],
          'excerpt': excerpt,
          'sender': _pin_person(row, 'ms_'),
        },
      })
    return pins

  def conversation_pins(self, viewer, conv_id, include_all=False):
    with self.db.lock:
      c = self.db.conn
      conv = self._require_pin_conv(c, conv_id, viewer, write=False, include_all=include_all)
      can_pin, _, _ = self._can_pin_in_conv(c, conv, viewer)
      pins = self._conversation_pins(c, conv_id, for_viewer(self.db, viewer))
    return {
      'conversation_id': conv_id,
      'pins': pins,
      'count': len(pins),
      'limit': MAX_PINS_PER_CONVERSATION,
      'can_pin': can_pin,
    }

  def pin_message(self, actor, conv_id, message_id):
    if type(message_id) is not int or not 0 < message_id < 2**63:
      raise ApiError(422, 'bad_message_id', 'expected a positive integer message id')
    changed = False
    with self.db.tx() as c:
      conv = self._require_pin_conv(c, conv_id, actor, write=True)
      msg = c.execute(
        'SELECT id, conversation_id, state, comment_thread_id, body FROM messages WHERE id=?',
        (message_id,),
      ).fetchone()
      if msg is None:
        raise ApiError(404, 'no_message', 'unknown message')
      if msg['conversation_id'] != conv_id:
        raise ApiError(404, 'message_not_in_conversation', 'message does not belong to this conversation')
      if msg['state'] == 'cancelled':
        raise ApiError(409, 'message_cancelled', 'cancelled messages cannot be pinned')
      if msg['comment_thread_id'] is not None:
        raise ApiError(422, 'not_timeline_message', 'only top-level conversation messages can be pinned')
      if not msg['body'].strip():
        has_att = c.execute(
          'SELECT 1 FROM message_attachments WHERE message_id=? LIMIT 1',
          (message_id,),
        ).fetchone()
        if not has_att:
          raise ApiError(409, 'message_redacted', 'empty or redacted messages cannot be pinned')
      existing = c.execute(
        'SELECT 1 FROM pinned_messages WHERE conversation_id=? AND message_id=?',
        (conv_id, message_id),
      ).fetchone()
      if not existing:
        count = c.execute(
          'SELECT COUNT(*) FROM pinned_messages WHERE conversation_id=?',
          (conv_id,),
        ).fetchone()[0]
        if count >= MAX_PINS_PER_CONVERSATION:
          raise ApiError(
            409,
            'pin_limit_reached',
            f'{MAX_PINS_PER_CONVERSATION} messages are pinned here. Unpin one first.',
            limit=MAX_PINS_PER_CONVERSATION,
            count=count,
          )
        c.execute(
          'INSERT INTO pinned_messages(conversation_id, message_id, pinned_by, pinned_at) VALUES (?, ?, ?, ?)',
          (conv_id, message_id, actor['id'], self.now()),
        )
        changed = True
        self.events.append(
          c,
          'pin',
          action='pin',
          conversation_id=conv_id,
          message_id=message_id,
          pinned_by=actor['id'],
          **_pin_event_extra(c, conv),
        )
      pins = self._conversation_pins(c, conv_id)
      pin = next((p for p in pins if p['message_id'] == message_id), None)
    if changed:
      self.events.notify()
    return {
      'ok': True,
      'pinned': True,
      'changed': changed,
      'conversation_id': conv_id,
      'message_id': message_id,
      'pin': pin,
      'pins': pins,
      'count': len(pins),
      'limit': MAX_PINS_PER_CONVERSATION,
    }

  def unpin_message(self, actor, conv_id, message_id):
    if type(message_id) is not int or not 0 < message_id < 2**63:
      raise ApiError(422, 'bad_message_id', 'expected a positive integer message id')
    changed = False
    with self.db.tx() as c:
      conv = self._require_pin_conv(c, conv_id, actor, write=True)
      msg = c.execute('SELECT id, conversation_id FROM messages WHERE id=?', (message_id,)).fetchone()
      if msg is None:
        raise ApiError(404, 'no_message', 'unknown message')
      if msg['conversation_id'] != conv_id:
        raise ApiError(404, 'message_not_in_conversation', 'message does not belong to this conversation')
      cur = c.execute(
        'DELETE FROM pinned_messages WHERE conversation_id=? AND message_id=?',
        (conv_id, message_id),
      )
      changed = cur.rowcount > 0
      if changed:
        self.events.append(
          c,
          'pin',
          action='unpin',
          conversation_id=conv_id,
          message_id=message_id,
          unpinned_by=actor['id'],
          **_pin_event_extra(c, conv),
        )
      pins = self._conversation_pins(c, conv_id)
    if changed:
      self.events.notify()
    return {
      'ok': True,
      'pinned': False,
      'changed': changed,
      'conversation_id': conv_id,
      'message_id': message_id,
      'pins': pins,
      'count': len(pins),
      'limit': MAX_PINS_PER_CONVERSATION,
    }

  def _pinned_convs(self, c, message_id):
    return [
      r['conversation_id']
      for r in c.execute('SELECT conversation_id FROM pinned_messages WHERE message_id=?', (message_id,)).fetchall()
    ]

  def _emit_unpins(self, c, message_id, conv_ids):
    if not conv_ids:
      return False
    for conv_id in conv_ids:
      conv = c.execute('SELECT id, kind FROM conversations WHERE id=?', (conv_id,)).fetchone()
      self.events.append(
        c,
        'pin',
        action='unpin',
        conversation_id=conv_id,
        message_id=message_id,
        **_pin_event_extra(c, conv),
      )
    return True

  def _cleanup_pins_for_message(self, c, message_id):
    conv_ids = self._pinned_convs(c, message_id)
    if not conv_ids:
      return False
    c.execute('DELETE FROM pinned_messages WHERE message_id=?', (message_id,))
    return self._emit_unpins(c, message_id, conv_ids)
