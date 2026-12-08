"""Select and sanitize display fields for explicitly private progress cards."""

from pathlib import Path, PureWindowsPath
import keyword
import posixpath
import re
import shlex
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit

from . import websteps


MAX_DETAIL = 16_384
MAX_OVERSIZED_SCAN = 512 * 1024

VALUE = r'''(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&'"<>]+)'''
KEY_SUFFIX = r'(?:token|secret|password|passwd|credential|api[_-]?key|signature)'
BARE_KEY = r'(?:pwd|key|sig|invite|cookie|auth|authorization)'
KEY = rf'(?:[\w.-]*{KEY_SUFFIX}|{BARE_KEY})'
ASSIGNED = re.compile(rf'''(?i)(?:(?<![\w.-])[\w.-]*{KEY_SUFFIX}|(?<![\w-])(?:--?)?{BARE_KEY})["']?\s*[:=]\s*({VALUE})''')
OPTION = re.compile(rf'(?i)(?<!\w)--(?:{KEY}|user|proxy-user)(?:=|\s+)({VALUE})')
OPTION_WORD = re.compile(r'[\w.-]+')
OPTION_START = re.compile(r'(?<!\w)--')
OPTION_SUFFIX = re.compile(rf'(?i){KEY_SUFFIX}\Z')
BARE_OPTION = re.compile(rf'(?i)(?<!\w)--(?:{BARE_KEY}|user|proxy-user)\Z')
CURL_USER = re.compile(r'''(?i)(?<!\S)-u\s*("[^":\r\n]*:[^"\r\n]*"|'[^':\r\n]*:[^'\r\n]*'|[^\s:'"]+:[^\s'"]+)''')
CURL_OPTION = re.compile(rf'(?<!\S)-u\s*({VALUE})')
AUTH = re.compile(rf'(?i)\b(?:Bearer|Basic)\s+({VALUE})')
POWERSHELL_QUOTES = r'\u2018-\u201f'
HEADER_NAME = r'(?i)\b(?:proxy-)?authorization'
HEADER = re.compile(rf'''{HEADER_NAME}["']?\s*[:=][ \t]*''')
OVERSIZED_HEADER = re.compile(rf'''{HEADER_NAME}(?:[\\`]*["'{POWERSHELL_QUOTES}])?\s*[:=][ \t]*''')
HEADER_END = {quote: re.compile(r'(?<!\\)' + re.escape(quote) + r'|[\r\n]') if quote
              else re.compile(r'[\r\n]') for quote in ('', '"', "'")}
HEADER_NAME_ESCAPE = re.compile(rf'[\\`{POWERSHELL_QUOTES}]')
HEADER_MARKER = re.compile(rf'''[\\`]+["'{POWERSHELL_QUOTES}]?|["'{POWERSHELL_QUOTES}\r\n]''')
HEADER_PARAM = re.compile(rf'(?:^|[, \t])[\w-]+[ \t]*=[ \t]*({VALUE})')
ENCODED = re.compile(rf'(?i)(?<!\S)[-/](?:e|ec|enc(?:odedcommand)?)(?:\s+|:)({VALUE})')
NESTED_ENCODED = re.compile(r'''(?i)\b(?:powershell|pwsh)(?:\.exe)?["']?[ \t]+'''
                            r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*'
                            rf'[-/](?:e|ec|enc(?:odedcommand)?)(?:\s+|:)({VALUE})')
