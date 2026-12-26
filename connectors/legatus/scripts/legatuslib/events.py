"""Normalize ACP updates locally and construct the narrow Lyra progress payload."""

from collections import OrderedDict, deque
from pathlib import Path, PureWindowsPath
import getpass
import hashlib
import os
import re
import socket
import time
import unicodedata
from .worksteps import POLICY_LABELS, PROGRAM, TOOL_KINDS, WorkSteps
from . import private_progress
from . import websteps

try:
  import pwd
except ImportError:  # Windows has no Unix account database.
  pwd = None


TAG_REDACTION = '<redacted>'
NO_TEXT = 'The turn produced no text.'
NO_REPLY = '<no-reply>'
_NO_REPLY_STANDALONE_RE = re.compile(r'^\s*(?:<no-reply>|no_reply|no-reply)\s*$', re.IGNORECASE)
STEP_END = 'Ended after a tool step, without a final answer.'
CANCEL_REPLIES = {
  'interrupt': 'Stopped on request.',
  'steer': '',
  'shutdown': 'The host restarted before the turn could finish. Please send it again.',
  'watchdog_loop': 'Stopped automatically: detected a repeated tool or context loop without progress. Please retry or narrow the request.',
  'watchdog_stall': 'Stopped automatically: the local agent stopped making progress while the inference server was idle. Please retry.',
  'watchdog_triage': 'Stopped automatically after anomaly review confirmed the turn was stuck. Please retry or narrow the request.',
  'watchdog_sidechannel_loop': 'Ended the turn after repeated board reads or a handoff so queued messages can be delivered.',
  'watchdog_timeout': 'Stopped automatically: the turn exceeded the configured maximum duration. Please retry or break the request into smaller steps.',
  'watchdog_cloud_stall': 'Stopped automatically: no agent activity arrived within the configured silence limit. Please retry or break the request into smaller steps.',
}
SILENT_CANCEL_REASONS = frozenset(('steer',))
ERROR_REPLY = 'The agent could not complete this turn.'
ERROR_REPLIES = {
  'quota': 'The provider quota is exhausted.',
  'auth_required': 'Sign in to the provider on the host.',
  'verification_required': 'Provider account verification is required on the host.',
  'context_full': 'The provider context window is full.',
  'upstream': 'The provider is temporarily unavailable.',
  'unsafe_provider_mode': 'Refused: provider mode could not be reset to manual approval.',
  'kimi_profile_unsafe': 'Refused: Kimi profile config.toml is missing required safety settings.',
}
_AUTOMATIC_NOTICES = frozenset((ERROR_REPLY, NO_TEXT, *ERROR_REPLIES.values()))


def is_silent_cancel(cause):
  return cause in SILENT_CANCEL_REASONS


def is_automatic_notice(text):
  """Whether a message is only the fixed text that a Legatus host posts for a failed turn."""
  return isinstance(text, str) and text.strip() in _AUTOMATIC_NOTICES


def is_no_reply(text):
  return isinstance(text, str) and bool(_NO_REPLY_STANDALONE_RE.match(text))


def strip_no_reply(text):
  if not isinstance(text, str):
    return ''
  return '' if is_no_reply(text) else text


def steer_progress_label(steer=None, *, include_ref=False):
  """Return a privacy-safe live progress label for a preemptive break-in."""
  if include_ref and isinstance(steer, dict) and type(steer.get('message_id')) is int:
    who = 'Senator' if steer.get('sender_tier') == 'senator' else 'Owner'
    return f'Break in — {who} (#{int(steer["message_id"])})'
  return 'Break in'


def cancel_reply(cause, *, steer=None):
  if cause not in CANCEL_REPLIES:
    raise ValueError('unknown cancel cause')
  if cause in SILENT_CANCEL_REASONS:
    return ''
  return CANCEL_REPLIES[cause]
DENIED_ACTIONS = {'execute': 'running commands', 'edit': 'editing files', 'delete': 'deleting files',
                  'move': 'moving files', 'fetch': 'fetching web pages'}


GENERIC_ACCOUNTS = frozenset(('root', 'admin', 'administrator', 'user', 'ubuntu', 'debian', 'pi', 'guest', 'default'))
UNIX_ROOTS = frozenset(('applications', 'bin', 'boot', 'cores', 'dev', 'etc', 'home', 'lib', 'lib32', 'lib64',
                        'library', 'media', 'mnt', 'nix', 'opt', 'private', 'proc', 'root', 'run', 'sbin',
                        'snap', 'srv', 'sys', 'system', 'tmp', 'users', 'usr', 'var', 'volumes'))


def guest_denial(policy):
  allowed = 'cannot run tools' if policy == 'deny_all' else 'can only read'
  return f'Stopped: guest messages {allowed} here. Ask again without that step.'


def _posix_roots():
  if os.name == 'posix':
    try:
      return {entry.casefold() for entry in os.listdir('/')}
    except OSError:
      pass
  return UNIX_ROOTS


def _local_hostnames():
  host = socket.gethostname()
  return {name.casefold() for name in (host, host.partition('.')[0]) if name}


def _local_identities(*, prose=False):
  names = [os.environ.get(key) for key in ('USER', 'USERNAME', 'LOGNAME')]
  names.append(Path.home().name)
  try:
    names.append(getpass.getuser())
  except (ImportError, KeyError, OSError):
    pass
  if pwd is not None:
    try:
      names.append(pwd.getpwuid(os.getuid()).pw_name)
    except (KeyError, OSError):
      pass
  accounts = {name.casefold() for name in names if name}
  if prose:
    accounts.difference_update(GENERIC_ACCOUNTS)
  return accounts | _local_hostnames()


