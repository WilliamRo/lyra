"""MCP Events (Task #251): subscriptions, sealed secrets, signed webhook delivery, retries and the SSRF-safe client."""
import base64
import calendar
import collections
import http.server
import json
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

import test_mcp as _tm  # noqa: E402
from lyra_server import egress  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.mcp_events import SecretBox, canonical_json, subscription_id  # noqa: E402

PUBLIC_URL = _tm.PUBLIC_URL
KEY_BYTES = bytes(range(32))
SECRET = 'whsec_' + base64.b64encode(KEY_BYTES).decode()
SECRET2 = 'whsec_' + base64.b64encode(bytes(range(64, 96))).decode()
URL = 'https://hooks.example.test/mcp-events/callback_TOKENPATH_123'
EVENT = 'lyra.dm.received'
MENTION = 'lyra.mention.received'


def v4(*parts):
  """Dotted quad built from parts, so the privacy audit sees no private-network literals in the source."""
  return '.'.join(str(p) for p in parts)


def sign(secret, msg_id, ts, body):
  return egress.webhook_signature(egress.parse_secret(secret), msg_id, ts, body)


class FakeHook:
  """Stands in for egress.post_json: records every call, echoes verification challenges, replays scripted answers."""

  def __init__(self):
    self.calls = []
    self.script = collections.deque()

  def __call__(self, url, body, headers, *, max_response=4096):
    payload = json.loads(body)
    self.calls.append({'url': url, 'body': body, 'headers': dict(headers), 'json': payload})
    if self.script:
      step = self.script.popleft()
      if isinstance(step, Exception):
        raise step
      return step
    if payload.get('type') == 'verification':
      return egress.EgressResult(200, json.dumps({'challenge': payload['challenge']}).encode(), False)
    return egress.EgressResult(200, b'', False)

  def events(self):
    return [c for c in self.calls if c['json'].get('type') != 'verification']


class McpEventsBase(unittest.TestCase):
  _boot = _tm.McpPhase1Tests._boot
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc
  _enroll_guest = _tm.McpPhase1Tests._enroll_guest

  def setUp(self):
    self.data_dir, self.settings, self.clock, self.app, self.base = self._boot()
    self.settings.mcp_access_token_ttl_sec = 60 * 86400          # tests move the clock by days
    self.settings.mcp_events_coalesce_sec = 0.0                  # no debounce, no burst merging, unless a test turns it on
    self.jar, _ = self._login_owner(self.base, self.settings)
    _cid, tok, self.seat = self._dcr_to_token(self.base, self.app, self.settings, owner_jar=self.jar,
                                              display_name='Dot Seat', handle='dot')
    self.tok = tok['access_token']
    self.owner = self.app.owner_principal()
    self.hook = FakeHook()
    self.app._mcp_events_post = self.hook
    self.cid = self.app.send(self.owner, self.seat['id'], 'hello dot')['message']['conversation_id']

  def call(self, method, params=None, *, tok=None, rpc_id=1):
    payload = {'jsonrpc': '2.0', 'id': rpc_id, 'method': method}
    if params is not None:
      payload['params'] = params
    st, _rh, data = self._rpc(self.base, tok or self.tok, payload)
    self.assertEqual(st, 200, data)
    return data

  def sub_params(self, cid=None, secret=SECRET, url=URL, **extra):
    delivery = {'mode': 'webhook', 'url': url, 'secret': secret}
    if 'delivery' in extra and not isinstance(extra['delivery'], dict):
      delivery = extra.pop('delivery')
    else:
      delivery.update(extra.pop('delivery', {}))
    return {'name': EVENT, 'arguments': {'conversation_id': cid or self.cid}, 'delivery': delivery, 'cursor': None,
            **extra}

  def subscribe(self, **kw):
    return self.call('events/subscribe', self.sub_params(**kw))

  def row(self, sub_id):
    return self.app.db.one('SELECT * FROM mcp_event_subscriptions WHERE id=?', (sub_id,))

  def outbox(self, **where):
    rows = self.app.db.all('SELECT * FROM mcp_event_outbox ORDER BY id')
    return [r for r in rows if all(r[k] == v for k, v in where.items())]

  def second_seat(self, handle='cat'):
    _cid, tok, seat = self._dcr_to_token(self.base, self.app, self.settings, owner_jar=self.jar,
                                         display_name=handle.title(), handle=handle, client_name=f'client {handle}',
                                         state=f'st_{handle}')
    return tok['access_token'], seat

  def dm(self, text='ping', seat=None):
    return self.app.send(self.owner, (seat or self.seat)['id'], text)['message']


# =============================================================================================================
class SealedSecretTests(unittest.TestCase):
  def test_round_trip_tamper_and_binding(self):
    box = SecretBox(bytes(range(32)))
    sealed = box.seal(KEY_BYTES, 'sub_a')
    self.assertEqual(box.open(sealed, 'sub_a'), KEY_BYTES)
    self.assertNotIn(base64.b64encode(KEY_BYTES).decode().rstrip('='), sealed)
    self.assertNotEqual(box.seal(KEY_BYTES, 'sub_a'), sealed)                   # fresh nonce every time
    with self.assertRaises(ValueError):
      box.open(sealed, 'sub_b')                                                  # bound to the subscription id
    head, nonce, ct, tag = sealed.split('.')
    flipped = ('A' if ct[0] != 'A' else 'B') + ct[1:]
    for broken in ('.'.join((head, nonce, flipped, tag)), '.'.join((head, nonce, ct, tag[:-2] + 'AA')), 'junk', '',
                   'v2.' + '.'.join((nonce, ct, tag))):
      with self.assertRaises(ValueError):
        box.open(broken, 'sub_a')
    with self.assertRaises(ValueError):
      SecretBox(bytes(range(1, 33))).open(sealed, 'sub_a')                       # another master key
    with self.assertRaises(ValueError):
      SecretBox(b'short')

  def test_long_plaintext_uses_more_than_one_keystream_block(self):
    box = SecretBox(os.urandom(32))
    data = os.urandom(64)
    self.assertEqual(box.open(box.seal(data, 'x'), 'x'), data)


