"""Guest-safe chat fragments shared by web and MCP."""

from . import guest_redact
from .guests import guest_person


@guest_redact.guest_fragment
def guest_comment_thread(thread):
  if thread is None:
    return None
  fields = ('id', 'conversation_id', 'parent_message_id', 'quote_text', 'anchor_kind',
            'dismissed_at', 'created_at', 'updated_at', 'message_count', 'latest_message_id',
            'latest_body', 'latest_created_at')
  data = {k: thread[k] for k in fields if k in thread}
  for person_key in ('created_by', 'default_target', 'dismissed_by', 'latest_sender'):
    if person_key in thread:
      p = thread[person_key]
      data[person_key] = guest_person(p) if p is not None else None
  return data


@guest_redact.guest_fragment
def guest_message(message):
  # Delivery diagnostics and progress can contain operational details.
  fields = ('id', 'conversation_id', 'body', 'created_at', 'reply_to', 'attachments', 'mentions', 'reactions')
  data = {**{k: message[k] for k in fields}, 'sender': guest_person(message['sender'])}
  if 'comment_thread_id' in message:
    data['comment_thread_id'] = message['comment_thread_id']
  if 'comment_thread' in message:
    data['comment_thread'] = message['comment_thread']
  if 'comment_threads' in message:
    data['comment_threads'] = [guest_comment_thread(t) for t in message['comment_threads']]
  for field in ('question_states', 'closed_card_indices', 'message_kind', 'widget_message_id',
                'widget', 'widget_action', 'authority'):
    if field in message:
      data[field] = message[field]
  if 'question_replies' in message:
    data['question_replies'] = {
      index: {**{k: reply[k] for k in ('id', 'reply_to', 'body')}, 'sender': guest_person(reply['sender'])}
      for index, reply in message['question_replies'].items()}
  return data


@guest_redact.guest_fragment
def guest_pin(pin):
  msg = pin.get('message') or {}
  return {
    'conversation_id': pin['conversation_id'],
    'message_id': pin['message_id'],
    'pinned_at': pin['pinned_at'],
    'pinned_by': guest_person(pin['pinned_by']),
    'message': {
      'id': msg['id'],
      'conversation_id': msg['conversation_id'],
      'created_at': msg['created_at'],
      'excerpt': msg['excerpt'],
      'sender': guest_person(msg['sender']),
    },
  }
