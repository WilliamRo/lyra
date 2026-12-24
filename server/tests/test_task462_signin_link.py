"""Task #462: one-time sign-in links, and one server per data folder.

A link signs the Owner in once, on this computer, on a board nothing else can reach. Everything that hints at another
site (DNS rebinding included), a proxy or a public address is refused, even with the right secret.
"""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import unittest
import unittest.mock

from lyra_server import ci, config, datalock, guest_redact, memory, policy_hooks, web
from lyra_server.events import ApiError
from test_server import ServerCase, tmpdir
from test_task462_quickstart import bytecode

SERVER = Path(__file__).resolve().parent.parent
LINK = '/api/v1/auth/link'
UNKNOWN = {404, 405}                                    # what GET and HEAD get for an address the server doesn't have


def cli_env(folder, port=0, **more):
  return {**{k: v for k, v in os.environ.items() if not k.startswith('LYRA_')}, 'PYTHONPATH': str(SERVER), 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPYCACHEPREFIX': bytecode(),
          'LYRA_DATA_DIR': str(folder), 'LYRA_PORT': str(port), **more}


def lyra(folder, *args, port=0, stdin=None, **more):
  return subprocess.run([sys.executable, '-m', 'lyra_server', *args], env=cli_env(folder, port, **more), input=stdin, capture_output=True, text=True, timeout=60)


class LinkCase(ServerCase):
  def ask(self, method, path, body=None, headers=(), host='127.0.0.1:%d'):
    """One raw request: `headers` may repeat a name, and `host` may be anything, or None for no Host at all."""
    c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
    try:
      c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
      raw = b'' if body is None else json.dumps(body).encode()
      if host is not None:
        c.putheader('Host', host % self.port if '%d' in host else host)
      for k, v in headers:
        c.putheader(k, v)
      c.putheader('Content-Length', str(len(raw)))
      c.endheaders(raw)
      r = c.getresponse()
      return r.status, r.read(), r.headers
    finally:
      c.close()

  def page(self, host='127.0.0.1:%d', headers=()):
    """How the link's page and the two files it loads answer."""
    return {self.ask(method, path, headers=headers, host=host)[0] for method in ('GET', 'HEAD') for path in ('/start', '/start/start.css', '/start/start.js')}

  def redeem(self, token, host='127.0.0.1:%d', origin=True, more=()):
    where = host % self.port if host and '%d' in host else host
    head = [('Content-Type', 'application/json')] + ([('Origin', 'http://%s' % where if origin is True else origin)] if origin else []) + list(more)
    st, raw, headers = self.ask('POST', LINK, {'token': token}, head, host)
    cookie = headers.get('Set-Cookie') or ''
    self.assertEqual(bool(cookie), st == 200, (st, raw))                    # a cookie exactly when it worked
    return st, json.loads(raw), headers

  def new(self, **kw):
    return self.app.new_signin_link(**kw)['token']