POWERSHELL_NAME = re.compile(r'(?i)\b(?:powershell|pwsh)(?:\.exe)?\b')
# Recognize the PowerShell dash variants and conservatively include lookalikes.
PS_SWITCH = re.compile(rf'''(?i)(?<![\w-])[-/\u2010-\u2015\u2212\uff0d]([a-z]+)(?=[\s:'"{POWERSHELL_QUOTES}]|$)''')
URL = re.compile(r'''(?i)\b[a-z][a-z0-9+.-]*://[^\s<>"']+''')
URL_CANDIDATE = re.compile(r'''(?i)(?<![a-z0-9+.-])[a-z0-9+.-]+://[^\s<>"']+''')
OPAQUE_WORD = re.compile(r'[A-Za-z0-9_+=-]{24,}')
FIRST = re.compile(r'''\s*(?:"([^"]+)"|'([^']+)'|([^\s"']+))\s+''')
SHELL_SEPARATOR = re.compile(r'[;&|\r\n]')
SWITCHES = {
  'pwsh': r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*-(?:c|command)\s+',
  'powershell': r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*-(?:c|command)\s+',
  'cmd': r'(?:/[dqs]\s+)*/c\s+',
  'bash': r'-(?:lc|cl|c)\s+',
  'sh': r'-(?:lc|cl|c)\s+',
  'zsh': r'-(?:lc|cl|c)\s+',
}


def _remember(purpose, value):
  if len(value) > MAX_DETAIL:
    # A recognized credential is unsafe to discard from the turn's filter.
    purpose.opaque = True
  elif not purpose.opaque and len(value) >= 5:
    purpose.secrets.add(unicodedata.normalize('NFC', value).casefold())
    purpose._seal()


def _remember_argument(value, purpose):
  if len(value) > MAX_DETAIL:
    # A named credential cannot be safely remembered when it exceeds the cap.
    purpose.opaque = True
    return
  scrub(value, purpose)
  _remember(purpose, value)


def remember_arguments(args, purpose):
  """Learn named credentials even when an allowed target repeats the bare value."""
  for key, value in args.items():
    if not isinstance(key, str):
      continue
    if key.lower() in ('headers', 'env', 'environment') and isinstance(value, dict):
      for name, nested in value.items():
        if isinstance(name, str) and re.fullmatch(KEY, name, re.I) and isinstance(nested, str):
          _remember_argument(nested, purpose)
    elif re.fullmatch(KEY, key, re.I) and isinstance(value, str):
      _remember_argument(value, purpose)


def _url_matches(value):
  for candidate in URL_CANDIDATE.finditer(value):
    if match := URL.search(candidate.group()):
      yield match


def _url(match, purpose, *, render=True):
  raw = match.group()
  try:
    parts = urlsplit(raw)
    if render:
      if not parts.hostname or '\\' in raw or '%' in parts.netloc.rsplit('@', 1)[-1]:
        return '…'
      parts.port  # Validate the authority before displaying it.
    for value in (parts.username, parts.password):
      if value:
        _remember(purpose, value)
        _remember(purpose, unquote(value))
    kept = []
    for param in re.split('[&;]', parts.query):
      name, _, val = param.partition('=')
      decoded = unquote(val)
      if re.fullmatch(KEY, unquote(name), re.I):
        _remember(purpose, val)
        _remember(purpose, decoded)
      elif embedded := next(_url_matches(decoded), None):
        # Redirects can carry a second credential-bearing authority or signed URL.
        # Keep the outer destination. Do not cache the embedded request as a target.
        nested = urlsplit(embedded.group())
        for credential in (nested.username, nested.password):
          if credential:
            _remember(purpose, unquote(credential))
        for credential in websteps.query_credentials(decoded):
          _remember(purpose, credential)
      elif render and param:
        kept.append(param)
    if render:
      return urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '&'.join(kept), parts.fragment))
  except (UnicodeError, ValueError):
    if render:
      return '…'
    purpose.opaque = True
  return ''


def _oversized_header_end(value, start, quote):
  for match in HEADER_MARKER.finditer(value, start):
    marker = match.group()
    if marker == quote:
      following = value[match.end():match.end()+1]
      if following and not following.isspace() and following not in ';&|<>()':
        return None  # The shell can continue the same argument after this quote.
      return match.start()
    if marker in ('\r', '\n'):
      return None if quote else match.start()
    if marker == '\\"' and quote == '"':
      continue  # A backslash-escaped quote inside an outer double quote.
    if marker not in ("'", '"'):
      # Backtick escapes, mixed escape runs and typographic quotes all depend on
      # the surrounding shell context. They cannot safely establish a boundary.
      return None
  return None if quote else len(value)