class OutboundText:
  """Recognize filesystem paths and redact local identities in outbound text."""

  def __init__(self, workspace):
    self.root = Path(workspace).resolve()
    self.header_tag = None
    # A known root may contain whitespace even when the agent did not quote it.
    roots = {str(self.root), str(Path(workspace).absolute()), str(Path.home())}
    prefixes = [re.escape(p) for p in sorted(roots, key=len, reverse=True) if len(p) > 1]
    # A bare slash is punctuation and a single slash token can be a command. Local roots,
    # drive/UNC paths, file URIs and home paths are unambiguous without another segment.
    filesystem_uri = r'(?i:(?:file|smb|nfs)://)(?:\[[\w.:%-]{1,128}\](?::\d+)?)?'
    explicit = [*prefixes, filesystem_uri, r'~(?:[\w.-]+)?[/\\]', r'[A-Za-z]:[/\\]', r'\\\\', r'//(?=[^/])']
    word = r"""[^\s"'`<>()\[\]{},;!?]"""
    known = '|'.join(explicit)
    quoted = '|'.join([rf'(?P<quoted_known>{known})', r"""/(?=[^/\s"'`][^/"'`\r\n]*/)"""])
    self.paths = re.compile(
      rf"""(?P<quote>["'`])(?P<quoted>(?:{quoted})[^\r\n]*?)(?P=quote)"""
      rf"""|(?P<url>\b(?:https?|ftp)://{word}+)"""
      rf"""|(?<![A-Za-z0-9_./\\])(?P<bare>(?:(?P<known>{known})|/(?={word})){word}*)""",
      re.IGNORECASE if os.name == 'nt' else 0)
    self.next_word = re.compile(rf"""[ \t]+(?![/\\~]|[A-Za-z]:|[A-Za-z]+://)({word}+)""")
    self._names = self._roots = None

  def _path(self, raw):
    if raw.lower().startswith('file://'):
      from urllib.parse import unquote, urlsplit
      try:
        uri = urlsplit(raw)
      except ValueError:
        return '<outside workspace>'
      if uri.netloc and uri.netloc.lower() != 'localhost':
        return '<outside workspace>'
      raw = unquote(uri.path)
      if os.name == 'nt' and re.match(r'^/[A-Za-z]:/', raw):
        raw = raw[1:]
    path = Path(raw)
    if raw.startswith('~') or not path.is_absolute() or os.path.normcase(path.anchor) != os.path.normcase(self.root.anchor):
      return '<outside workspace>'
    try:
      relative = path.resolve().relative_to(self.root)
    except (ValueError, OSError, RuntimeError):
      return '<outside workspace>'
    return relative.as_posix() if relative.parts else '<workspace>'

  def _render_path(self, raw, *, explicit):
    if not explicit:
      if self._roots is None:
        self._roots = _posix_roots() | UNIX_ROOTS
      # An unknown top-level component is commonly an API route or a regular expression.
      if raw[1:].partition('/')[0].casefold() not in self._roots:
        return raw
    return self._path(raw)

  def hide_tag(self, text):
    return text.replace(self.header_tag, TAG_REDACTION) if self.header_tag else text

  def redact_turn(self, transcript, step_offsets):
    redacted = self.hide_tag(transcript)
    if redacted == transcript or len(step_offsets) == 1:
      return redacted, step_offsets

    # Map step boundaries into the redacted transcript. A tag is indivisible:
    # a step inside it puts the whole placeholder in the segment where the tag ends.
    tag = self.header_tag
    matches = re.finditer(re.escape(tag), transcript)
    match = next(matches, None)
    removed = 0
    mapped = []
    for offset in step_offsets:
      while match is not None and match.end() <= offset:
        removed += len(tag) - len(TAG_REDACTION)
        match = next(matches, None)
      if match is not None and match.start() < offset:
        offset = match.start()
      mapped.append(offset - removed)
    return redacted, mapped

  def clean(self, text, *, partial=False, keep_paths=False, prose_filter=None, keep_accounts=False):
    if not text:
      return ''
    text = self.hide_tag(text)
    if keep_accounts:
      names = sorted(_local_hostnames(), key=len, reverse=True)
    else:
      if self._names is None:
        self._names = sorted(_local_identities(prose=True), key=len, reverse=True)
      names = self._names
    if partial:
      # The last token can be half a path, account name or hex header tag. Wait for its delimiter.
      # Also hold prefixes of multiword identities when a chunk ends at an internal space.
      end = len(text)
      while end and not text[end - 1].isspace() and text[end - 1] not in '。！？；，':
        end -= 1
      text = text[:end]
      folded = text.casefold()
      for name in names:
        for space in re.finditer(r'\s+', name):
          if folded.endswith(name[:space.end()]):
            text = text[:-space.end()]
            folded = text.casefold()

    def prose(value):
      for name in names:
        pattern = r'(?<![A-Za-z0-9])' + re.escape(name) + r'(?![A-Za-z0-9])'
        value = re.sub(pattern, '<redacted>', value, flags=re.IGNORECASE)
      return prose_filter(value) if prose_filter is not None else value

    parts = []
    cursor = 0
    for match in self.paths.finditer(text):
      if match.start() < cursor or match['url']:
        continue
      gap = text[cursor:match.start()]
      parts.append(prose(gap) if keep_paths else gap)
      cursor = match.end()
      if match['quote']:
        path = match['quoted'] if keep_paths else self._render_path(match['quoted'], explicit=bool(match['quoted_known']))
        parts.append(match['quote'] + path + match['quote'])
        continue
      raw = match['bare']
      if not match['known'] and raw.rstrip('.:') in ('/plan', '/status', '/compact'):
        parts.append(raw)
        continue
      # Unquoted filesystem names may span several words. Extend up to the last new separator
      # or filename, stopping at punctuation or the start of a separate absolute path.
      scanned = cursor
      token = raw
      while not token.endswith(('.', ':')) and not (keep_paths and re.search(r'\.\w+$', token)):
        following = self.next_word.match(text, scanned)
        if not following:
          break
        token = following[1]
        scanned = following.end()
        component = token.rstrip('.:')
        if ('/' in component or '\\' in component
            or (re.search(r'\.\w+$', component) and not (keep_paths and '.' in component.partition('.')[2]))):
          cursor = scanned
      raw = text[match.start():cursor]
      path = raw.rstrip('.:')
      known_path = match['known'] or '/' in path[1:] or (keep_paths and path[1:].casefold() in UNIX_ROOTS)
      # A one-segment slash token can still become a multiword absolute path in the next chunk.
      unfinished = partial and not text[scanned:].strip() and not token.endswith(('.', ':'))
      if known_path:
        parts.append(raw if keep_paths else
                     self._render_path(path or raw, explicit=bool(match['known'])) + raw[len(path or raw):])
      elif not unfinished:
        parts.append(prose(raw) if keep_paths else raw)
      if unfinished:
        cursor = len(text)
        break
    parts.append(prose(text[cursor:]) if keep_paths else text[cursor:])
    rendered = ''.join(parts)
    return rendered if keep_paths else prose(rendered)


