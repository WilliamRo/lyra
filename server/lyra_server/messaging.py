# =============================================================================
# messaging.py: Conversations, messages, reactions, and the delivery queue.
# =============================================================================

import json
import math
import re
import secrets
import threading
import time
import unicodedata

from .attachments import attachment_view
from .db import dumps, loads
from .events import ApiError
from .guests import GUEST_CHATS, guest_chat_allowed
from .message_dumps import GROUP_DUMP_HINT, contains_group_dump
from .registry import HANDLE_RE, progress_left_over


PRIORITY = {'queue': 0, 'jump': 1}
FINAL_STATES = ('delivered', 'failed', 'cancelled')
VIEW_BATCH = 400  # keys per IN (...) query, well under SQLite's parameter limit
MENTION_RE = re.compile(r'(?<![A-Za-z0-9_.-])@([a-z0-9][a-z0-9_-]{0,31})')


QUESTION_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$")
QUESTION_QUOTE = re.compile(r'^ {0,3}>\s?(.*)$')
ANSWER_PREFIX = re.compile(r'^\s*(?:@[a-z0-9][a-z0-9_-]*\s+)?\*\*Answers(?=:|\*\*)', re.I)


def _question_cards(body, depth=0):
  lines = body.splitlines()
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
      if language.lower() == 'lyra-questions':
        try:
          card = json.loads('\n'.join(lines[start:i]))
        except (ValueError, RecursionError):
          card = None
        yield card if isinstance(card, dict) else {}
      i += 1
    elif depth < 2 and QUESTION_QUOTE.match(line):
      inner = [QUESTION_QUOTE.match(line)[1]]
      while i < len(lines) and (quote := QUESTION_QUOTE.match(lines[i])):
        inner.append(quote[1])
        i += 1
      yield from _question_cards('\n'.join(inner), depth + 1)


def _allows_guest_answer(policy, handle):
  if policy in ('guests', 'all'):
    return True
  if not isinstance(policy, list):
    return False
  handles = set()
  for item in policy:
    if not isinstance(item, str):
      return False
    name = item.removeprefix('@').lower()
    if not HANDLE_RE.fullmatch(name):
      return False
    handles.add(name)
  return handle.lower() in handles


def _check_guest_card_reply(source, answer, handle):
  if 'lyra-questions' not in source.lower() or not ANSWER_PREFIX.match(answer):
    return
  cards = list(_question_cards(source))
  if not cards:
    return  # A reference to the syntax in prose or a literal code sample is not a card.
  if len(cards) > 1:
    def plain(text):
      return re.sub(r'\\(.)', r'\1', text).strip().rstrip(':').casefold()
    heading = re.match(r'\s*(?:@\S+\s+)?\*\*Answers(?:\s*:\s*(.*?))?\*\*', answer, re.I)
    title = plain(heading.group(1) or '') if heading else None
    labels = {plain(m[1]) for m in re.finditer(r'^\s*-\s+\*\*(.+?)\*\*', answer, re.M)}
    def matches(card):
      card_title = card.get('title', '')
      questions = card.get('questions')
      return ((isinstance(card_title, str) and title == plain(card_title) and (title or not labels)) or
              (isinstance(questions, list) and any(isinstance(q, dict) and isinstance(q.get('label'), str)
                and plain(q['label']) in labels for q in questions)))
    cards = [card for card in cards if matches(card)]
  if not cards or not all(_allows_guest_answer(card.get('can_answer'), handle) for card in cards):
    raise ApiError(403, 'question_card_forbidden', 'this guest cannot answer the card')


def _extract_mentions(body):
  seen = []
  for match in MENTION_RE.finditer(str(body or '').lower()):
    handle = match.group(1)
    if handle not in seen:
      seen.append(handle)
  return seen


def valid_emoji(emoji):
  e = str(emoji or '').strip()
  if not e or len(e.encode('utf-8')) > 32:
    return None
  if any(unicodedata.category(ch)[0] in ('C', 'Z') and ch not in '‍️' for ch in e):
    return None
  return e


