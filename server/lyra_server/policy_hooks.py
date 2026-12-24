"""Declarative outbound-message policy. Rules never execute user-supplied expressions."""
import json
import re
import sqlite3
from dataclasses import dataclass
from functools import cached_property

from .db import dumps, loads
from .events import ApiError
from .messaging import QUESTION_FENCE, _extract_mentions, is_question_lang
from .questions import parse_question_spec

CHAT_KINDS = ('owner_agent', 'agent_agent', 'project', 'task')
POLICY_WAIT_LOOKBACK_SECONDS = 24 * 3600
HINTS = {
  'valid_question_card': 'Use a valid top-level question card in the main conversation.',
  'awaiting_owner_requires_card': 'Include a valid Owner decision card or clear awaiting_owner.',
  'no_chat_secrets': 'Remove the credential before sending.',
  'no_local_paths': 'Replace the local path with a relative reference.',
  'no_private_ips': 'Replace the private network address with a public description.',
  'forbid_terms': 'Remove the configured term from this message.',
  'handoff_requires_mention': "Verdicts hand the baton on. @mention who acts next, reply directly to an agent in "
                              "this task, or write 'no handoff' if the task ends here.",
}
PRIVACY = ('no_chat_secrets', 'no_local_paths', 'no_private_ips')
NAME = re.compile(r'[^\W\d_][\w -]{0,63}\Z')
# Only exact connector-generated notices are exempt, never arbitrary text on a reply.
SYSTEM_NOTICES = (
  'Stopped on request.',
  'The host restarted before the turn could finish. Please send it again.',
  'Stopped automatically: detected a repeated tool or context loop without progress. Please retry or narrow the request.',
  'Stopped automatically: the local agent stopped making progress while the inference server was idle. Please retry.',
  'Stopped automatically after anomaly review confirmed the turn was stuck. Please retry or narrow the request.',
  'Ended the turn after repeated board reads or a handoff so queued messages can be delivered.',
  'Stopped automatically: the turn exceeded the configured maximum duration. Please retry or break the request into smaller steps.',
)
QUOTE_PREFIX = re.compile(r'(?: {0,3}> ?)+')
HOST = re.compile(r'(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
                  r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z')
_KEY_START = r'-----BEGIN (?:[A-Z0-9 -]{1,40} )?PRIVATE KEY-----'
_PREFIXED = (
  r'(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{12,}'
  r'|github_pat_[A-Za-z0-9_]{12,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[A-Z0-9]{16}'
  r'|AIza[A-Za-z0-9_-]{30,}|lygs_[A-Za-z0-9_-]{32,}|lyg_[A-Za-z0-9_-]{32,}|lywb_[A-Za-z0-9_-]{32,}|lyra_[a-z0-9]{1,16}_[A-Za-z0-9_-]{12,})'
)
# Guest projection and rule names deliberately match more broadly than the mandatory write check.
SECRET = re.compile(
  _KEY_START + '|' + _PREFIXED +
  r'|(?i:\bBearer[ \t]+[A-Za-z0-9._~+/=-]{8,}'
  r'|\bAuthorization[ \t]*:[ \t]*(?:(?:Basic|Token|ApiKey)[ \t]+[A-Za-z0-9._~+/=-]{4,}'
  r'|[A-Za-z0-9._~+/=-]{16,}))'
)
# In "Bearer authentication" the scheme modifies a noun. Only recognize the complete term
# outside a header. Keep scanning the rest of the message, even on the same line.
_BEARER_PROSE = r'(?ai:\bBearer[ \t]+authentication)\.?(?![A-Za-z0-9._~+/=-])'
_CHAT_SECRET = re.compile(
  r'(?i:\bAuthorization[ \t]*:[ \t]*Bearer[ \t]+[A-Za-z0-9._~+/=-]{8,})'
  r'|(?!' + _BEARER_PROSE + ')(?:' + SECRET.pattern + ')'
)
# Consume the whole key when masking live text, including an unfinished block at the end of a packet.
# An auth scheme in prose is common. Require a JWT shape or a long token containing a letter and digit.
CREDENTIAL = re.compile(
  _KEY_START + r'[\s\S]*?(?:-----END (?:[A-Z0-9 -]{1,40} )?PRIVATE KEY-----|\Z)|' + _PREFIXED +
  r'|(?i:\bBearer[ \t]+|\bAuthorization[ \t]*:[ \t]*(?:(?:Bearer|Basic|Token|ApiKey)[ \t]+)?)'
  r'(?:eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'
  r'|(?=[A-Za-z._~+/=-]*[0-9])(?=[0-9._~+/=-]*[A-Za-z])[A-Za-z0-9._~+/=-]{20,})'
)
LOCAL_PATH = re.compile(r'(?<![A-Za-z0-9_/])(?:[A-Za-z]:[\\/]|/(?:Users|home)/[^/\s]+|/root(?:/|\b)|'
                        r'\\\\[a-zA-Z0-9_-]+\\[^\\\s]+)')
IP = re.compile(r'(?<![\w.])((?:[0-9]{1,3}\.){3}[0-9]{1,3})(?!\w|\.[0-9])', re.ASCII)


def _private_ip(text):
  for hit in IP.finditer(text):
    octets = hit[1].split('.')
    if any(len(n) > 1 and n.startswith('0') for n in octets):
      continue
    a, b, c, d = map(int, octets)
    if max(a, b, c, d) <= 255 and (a in (10, 127) or a == 172 and 16 <= b <= 31
                                  or (a, b) in ((192, 168), (169, 254)) or a == 100 and 64 <= b <= 127):
      return True
  return False


# Task #260: a stage verdict opens the message and must say who acts next. Case-sensitive on purpose: prose that merely
# uses the words ("we may hold off", "a pass over the code") is not a verdict.
VERDICT_LINE = re.compile(r'^[ \t]*(?:[-*+\u2022][ \t]+|\d{1,2}[.)][ \t]+)?(?:\*\*|__)?[ \t]*(?:Verdict[ \t]*:[ \t]*)?'
                          r'(?:\*\*|__)?[ \t]*(?:PASS|HOLD|FAIL|BLOCKED)(?![A-Za-z0-9]|_[A-Za-z0-9])')
VERDICT_PHRASE = re.compile(r'(?<![A-Za-z0-9_])(?:QA pass(?:ed)?|QA fail|CR PASS|CR HOLD|Deployed live|Released live'
                            r'|ready for (?:review|CR|QA))(?![A-Za-z0-9_])')
INLINE_CODE = re.compile(r'(`+)(?:(?!\1).)+?\1')
VERDICT_LINES = 4
NO_HANDOFF = 'no handoff'


def _verdict_prose(prose):
  """The first non-empty lines of agent prose, without quotes or inline code (fenced code is already gone)."""
  lines = []
  for line in prose.splitlines():
    prefix = QUOTE_PREFIX.match(line)
    if prefix and '>' in prefix[0]:
      continue
    line = INLINE_CODE.sub(' ', line)
    if line.strip():
      lines.append(line)
    if len(lines) == VERDICT_LINES:
      break
  return lines


def stage_verdict(prose):
  """The verdict word or phrase that opens the message, or None."""
  for line in _verdict_prose(prose):
    hit = VERDICT_LINE.match(line)
    if hit:
      return re.search(r'PASS|HOLD|FAIL|BLOCKED', hit[0])[0]
    hit = VERDICT_PHRASE.search(line)
    if hit:
      return hit[0]
  return None


def has_stage_verdict(prose):
  return stage_verdict(prose) is not None


@dataclass(frozen=True)
class HookContext:
  """Facts about the chat a message is posted in. None means "unknown": hooks/test has no chat."""
  task_status: object = None
  has_agent_target: object = None


class ChatText:
  def __init__(self, body):
    self.body = body

  @cached_property
  def markdown(self):
    """Scan fences once. Quoted cards are references, and fenced examples are opaque."""
    prose, cards = [], []
    fence = None
    for line in self.body.splitlines():
      prefix = QUOTE_PREFIX.match(line)
      depth = prefix[0].count('>') if prefix else 0
      content = line[prefix.end():] if prefix else line
      if fence and depth < fence[0]:
        fence = None  # exit a fenced block inside a quote
      if fence:
        level, mark, card_lines = fence
        close = content.lstrip(' ').rstrip()
        if depth == level and len(content) - len(content.lstrip(' ')) <= 3 and len(close) >= len(mark) and not close.strip(mark[0]):
          if card_lines is not None:
            cards.append('\n'.join(card_lines))
          fence = None
        elif card_lines is not None:
          card_lines.append(line)
        continue
      match = QUESTION_FENCE.match(content)
      if match:
        mark, lang = match.groups()
        is_card = depth == 0 and is_question_lang(lang)
        fence = (depth, mark, [] if is_card else None)
        prose.append('')  # words on opposite sides of a block stay separate
      else:
        prose.append(line)
    if fence and fence[2] is not None:
      cards.append(None)
    return '\n'.join(prose), cards

  @cached_property
  def cards(self):
    if 'lyra-question' not in self.body.lower():
      return []
    result = []
    for block in self.markdown[1]:
      spec = None
      if block is not None:
        try:
          spec = parse_question_spec(block)
          if spec:
            raw = json.loads(block)
            if any('options' in q and q.get('type') not in ('choice', 'multi') for q in raw['questions']):
              spec = None
            audience = raw.get('can_answer', 'owner')
            if audience not in ('owner', 'all', 'guests') and not isinstance(spec and spec.get('can_answer'), list):
              spec = None
        except (ValueError, RecursionError, OverflowError):
          spec = None
      result.append(spec)
    return result


@dataclass(frozen=True)
class Rule:
  id: int
  name: str
  kind: str
  action: str
  project_id: object
  chats: frozenset
  ignore_code: bool
  matcher: object

  def matches(self, content, comment, awaiting_owner, ctx=HookContext()):
    if self.kind == 'handoff_requires_mention':
      if comment or ctx.task_status in ('done', 'cancelled') or NO_HANDOFF in content.body.lower():
        return False
      if not has_stage_verdict(content.markdown[0]):
        return False
      if ctx.has_agent_target is not None:
        return not ctx.has_agent_target
      return not _extract_mentions(content.body)
    if self.kind == 'valid_question_card':
      return any(comment or not card for card in content.cards)
    if self.kind == 'awaiting_owner_requires_card':
      return awaiting_owner and (comment or not any(c and c['can_answer'] == 'owner' for c in content.cards))
    text = content.markdown[0] if self.ignore_code else content.body
    return self.matcher(text)


def _invalid():
  return ApiError(422, 'invalid_hook', 'Invalid policy hook definition.')


def _unsupported():
  return ApiError(422, 'unsupported_hook',
                  'This version does not support this rule type. Switch the rule off or delete it.')


def _validate(data):
  kind, action, cfg = data['kind'], data['action'], data['config_json']
  pid = data['project_id']
  if not isinstance(data['name'], str) or not NAME.fullmatch(data['name']) or SECRET.search(data['name']):
    raise _invalid()
  if data['scope'] not in ('org', 'project') or (pid is None) != (data['scope'] == 'org'):
    raise _invalid()
  if pid is not None and (type(pid) is not int or not 0 < pid < 2**63):
    raise _invalid()
  if not isinstance(kind, str) or kind not in HINTS or action not in ('warn', 'repair_or_mark', 'hard_block'):
    raise _invalid()
  if type(data['enabled']) is not bool or type(data['ignore_code_blocks']) is not bool:
    raise _invalid()
  chats = data['chat_kinds']
  if not isinstance(chats, list) or not chats or any(k not in CHAT_KINDS for k in chats):
    raise _invalid()
  if not isinstance(cfg, dict):
    raise _invalid()
  if kind == 'handoff_requires_mention' and set(chats) != {'task'}:
    raise _invalid()
  if kind == 'forbid_terms':
    terms, mode = cfg.get('terms'), cfg.get('mode', 'word')
    if (set(cfg) - {'terms', 'mode', 'hostnames'} or mode not in ('word', 'substring')
        or type(cfg.get('hostnames', False)) is not bool or not isinstance(terms, list) or not 1 <= len(terms) <= 64
        or any(not isinstance(t, str) or not t.strip() or len(t) > 128 for t in terms)):
      raise _invalid()
    if cfg.get('hostnames') and (mode != 'word' or data['ignore_code_blocks'] or not all(HOST.fullmatch(t) for t in terms)):
      raise _invalid()
  elif cfg or (kind in PRIVACY and data['ignore_code_blocks']):
    raise _invalid()
  if action == 'hard_block' and kind not in PRIVACY and not (kind == 'forbid_terms' and cfg.get('hostnames')):
    raise _invalid()
  if (kind in PRIVACY or cfg.get('hostnames')) and action == 'repair_or_mark':
    raise _invalid()


def _compile(data):
  kind = data['kind']
  matcher = {'no_chat_secrets': _CHAT_SECRET.search, 'no_local_paths': LOCAL_PATH.search,
             'no_private_ips': _private_ip}.get(kind)
  if kind == 'forbid_terms':
    cfg = data['config_json']
    terms = '|'.join(re.escape(t) for t in cfg['terms'])
    if cfg.get('hostnames'):
      # Hyphens join labels and interior dots join a DNS name. A terminal dot can
      # be sentence punctuation or the DNS root, so accept it before a delimiter.
      terms = r'(?<![A-Za-z0-9_.-])(?:' + terms + r')(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])'
    elif cfg.get('mode', 'word') == 'word':
      terms = r'(?<![A-Za-z0-9_])(?:' + terms + r')(?![A-Za-z0-9_])'
    matcher = re.compile(terms, re.I | re.ASCII).search
  return Rule(data['id'], data['name'], kind, data['action'], data['project_id'],
              frozenset(data['chat_kinds']), data['ignore_code_blocks'], matcher)


def _view(row):
  rule = dict(row)
  for key in ('config_json', 'chat_kinds'):
    rule[key] = json.loads(rule[key])
  for key in ('enabled', 'ignore_code_blocks'):
    rule[key] = bool(rule[key])
  return rule


def _supported(kind):
  """False for a rule type that a newer version stored before a rollback. Such a rule is kept but never runs."""
  return kind in HINTS


class PolicyRejected(ApiError):
  def body(self):
    return {'error': self.code, **self.extra}


class PolicyHooksMixin:
  def _compiled_hooks(self, c):
    rows = c.execute('SELECT * FROM policy_hooks WHERE enabled=1 ORDER BY id')
    return tuple(_compile(_view(r)) for r in rows if _supported(r['kind']))

  @staticmethod
  def _hook_admin(c, actor):
    who = c.execute("SELECT id FROM principals WHERE id=? AND status='admitted' AND "
                    "(kind='owner' OR (kind='agent' AND role='consul'))", (actor['id'],)).fetchone() if actor else None
    if not who:
      raise ApiError(403, 'hooks_forbidden', 'Owner or Consul access required.')

  def hooks_list(self, actor):
    with self.db.lock:
      self._hook_admin(self.db.conn, actor)
      hooks = [{**_view(r), 'supported': _supported(r['kind'])}
               for r in self.db.conn.execute('SELECT * FROM policy_hooks ORDER BY id')]
      counts = {}
      since = self.now() - 86400
      for row in self.db.conn.execute(
          'SELECT hook_warnings FROM messages WHERE hook_warnings IS NOT NULL AND created_at>=?', (since,)):
        for item in loads(row['hook_warnings'], []):
          rid = item['rule_id']
          counts[rid] = counts.get(rid, 0) + 1
      return {'hooks': hooks, 'observation_since': since, 'warning_counts': counts}

  def hooks_change(self, actor, data, rule_id=None, *, remove=False):
    fields = ('scope', 'project_id', 'name', 'kind', 'config_json', 'action', 'enabled', 'chat_kinds', 'ignore_code_blocks')
    # Publish the compiled snapshot after COMMIT, before the next send can acquire the DB lock.
    with self.db.lock:
      with self.db.tx() as c:
        self._hook_admin(c, actor)
        if not isinstance(data, dict) or set(data) - {*fields, 'expected_version'}:
          raise _invalid()
        rule = dict(scope='org', project_id=None, action='warn', enabled=True, config_json={},
                    chat_kinds=list(CHAT_KINDS), ignore_code_blocks=False)
        version = 1
        if rule_id is not None:
          row = c.execute('SELECT * FROM policy_hooks WHERE id=?', (rule_id,)).fetchone()
          if not row:
            raise ApiError(404, 'no_hook', 'Unknown policy hook.')
          rule = _view(row)
          expected = data.get('expected_version')
          if expected is not None and (type(expected) is not int or expected != rule['version']):
            raise ApiError(409, 'version_conflict', 'Policy hook changed.', current_version=rule['version'])
          version = rule['version'] + 1
        changed = {k: data[k] for k in fields if k in data}
        if rule_id is not None and not remove and not _supported(rule['kind']):
          # Its settings cannot be checked here, so only the switch may change.
          if set(changed) != {'enabled'} or type(changed['enabled']) is not bool:
            raise _unsupported()
          rule.update(changed)
        elif not remove:             # deleting never depends on what the rule holds
          rule.update(changed)
          if 'name' not in rule or 'kind' not in rule:
            raise _invalid()
          _validate(rule)
          if rule['project_id'] is not None and not c.execute('SELECT 1 FROM projects WHERE id=?', (rule['project_id'],)).fetchone():
            raise ApiError(404, 'no_project', 'Unknown project.')
        now = self.now()
        rule.update(version=version, updated_by=actor['id'], updated_at=now)
        changes = [*fields, 'version', 'updated_by', 'updated_at']
        vals = [dumps(rule[k]) if k in ('chat_kinds', 'config_json') else rule[k] for k in changes]
        try:
          if remove:
            c.execute('DELETE FROM policy_hooks WHERE id=?', (rule_id,))
          elif rule_id is None:
            rule['created_at'] = now
            cols = ','.join(changes + ['created_at'])
            marks = ','.join('?' for _ in range(len(changes) + 1))
            rule_id = c.execute(f'INSERT INTO policy_hooks({cols}) VALUES ({marks})',
                                (*vals, now)).lastrowid
          else:
            c.execute('UPDATE policy_hooks SET ' + ','.join(k + '=?' for k in changes) + ' WHERE id=?', (*vals, rule_id))
        except sqlite3.IntegrityError as exc:
          raise ApiError(409, 'hook_conflict', 'Conflicting policy hook.') from exc
        rule['id'] = rule_id
        op = 'delete' if remove else 'create' if version == 1 else 'update'
        c.execute('INSERT INTO policy_hook_audit(rule_id,version,operation,updated_by,updated_at,definition) '
                  'VALUES (?,?,?,?,?,?)', (rule_id, version, op, actor['id'], now, dumps(rule)))
        self.events.append(c, 'policy_hook', rule_id=rule_id, version=version, operation=op, updated_by=actor['id'])
        compiled = self._compiled_hooks(c)
      self._policy_hooks = compiled
    self.events.notify()
    return {'removed': True, 'id': rule_id, 'version': version} if remove else {'hook': rule}

  def _hook_hits(self, body, chat_kind, project_id, comment, awaiting_owner, ctx=None):
    if type(awaiting_owner) is not bool:
      raise ApiError(422, 'bad_awaiting_owner', 'awaiting_owner must be boolean.')
    content = ChatText(body)
    return [rule for rule in self._policy_hooks if chat_kind in rule.chats
            and (rule.project_id is None or rule.project_id == project_id)
            and rule.matches(content, comment or (rule.kind == 'awaiting_owner_requires_card' and chat_kind == 'agent_agent'),
                             awaiting_owner, ctx(rule) if callable(ctx) else HookContext())]

  def _hook_context(self, c, conv, has_agent_target):
    """Facts for rules that look at the chat itself, read lazily and only when such a rule is in play."""
    cache = []

    def build(rule):
      if rule.kind != 'handoff_requires_mention':
        return HookContext()
      if not cache:
        task = c.execute('SELECT status FROM tasks WHERE id=?', (conv['task_id'],)).fetchone()
        cache.append(HookContext(task_status=task['status'] if task else None, has_agent_target=has_agent_target))
      return cache[0]
    return build

  def hooks_test(self, actor, data):
    with self.db.lock:
      self._hook_admin(self.db.conn, actor)
      if (not isinstance(data, dict) or not isinstance(data.get('body'), str)
          or len(data['body']) > self.settings.max_message_chars
          or data.get('chat_kind') not in CHAT_KINDS or type(data.get('comment', False)) is not bool):
        raise _invalid()
      hits = self._hook_hits(data['body'], data['chat_kind'], data.get('project_id'),
                             data.get('comment', False), data.get('awaiting_owner', False))
      return {'matches': [self._hook_notice(r) for r in hits]}

  @staticmethod
  def _hook_notice(rule):
    return {'rule_id': rule.id, 'rule_name': rule.name, 'action': rule.action, 'hint': HINTS[rule.kind]}

  def message_hook_warnings(self, sender, conv, body, comment, awaiting_owner, fallback, final, repair, *,
                            c, has_agent_target):
    if sender['kind'] != 'agent' or (final and body in SYSTEM_NOTICES):
      return []
    if type(fallback) is not bool:
      raise ApiError(422, 'bad_hook_fallback', 'hook_fallback must be boolean.')
    # Existing direct-agent policies also apply to outgoing Guest DMs.
    kind = 'agent_agent' if conv['kind'] == 'agent_guest' else conv['kind']
    hits = self._hook_hits(body, kind, conv['project_id'], comment, awaiting_owner,
                           self._hook_context(c, conv, has_agent_target))
    notices = []
    # A privacy rejection wins even when a repairable formatting rule also matched.
    for rule in sorted(hits, key=lambda r: r.action != 'hard_block'):
      notice = self._hook_notice(rule)
      if rule.action == 'warn':
        notices.append(notice)
      elif final and not repair:
        notices.append({**notice, 'action': 'warn', 'reason': 'legacy_host'})
      elif rule.action == 'repair_or_mark' and fallback and final and repair:
        notices.append({**notice, 'reason': 'repair_fallback'})
      else:
        raise PolicyRejected(422, 'policy_rejected', notice['hint'], **notice)
    return notices

  def policy_needs_you(self, owner):
    """Only the latest conversational message can leave a wait for the Owner."""
    with self.db.read():        # Task #329: a read snapshot, not db.lock
      open_chats = self.open_question_counts(owner)
      notices = ','.join('?' for _ in SYSTEM_NOTICES)
      rows = self.db.conn.execute(f"""
        SELECT m.id, m.conversation_id, cv.task_id, m.body, m.hook_warnings FROM conversations cv
        LEFT JOIN tasks t ON t.id=cv.task_id
        JOIN messages m ON m.id=(
          SELECT last.id FROM messages last WHERE last.conversation_id=cv.id AND last.state!='cancelled'
          AND NOT (last.sender_id IN (SELECT id FROM principals WHERE kind='agent')
                   AND COALESCE(last.client_msg_id,'') GLOB 'legatus-*' AND last.reply_to_id IS NOT NULL
                   AND last.body IN ({notices}))
          ORDER BY last.id DESC LIMIT 1)
        JOIN principals p ON p.id=m.sender_id AND p.kind='agent' AND p.status='admitted'
        LEFT JOIN policy_wait_dismissals d ON d.message_id=m.id
        WHERE d.message_id IS NULL AND m.created_at >= ? AND
          ((cv.kind='owner_agent' AND m.recipient_id=?) OR
           (cv.kind='task' AND t.status='planning' AND EXISTS
             (SELECT 1 FROM message_mentions mm WHERE mm.message_id=m.id AND mm.principal_id=?)))
        ORDER BY m.id DESC
      """, (*SYSTEM_NOTICES, self.now() - POLICY_WAIT_LOOKBACK_SECONDS, owner['id'], owner['id']))
      return [{'kind': 'possible_uncarded_wait', 'conversation_id': r['conversation_id'],
               'task_id': r['task_id'], 'message_id': r['id']} for r in rows
              if r['conversation_id'] not in open_chats and
              (r['body'].rstrip().endswith(('?', '？')) or
               any(w['action'] == 'warn' for w in loads(r['hook_warnings'], [])))]

  def dismiss_policy_wait(self, owner, mid):
    if owner is None or owner['kind'] != 'owner':
      raise ApiError(403, 'forbidden', 'Owner access required.')
    with self.db.tx() as c:
      if not c.execute('SELECT 1 FROM policy_wait_dismissals WHERE message_id=?', (mid,)).fetchone():
        if not any(item['message_id'] == mid for item in self.policy_needs_you(owner)):
          raise ApiError(404, 'no_wait', 'Unknown wait notice.')
        c.execute('INSERT INTO policy_wait_dismissals VALUES (?,?)', (mid, self.now()))
        self.events.append(c, 'question', message_id=mid)
    self.events.notify()
    return {'dismissed': True, 'message_id': mid}