def _headers(value, purpose, *, render=True):
  output = []
  offset = 0
  pattern = HEADER if render else OVERSIZED_HEADER
  while match := pattern.search(value, offset):
    if render:
      output.append(value[offset:match.end()])
    start = match.end()
    quote = value[match.start()-1] if match.start() and value[match.start()-1] in "'\"" else ''
    if value[start:start+1] in ("'", '"'):
      quote = value[start]
      start += 1
      if render:
        output.append(quote)
    # An unquoted header has no reliable shell boundary. Suppress its full line.
    if render:
      boundary = HEADER_END[quote].search(value, start)
      end = boundary.start() if boundary else len(value)
    else:
      end = _oversized_header_end(value, start, quote)
      if end is None or HEADER_NAME_ESCAPE.search(value, max(0, match.start()-2), start):
        purpose.opaque = True
        return ''
    payload = value[start:end]
    if not render and quote == '"':
      payload = payload.replace('\\"', '"')
    # Quoted header values can include a scheme, or several Digest/Signature parameters.
    parts = payload.split(None, 1)
    credentials = parts[-1] if parts else ''
    for item in HEADER_PARAM.finditer(credentials):
      _remember(purpose, item[1].strip("'\""))
    if credentials:
      _remember(purpose, credentials.split(None, 1)[0].strip("'\","))
    if render:
      output.append('…')
    offset = end
  return ''.join(output) + value[offset:] if render else ''


def _remember_match(match, purpose):
  secret = match[1].strip('\'"')
  prefix = match.string[match.start():match.start(1)]
  header = match.re is ASSIGNED and HEADER.fullmatch(prefix)
  if not header and not (prefix.lower().strip(' "\':=-') == 'key' and keyword.iskeyword(secret)):
    _remember(purpose, secret)
  if match.re in (OPTION, CURL_USER, CURL_OPTION) and ':' in secret:
    _remember(purpose, secret.partition(':')[2])
  return prefix + '…'


def _option_matches(value):
  # Examine each flag name once instead of restarting inside runs of punctuation.
  offset = 0
  for word in OPTION_WORD.finditer(value):
    if word.start() < offset:
      continue
    name = word.group()
    if '--' not in name:
      continue
    start = OPTION_START.search(name) if OPTION_SUFFIX.search(name) else BARE_OPTION.search(name)
    if start is not None:
      match = OPTION.match(value, word.start() + start.start())
      if match is not None:
        offset = match.end()
        yield match


def _curl_options(value):
  separators = SHELL_SEPARATOR.finditer(value)
  boundary = next(separators, None)
  segment_start = 0
  is_curl = None
  # Advance through the command separators once, even with many -u options.
  for match in CURL_OPTION.finditer(value):
    while boundary and boundary.start() < match.start():
      pos = boundary.start()
      continued = False
      if boundary.group() in ('\r', '\n'):
        check = pos - 1 if (boundary.group() == '\n' and pos > 0 and value[pos - 1] == '\r') else pos
        bs = 0
        while check - bs > 0 and value[check - 1 - bs] == '\\':
          bs += 1
        continued = (bs % 2) == 1
      if not continued:
        segment_start = boundary.end()
        is_curl = None
      boundary = next(separators, None)
    if is_curl is None:
      program = FIRST.match(value, segment_start, match.start())
      name = next((word for word in program.groups() if word), '') if program else ''
      if name.endswith('\\'):
        name = name.rstrip('\\')
      is_curl = PureWindowsPath(name).name.lower() in ('curl', 'curl.exe')
    if is_curl:
      yield match


