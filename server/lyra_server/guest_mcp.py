"""Guest MCP has its own closed catalog and uses the same projections as the browser."""

from contextlib import nullcontext

from . import __version__, drafts, guest_redact
from .events import ApiError
from .guest_tokens import guest_api_error, guest_identity
from .guest_views import guest_message, guest_pin
from .mcp_tools import JsonRpcError, _h_read_attachment, _tool_err, _tool_ok, load_attachment

_ID = {'type': 'integer', 'minimum': 1, 'maximum': 2**63 - 1}
_CURSOR = {**_ID, 'minimum': 0}
_TEXT = {'type': 'string'}


def _tool(name, description, required=(), **fields):
  return {'name': name, 'description': description,
          'inputSchema': {'type': 'object', 'additionalProperties': False,
                          'properties': fields, 'required': list(required)}}


TOOLS = (
  _tool('get_me', 'Read your Guest identity and API ceiling.'),
  _tool('list_conversations', 'List your visible conversations. Agent messages are one-way.'),
  _tool('read_conversation', 'Read up to 50 messages.', ('conversation_id',), conversation_id=_ID,
        after=_CURSOR, before=_ID, limit={**_ID, 'maximum': 50}),
  _tool('search_messages', 'Search visible messages.', ('query',), query=_TEXT, conversation_id=_ID,
        before=_ID, limit={**_ID, 'maximum': 20}),
  _tool('get_message_location', 'Locate a visible message.', ('message_id',), message_id=_ID),
  _tool('get_task_timeline', 'Read a shared task timeline.', ('task_id',), task_id=_ID),
  _tool('read_attachment', 'Read an attachment on a visible message.', ('attachment_id',),
        attachment_id=_ID, max_bytes={**_ID, 'maximum': 262144}),
  _tool('mark_conversation_read', 'Move your personal read cursor.', ('conversation_id',),
        conversation_id=_ID, last_read_message_id=_CURSOR),
  _tool('send_message', 'Post text in a granted group or task with read_post access.',
        ('conversation_id', 'body'), conversation_id=_ID, body=_TEXT, reply_to=_ID),
  _tool('widget_state', 'Read your view of a visible widget.', ('message_id',), message_id=_ID),
  _tool('widget_patch', 'Edit permitted live widget fields at the expected revision.',
        ('message_id', 'expected_rev'), message_id=_ID, expected_rev=_ID,
        public={'description': 'JSON state'}, title=_TEXT, summary=_TEXT, chat=_TEXT),
  _tool('widget_audit', 'Read widget history, newest first.', ('message_id',),
        message_id=_ID, before_id=_ID, limit={**_ID, 'maximum': 100}),
  _tool('widget_send', 'Publish an HTML widget in a granted group or task with read_post access.',
        ('conversation_id', 'mode', 'title', 'summary'), conversation_id=_ID,
        mode={'type': 'string', 'enum': ['live', 'static']}, title=_TEXT, summary=_TEXT,
        html=_TEXT, upload_id=_ID, body=_TEXT, height_hint={**_ID, 'minimum': 96, 'maximum': 640},
        controller_principal_id=_ID, public={'type': 'object'}, client_msg_id=_TEXT),
)
_SCHEMAS = {tool['name']: tool['inputSchema'] for tool in TOOLS}


def _valid(schema, args):
  if not schema or not isinstance(args, dict) or not set(schema['required']) <= args.keys():
    return False
  for key, value in args.items():
    field = schema['properties'].get(key)
    if not field:
      return False
    if 'type' not in field:  # An unconstrained JSON value, validated by the widget state writer.
      continue
    if field['type'] == 'integer':
      if type(value) is not int or not field['minimum'] <= value <= field['maximum']:
        return False
    elif field['type'] == 'object':
      if not isinstance(value, dict):
        return False
    elif not isinstance(value, str) or ('enum' in field and value not in field['enum']):
      return False
  return True