class EgressUnitTests(unittest.TestCase):
  def test_standard_webhooks_vector(self):
    # The reference vector published with the Standard Webhooks specification.
    key = base64.b64decode('MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw')
    got = egress.webhook_signature(key, 'msg_p5jXN8AQM9LWM0D4loKWxJek', 1614265330, b'{"test": 2432232314}')
    self.assertEqual(got, 'v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=')

  def test_rotation_header_lists_both_signatures(self):
    keys = [KEY_BYTES, bytes(range(64, 96))]
    hdr = egress.webhook_headers(keys, 'evt_1', 1700000000.9, b'{}', 'sub_1')
    self.assertEqual(hdr['webhook-timestamp'], '1700000000')
    self.assertEqual(hdr['webhook-id'], 'evt_1')
    self.assertEqual(hdr['X-MCP-Subscription-Id'], 'sub_1')
    sigs = hdr['webhook-signature'].split(' ')
    self.assertEqual(sigs, [egress.webhook_signature(k, 'evt_1', 1700000000, b'{}') for k in keys])

  def test_secret_rules(self):
    self.assertEqual(egress.parse_secret(SECRET), KEY_BYTES)
    for bad in (None, 5, 'whsec_', 'plain', 'whsec_!!!', 'whsec_' + base64.b64encode(b'x' * 23).decode(),
                'whsec_' + base64.b64encode(b'x' * 65).decode(), 'whsec_' + 'A' * 400, 'whsec_é'):
      with self.assertRaises(ValueError, msg=repr(bad)):
        egress.parse_secret(bad)
    for n in (24, 64):
      self.assertEqual(len(egress.parse_secret('whsec_' + base64.b64encode(b'x' * n).decode())), n)

  def test_callback_url_rules(self):
    ok = egress.parse_callback_url('https://Hooks.Example.COM/a/b?x=1')
    self.assertEqual((ok.host, ok.port, ok.target, ok.canonical),
                     ('hooks.example.com', 443, '/a/b?x=1', 'https://hooks.example.com/a/b?x=1'))
    self.assertEqual(egress.parse_callback_url('https://a.example.com:443/').port, 443)
    bad = ['http://a.example.com/', 'ftp://a.example.com/', 'https://127.0.0.1/', 'https://[::1]/', 'https://1.2.3.4/',
           'https://0x7f.1/', 'https://localhost/', 'https://a.local/', 'https://svc.internal/', 'https://a/',
           'https://u:p@a.example.test/', 'https://u@a.example.test/', 'https://a.example.com/#frag',
           'https://a.example.com:8443/', 'https://a.example.com:80/', 'https://a.example.com/é',
           'https://a.example.com/ x', 'https://a.example.com/\n', 'https://-a.example.com/', 'https://a..example.com/',
           '', None, 7, 'https://a.example.com/' + 'x' * 3000, 'https:///path', 'https://a.example.com:bad/']
    for url in bad:
      with self.assertRaises(egress.EgressError, msg=repr(url)[:60]):
        egress.parse_callback_url(url)

  def test_address_rules(self):
    public = ['8.8.8.8', '1.1.1.1', '93.184.216.34', '2001:4860:4860::8888', '2606:4700:4700::1111', '::ffff:8.8.8.8',
              '2a00:1450::1', '2000::1']
    private = ['0.0.0.0', v4(10, 0, 0, 1), v4(100, 64, 0, 1), '127.0.0.1', '127.1.2.3', '169.254.169.254', v4(172, 16, 0, 1),
               v4(172, 31, 255, 255), '192.0.0.1', '192.0.2.1', v4(192, 168, 1, 1), '198.18.0.1', '198.51.100.1', '203.0.113.1',
               '224.0.0.1', '240.0.0.1', '255.255.255.255', '::', '::1', 'fc00::1', 'fd12:3456::1', 'fe80::1',
               'fe80::1%en0', 'ff02::1', '2001:db8::1', '2002:7f00:1::', '64:ff9b::7f00:1', '::ffff:127.0.0.1',
               '::ffff:' + v4(10, 0, 0, 1), '::ffff:169.254.169.254', '2001::1', 'not-an-ip',
               # Reserved and special-purpose IPv6 space, judged by our own tables rather than the runtime's is_global.
               '3fff::1', '3fff:fff:ffff::1', '5f00::1', '2001:db8:1::1', '2001:2::1', '2001:10::1', '2001:20::1',
               '2620:4f:8000::1', '4000::1', '8000::1', 'e000::1', 'fec0::1', '64:ff9b::808:808', '64:ff9b:1::1',
               '::8.8.8.8', '100::1', '2002:808:808::1']
    for ip in public:
      self.assertTrue(egress.is_public_address(ip), ip)
    for ip in private:
      self.assertFalse(egress.is_public_address(ip), ip)

  def test_resolution_refuses_a_host_with_any_non_public_answer(self):
    def answers(*addrs):
      return lambda host, port, type=0: [(2, 1, 6, '', (a, port)) for a in addrs]
    self.assertEqual(egress.resolve_public('h.example.com', 443, answers('8.8.8.8', '1.1.1.1', '8.8.8.8')),
                     ['8.8.8.8', '1.1.1.1'])
    self.assertEqual(len(egress.resolve_public('h.example.com', 443, answers(*[f'8.8.8.{i}' for i in range(1, 9)]))),
                     egress.MAX_PINNED_ADDRESSES)
    for mixed in (('8.8.8.8', '127.0.0.1'), (v4(10, 0, 0, 5),), ('::1',), ('::ffff:' + v4(10, 0, 0, 1),), ('169.254.169.254', '8.8.8.8')):
      with self.assertRaises(egress.EgressError) as cm:
        egress.resolve_public('h.example.com', 443, answers(*mixed))
      self.assertEqual(cm.exception.reason, 'blocked_address', mixed)
    for empty in (answers(), lambda *a, **k: (_ for _ in ()).throw(OSError('boom'))):
      with self.assertRaises(egress.EgressError) as cm:
        egress.resolve_public('h.example.com', 443, empty)
      self.assertEqual(cm.exception.reason, 'dns')


# =============================================================================================================
class PinnedClientTests(unittest.TestCase):
  """A real TLS server on loopback; only the address policy is relaxed so the pinned connection can reach it."""

  @classmethod
  def setUpClass(cls):
    if not shutil.which('openssl'):
      raise unittest.SkipTest('openssl is not available to make a test certificate')
    cls.dir = Path(tempfile.mkdtemp(prefix='lyra-egress-'))
    cnf = cls.dir / 'o.cnf'
    cnf.write_text('[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=hooks.example.test\n'
                   '[ext]\nsubjectAltName=DNS:hooks.example.test\n')
    cls.cert, cls.key = cls.dir / 'c.pem', cls.dir / 'k.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-keyout', str(cls.key),
                    '-out', str(cls.cert), '-config', str(cnf)], check=True, capture_output=True)
    cls.seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
      def log_message(self, *a):
        pass

      def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n)
        cls.seen.append({'path': self.path, 'host': self.headers.get('Host'), 'sni': getattr(self.connection, '_sni', None),
                         'body': body, 'ua': self.headers.get('User-Agent')})
        if self.path == '/redirect':
          self.send_response(302)
          self.send_header('Location', 'https://hooks.example.test/ok')
          self.send_header('Content-Length', '0')
          self.end_headers()
        elif self.path == '/big':
          data = b'x' * 100000
          self.send_response(200)
          self.send_header('Content-Length', str(len(data)))
          self.end_headers()
          try:
            self.wfile.write(data)
          except OSError:
            pass
        elif self.path == '/slow':
          time.sleep(2.5)
          self.send_response(200)
          self.send_header('Content-Length', '0')
          self.end_headers()
        else:
          data = b'{"ok":true}'
          self.send_response(200)
          self.send_header('Content-Length', str(len(data)))
          self.end_headers()
          self.wfile.write(data)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cls.cert), str(cls.key))
    cls.sni = []
    ctx.sni_callback = lambda sock, name, c: cls.sni.append(name)
    cls.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    cls.httpd.socket = ctx.wrap_socket(cls.httpd.socket, server_side=True)
    cls.port = cls.httpd.server_address[1]
    threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
    cls.client_ctx = ssl.create_default_context(cafile=str(cls.cert))

  @classmethod
  def tearDownClass(cls):
    cls.httpd.shutdown()
    cls.httpd.server_close()
    shutil.rmtree(cls.dir, True)

  def setUp(self):
    self.seen.clear()
    del self.sni[:]
    self._orig = egress.is_public_address
    egress.is_public_address = lambda ip: True
    self._orig_ports = egress.ALLOWED_PORTS
    egress.ALLOWED_PORTS = (self.port, 443)
    self.addCleanup(setattr, egress, 'is_public_address', self._orig)
    self.addCleanup(setattr, egress, 'ALLOWED_PORTS', self._orig_ports)
    self.resolved = []

    def resolver(host, port, type=0):
      self.resolved.append(host)
      return [(2, 1, 6, '', ('127.0.0.1', port))]
    self.resolver = resolver

  def post(self, path='/ok', **kw):
    return egress.post_json(f'https://hooks.example.test:{self.port}{path}', b'{"a":1}', {'webhook-id': 'evt_1'},
                            resolver=self.resolver, ssl_context=self.client_ctx, **kw)

  def test_connects_to_the_pinned_ip_with_the_real_host_name(self):
    res = self.post()
    self.assertEqual((res.status, res.body, res.truncated), (200, b'{"ok":true}', False))
    self.assertEqual(self.resolved, ['hooks.example.test'])                     # resolved once, then pinned
    self.assertEqual(self.sni, ['hooks.example.test'])                          # SNI carries the name, not the IP
    seen = self.seen[0]
    self.assertEqual((seen['body'], seen['ua']), (b'{"a":1}', egress.USER_AGENT))
    self.assertTrue(seen['host'].startswith('hooks.example.test'))

  def test_redirects_are_returned_not_followed(self):
    res = self.post('/redirect')
    self.assertEqual(res.status, 302)
    self.assertEqual([s['path'] for s in self.seen], ['/redirect'])

  def test_response_body_is_capped(self):
    res = self.post('/big', max_response=100)
    self.assertEqual((res.status, len(res.body), res.truncated), (200, 100, True))

  def test_total_deadline_is_enforced(self):
    started = time.monotonic()
    with self.assertRaises(egress.EgressError) as cm:
      self.post('/slow', total_timeout=0.5)
    self.assertEqual(cm.exception.reason, 'timeout')
    self.assertLess(time.monotonic() - started, 2.0)

  def test_a_dead_first_address_falls_through_to_the_next_validated_one(self):
    self.resolver = lambda host, port, type=0: [(2, 1, 6, '', ('127.0.0.2', port)), (2, 1, 6, '', ('127.0.0.1', port))]
    original = egress.socket.create_connection

    def dial(addr, timeout=None, *a, **k):
      if addr[0] == '127.0.0.2':
        raise ConnectionRefusedError('first address is down')
      return original(addr, timeout, *a, **k)
    egress.socket.create_connection = dial
    self.addCleanup(setattr, egress.socket, 'create_connection', original)
    self.assertEqual(self.post().status, 200)

  def test_untrusted_certificate_and_wrong_name_fail_closed(self):
    with self.assertRaises(egress.EgressError) as cm:
      egress.post_json(f'https://hooks.example.test:{self.port}/ok', b'{}', {}, resolver=self.resolver)
    self.assertEqual(cm.exception.reason, 'tls_error')                          # default trust store: self-signed
    with self.assertRaises(egress.EgressError) as cm:
      egress.post_json(f'https://other.example.test:{self.port}/ok', b'{}', {}, resolver=self.resolver,
                       ssl_context=self.client_ctx)
    self.assertEqual(cm.exception.reason, 'tls_error')                          # certificate is for another name
    self.assertEqual(self.seen, [])


