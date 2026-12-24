"""Owner question cards: a Python port of the board's parse_question_spec.

Validity must match server/lyra_server/questions.py (itself a port of
markdown.js parseQuestions): a spec the board cannot render is shown as a
code block, so ask-owner refuses to send it instead of silently degrading.
"""
import json
import math
import re

Q_TYPES = ('choice', 'multi', 'text')
Q_MAX = 12                 # questions per card
OPT_MAX = 12               # options per question
HANDLE_RE = re.compile(r'^@?[a-z0-9][a-z0-9_-]{0,31}$', re.I)
QUESTION_KEYS = ('id', 'label', 'type', 'options', 'allow_other', 'default', 'placeholder', 'required')
# The opening fence must match the board exactly (markdown.js FENCE_RE and
# server messaging.QUESTION_FENCE): ```inline``` is an inline code span, not
# an opener, and treating it as one desynchronises the whole fence pairing.
OPEN_FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$')
FENCE_LINE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
QUESTION_FENCE_RE = re.compile(r'^ {0,3}(?:`{3,}|~{3,})\s*lyra-questions?(?:$|\s)', re.I | re.M)


def _unclosed_fence(evidence):
  """Return the open (char, length) when the evidence's fences do not pair up."""
  open_mark = None
  for line in evidence.splitlines():
    if open_mark is None:
      match = OPEN_FENCE_RE.match(line)
      if match:
        marks = match.group(1)
        open_mark = (marks[0], len(marks))
      continue
    match = FENCE_LINE_RE.match(line)
    if not match:
      continue
    marks, rest = match.group(1), match.group(2)
    char, length = open_mark
    if marks[0] == char and len(marks) >= length and not rest.strip():
      open_mark = None
  return open_mark


def _reject_constant(_name):
  raise ValueError('JSON.parse rejects NaN and Infinity')


def _clip(value, n):
  return ' '.join(value.split())[:n] if isinstance(value, str) else ''


def _is_number(value):
  return isinstance(value, (int, float)) and not isinstance(value, bool)


def _option(value):
  if _is_number(value):
    if not math.isfinite(value):
      return None
    return str(int(value)) if float(value).is_integer() else repr(float(value))
  return _clip(value, 300) if isinstance(value, str) else None


def parse_question_spec(text):
  """Returns {title, questions: [{label}], can_answer} or None when the client keeps it as code."""
  try:
    data = json.loads(str(text or ''), parse_constant=_reject_constant)
  except (ValueError, RecursionError):
    return None
  if not isinstance(data, dict):
    return None
  items = data.get('questions')
  if not isinstance(items, list) or not items or len(items) > Q_MAX:
    return None
  title = data.get('title')
  if title is not None and not isinstance(title, str):
    return None
  questions = []
  for q in items:
    if not isinstance(q, dict):
      return None
    label = _clip(q.get('label'), 300)
    if not label:
      return None
    kind = 'text' if q.get('type') is None else q.get('type')
    if not isinstance(kind, str) or kind not in Q_TYPES:
      return None
    options = []
    if q.get('options') is not None:
      if not isinstance(q['options'], list) or len(q['options']) > OPT_MAX:
        return None
      for raw in q['options']:
        text_ = _option(raw)
        if text_ is None:
          return None
        if text_ and text_ not in options:
          options.append(text_)
    allow_other = kind != 'text' and q.get('allow_other') is True
    if kind != 'text' and not options and not allow_other:
      return None
    default = q.get('default')
    if default is not None and not isinstance(default, (str, list)) and not _is_number(default):
      return None
    questions.append({'label': label})
  permitted = data.get('can_answer')
  if isinstance(permitted, list) and permitted and all(isinstance(v, str) and HANDLE_RE.match(v) for v in permitted):
    seen = []
    for v in permitted:
      handle = v.removeprefix('@').lower()
      if handle not in seen:
        seen.append(handle)
    permitted = seen
  else:
    permitted = 'guests' if permitted in ('all', 'guests') else 'owner'
  return {'title': _clip(title or '', 160), 'questions': questions, 'can_answer': permitted}


def build_ask_owner(data):
  """Stdin spec -> (evidence, card) with can_answer forced to owner.

  Raises ValueError for anything the board would show as code, and for a
  missing or blank title, so no half-formed decision ever reaches the board.
  """
  if not isinstance(data, dict):
    raise ValueError('expected a JSON object with title, evidence and questions')
  title = _clip(data.get('title'), 160)
  if not title:
    raise ValueError('a non-empty title is required for an owner decision')
  evidence = data.get('evidence', '')
  if not isinstance(evidence, str):
    raise ValueError('evidence must be a string')
  if QUESTION_FENCE_RE.search(evidence):
    raise ValueError('evidence must not contain a lyra-questions fence: exactly one card '
                     'per message, and ask-owner already adds it')
  if _unclosed_fence(evidence):
    raise ValueError('evidence has an unclosed code fence: close it, or the board renders '
                     'the question card as code')
  raw_questions = data.get('questions')
  if not isinstance(raw_questions, list) or not raw_questions:
    raise ValueError('questions must be a non-empty list')
  card_questions = []
  for q in raw_questions:
    if not isinstance(q, dict):
      raise ValueError('each question must be an object')
    card_questions.append({k: q[k] for k in QUESTION_KEYS if k in q})
  card = {'title': title, 'questions': card_questions, 'can_answer': 'owner'}
  encoded = json.dumps(card, ensure_ascii=False)
  if parse_question_spec(encoded) is None:
    raise ValueError('this spec would render as code on the board: check labels, types '
                     '(choice/multi/text), 1-12 questions, 1-12 options each, and that '
                     'choice/multi questions have options or allow_other=true')
  return evidence.strip(), card


def spec_from_flags(title, question, options=(), multi=False, prompt=None, note=None):
  """The ask-owner flags as the same spec that --stdin takes. The answer box "Other" is always offered."""
  ask = {'id': 'choice', 'label': question, 'type': 'multi' if multi else 'choice', 'options': list(options),
         'allow_other': True} if options else {'id': 'answer', 'label': question, 'type': 'text'}
  spec = {'title': title, 'questions': [ask]}
  if prompt:
    spec['evidence'] = prompt
  if note:
    spec['questions'].append({'id': 'note', 'label': note, 'type': 'text', 'required': False})
  return spec


def render_message(evidence, card):
  """One message: the evidence first, then exactly one lyra-questions fence."""
  fence = '```lyra-questions\n' + json.dumps(card, ensure_ascii=False, indent=1) + '\n```'
  return (evidence + '\n\n' if evidence else '') + fence