def relative_target(raw, workspace, *, hide_tag=None):
  if not isinstance(raw, str) or not raw or '://' in raw:
    return ''
  # A tool location is a structured path. Discard command-like input even if a
  # provider mislabels it as a location. Normal paths may contain spaces.
  if raw.startswith(('~', '$', '`')) or re.search(r'\s(?:/|--?\w|[A-Za-z]:)|[|;&<>`]', raw):
    return ''
  if any(unicodedata.category(c).startswith('C') for c in raw):
    return ''
  if '@' in raw or re.match(r'^[^/\\:]{2,}:', raw):
    return ''
  root = Path(workspace).resolve()
  try:
    path = Path(raw)
    windows = PureWindowsPath(raw)
    if (windows.drive or windows.root) and not path.is_absolute():
      return '<outside workspace>'
    if path.is_absolute() and os.path.normcase(path.anchor) != os.path.normcase(root.anchor):
      return '<outside workspace>'
    relative = (root / path).resolve().relative_to(root)
    private = _local_identities()
    if any((name in part if len(name) >= 3 else name == part)
           for part in map(str.casefold, relative.parts) for name in private):
      return ''
    target = relative.as_posix()
  except (ValueError, OSError, RuntimeError):
    return '<outside workspace>'
  if hide_tag is not None:
    target = hide_tag(target)
  # The cache keeps the validated path whole. Emission clips a separate copy.
  return target


DEFAULT_SHOW_PROGRAM_NAMES = True
GENERIC_COMMAND = 'Ran a command'
FIRST_WORD = re.compile(r'''[ \t]*(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s'"]+))(?=\s|$)''')
HEADLINE = re.compile(r'\*\*([^*\r\n]+)\*\*')


def command_program(raw):
  """Read only the executable token from a structured execute call."""
  if not isinstance(raw, dict):
    return ''
  command = raw.get('command', raw.get('CommandLine', raw.get('argv')))
  if isinstance(command, list) and command and isinstance(command[0], str):
    word = command[0]
    literal = True
  elif isinstance(command, str):
    match = FIRST_WORD.match(command)
    if not match:
      return ''
    word = next(part for part in match.groups() if part is not None)
    literal = match[1] is not None or match[2] is not None
  else:
    return ''
  # A shell expression with a slash is not an executable path.
  if not literal and re.search(r'[(){}\[\];&|<>]', word):
    return ''
  if re.search(r"[$`=*?!%\x00-\x1f]", word) or '://' in word:
    return ''
  name = re.split(r'[/\\]', word)[-1]
  return name if PROGRAM.fullmatch(name) and name not in ('.', '..') else ''


HEADLINE_LIMIT = 4096
LINE_END = re.compile(r'[\r\n]')
LEADING_NEWLINES = re.compile(r'[\r\n]*')


def safe_title(value):
  if not isinstance(value, str) or len(value) > HEADLINE_LIMIT:
    return ''
  if any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in value):
    return ''
  return value.strip()


class ThoughtHeadline:
  """Only the opening, newline-terminated bold line of an ACP thought may be its label."""
  def __init__(self):
    self.seen = set()
    self.sealed = set()
    self.current = None
    self.ambiguous = False
    self.line = None

  def discard_partial(self):
    """Drop a headline that has not yet reached its closing newline."""
    if self.line is not None:
      self.sealed.add(self.current)
      self.line = None

  def suppress(self, update):
    """A thought inside an unchecked window is not buffered and cannot resume."""
    ident = update.get('messageId')
    valid = ident is None or (isinstance(ident, str) and 0 < len(ident) <= 256)
    mixed = self.seen and ((ident is None) != (self.current is None))
    if not valid or mixed or (ident not in self.seen and len(self.seen) >= 256):
      self.ambiguous = True
      self.line = None
      return
    if self.line is not None:
      self.sealed.add(self.current)
      self.line = None
    self.seen.add(ident)
    self.sealed.add(ident)
    self.current = ident

  def feed(self, update):
    # None preserves the summary; '' selects Working. Once framing is lost,
    # subsequent chunks cannot restore it. ACP notices remain independently public.
    if self.ambiguous:
      return None
    ident = update.get('messageId')
    if (ident is None or isinstance(ident, str)) and ident in self.sealed:
      return None
    valid = ident is None or (isinstance(ident, str) and 0 < len(ident) <= 256)
    mixed = self.seen and ((ident is None) != (self.current is None))
    if not valid or mixed or (ident not in self.seen and len(self.seen) >= 256):
      self.ambiguous = True
      self.line = None
      return ''

    result = None
    if ident not in self.seen:
      self.seen.add(ident)
      self.current = ident
      self.line = ''
      result = ''
    elif ident != self.current or self.line is None:
      return None  # Late continuation, or the opening of this message is already settled.

    content = update.get('content')
    if not isinstance(content, dict) or content.get('type') != 'text' or not isinstance(content.get('text'), str):
      self.line = None
      return ''
    annotations = content.get('annotations')
    if annotations is not None:
      audience = annotations.get('audience') if isinstance(annotations, dict) else []
      if audience is not None and (not isinstance(audience, list) or 'user' not in audience):
        self.line = None
        return ''

    chunk = content['text']
    start = 0 if self.line else LEADING_NEWLINES.match(chunk).end()
    if start == len(chunk):
      return result
    limit = min(len(chunk), start + HEADLINE_LIMIT - len(self.line) + 1)
    newline = LINE_END.search(chunk, start, limit)
    candidate = self.line + chunk[start:newline.start() if newline else limit]
    if len(candidate) > HEADLINE_LIMIT or (candidate != '*' and not candidate.startswith('**')):
      self.line = None
      return ''
    if newline is None:
      self.line = candidate
      return result
    self.line = None
    title = HEADLINE.fullmatch(candidate.rstrip(' '))
    return safe_title(title[1]) if title else ''


_GENERIC_RICH_TITLES = frozenset((
  'read', 'edit', 'write', 'delete', 'move', 'execute', 'search', 'fetch',
  'think', 'plan', 'bash', 'shell', 'terminal', 'grep', 'glob',
  'read a file', 'read file', 'edited a file', 'edit file', 'deleted a file',
  'moved a file', 'ran a command', 'run command', 'used a tool',
  'searched files', 'search files', 'searched the web', 'fetched a page', 'thinking',
  'file', 'file read', 'file edit', 'file write', 'file delete', 'file move',
))
_FILE_PLACEHOLDER = re.compile(r'(?i)(?:file|read|edit|write|delete|move)(?:\s+(?:a\s+)?file)?\s*(?:\.{3,}|…|<[^>]+>)')
_FILE_ACTION_TITLE = re.compile(
  r'(?i)(?:file|read|reading|edit|editing|write|writing|delete|deleting|move|moving)\s+')


def _file_target_title(title, update, args):
  """Recognize titles that only repeat the tool's structured file target."""
  prefix = _FILE_ACTION_TITLE.match(title)
  if not prefix:
    return False
  target = title[prefix.end():].strip("'\"`").replace('\\', '/')
  return any(target in (path.replace('\\', '/'), PureWindowsPath(path).name)
             for path in private_progress.path_values(update, args, moves=True)
             if isinstance(path, str) and path)