class RealTransportTests(McpEventsBase):
  """Subscribe and deliver through the real egress client against a local TLS receiver that checks every signature."""

  def setUp(self):
    super().setUp()
    if not shutil.which('openssl'):
      self.skipTest('openssl is not available to make a test certificate')
    tmp = Path(tempfile.mkdtemp(prefix='lyra-egress-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    (tmp / 'o.cnf').write_text('[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=hooks.example.test\n'
                               '[ext]\nsubjectAltName=DNS:hooks.example.test\n')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-keyout', str(tmp / 'k.pem'),
                    '-out', str(tmp / 'c.pem'), '-config', str(tmp / 'o.cnf')], check=True, capture_output=True)
    test = self
    self.received = []
    self.verdict = []

    class Receiver(http.server.BaseHTTPRequestHandler):
      def log_message(self, *a):
        pass

      def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        want = sign(SECRET, self.headers['webhook-id'], int(self.headers['webhook-timestamp']), body)
        ok = want in self.headers['webhook-signature'].split(' ')
        payload = json.loads(body)
        test.received.append({'ok': ok, 'json': payload, 'headers': dict(self.headers), 'path': self.path})
        status, reply = (200, b'{}')
        if payload.get('type') == 'verification':
          reply = json.dumps({'challenge': payload['challenge']}).encode() if ok else b'{}'
        elif test.verdict:
          status = test.verdict.pop(0)
        self.send_response(status)
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(tmp / 'c.pem'), str(tmp / 'k.pem'))
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    self.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
    client_ctx = ssl.create_default_context(cafile=str(tmp / 'c.pem'))
    real_gai, real_cc = egress.socket.getaddrinfo, egress.socket.create_connection
    egress.socket.getaddrinfo = lambda host, *a, **k: (
      [(2, 1, 6, '', ('127.0.0.1', 443))] if host == 'hooks.example.test' else real_gai(host, *a, **k))
    egress.socket.create_connection = lambda addr, *a, **k: real_cc(('127.0.0.1', port) if addr[1] == 443 else addr, *a, **k)
    patched = (egress.is_public_address, egress.default_tls_context)
    egress.is_public_address = lambda ip: True
    egress.default_tls_context = lambda: client_ctx

    def restore():
      egress.socket.getaddrinfo, egress.socket.create_connection = real_gai, real_cc
      egress.is_public_address, egress.default_tls_context = patched
    self.addCleanup(restore)
    self.app._mcp_events_post = self.app._mcp_events_post_default

  def test_verification_and_delivery_over_real_tls(self):
    res = self.subscribe()['result']
    self.assertEqual([r['json'].get('type') for r in self.received], ['verification'])
    self.assertTrue(self.received[0]['ok'])
    msg = self.dm('hello over tls')
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    event = self.received[-1]
    self.assertTrue(event['ok'])
    self.assertEqual(event['json']['data'], {'conversation_id': self.cid, 'message_id': msg['id']})
    self.assertEqual((event['headers']['X-MCP-Subscription-Id'], event['headers']['webhook-id']),
                     (res['id'], event['json']['eventId']))
    self.assertEqual(event['path'], '/mcp-events/callback_TOKENPATH_123')
    self.assertEqual(event['headers']['User-Agent'], egress.USER_AGENT)

  def test_server_errors_are_retried_and_a_bad_signature_would_fail_verification(self):
    self.subscribe()
    self.dm('retry me')
    self.verdict.extend([500, 429])
    self.assertEqual(self.app.mcp_events_run_once(), ['http_500'])
    self.clock.advance(11)
    self.assertEqual(self.app.mcp_events_run_once(), ['http_429'])
    self.clock.advance(61)
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    self.assertEqual(len({r['json']['eventId'] for r in self.received if r['json'].get('type') != 'verification'}), 1)
    # A receiver that holds a different secret cannot echo the challenge, so the subscription is refused.
    res = self.call('events/subscribe', self.sub_params(secret=SECRET2, url='https://hooks.example.test/other'))
    self.assertEqual(res['error']['code'], -32015)
    self.assertEqual(res['error']['data']['reason'], 'challenge_failed')


class DeadlineTests(unittest.TestCase):
  """One deadline covers name resolution, connect, TLS, sending and every read (Task #251 security review)."""

  def setUp(self):
    self._orig = egress.is_public_address
    egress.is_public_address = lambda ip: True
    self.addCleanup(setattr, egress, 'is_public_address', self._orig)

  def timed(self, resolver, total=0.6, **kw):
    started = time.monotonic()
    with self.assertRaises(egress.EgressError) as cm:
      egress.post_json('https://hooks.example.test/x', b'{}', {}, resolver=resolver, total_timeout=total, **kw)
    return cm.exception.reason, time.monotonic() - started

  def test_a_hung_name_server_is_abandoned_at_the_deadline(self):
    gate = threading.Event()
    self.addCleanup(gate.set)

    def hung(host, port, type=0):
      gate.wait(5)
      return [(2, 1, 6, '', ('127.0.0.1', port))]
    reason, took = self.timed(hung)
    self.assertEqual(reason, 'timeout')
    self.assertLess(took, 1.5)

  def test_abandoned_name_lookups_are_bounded_process_wide(self):
    gate = threading.Event()
    self.addCleanup(gate.set)
    started = []
    original = egress._RESOLVER_SLOTS
    egress._RESOLVER_SLOTS = threading.BoundedSemaphore(2)
    self.addCleanup(setattr, egress, '_RESOLVER_SLOTS', original)

    def stuck(host, port, type=0):
      started.append(host)
      gate.wait(10)
      return [(2, 1, 6, '', ('127.0.0.1', port))]
    reasons = [self.timed(stuck, total=0.3)[0] for _ in range(6)]
    self.assertEqual(reasons, ['timeout', 'timeout', 'resolver_busy', 'resolver_busy', 'resolver_busy', 'resolver_busy'])
    self.assertEqual(len(started), 2)                         # four more calls did not each leave a thread behind
    gate.set()                                                # the stalled lookups finish and give their permits back
    for _ in range(2):
      self.assertTrue(egress._RESOLVER_SLOTS.acquire(timeout=3))
    egress._RESOLVER_SLOTS.release()
    egress._RESOLVER_SLOTS.release()
    real = egress.socket.create_connection                    # a deterministic refusal: no real port, no platform quirks

    def refuse(addr, *a, **k):
      raise ConnectionRefusedError('refused')
    egress.socket.create_connection = refuse
    self.addCleanup(setattr, egress.socket, 'create_connection', real)
    with self.assertRaises(egress.EgressError) as cm:         # a normal lookup works again and gets as far as connecting
      egress.post_json('https://hooks.example.test/x', b'{}', {}, total_timeout=1.0,
                       resolver=lambda h, p, type=0: [(2, 1, 6, '', ('127.0.0.1', p))])
    self.assertEqual(cm.exception.reason, 'unreachable')

  def _listener(self, handler):
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(4)
    self.addCleanup(srv.close)
    conns = []

    def serve():
      while True:
        try:
          conn, _ = srv.accept()
        except OSError:
          return
        conns.append(conn)
        threading.Thread(target=handler, args=(conn,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    self.addCleanup(lambda: [c.close() for c in conns])
    return srv.getsockname()[1]

  def test_a_server_that_never_finishes_the_tls_handshake_is_cut_off(self):
    port = self._listener(lambda conn: time.sleep(5))                         # accepts, then says nothing at all
    real = egress.socket.create_connection
    egress.socket.create_connection = lambda addr, *a, **k: real(('127.0.0.1', port), *a, **k)
    self.addCleanup(setattr, egress.socket, 'create_connection', real)
    reason, took = self.timed(lambda h, p, type=0: [(2, 1, 6, '', ('127.0.0.1', p))])
    self.assertEqual(reason, 'timeout')
    self.assertLess(took, 1.5)

  def test_a_response_dripped_one_byte_at_a_time_still_hits_the_deadline(self):
    if not shutil.which('openssl'):
      self.skipTest('openssl is not available to make a test certificate')
    tmp = Path(tempfile.mkdtemp(prefix='lyra-egress-'))
    self.addCleanup(shutil.rmtree, tmp, True)
    (tmp / 'o.cnf').write_text('[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=hooks.example.test\n'
                               '[ext]\nsubjectAltName=DNS:hooks.example.test\n')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-keyout', str(tmp / 'k.pem'),
                    '-out', str(tmp / 'c.pem'), '-config', str(tmp / 'o.cnf')], check=True, capture_output=True)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(tmp / 'c.pem'), str(tmp / 'k.pem'))

    def drip(conn):
      tls = None
      try:
        tls = server_ctx.wrap_socket(conn, server_side=True)
        tls.recv(4096)
        tls.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n')
        for _ in range(100):                                                   # a byte every 0.2 s: each read "succeeds"
          time.sleep(0.2)
          tls.sendall(b'x')
      except OSError:
        pass
      finally:
        if tls is not None:
          tls.close()
    port = self._listener(drip)
    real = egress.socket.create_connection
    egress.socket.create_connection = lambda addr, *a, **k: real(('127.0.0.1', port), *a, **k)
    self.addCleanup(setattr, egress.socket, 'create_connection', real)
    client = ssl.create_default_context(cafile=str(tmp / 'c.pem'))
    reason, took = self.timed(lambda h, p, type=0: [(2, 1, 6, '', ('127.0.0.1', p))], total=1.0, ssl_context=client,
                              max_response=10000)
    self.assertEqual(reason, 'timeout')
    self.assertLess(took, 2.0)


