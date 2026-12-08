"""Tests for Task #212 Phase 1: Universal Remote MCP Bridge & OAuth 2.1."""

import base64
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

from lyra_server import backup, config, security  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.mcp import _infer_mcp_provider  # noqa: E402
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

    # Notification -> 202 empty body, zero Mcp-Session-Id, and ZERO tool side effects (send / claim / ack)
    m_not_lease = self._json_req(base, 'POST', '/api/v1/messages', {'to': _seat['handle'], 'body': 'Notif unacked msg'},
                                 headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']
    p_not_lease = self._call_tool(base, bearer, 'get_pending_messages', {'limit': 1})[2]['result']['structuredContent']
    lease_unacked = p_not_lease['messages'][0]['lease_id']
    m_not_wait = self._json_req(base, 'POST', '/api/v1/messages', {'to': _seat['handle'], 'body': 'Notif waiting msg'},
                                headers={'Origin': PUBLIC_URL}, jar=jar)[2]['message']

    for notif_payload in (
      {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
      {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'send_message', 'arguments': {'to': 'owner', 'body': 'NOTIF_MUST_NOT_SEND'}}},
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

    self.assertIsNone(app.db.one("SELECT 1 FROM messages WHERE body='NOTIF_MUST_NOT_SEND'"))
    wait_row = app.db.one('SELECT state, lease_id FROM messages WHERE id=?', (m_not_wait['id'],))
    self.assertEqual((wait_row['state'], wait_row['lease_id']), ('waiting', None))
    att_unacked = app.db.one('SELECT outcome FROM delivery_attempts WHERE lease_id=?', (lease_unacked,))
    self.assertIsNone(att_unacked['outcome'])
    self.assertEqual(app.db.one('SELECT state FROM messages WHERE id=?', (m_not_lease['id'],))['state'], 'waiting')

    # tools/list -> exact 9 tools
    st_tl, _, d_tl = self._rpc(base, bearer, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    self.assertEqual(st_tl, 200)
    self.assertEqual({t['name'] for t in d_tl['result']['tools']}, {
      'list_conversations', 'read_conversation', 'get_pending_messages',
      'send_message', 'reply_message', 'react_message', 'ack_message',
      'list_tasks', 'get_task',
    })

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

    big_body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping', 'pad': 'x' * 70000}).encode('utf-8')
    st_413, _, _ = self._http(base, 'POST', '/mcp', body=big_body,
                              headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {bearer}'})
    self.assertEqual(st_413, 413)

    # Raw socket: Transfer-Encoding: chunked -> 400; dual Content-Length -> 400
    port = app.settings.port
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
    self.assertNotIn('501', pipe_resp)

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

    # Forbidden parameter injection and attachment_ids rejection -> -32602
    for bad_arg in ({'principal_id': 1}, {'admin': True}, {'role': 'consul'}, {'include_all': True}):
      st_inj, _, d_inj = self._call_tool(base, bearer, 'list_conversations', bad_arg)
      self.assertEqual(st_inj, 200)
      self.assertEqual(d_inj['error']['code'], -32602)
    st_att1, _, d_att1 = self._call_tool(base, bearer, 'send_message', {'to': 'owner', 'body': 'x', 'attachment_ids': [1]})
    self.assertEqual(d_att1['error']['code'], -32602)
    st_att2, _, d_att2 = self._call_tool(base, bearer, 'reply_message', {'message_id': 1, 'body': 'x', 'attachment_ids': [1]})
    self.assertEqual(d_att2['error']['code'], -32602)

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
    self.assertEqual(SCHEMA_VERSION, 31)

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


if __name__ == '__main__':
  unittest.main()