def _tool_kind(top_kind, nested_kind):
  # A nested x.ai/tool kind wins over a generic top-level kind. agy has no such meta.
  if nested_kind == 'web_fetch':
    return 'fetch'
  if isinstance(nested_kind, str) and nested_kind in TOOL_KINDS:
    return nested_kind
  if isinstance(top_kind, str) and top_kind in TOOL_KINDS:
    return top_kind
  return None


def _tool_name_key(name):
  # Only equality is needed across updates. Keep provider metadata out of the step cache.
  if not isinstance(name, str) or not name:
    return ''
  return hashlib.sha256(name.strip().encode('utf-8', 'surrogatepass')).hexdigest()


def _tool_target(update, raw, workspace, hide_tag, steps):
  """None means this update omitted the target; an empty string means the supplied path was rejected."""
  path = next((value for value in private_progress.path_values(update, raw if isinstance(raw, dict) else {})
               if isinstance(value, str) and value), None)
  if path is None:
    return None
  target = relative_target(path, workspace, hide_tag=hide_tag)
  if steps is not None and target and target != '<outside workspace>':
    target = steps.filter.redact_cleaned(target)
  return target


def _codex_command_intent(actions, workspace, purpose):
  """Inspect parsed operations for credentials and return the first usable label."""
  if not isinstance(actions, list) or purpose.opaque:
    return ''
  if len(actions) > 8:
    # An action past the inspection limit can still appear in the command.
    purpose.opaque = True
    return ''
  label = ''
  for action in actions:
    if not isinstance(action, dict):
      continue
    kind = action.get('type')
    if kind not in ('read', 'listFiles', 'search'):
      continue
    target = private_progress.paths({}, {'path': action.get('path')}, workspace, purpose)
    query = purpose.sanitize(action.get('query'), summary=True) if kind == 'search' else ''
    if purpose.opaque:
      return ''
    if label:
      continue
    if kind == 'read':
      label = f'Read {target}' if target else 'Read a local file'
    elif kind == 'listFiles':
      label = f'Listed files in {target}' if target and target != '.' else 'Listed files'
    elif query and purpose._field_ok(query):
      label = f'Searched for {query} in {target}' if target and target != '.' else f'Searched for {query}'
    else:
      label = f'Searched files in {target}' if target and target != '.' else 'Searched local files'
  return label


def _web_details(update, steps, tool, previous):
  raw = update.get('rawInput')
  args = raw if isinstance(raw, dict) else {}
  purposes = steps.filter
  if tool == 'fetch':
    if 'url' not in args:
      return {}
    if steps.local_names is None:
      steps.local_names = _local_identities()
    url = args['url']
    if purposes.rich:
      value = (private_progress.scrub(url, purposes) if isinstance(url, str) and
               url.lower().startswith(('http://', 'https://')) and private_progress.URL.fullmatch(url) else '')
      return {'detail': value if value != '…' else ''}
    if isinstance(url, str) and len(url) > 8192:
      purposes.opaque = True
    if purposes.opaque:
      return {'web_value': ''}
    private = steps.local_names | purposes.secrets | {purposes.text.header_tag}
    return {'web_value': websteps.public_domain(url, private, remember=purposes.remember_web)}

  if update['sessionUpdate'] == 'tool_call' and args.get('variant') == 'WebSearch':
    return {'grok_search': steps.find(update['toolCallId']) is None}
  if previous and previous.grok_search:
    if previous.status != 'active' or update.get('status') != 'completed':
      return {}
    output = update.get('rawOutput')
    action = output.get('action') if isinstance(output, dict) else None
    if not isinstance(action, dict) or action.get('type') != 'search':
      return {}
    query = action.get('query')
  else:
    query = next((args[k] for k in ('query', 'q', 'search_query') if isinstance(args.get(k), str)
                  and args[k].strip()), None)
  if not isinstance(query, str) or not query.strip():
    return {}
  if purposes.rich:
    value = private_progress.scrub(query, purposes)
    if len(query) <= 4096:
      credentials = websteps.query_credentials(query)
      inferred = websteps.opaque_credentials(query)
      withheld = bool(not value or value != query.strip() or credentials or inferred or
                      (previous and previous.withheld))
      purposes.remember_web(query)
      if withheld:
        purposes.remember_secrets({query} | {v.casefold() for v in inferred if len(v) >= 5}, inferred=True)
        purposes.remember_secrets({v.casefold() for v in credentials if len(v) >= 5})
        purposes._seal()
    else:
      purposes.opaque = True
      withheld = True
    return {'detail': '' if withheld else value, 'withheld': withheld}
  value, withheld = purposes.query(query, withheld=bool(previous and previous.withheld))
  return {'web_value': value, 'withheld': withheld}


def _reclassify_web_kind(tool_kind, update, raw):
  args = raw if isinstance(raw, dict) else {}
  title = update.get('title').strip() if isinstance(update.get('title'), str) else ''
  has_url = isinstance(args.get('url'), str) and bool(args['url'].strip())
  has_query = any(isinstance(args.get(k), str) and bool(args[k].strip()) for k in ('query', 'q', 'search_query'))
  if tool_kind == 'fetch' and ((has_query and not has_url) or (title == 'WebSearch' and not has_url)):
    return 'search'
  if tool_kind in (None, 'other') and (has_url or title == 'FetchURL' or title.startswith('Fetching: ')):
    return 'fetch'
  return tool_kind