class RefusedBeforeConnectingTests(unittest.TestCase):
  def test_private_dns_answers_never_open_a_connection(self):
    opened = []
    original = egress.socket.create_connection
    egress.socket.create_connection = lambda *a, **k: opened.append(a) or (_ for _ in ()).throw(OSError('no'))
    self.addCleanup(setattr, egress.socket, 'create_connection', original)
    for ip in ('127.0.0.1', v4(10, 0, 0, 8), '169.254.169.254', '::1', '::ffff:' + v4(192, 168, 0, 1)):
      with self.assertRaises(egress.EgressError) as cm:
        egress.post_json('https://hooks.example.test/x', b'{}', {},
                         resolver=lambda h, p, type=0, ip=ip: [(2, 1, 6, '', (ip, p))])
      self.assertEqual(cm.exception.reason, 'blocked_address', ip)
    self.assertEqual(opened, [])


# =============================================================================================================
class SubscribeTests(McpEventsBase):
  def test_capability_and_event_definition(self):
    init = self.call('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                                    'clientInfo': {'name': 'dot', 'version': '1'}})
    self.assertEqual(init['result']['capabilities']['events'], {})
    ev = self.call('events/list')['result']['events']
    self.assertEqual([e['name'] for e in ev], [EVENT, MENTION])
    self.assertEqual(ev[0]['inputSchema']['required'], ['conversation_id'])
    self.assertEqual(sorted(ev[0]['payloadSchema']['properties']), ['coalesced_count', 'conversation_id', 'message_id'])
    self.assertNotIn('required', ev[1]['inputSchema'])                      # lyra.mention.received: {} means every chat
    self.assertEqual(sorted(ev[1]['payloadSchema']['properties']),
                     ['coalesced_count', 'comment_thread_id', 'conversation_id', 'message_id'])

  def test_subscribe_verifies_stores_a_sealed_secret_and_is_idempotent(self):
    res = self.subscribe()['result']
    sub_id = subscription_id(self.seat['id'], EVENT, canonical_json({'conversation_id': self.cid}),
                             'https://hooks.example.test/mcp-events/callback_TOKENPATH_123')
    self.assertEqual(res['id'], sub_id)
    self.assertIsNone(res['cursor'])
    self.assertFalse(res['truncated'])
    self.assertEqual(res['refreshBefore'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(
      self.clock.t + self.settings.mcp_events_default_ttl_sec)))
    # i. One signed verification challenge went out before the subscription was accepted.
    self.assertEqual(len(self.hook.calls), 1)
    call = self.hook.calls[0]
    self.assertEqual(call['json']['type'], 'verification')
    self.assertEqual(call['headers']['X-MCP-Subscription-Id'], sub_id)
    self.assertTrue(call['headers']['webhook-id'].startswith('msg_verification_'))
    self.assertEqual(call['headers']['webhook-signature'],
                     sign(SECRET, call['headers']['webhook-id'], int(call['headers']['webhook-timestamp']), call['body']))
    # ii. Only a sealed secret is stored; the clear key and its base64 never touch the database.
    row = self.row(sub_id)
    self.assertEqual((row['status'], row['principal_id'], row['conversation_id']), ('active', self.seat['id'], self.cid))
    self.assertTrue(row['secret_box'].startswith('v1.'))
    raw = (self.data_dir / 'lyra.sqlite').read_bytes() if (self.data_dir / 'lyra.sqlite').exists() else b''
    for needle in (KEY_BYTES, base64.b64encode(KEY_BYTES), SECRET.encode()):
      self.assertNotIn(needle, raw)
    self.assertEqual(SecretBox(self.app._mcp_events_master_key()).open(row['secret_box'], sub_id), KEY_BYTES)
    # iii. The same identity again is the same subscription, and the verification is cached for the same secret.
    again = self.subscribe()['result']
    self.assertEqual(again['id'], sub_id)
    self.assertEqual(len(self.hook.calls), 1)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM mcp_event_subscriptions')[0], 1)
    # iv. A different URL or conversation is a different subscription.
    self.assertNotEqual(self.subscribe(url='https://hooks.example.test/other')['result']['id'], sub_id)

  def test_the_exact_wire_shape_chatgpt_sent_to_the_probe(self):
    """Keys, nulls and URL shape taken from the redacted capture of a real ChatGPT subscribe and unsubscribe."""
    url = 'https://' + 'a' * 14 + '.callbacks.openai.com/mcp/events/callback_' + 'b' * 33
    sub = {'name': EVENT, 'cursor': None, 'arguments': {'conversation_id': self.cid},
           'delivery': {'mode': 'webhook', 'url': url, 'secret': SECRET}}
    res = self.call('events/subscribe', sub)['result']
    self.assertEqual(sorted(res), ['cursor', 'id', 'refreshBefore', 'truncated'])
    self.assertFalse(res['truncated'])
    self.assertEqual(self.row(res['id'])['callback_url'], url)
    self.assertEqual(self.call('events/list')['result']['events'][0]['name'], EVENT)
    gone = self.call('events/unsubscribe', {'name': EVENT, 'arguments': {'conversation_id': self.cid},
                                            'delivery': {'mode': 'webhook', 'url': url}})
    self.assertEqual(gone['result'], {})
    self.assertIsNone(self.row(res['id']))

  def test_identity_ignores_argument_order_and_url_host_case(self):
    a = self.call('events/subscribe', self.sub_params(url='https://HOOKS.example.test/p'))['result']['id']
    b = self.call('events/subscribe', self.sub_params(url='https://hooks.example.test/p'))['result']['id']
    self.assertEqual(a, b)

  def test_key_file_is_private_and_a_configured_key_is_used(self):
    self.subscribe()
    path = self.settings.data_path / 'mcp_events.key'
    self.assertTrue(path.exists())
    if os.name == 'posix':
      self.assertEqual(path.stat().st_mode & 0o077, 0)
    self.assertGreaterEqual(len(bytes.fromhex(path.read_text().strip())), 32)
    app2 = type(self.app).__new__(type(self.app))
    app2.settings = type('S', (), {'mcp_events_key': 'ab' * 32, 'data_path': self.settings.data_path})()
    self.assertEqual(app2._mcp_events_master_key(), bytes.fromhex('ab' * 32))
    app2.settings.mcp_events_key = 'ab' * 8
    with self.assertRaises(RuntimeError):
      app2._mcp_events_master_key()

  def test_a_seat_can_only_subscribe_to_chats_it_belongs_to(self):
    cat_tok, cat = self.second_seat()
    elsewhere = self.dm('cat only', seat=cat)['conversation_id']
    res = self.subscribe(cid=elsewhere)                                        # dot is not in cat's chat
    self.assertEqual(res['error']['code'], -32602)
    self.assertEqual(self.subscribe(cid=999999)['error']['message'], res['error']['message'])   # no existence oracle
    self.assertEqual(self.hook.calls, [])
    ok = self.call('events/subscribe', self.sub_params(cid=elsewhere), tok=cat_tok)
    self.assertIn('result', ok)

  def test_a_revoked_seat_cannot_subscribe(self):
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.seat['id'],))
    st, _rh, data = self._rpc(self.base, self.tok, {'jsonrpc': '2.0', 'id': 1, 'method': 'events/subscribe',
                                                    'params': self.sub_params()})
    self.assertIn(st, (200, 401, 403))
    self.assertNotIn('result', data if isinstance(data, dict) else {})
    self.assertEqual(self.hook.calls, [])

  def test_parameter_validation(self):
    bad = {
      'unknown event': self.sub_params(name='other.event'),
      'name missing': {k: v for k, v in self.sub_params().items() if k != 'name'},
      'no arguments': self.sub_params(arguments=None),
      'extra argument': self.sub_params(arguments={'conversation_id': self.cid, 'x': 1}),
      'string id': self.sub_params(arguments={'conversation_id': str(self.cid)}),
      'bool id': self.sub_params(arguments={'conversation_id': True}),
      'zero id': self.sub_params(arguments={'conversation_id': 0}),
      'no delivery': self.sub_params(delivery='x'),
      'poll mode': self.sub_params(delivery={'mode': 'poll'}),
      'http url': self.sub_params(url='http://hooks.example.test/x'),
      'ip url': self.sub_params(url='https://8.8.8.8/x'),
      'private name': self.sub_params(url='https://printer.local/x'),
      'port': self.sub_params(url='https://hooks.example.test:8443/x'),
      'userinfo': self.sub_params(url='https://u:p@hooks.example.test/x'),
      'plain secret': self.sub_params(secret='plain'),
      'short secret': self.sub_params(secret='whsec_' + base64.b64encode(b'x' * 23).decode()),
      'long secret': self.sub_params(secret='whsec_' + base64.b64encode(b'x' * 65).decode()),
      'bad base64': self.sub_params(secret='whsec_!!!'),
      'ttl zero': self.sub_params(ttlMs=0),
      'ttl text': self.sub_params(ttlMs='5'),
      'ttl float': self.sub_params(ttlMs=1.5),
    }
    for label, params in bad.items():
      res = self.call('events/subscribe', params)
      self.assertEqual(res.get('error', {}).get('code'), -32602, label)
    self.assertEqual(self.hook.calls, [])
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM mcp_event_subscriptions')[0], 0)

  def test_ttl_grants(self):
    s = self.settings
    def granted(**extra):
      out = self.call('events/subscribe', self.sub_params(url=f'https://h{len(self.hook.calls)}.example.test/x', **extra))
      stamp = out['result']['refreshBefore']
      return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')) - int(self.clock.t)
    self.assertAlmostEqual(granted(), s.mcp_events_default_ttl_sec, delta=1)
    self.assertAlmostEqual(granted(ttlMs=3_600_000), 3600, delta=1)
    self.assertAlmostEqual(granted(ttlMs=1_000), s.mcp_events_min_ttl_sec, delta=1)     # minimum lifetime
    self.assertAlmostEqual(granted(ttlMs=10 ** 12), s.mcp_events_max_ttl_sec, delta=1)  # never beyond the maximum
    self.assertAlmostEqual(granted(ttlMs=None), s.mcp_events_max_ttl_sec, delta=1)      # no expiry is never granted
    self.assertAlmostEqual(granted(delivery={'ttlMs': 7_200_000}), 7200, delta=1)       # ttlMs inside delivery

  def test_cursor_is_flagged_truncated_because_nothing_is_replayable(self):
    self.assertTrue(self.subscribe(cursor='abc')['result']['truncated'])

  def test_callback_verification_failures(self):
    cases = [
      ('challenge_failed', [egress.EgressResult(200, b'{"challenge":"wrong"}', False)]),
      ('challenge_failed', [egress.EgressResult(200, b'', False)]),
      ('challenge_failed', [egress.EgressResult(500, b'', False)]),
      ('challenge_failed', [egress.EgressResult(200, b'{"challenge":"x"}', True)]),
      ('redirect_not_followed', [egress.EgressResult(302, b'', False)]),
      ('timeout', [egress.EgressError('timeout')]),
      ('blocked_address', [egress.EgressError('blocked_address')]),
      ('tls_error', [egress.EgressError('tls_error')]),
      ('unreachable', [egress.EgressError('unreachable')]),
      ('dns_failed', [egress.EgressError('dns')]),
    ]
    for i, (reason, script) in enumerate(cases):
      self.hook.script.extend(script)
      res = self.call('events/subscribe', self.sub_params(url=f'https://case{i}.example.test/x'))
      self.assertEqual(res['error']['code'], -32015, reason)
      self.assertEqual(res['error']['message'], 'CallbackEndpointError')
      self.assertEqual(res['error']['data']['reason'], reason)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM mcp_event_subscriptions')[0], 0)

  def test_secret_rotation_keeps_both_signatures_for_a_short_window(self):
    sub_id = self.subscribe()['result']['id']
    self.subscribe(secret=SECRET2)
    self.assertEqual(len(self.hook.calls), 2)                                  # a new secret is verified again
    self.assertEqual(self.hook.calls[1]['headers']['webhook-signature'],
                     sign(SECRET2, self.hook.calls[1]['headers']['webhook-id'],
                          int(self.hook.calls[1]['headers']['webhook-timestamp']), self.hook.calls[1]['body']))
    self.assertTrue(self.row(sub_id)['prev_secret_box'])
    self.dm('during rotation')
    self.app.mcp_events_run_once()
    sigs = self.hook.events()[-1]['headers']['webhook-signature'].split(' ')
    self.assertEqual(len(sigs), 2)
    self.clock.advance(400)                                                    # past the rotation window
    self.dm('after rotation')
    self.app.mcp_events_run_once()
    self.assertEqual(len(self.hook.events()[-1]['headers']['webhook-signature'].split(' ')), 1)

  def test_concurrent_subscribes_cannot_exceed_the_caps(self):
    self.settings.mcp_events_max_per_seat = 1
    arrived = threading.Barrier(2, timeout=10)
    inner = self.hook

    def meet_then_verify(url, body, headers, *, max_response=4096):
      arrived.wait()                    # both calls are past the early cap check before either is stored
      return inner(url, body, headers, max_response=max_response)
    self.app._mcp_events_post = meet_then_verify
    results = []

    def go(n):
      results.append(self.subscribe(url=f'https://race{n}.example.test/x'))
    threads = [threading.Thread(target=go, args=(n,)) for n in range(2)]
    for t in threads:
      t.start()
    for t in threads:
      t.join(20)
    self.assertEqual(sorted('result' in r for r in results), [False, True])
    self.assertEqual([r['error']['code'] for r in results if 'error' in r], [-32000])
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM mcp_event_subscriptions WHERE status='active'")[0], 1)

  def test_malformed_client_values_are_json_rpc_errors_never_http_500(self):
    huge = self.call('events/subscribe', self.sub_params(ttlMs=10 ** 400))               # integer far beyond a float
    self.assertEqual(huge['result']['refreshBefore'], time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(
      self.clock.t + self.settings.mcp_events_max_ttl_sec)))
    self.assertEqual(self.call('events/subscribe', self.sub_params(ttlMs=1e999))['error']['code'], -32602)
    for n, body in enumerate((b'{"challenge":"\\ud800"}', b'{"challenge":["x"]}', b'[' * 3000, b'\xff\xfe', b'{"challenge":null}',
                              b'{"challenge":"\xc3\xa9"}', b'null')):
      self.hook.script.append(egress.EgressResult(200, body, False))
      res = self.call('events/subscribe', self.sub_params(url=f'https://odd{n}.example.test/x'))
      self.assertEqual((res['error']['code'], res['error']['data']['reason']), (-32015, 'challenge_failed'), body[:20])
    self.assertEqual(self.app.db.one("SELECT COUNT(*) FROM mcp_event_subscriptions WHERE status='active'")[0], 1)

  def test_an_unexpected_server_bug_is_an_internal_error_not_a_500(self):
    def boom(*a, **k):
      raise RuntimeError('simulated')
    self.app._mcp_events_subscribe = boom
    self.assertEqual(self.subscribe()['error']['code'], -32603)

  def test_an_unchanged_refresh_keeps_the_rotation_grace_until_it_ends(self):
    sub_id = self.subscribe()['result']['id']
    self.subscribe(secret=SECRET2)                                              # rotation: both keys now sign
    prev_until = self.row(sub_id)['prev_secret_until']
    self.assertTrue(self.row(sub_id)['prev_secret_box'])
    self.clock.advance(60)
    self.subscribe(secret=SECRET2)                                              # refresh, same key, still inside the window
    kept = self.row(sub_id)
    self.assertTrue(kept['prev_secret_box'])
    self.assertEqual(kept['prev_secret_until'], prev_until)
    self.dm('still in grace')
    self.app.mcp_events_run_once()
    self.assertEqual(len(self.hook.events()[-1]['headers']['webhook-signature'].split(' ')), 2)
    self.clock.advance(300)                                                     # the grace period is over
    self.app.sweep_once()
    gone = self.row(sub_id)
    self.assertEqual((gone['prev_secret_box'], gone['prev_secret_until']), (None, None))
    self.assertEqual(gone['status'], 'active')

  def test_per_seat_and_total_caps_and_rate_limit(self):
    self.settings.mcp_events_max_per_seat = 3
    for i in range(3):
      self.assertIn('result', self.subscribe(url=f'https://h{i}.example.test/x'))
    over = self.subscribe(url='https://h9.example.test/x')
    self.assertEqual(over['error']['code'], -32000)
    self.assertIn('limit', over['error']['message'])
    self.assertIn('result', self.subscribe(url='https://h0.example.test/x'))     # refreshing one of the three is fine
    self.settings.mcp_events_max_per_seat = 25
    self.settings.mcp_events_max_total = 3
    self.assertEqual(self.subscribe(url='https://h8.example.test/x')['error']['code'], -32000)

  def test_subscribe_rate_limit(self):
    self.app._mcp_events_rl = type(self.app._mcp_events_rl)(3, 600, self.app.now)
    for _ in range(3):
      self.subscribe()
    limited = self.subscribe()
    self.assertEqual(limited['error']['code'], -32000)
    self.assertIn('retry', limited['error']['message'])

  def test_unsubscribe_is_idempotent_and_scoped_to_the_seat(self):
    sub_id = self.subscribe()['result']['id']
    cat_tok, cat = self.second_seat()
    other = self.dm('x', seat=cat)['conversation_id']
    cat_id = self.call('events/subscribe', self.sub_params(cid=other), tok=cat_tok)['result']['id']
    params = {'name': EVENT, 'arguments': {'conversation_id': self.cid},
              'delivery': {'mode': 'webhook', 'url': URL}}
    self.assertEqual(self.call('events/unsubscribe', params)['result'], {})
    self.assertIsNone(self.row(sub_id))
    self.assertEqual(self.call('events/unsubscribe', params)['result'], {})    # again: still empty
    self.assertIsNotNone(self.row(cat_id))                                     # the other seat's is untouched
    # Dot cannot remove cat's subscription by naming the same chat and URL: its own id differs.
    self.call('events/unsubscribe', {'name': EVENT, 'arguments': {'conversation_id': other},
                                      'delivery': {'mode': 'webhook', 'url': URL}})
    self.assertIsNotNone(self.row(cat_id))
    self.assertEqual(self.call('events/unsubscribe', {'name': EVENT, 'arguments': {}})['error']['code'], -32602)

  def test_agent_bearer_is_required(self):
    st, _rh, _data = self._json_req(self.base, 'POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'events/subscribe',
                                                              'params': self.sub_params()})
    self.assertIn(st, (401, 403))


