"""Task #275. Project text at the Guest boundary, never rewrite a row or a shared cache entry."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import re
from urllib.parse import urlsplit

from .events import ApiError

MASK = '<redacted>'
TERMS_KEY = 'guest_redaction_terms'
_current = ContextVar('guest_projection', default=None)
# A short label can be an ordinary word even when a full registered DNS name is unambiguous.
_COMMON = frozenset("""
about after again also always and another apple back before black board both build change chat check client
cloud code command common computer connected core data default desktop development device disk done down drive
each file first from guest green have help here home host into just laptop last left light link live local login
machine main make message more name network next node note office open other over owner page path people plan please
private progress project public read release remote review right root runner running search server service shared
should show stage start status support system task team test that their them then there these they this time
user users using view web when where which white will windows with work worker world would your
""".split())
_DNS = re.compile(r'(?<![a-z0-9_.-])(?:[a-z0-9_-]{1,63}\.)+(?:local|lan|internal|home|ts\.net)(?![a-z0-9_-]|\.[a-z0-9])',
                  re.I | re.ASCII)
_JSON_STRING = re.compile(r'"(?:[^"\\\r\n]|\\.)*"')
_HOME = re.compile(r"""(?:[A-Z]:[\\/]+|/)(?:Users|home)[\\/]+([^\\/\s<>"'`(),;，。；]+)""", re.I)
# policy_hooks.LOCAL_PATH identifies prefixes. Consume the rest, including spaces in intermediate directories.
_TAIL = re.compile(r"""[^\s<>"'`|,;，。；、（）()\[\]{}]+""")
# Allow several words in a directory name, but stop at punctuation or the start of a separate path.
_NEXT_DIR = re.compile(r"""(?: [^:/\\\s<>"'|,;，。；、（）\[\]{}]+){1,5}[/\\]""")
_UNC = re.compile(r'\\\\[a-z0-9_.-]+\\', re.I)
# Machine values drive client behavior and contain no user-entered prose.
_ENUMS = frozenset(('kind', 'type', 'role', 'status', 'state', 'stage', 'phase', 'verdict', 'mode', 'access',
                    'item_type', 'conversation_kind', 'anchor_kind', 'parent_body_sha', 'slice', 'mime_type', 'error', 'authority'))


def _card_text(value, transform):
  # A quoted escape can render as a path, host or credential in a question card.
  if '\\' in value and 'lyra-questions' in value.lower():
    def clean(match):
      try:
        raw = json.loads(match[0])
      except ValueError:
        return match[0]
      safe = transform(raw)
      return match[0] if safe == raw else json.dumps(safe)
    value = _JSON_STRING.sub(clean, value)
  return transform(value)


def mask_credentials(value):
  """Remove credentials from live updates before truncation, without discarding the update."""
  if isinstance(value, str):
    from .policy_hooks import CREDENTIAL
    return _card_text(value, lambda text: CREDENTIAL.sub(MASK, text))
  if isinstance(value, dict):
    return {k: mask_credentials(v) for k, v in value.items()}
  if isinstance(value, (list, tuple)):
    return type(value)(mask_credentials(v) for v in value)
  return value


def reject_secrets(*values):
  """Non-configurable write floor for chat and task text, including legacy hosts."""
  for value in values:
    if mask_credentials(value) != value:
      raise ApiError(422, 'credential_rejected', 'Remove the credential before sending.')


def terms(app, actor, data=...):
  with app.db.tx() as c:
    app._hook_admin(c, actor)
    if data is ...:
      row = c.execute('SELECT value FROM meta WHERE key=?', (TERMS_KEY,)).fetchone()
      return {'terms': json.loads(row[0]) if row else []}
    items = data.get('terms') if isinstance(data, dict) else None
    if (not isinstance(items, list) or set(data) != {'terms'} or len(items) > 64
        or any(not isinstance(t, str) or not 1 <= len(t.strip()) <= 100
               or re.search(r'[\x00-\x1f\ud800-\udfff]', t) for t in items)):
      raise ApiError(422, 'bad_redaction_terms', 'Expected at most 64 single-line terms of 1 to 100 characters.')
    reject_secrets(items)
    items = list(dict.fromkeys(t.strip() for t in items))
    c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)', (TERMS_KEY, json.dumps(items)))
    return {'terms': items}


def _aliases(value):
  if not value or not isinstance(value, str):
    return
  try:
    host = urlsplit(value if '://' in value else '//' + value).hostname
  except ValueError:
    return
  if not host:
    return
  host = host.rstrip('.')
  if not re.fullmatch(r'[a-z0-9_-]+(?:\.[a-z0-9_-]+)*', host) or host.replace('.', '').isdigit():
    return
  if '.' in host:
    yield host
  short = host.partition('.')[0]
  if len(short) > 3 and short not in _COMMON and not short.isdigit():
    yield short


def _literals(values, *, boundary=False):
  if not values:
    return None
  pattern = '|'.join(re.escape(v) for v in sorted(values, key=len, reverse=True))
  if boundary:
    pattern = r'(?<![a-z0-9_-])(?:' + pattern + r')(?![a-z0-9_-])'
  # An excerpt may already contain the marker when the final Guest projection runs.
  if any(v.lower() in MASK for v in values):
    pattern = re.escape(MASK) + '|' + pattern
  return re.compile(pattern, re.I | (re.ASCII if boundary else 0))