class SignInLinkTests(LinkCase):
  def test_works_once_and_signs_the_owner_in(self):
    token = self.new(conversation_id=7)
    st, out, headers = self.redeem(token)
    self.assertEqual((st, out['user']['role'], out['conversation_id']), (200, 'admin', 7))
    self.assertEqual(headers['Cache-Control'], 'no-store')
    cookie = headers['Set-Cookie']
    for part in ('HttpOnly', 'SameSite=Strict', 'Max-Age=2592000'):
      self.assertIn(part, cookie)
    st, _, _ = self.ask('GET', '/api/v1/auth/me', headers=[('Cookie', cookie.partition(';')[0])])
    self.assertEqual(st, 200)
    self.assertEqual(self.redeem(token)[:2], (401, {'error': 'bad_link', 'message': 'this link was already used or has expired'}))

  def test_sixty_browsers_at_once_give_one_sign_in(self):
    for _ in range(3):
      token, gate = self.new(), threading.Barrier(60)

      def go(_i):
        gate.wait()
        return self.redeem(token)[0]
      with ThreadPoolExecutor(60) as pool:
        got = sorted(pool.map(go, range(60)))
      self.assertEqual(got, [200] + [401] * 59)

  def test_old_replaced_and_wrong_links(self):
    first, second = self.new(), self.new()
    self.assertEqual(self.redeem(first)[0], 401)                             # one browser link at a time
    for wrong in ('', 'lyra_in_nope', None, 7, [second], {'a': 1}, second + 'x', '\ud800', 'Liñk'):
      self.assertEqual(self.redeem(wrong)[0], 401, wrong)
    for _ in range(40):
      self.redeem('guess')
    self.assertEqual(self.redeem(second)[0], 200)                            # guessing never locks the real one out
    token = self.new()
    self.clock.advance(601)
    self.assertEqual(self.redeem(token)[0], 401)
    self.assertEqual(self.app.db.one("SELECT value FROM meta WHERE key='signin_link'")['value'], '{}')      # spent, and not "used"

  def test_the_scripts_own_sign_in_leaves_the_owners_link_alone_and_ends_soon(self):
    mine = self.new()
    st, _, headers = self.redeem(self.new(setup=True))
    self.assertEqual(st, 200)
    cookie = [('Cookie', headers['Set-Cookie'].partition(';')[0])]
    self.assertIn('Max-Age=600', headers['Set-Cookie'])
    self.assertEqual(self.ask('GET', '/api/v1/auth/me', headers=cookie)[0], 200)
    before = self.app.db.one('SELECT COUNT(*) n FROM web_sessions')['n']
    self.assertEqual(self.ask('POST', '/api/v1/auth/logout', {}, cookie + [('Origin', 'http://127.0.0.1:%d' % self.port)])[0], 200)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) n FROM web_sessions')['n'], before - 1)
    self.assertEqual(self.redeem(mine)[0], 200)
    # Forgotten instead of signed out, it lasts ten minutes, however busy it is.
    cookie = [('Cookie', self.redeem(self.new(setup=True))[2]['Set-Cookie'].partition(';')[0])]
    for wait, want in ((300, 200), (301, 401)):
      self.clock.advance(wait)
      self.assertEqual(self.ask('GET', '/api/v1/auth/me', headers=cookie)[0], want)

  def test_only_loopback_names_whatever_the_port(self):
    for host in ('127.0.0.1:%d', 'localhost:%d', '[::1]:%d', 'lyra.localhost:%d', 'LOCALHOST:%d', '127.0.0.1:9000', 'localhost'):       # 9000: SSH forwarding
      self.assertEqual(self.redeem(self.new(), host)[0], 200, host)
      self.assertEqual(self.page(host), {200}, host)
    token = self.new()
    # The page is served under a foreign name that now points here (DNS rebinding): Host and Origin agree with each other.
    for host in ('evil.example:%d', 'evil.example', '127.0.0.1.evil.example:%d', 'localhost.evil.example', 'evil.localhost:%d', '127.0.0.2:%d', '0.0.0.0:%d',
                 'xlocalhost:%d', '127.0.0.1:%d.evil.example', '127.0.0.1:%d@evil.example', '[::ffff:127.0.0.1]:%d', '2130706433:%d', '', None):
      self.assertEqual(self.redeem(token, host)[0], 404, host)
      self.assertEqual(self.page(host), UNKNOWN, host)
    self.assertEqual(self.redeem(token, more=[('Host', 'evil.example')])[0], 404)                           # two Hosts
    self.assertEqual(self.redeem(token)[0], 200)                                                            # none of them spent it

  def test_only_from_the_boards_own_page(self):
    token = self.new()
    for origin in (None, 'null', 'http://evil.example', 'https://127.0.0.1:%d' % self.port, 'http://127.0.0.1:%d' % (self.port + 1), 'http://localhost:%d' % self.port):
      self.assertEqual(self.redeem(token, origin=origin)[0], 403, origin)
    for site in ('cross-site', 'same-site', 'none', '', 'same-origin, cross-site'):
      self.assertEqual(self.redeem(token, more=[('Sec-Fetch-Site', site)])[0], 403, site)
    self.assertEqual(self.redeem(token, more=[('Sec-Fetch-Site', 'same-origin'), ('Sec-Fetch-Site', 'cross-site')])[0], 403)
    self.assertEqual(self.redeem(token, origin=None, more=[('Sec-Fetch-Site', 'same-origin')])[0], 403)     # browsers always send Origin here
    self.assertEqual(self.redeem(token, more=[('Sec-Fetch-Site', 'same-origin')])[0], 200)
    self.assertEqual(self.redeem(self.new())[0], 200)                                                       # absent: the script, and Safari before 16.4

  def test_never_through_a_proxy(self):
    token = self.new()
    for name in ('X-Forwarded-For', 'Forwarded', 'Via', 'X-Real-IP', 'CF-Connecting-IP', 'X-Forwarded-Host', 'X-Forwarded-Proto', 'CF-Ray', 'True-Client-IP', 'x-real-ip'):
      for value in ('203.0.113.9', '127.0.0.1', ''):
        self.assertEqual(self.redeem(token, more=[(name, value)])[0], 404, (name, value))
        self.assertEqual(self.page(headers=[(name, value)]), UNKNOWN, (name, value))
    self.assertEqual(self.redeem(token)[0], 200)

  def test_the_page_holds_no_secret_and_leaks_none(self):
    st, raw, headers = self.ask('GET', '/start')
    self.assertEqual((st, headers['Referrer-Policy'], headers['X-Frame-Options']), (200, 'no-referrer', 'DENY'))
    self.assertNotIn(b'<script>', raw)
    self.assertEqual(set(re.findall(rb'(?:src|href)="([^"]+)"', raw)), {b'/static/favicon.svg', b'/start/start.css', b'/start/start.js'})
    for path, kind in (('/start', 'text/html'), ('/start/start.css', 'text/css'), ('/start/start.js', 'text/javascript')):
      st, raw, got = self.ask('GET', path)
      self.assertEqual((st, got['Content-Type'].partition(';')[0], got['Cache-Control'], got['X-Content-Type-Options']), (200, kind, 'no-cache', 'nosniff'), path)
      self.assertEqual((got['Content-Security-Policy'], got['X-Frame-Options']), (web.CSP, 'DENY'), path)
      self.assertEqual(self.ask('GET', path, headers=[('If-None-Match', got['ETag'])])[0], 304, path)
    # Nothing else is under /start, and none of it is among the board's own files, which every address may read.
    for path in ('/start/', '/start/start.html', '/start/../web.py', '/start/%2e%2e/web.py', '/start/app.js', '/static/start.html', '/static/start.css', '/static/start.js',
                 '/static/../start_static/start.js', '/static/%2e%2e/start_static/start.js', '/start_static/start.js'):
      self.assertEqual(self.ask('GET', path)[0], 404, path)
    with self.assertLogs('lyra', logging.INFO) as seen:
      token = self.new()
      self.redeem(token)
    self.assertNotIn(token.partition('lyra_in_')[2], '\n'.join(seen.output))
    self.assertNotIn(token, ' '.join(r['value'] for r in self.app.db.all('SELECT value FROM meta')))

  def test_every_secret_filter_knows_the_token(self):
    token = self.new()
    self.assertTrue(token.startswith('lyra_in_'))
    link = 'http://lyra.localhost:8740/start#' + token
    sys.path.insert(0, str(SERVER.parent / 'scripts'))
    import public_audit
    self.assertTrue(memory._PREFIXED.search(link))
    self.assertTrue(policy_hooks.SECRET.search(link))
    self.assertTrue(public_audit.SECRET_RE.search(link))
    secret = token.partition('lyra_in_')[2]
    self.assertNotIn(secret, ci.scrub_text('see ' + link))
    self.assertNotIn(secret, guest_redact.mask_credentials('see ' + link))


