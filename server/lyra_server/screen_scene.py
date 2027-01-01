"""Resolve a bounded Owner-tab observation against the controller's current ACLs."""
import json

from . import screen_vectors as vectors
from .events import ApiError
from .guest_redact import mask_credentials

PRIVATE = {'at': 'private'}
MAX_ELEMENTS = 15
MAX_VIEWS = 24
MAX_BYTES = 1024
STATES = ('open', 'closed', 'active', 'selected', 'disabled', 'visible')
FRAME_KEYS = ('conv_id', 'msg_id', 'bundle_sha256', 'frame_gen')


def widget(app, c, actor, mid):
  try:
    w = app._widget(c, actor, mid, include_all=app.mcp_read_all_effective(actor['id'], c))
  except ApiError:
    return None
  if (w['msg_state'] == 'cancelled' or w['conv_kind'] not in ('owner_agent', 'agent_agent', 'project', 'task')
      or w['au_kind'] == 'guest' or w['oc_kind'] == 'guest'):
    return None
  sender = app._principal(c, w['msg_sender_id'])
  if not sender or sender['kind'] == 'guest':
    return None
  return w


def message(app, c, actor, mid, *, covered=False):
  """covered: where it is shown, a decision card in it is hidden."""
  from .messaging import _question_cards
  row = c.execute("SELECT body,message_kind FROM messages WHERE id=? AND mode!='screen_notice' "
                  "AND state!='cancelled' AND comment_thread_id IS NULL", (mid,)).fetchone()
  if not row or not covered and next(_question_cards(row['body']), None) is not None:
    return None
  if row['message_kind'] == 'widget' and not widget(app, c, actor, mid):
    return None
  return row


def safe_target(app, c, actor, target):
  mid = target.get('message_id')
  return mid is None or bool(message(app, c, actor, mid))


def binding(frame):
  return {k: frame[k] for k in FRAME_KEYS}


def frame(w, raw):
  if (not isinstance(raw, dict) or type(raw.get('conv_id')) is not int or type(raw.get('msg_id')) is not int
      or raw['conv_id'] != w['conversation_id'] or raw['msg_id'] != w['message_id']
      or raw.get('bundle_sha256') != w['bundle_sha256']
      or type(raw.get('frame_gen')) is not int or not 0 < raw['frame_gen'] < 2**53
      or type(raw.get('local_files')) is not bool):
    return None
  out = binding(raw)
  out['local_files'] = raw['local_files']
  views = raw.get('views')
  out['views'] = []
  if isinstance(views, list) and len(views) <= MAX_VIEWS:
    # Even an adapter for a file-backed deck may report only positional IDs.
    out['views'] = list(dict.fromkeys(v for v in views if vectors.view_id(v)
                                     and (not out['local_files'] or v.startswith('v'))))
  return out


def _label(app, c, actor, page, key):
  """Only this surface's typed identities. Never accept tab-supplied labels or paths."""
  from .screen import _target
  at = page['at']
  if vectors.view_id(key):
    current = page.get('frame', {})
    if key in current.get('views', ()):
      return ('' if current['local_files'] else key), set()
    return None
  prefix, n = key.split(':')
  value = int(n)
  if prefix == 'e' and at == 'calendar':
    target = dict(kind='calendar', day=page['day'], entry_id=value)
  elif prefix == 'p' and (at == 'projects' or at == 'project' and value == page['project_id']):
    target = dict(kind='project', project_id=value)
  elif prefix == 't' and (at == 'task' and value == page['task_id'] or at == 'project' and c.execute(
      'SELECT 1 FROM tasks WHERE project_id=? AND id=?', (page['project_id'], value)).fetchone()):
    target = dict(kind='task', task_id=value)
  elif prefix == 'c' and at == 'chat' and value == page['conversation_id']:
    return 'Chat', set()
  elif prefix in ('m', 'w') and (at == 'chat' and value in page['message_ids'] or
                                  at in ('message', 'widget', 'comment_thread') and value == page['message_id']):
    target = dict(kind='widget' if prefix == 'w' else 'message', message_id=value)
  else:
    return None
  checked = _target(app, c, actor, target)
  if not checked:
    return None
  if prefix in ('m', 'w'):
    row = message(app, c, actor, value)
    if not row or row['message_kind'] == 'widget_action':
      return None
    if row['message_kind'] == 'widget':
      w = widget(app, c, actor, value)
      if not w:
        return None
      # Tab-specific local file names must never become a label.
      label = 'Widget' if page.get('frame', {}).get('local_files', True) else w['title']
    else:
      label = row['body']
  else:
    sql = {'e': 'SELECT title FROM calendar_entries WHERE id=?',
           'p': 'SELECT name FROM projects WHERE id=?', 't': 'SELECT title FROM tasks WHERE id=?'}
    label = c.execute(sql[prefix], (value,)).fetchone()[0]
  return ' '.join(mask_credentials(label).split())[:48], checked[1]


def project(app, c, actor, raw):
  from .screen import _page
  page, reads = _page(app, c, actor, raw)
  if (page['at'] == 'private' or raw.get('protected', False) is not False
      or not safe_target(app, c, actor, page)):
    return PRIVATE, set()
  if page['at'] == 'chat':
    page['message_ids'] = [mid for mid in page['message_ids'] if message(app, c, actor, mid)]
  if page['at'] == 'widget':
    w = widget(app, c, actor, page['message_id'])
    if not w:
      return PRIVATE, set()
    if 'frame' in raw:
      current = frame(w, raw['frame'])
      if not current:
        return PRIVATE, set()
      page['frame'] = current
  if 'elements' not in raw:
    return page, reads
  elements = raw['elements']
  page['elements'] = []
  if not isinstance(elements, list):
    return page, reads
  seen = set()
  for item in elements[:64]:
    if not isinstance(item, dict) or item.get('protected', False) is not False:
      continue
    key = item.get('id')
    if (not vectors.anchor(key) or key in seen or not vectors.box(item.get('box'))
        or item.get('state', 'visible') not in STATES):
      continue
    resolved = _label(app, c, actor, page, key)
    if resolved is None:
      continue
    label, unjoined = resolved
    entry = dict(id=key, box=[round(x, 5) for x in item['box']])
    if not vectors.box(entry['box']):
      continue
    if label:
      entry['label'] = label
    if 'state' in item:
      entry['state'] = item['state']
    page['elements'].append(entry)
    if len(json.dumps(page, ensure_ascii=False, separators=(',', ':')).encode()) > MAX_BYTES:
      page['elements'].pop()
      break
    reads.update(unjoined)
    seen.add(key)
    if len(seen) == MAX_ELEMENTS:
      break
  return page, reads
