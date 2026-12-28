"""Guest-safe chat fragments shared by web and MCP."""

from . import guest_redact
from .guests import guest_person


@guest_redact.guest_fragment
def guest_comment_thread(thread):
  if thread is None:
    return None
  fields = ('id', 'conversation_id', 'parent_message_id', 'quote_text', 'anchor_kind', 'anchor_section', 'highlight_color',
            'quote_prefix', 'quote_suffix', 'quote_occurrence',
            'dismissed_at', 'created_at', 'updated_at', 'message_count', 'latest_message_id',
            'latest_body', 'latest_created_at')
  data = {k: thread[k] for k in fields if k in thread}
  if thread.get('anchor_kind') == 'widget' and 'parent_body_sha' in thread:
    data['parent_body_sha'] = thread['parent_body_sha']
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
                'widget', 'widget_action', 'authority', 'compact', 'draft_attribution'):
    if field in message:
      data[field] = message[field]
  if 'question_replies' in message:
    data['question_replies'] = {
      index: {**{k: reply[k] for k in ('id', 'reply_to', 'body')}, 'sender': guest_person(reply['sender'])}
      for index, reply in message['question_replies'].items()}
  return data


@guest_redact.guest_fragment
def guest_run(message):
  run = message['compact_run']
  return {
    'id': message['id'],
    'conversation_id': message['conversation_id'],
    'message_kind': 'compact_run',
    'sender': guest_person(message['sender']),
    'created_at': message['created_at'],
    'compact_run': {
      'run_id': run['run_id'],
      'first_id': run['first_id'],
      'last_id': run['last_id'],
      'key': run['key'],
      'kind': run['kind'],
      'title': run['title'],
      'count': run['count'],
      'quiet': bool(run['quiet']),
      'has_non_quiet': bool(run['has_non_quiet']),
      'unread_count': int(run['unread_count']),
      'first_created_at': run['first_created_at'],
      'last_created_at': run['last_created_at'],
      'widget_message_id': run['widget_message_id'],
      'latest_widget_rev': run['latest_widget_rev'],
      'latest_summary': run['latest_summary'],
      'latest_items': [
        {
          'id': item['id'],
          'sender': guest_person(item['sender']),
          'summary': item['summary'],
          'kind': item['kind'],
          'quiet': bool(item['quiet']),
          'widget_rev': item['widget_rev'],
          'created_at': item['created_at'],
        }
        for item in run.get('latest_items') or ()
      ],
    },
  }


@guest_redact.guest_fragment
def guest_pin(pin):
  msg = pin.get('message') or {}
  msg_out = {
    'id': msg['id'],
    'conversation_id': msg['conversation_id'],
    'created_at': msg['created_at'],
    'excerpt': msg['excerpt'],
    'sender': guest_person(msg['sender']),
  }
  if 'message_kind' in msg:
    msg_out['message_kind'] = msg['message_kind']
  if 'widget' in msg:
    msg_out['widget'] = msg['widget']
  return {
    'conversation_id': pin['conversation_id'],
    'message_id': pin['message_id'],
    'pinned_at': pin['pinned_at'],
    'pinned_by': guest_person(pin['pinned_by']),
    'message': msg_out,
  }
