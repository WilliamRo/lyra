"""Local-only validation of search queries and public registrable domains."""

from collections import Counter
from functools import lru_cache
from itertools import groupby
from math import log2
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit


LABELS = {'search': 'Searched the web', 'fetch': 'Fetched a page'}
HEADERS = {'search': 'Searching the web', 'fetch': 'Fetching a page'}
PREFIXES = {'search': 'Searched the web for ', 'fetch': 'Fetched a page from '}
VALUE = r'''(?:"[^"]+"|'[^']+'|[^\s,;&]+|\S)'''
ASSIGNMENT = re.compile(
  r'(?ix)(?:password|passwd|pwd|secret|token|api[ _-]?key|access[ _-]?key|auth(?:orization)?|cookie|session)'
  rf'''["']?\s*[:=]\s*({VALUE})''')
AUTHORIZATION = re.compile(r'(?i)\b(?:bearer|basic)\s+([a-z0-9+/_.=~-]{8,})')
FLAG = re.compile(rf'(?i)(?<!\w)--?(?:token|password|passwd|pass|secret|api-?key|access-key|auth)(?:\s+|=)({VALUE})')
CREDENTIAL_SHAPE = re.compile(
  r'(?i)(?<![a-z0-9])(?:(?:sk-|sk_live_|gh[po]_|github_pat_|xox[a-z]-)[a-z0-9_./+=-]*|AKIA[a-z0-9]{16}|AIza[a-z0-9_-]{35})'
  r'|(?<![a-z0-9_-])eyJ[a-z0-9_-]*\.[a-z0-9_-]+\.[a-z0-9_-]+|-----BEGIN')
RUN = re.compile(r'[A-Za-z0-9_+/=-]{24,}')
LDH = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
IDNA_DOTS = str.maketrans({'。': '.', '．': '.', '｡': '.'})
PRIVATE_SUFFIXES = ('.local', '.internal', '.lan', '.home.arpa', '.corp')


def _label_char(char):
  return char.isalnum() or char in '-_' or unicodedata.category(char).startswith('M')


def value_forms(value):
  """Spellings used only for redaction, including IDN labels inside a query."""
  value = value.strip()
  if not value:
    return set()
  normalized = unicodedata.normalize('NFC', value)
  ascii_parts, unicode_parts = [], []
  for label, chars in groupby(normalized.translate(IDNA_DOTS), _label_char):
    ascii_part = unicode_part = ''.join(chars)
    if label:
      try:
        encoded = ascii_part.lower().encode('idna')
        ascii_part, unicode_part = encoded.decode('ascii'), encoded.decode('idna')
      except UnicodeError:
        pass  # Prose and invalid labels still have their original spelling.
    ascii_parts.append(ascii_part)
    unicode_parts.append(unicode_part)
  return {s.casefold() for s in (value, normalized, ''.join(ascii_parts), ''.join(unicode_parts))}


def redact_values(text, values):
  """Match folded substrings but preserve the original spelling of visible text."""
  if not values or not text:
    return text
  normalized = unicodedata.normalize('NFC', text)
  # IDNA separators occupy one character each. Fold them for comparison and
  # keep the original punctuation when copying visible spans.
  folded = normalized.translate(IDNA_DOTS).casefold()
  hidden = None
  for value in values:
    start = folded.find(value)
    if start < 0:
      continue
    if hidden is None:
      hidden = bytearray(len(folded))
    mark = b'\1' * len(value)
    while start >= 0:
      hidden[start:start+len(value)] = mark
      start = folded.find(value, start+1)
  if hidden is None:
    return text
  result = []
  offset = 0
  previous = False
  for char in normalized:
    end = offset + len(char.casefold())
    masked = any(hidden[offset:end])
    if not masked:
      result.append(char)
    elif not previous:
      result.append('…')
    previous, offset = masked, end
  return ''.join(result)


def contains_value(text, values):
  folded = unicodedata.normalize('NFC', text).translate(IDNA_DOTS).casefold()
  return any(v and unicodedata.normalize('NFC', v).translate(IDNA_DOTS).casefold() in folded for v in values)


def private_domain(host, private):
  return (contains_value(host, private) or
          contains_value(host.encode('ascii').decode('idna'), private))


def query_credentials(text):
  """Recognize credential shapes and explicit credential fields."""
  credentials = set(CREDENTIAL_SHAPE.findall(text))
  for pattern in (ASSIGNMENT, AUTHORIZATION, FLAG):
    for match in pattern.finditer(text):
      credentials.add(match[0])
      value = match[1].strip('\'"')
      credentials.add(value)
  credentials.update(value.rstrip('.,:!?)]}') for value in tuple(credentials))
  credentials.discard('')
  return credentials


def opaque_credentials(text):
  inferred = set()
  for run in RUN.findall(text):
    if not (any(c.isdigit() for c in run) and any(c.isalpha() for c in run)):
      continue
    size = len(run)
    if sum(n / size * log2(size / n) for n in Counter(run).values()) >= 3.5:
      inferred.add(run)
  return inferred


@lru_cache(maxsize=1)
def _suffix_rules():
  rules = set()
  try:
    source = Path(__file__).with_name('data') / 'public_suffix_list.dat'
    for line in source.read_text(encoding='utf-8').splitlines():
      if line and not line.startswith('//'):
        rules.add(line.encode('idna').decode('ascii').lower())
  except (OSError, UnicodeError):
    return frozenset()
  return frozenset(rules)


def _registrable(labels):
  rules = _suffix_rules()
  for i in range(len(labels)):
    suffix = '.'.join(labels[i:])
    if '!' + suffix in rules:
      return suffix
    if suffix in rules or '*.' + '.'.join(labels[i + 1:]) in rules:
      return '.'.join(labels[i - 1:]) if i else ''
  return ''  # Unknown suffixes are private by default.


def public_domain(url, private, *, remember=None):
  if not isinstance(url, str) or len(url) > 8192:
    return ''
  try:
    parts = urlsplit(url)
    host = parts.hostname
    # A scheme-less host is useful for redaction only.
    if host is None and re.fullmatch(r'[\w.-]+', url):
      host = url
    if not host:
      return ''
    if remember and host.endswith('.'):
      remember(host)
    host = host.removesuffix('.').lower()
    if remember:
      remember(host)
    labels = host.encode('idna').decode('ascii').lower().split('.')
    domain = _registrable(labels)
    if remember:
      remember(domain)
  except (ValueError, UnicodeError):
    return ''
  match = re.match(r'(?i)^https?://([^/?#]+)', url)
  if not match:
    return ''
  authority = match[1]
  if any(c in '@%\\[]' or c.isspace() or unicodedata.category(c).startswith('C') for c in authority):
    return ''
  try:
    _, colon, port = authority.partition(':')
    if parts.netloc != authority or (colon and (not re.fullmatch(r'[0-9]{1,5}', port) or int(port) > 65535)):
      return ''
    if len('.'.join(labels)) > 253 or any(not LDH.fullmatch(s) or s.isdigit() or s.startswith('0x') for s in labels):
      return ''
    decoded = '.'.join(s.encode('ascii').decode('idna') for s in labels)
    # Reject lossy IDNA mappings rather than displaying a different host.
    if not host.isascii() and decoded != host:
      return ''
  except (ValueError, UnicodeError):
    return ''
  ascii_host = '.'.join(labels)
  if (ascii_host.endswith(PRIVATE_SUFFIXES)
      or ascii_host == 'home.arpa' or contains_value(decoded, private) or contains_value(ascii_host, private)):
    return ''
  return domain
