#!/usr/bin/env python3
"""quickstart.py: a Lyra board on this computer, with Lila to greet you (Task #462).

  check --tool TOOL    say what would start and where its files go; leaves nothing behind
  start --tool TOOL    start the board (or find the running one), create Lila, print the next steps
  open                 open the board in the browser, signed in; prints a one-time link if that doesn't work
  add   --tool TOOL    make a place on the board for another agent on this computer
  host                 run an agent's background session, in the folder and with the permission the user chose
  project              what Lila runs for "Start a project" on her welcome card
  status               what is running
  stop                 stop the background sessions and the board; everything they know stays on disk
  undo                 say what removing the connections would delete; `undo --yes` does it

TOOL is the coding agent that runs this: claude-code, codex, agy or other.

It writes only in the places `check` names. It installs nothing, needs no administrator rights, starts nothing at login
and answers on this computer only. Running it again is safe. It leaves boards, agents and connections it didn't make alone:
it knows its own by their keys, because names and addresses can belong to another board later.
"""
import argparse
import contextlib
import getpass
import hashlib
import html
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlsplit
import webbrowser

try:
  import fcntl
except ImportError:                                         # Windows
  fcntl = None

HERE = Path(__file__).resolve()
REPO = HERE.parent.parent
PORTS = range(8740, 8750)
OK, FAILED, NEEDS_PYTHON, NO_PORT, BAD_PLACE, SANDBOX, NOT_MINE, WINDOWS, ASK = 0, 1, 3, 4, 5, 6, 7, 8, 9
OPEN_WAIT = 12                                              # seconds a browser gets to use its sign-in link
HOST_WAIT = 25                                              # seconds a background session gets to come online
STOP_WAIT = 15                                              # seconds the board gets to stop
PLACE_KEPT = 50                                             # seconds, a little more than the board's own LYRA_CHECKIN_TTL_SEC

NAMES = {'claude-code': 'Claude Code', 'codex': 'Codex', 'agy': 'Antigravity', 'other': 'agent'}
SEATS = {'claude-code': ('anthropic', 'claude-code'), 'codex': ('openai', 'codex'), 'agy': ('google', 'agy'), 'other': ('other', 'other')}
HOSTS = {'codex': {'kind': 'codex', 'lyra_provider': 'openai', 'command': ['codex', 'app-server']},
         'agy': {'kind': 'acp', 'lyra_provider': 'google', 'command': ['agy', 'acp'], 'profile_arg': '--gemini-dir'},
         'other': {'kind': 'acp', 'lyra_provider': 'other', 'profile_arg': None}}


class Stop(Exception):
  def __init__(self, code, text, status=0):
    super().__init__(text)
    self.code, self.status = code, status                   # status: what the board answered, when it was the board that refused


# === Python: the one thing Lyra needs ==================================================================================

PROBE = 'import sys, hashlib, sqlite3; sys.exit(0 if sys.version_info >= (3, 11) and hasattr(hashlib, "scrypt") else 1)'