def _paths(text):
  from .policy_hooks import LOCAL_PATH
  # The policy regex can include punctuation in a username or UNC share. Re-scan from the start.
  for pattern in (LOCAL_PATH, _UNC):
    end = 0
    for hit in pattern.finditer(text):
      if hit.start() < end:
        continue
      start = hit.start()
      match = _TAIL.match(text, start)
      if not match:
        continue
      end = match.end()
      quote = text[start-1] if start else ''
      if quote in ('"', "'", '`'):
        close = text.find(quote, end)
        if close >= 0 and '\n' not in text[end:close]:
          end = close
      else:
        while directory := _NEXT_DIR.match(text, end):
          end = _TAIL.match(text, directory.end() - 1).end()
      yield start, end - 1 if text[end-1] == '.' else end


class GuestRedactor:
  def __init__(self, db=None):
    self.db = db
    self.hosts = self.terms = None
    self.loaded = False

  def _load(self):
    hosts = set()
    if self.db is not None:
      with self.db.lock:
        c = self.db.conn
        for row in c.execute('SELECT host FROM presence WHERE host IS NOT NULL UNION SELECT host FROM host_aliases'):
          hosts.update(_aliases(row[0]))
        for row in c.execute('SELECT host_ref, address, slug, name FROM infra_nodes'):
          for field in row:
            hosts.update(_aliases(field))
        saved = c.execute('SELECT value FROM meta WHERE key=?', (TERMS_KEY,)).fetchone()
      self.terms = _literals(json.loads(saved[0])) if saved else None
    self.hosts = _literals(hosts, boundary=True)
    self.loaded = True

  def text(self, value):
    if not value or not isinstance(value, str) or value == MASK:
      return value
    if not self.loaded:
      self._load()
    return _card_text(value, self._plain)

  def _plain(self, value):
    from .policy_hooks import CREDENTIAL, IP, SECRET, _private_ip
    spans = []
    if '/' in value or '\\' in value:
      spans.extend(_paths(value))
      accounts = {m[1].rstrip('.') for m in _HOME.finditer(value) if m[1].rstrip('.')}
      # Account names may include spaces (notably on desktop systems).
      for left, right in spans:
        home = _HOME.match(value, left, right)
        if home:
          name = re.split(r'[/\\]', value[home.start(1):right], 1)[0]
          if ' ' in name:
            accounts.add(name)
      if accounts:
        spans.extend(m.span() for m in _literals(accounts, boundary=True).finditer(value))
    if '.' in value:
      spans.extend(m.span() for m in IP.finditer(value) if _private_ip(m[0]))
      spans.extend(m.span() for m in _DNS.finditer(value))
    for rule in (SECRET, CREDENTIAL, self.hosts, self.terms):
      if rule:
        spans.extend(m.span() for m in rule.finditer(value))
    if not spans:
      return value
    # Merge overlapping ranges in the original text. A term inside a hostname must not hide its suffix from us.
    parts, end = [], 0
    for left, right in sorted(spans):
      if left >= end:
        parts.extend((value[end:left], MASK))
      end = max(end, right)
    return ''.join(parts) + value[end:]

  def project(self, value, *, authored=False):
    """Enum keys are trusted only in server-defined objects, never in arbitrary author JSON."""
    if isinstance(value, dict):
      if authored:
        out, next_suffix = {}, {}
        for k, v in value.items():
          key = self.text(k) if isinstance(k, str) else k
          # Reserve literal keys, including numbered masks that occur later in the object.
          if key in out or (key != k and key in value):
            n = next_suffix.get(key, 2)
            while f'{key} ({n})' in out or f'{key} ({n})' in value:
              n += 1
            next_suffix[key] = n + 1
            key = f'{key} ({n})'
          out[key] = self.project(v, authored=True)
        return out
      return {k: v if k in _ENUMS and isinstance(v, str) else self.project(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
      return type(value)(self.project(v, authored=authored) for v in value)
    return self.text(value) if isinstance(value, str) else value


@contextmanager
def projection(db):
  """Share one rules snapshot across a Guest response, including excerpts made before truncation."""
  mask = GuestRedactor(db)
  token = _current.set(mask)
  try:
    yield mask
  finally:
    _current.reset(token)


def for_viewer(db, viewer):
  if viewer is None or 'kind' not in viewer.keys() or viewer['kind'] != 'guest':
    return None
  return _current.get() or GuestRedactor(db)


def guest_fragment(fn):
  """HTTP handlers apply the response snapshot once. Standalone fragments still get the static rules."""
  @wraps(fn)
  def projected(*args, **kwargs):
    result = fn(*args, **kwargs)
    return result if _current.get() is not None else GuestRedactor().project(result)
  return projected


def guest_output(fn):
  """Also protect direct service calls. Nested views are projected once by their enclosing Guest response."""
  @wraps(fn)
  def projected(self, *args, **kwargs):
    if _current.get() is not None:
      return fn(self, *args, **kwargs)
    with projection(self.db) as mask:
      return mask.project(fn(self, *args, **kwargs))
  return projected
