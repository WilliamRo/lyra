"""Tests for Task #212 Phase 1: Universal Remote MCP Bridge & OAuth 2.1."""

import base64
import copy
import hashlib
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import __version__, backup, config, security  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.mcp import _infer_mcp_provider  # noqa: E402
from lyra_server.timeline import _GANTT_CACHE, clear_gantt_cache, compute_timeline_metrics, load_gantt_timeline  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Clock, Client, PASSWORD, tmpdir  # noqa: E402


PUBLIC_URL = 'https://mcp.example.test'
RESOURCE_URI = PUBLIC_URL + '/mcp'
DEFAULT_REDIRECT = 'https://chatgpt.com/connector_platform_oauth_redirect'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    return None


def _pkce_pair(verifier=None):
  v = verifier or ('verifier_' + 'a' * 40)
  digest = hashlib.sha256(v.encode('ascii')).digest()
  ch = base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')
  return v, ch


class McpPhase1Tests(unittest.TestCase):
  def _boot(self, *, public_url=PUBLIC_URL, **env_overrides):
    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0', 'LYRA_COOKIE_SECURE': '0', **env_overrides}
    if public_url:
      env['LYRA_PUBLIC_URL'] = public_url
    else:
      env['LYRA_PUBLIC_URL'] = ''
    settings = config.validate(config.load(env=env))
    clock = Clock()
    app = Lyra(settings, clock=clock)
    app.init_admin('owner', PASSWORD, display_name='Owner')
    httpd = LyraHTTPServer(app)
    port = httpd.server_address[1]
    settings.port = port
    base = f'http://127.0.0.1:{port}'
    t = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    t.start()

    def _stop():
      app.stop()
      httpd.shutdown()
      httpd.server_close()
      app.db.close()

    self.addCleanup(_stop)
    return data_dir, settings, clock, app, base

  def _http(self, base, method, path, *, body=None, headers=None, jar=None):
    handlers = [_NoRedirect()]
    if jar is not None:
      handlers.insert(0, urllib.request.HTTPCookieProcessor(jar))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(base + path, data=body, method=method)
    for k, v in (headers or {}).items():
      req.add_header(k, v)
    try:
      with opener.open(req, timeout=15) as r:
        return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
      return e.code, e.headers, e.read()

  def _json_req(self, base, method, path, payload=None, *, headers=None, jar=None):
    hdrs = {'Content-Type': 'application/json', **(headers or {})}
    raw_body = json.dumps(payload).encode('utf-8') if payload is not None else None
    st, rh, raw = self._http(base, method, path, body=raw_body, headers=hdrs, jar=jar)
    data = json.loads(raw.decode('utf-8')) if raw else None
    return st, rh, data

  def _login_owner(self, base, settings, *, jar=None):
    jar = jar if jar is not None else http.cookiejar.CookieJar()
    origin = PUBLIC_URL if settings.public_url else base
    st, rh, data = self._json_req(
      base, 'POST', '/api/v1/auth/login',
      {'username': 'owner', 'password': PASSWORD, 'remember': False},
      headers={'Origin': origin}, jar=jar,
    )
    self.assertEqual(st, 200, (st, data))
    return jar, rh

  def _enroll_guest(self, base, owner_jar, origin, username='guest_mcp', **grants):
    st, _rh, inv = self._json_req(
      base, 'POST', '/api/v1/admin/guests/invites',
      {'label': username, **grants}, headers={'Origin': origin}, jar=owner_jar,
    )
    self.assertEqual(st, 200, inv)
    gjar = http.cookiejar.CookieJar()
    st_s, _rh_s, data = self._json_req(
      base, 'POST', '/api/v1/auth/guest/signup',
      {'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': True},
      headers={'Origin': origin}, jar=gjar,
    )
    self.assertEqual(st_s, 200, data)
    return gjar, data['user']['principal_id'], data['user']['username']

  def _join_agent(self, base, owner_jar, origin, handle='legacybot', display_name='Legacy Bot'):
    st, _rh, inv = self._json_req(
      base, 'POST', '/api/v1/admin/invites',
      {'handle': handle, 'display_name': display_name},
      headers={'Origin': origin}, jar=owner_jar,
    )
    self.assertEqual(st, 200, inv)
    st_j, _rh_j, joined = self._json_req(
      base, 'POST', '/api/v1/join',
      {'invite_code': inv['code'], 'client_key': 'legacy_client_key_0123456789'},
    )
    self.assertEqual(st_j, 200, joined)
    return joined['token'], joined['principal']

  def _dcr_to_token(self, base, app, settings, *, owner_jar=None, redirect_uri=DEFAULT_REDIRECT,
                    client_name='Example Client', display_name='Example Agent', handle='', state='st_1'):
    if owner_jar is None:
      owner_jar, _ = self._login_owner(base, settings)
    st_d, _rh_d, client = self._json_req(
      base, 'POST', '/oauth/register',
      {'client_name': client_name, 'redirect_uris': [redirect_uri]},
    )
    self.assertEqual(st_d, 201, client)
    client_id = client['client_id']

    verifier, challenge = _pkce_pair(f'ver_{client_id}_{"x" * 30}')
    auth_q = urllib.parse.urlencode({
      'response_type': 'code',
      'client_id': client_id,
      'redirect_uri': redirect_uri,
      'code_challenge': challenge,
      'code_challenge_method': 'S256',
      'resource': app.mcp_resource_uri(),
      'scope': 'mcp',
      'state': state,
    })
    st_g, _rh_g, body_bytes = self._http(base, 'GET', f'/oauth/authorize?{auth_q}', jar=owner_jar)
    self.assertEqual(st_g, 200)
    html_text = body_bytes.decode('utf-8')
    pending_id = re.search(r'name="pending_id"\s+value="([^"]+)"', html_text).group(1)
    csrf_token = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text).group(1)

    form = urllib.parse.urlencode({
      'action': 'consent',
      'pending_id': pending_id,
      'csrf_token': csrf_token,
      'display_name': display_name,
      'handle': handle,
      'decision': 'approve',
    }).encode('utf-8')
    st_p, rh_p, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=owner_jar,
    )
    self.assertEqual(st_p, 302)
    loc = rh_p.get('Location')
    q_res = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
    self.assertEqual(q_res.get('state'), [state])
    code = q_res['code'][0]

    tok_form = urllib.parse.urlencode({
      'grant_type': 'authorization_code',
      'code': code,
      'client_id': client_id,
      'redirect_uri': redirect_uri,
      'code_verifier': verifier,
      'resource': app.mcp_resource_uri(),
    }).encode('utf-8')
    st_t, _rh_t, raw_t = self._http(
      base, 'POST', '/oauth/token',
      body=tok_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    self.assertEqual(st_t, 200, raw_t)
    tok = json.loads(raw_t.decode('utf-8'))
    p = app.principal_for_token(tok['access_token'], allow_mcp=True)
    return client_id, tok, dict(p)

  def _rpc(self, base, token, payload, *, origin=None, headers=None, jar=None):
    hdrs = dict(headers or {})
    if token is not None:
      hdrs['Authorization'] = f'Bearer {token}'
    if origin is not None:
      hdrs['Origin'] = origin
    return self._json_req(base, 'POST', '/mcp', payload, headers=hdrs, jar=jar)

  def _call_tool(self, base, token, name, arguments=None, *, rpc_id=1):
    payload = {'jsonrpc': '2.0', 'id': rpc_id, 'method': 'tools/call', 'params': {'name': name}}
    if arguments is not None:
      payload['params']['arguments'] = arguments
    return self._rpc(base, token, payload)

  # --- 1. Discovery metadata & empty public_url -------------------------

  def test_discovery_metadata_strict_public_url_and_disabled_when_empty(self):
    _d, _s, _c, _app, base = self._boot(public_url=PUBLIC_URL)
    for path in ('/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp'):
      st, _rh, data = self._json_req(base, 'GET', path, headers={'Host': 'evil.attacker.invalid'})
      self.assertEqual(st, 200)
      self.assertEqual(data['resource'], RESOURCE_URI)
      self.assertEqual(data['authorization_servers'], [PUBLIC_URL])
      self.assertNotIn('evil.attacker', json.dumps(data))

    st_as, _rh_as, as_meta = self._json_req(
      base, 'GET', '/.well-known/oauth-authorization-server',
      headers={'Host': 'evil.attacker.invalid'},
    )
    self.assertEqual(st_as, 200)
    self.assertEqual(as_meta['issuer'], PUBLIC_URL)
    self.assertEqual(as_meta['authorization_endpoint'], PUBLIC_URL + '/oauth/authorize')
    self.assertEqual(as_meta['token_endpoint'], PUBLIC_URL + '/oauth/token')
    self.assertEqual(as_meta['registration_endpoint'], PUBLIC_URL + '/oauth/register')
    self.assertEqual(as_meta['code_challenge_methods_supported'], ['S256'])
    self.assertEqual(as_meta['token_endpoint_auth_methods_supported'], ['none'])

    st_unauth, rh_unauth, _ = self._rpc(base, None, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                        headers={'Host': 'evil.attacker.invalid'})
    self.assertEqual(st_unauth, 401)
    www = rh_unauth.get('WWW-Authenticate', '')
    self.assertIn(f'resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource"', www)
    self.assertNotIn('evil.attacker', www)

    # Empty public_url disables OAuth discovery/DCR/authorize/token and omits resource_metadata cleanly.
    _d2, _s2, _c2, _app2, base2 = self._boot(public_url='')
    for p in ('/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp',
              '/.well-known/oauth-authorization-server'):
      st_404, _, _ = self._json_req(base2, 'GET', p)
      self.assertEqual(st_404, 404, p)
    st_r404, _, _ = self._json_req(base2, 'POST', '/oauth/register',
                                   {'redirect_uris': [DEFAULT_REDIRECT]})
    self.assertEqual(st_r404, 404)
    st_a404, _, _ = self._http(base2, 'GET', '/oauth/authorize')
    self.assertEqual(st_a404, 404)
    st_u2, rh_u2, _ = self._rpc(base2, None, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})
    self.assertEqual(st_u2, 401)
    self.assertEqual(rh_u2.get('WWW-Authenticate'), 'Bearer realm="lyra"')

  # --- 2. DCR validation, rate limiting, and 24h unconsented sweeper ------

  def test_dcr_validation_rate_limit_and_24h_sweeper(self):
    _d, _s, clock, app, base = self._boot(LYRA_MCP_DCR_MAX_PER_IP='7', LYRA_MCP_DCR_WINDOW_SEC='600')
    bad_payloads = [
      {'redirect_uris': ['http://evil.invalid/cb']},
      {'redirect_uris': ['http://localhost:8080/cb']},
      {'redirect_uris': ['javascript:alert(1)']},
      {'redirect_uris': ['https://chatgpt.com/cb#frag']},
      {'redirect_uris': ['https://user:pass@app.invalid/cb']},
      {'redirect_uris': [DEFAULT_REDIRECT], 'token_endpoint_auth_method': 'client_secret_basic'},
    ]
    for bad in bad_payloads:
      st, _rh, err = self._json_req(base, 'POST', '/oauth/register', bad)
      self.assertEqual(st, 400, (bad, err))

    # Reject CSP directive injection, bracket/port anomalies, and non-RFC1123 hosts on DCR.
    clock.advance(601)
    csp_bad_payloads = [
      {'redirect_uris': ['https://evil.com;report-uri/x/cb']},
      {'redirect_uris': ['https://evil.com,default-src/cb']},
      {'redirect_uris': ['https://[::1];report-uri/x/cb']},
      {'redirect_uris': ['https://example.invalid:/cb']},
      {'redirect_uris': ['https://bad_host.invalid/cb']},
    ]
    for bad in csp_bad_payloads:
      st, _rh, err = self._json_req(base, 'POST', '/oauth/register', bad)
      self.assertEqual(st, 400, (bad, err))

    clock.advance(601)
    st_ok, rh_ok, reg = self._json_req(base, 'POST', '/oauth/register', {
      'client_name': 'Loopback And HTTPS',
      'redirect_uris': [
        DEFAULT_REDIRECT,
        'http://127.0.0.1:9999/cb',
        'http://[::1]:9999/cb',
      ],
    })
    self.assertEqual(st_ok, 201, reg)
    self.assertEqual(rh_ok.get('Cache-Control'), 'no-store')
    self.assertNotIn('client_secret', reg)
    self.assertEqual(app.db.all('SELECT * FROM principals WHERE kind=\'agent\''), [])

    # Hit rate limit (7 in 600s -> 1 done above + 6 more -> 8th hits 429).
    for _ in range(6):
      st_m, _, _ = self._json_req(base, 'POST', '/oauth/register', {'redirect_uris': [DEFAULT_REDIRECT]})
      self.assertEqual(st_m, 201)
    st_429, rh_429, err_429 = self._json_req(base, 'POST', '/oauth/register', {'redirect_uris': [DEFAULT_REDIRECT]})
    self.assertEqual(st_429, 429, err_429)
    self.assertTrue(int(rh_429.get('Retry-After', '0')) >= 1)

    # Unconsented DCR clients are swept after 24h; consented ones survive.
    clock.advance(601)
    jar, _ = self._login_owner(base, app.settings)
    cid_consented, _, _ = self._dcr_to_token(base, app, app.settings, owner_jar=jar)
    clock.advance(86401)
    app.sweep_once()
    rows = {r['client_id']: r['consented_at'] for r in app.db.all('SELECT client_id, consented_at FROM oauth_clients')}
    self.assertEqual(set(rows.keys()), {cid_consented})
    self.assertIsNotNone(rows[cid_consented])

  # --- 3. Authorize: SameSite=Strict, CSRF, guest/rebind blocks, seat -----

  def test_authorization_isolates_untrusted_client_names(self):
    _, settings, _, _, base = self._boot()
    owner, _ = self._login_owner(base, settings)
    redirect = 'https://notes.example/callback'
    status, _, client = self._json_req(base, 'POST', '/oauth/register', {
      'client_name': 'Notes " & </bdi><strong>Test</strong>', 'redirect_uris': [redirect],
    })
    self.assertEqual(status, 201)
    query = urllib.parse.urlencode(dict(response_type='code', client_id=client['client_id'],
        redirect_uri=redirect, code_challenge=_pkce_pair()[1], code_challenge_method='S256',
        scope='mcp', resource=RESOURCE_URI, state='test'))
    for jar in (None, owner):
      status, headers, raw = self._http(base, 'GET', '/oauth/authorize?' + query, jar=jar)
      self.assertEqual(status, 200)
      self.assertIn("script-src 'none'", headers['Content-Security-Policy'])
      self.assertIn('“<bdi dir="auto">Notes &quot; &amp; &lt;/bdi&gt;&lt;strong&gt;Test&lt;/strong&gt;</bdi>”', raw.decode())
      self.assertNotIn(b'<strong>Test', raw)
      self.assertNotIn(b'<script', raw)
      if jar:
        self.assertIn(b'value="Notes &quot; &amp; &lt;/bdi&gt;', raw)
        self.assertIn(b'<bdi dir="ltr">https://notes.example</bdi>', raw)

  def test_oauth_authorize_samesite_csrf_isolation_and_no_rebind(self):
    _d, settings, clock, app, base = self._boot(LYRA_MCP_PENDING_MAX_PER_IP='4', LYRA_MCP_PENDING_WINDOW_SEC='600')
    jar1, login_hdrs = self._login_owner(base, settings)
    sc = login_hdrs.get('Set-Cookie', '')
    self.assertIn('SameSite=Strict', sc)
    self.assertIn('HttpOnly', sc)

    st_r, _rh_r, cli = self._json_req(base, 'POST', '/oauth/register', {
      'client_name': 'Grok Bot',
      'redirect_uris': [DEFAULT_REDIRECT],
    })
    self.assertEqual(st_r, 201)
    cid = cli['client_id']
    _v, ch = _pkce_pair()
    q = urllib.parse.urlencode({
      'response_type': 'code',
      'client_id': cid,
      'redirect_uri': DEFAULT_REDIRECT,
      'code_challenge': ch,
      'code_challenge_method': 'S256',
      'resource': RESOURCE_URI,
      'scope': 'mcp',
      'state': 's_csrf',
    })

    # Cross-site GET without cookie -> no CSRF minted, login+continue HTML, CSP omits external redirect origin.
    st_nc, rh_nc, raw_nc = self._http(base, 'GET', f'/oauth/authorize?{q}')
    self.assertEqual(st_nc, 200)
    csps = rh_nc.get_all('Content-Security-Policy')
    self.assertEqual(len(csps), 1, csps)
    self.assertIn("script-src 'none'", csps[0])
    self.assertIn("frame-ancestors 'none'", csps[0])
    self.assertTrue(csps[0].endswith("form-action 'self'"), csps[0])
    self.assertNotIn('chatgpt.com', csps[0])
    self.assertEqual(rh_nc.get_all('Referrer-Policy'), ['same-origin'])
    html_nc = raw_nc.decode('utf-8')
    self.assertIn('prefers-color-scheme: dark', html_nc)
    self.assertIn('color-scheme: light dark', html_nc)
    self.assertIn('“<bdi dir="auto">Grok Bot</bdi>”', html_nc)
    self.assertIn('<svg ', html_nc)
    self.assertIn('type="password"', html_nc)
    self.assertNotIn('<script', html_nc)
    self.assertNotIn('data-login-role', html_nc)
    self.assertNotIn('name="csrf_token"', html_nc)
    self.assertIn('/oauth/authorize?pending=', html_nc)
    pending_id = re.search(r'name="pending_id"\s+value="([^"]+)"', html_nc).group(1)

    # Origin: null MUST still be rejected on POST /oauth/authorize with 403 bad_origin.
    st_null_orig, _rh_no, raw_no = self._http(
      base, 'POST', '/oauth/authorize',
      body=urllib.parse.urlencode({'action': 'login', 'pending_id': pending_id, 'username': 'owner', 'password': PASSWORD}).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': 'null'},
    )
    self.assertEqual(st_null_orig, 403)
    self.assertEqual(json.loads(raw_no)['error'], 'bad_origin')

    # DB pending row has NULL csrf_hash pre-login.
    pa_row = app.db.one('SELECT * FROM oauth_pending_authorizations WHERE id_hash=?', (security.token_hash(pending_id),))
    self.assertIsNone(pa_row['csrf_hash'])

    # Pre-login forged consent POST is blocked (403).
    forged_form = urllib.parse.urlencode({
      'action': 'consent', 'pending_id': pending_id, 'csrf_token': 'fake', 'decision': 'approve',
    }).encode('utf-8')
    st_pre, _rh_pre, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=forged_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar1,
    )
    self.assertEqual(st_pre, 403)

    # Guest session cannot view /oauth/authorize (403).
    gjar, _gpid, _gh = self._enroll_guest(base, jar1, PUBLIC_URL)
    st_g403, _rh_g403, _ = self._http(base, 'GET', f'/oauth/authorize?pending={pending_id}', jar=gjar)
    self.assertEqual(st_g403, 403)

    # Failed Owner sign-in via POST /oauth/authorize -> 401 with retry form/link and self-only form-action CSP.
    jar_bad = http.cookiejar.CookieJar()
    st_lb, rh_lb, raw_lb = self._http(
      base, 'POST', '/oauth/authorize',
      body=urllib.parse.urlencode({
        'action': 'login', 'pending_id': pending_id, 'username': 'owner', 'password': 'wrong_password',
      }).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar_bad,
    )
    self.assertEqual(st_lb, 401)
    csps_lb = rh_lb.get_all('Content-Security-Policy')
    self.assertEqual(len(csps_lb), 1, csps_lb)
    self.assertTrue(csps_lb[0].endswith("form-action 'self'"), csps_lb[0])
    self.assertNotIn('chatgpt.com', csps_lb[0])
    self.assertEqual(rh_lb.get_all('Referrer-Policy'), ['same-origin'])
    html_lb = raw_lb.decode('utf-8')
    self.assertLess(html_lb.index('role="alert"'), html_lb.index('<button type="submit"'))
    self.assertIn('name="action" value="login"', html_lb)
    self.assertIn(f'name="pending_id" value="{pending_id}"', html_lb)
    self.assertIn(f'/oauth/authorize?pending={pending_id}', html_lb)

    # Owner signs in via POST /oauth/authorize -> 303 redirect to ?pending=..., then gets CSRF bound to session 1.
    jar_login = http.cookiejar.CookieJar()
    login_form = urllib.parse.urlencode({
      'action': 'login', 'pending_id': pending_id, 'username': 'owner', 'password': PASSWORD,
    }).encode('utf-8')
    st_l, rh_l, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=login_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar_login,
    )
    self.assertEqual(st_l, 303)
    self.assertEqual(rh_l.get_all('Referrer-Policy'), ['no-referrer'])
    self.assertIn('SameSite=Strict', rh_l.get('Set-Cookie', ''))
    self.assertIn(f'pending={pending_id}', rh_l.get('Location', ''))

    st_c, rh_c, raw_c = self._http(base, 'GET', rh_l.get('Location'), jar=jar_login)
    self.assertEqual(st_c, 200)
    self.assertEqual(rh_c.get_all('Referrer-Policy'), ['same-origin'])
    csps_c = rh_c.get_all('Content-Security-Policy')
    self.assertEqual(len(csps_c), 1, csps_c)
    self.assertTrue(csps_c[0].endswith("form-action 'self' https://chatgpt.com"), csps_c[0])
    self.assertIn("script-src 'none'", csps_c[0])
    self.assertIn('“<bdi dir="auto">Grok Bot</bdi>”', raw_c.decode())
    self.assertNotIn(b'<script', raw_c)
    self.assertIn(b'<option value="openai" selected>', raw_c)
    self.assertIn(b'name="client_label" maxlength="64" value="', raw_c)
    csrf1 = re.search(r'name="csrf_token"\s+value="([^"]+)"', raw_c.decode('utf-8')).group(1)

    # Cross-session CSRF attack: owner session jar1 submits csrf1 from jar_login -> 403!
    cross_form = urllib.parse.urlencode({
      'action': 'consent', 'pending_id': pending_id, 'csrf_token': csrf1, 'decision': 'approve',
    }).encode('utf-8')
    st_xs, _rh_xs, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=cross_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar1,
    )
    self.assertEqual(st_xs, 403)

    # Injecting target_principal_id rebind -> 403!
    rebind_form = urllib.parse.urlencode({
      'action': 'consent', 'pending_id': pending_id, 'csrf_token': csrf1,
      'target_principal_id': '1', 'decision': 'approve',
    }).encode('utf-8')
    st_rb, _rh_rb, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=rebind_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar_login,
    )
    self.assertEqual(st_rb, 403)

    invalid = urllib.parse.urlencode({'action': 'consent', 'pending_id': pending_id, 'csrf_token': csrf1,
                                      'decision': 'approve', 'provider': 'unlisted'}).encode()
    self.assertEqual(self._http(base, 'POST', '/oauth/authorize', body=invalid, jar=jar_login,
                                headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL})[0], 422)

    # Approve via matching Owner session -> creates ONE ordinary role=NULL seat with unreturned 32-byte client_key_hash.
    ok_form = urllib.parse.urlencode({
      'action': 'consent', 'pending_id': pending_id, 'csrf_token': csrf1,
      'display_name': 'Grok Companion', 'handle': 'grok-mcp', 'decision': 'approve',
      'provider': 'xai', 'client_label': 'Example web client',
    }).encode('utf-8')
    st_ok, rh_ok, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=ok_form,
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar_login,
    )
    self.assertEqual(st_ok, 302)
    self.assertEqual(rh_ok.get_all('Referrer-Policy'), ['no-referrer'])
    self.assertIn('code=lyra_ac_', rh_ok.get('Location', ''))
    csps_ok = rh_ok.get_all('Content-Security-Policy')
    self.assertEqual(len(csps_ok), 1, csps_ok)
    self.assertTrue(csps_ok[0].endswith("form-action 'self' https://chatgpt.com"), csps_ok[0])

    seat = app.db.one("SELECT * FROM principals WHERE handle='grok-mcp'")
    presence = app.presence_view(seat['id'])
    self.assertEqual((presence['provider'], presence['runtime']), ('xai', 'Example web client'))
    self.assertEqual((seat['kind'], seat['status'], seat['role']), ('agent', 'admitted', None))
    inv_row = app.db.one('SELECT * FROM invites WHERE redeemed_principal_id=?', (seat['id'],))
    self.assertEqual(inv_row['reason'], 'oauth_mcp')
    self.assertTrue(inv_row['client_key_hash'] and len(inv_row['client_key_hash']) == 64)
    # Join retry cannot hijack this OAuth seat.
    st_hj, _rh_hj, _ = self._json_req(base, 'POST', '/api/v1/join', {
      'invite_code': 'guess', 'client_key': '0123456789abcdef0123456789abcdef',
    })
    self.assertEqual(st_hj, 401)

    # Deny decision works cleanly.
    st_d0, _, raw_d0 = self._http(base, 'GET', f'/oauth/authorize?{q}', jar=jar1)
    self.assertEqual(st_d0, 200)
    html_d0 = raw_d0.decode('utf-8')
    pid_d0 = re.search(r'name="pending_id"\s+value="([^"]+)"', html_d0).group(1)
    csrf_d0 = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_d0).group(1)
    st_dn, rh_dn, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=urllib.parse.urlencode({
        'action': 'consent', 'pending_id': pid_d0, 'csrf_token': csrf_d0, 'decision': 'deny',
      }).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL},
      jar=jar1,
    )
    self.assertEqual(st_dn, 302)
    self.assertEqual(rh_dn.get_all('Referrer-Policy'), ['no-referrer'])
    self.assertIn('error=access_denied', rh_dn.get('Location', ''))

    # Pending creation rate limit (max=4 in 600s -> 2 left: 1 more succeeds, next hits 429) & pending 10m TTL.
    st_3, _, raw_3 = self._http(base, 'GET', f'/oauth/authorize?{q}', jar=jar1)
    self.assertEqual(st_3, 200)
    pid_exp = re.search(r'name="pending_id"\s+value="([^"]+)"', raw_3.decode('utf-8')).group(1)
    st_4, _, _ = self._http(base, 'GET', f'/oauth/authorize?{q}', jar=jar1)
    self.assertEqual(st_4, 200)
    st_429, _, _ = self._http(base, 'GET', f'/oauth/authorize?{q}', jar=jar1)
    self.assertEqual(st_429, 429)
    clock.advance(601)
    st_exp, _, _ = self._http(base, 'GET', f'/oauth/authorize?pending={pid_exp}', jar=jar1)
    self.assertEqual(st_exp, 400)

  # --- 4. Token PKCE, audience isolation, replay, 60s grace & revoke -----

  def test_oauth_token_pkce_audience_code_replay_refresh_grace_and_revoke(self):
    _d, settings, clock, app, base = self._boot(LYRA_MCP_TOKEN_MAX_FAILURES='10', LYRA_MCP_TOKEN_WINDOW_SEC='600')
    jar, _ = self._login_owner(base, settings)
    client_id, tok1, seat = self._dcr_to_token(base, app, settings, owner_jar=jar)

    # DB credential checks: audience='mcp', finite expires_at, only hash stored.
    cred = app.db.one('SELECT * FROM credentials WHERE principal_id=? AND status=\'active\'', (seat['id'],))
    self.assertEqual(cred['audience'], 'mcp')
    self.assertIsNotNone(cred['expires_at'])
    self.assertEqual(cred['token_hash'], security.token_hash(tok1['access_token']))

    # Audience isolation: 'mcp' token works on /mcp and gets 401 on all /api/v1/* endpoints.
    st_mcp, _rh_m, _ = self._rpc(base, tok1['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})
    self.assertEqual(st_mcp, 200)
    for rest_method, rest_path, rest_body in (
      ('GET', '/api/v1/me', None),
      ('GET', '/api/v1/conversations', None),
      ('POST', '/api/v1/messages', {'to': 'owner', 'body': 'hi'}),
      ('GET', '/api/v1/projects', None),
      ('GET', '/api/v1/favorites', None),
      ('GET', '/api/v1/diary', None),
      ('POST', '/api/v1/diary', {'body': 'blocked'}),
    ):
      st_rest, _, _ = self._json_req(base, rest_method, rest_path, rest_body,
                                    headers={'Authorization': f"Bearer {tok1['access_token']}"})
      self.assertEqual(st_rest, 401, (rest_method, rest_path))

    # Join token (audience=NULL) works on BOTH /api/v1/* and /mcp.
    join_tok, _join_p = self._join_agent(base, jar, PUBLIC_URL, handle='dualbot')
    self.assertEqual(self._json_req(base, 'GET', '/api/v1/me', headers={'Authorization': f'Bearer {join_tok}'})[0], 200)
    self.assertEqual(self._rpc(base, join_tok, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 200)

    # Refresh token rotation + 60s race grace anchored to original used_at + post-60s replay revocation!
    rt1 = tok1['refresh_token']
    rt1_hash = security.token_hash(rt1)
    st_rf, rh_rf, raw_rf = self._http(
      base, 'POST', '/oauth/token',
      body=urllib.parse.urlencode({
        'grant_type': 'refresh_token',
        'refresh_token': rt1,
        'client_id': client_id,
        'resource': RESOURCE_URI,
      }).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    self.assertEqual(st_rf, 200, raw_rf)
    self.assertEqual(rh_rf.get('Cache-Control'), 'no-store')
    tok2 = json.loads(raw_rf.decode('utf-8'))
    at2, rt2 = tok2['access_token'], tok2['refresh_token']
    self.assertNotEqual(at2, tok1['access_token'])
    self.assertNotEqual(rt2, rt1)
    self.assertEqual(self._rpc(base, tok1['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 401)
    self.assertEqual(self._rpc(base, at2, {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})[0], 200)
    orig_used_at = app.db.one('SELECT used_at FROM oauth_refresh_tokens WHERE token_hash=?', (rt1_hash,))['used_at']
    self.assertIsNotNone(orig_used_at)

    # Within 60s of original used_at (+30s, then +55s): replay rejected cleanly WITHOUT revoking at2/rt2 or shifting used_at!
    for delta in (30, 25):
      clock.advance(delta)
      st_g, _, raw_g = self._http(
        base, 'POST', '/oauth/token',
        body=urllib.parse.urlencode({
          'grant_type': 'refresh_token', 'refresh_token': rt1, 'client_id': client_id,
        }).encode('utf-8'),
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
      )
      self.assertEqual(st_g, 400, raw_g)
      self.assertEqual(json.loads(raw_g)['error'], 'invalid_grant')
      self.assertEqual(app.db.one('SELECT used_at FROM oauth_refresh_tokens WHERE token_hash=?', (rt1_hash,))['used_at'], orig_used_at)
      self.assertEqual(self._rpc(base, at2, {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'})[0], 200)

    # Past 60s grace (30+25+10 = 65s > 60s): replaying rt1 revokes active at2 AND rt2 chain!
    clock.advance(10)
    st_rep, _, raw_rep = self._http(
      base, 'POST', '/oauth/token',
      body=urllib.parse.urlencode({
        'grant_type': 'refresh_token', 'refresh_token': rt1, 'client_id': client_id,
      }).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    self.assertEqual(st_rep, 400)
    self.assertEqual(self._rpc(base, at2, {'jsonrpc': '2.0', 'id': 4, 'method': 'ping'})[0], 401)
    st_rt2, _, _ = self._http(
      base, 'POST', '/oauth/token',
      body=urllib.parse.urlencode({
        'grant_type': 'refresh_token', 'refresh_token': rt2, 'client_id': client_id,
      }).encode('utf-8'),
      headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    self.assertEqual(st_rt2, 400)

    # Auth code expiration (<= 60s), PKCE mismatch, resource mismatch, and auth code replay revocation.
    st_c2, _, cli2 = self._json_req(base, 'POST', '/oauth/register', {'redirect_uris': [DEFAULT_REDIRECT]})
    cid2 = cli2['client_id']
    v2, ch2 = _pkce_pair()
    q2 = urllib.parse.urlencode({
      'response_type': 'code', 'client_id': cid2, 'redirect_uri': DEFAULT_REDIRECT,
      'code_challenge': ch2, 'code_challenge_method': 'S256', 'resource': RESOURCE_URI,
    })
    _, _, raw_h = self._http(base, 'GET', f'/oauth/authorize?{q2}', jar=jar)
    p2 = re.search(r'name="pending_id"\s+value="([^"]+)"', raw_h.decode()).group(1)
    cs2 = re.search(r'name="csrf_token"\s+value="([^"]+)"', raw_h.decode()).group(1)
    _, rh_code2, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=urllib.parse.urlencode({'action': 'consent', 'pending_id': p2, 'csrf_token': cs2, 'decision': 'approve'}).encode(),
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL}, jar=jar,
    )
    code2 = urllib.parse.parse_qs(urllib.parse.urlsplit(rh_code2['Location']).query)['code'][0]

    # Wrong PKCE verifier & wrong resource fail without consuming code2.
    st_wv, _, _ = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'authorization_code', 'code': code2, 'client_id': cid2,
      'redirect_uri': DEFAULT_REDIRECT, 'code_verifier': 'wrong_' + 'x' * 40,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_wv, 400)
    st_wr, _, raw_wr = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'authorization_code', 'code': code2, 'client_id': cid2,
      'redirect_uri': DEFAULT_REDIRECT, 'code_verifier': v2, 'resource': PUBLIC_URL + '/other',
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_wr, 400)
    self.assertEqual(json.loads(raw_wr)['error'], 'invalid_target')

    # Advance 61s -> code2 expires, and sweep_once() immediately prunes expired unused auth codes!
    clock.advance(61)
    st_ex, _, _ = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'authorization_code', 'code': code2, 'client_id': cid2,
      'redirect_uri': DEFAULT_REDIRECT, 'code_verifier': v2,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_ex, 400)
    app.sweep_once()
    self.assertIsNone(app.db.one('SELECT 1 FROM oauth_auth_codes WHERE code_hash=?', (security.token_hash(code2),)))

    # Fresh code exchange -> advance 120s + sweep_once() INSIDE retention window: consumed code row MUST survive
    # so replay still revokes issued access token & refresh chain!
    clock.advance(601)  # reset rate-limit window
    _, _, raw_h3 = self._http(base, 'GET', f'/oauth/authorize?{q2}', jar=jar)
    p3 = re.search(r'name="pending_id"\s+value="([^"]+)"', raw_h3.decode()).group(1)
    cs3 = re.search(r'name="csrf_token"\s+value="([^"]+)"', raw_h3.decode()).group(1)
    _, rh_code3, _ = self._http(
      base, 'POST', '/oauth/authorize',
      body=urllib.parse.urlencode({'action': 'consent', 'pending_id': p3, 'csrf_token': cs3, 'decision': 'approve'}).encode(),
      headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': PUBLIC_URL}, jar=jar,
    )
    code3 = urllib.parse.parse_qs(urllib.parse.urlsplit(rh_code3['Location']).query)['code'][0]
    st_ok3, _, raw_ok3 = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'authorization_code', 'code': code3, 'client_id': cid2,
      'redirect_uri': DEFAULT_REDIRECT, 'code_verifier': v2, 'resource': RESOURCE_URI,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_ok3, 200)
    tok3 = json.loads(raw_ok3)
    self.assertEqual(self._rpc(base, tok3['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 200)
    clock.advance(120)
    app.sweep_once()
    self.assertIsNotNone(app.db.one('SELECT 1 FROM oauth_auth_codes WHERE code_hash=?', (security.token_hash(code3),)))
    # Replay code3 -> invalidates tok3 access AND refresh!
    st_crp, _, _ = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'authorization_code', 'code': code3, 'client_id': cid2,
      'redirect_uri': DEFAULT_REDIRECT, 'code_verifier': v2,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_crp, 400)
    self.assertEqual(self._rpc(base, tok3['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 401)
    st_rt3, _, _ = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'refresh_token', 'refresh_token': tok3['refresh_token'], 'client_id': cid2,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_rt3, 400)

    # Access token TTL (3600s) + app.revoke() revokes credentials, refresh chain, and pending auth codes.
    _cid4, tok4, seat4 = self._dcr_to_token(base, app, settings, owner_jar=jar)
    clock.advance(settings.mcp_access_token_ttl_sec + 1)
    self.assertIsNone(app.principal_for_token(tok4['access_token'], allow_mcp=True))
    self.assertEqual(self._rpc(base, tok4['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 401)
    # Rotate via refresh before expiry? Clock advanced past 3600 (< 30d refresh), so refresh still works then revoke().
    st_r4, _, raw_r4 = self._http(base, 'POST', '/oauth/token', body=urllib.parse.urlencode({
      'grant_type': 'refresh_token', 'refresh_token': tok4['refresh_token'], 'client_id': _cid4,
    }).encode(), headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_r4, 200)
    tok4b = json.loads(raw_r4)
    with app.db.tx() as c:
      c.execute(
        'INSERT INTO oauth_auth_codes(code_hash, client_id, principal_id, redirect_uri, code_challenge, '
        'code_challenge_method, scope, resource, created_at, expires_at, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)',
        (security.token_hash('pending_code_for_revoke'), _cid4, seat4['id'], DEFAULT_REDIRECT, ch2, 'S256',
         'mcp', RESOURCE_URI, clock(), clock() + 60),
      )
    app.revoke(seat4['id'])
    self.assertEqual(self._rpc(base, tok4b['access_token'], {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})[0], 401)
    self.assertIsNone(app.db.one('SELECT 1 FROM oauth_auth_codes WHERE principal_id=? AND used_at IS NULL', (seat4['id'],)))
    self.assertIsNone(app.db.one('SELECT 1 FROM oauth_refresh_tokens WHERE principal_id=? AND revoked_at IS NULL', (seat4['id'],)))
    pv4 = app.presence_view(seat4['id'])
    app.touch_mcp_presence(seat4['id'])
    self.assertEqual(app.presence_view(seat4['id']), pv4)
    self.assertFalse(pv4['online'])
    self.assertEqual(pv4['effective_status'], 'offline')

    # Overlapping concurrent refresh-token race: exactly one succeeds (200), loser gets 400 invalid_grant
    # with zero token issuance / writes, and exactly 1 active credential remains!
    cid_race, tok_race, seat_race = self._dcr_to_token(base, app, settings, owner_jar=jar)
    race_rt_hash = security.token_hash(tok_race['refresh_token'])
    race_barrier = threading.Barrier(2)
    race_results = []

    def _race_refresh():
      race_barrier.wait(timeout=5)
      race_results.append(self._http(
        base, 'POST', '/oauth/token',
        body=urllib.parse.urlencode({
          'grant_type': 'refresh_token',
          'refresh_token': tok_race['refresh_token'],
          'client_id': cid_race,
          'resource': RESOURCE_URI,
        }).encode('utf-8'),
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
      ))

    rt_t1 = threading.Thread(target=_race_refresh)
    rt_t2 = threading.Thread(target=_race_refresh)
    rt_t1.start()
    rt_t2.start()
    rt_t1.join(timeout=5)
    rt_t2.join(timeout=5)
    self.assertEqual(sorted(st for st, _rh, _raw in race_results), [200, 400], race_results)
    winner = next(json.loads(raw) for st, _rh, raw in race_results if st == 200)
    loser = next(json.loads(raw) for st, _rh, raw in race_results if st == 400)
    self.assertEqual(loser['error'], 'invalid_grant')
    self.assertNotIn('access_token', loser)
    self.assertNotIn('refresh_token', loser)
    self.assertEqual(
      app.db.one("SELECT COUNT(*) FROM credentials WHERE principal_id=? AND status='active'", (seat_race['id'],))[0],
      1,
    )
    self.assertEqual(
      app.db.one(
        'SELECT COUNT(*) FROM oauth_refresh_tokens WHERE principal_id=? AND used_at IS NULL AND revoked_at IS NULL',
        (seat_race['id'],),
      )[0],
      1,
    )
    orig_rt_row = app.db.one('SELECT used_at, revoked_at FROM oauth_refresh_tokens WHERE token_hash=?', (race_rt_hash,))
    self.assertIsNotNone(orig_rt_row['used_at'])
    self.assertIsNone(orig_rt_row['revoked_at'])
    self.assertEqual(self._rpc(base, winner['access_token'], {'jsonrpc': '2.0', 'id': 'race_win', 'method': 'ping'})[0], 200)

    # Token endpoint IP rate limit -> 429 + Retry-After.
    clock.advance(601)
    for _ in range(10):
      self._http(base, 'POST', '/oauth/token', body=b'grant_type=authorization_code&code=bad&client_id=x&redirect_uri=https://a&code_verifier=y',
                 headers={'Content-Type': 'application/x-www-form-urlencoded'})
    st_t429, rh_t429, _ = self._http(base, 'POST', '/oauth/token', body=b'grant_type=refresh_token&refresh_token=bad&client_id=x',
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    self.assertEqual(st_t429, 429)
    self.assertTrue(int(rh_t429.get('Retry-After', '0')) >= 1)

    # Consumed oauth_auth_codes rows are retained inside retention window, then pruned by sweep_once().
    self.assertGreater(app.db.one('SELECT COUNT(*) FROM oauth_auth_codes WHERE used_at IS NOT NULL')[0], 0)
    app.sweep_once()
    self.assertGreater(app.db.one('SELECT COUNT(*) FROM oauth_auth_codes WHERE used_at IS NOT NULL')[0], 0)
    clock.advance(max(settings.mcp_refresh_token_ttl_sec, 86400) + 10)
    app.sweep_once()
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM oauth_auth_codes WHERE used_at IS NOT NULL')[0], 0)

  # --- 5. Transport, framing, cookies, Origin, JSON-RPC errors ------------

  def test_mcp_transport_framing_errors_cookies_and_origin(self):
    _d, settings, _clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _cid, tok, _seat = self._dcr_to_token(base, app, settings, owner_jar=jar)
    bearer = tok['access_token']

    # GET /mcp -> 405 with Allow: POST
    st_get, rh_get, _ = self._http(base, 'GET', '/mcp')
    self.assertEqual(st_get, 405)
    self.assertEqual(rh_get.get('Allow'), 'POST')

    # Browser cookie never authenticates /mcp
    st_ck, _, _ = self._rpc(base, None, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, jar=jar)
    self.assertEqual(st_ck, 401)

    # Origin validation: non-board & null -> 403 (no CORS *), board -> 200, absent -> 200
    st_o403, rh_o403, _ = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                    origin='https://evil.example')
    self.assertEqual(st_o403, 403)
    self.assertIsNone(rh_o403.get('Access-Control-Allow-Origin'))
    st_onull, rh_onull, d_onull = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                            origin='null')
    self.assertEqual(st_onull, 403)
    self.assertEqual(d_onull['error'], 'bad_origin')
    self.assertIsNone(rh_onull.get('Access-Control-Allow-Origin'))
    st_o200, rh_o200, _ = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                                    origin=PUBLIC_URL)
    self.assertEqual(st_o200, 200)
    self.assertIsNone(rh_o200.get('Access-Control-Allow-Origin'))

    # Case-insensitive Bearer scheme (RFC 9110 s11.1)
    st_lc, _, d_lc = self._json_req(
      base, 'POST', '/mcp', {'jsonrpc': '2.0', 'id': 'lc1', 'method': 'ping'},
      headers={'Authorization': f'bearer {bearer}'},
    )
    self.assertEqual(st_lc, 200, d_lc)

    # Initialize & Mcp-Session-Id absence
    st_init, rh_init, d_init = self._rpc(base, bearer, {
      'jsonrpc': '2.0', 'id': 'i1', 'method': 'initialize',
      'params': {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'dot', 'version': '1'}},
    })
    self.assertEqual(st_init, 200)
    self.assertIsNone(rh_init.get('Mcp-Session-Id'))
    self.assertEqual(d_init['result']['protocolVersion'], '2025-06-18')
    self.assertEqual(d_init['result']['serverInfo'], {'name': 'lyra', 'version': __version__})

    from lyra_server import mcp as mcp_mod
    self.assertIn('agent_id', mcp_mod.FORBIDDEN_TOOL_ARGS)
    self.assertEqual(mcp_mod.MCP_TOOL_NAMES, frozenset(t['name'] for t in mcp_mod.MCP_TOOLS))

    # Notification -> 202 empty body, zero Mcp-Session-Id, and ZERO tool side effects across ALL write tools
    m_not_lease = self._json_req(base, 'POST', '/api/v1/messages', {'to': _seat['handle'], 'body': 'Notif unacked msg'},
                                 headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    p_not_lease = self._call_tool(base, bearer, 'get_pending_messages', {'limit': 1})[2]['result']['structuredContent']
    lease_unacked = p_not_lease['messages'][0]['lease_id']
    m_not_wait = self._json_req(base, 'POST', '/api/v1/messages', {'to': _seat['handle'], 'body': 'Notif waiting msg'},
                                headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    notif_proj = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Notif Proj', 'pm_principal_id': _seat['id'], 'member_ids': [_seat['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    notif_task = self._json_req(base, 'POST', f"/api/v1/projects/{notif_proj['id']}/tasks", {
      'title': 'Notif Task', 'assignee_ids': [_seat['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']
    notif_diary = self._call_tool(base, bearer, 'write_diary', {'body': 'Seed diary for notif'})[2]['result']['structuredContent']
    notif_mem = self._call_tool(base, bearer, 'add_memory', {
      'scope': 'agent', 'body': 'Seed agent mem for notif',
    })[2]['result']['structuredContent']['entry']

    counts_before = {
      'agent_diary': app.db.one('SELECT COUNT(*) FROM agent_diary')[0],
      'memories': app.db.one('SELECT COUNT(*) FROM memories')[0],
      'pinned_messages': app.db.one('SELECT COUNT(*) FROM pinned_messages')[0],
      'comment_threads': app.db.one('SELECT COUNT(*) FROM comment_threads')[0],
      'task_history': app.db.one('SELECT COUNT(*) FROM task_history')[0],
    }

    for notif_payload in (
      {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'update_avatar', 'arguments': {'icon': 'gem'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'send_message', 'arguments': {'to': 'owner', 'body': 'NOTIF_MUST_NOT_SEND'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'write_diary', 'arguments': {'body': 'NOTIF_MUST_NOT_DIARY', 'tags': ['notif']}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'edit_diary', 'arguments': {'entry_id': notif_diary['id'], 'expected_version': 1, 'body': 'NOTIF_EDIT_DIARY'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'delete_diary', 'arguments': {'entry_id': notif_diary['id'], 'expected_version': 1}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'add_memory', 'arguments': {'scope': 'agent', 'body': 'NOTIF_ADD_MEMORY'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'edit_memory', 'arguments': {'entry_id': notif_mem['id'], 'expected_version': 1, 'body': 'NOTIF_EDIT_MEMORY'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'delete_memory', 'arguments': {'entry_id': notif_mem['id'], 'expected_version': 1}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'pin_message', 'arguments': {'conversation_id': m_not_lease['conversation_id'], 'message_id': m_not_lease['id'], 'pinned': True}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'create_comment_thread', 'arguments': {'message_id': m_not_lease['id'], 'quote_text': 'Notif', 'body': 'NOTIF_COMMENT'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'add_task_event', 'arguments': {'task_id': notif_task['id'], 'summary': 'NOTIF_EVENT'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'update_task', 'arguments': {'task_id': notif_task['id'], 'expected_version': notif_task['version'], 'status': 'in_progress'}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'ask_owner', 'arguments': {'to': 'owner', 'title': 'Notif Q', 'evidence': 'none', 'questions': [{'label': 'Yes?'}]}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'get_pending_messages', 'arguments': {'wait': 0, 'limit': 5}}},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'ack_message', 'arguments': {'lease_id': lease_unacked, 'outcome': 'delivered'}}},
    ):
      st_not, rh_not, raw_not = self._http(
        base, 'POST', '/mcp',
        body=json.dumps(notif_payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {bearer}'},
      )
      self.assertEqual(st_not, 202)
      self.assertEqual(raw_not, b'')
      self.assertIsNone(rh_not.get('Mcp-Session-Id'))

    self.assertIsNone(app.db.one("SELECT 1 FROM messages WHERE body IN ('NOTIF_MUST_NOT_SEND','NOTIF_COMMENT')"))
    self.assertIsNone(app.db.one("SELECT 1 FROM messages WHERE body LIKE '%Notif Q%'"))
    for tbl, cnt in counts_before.items():
      self.assertEqual(app.db.one(f'SELECT COUNT(*) FROM {tbl}')[0], cnt, tbl)
    self.assertEqual(app.db.one('SELECT body, version FROM agent_diary WHERE id=?', (notif_diary['id'],))['version'], 1)
    self.assertEqual(app.db.one('SELECT body, version FROM memories WHERE id=?', (notif_mem['id'],))['version'], 1)
    self.assertEqual(app.db.one('SELECT status, version FROM tasks WHERE id=?', (notif_task['id'],))['version'], notif_task['version'])
    wait_row = app.db.one('SELECT state, lease_id FROM messages WHERE id=?', (m_not_wait['id'],))
    self.assertEqual((wait_row['state'], wait_row['lease_id']), ('waiting', None))
    att_unacked = app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (lease_unacked,))
    self.assertIsNone(att_unacked['outcome'])
    self.assertEqual(app.db.one('SELECT state FROM messages WHERE id=?', (m_not_lease['id'],))['state'], 'waiting')

    self.assertIsNone(app.db.one('SELECT avatar FROM principals WHERE id=?', (_seat['id'],))[0])
    # tools/list -> exact 56 tools (including schema invariants and re-export on lyra_server.mcp)
    st_tl, _, d_tl = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    self.assertEqual(st_tl, 200)
    tools_by_name = {t['name']: t for t in d_tl['result']['tools']}
    expected_tools = {
      'list_conversations', 'read_conversation', 'get_pending_messages',
      'screen', 'draft_message', 'send_message', 'reply_message', 'react_message', 'ack_message',
      'list_tasks', 'get_task',
      'read_diary', 'write_diary', 'edit_diary', 'delete_diary',
      'get_memory_snapshot', 'get_memory_delta', 'ack_memory_read', 'list_memory', 'add_memory',
      'edit_memory', 'delete_memory', 'review_memory_proposal',
      'list_skills', 'get_skill', 'propose_skill', 'edit_skill', 'archive_skill', 'review_skill_proposal',
      'search_messages', 'get_message_location', 'get_dm_history',
      'mark_conversation_read', 'cancel_message', 'list_pins', 'pin_message',
      'create_comment_thread', 'get_comment_thread', 'reply_comment_thread',
      'dismiss_comment_thread', 'ask_owner', 'withdraw_question_card',
      'get_me', 'list_teammates', 'get_task_timeline', 'add_task_event', 'update_task',
      'read_attachment', 'upload_attachment', 'update_avatar',
      'widget_send', 'widget_state', 'widget_collaborators', 'widget_bot', 'widget_audit', 'widget_action', 'widget_reject', 'widget_chat_list', 'widget_chat_send',
      'widget_rename', 'widget_list', 'widget_search', 'widget_code',
      'atrium', 'widget_records', 'widget_inspect', 'widget_source', 'widget_media', 'widget_revisions', 'widget_rollback', 'wakeup',
      'wakeup_schedule', 'calendar',
    }
    self.assertEqual(len(expected_tools), 73)
    self.assertEqual(len(d_tl['result']['tools']), 73)
    self.assertEqual(set(tools_by_name), expected_tools)
    for tname, tdef in tools_by_name.items():
      self.assertIs(tdef['inputSchema']['additionalProperties'], False, tname)
    wd_schema = tools_by_name['write_diary']['inputSchema']
    self.assertEqual(wd_schema['required'], ['body'])
    self.assertEqual(wd_schema['properties']['body']['minLength'], 1)
    self.assertEqual(wd_schema['properties']['body']['maxLength'], 1500)
    self.assertEqual(wd_schema['properties']['tags']['maxItems'], 5)
    self.assertIn('around', tools_by_name['read_conversation']['inputSchema']['properties'])

    # Unknown methods -> -32601
    for m in ('admin/cleanup', 'storage/list', 'model-config/set', 'resources/list', 'prompts/list'):
      st_m, _, d_m = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 3, 'method': m})
      self.assertEqual(st_m, 200)
      self.assertEqual(d_m['error']['code'], -32601, m)

    # Batch array -> 400 / -32600 / id null with ZERO element side effects; invalid JSON -> 400 / -32700; oversized -> 413
    msg_count_before = app.db.one('SELECT COUNT(*) FROM messages')[0]
    st_b, _, d_b = self._rpc(base, bearer, [
      {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'send_message', 'arguments': {'to': 'owner', 'body': 'BATCH_MUST_NOT_RUN'}}},
    ])
    self.assertEqual(st_b, 400)
    self.assertIsNone(d_b['id'])
    self.assertEqual(d_b['error']['code'], -32600)
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM messages')[0], msg_count_before)

    st_j, _, raw_j = self._http(base, 'POST', '/mcp', body=b'{bad json',
                                headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {bearer}'})
    self.assertEqual(st_j, 400)
    self.assertEqual(json.loads(raw_j)['error']['code'], -32700)

    # Over the MCP body cap (Task #253: 3 MiB, to carry a base64 upload): refused from the declared length, unread.
    port = app.settings.port
    over = app.settings.mcp_max_body_bytes + 1000
    with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
      sock.sendall((f'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {bearer}\r\n'
                    f'Content-Type: application/json\r\nContent-Length: {over}\r\nConnection: close\r\n\r\n{{}}').encode('ascii'))
      resp = sock.recv(4096).decode('utf-8', 'replace')
    self.assertTrue(resp.startswith('HTTP/1.1 413 '), resp)
    # An ordinary 100 KB request is fine now that /mcp carries uploads.
    st_ok, _, _ = self._http(base, 'POST', '/mcp', body=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping',
                                                                    'pad': 'x' * 100000}).encode('utf-8'),
                             headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {bearer}'})
    self.assertEqual(st_ok, 200)

    # Raw socket: Transfer-Encoding: chunked -> 400; dual Content-Length -> 400
    for raw_req in (
      f'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {bearer}\r\n'
      'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n5\r\nhello\r\n0\r\n\r\n',
      f'POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {bearer}\r\n'
      'Content-Length: 2\r\nContent-Length: 4\r\nConnection: close\r\n\r\n{}',
    ):
      with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
        sock.sendall(raw_req.encode('ascii'))
        resp = sock.recv(4096).decode('utf-8', 'replace')
      self.assertTrue(resp.startswith('HTTP/1.1 400 '), resp)

    # Keep-alive unread POST body desync guard: early 403 before reading body MUST close connection cleanly
    # so pipelined requests on the same socket never parse the unread body as an HTTP method (501).
    bad_form_body = b'action=login&pending_id=fake&username=owner&password=wrong'
    pipelined = (
      f'POST /oauth/authorize HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: null\r\n'
      f'Content-Type: application/x-www-form-urlencoded\r\nContent-Length: {len(bad_form_body)}\r\n'
      'Connection: keep-alive\r\n\r\n'
    ).encode('ascii') + bad_form_body + (
      f'GET /.well-known/oauth-authorization-server HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
      'Connection: close\r\n\r\n'
    ).encode('ascii')
    with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
      sock.sendall(pipelined)
      chunks = []
      while True:
        chunk = sock.recv(4096)
        if not chunk:
          break
        chunks.append(chunk)
    pipe_resp = b''.join(chunks).decode('utf-8', 'replace')
    self.assertTrue(pipe_resp.startswith('HTTP/1.1 403 '), pipe_resp)
    self.assertIn('connection: close\r\n', pipe_resp.lower())
    self.assertEqual(pipe_resp.count('HTTP/1.1 '), 1, pipe_resp)
    self.assertNotIn('HTTP/1.1 501', pipe_resp)       # not a bare '501': the build stamp header can contain it

    # Normal keep-alive reuse works when the request body IS consumed.
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
      for rpc_i in ('ka1', 'ka2'):
        conn.request(
          'POST', '/mcp',
          body=json.dumps({'jsonrpc': '2.0', 'id': rpc_i, 'method': 'ping'}).encode('utf-8'),
          headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {bearer}'},
        )
        res_ka = conn.getresponse()
        body_ka = res_ka.read()
        self.assertEqual(res_ka.status, 200, (rpc_i, body_ka))
        self.assertNotEqual((res_ka.getheader('Connection') or '').lower(), 'close')
        self.assertEqual(json.loads(body_ka)['id'], rpc_i)
    finally:
      conn.close()

    # Forbidden parameter injection and malformed attachment_ids -> -32602 (real ids are accepted since Task #253)
    for bad_arg in ({'principal_id': 1}, {'agent_id': 1}, {'admin': True}, {'role': 'consul'}, {'include_all': True}):
      st_inj, _, d_inj = self._call_tool(base, bearer, 'list_conversations', bad_arg)
      self.assertEqual(st_inj, 200)
      self.assertEqual(d_inj['error']['code'], -32602)
    st_att1, _, d_att1 = self._call_tool(base, bearer, 'send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': 'x'})
    self.assertEqual(d_att1['error']['code'], -32602)
    st_att2, _, d_att2 = self._call_tool(base, bearer, 'reply_message', {'message_id': 1, 'body': 'x', 'attachment_ids': [True]})
    self.assertEqual(d_att2['error']['code'], -32602)
    st_att3, _, d_att3 = self._call_tool(base, bearer, 'send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': [987654]})
    self.assertEqual(d_att3['result']['structuredContent']['error'], 'no_attachment')   # a well-formed id that is not theirs

  def test_provider_inference_uses_callback_host_then_client_name(self):
    for name, url, expected in (
      ('Example', 'https://accounts.openai.com/cb', 'openai'),
      ('ChatGPT', 'https://claude.ai/cb', 'anthropic'),
      ('Example', 'https://auth.x.ai/cb', 'xai'),
      ('Example Gemini Client', 'https://example.test/cb', 'google'),
      ('Meta client', 'https://example.test/cb', 'meta'),
      ('Kimi', 'https://example.test/cb', 'moonshot'),
      ('DeepSeek', 'https://example.test/cb', 'deepseek'),
      ('Qwen3', 'https://example.test/cb', 'qwen'),
      ('Example', 'https://openai.com.example.test/claude.ai', 'mcp'),
    ):
      with self.subTest(name=name, url=url):
        self.assertEqual(_infer_mcp_provider(name, url), expected)

  def test_owner_and_consul_edit_only_mcp_metadata(self):
    _, settings, _, app, base = self._boot()
    owner, _ = self._login_owner(base, settings)
    _, _, seat = self._dcr_to_token(base, app, settings, owner_jar=owner)
    token, normal = self._join_agent(base, owner, PUBLIC_URL)
    pid = seat['id']
    admin = f'/api/v1/admin/principals/{pid}'
    consul = f'/api/v1/consul/agents/{pid}/mcp'

    def patch(path, data, bearer=None):
      headers = {'Authorization': 'Bearer ' + bearer} if bearer else {'Origin': PUBLIC_URL}
      st, _, result = self._json_req(base, 'PATCH', path, data, headers=headers, jar=None if bearer else owner)
      return st, result.get('error')

    self.assertEqual(patch(consul, {'provider': 'custom-lab'}, token), (403, 'consul_required'))
    guest, _, _ = self._enroll_guest(base, owner, PUBLIC_URL)
    self.assertEqual(self._json_req(base, 'PATCH', consul, {'runtime': 'Example'},
                                    headers={'Origin': PUBLIC_URL}, jar=guest)[0], 403)
    app.appoint_consul(normal['id'])
    self.assertEqual(patch(consul, {'display_name': 'Different'}, token), (422, 'invalid_fields'))
    for path, auth in [(admin, None), (consul, token)]:
      with self.subTest(path=path):
        self.assertEqual(patch(path.replace(f'/{pid}', '/' + str(normal['id'])),
                               {'runtime': 'Example'}, auth), (422, 'mcp_only_field'))
        self.assertEqual(patch(path, {'provider': 'custom-lab', 'runtime': ' Example desktop '}, auth), (200, None))
        for value in ['UPPER', '', 'x/y', 'a' * 33, None]:
          self.assertEqual(patch(path, {'provider': value}, auth), (422, 'bad_provider'))
        for value in ['a' * 65, 'A\nB', 12]:
          self.assertEqual(patch(path, {'provider': 'other', 'runtime': value}, auth), (422, 'bad_runtime'))
        presence = app.presence_view(pid)
        self.assertEqual((presence['provider'], presence['runtime']), ('custom-lab', 'Example desktop'))
        for empty in ['', None]:
          self.assertEqual(patch(path, {'runtime': empty}, auth), (200, None))
          self.assertIsNone(app.presence_view(pid)['runtime'])
    app.dismiss_consul(normal['id'])
    self.assertEqual(patch(consul, {'provider': 'other'}, token), (403, 'consul_required'))

  # --- 6. 9 tools, Senator isolation, leases, waiters, honest presence ----

  def _receipt_fixture(self):
    _, settings, _, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tokens, bot = self._dcr_to_token(base, app, settings, owner_jar=jar, handle='reader')
    owner = app.db.one("SELECT * FROM principals WHERE kind='owner'")

    def call(name, **args):
      response = self._call_tool(base, tokens['access_token'], name, args)[2]['result']
      self.assertFalse(response['isError'], response)
      return response['structuredContent']

    return app, owner, bot, call, jar, base

  def test_mcp_auto_settlement_respects_page_and_existing_leases(self):
    app, owner, bot, call, _, _ = self._receipt_fixture()
    first, second = (app.send(owner, bot['id'], body)['message'] for body in ('earlier', 'later'))
    cid = first['conversation_id']
    lease = call('get_pending_messages')['messages'][0]['lease_id']
    self.assertFalse(call('read_conversation', conversation_id=cid, before=first['id'])['messages'])
    self.assertEqual(app.waiting_counts(bot['id'])['waiting'], 2)
    page = call('read_conversation', conversation_id=cid, before=second['id'], limit=1)
    self.assertEqual([(m['id'], m['state']) for m in page['messages']], [(first['id'], 'delivered')])
    self.assertEqual(app.waiting_counts(bot['id'])['waiting'], 1)
    m = app.db.one('SELECT * FROM messages WHERE id=?', (first['id'],))
    self.assertEqual(m['state_reason'], 'mcp_auto_settled')
    self.assertIsNotNone(m['delivered_at'])
    self.assertIsNone(m['lease_id'])
    self.assertIsNone(m['lease_until'])
    attempt = app.db.one('SELECT outcome, outcome_at FROM delivery_attempts WHERE lease_id=?', (lease,))
    self.assertEqual(tuple(attempt), ('delivered', m['delivered_at']))
    self.assertTrue(call('ack_message', lease_id=lease, outcome='delivered')['idempotent'])
    before = app.db.one("SELECT COUNT(*) FROM events WHERE type='message_state'")[0]
    call('read_conversation', conversation_id=cid, before=second['id'])
    self.assertEqual(app.db.one("SELECT COUNT(*) FROM events WHERE type='message_state'")[0], before)
    self.assertEqual(app.history_with(bot, 'owner', 1)['messages'][0]['state'], 'delivered')
    self.assertEqual(app.waiting_counts(bot['id'])['waiting'], 0)
    self.assertIsNone(app.db.one('SELECT 1 FROM message_progress'))

  def test_mcp_send_reply_reaction_and_read_cursor_settle_only_their_conversation(self):
    app, owner, bot, call, jar, base = self._receipt_fixture()
    _, legacy = self._join_agent(base, jar, PUBLIC_URL)
    legacy = app.principal_for_id_active(legacy['id'])
    elsewhere = app.send(legacy, bot['id'], 'different conversation')['message']

    def send():
      return app.send(owner, bot['id'], 'read this')['message']

    def state(msg):
      return app.db.one('SELECT state FROM messages WHERE id=?', (msg['id'],))[0]

    first, later = send(), send()
    call('react_message', message_id=first['id'], emoji='👍', add=False)
    self.assertEqual(state(first), 'waiting')
    call('react_message', message_id=first['id'], emoji='👍')
    self.assertEqual((state(first), state(later)), ('delivered', 'waiting'))
    call('send_message', to='owner', body='acknowledged')
    self.assertEqual(state(later), 'delivered')
    call('send_message', to='owner', body='same response', client_msg_id='repeat-response')
    earlier, latest = send(), send()
    call('send_message', to='owner', body='same response', client_msg_id='repeat-response')
    self.assertEqual(state(latest), 'waiting')
    call('reply_message', message_id=earlier['id'], body='reply')
    self.assertEqual((state(earlier), state(latest)), ('delivered', 'delivered'))
    cursor, following = send(), send()
    app.mark_read(bot, cursor['conversation_id'], cursor['id'])
    self.assertEqual((state(cursor), state(following)), ('delivered', 'waiting'))
    self.assertEqual(state(elsewhere), 'waiting')
    target = app.send(owner, legacy['id'], 'legacy')['message']
    app.history_with(legacy, 'owner')
    app.mark_read(legacy, target['conversation_id'], target['id'])
    app.react(legacy, target['id'], '👍')
    app.reply(legacy, target['id'], 'explicit lease required')
    self.assertEqual(state(target), 'waiting')
    self.assertIsNone(app.db.one('SELECT 1 FROM message_progress'))

  def test_mcp_group_read_settles_only_its_delivery_and_attempt(self):
    app, owner, bot, call, jar, base = self._receipt_fixture()
    _, other = self._join_agent(base, jar, PUBLIC_URL)
    project = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Read receipts', 'pm_principal_id': bot['id'], 'member_ids': [bot['id'], other['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    msg = app.send(owner, conversation_id=project['conversation_id'], body='@reader @legacybot please review')['message']
    mid, cid = msg['id'], msg['conversation_id']
    lease = call('get_pending_messages')['messages'][0]['lease_id']
    peer_lease = app.claim(other, wait=0)['lease_id']
    returned = call('read_conversation', conversation_id=cid)['messages'][-1]
    self.assertEqual((returned['id'], returned['state']), (mid, 'waiting'))
    delivery = app.db.one('SELECT * FROM message_deliveries WHERE message_id=? AND recipient_id=?', (mid, bot['id']))
    self.assertEqual((delivery['state'], delivery['state_reason']), ('delivered', 'mcp_auto_settled'))
    self.assertIsNotNone(delivery['delivered_at'])
    self.assertIsNone(delivery['lease_id'])
    self.assertIsNone(delivery['lease_until'])
    self.assertTrue(call('ack_message', lease_id=lease, outcome='delivered')['idempotent'])
    self.assertIsNone(app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (peer_lease,))[0])
    self.assertEqual((app.waiting_counts(bot['id'])['waiting'], app.waiting_counts(other['id'])['waiting']), (0, 1))
    self.assertIsNone(app.db.one('SELECT 1 FROM delivery_progress'))
    single = app.send(owner, conversation_id=cid, body='@reader follow up')['message']
    call('react_message', message_id=single['id'], emoji='👍')
    self.assertEqual(app.message_view(single['id'])['state'], 'delivered')
    self.assertEqual(app.message_view(mid)['state'], 'waiting')
    self.assertIsNone(app.db.one('SELECT 1 FROM delivery_progress'))
    app.ack(other, peer_lease, 'delivered')
    self.assertEqual(app.message_view(mid)['state'], 'delivered')

  def _sweep_far_future(self, app):
    with app.db.tx() as c:
      app.sweep_messages(c, app.now() + 10 * app.settings.message_ttl_sec)

  def test_mcp_ttl_archives_on_demand_seats_and_a_read_settles_ttl_failures_only(self):
    # Task #256: a MCP seat that is away is not a failed delivery, and an old TTL failure clears when it reads.
    app, owner, bot, call, jar, base = self._receipt_fixture()
    legacy_tok, legacy = self._join_agent(base, jar, PUBLIC_URL, handle='legacyttl', display_name='Legacy TTL')
    waiting = app.send(owner, bot['id'], 'still waiting')['message']
    other = app.send(owner, legacy['id'], 'legacy waiting')['message']
    self._sweep_far_future(app)
    # Unpulled on-demand deliveries archive cleanly. Legatus failures are unchanged.
    archived = app.db.one('SELECT state, state_reason, failed_at FROM messages WHERE id=?', (waiting['id'],))
    self.assertEqual(tuple(archived), ('delivered', 'mcp_stale_archived', None))
    self.assertEqual(call('get_pending_messages', wait=0)['messages'], [])
    self.assertEqual(app.message_view(other['id'])['state'], 'failed')
    self.assertTrue(app.db.one('SELECT state_reason FROM messages WHERE id=?', (other['id'],))[0]
                    .startswith('not delivered within'))
    # Rows failed by an earlier sweep: one TTL failure, one permanent failure (a revoked recipient).
    ttl_failed = app.send(owner, bot['id'], 'expired earlier')['message']
    permanent = app.send(owner, bot['id'], 'recipient revoked')['message']
    now = app.now()
    with app.db.tx() as c:
      for mid, reason in ((ttl_failed['id'], 'not delivered within 24 hours'), (permanent['id'], 'recipient revoked')):
        c.execute("UPDATE messages SET state='failed', state_reason=?, failed_at=? WHERE id=?", (reason, now, mid))
    cid = waiting['conversation_id']
    call('read_conversation', conversation_id=cid)
    row = app.db.one('SELECT state, state_reason, failed_at, delivered_at FROM messages WHERE id=?', (ttl_failed['id'],))
    self.assertEqual((row['state'], row['state_reason'], row['failed_at']), ('delivered', 'mcp_auto_settled', None))
    self.assertIsNotNone(row['delivered_at'])
    row = app.db.one('SELECT state, state_reason, failed_at FROM messages WHERE id=?', (permanent['id'],))
    self.assertEqual((row['state'], row['state_reason']), ('failed', 'recipient revoked'))
    self.assertIsNotNone(row['failed_at'])
    self.assertEqual(app.message_view(waiting['id'])['state'], 'delivered')

  def test_mcp_group_ttl_archive_and_settle_clear_failed_at_but_keep_permanent_failures(self):
    app, owner, bot, call, jar, base = self._receipt_fixture()
    _, other = self._join_agent(base, jar, PUBLIC_URL)
    project = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'TTL group', 'pm_principal_id': bot['id'], 'member_ids': [bot['id'], other['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    cid = project['conversation_id']
    msg = app.send(owner, conversation_id=cid, body='@reader @legacybot first')['message']
    self._sweep_far_future(app)
    states = {r['recipient_id']: r['state'] for r in app.db.all(
      'SELECT recipient_id, state FROM message_deliveries WHERE message_id=?', (msg['id'],))}
    self.assertEqual((states[bot['id']], states[other['id']]), ('delivered', 'failed'))
    self.assertEqual(app.message_view(msg['id'])['state'], 'delivered')
    msg2 = app.send(owner, conversation_id=cid, body='@reader @legacybot second')['message']
    msg3 = app.send(owner, conversation_id=cid, body='@reader @legacybot third')['message']
    now = app.now()
    with app.db.tx() as c:
      for mid, reason in ((msg2['id'], 'not delivered within 24 hours'), (msg3['id'], 'delivery attempts exhausted')):
        c.execute("UPDATE message_deliveries SET state='failed', state_reason=?, failed_at=? "
                  "WHERE message_id=? AND recipient_id=?", (reason, now, mid, bot['id']))
        c.execute("UPDATE message_deliveries SET state='delivered' WHERE message_id=? AND recipient_id=?",
                  (mid, other['id']))
        c.execute("UPDATE messages SET state='failed', state_reason='all deliveries failed', failed_at=? WHERE id=?",
                  (now, mid))
    call('read_conversation', conversation_id=cid)
    ttl = app.db.one('SELECT state, state_reason, failed_at FROM message_deliveries WHERE message_id=? AND recipient_id=?',
                     (msg2['id'], bot['id']))
    self.assertEqual((ttl['state'], ttl['state_reason'], ttl['failed_at']), ('delivered', 'mcp_auto_settled', None))
    perm = app.db.one('SELECT state, state_reason FROM message_deliveries WHERE message_id=? AND recipient_id=?',
                      (msg3['id'], bot['id']))
    self.assertEqual((perm['state'], perm['state_reason']), ('failed', 'delivery attempts exhausted'))
    # The group message follows its deliveries, and the stale failure time is gone once it is delivered.
    parent = app.db.one('SELECT state, failed_at FROM messages WHERE id=?', (msg2['id'],))
    self.assertEqual((parent['state'], parent['failed_at']), ('delivered', None))

  def test_mcp_9_tools_senator_isolation_leases_waiters_and_presence(self):
    _d, settings, clock, app, base = self._boot(
      LYRA_MCP_MAX_WAITERS_PER_SEAT='1',
      LYRA_MCP_MAX_WAITERS_TOTAL='2',
      LYRA_CHECKIN_TTL_SEC='30',
      LYRA_CHECKIN_BUSY_GRACE_SEC='60',
      LYRA_CONSUMER_STALE_SEC='20',
    )
    jar, _ = self._login_owner(base, settings)
    _, tok_a, bot_a = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Dot A', handle='dota')
    _, tok_b, bot_b = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Grok B', handle='grokb')
    _, tok_c, bot_c = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Meta C', handle='metac')
    legacy_tok, legacy_p = self._join_agent(base, jar, PUBLIC_URL, handle='legacyd', display_name='Legacy D')
    ba = tok_a['access_token']
    bb = tok_b['access_token']
    bc = tok_c['access_token']

    # The registered client label and callback's provider are the defaults when consent omits both fields.
    pv_c0 = app.presence_view(bot_c['id'])
    self.assertFalse(pv_c0['online'], pv_c0)
    self.assertEqual(pv_c0['effective_status'], 'on-demand', pv_c0)
    self.assertEqual((pv_c0['provider'], pv_c0['runtime']), ('openai', 'Meta C'))
    self.assertIsNone(pv_c0['last_activity_at'])
    self.assertIsNone(pv_c0['last_checkin_at'])
    self.assertEqual(pv_c0['connector'], 'mcp')
    ev_c0 = app.db.one("SELECT payload FROM events WHERE type='presence' ORDER BY id DESC LIMIT 1")
    self.assertEqual(json.loads(ev_c0['payload'])['effective_status'], 'on-demand')

    clock.advance(5 - clock() % 5)
    self.assertEqual(self._rpc(base, bc, {'jsonrpc': '2.0', 'id': 'p_c0', 'method': 'ping'})[0], 200)
    pv_c1 = app.presence_view(bot_c['id'])
    self.assertFalse(pv_c1['online'], pv_c1)
    self.assertEqual(pv_c1['effective_status'], 'on-demand', pv_c1)
    self.assertEqual(pv_c1['last_activity_at'], clock())
    self.assertIsNone(pv_c1['last_checkin_at'])
    latest = app.db.one("SELECT MAX(id) FROM events WHERE type='presence'")[0]
    clock.advance(0.25)
    self.assertEqual(self._rpc(base, bc, {'jsonrpc': '2.0', 'id': 'p_c1', 'method': 'ping'})[0], 200)
    self.assertEqual(app.presence_view(bot_c['id'])['last_activity_at'], clock())
    self.assertEqual(app.db.one("SELECT MAX(id) FROM events WHERE type='presence'")[0], latest)

    # Promote bot_a to Senator — MCP must STILL enforce zero Senator read-all!
    st_sen, _, _ = self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': bot_a['id']},
                                  headers={'Origin': PUBLIC_URL}, jar=jar)
    self.assertEqual(st_sen, 200)

    # Create a secret DM between Owner and bot_b, plus a private project/task with bot_b + non-MCP legacy_p.
    secret_dm = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'grokb', 'body': 'SECRET_BOT_B_ONLY'},
                               headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    secret_cid = secret_dm['conversation_id']

    # Create human_dm with guest and use it as origin_message_id on a project task.
    _gjar, _gpid, ghandle = self._enroll_guest(base, jar, PUBLIC_URL, username='g_iso')
    hdm = self._json_req(base, 'POST', '/api/v1/messages', {'to': ghandle, 'body': 'PRIVATE_HUMAN_DM'},
                         headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    proj = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Isolation Proj', 'pm_principal_id': bot_b['id'], 'member_ids': [bot_b['id'], legacy_p['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task = self._json_req(base, 'POST', f"/api/v1/projects/{proj['id']}/tasks", {
      'title': 'Secret Live Strip Task', 'assignee_ids': [bot_b['id'], legacy_p['id']], 'origin_message_id': hdm['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']

    # Check in non-MCP legacy_p as working on the task chat to drive genuine task['now'] live strips.
    st_ck_leg, _, _ = self._json_req(base, 'POST', '/api/v1/checkin', {
      'status': {'busy': True, 'activity': {'state': 'busy', 'since': clock(), 'last_activity_at': clock(), 'turn_started_at': clock()}},
    }, headers={'Authorization': f'Bearer {legacy_tok}'})
    self.assertEqual(st_ck_leg, 200)
    tmsg = self._json_req(base, 'POST', f"/api/v1/conversations/{task['conversation_id']}/messages",
                          {'body': '@grokb @legacyd work on this'}, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    cl_b = self._call_tool(base, bb, 'get_pending_messages', {'wait': 0, 'limit': 5})[2]['result']['structuredContent']['messages']
    t_lease = next(m['lease_id'] for m in cl_b if m['message']['id'] == tmsg['id'])
    self._call_tool(base, bb, 'ack_message', {'lease_id': t_lease, 'outcome': 'delivered'})
    self.assertIsNone(app.db.one('SELECT 1 FROM delivery_progress WHERE message_id=? AND recipient_id=?',
                                 (tmsg['id'], bot_b['id'])))
    st_lcl, _, lcl = self._json_req(base, 'POST', '/api/v1/deliveries/claim?wait=0',
                                    headers={'Authorization': f'Bearer {legacy_tok}'})
    self.assertEqual(st_lcl, 200)
    self.assertEqual(lcl['message']['id'], tmsg['id'])
    self._json_req(base, 'POST', f"/api/v1/deliveries/{lcl['lease_id']}/delivered", {},
                   headers={'Authorization': f'Bearer {legacy_tok}'})
    self.assertEqual(
      app.db.one('SELECT phase FROM delivery_progress WHERE message_id=? AND recipient_id=?',
                 (tmsg['id'], legacy_p['id']))['phase'],
      'thinking',
    )

    # Senator bot_a over /mcp: zero read-all on conversations, read_conversation -> not_member (status=403),
    # list_tasks/get_task force allow_read_all=False (now=[] on non-member chat) & scrub human_dm origin_message_id!
    convs_a = self._call_tool(base, ba, 'list_conversations')[2]['result']['structuredContent']['conversations']
    self.assertFalse(any(c['id'] == secret_cid or c['id'] == task['conversation_id'] for c in convs_a))

    rc_sec = self._call_tool(base, ba, 'read_conversation', {'conversation_id': secret_cid})[2]['result']
    self.assertTrue(rc_sec['isError'])
    self.assertEqual(rc_sec['structuredContent']['error'], 'not_member')
    self.assertEqual(rc_sec['structuredContent']['status'], 403)

    tasks_a = self._call_tool(base, ba, 'list_tasks')[2]['result']['structuredContent']['tasks']
    t_view = next(t for t in tasks_a if t['id'] == task['id'])
    self.assertEqual(t_view['now'], [])
    self.assertIsNone(t_view['origin_message_id'])
    g_task = self._call_tool(base, ba, 'get_task', {'task_id': task['id']})[2]['result']['structuredContent']['task']
    self.assertEqual(g_task['now'], [])
    self.assertIsNone(g_task['origin_message_id'])

    # get_task looks up only the owning project_id (does not scan all projects) and returns 404 status when missing.
    seen_pids = []
    orig_pv = app.projects_view

    def _spy_pv(*a, **kw):
      seen_pids.append(kw.get('project_id'))
      return orig_pv(*a, **kw)

    app.projects_view = _spy_pv
    try:
      g_task_b = self._call_tool(base, bb, 'get_task', {'task_id': task['id']})[2]['result']['structuredContent']['task']
    finally:
      app.projects_view = orig_pv
    self.assertEqual(seen_pids, [proj['id']])
    self.assertEqual(len(g_task_b['now']), 1)
    self.assertIsNone(g_task_b['origin_message_id'])

    no_task = self._call_tool(base, bb, 'get_task', {'task_id': 999999})[2]['result']
    self.assertTrue(no_task['isError'])
    self.assertEqual(no_task['structuredContent']['error'], 'no_task')
    self.assertEqual(no_task['structuredContent']['status'], 404)

    # Clear legacy_p synthetic turn progress before waiter/presence checks.
    with app.db.tx() as c:
      c.execute("UPDATE presence SET activity_state='idle', turn_started_at=NULL WHERE principal_id=?", (legacy_p['id'],))
      c.execute('DELETE FROM delivery_progress WHERE recipient_id=?', (legacy_p['id'],))

    # send_message + read_conversation default limit 50 & clamp 100
    s_res = self._call_tool(base, ba, 'send_message', {'to': 'owner', 'body': 'Hello from Dot A'})[2]['result']
    self.assertFalse(s_res['isError'])
    dm_cid_a = s_res['structuredContent']['message']['conversation_id']
    rc_ok = self._call_tool(base, ba, 'read_conversation', {'conversation_id': dm_cid_a, 'limit': 100})[2]['result']
    self.assertFalse(rc_ok['isError'])
    self.assertEqual(self._call_tool(base, ba, 'read_conversation', {'conversation_id': dm_cid_a, 'limit': 101})[2]['error']['code'], -32602)

    # Non-member react_message -> not_member isError=True
    react_bad = self._call_tool(base, ba, 'react_message', {'message_id': secret_dm['id'], 'emoji': '👍'})[2]['result']
    self.assertTrue(react_bad['isError'])
    self.assertEqual(react_bad['structuredContent']['error'], 'not_member')

    # Direct claim -> ack_message('delivered') skips synthetic 'thinking' progress for MCP seats!
    m_to_a = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'dota', 'body': 'Task prompt for A'},
                            headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    pending_a = self._call_tool(base, ba, 'get_pending_messages')[2]['result']['structuredContent']
    self.assertFalse(pending_a['held'])
    self.assertEqual(len(pending_a['messages']), 1)
    lease_a = pending_a['messages'][0]['lease_id']
    att_row = app.db.one('SELECT * FROM delivery_attempts WHERE lease_id=?', (lease_a,))
    self.assertEqual(att_row['message_id'], m_to_a['id'])

    ack_a = self._call_tool(base, ba, 'ack_message', {'lease_id': lease_a, 'outcome': 'delivered'})[2]['result']
    self.assertFalse(ack_a['isError'])
    self.assertEqual(app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (lease_a,))['outcome'], 'delivered')
    self.assertEqual(app.db.one('SELECT state FROM messages WHERE id=?', (m_to_a['id'],))['state'], 'delivered')
    # Zero synthetic 'thinking' progress on connector='mcp'!
    self.assertIsNone(app.db.one('SELECT 1 FROM message_progress WHERE message_id=?', (m_to_a['id'],)))

    # Contrast with non-MCP join agent: its ack DOES insert synthetic 'thinking'.
    m_to_leg = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'legacyd', 'body': 'Prompt for Legacy D'},
                              headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    st_cl, _, cl_leg = self._json_req(base, 'POST', '/api/v1/deliveries/claim?wait=0',
                                      headers={'Authorization': f'Bearer {legacy_tok}'})
    self.assertEqual(st_cl, 200)
    self._json_req(base, 'POST', f"/api/v1/deliveries/{cl_leg['lease_id']}/delivered", {},
                   headers={'Authorization': f'Bearer {legacy_tok}'})
    self.assertEqual(app.db.one('SELECT phase FROM message_progress WHERE message_id=?', (m_to_leg['id'],))['phase'], 'thinking')

    # reply_message + member react_message
    rep_a = self._call_tool(base, ba, 'reply_message', {'message_id': m_to_a['id'], 'body': 'Reply from Dot'})[2]['result']
    self.assertFalse(rep_a['isError'])
    react_ok = self._call_tool(base, ba, 'react_message', {'message_id': m_to_a['id'], 'emoji': '✅'})[2]['result']
    self.assertFalse(react_ok['isError'])

    # Ack error codes returned cleanly as tool result isError=True with HTTP status copied from ApiError
    for bad_ack_args, exp_code, exp_status in (
      ({'lease_id': 'ls_does_not_exist'}, 'no_lease', 404),
      ({'lease_id': lease_a, 'outcome': 'failed'}, 'lease_closed', 409),
      ({'lease_id': cl_leg['lease_id'], 'outcome': 'delivered'}, 'not_recipient', 403),
    ):
      res_e = self._call_tool(base, ba, 'ack_message', bad_ack_args)[2]['result']
      self.assertTrue(res_e['isError'], res_e)
      self.assertEqual(res_e['structuredContent']['error'], exp_code, bad_ack_args)
      self.assertEqual(res_e['structuredContent']['status'], exp_status, bad_ack_args)

    # Stale lease (409 stale_lease) and already-finalized message (409 message_final)
    self._json_req(base, 'POST', '/api/v1/messages', {'to': 'dota', 'body': 'Stale lease msg'},
                   headers={'Origin': PUBLIC_URL}, jar=jar)
    p_s1 = self._call_tool(base, ba, 'get_pending_messages')[2]['result']['structuredContent']
    lease_s1 = p_s1['messages'][0]['lease_id']
    clock.advance(settings.lease_sec + 1)
    p_s2 = self._call_tool(base, ba, 'get_pending_messages')[2]['result']['structuredContent']
    lease_s2 = p_s2['messages'][0]['lease_id']
    self.assertNotEqual(lease_s1, lease_s2)

    res_stale = self._call_tool(base, ba, 'ack_message', {'lease_id': lease_s1, 'outcome': 'delivered'})[2]['result']
    self.assertTrue(res_stale['isError'], res_stale)
    self.assertEqual(res_stale['structuredContent']['error'], 'stale_lease')
    self.assertEqual(res_stale['structuredContent']['status'], 409)

    res_ok2 = self._call_tool(base, ba, 'ack_message', {'lease_id': lease_s2, 'outcome': 'delivered'})[2]['result']
    self.assertFalse(res_ok2['isError'], res_ok2)

    res_final = self._call_tool(base, ba, 'ack_message', {'lease_id': lease_s1, 'outcome': 'delivered'})[2]['result']
    self.assertTrue(res_final['isError'], res_final)
    self.assertEqual(res_final['structuredContent']['error'], 'message_final')
    self.assertEqual(res_final['structuredContent']['status'], 409)

    # Held seat returns held=True and empty messages
    self._json_req(base, 'POST', f"/api/v1/admin/principals/{bot_a['id']}/hold", {'reason': 'quota'},
                   headers={'Origin': PUBLIC_URL}, jar=jar)
    held_res = self._call_tool(base, ba, 'get_pending_messages')[2]['result']['structuredContent']
    self.assertTrue(held_res['held'])
    self.assertEqual(held_res['messages'], [])
    self._json_req(base, 'DELETE', f"/api/v1/admin/principals/{bot_a['id']}/hold", None,
                   headers={'Origin': PUBLIC_URL}, jar=jar)

    # get_pending_messages(limit=1 default) returns accurate remaining_waiting count (2 -> 1 -> 0).
    for idx in range(3):
      self._json_req(base, 'POST', '/api/v1/messages', {'to': 'dota', 'body': f'Queued msg {idx}'},
                     headers={'Origin': PUBLIC_URL}, jar=jar)
    for exp_rem in (2, 1, 0):
      p_rem = self._call_tool(base, ba, 'get_pending_messages')[2]['result']['structuredContent']
      self.assertEqual(len(p_rem['messages']), 1)
      self.assertEqual(p_rem['remaining_waiting'], exp_rem)
      self._call_tool(base, ba, 'ack_message', {'lease_id': p_rem['messages'][0]['lease_id'], 'outcome': 'delivered'})

    # Neither a long silence nor a new call changes the pull-only delivery mode.
    last_call = app.presence_view(bot_a['id'])['last_activity_at']

    self._json_req(base, 'POST', '/api/v1/messages', {'to': 'dota', 'body': 'Waiting while on-demand'},
                   headers={'Origin': PUBLIC_URL}, jar=jar)
    last_ev_id = app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    clock.advance(settings.checkin_ttl_sec + settings.consumer_stale_sec + 100)
    app.sweep_once()
    pv = app.presence_view(bot_a['id'])
    self.assertFalse(pv['online'], pv)
    self.assertEqual(pv['effective_status'], 'on-demand', pv)
    self.assertEqual(pv['last_activity_at'], last_call)
    self.assertIsNone(pv['last_checkin_at'])
    self.assertEqual(self._rpc(base, ba, {'jsonrpc': '2.0', 'id': 'p_re', 'method': 'ping'})[0], 200)
    pres_evs = [
      json.loads(r['payload'])
      for r in app.db.all("SELECT payload FROM events WHERE id > ? AND type='presence'", (last_ev_id,))
    ]
    self.assertTrue(
      any(e.get('id') == bot_a['id'] and e.get('online') is False and e.get('effective_status') == 'on-demand'
          and e.get('last_activity_at') == clock() for e in pres_evs),
      pres_evs,
    )
    pv_back = app.presence_view(bot_a['id'])
    self.assertFalse(pv_back['online'], pv_back)
    self.assertEqual(pv_back['effective_status'], 'on-demand', pv_back)
    self.assertGreater(pv_back['last_activity_at'], last_call)

    # Clean waiting queues for bot_a and bot_b before waiter concurrency tests
    for tok_drain in (ba, bb):
      while True:
        pend = self._call_tool(base, tok_drain, 'get_pending_messages', {'limit': 10})[2]['result']['structuredContent']['messages']
        if not pend:
          break
        for item in pend:
          self._call_tool(base, tok_drain, 'ack_message', {'lease_id': item['lease_id'], 'outcome': 'delivered'})

    # Waiter concurrency caps (1 per seat, 2 total override) + immediate wakeup on app._stop.set()
    results = []

    def _wait_seat(tok, wait_s=15):
      results.append(self._call_tool(base, tok, 'get_pending_messages', {'wait': wait_s}))

    t1 = threading.Thread(target=_wait_seat, args=(ba,))
    t2 = threading.Thread(target=_wait_seat, args=(bb,))
    t1.start()
    t2.start()
    import time as _time
    t_end = _time.monotonic() + 3.0
    while _time.monotonic() < t_end:
      with app._mcp_waiter_lock:
        if app._mcp_waiters_total >= 2:
          break
      _time.sleep(0.01)
    with app._mcp_waiter_lock:
      self.assertEqual(app._mcp_waiters_total, 2)

    # wait=0 takes no waiter slot (succeeds 200 even when per-seat and global pools are full,
    # including claiming an actual queued message without consuming any waiter slot).
    for tok_nb, wait_args in ((ba, {'wait': 0}), (ba, {}), (bc, {'wait': 0})):
      st_nb, _rh_nb, d_nb = self._call_tool(base, tok_nb, 'get_pending_messages', wait_args)
      self.assertEqual(st_nb, 200, (wait_args, d_nb))
      self.assertFalse(d_nb['result']['isError'])
      self.assertEqual(d_nb['result']['structuredContent']['messages'], [])

    self._json_req(base, 'POST', '/api/v1/messages', {'to': 'metac', 'body': 'Slot-free claim for C'},
                   headers={'Origin': PUBLIC_URL}, jar=jar)
    st_c_claim, _rh_c_claim, d_c_claim = self._call_tool(base, bc, 'get_pending_messages', {'wait': 0})
    self.assertEqual(st_c_claim, 200, d_c_claim)
    self.assertFalse(d_c_claim['result']['isError'])
    c_msgs = d_c_claim['result']['structuredContent']['messages']
    self.assertEqual(len(c_msgs), 1)
    self.assertEqual(c_msgs[0]['message']['body'], 'Slot-free claim for C')
    self._call_tool(base, bc, 'ack_message', {'lease_id': c_msgs[0]['lease_id'], 'outcome': 'delivered'})
    with app._mcp_waiter_lock:
      self.assertEqual(app._mcp_waiters_total, 2)
      self.assertEqual(app._mcp_waiters_by_seat.get(bot_a['id']), 1)

    # Per-seat limit (bot_a already has 1 waiter) -> 429 too_many_waiters isError=True
    st_w1, rh_w1, d_w1 = self._call_tool(base, ba, 'get_pending_messages', {'wait': 1})
    self.assertEqual(st_w1, 429)
    self.assertEqual(rh_w1.get('Retry-After'), '5')
    self.assertTrue(d_w1['result']['isError'])
    self.assertEqual(d_w1['result']['structuredContent']['error'], 'too_many_waiters')
    self.assertEqual(d_w1['result']['structuredContent']['status'], 429)

    # Server-wide cap (bot_a + bot_b = 2 == total) -> bot_c hits 429 too_many_waiters!
    st_wc, _rh_wc, d_wc = self._call_tool(base, bc, 'get_pending_messages', {'wait': 1})
    self.assertEqual(st_wc, 429)
    self.assertEqual(d_wc['result']['structuredContent']['error'], 'too_many_waiters')
    self.assertEqual(d_wc['result']['structuredContent']['status'], 429)

    # Stop wakeup exits active waiters immediately
    app.stop()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)
    self.assertFalse(t1.is_alive())
    self.assertFalse(t2.is_alive())
    self.assertEqual(len(results), 2)
    for st_w, _rh_w, d_w in results:
      self.assertEqual(st_w, 200)
      self.assertEqual(d_w['result']['structuredContent']['messages'], [])

  # --- 7. v28 -> v29 migration & backup/restore ------------------------

  def test_v28_to_v29_migration_and_backup_allowlist(self):
    for tbl in ('oauth_clients', 'oauth_pending_authorizations', 'oauth_auth_codes', 'oauth_refresh_tokens'):
      self.assertIn(tbl, backup.TABLES)
    self.assertEqual(SCHEMA_VERSION, 80)

    data_dir = Path(tmpdir())
    self.addCleanup(shutil.rmtree, data_dir, True)
    db_path = data_dir / 'legacy_v28.sqlite'
    schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    # Reconstruct v28 DDL (before credentials.audience/expires_at and oauth_* tables).
    v28_sql = schema_sql.split('-- Task #212:')[0]
    v28_sql = v28_sql.replace(
      "  revoked_at REAL,\n  audience TEXT,                   -- NULL (REST + /mcp) | 'mcp' (/mcp only)\n  expires_at REAL",
      '  revoked_at REAL',
    )
    conn = sqlite3.connect(str(db_path))
    try:
      conn.executescript(v28_sql)
      conn.executescript(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '28');"
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
      )
      conn.commit()
    finally:
      conn.close()

    db = Database(db_path)
    try:
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
      ccols = {r[1] for r in db.conn.execute('PRAGMA table_info(credentials)')}
      self.assertTrue({'audience', 'expires_at'} <= ccols)
      for tbl in ('oauth_clients', 'oauth_pending_authorizations', 'oauth_auth_codes', 'oauth_refresh_tokens'):
        self.assertIsNotNone(db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)))
    finally:
      db.close()

    # Re-opening v29 DB is idempotent and backup/restore round-trips oauth_* counts.
    db2 = Database(db_path)
    db2.close()
    snap = Path(tmpdir()) / 'snap.sqlite'
    restored = Path(tmpdir()) / 'restored.sqlite'
    self.addCleanup(shutil.rmtree, snap.parent, True)
    self.addCleanup(shutil.rmtree, restored.parent, True)
    info = backup.backup(db_path, snap)
    self.assertEqual(info['integrity'], 'ok')
    res = backup.restore(snap, restored)
    self.assertEqual(res['rows'], info['rows'])
    self.assertIn('oauth_clients', res['rows'])

  # --- 8. Self-only write_diary MCP tool (Task #237) ---------------------

  def test_mcp_write_diary_self_only_tags_validation_and_zero_chat_leak(self):
    _d, settings, _clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tok_a, bot_a = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Dot Diary', handle='dotdiary')
    _, tok_b, bot_b = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Peer Diary', handle='peerdiary')
    ba, bb = tok_a['access_token'], tok_b['access_token']
    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': bot_a['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)
    msg_count_0 = app.db.one('SELECT COUNT(*) FROM messages')[0]

    # 1. Write without tags and with normalized/deduplicated tags; Owner reads via REST; zero chat/DM rows.
    r1 = self._call_tool(base, ba, 'write_diary', {'body': '  First reflection.\r\nLine two.  '})[2]['result']
    self.assertFalse(r1['isError'], r1)
    sc1 = r1['structuredContent']
    self.assertEqual(json.loads(r1['content'][0]['text']), sc1)
    self.assertEqual((sc1['id'], sc1['ref']), (1, 'D1'))
    self.assertEqual(sc1['entry']['principal_id'], bot_a['id'])
    self.assertEqual(sc1['entry']['body'], 'First reflection.\nLine two.')
    self.assertEqual(sc1['entry']['tags'], [])
    self.assertIsNone(sc1['entry']['task_id'])
    self.assertIsNone(sc1['entry']['message_id'])

    r2 = self._call_tool(base, ba, 'write_diary', {
      'body': 'x' * 1500, 'tags': ['  MCP_Note ', 'mcp_note', 'Day-1', 'DAY-1'],
    })[2]['result']['structuredContent']
    self.assertEqual((r2['id'], r2['ref'], r2['entry']['tags']), (2, 'D2', ['mcp_note', 'day-1']))
    self.assertEqual(r2['entry']['principal_id'], bot_a['id'])

    r3 = self._call_tool(base, bb, 'write_diary', {'body': 'Peer private reflection', 'tags': ['self']})[2]['result']
    self.assertFalse(r3['isError'])
    self.assertEqual(r3['structuredContent']['entry']['principal_id'], bot_b['id'])

    st_od, _, od = self._json_req(base, 'GET', f"/api/v1/diary?agent_id={bot_a['id']}", jar=jar)
    self.assertEqual(st_od, 200)
    self.assertEqual((od['total'], [e['ref'] for e in od['entries']]), (2, ['D2', 'D1']))
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM messages')[0], msg_count_0)

    # 2. Audience isolation: mcp-scoped token gets 401 on REST /api/v1/diary GET & POST.
    for mth, pth, pld in (('GET', '/api/v1/diary', None), ('POST', '/api/v1/diary', {'body': 'rest'})):
      self.assertEqual(self._json_req(base, mth, pth, pld, headers={'Authorization': f'Bearer {ba}'})[0], 401)

    # 3. Self-only & unknown/forbidden args (including agent_id/bad ref types) -> -32602.
    diary_n = app.db.one('SELECT COUNT(*) FROM agent_diary')[0]
    for bad_args in (
      {'body': 'x', 'agent_id': bot_b['id']},
      {'body': 'x', 'principal_id': bot_b['id']},
      {'body': 'x', 'admin': True},
      {'body': 'x', 'role': 'owner'},
      {'body': 'x', 'task_id': 0},
      {'body': 'x', 'task_id': True},
      {'body': 'x', 'message_id': 'bad'},
      {'body': 'x', 'unexpected': 1},
      {},
      {'body': None},
      {'body': 123},
      {'body': ['not-str']},
      {'body': 'x', 'tags': 'not-list'},
      {'body': 'x', 'tags': [123]},
      {'body': 'x', 'tags': ['ok', None]},
    ):
      st_bad, _, d_bad = self._call_tool(base, ba, 'write_diary', bad_args)
      self.assertEqual(st_bad, 200, bad_args)
      self.assertEqual(d_bad['error']['code'], -32602, bad_args)
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM agent_diary')[0], diary_n)

    # 4. Domain validation errors -> tool result isError=True, status=422 (and 403 diary_forbidden), zero writes.
    for dom_args, exp_code in (
      ({'body': '   \n\t  '}, 'empty_diary'),
      ({'body': 'y' * 1501}, 'diary_too_long'),
      ({'body': 'bad\x00ctrl'}, 'bad_diary_body'),
      ({'body': 'key=' + 'sk-' + 'AbCd1234' * 5}, 'secret_rejected'),
      ({'body': 'ok', 'tags': ['bad space']}, 'bad_tags'),
      ({'body': 'ok', 'tags': ['-bad']}, 'bad_tags'),
      ({'body': 'ok', 'tags': ['t1', 't2', 't3', 't4', 't5', 't6']}, 'bad_tags'),
    ):
      res_dom = self._call_tool(base, ba, 'write_diary', dom_args)[2]['result']
      self.assertTrue(res_dom['isError'], dom_args)
      self.assertEqual((res_dom['structuredContent']['status'], res_dom['structuredContent']['error']),
                       (422, exp_code), dom_args)
    owner_p = app.db.one("SELECT * FROM principals WHERE kind='owner'")
    _, _, d_forb = app.mcp_handle_rpc(owner_p, {
      'jsonrpc': '2.0', 'id': 'f1', 'method': 'tools/call',
      'params': {'name': 'write_diary', 'arguments': {'body': 'owner cannot write'}},
    })
    self.assertTrue(d_forb['result']['isError'])
    self.assertEqual((d_forb['result']['structuredContent']['status'], d_forb['result']['structuredContent']['error']),
                     (403, 'diary_forbidden'))
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM agent_diary')[0], diary_n)
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM messages')[0], msg_count_0)

  # --- 9. Diary CRUD & zero Senator bypass ------------------------------

  def test_mcp_diary_crud_filters_nullable_refs_and_senator_isolation(self):
    _d, settings, clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tok_a, bot_a = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Sen Diary', handle='sendiary')
    _, tok_b, bot_b = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Peer B', handle='peerb')
    _gjar, _gpid, ghandle = self._enroll_guest(base, jar, PUBLIC_URL, username='g_diary')
    ba, bb = tok_a['access_token'], tok_b['access_token']

    # Promote bot_a to Senator — zero Senator read-all bypass on diary refs!
    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': bot_a['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)

    proj_a = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Sen Owned Proj', 'pm_principal_id': bot_a['id'], 'member_ids': [bot_a['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task_a = self._json_req(base, 'POST', f"/api/v1/projects/{proj_a['id']}/tasks", {
      'title': 'Member Diary Task', 'assignee_ids': [bot_a['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']
    msg_a = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'sendiary', 'body': 'Member msg'},
                           headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']

    proj_b = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'NonMember Proj', 'pm_principal_id': bot_b['id'], 'member_ids': [bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task_b = self._json_req(base, 'POST', f"/api/v1/projects/{proj_b['id']}/tasks", {
      'title': 'Hidden Task', 'assignee_ids': [bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']
    msg_b = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'peerb', 'body': 'Hidden agent msg'},
                           headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    hdm = self._json_req(base, 'POST', '/api/v1/messages', {'to': ghandle, 'body': 'Hidden human_dm'},
                         headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']

    # Senator cannot link diary to non-member task/msg or human_dm msg
    for ref_args, exp_err in (
      ({'body': 'leak', 'task_id': task_b['id']}, (404, 'no_task')),
      ({'body': 'leak', 'message_id': msg_b['id']}, (404, 'no_message')),
      ({'body': 'leak', 'message_id': hdm['id']}, (404, 'no_message')),
    ):
      res = self._call_tool(base, ba, 'write_diary', ref_args)[2]['result']
      self.assertTrue(res['isError'], ref_args)
      self.assertEqual((res['structuredContent']['status'], res['structuredContent']['error']), exp_err)

    # Member refs succeed + read_diary filters + pagination + edit_diary nullable clearing + delete_diary
    t0 = clock()
    w1 = self._call_tool(base, ba, 'write_diary', {
      'body': 'Alpha reflection on task', 'tags': ['alpha', 'notes'],
      'task_id': task_a['id'], 'message_id': msg_a['id'],
    })[2]['result']['structuredContent']
    self.assertEqual(w1['entry']['task_id'], task_a['id'])
    self.assertEqual(w1['entry']['message_id'], msg_a['id'])

    clock.advance(120)
    w2 = self._call_tool(base, ba, 'write_diary', {'body': 'Beta standalone note', 'tags': ['beta']})[2]['result']['structuredContent']
    self.assertEqual((w2['id'], w2['ref']), (2, 'D2'))

    rd_all = self._call_tool(base, ba, 'read_diary', {'limit': 1, 'page': 1})[2]['result']['structuredContent']
    self.assertEqual((rd_all['total'], rd_all['pages'], len(rd_all['entries'])), (2, 2, 1))
    self.assertEqual(rd_all['entries'][0]['id'], w2['id'])

    rd_filt = self._call_tool(base, ba, 'read_diary', {
      'q': 'alpha', 'tag': 'ALPHA', 'task_id': task_a['id'], 'since': t0 - 1, 'until': t0 + 10,
    })[2]['result']['structuredContent']
    self.assertEqual([e['id'] for e in rd_filt['entries']], [w1['id']])

    # Senator edit_diary cannot attach non-member task_id/message_id either
    ed_sen_bad = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': w1['id'], 'expected_version': 1, 'task_id': task_b['id'],
    })[2]['result']
    self.assertTrue(ed_sen_bad['isError'])
    self.assertEqual((ed_sen_bad['structuredContent']['status'], ed_sen_bad['structuredContent']['error']), (404, 'no_task'))

    # Clear nullable task_id & message_id explicitly, then verify partial edit keeps them None
    ed1 = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': w1['id'], 'expected_version': 1, 'body': 'Alpha updated', 'task_id': None, 'message_id': None,
    })[2]['result']['structuredContent']
    self.assertEqual((ed1['version'], ed1['entry']['body']), (2, 'Alpha updated'))
    self.assertIsNone(ed1['entry']['task_id'])
    self.assertIsNone(ed1['entry']['message_id'])

    # Stale version -> 409, cross-agent edit/delete -> 403, self delete_diary -> removed True
    ed_stale = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': w1['id'], 'expected_version': 1, 'body': 'Stale',
    })[2]['result']
    self.assertEqual((ed_stale['structuredContent']['status'], ed_stale['structuredContent']['error']),
                     (409, 'version_conflict'))

    for tool, args in (
      ('edit_diary', {'entry_id': w1['id'], 'expected_version': 2, 'body': 'Hijack'}),
      ('delete_diary', {'entry_id': w1['id'], 'expected_version': 2}),
    ):
      res_x = self._call_tool(base, bb, tool, args)[2]['result']
      self.assertTrue(res_x['isError'])
      self.assertEqual((res_x['structuredContent']['status'], res_x['structuredContent']['error']),
                       (403, 'diary_forbidden'))

    del_stale = self._call_tool(base, ba, 'delete_diary', {'entry_id': w1['id'], 'expected_version': 1})[2]['result']
    self.assertEqual(del_stale['structuredContent']['status'], 409)

    del_ok = self._call_tool(base, ba, 'delete_diary', {'entry_id': w1['id'], 'expected_version': 2})[2]['result']['structuredContent']
    self.assertEqual(del_ok, {'removed': True, 'id': w1['id']})

    del_gone = self._call_tool(base, ba, 'delete_diary', {'entry_id': w1['id'], 'expected_version': 2})[2]['result']
    self.assertEqual((del_gone['structuredContent']['status'], del_gone['structuredContent']['error']), (404, 'no_diary'))

    # Revoked membership & pre-existing Senator REST link redaction in read_diary + body-only/no-op edit_diary
    proj_rev = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Revocable Proj', 'pm_principal_id': bot_b['id'], 'member_ids': [bot_a['id'], bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task_rev = self._json_req(base, 'POST', f"/api/v1/projects/{proj_rev['id']}/tasks", {
      'title': 'Revocable Task', 'assignee_ids': [bot_a['id'], bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']
    msg_rev = self._call_tool(base, bb, 'send_message', {
      'conversation_id': task_rev['conversation_id'], 'body': 'Shared before revoke',
    })[2]['result']['structuredContent']['message']

    w_rev = self._call_tool(base, ba, 'write_diary', {
      'body': 'Revoke redaction target', 'task_id': task_rev['id'], 'message_id': msg_rev['id'],
    })[2]['result']['structuredContent']
    self.assertEqual((w_rev['entry']['task_id'], w_rev['entry']['message_id']), (task_rev['id'], msg_rev['id']))
    self.assertEqual(w_rev['entry']['message_conversation_id'], task_rev['conversation_id'])

    # Pre-existing Senator REST link pointing to hidden task_b + msg_b
    rest_sen_diary = app.diary_add(bot_a, False, {
      'body': 'Pre-existing REST Senator entry', 'task_id': task_b['id'], 'message_id': msg_b['id'],
    })['entry']
    self.assertEqual((rest_sen_diary['task_id'], rest_sen_diary['message_id']), (task_b['id'], msg_b['id']))

    # Remove bot_a from proj_rev & task_rev chat; ensure w_rev & rest_sen_diary links are redacted cleanly
    self.assertEqual(self._json_req(base, 'PATCH', f"/api/v1/projects/{proj_rev['id']}", {
      'member_ids': [bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)
    with app.db.tx() as c:
      c.execute('DELETE FROM conversation_members WHERE conversation_id=? AND principal_id=?',
                (task_rev['conversation_id'], bot_a['id']))

    rd_after = self._call_tool(base, ba, 'read_diary', {'limit': 10})[2]['result']['structuredContent']
    by_id = {e['id']: e for e in rd_after['entries']}
    for hidden_eid, raw_tid, raw_mid in (
      (w_rev['id'], task_rev['id'], msg_rev['id']),
      (rest_sen_diary['id'], task_b['id'], msg_b['id']),
    ):
      e = by_id[hidden_eid]
      for k in ('task_id', 'task_title', 'task_conversation_id', 'message_id', 'message_conversation_id'):
        self.assertIsNone(e[k], (hidden_eid, k, e))
      db_r = app.db.one('SELECT task_id, message_id, version FROM agent_diary WHERE id=?', (hidden_eid,))
      self.assertEqual((db_r['task_id'], db_r['message_id'], db_r['version']), (raw_tid, raw_mid, 1))

    self.assertEqual(self._call_tool(base, ba, 'read_diary', {'task_id': task_rev['id']})[2]['result']['structuredContent']['total'], 0)

    # Body-only edit increments version & preserves DB links while redacting response; no-op preserves version & redacts
    ed_body = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': w_rev['id'], 'expected_version': 1, 'body': 'Edited body only after revoke',
    })[2]['result']['structuredContent']
    self.assertEqual(ed_body['version'], 2)
    for k in ('task_id', 'task_title', 'task_conversation_id', 'message_id', 'message_conversation_id'):
      self.assertIsNone(ed_body['entry'][k], (k, ed_body))
    ed_noop = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': w_rev['id'], 'expected_version': 2, 'body': 'Edited body only after revoke',
    })[2]['result']['structuredContent']
    self.assertEqual(ed_noop['version'], 2)
    for k in ('task_id', 'task_title', 'task_conversation_id', 'message_id', 'message_conversation_id'):
      self.assertIsNone(ed_noop['entry'][k], (k, ed_noop))
    ed_sen_noop = self._call_tool(base, ba, 'edit_diary', {
      'entry_id': rest_sen_diary['id'], 'expected_version': 1, 'body': 'Pre-existing REST Senator entry',
    })[2]['result']['structuredContent']
    self.assertEqual(ed_sen_noop['version'], 1)
    for k in ('task_id', 'task_title', 'task_conversation_id', 'message_id', 'message_conversation_id'):
      self.assertIsNone(ed_sen_noop['entry'][k], (k, ed_sen_noop))
    db_kept = app.db.one('SELECT task_id, message_id, version FROM agent_diary WHERE id=?', (w_rev['id'],))
    self.assertEqual((db_kept['task_id'], db_kept['message_id'], db_kept['version']), (task_rev['id'], msg_rev['id'], 2))

  # --- 10. Multi-layer Memory CRUD, proposals & zero Senator read-all --

  def test_mcp_memory_layers_crud_proposals_and_zero_senator_read_all(self):
    _d, settings, _clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tok_sen, sen = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Sen Mem', handle='senmem')
    _, tok_mem, mem = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Mem Bot', handle='membot')
    _, tok_con, con = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Consul C', handle='consulc')
    bsen, bmem, bcon = tok_sen['access_token'], tok_mem['access_token'], tok_con['access_token']

    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': sen['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)
    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/consul', {'principal_id': con['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)

    proj_mem = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Member Proj', 'pm_principal_id': mem['id'], 'member_ids': [mem['id'], sen['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    proj_priv = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Private Other Proj', 'pm_principal_id': mem['id'], 'member_ids': [mem['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']

    # Seed SPQR, member project, private project, charter, self agent memory, and diary (must never enter snapshot!)
    spqr_note = self._json_req(base, 'POST', '/api/v1/memory', {'scope': 'org', 'body': 'SPQR rule one'},
                               headers={'Origin': PUBLIC_URL}, jar=jar)[2]['entry']
    self._call_tool(base, bmem, 'add_memory', {'scope': 'project', 'project_id': proj_mem['id'], 'body': 'Shared proj note'})
    priv_note = self._call_tool(base, bmem, 'add_memory', {
      'scope': 'project', 'project_id': proj_priv['id'], 'body': 'SECRET_PRIVATE_PROJ_NOTE',
    })[2]['result']['structuredContent']['entry']
    self._call_tool(base, bsen, 'add_memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Senator charter note'})
    self._call_tool(base, bsen, 'add_memory', {'scope': 'agent', 'body': 'Sen private agent memory'})
    self._call_tool(base, bsen, 'write_diary', {'body': 'SECRET_DIARY_NEVER_IN_SNAPSHOT'})

    # get_memory_snapshot for Senator: includes SPQR, member proj, Senator charter, own agent mem; OMITS private proj & diary
    snap = self._call_tool(base, bsen, 'get_memory_snapshot')[2]['result']['structuredContent']
    snap_keys = {(s['scope'], s['scope_id'], s['tier']) for s in snap['scopes']}
    self.assertIn(('org', None, None), snap_keys)
    self.assertIn(('project', proj_mem['id'], None), snap_keys)
    self.assertIn(('charter', None, 'senator'), snap_keys)
    self.assertIn(('agent', sen['id'], None), snap_keys)
    self.assertNotIn(('project', proj_priv['id'], None), snap_keys)
    self.assertNotIn('SECRET_PRIVATE_PROJ_NOTE', snap['text'])
    self.assertNotIn('SECRET_DIARY_NEVER_IN_SNAPSHOT', snap['text'])

    # REST Senator still gets read-all via default allow_read_all=True (regression check on REST default)
    with app.db.tx() as c:
      c.execute('UPDATE memories SET version=version WHERE id=?', (priv_note['id'],))
    self.assertIn(proj_priv['id'], {
      s['scope_id'] for s in app.memory_snapshot(sen, False)['scopes'] if s['scope'] == 'project'
    })

    # ack_memory_read at current SPQR revision + stale revision 409
    ack_ok = self._call_tool(base, bsen, 'ack_memory_read', {'revision': snap['revision']})[2]['result']['structuredContent']
    self.assertEqual(ack_ok['read_revision'], snap['revision'])
    ack_stale = self._call_tool(base, bsen, 'ack_memory_read', {'revision': snap['revision'] + 5})[2]['result']
    self.assertEqual((ack_stale['structuredContent']['status'], ack_stale['structuredContent']['error']),
                     (409, 'stale_revision'))

    # Zero Senator read-all across ALL non-member project memory tools -> 403 memory_forbidden
    with app.db.tx() as c:
      c.execute("UPDATE memories SET status='proposed' WHERE id=?", (priv_note['id'],))
    for tool, args in (
      ('list_memory', {'scope': 'project', 'project_id': proj_priv['id']}),
      ('add_memory', {'scope': 'project', 'project_id': proj_priv['id'], 'body': 'Intrude'}),
      ('edit_memory', {'entry_id': priv_note['id'], 'body': 'Tamper', 'expected_version': 1}),
      ('delete_memory', {'entry_id': priv_note['id'], 'expected_version': 1}),
      ('review_memory_proposal', {'entry_id': priv_note['id'], 'decision': 'approve', 'expected_version': 1}),
    ):
      res_f = self._call_tool(base, bsen, tool, args)[2]['result']
      self.assertTrue(res_f['isError'], (tool, res_f))
      self.assertEqual((res_f['structuredContent']['status'], res_f['structuredContent']['error']),
                       (403, 'memory_forbidden'), tool)

    # Normal SPQR proposal -> peer non-curator 403 -> Consul approve & reject
    prop1 = self._call_tool(base, bmem, 'add_memory', {'scope': 'org', 'body': 'Proposed SPQR rule'})[2]['result']['structuredContent']['entry']
    self.assertEqual(prop1['status'], 'proposed')
    rev_non_cur = self._call_tool(base, bsen, 'review_memory_proposal', {'entry_id': prop1['id'], 'decision': 'approve'})[2]['result']
    self.assertEqual(rev_non_cur['structuredContent']['status'], 403)
    rev_app = self._call_tool(base, bcon, 'review_memory_proposal', {
      'entry_id': prop1['id'], 'decision': 'approve', 'expected_version': 1,
    })[2]['result']['structuredContent']
    self.assertTrue(rev_app['approved'])
    self.assertEqual(rev_app['entry']['status'], 'active')

    prop2 = self._call_tool(base, bmem, 'add_memory', {'scope': 'org', 'body': 'Rejected SPQR rule'})[2]['result']['structuredContent']['entry']
    rev_rej = self._call_tool(base, bcon, 'review_memory_proposal', {
      'entry_id': prop2['id'], 'decision': 'reject', 'expected_version': 1,
    })[2]['result']['structuredContent']
    self.assertFalse(rev_rej['approved'])
    self.assertIsNone(rev_rej['entry'])

    # Agent memory CRUD, optimistic lock, secret rejection, cross-agent denial, Charter RBAC, project_id guard
    am = self._call_tool(base, bmem, 'add_memory', {'scope': 'agent', 'body': 'Membot note 1'})[2]['result']['structuredContent']['entry']
    ed_am = self._call_tool(base, bmem, 'edit_memory', {
      'entry_id': am['id'], 'body': 'Membot note 1 edited', 'expected_version': 1,
    })[2]['result']['structuredContent']['entry']
    self.assertEqual(ed_am['version'], 2)
    self.assertEqual(self._call_tool(base, bmem, 'edit_memory', {
      'entry_id': am['id'], 'body': 'Stale edit', 'expected_version': 1,
    })[2]['result']['structuredContent']['status'], 409)
    self.assertEqual(self._call_tool(base, bsen, 'edit_memory', {
      'entry_id': am['id'], 'body': 'Cross agent', 'expected_version': 2,
    })[2]['result']['structuredContent']['status'], 403)
    self.assertEqual(self._call_tool(base, bsen, 'delete_memory', {
      'entry_id': am['id'], 'expected_version': 2,
    })[2]['result']['structuredContent']['status'], 403)
    self.assertTrue(self._call_tool(base, bmem, 'delete_memory', {
      'entry_id': am['id'], 'expected_version': 2,
    })[2]['result']['structuredContent']['removed'])
    self.assertEqual(self._call_tool(base, bmem, 'add_memory', {
      'scope': 'agent', 'body': 'secret=' + 'sk-' + 'AbCd1234' * 5,
    })[2]['result']['structuredContent']['status'], 422)
    self.assertEqual(self._call_tool(base, bmem, 'list_memory', {'scope': 'charter', 'tier': 'senator'})[2]['result']['structuredContent']['status'], 403)
    self.assertEqual(self._call_tool(base, bmem, 'add_memory', {'scope': 'agent', 'project_id': 1, 'body': 'x'})[2]['result']['structuredContent']['status'], 422)
    self.assertEqual(self._call_tool(base, bsen, 'list_memory', {'scope': 'org'})[2]['result']['structuredContent']['entries'][0]['id'], spqr_note['id'])

    # Audience isolation on /api/v1/memory* -> 401
    for mth, pth, pld in (
      ('GET', '/api/v1/memory?scope=org', None),
      ('GET', '/api/v1/memory/snapshot', None),
      ('POST', '/api/v1/memory/read', {'scope': 'org', 'revision': 0}),
    ):
      self.assertEqual(self._json_req(base, mth, pth, pld, headers={'Authorization': f'Bearer {bsen}'})[0], 401)

  # --- 11. Search, pins, comments, DM history, cancel & question cards --

  def test_mcp_search_pins_comments_dm_cancel_and_question_cards(self):
    _d, settings, _clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tok_a, bot_a = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Sen Msg', handle='senmsg')
    _, tok_b, bot_b = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Peer Msg', handle='peermsg')
    _gjar, _gpid, ghandle = self._enroll_guest(base, jar, PUBLIC_URL, username='g_msg')
    ba, bb = tok_a['access_token'], tok_b['access_token']
    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': bot_a['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)

    # Hidden DM + human_dm vs Senator's own proj conv
    secret_m = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'peermsg', 'body': 'NEEDLE_HIDDEN_DM'},
                              headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    hdm_m = self._json_req(base, 'POST', '/api/v1/messages', {'to': ghandle, 'body': 'NEEDLE_HUMAN_DM'},
                           headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    proj = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Shared Chat Proj', 'pm_principal_id': bot_a['id'], 'member_ids': [bot_a['id'], bot_b['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    m1 = self._call_tool(base, ba, 'send_message', {'conversation_id': proj['conversation_id'], 'body': 'NEEDLE first topic line'})[2]['result']['structuredContent']['message']
    m2 = self._call_tool(base, bb, 'send_message', {'conversation_id': proj['conversation_id'], 'body': 'Middle filler'})[2]['result']['structuredContent']['message']
    m3 = self._call_tool(base, ba, 'send_message', {'conversation_id': proj['conversation_id'], 'body': 'NEEDLE second line'})[2]['result']['structuredContent']['message']

    # read_conversation(around=...) centers around m2; Senator search_messages & location isolate non-member/human_dm
    rc_ar = self._call_tool(base, ba, 'read_conversation', {'conversation_id': proj['conversation_id'], 'around': m2['id'], 'limit': 3})[2]['result']['structuredContent']
    self.assertEqual([m['id'] for m in rc_ar['messages']], [m1['id'], m2['id'], m3['id']])

    sr = self._call_tool(base, ba, 'search_messages', {'query': 'NEEDLE', 'limit': 10})[2]['result']['structuredContent']
    self.assertEqual({r['id'] for r in sr['results']}, {m1['id'], m3['id']})
    self.assertEqual(self._call_tool(base, ba, 'get_message_location', {'message_id': m2['id']})[2]['result']['structuredContent']['conversation_id'], proj['conversation_id'])
    for hid_id in (secret_m['id'], hdm_m['id']):
      self.assertEqual(self._call_tool(base, ba, 'get_message_location', {'message_id': hid_id})[2]['result']['structuredContent']['status'], 403)
    self.assertEqual(self._call_tool(base, ba, 'search_messages', {'query': 'NEEDLE', 'conversation_id': secret_m['conversation_id']})[2]['result']['structuredContent']['status'], 403)

    # get_dm_history (@-prefixed and bare handle), mark_conversation_read (0 & mid), cancel_message
    self._call_tool(base, ba, 'send_message', {'to': 'owner', 'body': 'DM ping from senmsg'})
    dmh = self._call_tool(base, ba, 'get_dm_history', {'with_handle': '@Owner', 'limit': 10})[2]['result']['structuredContent']
    self.assertTrue(any(m['body'] == 'DM ping from senmsg' for m in dmh['messages']))

    self.assertEqual(self._call_tool(base, ba, 'mark_conversation_read', {'conversation_id': proj['conversation_id'], 'last_read_message_id': 0})[2]['result']['structuredContent']['last_read_message_id'], 0)
    self.assertEqual(self._call_tool(base, ba, 'mark_conversation_read', {'conversation_id': proj['conversation_id'], 'last_read_message_id': m3['id']})[2]['result']['structuredContent']['last_read_message_id'], m3['id'])

    to_cancel = self._call_tool(base, ba, 'send_message', {'to': 'peermsg', 'body': 'Cancel me'})[2]['result']['structuredContent']['message']
    self.assertEqual(self._call_tool(base, bb, 'cancel_message', {'message_id': to_cancel['id']})[2]['result']['structuredContent']['status'], 403)
    canceled = self._call_tool(base, ba, 'cancel_message', {'message_id': to_cancel['id'], 'reason': 'superseded'})[2]['result']['structuredContent']['message']
    self.assertEqual(canceled['state'], 'cancelled')

    # Pins: list_pins & pin_message (pin + unpin) + non-member Senator 403
    pin_res = self._call_tool(base, ba, 'pin_message', {'conversation_id': proj['conversation_id'], 'message_id': m1['id']})[2]['result']['structuredContent']
    self.assertTrue(pin_res['pinned'])
    lp = self._call_tool(base, ba, 'list_pins', {'conversation_id': proj['conversation_id']})[2]['result']['structuredContent']
    self.assertEqual([p['message_id'] for p in lp['pins']], [m1['id']])
    unpin_res = self._call_tool(base, ba, 'pin_message', {'conversation_id': proj['conversation_id'], 'message_id': m1['id'], 'pinned': False})[2]['result']['structuredContent']
    self.assertFalse(unpin_res['pinned'])
    self.assertEqual(self._call_tool(base, ba, 'list_pins', {'conversation_id': secret_m['conversation_id']})[2]['result']['structuredContent']['status'], 403)

    # Comment threads: create -> get -> reply -> dismiss -> reopen + malformed attachment_ids -32602 + non-member 403
    self.assertEqual(self._call_tool(base, ba, 'create_comment_thread', {
      'message_id': m1['id'], 'quote_text': 'first', 'body': 'x', 'attachment_ids': 'nope',
    })[2]['error']['code'], -32602)
    ct = self._call_tool(base, ba, 'create_comment_thread', {
      'message_id': m1['id'], 'quote_text': 'NEEDLE first', 'body': 'Check this clause',
      'anchor_kind': 'body', 'target_principal_id': bot_b['id'],
    })[2]['result']['structuredContent']
    tid = ct['thread']['id']
    rep_ct = self._call_tool(base, bb, 'reply_comment_thread', {'thread_id': tid, 'body': 'Confirmed!'})[2]['result']['structuredContent']
    self.assertEqual(rep_ct['thread']['id'], tid)
    got_ct = self._call_tool(base, ba, 'get_comment_thread', {'thread_id': tid})[2]['result']['structuredContent']
    self.assertEqual([m['body'] for m in got_ct['messages']], ['Check this clause', 'Confirmed!'])
    dis_ct = self._call_tool(base, ba, 'dismiss_comment_thread', {'thread_id': tid, 'dismissed': True})[2]['result']['structuredContent']
    self.assertIsNotNone(dis_ct['thread']['dismissed_at'])
    re_ct = self._call_tool(base, ba, 'dismiss_comment_thread', {'thread_id': tid, 'dismissed': False})[2]['result']['structuredContent']
    self.assertIsNone(re_ct['thread']['dismissed_at'])
    self.assertEqual(self._call_tool(base, ba, 'create_comment_thread', {'message_id': secret_m['id'], 'quote_text': 'H', 'body': 'x'})[2]['result']['structuredContent']['status'], 403)

    # ask_owner (3 target modes, validation failures -> -32602 / 422, zero writes) + withdraw_question_card
    for bad_target_args in (
      {'title': 'No target', 'evidence': 'ev', 'questions': [{'label': 'Q?'}]},
      {'title': 'Two targets', 'evidence': 'ev', 'questions': [{'label': 'Q?'}], 'to': 'owner', 'conversation_id': proj['conversation_id']},
    ):
      self.assertEqual(self._call_tool(base, ba, 'ask_owner', bad_target_args)[2]['error']['code'], -32602)

    msg_before_q = app.db.one('SELECT COUNT(*) FROM messages')[0]
    for bad_spec in (
      {'to': 'owner', 'title': '   ', 'evidence': 'ok', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Empty ev', 'evidence': '', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Blank ev', 'evidence': '   \n\t  ', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Bad ev', 'evidence': '```lyra-questions\n{}\n```', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Bad ev singular', 'evidence': '```lyra-question\n{}\n```', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Bad ev singular tilde', 'evidence': '~~~lyra-question\n{}\n~~~', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Unclosed', 'evidence': '```python\ncode', 'questions': [{'label': 'Q?'}]},
      {'to': 'owner', 'title': 'Empty opt', 'evidence': 'ok', 'questions': [{'label': 'Pick', 'type': 'choice', 'options': []}]},
    ):
      r_bad = self._call_tool(base, ba, 'ask_owner', bad_spec)[2]['result']
      self.assertTrue(r_bad['isError'], bad_spec)
      self.assertEqual((r_bad['structuredContent']['status'], r_bad['structuredContent']['error']),
                       (422, 'bad_question_card'), bad_spec)
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM messages')[0], msg_before_q)

    ask_to = self._call_tool(base, ba, 'ask_owner', {
      'to': 'owner', 'title': 'Release Decision', 'evidence': 'All tests green.',
      'questions': [{'label': 'Deploy now?', 'type': 'choice', 'options': ['Yes', 'Wait']}],
    })[2]['result']['structuredContent']['message']
    ask_conv = self._call_tool(base, ba, 'ask_owner', {
      'conversation_id': proj['conversation_id'], 'title': 'Proj Q', 'evidence': 'Checking',
      'questions': [{'label': 'Approve?'}],
    })[2]['result']['structuredContent']['message']
    ask_rep = self._call_tool(base, ba, 'ask_owner', {
      'reply_to_message_id': m1['id'], 'title': 'Reply Q', 'evidence': 'On thread',
      'questions': [{'label': 'Proceed?', 'type': 'multi', 'options': ['A', 'B'], 'allow_other': True}],
    })[2]['result']['structuredContent']['message']
    self.assertIn('```lyra-questions', ask_to['body'])
    owner_p = app.db.one("SELECT * FROM principals WHERE kind='owner'")

    # Task #466: evidence can be left out of an Owner DM and nowhere else.
    bare = {'title': 'Quick one', 'questions': [{'label': 'Tea or coffee?', 'type': 'choice', 'options': ['Tea', 'Coffee']}]}
    peer_m = self._call_tool(base, ba, 'send_message', {'to': 'peermsg', 'body': 'peer chat'})[2]['result']['structuredContent']['message']
    count = app.db.one('SELECT COUNT(*) FROM messages')[0]
    for target in ({'conversation_id': proj['conversation_id']}, {'reply_to_message_id': m1['id']}, {'to': 'peermsg'},
                   {'conversation_id': peer_m['conversation_id']}, {'conversation_id': 999999}, {'to': 'nobody-here'}):
      refused = self._call_tool(base, ba, 'ask_owner', {**bare, **target})[2]['result']
      self.assertTrue(refused['isError'], target)
      self.assertEqual((refused['structuredContent']['status'], refused['structuredContent']['error']),
                       (422, 'bad_question_card'), target)
    self.assertEqual(app.db.one('SELECT COUNT(*) FROM messages')[0], count)
    for target in ({'to': 'owner'}, {'to': '@owner'}, {'conversation_id': ask_to['conversation_id']},
                   {'reply_to_message_id': ask_to['id']}):
      sent = self._call_tool(base, ba, 'ask_owner', {**bare, **target})[2]['result']['structuredContent']['message']
      self.assertTrue(sent['body'].startswith('```lyra-questions\n'), target)
      self.assertEqual(sent['conversation_id'], ask_to['conversation_id'])
    self.assertTrue(self._call_tool(base, bb, 'ask_owner', {**bare, 'conversation_id': ask_to['conversation_id']})[2]['result']['isError'],
                    "another agent's DM stays closed")
    self._call_tool(base, ba, 'withdraw_question_card', {'message_id': sent['id']})
    self.assertEqual(len(app.open_questions(owner_p)), 3)

    # Peer cannot withdraw, asker succeeds -> open card decrements
    self.assertEqual(self._call_tool(base, bb, 'withdraw_question_card', {'message_id': ask_to['id']})[2]['result']['structuredContent']['status'], 403)
    wd_ok = self._call_tool(base, ba, 'withdraw_question_card', {'message_id': ask_to['id'], 'card_index': 0})[2]['result']['structuredContent']
    self.assertEqual(wd_ok['reason'], 'withdrawn')
    self.assertEqual(len(app.open_questions(owner_p)), 2)
    self.assertEqual(ask_conv['conversation_id'], proj['conversation_id'])
    self.assertEqual(ask_rep['reply_to']['id'], m1['id'])

    # Audience isolation 401 across messaging/search/pin/comment REST endpoints
    for pth in (
      '/api/v1/messages/search?query=NEEDLE',
      f"/api/v1/messages/{m1['id']}/location",
      '/api/v1/history?with=owner',
      f"/api/v1/conversations/{proj['conversation_id']}/pins",
      f'/api/v1/comments/{tid}',
    ):
      self.assertEqual(self._json_req(base, 'GET', pth, headers={'Authorization': f'Bearer {ba}'})[0], 401, pth)

  # --- 12. get_me, list_teammates, timeline & task writes isolation -----

  def test_get_me_follows_appointments_on_the_same_bearer(self):
    _d, settings, _clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, token, agent = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Roles', handle='role-mcp')

    def me():
      return self._call_tool(base, token['access_token'], 'get_me')[2]['result']['structuredContent']

    member = me()
    self.assertIsNone(member['principal']['role'])
    self.assertEqual((member['current_role'], member['effective_roles']), ('member', ['member']))
    for key in ('charter_tiers', 'charters', 'role_policies'):
      self.assertEqual(member[key], [])
    app.appoint_consul(agent['id'])
    consul = me()
    self.assertEqual((consul['principal']['role'], consul['current_role']), ('consul', 'consul'))
    self.assertEqual(consul['effective_roles'], ['member', 'senator', 'consul'])
    self.assertEqual(consul['charter_tiers'], ['senator'])
    app.dismiss_consul(agent['id'])
    senator = me()
    self.assertEqual(senator['current_role'], 'senator')
    self.assertEqual(senator['effective_roles'], ['member', 'senator'])
    for key in ('charter_tiers', 'charters', 'role_policies'):
      self.assertEqual(senator[key], consul[key])

  def test_mcp_identity_teammates_and_task_execution_isolation(self):
    _d, settings, clock, app, base = self._boot()
    jar, _ = self._login_owner(base, settings)
    _, tok_sen, sen = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Sen Exec', handle='senexec')
    _, tok_dev, dev = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Dev Exec', handle='devexec')
    _gjar, _gpid, ghandle = self._enroll_guest(base, jar, PUBLIC_URL, username='g_exec')
    bsen, bdev = tok_sen['access_token'], tok_dev['access_token']
    self.assertEqual(self._json_req(base, 'POST', '/api/v1/senate/senators', {'principal_id': sen['id']},
                                    headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)

    # Seed sensitive host/instance_id/host_metrics/model_catalog in DB presence rows
    with app.db.tx() as c:
      for pid, host in ((sen['id'], 'senator-lan-host.local'), (dev['id'], 'dev-mac-studio.local')):
        c.execute(
          'UPDATE presence SET host=?, instance_id=?, host_metrics=?, model_catalog=?, capabilities=? WHERE principal_id=?',
          (host, f'inst_{pid}', '{"cpu_pct":99}', '{"models":["secret"]}', '{"images":true,"files":true}', pid),
        )
    self.assertEqual(self._rpc(base, bdev, {'jsonrpc': '2.0', 'id': 'p_dev', 'method': 'ping'})[0], 200)

    # get_me: strips control/host/instance_id/host_metrics/model_catalog, keeps principal/presence/my_roles
    me = self._call_tool(base, bsen, 'get_me')[2]['result']['structuredContent']
    self.assertEqual(me['principal']['handle'], 'senexec')
    self.assertNotIn('is_pool_reporter', me['principal'])
    for forbidden_top in ('control', 'model_control', 'compact_control', 'steer_control'):
      self.assertNotIn(forbidden_top, me)
    for forbidden_pres in ('host', 'instance_id', 'host_metrics', 'model_catalog'):
      self.assertNotIn(forbidden_pres, me['presence'])
    self.assertEqual(me['current_role'], 'senator')
    self.assertEqual(me['effective_roles'], ['member', 'senator'])
    self.assertEqual(me['charter_tiers'], ['senator'])
    self.assertEqual([ch['tier'] for ch in me['charters']], ['senator'])
    self.assertEqual([p['role'] for p in me['role_policies']], ['senator'])

    # list_teammates: strips 'host' from every entry
    tm = self._call_tool(base, bsen, 'list_teammates')[2]['result']['structuredContent']['teammates']
    dev_row = next(r for r in tm if r['handle'] == 'devexec')
    self.assertNotIn('host', dev_row)
    self.assertTrue(all('host' not in r for r in tm))

    # Project setup: dev owns proj_dev (Senator is NOT a member); proj_shared has both (dev is assignee, sen is member-only or PM)
    hdm = self._json_req(base, 'POST', '/api/v1/messages', {'to': ghandle, 'body': 'Private DM origin'},
                         headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    dm_dev = self._json_req(base, 'POST', '/api/v1/messages', {'to': 'devexec', 'body': 'Dev-only ref'},
                            headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    proj_dev = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Dev Exclusive Proj', 'pm_principal_id': dev['id'], 'member_ids': [dev['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task_dev = self._json_req(base, 'POST', f"/api/v1/projects/{proj_dev['id']}/tasks", {
      'title': 'Private Dev Task', 'assignee_ids': [dev['id']], 'origin_message_id': hdm['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']

    proj_shared = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Shared Exec Proj', 'pm_principal_id': dev['id'], 'member_ids': [dev['id'], sen['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    task_shared = self._json_req(base, 'POST', f"/api/v1/projects/{proj_shared['id']}/tasks", {
      'title': 'Shared Exec Task', 'assignee_ids': [dev['id']], 'origin_message_id': hdm['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']

    # Non-member Senator gets 403 project_forbidden on ALL THREE task tools
    for tool, args in (
      ('get_task_timeline', {'task_id': task_dev['id']}),
      ('add_task_event', {'task_id': task_dev['id'], 'summary': 'Senator intrude'}),
      ('update_task', {'task_id': task_dev['id'], 'expected_version': task_dev['version'], 'status': 'done'}),
    ):
      res_nf = self._call_tool(base, bsen, tool, args)[2]['result']
      self.assertTrue(res_nf['isError'], tool)
      self.assertEqual((res_nf['structuredContent']['status'], res_nf['structuredContent']['error']),
                       (403, 'project_forbidden'), tool)

    # Member Senator (sen is in proj_shared members & has senator role) cannot cite non-member source_message_id or human_dm!
    self.assertEqual(self._call_tool(base, bsen, 'add_task_event', {
      'task_id': task_shared['id'], 'summary': 'Bad ref', 'source_message_id': dm_dev['id'],
    })[2]['result']['structuredContent']['status'], 403)
    self.assertEqual(self._call_tool(base, bsen, 'add_task_event', {
      'task_id': task_shared['id'], 'summary': 'Bad dm', 'source_message_id': hdm['id'],
    })[2]['result']['structuredContent']['status'], 403)

    # Plain non-assignee project member can read timeline, but gets 403 project_forbidden on add_task_event/update_task;
    # and when outside the task's chat, chat-derived Gantt spans are withheld while project milestones stay visible!
    _, tok_plain, plain = self._dcr_to_token(base, app, settings, owner_jar=jar, client_name='Plain M', handle='plainm')
    bplain = tok_plain['access_token']
    proj_shared2 = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Shared Member Guard', 'pm_principal_id': dev['id'], 'member_ids': [dev['id'], sen['id'], plain['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']

    # Upload an attachment into dev's private DM (not human_dm) to verify non-chat DM origin/source/attachment scrubbing
    dev_p = app.db.one('SELECT * FROM principals WHERE id=?', (dev['id'],))
    dm_att = app.upload_attachment(
      dev_p, b'\x89PNG\r\n\x1a\n' + bytes(64),
      filename='dm-private-secret.png', declared_type='image/png',
    )
    dm_dev_att = app.send(
      dev_p, to='owner', body='DM with confidential image', attachment_ids=[dm_att['id']],
    )['message']

    task_shared2 = self._json_req(base, 'POST', f"/api/v1/projects/{proj_shared2['id']}/tasks", {
      'title': 'Assignee Only Task', 'assignee_ids': [dev['id']], 'origin_message_id': dm_dev_att['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']

    # Post an Owner REST milestone referencing the private DM source message & private attachment (with idempotency key)
    st_ev_dm, _, ev_dm_res = self._json_req(base, 'POST', f"/api/v1/tasks/{task_shared2['id']}/history", {
      'kind': 'milestone', 'stage': 'spec', 'summary': 'Private DM linked milestone',
      'source_message_id': dm_dev_att['id'],
      'artifact_refs': {'commit': 'abcdef1', 'attachment_ids': [dm_att['id']]},
      'idempotency_key': 'priv_dm_ev1',
    }, headers={'Origin': PUBLIC_URL}, jar=jar)
    self.assertEqual(st_ev_dm, 200, ev_dm_res)

    # Create a real task-chat message + claim so chat-derived Gantt spans exist in task_shared2['conversation_id']
    clock.advance(5)
    tchat_msg = self._json_req(base, 'POST', f"/api/v1/conversations/{task_shared2['conversation_id']}/messages", {
      'body': '@devexec SECRET_TASK_CHAT_DISPATCH please execute',
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    clock.advance(10)
    cl_dev = self._call_tool(base, bdev, 'get_pending_messages', {'wait': 0, 'limit': 5})[2]['result']['structuredContent']['messages']
    tchat_lease = next(m['lease_id'] for m in cl_dev if m['message']['id'] == tchat_msg['id'])
    clock.advance(15)
    self._call_tool(base, bdev, 'ack_message', {'lease_id': tchat_lease, 'outcome': 'delivered'})
    self._call_tool(base, bdev, 'add_task_event', {
      'task_id': task_shared2['id'], 'summary': 'Milestone visible to project members',
      'stage': 'build', 'idempotency_key': 'pub_ms_1',
    })

    # Participant dev IS in the task chat & DM: sees chat-derived Gantt spans AND their accessible DM origin/attachment
    tl_dev = self._call_tool(base, bdev, 'get_task_timeline', {'task_id': task_shared2['id']})[2]['result']['structuredContent']
    dev_chat_mids = {sp.get('from_mid') for ln in tl_dev['gantt']['lanes'] for sp in ln['spans'] if sp.get('from_mid')}
    self.assertIn(tchat_msg['id'], dev_chat_mids)
    self.assertEqual(tl_dev['task']['origin_message_id'], dm_dev_att['id'])
    self.assertEqual(tl_dev['origin']['message_id'], dm_dev_att['id'])
    self.assertEqual(tl_dev['entries'][1]['source_message_id'], dm_dev_att['id'])
    self.assertEqual(tl_dev['entries'][1]['artifact_refs']['attachment_ids'], [dm_att['id']])

    # Senator sen & member plain are in project_members but NOT in task_shared2 chat or dev's DM:
    # - Milestone entries remain visible
    # - ZERO chat-derived Gantt spans / message IDs / live turn info appear
    # - Private agent DM origin_message_id, source_message_id, source_conversation_id, and attachment metadata are ALL scrubbed!
    for tok_non_chat in (bplain, bsen):
      tl_nc = self._call_tool(base, tok_non_chat, 'get_task_timeline', {'task_id': task_shared2['id']})[2]['result']['structuredContent']
      self.assertEqual(tl_nc['gantt']['data_source'], 'history_only')
      self.assertTrue(any(e['summary'] == 'Milestone visible to project members' for e in tl_nc['entries']))
      nc_spans = [sp for ln in tl_nc['gantt']['lanes'] for sp in ln['spans']]
      self.assertFalse(any(sp.get('from_mid') or sp.get('to_mid') or sp.get('live') for sp in nc_spans), nc_spans)
      self.assertNotEqual(tl_dev['gantt']['data_source'], 'history_only')
      self.assertIsNone(tl_nc['task']['origin_message_id'])
      self.assertIsNone(tl_nc['origin'])
      ev_linked = next(e for e in tl_nc['entries'] if e['summary'] == 'Private DM linked milestone')
      self.assertIsNone(ev_linked['source_message_id'])
      self.assertIsNone(ev_linked['source_conversation_id'])
      self.assertEqual(ev_linked['artifact_refs'], {'commit': 'abcdef1', 'branch': None, 'tag': None, 'attachment_ids': [], 'attachments': []})
      self.assertNotIn(dm_att['sha256'], json.dumps(tl_nc))
      self.assertNotIn('dm-private-secret.png', json.dumps(tl_nc))

      # list_tasks & get_task also scrub private agent DM origin_message_id
      gt_nc = self._call_tool(base, tok_non_chat, 'get_task', {'task_id': task_shared2['id']})[2]['result']['structuredContent']['task']
      self.assertIsNone(gt_nc['origin_message_id'])
      lt_nc = next(t for t in self._call_tool(base, tok_non_chat, 'list_tasks', {'project_id': proj_shared2['id']})[2]['result']['structuredContent']['tasks']
                   if t['id'] == task_shared2['id'])
      self.assertIsNone(lt_nc['origin_message_id'])

    # Senator sen calling add_task_event (including replaying Owner's private-DM-linked idempotency_key)
    # and update_task on task_shared2 also returns scrubbed timeline_entry & task (zero private DM/attachment leak)
    sen_priv_replay = self._call_tool(base, bsen, 'add_task_event', {
      'task_id': task_shared2['id'], 'summary': 'Private DM linked milestone', 'idempotency_key': 'priv_dm_ev1',
    })[2]['result']['structuredContent']
    self.assertTrue(sen_priv_replay['idempotent'])
    self.assertIsNone(sen_priv_replay['task']['origin_message_id'])
    self.assertIsNone(sen_priv_replay['timeline_entry']['source_message_id'])
    self.assertIsNone(sen_priv_replay['timeline_entry']['source_conversation_id'])
    self.assertEqual(sen_priv_replay['timeline_entry']['artifact_refs'],
                     {'commit': 'abcdef1', 'branch': None, 'tag': None, 'attachment_ids': [], 'attachments': []})
    self.assertNotIn(dm_att['sha256'], json.dumps(sen_priv_replay))
    self.assertNotIn('dm-private-secret.png', json.dumps(sen_priv_replay))

    sen_ev = self._call_tool(base, bsen, 'add_task_event', {
      'task_id': task_shared2['id'], 'summary': 'Senator shared-proj review', 'idempotency_key': 'sen_ev_k1',
    })[2]['result']['structuredContent']
    self.assertIsNone(sen_ev['task']['origin_message_id'])
    sen_ev_dup = self._call_tool(base, bsen, 'add_task_event', {
      'task_id': task_shared2['id'], 'summary': 'Senator shared-proj review', 'idempotency_key': 'sen_ev_k1',
    })[2]['result']['structuredContent']
    self.assertIsNone(sen_ev_dup['task']['origin_message_id'])
    sen_upd = self._call_tool(base, bsen, 'update_task', {
      'task_id': task_shared2['id'], 'expected_version': sen_ev['task']['version'], 'history_note': 'Updated cleanly',
    })[2]['result']['structuredContent']['task']
    self.assertIsNone(sen_upd['origin_message_id'])

    self.assertEqual(self._call_tool(base, bplain, 'add_task_event', {
      'task_id': task_shared2['id'], 'summary': 'Unauthorized plain member',
    })[2]['result']['structuredContent']['status'], 403)
    self.assertEqual(self._call_tool(base, bplain, 'update_task', {
      'task_id': task_shared2['id'], 'expected_version': sen_upd['version'], 'status': 'done',
    })[2]['result']['structuredContent']['status'], 403)

    # P1 Gantt cache revocation regression (#14346):
    # Caller stays in task chat while source-conversation membership is revoked within the 30s cache window;
    # restricted MCP view must bypass _GANTT_CACHE and clear source/origin IDs from BOTH entries and gantt!
    clear_gantt_cache()
    proj_src = self._json_req(base, 'POST', '/api/v1/projects', {
      'name': 'Revocable Source Chat', 'pm_principal_id': plain['id'], 'member_ids': [dev['id'], plain['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['project']
    src_msg = self._json_req(base, 'POST', f"/api/v1/conversations/{proj_src['conversation_id']}/messages", {
      'body': 'Confidential source message before task open',
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    clock.advance(60)
    task_cache_rev = self._json_req(base, 'POST', f"/api/v1/projects/{proj_shared2['id']}/tasks", {
      'title': 'Gantt Cache Revocation Check', 'assignee_ids': [dev['id']], 'origin_message_id': src_msg['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[2]['task']
    st_rev_ev, _, rev_ev_res = self._json_req(base, 'POST', f"/api/v1/tasks/{task_cache_rev['id']}/history", {
      'kind': 'milestone', 'stage': 'spec', 'summary': 'Milestone from revocable source chat',
      'source_message_id': src_msg['id'],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)
    self.assertEqual(st_rev_ev, 200, rev_ev_res)

    tl_before = self._call_tool(base, bdev, 'get_task_timeline', {'task_id': task_cache_rev['id']})[2]['result']['structuredContent']
    self.assertEqual(tl_before['gantt']['data_source'], 'history_only')
    self.assertEqual(tl_before['task']['origin_message_id'], src_msg['id'])
    self.assertEqual(tl_before['origin']['message_id'], src_msg['id'])
    ms_before = next(e for e in tl_before['entries'] if e['summary'] == 'Milestone from revocable source chat')
    self.assertEqual(ms_before['source_message_id'], src_msg['id'])
    before_spans = [sp for ln in tl_before['gantt']['lanes'] for sp in ln['spans']]
    self.assertTrue(any(sp.get('from_mid') == src_msg['id'] and sp.get('to_mid') == src_msg['id'] for sp in before_spans), before_spans)
    self.assertEqual(tl_before['gantt']['window']['start'], float(src_msg['created_at']))
    self.assertFalse(any(len(k) > 3 and k[3] == f"mcp-agent:{dev['id']}" for k in list(_GANTT_CACHE.keys())))

    # Revoke dev's membership in proj_src ONLY while keeping dev in proj_shared2 & task_cache_rev's task chat
    self.assertEqual(self._json_req(base, 'PATCH', f"/api/v1/projects/{proj_src['id']}", {
      'member_ids': [plain['id']],
    }, headers={'Origin': PUBLIC_URL}, jar=jar)[0], 200)
    clock.advance(1)
    tl_after = self._call_tool(base, bdev, 'get_task_timeline', {'task_id': task_cache_rev['id']})[2]['result']['structuredContent']
    self.assertIsNone(tl_after['task']['origin_message_id'])
    self.assertIsNone(tl_after['origin'])
    ms_after = next(e for e in tl_after['entries'] if e['summary'] == 'Milestone from revocable source chat')
    self.assertIsNone(ms_after['source_message_id'])
    self.assertIsNone(ms_after['source_conversation_id'])
    self.assertEqual(tl_after['gantt']['data_source'], 'history_only')
    after_spans = [sp for ln in tl_after['gantt']['lanes'] for sp in ln['spans']]
    self.assertTrue(after_spans)
    self.assertTrue(all(sp.get('from_mid') is None and sp.get('to_mid') is None for sp in after_spans), after_spans)
    self.assertEqual(tl_after['gantt']['window']['start'], float(task_cache_rev['created_at']))

    # Defense-in-depth: cached callers (non-None cache_ns) key on visible origin & entry source refs
    clear_gantt_cache()
    t_cached = float(clock())
    with app.db.lock:
      conn = app.db.conn
      m_before = compute_timeline_metrics(
        copy.deepcopy(tl_before['task']), tl_before['origin'], copy.deepcopy(tl_before['entries']), t_cached,
      )
      g_cached_1 = load_gantt_timeline(
        conn, tl_before['task'], tl_before['origin'], tl_before['entries'], m_before, t_cached,
        conversation_id=task_cache_rev['conversation_id'], viewer_scope='owner', cache_ns='rev_test', allow_release_ref=True,
      )
      self.assertEqual(g_cached_1['data_source'], 'history_only')
      self.assertTrue(any(sp.get('from_mid') == src_msg['id'] for ln in g_cached_1['lanes'] for sp in ln['spans']))
      self.assertEqual(g_cached_1['window']['start'], float(src_msg['created_at']))
      self.assertEqual(len(_GANTT_CACHE), 1)

      m_after = compute_timeline_metrics(
        copy.deepcopy(tl_after['task']), tl_after['origin'], copy.deepcopy(tl_after['entries']), t_cached + 1.0,
      )
      g_cached_2 = load_gantt_timeline(
        conn, tl_after['task'], tl_after['origin'], tl_after['entries'], m_after, t_cached + 1.0,
        conversation_id=task_cache_rev['conversation_id'], viewer_scope='owner', cache_ns='rev_test', allow_release_ref=True,
      )
      self.assertEqual(g_cached_2['data_source'], 'history_only')
      cached_spans_2 = [sp for ln in g_cached_2['lanes'] for sp in ln['spans']]
      self.assertTrue(cached_spans_2)
      self.assertTrue(all(sp.get('from_mid') is None and sp.get('to_mid') is None for sp in cached_spans_2), cached_spans_2)
      self.assertEqual(g_cached_2['window']['start'], float(task_cache_rev['created_at']))
    clear_gantt_cache()

    # Dev (assignee & PM) get_task_timeline scrubs human_dm origin
    tl = self._call_tool(base, bdev, 'get_task_timeline', {'task_id': task_dev['id']})[2]['result']['structuredContent']
    self.assertIsNone(tl['task']['origin_message_id'])
    self.assertIsNone(tl['origin'])

    # Dev add_task_event (with idempotency + handoff) & update_task (status, active_worker_id clear, stale 409)
    ev1_res = self._call_tool(base, bdev, 'add_task_event', {
      'task_id': task_dev['id'], 'summary': 'Implemented core', 'kind': 'milestone',
      'stage': 'build', 'handoff_to': dev['id'], 'idempotency_key': 'ev_k1',
    })[2]['result']
    self.assertFalse(ev1_res['isError'], ev1_res)
    ev1 = ev1_res['structuredContent']
    self.assertIsNone(ev1['task']['origin_message_id'])
    self.assertEqual(ev1['task']['active_worker_principal_id'], dev['id'])
    ev1_dup = self._call_tool(base, bdev, 'add_task_event', {
      'task_id': task_dev['id'], 'summary': 'Implemented core', 'idempotency_key': 'ev_k1',
    })[2]['result']['structuredContent']
    self.assertTrue(ev1_dup['idempotent'])
    self.assertIsNone(ev1_dup['task']['origin_message_id'])

    ev_clear = self._call_tool(base, bdev, 'add_task_event', {
      'task_id': task_dev['id'], 'summary': 'Pause handoff', 'handoff_to': None,
    })[2]['result']['structuredContent']
    self.assertIsNone(ev_clear['task']['active_worker_principal_id'])

    cur_v = ev_clear['task']['version']
    upd1 = self._call_tool(base, bdev, 'update_task', {
      'task_id': task_dev['id'], 'expected_version': cur_v, 'status': 'blocked',
      'blocked_reason': 'Waiting on QA', 'active_worker_id': dev['id'], 'history_note': 'Paused cleanly',
    })[2]['result']['structuredContent']['task']
    self.assertEqual((upd1['status'], upd1['blocked_reason']), ('blocked', 'Waiting on QA'))
    self.assertEqual(upd1['active_worker_principal_id'], dev['id'])
    self.assertIsNone(upd1['origin_message_id'])

    upd2 = self._call_tool(base, bdev, 'update_task', {
      'task_id': task_dev['id'], 'expected_version': upd1['version'],
      'active_worker_id': None, 'blocked_reason': None, 'status': 'in_progress',
    })[2]['result']['structuredContent']['task']
    self.assertIsNone(upd2['active_worker_principal_id'])
    self.assertIsNone(upd2['blocked_reason'])
    self.assertEqual(self._call_tool(base, bdev, 'update_task', {
      'task_id': task_dev['id'], 'expected_version': upd1['version'], 'status': 'done',
    })[2]['result']['structuredContent']['status'], 409)

    # Audience isolation 401 across /api/v1/me, teammates & task REST endpoints
    for mth, pth, pld in (
      ('GET', '/api/v1/me', None),
      ('GET', '/api/v1/teammates', None),
      ('GET', f"/api/v1/tasks/{task_dev['id']}/timeline", None),
      ('POST', f"/api/v1/tasks/{task_dev['id']}/history", {'summary': 'rest'}),
      ('PATCH', f"/api/v1/tasks/{task_dev['id']}", {'status': 'open'}),
    ):
      self.assertEqual(self._json_req(base, mth, pth, pld, headers={'Authorization': f'Bearer {bdev}'})[0], 401, (mth, pth))

    clock.advance(1)


if __name__ == '__main__':
  unittest.main()
