"""Task #462: scripts/quickstart.py, run for real on a pretend computer.

Every test gets its own HOME, its own port and its own board process. Nothing opens a browser and no model is called: the
background sessions run the scripted ACP agent from the connector's own tests.
"""

import atexit
from concurrent.futures import ThreadPoolExecutor
import contextlib
import functools
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import lyra_server
from lyra_server import datalock
from lyra_server.db import SCHEMA_VERSION

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts/quickstart.py'
FAKE = REPO / 'connectors/legatus/scripts/fake_acp_agent.py'
DATA = 'Library/Application Support/lyra-server' if sys.platform == 'darwin' else '.local/share/lyra-server'
LINKS = '.local/share/lyra-link'
OLD = '/usr/bin/python3'
# Runs the script with some of its values changed, for what no test can arrange on a shared computer.
PATCHED = 'import sys; sys.path.insert(0, %r); import quickstart; exec(%r); sys.argv[0] = "quickstart.py"; sys.exit(quickstart.main())'


CODE = ('server', 'connectors/lyra-link/scripts', 'connectors/legatus/scripts', 'scripts')
IMPORT_ALL = """
import importlib, pkgutil, quickstart, lyra_server, lyralib, legatuslib
for top in (lyra_server, lyralib, legatuslib):
  for m in pkgutil.iter_modules(top.__path__, top.__name__ + '.'):
    try:
      if not m.name.endswith('__main__'): importlib.import_module(m.name)
    except ImportError:
      pass
"""


