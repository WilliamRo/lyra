# =============================================================================
# questions.py: Pending question cards (```lyra-questions) for the Owner and guests.
# =============================================================================
"""A derived, in-process index of open question cards (Task #67, contract #2869/#2877).

The index replays messages and explicit withdrawals in message order at startup.
Visibility (viewer, project, task, asker and message state) is evaluated on each read.
"""
import json
import math
import re

from .db import loads
from .events import ApiError
from .guest_redact import for_viewer
from .guests import GUEST_CHATS
from .messaging import QUESTION_FENCE, QUESTION_QUOTE, is_question_lang


# === Card specs: a Python port of markdown.js parseQuestions (validity must match) ===

Q_TYPES = ('choice', 'multi', 'text')
Q_MAX = 12                 # questions per card
OPT_MAX = 12               # options per question
HANDLE_RE = re.compile(r'^@?[a-z0-9][a-z0-9_-]{0,31}$', re.I)
QUESTION_KINDS = ('owner_agent', 'project', 'task')     # agent_agent is read-only for the Owner
CLOSED_TASK = ('done', 'cancelled')
QUOTE_DEPTH = 2


def _reject_constant(_name):
  raise ValueError('JSON.parse rejects NaN and Infinity')


def _clip(value, n):
  return ' '.join(value.split())[:n] if isinstance(value, str) else ''


def _is_number(value):
  return isinstance(value, (int, float)) and not isinstance(value, bool)


def _option(value):
  if _is_number(value):
    try:
      finite = math.isfinite(value)
    except OverflowError:
      return None
    if not finite:
      return None
    return str(int(value)) if float(value).is_integer() else repr(float(value))
  return _clip(value, 300) if isinstance(value, str) else None


def parse_question_spec(text, *, keep_preview=False, keep_shape=False):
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
    if keep_shape:
      questions[-1].update(type=kind, option_count=len(options) if kind != 'text' else 0)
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
  spec = {'title': _clip(title or '', 160), 'questions': questions, 'can_answer': permitted}
  if keep_preview:
    # Mask before clipping. The client-length title can end in the middle of a hostname.
    spec['preview_source'] = title if spec['title'] else items[0]['label']
  return spec


def card_specs(body, depth=0, *, keep_shape=False):
  """(depth, spec) for every valid card in the client's render order; the index into this list
  is the client's data-q-index. Only depth 0 cards are asks; quoted ones are references."""
  lines = str(body or '').splitlines()
  i = 0
  while i < len(lines):
    line = lines[i]
    i += 1
    fence = QUESTION_FENCE.match(line)
    if fence:
      mark, language = fence.groups()
      close = re.compile(r'^ {0,3}' + re.escape(mark[0]) + '{' + str(len(mark)) + r',}\s*$')
      start = i
      while i < len(lines) and not close.match(lines[i]):
        i += 1
      if is_question_lang(language):
        spec = parse_question_spec('\n'.join(lines[start:i]), keep_preview=True, keep_shape=keep_shape)
        if spec:
          yield depth, spec
      i += 1
    elif depth < QUOTE_DEPTH and QUESTION_QUOTE.match(line):
      inner = [QUESTION_QUOTE.match(line)[1]]
      while i < len(lines) and (quote := QUESTION_QUOTE.match(lines[i])):
        inner.append(quote[1])
        i += 1
      yield from card_specs('\n'.join(inner), depth + 1, keep_shape=keep_shape)


def _plain(text):
  return re.sub(r'\\(.)', r'\1', str(text or '')).strip().rstrip(':').casefold()


def _md_label(label):
  return re.sub(r'([\\*_`])', r'\\\1', str(label))


def _label_key(text):
  text = re.sub(r'\\(.)', r'\1', str(text or ''))
  text = re.sub(r':\Z', '', text)
  return ' '.join(text.split()).lower()


def _reply_lines(body):
  if not isinstance(body, str):
    return []
  text = re.sub(r'^@[a-z0-9][a-z0-9_-]{0,31}\s+', '', body.strip(), flags=re.I)
  return re.split(r'\r?\n', text)


def deferred_note(spec, body):
  lines = _reply_lines(body)
  if len(lines) < 2:
    return None
  heading = re.fullmatch(r'\*\*Deferred: (.+)\*\*', lines[0])
  title = spec['title'] or spec['questions'][0]['label'][:160]
  if not heading or not _plain(heading[1]) or _plain(heading[1]) != _plain(_md_label(title)):
    return None
  return '\n'.join(lines[1:]).strip() or None