class PublicBoardTests(LinkCase):
  overrides = {'LYRA_PUBLIC_URL': 'https://board.example'}

  def test_a_board_with_a_public_address_has_no_links_at_all(self):
    with self.assertRaises(ApiError) as e:
      self.new()
    self.assertEqual(e.exception.code, 'public_board')
    self.assertEqual(self.page(), UNKNOWN)
    self.settings.public_url, keep = '', self.settings.public_url
    try:
      token = self.new()                                                     # made while the board was local
    finally:
      self.settings.public_url = keep
    for host, origin in (('127.0.0.1:%d', True), ('127.0.0.1:%d', 'https://board.example'), ('board.example', 'https://board.example')):
      self.assertEqual(self.redeem(token, host, origin)[0], 404)

  def test_what_counts_as_this_computer_only(self):
    for kw, want in (({}, True), ({'bind': '::1'}, True), ({'bind': '0.0.0.0'}, False), ({'bind': '192.0.2.4'}, False), ({'public_url': 'https://board.example'}, False),
                     ({'public_url': 'http://127.0.0.1:8740'}, False), ({'trust_proxy_headers': True}, False)):
      self.assertIs(config.Settings(**kw).this_computer_only(), want, kw)


class OneServerPerFolderTests(unittest.TestCase):
  def setUp(self):
    self.dir = Path(tmpdir()).resolve()
    self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
    r = lyra(self.dir, 'init-admin', '--username', 'owner', '--password-stdin', stdin='a-long-password\n')
    self.assertEqual(r.returncode, 0, r.stderr)

  def serve(self, *args, **more):
    with socket.socket() as s:
      s.bind(('127.0.0.1', 0))
      port = s.getsockname()[1]
    p = subprocess.Popen([sys.executable, '-m', 'lyra_server', 'serve', *args], env=cli_env(self.dir, port, **more), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    self.addCleanup(p.stdout.close)
    self.addCleanup(p.wait, 20)
    self.addCleanup(p.terminate)
    self.assertIn('listening', p.stdout.readline())
    return p, port

  def test_any_changed_file_of_the_server_counts_as_an_update(self):
    top, seen = self.dir / 'lyra_server', []
    (top / 'static').mkdir(parents=True)
    (top / '__pycache__').mkdir()
    for name, text, new in (('datalock.py', 'one', True), ('static/app.js', 'one', True), ('static/app.js', 'two', True), ('__pycache__/x.pyc', 'one', False), ('.DS_Store', 'one', False)):
      (top / name).write_text(text)
      with unittest.mock.patch.object(datalock, '__file__', str(top / 'datalock.py')):
        now = datalock.code()
      self.assertEqual(now not in seen, new, name)
      seen.append(now)

  def test_a_second_server_is_refused_and_the_folder_is_free_after_the_first(self):
    p, port = self.serve()
    who = datalock.holder(self.dir)
    self.assertEqual((who['pid'], who['port'], who['local'], who['localhost']), (p.pid, port, True, False))
    code = 'import sys; from pathlib import Path; from lyra_server import datalock\ntry: datalock.take(Path(sys.argv[1]), wait=.3)\nexcept RuntimeError as e: print(e)'
    r = subprocess.run([sys.executable, '-c', code, str(self.dir)], env=cli_env(self.dir), capture_output=True, text=True, timeout=30)
    self.assertIn('another Lyra server (process %d, port %d) is already using' % (p.pid, port), r.stdout)
    self.assertEqual(lyra(self.dir, 'sign-in-link', port=port).returncode, 0)                # commands still work beside it
    p.kill()                                                                 # even a killed server leaves nothing to clean up
    p.wait(20)
    self.assertIsNone(datalock.holder(self.dir))
    self.assertTrue((self.dir / datalock.NAME).exists())
    self.serve()

  def test_a_restart_waits_for_the_old_server_to_leave(self):
    lock = datalock.take(self.dir)
    threading.Timer(.6, lock.close).start()
    self.serve()

  def test_a_taken_port_is_one_plain_line(self):
    with socket.socket() as s:
      s.bind(('127.0.0.1', 0))
      s.listen(1)
      r = lyra(self.dir, 'serve', port=s.getsockname()[1])
    self.assertEqual((r.returncode, r.stderr.strip().count('\n')), (1, 0), r.stderr)
    self.assertIn('is already in use', r.stderr)

  def test_no_link_for_a_running_public_board_even_from_a_plain_shell(self):
    _, port = self.serve(LYRA_PUBLIC_URL='https://board.example')
    r = lyra(self.dir, 'sign-in-link', port=port)
    self.assertEqual((r.returncode, r.stdout), (1, ''))
    self.assertIn('sign-in links are off', r.stderr)
    self.assertNotIn('lyra_in_', r.stderr)

  @unittest.skipUnless(socket.has_ipv6, 'needs IPv6')
  def test_localhost_answers_on_both_loopback_addresses(self):
    p, port = self.serve('--localhost')
    who = datalock.holder(self.dir)
    if not who['localhost']:
      self.skipTest('no ::1 here')
    for host in ('127.0.0.1', '::1'):
      c = http.client.HTTPConnection(host, port, timeout=10)
      c.request('GET', '/healthz')
      self.assertEqual(c.getresponse().status, 200, host)
      c.close()
    p.terminate()
    code = p.wait(20)
    if os.name != 'nt':                                                      # there, terminate() ends a program without asking it
      self.assertEqual(code, 0)


if __name__ == '__main__':
  unittest.main()
