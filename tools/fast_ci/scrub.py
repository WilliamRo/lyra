"""Scrubbing on the runner, before anything leaves the build host.

Two layers. First the strings only this host knows (its work folder, home, user name, host name, install and state
folders) and the patterns Lyra's own public audit looks for; then the same generic scrubber the server applies again
on arrival (lyra_server.ci.scrub_text, loaded from the runner's pinned install), so a miss on one side is caught on
the other. Loading either part is required: the runner refuses to start without them.
"""

import base64
import getpass
import importlib.util
import os
import re
import socket
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus, urlsplit

MAX_EXCERPT_BYTES = 2048
_AUDIT_RULES = ('PROD_DOMAIN_RE', 'LOC_HOST_RE', 'TAILSCALE_IP_RE', 'RFC1918_IP_RE', 'POSIX_HOME_RE', 'WIN_HOME_RE',
                'PERSONAL_MARKER_RE', 'EMAIL_RE', 'PEM_RE', 'SECRET_RE', 'SK_RE')

_WORD = r'[^\s\\/:*?"\'`<>|,;\[\]{}]+'
_SEG = rf'{_WORD}(?: {_WORD}){{0,2}}'              # up to three words, so "Program Files" or "My Folder" stay together
_LAST = r'[^\s\\/:*?"\'`<>|,;()\[\]{}]+'          # the last word of a path ends it
_SEP = r'[\\/]+'
_TAIL = rf'(?:(?:{_SEG}{_SEP})+(?:{_LAST})?|{_LAST})'
# A UNC share, backslash or forward-slash, doubled backslashes included, with spaces inside a segment.
_UNC = re.compile(rf'(?<![\w\\/:])(?:\\+|//)\??[\\/]?{_TAIL}')
# Drive-letter and file: locations that contain spaces ("C:\Program Files\...", "file:///C:/My Docs/...").
_SPACED_WIN = re.compile(rf'(?<![A-Za-z0-9])[A-Za-z]:{_SEP}{_TAIL}?')
_SPACED_FILE = re.compile(rf'(?i)\bfile:(?://[^\s/\'"<>]*)?/(?:[A-Za-z]:/)?(?:(?:{_SEG}/)*{_LAST})?')


# user:password@ (or a bare token@) in front of a host of any kind, an IP address included: the server's scrubber
# misses a password in front of a private IP address because it reads the address first.
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{1,15}://)[^\s/@'\"<>]+@")


def secret_forms(secret):
  """The secret and the usual ways it turns up in output: percent-encoded, hex, and base64 at any alignment.

  A base64 string inside a longer one differs from the secret's own encoding at its edges, so each form keeps only the
  middle that does not depend on the neighbours (the offset of 0, 1 or 2 bytes decides how many characters to drop).
  """
  secret = (secret or '').strip()
  if len(secret) < 8:
    return []
  raw = secret.encode('utf-8')
  forms = {secret, quote(secret, safe=''), quote_plus(secret), raw.hex(), raw.hex().upper()}
  for shift, drop in enumerate((0, 2, 3)):
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
      middle = encode(b'\0' * shift + raw).decode('ascii').rstrip('=')[drop:-1]
      if len(middle) >= 8:
        forms.add(middle)
  return sorted(forms, key=len, reverse=True)


def credential_secrets(path):
  """The passwords in a `git credential store` file (one URL per line), so they can be scrubbed by value."""
  found = []
  try:
    lines = Path(path).read_text(encoding='utf-8').splitlines()
  except OSError:
    return found
  for line in lines:
    try:
      password = urlsplit(line.strip()).password
    except ValueError:
      continue
    if password:
      found.append(password)
  return found