def _call(app, guest, name, args):
  cid = args.get('conversation_id')
  if name == 'get_me':
    return app.guest_me_view(guest, shell=False)
  if name == 'list_conversations':
    return {'conversations': app.guest_conversations(guest)}
  if name == 'read_conversation':
    data = app.conversation_messages(guest, cid, after=args.get('after', 0), before=args.get('before'),
                                     limit=args.get('limit', 50))
    data['messages'] = [guest_message(m) for m in data['messages']]
    data['pins'] = [guest_pin(pin) for pin in data['pins']]
    return data
  if name == 'search_messages':
    return app.search_messages(guest, args['query'], conversation_id=cid, before=args.get('before'),
                               limit=args.get('limit', 20))
  if name == 'get_message_location':
    return app.message_location(guest, args['message_id'])
  if name == 'get_task_timeline':
    return app.guest_task_timeline(guest, args['task_id'])
  if name == 'mark_conversation_read':
    return app.mark_read(guest, cid, args.get('last_read_message_id'))
  if name == 'send_message':
    data = app.guest_post(guest, cid, {k: v for k, v in args.items() if k != 'conversation_id'}, 'guest_mcp')
    return {'message': guest_message(data['message']), 'duplicate': data['duplicate']}
  if name == 'widget_state':
    state = app.widget_state(guest, args['message_id'])
    mask = guest_redact.for_viewer(app.db, guest)
    for key in ('public', 'private', 'title', 'summary'):
      state[key] = mask.project(state[key], authored=True)
    return state
  if name in ('widget_patch', 'widget_audit'):
    data = dict(args)
    mid = data.pop('message_id')
    if name == 'widget_patch':
      return app.patch_widget(guest, mid, data)
    return app.widget_audit(guest, mid, **data)
  if name == 'widget_send':
    data = app.send_widget(guest, cid, {k: v for k, v in args.items() if k != 'conversation_id'}, source='guest_mcp')
    return {'message': guest_message(data['message']), 'duplicate': data['duplicate']}
  raise AssertionError('unhandled Guest tool')


def handle_guest_rpc(app, guest, req, protocol):
  rpc_id, method = req['id'], req['method']
  params = req.get('params', {})
  if not isinstance(params, dict):
    raise JsonRpcError(200, -32602, 'params must be an object', rpc_id)
  name = params.get('name')
  write = method == 'tools/call' and name in ('send_message', 'mark_conversation_read', 'widget_send', 'widget_patch')
  if method == 'tools/call' and name in ('send_message', 'widget_send', 'widget_patch', 'draft_message'):
    app.charge_guest_write(guest)
  else:
    app.charge_guest_read(guest)
  if method == 'tools/call' and name == 'draft_message':
    drafts.audit_rejected(app, guest, params.get('arguments'), 'forbidden')
    return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id,
                     'result': _tool_err('forbidden', 'Draft access denied', status=403)}
  loaded = None
  if method == 'tools/call' and name == 'read_attachment' and _valid(_SCHEMAS[name], params.get('arguments', {})):
    try:
      loaded = load_attachment(app, guest, params.get('arguments', {}))     # the file is read without the DB lock
    except ApiError as exc:
      loaded = exc
  # Writes revalidate inside their transaction. Never hold the DB lock across event notification.
  with nullcontext() if write else app.db.lock, guest_redact.projection(app.db) as mask:
    if not write:
      ceiling = app.guest_ceiling_now(app.db.conn, guest)
      guest = dict(guest, ceiling=ceiling)
    if method == 'initialize':
      result = {'protocolVersion': protocol, 'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'lyra', 'version': __version__}}
    elif method == 'ping':
      result = {}
    elif method == 'tools/list':
      result = {'tools': list(TOOLS)}
    elif method == 'tools/call' and name == 'calendar':
      # Keep the closed Guest catalog unchanged. Deny every calendar operation
      # before inspecting entry IDs, actions or any other supplied fields.
      result = _tool_err('forbidden', 'Calendar access denied', status=403)
    elif method == 'tools/call':
      args = params.get('arguments', {})
      if name == 'widget_patch' and isinstance(args, dict):
        # Let patch_widget authorize before checking fields, nulls or the revision.
        valid = _valid(_SCHEMAS['widget_state'], {'message_id': args.get('message_id')})
      else:
        valid = isinstance(name, str) and _valid(_SCHEMAS.get(name), args)
      if not valid:
        raise JsonRpcError(200, -32602, 'unknown tool or invalid arguments', rpc_id)
      try:
        if name == 'read_attachment':
          if isinstance(loaded, ApiError):
            raise loaded
          _, _, result = _h_read_attachment(app, guest, args, guest_mask=mask, loaded=loaded)
        else:
          result = _tool_ok(mask.project(_call(app, guest, name, args)))
      except ApiError as exc:
        if exc.status == 401:
          raise
        err = guest_api_error(exc)
        result = _tool_err(err.code, mask.text(err.message), status=err.status, **mask.project(err.extra))
    else:
      raise JsonRpcError(200, -32601, 'Method not found', rpc_id)
    return 200, {}, {'jsonrpc': '2.0', 'id': rpc_id, 'result': result}