def normalize(update, workspace, *, hide_tag=None, show_program_names=DEFAULT_SHOW_PROGRAM_NAMES, thought=None,
              steps=None, codex_web=False):
  """Return zero or more events; a tool may arrive already completed."""
  owner_sink = getattr(steps, '_owner_sink', None) if steps is not None else None
  if owner_sink is not None:
    owner_summary, owner_thought = owner_sink
    for oev in normalize(
      update, workspace, hide_tag=hide_tag, show_program_names=show_program_names,
      thought=owner_thought, steps=owner_summary.steps, codex_web=codex_web,
    ):
      owner_summary.consume(oev)
  kind = update.get('sessionUpdate')
  if steps is not None:
    steps.latest_thought = kind == 'agent_thought_chunk'
    steps.filter.show_program_names = show_program_names
    if steps.guest and kind in ('agent_thought_chunk', 'notice'):
      return []
  if kind == 'notice':
    # ACP defines this title as public plain text. Descriptions and metadata stay local.
    return [{'kind': 'activity.notice', 'text': safe_title(update.get('title'))}]
  if kind == 'agent_thought_chunk':
    if thought is not None and steps is not None and steps.unresolved_commands:
      thought.suppress(update)
      # Empty text drops shared copy from this window without keeping the chunk.
      return [{'kind': 'activity.headline', 'text': ''}]
    headline = thought.feed(update) if thought is not None else ''
    return [] if headline is None else [{'kind': 'activity.headline', 'text': headline}]
  if kind == 'agent_message_chunk':
    content = update.get('content')
    if isinstance(content, dict) and content.get('type') == 'text' and isinstance(content.get('text'), str):
      return [{'kind': 'message.delta', 'text': content['text']}]
  if kind in ('tool_call', 'tool_call_update'):
    ident = update.get('toolCallId')
    if not isinstance(ident, str) or not ident:
      return []
    guardrail_extra = {}
    g_key = update.get('_guardrail_key')
    if isinstance(g_key, str) and g_key:
      guardrail_extra['_guardrail_key'] = g_key
    g_tag = update.get('_guardrail_tag')
    if isinstance(g_tag, str) and g_tag:
      guardrail_extra['_guardrail_tag'] = g_tag
    if steps is not None and steps.guest:
      meta = update.get('_meta')
      nested = meta.get('x.ai/tool') if isinstance(meta, dict) else None
      tool = _tool_kind(update.get('kind'), nested.get('kind') if isinstance(nested, dict) else None) or 'other'
      if kind == 'tool_call' or (not steps.find(ident) and update.get('status') in ('completed', 'failed')):
        events = [{'kind': 'tool.started', 'id': ident, 'name': tool, 'tool_kind': tool, 'target': '', **guardrail_extra}]
      else:
        events = [{'kind': 'tool.intent', 'id': ident, 'intent': '', 'tool_kind': tool, **guardrail_extra}]
        if codex_web:
          events[0]['web_kind'] = tool
      if update.get('status') in ('completed', 'failed'):
        events.append({'kind': 'tool.finished', 'id': ident, 'ok': update['status'] == 'completed', **guardrail_extra})
      return events
    events = []
    details = {}
    raw = update.get('rawInput')
    meta = update.get('_meta')
    nested = meta.get('x.ai/tool') if isinstance(meta, dict) else None
    provider_tool = nested if isinstance(nested, dict) else {}
    resolved_kind = _tool_kind(update.get('kind'), provider_tool.get('kind'))
    previous = steps.find(ident) if (steps is not None and kind == 'tool_call_update') else None
    base_kind = previous.kind if (previous is not None and previous.kind != 'other' and not codex_web) else resolved_kind
    reclassified = _reclassify_web_kind(base_kind or resolved_kind, update, raw)
    tool_kind = reclassified
    if reclassified is not None and reclassified != resolved_kind:
      resolved_kind = reclassified
    if (kind == 'tool_call_update' and reclassified is not None
        and ((previous is not None and reclassified != previous.kind)
             or (steps is None and reclassified in websteps.LABELS))):
      details['step_kind'] = reclassified
    if steps is not None and steps.filter.rich:
      purpose = steps.filter
      args = raw if isinstance(raw, dict) else {}
      private_progress.remember_arguments(args, purpose)
      # Inspect parsed fields even when commentary or an earlier intent wins.
      parsed_intent = ''
      if tool_kind == 'execute':
        parsed_intent = _codex_command_intent(update.get('codexCommandActions'), workspace, purpose)
      local_query = next((args[k] for k in ('pattern', 'Pattern', 'Query') if isinstance(args.get(k), str) and args[k].strip()), '')
      if not codex_web and local_query and (
          tool_kind in ('local_search', 'search')
          or (tool_kind == 'read' and isinstance(args.get('pattern'), str) and args['pattern'].strip())
      ):
        if previous is not None and previous.kind != 'local_search':
          details['step_kind'] = 'local_search'
        resolved_kind = tool_kind = 'local_search'
        query = private_progress.scrub(local_query, purpose)
        root = args.get('SearchPath') or args.get('path')
        target = private_progress.paths({}, {'path':root}, workspace, purpose) if root else ''
        details['detail'] = private_progress.scrub(f'{query} — {target}' if target else query, purpose)
      elif tool_kind in websteps.LABELS:
        details.update(_web_details(update, steps, tool_kind, previous))
      elif tool_kind in ('read', 'edit', 'move', 'delete'):
        if args or update.get('locations'):
          value = private_progress.paths(update, args, workspace, purpose)
          if value:
            details['detail'] = value
      elif tool_kind == 'execute' and args:
        if any(key in args for key in ('command', 'CommandLine', 'argv')):
          details['detail'], details['inline_powershell'] = private_progress.command(args, purpose)
          details['command_checked'] = True
      elif tool_kind in (None, 'other'):
        value = private_progress.tool(update, args, provider_tool, purpose)
        if value:
          details['detail'] = value
      name_key = _tool_name_key(provider_tool.get('name'))
      if name_key:
        details['provider_name_key'] = name_key
      elif previous is not None:
        name_key = previous.provider_name_key
      if not details.get('withheld') and not (previous and previous.withheld):
        raw_intent = ''
        for key in ('toolSummary', 'description'):
          val = args.get(key)
          if isinstance(val, str) and val.strip():
            raw_intent = val
            break
        from_title = False
        if not raw_intent and tool_kind in TOOL_KINDS and tool_kind not in ('execute', 'other', 'search', 'fetch'):
          title = update.get('title')
          if isinstance(title, str):
            stripped_title = title.strip()
            has_bare_path = (' ' not in stripped_title and ('/' in stripped_title or '\\' in stripped_title))
            if (stripped_title
                and (not name_key or _tool_name_key(stripped_title) != name_key)
                and not re.fullmatch(r'[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+', stripped_title)
                and len(stripped_title.split()) >= 2
                and stripped_title.lower() not in _GENERIC_RICH_TITLES
                and not _FILE_PLACEHOLDER.fullmatch(stripped_title)
                and not (tool_kind in ('read', 'edit', 'delete', 'move')
                         and _file_target_title(stripped_title, update, args))
                and not stripped_title.startswith(('/', '~', './', '../'))
                and not PureWindowsPath(stripped_title).drive
                and not has_bare_path):
              raw_intent = stripped_title
              from_title = True
        if raw_intent and not _FILE_PLACEHOLDER.fullmatch(raw_intent.strip()):
          scrubbed_intent = private_progress.scrub(raw_intent, purpose, summary=True, keep_paths=True)
          if scrubbed_intent and purpose.web_values:
            scrubbed_intent = websteps.redact_values(scrubbed_intent, purpose.web_values)
          min_words = 2 if from_title else 1
          if (scrubbed_intent and len(re.findall(r'[^\W_]+', scrubbed_intent)) >= min_words
              and (not from_title or (len(scrubbed_intent.split()) >= 2 and purpose._field_ok(scrubbed_intent)))):
            details['intent'] = scrubbed_intent
        if not details.get('intent') and not (previous and previous.intent):
          intent = private_progress.intent(update.get('progressIntent'), purpose)
          if not intent and details.get('detail') and not details.get('inline_powershell'):
            intent = parsed_intent
          if intent and not purpose.opaque:
            details['intent'] = intent
      if purpose.opaque and 'detail' in details:
        # Intent may seal the turn after the command details were scrubbed.
        details['detail'] = ''
    elif steps is not None and not steps.guest:
      purposes = steps.filter
      # Unstructured input can supply rejection tokens, but does not identify an execute command.
      command_checked = purposes.command(raw) and isinstance(raw, dict)
      if command_checked:
        details['command_checked'] = True
      if (thought is not None and kind == 'tool_call' and not command_checked
          and resolved_kind not in ('read', 'edit', 'delete', 'move', 'search', 'fetch', 'think', 'plan')):
        thought.discard_partial()
      # Cache the full validated source. safe() clips a separate display copy.
      intent = ''
      if tool_kind in websteps.LABELS:
        if not steps.guest:
          details.update(_web_details(update, steps, tool_kind, previous))
      elif isinstance(raw, dict):
        intent = purposes.validated(raw.get('toolSummary') or raw.get('description'))
      name_key = _tool_name_key(provider_tool.get('name'))
      if name_key:
        details['provider_name_key'] = name_key
      elif previous is not None:
        name_key = previous.provider_name_key
      if not intent and tool_kind in TOOL_KINDS and tool_kind not in ('execute', 'other', 'search', 'fetch'):
        title = update.get('title')
        if (isinstance(title, str) and (not name_key or _tool_name_key(title) != name_key)
            and title.strip().lower() not in _GENERIC_RICH_TITLES and not _FILE_PLACEHOLDER.fullmatch(title.strip())
            and not re.fullmatch(r'[a-z]+(?:_[a-z]+)+', title.strip())):
          intent = purposes.validated(title)
      if intent:
        details['intent'] = intent
    if (steps is None or (not steps.guest and not steps.filter.rich)) and ((kind == 'tool_call' and tool_kind in ('read', 'edit', 'delete', 'move'))
        or (steps is not None and tool_kind in ('read', 'edit'))):
      target = _tool_target(update, raw, workspace, hide_tag, steps)
      if target is not None:
        details['target'] = target
    if kind == 'tool_call' or (steps and steps.filter.rich and not previous and resolved_kind and
                               update.get('status') in ('completed', 'failed')):
      tool = resolved_kind or 'other'
      # Free-form titles may contain shell commands, paths or output.
      event = {'kind': 'tool.started', 'id': ident, 'name': tool, 'tool_kind': tool, 'target': '',
               **details, **guardrail_extra}
      if tool == 'execute' and show_program_names:
        program = command_program({'command':details['detail']} if details.get('detail') else update.get('rawInput'))
        event['program'] = steps.filter.visible_token(program) if steps and steps.filter.rich else program
      events.append(event)
    elif show_program_names and 'rawInput' in update and resolved_kind in (None, 'execute'):
      # Some ACP providers attach arguments after the initial tool_call.
      program = command_program({'command':details['detail']} if details.get('detail') else update['rawInput'])
      if steps and steps.filter.rich:
        program = steps.filter.visible_token(program)
      if program:
        events.append({'kind': 'tool.program', 'id': ident, 'program': program})
    if codex_web:
      details['web_kind'] = resolved_kind
    if ((steps is not None or codex_web or 'step_kind' in details or guardrail_extra)
        and kind == 'tool_call_update'
        and (details or 'rawInput' in update or resolved_kind or guardrail_extra)):
      events.append({'kind': 'tool.intent', 'id': ident, 'intent': '', 'tool_kind': tool_kind or 'other',
                     **details, **guardrail_extra})
    if update.get('status') in ('completed', 'failed'):
      events.append({'kind': 'tool.finished', 'id': ident, 'ok': update['status'] == 'completed', **guardrail_extra})
    return events
  if kind == 'plan':
    entries = update.get('entries')
    if steps and steps.guest and isinstance(entries, list):
      entries = [{'status': item.get('status')} for item in entries if isinstance(item, dict)]
    return [{'kind': 'plan', 'entries': entries if isinstance(entries, list) else []}]
  if kind == 'usage_update':
    usage = {k: update[k] for k in ('used', 'size') if type(update.get(k)) is int}
    return [{'kind': 'usage', 'usage': usage}]
  return []


