"""Read-only conversation scope and content-free audit shared by REST and Remote MCP."""

from contextvars import ContextVar

from .events import ApiError


# Bound only for the current HTTP request. Never append credential data to a
# principal, which may be serialized into a response, event or audit record.
mcp_digest = ContextVar('mcp_digest', default=None)


def check_mcp_credential(app, principal):
  digest = mcp_digest.get()
  if digest is not None:
    live = app.principal_for_digest(digest, allow_mcp=True)
    if not live or live['id'] != principal['id']:
      raise ApiError(401, 'bad_token', 'agent credential is invalid or revoked')


def membership(app, principal, conversation_ids):
  """Split the represented conversations in the same snapshot that supplied the response."""
  ids = {cid for cid in conversation_ids if type(cid) is int}
  # Classify a full discovery page in batches, including any legacy membership
  # rows that cannot make an agent a human DM participant.
  joined = {r[0] for r in app._batched(
    'SELECT cm.conversation_id FROM conversation_members cm JOIN conversations cv ON cv.id=cm.conversation_id '
    "WHERE cv.kind!='human_dm' AND cm.principal_id=? AND cm.conversation_id IN ({marks})",
    ids, head=(principal['id'],), c=app.db.conn)}
  return joined, ids - joined


def note_reads(app, principal, conversation_ids, tool):
  # MCP already holds db.lock across its projection and audit.
  joined, unjoined = membership(app, principal, conversation_ids)
  if joined or unjoined:
    app.note_mcp_read_all(principal['id'], unjoined, tool)


def message_convs(app, message_ids):
  ids = [m for m in dict.fromkeys(message_ids) if isinstance(m, int)]
  if not ids:
    return []
  marks = ','.join('?' * len(ids))
  return [r[0] for r in app.db.conn.execute(f'SELECT DISTINCT conversation_id FROM messages WHERE id IN ({marks})', ids)]


def task_refs(app, tasks):
  """Chats a task summary draws on: live work in its chat, its current or blocked update's source, its origin."""
  cids, origins, updates = [], [], []
  for t in tasks:
    if t.get('now'):
      cids.append(t.get('conversation_id'))
    for key in ('current_work', 'blocked_update'):
      item = t.get(key)
      if isinstance(item, dict):
        updates.append(item)
    origins.append(t.get('origin_message_id'))
  return cids + message_convs(app, origins) + timeline_refs(app, {'entries': updates})


def timeline_refs(app, res):
  """Chats used for a task timeline, including correction evidence visible to this reader."""
  cids = [(res.get('task') or {}).get('conversation_id'), (res.get('origin') or {}).get('conversation_id')]
  att_ids = []
  src_mids = [r.get('evidence_message_id') for r in (res.get('gantt') or {}).get('corrections') or ()]
  for e in res.get('entries') or res.get('history') or ():
    cids.append(e.get('source_conversation_id'))
    src_mids.append(e.get('source_message_id'))
    refs = e.get('artifact_refs')
    if isinstance(refs, dict):
      att_ids.extend(refs.get('attachment_ids') or ())
      att_ids.extend(a.get('id') for a in refs.get('attachments') or () if isinstance(a, dict))
  att_ids = [a for a in dict.fromkeys(att_ids) if isinstance(a, int)]
  if att_ids:
    marks = ','.join('?' * len(att_ids))
    cids.extend(r[0] for r in app.db.conn.execute(
      'SELECT DISTINCT m.conversation_id FROM message_attachments ma JOIN messages m ON m.id=ma.message_id '
      f'WHERE ma.attachment_id IN ({marks}) '
      'UNION '
      'SELECT DISTINCT wm.conversation_id FROM widget_attachments wa JOIN messages wm ON wm.id=wa.widget_message_id '
      f'WHERE wa.attachment_id IN ({marks})', att_ids + att_ids))
  return cids + message_convs(app, src_mids)