def load_server_scrub(install_dir):
  """scrub_text from the pinned install's server package."""
  server = Path(install_dir) / 'server'
  if not (server / 'lyra_server' / 'ci.py').is_file():
    raise RuntimeError(f'{install_dir} has no server/lyra_server/ci.py: pin an install that includes Task #262 Batch A')
  spec = importlib.util.spec_from_file_location('fast_ci_server_scrub', server / 'lyra_server' / 'ci.py',
                                                submodule_search_locations=None)
  # ci.py imports its siblings with relative imports, so it must load as part of its package.
  sys.path.insert(0, str(server))
  try:
    from lyra_server.ci import scrub_text            # noqa: PLC0415
  finally:
    sys.path.remove(str(server))
  del spec
  return scrub_text


def load_audit_rules(install_dir):
  path = Path(install_dir) / 'scripts' / 'public_audit.py'
  if not path.is_file():
    raise RuntimeError(f'{path} is missing')
  spec = importlib.util.spec_from_file_location('fast_ci_public_audit', path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  rules = [getattr(module, name) for name in _AUDIT_RULES if isinstance(getattr(module, name, None), re.Pattern)]
  if len(rules) < 6:
    raise RuntimeError('the pinned public_audit.py no longer exposes its rules; update tools/fast_ci/scrub.py')
  return rules


def clip_bytes(text, limit=MAX_EXCERPT_BYTES):
  raw = text.encode('utf-8')
  if len(raw) <= limit:
    return text
  cut = raw[:limit - 3].decode('utf-8', 'ignore').rstrip()
  return cut + '...'


def standalone(word):
  """A pattern that finds `word` only when it is a whole name: not inside lyra_server, lyra-link or lyra.py."""
  return re.compile(rf'(?<![\w.-]){re.escape(word)}(?![\w-]|\.\w)')


class Scrubber:
  def __init__(self, server_scrub, audit_rules, known=(), secrets=(), words=()):
    self.server_scrub = server_scrub
    self.audit_rules = list(audit_rules)
    self.secrets = sorted({form for value in secrets for form in secret_forms(value)}, key=len, reverse=True)
    # Longest first, so a folder is replaced before the shorter folder inside it.
    self.known = sorted((k for k in known if k[0] and len(k[0]) >= 3), key=lambda k: -len(k[0]))
    # Names (the account, the host) are short and turn up inside longer names, so they are replaced only on their own.
    self.words = [(standalone(w), repl) for w, repl in sorted(set(words), key=lambda k: -len(k[0])) if w and len(w) >= 3]

  @classmethod
  def for_host(cls, install_dir, *, workdirs=(), extra_known=(), secrets=()):
    known = [(s, '<dir>') for p in workdirs for s in dict.fromkeys((str(Path(p)), os.path.realpath(p)))]
    home = str(Path.home())
    known += [(home, '<home>'), (str(install_dir), '<install>')]
    words = []
    try:
      words.append((getpass.getuser(), '<user>'))
    except (KeyError, OSError):
      pass
    words += [(socket.gethostname(), '<host>'), (socket.getfqdn(), '<host>')]
    known += list(extra_known)
    return cls(load_server_scrub(install_dir), load_audit_rules(install_dir), known, secrets, words)

  def scrub(self, text, worktree=None, limit=MAX_EXCERPT_BYTES):
    if not isinstance(text, str):
      return ''
    if worktree:                                       # a path inside the checkout reads as a relative path
      candidates = {str(worktree).rstrip('/\\'), os.path.realpath(worktree).rstrip('/\\')}
      for wt in sorted(candidates, key=len, reverse=True):      # /private/tmp/x before /tmp/x
        text = text.replace(wt + '/', '').replace(wt + '\\', '').replace(wt, '.')
    for form in self.secrets:                          # before anything else rewrites the text around a secret
      text = text.replace(form, '<secret>')
    text = _USERINFO.sub(r'\1<secret>@', text)
    for needle, repl in self.known:
      text = text.replace(needle, repl)
    for rx, repl in self.words:
      text = rx.sub(repl, text)
    for rx in (_SPACED_FILE, _SPACED_WIN, _UNC):
      text = rx.sub('<path>', text)
    for rx in self.audit_rules:
      text = rx.sub('<redacted>', text)
    text = self.server_scrub(text, limit=limit)
    return clip_bytes(text, limit)
