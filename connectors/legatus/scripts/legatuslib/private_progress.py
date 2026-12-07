"""Select and sanitize display fields for explicitly private progress cards."""

from pathlib import Path, PureWindowsPath
import keyword
import posixpath
import re
import shlex
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit

from . import websteps


VALUE = r'''(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&'"<>]+)'''
KEY = r'(?:[\w.-]*(?:token|secret|password|passwd|credential|api[_-]?key|signature)|pwd|key|sig|invite|cookie|auth|authorization)'
ASSIGNED = re.compile(rf'''(?i)(?<![\w-])(?:--?)?{KEY}["']?\s*[:=]\s*({VALUE})''')
OPTION = re.compile(rf'(?i)(?<!\w)--(?:{KEY}|user|proxy-user)(?:=|\s+)({VALUE})')
CURL_USER = re.compile(r'''(?i)(?<!\S)-u\s*("[^"\r\n]*:[^"\r\n]*"|'[^'\r\n]*:[^'\r\n]*'|[^\s:'"]+:[^\s'"]+)''')
CURL_OPTION = re.compile(rf'(?<!\S)-u\s*({VALUE})')
AUTH = re.compile(rf'(?i)\b(?:Bearer|Basic)\s+({VALUE})')
HEADER = re.compile(r'''(?i)\b(?:proxy-)?authorization["']?\s*[:=][ \t]*''')
ENCODED = re.compile(rf'(?i)(?<!\S)[-/](?:e|ec|enc(?:odedcommand)?)(?:\s+|:)({VALUE})')
NESTED_ENCODED = re.compile(r'''(?i)\b(?:powershell|pwsh)(?:\.exe)?["']?[ \t]+'''
                            r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*'
                            rf'[-/](?:e|ec|enc(?:odedcommand)?)(?:\s+|:)({VALUE})')
URL = re.compile(r'''(?i)\b[a-z][a-z0-9+.-]*://[^\s<>"']+''')
OPAQUE_WORD = re.compile(r'[A-Za-z0-9_+=-]{24,}')
FIRST = re.compile(r'''^\s*(?:"([^"]+)"|'([^']+)'|([^\s"']+))\s+''')
SWITCHES = {
  'pwsh': r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*-(?:c|command)\s+',
  'powershell': r'(?:-(?:NoProfile|NoLogo|NonInteractive|NoExit|Mta|Sta)\s+)*-(?:c|command)\s+',
  'cmd': r'(?:/[dqs]\s+)*/c\s+',
  'bash': r'-(?:lc|cl|c)\s+',
  'sh': r'-(?:lc|cl|c)\s+',
  'zsh': r'-(?:lc|cl|c)\s+',
}


def _remember(purpose, value):
  if 5 <= len(value) <= 16384:
    purpose.secrets.add(unicodedata.normalize('NFC', value).casefold())
    purpose._seal()


def remember_arguments(args, purpose):
  """Learn named credentials even when an allowed target repeats the bare value."""
  for key, value in args.items():
    if not isinstance(key, str):
      continue
    if key.lower() in ('headers', 'env', 'environment') and isinstance(value, dict):
      for name, nested in value.items():
        if isinstance(name, str) and re.fullmatch(KEY, name, re.I) and isinstance(nested, str):
          scrub(nested, purpose)
          _remember(purpose, nested)
    elif re.fullmatch(KEY, key, re.I) and isinstance(value, str):
      scrub(value, purpose)
      _remember(purpose, value)


def _url(match, purpose):
  raw = match.group()
  try:
    parts = urlsplit(raw)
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
      elif (embedded := URL.search(decoded)):
        # Redirects can carry a second credential-bearing authority or signed URL.
        # Keep the outer destination. Do not cache the embedded request as a target.
        nested = urlsplit(embedded.group())
        for credential in (nested.username, nested.password):
          if credential:
            _remember(purpose, unquote(credential))
        for credential in websteps.query_credentials(decoded):
          _remember(purpose, credential)
      elif param:
        kept.append(param)
    return urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '&'.join(kept), parts.fragment))
  except (UnicodeError, ValueError):
    return '…'