class MessagingMixin:

  def _init_messaging(self):
    self.delivery_cv = threading.Condition()
    self._progress_emit_at = {}

  def delivery_cv_notify(self):
    with self.delivery_cv:
      self.delivery_cv.notify_all()

  # --- conversations -------------------------------------------------------

  def _principal(self, c, pid):
    return c.execute('SELECT * FROM principals WHERE id=?', (pid,)).fetchone()

  def _conversation_for(self, c, a, b, now):
    key = f'{min(a["id"], b["id"])}:{max(a["id"], b["id"])}'
    row = c.execute('SELECT * FROM conversations WHERE dm_pair_key=?', (key,)).fetchone()
    if row:
      return row
    kind = 'owner_agent' if 'owner' in (a['kind'], b['kind']) else 'agent_agent'
    cur = c.execute('INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES (?, ?, ?)',
                    (kind, key, now))
    for p in (a, b):
      c.execute('INSERT INTO conversation_members(conversation_id, principal_id) VALUES (?, ?)',
                (cur.lastrowid, p['id']))
    return c.execute('SELECT * FROM conversations WHERE id=?', (cur.lastrowid,)).fetchone()

  def _is_member(self, c, conv_id, pid):
    return c.execute('SELECT 1 FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                     (conv_id, pid)).fetchone() is not None

  def _can_chat(self, c, conv_id, viewer):
    if viewer['kind'] == 'guest':
      return guest_chat_allowed(c, viewer['id'], conv_id)
    return self._is_member(c, conv_id, viewer['id'])

  def resolve_recipient(self, c, to):
    """Accept a principal id, an agent handle, or 'owner'."""
    if isinstance(to, int) or (isinstance(to, str) and to.isdigit()):
      row = self._principal(c, int(to))
    else:
      row = c.execute("SELECT * FROM principals WHERE handle=? AND status='admitted'",
                      (str(to or '').strip().lower(),)).fetchone()
    if not row or row['kind'] not in ('owner', 'agent'):
      raise ApiError(404, 'no_recipient', 'unknown recipient')
    if row['status'] != 'admitted':
      raise ApiError(409, 'recipient_not_admitted', 'recipient is revoked')
    return row

  # --- send and reply ------------------------------------------------------

  def _resolve_group_targets(self, c, conv, sender, mentions, reply_to_id=None):
    rows = c.execute(
      'SELECT p.* FROM conversation_members cm JOIN principals p ON p.id=cm.principal_id '
      "WHERE cm.conversation_id=? AND p.kind='agent' AND p.status='admitted' AND p.id != ? "
      'ORDER BY cm.principal_id',
      (conv['id'], sender['id']),
    ).fetchall()
    by_handle = {r['handle'].lower(): r for r in rows if r['handle']}
    targets = []
    for h in mentions:
      t = by_handle.get(h)
      if t and all(x['id'] != t['id'] for x in targets):
        targets.append(t)
    if targets or mentions:
      return targets
    if reply_to_id is not None:
      orig = c.execute('SELECT sender_id FROM messages WHERE id=?', (reply_to_id,)).fetchone()
      if orig:
        for r in rows:
          if r['id'] == orig['sender_id']:
            return [r]
    if sender['kind'] not in ('owner', 'guest'):
      return []
    leader_id = None
    if conv['kind'] == 'task' and conv['task_id']:
      trow = c.execute('SELECT leader_principal_id, project_id FROM tasks WHERE id=?',
                       (conv['task_id'],)).fetchone()
      if trow:
        leader_id = trow['leader_principal_id']
        if leader_id is None:
          prow = c.execute('SELECT pm_principal_id FROM projects WHERE id=?',
                           (trow['project_id'],)).fetchone()
          leader_id = prow['pm_principal_id'] if prow else None
    elif conv['kind'] == 'project' and conv['project_id']:
      prow = c.execute('SELECT pm_principal_id FROM projects WHERE id=?',
                       (conv['project_id'],)).fetchone()
      leader_id = prow['pm_principal_id'] if prow else None
    if leader_id is not None:
      for r in rows:
        if r['id'] == leader_id:
          return [r]
    return []

  def _check_group_limits(self, c, conv, sender, now):
    if sender['kind'] != 'agent':
      return
    recent = c.execute(
      "SELECT COUNT(*) FROM messages m JOIN principals p ON p.id=m.sender_id "
      "WHERE m.conversation_id=? AND p.kind='agent' AND m.created_at > ?",
      (conv['id'], now - 3600),
    ).fetchone()[0]
    if recent >= self.settings.agent_rate_per_hour:
      raise ApiError(429, 'agent_rate_limited',
                     f'group agent limit of {self.settings.agent_rate_per_hour} '
                     'messages per hour reached; ask the owner')
    max_hops = int(self.settings.group_loop_max_hops or 0)
    if max_hops <= 0:
      return                                    # the consecutive-agent stop is off (default)
    tail = c.execute(
      'SELECT p.kind FROM messages m JOIN principals p ON p.id=m.sender_id '
      'WHERE m.conversation_id=? ORDER BY m.id DESC LIMIT ?',
      (conv['id'], max_hops),
    ).fetchall()
    if len(tail) >= max_hops and all(r['kind'] == 'agent' for r in tail):
      raise ApiError(429, 'group_loop_limited',
                     f'stopped after {max_hops} consecutive agent messages without owner input')

  def send(self, sender, to=None, body=None, mode=None, client_msg_id=None, reply_to_id=None,
           attachment_ids=None, client_sent_at=None, conversation_id=None):
    """Sender always comes from the credential, never from the request body."""
    body = str(body or '')
    ids = self.validate_attachment_ids(attachment_ids)
    if not body.strip() and not ids:
      raise ApiError(422, 'empty_body', 'message body is empty')
    client_msg_id = (str(client_msg_id)[:64] if client_msg_id else None)
    cs_at = (float(client_sent_at) if type(client_sent_at) in (int, float)
             and math.isfinite(client_sent_at) and client_sent_at > 0 else None)
    now = self.now()
    with self.db.tx() as c:
      conv = None
      recipient = None
      if reply_to_id is not None:
        orig = c.execute('SELECT * FROM messages WHERE id=?', (reply_to_id,)).fetchone()
        if not orig:
          raise ApiError(404, 'no_message', 'unknown message')
        conv = c.execute('SELECT * FROM conversations WHERE id=?',
                         (orig['conversation_id'],)).fetchone()
        if not self._can_chat(c, conv['id'], sender):
          if sender['kind'] == 'owner' and conv['kind'] == 'agent_agent':
            raise ApiError(403, 'read_only',
                           'agent-to-agent conversations are read-only for the owner')
          raise ApiError(403, 'not_member', 'you are not in this conversation')
        if sender['kind'] == 'guest':
          _check_guest_card_reply(orig['body'], body, sender['handle'])
        if conv['kind'] in ('owner_agent', 'agent_agent'):
          other = c.execute('SELECT principal_id FROM conversation_members WHERE conversation_id=? '
                            'AND principal_id != ?', (conv['id'], sender['id'])).fetchone()
          recipient = self._principal(c, other['principal_id'])
          if recipient['status'] != 'admitted':
            raise ApiError(409, 'recipient_not_admitted', 'recipient is revoked')
      elif conversation_id is not None:
        conv = c.execute('SELECT * FROM conversations WHERE id=?', (int(conversation_id),)).fetchone()
        if not conv:
          raise ApiError(404, 'no_conversation', 'unknown conversation')
        if not self._can_chat(c, conv['id'], sender):
          if sender['kind'] == 'owner' and conv['kind'] == 'agent_agent':
            raise ApiError(403, 'read_only',
                           'agent-to-agent conversations are read-only for the owner')
          raise ApiError(403, 'not_member', 'you are not in this conversation')
        if conv['kind'] in ('owner_agent', 'agent_agent'):
          other = c.execute('SELECT principal_id FROM conversation_members WHERE conversation_id=? '
                            'AND principal_id != ?', (conv['id'], sender['id'])).fetchone()
          recipient = self._principal(c, other['principal_id'])
          if recipient['status'] != 'admitted':
            raise ApiError(409, 'recipient_not_admitted', 'recipient is revoked')
      else:
        if sender['kind'] == 'guest':
          raise ApiError(403, 'group_required', 'choose an assigned group chat')
        recipient = self.resolve_recipient(c, to)
        if recipient['id'] == sender['id']:
          raise ApiError(422, 'self_message', 'cannot message yourself')
        conv = self._conversation_for(c, sender, recipient, now)

      if sender['kind'] == 'owner' and conv['kind'] == 'agent_agent':
        raise ApiError(403, 'read_only', 'agent-to-agent conversations are read-only for the owner')

      group_chat = conv['kind'] in ('project', 'task')
      if group_chat and client_msg_id:
        dup = c.execute('SELECT * FROM messages WHERE sender_id=? AND client_msg_id=?',
                        (sender['id'], client_msg_id)).fetchone()
        if dup:
          if dup['body'] != body or dup['conversation_id'] != conv['id'] or dup['reply_to_id'] != reply_to_id:
            raise ApiError(409, 'client_msg_id_conflict',
                           'client_msg_id already used with different message content')
          return {'message': self.message_view(dup['id'], c=c), 'duplicate': True}
      if group_chat and contains_group_dump(body):
        raise ApiError(422, 'dump_in_group_chat', GROUP_DUMP_HINT)
      if len(body) > self.settings.max_message_chars:
        raise ApiError(413, 'body_too_long', 'message is too long')
      if group_chat:
        mode = (mode or 'queue').lower()
        if mode not in PRIORITY:
          raise ApiError(422, 'bad_mode', 'mode must be queue or jump')
        self._check_group_limits(c, conv, sender, now)
        mentions = _extract_mentions(body)
        targets = self._resolve_group_targets(c, conv, sender, mentions, reply_to_id=reply_to_id)
        for target in targets:
          if ids and not self.recipient_supports_images(target['id']):
            raise ApiError(422, 'recipient_no_images',
                           f"{target['display_name']} does not support image attachments")
          modes = self.recipient_modes(target['id'])
          if mode not in modes:
            raise ApiError(422, 'mode_unsupported', f"{target['display_name']} supports only {modes}",
                           supported=modes)
        owner = c.execute("SELECT id FROM principals WHERE kind='owner' LIMIT 1").fetchone()
        nom_recipient = (targets[0]['id'] if len(targets) == 1
                         else (owner['id'] if owner else sender['id']))
        has_targets = bool(targets)
        cur = c.execute(
          'INSERT INTO messages(conversation_id, sender_id, recipient_id, body, reply_to_id, mode, '
          'priority, state, mentions, client_msg_id, client_sent_at, created_at, delivered_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (conv['id'], sender['id'], nom_recipient, body, reply_to_id, mode, PRIORITY[mode],
           'waiting' if has_targets else 'delivered', dumps(mentions) if mentions else None,
           client_msg_id, cs_at, now, None if has_targets else now),
        )
        for target in targets:
          c.execute(
            "INSERT INTO message_deliveries(message_id, recipient_id, mode, priority, state, created_at) "
            "VALUES (?, ?, ?, ?, 'waiting', ?)",
            (cur.lastrowid, target['id'], mode, PRIORITY[mode], now),
          )
        self.bind_attachments(c, ids, cur.lastrowid, sender['id'])
        self._questions_on_insert(c, cur.lastrowid)       # Task #67: open, answer or supersede cards
        if sender['kind'] == 'agent':
          active_dp = c.execute(
            """SELECT dp.message_id FROM delivery_progress dp JOIN messages m ON m.id=dp.message_id
               WHERE m.conversation_id=? AND dp.recipient_id=? AND dp.phase!='done'""",
            (conv['id'], sender['id']),
          ).fetchall()
          for row in active_dp:
            c.execute("UPDATE delivery_progress SET phase='done', updated_at=? WHERE message_id=? AND recipient_id=?",
                      (now, row[0], sender['id']))
            self.events.append(c, 'message_progress', id=row[0], conversation_id=conv['id'],
                               recipient_id=sender['id'], phase='done')
          active = c.execute(
            """SELECT p.message_id FROM message_progress p JOIN messages m ON m.id=p.message_id
               WHERE m.conversation_id=? AND m.recipient_id=? AND p.phase!='done'
                 AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)""",
            (conv['id'], sender['id']),
          ).fetchall()
          for row in active:
            c.execute("UPDATE message_progress SET phase='done', updated_at=? WHERE message_id=?",
                      (now, row[0]))
            self.events.append(c, 'message_progress', id=row[0], conversation_id=conv['id'], phase='done')
        self.events.append(c, 'message', id=cur.lastrowid, conversation_id=conv['id'],
                           state='waiting' if has_targets else 'delivered', sender_id=sender['id'],
                           mentions_owner='owner' in mentions)
        view = self.message_view(cur.lastrowid, c=c)
        to_owner = not has_targets
      else:
        if client_msg_id:
          dup = c.execute('SELECT * FROM messages WHERE sender_id=? AND client_msg_id=?',
                          (sender['id'], client_msg_id)).fetchone()
          if dup:
            if dup['body'] != body or dup['recipient_id'] != recipient['id'] or dup['reply_to_id'] != reply_to_id:
              raise ApiError(409, 'client_msg_id_conflict',
                             'client_msg_id already used with different message content')
            return {'message': self.message_view(dup['id'], c=c), 'duplicate': True}

        # i. Mode must be one the recipient currently advertises.
        mode = (mode or 'queue').lower()
        if mode not in PRIORITY:
          raise ApiError(422, 'bad_mode', 'mode must be queue or jump')
        if recipient['kind'] == 'agent':
          if ids and not self.recipient_supports_images(recipient['id']):
            raise ApiError(422, 'recipient_no_images', 'recipient does not support image attachments')
          modes = self.recipient_modes(recipient['id'])
          if mode not in modes:
            raise ApiError(422, 'mode_unsupported', f'recipient supports only {modes}',
                           supported=modes)
        else:
          mode = 'queue'

        # ii. Loop guard on agent-to-agent traffic.
        if conv['kind'] == 'agent_agent':
          n = c.execute('SELECT COUNT(*) FROM messages WHERE conversation_id=? AND created_at > ?',
                        (conv['id'], now - 3600)).fetchone()[0]
          if n >= self.settings.agent_rate_per_hour:
            raise ApiError(429, 'agent_rate_limited',
                           f'agent-to-agent limit of {self.settings.agent_rate_per_hour} '
                           'messages per hour reached; ask the owner')

        # iii. The owner reads on the board, so owner-bound messages are delivered at once.
        to_owner = recipient['kind'] == 'owner'
        cur = c.execute(
          'INSERT INTO messages(conversation_id, sender_id, recipient_id, body, reply_to_id, mode, '
          'priority, state, client_msg_id, client_sent_at, created_at, delivered_at) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
          (conv['id'], sender['id'], recipient['id'], body, reply_to_id, mode, PRIORITY[mode],
           'delivered' if to_owner else 'waiting', client_msg_id, cs_at, now, now if to_owner else None),
        )
        self.bind_attachments(c, ids, cur.lastrowid, sender['id'])
        self._questions_on_insert(c, cur.lastrowid)       # Task #67: open, answer or supersede cards
        if sender['kind'] == 'agent' and (reply_to_id is not None or to_owner):
          active = c.execute("""SELECT p.message_id FROM message_progress p JOIN messages m
              ON m.id=p.message_id WHERE m.conversation_id=? AND m.recipient_id=? AND p.phase!='done'""",
                             (conv['id'], sender['id'])).fetchall()
          for row in active:
            c.execute("UPDATE message_progress SET phase='done', updated_at=? WHERE message_id=?", (now, row[0]))
            self.events.append(c, 'message_progress', id=row[0], conversation_id=conv['id'], phase='done')
        self.events.append(c, 'message', id=cur.lastrowid, conversation_id=conv['id'],
                           state='delivered' if to_owner else 'waiting', sender_id=sender['id'])
        view = self.message_view(cur.lastrowid, c=c)
    self.events.notify()
    if not to_owner:
      self.delivery_cv_notify()
    return {'message': view, 'duplicate': False}

  def reply(self, sender, message_id, body, mode=None, client_msg_id=None, attachment_ids=None,
            client_sent_at=None):
    return self.send(sender, None, body, mode=mode, client_msg_id=client_msg_id,
                     reply_to_id=int(message_id), attachment_ids=attachment_ids,
                     client_sent_at=client_sent_at)

  def set_progress(self, actor, mid, data):
    phase = data.get('phase')
    if phase not in ('thinking', 'working', 'input_required', 'done'):
      raise ApiError(422, 'bad_progress', 'unknown progress phase')
    summary = data.get('summary')
    if summary is not None and not isinstance(summary, str):
      raise ApiError(422, 'bad_progress', 'summary must be text')
    summary = summary[:240] if summary else None
    bullets = data.get('bullets')
    if bullets is not None:
      if not isinstance(bullets, list) or len(bullets) > 12:
        raise ApiError(422, 'bad_progress', 'expected at most 12 bullets')
      cleaned = []
      for b in bullets:
        if (not isinstance(b, dict) or not isinstance(b.get('text'), str) or not b['text'].strip()
            or b.get('state') not in ('done', 'active', 'pending')):
          raise ApiError(422, 'bad_progress', 'invalid progress bullet')
        cleaned.append({'text': b['text'][:200], 'state': b['state']})
      bullets = cleaned
    now = self.now()
    emit = False
    with self.db.tx() as c:
      m = c.execute('SELECT recipient_id, conversation_id FROM messages WHERE id=?', (mid,)).fetchone()
      if not m:
        raise ApiError(404, 'no_message', 'unknown message')
      if not self._is_member(c, m['conversation_id'], actor['id']):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      has_deliv_tbl = c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone()
      if has_deliv_tbl:
        if not c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? AND recipient_id=?',
                         (mid, actor['id'])).fetchone():
          raise ApiError(403, 'not_recipient', 'only the recipient can update progress')
        prev = c.execute('SELECT phase FROM delivery_progress WHERE message_id=? AND recipient_id=?',
                         (mid, actor['id'])).fetchone()
        c.execute("""INSERT INTO delivery_progress VALUES (?,?,?,?,?,?) ON CONFLICT(message_id, recipient_id) DO UPDATE SET
            phase=excluded.phase, summary=excluded.summary, bullets=excluded.bullets, updated_at=excluded.updated_at""",
                  (mid, actor['id'], phase, summary, dumps(bullets) if bullets is not None else None, now))
        throttle_key = (mid, actor['id'])
        last_emit = self._progress_emit_at.get(throttle_key, 0.0)
        if prev is None or prev['phase'] != phase or (now - last_emit) >= 2.0:
          self.events.append(c, 'message_progress', id=mid, conversation_id=m['conversation_id'],
                             recipient_id=actor['id'], phase=phase)
          self._progress_emit_at[throttle_key] = now
          emit = True
      else:
        if m['recipient_id'] != actor['id']:
          raise ApiError(403, 'not_recipient', 'only the recipient can update progress')
        prev = c.execute('SELECT phase FROM message_progress WHERE message_id=?', (mid,)).fetchone()
        c.execute("""INSERT INTO message_progress VALUES (?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET
            phase=excluded.phase, summary=excluded.summary, bullets=excluded.bullets, updated_at=excluded.updated_at""",
                  (mid, phase, summary, dumps(bullets) if bullets is not None else None, now))
        last_emit = self._progress_emit_at.get(mid, 0.0)
        if prev is None or prev['phase'] != phase or (now - last_emit) >= 2.0:
          self.events.append(c, 'message_progress', id=mid, conversation_id=m['conversation_id'], phase=phase)
          self._progress_emit_at[mid] = now
          emit = True
    if emit:
      self.events.notify()
    return {'ok': True, 'progress': {'phase': phase, 'summary': summary, 'bullets': bullets,
                                     'updated_at': now, 'stale': False}}

  def pin_conversation(self, cid, pinned):
    with self.db.tx() as c:
      row = c.execute('SELECT pinned, pinned_at FROM conversations WHERE id=?', (cid,)).fetchone()
      if row is None:
        raise ApiError(404, 'no_conversation', 'unknown conversation')
      at = row['pinned_at']
      if bool(row['pinned']) != pinned:
        at = self.now() if pinned else None
        c.execute('UPDATE conversations SET pinned=?, pinned_at=? WHERE id=?', (int(pinned), at, cid))
        self.events.append(c, 'conversation', id=cid, conversation_id=cid, pinned=pinned)
    self.events.notify()
    return {'pinned': pinned, 'pinned_at': at}

  def mark_read(self, viewer, cid, mid, admin=False):
    with self.db.tx() as c:
      if not c.execute('SELECT 1 FROM conversations WHERE id=?', (cid,)).fetchone():
        raise ApiError(404, 'no_conversation', 'unknown conversation')
      if not admin and not self._can_chat(c, cid, viewer):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      if mid is None:
        mid = c.execute('SELECT COALESCE(MAX(id),0) FROM messages WHERE conversation_id=?', (cid,)).fetchone()[0]
      elif type(mid) is not int or not 0 <= mid < 2**63 or (mid and not c.execute(
          'SELECT 1 FROM messages WHERE conversation_id=? AND id=?', (cid, mid)).fetchone()):
        raise ApiError(422, 'bad_read_cursor', 'expected a message ID from this conversation')
      key = (viewer['id'], cid)
      previous = c.execute('SELECT last_read_message_id FROM conversation_reads WHERE principal_id=? AND conversation_id=?',
                           key).fetchone()
      if previous is None or previous[0] < mid:
        c.execute("""INSERT INTO conversation_reads VALUES (?,?,?,?) ON CONFLICT(principal_id,conversation_id)
            DO UPDATE SET last_read_message_id=excluded.last_read_message_id, updated_at=excluded.updated_at""",
                  (*key, mid, self.now()))
        self.events.append(c, 'conversation', id=cid, conversation_id=cid, principal_id=viewer['id'])
      else:
        mid = previous[0]
    self.events.notify()
    return {'conversation_id': cid, 'last_read_message_id': mid}

  # --- reactions -----------------------------------------------------------

  def react(self, reactor, message_id, emoji, add=True):
    e = valid_emoji(emoji)
    if not e:
      raise ApiError(422, 'bad_emoji', 'emoji must be 1 to 32 bytes with no spaces or controls')
    with self.db.tx() as c:
      m = c.execute('SELECT * FROM messages WHERE id=?', (message_id,)).fetchone()
      if not m:
        raise ApiError(404, 'no_message', 'unknown message')
      conv = c.execute('SELECT * FROM conversations WHERE id=?', (m['conversation_id'],)).fetchone()
      if not self._can_chat(c, conv['id'], reactor):
        if reactor['kind'] == 'owner' and conv['kind'] == 'agent_agent':
          raise ApiError(403, 'read_only', 'agent-to-agent conversations are read-only for the owner')
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      if add:
        c.execute('INSERT OR IGNORE INTO reactions(message_id, reactor_id, emoji, created_at) '
                  'VALUES (?, ?, ?, ?)', (message_id, reactor['id'], e, self.now()))
      else:
        c.execute('DELETE FROM reactions WHERE message_id=? AND reactor_id=? AND emoji=?',
                  (message_id, reactor['id'], e))
      self.events.append(c, 'reaction', message_id=message_id, conversation_id=conv['id'])
    self.events.notify()
    return {'ok': True, 'reactions': self._reactions(message_id)}

  # --- read views ----------------------------------------------------------

  def _reactions(self, message_id, c=None):
    q = ('SELECT r.emoji, r.reactor_id, p.display_name FROM reactions r JOIN principals p '
         'ON p.id = r.reactor_id WHERE r.message_id=? ORDER BY r.created_at, r.reactor_id, r.emoji')
    rows = (c.execute(q, (message_id,)).fetchall() if c else self.db.all(q, (message_id,)))
    return [{'emoji': r['emoji'], 'by': r['reactor_id'], 'by_name': r['display_name']} for r in rows]

  def _batched(self, q, keys, head=(), tail=(), c=None):
    """Run q, which holds one {marks} IN-list placeholder, over keys in chunks.

    head and tail are parameters bound before and after the IN list.
    """
    keys = list(dict.fromkeys(keys))
    out = []
    for i in range(0, len(keys), VIEW_BATCH):
      chunk = keys[i:i + VIEW_BATCH]
      sql = q.format(marks=','.join('?' * len(chunk)))
      args = (*head, *chunk, *tail)
      out.extend(c.execute(sql, args).fetchall() if c else self.db.all(sql, args))
    return out

  def message_view(self, mid, c=None):
    views = self.message_views([mid], c=c)
    return views[0] if views else None

  def message_views(self, ids, c=None):
    """Views for a page of messages with a fixed number of batched queries.

    Every per-message part (deliveries, attachments, reactions, progress and the
    reply quote) is loaded with one IN (...) query per part instead of one query
    per message, so a 200-message page costs about ten queries, not a thousand.
    """
    ids = list(dict.fromkeys(int(i) for i in ids))
    if not ids:
      return []

    def batched(q, keys):
      return self._batched(q, keys, c=c)

    rows = {r['id']: r for r in batched(
      'SELECT m.*, s.display_name AS sender_name, s.handle AS sender_handle, '
      's.kind AS sender_kind, r.display_name AS recipient_name, r.handle AS recipient_handle, '
      's.avatar AS sender_avatar, r.avatar AS recipient_avatar, s.role AS sender_role, r.role AS recipient_role, '
      'r.kind AS recipient_kind, cv.kind AS conversation_kind, cv.project_id AS project_id, '
      'cv.task_id AS task_id, '
      "CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name ELSE NULL END AS conversation_title "
      'FROM messages m '
      'JOIN principals s ON s.id = m.sender_id JOIN principals r ON r.id = m.recipient_id '
      'JOIN conversations cv ON cv.id = m.conversation_id '
      'LEFT JOIN projects pr ON pr.id = cv.project_id '
      'LEFT JOIN tasks tk ON tk.id = cv.task_id WHERE m.id IN ({marks})', ids)}
    found = [i for i in ids if i in rows]
    if not found:
      return []
    delivs = {}
    for d in batched(
        'SELECT md.message_id, md.id, md.recipient_id, md.mode, md.state, md.state_reason, md.attempts, '
        'md.retry, md.delivered_at, md.failed_at, md.cancelled_at, p.handle, p.display_name, '
        'p.role, p.avatar FROM message_deliveries md JOIN principals p ON p.id=md.recipient_id '
        'WHERE md.message_id IN ({marks}) ORDER BY md.message_id, md.id', found):
      delivs.setdefault(d['message_id'], []).append(d)
    atts = {}
    for a in batched(
        'SELECT ma.message_id AS view_message_id, a.* FROM message_attachments ma '
        'JOIN attachments a ON ma.attachment_id=a.id WHERE ma.message_id IN ({marks}) '
        'ORDER BY ma.message_id, ma.position, ma.attachment_id', found):
      atts.setdefault(a['view_message_id'], []).append(attachment_view(a))
    reacts = {}
    for r in batched(
        'SELECT r.message_id, r.emoji, r.reactor_id, p.display_name FROM reactions r '
        'JOIN principals p ON p.id = r.reactor_id WHERE r.message_id IN ({marks}) '
        'ORDER BY r.message_id, r.created_at, r.reactor_id, r.emoji', found):
      reacts.setdefault(r['message_id'], []).append(
        {'emoji': r['emoji'], 'by': r['reactor_id'], 'by_name': r['display_name']})
    # i. Reply quotes: one query for the quoted rows, one for image counts of empty bodies.
    reply_ids = [rows[i]['reply_to_id'] for i in found if rows[i]['reply_to_id']]
    quoted = {o['id']: o for o in batched(
      'SELECT m.id, m.conversation_id, m.body, p.display_name FROM messages m JOIN principals p '
      'ON p.id = m.sender_id WHERE m.id IN ({marks})', reply_ids)} if reply_ids else {}
    empty = [o['id'] for o in quoted.values() if not o['body'].strip()]
    image_counts = {r['message_id']: r['n'] for r in batched(
      'SELECT message_id, COUNT(*) AS n FROM message_attachments WHERE message_id IN ({marks}) '
      'GROUP BY message_id', empty)} if empty else {}
    progress = self._progress_views(found, rows, batched)
    positions = self._queue_positions(
      [rows[mid] for mid in found if rows[mid]['state'] == 'waiting' and not delivs.get(mid)], c=c)
    out = []
    for mid in found:
      m = rows[mid]
      dl = delivs.get(mid, [])
      reply_to = None
      o = quoted.get(m['reply_to_id']) if m['reply_to_id'] else None
      if o and o['conversation_id'] == m['conversation_id']:
        reply_to = {'id': o['id'], 'sender_name': o['display_name'],
                    'excerpt': self.excerpt(o, 160, count=image_counts.get(o['id'], 0))}
      out.append({
        'id': m['id'], 'conversation_id': m['conversation_id'],
        'conversation_kind': m['conversation_kind'],
        'conversation_title': m['conversation_title'],
        'project_id': m['project_id'], 'task_id': m['task_id'],
        'progress': progress.get(mid),
        'sender': {'id': m['sender_id'], 'display_name': m['sender_name'],
                   'handle': m['sender_handle'], 'kind': m['sender_kind'], 'role': m['sender_role'], 'avatar': loads(m['sender_avatar'])},
        'recipient': {'id': m['recipient_id'], 'display_name': m['recipient_name'],
                      'handle': m['recipient_handle'], 'kind': m['recipient_kind'], 'role': m['recipient_role'], 'avatar': loads(m['recipient_avatar'])},
        'mentions': loads(m['mentions'], []),
        'deliveries': [{'id': d['id'], 'recipient_id': d['recipient_id'], 'handle': d['handle'],
                        'display_name': d['display_name'], 'role': d['role'], 'avatar': loads(d['avatar']),
                        'mode': d['mode'], 'state': d['state'], 'state_reason': d['state_reason'],
                        'attempts': d['attempts'], 'retry': bool(d['retry']),
                        'delivered_at': d['delivered_at'], 'failed_at': d['failed_at'],
                        'cancelled_at': d['cancelled_at']} for d in dl],
        'attachments': atts.get(mid, []),
        'body': m['body'], 'reply_to': reply_to, 'mode': m['mode'], 'state': m['state'],
        'state_reason': m['state_reason'], 'attempts': m['attempts'], 'retry': bool(m['retry']),
        'client_sent_at': m['client_sent_at'], 'created_at': m['created_at'],
        'delivered_at': m['delivered_at'], 'failed_at': m['failed_at'],
        'cancelled_at': m['cancelled_at'], 'reactions': reacts.get(mid, []),
        'queue_position': positions.get(mid) if (m['state'] == 'waiting' and not dl) else None,
      })
    return out

  def _queue_positions(self, msgs, c=None):
    """1-based queue position of waiting messages, in claim order (priority, age, id).

    One message uses the indexed COUNT; a page ranks each recipient's queue in
    SQL and returns only the requested rows, so no backlog is read into Python.
    """
    if not msgs:
      return {}
    if len(msgs) == 1:
      m = msgs[0]
      q = ("SELECT COUNT(*) FROM messages WHERE recipient_id=? AND state='waiting' AND "
           '(priority > ? OR (priority = ? AND (created_at < ? OR (created_at = ? AND id < ?))))')
      args = (m['recipient_id'], m['priority'], m['priority'], m['created_at'], m['created_at'], m['id'])
      row = c.execute(q, args).fetchone() if c else self.db.one(q, args)
      return {m['id']: int(row[0]) + 1}
    recipients = sorted({m['recipient_id'] for m in msgs})
    marks = ','.join('?' * len(recipients))
    rows = self._batched(
      'SELECT id, pos FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY recipient_id '
      'ORDER BY priority DESC, created_at, id) AS pos FROM messages '
      f"WHERE recipient_id IN ({marks}) AND state='waiting') WHERE id IN ({{marks}})",
      [m['id'] for m in msgs], head=recipients, c=c)
    return {r['id']: int(r['pos']) for r in rows}

  def close_stopped_progress(self, c, pid, before, now):
    """Close this agent's thinking/working progress from a turn that ended before `before`.

    Called when a check-in reports an explicit stop, so a later job cannot revive
    work the agent already stopped. input_required rows stay open (a question the
    agent waits on), and any later explicit progress update reopens a row.
    """
    rows = c.execute("""
      SELECT mp.message_id, m.conversation_id FROM message_progress mp
      JOIN messages m ON m.id = mp.message_id
      WHERE m.recipient_id=? AND mp.phase IN ('thinking', 'working') AND mp.updated_at < ?
        AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
    """, (pid, before)).fetchall()
    for r in rows:
      c.execute("UPDATE message_progress SET phase='done', updated_at=? WHERE message_id=?", (now, r['message_id']))
      self.events.append(c, 'message_progress', id=r['message_id'],
                         conversation_id=r['conversation_id'], phase='done')
    drows = c.execute("""
      SELECT dp.message_id, m.conversation_id FROM delivery_progress dp
      JOIN messages m ON m.id = dp.message_id
      WHERE dp.recipient_id=? AND dp.phase IN ('thinking', 'working') AND dp.updated_at < ?
    """, (pid, before)).fetchall()
    for r in drows:
      c.execute("UPDATE delivery_progress SET phase='done', updated_at=? WHERE message_id=? AND recipient_id=?",
                (now, r['message_id'], pid))
      self.events.append(c, 'message_progress', id=r['message_id'],
                         conversation_id=r['conversation_id'], recipient_id=pid, phase='done')
    return len(rows) + len(drows)

  def _progress_views(self, ids, rows, batched):
    """Active progress per message: the message row, else the freshest delivery row.

    A view is stale when max(progress.updated_at, the owner's last_activity_at)
    is older than progress_stale_sec, so an agent that keeps working without
    re-posting progress (tool calls, transcript writes) does not read as stale.
    """
    # i. Gather every active candidate (the message row, or each recipient's delivery row),
    #    drop rows left over from a turn the owner has since ended, then pick per message:
    #    the message row, else the newest remaining delivery row.
    candidates = {}
    for r in batched("SELECT message_id, phase, summary, bullets, updated_at FROM message_progress "
                     "WHERE message_id IN ({marks}) AND phase!='done'", ids):
      candidates.setdefault(r['message_id'], []).append((0, r, rows[r['message_id']]['recipient_id']))
    rest = [i for i in ids if i not in candidates]
    if rest:
      for r in batched("SELECT message_id, recipient_id, phase, summary, bullets, updated_at FROM delivery_progress "
                       "WHERE message_id IN ({marks}) AND phase!='done'", rest):
        candidates.setdefault(r['message_id'], []).append((1, r, r['recipient_id']))
    if not candidates:
      return {}
    owners = list({owner for cands in candidates.values() for _k, _r, owner in cands})
    presence = {r['principal_id']: r for r in batched(
      'SELECT principal_id, status, activity_state, activity_since, last_activity_at FROM presence '
      'WHERE principal_id IN ({marks})', owners)}
    now = self.now()
    stale_sec = self.settings.progress_stale_sec

    def eligible(r, owner):
      pr = presence.get(owner)
      return pr is None or not progress_left_over(
        r['phase'], r['updated_at'], loads(pr['status'], {}).get('busy'),
        pr['activity_state'], pr['activity_since'], now, stale_sec)

    out = {}
    for mid, cands in candidates.items():
      keep = [(kind, r, owner) for kind, r, owner in cands if eligible(r, owner)]
      if not keep:
        continue
      _kind, r, owner = min(keep, key=lambda k: (k[0], -k[1]['updated_at'], k[2]))
      pr = presence.get(owner)
      ref = r['updated_at']
      act = pr['last_activity_at'] if pr is not None else None
      if isinstance(act, (int, float)) and act > ref:
        ref = act
      out[mid] = {'phase': r['phase'], 'summary': r['summary'], 'bullets': loads(r['bullets']),
                  'updated_at': r['updated_at'], 'stale': bool(now - ref > stale_sec)}
    return out

  def conversations_for(self, viewer, include_all=False):
    """Admin sees every conversation (agent-to-agent read-only); agents see their own."""
    title_expr = ("CASE WHEN cv.kind='task' THEN tk.title "
                  "WHEN cv.kind='project' THEN pr.name ELSE NULL END AS title")
    joins = 'LEFT JOIN projects pr ON pr.id = cv.project_id LEFT JOIN tasks tk ON tk.id = cv.task_id'
    if viewer['kind'] == 'guest':
      rows = self.db.all(f'SELECT cv.*, {title_expr} FROM conversations cv {joins} '
                         f'WHERE cv.id IN (SELECT id FROM ({GUEST_CHATS})) ORDER BY cv.id', (viewer['id'],))
    elif include_all:
      rows = self.db.all(f'SELECT cv.*, {title_expr} FROM conversations cv {joins} ORDER BY cv.id')
    else:
      rows = self.db.all(
        f'SELECT cv.*, {title_expr} FROM conversations cv {joins} '
        'JOIN conversation_members cm ON cm.conversation_id = cv.id WHERE cm.principal_id=? ORDER BY cv.id',
        (viewer['id'],),
      )
    conv_ids = [cv['id'] for cv in rows]
    open_questions = self.open_question_counts(viewer)
    members = {}
    for m in self._batched(
        'SELECT cm.conversation_id, p.id, p.display_name, p.handle, p.kind, p.status, p.role, p.avatar FROM '
        'conversation_members cm JOIN principals p ON p.id = cm.principal_id '
        'WHERE cm.conversation_id IN ({marks}) ORDER BY cm.conversation_id, p.kind DESC, p.display_name, p.id',
        conv_ids):
      members.setdefault(m['conversation_id'], []).append(m)
    # i. Both lookups start from the requested conversations and seek ix_messages_conv
    #    (conversation_id, id) per conversation, so read history is never scanned.
    with self.db.lock:
      lasts = {r['conversation_id']: r for r in self._batched(
        'SELECT m.conversation_id, m.id, m.body, m.created_at, m.sender_id, m.mentions FROM messages m WHERE m.id IN ('
        'SELECT (SELECT x.id FROM messages x WHERE x.conversation_id = cv.id ORDER BY x.id DESC LIMIT 1) '
        'FROM conversations cv WHERE cv.id IN ({marks}))', conv_ids)}
      empty = [r['id'] for r in lasts.values() if not r['body'].strip()]
      image_counts = {r['message_id']: r['n'] for r in self._batched(
        'SELECT message_id, COUNT(*) AS n FROM message_attachments WHERE message_id IN ({marks}) '
        'GROUP BY message_id', empty)} if empty else {}
      # Keep both badges on the same read cursor if another client reads or posts concurrently.
      reads = {r['conversation_id']: r for r in self._batched(
        'SELECT cv.id AS conversation_id, COALESCE(r.last_read_message_id, 0) AS cursor, '
        '(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = cv.id '
        'AND m.id > COALESCE(r.last_read_message_id, 0) AND m.sender_id != ?) AS unread '
        'FROM conversations cv LEFT JOIN conversation_reads r '
        'ON r.conversation_id = cv.id AND r.principal_id = ? WHERE cv.id IN ({marks})',
        conv_ids, head=(viewer['id'], viewer['id']))}
      mentions = {}
      if viewer['kind'] == 'owner':
        group_ids = [cv['id'] for cv in rows if cv['kind'] in ('project', 'task')]
        # The normalized handle alphabet excludes quotes. Match a whole stored JSON entry.
        mentions = {r['conversation_id']: r for r in self._batched(
          'SELECT cv.id AS conversation_id, COUNT(*) AS n, MIN(m.id) AS first_id FROM conversations cv '
          'LEFT JOIN conversation_reads r ON r.conversation_id=cv.id AND r.principal_id=? '
          'JOIN messages m ON m.conversation_id=cv.id AND m.id>COALESCE(r.last_read_message_id, 0) '
          "JOIN principals p ON p.id=m.sender_id AND p.kind IN ('agent','guest') WHERE cv.id IN ({marks}) "
          'AND instr(m.mentions, ?) > 0 GROUP BY cv.id',
          group_ids, head=(viewer['id'],), tail=(dumps('owner'),))}
    out = []
    for cv in rows:
      mem = members.get(cv['id'], [])
      last = lasts.get(cv['id'])
      member_ids = [m['id'] for m in mem]
      rd = reads.get(cv['id'])
      mention = mentions.get(cv['id'])
      mid = rd['cursor'] if rd else 0
      out.append({
        'id': cv['id'], 'kind': cv['kind'], 'title': cv['title'],
        'project_id': cv['project_id'], 'task_id': cv['task_id'],
        'pinned': bool(cv['pinned']), 'pinned_at': cv['pinned_at'],
        'unread_count': rd['unread'] if rd else 0, 'last_read_message_id': mid,
        'unread_mention_count': mention['n'] if mention else 0,
        'first_unread_mention_id': mention['first_id'] if mention else None,
        'open_questions': open_questions.get(cv['id'], 0),
        'members': [{'id': m['id'], 'display_name': m['display_name'], 'handle': m['handle'],
                     'kind': m['kind'], 'status': m['status'], 'role': m['role'],
                     'avatar': loads(m['avatar'])} for m in mem],
        'read_only': viewer['kind'] != 'guest' and viewer['id'] not in member_ids,
        'last': ({'id': last['id'], 'excerpt': self.excerpt(last, 120, count=image_counts.get(last['id'], 0)),
                  'created_at': last['created_at'], 'sender_id': last['sender_id'],
                  'mentions_owner': 'owner' in loads(last['mentions'], [])} if last else None),
      })
    out.sort(key=lambda x: (not x['pinned'], -(x['pinned_at'] or 0) if x['pinned'] else
                            -(x['last']['created_at'] if x['last'] else 0), -x['id']))
    return out

  def conversation_messages(self, viewer, conv_id, after=0, before=None, around=None,
                            limit=200, include_all=False):
    conv = self.db.one(
      "SELECT cv.*, CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name "
      'ELSE NULL END AS title FROM conversations cv '
      'LEFT JOIN projects pr ON pr.id = cv.project_id '
      'LEFT JOIN tasks tk ON tk.id = cv.task_id WHERE cv.id=?',
      (conv_id,),
    )
    if not conv:
      raise ApiError(404, 'no_conversation', 'unknown conversation')
    with self.db.lock:
      member = self._can_chat(self.db.conn, conv_id, viewer)
    if not member and not include_all:
      raise ApiError(403, 'not_member', 'you are not in this conversation')
    lim = max(1, min(int(limit or 200), 500))
    total_count = int(self.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (conv_id,))[0])
    after_id = int(after or 0)
    if around is not None:
      mid = int(around)
      if not self.db.one('SELECT 1 FROM messages WHERE conversation_id=? AND id=?', (conv_id, mid)):
        raise ApiError(404, 'no_message', 'unknown message')
      half = max(0, (lim - 1) // 2)
      older = list(reversed(self.db.all(
        'SELECT id FROM messages WHERE conversation_id=? AND id < ? ORDER BY id DESC LIMIT ?',
        (conv_id, mid, half),
      )))
      newer = self.db.all(
        'SELECT id FROM messages WHERE conversation_id=? AND id >= ? ORDER BY id ASC LIMIT ?',
        (conv_id, mid, lim - len(older)),
      )
      ids = older + newer
    elif before is not None:
      ids = list(reversed(self.db.all(
        'SELECT id FROM messages WHERE conversation_id=? AND id < ? ORDER BY id DESC LIMIT ?',
        (conv_id, int(before), lim),
      )))
    elif after_id > 0:
      ids = self.db.all(
        'SELECT id FROM messages WHERE conversation_id=? AND id > ? ORDER BY id ASC LIMIT ?',
        (conv_id, after_id, lim),
      )
    else:
      ids = list(reversed(self.db.all(
        'SELECT id FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?',
        (conv_id, lim),
      )))
    oldest_id = ids[0]['id'] if ids else None
    newest_id = ids[-1]['id'] if ids else None
    has_more_before = bool(oldest_id and self.db.one(
      'SELECT 1 FROM messages WHERE conversation_id=? AND id < ? LIMIT 1', (conv_id, oldest_id)))
    has_more_after = bool(newest_id and self.db.one(
      'SELECT 1 FROM messages WHERE conversation_id=? AND id > ? LIMIT 1', (conv_id, newest_id)))
    return {'conversation_id': conv_id, 'kind': conv['kind'], 'title': conv['title'],
            'project_id': conv['project_id'], 'task_id': conv['task_id'],
            'read_only': not member,
            'has_more_before': has_more_before, 'has_more_after': has_more_after,
            'oldest_id': oldest_id, 'newest_id': newest_id, 'total_count': total_count,
            'messages': self.question_page(self.message_views([r['id'] for r in ids]), conv_id)}

  def search_messages(self, viewer, query, conversation_id=None, limit=30, include_all=False, before=None):
    q = str(query or '').strip()[:200]
    if not q:
      return {'query': '', 'results': [], 'next_before': None}
    lim = max(1, min(int(limit or 30), 100))
    where = []
    args = []
    if conversation_id is not None:
      cid = int(conversation_id)
      conv = self.db.one('SELECT id FROM conversations WHERE id=?', (cid,))
      if not conv:
        raise ApiError(404, 'no_conversation', 'unknown conversation')
      with self.db.lock:
        if not include_all and not self._can_chat(self.db.conn, cid, viewer):
          raise ApiError(403, 'not_member', 'you are not in this conversation')
      where.append('m.conversation_id = ?')
      args.append(cid)
    elif viewer['kind'] == 'guest':
      where.append('m.conversation_id IN (SELECT id FROM (' + GUEST_CHATS + '))')
      args.append(viewer['id'])
    elif not include_all:
      where.append('EXISTS (SELECT 1 FROM conversation_members cm '
                   'WHERE cm.conversation_id=m.conversation_id AND cm.principal_id=?)')
      args.append(viewer['id'])

    if before is not None:          # Task #72: page older matches, newest first, by message id
      where.append('m.id < ?')
      args.append(int(before))

    escaped = q.lower().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    like_pat = f'%{escaped}%'
    id_hit = re.fullmatch(r'#?(\d{1,9})', q)
    if id_hit:
      where.append("(LOWER(m.body) LIKE ? ESCAPE '\\' OR m.id = ?)")
      args.extend((like_pat, int(id_hit.group(1))))
    else:
      where.append("LOWER(m.body) LIKE ? ESCAPE '\\'")
      args.append(like_pat)

    sql = (
      'SELECT m.id, m.conversation_id, m.sender_id, m.body, m.created_at, '
      's.display_name AS sender_name, s.handle AS sender_handle, s.kind AS sender_kind, '
      'cv.kind AS conversation_kind, '
      "CASE WHEN cv.kind='task' THEN tk.title WHEN cv.kind='project' THEN pr.name ELSE NULL END AS conversation_title "
      'FROM messages m '
      'JOIN principals s ON s.id = m.sender_id '
      'JOIN conversations cv ON cv.id = m.conversation_id '
      'LEFT JOIN projects pr ON pr.id = cv.project_id '
      'LEFT JOIN tasks tk ON tk.id = cv.task_id '
      f"WHERE {' AND '.join(where)} ORDER BY m.id DESC LIMIT ?"
    )
    rows = self.db.all(sql, (*args, lim))
    ql = q.lower()
    results = []
    for r in rows:
      flat = re.sub(r'\s+', ' ', r['body'] or '').strip()
      pos = flat.lower().find(ql)
      if pos != -1:
        start = max(0, pos - 50)
        end = min(len(flat), pos + len(q) + 90)
        snip = ('...' if start > 0 else '') + flat[start:end] + ('...' if end < len(flat) else '')
      else:
        snip = self.excerpt(r, 140)
      results.append({
        'id': r['id'],
        'conversation_id': r['conversation_id'],
        'conversation_kind': r['conversation_kind'],
        'conversation_title': r['conversation_title'],
        'sender': {'id': r['sender_id'], 'display_name': r['sender_name'],
                   'handle': r['sender_handle'], 'kind': r['sender_kind']},
        'snippet': snip,
        'excerpt': self.excerpt(r, 120),
        'created_at': r['created_at'],
      })
    more = len(rows) == lim
    return {'query': q, 'results': results, 'next_before': results[-1]['id'] if more and results else None}

  def message_location(self, viewer, mid, include_all=False):
    m = self.db.one('SELECT id, conversation_id FROM messages WHERE id=?', (int(mid),))
    if not m:
      raise ApiError(404, 'no_message', 'unknown message')
    with self.db.lock:
      if not include_all and not self._can_chat(self.db.conn, m['conversation_id'], viewer):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
    return {'message_id': m['id'], 'conversation_id': m['conversation_id']}

  def history_with(self, agent, handle, limit=20):
    with self.db.tx() as c:
      other = self.resolve_recipient(c, handle) if handle != 'owner' else c.execute(
        "SELECT * FROM principals WHERE kind='owner'").fetchone()
      key = f'{min(agent["id"], other["id"])}:{max(agent["id"], other["id"])}'
      conv = c.execute('SELECT id FROM conversations WHERE dm_pair_key=?', (key,)).fetchone()
    if not conv:
      return {'conversation_id': None, 'messages': []}
    rows = self.db.all('SELECT id FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?',
                       (conv['id'], min(int(limit), 200)))
    return {'conversation_id': conv['id'],
            'messages': self.message_views([r['id'] for r in reversed(rows)])}

  # --- delivery queue ------------------------------------------------------

  def _set_state(self, c, mid, state, reason, now):
    if state == 'delivered':
      c.execute("UPDATE messages SET state='delivered', state_reason=?, delivered_at=?, "
                'lease_id=NULL, lease_until=NULL WHERE id=?', (reason, now, mid))
    elif state == 'failed':
      c.execute("UPDATE messages SET state='failed', state_reason=?, failed_at=?, lease_id=NULL, "
                'lease_until=NULL WHERE id=?', (reason, now, mid))
    else:
      c.execute('UPDATE messages SET state=?, state_reason=?, lease_id=NULL, lease_until=NULL '
                'WHERE id=?', (state, reason, mid))
    m = c.execute('SELECT conversation_id FROM messages WHERE id=?', (mid,)).fetchone()
    self.events.append(c, 'message_state', id=mid, state=state, reason=reason,
                       conversation_id=m['conversation_id'] if m else None)
    if state == 'cancelled':
      self._questions_touch(c, message_id=mid)

  def _sync_group_message_state(self, c, mid, now):
    rows = c.execute('SELECT state FROM message_deliveries WHERE message_id=?', (mid,)).fetchall()
    if not rows:
      return
    states = [r['state'] for r in rows]
    if 'waiting' in states:
      new_state, reason = 'waiting', None
    elif 'unconfirmed' in states:
      new_state, reason = 'unconfirmed', 'one or more deliveries unconfirmed'
    elif all(s == 'cancelled' for s in states):
      new_state, reason = 'cancelled', 'cancelled'
    elif 'delivered' in states:
      new_state, reason = 'delivered', None
    else:
      new_state, reason = 'failed', 'all deliveries failed'
    cur = c.execute('SELECT state, state_reason, conversation_id FROM messages WHERE id=?', (mid,)).fetchone()
    if not cur:
      return
    if cur['state'] != new_state or cur['state_reason'] != reason:
      if new_state == 'delivered':
        c.execute("UPDATE messages SET state='delivered', state_reason=NULL, delivered_at=COALESCE(delivered_at, ?) WHERE id=?",
                  (now, mid))
      elif new_state == 'failed':
        c.execute("UPDATE messages SET state='failed', state_reason=?, failed_at=COALESCE(failed_at, ?) WHERE id=?",
                  (reason, now, mid))
      elif new_state == 'cancelled':
        c.execute("UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=COALESCE(cancelled_at, ?) WHERE id=?",
                  (reason, now, mid))
      else:
        c.execute('UPDATE messages SET state=?, state_reason=? WHERE id=?', (new_state, reason, mid))
    self.events.append(c, 'message_state', id=mid, state=new_state, reason=reason,
                       conversation_id=cur['conversation_id'])
    if new_state == 'cancelled':
      self._questions_touch(c, message_id=mid)

  def _try_claim_batch(self, agent, limit=1, coalesce_conv=False):
    now = self.now()
    s = self.settings
    items = []
    head_conv_id = None
    with self.db.tx() as c:
      while len(items) < limit:
        order = ('priority DESC, (CASE WHEN conversation_id=? THEN 0 ELSE 1 END), created_at, msg_id'
                 if (coalesce_conv and head_conv_id is not None) else 'priority DESC, created_at, msg_id')
        params = [agent['id'], now, agent['id'], now]
        if coalesce_conv and head_conv_id is not None:
          params.append(head_conv_id)
        cand = c.execute(
          f"""SELECT is_deliv, msg_id, deliv_id, conversation_id, priority, created_at, attempts FROM (
                SELECT 0 AS is_deliv, m.id AS msg_id, NULL AS deliv_id, m.conversation_id,
                       m.priority, m.created_at, m.attempts
                FROM messages m
                WHERE m.recipient_id=? AND m.state='waiting' AND (m.lease_until IS NULL OR m.lease_until < ?)
                  AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)
                UNION ALL
                SELECT 1 AS is_deliv, md.message_id AS msg_id, md.id AS deliv_id, m.conversation_id,
                       md.priority, md.created_at, md.attempts
                FROM message_deliveries md
                JOIN messages m ON m.id=md.message_id
                WHERE md.recipient_id=? AND md.state='waiting' AND (md.lease_until IS NULL OR md.lease_until < ?)
              ) ORDER BY {order} LIMIT 1""",
          tuple(params),
        ).fetchone()
        if not cand:
          break
        if cand['attempts'] >= s.max_attempts:
          if cand['is_deliv']:
            c.execute("UPDATE message_deliveries SET state='failed', state_reason='delivery attempts exhausted', "
                      'failed_at=?, lease_id=NULL, lease_until=NULL WHERE id=?', (now, cand['deliv_id']))
            self._sync_group_message_state(c, cand['msg_id'], now)
          else:
            self._set_state(c, cand['msg_id'], 'failed', 'delivery attempts exhausted', now)
          continue
        if head_conv_id is None:
          head_conv_id = cand['conversation_id']
        lease_id = 'ls_' + secrets.token_urlsafe(18)
        until = now + s.lease_sec
        if cand['is_deliv']:
          c.execute('UPDATE message_deliveries SET lease_id=?, lease_until=?, attempts=attempts+1 WHERE id=?',
                    (lease_id, until, cand['deliv_id']))
          c.execute('INSERT INTO delivery_attempts(message_id, lease_id, claimed_at, lease_until, recipient_id, delivery_id) '
                    'VALUES (?, ?, ?, ?, ?, ?)',
                    (cand['msg_id'], lease_id, now, until, agent['id'], cand['deliv_id']))
        else:
          c.execute('UPDATE messages SET lease_id=?, lease_until=?, attempts=attempts+1 WHERE id=?',
                    (lease_id, until, cand['msg_id']))
          c.execute('INSERT INTO delivery_attempts(message_id, lease_id, claimed_at, lease_until, recipient_id) '
                    'VALUES (?, ?, ?, ?, ?)', (cand['msg_id'], lease_id, now, until, agent['id']))
        view = self.message_view(cand['msg_id'], c=c)
        if view['sender']['kind'] == 'guest':
          view['sender_badge'] = 'Guest'
          view['guest_scope'] = ('Share general information for this group only. '
                                 'Ask the Owner before edits or sharing private information.')
        items.append({'lease_id': lease_id, 'lease_until': until, 'attempt': cand['attempts'] + 1,
                      'message': view})
      rem = 0
      if items and limit > 1:
        rem = c.execute(
          """SELECT
               (SELECT COUNT(*) FROM messages m
                WHERE m.recipient_id=? AND m.state='waiting' AND (m.lease_until IS NULL OR m.lease_until < ?)
                  AND m.attempts < ?
                  AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)) +
               (SELECT COUNT(*) FROM message_deliveries md
                WHERE md.recipient_id=? AND md.state='waiting' AND (md.lease_until IS NULL OR md.lease_until < ?)
                  AND md.attempts < ?)""",
          (agent['id'], now, s.max_attempts, agent['id'], now, s.max_attempts),
        ).fetchone()[0]
    return items, int(rem)

  def _try_claim(self, agent):
    items, _ = self._try_claim_batch(agent, limit=1)
    return items[0] if items else None

  def claim(self, agent, wait=25.0, limit=1, coalesce_conv=False):
    """Long-poll for deliverable message(s); limit=1 preserves the single-item response shape."""
    if type(limit) is not int or not (1 <= limit <= 10):
      raise ApiError(422, 'bad_limit', 'limit must be an integer between 1 and 10')
    deadline = time.monotonic() + max(0.0, min(float(wait), 55.0))
    self.note_claim_enter(agent['id'])
    try:
      while True:
        self.note_claim_touch(agent['id'])
        p = self.principal_for_id_active(agent['id'])
        if not p:
          raise ApiError(401, 'revoked', 'credential is no longer valid')
        if p['hold_since'] is not None:
          if limit > 1:
            return {'items': [], 'remaining_waiting': 0, 'reason': 'held', 'retry_after_ms': 5000}
          return {'lease_id': None, 'message': None, 'reason': 'held', 'retry_after_ms': 5000}
        items, rem = self._try_claim_batch(agent, limit=limit, coalesce_conv=bool(coalesce_conv))
        if items:
          self.events.notify()
          if limit > 1:
            return {'items': items, 'remaining_waiting': rem}
          return items[0]
        left = deadline - time.monotonic()
        if left <= 0:
          if limit > 1:
            return {'items': [], 'remaining_waiting': 0, 'reason': 'empty'}
          return {'lease_id': None, 'message': None, 'reason': 'empty'}
        with self.delivery_cv:
          self.delivery_cv.wait(min(left, 5.0))
    finally:
      self.note_claim_exit(agent['id'])

  def principal_for_id_active(self, pid):
    return self.db.one("SELECT * FROM principals WHERE id=? AND status='admitted'", (pid,))

  def cancel_message(self, actor, mid, reason=None, admin=False):
    now = self.now()
    clean_reason = _clip_reason(reason) or 'cancelled by sender'
    with self.db.tx() as c:
      m = c.execute('SELECT * FROM messages WHERE id=?', (mid,)).fetchone()
      if not m:
        raise ApiError(404, 'no_message', 'unknown message')
      if not admin and not self._is_member(c, m['conversation_id'], actor['id']):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      if not admin and m['sender_id'] != actor['id']:
        raise ApiError(403, 'not_sender', 'only the sender or administrator can cancel this message')
      has_delivs = c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone()
      if has_delivs:
        cur = c.execute(
          "UPDATE message_deliveries SET state='cancelled', state_reason=?, cancelled_at=?, lease_id=NULL, "
          "lease_until=NULL WHERE message_id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
          (clean_reason, now, mid, now),
        )
        if cur.rowcount == 0:
          raise ApiError(409, 'message_claimed', 'message has already been claimed or finished', state=m['state'])
        self._sync_group_message_state(c, mid, now)
      else:
        cur = c.execute(
          "UPDATE messages SET state='cancelled', state_reason=?, cancelled_at=?, lease_id=NULL, "
          "lease_until=NULL WHERE id=? AND state='waiting' AND (lease_until IS NULL OR lease_until < ?)",
          (clean_reason, now, mid, now),
        )
        if cur.rowcount == 0:
          raise ApiError(409, 'message_claimed', 'message has already been claimed or finished', state=m['state'])
        self.events.append(c, 'message_state', id=mid, state='cancelled', reason=clean_reason,
                           conversation_id=m['conversation_id'])
        self._questions_touch(c, message_id=mid)
    self.events.notify()
    return {'message': self.message_view(mid)}

  def message_lifecycle(self, viewer, mid, include_all=False):
    with self.db.lock:
      c = self.db.conn
      m = c.execute('SELECT * FROM messages WHERE id=?', (mid,)).fetchone()
      if not m:
        raise ApiError(404, 'no_message', 'unknown message')
      if not include_all and not self._is_member(c, m['conversation_id'], viewer['id']):
        raise ApiError(403, 'not_member', 'you are not in this conversation')
      attempts = c.execute('SELECT lease_id, claimed_at, lease_until, outcome, outcome_at, recipient_id '
                           'FROM delivery_attempts WHERE message_id=? ORDER BY id', (mid,)).fetchall()
      has_delivs = c.execute('SELECT 1 FROM message_deliveries WHERE message_id=? LIMIT 1', (mid,)).fetchone()
      if has_delivs:
        prog = c.execute(
          "SELECT phase, summary, bullets, updated_at FROM delivery_progress WHERE message_id=? "
          "ORDER BY (phase != 'done') DESC, updated_at DESC LIMIT 1", (mid,),
        ).fetchone()
        reply = c.execute(
          'SELECT id, created_at, delivered_at FROM messages WHERE conversation_id=? AND id>? '
          'AND (reply_to_id=? OR sender_id IN (SELECT recipient_id FROM message_deliveries WHERE message_id=?)) '
          'ORDER BY id LIMIT 1',
          (m['conversation_id'], mid, mid, mid),
        ).fetchone()
      else:
        prog = c.execute('SELECT phase, summary, bullets, updated_at FROM message_progress WHERE message_id=?',
                         (mid,)).fetchone()
        reply = c.execute(
          'SELECT id, created_at, delivered_at FROM messages WHERE conversation_id=? AND id>? '
          'AND (reply_to_id=? OR sender_id=?) ORDER BY id LIMIT 1',
          (m['conversation_id'], mid, mid, m['recipient_id']),
        ).fetchone()
    def _ms(start, end):
      if start is None or end is None:
        return None
      return round(max(0.0, (end - start) * 1000.0))
    first_claim = attempts[0]['claimed_at'] if attempts else None
    last_claim = attempts[-1]['claimed_at'] if attempts else None
    reply_at = reply['created_at'] if reply else None
    return {
      'message_id': mid,
      'state': m['state'],
      'client_sent_at': m['client_sent_at'],
      'server_received_at': m['created_at'],
      'first_claimed_at': first_claim,
      'agent_read_at': m['delivered_at'],
      'progress_phase': prog['phase'] if prog else None,
      'progress_updated_at': prog['updated_at'] if prog else None,
      'replied_at': reply_at,
      'reply_message_id': reply['id'] if reply else None,
      'cancelled_at': m['cancelled_at'],
      'failed_at': m['failed_at'],
      'durations_ms': {
        'client_to_server': _ms(m['client_sent_at'], m['created_at']),
        'server_to_claim': _ms(m['created_at'], first_claim),
        'claim_to_agent_read': _ms(last_claim, m['delivered_at']),
        'server_to_agent_read': _ms(m['created_at'], m['delivered_at']),
        'agent_think_to_reply': _ms(m['delivered_at'] or m['created_at'], reply_at),
        'total_round_trip': _ms(m['created_at'], reply_at),
      },
      'attempts': [dict(a) for a in attempts],
    }

  def ack(self, agent, lease_id, outcome, reason=None):
    """Record a handoff outcome; stale leases cannot close a newer attempt."""
    if outcome not in ('delivered', 'unconfirmed', 'failed'):
      raise ApiError(422, 'bad_outcome', 'outcome must be delivered, unconfirmed or failed')
    now = self.now()
    with self.db.tx() as c:
      att = c.execute('SELECT * FROM delivery_attempts WHERE lease_id=?', (lease_id,)).fetchone()
      if not att:
        raise ApiError(404, 'no_lease', 'unknown lease')
      m = c.execute('SELECT * FROM messages WHERE id=?', (att['message_id'],)).fetchone()
      if att['delivery_id'] is not None:
        d = c.execute('SELECT * FROM message_deliveries WHERE id=?', (att['delivery_id'],)).fetchone()
        if not d or d['recipient_id'] != agent['id']:
          raise ApiError(403, 'not_recipient', 'this lease belongs to another agent')
        if att['outcome']:
          if att['outcome'] == outcome:
            return {'ok': True, 'state': d['state'], 'idempotent': True}
          raise ApiError(409, 'lease_closed', 'this lease already has an outcome', state=d['state'])
        if d['state'] in FINAL_STATES:
          raise ApiError(409, 'message_final', 'message already final', state=d['state'])
        newer_active = (d['lease_id'] and d['lease_id'] != lease_id and d['lease_until']
                        and d['lease_until'] >= now)
        if newer_active:
          raise ApiError(409, 'stale_lease', 'a newer delivery attempt holds this message')
        c.execute('UPDATE delivery_attempts SET outcome=?, outcome_at=? WHERE id=?',
                  (outcome, now, att['id']))
        if outcome == 'delivered':
          c.execute("UPDATE message_deliveries SET state='delivered', state_reason=NULL, delivered_at=?, "
                    'lease_id=NULL, lease_until=NULL WHERE id=?', (now, d['id']))
          answered = c.execute("""SELECT 1 FROM messages WHERE conversation_id=? AND sender_id=? AND id>?
              AND (reply_to_id=? OR recipient_id IN (SELECT id FROM principals WHERE kind='owner')) LIMIT 1""",
                               (m['conversation_id'], agent['id'], m['id'], m['id'])).fetchone()
          if not answered and c.execute(
            "INSERT OR IGNORE INTO delivery_progress(message_id, recipient_id, phase, updated_at) "
            "VALUES (?, ?, 'thinking', ?)", (m['id'], agent['id'], now),
          ).rowcount:
            self.events.append(c, 'message_progress', id=m['id'], conversation_id=m['conversation_id'],
                               recipient_id=agent['id'], phase='thinking')
        elif outcome == 'unconfirmed':
          c.execute("UPDATE message_deliveries SET state='unconfirmed', state_reason=?, lease_id=NULL, "
                    'lease_until=NULL WHERE id=?',
                    (_clip_reason(reason) or 'handoff could not be confirmed', d['id']))
        else:
          c.execute("UPDATE message_deliveries SET state='failed', state_reason=?, failed_at=?, "
                    'lease_id=NULL, lease_until=NULL WHERE id=?',
                    (_clip_reason(reason) or 'connector error', now, d['id']))
        self._sync_group_message_state(c, m['id'], now)
      else:
        if m['recipient_id'] != agent['id']:
          raise ApiError(403, 'not_recipient', 'this lease belongs to another agent')
        if att['outcome']:
          if att['outcome'] == outcome:
            return {'ok': True, 'state': m['state'], 'idempotent': True}
          raise ApiError(409, 'lease_closed', 'this lease already has an outcome', state=m['state'])
        if m['state'] in FINAL_STATES:
          raise ApiError(409, 'message_final', 'message already final', state=m['state'])
        newer_active = (m['lease_id'] and m['lease_id'] != lease_id and m['lease_until']
                        and m['lease_until'] >= now)
        if newer_active:
          raise ApiError(409, 'stale_lease', 'a newer delivery attempt holds this message')
        c.execute('UPDATE delivery_attempts SET outcome=?, outcome_at=? WHERE id=?',
                  (outcome, now, att['id']))
        if outcome == 'delivered':
          self._set_state(c, m['id'], 'delivered', None, now)
          answered = c.execute("""SELECT 1 FROM messages WHERE conversation_id=? AND sender_id=? AND id>?
              AND (reply_to_id=? OR recipient_id IN (SELECT id FROM principals WHERE kind='owner')) LIMIT 1""",
                               (m['conversation_id'], agent['id'], m['id'], m['id'])).fetchone()
          if not answered and c.execute("INSERT OR IGNORE INTO message_progress(message_id,phase,updated_at) "
                                        "VALUES (?,'thinking',?)", (m['id'], now)).rowcount:
            self.events.append(c, 'message_progress', id=m['id'], conversation_id=m['conversation_id'], phase='thinking')
        elif outcome == 'unconfirmed':
          self._set_state(c, m['id'], 'unconfirmed',
                          _clip_reason(reason) or 'handoff could not be confirmed', now)
        else:
          self._set_state(c, m['id'], 'failed', _clip_reason(reason) or 'connector error', now)
    self.events.notify()
    return {'ok': True, 'state': outcome}

  def ack_batch(self, agent, leases):
    """Record outcomes for up to 50 claimed leases without one stale item aborting the rest."""
    if not isinstance(leases, list) or not (1 <= len(leases) <= 50):
      raise ApiError(422, 'bad_leases', 'leases must be a non-empty list of up to 50 items')
    parsed = []
    for item in leases:
      if not isinstance(item, dict) or not isinstance(item.get('lease_id'), str) or not item['lease_id'].strip():
        raise ApiError(422, 'bad_leases', 'each lease entry must include a non-empty lease_id')
      outcome = item.get('outcome')
      if outcome not in ('delivered', 'unconfirmed', 'failed'):
        raise ApiError(422, 'bad_outcome', 'outcome must be delivered, unconfirmed or failed')
      reason = item.get('reason')
      if reason is not None and not isinstance(reason, str):
        raise ApiError(422, 'bad_reason', 'reason must be a string or null')
      parsed.append((item['lease_id'].strip(), outcome, reason))
    results = []
    for lease_id, outcome, reason in parsed:
      try:
        res = self.ack(agent, lease_id, outcome, reason=reason)
        results.append({'lease_id': lease_id, **res})
      except ApiError as exc:
        results.append({'lease_id': lease_id, 'ok': False, 'status': exc.status,
                        'error': exc.code, 'message': exc.message, **exc.extra})
    return {'ok': all(r.get('ok') for r in results), 'results': results}

  def retry(self, mid):
    """Owner-initiated retry of an unconfirmed message; marked so agents can de-duplicate."""
    now = self.now()
    cap = max(0, int(self.settings.max_attempts) - 1)
    with self.db.tx() as c:
      m = c.execute('SELECT * FROM messages WHERE id=?', (mid,)).fetchone()
      if not m:
        raise ApiError(404, 'no_message', 'unknown message')
      has_unconfirmed_deliv = c.execute(
        "SELECT 1 FROM message_deliveries WHERE message_id=? AND state='unconfirmed' LIMIT 1", (mid,),
      ).fetchone() is not None
      if m['state'] != 'unconfirmed' and not has_unconfirmed_deliv:
        raise ApiError(409, 'not_unconfirmed', 'only unconfirmed messages can be retried')
      if has_unconfirmed_deliv:
        c.execute(
          "UPDATE message_deliveries SET state='waiting', state_reason='owner retry', retry=1, "
          'attempts=MIN(attempts, ?), lease_id=NULL, lease_until=NULL WHERE message_id=? AND '
          "state='unconfirmed'",
          (cap, mid),
        )
        c.execute("UPDATE messages SET retry=1 WHERE id=?", (mid,))
        self._sync_group_message_state(c, mid, now)
      else:
        c.execute(
          "UPDATE messages SET state='waiting', state_reason='owner retry', retry=1, "
          'attempts=MIN(attempts, ?), lease_id=NULL, lease_until=NULL, created_at=created_at WHERE id=?',
          (cap, mid),
        )
        self.events.append(c, 'message_state', id=mid, state='waiting', reason='owner retry',
                           conversation_id=m['conversation_id'])
    self.events.notify()
    self.delivery_cv_notify()
    return {'ok': True}

  def sweep_messages(self, c, now):
    """Expire undelivered messages after the TTL (D4); leases simply lapse."""
    ttl = self.settings.message_ttl_sec
    rows = c.execute(
      "SELECT id FROM messages m WHERE m.state='waiting' AND m.created_at < ? "
      'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)',
      (now - ttl,),
    ).fetchall()
    hours = ttl / 3600
    label = f'{hours:g} hours' if hours >= 1 else f'{ttl} seconds'
    for r in rows:
      self._set_state(c, r['id'], 'failed', f'not delivered within {label}', now)
    drows = c.execute(
      "SELECT id, message_id FROM message_deliveries WHERE state='waiting' AND created_at < ?",
      (now - ttl,),
    ).fetchall()
    for d in drows:
      c.execute("UPDATE message_deliveries SET state='failed', state_reason=?, failed_at=?, "
                'lease_id=NULL, lease_until=NULL WHERE id=?',
                (f'not delivered within {label}', now, d['id']))
      self._sync_group_message_state(c, d['message_id'], now)
    lapsed = c.execute("SELECT COUNT(*) FROM messages m WHERE m.state='waiting' AND m.lease_until IS "
                       'NOT NULL AND m.lease_until < ? '
                       'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id)',
                       (now,)).fetchone()[0]
    lapsed += c.execute("SELECT COUNT(*) FROM message_deliveries WHERE state='waiting' AND lease_until IS "
                        'NOT NULL AND lease_until < ?', (now,)).fetchone()[0]
    return len(rows) + len(drows), lapsed

  def sweep_progress(self, c, now):
    """Close active progress rows when the target agent goes offline or exceeds progress_ttl_sec."""
    checkin_cutoff = now - self.settings.checkin_ttl_sec
    progress_cutoff = now - self.settings.progress_ttl_sec
    rows = c.execute("""
      SELECT mp.message_id, m.conversation_id
      FROM message_progress mp
      JOIN messages m ON m.id = mp.message_id
      LEFT JOIN presence pr ON pr.principal_id = m.recipient_id
      WHERE mp.phase != 'done'
        AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id = m.id)
        AND ((mp.phase != 'input_required' AND mp.updated_at < ?)
             OR pr.principal_id IS NULL OR pr.online = 0
             OR pr.last_checkin_at IS NULL OR pr.last_checkin_at < ?)
    """, (progress_cutoff, checkin_cutoff)).fetchall()
    for r in rows:
      c.execute("UPDATE message_progress SET phase='done', updated_at=? WHERE message_id=?",
                (now, r['message_id']))
      self.events.append(c, 'message_progress', id=r['message_id'],
                         conversation_id=r['conversation_id'], phase='done')
    drows = c.execute("""
      SELECT dp.message_id, dp.recipient_id, m.conversation_id
      FROM delivery_progress dp
      JOIN messages m ON m.id = dp.message_id
      LEFT JOIN presence pr ON pr.principal_id = dp.recipient_id
      WHERE dp.phase != 'done'
        AND ((dp.phase != 'input_required' AND dp.updated_at < ?)
             OR pr.principal_id IS NULL OR pr.online = 0
             OR pr.last_checkin_at IS NULL OR pr.last_checkin_at < ?)
    """, (progress_cutoff, checkin_cutoff)).fetchall()
    for r in drows:
      c.execute("UPDATE delivery_progress SET phase='done', updated_at=? WHERE message_id=? AND recipient_id=?",
                (now, r['message_id'], r['recipient_id']))
      self.events.append(c, 'message_progress', id=r['message_id'],
                         conversation_id=r['conversation_id'], recipient_id=r['recipient_id'], phase='done')
    return len(rows) + len(drows)

  def waiting_counts(self, pid):
    counts = {'waiting': 0, 'unconfirmed': 0}
    direct = self.db.all(
      'SELECT m.state, COUNT(*) AS n FROM messages m WHERE m.recipient_id=? '
      "AND m.state IN ('waiting', 'unconfirmed') "
      'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id) '
      'GROUP BY m.state',
      (pid,),
    )
    for r in direct:
      counts[r['state']] += r['n']
    delivs = self.db.all(
      "SELECT state, COUNT(*) AS n FROM message_deliveries WHERE recipient_id=? "
      "AND state IN ('waiting', 'unconfirmed') GROUP BY state",
      (pid,),
    )
    for r in delivs:
      counts[r['state']] += r['n']
    return counts

  def waiting_counts_map(self):
    out = {}
    for rows in (
      self.db.all(
        'SELECT m.recipient_id, m.state, COUNT(*) AS n FROM messages m '
        "WHERE m.state IN ('waiting', 'unconfirmed') "
        'AND NOT EXISTS (SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id) '
        'GROUP BY m.recipient_id, m.state'
      ),
      self.db.all(
        'SELECT recipient_id, state, COUNT(*) AS n FROM message_deliveries '
        "WHERE state IN ('waiting', 'unconfirmed') GROUP BY recipient_id, state"
      ),
    ):
      for r in rows:
        entry = out.setdefault(r['recipient_id'], {'waiting': 0, 'unconfirmed': 0})
        entry[r['state']] += int(r['n'])
    return out


def _clip_reason(reason):
  return str(reason).strip()[:200] if reason else None