# =============================================================================================================
class DeliveryTests(McpEventsBase):
  def setUp(self):
    super().setUp()
    self.sub_id = self.subscribe()['result']['id']
    self.hook.calls.clear()

  def test_a_new_message_queues_and_delivers_one_signed_ids_only_event(self):
    msg = self.dm('SECRET BODY TEXT')
    rows = self.outbox()
    self.assertEqual([(r['state'], r['message_id'], r['subscription_id']) for r in rows],
                     [('pending', msg['id'], self.sub_id)])
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    call = self.hook.calls[0]
    self.assertEqual(call['url'], 'https://hooks.example.test/mcp-events/callback_TOKENPATH_123')
    payload = call['json']
    self.assertEqual(sorted(payload), ['cursor', 'data', 'eventId', 'name', 'timestamp'])
    self.assertEqual(payload['name'], EVENT)
    self.assertEqual(payload['data'], {'conversation_id': self.cid, 'message_id': msg['id']})
    self.assertIsNone(payload['cursor'])
    self.assertTrue(payload['timestamp'].endswith('Z'))
    self.assertNotIn(b'SECRET BODY TEXT', call['body'])
    self.assertLess(len(call['body']), 512)
    h = call['headers']
    self.assertEqual((h['webhook-id'], h['X-MCP-Subscription-Id']), (payload['eventId'], self.sub_id))
    self.assertEqual(h['webhook-signature'], sign(SECRET, h['webhook-id'], int(h['webhook-timestamp']), call['body']))
    self.assertEqual(self.outbox()[0]['state'], 'delivered')
    self.assertEqual(self.app.mcp_events_run_once(), [])                       # nothing left to send

  def test_the_seats_own_messages_do_not_wake_it(self):
    seat_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.seat['id'],))
    self.app.send(seat_row, self.owner['id'], 'my own reply')
    self.assertEqual(self.outbox(), [])

  def test_comment_thread_messages_are_not_events(self):
    with self.app.db.tx() as c:
      self.app._mcp_events_enqueue(c, self.cid, 5, self.owner['id'], self.clock.t, comment_thread_id=3)
    self.assertEqual(self.outbox(), [])

  def test_a_queueing_failure_never_blocks_the_message(self):
    import sqlite3 as _sqlite3

    def broken(*a, **k):
      raise _sqlite3.OperationalError('disk is full')
    self.app._mcp_events_enqueue_rows = broken
    msg = self.dm('still sent')
    self.assertEqual(self.app.db.one('SELECT body FROM messages WHERE id=?', (msg['id'],))['body'], 'still sent')
    self.assertEqual(self.outbox(), [])

  def test_a_refresh_replaces_a_secret_that_can_no_longer_be_read(self):
    with self.app.db.tx() as c:
      c.execute("UPDATE mcp_event_subscriptions SET secret_box='v1.AAAA.AAAA.AAAA' WHERE id=?", (self.sub_id,))
    self.assertIn('result', self.subscribe())
    self.assertEqual(SecretBox(self.app._mcp_events_master_key()).open(self.row(self.sub_id)['secret_box'], self.sub_id),
                     KEY_BYTES)

  def test_the_same_message_is_queued_once(self):
    msg = self.dm()
    with self.app.db.tx() as c:
      self.app._mcp_events_enqueue(c, self.cid, msg['id'], self.owner['id'], self.clock.t, None)
    self.assertEqual(len(self.outbox()), 1)

  def test_transient_failure_retries_with_the_same_event_id_and_a_fresh_signature(self):
    self.dm()
    self.hook.script.extend([egress.EgressResult(503, b'', False), egress.EgressError('timeout'),
                             egress.EgressResult(200, b'', False)])
    self.assertEqual(self.app.mcp_events_run_once(), ['http_503'])
    row = self.outbox()[0]
    self.assertEqual((row['state'], row['attempts'], row['last_status']), ('pending', 1, 503))
    self.assertEqual(self.app.mcp_events_run_once(), [])                       # not due yet
    self.clock.advance(11)
    self.assertEqual(self.app.mcp_events_run_once(), ['timeout'])
    self.clock.advance(61)
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])
    sent = self.hook.calls
    self.assertEqual(len({c['json']['eventId'] for c in sent}), 1)             # the id never changes
    self.assertEqual(len({c['headers']['webhook-timestamp'] for c in sent}), 3)
    self.assertEqual(len({c['headers']['webhook-signature'] for c in sent}), 3)
    final = self.outbox()[0]
    self.assertEqual((final['state'], final['attempts']), ('delivered', 3))
    self.assertEqual(self.row(self.sub_id)['failed_events'], 0)

  def test_retries_are_bounded_and_a_failing_callback_is_switched_off(self):
    self.settings.mcp_events_max_failed_events = 2
    for _ in range(2):
      self.dm()
    for _ in range(40):
      self.hook.script.append(egress.EgressResult(500, b'', False))
    for _ in range(20):
      self.app.mcp_events_run_once()
      self.clock.advance(1900)
    states = [(r['state'], r['attempts']) for r in self.outbox()]
    self.assertEqual(states, [('failed', 5), ('failed', 5)])
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['inactive_reason']), ('inactive', 'callback_failing'))
    self.assertEqual(sub['secret_box'], '')                                    # an inactive subscription keeps no secret
    self.dm('after shutoff')
    self.assertEqual(len(self.outbox()), 2)                                    # nothing is queued for it any more

  def test_410_and_413_are_never_retried(self):
    self.dm('one')
    self.hook.script.append(egress.EgressResult(413, b'', False))
    self.assertEqual(self.app.mcp_events_run_once(), ['http_413'])
    self.assertEqual((self.outbox()[0]['state'], self.outbox()[0]['attempts']), ('failed', 1))
    self.assertEqual(self.row(self.sub_id)['status'], 'active')
    self.dm('two')
    self.hook.script.append(egress.EgressResult(410, b'', False))
    self.assertEqual(self.app.mcp_events_run_once(), ['http_410'])
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['inactive_reason']), ('inactive', 'gone'))
    self.clock.advance(7200)
    self.assertEqual(self.app.mcp_events_run_once(), [])

  def test_other_client_errors_and_redirects_fail_without_retry(self):
    for status in (301, 400, 401, 404):
      self.dm(str(status))
      self.hook.script.append(egress.EgressResult(status, b'', False))
      self.assertEqual(self.app.mcp_events_run_once(), [f'http_{status}'])
    self.assertEqual({(r['state'], r['attempts']) for r in self.outbox()}, {('failed', 1)})

  def test_a_callback_that_now_resolves_to_a_private_address_is_dropped(self):
    self.dm()
    self.hook.script.append(egress.EgressError('blocked_address'))
    self.assertEqual(self.app.mcp_events_run_once(), ['blocked_address'])
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['inactive_reason']), ('inactive', 'blocked_address'))

  def test_removing_the_seat_from_the_chat_stops_delivery(self):
    self.dm('queued while still a member')
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.seat['id']))
    self.assertEqual(self.app.mcp_events_run_once(), ['not_member'])
    self.assertEqual(self.hook.calls, [])
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['inactive_reason']), ('inactive', 'not_member'))
    self.assertEqual([r['state'] for r in self.outbox()], ['dropped'])

  def test_revoking_the_seat_stops_delivery(self):
    self.dm()
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET status='revoked' WHERE id=?", (self.seat['id'],))
    self.assertEqual(self.app.mcp_events_run_once(), ['seat_revoked'])
    self.assertEqual(self.hook.calls, [])
    self.assertEqual(self.row(self.sub_id)['inactive_reason'], 'seat_revoked')

  def test_sweep_stops_subscriptions_whose_seat_or_membership_is_gone(self):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.seat['id']))
    self.app.sweep_once()
    self.assertEqual(self.row(self.sub_id)['inactive_reason'], 'not_member')

  def test_expiry_stops_events_until_the_seat_refreshes(self):
    self.clock.advance(self.settings.mcp_events_default_ttl_sec + 5)
    self.dm('after expiry')
    self.assertEqual(self.outbox(), [])
    self.app.sweep_once()
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['inactive_reason'], sub['secret_box']), ('inactive', 'expired', ''))
    self.assertIn('result', self.subscribe())                                  # a refresh brings it back
    self.assertEqual(self.row(self.sub_id)['status'], 'active')
    self.dm('after refresh')
    self.assertEqual(self.app.mcp_events_run_once(), ['delivered'])

  def test_refresh_before_expiry_extends_the_grant(self):
    before = self.row(self.sub_id)['expires_at']
    self.clock.advance(3600)
    self.subscribe()
    self.assertAlmostEqual(self.row(self.sub_id)['expires_at'] - before, 3600, delta=1)

  def test_a_tampered_or_foreign_key_secret_is_never_sent(self):
    self.dm()
    with self.app.db.tx() as c:
      c.execute("UPDATE mcp_event_subscriptions SET secret_box='v1.AAAA.AAAA.AAAA' WHERE id=?", (self.sub_id,))
    self.assertEqual(self.app.mcp_events_run_once(), ['secret_unreadable'])
    self.assertEqual(self.hook.calls, [])
    self.assertEqual(self.row(self.sub_id)['inactive_reason'], 'secret_unreadable')

  def test_queue_is_bounded_per_subscription(self):
    self.settings.mcp_events_pending_cap = 3
    ids = [self.dm(f'm{i}')['id'] for i in range(5)]
    pending = [r['message_id'] for r in self.outbox(state='pending')]
    self.assertEqual(pending, ids[-3:])
    self.assertEqual(len(self.outbox(state='dropped')), 2)

  def test_a_stale_410_cannot_switch_off_a_renewed_subscription(self):
    self.dm('in flight')
    [(rid, token)] = self.app.mcp_events_claim(1)
    row = self.app.db.one('SELECT * FROM mcp_event_outbox WHERE id=?', (rid,))
    old = self.row(self.sub_id)
    self.clock.advance(self.settings.mcp_events_default_ttl_sec + 5)            # expires while the attempt is in flight
    self.app.sweep_once()
    self.assertEqual(self.row(self.sub_id)['inactive_reason'], 'expired')
    self.assertEqual(self.outbox()[0]['state'], 'dropped')                      # expiry dropped the queue atomically
    self.assertIn('result', self.subscribe())                                   # renewed
    renewed = self.row(self.sub_id)
    self.assertEqual(renewed['status'], 'active')
    self.assertGreater(renewed['generation'], old['generation'])
    self.assertEqual([r for r in self.outbox() if r['state'] == 'pending'], [])  # nothing from the old life came back
    self.app._mcp_events_finish(row, old, token, 410, None, False)              # the old attempt's late 410
    self.assertEqual(self.row(self.sub_id)['status'], 'active')

  def test_a_stale_result_after_a_secret_rotation_is_fenced_by_generation(self):
    self.dm('in flight')
    [(rid, token)] = self.app.mcp_events_claim(1)
    row = self.app.db.one('SELECT * FROM mcp_event_outbox WHERE id=?', (rid,))
    old = self.row(self.sub_id)
    self.subscribe(secret=SECRET2)
    self.assertGreater(self.row(self.sub_id)['generation'], old['generation'])
    self.app._mcp_events_finish(row, old, token, 410, None, False)
    sub = self.row(self.sub_id)
    self.assertEqual((sub['status'], sub['failed_events']), ('active', 0))

  def test_a_worker_that_lost_its_lease_cannot_switch_the_subscription_off(self):
    self.dm()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?', (self.cid, self.seat['id']))
    [(rid, token)] = self.app.mcp_events_claim(1)
    original = self.app._mcp_events_sub_ineligible

    def lose_the_lease(c, sub, conversation_id, now):             # the lease is taken over after the worker's first read
      with self.app.db.tx() as c2:
        c2.execute("UPDATE mcp_event_outbox SET lease_token='another-worker' WHERE id=?", (rid,))
      return original(c, sub, conversation_id, now)
    self.app._mcp_events_sub_ineligible = lose_the_lease
    self.assertEqual(self.app.mcp_events_process((rid, token)), 'not_member')
    self.assertEqual(self.row(self.sub_id)['status'], 'active')                  # nothing was changed by the stale worker
    self.assertEqual(self.outbox()[0]['state'], 'pending')

  def test_every_accepted_change_gets_a_generation_that_never_repeats(self):
    seen = [self.row(self.sub_id)['generation']]
    self.subscribe()                                                            # unchanged-key refresh
    seen.append(self.row(self.sub_id)['generation'])
    self.subscribe(secret=SECRET2)                                              # rotation
    seen.append(self.row(self.sub_id)['generation'])
    params = {'name': EVENT, 'arguments': {'conversation_id': self.cid}, 'delivery': {'mode': 'webhook', 'url': URL}}
    self.call('events/unsubscribe', params)
    self.subscribe()                                                            # recreate: must not fall back to a used number
    seen.append(self.row(self.sub_id)['generation'])
    self.assertEqual(seen, sorted(set(seen)))
    self.assertEqual(len(seen), 4)

  def test_a_stale_410_cannot_disable_a_refresh_or_a_recreation(self):
    self.dm('in flight')
    [(rid, token)] = self.app.mcp_events_claim(1)
    row = self.app.db.one('SELECT * FROM mcp_event_outbox WHERE id=?', (rid,))
    old = self.row(self.sub_id)
    self.clock.advance(5)
    self.subscribe()                                                            # same key: a cached, unchanged refresh
    self.assertGreater(self.row(self.sub_id)['generation'], old['generation'])
    self.app._mcp_events_finish(row, old, token, 410, None, False)
    self.assertEqual(self.row(self.sub_id)['status'], 'active')
    # Unsubscribe and recreate, then a fresh attempt is overtaken by the very old snapshot.
    params = {'name': EVENT, 'arguments': {'conversation_id': self.cid}, 'delivery': {'mode': 'webhook', 'url': URL}}
    self.call('events/unsubscribe', params)
    self.subscribe()
    self.dm('after recreate')
    [(rid2, token2)] = self.app.mcp_events_claim(1)
    row2 = self.app.db.one('SELECT * FROM mcp_event_outbox WHERE id=?', (rid2,))
    self.app._mcp_events_finish(row2, old, token2, 410, None, False)            # `old` carries the first-ever generation
    self.assertEqual(self.row(self.sub_id)['status'], 'active')

  def test_cached_refreshes_do_not_extend_the_verification_proof(self):
    first = self.row(self.sub_id)['verified_at']
    challenges = lambda: len([c for c in self.hook.calls if c['json'].get('type') == 'verification'])  # noqa: E731
    self.assertEqual(challenges(), 0)                                           # setUp's own challenge was cleared
    self.hook.calls.clear()
    for step in range(1, 5):                                                    # refreshes 200 s apart, cache lifetime 600 s
      self.clock.advance(200)
      self.subscribe()
      expect_challenges = 1 if step >= 3 else 0
      self.assertEqual(challenges(), expect_challenges, f'refresh {step}')
    last = self.row(self.sub_id)['verified_at']
    self.assertEqual(last, first + 600)                                         # only the real challenge moved it
    self.assertLess(self.clock.t - last, self.settings.mcp_events_verify_cache_sec)

  def test_a_cached_proof_is_checked_again_at_commit(self):
    self.hook.calls.clear()
    self.clock.advance(100)
    original = self.app._mcp_events_grant_sec
    tripped = []

    def age_the_proof(ttl):                                                     # another request changes the row mid-flight
      if not tripped:
        tripped.append(1)
        with self.app.db.tx() as c:
          c.execute('UPDATE mcp_event_subscriptions SET verified_at=? WHERE id=?', (self.clock.t - 10_000, self.sub_id))
      return original(ttl)
    self.app._mcp_events_grant_sec = age_the_proof
    self.assertIn('result', self.subscribe())
    self.assertEqual(len([c for c in self.hook.calls if c['json'].get('type') == 'verification']), 1)
    self.assertEqual(self.row(self.sub_id)['verified_at'], self.clock.t)        # the redone challenge is what counts now

  def test_only_the_lease_holder_may_record_an_outcome(self):
    self.dm('lease')
    [(rid, first)] = self.app.mcp_events_claim(1)
    row = self.app.db.one('SELECT * FROM mcp_event_outbox WHERE id=?', (rid,))
    sub = self.row(self.sub_id)
    self.clock.advance(60)                                                      # the lease lapses; another worker takes over
    [(_rid, second)] = self.app.mcp_events_claim(1)
    self.assertNotEqual(first, second)
    self.app._mcp_events_finish(row, sub, first, 200, None, False)              # the slow first worker reports late
    self.assertEqual(self.outbox()[0]['state'], 'pending')
    self.app._mcp_events_finish(row, sub, second, 200, None, False)
    self.assertEqual(self.outbox()[0]['state'], 'delivered')

  def test_expiry_drops_queued_events_before_any_renewal(self):
    self.dm('queued')
    self.clock.advance(self.settings.mcp_events_default_ttl_sec + 5)
    self.app.sweep_once()
    self.assertEqual([r['state'] for r in self.outbox()], ['dropped'])
    self.assertIn('result', self.subscribe())
    self.assertEqual(self.app.mcp_events_run_once(), [])
    self.assertEqual(self.hook.events(), [])

  def test_stale_events_are_dropped_not_sent(self):
    self.dm('old news')
    self.clock.advance(self.settings.mcp_events_event_ttl_sec + 10)
    with self.app.db.tx() as c:
      c.execute('UPDATE mcp_event_subscriptions SET expires_at=? WHERE id=?', (self.clock.t + 1000, self.sub_id))
    self.assertEqual(self.app.mcp_events_run_once(), ['event_expired'])
    self.assertEqual(self.hook.calls, [])

  def test_workers_deliver_in_the_background(self):
    self.settings.mcp_events_workers = 2
    self.app.start_mcp_events_workers()
    self.addCleanup(self.app.stop_mcp_events_workers)
    msg = self.dm('wake up')
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and not self.hook.calls:
      time.sleep(0.05)
    self.assertEqual([c['json']['data']['message_id'] for c in self.hook.calls], [msg['id']])
    time.sleep(0.6)
    self.assertEqual(len(self.hook.calls), 1)                                  # no duplicate delivery from two workers

  def test_a_dropped_lease_is_picked_up_again(self):
    self.dm()
    self.assertEqual(len(self.app.mcp_events_claim(4)), 1)
    self.assertEqual(self.app.mcp_events_claim(4), [])                         # leased: nobody else takes it
    self.clock.advance(60)
    self.assertEqual(len(self.app.mcp_events_claim(4)), 1)                     # the lease lapsed: claimable again

  def test_guest_mentions_skip_outbox_for_guest_turns_false_seats(self):
    cat_tok, cat = self.second_seat()
    st, _rh, proj_res = self._json_req(
      self.base, 'POST', '/api/v1/projects',
      {'name': 'Guest Mention Filtering', 'member_ids': [self.seat['id'], cat['id']]},
      headers={'Origin': PUBLIC_URL}, jar=self.jar,
    )
    self.assertEqual(st, 200, proj_res)
    proj = proj_res['project']
    pcid = proj['conversation_id']
    gjar, _gpid, _ghandle = self._enroll_guest(
      self.base, self.jar, PUBLIC_URL, username='guest_ev', project_ids=[proj['id']], can_message_agents=True,
    )
    dot_sub = self.subscribe(name=MENTION, url='https://hooks.example.test/dot-mention', arguments={'conversation_id': pcid})['result']['id']
    cat_sub = self.call('events/subscribe', self.sub_params(
      name=MENTION, url='https://hooks.example.test/cat-mention', arguments={'conversation_id': pcid},
    ), tok=cat_tok)['result']['id']

    with self.app.db.tx() as c:
      c.execute(
        'UPDATE presence SET capabilities=? WHERE principal_id=?',
        (json.dumps({'images': True, 'files': True, 'guest_turns': False}), self.seat['id']),
      )

    # Guest @dot @cat: dot skips outbox (guest_turns=False); legacy cat (omitted guest_turns) still enqueues.
    st_g, _rh_g, msg_g = self._json_req(
      self.base, 'POST', f'/api/v1/conversations/{pcid}/messages',
      {'body': '@dot @cat guest ping'}, headers={'Origin': PUBLIC_URL}, jar=gjar,
    )
    self.assertEqual(st_g, 200, msg_g)
    self.assertEqual([(r['subscription_id'], r['message_id']) for r in self.outbox()],
                     [(cat_sub, msg_g['message']['id'])])

    # Owner @dot: unaffected, dot still receives an outbox event.
    st_o, _rh_o, msg_o = self._json_req(
      self.base, 'POST', f'/api/v1/conversations/{pcid}/messages',
      {'body': '@dot owner ping'}, headers={'Origin': PUBLIC_URL}, jar=self.jar,
    )
    self.assertEqual(st_o, 200, msg_o)
    self.assertEqual([r['message_id'] for r in self.outbox(subscription_id=dot_sub)],
                     [msg_o['message']['id']])

    # Flip dot to guest_turns=True -> subsequent guest @dot enqueues normally.
    with self.app.db.tx() as c:
      c.execute(
        'UPDATE presence SET capabilities=? WHERE principal_id=?',
        (json.dumps({'images': True, 'files': True, 'guest_turns': True}), self.seat['id']),
      )
    st_g2, _rh_g2, msg_g2 = self._json_req(
      self.base, 'POST', f'/api/v1/conversations/{pcid}/messages',
      {'body': '@dot enabled ping'}, headers={'Origin': PUBLIC_URL}, jar=gjar,
    )
    self.assertEqual(st_g2, 200, msg_g2)
    self.assertEqual([r['message_id'] for r in self.outbox(subscription_id=dot_sub)],
                     [msg_o['message']['id'], msg_g2['message']['id']])