def _headers(value, purpose):
  output = []
  offset = 0
  while match := HEADER.search(value, offset):
    output.append(value[offset:match.end()])
    start = match.end()
    quote = value[match.start()-1] if match.start() and value[match.start()-1] in "'\"" else ''
    if value[start:start+1] in ("'", '"'):
      quote = value[start]
      start += 1
      output.append(quote)
    # An unquoted header has no reliable shell boundary. Suppress its full line.
    boundary = re.search(r'(?<!\\)' + re.escape(quote) + r'|[\r\n]' if quote else r'[\r\n]', value[start:])
    end = start + boundary.start() if boundary else len(value)
    payload = value[start:end]
    # Quoted header values can include a scheme, or several Digest/Signature parameters.
    parts = payload.split(None, 1)
    credentials = parts[-1] if parts else ''
    for item in re.finditer(rf'(?:^|[, \t])[\w-]+=({VALUE})', credentials):
      _remember(purpose, item[1].strip("'\""))
    if credentials:
      _remember(purpose, credentials.split()[0].strip("'\","))
    output.append('…')
    offset = end
  return ''.join(output) + value[offset:]


def _scrub_fields(value, purpose):
  value = URL.sub(lambda match: _url(match, purpose), value)
  value = _headers(value, purpose)
  def mask(match):
    secret = match[1].strip('\'"')
    prefix = match.group()[:match.start(1)-match.start()]
    if not (prefix.lower().strip(' "\':=-') == 'key' and keyword.iskeyword(secret)):
      _remember(purpose, secret)
    if match.re in (OPTION, CURL_USER, CURL_OPTION) and ':' in secret:
      _remember(purpose, secret.partition(':')[2])
    return prefix + '…'
  for pattern in (AUTH, NESTED_ENCODED, OPTION, CURL_USER, ASSIGNED):
    value = pattern.sub(mask, value)
  def curl_option(match):
    # curl also accepts a username or API credential without a colon.
    prefix = re.split(r'[;&|\r\n]', value[:match.start()])[-1].lstrip()
    program = FIRST.match(prefix)
    if program and PureWindowsPath(next(word for word in program.groups() if word)).name.lower() in ('curl','curl.exe'):
      return mask(match)
    return match.group()
  value = CURL_OPTION.sub(curl_option, value)
  for match in websteps.CREDENTIAL_SHAPE.finditer(value):
    _remember(purpose, match.group())
  # Build IDs and Darwin temporary roots are ordinary path components. Explicit
  # credential shapes, named assignments and previously discovered secrets still apply.
  for token in OPAQUE_WORD.finditer(value):
    if value[token.start()-1:token.start()] in ('/', '\\') or value[token.end():token.end()+1] in ('/', '\\'):
      continue
    for secret in websteps.query_credentials(token.group()):
      _remember(purpose, secret)
  return websteps.redact_values(value, purpose.secrets)


def scrub(value, purpose):
  if purpose.opaque or not isinstance(value, str) or not value:
    return ''
  if len(value) > 16384 or '-----BEGIN' in value or '-----END' in value:
    purpose.opaque = True
    return ''
  if any(unicodedata.category(c) in ('Cf', 'Cs') or (ord(c) < 32 and c not in '\r\n\t') for c in value):
    return ''
  if purpose.text.header_tag:
    _remember(purpose, purpose.text.header_tag)
  value = _scrub_fields(value, purpose)
  decoded = unquote(value)
  if decoded != value:
    checked = _scrub_fields(decoded, purpose)
    if checked != decoded:
      value = checked
  if purpose.opaque:
    return ''
  return re.sub(r'[\r\n\t]+', ' ', value).strip()


def command(raw, purpose):
  cmd = raw.get('command', raw.get('CommandLine', raw.get('argv')))
  if isinstance(cmd, list):
    if not cmd or not all(isinstance(arg, str) for arg in cmd):
      return ''
    program = cmd[0]
    body = shlex.join(cmd[1:])
  elif isinstance(cmd, str):
    match = FIRST.match(cmd)
    if not match:
      return scrub(cmd, purpose)
    program = next(word for word in match.groups() if word)
    body = cmd[match.end():]
  else:
    return ''
  shell = PureWindowsPath(program).name.lower().removesuffix('.exe')
  if shell in ('powershell', 'pwsh'):
    encoded = ENCODED.search(body)
    if encoded:
      _remember(purpose, encoded[1].strip("'\""))
      return '<encoded command>'
  options = SWITCHES.get(shell)
  wrapper = re.match(options, body, re.I) if options else None
  if wrapper:
    if isinstance(cmd, list):
      # Only unwrap an argv payload if it is exactly one argument after the switch.
      prefix = wrapper.group().split()
      if len(cmd) == len(prefix) + 2:
        return scrub(cmd[-1], purpose)
    else:
      body = body[wrapper.end():].strip()
      if len(body) >= 2 and body[0] in "'\"" and body[-1] == body[0]:
        body = body[1:-1]
      return scrub(body, purpose)
  return scrub(shlex.join(cmd) if isinstance(cmd, list) else cmd, purpose)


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