def _replace_matches(value, matches, mask):
  parts, offset = [], 0
  for match in matches:
    parts.extend((value[offset:match.start()], mask(match)))
    offset = match.end()
  return ''.join(parts) + value[offset:] if parts else value


def _url_candidate(candidate, purpose):
  # Test for the scheme delimiter once per candidate, even in long dotted runs.
  return URL.sub(lambda match: _url(match, purpose), candidate.group(), count=1)


def _remember_shapes(value, purpose):
  for match in websteps.CREDENTIAL_SHAPE.finditer(value):
    _remember(purpose, match.group())
  # Build IDs and Darwin temporary roots are ordinary path components. Explicit
  # credential shapes, named assignments and previously discovered secrets still apply.
  for token in OPAQUE_WORD.finditer(value):
    if value[token.start()-1:token.start()] in ('/', '\\') or value[token.end():token.end()+1] in ('/', '\\'):
      continue
    for secret in websteps.query_credentials(token.group()):
      _remember(purpose, secret)


def _scrub_fields(value, purpose):
  if '://' in value:
    value = URL_CANDIDATE.sub(lambda candidate: _url_candidate(candidate, purpose), value)
  value = _headers(value, purpose)
  def mask(match):
    return _remember_match(match, purpose)
  for pattern in (AUTH, NESTED_ENCODED):
    value = pattern.sub(mask, value)
  value = _replace_matches(value, _option_matches(value), mask)
  for pattern in (CURL_USER, ASSIGNED):
    value = pattern.sub(mask, value)
  value = _replace_matches(value, _curl_options(value), mask)
  _remember_shapes(value, purpose)
  return websteps.redact_values(value, purpose.secrets)


def _harvest_fields(value, purpose):
  for match in _url_matches(value):
    _url(match, purpose, render=False)
    if purpose.opaque:
      return
  _headers(value, purpose, render=False)
  if purpose.opaque:
    return
  # In a discarded field, header masking must not hide a later named credential.
  for find in (AUTH.finditer, _option_matches, CURL_USER.finditer, ASSIGNED.finditer, _curl_options):
    for match in find(value):
      _remember_match(match, purpose)
      if purpose.opaque:
        return
  _remember_shapes(value, purpose)


def _reject(value, purpose):
  if '-----BEGIN' in value or '-----END' in value or len(value) > MAX_OVERSIZED_SCAN:
    purpose.opaque = True
    return True
  return False


def _scan_oversized(value, purpose):
  decoded = unquote(value) if '%' in value else value
  if decoded != value and _reject(decoded, purpose):
    return
  for text in (value, decoded) if decoded != value else (value,):
    # Do not assume an encoded payload is inspectable as plaintext, even inside
    # a wrapper or after other PowerShell options.
    if shell := POWERSHELL_NAME.search(text):
      for switch in PS_SWITCH.finditer(text, shell.end()):
        name = switch[1].lower()
        if name == 'ec' or 'encodedcommand'.startswith(name):
          purpose.opaque = True
          return
    # The input is bounded. Scan complete structures to retain context across
    # arbitrarily long header parameters, URL authorities and curl options.
    _harvest_fields(text, purpose)
    if purpose.opaque:
      return


def scrub(value, purpose, *, oversized=False, keep_newlines=False):
  """Sanitize a private display field, returning '' above MAX_DETAIL.

  The limit applies to every caller, including commands, paths, tool titles,
  queries and sanitize.
  """
  if purpose.opaque or not isinstance(value, str) or not value:
    return ''
  if _reject(value, purpose):
    return ''
  if purpose.text.header_tag:
    _remember(purpose, purpose.text.header_tag)
  if oversized or len(value) > MAX_DETAIL:
    _scan_oversized(value, purpose)
    return ''
  if any(unicodedata.category(c) in ('Cf', 'Cs') or (ord(c) < 32 and c not in '\r\n\t') for c in value):
    return ''
  value = _scrub_fields(value, purpose)
  decoded = unquote(value)
  if decoded != value:
    checked = _scrub_fields(decoded, purpose)
    if checked != decoded:
      value = checked
  if purpose.opaque:
    return ''
  if keep_newlines:
    return value.replace('\r\n', '\n').replace('\r', '\n').strip()
  return re.sub(r'[\r\n\t]+', ' ', value).strip()


