"""Task #556 Commit 1: Public read-only widget shares (schema v78, ACLs, security, GC, backup & downgrade_v77)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server import db as lyra_db  # noqa: E402
from lyra_server import widget_shares  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v77, as_v78  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_server import Client, ServerCase  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, TRUSTED_HOME, _signup_grants  # noqa: E402
from test_task382_widget_media import _make_png  # noqa: E402


def _extract_set_cookie_value(headers, name='lyra_ws_share'):
  vals = headers.get_all('Set-Cookie') or [] if hasattr(headers, 'get_all') else []
  for hdr in vals:
    first = hdr.split(';', 1)[0].strip()
    k, sep, v = first.partition('=')
    if sep and k == name:
      return v, hdr
  return None, None


class _ShareBase(ServerCase):
  overrides = {'LYRA_TRUST_PROXY_HEADERS': '1'}

  def _trust(self, owner, guest, origin=TRUSTED_HOME):
    self.api(owner, 'PATCH', f'admin/guests/{guest.pid}', {'trusted_origin': origin})

  def _upload_image(self, client, data, filename='chart.png', *, cid=None):
    path = '/api/v1/attachments' + (f'?conversation_id={cid}' if cid is not None else '')
    st, res = client.call('POST', path, data, {'Content-Type': 'image/png', 'X-Filename': filename})
    self.assertEqual(st, 200, res)
    return res['attachment']

  def _send_widget(self, actor, cid, title='Demo Widget', *, html='<div>v1</div>', mode='live',
                   controller=None, public=None, media_ids=None, height_hint=420):
    payload = {
      'html': html,
      'title': title,
      'mode': mode,
      'summary': f'Summary for {title}',
      'body': f'Body for {title}',
      'height_hint': height_hint,
    }
    if mode == 'live':
      payload['public'] = public if public is not None else {'tab': 'overview', 'count': 1}
    if controller is not None:
      payload['controller_principal_id'] = controller
    if media_ids is not None:
      payload['media_attachment_ids'] = media_ids
    st, res = actor.call('POST', f'/api/v1/conversations/{cid}/widgets', payload)
    self.assertEqual(st, 201, res)
    return res['message']['id']

  def _assert_public_headers(self, headers, *, expect_cache=None):
    self.assertEqual(headers.get('X-Robots-Tag'), 'noindex, nofollow')
    self.assertEqual(headers.get('Referrer-Policy'), 'no-referrer')
    self.assertEqual(headers.get('X-Frame-Options'), 'DENY')
    self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
    if expect_cache is not None:
      self.assertEqual(headers.get('Cache-Control'), expect_cache)

  def _anon(self):
    return Client(self.base, origin=False)


class WidgetShareAclAndValidationTests(_ShareBase):
  def test_owner_only_acl_and_passcode_expiry_validation(self):
    owner = self.owner()
    plain = self.agent(owner, 'plain_sh')
    senator = self.agent(owner, 'sen_sh')
    consul = self.agent(owner, 'con_sh')
    self.api(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})
    proj = self.api(owner, 'POST', 'projects', {'name': 'ShareProj', 'member_ids': [plain.pid, senator.pid, consul.pid]})['project']
    cid = proj['conversation_id']

    # Guest cookie, Guest bearer (lyg_), Guest shell (lygs_), and widget bot (lywb_).
    guest_cookie = _signup_grants(
      self, owner, 'guest_sh',
      project_grants=[dict(project_id=proj['id'], wake='all')],
    )
    self.api(owner, 'PATCH', f'admin/guests/{guest_cookie.pid}', {'trusted_origin': TRUSTED_HOME})
    lyg_tok = self.api(owner, 'POST', f'admin/guests/{guest_cookie.pid}/token/rotate', {}, expected=201)['token']
    guest_bearer = Client(self.base, origin=False)
    guest_bearer.token = lyg_tok
    st_sl, res_sl = Client(self.base, origin=TRUSTED_HOME).call(
      'POST', '/api/v1/auth/guest/shell-login',
      {'username': guest_cookie.username, 'password': GUEST_PASSWORD},
    )
    self.assertEqual(st_sl, 200, res_sl)
    guest_shell = Client(self.base, origin=TRUSTED_HOME)
    guest_shell.token = res_sl['token']

    mid = self._send_widget(plain, cid, 'ACL Widget', controller=plain.pid)
    bot_tok = self.api(owner, 'POST', f'messages/{mid}/widget/bot', {'label': 'Bot', 'scopes': ['read_state']}, expected=201)['token']
    bot_client = Client(self.base, origin=False)
    bot_client.token = bot_tok

    # Owner creates a share with 1-click auto-generated passcode + default 7d expiry.
    st, created = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {})
    self.assertEqual(st, 201, created)
    share = created['share']
    gen_code = created['passcode']
    self.assertEqual(len(gen_code), 8)
    for ch in gen_code:
      self.assertIn(ch, widget_shares.PASSCODE_ALPHABET)
      self.assertNotIn(ch, '0O1Il')
    self.assertEqual(share['status'], 'active')
    self.assertEqual(share['code_version'], 1)
    self.assertFalse(share['stale_snapshot'])
    self.assertTrue(share['url'].endswith('/s/' + share['slug']))
    self.assertAlmostEqual(share['expires_at'] - share['created_at'], 7 * 86400, delta=2.0)
    self.assertNotIn('passcode', share)
    self.assertNotIn('passcode_hash', share)
    self.assertNotIn('passcode_salt', share)
    sid = share['id']

    # DB stores salted scrypt hash only (never plaintext).
    row = self.app.db.one('SELECT passcode_hash, passcode_salt FROM widget_shares WHERE id=?', (sid,))
    self.assertTrue(row['passcode_hash'].startswith('scrypt$16384$8$1$'))
    self.assertNotIn(gen_code, row['passcode_hash'])
    self.assertNotIn(gen_code, row['passcode_salt'])

    # Unauthenticated callers get 401 on every management endpoint.
    anon = self._anon()
    endpoints = [
      ('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'demo1234'}),
      ('GET', f'/api/v1/widgets/{mid}/shares', None),
      ('GET', '/api/v1/widget-shares', None),
      ('PATCH', f'/api/v1/widget-shares/{sid}', {'passcode': 'newcode1'}),
      ('POST', f'/api/v1/widget-shares/{sid}/refresh', {}),
      ('POST', f'/api/v1/widget-shares/{sid}/revoke', {}),
    ]
    for method, ep, body in endpoints:
      st_u, err_u = anon.call(method, ep, body)
      self.assertEqual(st_u, 401, (method, ep, err_u))

    # Every non-Owner (plain agent, Senator, Consul, Guest cookie, Guest bearer, Guest shell, Widget bot) gets 403 forbidden.
    for label, cli in (
      ('plain', plain),
      ('senator', senator),
      ('consul', consul),
      ('guest_cookie', guest_cookie),
      ('guest_bearer', guest_bearer),
      ('guest_shell', guest_shell),
      ('widget_bot', bot_client),
    ):
      for method, ep, body in endpoints:
        st_f, err_f = cli.call(method, ep, body)
        self.assertEqual((st_f, err_f.get('error')), (403, 'forbidden'), (label, method, ep, err_f))

    # Non-Owner sending invalid payload still gets 403 forbidden (not 422).
    st_bad_a, err_bad_a = consul.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'x', 'bogus': 1})
    self.assertEqual((st_bad_a, err_bad_a.get('error')), (403, 'forbidden'))

    # Owner CSRF check: cookie write without Origin rejected with 403.
    no_origin_owner = Client(self.base, origin=False)
    no_origin_owner.jar = owner.jar
    no_origin_owner.opener = owner.opener
    st_csrf, _ = no_origin_owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'valid123'})
    self.assertEqual(st_csrf, 403)

    # Passcode validation failures.
    for bad_code in ('', 'abc', 'a' * 33, ' abcd', 'abcd ', 'ab\ncd', 'ab\x07cd', 'ab\u202ecd', 12345):
      st_p, err_p = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': bad_code})
      self.assertEqual((st_p, err_p.get('error')), (422, 'bad_passcode'), (bad_code, err_p))

    # Expiry presets & validation. Custom Owner-supplied passcodes are NOT echoed back in the create response.
    for preset, delta in (('24h', 86400), ('7d', 7 * 86400), ('30d', 30 * 86400), ('never', None)):
      st_e, res_e = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'pass-ok', 'expires_in': preset})
      self.assertEqual(st_e, 201, res_e)
      self.assertNotIn('passcode', res_e)
      self.assertNotIn('pass-ok', json.dumps(res_e))
      if delta is None:
        self.assertIsNone(res_e['share']['expires_at'])
      else:
        self.assertAlmostEqual(res_e['share']['expires_at'] - res_e['share']['created_at'], delta, delta=2.0)

    # Custom future expires_at works; past or conflicting expires_in+expires_at fails with 422.
    st_fut, res_fut = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'cust-2026', 'expires_at': self.clock() + 3600})
    self.assertEqual(st_fut, 201, res_fut)
    self.assertNotIn('passcode', res_fut)
    self.assertNotIn('cust-2026', json.dumps(res_fut))
    for bad_exp in (
      {'passcode': 'cust-2026', 'expires_at': self.clock() - 10},
      {'passcode': 'cust-2026', 'expires_in': '24h', 'expires_at': self.clock() + 3600},
      {'passcode': 'cust-2026', 'expires_in': '99y'},
      {'passcode': 'cust-2026', 'expires_in': 0},
    ):
      st_be, err_be = owner.call('POST', f'/api/v1/widgets/{mid}/shares', bad_exp)
      self.assertEqual((st_be, err_be.get('error')), (422, 'bad_expiry'), (bad_exp, err_be))

    # Plaintext passcode never returned in GET, list, custom PATCH, refresh, or revoke.
    st_g1, g1 = owner.call('GET', f'/api/v1/widgets/{mid}/shares')
    st_g2, g2 = owner.call('GET', '/api/v1/widget-shares')
    self.assertEqual((st_g1, st_g2), (200, 200))
    for blob in (g1, g2):
      self.assertNotIn(gen_code, json.dumps(blob))
      self.assertNotIn('passcode_hash', json.dumps(blob))
      self.assertNotIn('passcode_salt', json.dumps(blob))

    st_u, u = owner.call('PATCH', f'/api/v1/widget-shares/{sid}', {'passcode': 'CustomCode99'})
    self.assertEqual(st_u, 200, u)
    self.assertEqual(u['share']['code_version'], 2)
    self.assertNotIn('passcode', u)
    self.assertNotIn('CustomCode99', json.dumps(u))

    # Server-generated rotation returns new code once.
    st_rg, rg = owner.call('PATCH', f'/api/v1/widget-shares/{sid}', {'generate_passcode': True})
    self.assertEqual(st_rg, 200, rg)
    self.assertEqual(rg['share']['code_version'], 3)
    self.assertEqual(len(rg['passcode']), 8)

    # Revoke is idempotent and blocks subsequent PATCH/refresh.
    st_rv1, rv1 = owner.call('POST', f'/api/v1/widget-shares/{sid}/revoke', {})
    st_rv2, rv2 = owner.call('POST', f'/api/v1/widget-shares/{sid}/revoke', {})
    self.assertEqual((st_rv1, st_rv2), (200, 200))
    self.assertEqual(rv1['share']['status'], 'revoked')
    self.assertEqual(rv1['share']['revoked_at'], rv2['share']['revoked_at'])
    st_p_rev, err_p_rev = owner.call('PATCH', f'/api/v1/widget-shares/{sid}', {'expires_in': '30d'})
    st_r_rev, err_r_rev = owner.call('POST', f'/api/v1/widget-shares/{sid}/refresh', {})
    self.assertEqual((st_p_rev, err_p_rev['error']), (409, 'share_revoked'))
    self.assertEqual((st_r_rev, err_r_rev['error']), (409, 'share_revoked'))


class WidgetShareSnapshotIsolationAndMediaTests(_ShareBase):
  def test_locked_page_zero_leak_pinned_snapshot_refresh_and_media_streaming(self):
    owner = self.owner()
    owner_pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    alice = self.agent(owner, 'alice_s')
    proj = self.api(owner, 'POST', 'projects', {'name': 'SecretProjName', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']

    png1 = _make_png(11)
    png2 = _make_png(22)
    other_png = _make_png(33)
    att1 = self._upload_image(alice, png1, 'figure_one.png', cid=cid)
    att2 = self._upload_image(alice, png2, 'figure_two.png', cid=cid)
    other_att = self._upload_image(alice, other_png, 'private_chat_img.png', cid=cid)
    # Bind other_att to an unrelated chat message.
    self.api(alice, 'POST', 'messages', {'conversation_id': cid, 'body': 'Secret chat msg', 'attachment_ids': [other_att['id']]})

    mid = self._send_widget(
      alice, cid, 'Confidential Title Alpha',
      html='<section id="app">Snapshot V1</section>',
      mode='live', controller=alice.pid,
      public={'version': 1, 'label': 'Pinned One'},
      media_ids=[att1['id']],
      height_hint=480,
    )
    # Add private state and widget chat to ensure zero leakage on /s/{slug}/data.
    self.api(alice, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 1,
      'private_states': {str(owner_pid): {'secret_hand': ['As', 'Ks']}, str(alice.pid): {'secret_hand': ['2c', '7d']}},
    })
    self.api(owner, 'POST', f'messages/{mid}/widget/chat', {'body': 'Internal table chatter'}, expected=201)

    # Create active share, expired share, and revoked share.
    st_c, created = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'Alpha2026', 'expires_in': '7d'})
    self.assertEqual(st_c, 201, created)
    share = created['share']
    slug = share['slug']
    sid = share['id']

    st_exp, exp_created = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'Beta2026', 'expires_in': 60})
    self.assertEqual(st_exp, 201)
    exp_slug = exp_created['share']['slug']

    st_rev, rev_created = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'Gamma2026', 'expires_in': '7d'})
    self.assertEqual(st_rev, 201)
    rev_slug = rev_created['share']['slug']
    self.api(owner, 'POST', f'widget-shares/{rev_created["share"]["id"]}/revoke', {})

    # Advance past exp_slug expiry (active slug stays live).
    self.clock.advance(120)

    # 1. Locked GET/HEAD /s/{slug} leaks ZERO title/author/existence distinction and is byte-identical.
    anon = self._anon()
    bodies = []
    for probe_slug in (slug, 'nonexistent_slug_xyz_1234', exp_slug, rev_slug):
      st_p, body = anon.call('GET', f'/s/{probe_slug}')
      self.assertEqual(st_p, 200)
      self._assert_public_headers(anon.last_headers, expect_cache='no-store')
      csp = anon.last_headers.get('Content-Security-Policy') or ''
      self.assertIn("default-src 'none'", csp)
      self.assertIn("frame-ancestors 'none'", csp)
      text = body.decode('utf-8')
      self.assertNotIn('Confidential Title Alpha', text)
      self.assertNotIn('SecretProjName', text)
      self.assertNotIn('alice_s', text)
      self.assertNotIn(probe_slug, text)
      bodies.append(body)
      st_h, hbody = anon.call('HEAD', f'/s/{probe_slug}')
      self.assertEqual((st_h, hbody), (200, b''))
      self._assert_public_headers(anon.last_headers, expect_cache='no-store')
    self.assertEqual(len(set(bodies)), 1, 'Locked HTML must be byte-identical regardless of slug state')

    # 2. Even an authenticated Owner session cookie is ignored on /s/{slug}/data and /media.
    st_o_data, err_o_data = owner.call('GET', f'/s/{slug}/data')
    self.assertEqual((st_o_data, err_o_data['error']), (401, 'share_locked'))
    st_o_media, err_o_media = owner.call('GET', f'/s/{slug}/media/m1')
    self.assertEqual((st_o_media, err_o_media['error']), (401, 'share_locked'))
    # Unauthenticated media request with invalid query params still gets 401 share_locked (never 422).
    st_unauth_q, err_unauth_q = anon.call('GET', f'/s/{slug}/media/m1?bad=1')
    self.assertEqual((st_unauth_q, err_unauth_q['error']), (401, 'share_locked'))

    # 3. Wrong/expired/revoked/nonexistent unlock all return identical 401 invalid_access_code.
    err_responses = []
    for probe_slug, code in (
      (slug, 'WrongCode'),
      ('nonexistent_slug_xyz_1234', 'Alpha2026'),
      (exp_slug, 'Beta2026'),
      (rev_slug, 'Gamma2026'),
    ):
      v = self._anon()
      st_u, err_u = v.call('POST', f'/s/{probe_slug}/unlock', {'passcode': code}, {'X-Forwarded-For': '192.0.2.10'})
      self.assertEqual(st_u, 401)
      self._assert_public_headers(v.last_headers, expect_cache='no-store')
      err_responses.append(err_u)
    self.assertEqual(len({json.dumps(e, sort_keys=True) for e in err_responses}), 1)

    # Cross-site Origin/Sec-Fetch-Site rejected on unlock.
    st_x, err_x = self._anon().call(
      'POST', f'/s/{slug}/unlock', {'passcode': 'Alpha2026'},
      {'Origin': 'https://evil.example', 'X-Forwarded-For': '192.0.2.11'},
    )
    self.assertEqual((st_x, err_x['error']), (403, 'bad_origin'))

    # 4. Unlock sets HttpOnly, SameSite=Lax, Path=/s/{slug}, and Secure on HTTPS proxy.
    visitor = self._anon()
    st_ok, res_ok = visitor.call(
      'POST', f'/s/{slug}/unlock', {'passcode': 'Alpha2026'},
      {'X-Forwarded-For': '192.0.2.20', 'X-Forwarded-Proto': 'https'},
    )
    self.assertEqual((st_ok, res_ok), (200, {'ok': True}))
    self._assert_public_headers(visitor.last_headers, expect_cache='no-store')
    c_val, c_hdr = _extract_set_cookie_value(visitor.last_headers)
    self.assertIsNotNone(c_val)
    self.assertIn(f'Path=/s/{slug}', c_hdr)
    self.assertIn('HttpOnly', c_hdr)
    self.assertIn('SameSite=Lax', c_hdr)
    self.assertIn('Secure', c_hdr)

    # Re-unlock over plain HTTP so urllib's HTTP cookie jar automatically attaches the cookie on http://127.0.0.1.
    visitor = self._anon()
    st_ok2, _ = visitor.call('POST', f'/s/{slug}/unlock', {'passcode': 'Alpha2026'}, {'X-Forwarded-For': '192.0.2.21'})
    self.assertEqual(st_ok2, 200)
    cookie_val, _ = _extract_set_cookie_value(visitor.last_headers)

    # Cookie from share A is rejected on share B and rejected when tampered.
    st_b, b_created = owner.call('POST', f'/api/v1/widgets/{mid}/shares', {'passcode': 'OtherShare1'})
    self.assertEqual(st_b, 201)
    other_slug = b_created['share']['slug']
    st_cross, err_cross = self._anon().call('GET', f'/s/{other_slug}/data', headers={'Cookie': f'lyra_ws_share={cookie_val}'})
    self.assertEqual((st_cross, err_cross['error']), (401, 'share_locked'))
    tampered = cookie_val[:-4] + ('0000' if cookie_val[-4:] != '0000' else '1111')
    st_tamp, err_tamp = self._anon().call('GET', f'/s/{slug}/data', headers={'Cookie': f'lyra_ws_share={tampered}'})
    self.assertEqual((st_tamp, err_tamp['error']), (401, 'share_locked'))

    # 5. Unlocked /s/{slug}/data returns strict zero-leak allowlist + updates view_count/last_accessed_at;
    # HEAD /s/{slug}/data verifies live session without incrementing view_count.
    st_hd, _ = visitor.call('HEAD', f'/s/{slug}/data')
    self.assertEqual(st_hd, 200)
    self.assertEqual(visitor.last_headers.get('Content-Length'), '0')
    self._assert_public_headers(visitor.last_headers, expect_cache='no-store')
    self.assertEqual([s for s in self.api(owner, 'GET', f'widgets/{mid}/shares')['shares'] if s['id'] == sid][0]['view_count'], 0)

    st_d, data = visitor.call('GET', f'/s/{slug}/data')
    self.assertEqual(st_d, 200, data)
    self._assert_public_headers(visitor.last_headers, expect_cache='no-store')
    self.assertEqual(set(data.keys()), {'title', 'html', 'public', 'height_hint', 'media'})
    self.assertEqual(data['title'], 'Confidential Title Alpha')
    self.assertEqual(data['html'], '<section id="app">Snapshot V1</section>')
    self.assertEqual(data['public'], {'version': 1, 'label': 'Pinned One'})
    self.assertEqual(data['height_hint'], 480)
    self.assertEqual(len(data['media']), 1)
    self.assertEqual(set(data['media'][0].keys()), {'key', 'filename', 'mime_type', 'size_bytes'})
    self.assertEqual(data['media'][0]['key'], 'm1')
    self.assertEqual(data['media'][0]['filename'], 'figure_one.png')
    raw_dump = json.dumps(data)
    for forbidden in ('secret_hand', 'Internal table chatter', 'SecretProjName', 'alice_s', 'private_chat_img'):
      self.assertNotIn(forbidden, raw_dump)
    self.assertNotIn('attachment_id', raw_dump)
    self.assertNotIn('conversation_id', raw_dump)
    self.assertNotIn('message_id', raw_dump)
    self.assertNotIn('bundle_sha256', raw_dump)

    listed = self.api(owner, 'GET', f'widgets/{mid}/shares')['shares']
    mine = [s for s in listed if s['id'] == sid][0]
    self.assertEqual(mine['view_count'], 1)
    self.assertIsNotNone(mine['last_accessed_at'])
    self.assertFalse(mine['stale_snapshot'])

    # 6. Share-scoped media: orig, thumb, view/img, ETag/304, Range/206/416, HEAD, and strict whitelist.
    st_m, raw_m = visitor.call('GET', f'/s/{slug}/media/m1')
    self.assertEqual((st_m, raw_m), (200, png1))
    self._assert_public_headers(visitor.last_headers, expect_cache='private, no-store')
    self.assertEqual(visitor.last_headers.get('Vary'), 'Cookie')
    self.assertEqual(visitor.last_headers.get('Accept-Ranges'), 'bytes')
    etag = visitor.last_headers.get('ETag')
    self.assertTrue(etag)

    # ETag 304 while active.
    st_304, _ = visitor.call('GET', f'/s/{slug}/media/m1', headers={'If-None-Match': etag})
    self.assertEqual(st_304, 304)
    self._assert_public_headers(visitor.last_headers, expect_cache='private, no-store')

    # Range 206 + 416 + HEAD.
    st_206, part = visitor.call('GET', f'/s/{slug}/media/m1', headers={'Range': 'bytes=0-15'})
    self.assertEqual((st_206, part), (206, png1[:16]))
    self.assertEqual(visitor.last_headers.get('Content-Range'), f'bytes 0-15/{len(png1)}')
    st_416, _ = visitor.call('GET', f'/s/{slug}/media/m1', headers={'Range': f'bytes={len(png1) + 50}-'})
    self.assertEqual(st_416, 416)
    st_hm, hm_body = visitor.call('HEAD', f'/s/{slug}/media/m1')
    self.assertEqual((st_hm, hm_body), (200, b''))
    self.assertEqual(int(visitor.last_headers.get('Content-Length')), len(png1))

    # Thumb & img/view variants + invalid query rejection.
    for qs in ('?thumb=1', '?variant=thumb', '?view=1', '?img=1', '?variant=img'):
      st_v, body_v = visitor.call('GET', f'/s/{slug}/media/m1{qs}')
      self.assertEqual(st_v, 200, qs)
      self.assertGreater(len(body_v), 0)
      self._assert_public_headers(visitor.last_headers, expect_cache='private, no-store')
    for bad_qs in ('?thumb=1&view=1', '?variant=bogus', '?foo=1'):
      st_bq, err_bq = visitor.call('GET', f'/s/{slug}/media/m1{bad_qs}')
      self.assertEqual((st_bq, err_bq['error']), (422, 'bad_query'), bad_qs)

    # Unlisted keys and raw attachment IDs return 404.
    for bad_key in ('m2', str(att1['id']), str(other_att['id']), 'nonexistent'):
      st_nf, err_nf = visitor.call('GET', f'/s/{slug}/media/{bad_key}')
      self.assertEqual((st_nf, err_nf['error']), (404, 'not_found'), bad_key)

    # 7. Pinned snapshot immutability vs explicit Owner refresh.
    self.api(alice, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 2,
      'html': '<section id="app">Live V2 Unreleased</section>',
      'public': {'version': 2, 'label': 'Live Two'},
      'media_attachment_ids': [att2['id']],
    })
    self.api(owner, 'PUT', f'messages/{mid}/widget/name', {'name': 'Renamed Live Widget'})

    # stale_snapshot flips True, while unlocked visitor STILL sees pinned V1!
    mine_stale = [s for s in self.api(owner, 'GET', f'widgets/{mid}/shares')['shares'] if s['id'] == sid][0]
    self.assertTrue(mine_stale['stale_snapshot'])
    self.assertEqual(mine_stale['title_snapshot'], 'Confidential Title Alpha')
    self.assertEqual(mine_stale['live_title'], 'Renamed Live Widget')

    st_d2, data_v1 = visitor.call('GET', f'/s/{slug}/data')
    self.assertEqual(st_d2, 200)
    self.assertEqual(data_v1['html'], '<section id="app">Snapshot V1</section>')
    self.assertEqual(data_v1['public'], {'version': 1, 'label': 'Pinned One'})
    self.assertEqual(data_v1['title'], 'Confidential Title Alpha')
    st_m_v1, raw_v1 = visitor.call('GET', f'/s/{slug}/media/m1')
    self.assertEqual((st_m_v1, raw_v1), (200, png1))

    # Owner clicks "Update published snapshot" -> stale_snapshot becomes False and visitor gets V2!
    refreshed = self.api(owner, 'POST', f'widget-shares/{sid}/refresh', {})['share']
    self.assertFalse(refreshed['stale_snapshot'])
    self.assertEqual(refreshed['title_snapshot'], 'Renamed Live Widget')
    st_d3, data_v2 = visitor.call('GET', f'/s/{slug}/data')
    self.assertEqual(st_d3, 200)
    self.assertEqual(data_v2['html'], '<section id="app">Live V2 Unreleased</section>')
    self.assertEqual(data_v2['public'], {'version': 2, 'label': 'Live Two'})
    self.assertEqual(data_v2['title'], 'Renamed Live Widget')
    self.assertEqual(data_v2['media'][0]['filename'], 'figure_two.png')
    st_m_v2, raw_v2 = visitor.call('GET', f'/s/{slug}/media/m1')
    self.assertEqual((st_m_v2, raw_v2), (200, png2))


class WidgetShareRateLimitAndInstantKillTests(_ShareBase):
  def test_dual_lockout_and_instant_kill_on_rotate_expire_revoke(self):
    owner = self.owner()
    alice = self.agent(owner, 'alice_rl')
    proj = self.api(owner, 'POST', 'projects', {'name': 'RateProj', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']
    att = self._upload_image(alice, _make_png(41), 'img.png', cid=cid)
    mid = self._send_widget(alice, cid, 'RL Widget', controller=alice.pid, media_ids=[att['id']])

    s1 = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'CodeOne1', 'expires_in': '7d'}, expected=201)['share']
    s2 = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'CodeTwo2', 'expires_in': 300}, expected=201)['share']
    s3 = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'CodeThree3', 'expires_in': '7d'}, expected=201)['share']

    # 1. Per-IP lockout across distinct slugs (5 failures -> 6th gets 429 + Retry-After).
    attacker_ip = '203.0.113.10'
    for i in range(5):
      c = self._anon()
      st, _ = c.call('POST', f'/s/missing_probe_{i}/unlock', {'passcode': 'nope'}, {'X-Forwarded-For': attacker_ip})
      self.assertEqual(st, 401)
    c6 = self._anon()
    st6, err6 = c6.call('POST', f'/s/{s1["slug"]}/unlock', {'passcode': 'CodeOne1'}, {'X-Forwarded-For': attacker_ip})
    self.assertEqual((st6, err6['error']), (429, 'too_many_attempts'))
    self.assertGreater(int(c6.last_headers.get('Retry-After') or '0'), 0)
    self._assert_public_headers(c6.last_headers, expect_cache='no-store')

    # Different IP is NOT blocked by attacker_ip, and Owner login from attacker_ip is NOT blocked!
    owner_login = Client(self.base)
    st_ol, _ = owner_login.call(
      'POST', '/api/v1/auth/login',
      {'username': 'owner', 'password': 'correct horse battery'},
      {'X-Forwarded-For': attacker_ip},
    )
    self.assertEqual(st_ol, 200)

    # 2. Per-slug lockout across 5 different IPs -> 6th IP gets 429 + Retry-After.
    for i in range(5):
      c = self._anon()
      st, _ = c.call('POST', f'/s/{s3["slug"]}/unlock', {'passcode': 'badcode'}, {'X-Forwarded-For': f'198.51.100.{i + 1}'})
      self.assertEqual(st, 401)
    c_slug6 = self._anon()
    st_s6, err_s6 = c_slug6.call('POST', f'/s/{s3["slug"]}/unlock', {'passcode': 'CodeThree3'}, {'X-Forwarded-For': '198.51.100.99'})
    self.assertEqual((st_s6, err_s6['error']), (429, 'too_many_attempts'))
    self.assertGreater(int(c_slug6.last_headers.get('Retry-After') or '0'), 0)

    # 3. Instant session kill on passcode ROTATION (even with cached ETag / If-None-Match).
    v1 = self._anon()
    self.assertEqual(v1.call('POST', f'/s/{s1["slug"]}/unlock', {'passcode': 'CodeOne1'}, {'X-Forwarded-For': '192.0.2.50'})[0], 200)
    self.assertEqual(v1.call('GET', f'/s/{s1["slug"]}/data')[0], 200)
    st_m, _ = v1.call('GET', f'/s/{s1["slug"]}/media/m1')
    self.assertEqual(st_m, 200)
    etag1 = v1.last_headers.get('ETag')
    self.api(owner, 'PATCH', f'widget-shares/{s1["id"]}', {'passcode': 'Rotated99'})
    st_hd_after, _ = v1.call('HEAD', f'/s/{s1["slug"]}/data')
    self.assertEqual(st_hd_after, 401)
    _, clr_hdr = _extract_set_cookie_value(v1.last_headers)
    self.assertIn('Max-Age=0', clr_hdr)
    st_d_after, err_d_after = v1.call('GET', f'/s/{s1["slug"]}/data')
    self.assertEqual((st_d_after, err_d_after['error']), (401, 'share_locked'))
    # Re-test with the original cookie + If-None-Match: must return 401, NEVER 304!
    v1_stale = self._anon()
    self.assertEqual(v1_stale.call('POST', f'/s/{s1["slug"]}/unlock', {'passcode': 'Rotated99'}, {'X-Forwarded-For': '192.0.2.51'})[0], 200)
    old_c_val, _ = _extract_set_cookie_value(v1_stale.last_headers)
    self.api(owner, 'PATCH', f'widget-shares/{s1["id"]}', {'passcode': 'Rotated100'})
    st_m_kill, err_m_kill = self._anon().call(
      'GET', f'/s/{s1["slug"]}/media/m1',
      headers={'Cookie': f'lyra_ws_share={old_c_val}', 'If-None-Match': etag1},
    )
    self.assertEqual((st_m_kill, err_m_kill['error']), (401, 'share_locked'))

    # 4. Instant session kill on REVOCATION (including with If-None-Match).
    v1_rev = self._anon()
    self.assertEqual(v1_rev.call('POST', f'/s/{s1["slug"]}/unlock', {'passcode': 'Rotated100'}, {'X-Forwarded-For': '192.0.2.52'})[0], 200)
    c_rev, _ = _extract_set_cookie_value(v1_rev.last_headers)
    self.api(owner, 'POST', f'widget-shares/{s1["id"]}/revoke', {})
    self.assertEqual(v1_rev.call('HEAD', f'/s/{s1["slug"]}/data')[0], 401)
    self.assertEqual(v1_rev.call('GET', f'/s/{s1["slug"]}/data')[0], 401)
    self.assertEqual(
      self._anon().call('GET', f'/s/{s1["slug"]}/media/m1', headers={'Cookie': f'lyra_ws_share={c_rev}', 'If-None-Match': etag1})[0],
      401,
    )

    # 5. Instant session kill on EXPIRY (clock advance past expires_at).
    v2 = self._anon()
    self.assertEqual(v2.call('POST', f'/s/{s2["slug"]}/unlock', {'passcode': 'CodeTwo2'}, {'X-Forwarded-For': '192.0.2.53'})[0], 200)
    c_exp, _ = _extract_set_cookie_value(v2.last_headers)
    self.assertEqual(v2.call('GET', f'/s/{s2["slug"]}/data')[0], 200)
    self.clock.advance(301)
    self.assertEqual(v2.call('HEAD', f'/s/{s2["slug"]}/data')[0], 401)
    self.assertEqual(v2.call('GET', f'/s/{s2["slug"]}/data')[0], 401)
    self.assertEqual(
      self._anon().call('GET', f'/s/{s2["slug"]}/media/m1', headers={'Cookie': f'lyra_ws_share={c_exp}', 'If-None-Match': etag1})[0],
      401,
    )
    self.assertEqual(self._anon().call('POST', f'/s/{s2["slug"]}/unlock', {'passcode': 'CodeTwo2'}, {'X-Forwarded-For': '192.0.2.54'})[0], 401)

  def test_expired_to_active_renewal_invalidates_prior_sessions_and_throttle_is_bounded(self):
    owner = self.owner(remember=True)
    alice = self.agent(owner, 'alice_ren')
    proj = self.api(owner, 'POST', 'projects', {'name': 'RenewProj', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']
    png = _make_png(48)
    att = self._upload_image(alice, png, 'renew.png', cid=cid)
    mid = self._send_widget(alice, cid, 'Renew Widget', controller=alice.pid, media_ids=[att['id']])

    # Create share with 1h expiry so visitor receives a cookie valid for 1h (cv=1).
    sh = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'RenewPass1', 'expires_in': 3600}, expected=201)['share']
    slug = sh['slug']
    v = self._anon()
    self.assertEqual(v.call('POST', f'/s/{slug}/unlock', {'passcode': 'RenewPass1'}, {'X-Forwarded-For': '192.0.2.60'})[0], 200)
    old_cookie, _ = _extract_set_cookie_value(v.last_headers)
    self.assertIsNotNone(old_cookie)
    self.assertEqual(v.call('GET', f'/s/{slug}/data')[0], 200)
    self.assertEqual(v.call('HEAD', f'/s/{slug}/data')[0], 200)
    self.assertEqual(v.call('GET', f'/s/{slug}/media/m1'), (200, png))
    etag = v.last_headers.get('ETag')
    self.assertEqual(v.call('HEAD', f'/s/{slug}/media/m1')[0], 200)

    # Shorten expiry to 30s and let share expire while old_cookie's own exp (3600s) is STILL in the future!
    self.api(owner, 'PATCH', f'widget-shares/{sh["id"]}', {'expires_in': 30})
    self.clock.advance(60)
    old_hdr = {'Cookie': f'lyra_ws_share={old_cookie}'}
    self.assertEqual(self._anon().call('GET', f'/s/{slug}/data', headers=old_hdr)[0], 401)
    self.assertEqual(self._anon().call('HEAD', f'/s/{slug}/data', headers=old_hdr)[0], 401)
    self.assertEqual(self._anon().call('GET', f'/s/{slug}/media/m1', headers=old_hdr)[0], 401)
    self.assertEqual(self._anon().call('HEAD', f'/s/{slug}/media/m1', headers=old_hdr)[0], 401)

    # Renew expired share WITHOUT rotating passcode -> code_version bumps atomically, invalidating old_cookie!
    renewed = self.api(owner, 'PATCH', f'widget-shares/{sh["id"]}', {'expires_in': '7d'})['share']
    self.assertEqual(renewed['status'], 'active')
    self.assertEqual(renewed['code_version'], 2)

    for method, path, extra_hdr in (
      ('GET', f'/s/{slug}/data', old_hdr),
      ('HEAD', f'/s/{slug}/data', old_hdr),
      ('GET', f'/s/{slug}/media/m1', old_hdr),
      ('GET', f'/s/{slug}/media/m1', {**old_hdr, 'If-None-Match': etag}),
      ('HEAD', f'/s/{slug}/media/m1', old_hdr),
    ):
      probe = self._anon()
      st, _ = probe.call(method, path, headers=extra_hdr)
      self.assertEqual(st, 401, (method, path, extra_hdr))

    # Fresh unlock with the same passcode succeeds and issues a cv=2 cookie that works on GET/HEAD /data and /media.
    v_fresh = self._anon()
    self.assertEqual(v_fresh.call('POST', f'/s/{slug}/unlock', {'passcode': 'RenewPass1'}, {'X-Forwarded-For': '192.0.2.61'})[0], 200)
    cv2_cookie, _ = _extract_set_cookie_value(v_fresh.last_headers)
    self.assertEqual(v_fresh.call('GET', f'/s/{slug}/data')[0], 200)
    self.assertEqual(v_fresh.call('HEAD', f'/s/{slug}/data')[0], 200)
    self.assertEqual(v_fresh.call('GET', f'/s/{slug}/media/m1'), (200, png))
    self.assertEqual(v_fresh.call('HEAD', f'/s/{slug}/media/m1')[0], 200)

    # Expire again and renew to 'never' (expires_at=None) -> cv bumps to 3, invalidating cv=2 cookie too.
    self.api(owner, 'PATCH', f'widget-shares/{sh["id"]}', {'expires_in': 30})
    self.clock.advance(60)
    renewed_never = self.api(owner, 'PATCH', f'widget-shares/{sh["id"]}', {'expires_in': 'never'})['share']
    self.assertEqual(renewed_never['status'], 'active')
    self.assertIsNone(renewed_never['expires_at'])
    self.assertEqual(renewed_never['code_version'], 3)
    cv2_hdr = {'Cookie': f'lyra_ws_share={cv2_cookie}'}
    self.assertEqual(self._anon().call('GET', f'/s/{slug}/data', headers=cv2_hdr)[0], 401)
    self.assertEqual(self._anon().call('HEAD', f'/s/{slug}/data', headers=cv2_hdr)[0], 401)
    self.assertEqual(self._anon().call('GET', f'/s/{slug}/media/m1', headers=cv2_hdr)[0], 401)
    self.assertEqual(self._anon().call('HEAD', f'/s/{slug}/media/m1', headers=cv2_hdr)[0], 401)

    # Rate-limit throttle bounds and prunes expired buckets while preserving active and near-lockout keys.
    from lyra_server.security import LoginThrottle
    self.assertEqual(self.app._widget_share_throttle.max_keys, widget_shares.UNLOCK_MAX_BUCKETS)
    t_now = [1000.0]
    th = LoginThrottle(max_failures=3, window_sec=60, clock=lambda: t_now[0], max_keys=5)
    # Probing retry_after for unknown keys creates zero buckets.
    self.assertEqual(th.retry_after(['ip:probe-1', 'slug:probe-2']), 0)
    self.assertEqual(len(th._fails), 0)
    # Lock out ip:attacker (5 calls still capped at max_failures=3 timestamps) and give slug:victim 2/3 failures.
    for _ in range(5):
      th.fail(['ip:attacker'])
    self.assertEqual(len(th._fails['ip:attacker']), 3)
    for _ in range(2):
      th.fail(['slug:victim'])
    self.assertGreater(th.retry_after(['ip:attacker']), 0)
    for i in range(25):
      t_now[0] += 0.1
      th.fail([f'ip:noise-{i}', f'slug:noise-{i}'])
      self.assertLessEqual(len(th._fails), 5)
    self.assertGreater(th.retry_after(['ip:attacker']), 0)
    self.assertIn('slug:victim', th._fails)
    self.assertEqual(len(th._fails['slug:victim']), 2)
    # Advancing past window prunes all expired buckets automatically and via prune().
    t_now[0] += 61.0
    self.assertEqual(th.retry_after(['ip:attacker']), 0)
    self.assertEqual(len(th._fails), 0)
    th.fail(['ip:stale'])
    self.assertEqual(len(th._fails), 1)
    t_now[0] += 61.0
    self.assertEqual(th.prune(), 1)
    self.assertEqual(len(th._fails), 0)


class WidgetShareGcAndLifecycleTests(_ShareBase):
  def test_active_share_protects_unbound_media_and_pinned_bundle_from_gc(self):
    owner = self.owner(remember=True)
    alice = self.agent(owner, 'alice_gc')
    proj = self.api(owner, 'POST', 'projects', {'name': 'GcProj', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']

    png_rev = _make_png(71)
    png_exp = _make_png(72)
    att_rev = self._upload_image(alice, png_rev, 'pinned_rev.png', cid=cid)
    att_exp = self._upload_image(alice, png_exp, 'pinned_exp.png', cid=cid)
    mid = self._send_widget(
      alice, cid, 'GC Widget',
      html='<div>Original Pinned Bundle</div>',
      controller=alice.pid,
      media_ids=[att_rev['id'], att_exp['id']],
    )

    sh_rev = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'KeepMedia1', 'expires_in': '7d'}, expected=201)['share']
    sh_exp = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'KeepMedia2', 'expires_in': 7200}, expected=201)['share']

    # Unbind BOTH images from live widget AND swap HTML to a new bundle.
    self.api(alice, 'PATCH', f'messages/{mid}/widget', {
      'expected_rev': 1,
      'html': '<div>Replaced Live Bundle</div>',
      'media_attachment_ids': [],
    })

    # Advance past orphan TTL (default 3600s) while BOTH shares are still active (sh_exp expires at 7200s).
    self.clock.advance(self.settings.orphan_attachment_ttl_sec + 120)

    # Storage reports 0 orphans; both sweep_orphan_attachments and cleanup_storage spare both files!
    st_view = self.api(owner, 'GET', 'admin/storage')['storage']
    self.assertEqual(st_view['orphan_attachments_count'], 0)
    with self.app.db.tx() as c:
      self.app.sweep_orphan_attachments(c, self.app.now())
    cl = self.api(owner, 'POST', 'admin/cleanup', {'action': 'sweep_orphans'})['cleaned']
    self.assertEqual(cl['orphans_removed'], 0)

    # Also advance bundle age > 1 day for sh_rev (which is 7d) and sweep widget bundles!
    # First check sh_exp serves both images before expiring.
    v_rev = self._anon()
    self.assertEqual(v_rev.call('POST', f'/s/{sh_rev["slug"]}/unlock', {'passcode': 'KeepMedia1'})[0], 200)
    self.assertEqual(v_rev.call('GET', f'/s/{sh_rev["slug"]}/media/m1'), (200, png_rev))
    self.assertEqual(v_rev.call('GET', f'/s/{sh_rev["slug"]}/media/m2'), (200, png_exp))

    # Advance past sh_exp expiry (total > 2 days), prune old widget_code_revisions, and sweep widget bundles!
    # Pinned bundle must survive both revision pruning and sweep_widget_uploads!
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_code_revisions WHERE bundle_sha256=?', (sh_rev['bundle_sha256'],))
    self.clock.advance(2 * 86400)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.app.now())
    st_data, data = v_rev.call('GET', f'/s/{sh_rev["slug"]}/data')
    self.assertEqual(st_data, 200)
    self.assertEqual(data['html'], '<div>Original Pinned Bundle</div>')

    # Now revoke sh_rev as well -> BOTH shares are inactive (one expired, one revoked).
    # Both unbound attachments are now reported as orphans and swept cleanly without FK errors!
    self.api(owner, 'POST', f'widget-shares/{sh_rev["id"]}/revoke', {})
    st_view2 = self.api(owner, 'GET', 'admin/storage')['storage']
    self.assertEqual(st_view2['orphan_attachments_count'], 2)
    cl2 = self.api(owner, 'POST', 'admin/cleanup', {'action': 'sweep_orphans'})['cleaned']
    self.assertEqual(cl2['orphans_removed'], 2)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_share_media')[0], 0)
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])

    # P2-1: Expired share whose pinned media was orphan-cleaned marks snapshot_media_lost=1
    # and blocks renewal (409 share_snapshot_incomplete) until Owner explicitly refreshes (never auto-publishes).
    listed_exp = [s for s in self.api(owner, 'GET', f'widgets/{mid}/shares')['shares'] if s['id'] == sh_exp['id']][0]
    self.assertEqual(listed_exp['status'], 'expired')
    self.assertTrue(listed_exp['snapshot_incomplete'])
    self.assertTrue(listed_exp['stale_snapshot'])
    self.assertEqual(listed_exp['media_count'], 0)
    self.assertEqual(self.app.db.one('SELECT snapshot_media_lost FROM widget_shares WHERE id=?', (sh_exp['id'],))[0], 1)

    for patch_body in ({'expires_in': '7d'}, {'expires_in': 'never'}, {'expires_at': None}, {'expires_in': '7d', 'passcode': 'TryRenew2'}):
      st_blk, err_blk = owner.call('PATCH', f'/api/v1/widget-shares/{sh_exp["id"]}', patch_body)
      self.assertEqual((st_blk, err_blk['error']), (409, 'share_snapshot_incomplete'), (patch_body, err_blk))
    # Verify renewal refusal did NOT auto-publish live edits or reactivate the share.
    still_exp = [s for s in self.api(owner, 'GET', f'widgets/{mid}/shares')['shares'] if s['id'] == sh_exp['id']][0]
    self.assertEqual(still_exp['status'], 'expired')
    self.assertEqual(still_exp['bundle_sha256'], sh_exp['bundle_sha256'])
    self.assertTrue(still_exp['snapshot_incomplete'])

    # Bind a replacement image on live widget, explicitly Refresh snapshot, then Renew succeeds!
    png_new = _make_png(73)
    att_new = self._upload_image(alice, png_new, 'replacement.png', cid=cid)
    self.api(alice, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 2, 'media_attachment_ids': [att_new['id']]})
    refreshed = self.api(owner, 'POST', f'widget-shares/{sh_exp["id"]}/refresh', {})['share']
    self.assertFalse(refreshed['snapshot_incomplete'])
    self.assertFalse(refreshed['stale_snapshot'])
    self.assertEqual(refreshed['media_count'], 1)
    self.assertEqual(refreshed['status'], 'expired')  # refresh never silently extends expiry

    renewed = self.api(owner, 'PATCH', f'widget-shares/{sh_exp["id"]}', {'expires_in': '7d'})['share']
    self.assertEqual(renewed['status'], 'active')
    self.assertFalse(renewed['snapshot_incomplete'])
    self.assertEqual(renewed['code_version'], 2)
    v_ren = self._anon()
    self.assertEqual(v_ren.call('POST', f'/s/{sh_exp["slug"]}/unlock', {'passcode': 'KeepMedia2'})[0], 200)
    st_rd, rd = v_ren.call('GET', f'/s/{sh_exp["slug"]}/data')
    self.assertEqual(st_rd, 200)
    self.assertEqual(rd['html'], '<div>Replaced Live Bundle</div>')
    self.assertEqual(v_ren.call('GET', f'/s/{sh_exp["slug"]}/media/m1'), (200, png_new))


class WidgetShareMigrationBackupDowngradeTests(_ShareBase):
  def test_schema_v78_backup_restore_and_downgrade_v77(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('widget_shares', backup.TABLES)
    self.assertIn('widget_share_media', backup.TABLES)
    secret = self.app.db.one("SELECT value FROM meta WHERE key='widget_share_secret'")[0]
    acct_secret = self.app.db.one("SELECT value FROM meta WHERE key='account_secret'")[0]
    self.assertEqual(len(secret), 64)
    self.assertNotEqual(secret, acct_secret)

    owner = self.owner()
    owner_pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    alice = self.agent(owner, 'alice_mig')
    proj = self.api(owner, 'POST', 'projects', {'name': 'MigProj', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']
    att = self._upload_image(alice, _make_png(91), 'mig.png', cid=cid)
    mid = self._send_widget(alice, cid, 'Mig Widget', html='<div>Mig V1</div>', controller=alice.pid, media_ids=[att['id']])
    created = self.api(owner, 'POST', f'widgets/{mid}/shares', {'passcode': 'MigPass99'}, expected=201)
    share_id = created['share']['id']

    script = load_script('downgrade_v77')

    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      snap = d / 'snap.sqlite'
      restored = d / 'restored.sqlite'
      b_res = backup.backup(self.settings.db_path, snap)
      self.assertEqual(b_res['rows']['widget_shares'], 1)
      self.assertEqual(b_res['rows']['widget_share_media'], 1)
      r_res = backup.restore(snap, restored)
      self.assertEqual(r_res['rows']['widget_shares'], 1)
      self.assertEqual(r_res['rows']['widget_share_media'], 1)

      as_v78(restored)
      # Inject a legacy dangling task_history row (must be tolerated by downgrade_v77 and _migrate_v78!).
      with closing(sqlite3.connect(restored)) as c, c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute("INSERT INTO task_history(task_id, kind, summary, created_at) VALUES (99999, 'created', 'Legacy', 1)")

      def run_dg(*args):
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
          code = script.main([str(restored), *args])
        return code, buf.getvalue()

      # 1. Dry-run succeeds on populated DB with legacy dangling task_history.
      self.assertEqual(run_dg('--dry-run')[0], 0)

      # 2. --yes without --force --export refuses on populated DB.
      self.assertEqual(run_dg('--yes')[0], 2)
      self.assertEqual(run_dg('--yes', '--force')[0], 2)

      # 3. Broken FK in widget_shares is rejected BEFORE export file is created.
      broken_out = d / 'broken.json'
      with closing(sqlite3.connect(restored)) as c, c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute('UPDATE widget_shares SET created_by=99999 WHERE id=?', (share_id,))
      self.assertEqual(run_dg('--yes', '--force', '--export', str(broken_out))[0], 2)
      self.assertFalse(broken_out.exists())
      with closing(sqlite3.connect(restored)) as c, c:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute('UPDATE widget_shares SET created_by=? WHERE id=?', (owner_pid, share_id))

      # 4. Existing file and dangling symlink targets refused (both POSIX and Windows without O_NOFOLLOW).
      existing = d / 'existing.json'
      existing.write_text('keep', encoding='utf-8')
      self.assertEqual(run_dg('--yes', '--force', '--export', str(existing))[0], 2)
      self.assertEqual(existing.read_text('utf-8'), 'keep')

      missing_dest = d / 'nonexistent_target.json'
      link_target = d / 'symlink.json'
      os.symlink(missing_dest, link_target)
      self.assertEqual(run_dg('--yes', '--force', '--export', str(link_target))[0], 2)
      self.assertFalse(missing_dest.exists())
      self.assertTrue(os.path.islink(link_target))

      live_link = d / 'live_symlink.json'
      os.symlink(existing, live_link)
      self.assertEqual(run_dg('--yes', '--force', '--export', str(live_link))[0], 2)
      self.assertEqual(existing.read_text('utf-8'), 'keep')

      # Simulate Windows (os.O_NOFOLLOW absent / 0): dangling symlink MUST still be refused without creating target or mutating DB!
      with mock.patch.object(os, 'O_NOFOLLOW', 0, create=True):
        self.assertEqual(run_dg('--yes', '--force', '--export', str(link_target))[0], 2)
        self.assertEqual(run_dg('--yes', '--force', '--export', str(live_link))[0], 2)
      self.assertFalse(missing_dest.exists())
      self.assertTrue(os.path.islink(link_target))
      self.assertEqual(existing.read_text('utf-8'), 'keep')
      with closing(sqlite3.connect(restored)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 78)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '78')
        self.assertEqual(c.execute('SELECT COUNT(*) FROM widget_shares').fetchone()[0], 1)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM widget_share_media').fetchone()[0], 1)

      # 5. Real downgrade with --force --export creates 0600 private JSON and drops v78 objects.
      export = d / 'export.json'
      rc, out_txt = run_dg('--yes', '--force', '--export', str(export))
      self.assertEqual(rc, 0, out_txt)
      if os.name != 'nt':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual(saved['schema_version'], 78)
      self.assertEqual(len(saved['widget_shares']), 1)
      self.assertEqual(len(saved['widget_share_media']), 1)
      self.assertEqual(len(saved['files']), 1)

      with closing(sqlite3.connect(restored)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 77)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '77')
        self.assertIsNone(c.execute("SELECT value FROM meta WHERE key='widget_share_secret'").fetchone())
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('widget_shares', tables)
        self.assertNotIn('widget_share_media', tables)
        triggers = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        self.assertNotIn('tr_widget_share_media_attachment_delete', triggers)
        self.assertEqual([r[0] for r in c.execute('PRAGMA foreign_key_check')], ['task_history'])

      # 6. Atomic migration failure leaves v77 untouched, then idempotent v77 -> v78 re-upgrade succeeds twice!
      bad = lyra_db._schema_sql().replace('-- Widget public shares v78 end', 'INVALID SQL;\n-- Widget public shares v78 end')
      with mock.patch.object(lyra_db, '_schema_sql', return_value=bad), self.assertRaises(sqlite3.Error):
        Database(restored)
      with closing(sqlite3.connect(restored)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 77)

      for _ in range(2):
        with closing(Database(restored)) as upgraded:
          self.assertEqual(upgraded._version(), 80)
          self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
          self.assertEqual(len(upgraded.one("SELECT value FROM meta WHERE key='widget_share_secret'")[0]), 64)
          self.assertEqual(upgraded.one('SELECT COUNT(*) FROM widget_shares')[0], 0)
          self.assertEqual(upgraded.one('SELECT COUNT(*) FROM widget_share_media')[0], 0)
          triggers = {r[0] for r in upgraded.all("SELECT name FROM sqlite_master WHERE type='trigger'")}
          self.assertIn('tr_widget_share_media_attachment_delete', triggers)
          self.assertEqual([r[0] for r in upgraded.all('PRAGMA foreign_key_check')], ['task_history'])

      # 7. Clean v78 empty fixture roundtrip via schema_fixtures.as_v77.
      empty_db = d / 'empty.sqlite'
      with closing(Database(empty_db)) as fresh:
        self.assertEqual(fresh._version(), 80)
      as_v77(empty_db)
      with closing(sqlite3.connect(empty_db)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 77)
      with closing(Database(empty_db)) as fresh2:
        self.assertEqual(fresh2._version(), 80)

      # 8. Missing meta.widget_share_secret on v78 startup regenerates cleanly.
      with closing(sqlite3.connect(empty_db)) as c, c:
        c.execute("DELETE FROM meta WHERE key='widget_share_secret'")
      with closing(Database(empty_db)) as fresh3:
        regen = fresh3.one("SELECT value FROM meta WHERE key='widget_share_secret'")[0]
        self.assertEqual(len(regen), 64)


class WidgetShareEdgeCasesTests(_ShareBase):
  def test_filters_static_widgets_cancel_methods_if_range_and_commit2_hookup(self):
    owner = self.owner(remember=True)
    alice = self.agent(owner, 'alice_edge')
    proj = self.api(owner, 'POST', 'projects', {'name': 'EdgeProj', 'member_ids': [alice.pid]})['project']
    cid = proj['conversation_id']

    png1 = _make_png(121)
    png2 = _make_png(122)
    att1 = self._upload_image(alice, png1, 'one.png', cid=cid)
    att2 = self._upload_image(alice, png2, 'two.png', cid=cid)
    static_mid = self._send_widget(
      alice, cid, 'Static Chart', html='<div>Static</div>', mode='static',
      media_ids=[att1['id'], att2['id']], height_hint=None,
    )
    other_mid = self._send_widget(
      alice, cid, 'Other Widget', html='<div>Other</div>', mode='live', controller=alice.pid,
    )

    sh_active = self.api(owner, 'POST', f'widgets/{static_mid}/shares', {'passcode': 'Stat1111', 'expires_in': '7d'}, expected=201)['share']
    sh_exp = self.api(owner, 'POST', f'widgets/{static_mid}/shares', {'passcode': 'Stat2222', 'expires_in': 30}, expected=201)['share']
    sh_rev = self.api(owner, 'POST', f'widgets/{other_mid}/shares', {'passcode': 'Stat3333', 'expires_in': '7d'}, expected=201)['share']
    self.api(owner, 'POST', f'widget-shares/{sh_rev["id"]}/revoke', {})
    self.clock.advance(60)

    # Filter queries by status and widget_message_id.
    self.assertEqual([s['id'] for s in self.api(owner, 'GET', 'widget-shares?status=active')['shares']], [sh_active['id']])
    self.assertEqual([s['id'] for s in self.api(owner, 'GET', 'widget-shares?status=expired')['shares']], [sh_exp['id']])
    self.assertEqual([s['id'] for s in self.api(owner, 'GET', 'widget-shares?status=revoked')['shares']], [sh_rev['id']])
    self.assertEqual(
      [s['id'] for s in self.api(owner, 'GET', f'widget-shares?widget_message_id={other_mid}')['shares']],
      [sh_rev['id']],
    )
    self.assertEqual(owner.call('GET', '/api/v1/widget-shares?status=bogus')[0], 422)
    self.assertEqual(owner.call('GET', '/api/v1/widget-shares?widget_message_id=abc')[0], 422)

    # Static widget with multiple media preserves m1, m2 ordering and If-Range semantics.
    v = self._anon()
    self.assertEqual(v.call('POST', f'/s/{sh_active["slug"]}/unlock', {'passcode': 'Stat1111'})[0], 200)
    st_d, d = v.call('GET', f'/s/{sh_active["slug"]}/data')
    self.assertEqual(st_d, 200)
    self.assertIsNone(d['height_hint'])
    self.assertEqual([m['key'] for m in d['media']], ['m1', 'm2'])
    self.assertEqual(v.call('GET', f'/s/{sh_active["slug"]}/media/m1')[0], 200)
    etag = v.last_headers.get('ETag')
    st_match, b_match = v.call('GET', f'/s/{sh_active["slug"]}/media/m1', headers={'Range': 'bytes=0-7', 'If-Range': etag})
    self.assertEqual((st_match, b_match), (206, png1[:8]))
    st_miss, b_miss = v.call('GET', f'/s/{sh_active["slug"]}/media/m1', headers={'Range': 'bytes=0-7', 'If-Range': '"wrong-etag"'})
    self.assertEqual((st_miss, b_miss), (200, png1))

    # Unsupported methods (405) and unknown /s/ paths (404) always include /s/* security headers.
    slug = sh_active['slug']
    for method, path in (
      ('POST', f'/s/{slug}'),
      ('GET', f'/s/{slug}/unlock'),
      ('POST', f'/s/{slug}/data'),
      ('POST', f'/s/{slug}/media/m1'),
    ):
      c = self._anon()
      st, _ = c.call(method, path)
      self.assertEqual(st, 405, (method, path))
      self._assert_public_headers(c.last_headers, expect_cache='no-store')
    for bad_path in ('/s', '/s/', f'/s/{slug}/', f'/s/{slug}/extra', f'/s/{slug}/media/m1/extra'):
      c = self._anon()
      st, _ = c.call('GET', bad_path)
      self.assertEqual(st, 404, bad_path)
      self._assert_public_headers(c.last_headers, expect_cache='no-store')

    # Unbound attachment still pinned in an active share cannot be hijacked into a chat message or another widget.
    self.api(alice, 'PATCH', f'messages/{other_mid}/widget', {'expected_rev': 1, 'media_attachment_ids': []})
    pinned_only = self._upload_image(alice, _make_png(123), 'pin_only.png', cid=cid)
    mid_pin = self._send_widget(alice, cid, 'PinOnly', controller=alice.pid, media_ids=[pinned_only['id']])
    self.api(owner, 'POST', f'widgets/{mid_pin}/shares', {'passcode': 'PinOnly1'}, expected=201)
    self.api(alice, 'PATCH', f'messages/{mid_pin}/widget', {'expected_rev': 1, 'media_attachment_ids': []})
    st_msg, err_msg = alice.call('POST', '/api/v1/messages', {
      'conversation_id': cid, 'body': 'try bind', 'attachment_ids': [pinned_only['id']],
    })
    self.assertEqual((st_msg, err_msg['error']), (409, 'attachment_in_use'))
    st_wm, err_wm = alice.call('PATCH', f'/api/v1/messages/{other_mid}/widget', {
      'expected_rev': 2, 'media_attachment_ids': [pinned_only['id']],
    })
    self.assertEqual((st_wm, err_wm['error']), (403, 'attachment_forbidden'))

    # Cancelled widget blocks new share (404) & refresh (409 widget_cancelled), allows list + revoke.
    sh_c = self.api(owner, 'POST', f'widgets/{other_mid}/shares', {'passcode': 'Canc1234'}, expected=201)['share']
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (other_mid,))
    self.assertEqual(owner.call('POST', f'/api/v1/widgets/{other_mid}/shares', {'passcode': 'New12345'})[0], 404)
    st_ref, err_ref = owner.call('POST', f'/api/v1/widget-shares/{sh_c["id"]}/refresh', {})
    self.assertEqual((st_ref, err_ref['error']), (409, 'widget_cancelled'))
    listed_c = self.api(owner, 'GET', f'widgets/{other_mid}/shares')['shares']
    row_c = [s for s in listed_c if s['id'] == sh_c['id']][0]
    self.assertTrue(row_c['widget_cancelled'])
    self.assertEqual(self.api(owner, 'POST', f'widget-shares/{sh_c["id"]}/revoke', {})['share']['status'], 'revoked')

    # Commit 2 automatic static hookup: when static/widget-share.{css,js} exist, GET /s/{slug} includes stamped tags.
    from lyra_server import web as lyra_web
    with tempfile.TemporaryDirectory() as sdir:
      sroot = Path(sdir)
      (sroot / 'widget-share.css').write_text('body{margin:0}', encoding='utf-8')
      (sroot / 'widget-share.js').write_text('console.log(1);', encoding='utf-8')
      with mock.patch.object(lyra_web, 'static_root', lambda: sroot):
        lyra_web._STATIC_CACHE.pop('widget-share.css', None)
        lyra_web._STATIC_CACHE.pop('widget-share.js', None)
        try:
          st_p, html_bytes = self._anon().call('GET', f'/s/{slug}')
          self.assertEqual(st_p, 200)
          html_txt = html_bytes.decode('utf-8')
          self.assertIn('/static/widget-share.css?v=', html_txt)
          self.assertIn('/static/widget-share.js?v=', html_txt)
        finally:
          lyra_web._STATIC_CACHE.pop('widget-share.css', None)
          lyra_web._STATIC_CACHE.pop('widget-share.js', None)

    # Configured https:// public_url drives full share URL and sets Secure cookie automatically.
    with mock.patch.object(self.settings, 'public_url', 'https://board.example'):
      listed_pub = self.api(owner, 'GET', f'widgets/{static_mid}/shares')['shares']
      self.assertEqual(listed_pub[0]['url'], f"https://board.example/s/{listed_pub[0]['slug']}")
      v_pub = self._anon()
      st_pub, _ = v_pub.call('POST', f'/s/{slug}/unlock', {'passcode': 'Stat1111'})
      self.assertEqual(st_pub, 200)
      _, hdr_pub = _extract_set_cookie_value(v_pub.last_headers)
      self.assertIn('Secure', hdr_pub)


if __name__ == '__main__':
  unittest.main()