def _answers_match_kind(spec, body):
  """Return 2 for an exact-length answer match, 1 when a trailing Additional notes line is present, else 0."""
  lines = _reply_lines(body)
  n = len(spec['questions'])
  heading = '**' + ('Answers: ' + _md_label(spec['title']) if spec['title'] else 'Answers') + '**'
  if len(lines) - 1 not in (n, n + 1) or lines[0] != heading:
    return 0
  for line, question in zip(lines[1:1 + n], spec['questions']):
    match = re.match(r'^\s*-\s+\*\*(.+?)\*\*\s?(.*)$', line)
    if not match or _label_key(match.group(1)) != _label_key(question['label']):
      return 0
  if len(lines) - 1 == n + 1:
    match = re.match(r'^\s*-\s+\*\*(.+?)\*\*\s?(.*)$', lines[1 + n])
    if not match or _label_key(match.group(1)) != 'additional notes':
      return 0
    return 1
  return 2


def reads_answers(spec, body):
  """markdown.js readAnswers: True when body matches this card's answers (optionally with trailing Additional notes)."""
  return _answers_match_kind(spec, body) > 0


def may_answer(policy, person):
  """markdown/board.js canAnswerQuestions: the Owner always, a guest by the card's policy."""
  if person['kind'] == 'owner' or person['role'] == 'admin':
    return True
  if person['kind'] != 'guest':
    return False
  if policy == 'guests':
    return True
  return isinstance(policy, list) and str(person['handle'] or '').lower() in policy


def audience_allows(policy, viewer):
  """Whose priority list a card joins: the Owner's unless it names guests; a guest's by policy."""
  if viewer['kind'] == 'owner':
    return policy in ('owner', 'guests')
  if viewer['kind'] == 'guest':
    return policy == 'guests' or (isinstance(policy, list) and str(viewer['handle'] or '').lower() in policy)
  return False


ROW_SQL = """SELECT m.id, m.conversation_id, m.sender_id, m.body, m.reply_to_id, m.comment_thread_id, m.created_at, m.state,
  p.kind AS sender_kind, p.role AS sender_role, p.handle AS sender_handle,
  cv.kind AS conversation_kind, cv.project_id, cv.task_id
  FROM messages m JOIN principals p ON p.id=m.sender_id JOIN conversations cv ON cv.id=m.conversation_id"""


# === Index ===