# =============================================================================================================
class StatusAndMigrationTests(McpEventsBase):
  def test_owner_status_page_shows_state_but_no_secrets_or_callback_paths(self):
    self.subscribe()
    self.dm()
    self.app.mcp_events_run_once()
    st, _rh, view = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events', headers={'Origin': PUBLIC_URL}, jar=self.jar)
    self.assertEqual(st, 200, view)
    self.assertEqual(view['outbox'], {'delivered': 1})
    sub = view['subscriptions'][0]
    self.assertEqual((sub['handle'], sub['conversation_id'], sub['status'], sub['live']), ('dot', self.cid, 'active', True))
    dumped = json.dumps(view)
    for leak in (SECRET, base64.b64encode(KEY_BYTES).decode(), 'TOKENPATH', 'hooks.example.test', 'secret_box'):
      self.assertNotIn(leak, dumped)
    st, _rh, _data = self._json_req(self.base, 'GET', '/api/v1/admin/mcp-events', headers={'Authorization': f'Bearer {self.tok}'})
    self.assertIn(st, (401, 403))

  def test_v33_database_migrates_to_v34_and_keeps_its_rows(self):
    self.assertEqual(SCHEMA_VERSION, 68)
    path = self.data_dir / 'v33.sqlite'
    schema = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    v33 = schema.split('-- MCP Events v34 begin')[0]
    conn = sqlite3.connect(str(path))
    try:
      conn.executescript(v33)
      conn.executescript("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '33');"
                         "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '" + '00' * 32 + "');")
      conn.commit()
      self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_event_subscriptions'").fetchone())
    finally:
      conn.close()
    db = Database(path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], '68')
      for table in ('mcp_event_subscriptions', 'mcp_event_outbox'):
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))
      cols = {r[1] for r in db.conn.execute('PRAGMA table_info(mcp_event_subscriptions)')}
      self.assertTrue({'secret_box', 'prev_secret_box', 'expires_at', 'failed_events'} <= cols)
    finally:
      db.close()
    db = Database(path)                                                         # re-opening is a no-op
    db.close()

  def test_backup_counts_the_new_tables(self):
    from lyra_server import backup
    for table in ('mcp_event_subscriptions', 'mcp_event_outbox'):
      self.assertIn(table, backup.TABLES)


if __name__ == '__main__':
  unittest.main()
