"""Commit 1 tests for Task #465 Step 2: connection rules, TLS pinning, markers, schema 71 & downgrade, setup test."""

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from lyra_server import backup, config, db, egress, external_store, webdav
from lyra_server.core import Lyra
from lyra_server.events import ApiError
from lyra_server.web import LyraHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from schema_fixtures import as_v70, as_v71
from test_server import Client
from webdav_stub import StandInWebDav, make_self_signed_cert


ROOT = Path(__file__).resolve().parents[2]


def _v4(hex_int):
  return str(ipaddress.IPv4Address(hex_int))


def _block_hashes(data, block_bytes):
  out = bytearray()
  for off in range(0, len(data), block_bytes):
    out.extend(hashlib.sha256(data[off:off + block_bytes]).digest())
  return bytes(out)


def _wait_test(app, tid, timeout=10.0):
  deadline = time.monotonic() + timeout
  while time.monotonic() < deadline:
    t = app.get_external_store_test(tid)['test']
    if t['state'] != 'running':
      return t
    time.sleep(0.02)
  raise AssertionError(f'setup test {tid} did not settle in {timeout}s')


# =============================================================================
# 1. Address rules, DNS rebinding, self-connect, protocol guards, TLS pinning
# =============================================================================

class ConnectionRulesTests(unittest.TestCase):
  def test_42_plus_addresses_and_metadata_ranges(self):
    """Spec section 3.1: every allowed public/private/loopback range and every blocked/metadata range."""
    allowed_private = [
      _v4(0x0A000001),        # RFC1918 /8
      _v4(0x0AFFFFFF),
      _v4(0xAC100001),        # RFC1918 /12 start
      _v4(0xAC1FFFFE),        # RFC1918 /12 end
      _v4(0xC0A80001),        # RFC1918 /16 start
      _v4(0xC0A8FEFE),        # RFC1918 /16 end
      _v4(0x64400001),        # Tailscale CGNAT start
      _v4(0x64451234),        # Tailscale CGNAT mid
      _v4(0x647FFFFE),        # Tailscale CGNAT end
      'fd7a:115c:a1e0::1',    # Tailscale IPv6
      'fd7a:115c:a1e0:ab12::42',
    ]
    allowed_public = [
      _v4(0x01010101),        # Cloudflare
      _v4(0x08080808),        # Google DNS
      _v4(0x5DB8D822),        # example.com range
      '2606:4700:4700::1111',
      '2001:4860:4860::8888',
    ]
    refused = [
      # Reserved inside CGNAT / Tailscale
      _v4(0x64640000),
      _v4(0x64640001),
      _v4(0x646400FF),
      _v4(0x64646400),
      _v4(0x64646464),        # MagicDNS / Alibaba metadata
      _v4(0x646464FF),
      _v4(0x64735C01),        # Tailscale / ChromeOS reserved /23
      _v4(0x64735DFE),
      # Azure WireServer + AWS/GCP link-local metadata
      _v4(0xA83F8110),        # 168.63.129.16
      _v4(0xA9FEA9FE),        # 169.254.169.254
      _v4(0xA9FE0001),
      # Loopback (without matching loopback_port)
      _v4(0x7F000001),
      _v4(0x7F000002),
      '::1',
      # Unspecified, multicast, broadcast, documentation, benchmarking
      _v4(0x00000000),
      _v4(0xE0000001),
      _v4(0xFFFFFFFF),
      _v4(0xC0000201),
      _v4(0xC6120001),
      # Tailscale reserved IPv6 (DNS & 4via6 embedding arbitrary IPv4)
      'fd7a:115c:a1e0::53',
      'fd7a:115c:a1e0:b1a::1',
      'fd7a:115c:a1e0:b1a::a9fe:a9fe',
      # Non-Tailscale ULA including Oracle, Scaleway and Akamai cloud metadata
      'fd00:c1::a9fe:a9fe',
      'fd00:42::42',
      'fd00:a9fe:a9fe::1',
      'fc00::1',
      'fd12:3456:789a::1',
      # Link-local, NAT64, 6to4, Teredo, IPv4-mapped IPv6, IPv4-compatible
      'fe80::1',
      'fe80::1%en0',
      '64:ff9b::1',
      '64:ff9b:1::a9fe:a9fe',
      '2002:a9fe:a9fe::1',
      '2001:0000:4136:e378::1',
      '::ffff:' + _v4(0x0A000001),
      '::ffff:' + _v4(0x7F000001),
      '::ffff:' + _v4(0x01010101),
      '::',
    ]
    self.assertGreaterEqual(len(allowed_private) + len(allowed_public) + len(refused), 42)
    for ip in allowed_private:
      self.assertEqual(webdav.classify_address(ip), 'private', ip)
    for ip in allowed_public:
      self.assertEqual(webdav.classify_address(ip), 'public', ip)
    for ip in refused:
      self.assertIsNone(webdav.classify_address(ip), ip)

    # Loopback allowed ONLY via configured port and NEVER on Lyra's own port.
    lb = _v4(0x7F000001)
    self.assertEqual(webdav.classify_address(lb, loopback_port=5244, port=5244, lyra_port=8443), 'loopback')
    self.assertEqual(webdav.classify_address('::1', loopback_port=5244, port=5244, lyra_port=8443), 'loopback')
    self.assertIsNone(webdav.classify_address(lb, loopback_port=5244, port=5245, lyra_port=8443))
    self.assertIsNone(webdav.classify_address(lb, loopback_port=8443, port=8443, lyra_port=8443))
    self.assertIsNone(webdav.classify_address(lb, loopback_port=0, port=5244, lyra_port=8443))

    # Tailscale helper matches CGNAT + Tailscale IPv6 only, excluding reserved subranges.
    self.assertTrue(webdav.is_tailscale_address(_v4(0x64450001)))
    self.assertTrue(webdav.is_tailscale_address('fd7a:115c:a1e0::1'))
    self.assertFalse(webdav.is_tailscale_address(_v4(0x64646464)))
    self.assertFalse(webdav.is_tailscale_address('fd7a:115c:a1e0::53'))
    self.assertFalse(webdav.is_tailscale_address('fd7a:115c:a1e0:b1a::1'))
    self.assertFalse(webdav.is_tailscale_address(_v4(0xC0A80001)))

  def test_url_parsing_and_trailing_slash(self):
    u = webdav.parse_store_url('https://nas.example:5006/dav/lyra')
    self.assertEqual((u.scheme, u.host, u.port, u.path, u.canonical),
                     ('https', 'nas.example', 5006, '/dav/lyra/', 'https://nas.example:5006/dav/lyra/'))
    self.assertEqual(webdav.parse_store_url('https://nas.example').path, '/')
    for bad in (
      'ftp://nas.example/dav/',
      'https://user:pass@nas.example/dav/',
      'https://nas.example/dav/?a=1',
      'https://nas.example/dav/#frag',
      'https://nas.example/dav/../etc/',
      'https://nas.example/dav/ with space/',
      '',
    ):
      with self.assertRaises(webdav.WebDavError, msg=bad):
        webdav.parse_store_url(bad)

  def test_mixed_dns_rebinding_and_webhooks_unchanged(self):
    priv_ip = _v4(0xC0A8000A)
    priv_ip2 = _v4(0xC0A8000B)
    pub_ip = _v4(0x01010101)

    def mixed_resolver(_host, port, *_a, **_kw):
      return [
        (socket.AF_INET, socket.SOCK_STREAM, 0, '', (priv_ip, port)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, '', (pub_ip, port)),
      ]

    with self.assertRaises(webdav.WebDavError) as ctx:
      webdav.resolve_store('nas.example', 443, scheme='https', resolver=mixed_resolver)
    self.assertEqual(ctx.exception.reason, 'network')
    self.assertTrue(ctx.exception.mixed)
    self.assertIn('Try the IP address instead of the name.', ctx.exception.message)

    # Public plain http is refused.
    def pub_resolver(_host, port, *_a, **_kw):
      return [(socket.AF_INET, socket.SOCK_STREAM, 0, '', (pub_ip, port))]

    with self.assertRaises(webdav.WebDavError) as ctx:
      webdav.resolve_store('nas.example', 80, scheme='http', resolver=pub_resolver)
    self.assertEqual(ctx.exception.reason, 'network')

    # Rebinding between private and public stops with 'network'.
    def priv_resolver(_host, port, *_a, **_kw):
      return [(socket.AF_INET, socket.SOCK_STREAM, 0, '', (priv_ip, port))]

    self.assertEqual(webdav.resolve_store('nas.example', 443, scheme='https', expected_network='private', resolver=priv_resolver),
                     ('private', [priv_ip]))
    with self.assertRaises(webdav.WebDavError) as ctx:
      webdav.resolve_store('nas.example', 443, scheme='https', expected_network='private', resolver=pub_resolver)
    self.assertEqual(ctx.exception.reason, 'network')

    # Plain http confirmed IP change stops with 'network'.
    def priv2_resolver(_host, port, *_a, **_kw):
      return [(socket.AF_INET, socket.SOCK_STREAM, 0, '', (priv_ip2, port))]

    with self.assertRaises(webdav.WebDavError) as ctx:
      webdav.resolve_store('nas.example', 80, scheme='http', expected_network='private',
                           confirmed_address=priv_ip, resolver=priv2_resolver)
    self.assertEqual(ctx.exception.reason, 'network')

    # Webhooks (egress.resolve_public) STILL refuse private addresses!
    with self.assertRaises(egress.EgressError) as ctx:
      egress.resolve_public('nas.example', 443, resolver=priv_resolver)
    self.assertEqual(ctx.exception.reason, 'blocked_address')

  def test_self_connection_detected_before_sending_anything(self):
    """Connecting to this machine's own IP without loopback_port allowance closes immediately before sending HTTP."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('127.0.0.1', 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    received = []
    def accept_once():
      try:
        conn, _ = srv.accept()
        conn.settimeout(0.5)
        try:
          received.append(conn.recv(4096))
        except OSError:
          received.append(b'')
        conn.close()
      except OSError:
        pass
    t = threading.Thread(target=accept_once, daemon=True)
    t.start()
    try:
      # Pretend the resolved IP is classified as 'private' (like the host's own LAN IP).
      with mock.patch.object(webdav, 'classify_address', return_value='private'):
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.open_request('GET', 'http', '127.0.0.1', port, '/', username='u', password='secret')
      self.assertEqual(ctx.exception.reason, 'blocked_address')
      t.join(timeout=2)
      self.assertEqual(received, [b''])
    finally:
      srv.close()

  def test_redirects_content_encoding_range_digest_and_tls_pin_before_password(self):
    with tempfile.TemporaryDirectory() as td:
      dav = StandInWebDav(Path(td) / 'dav', username='lyra', password='top-secret-password')
      try:
        (Path(td) / 'dav' / 'sample.bin').write_bytes(b'0123456789abcdef')
        kw = dict(loopback_port=dav.port, lyra_port=8443, expected_network='loopback')

        # Redirect refused on EVERY WebDAV method; password never goes to redirected host.
        for method in ('MKCOL', 'PUT', 'GET', 'DELETE'):
          dav.clear_requests()
          dav.redirect_methods = {method}
          with self.assertRaises(webdav.WebDavError) as ctx:
            webdav.request(method, 'http', '127.0.0.1', dav.port, '/sample.bin',
                           username='lyra', password='top-secret-password', body=b'x' if method == 'PUT' else None, **kw)
          self.assertEqual(ctx.exception.reason, 'redirect', method)
          self.assertEqual(len(dav.requests), 1)
        dav.redirect_methods = set()

        # Content-Encoding refused.
        dav.content_encoding = 'gzip'
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.request('GET', 'http', '127.0.0.1', dav.port, '/sample.bin',
                         username='lyra', password='top-secret-password', **kw)
        self.assertEqual(ctx.exception.reason, 'content_encoding')
        dav.content_encoding = ''

        # 200 instead of 206 on Range GET refused.
        dav.status_200_on_range = True
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.request('GET', 'http', '127.0.0.1', dav.port, '/sample.bin',
                         username='lyra', password='top-secret-password', byte_range=(2, 5), **kw)
        self.assertEqual(ctx.exception.reason, 'range_ignored')
        dav.status_200_on_range = False

        # Wrong Content-Range refused.
        dav.wrong_content_range = True
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.request('GET', 'http', '127.0.0.1', dav.port, '/sample.bin',
                         username='lyra', password='top-secret-password', byte_range=(2, 5), **kw)
        self.assertEqual(ctx.exception.reason, 'bad_content_range')
        dav.wrong_content_range = False

        # Digest-only 401 refused with clear reason.
        dav.digest_only = True
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.request('GET', 'http', '127.0.0.1', dav.port, '/sample.bin',
                         username='lyra', password='top-secret-password', **kw)
        self.assertEqual(ctx.exception.reason, 'digest_auth')
        dav.digest_only = False
      finally:
        dav.close()

      # TLS self-signed cert: probe -> pin works -> cert changes -> rejected BEFORE password is sent!
      c1, k1, sha1 = make_self_signed_cert(Path(td) / 'certs', cn='nas.local', ip_san='127.0.0.1')
      c2, k2, sha2 = make_self_signed_cert(Path(td) / 'certs', cn='nas.local', ip_san='127.0.0.1')
      self.assertNotEqual(sha1, sha2)
      tls_dav = StandInWebDav(Path(td) / 'tlsdav', username='lyra', password='pw', tls_cert=c1, tls_key=k1)
      try:
        (Path(td) / 'tlsdav' / 'hello.txt').write_bytes(b'hi')
        kw = dict(loopback_port=tls_dav.port, lyra_port=8443, expected_network='loopback')

        # Without pinning, unknown issuer raises cert_unknown_issuer when allow_untrusted_probe=True,
        # and sends ZERO HTTP requests/passwords.
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.open_connection('https', '127.0.0.1', tls_dav.port, allow_untrusted_probe=True, **kw)
        self.assertEqual(ctx.exception.reason, 'cert_unknown_issuer')
        self.assertEqual(ctx.exception.cert_sha256, sha1)
        self.assertEqual(tls_dav.requests, [])

        # With pin = sha1, GET succeeds.
        resp = webdav.request('GET', 'https', '127.0.0.1', tls_dav.port, '/hello.txt',
                              username='lyra', password='pw', cert_sha256=sha1, **kw)
        self.assertEqual((resp.status, resp.body), (200, b'hi'))
        self.assertEqual(len(tls_dav.requests), 1)

        # Swap server cert to c2: pinned connection MUST abort before sending Authorization!
        tls_dav.clear_requests()
        tls_dav.set_cert(c2, k2)
        with self.assertRaises(webdav.WebDavError) as ctx:
          webdav.request('GET', 'https', '127.0.0.1', tls_dav.port, '/hello.txt',
                         username='lyra', password='pw', cert_sha256=sha1, **kw)
        self.assertEqual(ctx.exception.reason, 'certificate')
        self.assertEqual(ctx.exception.cert_sha256, sha2)
        self.assertEqual(tls_dav.requests, [])
      finally:
        tls_dav.close()


# =============================================================================
# 2. Marker validation, HMAC object names, sealing key & setup test API
# =============================================================================

class SetupTestAndSecurityTests(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.data = Path(self.tmp.name) / 'data'
    self.dav_dir = Path(self.tmp.name) / 'dav'
    self.dav = StandInWebDav(self.dav_dir, username='lyra', password='pw1')
    self.settings = config.Settings(
      bind='127.0.0.1', port=0, data_dir=str(self.data),
      external_store_loopback_port=self.dav.port,
    )
    self.app = Lyra(self.settings)
    self.app.init_admin('owner', 'owner-password-1', display_name='Owner')
    self.app._ext_part_bytes = 256 * 1024
    self.app._ext_block_bytes = 64 * 1024
    self.app.start()
    self.srv = LyraHTTPServer(self.app)
    self.port = self.srv.server_address[1]
    self.settings.port = self.port
    self.srv_thread = threading.Thread(target=self.srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    self.srv_thread.start()
    self.base = f'http://127.0.0.1:{self.port}'
    self.owner = Client(self.base)
    self.assertEqual(self.owner.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': 'owner-password-1'})[0], 200)
    self.base_url = f'http://127.0.0.1:{self.dav.port}/lyra/'

  def tearDown(self):
    self.srv.shutdown()
    self.srv.server_close()
    self.srv_thread.join(timeout=2)
    self.app.stop()
    self.dav.close()
    self.tmp.cleanup()

  def _run_setup_ok(self, url=None, username='lyra', password='pw1', extra=None):
    payload = {'url': url or self.base_url, 'username': username, 'password': password}
    if extra:
      payload.update(extra)
    st, res = self.owner.call('POST', '/api/v1/admin/external-store/test', payload)
    self.assertEqual(st, 202, res)
    return _wait_test(self.app, res['test_id'])

  def test_marker_five_broken_and_hmac_names(self):
    fid = 'a' * 64
    wid = 'b' * 32
    raw = external_store.build_marker(fid, wid, part_bytes=external_store.PART_BYTES)
    parsed = external_store.parse_marker(raw)
    self.assertEqual(parsed, {'format': 1, 'folder_id': fid, 'part_bytes': external_store.PART_BYTES, 'writer': wid})

    broken = [
      b'',                                                                     # empty
      b'{not json',                                                            # truncated/invalid JSON
      b'x' * (external_store.MARKER_MAX_BYTES + 1),                            # over 4 KB
      json.dumps({'format': 2, 'folder_id': fid, 'part_bytes': external_store.PART_BYTES, 'writer': wid}).encode(),  # bad format
      json.dumps({'format': 1, 'folder_id': fid, 'part_bytes': external_store.PART_BYTES, 'writer': wid, 'extra': 1}).encode(),  # extra field
      json.dumps({'format': 1, 'folder_id': 'short', 'part_bytes': external_store.PART_BYTES, 'writer': wid}).encode(),  # bad folder_id
      json.dumps({'format': 1, 'folder_id': fid, 'part_bytes': 123, 'writer': wid}).encode(),  # non-multiple part_bytes
    ]
    for sample in broken:
      with self.assertRaises(external_store.MarkerError):
        external_store.parse_marker(sample)

    sha = hashlib.sha256(b'abc').hexdigest()
    o1 = external_store.object_name(fid, sha)
    o2 = external_store.object_name('c' * 64, sha)
    self.assertEqual(len(o1), 64)
    self.assertNotEqual(o1, sha)
    self.assertNotEqual(o1, o2)

  def test_owner_only_routes_forbid_consul_agent_and_guest(self):
    # Create an agent and promote to consul (ADMIN role), verify 403 owner_only on EVERY external-store endpoint.
    st, inv = self.owner.call('POST', '/api/v1/admin/invites', {'display_name': 'ConsulBot', 'handle': 'consulbot'})
    self.assertEqual(st, 200, inv)
    agent_client = Client(self.base, origin=None)
    st, j = agent_client.call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'ck-consulbot-0123456789abcdef',
      'handle': 'consulbot', 'host': 'testhost', 'provider': 'test', 'runtime': 'echo',
    })
    self.assertEqual(st, 200, j)
    agent_client.token = j['token']
    pid = j['principal']['id']
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (pid,))
    for method, path, body in (
      ('GET', '/api/v1/admin/external-store', None),
      ('POST', '/api/v1/admin/external-store/test', {'url': self.base_url, 'username': 'u', 'password': 'p'}),
      ('GET', '/api/v1/admin/external-store/test/' + '0' * 32, None),
      ('POST', '/api/v1/admin/external-store/test/' + '0' * 32, {'accept': True}),
      ('PATCH', '/api/v1/admin/external-store', {'cache_bytes': 1024}),
      ('POST', '/api/v1/admin/external-store/pause', {}),
      ('DELETE', '/api/v1/admin/external-store', None),
    ):
      st, res = agent_client.call(method, path, body)
      self.assertEqual(st, 403, (method, path, res))
    # Even if a browser user with role='admin' had principal.kind != 'owner', _require_owner rejects with 403 owner_only.
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET kind='agent' WHERE id=(SELECT principal_id FROM users WHERE username='owner')")
    try:
      st, res = self.owner.call('GET', '/api/v1/admin/external-store')
      self.assertEqual((st, res.get('error')), (403, 'owner_only'))
    finally:
      with self.app.db.tx() as c:
        c.execute("UPDATE principals SET kind='owner' WHERE id=(SELECT principal_id FROM users WHERE username='owner')")

  def test_setup_test_happy_path_patch_password_binding_and_key_rules(self):
    # Off by default.
    st, view = self.owner.call('GET', '/api/v1/admin/external-store')
    self.assertEqual((st, view['configured'], view['status']), (200, False, 'off'))

    res = self._run_setup_ok()
    self.assertEqual(res['state'], 'passed', res)
    self.assertTrue(all(s['status'] == 'done' for s in res['steps']))
    self.assertGreater(res['speed_up_bps'], 0)
    self.assertGreater(res['speed_down_bps'], 0)

    # Marker written, test folder cleaned up, password NEVER returned in GET view.
    marker_file = self.dav_dir / 'lyra' / external_store.MARKER_NAME
    self.assertTrue(marker_file.is_file())
    self.assertEqual([p.name for p in (self.dav_dir / 'lyra').iterdir()], [external_store.MARKER_NAME])
    st, view = self.owner.call('GET', '/api/v1/admin/external-store')
    self.assertEqual((st, view['configured'], view['status']), (200, True, 'connected'))
    self.assertTrue(view['store']['password_saved'])
    self.assertNotIn('pw1', json.dumps(view))
    self.assertEqual(view['test_log'][-1]['host'], '127.0.0.1')
    self.assertEqual(view['test_log'][-1]['port'], self.dav.port)

    # PATCH updates move_over_bytes and cache_bytes without a test; rejects other fields.
    st, patched = self.owner.call('PATCH', '/api/v1/admin/external-store', {'move_over_bytes': 20_000_000, 'cache_bytes': 100_000_000})
    self.assertEqual((st, patched['store']['move_over_bytes'], patched['store']['cache_bytes']), (200, 20_000_000, 100_000_000))
    st, bad = self.owner.call('PATCH', '/api/v1/admin/external-store', {'host': 'other.example'})
    self.assertEqual(st, 422)

    # Re-test with empty password works if bound fields unchanged, refused if path/username changes.
    again = self._run_setup_ok(password='')
    self.assertEqual(again['state'], 'passed')
    st, bad = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': f'http://127.0.0.1:{self.dav.port}/other/', 'username': 'lyra', 'password': '',
    })
    self.assertEqual((st, bad['error']), (422, 'password_required'))

    # Missing sealing key NEVER creates a new key when reading, and marks problem='key'.
    key_file = self.data / 'mcp_events.key'
    orig_key = key_file.read_text(encoding='utf-8')
    key_file.unlink()
    self.app._ext_box_cache = None
    row = self.app._store_row()
    with self.assertRaises(external_store.KeyUnavailableError):
      self.app._open_store_password(row)
    self.assertFalse(key_file.exists())
    self.assertEqual(self.app._store_row()['problem'], 'key')

    # Wrong sealing key also marks problem='key'.
    key_file.write_text(secrets.token_hex(32) + '\n', encoding='utf-8')
    self.app._ext_box_cache = None
    with self.assertRaises(external_store.KeyUnavailableError):
      self.app._open_store_password(row)
    self.assertEqual(self.app._store_row()['problem'], 'key')
    key_file.write_text(orig_key, encoding='utf-8')
    self.app._ext_box_cache = None

    # Failed setup test (e.g. 413) saves nothing and keeps existing marker/writer untouched.
    old_writer = self.app._store_row()['writer']
    self.dav.force_status = {('PUT', '_lyra_test_'): 413}
    fail = self._run_setup_ok(password='pw1')
    self.dav.force_status = None
    self.assertEqual((fail['state'], fail['error_code']), ('failed', 'too_large'))
    self.assertEqual(self.app._store_row()['writer'], old_writer)
    self.assertEqual(external_store.parse_marker(marker_file.read_bytes(), block_bytes=64 * 1024)['writer'], old_writer)

  def test_private_network_question_and_self_signed_cert_question(self):
    c1, k1, sha1 = make_self_signed_cert(Path(self.tmp.name) / 'certs', cn='nas.local', ip_san='127.0.0.1')
    tls_dav = StandInWebDav(Path(self.tmp.name) / 'tlsdav', username='lyra', password='pw1', tls_cert=c1, tls_key=k1)
    try:
      self.app.settings.external_store_loopback_port = tls_dav.port
      # Simulate a private Tailscale-like network question via classify_address + is_tailscale_address.
      orig_classify = webdav.classify_address
      def fake_private(addr, **kw):
        if str(addr) == '127.0.0.1':
          return 'private'
        return orig_classify(addr, **kw)
      with mock.patch.object(webdav, 'classify_address', side_effect=fake_private), \
           mock.patch.object(webdav, 'is_self_connection', return_value=False):
        st, start = self.owner.call('POST', '/api/v1/admin/external-store/test', {
          'url': f'https://127.0.0.1:{tls_dav.port}/lyra/', 'username': 'lyra', 'password': 'pw1',
        })
        self.assertEqual(st, 202, start)
        tid = start['test_id']
        q1 = _wait_test(self.app, tid)
        self.assertEqual((q1['state'], q1['question']['kind']), ('question', 'private_network'))
        self.owner.call('POST', f'/api/v1/admin/external-store/test/{tid}', {'accept': True})
        q2 = _wait_test(self.app, tid)
        self.assertEqual((q2['state'], q2['question']['kind'], q2['question']['sha256']), ('question', 'certificate', sha1))
        self.owner.call('POST', f'/api/v1/admin/external-store/test/{tid}', {'accept': True})
        done = _wait_test(self.app, tid)
        self.assertEqual(done['state'], 'passed', done)
        self.assertEqual(self.app._store_row()['cert_sha256'], sha1)
    finally:
      tls_dav.close()

  def test_rate_limit_10_per_hour_and_429_blocks_setup_test(self):
    # Force 429 from WebDAV -> setup test fails with rate_limited and blocks follow-up test until retry_at.
    self.dav.force_status = {('GET', 'lyra-store.json'): 429}
    self.dav.retry_after = 120
    fail = self._run_setup_ok()
    self.assertEqual((fail['state'], fail['error_code']), ('failed', 'rate_limited'))
    self.assertIsNotNone(fail['retry_at'])
    st, blocked = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.base_url, 'username': 'lyra', 'password': 'pw1',
    })
    self.assertEqual((st, blocked['error']), (429, 'rate_limited'))

    # Clear 429 lockout and test 10/hour limit.
    self.dav.force_status = None
    with self.app._ext_state_lock:
      self.app._ext_rate_limit_until = 0.0
      self.app._ext_rate_limit_strikes = 0
    with self.app._ext_test_lock:
      self.app._ext_test_times.clear()
      for _ in range(external_store.TEST_RATE_LIMIT):
        self.app._ext_test_times.append(self.app.now())
    st, lim = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.base_url, 'username': 'lyra', 'password': 'pw1',
    })
    self.assertEqual((st, lim['error']), (429, 'too_many_tests'))

  def _seed_moved_file(self, data, folder_id, part_bytes=256 * 1024, block_bytes=64 * 1024, write_remote=True):
    sha = hashlib.sha256(data).hexdigest()
    hashes = _block_hashes(data, block_bytes)
    rel = f'{sha[:2]}/{secrets.token_hex(8)}.bin'
    now = self.app.now()
    with self.app.db.tx() as c:
      aid = c.execute(
        'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
        'VALUES (1, ?, ?, ?, ?, ?, ?)',
        (sha, 'video/mp4', 'clip.mp4', len(data), rel, now),
      ).lastrowid
      c.execute(
        'INSERT OR REPLACE INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state, checked_at, moved_at) '
        "VALUES (?, ?, ?, ?, ?, 'moved', ?, ?)",
        (sha, len(data), part_bytes, (len(data) + part_bytes - 1) // part_bytes, hashes, now - 90000, now - 1000),
      )
    obj = external_store.object_name(folder_id, sha)
    if write_remote:
      obj_dir = self.dav_dir / 'lyra' / obj
      obj_dir.mkdir(parents=True, exist_ok=True)
      for idx, off in enumerate(range(0, len(data), part_bytes)):
        (obj_dir / f'{idx:04d}').write_bytes(data[off:off + part_bytes])
    return aid, sha, obj

  def test_claude_rule_1_unmounted_deleted_and_cutoff_marker_on_save_and_resume(self):
    self.assertEqual(self._run_setup_ok()['state'], 'passed')
    folder_id = self.app._store_row()['folder_id']
    d1 = os.urandom(300_000)
    d2 = os.urandom(280_000)
    self._seed_moved_file(d1, folder_id)
    self._seed_moved_file(d2, folder_id)

    # 1) Disk unmounted: BOTH save and resume MUST refuse without writing any marker!
    self.dav.empty_folder = True
    self.dav.clear_requests()
    res = self._run_setup_ok(password='pw1')
    self.assertEqual(res['state'], 'failed')
    self.assertIn('Is the disk mounted', res['error'])
    self.assertEqual(self.dav.unmounted_writes, [])

    st, r_err = self.owner.call('POST', '/api/v1/admin/external-store/resume', {})
    self.assertEqual((st, r_err['error']), (409, 'files_not_found'))
    self.assertEqual(self.dav.unmounted_writes, [])
    self.dav.empty_folder = False

    # 2) Only marker deleted -> save and resume find all moved files and repair the marker!
    marker = self.dav_dir / 'lyra' / external_store.MARKER_NAME
    marker.unlink()
    st, resumed = self.owner.call('POST', '/api/v1/admin/external-store/resume', {})
    self.assertEqual((st, resumed['status']), (200, 'connected'))
    self.assertTrue(marker.is_file())
    self.assertEqual(external_store.parse_marker(marker.read_bytes(), block_bytes=64 * 1024)['folder_id'], folder_id)

    # 3) Marker cut off (corrupted JSON) -> save still finds all moved files and repairs the marker!
    marker.write_bytes(b'{"format":1,"folder')
    res2 = self._run_setup_ok(password='pw1')
    self.assertEqual(res2['state'], 'passed', res2)
    self.assertEqual(external_store.parse_marker(marker.read_bytes(), block_bytes=64 * 1024)['folder_id'], folder_id)

    # 4) One of two moved files missing -> asks Owner!
    obj2 = external_store.object_name(folder_id, hashlib.sha256(d2).hexdigest())
    for p in (self.dav_dir / 'lyra' / obj2).iterdir():
      p.unlink()
    (self.dav_dir / 'lyra' / obj2).rmdir()
    st, r_part = self.owner.call('POST', '/api/v1/admin/external-store/resume', {})
    self.assertEqual((st, r_part['error'], r_part['missing']), (409, 'partial_files_missing', 1))
    st, start = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.base_url, 'username': 'lyra', 'password': 'pw1',
    })
    q = _wait_test(self.app, start['test_id'])
    self.assertEqual((q['state'], q['question']['kind'], q['question']['missing']), ('question', 'missing_files', 1))
    self.owner.call('POST', f'/api/v1/admin/external-store/test/{start["test_id"]}', {'accept': False})

  def test_folder_with_files_from_before_and_foreign_folder_refusal(self):
    # Foreign server's marker with no matching files -> refused.
    foreign_fid = secrets.token_hex(32)
    (self.dav_dir / 'lyra').mkdir(parents=True, exist_ok=True)
    (self.dav_dir / 'lyra' / external_store.MARKER_NAME).write_bytes(
      external_store.build_marker(foreign_fid, secrets.token_hex(16), part_bytes=256 * 1024)
    )
    fail = self._run_setup_ok()
    self.assertEqual(fail['state'], 'failed')
    self.assertIn('another Lyra server', fail['error'])

    # Now add 2 missing local .bin attachments whose objects ARE in that folder -> asks & recovers both!
    d1 = os.urandom(300_000)
    d2 = os.urandom(150_000)
    for idx, data in enumerate((d1, d2)):
      sha = hashlib.sha256(data).hexdigest()
      rel = f'{sha[:2]}/prev-{idx}.bin'
      with self.app.db.tx() as c:
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (1, ?, ?, ?, ?, ?, ?)',
          (sha, 'video/mp4', f'prev-{idx}.mp4', len(data), rel, self.app.now()),
        )
      obj = external_store.object_name(foreign_fid, sha)
      od = self.dav_dir / 'lyra' / obj
      od.mkdir(parents=True, exist_ok=True)
      for pi, off in enumerate(range(0, len(data), 256 * 1024)):
        (od / f'{pi:04d}').write_bytes(data[off:off + 256 * 1024])

    st, start = self.owner.call('POST', '/api/v1/admin/external-store/test', {
      'url': self.base_url, 'username': 'lyra', 'password': 'pw1',
    })
    tid = start['test_id']
    q = _wait_test(self.app, tid)
    self.assertEqual((q['state'], q['question']['kind'], q['question']['count']), ('question', 'existing_folder', 2))
    self.owner.call('POST', f'/api/v1/admin/external-store/test/{tid}', {'accept': True})
    done = _wait_test(self.app, tid)
    self.assertEqual((done['state'], done['recovered_count']), ('passed', 2))
    self.assertEqual(self.app._store_row()['folder_id'], foreign_fid)
    self.assertEqual(self.app.db.one("SELECT count(*) FROM remote_files WHERE state='moved'")[0], 2)

  def test_give_up_recovers_backup_and_cache_first_and_delete_empties_store_deletes(self):
    self.assertEqual(self._run_setup_ok()['state'], 'passed')
    fid = self.app._store_row()['folder_id']
    d_bk = os.urandom(128 * 1024)
    d_cache = os.urandom(128 * 1024)
    d_lost = os.urandom(128 * 1024)
    a_bk, sha_bk, _ = self._seed_moved_file(d_bk, fid, write_remote=False)
    a_cache, sha_cache, _ = self._seed_moved_file(d_cache, fid, write_remote=False)
    a_lost, sha_lost, _ = self._seed_moved_file(d_lost, fid, write_remote=False)

    # Put d_bk in backups/files and d_cache in cache/external.
    bk_path = self.data / 'backups' / 'files' / sha_bk[:2] / sha_bk
    bk_path.parent.mkdir(parents=True, exist_ok=True)
    bk_path.write_bytes(d_bk)
    cdir = self.data / 'cache' / 'external' / sha_cache
    cdir.mkdir(parents=True, exist_ok=True)
    for i, off in enumerate(range(0, len(d_cache), 64 * 1024)):
      (cdir / str(i)).write_bytes(d_cache[off:off + 64 * 1024])

    # Wrong count refused; exact count (1 truly lost) recovers 2 and marks 1 lost.
    st, bad = self.owner.call('POST', '/api/v1/admin/external-store/give-up', {'confirm_count': 3})
    self.assertEqual((st, bad['error'], bad['expected_count']), (422, 'bad_confirm_count', 1))
    st, ok = self.owner.call('POST', '/api/v1/admin/external-store/give-up', {'confirm_count': 1})
    self.assertEqual((st, ok['give_up']['recovered_count'], ok['give_up']['lost_count']), (200, 2, 1))
    rel_bk = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a_bk,))[0]
    rel_cache = self.app.db.one('SELECT storage_relpath FROM attachments WHERE id=?', (a_cache,))[0]
    self.assertEqual((self.settings.attachments_path / rel_bk).read_bytes(), d_bk)
    self.assertEqual((self.settings.attachments_path / rel_cache).read_bytes(), d_cache)
    self.assertEqual(self.app.db.one('SELECT state FROM remote_files WHERE sha256=?', (sha_lost,))[0], 'lost')

    # Queue a pending delete and remove the connection: succeeds when only 'lost' remains, returns & clears store_deletes.
    with self.app.db.tx() as c:
      c.execute("INSERT INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES ('deadbeef', 999, 1.0, 0)")
    st, deleted = self.owner.call('DELETE', '/api/v1/admin/external-store')
    self.assertEqual((st, deleted['removed'], deleted['remaining_objects_count']), (200, True, 1))
    self.assertEqual(deleted['objects_to_delete'][0]['object_name'], 'deadbeef')
    self.assertEqual(self.app.db.one('SELECT count(*) FROM store_deletes')[0], 0)
    self.assertFalse((self.data / 'cache' / 'external').exists())


# =============================================================================
# 3. Schema 70 -> 71 -> 70 -> 71 coexistence and downgrade_v70 rules (including Claude Rule 6)
# =============================================================================

class Schema71AndDowngradeTests(unittest.TestCase):
  def _run_dg(self, *args):
    return subprocess.run(
      [sys.executable, str(ROOT / 'scripts' / 'downgrade_v70.py'), *map(str, args)],
      capture_output=True, text=True,
    )

  def test_70_to_71_to_70_to_71_coexistence_roundtrip_and_downgrade_rules(self):
    with tempfile.TemporaryDirectory() as td:
      data_dir = Path(td) / 'data'
      db_path = data_dir / 'lyra.db'
      d = db.Database(db_path)
      self.assertEqual(d.one('PRAGMA user_version')[0], 78)
      # Seed Task #473 (v69 guest_atrium_state) and Task #472 (v70 agent_wakeups) rows to prove coexistence!
      with d.tx() as c:
        uid0 = c.execute(
          "INSERT INTO principals(kind, handle, display_name, status, created_at) VALUES ('agent', 'a0', 'Agent0', 'admitted', 1.0)"
        ).lastrowid
        g0 = c.execute(
          "INSERT INTO principals(kind, handle, display_name, status, created_at) VALUES ('guest', 'g0', 'Guest0', 'active', 1.0)"
        ).lastrowid
        cid0 = c.execute(
          "INSERT INTO conversations(kind, dm_pair_key, created_at) VALUES ('owner_agent', 'coexist:1', 1.0)"
        ).lastrowid
        c.execute('INSERT INTO guest_atrium_state(principal_id, rev, updated_at) VALUES (?, 3, 1.0)', (g0,))
        c.execute(
          "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, note, dedupe_key, state, created_at) "
          "VALUES (?, ?, 'time', 9999999999.0, 'keep-me', 'k-coexist', 'armed', 1.0)",
          (uid0, cid0),
        )
      d.close()

      # Create a cache file to verify downgrade empties <data>/cache/external.
      cache_blob = data_dir / 'cache' / 'external' / ('a' * 64) / '0'
      cache_blob.parent.mkdir(parents=True, exist_ok=True)
      cache_blob.write_bytes(b'cached')

      # Clean external store: 71 -> 70 -> 71 without --force or --export, preserving v69 Guest Atrium & v70 wakeups!
      as_v71(db_path)
      r = self._run_dg(db_path, '--yes')
      self.assertEqual(r.returncode, 0, r.stderr)
      self.assertFalse((data_dir / 'cache' / 'external').exists())
      raw_v70 = sqlite3.connect(db_path)
      self.assertEqual(raw_v70.execute('PRAGMA user_version').fetchone()[0], 70)
      self.assertEqual(raw_v70.execute("SELECT rev FROM guest_atrium_state WHERE principal_id=?", (g0,)).fetchone()[0], 3)
      self.assertEqual(raw_v70.execute("SELECT note FROM agent_wakeups WHERE dedupe_key='k-coexist'").fetchone()[0], 'keep-me')
      raw_v70.close()

      d2 = db.Database(db_path)
      self.assertEqual(d2.one('PRAGMA user_version')[0], 78)
      self.assertEqual(d2.one("SELECT rev FROM guest_atrium_state WHERE principal_id=?", (g0,))[0], 3)
      self.assertEqual(d2.one("SELECT note FROM agent_wakeups WHERE dedupe_key='k-coexist'")[0], 'keep-me')

      # Downgrade fixture check: as_v70 produces real v70 DB, migrating cleanly to v71.
      v70_path = Path(td) / 'v70.db'
      db.Database(v70_path).close()
      as_v70(v70_path)
      d3 = db.Database(v70_path)
      self.assertEqual(d3.one('PRAGMA user_version')[0], 78)
      d3.close()

      # Add external_store + 2 moved files: one with a backup copy, one without.
      fid = '1' * 64
      b_has_bk = b'has-backup-copy' * 100
      b_remote = b'only-on-remote' * 100
      sha_bk = hashlib.sha256(b_has_bk).hexdigest()
      sha_rem = hashlib.sha256(b_remote).hexdigest()
      rel_bk = f'{sha_bk[:2]}/bk.bin'
      rel_rem = f'{sha_rem[:2]}/rem.bin'
      bk_file = data_dir / 'backups' / 'files' / sha_bk[:2] / sha_bk
      bk_file.parent.mkdir(parents=True, exist_ok=True)
      bk_file.write_bytes(b_has_bk)

      with d2.tx() as c:
        uid = c.execute(
          "INSERT INTO principals(kind, handle, display_name, status, created_at) VALUES ('owner', 'owner', 'Owner', 'active', 1.0)"
        ).lastrowid
        c.execute(
          "INSERT INTO external_store(id, scheme, host, port, path, username, password_sealed, network, address, "
          "cert_sha256, folder_id, writer, move_over_bytes, cache_bytes, mode, problem, created_at, updated_at) "
          "VALUES (1, 'https', 'nas.example', 443, '/lyra/', 'u', X'dead', 'private', '', '', ?, ?, 100, 100, 'on', '', 1.0, 1.0)",
          (fid, '2' * 32),
        )
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, sha_bk, 'video/mp4', 'bk.mp4', len(b_has_bk), rel_bk),
        )
        c.execute(
          'INSERT INTO attachments(uploader_id, sha256, mime_type, filename, size_bytes, storage_relpath, created_at) '
          'VALUES (?, ?, ?, ?, ?, ?, 1.0)', (uid, sha_rem, 'video/mp4', 'rem.mp4', len(b_remote), rel_rem),
        )
        for sha, blob in ((sha_bk, b_has_bk), (sha_rem, b_remote)):
          c.execute(
            "INSERT INTO remote_files(sha256, size_bytes, part_bytes, parts_done, block_hashes, state) "
            "VALUES (?, ?, 65536, 1, ?, 'moved')",
            (sha, len(blob), hashlib.sha256(blob).digest()),
          )
      d2.close()

      # Refuses while b_remote is still only on storage — AND does not mutate attachments before aborting!
      as_v71(db_path)
      r = self._run_dg(db_path, '--yes')
      self.assertNotEqual(r.returncode, 0)
      self.assertIn('Bring the files back first', r.stderr)
      self.assertFalse((data_dir / 'attachments' / rel_bk).exists())

      # Test Claude Rule 6: if only store_deletes remain (no active remote_files), --export alone suffices (no --force)!
      only_del_dir = Path(td) / 'only_del'
      only_del_db = only_del_dir / 'lyra.db'
      dd = db.Database(only_del_db)
      with dd.tx() as c:
        c.execute("INSERT INTO store_deletes(object_name, size_bytes, queued_at, tries) VALUES ('obj123', 500, 1.0, 0)")
      dd.close()
      as_v71(only_del_db)
      r_no_exp = self._run_dg(only_del_db, '--yes')
      self.assertNotEqual(r_no_exp.returncode, 0)
      exp1 = Path(td) / 'exp1.json'
      r_exp = self._run_dg(only_del_db, '--yes', '--export', exp1)
      self.assertEqual(r_exp.returncode, 0, r_exp.stderr)
      self.assertEqual(os.stat(exp1).st_mode & 0o777, 0o600)
      data1 = json.loads(exp1.read_text(encoding='utf-8'))
      self.assertEqual(data1['store_deletes'][0]['object_name'], 'obj123')

      # Back on db_path: --yes --force --export restores b_has_bk from backups, exports b_remote + store_deletes,
      # never exports password_sealed, and downgrades cleanly to schema 70 while keeping Guest Atrium + wakeups intact!
      exp2 = Path(td) / 'exp2.json'
      r_force = self._run_dg(db_path, '--yes', '--force', '--export', exp2)
      self.assertEqual(r_force.returncode, 0, r_force.stderr)
      self.assertEqual((data_dir / 'attachments' / rel_bk).read_bytes(), b_has_bk)
      payload = json.loads(exp2.read_text(encoding='utf-8'))
      self.assertEqual(payload['schema_version'], 71)
      self.assertNotIn('password_sealed', payload['external_store'])
      self.assertEqual(payload['restored_from_backups'], [sha_bk])
      self.assertEqual([x['sha256'] for x in payload['remote_files']], [sha_rem])
      self.assertEqual(len(payload['store_deletes']), 1)

      # Re-opening upgrades back to 71 cleanly, with Guest Atrium + wakeups still intact.
      d4 = db.Database(db_path)
      self.assertEqual(d4.one('PRAGMA user_version')[0], 78)
      self.assertEqual(d4.one("SELECT rev FROM guest_atrium_state WHERE principal_id=?", (g0,))[0], 3)
      self.assertEqual(d4.one("SELECT note FROM agent_wakeups WHERE dedupe_key='k-coexist'")[0], 'keep-me')
      d4.close()


if __name__ == '__main__':
  unittest.main()
