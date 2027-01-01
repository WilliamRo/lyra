"""Explicitly consented screen controls. The Owner page keeps the answer draft."""
from dataclasses import dataclass
import hashlib
import re
import unicodedata

from . import screen_ops as ops, screen_scene as scene, screen_vectors as vectors
from .events import ApiError
from .guest_redact import mask_credentials


VERSION = 1
CONSENT = 'interactions_v1'


def _index(n, bound=2**53):
  return type(n) is int and 0 <= n < bound


def _frame(w):
  return (isinstance(w, dict) and w.keys() == set(scene.FRAME_KEYS)
          and all(_index(w[k]) and w[k] > 0 for k in ('conv_id', 'msg_id', 'frame_gen'))
          and isinstance(w['bundle_sha256'], str) and re.fullmatch('[a-f0-9]{64}', w['bundle_sha256']))


def _draft(a):
  if not (_index(a['message_id']) and a['message_id'] and _index(a['card_index'])):
    return False
  if a['verb'] == 'read':
    return a.keys() == {'message_id', 'card_index', 'verb'}
  if (a['verb'] != 'patch' or not _index(a.get('expected_rev'))
      or not ('note' in a or 'selections' in a)):
    return False
  if 'note' in a:
    note = a['note']
    if (not isinstance(note, str) or len(note.encode('utf-16-le', 'surrogatepass')) > 1000
        or any(unicodedata.category(ch) in ('Cs', 'Cc') and ch not in '\n\t' for ch in note)
        or mask_credentials(note) != note):
      return False
  if 'selections' in a:
    items = a['selections']
    if not isinstance(items, list) or not 1 <= len(items) <= 12:
      return False
    seen = set()
    for item in items:
      if not isinstance(item, dict) or item.keys() != {'question_index', 'picks'}:
        return False
      i, picks = item['question_index'], item['picks']
      if (not _index(i, 12) or i in seen or not isinstance(picks, list) or len(picks) > 12
          or not all(_index(p, 12) for p in picks) or len(set(picks)) != len(picks)):
        return False
      seen.add(i)
  return True


def validate(name, a):
  if name == 'window':
    rect = a['verb'] in ('move', 'resize')
    valid = (a['verb'] in ops.WINDOW_VERBS and _frame(a['widget']) and rect == ('rect' in a)
             and (not rect or vectors.box(a['rect'])))
  elif name == 'key':
    valid = ((a['target'] == 'board' and a['key'] in ops.BOARD_KEYS and 'widget' not in a)
             or (a['target'] == 'widget' and a['key'] in ops.WIDGET_KEYS and _frame(a.get('widget'))))
  else:
    valid = name == 'question_draft' and _draft(a)
  if not valid:
    raise ApiError(422, 'invalid_params', 'Use the fields and values in screen discover.')


@dataclass(frozen=True)
class Card:
  cid: int
  mid: int
  index: int
  digest: bytes
  questions: list


def _open_card(app, c, actor, a, page, raw):
  """The generic scene always hides questions. Verify the visible row independently."""
  from .questions import card_specs, CLOSED_TASK
  mid, index = a['message_id'], a['card_index']
  ids = raw.get('message_ids')
  if (page['at'] != 'chat' or not isinstance(ids, list)
      or not any(type(i) is int and i == mid for i in ids[:20])):
    return None
  cid = page['conversation_id']
  entry = app._questions.get((mid, index))
  if (not entry or entry['conversation_id'] != cid or entry['policy'] != 'owner'
      or not app._can_chat(c, cid, actor) or mid in app._hidden_quiet_ids(c, actor, [mid])):
    return None
  row = c.execute("""SELECT m.body, p.status AS project_status, t.status AS task_status
    FROM messages m JOIN principals u ON u.id=m.sender_id JOIN conversations cv ON cv.id=m.conversation_id
    LEFT JOIN projects p ON p.id=cv.project_id LEFT JOIN tasks t ON t.id=cv.task_id
    WHERE m.id=? AND m.conversation_id=? AND m.comment_thread_id IS NULL AND m.state!='cancelled'
      AND u.kind='agent' AND u.status='admitted' AND cv.kind IN ('owner_agent','project','task')
      AND NOT EXISTS (SELECT 1 FROM question_withdrawals WHERE message_id=m.id AND card_index=?)""",
                  (mid, cid, index)).fetchone()
  if not row or row['project_status'] == 'archived' or row['task_status'] in CLOSED_TASK:
    return None
  for i, (depth, spec) in enumerate(card_specs(row['body'], keep_shape=True)):
    if i != index:
      continue
    if depth or spec['can_answer'] != 'owner':
      return None
    shape = [dict(type=q['type'], option_count=q['option_count']) for q in spec['questions']]
    for item in a.get('selections', ()):
      j, picks = item['question_index'], item['picks']
      if (j >= len(shape) or shape[j]['type'] == 'text'
          or shape[j]['type'] == 'choice' and len(picks) > 1
          or any(p >= shape[j]['option_count'] for p in picks)):
        return None
    return Card(cid, mid, index, hashlib.sha256(row['body'].encode()).digest(), shape)


@dataclass
class Interaction:
  """Validate the live binding at both ends of exactly one browser instruction."""
  name: str
  args: dict
  card: Card = None
  cid: int = None

  def check(self, app, c, actor, lease, page, data, *, ack=False):
    raw = data.get('page')
    if not lease.interactions or not isinstance(raw, dict) or raw.get('protected') is not False:
      return 'unavailable'
    if self.name == 'question_draft':
      card = _open_card(app, c, actor, self.args, page, raw)
      if not card or ack and card != self.card:
        return 'unavailable'
      self.card = card
      self.cid = card.cid
      if self.args['verb'] == 'patch' and lease.question != (card, self.args['expected_rev']):
        return 'stale'
    elif 'widget' in self.args:
      frame = page.get('frame')
      if not frame or frame['local_files']:
        return 'unavailable'
      if scene.binding(frame) != self.args['widget']:
        return 'stale'
      self.cid = frame['conv_id']
    else:
      # Search and the live widget list operate on the current chat, even under a floating window.
      if page['at'] == 'private' and not (ack and self.args['key'] in ('F', 'W', 'Escape')):
        return 'unavailable'
      if self.args['key'] in ('F', 'W'):
        if not ack:
          if page['at'] != 'chat':
            return 'unavailable'
          self.cid = page['conversation_id']
        if (not app._can_chat(c, self.cid, actor)
            or data.get('conversation_id', self.cid) != self.cid
            or page.get('conversation_id', self.cid) != self.cid):
          return 'unavailable'
      if page['at'] == 'chat' and not app._can_chat(c, page['conversation_id'], actor):
        return 'unavailable'

  def audit(self, c, now, session, outcome, rev=None):
    from .screen_access import audit
    code = 'question_' + self.args['verb'] if self.name == 'question_draft' else self.name
    audit(c, now, session.agent, 'run', session.id, self.cid, rev, outcome=outcome, reason=code)

  def result(self, lease, data):
    # Whitelist only content-free fields for the run receipt and idempotent replay.
    result = data.get('result')
    if self.name == 'key':
      return {}
    if not isinstance(result, dict):
      return None
    if self.name == 'window':
      if (result.get('state') in ('floating', 'maximized', 'docked', 'minimized', 'inline')
          and vectors.box(result.get('rect'))):
        return dict(state=result['state'], rect=result['rect'])
      return None
    rev = result.get('rev')
    if not _index(rev) or rev <= self.args.get('expected_rev', -1):
      return None
    lease.question = (self.card, rev)
    return dict(rev=rev, questions=self.card.questions)