def command(raw, purpose, *, keep_newlines=False):
  if purpose.opaque:
    return ''
  cmd = raw.get('command', raw.get('CommandLine', raw.get('argv')))
  if isinstance(cmd, list):
    if not cmd or not all(isinstance(arg, str) for arg in cmd):
      return ''
    program = cmd[0]
    body = shlex.join(cmd[1:])
    line = ' '.join((shlex.quote(program), body)) if body else shlex.quote(program)
  elif isinstance(cmd, str):
    line = cmd
    match = FIRST.match(cmd)
    if not match:
      return scrub(cmd, purpose, keep_newlines=keep_newlines)
    program = next(word for word in match.groups() if word)
    body = cmd[match.end():]
  else:
    return ''
  # Encoded commands and shell wrappers can return before the ordinary scrub.
  if _reject(line, purpose):
    return ''
  shell = PureWindowsPath(program).name.lower().removesuffix('.exe')
  oversized = len(line) > MAX_DETAIL
  if shell in ('powershell', 'pwsh') and not oversized:
    encoded = ENCODED.search(body)
    if encoded:
      _remember(purpose, encoded[1].strip("'\""))
      return '' if purpose.opaque else '<encoded command>'
  options = SWITCHES.get(shell)
  wrapper = re.match(options, body, re.I) if options else None
  if wrapper:
    if isinstance(cmd, list):
      # Only unwrap an argv payload if it is exactly one argument after the switch.
      prefix = wrapper.group().split()
      if len(cmd) == len(prefix) + 2:
        return scrub(cmd[-1], purpose, oversized=oversized, keep_newlines=keep_newlines)
    else:
      body = body[wrapper.end():].strip()
      if len(body) >= 2 and body[0] in "'\"" and body[-1] == body[0]:
        body = body[1:-1]
      return scrub(body, purpose, oversized=oversized, keep_newlines=keep_newlines)
  return scrub(line, purpose, keep_newlines=keep_newlines)


def paths(update, args, workspace, purpose):
  values = []
  locations = update.get('locations')
  for row in locations if isinstance(locations, list) else ():
    if isinstance(row, dict):
      values.append(row.get('path'))
      change = row.get('kind')
      if isinstance(change, dict):
        values.append(change.get('move_path') or change.get('movePath'))
  for key in ('path', 'file_path', 'filePath', 'target_file', 'filename', 'AbsolutePath', 'TargetFile',
              'source', 'source_path', 'destination', 'destination_path', 'new_path'):
    values.append(args.get(key))
  names = []
  for value in values:
    if not isinstance(value, str) or not value or '://' in value or any(ord(c) < 32 for c in value):
      continue
    windows = PureWindowsPath(value)
    if windows.is_absolute():
      value = str(windows)
    elif value.startswith('/'):
      value = posixpath.normpath(value)
    else:
      value = str(Path(workspace) / value)
    name = scrub(value, purpose)
    if name and name not in names:
      names.append(name)
  return scrub(' → '.join(names), purpose)


def tool(update, args, metadata, purpose):
  names = []
  for value in (update.get('toolServer'), update.get('toolName') or metadata.get('name') or update.get('title')):
    name = scrub(value, purpose)
    if name and name not in names:
      names.append(name)
  title = ' / '.join(names)
  for key in ('toolSummary', 'description', 'target', 'query'):
    target = scrub(args.get(key), purpose)
    if target:
      return scrub(f'{title} — {target}' if title else target, purpose)
  return scrub(title, purpose)