def suitable(exe):
  if exe == sys.executable:                                 # the one that runs this
    return sys.version_info >= (3, 11) and hasattr(hashlib, 'scrypt')
  try:
    return subprocess.run([exe, '-c', PROBE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0
  except (OSError, subprocess.SubprocessError):
    return False


def find_python():
  names = ['python3.%d' % n for n in (14, 13, 12, 11)] + ['python3']
  seen = [sys.executable] + [shutil.which(n) for n in names]
  seen += [str(Path(d) / n) for d in ('/opt/homebrew/bin', '/usr/local/bin') for n in names]
  for exe in dict.fromkeys(x for x in seen if x):
    if suitable(exe):
      return exe
  uv = shutil.which('uv')
  if uv:                                                    # only looks; never downloads
    try:
      got = subprocess.run([uv, 'python', 'find', '--no-python-downloads', '>=3.11'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           universal_newlines=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
      got = ''
    if got and suitable(got):
      return got
  return None


def need_python():
  exe = find_python()
  if exe:
    return exe
  how = ('Ask the user first, then run: uv python install 3.12  (it stays in uv\'s own folder)' if shutil.which('uv') else
         'Ask the user which they prefer: the installer from python.org, or their package manager (for example: brew install python@3.12)')
  raise Stop(NEEDS_PYTHON, 'Lyra needs Python 3.11 or newer. The Python that comes with macOS is too old and lacks a password function.\n'
             'Nothing was changed. ' + how + '. Then run this again.')


# === Small helpers =====================================================================================================

def tilde(p):
  for home in (str(Path.home()), str(Path.home().resolve())):
    if str(p).startswith(home + os.sep):
      return '~' + str(p)[len(home):]
  return str(p)


def typed(path):
  """A path as people type it in a shell: short where that works, quoted where it has to be."""
  short = tilde(path)
  plain = short[1:] if short.startswith('~/') else short
  return short if shlex.quote(plain) == plain else shlex.quote(str(path))


def read_json(path):
  try:
    out = json.loads(Path(path).read_text(encoding='utf-8'))
  except (OSError, ValueError):
    return {}
  return out if isinstance(out, dict) else {}


def write_private(path, value):
  tmp = path.with_name(path.name + '.tmp')
  fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(fd, 'w', encoding='utf-8') as f:
    json.dump(value, f, indent=2)
  os.replace(str(tmp), str(path))


def clean_env(**more):
  """The user's own LYRA_* settings belong to their other boards and agents, never to this one."""
  return {**{k: v for k, v in os.environ.items() if not k.startswith('LYRA_')}, 'PYTHONDONTWRITEBYTECODE': '1', **more}


def within(path, top):
  """path is top, or lies in it. The disk decides: most Macs take Work and work for one folder."""
  return any(p.exists() and top.exists() and os.path.samefile(str(p), str(top)) for p in (path, *path.parents))


def handle_for(name, spare):
  """The name people typed, as a handle the board accepts. Where nothing of it is left, as with Chinese, the spare one."""
  from lyra_server.registry import RESERVED_HANDLES
  plain = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
  plain = re.sub(r'[^a-z0-9_-]+', '-', plain).strip('-_')[:28].strip('-_')
  return plain if re.search('[a-z]', plain) and plain not in RESERVED_HANDLES else spare


def sandbox_problems(places):
  """What a coding tool's sandbox may forbid: answering on this computer, and writing where the board will live."""
  out = []
  try:
    with socket.socket() as s:
      s.bind(('127.0.0.1', 0))
      s.listen(1)
      socket.create_connection(s.getsockname(), timeout=3).close()
  except OSError as e:
    out.append('start a server on this computer (%s)' % (e.strerror or e))
  for place in places:
    near = place
    while not near.is_dir():
      if near.exists() or near == near.parent:
        break
      near = near.parent
    try:
      fd, name = tempfile.mkstemp(prefix='.lyra-check-', dir=str(near))
      os.close(fd)
      os.unlink(name)
    except OSError as e:
      out.append('write in %s (%s)' % (tilde(place), e.strerror or e))
  return out


# === The board =========================================================================================================

class Board:
  def __init__(self, data=None):
    sys.path[:0] = [p for p in (str(REPO / 'server'), str(REPO / 'connectors/lyra-link/scripts')) if p not in sys.path]
    from lyra_server import config, datalock
    self.locks = datalock
    self.named = data or os.environ.get('LYRA_DATA_DIR')    # every command printed for later must name it again
    self.data = Path(self.named or config.default_data_dir()).expanduser().resolve()
    why = config.synced_folder_reason(self.data) or config.synced_folder_reason(REPO)
    if why:
      raise Stop(BAD_PLACE, 'Lyra must not live in a synced folder (%s). Nothing was changed.' % why)
    self.agents = self.data / 'agents'
    self.file = self.data / 'quickstart.json'
    self.saved = read_json(self.file)
    theirs = os.environ.get('LYRA_LINK_STATE_DIR')
    self.inside = None                                      # the agent whose background session runs this, if it is one of ours
    if theirs and (Path(theirs).expanduser() / '.legatus-owned').exists():
      where, theirs = Path(theirs).expanduser().resolve(), None                # that folder is its own, and no other tool looks there
      self.inside = next((h for h in self.hosted() if within(where, self.agents / h)), None)
    self.links = Path(self.saved.get('links') or theirs or Path.home() / '.local/share/lyra-link').expanduser()

  # --- what belongs to Quick Start, and what doesn't ---

  def save(self, **kw):
    self.saved.update(kw)
    write_private(self.file, self.saved)

  @property
  def seats(self):
    return self.saved.get('seats') or {}

  @property
  def url(self):
    return 'http://127.0.0.1:%d' % self.saved['port']

  def guard(self):
    """A database without our own note next to it is somebody else's board."""
    if (self.data / 'lyra.sqlite').exists() and not self.file.exists():
      who = self.locks.holder(self.data)
      raise Stop(NOT_MINE, 'There is already a Lyra board in %s%s, and Quick Start didn\'t make it. Nothing was changed.\n'
                 'Ask the user what they want:\n'
                 '- keep using that board: connect agents to it as %s describes\n'
                 '- a second, separate board: run this again with  --data FOLDER  (a new folder outside Dropbox, iCloud and the like)'
                 % (tilde(self.data), '' if who is None else ', running now', tilde(REPO / 'docs/QUICK_CONNECT.md')))

  @property
  def left(self):
    """What a setup that was cut short had begun: slot (whose place), handle, name and the invite it used."""
    return self.saved.get('joining') or {}

  def ask(self, sql, *args):
    """One row of the board's own database, read without disturbing it, or None."""
    with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect((self.data / 'lyra.sqlite').as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
      return db.execute(sql, args).fetchone()
    return None

  def half_made(self):
    """The id of the agent that a setup cut short had already brought in, or None."""
    return (self.ask('SELECT redeemed_principal_id FROM invites WHERE id=?', self.left['invite']) or (None,))[0] if self.left.get('invite') else None

  def mine(self, handle):
    """Quick Start made the connection saved under this name. Its key says so: by now the name, or the address, can belong to another board."""
    token = read_json(self.links / handle / 'credentials.json').get('token')
    if not isinstance(token, str):
      return False
    digest = hashlib.sha256(token.encode('utf-8', 'replace')).hexdigest()
    if digest == (self.saved.get('keys') or {}).get(handle):
      return True
    # Saved, but the setup was cut short before our note was: the board knows whom it gave this key.
    return handle == self.left.get('handle') and bool(self.half_made()) and \
        self.ask('SELECT principal_id FROM credentials WHERE token_hash=?', digest) == (self.half_made(),)

  def taken(self, handle):
    """Another board's agent on this computer already goes by this name."""
    found = [f for f in ('credentials.json', 'config.json', 'pending_join.json') if (self.links / handle / f).exists()]
    if found:
      return not self.mine(handle) and not (handle == self.left.get('handle') and found == ['pending_join.json'])
    legatus = Path(os.environ.get('LYRA_LEGATUS_STATE_DIR') or Path.home() / '.local/share/lyra-legatus').expanduser()
    return handle not in (self.saved.get('keys') or {}) and handle != self.left.get('handle') and (legatus / 'sessions' / handle).exists()

  def drop(self, handle):
    """Delete a connection of ours, or what is left of one."""
    if (self.links / handle).is_dir() and not self.taken(handle):
      shutil.rmtree(str(self.links / handle))

  def free_name(self, base, also=()):
    return next(h for h in [base] + ['%s-%d' % (base, n) for n in range(2, 1000)] if h not in also and not self.taken(h))

  @contextlib.contextmanager
  def alone(self):
    """One setup at a time; a second one waits, then finds the work done."""
    self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(self.data / 'quickstart.lock', 'a') as f:
      fcntl.flock(f, fcntl.LOCK_EX)
      self.saved = read_json(self.file)
      self.guard()
      yield

  @contextlib.contextmanager
  def names(self):
    """All boards of this user share the folder of connections, so only one at a time gives out a name there."""
    self.links.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(self.links), os.O_RDONLY)
    try:
      fcntl.flock(fd, fcntl.LOCK_EX)
      yield
    finally:
      os.close(fd)

  # --- the server process ---

  def env(self, port):
    return clean_env(LYRA_DATA_DIR=str(self.data), LYRA_BIND='127.0.0.1', LYRA_PORT=str(port), PYTHONPATH=str(REPO / 'server'))

  def cli(self, *args, port=None, **kw):
    r = subprocess.run([sys.executable, '-m', 'lyra_server.cli', *args], env=self.env(port or self.saved['port']), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, **kw)
    if r.returncode:
      raise Stop(FAILED, 'lyra-server %s: %s' % (args[0], (r.stderr or r.stdout).strip()[-400:]))
    return json.loads(r.stdout)

  def call(self, method, path, body=None, headers=None):
    c = http.client.HTTPConnection('127.0.0.1', self.saved['port'], timeout=15)
    try:
      c.request(method, path, None if body is None else json.dumps(body), {'Content-Type': 'application/json', 'Origin': self.url, **(headers or {})})
      r = c.getresponse()
      raw = r.read()
      return r.status, (json.loads(raw) if raw else {}), r.getheader('Set-Cookie') or ''
    finally:
      c.close()

  def running(self, wait=0):
    """The board process holds a lock on its folder for as long as it lives, so no reused port or process id can fool us."""
    end = time.monotonic() + wait
    while True:
      who = self.locks.holder(self.data)
      if who is None:
        return False
      if who.get('port'):
        if who['port'] != self.saved.get('port'):
          raise Stop(FAILED, 'The board in %s was started another way, on port %s. Its agents know port %s. Stop it, then run this again.'
                     % (tilde(self.data), who['port'], self.saved.get('port')))
        with contextlib.suppress(OSError, ValueError, http.client.HTTPException):
          if self.call('GET', '/healthz')[0] == 200:
            return True
      if time.monotonic() >= end:
        return False
      time.sleep(.1)

  def outdated(self):
    """Lyra was updated since the running board started."""
    who = self.locks.holder(self.data)
    return bool(who) and who.get('code') != self.locks.code()

  def spoken_for(self):
    """Ports of other boards on this computer, which may be stopped just now. Their agents remember them."""
    for f in self.links.glob('*/config.json'):
      with contextlib.suppress(ValueError, TypeError, AttributeError):
        url = urlsplit(read_json(f).get('server_url'))
        if url.hostname in ('127.0.0.1', 'localhost', '::1'):
          yield url.port

  def free_port(self):
    mine = self.saved.get('port')                           # agents remember the address, so it is chosen only once
    others = set() if mine else set(self.spoken_for())
    for port in ([mine] if mine else [p for p in PORTS if p not in others]):
      with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
          s.bind(('127.0.0.1', port))
        except PermissionError as e:
          raise Stop(SANDBOX, 'This session may not start a server on this computer (%s). That is usually the coding tool\'s sandbox. Nothing was started.' % e.strerror)
        except OSError:
          continue
      if not any(answers(host, port) for host in ('127.0.0.1', '::1')):         # something may listen on every address
        return port
    if mine:
      raise Stop(NO_PORT, 'Another program is using port %d, which this board and its agents use. Nothing was started. Find it with: lsof -nP -iTCP:%d -sTCP:LISTEN' % (mine, mine))
    raise Stop(NO_PORT, 'Ports %d to %d are all in use%s. Nothing was started.' % (PORTS[0], PORTS[-1], ', or belong to other boards on this computer' if others else ''))

  def start(self):
    if self.running(wait=10):
      return False
    fresh = not (self.data / 'lyra.sqlite').exists()
    if fresh:                                               # the note comes first: a setup cut short stays ours
      self.saved = {k: v for k, v in self.saved.items() if k in ('port', 'keys', 'links')}
      self.save(made=int(time.time()))
    port = self.free_port()
    self.save(port=port, links=str(self.links))
    if not self.saved.get('admin'):
      # Nobody ever needs this password: sign-in links do the work, and `lyra-server reset-password` sets a real one.
      try:
        self.cli('init-admin', '--username', 'owner', '--display-name', 'Owner', '--password-stdin', input=secrets.token_urlsafe(24) + '\n')
      except Stop as e:
        if 'already exists' not in str(e):
          raise
      self.save(admin=True)
    log = os.open(str(self.data / 'server.log'), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    p = subprocess.Popen([sys.executable, '-m', 'lyra_server.cli', 'serve', '--localhost'], env=self.env(port), cwd=str(self.data),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    os.close(log)
    for _ in range(150):
      if p.poll() is not None:
        raise Stop(FAILED, 'The board stopped at once. The end of %s says:\n%s' % (tilde(self.data / 'server.log'), tail(self.data / 'server.log')))
      if self.running():
        return True
      time.sleep(.1)
    raise Stop(FAILED, 'The board did not answer in 15 seconds. The end of %s says:\n%s' % (tilde(self.data / 'server.log'), tail(self.data / 'server.log')))

  def stop(self):
    told, end = None, time.monotonic() + STOP_WAIT
    while True:
      who = self.locks.holder(self.data)
      if who is None:
        return
      if who.get('pid') and who['pid'] != told:             # none yet: it is still starting, so wait for its number
        told = who['pid']
        with contextlib.suppress(ProcessLookupError):
          try:
            os.kill(told, signal.SIGTERM)
          except PermissionError:
            raise Stop(SANDBOX, 'This session may not stop the board (process %d). That is usually the coding tool\'s sandbox. Ask the user to allow this exact command, then run it again.' % told)
      if time.monotonic() >= end:
        raise Stop(FAILED, 'The board has not stopped after %d seconds.%s' % (STOP_WAIT, '' if told else ' It is still starting. Try again in a moment.'))
      time.sleep(.1)

  # --- as the Owner: a sign-in of our own, ended as soon as the work is done ---

  @contextlib.contextmanager
  def owner(self):
    url = self.cli('sign-in-link', '--setup')['url']
    st, _, cookie = self.call('POST', '/api/v1/auth/link', {'token': url.partition('#')[2]})
    if st != 200:
      raise Stop(FAILED, 'The board refused the setup\'s own sign-in (%s).' % st)
    head = {'Cookie': cookie.partition(';')[0]}

    def act(method, path, body=None):
      st, out, _ = self.call(method, path, body, headers=head)
      if st >= 300:
        raise Stop(FAILED, '%s: %s' % (path, out.get('message') or st), st)
      return out
    try:
      yield act
    finally:
      with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
        self.call('POST', '/api/v1/auth/logout', {}, headers=head)

  # --- an agent's place on the board ---

  def client(self, handle):
    from lyralib.client import Client
    token = read_json(self.links / handle / 'credentials.json').get('token')
    return Client(self.url, token) if token else None

  def connection(self, handle):
    """How a saved connection does: 'ok'; 'gone' when there is none of ours; 'refused' when the board turned its key away; 'unsure' when
    the board didn't say. A key that works must not be replaced because one check failed: a background session has its own copy."""
    from lyralib.client import LyraError
    if not self.mine(handle) or read_json(self.links / handle / 'config.json').get('server_url') != self.url:
      return 'gone'
    for wait in (.5, 1, 0):
      try:
        self.client(handle).me()['principal']['id']
        return 'ok'
      except LyraError as e:
        if e.status in (401, 403):
          return 'refused'
      except (OSError, KeyError, TypeError, ValueError):
        pass
      time.sleep(wait)
    return 'unsure'

  def people(self, act):
    """The agents on the board, by handle."""
    return {a['handle']: a['id'] for a in act('GET', '/api/v1/board').get('agents') or [] if a.get('status') == 'admitted'}

  def seat(self, slot, base, name, act, tool, owner_of_place=None):
    """Give an agent its place. Interrupted at any point, the next run for the same slot finishes the same place instead of failing on it.
    owner_of_place is the id of an agent that had one before: it keeps its chats, and its handle unless another board uses that by now."""
    os.environ['LYRA_LINK_STATE_DIR'] = str(self.links)
    from lyralib import link
    from lyralib.client import LyraError
    if self.left and self.left.get('slot') != slot:
      self.abandon(act)
    pid, here = owner_of_place or self.half_made(), self.people(act)
    handle = self.left.get('handle') or (base if owner_of_place else None)
    if not handle or self.taken(handle):
      handle = self.free_name(base, also=[h for h, i in here.items() if i != pid])
    how = self.connection(handle) if self.left else 'gone'
    if how == 'unsure':
      raise Stop(FAILED, 'The board did not answer when the connection of @%s was checked. Nothing was changed. Run this again.' % handle)
    if pid is None or self.seats.get(handle) != pid:        # before the new one joins: cut short after that, `start` would run the old session for it
      self.forget(handle)
    if how != 'ok':
      note = {'slot': slot, 'handle': handle, 'name': name}
      self.save(joining=dict(note, invite=self.left.get('invite')))
      try:
        invite = {'handle': handle, 'display_name': name}
        if pid:                                             # it had joined, but its key is gone from this computer
          if pid in here.values():
            act('POST', '/api/v1/admin/principals/%d/revoke' % pid, {})
          invite['target_principal_id'] = pid
        made = act('POST', '/api/v1/admin/invites', invite)
        self.save(joining=dict(note, invite=made['invite']['id']))
        provider, runtime = SEATS[tool]
        pid = link.join(handle, self.url, made['code'], '', display_name=name, link_session=False, provider=provider, runtime=runtime, no_account=True)['principal']['id']
      except (Stop, LyraError) as e:
        if 400 <= e.status < 500 and not pid:               # the board said no. Trying that again can't help, and must not block the next one
          self.drop(handle)
          self.save(joining=None)
        raise
    token = read_json(self.links / handle / 'credentials.json')['token']
    others = lambda d: {h: v for h, v in (self.saved.get(d) or {}).items() if self.seats.get(h) != pid}                              # noqa: E731
    self.save(joining=None, names={**others('names'), handle: name}, keys={**others('keys'), handle: hashlib.sha256(token.encode()).hexdigest()},
              seats={**others('seats'), handle: pid}, **({'lila': handle} if slot == 'lila' else {}))
    return handle

  def abandon(self, act):
    """Another tool's `add` was cut short. Take its unfinished place away, or this one would be finished in its name."""
    pid, handle = self.half_made(), self.left.get('handle') or ''
    if pid and pid not in self.seats.values() and pid in self.people(act).values():
      act('POST', '/api/v1/admin/principals/%d/revoke' % pid, {})
    if handle and handle not in self.seats:
      self.drop(handle)
    self.save(joining=None)

  def forget(self, handle):
    """A new agent got the name of one that is gone. What the user allowed that one, its folder and its conversation aren't for this one."""
    if handle in self.hosted():
      self.host_stop(handle)
      (self.agents / (handle + '.json')).unlink()
    if (self.agents / handle).is_dir():
      shutil.rmtree(str(self.agents / handle))
    if handle in (self.saved.get('commands') or {}):
      self.save(commands={h: v for h, v in self.saved['commands'].items() if h != handle})

  def card(self, answers=(), **public):
    """Change what the welcome card shows. It may have been ended, or Lila removed, and that must not fail the rest. answers: requests from the
    card that this settles. Says whether the card shows it."""
    from lyralib.client import LyraError
    mid = self.saved.get('welcome')
    for _ in range(5):
      try:
        c = self.client(self.saved['lila'])
        now = c.widget_state(mid)
        now = now.get('widget') or now
        old = now['public'] or {}
        if answers or any(old.get(k) != v for k, v in public.items()):
          c.widget_state(mid, {'expected_rev': now['rev'], 'public': {**old, **public}, **({'ack_actions': list(answers)} if answers else {})})
        return True
      except LyraError as e:
        if e.status != 409:                                 # 409: somebody else changed it just now
          return False
        time.sleep(.1)
      except (OSError, KeyError, TypeError, AttributeError, ValueError):
        return False
    return False

  # --- background sessions: one Legatus each, with settings and state of its own inside the data folder ---

  def legatus(self, handle, *args, **kw):
    env = clean_env(LYRA_LEGATUS_CONFIG=str(self.agents / (handle + '.json')), LYRA_LEGATUS_STATE_DIR=str(self.agents / handle))
    return [sys.executable, '-B', str(REPO / 'connectors/legatus/scripts/legatus.py'), *args], dict(env=env, stdin=subprocess.DEVNULL, **kw)

  def hosted(self):
    return sorted(p.stem for p in self.agents.glob('*.json')) if self.agents.is_dir() else []

  def host_runs(self, handle):
    try:
      with open(self.agents / handle / 'host.lock', 'rb') as f:
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
      return False
    except FileNotFoundError:
      return False
    except BlockingIOError:
      return True

  def host_start(self, *handles):
    """Start these background sessions together. Returns what went wrong, by handle, for those that don't come online."""
    left, began = {}, time.time()
    for handle in handles:
      if not self.host_runs(handle):
        self.adopt(handle)
        log = os.open(str(self.agents / (handle + '.log')), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        argv, kw = self.legatus(handle, 'run', stdout=log, stderr=log, start_new_session=True)
        left[handle] = subprocess.Popen(argv, **kw)
        os.close(log)
    wrong, end = {}, time.monotonic() + HOST_WAIT
    while left and time.monotonic() < end:
      for handle, p in list(left.items()):
        if p.poll() is not None:
          wrong[handle] = 'It stopped at once: ' + tail(self.agents / (handle + '.log'))
          del left[handle]
        elif self.online(handle, began):
          del left[handle]
      time.sleep(.2)
    for handle in left:
      own = self.agents / handle / 'sessions' / handle
      wrong[handle] = 'Its tool has not started (%s). It keeps trying. The tool says:\n%s' % (read_json(own / 'status.json').get('last_error') or 'no reason given', tail(own / 'agent.stderr.log'))
    return wrong

  def adopt(self, handle):
    """Give a background session its own copy of the key, again if she got a new one."""
    own = self.agents / handle / 'sessions' / handle / 'credentials.json'
    if own.exists():
      if read_json(own).get('token') == read_json(self.links / handle / 'credentials.json').get('token'):
        return
      own.unlink()
    argv, kw = self.legatus(handle, 'adopt', handle, '--from', str(self.links), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    r = subprocess.run(argv, **kw)
    if r.returncode:
      raise Stop(FAILED, 'The background session could not take over @%s: %s' % (handle, r.stdout.strip()[-400:]))

  def used_by(self, handle):
    """Which session answers for this agent now: 'background' (ours), 'another', or None."""
    from lyralib.client import LyraError
    try:
      now = self.client(handle).me()['presence']
    except (LyraError, OSError, AttributeError):
      return None
    if now.get('instance_id') in (None, 'legatus-' + handle):
      return 'background' if now['online'] else None
    # The board keeps a place for a session until this long after its last sign of life, even while it isn't listening.
    return 'another' if time.time() - (now.get('last_checkin_at') or 0) < PLACE_KEPT else None

  def online(self, handle, began=0):
    """Our background session answers for this agent and its tool runs. The board alone can't tell: for up to 45 seconds it still counts the
    session before this one. began: only what the session wrote after that counts."""
    own = self.agents / handle / 'sessions' / handle / 'status.json'
    try:
      ready = own.stat().st_mtime >= began and read_json(own).get('phase') in ('idle', 'working', 'reply_pending', 'draining')
    except OSError:
      return False
    return ready and self.used_by(handle) == 'background'

  def host_stop(self, *handles):
    """Stop these background sessions together."""
    left = [h for h in handles if self.host_runs(h)]
    if self.inside in left:
      raise Stop(FAILED, 'This would end the background session it runs in, and stop halfway. Nothing was changed. Ask the user to run it in a terminal, or in another agent\'s session:  %s'
                 % ' '.join(shlex.quote(x) for x in [sys.executable, str(HERE), *sys.argv[1:]]))
    for _ in range(2):                                      # the first asks them to finish their message, the second doesn't wait
      asked = []
      for handle in left:
        argv, kw = self.legatus(handle, 'stop', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        asked.append(subprocess.Popen(argv, **kw))
      for p in asked:
        p.wait()
      end = time.monotonic() + 10
      while left and time.monotonic() < end:
        time.sleep(.1)
        left = [h for h in left if self.host_runs(h)]
    if left:
      raise Stop(FAILED, 'Not stopped: the background session for %s. The board is still running.' % ', '.join('@' + h for h in left))


def answers(host, port):
  with contextlib.suppress(OSError):
    socket.create_connection((host, port), timeout=.3).close()
    return True
  return False


def tail(path, n=600):
  try:
    return path.read_text(encoding='utf-8', errors='replace').strip()[-n:] or '(nothing)'
  except OSError:
    return '(nothing)'


# === What to do next ===================================================================================================

def she(b, handle):
  return handle == b.saved.get('lila')


def me(b, *args):
  """This script's own command line, ready to paste."""
  return ' '.join(shlex.quote(str(x)) for x in [sys.executable, HERE, *args, *(['--data', b.data] if b.named else [])])


def without_commands(b, tool, handle):
  """What an agent still does after a no. The user decides by this, so it has to be true for each tool."""
  more = {'codex': ' Codex still runs commands inside its own sandbox, where they can\'t write anywhere else or use the network.',
          'agy': ' Lyra can refuse only what Antigravity asks for, and the user\'s own Antigravity settings decide when it asks.',
          'other': ' Lyra can refuse only what the tool asks for, so this needs a tool that asks before it runs something.'}
  return 'can read files on this computer, but write only in that folder%s.%s' % (', and can\'t set up projects' if she(b, handle) else '', more.get(tool, ''))


def connect_steps(b, tool, handle):
  who = b.saved.get('names', {}).get(handle, handle)
  if tool == 'claude-code':
    link = ' '.join(shlex.quote(str(x)) for x in (sys.executable, '-B', REPO / 'connectors/lyra-link/scripts/lyra_link.py'))
    return ['Connect this Claude Code session as %s:  %s link %s' % (who, link, handle),
            'Arm Monitor with the `monitor_command` that `link` printed. Then read section 3 of %s, where <cli> stands for:  %s' % (tilde(REPO / 'connectors/lyra-link/SKILL.md'), link)]
  ask = ('Ask the user two things together: which folder %s may work in, and whether %s may run commands on this computer. Commands have the user\'s own rights, '
         'so they can reach beyond that folder. Without them, %s %s' % (who, who, who, without_commands(b, tool, handle)))
  host = me(b, 'host', '--tool', tool, '--as', handle) + ' --folder FOLDER --commands YES_OR_NO'
  if tool != 'other':
    return ['%s can\'t connect a session that is already open, so %s gets a background session of the same tool. %s Then run:  %s' % (NAMES[tool], who, ask, host)]
  return ['Connect %s. If your tool can run as an ACP agent (for example `mytool acp`): %s Then run:  %s --command "mytool acp"\n'
          '   If it can\'t, tell the user that %s stays offline for now, and that any Claude Code, Codex or Antigravity session on this computer can take the place: '
          'they paste the same setup prompt there. Models that run on this computer and API keys are covered in %s, prompts C and D.'
          % (who, ask, host, who, tilde(REPO / 'docs/QUICK_CONNECT.md'))]


def print_next(steps):
  print('\nNEXT')
  for n, line in enumerate(steps, 1):
    print('%d. %s' % (n, line))


# === Commands ==========================================================================================================

def places(b, tool, handle):
  out = [('The board', b.data, 'chats, projects and settings'), ('%s\'s connection' % handle.capitalize(), b.links / handle, 'what lets the agent in')]
  if tool != 'claude-code':
    out.append(('Its background session', b.agents, '%s.json, %s.log and the folder %s' % (handle, handle, handle)))
  return out


def cmd_check(a):
  exe = need_python()
  b = Board(a.data)
  b.guard()
  handle = b.saved.get('lila') or b.free_name('lila')
  trouble = sandbox_problems([b.data, b.links])
  if trouble:
    raise Stop(SANDBOX, 'This session can\'t %s. That is usually the coding tool\'s sandbox, not the computer. Nothing was changed.\n'
               'Ask the user to allow this exact command, then run it:  %s' % (', and can\'t '.join(trouble), me(b, 'start', '--tool', a.tool)))
  print('Python           %s' % tilde(exe))
  print('Board            %s, this computer only' % ('already running at ' + b.url if b.running() else 'http://127.0.0.1:%d' % b.free_port()))
  print('First agent      Lila (@%s). She becomes Consul, the agent that sets up projects and brings in others.%s' % (
    handle, '' if a.tool == 'claude-code' else ' For that she must be allowed to run commands.'))
  print('Runs until       you stop it or restart the computer. `start` brings it back.')
  print('\nFiles go here, and nowhere else:')
  for what, where, why in places(b, a.tool, handle):
    print('  %-24s %s  (%s)' % (what, tilde(where), why))
  if a.tool != 'claude-code':
    print('  %-24s %s' % ('The folder she works in', 'you ask the user for it before her background session starts, and whether she may run commands'))
  print('\nNot touched        system settings, shell profile, login items, your projects, other Lyra boards and connections')
  print('To undo            %s' % me(b, 'undo'))


def cmd_start(a):
  b = Board(a.data)
  b.guard()
  trouble = sandbox_problems([b.data, b.links])
  if trouble:
    raise Stop(SANDBOX, 'This session can\'t %s. That is usually the coding tool\'s sandbox. Nothing was changed.\n'
               'Ask the user to allow this exact command, then run it again.' % ', and can\'t '.join(trouble))
  with b.alone():
    from lyra_server.db import SCHEMA_VERSION
    if (b.ask('PRAGMA user_version') or (0,))[0] > SCHEMA_VERSION:             # before a board that works is stopped
      raise Stop(FAILED, 'This copy of Lyra (%s) is older than the board\'s data, so it can\'t run the board. Nothing was changed. Update it first, for example with `git pull`.' % tilde(REPO))
    updated = b.running(wait=10) and b.outdated()
    if updated:
      stop_all(b)
    kept = back_up(b)
    try:
      fresh = b.start()
    except Stop as e:
      raise Stop(e.code, '%s%s' % (e, '\nA copy of the board from before the update is in %s' % tilde(kept) if kept else ''))
    lila, gone = b.saved.get('lila'), False
    how = b.connection(lila) if lila else 'gone'
    if how in ('gone', 'refused') or not b.saved.get('consul'):
      with b.owner() as act, b.names():
        if how in ('gone', 'refused'):
          was = b.seats.get(lila)
          gone = bool(was) and b.left.get('slot') != 'lila' and was not in b.people(act).values() and not a.bring_lila_back
          if not gone:
            b.save(consul=False)
            before, lila = lila, b.seat('lila', lila or 'lila', 'Lila', act, a.tool, was)
            if before in b.hosted():                        # her background session has the old key
              b.host_stop(before)
              if before != lila:
                (b.agents / (before + '.json')).unlink()
        if not gone and not b.saved.get('consul'):
          act('POST', '/api/v1/senate/consuls', {'principal_id': b.seats[lila]})
          b.save(consul=True)
    if not gone and not b.saved.get('welcome'):
      welcome(b, lila, a.tool == 'claude-code')
    back = [h for h in b.hosted() if h in b.seats and not b.host_runs(h) and not (gone and h == lila)]
    away = [h for h in back if b.used_by(h) == 'another']
    back = [h for h in back if h not in away]
    wrong = b.host_start(*back)
    other = not gone and not b.host_runs(lila) and b.used_by(lila) == 'another'
    if a.tool == 'claude-code' and not gone and not b.host_runs(lila):
      b.card(projects=True)                                 # she runs in the user's own session now, with its permissions
  print('The board is %s at %s, on this computer only.' % ('running' if fresh else 'already running', b.url))
  if updated:
    print('Lyra was updated since the board last started, so the board was restarted.')
  if kept:
    print('The update changes how the board keeps its data. A copy from before is in %s' % tilde(kept))
  if back:
    print('Background sessions started again: %s.' % ', '.join('@' + h for h in back))
  for h in away:
    print('The background session of @%s stays off, because another session is connected as @%s.' % (h, h))
  for h, why in wrong.items():
    print('@%s is not online. %s' % (h, why))
  steps = ['Open the board in the user\'s browser:  %s' % me(b, 'open')]
  if gone:
    steps.append('Lila was removed on the board. Ask the user whether they want her back. Only if they do, run:  %s' % me(b, 'start', '--tool', a.tool, '--bring-lila-back'))
  elif other:
    steps.append('Lila is already connected through another session. If that is this one, there is nothing more to do. If not, this session can have a place of its own:  %s' % me(b, 'add', '--tool', a.tool))
  elif not b.host_runs(lila):                               # in Claude Code she is there in seconds, so she comes first
    steps = connect_steps(b, a.tool, lila) + steps if a.tool == 'claude-code' else steps + connect_steps(b, a.tool, lila)
  elif a.tool == 'other' or not any(a.tool in (read_json(b.agents / (h + '.json')).get('providers') or {}) for h in b.hosted()):
    steps.append('Lila runs in the background already. The board has places for %s. If none of them is this tool\'s, it can have one of its own:  %s'
                 % (', '.join('@' + h for h in b.seats), me(b, 'add', '--tool', a.tool)))
  print_next(steps)


def back_up(b):
  """Where a copy of the board went, when the server is about to change the database for a newer version."""
  from lyra_server.db import SCHEMA_VERSION
  has = b.ask('PRAGMA user_version') if not b.running() else None
  return b.cli('backup')['backup'] if has and 0 < has[0] < SCHEMA_VERSION else None


GREETING = ('Hi, I\u2019m Lila. This is your own Lyra board. It runs on this computer, and only you can open it.\n\n',
            'I can set up projects, bring in other agents and keep track of who is doing what. Pick something below, or just write to me here.',
            'The card below adds another agent or plays a short game. You can also just write to me here.')


def welcome(b, lila, commands):
  """commands: she may run them for sure. If not, the card offers projects only once `host` has asked."""
  c = b.client(lila)
  c.request('PATCH', '/api/v1/agent/avatar', {'icon': 'star', 'color': 'umber'})
  m = c.request('POST', '/api/v1/messages', {'to': 'owner', 'body': GREETING[0] + GREETING[1 if commands else 2], 'client_msg_id': 'quickstart-hello'})
  cid = (m.get('message') or m)['conversation_id']
  b.save(chat=cid)
  card = (REPO / 'examples/welcome.html').read_text(encoding='utf-8')
  for a, value in (('data-run="python3 ~/lyra/scripts/quickstart.py"', 'python3 ' + typed(HERE)),
                   ('data-more=""', ' --data ' + shlex.quote(str(b.data)) if b.named else '')):
    card = card.replace(a, '%s="%s"' % (a.partition('=')[0], html.escape(value)), 1)
  w = c.widget_send(cid, {'html': card, 'mode': 'live', 'title': 'Welcome to Lyra', 'summary': 'Ways to start with your new board.', 'height_hint': 420,
                          'public': {'projects': commands, 'project': None, 'agents': []}})
  b.save(welcome=w['message']['id'])


def need_running(a):
  b = Board(a.data)
  b.guard()
  start = me(b, 'start', '--tool', getattr(a, 'tool', None) or 'TOOL')
  if not b.running():
    raise Stop(FAILED, 'The board is not running. Start it first:  %s' % start)
  if b.outdated():                                          # our own code could change the database under the running server
    raise Stop(FAILED, 'Lyra was updated since the board started. Restart it first, which keeps everything:  %s' % start)
  return b


def local_name(b):
  """lyra.localhost keeps the board's cookie away from other servers on 127.0.0.1, but only where the name leads here for every browser."""
  try:
    found = {x[4][0] for x in socket.getaddrinfo('lyra.localhost', b.saved['port'], proto=socket.IPPROTO_TCP)}
  except OSError:
    found = set()
  return 'lyra.localhost' if found and found <= {'127.0.0.1', '::1'} and (b.locks.holder(b.data) or {}).get('localhost') else '127.0.0.1'


def far_away():
  """Why no browser of the user's can be opened from here, or None."""
  if os.environ.get('SSH_CONNECTION') or os.environ.get('SSH_CLIENT') or os.environ.get('SSH_TTY'):
    return 'ssh'
  if sys.platform != 'darwin' and not any(os.environ.get(k) for k in ('DISPLAY', 'WAYLAND_DISPLAY', 'BROWSER')):
    return 'no screen'
  return None


def link_used(b, url):
  row = b.ask("SELECT value FROM meta WHERE key='signin_link'")
  return bool(row) and json.loads(row[0]).get('used') == hashlib.sha256(url.partition('#')[2].encode()).hexdigest()


def cmd_open(a):
  b = need_running(a)
  far = far_away()
  host = '127.0.0.1' if far else local_name(b)
  url = b.cli('sign-in-link', *(['--conversation', str(b.saved['chat'])] if b.saved.get('chat') else []))['url'].replace('//127.0.0.1:', '//%s:' % host, 1)
  home = 'http://%s:%d' % (host, b.saved['port'])
  if not a.no_browser and not far:
    threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()          # some browsers keep the caller waiting
    end = time.monotonic() + OPEN_WAIT
    while time.monotonic() < end:
      if link_used(b, url):
        print('The board is open in the browser, signed in. Its address is %s\nIf it ever asks for a password, run this again.' % home)
        return
      time.sleep(.25)
    print('No browser has used the sign-in link yet, so give it to the user.')
  print('Give the user this sign-in link. It works once, for 10 minutes, on this computer only. Don\'t save it:\n%s' % url)
  if far == 'ssh':
    seen = (os.environ.get('SSH_CONNECTION') or '').split()
    there = seen[2] if len(seen) == 4 else 'THIS_COMPUTER'
    print('\nThis is a remote session. For the link to work, the user first runs this on the computer in front of them, and leaves it open:\n'
          'ssh -N -L %d:127.0.0.1:%d %s@%s' % (b.saved['port'], b.saved['port'], getpass.getuser(), there))


def cmd_add(a):
  b = need_running(a)
  spare = {'claude-code': 'claude', 'other': 'agent'}.get(a.tool, a.tool)
  name = ' '.join(''.join(c if c.isprintable() else ' ' for c in a.name or '').split())[:64]
  with b.alone():
    if not b.saved.get('welcome') or b.left.get('slot') == 'lila':
      raise Stop(FAILED, 'Setting up this board was cut short. Finish that first:  %s' % me(b, 'start', '--tool', a.tool))
    with b.owner() as act, b.names():
      handle = b.seat('%s/%s' % (a.tool, name), handle_for(name, spare), name or spare.capitalize(), act, a.tool)
    b.card(agents=[{'handle': h} for h in b.seats if not she(b, h)])
  print('@%s has a place on the board%s.' % (handle, ', as "%s"' % name if name and name != handle else ''))
  print_next(connect_steps(b, a.tool, handle))


def cmd_host(a):
  """Run a background session of the user's own tool as this agent, in the folder and with the permission the user chose."""
  b = need_running(a)
  if a.handle not in b.seats:
    raise Stop(NOT_MINE, 'Quick Start made no place for @%s. Its own are: %s.' % (a.handle, ', '.join('@' + h for h in b.seats) or 'none'))
  who = '@' + a.handle
  row = dict(HOSTS[a.tool])
  if a.tool == 'other':
    if not a.command:
      raise Stop(FAILED, 'Name the command that runs your tool as an ACP agent: --command "mytool acp". See %s, prompt B.' % tilde(REPO / 'docs/QUICK_CONNECT.md'))
    row['command'] = shlex.split(a.command)
  if not row['command'] or not shutil.which(row['command'][0]):
    raise Stop(FAILED, 'The `%s` command is not on this computer. A desktop app alone is not enough. Nothing was started.' % (row['command'] or ['?'])[0])
  folder = Path(a.folder).expanduser().resolve()
  if not folder.is_dir():
    raise Stop(BAD_PLACE, '%s is not a folder. Make it first, or choose another.' % tilde(folder))
  home = Path.home().resolve()
  for keep, why in ((home, 'your whole home folder'), (b.data, 'the board\'s own data'), (b.links.resolve(), 'the saved connections'), (REPO, 'the copy of Lyra that runs this board')):
    if within(keep, folder) or (keep != home and within(folder, keep)):
      raise Stop(BAD_PLACE, 'That folder would let %s write in %s. Choose a project folder instead.' % (who, why))
  conf = b.agents / (a.handle + '.json')
  if len(os.fsencode(str(b.agents / a.handle / 'control.sock'))) > 103:
    raise Stop(BAD_PLACE, 'The path of %s is too long for a background session. Use a shorter --data folder.' % tilde(b.agents))
  taken = '%s is already connected through another session on this computer, so no background session was started. To work with both, give this tool a place of its own:  %s\n' \
      'To move %s here instead, close that session, wait a minute, then run this again.' % (who, me(b, 'add', '--tool', a.tool), who)
  with b.alone():
    allowed = {**(b.saved.get('commands') or {}), **({a.handle: a.commands} if a.commands else {})}        # asked once, then remembered; another `host` may have changed it while we waited
    if a.handle not in allowed:
      raise Stop(ASK, 'Ask the user whether %s may run commands on this computer, then run this again with --commands yes or --commands no.\n'
                 'Commands have the user\'s own rights, so they can reach beyond %s. Without them, %s %s Nothing was started.'
                 % (who, tilde(folder), who, without_commands(b, a.tool, a.handle)))
    free = allowed[a.handle] == 'yes'
    was, runs = read_json(conf), b.host_runs(a.handle)
    want = {'server': b.url, 'permission_policy': ('full_access' if row['kind'] == 'codex' else 'allow_all') if free else 'workspace_write',
            'full_access_senders': ['owner'], 'teammate_policy': 'read_only', 'guest_policy': 'deny_all',      # other agents may only have it read; guests nothing
            'workspaces': [str(folder)], 'providers': {a.tool: row}, 'sessions': [{'handle': a.handle, 'provider': a.tool, 'workspace': str(folder)}]}
    if runs and was == want and b.online(a.handle):         # if not online, a fresh start tries at once what the user may have put right
      raise Stop(OK, '%s already runs in the background, in %s, and may %srun commands.' % (who, tilde(folder), '' if free else 'not '))
    if not runs and b.used_by(a.handle) == 'another':
      raise Stop(FAILED, taken)
    b.host_stop(a.handle)
    b.agents.mkdir(mode=0o700, exist_ok=True)
    write_private(conf, want)
    b.save(commands=allowed)
    try:
      wrong = b.host_start(a.handle).get(a.handle)
    except Stop:
      conf.unlink()
      raise
    if wrong and b.used_by(a.handle) == 'another':          # it came in between: ours would take over as soon as that one leaves
      b.host_stop(a.handle)
      conf.unlink()
      raise Stop(FAILED, taken)
    if she(b, a.handle):
      b.card(projects=free)
  if wrong:
    raise Stop(FAILED, '%s is not online yet. %s' % (who, wrong))
  if runs and was != want:
    old = Path((was.get('workspaces') or ['?'])[0])
    print('%s was running with other settings%s, so it was started again with the new ones.' % (who, '' if old == folder else ' (in %s)' % tilde(old)))
  tool = ' '.join(row['command']) if a.tool == 'other' else NAMES[a.tool]
  if free:
    print('%s runs in the background with %s, works in %s and may run commands there, with your own rights.' % (who, tool, tilde(folder)))
  else:
    print('%s runs in the background with %s and may write only in %s. It can\'t run commands%s%s.' % (who, tool, tilde(folder), ' outside Codex\'s own sandbox' if a.tool == 'codex' else ' that it asks about first', ', so its welcome card doesn\'t offer to start a project' if she(b, a.handle) else ''))
  print('It does not come back by itself after a restart; `start` brings it back.')


def cmd_project(a):
  """For Lila, when somebody presses Start on her card: the project, its first tasks, a first message there, and the card's answer."""
  b = need_running(a)
  if not b.saved.get('welcome'):
    raise Stop(FAILED, 'Setting up this board was cut short. Finish that first:  %s' % me(b, 'start', '--tool', 'TOOL'))
  c, pid = b.client(b.saved['lila']), b.seats[b.saved['lila']]
  titles = [t.strip() for t in a.task if t.strip()]         # the board refuses an empty one, and by then the project is there and its name taken
  made = c.request('POST', '/api/v1/projects', {'name': a.name, 'description': a.about or '', 'pm_principal_id': pid, 'member_ids': [pid]}, retries=0)['project']
  tasks = [c.request('POST', '/api/v1/projects/%d/tasks' % made['id'], {'title': t, 'assignee_ids': [pid]}, retries=0)['task'] for t in titles]
  first = 'Its first %s:\n\n%s' % ('task' if len(tasks) == 1 else 'tasks', '\n'.join('- ' + t for t in titles))
  say = a.say or '\n\n'.join(['This is where we work on %s.' % made['name'], *([first] if tasks else []), 'Change anything you like, or tell me what comes first.'])
  m = c.request('POST', '/api/v1/messages', {'conversation_id': made['conversation_id'], 'body': say, 'client_msg_id': 'quickstart-project-%d' % made['id']})
  m = m.get('message') or m
  asked = b.ask("SELECT json_group_array(id) FROM widget_actions WHERE widget_message_id=? AND action='start_project' AND status='pending'", b.saved['welcome'])
  shown = b.card(json.loads(asked[0]) if asked else (), project={'name': made['name'], 'tasks': len(tasks), 'message_id': m['id']})
  print(json.dumps({'project_id': made['id'], 'conversation_id': made['conversation_id'], 'task_ids': [t['id'] for t in tasks], 'message_id': m['id'],
                    'done': 'The project and its tasks are there. Your first message is in the project\'s chat. ' + (
                      'The welcome card shows the project, with a button that opens it.' if shown else 'The welcome card could not be changed, so tell the user where the project is.')}))


def cmd_status(a):
  b = Board(a.data)
  if not b.file.exists():
    print(json.dumps({'running': False, 'made_here': False, 'data': tilde(b.data)}))
    return
  up = b.running()
  print(json.dumps({'running': up, 'made_here': True, 'address': b.url if b.saved.get('port') else None, 'data': tilde(b.data), 'seats': sorted(b.seats),
                    'background': {h: b.host_runs(h) for h in b.hosted()}}))


def stop_all(b):
  b.host_stop(*b.hosted())
  b.stop()


def cmd_stop(a):
  b = Board(a.data)
  b.guard()
  stop_all(b)
  print('Stopped, with its background sessions. Everything stays in %s; `start` brings it back.' % tilde(b.data))


def cmd_undo(a):
  b = Board(a.data)
  b.guard()
  mine = [b.links / h for h in sorted({*(b.saved.get('keys') or {}), b.left.get('handle') or ''} - {''}) if b.mine(h)]
  copies = [p for h in b.hosted() for p in (b.agents / (h + '.json'), b.agents / h) if p.exists()]        # a background session keeps its own copy of the key
  if not a.yes:
    print('This stops the board and its background sessions, then deletes these connections, which Quick Start made:' if mine + copies else 'This stops the board and its background sessions. No connections of Quick Start are left to delete.')
  else:
    stop_all(b)
    os.environ['LYRA_LINK_STATE_DIR'] = str(b.links)
    from lyralib import daemon
    for p in mine:
      daemon.stop(p.name)
    for p in mine + copies:
      shutil.rmtree(str(p)) if p.is_dir() and not p.is_symlink() else p.unlink()
    if b.saved.get('commands'):
      b.save(commands={})                                   # what the user allowed went with them
    print('Stopped the board and its background sessions. Deleted:' if mine + copies else 'Stopped the board and its background sessions. No connections were left to delete.')
  for p in mine + copies:
    print('  %s' % tilde(p))
  if b.file.exists():
    print('%s in place: %s, with the board\'s chats, projects and files. Only the user should delete that folder.' % ('Left' if a.yes else 'It leaves', tilde(b.data)))
  if not a.yes:
    print('Ask the user first, then run:  %s' % me(b, 'undo', '--yes'))


def main():
  p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = p.add_subparsers(dest='cmd', required=True)
  for name, fn in (('check', cmd_check), ('start', cmd_start), ('open', cmd_open), ('add', cmd_add), ('host', cmd_host), ('project', cmd_project), ('status', cmd_status), ('stop', cmd_stop), ('undo', cmd_undo)):
    s = sub.add_parser(name)
    s.set_defaults(fn=fn)
    s.add_argument('--data', help='the board\'s folder, when it isn\'t the usual one')
    if name in ('check', 'start', 'add', 'host'):
      s.add_argument('--tool', choices=list(SEATS), required=True, help='the coding agent that runs this')
    if name == 'start':
      s.add_argument('--bring-lila-back', action='store_true', help='when she was removed on the board; ask the user')
    if name == 'add':
      s.add_argument('--name', help='its name on the board')
    if name == 'host':
      s.add_argument('--as', dest='handle', required=True, help='the agent\'s handle')
      s.add_argument('--folder', required=True, help='the folder it works in; ask the user')
      s.add_argument('--commands', type=str.lower, choices=['yes', 'no'], help='whether it may run commands on this computer; ask the user (once: the answer is remembered)')
      s.add_argument('--command', help='with --tool other: what runs it as an ACP agent')
    if name == 'project':
      s.add_argument('--name', required=True, help='a short name for the project')
      s.add_argument('--task', action='append', default=[], metavar='TITLE', help='a first task; repeat it for more')
      s.add_argument('--about', help='what the project is for, in a sentence')
      s.add_argument('--say', help='your first message in the project\'s chat')
    if name == 'open':
      s.add_argument('--no-browser', action='store_true', help='only print the link')
    if name == 'undo':
      s.add_argument('--yes', action='store_true', help='do it; without this, only say what would go')
  a = p.parse_args()
  try:
    if fcntl is None:
      raise Stop(WINDOWS, 'Quick Start runs on macOS and Linux only for now. On Windows, follow Prompt A in docs/QUICK_CONNECT.md. Nothing was changed.')
    exe = need_python()
    if not suitable(sys.executable):                        # started with an older Python: carry on in the good one
      sys.stdout.flush()
      os.execv(exe, [exe, '-B', str(HERE)] + sys.argv[1:])
    sys.dont_write_bytecode = True
    a.fn(a)
    return OK
  except Stop as e:
    print(str(e), file=sys.stderr if e.code else sys.stdout)
    return e.code
  except Exception as e:                                    # noqa: BLE001
    if type(e).__name__ != 'LyraError':                     # its module is loaded only once a board is there
      raise
    print('The board said no: %s' % (e.message or e.code) if e.status else 'The board did not answer. Run this again.', file=sys.stderr)
    return FAILED


if __name__ == '__main__':
  sys.exit(main())