@functools.lru_cache(maxsize=None)
def bytecode():
  """One folder of compiled code for every process these tests start: Lyra, and what it uses of Python itself. Without it each of them compiles
  all that again, which takes most of its time."""
  folder = tempfile.mkdtemp(prefix='lyra-qs-pyc-')
  atexit.register(shutil.rmtree, folder, True)
  env = {k: v for k, v in os.environ.items() if k != 'PYTHONDONTWRITEBYTECODE'}
  subprocess.run([sys.executable, '-c', IMPORT_ALL], env={**env, 'PYTHONPYCACHEPREFIX': folder, 'PYTHONPATH': os.pathsep.join(str(REPO / c) for c in CODE)},
                 stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
  return folder


def free_port():
  with socket.socket() as s:
    s.bind(('127.0.0.1', 0))
    return s.getsockname()[1]


def files(root):
  """Every file below root with its content, so any change at all shows."""
  out = {}
  for d, _, names in os.walk(str(root)):
    for n in names:
      p = Path(d) / n
      out[str(p.relative_to(root))] = p.read_bytes() if p.is_file() and not p.is_symlink() else None
  return out


@unittest.skipIf(os.name == 'nt', 'Quick Start runs on macOS and Linux; Windows is told where to go instead')
class Computer(unittest.TestCase):
  def setUp(self):
    self.home = Path(tempfile.mkdtemp(prefix='lyra-qs-', dir='/tmp')).resolve()              # short: a socket path has little room
    self.addCleanup(shutil.rmtree, str(self.home), True)
    self.data, self.links = self.home / DATA, self.home / LINKS
    self.env = {k: v for k, v in os.environ.items() if not re.match('LYRA|CLAUDE|LEGATUS|SSH|XDG', k)}
    self.env.update(HOME=str(self.home), BROWSER=shutil.which('true'), PYTHONDONTWRITEBYTECODE='1', PYTHONPYCACHEPREFIX=bytecode())
    self.addCleanup(self.tidy)

  def tidy(self):
    left = self.background() if (self.home / 'bin/pids').exists() else set()
    left = {pid for pid in left if 'legatus' in self.ps(pid, 'command')}     # still ours: the system may have given the number to another program
    left.add((datalock.holder(self.data) or {}).get('pid'))
    for pid in left - {None}:
      with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)
    if (self.data / 'agents').exists():                                      # a session whose tool never ran is known to Quick Start only
      self.run_it('stop')

  def argv(self, *args, patch=None, python=sys.executable):
    return [python, '-c', PATCHED % (str(SCRIPT.parent), patch), *args] if patch else [python, str(SCRIPT), *args]

  def run_it(self, *args, patch=None, python=sys.executable, wrap=(), **env):
    return subprocess.run([*wrap, *self.argv(*args, patch=patch, python=python)], env={**self.env, **env}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)

  def ok(self, *args, **kw):
    r = self.run_it(*args, **kw)
    self.assertEqual((r.returncode, r.stderr), (0, ''), r.stdout + r.stderr)
    return r.stdout

  def no(self, code, *args, **kw):
    r = self.run_it(*args, **kw)
    self.assertEqual(r.returncode, code, r.stdout + r.stderr)
    self.assertNotIn('Traceback', r.stderr)
    return r.stderr

  def in_one(self, *calls):
    """Several commands, one after the other in one process: [(exit code, output, complaints)]."""
    run = ('import contextlib, io, json\nfor argv in json.loads(%r):\n  sys.argv, out, err = ["quickstart.py", *argv], io.StringIO(), io.StringIO()\n'
           '  with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):\n    code = quickstart.main()\n'
           '  print(json.dumps([code, out.getvalue(), err.getvalue()]))\nsys.exit(0)')
    done = [json.loads(line) for line in self.ok(patch=run % json.dumps(calls)).splitlines()]
    self.assertEqual(len(done), len(calls), done)
    return done

  def no_each(self, *calls):
    """calls: (exit code, words of the reason, command)."""
    done = self.in_one(*[argv for _, _, argv in calls])
    for (code, why, argv), (got, _, said) in zip(calls, done):
      self.assertEqual(got, code, (argv, said))
      self.assertIn(why, said, argv)
    return [said for _, _, said in done]

  def own_port(self):
    """Agents remember the address, so a noted port is kept. Tests use that to stay off the usual ones."""
    self.data.mkdir(parents=True, exist_ok=True)
    (self.data / 'quickstart.json').write_text(json.dumps({'port': free_port()}))

  def begin(self, tool='claude-code'):
    self.own_port()
    return self.ok('start', '--tool', tool)

  @property
  def note(self):
    return json.loads((self.data / 'quickstart.json').read_text())

  @property
  def url(self):
    return 'http://127.0.0.1:%d' % self.note['port']

  def db(self, sql, *args):
    with contextlib.closing(sqlite3.connect((self.data / 'lyra.sqlite').as_uri() + '?mode=ro', uri=True, timeout=20)) as c:
      return c.execute(sql, args).fetchall()

  def http(self, method, path, body=None, cookie=None, token=None):
    req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(), {'Content-Type': 'application/json', 'Origin': self.url}, method=method)
    if cookie:
      req.add_header('Cookie', cookie)
    if token:
      req.add_header('Authorization', 'Bearer ' + token)
    try:
      with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, json.loads(r.read() or b'{}'), (r.headers['Set-Cookie'] or '').partition(';')[0]
    except urllib.error.HTTPError as e:
      with e:
        return e.code, json.loads(e.read() or b'{}'), ''

  def link(self, out):
    return re.search(r'^http://\S+/start#(lyra_in_\S+)$', out, re.M).group(1)

  def owner(self):
    """Signed in as the user would be: through the link that `open` prints."""
    st, _, cookie = self.http('POST', '/api/v1/auth/link', {'token': self.link(self.ok('open', '--no-browser'))})
    self.assertEqual(st, 200)
    return cookie

  def agents(self):
    return dict(self.db("SELECT handle, id FROM principals WHERE kind='agent' AND status='admitted'"))

  def revoke(self, handle, cookie):
    self.assertEqual(self.http('POST', '/api/v1/admin/principals/%d/revoke' % self.agents()[handle], {}, cookie=cookie)[0], 200)

  def secret(self, handle='lila'):
    return json.loads((self.links / handle / 'credentials.json').read_text())['token']

  @property
  def card(self):
    """What the welcome card is told, read by its own agent."""
    out = self.http('GET', '/api/v1/messages/%d/widget' % self.note['welcome'], token=self.secret(self.note['lila']))[1]
    return (out.get('widget') or out)['public']

  def foreign_seat(self, handle, server='https://board.example'):
    d = self.links / handle
    d.mkdir(parents=True)
    (d / 'credentials.json').write_text(json.dumps({'token': 'lyra_ag_' + 'x' * 32}))
    (d / 'config.json').write_text(json.dumps({'server_url': server}))
    return files(d)

  def program(self, name, *argv):
    """An executable that stands in for the user's tool and notes its process id."""
    path = self.home / 'bin' / name
    path.parent.mkdir(exist_ok=True)
    path.write_text('#!/bin/sh\necho $$ >> %s\ncase "$1" in acp|app-server) shift;; esac\nexec %s "$@"\n' % (shlex.quote(str(path.parent / 'pids')), shlex.join([sys.executable, '-B', '-u', *map(str, argv)])))
    path.chmod(0o700)
    return str(path)

  @property
  def fake(self):
    (self.home / 'bin').mkdir(exist_ok=True)
    turns = self.home / 'bin/turns.json'
    turns.write_text(json.dumps({'steps': [{'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'pong from the background'}}}]}))
    return self.program('mytool', FAKE, '--script', turns)

  def background(self):
    """The process ids of every stand-in tool started so far, and of the session that runs it."""
    tools = [int(x) for x in (self.home / 'bin/pids').read_text().split()]
    out = subprocess.run(['ps', '-o', 'ppid=', '-p', ','.join(map(str, tools))], capture_output=True, text=True).stdout
    return set(tools) | {int(x) for x in out.split()} - {0, 1}

  @staticmethod
  def ps(pid, what):
    return subprocess.run(['ps', '-ww', '-o', what + '=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()

  def alive(self, pid):
    out = self.ps(pid, 'stat')
    return bool(out) and not out.startswith('Z')

  def eventually(self, what, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
      got = what()
      if got:
        return got
      time.sleep(.15)
    self.fail('timed out')


class PromptTests(unittest.TestCase):
  def test_the_prompt_is_the_same_everywhere_and_copies_what_the_public_repository_has(self):
    index = (REPO / 'server/lyra_server/static/index.html').read_text(encoding='utf-8')
    card = html.unescape(re.search(r'<pre id="selfhost-prompt"[^>]*>(.*?)</pre>', index, re.S).group(1)).strip()
    for doc in ('README.md', 'docs/QUICK_CONNECT.md'):
      text = (REPO / doc).read_text(encoding='utf-8')
      self.assertEqual(re.search(r'^##+ Quick Start.*?```text\n(.*?)\n```', text, re.S | re.M).group(1), card, doc)
    # The public repository holds released code on main and no release tags, so naming one would fail for everybody.
    self.assertIn('\n   git clone --depth 1 https://github.com/WilliamRo/lyra ~/lyra\n', card)
    for command in re.findall(r'quickstart\.py (\w+)', card):
      self.assertIn(command, ('check', 'start'))

  def test_every_command_the_docs_name_exists(self):
    out = subprocess.run([sys.executable, str(SCRIPT), '--help'], capture_output=True, text=True, timeout=30).stdout
    have = set(re.search(r'\{([a-z,]+)\}', out).group(1).split(','))
    table = re.findall(r'^\| `[a-z].*?\|', (REPO / 'README.md').read_text(encoding='utf-8').partition('What it does |')[2].partition('\n\n')[0], re.M)
    self.assertEqual({w for row in table for w in re.findall(r'`(\w+)', row)}, have)


class StartTests(Computer):
  def test_check_changes_nothing_and_names_every_place_used_later(self):
    self.own_port()
    before = files(self.home)
    named = {}
    tools = ('claude-code', 'codex', 'agy', 'other')
    for tool, (code, out, err) in zip(tools, self.in_one(*[('check', '--tool', tool) for tool in tools])):
      self.assertEqual((code, err), (0, ''))
      named[tool] = [Path(m.replace('~', str(self.home), 1)) for m in re.findall(r'^  \S.*? (~/.*?)  \(', out, re.M)]
      self.assertIn('this computer only', out)
    self.assertEqual(files(self.home), before)
    self.assertEqual({p.relative_to(self.home) for p in self.home.rglob('*')}, {Path(*Path(DATA).parts[:n]) for n in range(1, len(Path(DATA).parts) + 1)} | {Path(DATA) / 'quickstart.json'})
    self.ok('start', '--tool', 'other')
    made = [self.home / f for f in files(self.home)]
    self.assertEqual([p for p in made if not any(n in p.parents for n in named['claude-code'])], [])        # no background session yet
    work = self.home / 'work'
    work.mkdir()
    self.ok('host', '--tool', 'other', '--as', 'lila', '--folder', str(work), '--command', self.fake, '--commands', 'no')
    self.assertEqual([p for p in (self.home / f for f in files(self.home)) if p.parent.name != 'bin' and not any(n in p.parents for n in named['other'])], [])
    self.assertEqual(files(work), {})
    self.assertEqual([p for p in (self.data, self.links / 'lila', self.data / 'agents') if p.stat().st_mode & 0o077], [])                 # private

  def test_start_twice_and_four_at_once_make_one_board(self):
    self.own_port()
    runs = [subprocess.Popen(self.argv('start', '--tool', t), env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for t in ('claude-code', 'codex', 'agy', 'other')]
    out = [p.communicate(timeout=90)[0] for p in runs]
    self.assertEqual([p.returncode for p in runs], [0] * 4, out)
    self.assertEqual(sorted('already running' in o for o in out), [False, True, True, True], out)
    pid = json.loads(self.ok('status'))
    self.assertTrue(pid['running'])
    once = files(self.links)
    self.ok('start', '--tool', 'claude-code')
    self.assertEqual(files(self.links), once)
    self.assertEqual(list(self.agents()), ['lila'])
    self.assertEqual(self.db("SELECT COUNT(*) FROM principals WHERE kind='owner'"), [(1,)])
    self.assertEqual(self.db('SELECT COUNT(*) FROM messages')[0][0], 2)      # the greeting and the card
    self.assertEqual(self.db('SELECT COUNT(*) FROM web_sessions')[0][0], 0)  # no sign-in of the script's own is left behind

  def test_the_first_agent_is_consul_and_greets_with_the_card(self):
    out = self.begin()
    steps = out.partition('NEXT\n')[2]
    self.assertRegex(steps, r"^1\. Connect this Claude Code session as Lila: .*lyra_link\.py link lila\n2\. Arm Monitor with the `monitor_command`.*\n3\. Open the board .*quickstart\.py open\n$")
    cookie = self.owner()
    st, board, _ = self.http('GET', '/api/v1/board', cookie=cookie)
    self.assertEqual([(a['handle'], a['display_name']) for a in board['agents']], [('lila', 'Lila')])
    self.assertIn('lila', json.dumps(self.http('GET', '/api/v1/senate', cookie=cookie)[1].get('consuls') or board))
    msgs = self.http('GET', '/api/v1/conversations/%d/messages' % self.note['chat'], cookie=cookie)[1]['messages']
    self.assertEqual([m['id'] for m in msgs][-1], self.note['welcome'])
    self.assertIn('only you can open it', msgs[0]['body'])

  def test_the_card_has_a_command_that_works_wherever_lyra_is(self):
    code = 'for n in %r: print(quickstart.typed(quickstart.Path.home() / n / "scripts/quickstart.py"))\nprint(quickstart.typed(quickstart.Path("/opt/lyra")))\nsys.exit(0)'
    names = ('lyra', 'R&D', "it's", 'my lyra', '$HOME', 'a(1)', '~old')
    short, *quoted, plain = self.ok(patch=code % (names,)).splitlines()
    self.assertEqual((short, plain), ('~/lyra/scripts/quickstart.py', '/opt/lyra'))
    self.assertEqual([shlex.split(q) for q in quoted], [[str(self.home / n / 'scripts/quickstart.py')] for n in names[1:]])

  @unittest.skipUnless(os.path.exists(OLD), 'needs the system Python')
  def test_an_older_python_hands_over(self):
    self.own_port()
    self.assertIn('Python  ', self.ok('check', '--tool', 'codex', python=OLD, PATH=os.path.dirname(sys.executable) + ':/usr/bin:/bin'))
    said = self.no(3, 'check', '--tool', 'codex', patch='quickstart.find_python = lambda: None')
    self.assertIn('Nothing was changed', said)
    self.assertIn('Ask the user', said)

  def test_windows_is_sent_to_the_manual_setup(self):
    self.assertIn('Prompt A', self.no(8, 'check', '--tool', 'codex', patch='quickstart.fcntl = None'))
    self.assertEqual(files(self.home), {})

  def test_a_synced_folder_is_refused(self):
    self.assertIn('synced folder', self.no(5, 'start', '--tool', 'codex', '--data', str(self.home / 'Dropbox/lyra')))
    self.assertEqual(files(self.home), {})

  # Other people's things: connections, names, ports and settings that aren't Quick Start's.
  def test_names_with_a_saved_connection_are_left_alone(self):
    mine = {h: self.foreign_seat(h) for h in ('lila', 'claude')}
    host = self.home / '.local/share/lyra-legatus/sessions/lila-2'           # and one that a Legatus host runs
    host.mkdir(parents=True)
    (host / 'credentials.json').write_text('{}')
    self.own_port()
    self.assertIn('@lila-3', self.ok('check', '--tool', 'claude-code'))
    self.assertIn('link lila-3', self.ok('start', '--tool', 'claude-code'))
    self.assertIn('@claude-2', self.ok('add', '--tool', 'claude-code'))
    self.assertEqual(sorted(self.agents()), ['claude-2', 'lila-3'])
    plan = self.ok('undo')
    self.assertIn('Ask the user first', plan)
    self.assertTrue((self.links / 'lila-3').exists())
    done = self.ok('undo', '--yes')
    for out in (plan, done):
      self.assertEqual(re.findall(r'^  (\S+)$', out, re.M), ['~/%s/claude-2' % LINKS, '~/%s/lila-3' % LINKS])
    self.assertEqual({h: files(self.links / h) for h in ('lila', 'claude')}, mine)
    self.assertEqual(sorted(p.name for p in self.links.iterdir() if p.is_dir()), ['claude', 'lila'])
    self.assertTrue((host / 'credentials.json').exists())
    self.assertTrue((self.data / 'lyra.sqlite').exists())
    self.assertFalse(json.loads(self.ok('status'))['running'])

  def test_after_undo_the_names_can_belong_to_another_board(self):
    self.begin()
    self.ok('add', '--tool', 'claude-code')
    was, chat = self.agents(), self.note['chat']
    self.ok('undo', '--yes')
    theirs = {h: self.foreign_seat(h, self.url) for h in ('lila', 'claude')}                 # even at the address that is ours
    self.assertIn('No connections of Quick Start', self.ok('undo'))
    self.assertIn('link lila-2', self.ok('start', '--tool', 'claude-code'))
    self.assertEqual((self.agents(), self.note['chat']), ({'lila-2': was['lila'], 'claude': was['claude']}, chat))       # the same Lila, with her chats
    self.assertEqual(self.http('GET', '/api/v1/me', token=self.secret('lila-2'))[1]['principal']['role'], 'consul')
    self.assertIn('@claude-2', self.ok('add', '--tool', 'claude-code'))
    for f in self.data.glob('lyra.sqlite*'):                                 # and once more with a new database
      f.unlink()
    self.ok('stop')
    self.assertIn('link lila-2', self.ok('start', '--tool', 'claude-code'))
    self.ok('add', '--tool', 'claude-code')
    self.assertEqual(re.findall(r'^  (\S+)$', self.ok('undo', '--yes'), re.M), ['~/%s/%s-2' % (LINKS, h) for h in ('claude', 'lila')])
    self.assertEqual({h: files(self.links / h) for h in theirs}, theirs)

  def test_two_boards_that_were_given_one_port(self):
    self.begin()
    self.ok('undo', '--yes')
    second = self.home / 'second'
    second.mkdir()
    (second / 'quickstart.json').write_text(json.dumps({'port': self.note['port']}))
    self.ok('start', '--tool', 'claude-code', '--data', str(second))
    self.ok('stop', '--data', str(second))
    theirs = files(self.links / 'lila')
    self.assertTrue(theirs)
    self.ok('undo', '--yes')
    self.assertEqual(files(self.links / 'lila'), theirs)

  def test_two_boards_set_up_at_once_do_not_get_the_same_name(self):
    slow = 'import sys, time; sys.path[:0] = [%r]; from lyralib import link; real = link.join\ndef join(*a, **k):\n  time.sleep(.4)\n  out = real(*a, **k)\n  time.sleep(.4)\n  return out\nlink.join = join' % str(REPO / 'connectors/lyra-link/scripts')
    boards = []
    for name in 'ab':
      boards.append(self.home / name)
      boards[-1].mkdir()
      (boards[-1] / 'quickstart.json').write_text(json.dumps({'port': free_port()}))
      self.addCleanup(self.run_it, 'stop', '--data', str(boards[-1]))
    with ThreadPoolExecutor(2) as pool:
      list(pool.map(lambda d: self.ok('start', '--tool', 'claude-code', '--data', str(d), patch=slow), boards))
    notes = [json.loads((d / 'quickstart.json').read_text()) for d in boards]
    self.assertEqual(sorted(n['lila'] for n in notes), ['lila', 'lila-2'])
    for n in notes:
      self.assertEqual(n['keys'], {n['lila']: hashlib.sha256(self.secret(n['lila']).encode()).hexdigest()})

  def test_a_new_board_leaves_the_ports_of_stopped_boards_alone(self):
    ports = [free_port(), free_port()]
    self.foreign_seat('other', 'http://127.0.0.1:%d' % ports[0])
    self.foreign_seat('odd', 'http://127.0.0.1:nonsense')
    usual = 'quickstart.PORTS = %r'
    self.assertIn(':%d,' % ports[1], self.ok('check', '--tool', 'codex', patch=usual % ports))
    self.assertIn('belong to other boards', self.no(4, 'check', '--tool', 'codex', patch=usual % ports[:1]))

  def server(self, port, *args, **kw):
    env = {**self.env, 'PYTHONPATH': str(REPO / 'server'), 'LYRA_DATA_DIR': str(self.data), 'LYRA_PORT': str(port)}
    return subprocess.run([sys.executable, '-m', 'lyra_server', *args], env=env, capture_output=True, text=True, timeout=60, **kw) if args[0] != 'serve' else \
        subprocess.Popen([sys.executable, '-m', 'lyra_server', *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

  def test_a_board_made_another_way_stops_everything(self):
    self.assertEqual(self.server(8740, 'init-admin', '--username', 'someone', '--password-stdin', input='a-long-password\n').returncode, 0)
    before = files(self.home)
    commands = [('check', '--tool', 'codex'), ('start', '--tool', 'codex'), ('add', '--tool', 'codex'), ('open',), ('stop',), ('undo', '--yes')]
    for said in self.no_each(*[(7, '--data FOLDER', c) for c in commands]):
      self.assertNotIn('running now', said)
    self.assertEqual({k: v for k, v in files(self.home).items() if not k.endswith('quickstart.lock')}, before)
    p = self.server(free_port(), 'serve')
    try:
      self.assertIn('listening', p.stdout.readline())
      self.no_each(*[(7, 'running now', c) for c in commands])
      self.assertIsNone(p.poll())
    finally:
      p.terminate()
      p.communicate(timeout=20)
    self.assertFalse((self.data / 'quickstart.json').exists())
    # The way out that the message offers.
    other = str(self.home / 'second')
    os.mkdir(other)
    Path(other, 'quickstart.json').write_text(json.dumps({'port': free_port()}))
    try:
      self.assertIn("open --data %s" % other, self.ok('start', '--tool', 'claude-code', '--data', other))
    finally:
      self.ok('stop', '--data', other)

  def test_the_users_own_lyra_settings_do_not_leak_in(self):
    self.own_port()
    theirs = self.home / 'theirs'                                            # an agent of another board's background session runs the setup
    theirs.mkdir()
    (theirs / '.legatus-owned').touch()
    self.ok('start', '--tool', 'claude-code', LYRA_PUBLIC_URL='https://board.example', LYRA_BIND='0.0.0.0', LYRA_PORT='1', LYRA_TRUST_PROXY_HEADERS='1', LYRA_LINK_STATE_DIR=str(theirs))
    self.assertTrue(json.loads((self.data / 'board.lock').read_text())['local'])
    self.assertEqual((os.listdir(theirs), os.listdir(self.links)), (['.legatus-owned'], ['lila']))

  def test_a_port_in_use(self):
    busy = [socket.create_server(('127.0.0.1', 0)) for _ in range(2)]
    try:
      ports = [s.getsockname()[1] for s in busy]
      self.assertIn('are all in use', self.no(4, 'start', '--tool', 'codex', patch='quickstart.PORTS = %r' % ports))
      self.assertFalse((self.data / 'lyra.sqlite').exists())
      free = free_port()
      self.assertIn(':%d,' % free, self.ok('check', '--tool', 'codex', patch='quickstart.PORTS = %r' % (ports + [free])))
      self.data.mkdir(parents=True, exist_ok=True)
      (self.data / 'quickstart.json').write_text(json.dumps({'port': ports[0]}))
      self.assertIn('lsof', self.no(4, 'start', '--tool', 'codex'))          # its agents know this address: say so, don't move
    finally:
      for s in busy:
        s.close()


class CutShortTests(Computer):
  def test_a_setup_killed_at_any_point_is_finished_by_the_next(self):
    # Each entry stops the script dead just before or after one of its steps.
    die = 'import os; '
    before = lambda name: die + 'quickstart.Board.%s = lambda *a, **k: os._exit(9)' % name                         # noqa: E731
    after_call = lambda path: (die + 'real = quickstart.Board.call\ndef call(self, method, p, *a, **k):\n  out = real(self, method, p, *a, **k)\n'       # noqa: E731
                               '  if p.startswith(%r): os._exit(9)\n  return out\nquickstart.Board.call = call' % path)
    cuts = [before('start'), before('owner'), before('seat'), after_call('/api/v1/auth/link'), after_call('/api/v1/admin/invites'),
            die + 'sys.path[:0] = [%r]; from lyralib import link; link.join = lambda *a, **k: os._exit(9)' % str(REPO / 'connectors/lyra-link/scripts'),
            # admitted by the board, but the credential never reached the disk
            die + 'sys.path[:0] = [%r]; from lyralib import link; real = link.join\ndef join(*a, **k):\n  real(*a, **k)\n  import shutil; shutil.rmtree(%r); os._exit(9)\nlink.join = join'
            % (str(REPO / 'connectors/lyra-link/scripts'), str(self.links / 'lila')),
            after_call('/api/v1/senate/consuls'), die + 'quickstart.welcome = lambda *a: os._exit(9)']
    self.own_port()
    port = self.note['port']
    for i, cut in enumerate(cuts):
      with self.subTest(i):
        self.assertEqual(self.run_it('start', '--tool', 'claude-code', patch=cut).returncode, 9)
    self.ok('start', '--tool', 'claude-code')
    self.assertEqual((self.note['port'], list(self.agents()), list(self.note['seats'])), (port, ['lila'], ['lila']))
    self.assertEqual(self.db("SELECT COUNT(*) FROM principals WHERE handle='lila'"), [(1,)])
    self.assertEqual(self.db('SELECT COUNT(*) FROM messages')[0][0], 2)
    # The same for a second agent.
    self.assertEqual(self.run_it('add', '--tool', 'codex', patch=cuts[6].replace("/lila'", "/codex'")).returncode, 9)
    self.assertIn('@codex has a place', self.ok('add', '--tool', 'codex'))
    self.assertEqual(sorted(self.agents()), ['codex', 'lila'])

  def test_an_add_cut_short_is_not_finished_as_something_else(self):
    self.begin()
    lib = 'import os, sys; sys.path[:0] = [%r]; from lyralib import link; real = link.join\n' % str(REPO / 'connectors/lyra-link/scripts')
    saved = lib + 'def join(*a, **k):\n  real(*a, **k); os._exit(9)\nlink.join = join'          # its key is on the disk, our note of it isn't
    self.assertEqual(self.run_it('add', '--tool', 'codex', patch=saved).returncode, 9)
    self.assertIn('/codex', self.ok('undo'))
    self.assertIn('@agy has a place', self.ok('add', '--tool', 'agy'))
    self.assertEqual((sorted(self.agents()), sorted(p.name for p in self.links.iterdir())), (['agy', 'lila'], ['agy', 'lila']))
    self.assertEqual(self.run_it('add', '--tool', 'codex', patch=saved).returncode, 9)
    key = self.secret('codex')
    self.assertIn('link lila', self.ok('start', '--tool', 'claude-code'))    # Lila's place is another matter
    self.assertIn('@codex has a place', self.ok('add', '--tool', 'codex'))
    self.assertEqual((self.secret('codex'), sorted(self.note['seats'])), (key, ['agy', 'codex', 'lila']))
    self.assertEqual(self.run_it('add', '--tool', 'agy', patch=saved).returncode, 9)
    self.ok('undo', '--yes')
    self.assertEqual([p.name for p in self.links.iterdir()], [])

  def test_a_setup_cut_short_is_finished_by_start_not_by_add(self):
    self.own_port()
    self.assertEqual(self.run_it('start', '--tool', 'codex', patch='import os; quickstart.Board.seat = lambda *a: os._exit(9)').returncode, 9)
    self.assertIn('Finish that first', self.no(1, 'add', '--tool', 'codex'))
    self.ok('start', '--tool', 'codex')
    self.ok('add', '--tool', 'codex')
    self.assertEqual(sorted(self.agents()), ['codex', 'lila'])

  def test_after_the_board_was_deleted_a_new_one_starts_clean(self):
    self.begin()
    self.ok('stop')
    for f in self.data.glob('lyra.sqlite*'):
      f.unlink()
    self.ok('start', '--tool', 'claude-code')
    self.assertEqual(list(self.agents()), ['lila'])
    self.assertTrue(self.note['welcome'])
    self.owner()

  def test_after_undo_a_new_start_gives_lila_her_place_back(self):
    self.begin()
    was, chat = self.agents()['lila'], self.note['chat']
    self.ok('undo', '--yes')
    self.assertFalse((self.links / 'lila').exists())
    self.ok('start', '--tool', 'claude-code')
    self.assertEqual((self.agents(), self.note['chat']), ({'lila': was}, chat))
    self.assertEqual(self.db('SELECT COUNT(*) FROM messages')[0][0], 2)


class OpenAndAddTests(Computer):
  def test_adding_an_agent_keeps_the_users_link_and_leaves_no_session(self):
    self.begin()
    token = self.link(self.ok('open', '--no-browser'))
    out = self.ok('add', '--tool', 'codex')
    self.assertRegex(out, r'which folder Codex may work in, and whether Codex may run commands .* --folder FOLDER --commands YES_OR_NO\n')
    self.assertIn('@codex-2', self.ok('add', '--tool', 'codex'))
    self.assertIn('@helper', self.ok('add', '--tool', 'agy', '--name', 'helper'))
    self.assertEqual(self.db('SELECT COUNT(*) FROM web_sessions')[0][0], 0)
    st, out, cookie = self.http('POST', '/api/v1/auth/link', {'token': token})
    self.assertEqual((st, out['conversation_id']), (200, self.note['chat']))
    card = self.http('GET', '/api/v1/messages/%d/widget' % self.note['welcome'], cookie=cookie)[1]
    self.assertEqual([a['handle'] for a in (card.get('widget') or card)['public']['agents']], ['codex', 'codex-2', 'helper'])

  def test_names_people_really_use(self):
    self.begin()
    typed = (('My Helper', 'my-helper', 'My Helper'), ('\u5c0f\u52a9\u624b', 'codex', '\u5c0f\u52a9\u624b'), ('Ren\u00e9e 2', 'renee-2', 'Ren\u00e9e 2'),
             ('owner', 'codex-2', 'owner'), (' ../x\n', 'x', '../x'), ('!!', 'codex-3', '!!'), ('N' * 90, 'n' * 28, 'N' * 64))
    for (name, handle, shown), (code, out, err) in zip(typed, self.in_one(*[('add', '--tool', 'codex', '--name', name) for name, _, _ in typed])):
      self.assertEqual((code, err), (0, ''), name)
      self.assertIn('@%s has a place on the board' % handle, out)
      self.assertEqual(self.db('SELECT display_name FROM principals WHERE handle=?', handle), [(shown,)])
    # Whatever the board turns down, the next one must work.
    self.assertIn('handle must be', self.no(1, 'add', '--tool', 'agy', patch='quickstart.handle_for = lambda *a: "a b"'))
    lib = 'import sys; sys.path[:0] = [%r]; from lyralib import client\ndef join(*a): raise client.LyraError(422, "bad_join", "not like this")\nclient.Client.join = join'
    self.assertIn('not like this', self.no(1, 'add', '--tool', 'agy', patch=lib % str(REPO / 'connectors/lyra-link/scripts')))
    self.assertFalse((self.links / 'agy').exists())
    self.assertIn('@agy has', self.ok('add', '--tool', 'agy'))

  def test_a_lila_whom_the_owner_removed_comes_back_only_when_asked(self):
    self.begin()
    was, cookie = self.agents()['lila'], self.owner()
    self.revoke('lila', cookie)
    self.ok('stop')
    out = self.ok('start', '--tool', 'claude-code')
    self.assertRegex(out, r'NEXT\n1\. Open the board .*\n2\. Lila was removed on the board\. Ask the user .* --tool claude-code --bring-lila-back\n$')
    self.assertIn('@codex has a place', self.ok('add', '--tool', 'codex'))
    self.assertEqual(list(self.agents()), ['codex'])
    self.assertIn('link lila', self.ok('start', '--tool', 'claude-code', '--bring-lila-back'))
    self.assertEqual(self.agents()['lila'], was)
    self.assertEqual(self.http('GET', '/api/v1/me', token=self.secret())[1]['principal']['role'], 'consul')
    self.assertNotIn('removed', self.ok('start', '--tool', 'claude-code'))

  def test_open_says_so_only_when_the_browser_really_signed_in(self):
    self.begin()
    browser = self.home / 'browser.py'                                       # what a browser does with the link
    browser.write_text('#!%s\nimport json, sys, urllib.request\nurl, _, token = sys.argv[1].partition("#")\nhome = url[:-6]\n'
                       'r = urllib.request.Request(home.replace("lyra.localhost", "127.0.0.1") + "/api/v1/auth/link", json.dumps({"token": token}).encode(),'
                       ' {"Content-Type": "application/json", "Host": home[7:], "Origin": home})\nurllib.request.urlopen(r)\n' % sys.executable)
    browser.chmod(0o700)
    out = self.ok('open', BROWSER=str(browser) + ' %s', DISPLAY=':0')
    self.assertIn('is open in the browser, signed in', out)
    self.assertNotIn('lyra_in_', out)
    out = self.ok('open', patch='quickstart.OPEN_WAIT = 1', DISPLAY=':0')    # a browser that never used it
    self.assertIn('No browser has used', out)
    self.assertEqual(self.http('POST', '/api/v1/auth/link', {'token': self.link(out)})[0], 200)

  def test_over_ssh_it_prints_the_link_and_the_tunnel(self):
    self.begin()
    out = self.ok('open', SSH_CONNECTION='198.51.100.7 50000 192.0.2.4 22')
    self.assertIn('http://127.0.0.1:%d/start#lyra_in_' % self.note['port'], out)
    self.assertRegex(out, r'\nssh -N -L %d:127\.0\.0\.1:%d \S+@192\.0\.2\.4$' % (self.note['port'], self.note['port']))

  def test_nothing_opens_before_the_board_runs(self):
    self.assertIn('Start it first', self.no(1, 'open'))
    self.assertIn('Start it first', self.no(1, 'add', '--tool', 'agy'))


class Background(Computer):
  def host(self, handle='lila', folder=None, tool='other', command=None, commands='no'):
    return ('host', '--tool', tool, '--as', handle, '--folder', str(folder or self.work), *(('--command', command) if command else ()), *(('--commands', commands) if commands else ()))

  def conf(self, handle='lila'):
    return json.loads((self.data / 'agents' / (handle + '.json')).read_text())

  def sign_of_life(self, instance, attached=True):
    """A session of Lila's tells the board that it is there."""
    sys.path.insert(0, str(REPO / 'connectors/lyra-link/scripts'))
    from lyralib.client import Client
    Client(self.url, self.secret()).checkin({'instance_id': instance, 'modes': ['queue'], 'status': {'busy': False, 'attached': attached}})

  def last_words(self):
    return [b for b, in self.db("SELECT m.body FROM messages m JOIN principals p ON p.id=m.sender_id WHERE p.kind='agent' ORDER BY m.id")]

  def setUp(self):
    super().setUp()
    self.work = self.home / 'work'
    self.work.mkdir()


# Fast CI spreads whole classes over its shards by their number of tests, not their time. The background sessions are the
# slow ones, so they are in several small classes. When you add one, check the time of the slowest shard.
class AnyToolTests(Background):
  def test_a_tool_that_is_not_listed_reaches_the_board_and_then_lila(self):
    out = self.begin('other')
    steps = out.partition('NEXT\n')[2]
    self.assertRegex(steps, r'^1\. Open the board .*\n2\. Connect Lila\. If your tool can run as an ACP agent')
    self.assertIn('--command "mytool acp"', steps)
    self.assertIn('can take the place', steps)
    tool = self.fake
    refused = [(1, 'Name the command', self.host()), (1, 'is not on this computer', self.host(command='no-such-tool acp')),
               (7, 'Quick Start made no place', self.host('stranger', command=tool))]
    refused += [(5, '', self.host(folder=f, command=tool)) for f in (self.home, self.home.parent, self.data, self.data / 'agents', self.links, REPO, REPO / 'docs', REPO.parent, self.home / 'missing')]
    if os.path.exists(str(self.home).upper()):                               # most Macs: the same folder under another name
      refused.append((5, 'your whole home folder', self.host(folder=str(self.home).upper(), command=tool)))
    refused.append((9, 'whether @lila may run commands', self.host(command=tool, commands=None)))
    self.no_each(*refused)
    out = self.ok(*self.host(command=tool))
    self.assertIn('may write only in ~/work', out)
    self.assertIn('already runs', self.ok(*self.host(command=self.fake)))
    cookie = self.owner()

    def answered(n):
      msgs = self.http('GET', '/api/v1/conversations/%d/messages' % self.note['chat'], cookie=cookie)[1]['messages']
      return sum('pong from the background' in (m.get('body') or '') for m in msgs) == n
    self.assertEqual(self.http('POST', '/api/v1/messages', {'to': 'lila', 'body': 'ping'}, cookie=cookie)[0], 200)
    self.eventually(lambda: answered(1))
    self.assertEqual(json.loads(self.ok('status'))['background'], {'lila': True})
    # Stop takes the background session along, and start brings it back without asking anything.
    pids = {json.loads((self.data / 'board.lock').read_text())['pid']} | self.background()
    self.assertGreaterEqual(len(pids), 3)                                    # the board, the session and its tool
    self.ok('stop')
    self.eventually(lambda: not any(self.alive(p) for p in pids), 10)
    self.assertEqual(json.loads(self.ok('status')), {**json.loads(self.ok('status')), 'running': False, 'background': {'lila': False}})
    out = self.ok('start', '--tool', 'other')
    self.assertIn('started again: @lila', out)
    self.assertNotIn('Connect Lila', out)
    self.assertEqual(self.http('POST', '/api/v1/messages', {'to': 'lila', 'body': 'ping'}, cookie=cookie)[0], 200)
    self.eventually(lambda: answered(2))
    self.assertFalse((self.home / '.config').exists())
    self.assertFalse((self.home / '.local/share/lyra-legatus').exists())
    # Undo also removes the background session's own copy of the key.
    token = json.loads((self.links / 'lila/credentials.json').read_text())['token'].encode()
    self.assertTrue(any(token in (v or b'') for k, v in files(self.data / 'agents').items()))
    self.assertIn('agents/lila', self.ok('undo', '--yes'))
    self.assertEqual([k for k, v in files(self.home).items() if token in (v or b'')], [])
    self.assertIn('Connect Lila', self.ok('start', '--tool', 'other'))
    self.no(9, *self.host(command=self.fake, commands=None))                 # nor does what the user allowed outlive it
    self.ok(*self.host(command=self.fake))
    self.assertEqual(self.http('POST', '/api/v1/messages', {'to': 'lila', 'body': 'ping'}, cookie=cookie)[0], 200)
    self.eventually(lambda: answered(3))

  def test_codex_and_antigravity_sessions_start_answer_and_stop(self):
    self.fake                                                                # noqa: B018 (writes the script its agent follows)
    self.program('codex', REPO / 'connectors/legatus/scripts/fake_codex_app_server.py')
    self.program('agy', FAKE, '--script', self.home / 'bin/turns.json')
    self.env.update(PATH='%s:%s' % (self.home / 'bin', self.env['PATH']), LEGATUS_TEST_CODEX=json.dumps({'text': 'pong from codex', 'skip_tools': True}))
    self.assertRegex(self.begin('codex'), r'background session of the same tool\. Ask the user two things together: which folder Lila may work in, .* can\'t set up projects\. Codex still runs commands inside its own sandbox, .*\. Then run: .* host --tool codex --as lila --folder FOLDER --commands YES_OR_NO')
    self.ok('add', '--tool', 'agy')
    before = files(self.home)
    self.assertIn('with Codex, works in ~/work and may run commands there, with your own rights', self.ok(*self.host(tool='codex', commands='yes')))
    self.assertIn('with Antigravity and may write only in ~/work', self.ok(*self.host('agy', tool='agy')))
    made = {p for p in files(self.home) if p not in before}
    self.assertEqual([p for p in made if not p.startswith((DATA + '/agents/', DATA + '/lyra.sqlite', 'bin/'))], [])
    cookie, asked = self.owner(), {}
    for handle in ('lila', 'agy'):
      st, out, _ = self.http('POST', '/api/v1/messages', {'to': handle, 'body': 'ping'}, cookie=cookie)
      self.assertEqual(st, 200, out)
      asked[handle] = out['message']['conversation_id']
    for handle, want in (('lila', 'pong from codex'), ('agy', 'pong from the background')):
      self.eventually(lambda: any(want in (m.get('body') or '') for m in self.http('GET', '/api/v1/conversations/%d/messages' % asked[handle], cookie=cookie)[1]['messages']))     # noqa: B023
    self.assertEqual(json.loads(self.ok('status'))['background'], {'agy': True, 'lila': True})
    # The setup prompt in a tool that isn't on the board: it hears where it can go. One that is here already needs nothing.
    self.assertRegex(self.ok('start', '--tool', 'claude-code'), r'places for @lila, @agy\. If none of them .* add --tool claude-code\n$')
    self.assertNotIn('of its own', self.ok('start', '--tool', 'agy'))
    # After an update they run the new code as well.
    pids, lock = self.background(), self.data / 'board.lock'
    lock.write_text(json.dumps(dict(json.loads(lock.read_text()), code='older')))
    self.assertIn('started again: @agy, @lila', self.ok('start', '--tool', 'codex'))
    self.assertFalse(any(self.alive(p) for p in pids))
    pids = self.background()
    self.assertGreaterEqual(len(pids), 4)
    self.ok('stop')
    self.eventually(lambda: not any(self.alive(p) for p in pids), 10)
    self.assertIn('started again: @agy, @lila', self.ok('start', '--tool', 'codex'))
    # What the answers become: only the Owner's messages may run commands, and other agents may only have files read.
    self.assertEqual([[self.conf(h)[k] for k in ('permission_policy', 'full_access_senders', 'teammate_policy', 'guest_policy')] for h in ('lila', 'agy')],
                     [['full_access', ['owner'], 'read_only', 'deny_all'], ['workspace_write', ['owner'], 'read_only', 'deny_all']])
    said = self.ok(*self.host(tool='codex', commands='no'), patch='quickstart.Board.host_start = lambda self, *handles: {}')
    self.assertIn("can't run commands outside Codex's own sandbox, so its welcome card", said)
    self.assertEqual(self.conf()['permission_policy'], 'workspace_write')


class CommandsTests(Background):
  def test_a_new_agent_does_not_get_what_an_old_one_was_allowed(self):
    self.begin()
    self.ok('add', '--tool', 'other', '--name', 'helper')
    self.ok(*self.host('helper', command=self.fake, commands='yes'))
    self.revoke('helper', self.owner())
    cut = 'import os, sys; sys.path[:0] = [%r]; from lyralib import link; real = link.join; link.join = lambda *a, **k: (real(*a, **k), os._exit(7))' % str(REPO / 'connectors/lyra-link/scripts')
    self.assertEqual(self.run_it('add', '--tool', 'claude-code', '--name', 'helper', patch=cut).returncode, 7)     # cut off as soon as the new one has joined
    self.ok('stop')
    self.assertNotIn('started again', self.ok('start', '--tool', 'claude-code'))
    self.assertIn('@helper has a place', self.ok('add', '--tool', 'claude-code', '--name', 'helper'))
    self.assertEqual((self.note['commands'], sorted(p.name for p in (self.data / 'agents').iterdir())), ({}, ['helper.log']))
    self.assertNotIn('started again', self.ok('start', '--tool', 'claude-code'))
    self.assertIn('whether @helper may run commands', self.no(9, *self.host('helper', command=self.fake, commands=None)))

  def test_with_the_users_yes_a_background_lila_can_start_a_project(self):
    self.own_port()
    self.assertIn('must be allowed to run commands', self.ok('check', '--tool', 'agy'))
    self.assertIn("the user's own Antigravity settings decide when it asks", self.ok('start', '--tool', 'agy'))
    self.assertEqual(self.card['projects'], False)                           # nobody was asked yet
    self.assertNotIn('project', self.last_words()[0])
    ask = {'permission': {'toolCall': {'toolCallId': 'run', 'title': 'python3 quickstart.py project', 'kind': 'execute', 'status': 'pending', 'rawInput': {'command': 'x'}},
                          'options': [{'optionId': 'yes', 'name': 'Allow', 'kind': 'allow_once'}, {'optionId': 'no', 'name': 'Reject', 'kind': 'reject_once'}]}}
    (self.home / 'bin').mkdir()
    turns, trace = self.home / 'bin/turns.json', self.home / 'bin/trace.jsonl'
    turns.write_text(json.dumps({'steps': [ask, {'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'pong'}}}]}))
    self.program('agy', FAKE, '--script', turns, '--trace', trace)
    self.env['PATH'] = '%s:%s' % (self.home / 'bin', self.env['PATH'])
    cookie = self.owner()

    def answers():
      """What the tool was told, each time it asked to run something."""
      return [m['result']['outcome'].get('optionId') for m in map(json.loads, trace.read_text().splitlines()) if 'outcome' in (m.get('result') or {})]

    def ping(n):
      self.assertEqual(self.http('POST', '/api/v1/messages', {'to': 'lila', 'body': 'ping'}, cookie=cookie)[0], 200)
      self.eventually(lambda: len(answers()) == n)
    said = self.ok(*self.host(tool='agy'))
    self.assertIn("can't run commands that it asks about first, so its welcome card doesn't offer to start a project", said)
    self.assertEqual(self.card['projects'], False)
    ping(1)
    self.assertIn('in ~/work, and may not run commands', self.ok(*self.host(tool='agy', commands=None)))       # asked once, and nothing changed
    self.assertIn('other settings, so it was started again', self.ok(*self.host(tool='agy', commands='YES')))
    self.assertEqual(self.card['projects'], True)
    ping(2)
    self.assertEqual(answers()[1:], ['yes'])
    self.assertNotEqual(answers()[0], 'yes')
    # What she runs for the card.
    st, now, _ = self.http('GET', '/api/v1/messages/%d/widget' % self.note['welcome'], cookie=cookie)
    rev = (now.get('widget') or now)['rev']
    st, out, _ = self.http('POST', '/api/v1/messages/%d/widget/actions' % self.note['welcome'], {'expected_rev': rev, 'action': 'start_project', 'payload': {'about': 'birds'}, 'client_action_id': 'one'}, cookie=cookie)
    self.assertLess(st, 300, out)
    hers = {'LYRA_LINK_STATE_DIR': str(self.data / 'agents/lila/sessions/lila/cli')}         # what a background session gives its commands
    self.assertTrue(Path(hers['LYRA_LINK_STATE_DIR'], '.legatus-owned').exists())
    out = json.loads(self.ok('project', '--name', 'Birds', '--about', 'Birds in our park', '--task', 'List them', '--task', ' ', '--task', 'Draw one', **hers))
    self.assertEqual(self.card, {'projects': True, 'agents': [], 'project': {'name': 'Birds', 'tasks': 2, 'message_id': out['message_id']}})
    self.assertEqual(self.db('SELECT status FROM widget_actions'), [('applied',)])
    self.assertEqual(self.db('SELECT title FROM tasks ORDER BY id'), [('List them',), ('Draw one',)])
    self.assertIn('- List them\n- Draw one', self.db('SELECT body FROM messages WHERE id=?', out['message_id'])[0][0])
    self.assertIn('The welcome card shows the project', out['done'])
    self.assertIn('already exists', self.no(1, 'project', '--name', 'Birds'))
    self.assertIn('tell the user where the project is', self.ok('project', '--name', 'Bats', patch='quickstart.Board.card = lambda *a, **k: False'))
    self.assertIn('@codex has a place', self.ok('add', '--tool', 'codex', **hers))
    self.assertTrue((self.links / 'codex/credentials.json').exists())        # where the Codex session will look
    self.assertEqual(self.card['agents'], [{'handle': 'codex'}])
    for argv in (('stop',), ('undo', '--yes'), self.host(tool='agy', commands='no')):
      self.assertIn('would end the background session it runs in', self.no(1, *argv, **hers))
    self.assertEqual(self.conf()['permission_policy'], 'allow_all')          # so she doesn't change her own limits this way
    self.assertEqual(json.loads(self.ok('status', **hers))['background'], {'lila': True})
    # The user takes it back, and allows another agent something, while this call waits for its turn: the later word counts, and nothing is lost.
    late = 'real = quickstart.Board.alone\ndef alone(self):\n  quickstart.write_private(self.file, {**quickstart.read_json(self.file), "commands": {"lila": "no", "codex": "yes"}})\n  return real(self)\nquickstart.Board.alone = alone'
    self.assertIn('may write only in ~/work', self.ok(*self.host(tool='agy', commands=None), patch=late))
    self.assertIn('may run commands', self.ok(*self.host(tool='agy', commands='yes')))
    self.assertEqual(self.note['commands'], {'lila': 'yes', 'codex': 'yes'})
    # Another folder is another setting too: it must not look as if it had been taken when it wasn't.
    other = self.home / 'other'
    other.mkdir()
    out = self.ok(*self.host(tool='agy', folder=other, commands=None))
    self.assertIn('(in ~/work), so it was started again', out)
    self.assertIn('works in ~/other and may run commands', out)
    self.assertEqual(self.conf()['workspaces'], [str(other)])
    ping(3)


class OneLilaTests(Background):
  def test_a_second_tool_does_not_take_her_over(self):
    self.begin()
    self.sign_of_life('first-session')
    out = self.ok('start', '--tool', 'other')
    self.assertRegex(out, r'Lila is already connected through another session\. .* add --tool other\n$')
    said = self.no(1, *self.host(command=self.fake))
    self.assertIn('no background session was started', said)
    self.assertIn('add --tool other', said)
    self.assertFalse((self.data / 'agents/lila.log').exists())               # not even for a moment
    self.assertEqual(json.loads(self.ok('status'))['background'], {})
    # The first session comes back while the second starts: ours must not lie in wait for its place.
    late = 'quickstart.HOST_WAIT = 2\nreal = quickstart.Board.used_by\nquickstart.Board.used_by = lambda self, h, n=[]: (n.append(1), None if len(n) == 1 else real(self, h))[1]'
    self.assertIn('no background session was started', self.no(1, *self.host(command=self.fake), patch=late))
    self.assertEqual(json.loads(self.ok('status'))['background'], {})
    self.eventually(lambda: not any(self.alive(p) for p in self.background()), 10)
    # A background session that was hers before stays off while she is somewhere else.
    self.sign_of_life('first-session', attached=False)                       # between two Monitors: not listening, but still hers
    self.assertIn('no background session was started', self.no(1, *self.host(command=self.fake)))
    with contextlib.closing(sqlite3.connect(self.data / 'lyra.sqlite', timeout=20)) as c, c:
      c.execute('UPDATE presence SET last_checkin_at=last_checkin_at-100')                    # closed two minutes ago
    self.ok(*self.host(command=self.fake))
    self.ok('stop')
    late = 'quickstart.Board.used_by = lambda self, h: "another"'
    self.assertIn('session of @lila stays off', self.ok('start', '--tool', 'other', patch=late))
    self.assertEqual(json.loads(self.ok('status'))['background'], {'lila': False})

  def test_only_a_clear_no_from_the_board_replaces_her_key(self):
    self.begin('other')
    self.ok(*self.host(command=self.fake))
    key, me = self.secret(), 'import sys; sys.path[:0] = [%r]; from lyralib import client\ndef me(*a, **k): raise client.LyraError(%%d, "x", "x")\nclient.Client.me = me\nquickstart.time.sleep = lambda s, real=quickstart.time.sleep: real(s / 20)' % str(REPO / 'connectors/lyra-link/scripts')
    for status in (0, 500, 429):
      self.assertNotIn('Lila was removed', self.ok('start', '--tool', 'other', patch=me % status))
      self.assertEqual(self.secret(), key)
    # Somebody deletes her connection by hand: she gets a new key, and her background session gets it too.
    shutil.rmtree(self.links / 'lila')
    out = self.ok('start', '--tool', 'other')
    self.assertIn('started again: @lila', out)
    self.assertNotEqual(self.secret(), key)
    self.assertEqual(self.http('POST', '/api/v1/messages', {'to': 'lila', 'body': 'ping'}, cookie=self.owner())[0], 200)
    self.eventually(lambda: any('pong from the background' in w for w in self.last_words()))


class RunningServerTests(Computer):
  def test_stop_waits_for_a_server_that_is_still_starting(self):
    self.begin()
    self.ok('stop')
    decoy = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    self.addCleanup(decoy.wait)
    self.addCleanup(decoy.kill)
    lock = self.data / 'board.lock'
    lock.write_text(json.dumps(dict(json.loads(lock.read_text()), pid=decoy.pid)))            # the old server's number now belongs to another program
    held = datalock.take(self.data)
    try:
      self.assertEqual(datalock.holder(self.data), {})
      self.assertIn('still starting', self.no(1, 'stop', patch='quickstart.STOP_WAIT = 1'))
      self.assertIsNone(decoy.poll())
    finally:
      held.close()
    self.ok('start', '--tool', 'claude-code')
    self.assertIn('may not stop the board', self.no(6, 'stop', patch='def kill(*a): raise PermissionError(1, "Operation not permitted")\nquickstart.os.kill = kill'))

  def test_an_update_restarts_the_board_and_copies_its_data_first(self):
    self.begin()
    self.ok('stop')
    old = subprocess.run([sys.executable, str(REPO / ('scripts/downgrade_v%d.py' % (SCHEMA_VERSION - 1))), str(self.data / 'lyra.sqlite'), '--yes'], capture_output=True, text=True, timeout=60)
    self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
    was = self.db('PRAGMA user_version')[0][0]
    fails = 'def start(self): raise quickstart.Stop(1, "The board stopped at once.")\nquickstart.Board.start = start'
    self.assertRegex(self.no(1, 'start', '--tool', 'claude-code', patch=fails), r'^The board stopped at once\.\nA copy .* is in ~/\S.*\.sqlite\n$')
    out = self.ok('start', '--tool', 'claude-code')
    copy = re.search(r'A copy from before is in ~/(\S.*\.sqlite)$', out, re.M).group(1)
    with contextlib.closing(sqlite3.connect(self.home / copy)) as c:
      self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], was)
    self.assertGreater(self.db('PRAGMA user_version')[0][0], was)
    # The files change under a running server, as `git pull` does it.
    lock = self.data / 'board.lock'
    who = json.loads(lock.read_text())
    self.assertEqual((who['version'], who['schema'], who['code']), (lyra_server.__version__, self.db('PRAGMA user_version')[0][0], datalock.code()))
    lock.write_text(json.dumps(dict(who, code='older', schema=who['schema'] - 1)))
    self.no_each(*[(1, 'Restart it first', c) for c in (('open',), ('add', '--tool', 'codex'), ('host', '--tool', 'codex', '--as', 'lila', '--folder', '/tmp'), ('project', '--name', 'x'))])
    env = {**self.env, 'PYTHONPATH': str(REPO / 'server'), 'LYRA_DATA_DIR': str(self.data), 'LYRA_PORT': str(who['port'])}
    r = subprocess.run([sys.executable, '-m', 'lyra_server', 'sign-in-link'], env=env, capture_output=True, text=True, timeout=60)
    self.assertIn('another version', r.stderr)
    out = self.ok('start', '--tool', 'claude-code')
    self.assertIn('the board was restarted', out)
    self.assertNotIn('A copy from before', out)
    self.assertNotEqual(json.loads(lock.read_text())['pid'], who['pid'])
    self.assertNotIn('restarted', self.ok('start', '--tool', 'claude-code'))
    # An older copy of Lyra can't run this board, and leaves it running.
    older = 'import sys; sys.path[:0] = [%r]; from lyra_server import db; db.SCHEMA_VERSION -= 1; quickstart.Board.outdated = lambda self: True' % str(REPO / 'server')
    self.assertIn("older than the board's data", self.no(1, 'start', '--tool', 'claude-code', patch=older))
    self.ok('open', '--no-browser')


class FailingToolTests(Background):
  def test_a_tool_that_does_not_start_says_why(self):
    self.begin('other')
    broken = self.home / 'broken'
    broken.write_text('#!/bin/sh\necho "please sign in first" >&2\nexit 1\n')
    broken.chmod(0o700)
    self.sign_of_life('legatus-lila')                                        # her last background session: the board still counts it as online

    def why():                                                               # on a busy computer the tool may not have come that far yet
      said = self.no(1, *self.host(command=str(broken)), patch='quickstart.HOST_WAIT = 2')
      self.assertIn('@lila is not online yet', said)
      return 'please sign in first' in said
    self.eventually(why)
    broken.write_text(Path(self.fake).read_text())                           # the user has signed in
    out = self.ok(*self.host(command=str(broken)))
    self.assertIn('may write only in ~/work', out)
    self.assertNotIn('already runs', out)

  def test_a_claude_code_session_can_take_over_lila_from_a_tool_that_could_not(self):
    self.begin('other')
    self.assertEqual(self.card['projects'], False)
    self.assertIn('link lila', self.ok('start', '--tool', 'claude-code'))
    self.assertEqual(list(self.agents()), ['lila'])
    self.assertEqual(self.card['projects'], True)                            # there she has that session's own permissions


class SandboxTests(Computer):
  def test_what_a_sandbox_forbids_is_said_before_anything_is_written(self):
    self.own_port()
    before = files(self.home)
    net = 'import socket\ndef bind(self, *a): raise PermissionError(1, "Operation not permitted")\nsocket.socket.bind = bind'
    disk = 'import tempfile\ndef mkstemp(*a, **k): raise PermissionError(1, "Operation not permitted")\nquickstart.tempfile.mkstemp = mkstemp'
    for cmd in ('check', 'start'):
      said = self.no(6, cmd, '--tool', 'codex', patch=net)
      self.assertIn("can't start a server on this computer (Operation not permitted)", said)
      self.assertIn('allow this exact command', said)
      self.assertIn("can't write in ~/", self.no(6, cmd, '--tool', 'codex', patch=disk))
    self.assertIn(shlex.join([sys.executable]) + ' ', self.no(6, 'check', '--tool', 'codex', patch=net))
    self.assertEqual(files(self.home), before)

  @unittest.skipUnless(shutil.which('sandbox-exec'), 'needs the macOS sandbox')
  def test_in_a_real_macos_sandbox(self):
    self.own_port()
    before = files(self.home)
    for rule, want in (('(deny network*)', 'start a server'), ('(deny file-write* (subpath "%s"))' % self.home, 'write in')):
      for cmd in ('check', 'start'):
        self.assertIn(want, self.no(6, cmd, '--tool', 'codex', wrap=('sandbox-exec', '-p', '(version 1)(allow default)' + rule)))
    self.assertEqual(files(self.home), before)


if __name__ == '__main__':
  unittest.main()