def _bounded(text, units, *, tail=False):
  """Lyra's web client budgets UTF-16 units. Never cut a surrogate pair."""
  data = text.encode('utf-16-le', errors='replace')
  window = data[-2 * units:] if tail else data[:2 * units]
  return window.decode('utf-16-le', errors='ignore')


class Summary:
  """Per-turn filter. Only progress() and reply are intended for transmission."""

  def __init__(self, clock=time.monotonic, *, workspace=None, guest=False, tagged=False, audience=None,
               owner_dm=False, operational=False, prior_filter=None, allow_silent_guest_denial=None):
    self.owner_dm = owner_dm and not guest
    self.operational = not guest and (self.owner_dm or operational is True)
    self._prior_filter = prior_filter
    self.guest = guest
    self.allow_silent_guest_denial = bool(guest) if allow_silent_guest_denial is None else bool(allow_silent_guest_denial)
    self.audience = audience
    if audience is not None and (guest or audience != 'private'):
      self.audience = 'coarse'
    self.tagged = tagged
    self.clock = clock
    self.text = OutboundText(workspace if workspace is not None else Path.cwd())
    self._owner_sink = None
    self._break_in_label = None
    self._reset()

  def set_owner_sink(self, owner_summary):
    self._owner_sink = (owner_summary, ThoughtHeadline()) if owner_summary is not None else None
    self.steps._owner_sink = self._owner_sink

  def mark_break_in(self, label='Break in'):
    """Mark this turn as a live break-in so progress starts with Break in."""
    self._break_in_label = label
    self.steps.break_in_label = label
    self._dirty = True

  def _reset(self):
    self.steps = WorkSteps(self.text, self.guest or self.audience == 'coarse',
                           rich=self.audience == 'private', fixed_header=self.audience == 'coarse')
    self.steps.filter.operational = self.operational
    if self._prior_filter is not None:
      self.steps.filter.inherit_credentials(self._prior_filter)
    self.steps.break_in_label = self._break_in_label
    if self._owner_sink is not None:
      self._owner_sink = (self._owner_sink[0], ThoughtHeadline())
      self.steps._owner_sink = self._owner_sink
    self.tools = OrderedDict()
    self.plan = []
    self.headline = None
    self.has_notice = False
    self.chunks = []
    self._step_offsets = [0]
    self._text_length = 0
    self.last_denial = None
    self._denial_step = -1
    self.silent_guest_denial = False
    self._final_transcript = None
    self._final_progress = None
    self._has_final_answer = False
    self.reply = self._last = self._sent = None
    self._dirty = bool(self._break_in_label)
    self._closed = self._closed_by_error = self.error_notice = False
    self.error_kind = None

  def force_error(self, error_kind):
    """Replace any resolved draft with a fixed neutral error notice."""
    self._reset()
    self._closed = self._closed_by_error = True
    self.error_kind = error_kind
    self.reply = ERROR_REPLIES.get(error_kind, ERROR_REPLY)
    self.error_notice = True

  def restrict_operations(self):
    # A later check-in can withdraw the shared-chat capability during a running turn.
    if self.operational and not self.owner_dm:
      self.operational = self.steps.filter.operational = False
      self._sent = None
      self._dirty = True

  def restrict_progress(self):
    """Drop private display state, preserving active call identities for later completions."""
    if self.audience == 'coarse':
      return
    old = self.steps
    self.audience = 'coarse'
    self._break_in_label = None
    self.steps = WorkSteps(self.text, True, fixed_header=True)
    self.steps.filter.inherit_credentials(old.filter)
    self.steps.break_in_label = None
    if self._owner_sink is not None:
      self.steps._owner_sink = self._owner_sink
    for ident, step in sorted((*old.recently_finished.items(), *old.active.items()), key=lambda pair: pair[1].order):
      self.steps.consume({'kind': 'tool.started', 'id': ident, 'tool_kind': step.kind})
      if step.status != 'active':
        self.steps.finish(ident, self.steps.find(ident), step.status)
    self.tools.clear()
    self.plan.clear()
    self.headline = self._sent = None
    self._dirty = True

  def _command_label(self, program):
    program = self.text.clean(program)
    return f'Ran `{program}`' if PROGRAM.fullmatch(program) else GENERIC_COMMAND

  def _tool(self, ident, status, label):
    if not isinstance(ident, str) or not ident:
      return
    self.tools[ident] = (status, label)
    self.tools.move_to_end(ident)
    if len(self.tools) > 12:
      self.tools.popitem(last=False)
    self._dirty = True

  def _denial_reply(self):
    tool, policy = self.last_denial
    if self.guest:
      return guest_denial(policy)
    action = DENIED_ACTIONS.get(tool, 'that tool action')
    setting = POLICY_LABELS.get(policy, 'current')
    return (f"Stopped: this host's {setting} setting doesn't allow {action}. "
            "Ask the host owner for more access, or ask again without that step.")

  def _last_narration(self, transcript, offsets, *, before, ignore_no_reply=False):
    limit = min(before, len(offsets) - 1)
    for step in range(limit - 1, -1, -1):
      segment = transcript[offsets[step]:offsets[step + 1]]
      substantive = strip_no_reply(segment) if ignore_no_reply else segment
      if substantive.strip():
        return self.clean_reply(segment).rstrip()
    return ''

  def reply_filter(self):
    source = self._owner_sink[0] if self._owner_sink else self
    return source.steps.filter

  def clean_reply(self, value):
    return private_progress.reply_text(value, self.reply_filter(), operational=self.operational)

  def _resolve_reply(self, transcript, *, cancel_reason=None, stop_reason=None, steer=None, errored=False):
    # One decision order for all providers: recorded cancel reason, then recorded denial,
    # then final answer text or the section 13.3 fallback.
    self.silent_guest_denial = False
    if cancel_reason is not None:
      self._has_final_answer = False
      return cancel_reply(cancel_reason, steer=steer)
    transcript, offsets = self.text.redact_turn(transcript, self._step_offsets)
    self._final_progress = self.text.clean(transcript)
    if self.last_denial is not None:
      if self.guest and self.allow_silent_guest_denial:
        end = offsets[-1]
        answer = self.clean_reply(transcript[end:])
        if not errored and answer.strip() and not is_no_reply(answer):
          self._has_final_answer = True
          if stop_reason == 'max_turn_requests':
            return answer.rstrip() + '\n' + STEP_END
          return answer
        self._has_final_answer = False
        self.silent_guest_denial = True
        return ''
      self._has_final_answer = False
      narration = self._last_narration(transcript, offsets, before=self._denial_step, ignore_no_reply=True)
      ending = self._denial_reply()
      return narration + '\n' + ending if narration else ending
    end = offsets[-1]
    answer = self.clean_reply(transcript[end:])
    self._has_final_answer = bool(answer.strip())
    if self._has_final_answer:
      if stop_reason == 'max_turn_requests':
        return answer.rstrip() + '\n' + STEP_END
      return answer
    narration = self._last_narration(transcript, offsets, before=len(offsets) - 1)
    if narration:
      return narration + '\n' + STEP_END
    return NO_TEXT

  def consume(self, event):
    kind = event['kind']
    if kind == 'turn.started':
      self._reset()
    elif self._closed and not (self._closed_by_error and kind == 'turn.finished' and event.get('cancel_reason') is not None):
      return
    self.steps.consume(event)
    if kind in ('tool.intent', 'tool.finished', 'activity.headline'):
      self._dirty = True
    if kind in ('tool.started', 'tool.finished', 'plan', 'approval.decided'):
      if self._text_length != self._step_offsets[-1]:
        self._step_offsets.append(self._text_length)
    if kind == 'plan':
      states = {'pending': 'pending', 'in_progress': 'active', 'completed': 'done'}
      self.plan = []
      self._dirty = True
      # Discard unverified text on arrival so a later command update cannot
      # release a plan or headline that echoed its arguments.
      if self.steps.unresolved_commands:
        return
      for entry in event['entries']:
        if not isinstance(entry, dict) or not isinstance(entry.get('content'), str):
          continue
        status = entry.get('status')
        if not isinstance(status, str) or status not in states:
          continue
        line = self.steps.filter.sanitize(entry['content'])
        if line:
          self.plan.append({'state': states[status], 'text': line})
          if len(self.plan) == 4:
            break
    elif kind == 'activity.notice' or (kind == 'activity.headline' and not self.has_notice):
      if self.steps.unresolved_commands:
        self.has_notice, self.headline = False, ''
      else:
        self.has_notice = kind == 'activity.notice'
        # Sanitize before the clip. Emission clips again after a later secret.
        self.headline = self.steps.filter.sanitize(event['text'])
      self._dirty = True
    elif kind == 'message.delta':
      self.chunks.append(event['text'])
      self._text_length += len(event['text'])
      if event['text'].strip() and self.headline == '':
        self.headline = None  # Public answer text can now replace the generic activity.
      self._dirty = True
    elif kind == 'tool.started' or (kind == 'tool.intent' and 'target' in event
                                    and self.tools.get(event['id'], (None,))[0] == 'active'):
      tool = event['tool_kind']
      name = tool if tool in TOOL_KINDS else 'other'
      if self.tools.get(event['id'], (None,))[0] != 'denied':
        if name in ('read', 'edit'):
          verb = 'Read' if name == 'read' else 'Edited'
          label = (verb + ' ' + self.text.hide_tag(event['target'])).rstrip()
        elif name == 'execute':
          label = self._command_label(event.get('program', ''))
        elif name == 'search':
          label = 'Searched'
        else:
          label = f'Used `{name}`'
        self._tool(event['id'], 'active', label)
    elif kind == 'tool.program':
      # Only an active execute call can have this label. Ignore unrelated or terminal ids.
      if self.tools.get(event['id']) == ('active', GENERIC_COMMAND):
        self._tool(event['id'], 'active', self._command_label(event['program']))
    elif kind == 'approval.decided' and event.get('denied'):
      tool = event.get('tool')
      name = tool if isinstance(tool, str) and tool in TOOL_KINDS else 'other'
      policy = event['policy']
      self.last_denial = (name, policy)
      if self._denial_step < 0:
        self._denial_step = len(self._step_offsets) - 1
      setting = POLICY_LABELS.get(policy, 'current policy')
      self._tool(event['id'], 'denied', f'Permission denied for `{name}` ({setting})')
    elif kind == 'tool.finished' and event['id'] in self.tools:
      state, label = self.tools[event['id']]
      if state != 'denied':
        self._tool(event['id'], 'done' if event['ok'] else 'failed', label)
    elif kind == 'message.final':
      if event.get('independent_final'):
        # Codex supplies a single final item, independent of earlier step offsets.
        self._step_offsets = [0]
      self._final_transcript = event['text']
      self._final_progress = self.text.clean(self._final_transcript)
      self.chunks.clear()
      self._dirty = True
    elif kind == 'error':
      err_kind = event.get('error_kind')
      if self.last_denial is not None and err_kind != 'verification_required':
        transcript = ''.join(self.chunks) if self._final_transcript is None else self._final_transcript
        self.reply = self._resolve_reply(transcript, errored=True)
        self.chunks.clear()
        self.error_kind = err_kind
        self._closed = self._closed_by_error = True
        return
      self.force_error(err_kind)
    elif kind == 'turn.finished':
      cause = event.get('cancel_reason')
      if cause is not None:
        if cause not in CANCEL_REPLIES:
          raise ValueError('unknown cancel cause')
        self._reset()
        self._closed = True
        self.reply = self._resolve_reply(
          '', cancel_reason=cause, stop_reason=event.get('stop_reason'), steer=event.get('steer_meta'),
        )
      else:
        transcript = ''.join(self.chunks) if self._final_transcript is None else self._final_transcript
        self.reply = self._resolve_reply(transcript, cancel_reason=None, stop_reason=event.get('stop_reason'))
        self.chunks.clear()
        self._closed = True

  def progress(self):
    now = self.clock()
    if not self._dirty or (self._last is not None and now - self._last < 3):
      return None
    self._dirty = False
    if self.audience is not None or self.guest or self.tagged:
      payload = self.steps.packet(tagged=self.tagged)
      if payload == self._sent:
        return None
      self._last, self._sent = now, payload
      return payload
    # Shared text has no call ID. Use the same turn-local evidence as tagged
    # cards, including after a call that never supplied its command finishes.
    if self.steps.unresolved_commands:
      snippet, plan = 'Working', []
    else:
      # Check the sanitizer again so a secret learned after caching is removed
      # before the legacy clip. Tags are omitted by this wire format, not redaction.
      if isinstance(self.headline, str):
        snippet = self.steps.filter.sanitize(self.headline)[:80]
      else:
        snippet = self.headline
      plan = []
      for item in self.plan:
        text = self.steps.filter.sanitize(item['text'])
        if text:
          plan.append({'state': item['state'], 'text': _bounded(text, 200)})
    if snippet == '':
      snippet = 'Working'
    if snippet is None:
      # Filter across ACP chunks before clipping. A cropped path can look relative.
      # Sanitize the cleaned text before the tail clip. The final answer stays separate.
      visible = self._final_progress
      if visible is None:
        visible = self.text.clean(''.join(self.chunks), partial=True)
      visible = self.steps.filter.redact_cleaned(visible)
      snippet = _bounded(visible.strip(), 300, tail=True)
    snippet = self.steps.web_header() or snippet
    payload = {'phase': 'working', 'bullets': plan}
    tail = ''
    if snippet:
      payload['summary'] = _bounded(snippet, 200)
      tail = snippet[len(payload['summary']):]
    slots = 12 - len(plan) - bool(tail)
    payload['bullets'].extend(self._legacy_bullets(slots))
    if tail:
      payload['bullets'].append({'state': 'active', 'text': tail})
    if payload == self._sent or (not self._sent and not snippet and not payload['bullets']):
      return None
    self._last, self._sent = now, payload
    return payload

  def _legacy_bullets(self, slots):
    rows = deque(maxlen=slots)
    def ordinary(status, label):
      shown = self.steps.filter.redact_cleaned(label)
      if shown:
        if status == 'failed':
          shown += ' (failed)'
        rows.append({'state': 'active' if status == 'active' else 'done', 'text': _bounded(shown, 200)})

    if not self.steps.has_web:
      for status, label in self.tools.values():
        ordinary(status, label)
      return rows

    # Collapse web runs before applying the row limit, using the same full
    # source and late-secret checks as tagged cards. Keep other legacy labels.
    by_order = {}
    for ident, entry in self.tools.items():
      step = self.steps.find(ident)
      if step:
        by_order[step.order] = entry
    web = deque(maxlen=slots)
    for step, count in self.steps.ordered_runs():
      if step.kind in websteps.LABELS and step.status != 'denied':
        self.steps.append_step(web, step, count)
        continue
      rows.extend(row.as_dict(tagged=False) for row in web)
      web.clear()
      if step.order in by_order:
        ordinary(*by_order[step.order])
    rows.extend(row.as_dict(tagged=False) for row in web)
    return rows