class QuestionsMixin:

  def _init_questions(self):
    self._questions = {}        # (message_id, card_index) -> entry, open cards only
    self._question_msgs = {}    # message_id -> {card_index: spec}, every top-level card, open or closed
    self._question_entries = {} # (message_id, card_index) -> entry, every top-level card for reopen on cancel
    with self.db.lock:
      self._questions_rebuild(self.db.conn)

  def _questions_rebuild(self, c):
    """One pass over card messages and their replies, applied in id order like the live path."""
    self._questions = {}
    self._question_msgs = {}
    self._question_entries = {}
    kinds = ','.join('?' * len(QUESTION_KINDS))
    rows = {r['id']: r for r in c.execute(
      ROW_SQL + f" WHERE m.comment_thread_id IS NULL AND p.kind='agent' AND cv.kind IN ({kinds}) "
                "AND instr(lower(m.body), 'lyra-question') > 0",
      QUESTION_KINDS)}
    ids = list(rows)
    for n in range(0, len(ids), 400):
      chunk = ids[n:n + 400]
      for r in c.execute(
          ROW_SQL + f" WHERE m.comment_thread_id IS NULL AND m.reply_to_id IN ({','.join('?' * len(chunk))})",
          chunk):
        rows.setdefault(r['id'], r)
    # Withdrawals are not chat messages. Replay each one after the last message
    # that existed at that point, before a subsequent reply can match the card.
    withdrawals = {}
    for record in c.execute('SELECT after_message_id,message_id,card_index FROM question_withdrawals'):
      withdrawals.setdefault(record['after_message_id'], []).append((record['message_id'], record['card_index']))
    for mid in sorted(rows.keys() | withdrawals.keys()):
      if mid in rows:
        self._questions_apply(rows[mid], None)
      for key in withdrawals.get(mid, ()):
        if key in self._questions:
          self._questions_close(key, self._questions[key], 'withdrawn', None)

  def _check_question_card_target(self, reply_to, sender, body, card_index):
    cards = self._question_msgs.get(reply_to)
    if not cards or card_index not in cards:
      raise ApiError(422, 'invalid_question_card_index', 'question_card_index is out of range for this message')
    if sender['kind'] == 'agent':
      raise ApiError(403, 'question_card_forbidden', 'agents cannot answer question cards')
    replier = {'kind': sender['kind'], 'role': dict(sender).get('role'), 'handle': sender['handle']}
    all_allowed = [i for i, spec in cards.items() if may_answer(spec['can_answer'], replier)]
    if card_index not in all_allowed:
      raise ApiError(403, 'question_card_forbidden', 'you cannot answer this question card')
    my_score = _answers_match_kind(cards[card_index], body)
    if (reply_to, card_index) not in self._questions or my_score <= 0:
      raise ApiError(409, 'ambiguous_question_reply', 'This question card is no longer open or does not match this reply.')
    for i in all_allowed:
      if i != card_index and cards[i].get('close_reason') != 'withdrawn' and _answers_match_kind(cards[i], body) > my_score:
        raise ApiError(
          409, 'ambiguous_question_reply',
          'Another card in this message matches this reply. Submit without additional notes, or reply directly in chat.',
        )

  def _questions_apply_reply(self, row, emit):
    """Apply a single non-agent reply against open cards on its reply_to target."""
    reply_to = row['reply_to_id']
    cards = self._question_msgs.get(reply_to) if reply_to is not None else None
    if not cards or row['sender_kind'] == 'agent' or row['state'] == 'cancelled':
      return
    replier = {'kind': row['sender_kind'], 'role': row['sender_role'], 'handle': row['sender_handle']}
    allowed = [i for i, spec in cards.items() if may_answer(spec['can_answer'], replier)]
    if not allowed:
      return
    all_hits = [(i, _answers_match_kind(cards[i], row['body'])) for i in allowed]
    open_scored = [(i, s) for i, s in all_hits if s and (reply_to, i) in self._questions]
    if open_scored:
      best = max(s for _, s in open_scored)
      hits = [i for i, s in open_scored if s == best]
    else:
      hits = [i for i, s in all_hits if s]
    cutoff = self.settings.question_legacy_cutoff_id
    legacy = cutoff is not None and row['id'] <= cutoff
    if hits or legacy:
      # A repeat answer to an already-closed card must never close its siblings.
      closures = [(i, 'answered' if hits else 'replied') for i in (hits or allowed)]
    else:
      deferrals = [i for i in allowed if (reply_to, i) in self._questions
                   and deferred_note(cards[i], row['body']) is not None]
      closures = [(deferrals[0], 'deferred')] if len(deferrals) == 1 else []
    for index, reason in closures:
      key = (reply_to, index)
      if key in self._questions:
        cards[index]['closing_reply_id'] = row['id']
        self._questions_close(key, self._questions[key], reason, emit)

  def _questions_apply(self, row, emit):
    """Close what this message answers or supersedes, then open its own cards."""
    self._questions_apply_reply(row, emit)
    if (row['sender_kind'] != 'agent' or row['conversation_kind'] not in QUESTION_KINDS
        or 'lyra-question' not in row['body'].lower()):
      return
    for index, (depth, spec) in enumerate(card_specs(row['body'])):
      if depth:
        continue
      title = _plain(spec['title'])
      if title:
        for key, entry in list(self._questions.items()):
          if (entry['sender_id'] == row['sender_id'] and entry['conversation_id'] == row['conversation_id']
              and entry['norm_title'] == title):
            self._questions_close(key, entry, 'superseded', emit)
      entry = {
        'message_id': row['id'], 'card_index': index, 'conversation_id': row['conversation_id'],
        'conversation_kind': row['conversation_kind'], 'project_id': row['project_id'],
        'task_id': row['task_id'], 'sender_id': row['sender_id'], 'created_at': row['created_at'],
        'title': spec['title'] or spec['questions'][0]['label'][:160], 'has_title': bool(spec['title']),
        'norm_title': title, 'preview_source': spec.pop('preview_source'),
        'question_count': len(spec['questions']), 'policy': spec['can_answer'], 'spec': spec,
      }
      self._questions[(row['id'], index)] = entry
      self._question_entries[(row['id'], index)] = entry
      self._question_msgs.setdefault(row['id'], {})[index] = spec
      if emit:
        emit('open', entry)

  def _questions_close(self, key, entry, reason, emit):
    self._questions.pop(key, None)
    entry['spec']['close_reason'] = reason
    if emit:
      emit('closed', entry, reason)

  def _questions_emitter(self, c):
    def emit(op, entry, reason=None):
      payload = {'op': op, 'conversation_id': entry['conversation_id'], 'message_id': entry['message_id'],
                 'card_index': entry['card_index'], 'project_id': entry['project_id'],
                 'audience': entry['policy']}
      if reason:
        payload['reason'] = reason
      self.events.append(c, 'question', **payload)
    return emit

  def _questions_on_insert(self, c, mid):
    """Called by send() inside its transaction, right after the message row is written."""
    row = c.execute(ROW_SQL + ' WHERE m.id=?', (mid,)).fetchone()
    if row is not None and row['comment_thread_id'] is None:
      self._questions_apply(row, self._questions_emitter(c))

  def _questions_touch(self, c, project_id=None, sender_id=None, message_id=None):
    """Read-time visibility changed (task or project state, asker revoked, message cancelled)."""
    def hit(e):
      return ((project_id is not None and e['project_id'] == project_id) or
              (sender_id is not None and e['sender_id'] == sender_id) or
              (message_id is not None and e['message_id'] == message_id))
    if any(hit(e) for e in self._questions.values()):
      self.events.append(c, 'question', op='refresh', project_id=project_id)

  def _questions_on_cancel(self, c, mid):
    """Reopen any card whose closing reply was cancelled before delivery, preserving rebuild parity."""
    row = c.execute('SELECT reply_to_id, comment_thread_id FROM messages WHERE id=?', (mid,)).fetchone()
    if row and row['comment_thread_id'] is None and row['reply_to_id'] is not None:
      parent_id = row['reply_to_id']
      cards = self._question_msgs.get(parent_id)
      reopened = [idx for idx, spec in (cards or {}).items() if spec.get('closing_reply_id') == mid]
      if reopened:
        before_open = {idx for idx in cards if (parent_id, idx) in self._questions}
        before_closers = {idx: (spec.get('close_reason'), spec.get('closing_reply_id')) for idx, spec in cards.items()}
        for idx in sorted(cards):
          spec = cards[idx]
          spec.pop('closing_reply_id', None)
          spec.pop('close_reason', None)
          entry = self._question_entries.get((parent_id, idx))
          if entry is None:
            continue
          if entry['norm_title']:
            for prev_idx in sorted(cards):
              if prev_idx >= idx:
                break
              prev_key = (parent_id, prev_idx)
              if prev_key in self._questions and self._questions[prev_key]['norm_title'] == entry['norm_title']:
                self._questions_close(prev_key, self._questions[prev_key], 'superseded', None)
          self._questions[(parent_id, idx)] = entry
        replies = {r['id']: r for r in c.execute(
          ROW_SQL + " WHERE m.comment_thread_id IS NULL AND m.reply_to_id=? AND m.state!='cancelled' ORDER BY m.id",
          (parent_id,))}
        withdrawals = {}
        for record in c.execute(
          'SELECT after_message_id,message_id,card_index FROM question_withdrawals WHERE message_id=?',
          (parent_id,)):
          withdrawals.setdefault(record['after_message_id'], []).append((record['message_id'], record['card_index']))
        supersedes = {}
        for idx in cards:
          entry = self._question_entries.get((parent_id, idx))
          if not entry or not entry['norm_title']:
            continue
          for other in self._question_entries.values():
            if (other['message_id'] > parent_id and other['sender_id'] == entry['sender_id']
                and other['conversation_id'] == entry['conversation_id']
                and other['norm_title'] == entry['norm_title']):
              supersedes.setdefault(other['message_id'], []).append(idx)
        for event_mid in sorted(replies.keys() | supersedes.keys() | withdrawals.keys()):
          if event_mid in replies:
            self._questions_apply_reply(replies[event_mid], None)
          for idx in supersedes.get(event_mid, ()):
            key = (parent_id, idx)
            if key in self._questions:
              self._questions_close(key, self._questions[key], 'superseded', None)
          for key in withdrawals.get(event_mid, ()):
            if key in self._questions:
              self._questions_close(key, self._questions[key], 'withdrawn', None)
        after_open = {idx for idx in cards if (parent_id, idx) in self._questions}
        after_closers = {idx: (spec.get('close_reason'), spec.get('closing_reply_id')) for idx, spec in cards.items()}
        emit = self._questions_emitter(c)
        for idx in sorted(after_open - before_open):
          emit('open', self._questions[(parent_id, idx)])
        for idx in sorted(before_open - after_open):
          emit('closed', self._question_entries[(parent_id, idx)], cards[idx].get('close_reason'))
        changed_closed = [idx for idx in sorted(cards)
                          if idx not in before_open and idx not in after_open and after_closers[idx] != before_closers[idx]]
        if changed_closed:
          entry = self._question_entries.get((parent_id, changed_closed[0]))
          self.events.append(c, 'question', op='refresh', project_id=entry['project_id'] if entry else None)
    self._questions_touch(c, message_id=mid)

  def withdraw_question(self, actor, mid, index):
    key = (mid, index)
    result = {'message_id': mid, 'card_index': index, 'reason': 'withdrawn'}
    with self.db.lock:
      with self.db.tx() as c:
        person = c.execute('SELECT id,kind,status FROM principals WHERE id=?', (actor['id'],)).fetchone()
        message = c.execute('SELECT sender_id,conversation_id FROM messages WHERE id=?', (mid,)).fetchone()
        if not message:
          raise ApiError(404, 'no_message', 'unknown message')
        if not person or (person['kind'] != 'owner' and not (
            person['kind'] == 'agent' and person['status'] == 'admitted' and person['id'] == message['sender_id']
            and self._is_member(c, message['conversation_id'], person['id']))):
          raise ApiError(403, 'withdraw_forbidden', 'only the asker or the Owner may withdraw this card')
        spec = self._question_msgs.get(mid, {}).get(index)
        if spec is None:
          raise ApiError(404, 'no_card', 'unknown question card')
        if spec.get('close_reason') == 'withdrawn':
          return result
        if key not in self._questions:
          raise ApiError(409, 'card_closed', 'this question card is already closed')
        entry = self._questions[key]
        c.execute('INSERT INTO question_withdrawals(message_id,card_index,after_message_id,actor_id,withdrawn_at) '
                  'SELECT ?,?,MAX(id),?,? FROM messages', (mid, index, person['id'], self.now()))
        self._questions_emitter(c)('closed', entry, 'withdrawn')
      # Keep other writers out until the committed terminal state is visible in memory.
      self._questions_close(key, entry, 'withdrawn', None)
    self.events.notify()
    return result

  # === Reads ===

  def question_page(self, messages, conversation_id):
    if not messages:
      return messages
    with self.db.read():        # Task #329: a read snapshot, not db.lock; the in-memory specs are copied per message
      winners, open_msgs = {}, {}
      cards_of = lambda mid: list((self._question_msgs.get(mid) or {}).items())
      for msg in messages:
        parent = msg['reply_to']
        parent_cards = cards_of(parent['id']) if parent else []
        if parent_cards:
          msg['closed_card_indices'] = [idx for idx, spec in parent_cards if spec.get('closing_reply_id') == msg['id']]
        for idx, spec in cards_of(msg['id']):
          state = msg.setdefault('question_states', {})[str(idx)] = spec.get('close_reason', 'open')
          if state == 'open':
            open_msgs[msg['id']] = msg
          if 'closing_reply_id' in spec:
            winners.setdefault(spec['closing_reply_id'], []).append((msg, idx))
      if open_msgs:
        # A withdrawal commits before the in-memory spec says so: this snapshot's withdrawals win.
        for r in self._batched('SELECT message_id, card_index FROM question_withdrawals WHERE message_id IN ({marks})',
                               set(open_msgs), c=self.db.conn):
          states = open_msgs[r['message_id']]['question_states']
          if states.get(str(r['card_index'])) == 'open':
            states[str(r['card_index'])] = 'withdrawn'
      if winners:
        for row in self._batched(
            'SELECT m.id,m.reply_to_id,m.body,m.state,p.id AS sender_id,p.kind,p.role,p.handle,p.display_name FROM messages m '
            "JOIN principals p ON p.id=m.sender_id WHERE m.conversation_id=? AND m.state!='cancelled' AND m.id IN ({marks})",
            winners, head=(conversation_id,), c=self.db.conn):
          reply = {'id': row['id'], 'reply_to': {'id': row['reply_to_id']}, 'body': row['body'], 'state': row['state'],
                   'sender': {'id': row['sender_id'], 'kind': row['kind'], 'role': row['role'], 'handle': row['handle'],
                              'display_name': row['display_name']}}
          for msg, idx in winners[row['id']]:
            if msg['id'] == row['reply_to_id']:
              msg.setdefault('question_replies', {})[str(idx)] = reply
    return messages

  def open_questions(self, viewer):
    """The viewer's open cards, oldest first (the Needs you and N step-through order)."""
    if viewer is None or viewer['kind'] not in ('owner', 'guest'):
      return []
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      c = self.db.conn
      entries = [e for e in list(self._questions.values()) if audience_allows(e['policy'], viewer)]   # a copy: no db.lock here
      if entries:
        # A withdrawal commits before the in-memory index drops its card (replies and superseding cards update the
        # index inside their own transaction), so cards this snapshot already shows withdrawn are left out.
        withdrawn = {(r['message_id'], r['card_index']) for r in self._batched(
          'SELECT message_id, card_index FROM question_withdrawals WHERE message_id IN ({marks})',
          {e['message_id'] for e in entries}, c=c)}
        entries = [e for e in entries if (e['message_id'], e['card_index']) not in withdrawn]
      if not entries:
        return []
      def lookup(sql, ids):
        ids = sorted(set(i for i in ids if i is not None))
        out = {}
        for n in range(0, len(ids), 400):
          chunk = ids[n:n + 400]
          for r in c.execute(sql.format(marks=','.join('?' * len(chunk))), chunk):
            out[r['id']] = r
        return out
      states = lookup('SELECT id, state FROM messages WHERE id IN ({marks})', [e['message_id'] for e in entries])
      people = lookup('SELECT id, handle, display_name, avatar, status FROM principals WHERE id IN ({marks})',
                      [e['sender_id'] for e in entries])
      projects = lookup('SELECT id, name, status FROM projects WHERE id IN ({marks})',
                        [e['project_id'] for e in entries])
      tasks = lookup('SELECT id, title, status FROM tasks WHERE id IN ({marks})', [e['task_id'] for e in entries])
      allowed = None
      if viewer['kind'] == 'guest':
        allowed = {r['id'] for r in c.execute('SELECT id FROM (' + GUEST_CHATS + ')', (viewer['id'],))}
        message_ids = {e['message_id'] for e in entries if e['conversation_id'] in allowed}
        mentioned = {r['message_id'] for r in self._batched(
          'SELECT message_id FROM message_mentions WHERE principal_id=? AND message_id IN ({marks})',
          message_ids, head=(viewer['id'],), c=c)}
    mask = for_viewer(self.db, viewer)
    items = []
    for e in entries:
      msg, asker = states.get(e['message_id']), people.get(e['sender_id'])
      if msg is None or msg['state'] == 'cancelled' or asker is None or asker['status'] != 'admitted':
        continue
      project = projects.get(e['project_id']) if e['project_id'] is not None else None
      task = tasks.get(e['task_id']) if e['task_id'] is not None else None
      if e['project_id'] is not None and (project is None or project['status'] == 'archived'):
        continue
      if e['task_id'] is not None and (task is None or task['status'] in CLOSED_TASK):
        continue
      if allowed is not None and e['conversation_id'] not in allowed:
        continue
      title = task['title'] if task is not None else project['name'] if project is not None else None
      items.append({
        'message_id': e['message_id'], 'card_index': e['card_index'],
        'conversation_id': e['conversation_id'], 'conversation_kind': e['conversation_kind'],
        'conversation_title': title, 'project_id': e['project_id'], 'task_id': e['task_id'],
        'title': _clip(mask.text(e['preview_source']), 160) if mask else e['title'],
        'has_title': e['has_title'], 'question_count': e['question_count'],
        'created_at': e['created_at'],
        **({'mentions_me': e['message_id'] in mentioned} if allowed is not None else {}),
        'asker': {'id': asker['id'], 'handle': asker['handle'], 'display_name': asker['display_name'],
                  'avatar': loads(asker['avatar'])},
      })
    items.sort(key=lambda q: (q['created_at'], q['message_id'], q['card_index']))
    return items

  def open_question_counts(self, viewer):
    counts = {}
    for q in self.open_questions(viewer):
      counts[q['conversation_id']] = counts.get(q['conversation_id'], 0) + 1
    return counts
