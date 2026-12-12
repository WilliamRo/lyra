"""Project ACP activity into the negotiated live-card format. All filtering is per turn."""

from __future__ import annotations

from bisect import bisect_left
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from heapq import merge
from itertools import count
from pathlib import Path, PureWindowsPath
import re
import shlex
import unicodedata
from . import private_progress, websteps


PROGRAM = re.compile(r'[A-Za-z0-9._+-]{1,32}')
POLICY_LABELS = {'read_only': 'read-only', 'deny_all': 'no-tools', 'workspace_write': 'workspace-only',
                 'allow_all': 'allow-all', 'full_access': 'full-access'}
TOOL_KINDS = frozenset(('read', 'edit', 'delete', 'move', 'search', 'execute',
                        'think', 'fetch', 'switch_mode', 'other'))
KINDS = {'read', 'edit', 'search', 'fetch', 'think', 'plan'}
COARSE = {'execute': 'Ran a command', 'read': 'Read a file', 'edit': 'Edited a file',
          **websteps.LABELS, 'think': 'Thinking', 'plan': 'Plan'}
# Listed programs can appear in a command label. Only these subcommands are shown.
COMMAND_PROGRAMS = frozenset(('git', 'python3', 'pytest', 'npm', 'node', 'make', 'ls', 'grep', 'rg'))
COMMAND_PAIRS = {'git': frozenset(('status',)), 'npm': frozenset(('test',))}
SECRET_NAME = re.compile(r'(?i)token|secret|password|passwd|key|auth|credential')
WORD_RE = re.compile(r'[^\W_]+')
URL_RE = re.compile(r'(?i)\b(?:https?|ftp|file)://\S+')
# user@host covers a bare host as well as a dotted mailbox. The scheme words are not credentials.
# Sentence punctuation ends the match but is not part of the address.
USER_HOST_RE = re.compile(r'(?<![A-Za-z0-9._+-])[A-Za-z0-9._+-]+@[A-Za-z0-9.-]*[A-Za-z0-9](?![A-Za-z0-9])')
AUTH_HEADER_RE = re.compile(r'(?i)authorization:\s*(.*)$')
IPV4_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
IPV6_RE = re.compile(r'(?<![A-Za-z0-9:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![A-Za-z0-9:])')
HOST_RE = re.compile(r'\b(?:[A-Za-z0-9-]+\.){2,}[A-Za-z]{2,}\b')
AUTH_SCHEMES = frozenset(('bearer', 'basic'))
PATH_RE = re.compile(r'(?:~[/\\]|\.\.[/\\]|[A-Za-z]:[/\\]|[/\\])[^\s|;&$<>`]+|(?<!\S)[^\s|;&$<>`]*[/\\][^\s|;&$<>`]*')
FLAG_RE = re.compile(r'(?:^|\s)-\S')
BASE64_TOKEN = re.compile(r'[A-Za-z0-9+/]{20,}={0,2}')
HEX_TOKEN = re.compile(r'[0-9A-Fa-f]{20,}')


def _random_token(word):
  """A 20-character base64 or hex token counts only when it has letters and digits."""
  if not isinstance(word, str):
    return False
  if not (BASE64_TOKEN.fullmatch(word) or HEX_TOKEN.fullmatch(word)):
    return False
  return any(c.isalpha() for c in word) and any(c.isdigit() for c in word)


class PurposeFilter:
  """Redact private command values. Ordinary shared words stay readable."""
  def __init__(self, text, *, rich=False):
    self.text = text
    self.rich = rich
    self.operational = False
    self.secrets = set()
    self.reply_secrets = set()
    self.web_values = set()
    self.opaque = False
    self.reply_opaque = False
    self.pending = None
    self.pending_id = None
    self.show_program_names = True

  def inherit_credentials(self, prior):
    # Recovery and hook repair are continuations of the same reply.
    self.reply_opaque = prior.reply_opaque
    self.remember_secrets(prior.reply_secrets)

  def _seal(self):
    # Only sensitive values count. Command lines and ordinary words do not.
    if len(self.secrets) > 2048 or len(self.web_values) > 2048:
      self.opaque = True
      self.secrets.clear()
      self.web_values.clear()
    if len(self.reply_secrets) > 2048:
      self.reply_opaque = True
      self.reply_secrets.clear()

  def remember_web(self, value):
    if value and not self.opaque:
      self.web_values.update(websteps.value_forms(value))
      self._seal()

  def remember_secrets(self, values, *, inferred=False):
    """Progress masks all candidates. Replies mask credentials learned from explicit signals."""
    if not self.opaque:
      self.secrets.update(values)
    if not inferred and not self.reply_opaque:
      self.reply_secrets.update(unicodedata.normalize('NFC', value).casefold() for value in values)

  def _take_secret(self, value, *, inferred=False):
    if not isinstance(value, str):
      return
    value = value.strip().strip('\'"')
    if not value or value.startswith('-') or len(value) > 4096:
      return
    self.remember_secrets((value,), inferred=inferred)

  def _authorization_at(self, words, index):
    """Store the credential from an Authorization header. Return the last word used."""
    word = words[index]
    lower = word.lower()
    header_at = index
    blob = word
    if lower in ('-h', '--header') and index + 1 < len(words):
      if 'authorization' not in words[index + 1].lower():
        return None
      header_at = index + 1
      blob = words[header_at]
    elif lower.startswith('--header='):
      blob = word.split('=', 1)[1]
    match = AUTH_HEADER_RE.search(blob)
    if not match and lower.rstrip(':') not in ('authorization', 'bearer'):
      return None
    if match:
      rest = match.group(1).strip()
      parts = rest.split(None, 1) if rest else []
      scheme_only = (not parts) or (parts[0].lower().rstrip(':') in AUTH_SCHEMES and len(parts) == 1)
      if scheme_only:
        cred_at = header_at + 1
        if cred_at < len(words):
          nxt = words[cred_at]
          if nxt.lower().rstrip(':') in AUTH_SCHEMES and cred_at + 1 < len(words):
            self._take_secret(words[cred_at + 1])
            return cred_at + 1
          if nxt.lower().rstrip(':') not in AUTH_SCHEMES:
            self._take_secret(nxt)
            return cred_at
        return header_at
      if parts[0].lower().rstrip(':') in AUTH_SCHEMES:
        self._take_secret(parts[1].strip())
      else:
        self._take_secret(parts[0])
      return header_at
    if index + 1 >= len(words):
      return index
    taken = index + 1
    if words[taken].lower().rstrip(':') in AUTH_SCHEMES and taken + 1 < len(words):
      self._take_secret(words[taken + 1])
      return taken + 1
    if words[taken].lower().rstrip(':') not in AUTH_SCHEMES:
      self._take_secret(words[taken])
    return taken

  def _harvest(self, words):
    index = 0
    while index < len(words):
      word = words[index]
      consumed = self._authorization_at(words, index)
      if consumed is not None:
        index = consumed + 1
        continue
      flag = re.match(r'^--([A-Za-z0-9_.-]+)(?:=(.*))?$', word)
      if flag and SECRET_NAME.search(flag.group(1)):
        if flag.group(2) is not None:
          self._take_secret(flag.group(2))
        elif index + 1 < len(words):
          self._take_secret(words[index + 1])
          index += 1
      else:
        env = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)=(.*)$', word)
        if env and SECRET_NAME.search(env.group(1)):
          self._take_secret(env.group(2))
      if _random_token(word):
        self._take_secret(word, inferred=True)
      index += 1

  def _relative_target(self, word):
    if not isinstance(word, str) or word.startswith(('-', '~', '.', '/', '\\')) or '://' in word or '@' in word:
      return ''
    if PureWindowsPath(word).drive or ':' in word or any(c in word for c in '|;&$<>`'):
      return ''
    looks_like_path = '/' in word or '\\' in word or '.' in word
    if not looks_like_path:
      try:
        looks_like_path = (self.text.root / word).exists()
      except OSError:
        looks_like_path = False
    if not looks_like_path or self.redact(word) != word:
      return ''
    try:
      relative = (self.text.root / Path(word.replace('\\', '/'))).resolve().relative_to(self.text.root)
    except (ValueError, OSError, RuntimeError):
      return ''
    if not relative.parts or '..' in relative.parts:
      return ''
    text = relative.as_posix()
    if len(text) > 40 or self.redact(text) != text or FLAG_RE.search(text) or not self.useful(text):
      return ''
    return text

  def _command_label(self, words):
    if not self.show_program_names:
      return 'Ran a command'
    program = re.split(r'[/\\]', words[0])[-1]
    if program not in COMMAND_PROGRAMS or not PROGRAM.fullmatch(program):
      return ''
    label = f'Ran {program}'
    rest = words[1:]
    if rest and rest[0] in COMMAND_PAIRS.get(program, ()) and PROGRAM.fullmatch(rest[0]):
      label = f'{label} {rest[0]}'
      rest = rest[1:]
    # A word after a bare flag may be that option's value, so it is not a target.
    option_value = False
    for arg in rest:
      if arg == '--':
        option_value = False
        continue
      if arg.startswith('-'):
        option_value = not (arg.startswith('--') and '=' in arg)
        continue
      if option_value:
        option_value = False
        continue
      target = self._relative_target(arg)
      if target:
        label = f'{label} {target}'
      break
    return label if self.useful(label) else ''

  def command(self, raw):
    """Record secrets from one call. A parse failure does not blank the rest of the turn."""
    self.pending = None
    self.pending_id = None
    if self.opaque and self.reply_opaque:
      return False
    cmd = raw.get('command', raw.get('CommandLine', raw.get('argv'))) if isinstance(raw, dict) else raw
    if cmd is None:
      return False
    if isinstance(cmd, str):
      line = cmd.strip()
      try:
        words = shlex.split(line)
      except ValueError:
        self._harvest(re.findall(r'\S+', line))
        self.pending = {'failed': True, 'label': ''}
        self._seal()
        return False
      if not words or not words[0].strip():
        return False
    elif isinstance(cmd, list) and all(isinstance(item, str) for item in cmd):
      if not cmd or not cmd[0].strip():
        return False
      line = ' '.join(cmd)
      words = cmd
    else:
      self.opaque = True
      return False
    self._harvest(words)
    self._seal()
    if self.opaque:
      return False
    self.pending = {'failed': False, 'label': self._command_label(words)}
    return True

  def _workspace_file(self, word):
    """True only for a real file that resolves inside the workspace."""
    try:
      candidate = self.text.root / word
      if candidate.is_symlink() or not candidate.is_file():
        return False
      relative = candidate.resolve().relative_to(self.text.root)
    except (ValueError, OSError, RuntimeError):
      return False
    return bool(relative.parts) and '..' not in relative.parts

  def redact(self, line):
    for secret in sorted(self.secrets, key=len, reverse=True):
      # Whole values only. A shorter secret must not eat a longer ordinary word.
      line = re.sub(
        rf'(?<![A-Za-z0-9]){re.escape(secret)}(?![A-Za-z0-9])',
        '…', line, flags=re.IGNORECASE)
    return line

  def visible_token(self, token):
    """Same redaction as prose, for a program tag. One word is allowed."""
    if self.opaque or not isinstance(token, str) or not token:
      return ''
    if self.rich and private_progress.scrub(token, self) != token:
      return ''
    cleaned = self.text.hide_tag(token) if self.operational else self.text.clean(token)
    if cleaned != token:
      return ''
    scrubbed = self.redact_cleaned(cleaned)
    return token if scrubbed == token else ''

  def _scrub_prose(self, line):
    line = URL_RE.sub('…', line)
    line = USER_HOST_RE.sub('…', line)
    line = IPV4_RE.sub('…', line)
    line = IPV6_RE.sub('…', line)
    def keep_workspace_name(match):
      word = match.group(0)
      return word if self._workspace_file(word) else '…'
    return HOST_RE.sub(keep_workspace_name, line)

  def _scrub(self, line):
    if self.rich and self.operational:
      return self.text.hide_tag(line)
    if self.rich:
      return self.text.clean(line, keep_paths=True,
                             prose_filter=lambda part: self._scrub_prose(private_progress.redact_host(part)))
    line = self._scrub_prose(line)
    def replace(match):
      word = match.group(0)
      return word if self._path_ok(word) else '…'
    return PATH_RE.sub(replace, line)

  def _path_ok(self, word):
    if word.startswith(('~', '/', '\\', '.')) or PureWindowsPath(word).drive or '://' in word or '@' in word:
      return False
    try:
      candidate = self.text.root / Path(word.replace('\\', '/'))
      if candidate.is_symlink():
        return False
      relative = candidate.resolve().relative_to(self.text.root)
    except (ValueError, OSError, RuntimeError):
      return False
    return bool(relative.parts) and '..' not in relative.parts

  def useful(self, line):
    """Keep text only when two letter-or-digit words remain. Ellipsis is not a word."""
    if not isinstance(line, str):
      return ''
    text = line.strip()
    if len(WORD_RE.findall(text)) < 2:
      return ''
    return text

  def sanitize(self, value, *, web_detail=False, summary=False):
    """Redact before a caller clips or caches. Field rejection stays in safe()."""
    if self.rich:
      value = private_progress.scrub(value, self, summary=summary, keep_paths=True)
    if self.opaque or not isinstance(value, str) or not value or len(value) > 4096:
      return ''
    if any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in value):
      return ''
    if not web_detail:
      value = websteps.redact_values(value, self.web_values)
    line = value.strip() if self.rich else self.text.clean(value).strip()
    if not line:
      return ''
    line = self._scrub(self.redact(line)).strip()
    return line if web_detail else websteps.redact_values(line, self.web_values)

  def redact_cleaned(self, line):
    """Redact a string that display code has already cleaned. No length clip."""
    if self.opaque or not isinstance(line, str) or not line:
      return ''
    line = websteps.redact_values(line, self.web_values)
    return websteps.redact_values(self._scrub(self.redact(line)).strip(), self.web_values)

  def _field_ok(self, line, *, allow_flags=False):
    """Display checks for a whole field. They do not clip."""
    if not line or line.startswith(':') or any(c in line for c in '|;&$<>`'):
      return False
    if ((not allow_flags and FLAG_RE.search(line))
        or (not self.rich and re.search(r'(?:^|[^\w])(?:[A-Za-z]:|\w+:/{1,2})', line))):
      return False
    return True

  def query(self, value, *, withheld=False):
    if len(value) > 4096:
      # We cannot retain a bounded redaction value for later echoes.
      self.opaque = True
    if self.opaque:
      return '', True
    self.remember_web(value)
    if self.opaque:
      return '', True
    credentials = websteps.query_credentials(value)
    inferred = websteps.opaque_credentials(value)
    if withheld or credentials or inferred or websteps.contains_value(value, self.secrets):
      for secret in credentials | inferred | {value}:
        forms = websteps.value_forms(secret)
        self.remember_secrets(forms | {secret}, inferred=secret not in credentials)
        self.web_values.update(forms)
      self._seal()
      return '', True
    line = self.sanitize(value, web_detail=True)
    if not self._field_ok(line, allow_flags=True) or not WORD_RE.search(line):
      return '', False
    self.remember_web(line)
    return ('', True) if self.opaque else (line, False)

  def validated(self, value):
    """Full sanitized source when the whole field can be cached. No partial."""
    line = self.sanitize(value)
    if not self._field_ok(line):
      return ''
    return self.useful(line)

  def safe(self, value):
    line = self.sanitize(value)
    if not line:
      return ''
    # Redact before the cap, then clip a copy. The cache keeps validated().
    if len(line) > 80:
      line = line[:80].rstrip()
    if not self._field_ok(line):
      return ''
    return self.useful(line)


@dataclass
class Step:
  kind: str
  order: int = field(compare=False)
  status: str = 'active'
  program: str = ''
  intent: str = ''
  target: str = ''
  plan: str = ''
  command_checked: bool = False
  command_label: str = ''
  parse_failed: bool = False
  denial: tuple[str, str] | None = None
  provider_name_key: str = field(default='', compare=False, repr=False)
  web_value: str = ''
  withheld: bool = False
  grok_search: bool = field(default=False, compare=False)
  detail: str = ''
  inline_powershell: bool = False

  def source_ready(self):
    return bool(self.detail) or self.kind not in ('execute', 'other') or (self.command_checked and not self.parse_failed)


MAX_BULLET_FULL_TEXT = 2000
MAX_PACKET_FULL_TEXT = 8000
MAX_BULLET_SUMMARY = 240
IMAGE_SUFFIX = re.compile(r'\.(?:png|jpe?g|gif|webp|svg|bmp|heic|avif|tiff?)$', re.I)
_SETUP_COMMANDS = frozenset(('cd', 'pushd', 'popd', 'export', 'set', 'unset', 'true', ':'))
_CMD_WRAPPERS = frozenset(('env', 'sudo', 'time', 'command', 'nohup', 'nice', 'timeout'))
_PIPE_OPS = frozenset(('|', '||', '>', '>>', '1>', '1>>', '2>', '2>>', '&>', '2>&1', '1>&2', '<', '<<', '<<<'))
_GENERIC_SUMMARIES = frozenset(('Ran a command', 'Used a tool', 'Searched files', 'Read a file', 'Edited a file'))
_PYTHON_PROGRAM = re.compile(r'python(?:\d+(?:\.\d+)*)?')
_HEREDOC = re.compile(r'''^([\w.+-]+)(?:[ \t]+-)?[ \t]*<<(-?)[ \t]*(['"]?)(\w+)\3[ \t]*$''')
_SCRIPT_LANGUAGES = {'python': 'Python', 'node': 'JavaScript', 'bash': 'shell',
                     'sh': 'shell', 'zsh': 'shell', 'psql': 'SQL'}
_HTTP_METHODS = frozenset(('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'TRACE', 'CONNECT'))
_CURL_DATA = frozenset(('--data', '--data-raw', '--data-binary', '--data-ascii', '--data-urlencode',
                        '--json', '--form', '--form-string'))
_CURL_SHORT_VALUE = {
  'X': '--request', 'd': '--data', 'F': '--form', 'T': '--upload-file',
  'H': '--header', 'u': '--user', 'o': '--output', 'A': '--user-agent', 'b': '--cookie',
  'C': '--continue-at', 'm': '--max-time', 'w': '--write-out', 'x': '--proxy',
}
_CURL_SHORT_FLAG = frozenset('46BfGgIiJkLlNnOqRSsVv')
_CURL_VALUE = _CURL_DATA | frozenset(_CURL_SHORT_VALUE.values())


def _clip_summary(text, limit=MAX_BULLET_SUMMARY):
  if not isinstance(text, str) or not text:
    return ''
  cleaned = re.sub(r'[\r\n\t]+', ' ', text)
  cleaned = ''.join(ch for ch in cleaned if unicodedata.category(ch) != 'Cc')
  cleaned = re.sub(r'\s+', ' ', cleaned).strip()
  if not cleaned or not WORD_RE.search(cleaned):
    return ''
  if len(cleaned) > limit:
    return (cleaned[:limit - 1].rstrip() + '…') if limit >= 1 else ''
  return cleaned


def _clean_arg(arg):
  if not isinstance(arg, str) or not arg or arg.startswith('-') or '…' in arg or '://' in arg or len(arg) > 120:
    return False
  return not any(unicodedata.category(ch) == 'Cc' for ch in arg)


def _short_path(arg):
  if not _clean_arg(arg) or '<' in arg or '>' in arg:
    return ''
  trimmed = arg.rstrip('/\\')
  base = trimmed.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
  if not base or base in ('.', '..', '…') or len(base) > 48:
    return ''
  return base


def _short_token(arg, max_len=36):
  if not _clean_arg(arg) or '<' in arg or '>' in arg or any(ch.isspace() for ch in arg) or len(arg) > max_len:
    return ''
  return arg


def _split_shell_segments(detail):
  segments = []
  buf = []
  in_sq = in_dq = escape = False
  i = 0
  n = len(detail)
  while i < n:
    ch = detail[i]
    if escape:
      if ch != '\n':
        buf.append('\\')
        buf.append(ch)
      else:
        buf.append(' ')
      escape = False
      i += 1
      continue
    if ch == '\\' and not in_sq:
      escape = True
      i += 1
      continue
    if ch == "'" and not in_dq:
      in_sq = not in_sq
      buf.append(ch)
      i += 1
      continue
    if ch == '"' and not in_sq:
      in_dq = not in_dq
      buf.append(ch)
      i += 1
      continue
    if not in_sq and not in_dq:
      if ch in ('\n', ';'):
        seg = ''.join(buf).strip()
        if seg:
          segments.append(seg)
        buf.clear()
        i += 1
        continue
      if ch == '&' and i + 1 < n and detail[i + 1] == '&':
        seg = ''.join(buf).strip()
        if seg:
          segments.append(seg)
        buf.clear()
        i += 2
        continue
    buf.append(ch)
    i += 1
  if escape:
    buf.append('\\')
  tail = ''.join(buf).strip()
  if tail:
    segments.append(tail)
  return segments


def _grep_summary(args):
  val_flags = frozenset(('-e', '--regexp', '-f', '--file', '-m', '--max-count', '-A', '-B', '-C',
                         '-g', '--glob', '--iglob', '-t', '--type', '-T', '--type-not',
                         '--include', '--exclude', '--exclude-dir', '--color', '-j', '--threads'))
  pattern = ''
  target = ''
  skip_next = False
  take_pattern = False
  after_ddash = False
  for arg in args:
    if take_pattern:
      pattern = arg
      take_pattern = False
      continue
    if skip_next:
      skip_next = False
      continue
    if arg == '--' and not after_ddash:
      after_ddash = True
      continue
    if not after_ddash and arg.startswith('-'):
      if arg in ('-e', '--regexp'):
        take_pattern = True
      elif arg.startswith('--regexp='):
        pattern = arg.split('=', 1)[1]
      elif arg in val_flags:
        skip_next = True
      continue
    if not pattern:
      pattern = arg
    elif not target:
      target = arg
      break
  pat = re.sub(r'\s+', ' ', pattern).strip()
  if not pat or '…' in pat or '://' in pat or len(pat) > 40 or not WORD_RE.search(pat):
    return ''
  short_tgt = _short_path(target) if target else ''
  return f'Search {pat} in {short_tgt}' if short_tgt else f'Search {pat}'


def _git_summary(args):
  global_val = frozenset(('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--super-prefix', '--config-env'))
  i = 0
  sub = ''
  while i < len(args):
    arg = args[i]
    if arg in global_val:
      i += 2
      continue
    if arg.startswith('-'):
      i += 1
      continue
    sub = arg
    i += 1
    break
  if not sub:
    return ''
  rest = args[i:]
  if sub == 'status':
    return 'git status'
  if sub == 'grep':
    return _grep_summary(rest)
  if sub in ('diff', 'log', 'show', 'add'):
    sub_val = frozenset(('-n', '--max-count', '-L', '-S', '-G', '-O', '-C', '-M', '-U', '--unified', '--since', '--until'))
    tgt = ''
    skip = False
    for tok in rest:
      if skip:
        skip = False
        continue
      if tok == '--':
        continue
      if tok in sub_val:
        skip = True
        continue
      if tok.startswith('-'):
        continue
      sp = _short_path(tok)
      if sp and ('.' in sp or '/' in tok or '\\' in tok):
        tgt = sp
        break
      if not tgt and '..' not in tok and _short_token(tok, 28):
        tgt = tok
        break
    return f'git {sub} {tgt}' if tgt else f'git {sub}'
  if sub == 'bundle':
    act = next((t for t in rest if t in ('create', 'verify', 'list-heads', 'unbundle')), '')
    return f'git bundle {act}' if act else 'git bundle'
  if sub in ('branch', 'checkout', 'switch', 'commit', 'push', 'pull', 'fetch',
             'rebase', 'merge', 'stash', 'reset', 'tag', 'apply', 'rev-parse',
             'cherry-pick', 'bisect', 'worktree', 'clean', 'restore'):
    return f'git {sub}'
  return ''


def _pytest_target(arg):
  if not _clean_arg(arg):
    return ''
  if '::' in arg:
    path_part, _, node_part = arg.partition('::')
    base = _short_path(path_part)
    node = node_part.split('::')[-1]
    if base and node and '…' not in node and len(base) + len(node) + 2 <= 44:
      return f'{base}::{node}'
    return base
  return _short_path(arg)


def _pytest_summary(args):
  val_flags = frozenset(('-k', '-m', '-c', '--rootdir', '-o', '-W', '--tb', '--maxfail', '--junitxml', '-n'))
  targets = []
  k_expr = ''
  skip = False
  want_k = False
  for arg in args:
    if want_k:
      k_expr = _short_token(arg, 32)
      want_k = False
      continue
    if skip:
      skip = False
      continue
    if arg == '-k':
      want_k = True
      continue
    if arg in val_flags:
      skip = True
      continue
    if arg.startswith('-'):
      continue
    t = _pytest_target(arg)
    if t:
      targets.append(t)
  if targets:
    suffix = ', '.join(targets[:2]) + (' …' if len(targets) > 2 else '')
    return f'pytest {suffix}'
  if k_expr:
    return f'pytest -k {k_expr}'
  return 'Run pytest'


def _unittest_summary(args):
  targets = []
  skip = False
  for arg in args:
    if skip:
      skip = False
      continue
    if arg in ('-k', '-p', '-s', '-t'):
      skip = True
      continue
    if arg.startswith('-'):
      continue
    if arg == 'discover' and not targets:
      return 'unittest discover'
    if '…' in arg or not _clean_arg(arg):
      continue
    sp = _short_path(arg) if ('/' in arg or '\\' in arg or arg.endswith('.py')) else _short_token(arg, 40)
    if sp:
      targets.append(sp)
  if targets:
    suffix = ', '.join(targets[:2]) + (' …' if len(targets) > 2 else '')
    return f'unittest {suffix}'
  return 'Run unittest'


def _script_label(language, lines):
  return f'Ran an inline {language} script ({lines} {"line" if lines == 1 else "lines"})'


def _heredoc_summary(detail):
  header, _, body = detail.partition('\n')
  match = _HEREDOC.fullmatch(header)
  if not match:
    return ''
  program, strip_tabs, _, delimiter = match.groups()
  language = _SCRIPT_LANGUAGES.get('python' if _PYTHON_PROGRAM.fullmatch(program) else program)
  if not language:
    return ''
  for count, line in enumerate(body.split('\n')):
    if (line.lstrip('\t') if strip_tabs else line) == delimiter:
      return _script_label(language, count)
  return ''


def _curl_summary(args):
  method = ''
  data = upload = head = get = False
  options = iter(args)
  for arg in options:
    if arg == '--':
      break
    if arg.startswith('--'):
      name, equals, value = arg.partition('=')
      if name in _CURL_VALUE and not equals:
        value = next(options, '')
    elif arg.startswith('-') and len(arg) > 1:
      name, value = '', ''
      for index, flag in enumerate(arg[1:], 2):
        if flag in _CURL_SHORT_VALUE:
          name = _CURL_SHORT_VALUE[flag]
          value = arg[index:] or next(options, '')
          break
        if flag not in _CURL_SHORT_FLAG:
          return 'Sent an HTTP request'
        head |= flag == 'I'
        get |= flag == 'G'
    else:
      continue
    if name == '--request':
      method = value.upper() or 'request'
    head |= name == '--head'
    get |= name == '--get'
    data |= name in _CURL_DATA
    upload |= name == '--upload-file'
  method = method or ('HEAD' if head else 'GET' if get else 'POST' if data else 'PUT' if upload
                      else 'request' if '…' in args else 'GET')
  return 'Sent an HTTP ' + (method if method in _HTTP_METHODS else 'request')


def _command_semantic_summary(detail):
  if not isinstance(detail, str) or not detail.strip():
    return ''
  heredoc = _heredoc_summary(detail)
  if heredoc:
    return heredoc
  if re.match(r'(?i)(?:(?:Get|Set|Write|Read|Select|Where|ForEach|Out|New|Test)-[A-Z]|\$[\w:]+\s*=)', detail):
    return _script_label('PowerShell', detail.count('\n') + 1)
  for seg in _split_shell_segments(detail):
    stripped = seg.lstrip()
    if not stripped or stripped.startswith('#'):
      continue
    try:
      tokens = shlex.split(stripped)
    except ValueError:
      tokens = stripped.split()
    for idx, tok in enumerate(tokens):
      if tok in _PIPE_OPS:
        tokens = tokens[:idx]
        break
    while tokens and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', tokens[0]):
      tokens = tokens[1:]
    while tokens:
      head_prog = PureWindowsPath(tokens[0]).name.lower().removesuffix('.exe')
      if head_prog not in _CMD_WRAPPERS:
        break
      tokens = tokens[1:]
      if head_prog == 'env':
        while tokens and (tokens[0].startswith('-') or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=.*', tokens[0])):
          if tokens[0] in ('-u', '-C', '-S') and len(tokens) > 1:
            tokens = tokens[2:]
          else:
            tokens = tokens[1:]
      elif head_prog == 'timeout':
        while tokens and tokens[0].startswith('-'):
          tokens = tokens[2:] if tokens[0] in ('-s', '-k', '--signal', '--kill-after') else tokens[1:]
        if tokens and re.fullmatch(r'\d+(?:\.\d+)?[smhd]?', tokens[0]):
          tokens = tokens[1:]
      else:
        while tokens and tokens[0].startswith('-'):
          tokens = tokens[1:]
    if not tokens:
      continue
    raw_prog = PureWindowsPath(tokens[0]).name.lower().removesuffix('.exe')
    if raw_prog in _SETUP_COMMANDS:
      continue
    prog = 'python' if raw_prog == 'py' or _PYTHON_PROGRAM.fullmatch(raw_prog) else raw_prog
    args = tokens[1:]
    if prog == 'curl':
      return _curl_summary(args)
    if prog in ('powershell', 'pwsh'):
      for i, arg in enumerate(args[:-1]):
        if arg.lower() in ('-command', '-c'):
          return _script_label('PowerShell', ' '.join(args[i + 1:]).count('\n') + 1)
    if prog == 'git':
      return _git_summary(args)
    if prog == 'pytest':
      return _pytest_summary(args)
    if prog == 'unittest':
      return _unittest_summary(args)
    if prog == 'python':
      i = 0
      while i < len(args):
        a = args[i]
        if a in ('-W', '-X', '--check-hash-based-pycs'):
          i += 2
          continue
        if a == '-m' and i + 1 < len(args):
          mod = args[i + 1]
          rest = args[i + 2:]
          if mod == 'pytest':
            return _pytest_summary(rest)
          if mod == 'unittest':
            return _unittest_summary(rest)
          if re.fullmatch(r'[A-Za-z0-9._-]+', mod) and '…' not in mod:
            return f'python -m {mod}'
          return ''
        if a == '-c' and i + 1 < len(args):
          return _script_label('Python', args[i + 1].count('\n') + 1)
        if a.startswith('-'):
          i += 1
          continue
        sp = _short_path(a)
        return f'Run {sp}' if sp and sp.endswith('.py') else ''
      return ''
    if prog == 'node':
      check = False
      for i, a in enumerate(args):
        if a in ('-e', '--eval', '-p', '--print') and i + 1 < len(args):
          return _script_label('JavaScript', args[i + 1].count('\n') + 1)
        if a in ('-c', '--check'):
          check = True
          continue
        if a.startswith('-'):
          continue
        sp = _short_path(a)
        if sp and sp.endswith(('.js', '.mjs', '.cjs', '.ts')):
          return f'Check {sp}' if check else f'Run {sp}'
        return ''
      return ''
    if prog in ('npm', 'pnpm', 'yarn', 'bun'):
      for i, a in enumerate(args):
        if a.startswith('-'):
          continue
        if a == 'test' or (prog == 'npm' and a == 't'):
          return f'{prog} test'
        if a == 'run' and i + 1 < len(args):
          scr = _short_token(args[i + 1], 32)
          return f'{prog} run {scr}' if scr else f'{prog} run'
        return ''
      return ''
    if prog in ('cargo', 'go'):
      sub = next((a for a in args if not a.startswith('-')), '')
      return f'{prog} {sub}' if sub in ('test', 'build', 'check', 'clippy', 'vet', 'run') else ''
    if prog == 'make':
      skip = False
      for a in args:
        if skip:
          skip = False
          continue
        if a in ('-C', '-f', '-I', '-o', '-W'):
          skip = True
          continue
        if a.startswith('-') or '=' in a:
          continue
        tgt = _short_token(a, 32)
        if tgt:
          return f'make {tgt}'
      return ''
    if prog in ('grep', 'egrep', 'fgrep', 'rg'):
      return _grep_summary(args)
    if prog in ('cat', 'head', 'tail', 'nl', 'less', 'wc'):
      skip = False
      for a in args:
        if skip:
          skip = False
          continue
        if a in ('-n', '-c', '-b', '-s', '--lines', '--bytes'):
          skip = True
          continue
        if a.startswith('-'):
          continue
        sp = _short_path(a)
        if sp:
          return f'Read {sp}'
      return ''
    if prog == 'sed':
      has_script = False
      skipped_expr = False
      skip = False
      for a in args:
        if skip:
          skip = False
          continue
        if a in ('-e', '-f', '--expression', '--file'):
          has_script = True
          skip = True
          continue
        if a.startswith('-'):
          continue
        if not has_script and not skipped_expr:
          skipped_expr = True
          continue
        sp = _short_path(a)
        if sp:
          return f'Read {sp}'
      return ''
    if prog == 'find':
      root_dir = ''
      name_pat = ''
      skip = False
      want_name = False
      for a in args:
        if want_name:
          if '…' not in a and len(a) <= 32:
            name_pat = a
          want_name = False
          continue
        if skip:
          skip = False
          continue
        if a in ('-name', '-iname', '-path'):
          want_name = True
          continue
        if a in ('-maxdepth', '-mindepth', '-type', '-size', '-mtime', '-perm', '-exec'):
          skip = True
          continue
        if a.startswith('-') or a in ('(', ')', '!', '-o', '-a'):
          continue
        if not root_dir and a != '.':
          root_dir = _short_path(a)
      if name_pat and root_dir:
        return f'Find {name_pat} in {root_dir}'
      if name_pat:
        return f'Find {name_pat}'
      if root_dir:
        return f'Find in {root_dir}'
      return ''
    return ''
  return ''


def _local_search_summary(detail):
  if not isinstance(detail, str) or not detail.strip():
    return ''
  if ' — ' in detail:
    query, target = detail.split(' — ', 1)
  else:
    query, target = detail, ''
  query = re.sub(r'\s+', ' ', query).strip()
  if not query or '…' in query or not WORD_RE.search(query):
    return ''
  if len(query) > 40:
    query = query[:39].rstrip() + '…'
  short_tgt = _short_path(target.strip()) if target else ''
  return f'Search {query} in {short_tgt}' if short_tgt else f'Search {query}'


def apply_full_text_budget(rows, max_total=MAX_PACKET_FULL_TEXT):
  """Enforce packet-wide full_text budget, keeping recent active then done steps."""
  if not rows:
    return rows
  active = [i for i in range(len(rows) - 1, -1, -1) if (rows[i].get('state') or rows[i].get('status')) == 'active']
  done = [i for i in range(len(rows) - 1, -1, -1) if (rows[i].get('state') or rows[i].get('status')) == 'done']
  rest = [i for i in range(len(rows) - 1, -1, -1) if (rows[i].get('state') or rows[i].get('status')) not in ('active', 'done')]
  used = 0
  for idx in active + done + rest:
    ft = rows[idx].get('full_text')
    if not isinstance(ft, str) or not ft:
      continue
    if used + len(ft) <= max_total:
      used += len(ft)
    else:
      rows[idx].pop('full_text', None)
  return rows


@dataclass
class Bullet:
  kind: str
  tag: str | None
  text: str
  state: str
  count: int = 1
  denied: bool = False
  web_detail: bool = False
  failed: bool = False
  full_text: str | None = None
  summary: str | None = None

  def as_dict(self, *, tagged=True, limit=80):
    suffix = f' ×{self.count}' if self.count > 1 else ''
    if self.failed:
      suffix = ' (failed)' + suffix
    text = self.text
    if self.web_detail and not tagged:
      text = websteps.PREFIXES[self.kind] + text
    budget = max(0, limit - len(suffix))
    raw = text.encode('utf-16-le', errors='replace')
    was_clipped = len(raw) > 2 * budget
    if was_clipped:
      shown = (raw[:2 * (budget - 1)].decode('utf-16-le', errors='ignore').rstrip() + '…') if budget >= 1 else ''
    else:
      shown = text.rstrip()
    row = {'state': self.state, 'text': shown + suffix}
    if self.tag and tagged:
      row['tag'] = self.tag
    if self.summary:
      sm = _clip_summary(self.summary)
      if sm:
        row['summary'] = sm
    if self.full_text and (was_clipped or self.full_text != self.text):
      ft = self.full_text
      if len(ft) > MAX_BULLET_FULL_TEXT:
        ft = ft[:MAX_BULLET_FULL_TEXT - 1].rstrip() + '…'
      if ft and ft != shown:
        row['full_text'] = ft
    return row


def append_bullet(rows, row, *, outside=False):
  # A denial and a completed action both have wire state "done". Keep their
  # outcomes distinct even when their visible text or tool kind matches.
  if rows and (rows[-1].denied, rows[-1].failed, rows[-1].web_detail) == (row.denied, row.failed, row.web_detail):
    last = rows[-1]
    same = (last.tag, last.text, last.state, last.full_text, last.summary) == (
      row.tag, row.text, row.state, row.full_text, row.summary)
    if same or (outside and last.kind == row.kind):
      last.count += row.count
      last.state = row.state
      return
  rows.append(row)


class WorkSteps:
  def __init__(self, text, guest, *, rich=False, fixed_header=False):
    self.filter = PurposeFilter(text, rich=rich)
    self.guest = guest
    self.fixed_header = fixed_header
    self.thought = self.notice = self.plan_active = None
    self.plan = []
    self.order = count()
    self.active = {}
    self.unresolved_commands = set()
    self.recently_finished = OrderedDict()
    self.finished_runs = []
    self.guest_prefix = deque(maxlen=12)
    self.guest_prefix_end = 0
    self.latest_thought = False
    self.local_names = None
    self.has_web = False
    self.break_in_label = None

  def checked_purpose(self, source):
    # Shared text has no tool ID. Finishing a call does not reveal its command.
    return '' if self.unresolved_commands else self.filter.safe(source)

  def find(self, ident):
    return self.active.get(ident) or self.recently_finished.get(ident)

  def finish(self, ident, step, status):
    step.status = status
    step.provider_name_key = ''
    self.active.pop(ident, None)
    self.recently_finished[ident] = step
    if len(self.recently_finished) <= 12:
      return
    _, step = self.recently_finished.popitem(last=False)

    # Completion order can differ from start order. Only consecutive, settled calls
    # may share a stored count. Active calls keep individual identities until they end.
    runs = self.finished_runs
    if self.guest:
      # Guest labels only depend on kind, state and the coarse outside-workspace marker.
      target = step.target if step.target == '<outside workspace>' else ''
      step = Step(step.kind, step.order, status=step.status, target=target)
    pos = bisect_left(runs, (step.order,))
    runs.insert(pos, (step.order, step, 1))
    for left in (pos, pos - 1):
      if 0 <= left < len(runs) - 1:
        start, first, length = runs[left]
        following_start, following, following_length = runs[left + 1]
        if start + length == following_start and first == following:
          runs[left] = (start, first, length + following_length)
          del runs[left + 1]
    # A contiguous guest prefix has its final labels. Fold it into visible rows
    # before trimming. Later owner-side command evidence can still change labels
    # and their fallback paths, so keep those source runs until turn end.
    if self.guest:
      folded = 0
      for start, first, length in runs:
        if start != self.guest_prefix_end:
          break
        self.append_step(self.guest_prefix, first, length)
        self.guest_prefix_end += length
        folded += 1
      del runs[:folded]

  def _apply_pending(self, step, ident):
    pending = self.filter.pending
    if not pending or step is None:
      return
    if self.filter.pending_id is None:
      self.filter.pending_id = ident
    elif self.filter.pending_id != ident:
      return
    if pending.get('failed'):
      # The failed call stays generic. Other calls keep the abstracts already checked.
      step.parse_failed = True
      step.command_checked = False
      step.command_label = ''
      step.program = ''
      step.intent = ''
      return
    step.parse_failed = False
    step.command_label = pending.get('label') or ''

  def consume(self, event):
    kind = event['kind']
    self.latest_thought = kind == 'activity.headline'
    if kind in ('activity.headline', 'activity.notice') and not self.guest:
      # Shared text has no tool id. Drop it while an unchecked call is active
      # so a later packet cannot reuse text from that window.
      if self.unresolved_commands:
        # Drop this update and the shared text it would replace. Neither can be reused.
        if kind == 'activity.headline':
          self.thought = None
        else:
          self.notice = None
        return
      # Keep the full sanitized line. A later secret still matches on emission.
      title = self.filter.sanitize(event['text'])
      if kind == 'activity.headline':
        self.thought = title
      else:
        self.notice = title
    elif kind == 'plan':
      if self.unresolved_commands and not self.guest:
        self.plan = []
        self.plan_active = None
        return
      self.plan = []
      self.plan_active = None
      states = {'pending':'pending', 'in_progress':'active', 'completed':'done'}
      for item in event['entries']:
        if not isinstance(item, dict) or not isinstance(item.get('status'), str):
          continue
        state = states.get(item['status'])
        label = None if self.guest else self.filter.sanitize(item.get('content'))
        if state and (self.guest or label):
          if len(self.plan) < 4:
            self.plan.append((state, label))
          if state == 'active' and not self.plan_active:
            self.plan_active = label
          if len(self.plan) == 4 and (self.guest or self.plan_active):
            break
    elif kind.startswith('tool.') or kind == 'approval.decided':
      ident = event.get('id')
      if not isinstance(ident, str) or not ident:
        return
      step = self.find(ident)
      if step and step.status == 'denied':
        return
      if kind == 'approval.decided' and event.get('denied'):
        tool = event.get('tool')
        if not isinstance(tool, str) or tool not in TOOL_KINDS:
          tool = step.kind if step else 'other'
        if step is None:
          step = Step(tool, next(self.order))
        if not self.guest:
          step.denial = (tool, POLICY_LABELS.get(event.get('policy'), 'current policy'))
        self.finish(ident, step, 'denied')
      elif step and step.status != 'active':
        return
      elif kind == 'tool.started':
        if step is None:
          step = Step(event['tool_kind'], next(self.order))
          self.active[ident] = step
        elif step.kind == 'other':
          step.kind = event['tool_kind']
        step.program = event.get('program', '')
        step.intent = event.get('intent', '')
        step.target = event.get('target', '')
        step.plan = self.plan_active or ''
        step.command_checked |= event.get('command_checked', False)
      elif step:
        if kind == 'tool.finished':
          self.finish(ident, step, 'done' if event['ok'] else 'failed')
        elif kind == 'tool.program' and step.kind in ('execute', 'other'):
          step.program = event['program']
        elif kind == 'tool.intent':
          if step.kind == 'other':
            step.kind = event.get('tool_kind', 'other')
          step.command_checked |= event.get('command_checked', False)
          if event['intent']:
            step.intent = event['intent']
          if 'target' in event:
            step.target = event['target']
      if step is not None and (kind.startswith('tool.') or kind == 'approval.decided'):
        if 'detail' in event and not self.guest:
          step.detail = event['detail']
          step.inline_powershell = event.get('inline_powershell', False)
        if 'web_kind' in event:
          step.kind = event['web_kind']
        if 'step_kind' in event:
          step.kind = event['step_kind']
        if step.kind in websteps.LABELS:
          self.has_web = True
          step.grok_search |= event.get('grok_search', False)
          step.withheld |= event.get('withheld', False)
          if step.withheld:
            step.web_value = ''
          elif 'web_value' in event:
            step.web_value = event['web_value']
        if step.status == 'active' and 'provider_name_key' in event:
          step.provider_name_key = event['provider_name_key']
        if kind in ('tool.started', 'tool.program', 'tool.intent', 'tool.finished'):
          self._apply_pending(step, ident)
        if kind == 'tool.finished':
          self.filter.pending = None
        if step.status != 'active' or step.source_ready():
          self.unresolved_commands.discard(step.order)
        else:
          self.unresolved_commands.add(step.order)

  def describe(self, step):
    # Redact before the bullet is stored. A later secret still applies on replay.
    # Keep the full sanitized source. safe() is only the clipped display copy.
    if step.intent:
      if self.filter.rich:
        scrubbed_intent = private_progress.scrub(step.intent, self.filter, summary=True, keep_paths=True)
        if scrubbed_intent and self.filter.web_values:
          scrubbed_intent = websteps.redact_values(scrubbed_intent, self.filter.web_values)
        step.intent = scrubbed_intent
      else:
        step.intent = self.filter.sanitize(step.intent)
    if step.plan:
      step.plan = self.filter.sanitize(step.plan)
    if step.command_label:
      step.command_label = self.filter.sanitize(step.command_label)
    if step.status == 'denied':
      if step.denial:
        tool, policy = step.denial
        return tool, f'Permission denied ({policy})', ''
      return None, 'Permission denied', ''
    if self.filter.rich:
      full_detail = private_progress.scrub(step.detail, self.filter, keep_newlines=True)
      step.detail = full_detail
      detail = re.sub(r'[\r\n\t]+', ' ', full_detail).strip()
      if detail:
        tag = None if step.kind == 'other' else 'search' if step.kind == 'local_search' else step.kind
        if step.kind == 'execute':
          tag = self.filter.visible_token(step.program) if self.filter.show_program_names else None
        if step.kind == 'read' and ' → ' not in detail and IMAGE_SUFFIX.search(detail):
          image = re.split(r'[/\\]', detail)[-1]
          verb = 'Inspected' if step.status == 'done' else 'Inspecting'
          return tag, f'{verb} image {image}', detail
        return tag, detail, detail
      return None, 'Searched files' if step.kind == 'local_search' else COARSE.get(step.kind, 'Used a tool'), ''
    if step.kind in websteps.LABELS:
      if self.guest:
        return None, websteps.LABELS[step.kind], ''
      private = websteps.private_domain if step.kind == 'fetch' else websteps.contains_value
      if self.filter.opaque or (step.web_value and self.filter.secrets and private(step.web_value, self.filter.secrets)):
        step.web_value, step.withheld = '', True
      return step.kind, step.web_value or websteps.LABELS[step.kind], ''
    fallback = COARSE.get(step.kind, 'Used a tool')
    if self.guest or not step.source_ready():
      return None, fallback, ''
    tag = step.kind if step.kind in KINDS else None
    program = step.program
    if (step.kind == 'execute' and PROGRAM.fullmatch(program)
        and self.filter.visible_token(program) == program):
      tag = program
    target = step.target if step.kind in ('read', 'edit') and not step.target.endswith('…') else ''
    intent = self.filter.safe(step.intent)
    target_text = self.filter.safe(target) if target else ''
    plan = '' if self.unresolved_commands else self.filter.safe(step.plan)
    abstract = intent or target_text or plan
    label = abstract
    if not label and step.command_label and not self.guest:
      label = self.filter.safe(step.command_label)
    if not self.filter.useful(label):
      label = fallback
    # A bare section 14.1 kind label has no kind tag. An execute program tag stays
    # when the name passes the same redaction. Guests return before this point.
    if label == fallback and tag == step.kind:
      tag = None
    return tag, label, abstract

  def _rich_summary(self, step):
    if step.intent:
      cand = step.intent
    elif step.kind == 'execute' and step.detail:
      if not self.filter.show_program_names:
        return None
      if step.inline_powershell:
        cand = _script_label('PowerShell', step.detail.count('\n') + 1)
      else:
        cand = _command_semantic_summary(step.detail)
    elif step.kind == 'local_search' and step.detail:
      cand = _local_search_summary(step.detail)
    else:
      return None
    sm = _clip_summary(self.filter.sanitize(cand, summary=True))
    return sm if sm and sm not in _GENERIC_SUMMARIES else None

  def append_step(self, rows, step, count):
    tag, label, abstract = self.describe(step)
    state = 'active' if step.status == 'active' else 'done'
    location_only = step.status in ('active', 'done') and step.target == '<outside workspace>' and not abstract
    rich_ok = self.filter.rich and not self.guest and not self.filter.opaque and step.status != 'denied' and not step.withheld and bool(abstract)
    full_text = step.detail if rich_ok and step.detail else None
    summary = self._rich_summary(step) if rich_ok else None
    append_bullet(rows, Bullet(step.kind, tag, label, state, count, denied=step.status == 'denied',
                               failed=step.status == 'failed', web_detail=bool(tag and not step.denial and
                               (step.web_value or (self.filter.rich and step.kind in websteps.LABELS and abstract))),
                               full_text=full_text, summary=summary),
                  outside=location_only)
    return abstract

  def _resanitize(self):
    # The cache keeps the full line. Emission clips a separate copy, so a value
    # identified later still matches across the old 80-character cut.
    self.thought = self.filter.sanitize(self.thought) if self.thought else self.thought
    self.notice = self.filter.sanitize(self.notice) if self.notice else self.notice
    self.plan_active = self.filter.sanitize(self.plan_active) if self.plan_active else self.plan_active
    cleaned = []
    for state, item in self.plan:
      label = self.filter.sanitize(item) if item else ''
      if label:
        cleaned.append((state, label))
    self.plan = cleaned

  def _packet_rows(self):
    if not self.guest:
      self._resanitize()
    plan = []
    # append_bullet can extend the last prefix row; a packet must not change stored counts.
    steps = deque((replace(row) for row in self.guest_prefix), maxlen=12)
    for state, item in self.plan:
      label = 'Plan' if self.guest else self.checked_purpose(item)
      if label:
        append_bullet(plan, Bullet('plan', None if self.guest else 'plan', label, state))
    for step, count in self.ordered_runs():
      self.append_step(steps, step, count)
    if self.break_in_label and not self.guest:
      has_work = bool(plan or steps)
      prefix = [Bullet('steer', None, self.break_in_label, 'done' if has_work else 'active')]
      max_steps = max(0, 11 - len(plan))
      rows = prefix + plan + (list(steps)[-max_steps:] if max_steps else [])
      header = '' if self.fixed_header else (self.web_header() or self._header() or 'Break in')
    else:
      rows = plan + list(steps)[-(12 - len(plan)):]
      header = '' if self.fixed_header else self.web_header() or ('' if self.guest else self._header())
    return rows, header

  def packet(self, *, tagged=True):
    purpose = self.filter
    for _ in range(2):
      # Both sets only grow until the turn is sealed. A derived summary can
      # learn a credential after an earlier row, or its own detail, was built.
      before = purpose.opaque, len(purpose.secrets), len(purpose.web_values)
      rows, header = self._packet_rows()
      if before == (purpose.opaque, len(purpose.secrets), len(purpose.web_values)):
        break
    else:
      # If rebuilding still changes the filter, publish fixed labels.
      purpose.opaque = True
      rows, header = self._packet_rows()
    bullets = [row.as_dict(tagged=tagged, limit=200 if self.filter.rich else 80) for row in rows]
    apply_full_text_budget(bullets)
    return {'phase': 'working', 'summary': header or 'Working', 'bullets': bullets}

  def ordered_runs(self):
    active = ((step, 1) for step in self.active.values())
    recent = sorted(self.recently_finished.values(), key=lambda step: step.order)
    settled = ((step, n) for _, step, n in self.finished_runs)
    return merge(settled, ((step, 1) for step in recent), active, key=lambda run: run[0].order)

  def web_header(self):
    for step in reversed(self.active.values()):
      if step.kind in websteps.HEADERS:
        return websteps.HEADERS[step.kind]
    return ''

  def _header(self):
    # A finished step never supplies the header. The newest active abstract wins.
    for step in reversed(self.active.values()):
      if step.kind in websteps.LABELS or not step.source_ready():
        continue
      target = step.target if step.kind in ('read', 'edit') and not step.target.endswith('…') else ''
      plan = '' if self.unresolved_commands else step.plan
      sources = (target, plan) if self.filter.rich else (step.intent, target, plan)
      for source in sources:
        abstract = self.filter.safe(source)
        if abstract:
          return abstract
      if self.filter.useful(step.command_label):
        return step.command_label
    if self.unresolved_commands:
      return ''
    for source in (self.thought, self.notice, self.plan_active):
      shared = self.checked_purpose(source)
      if shared:
        return shared
    if self.latest_thought or any(step.kind == 'think' for step in self.active.values()):
      return 'Thinking'
    return ''
