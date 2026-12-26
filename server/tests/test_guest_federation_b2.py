"""Task #310 Batch 2 Commit 1 tests: Schema v44 saved_guest_orgs, SecretBox/keyfile, Owner APIs & worker CSP."""

import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from unittest import mock

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (str(SERVER), str(TESTS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.mcp_events import SecretBox  # noqa: E402
from schema_fixtures import as_v47
from test_billing import load_script  # noqa: E402
from tests import test_server as _ts  # noqa: E402

Client = _ts.Client
PASSWORD = _ts.PASSWORD
ServerCase = _ts.ServerCase
tmpdir = _ts.tmpdir


class GuestFederationBackendTests(ServerCase):
  def setUp(self):
    super().setUp()
    with self.app.db.tx() as c:
      c.execute('DELETE FROM saved_guest_orgs')

  def tearDown(self):
    with self.app.db.tx() as c:
      c.execute('DELETE FROM saved_guest_orgs')
    super().tearDown()

  def test_schema_v44_migration_backup_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 71)
    self.assertIn('saved_guest_orgs', backup.TABLES)
    o = self.owner()
    created = self.api(o, 'POST', 'federation/saved-orgs', {
      'server_url': 'https://partner.example.com:8443',
      'memo_name': 'Partner',
      'username': 'william',
      'cred_kind': 'shell_token',
      'token': 'lygs_secret_token_value',
      'cred_expires_at': 1899999999.0,
      'sort_order': 2,
      'collapsed': True,
    }, expected=201)
    org_id = created['org']['id']
    self.assertTrue(created['org']['collapsed'])
    self.assertEqual(created['org']['sort_order'], 2)

    d = Path(tmpdir())
    snap = d / 'snap.sqlite'
    restored = d / 'restored.sqlite'
    copy_db = d / 'copy.sqlite'
    self.assertEqual(backup.backup(self.app.settings.db_path, snap)['rows'],
                     backup.restore(snap, restored)['rows'])
    rc = Database(restored)
    try:
      row = rc.one('SELECT * FROM saved_guest_orgs WHERE id=?', (org_id,))
      self.assertEqual((row['server_url'], row['memo_name'], row['cred_kind'], row['sort_order'], row['collapsed']),
                       ('https://partner.example.com:8443', 'Partner', 'shell_token', 2, 1))
      self.assertNotIn('lygs_secret_token_value', row['cred_box'])
    finally:
      rc.close()

    with self.app.db.lock:
      dst = sqlite3.connect(str(copy_db))
      try:
        self.app.db.conn.backup(dst)
      finally:
        dst.close()

    as_v47(copy_db)
    self.assertEqual(load_script('downgrade_v47').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(copy_db), '--export', str(d / 'v45_export.json'), '--yes']), 0)
    script = load_script('downgrade_v44')
    export = d / 'v44_export.json'
    self.assertEqual(script.main([str(copy_db), '--export', str(export)]), 0)
    self.assertFalse(export.exists())

    export.write_text('keep')
    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 2)
    self.assertEqual(export.read_text(), 'keep')
    export.unlink()

    with mock.patch.object(script.os, 'fsync', side_effect=OSError('disk full')), self.assertRaises(OSError):
      script.main([str(copy_db), '--export', str(export), '--yes'])
    raw = sqlite3.connect(str(copy_db))
    try:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '44')
    finally:
      raw.close()
    export.unlink()

    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 0)
    if os.name != 'nt':
      self.assertEqual(export.stat().st_mode & 0o777, 0o600)
    exported = json.loads(export.read_text('utf-8'))
    self.assertEqual(exported['schema_version'], 44)
    self.assertEqual(len(exported['tables']['saved_guest_orgs']), 1)
    self.assertEqual(exported['tables']['saved_guest_orgs'][0]['server_url'], 'https://partner.example.com:8443')
    self.assertEqual(script.main([str(copy_db), '--export', str(d / 'second.json'), '--yes']), 2)

    raw = sqlite3.connect(str(copy_db))
    try:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '43')
      self.assertIsNone(raw.execute("SELECT 1 FROM sqlite_master WHERE name='saved_guest_orgs'").fetchone())
      self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
      self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
    finally:
      raw.close()

    for _ in range(2):
      migrated = Database(copy_db)
      try:
        self.assertEqual(migrated._version(), 71)
        self.assertIsNotNone(migrated.one("SELECT 1 FROM sqlite_master WHERE name='saved_guest_orgs'"))
        migrated._migrate_v44()
        self.assertEqual(migrated.one('PRAGMA integrity_check')[0], 'ok')
      finally:
        migrated.close()

  def test_keyfile_domain_separation_aad_and_missing_key_fail_closed(self):
    o = self.owner()
    res = self.api(o, 'POST', 'federation/saved-orgs', {
      'server_url': 'https://partner.example.org',
      'memo_name': 'Partner',
      'username': 'alice',
      'cred_kind': 'shell_token',
      'token': 'lygs_abc123',
      'cred_expires_at': 1899999999.0,
    }, expected=201)
    org_id = res['org']['id']
    self.assertFalse(res['org']['token_locked'])

    key_path = self.app.settings.data_path / 'federation.key'
    self.assertTrue(key_path.is_file())
    if os.name != 'nt':
      self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)

    # Same master key with MCP events domain cannot open federation ciphertext.
    master = bytes.fromhex(key_path.read_text().strip())
    blob = self.app.db.one('SELECT cred_box FROM saved_guest_orgs WHERE id=?', (org_id,))['cred_box']
    mcp_box = SecretBox(master)
    with self.assertRaises(ValueError):
      mcp_box.open(blob, json.dumps([org_id, 'https://partner.example.org', 'alice', 'shell_token'], separators=(',', ':')))

    # Unlock succeeds with matching key + AAD.
    self.assertEqual(self.api(o, 'POST', f'federation/saved-orgs/{org_id}/unlock')['token'], 'lygs_abc123')
    self.assertEqual(o.last_headers['Cache-Control'], 'no-store')

    # Deleting keyfile flags token_locked=True on GET and fails closed with 409 federation_key_mismatch on unlock.
    orig_hex = key_path.read_text()
    key_path.unlink()
    locked_view = self.api(o, 'GET', 'federation/saved-orgs')['orgs'][0]
    self.assertTrue(locked_view['token_locked'])
    self.assertTrue(locked_view['has_secret'])
    self.assertFalse(key_path.exists(), 'GET/unlock fail-closed path must not synthesize a fresh keyfile')
    self.assertEqual(
      self.api(o, 'POST', f'federation/saved-orgs/{org_id}/unlock', {}, expected=409)['error'],
      'federation_key_mismatch',
    )

    # Wrong keyfile also flags token_locked=True and fails closed with 409 federation_key_mismatch.
    key_path.write_text('cc' * 32 + '\n')
    self.assertTrue(self.api(o, 'GET', 'federation/saved-orgs')['orgs'][0]['token_locked'])
    self.assertEqual(
      self.api(o, 'POST', f'federation/saved-orgs/{org_id}/unlock', {}, expected=409)['error'],
      'federation_key_mismatch',
    )

    # Restoring key unlocks again, and AAD binds username so tampering fails closed cleanly with 409.
    key_path.write_text(orig_hex)
    self.assertFalse(self.api(o, 'GET', 'federation/saved-orgs')['orgs'][0]['token_locked'])
    with self.app.db.tx() as c:
      c.execute('UPDATE saved_guest_orgs SET username=? WHERE id=?', ('mallory', org_id))
    self.assertTrue(self.api(o, 'GET', 'federation/saved-orgs')['orgs'][0]['token_locked'])
    self.assertEqual(
      self.api(o, 'POST', f'federation/saved-orgs/{org_id}/unlock', {}, expected=409)['error'],
      'federation_key_mismatch',
    )

    # Env override validation + explicit LYRA_FEDERATION_KEY isolation
    bad_app = mock.Mock(settings=mock.Mock(federation_key='not-hex', data_path=self.app.settings.data_path))
    with self.assertRaises(RuntimeError):
      self.app.__class__._federation_master_key(bad_app)
    short_app = mock.Mock(settings=mock.Mock(federation_key='aa' * 16, data_path=self.app.settings.data_path))
    with self.assertRaises(RuntimeError):
      self.app.__class__._federation_master_key(short_app)
    env_app = mock.Mock(settings=mock.Mock(federation_key='bb' * 32, data_path=self.app.settings.data_path))
    self.assertEqual(self.app.__class__._federation_master_key(env_app), bytes.fromhex('bb' * 32))

  def test_saved_orgs_owner_only_cap_patch_board_and_worker_csp(self):
    o = self.owner()
    a = self.agent(o, 'ag1')
    proj = self.api(o, 'POST', 'projects', {'name': 'Federation'})['project']
    inv = self.api(o, 'POST', 'admin/guests/invites', {'label': 'G1', 'project_ids': [proj['id']]})
    g = Client(self.base)
    self.api(g, 'POST', 'auth/guest/signup', {'code': inv['code'], 'username': 'guest1', 'password': PASSWORD})

    toml_text = (SERVER / 'pyproject.toml').read_text(encoding='utf-8')
    pkg_line = re.search(r'^lyra_server = \[(.*)\]$', toml_text, re.M).group(1)
    self.assertIn('"federation_worker.js"', pkg_line)

    # Initial board & index.html CSP: connect-src 'self' stays closed even for Owner.
    b0 = self.api(o, 'GET', 'board')
    self.assertIs(b0['has_saved_orgs'], False)
    self.assertNotIn('has_saved_orgs', self.api(g, 'GET', 'board'))

    anon = Client(self.base)
    self.assertEqual(anon.call('GET', '/')[0], 200)
    anon_csp = anon.last_headers['Content-Security-Policy']
    self.assertIn("img-src 'self';", anon_csp)
    self.assertIn("connect-src 'self';", anon_csp)
    self.assertIn("media-src 'self' blob:;", anon_csp)
    self.assertNotIn('worker-src', anon_csp)
    self.assertNotIn("img-src 'self' blob:", anon_csp)
    self.assertIn('Cookie', anon.last_headers['Vary'])
    anon_etag = anon.last_headers['ETag']

    self.assertEqual(g.call('GET', '/')[0], 200)
    g_csp = g.last_headers['Content-Security-Policy']
    self.assertIn("img-src 'self';", g_csp)
    self.assertIn("connect-src 'self';", g_csp)
    self.assertIn("media-src 'self' blob:;", g_csp)
    self.assertNotIn('worker-src', g_csp)
    self.assertNotIn("img-src 'self' blob:", g_csp)
    self.assertIn('Cookie', g.last_headers['Vary'])
    g_etag = g.last_headers['ETag']
    self.assertTrue(g_etag.endswith('-guest"'))
    self.assertNotEqual(g_etag, anon_etag)
    self.assertEqual(g.call('GET', '/', headers={'If-None-Match': anon_etag})[0], 200)
    self.assertEqual(g.call('GET', '/', headers={'If-None-Match': g_etag})[0], 304)

    self.assertEqual(o.call('GET', '/')[0], 200)
    o_csp = o.last_headers['Content-Security-Policy']
    self.assertIn("img-src 'self' blob:;", o_csp)
    self.assertIn("worker-src 'self';", o_csp)
    self.assertIn("connect-src 'self';", o_csp)
    self.assertIn("media-src 'self' blob:;", o_csp)
    self.assertIn('Cookie', o.last_headers['Vary'])
    o_etag = o.last_headers['ETag']
    self.assertNotEqual(o_etag, anon_etag)
    self.assertNotEqual(o_etag, g_etag)
    self.assertEqual(o.call('GET', '/', headers={'If-None-Match': anon_etag})[0], 200)
    self.assertEqual(o.call('GET', '/', headers={'If-None-Match': g_etag})[0], 200)
    self.assertEqual(o.call('GET', '/', headers={'If-None-Match': o_etag})[0], 304)

    # Reject non-owner callers on all federation endpoints
    for client, st_expected in ((anon, 401), (g, 403)):
      self.assertEqual(client.call('GET', '/api/v1/federation/saved-orgs')[0], st_expected)
      self.assertEqual(client.call('POST', '/api/v1/federation/saved-orgs', {'server_url': 'https://x.test'})[0], st_expected)
      self.assertEqual(client.call('PATCH', '/api/v1/federation/saved-orgs/1', {'memo_name': 'X'})[0], st_expected)
      self.assertEqual(client.call('DELETE', '/api/v1/federation/saved-orgs/1')[0], st_expected)
      self.assertEqual(client.call('POST', '/api/v1/federation/saved-orgs/1/unlock', {})[0], st_expected)
      self.assertEqual(client.call('GET', '/api/v1/federation/worker.js?org_id=1')[0], st_expected)
    self.assertEqual(a.call('GET', '/api/v1/federation/saved-orgs')[0], 401)
    self.assertEqual(a.call('GET', '/api/v1/federation/worker.js?origin=https://x.test')[0], 401)

    # Reject raw passwords / non-lygs tokens / invalid URLs
    for bad in (
      {'server_url': 'http://insecure.example'},
      {'server_url': 'https://bad.example/path'},
      {'server_url': 'https://x.example', 'cred_kind': 'browser_pass'},
      {'server_url': 'https://x.example', 'cred_kind': 'shell_token', 'token': 'raw_password'},
      {'server_url': 'https://x.example', 'cred_kind': 'none', 'token': 'lygs_leaked'},
    ):
      self.assertEqual(self.api(o, 'POST', 'federation/saved-orgs', bad, expected=422)['error'] != '', True)

    s1 = self.api(o, 'POST', 'federation/saved-orgs', {
      'server_url': 'HTTPS://Friend.Example:8443',
      'memo_name': 'Friend Alpha',
      'username': 'guest_a',
      'cred_kind': 'none',
    }, expected=201)['org']
    self.assertEqual(s1['server_url'], 'https://friend.example:8443')
    self.assertFalse(s1['has_secret'])
    self.assertNotIn('cred_box', s1)
    self.assertEqual(self.api(o, 'POST', f"federation/saved-orgs/{s1['id']}/unlock", {}, expected=409)['error'], 'no_saved_secret')

    s2 = self.api(o, 'POST', 'federation/saved-orgs', {
      'server_url': 'https://team.example',
      'memo_name': 'Team Beta',
      'username': 'guest_b',
      'cred_kind': 'shell_token',
      'token': 'lygs_team_token',
      'cred_expires_at': 1899999999.0,
    }, expected=201)['org']
    self.assertTrue(s2['has_secret'])
    self.assertTrue(self.api(o, 'GET', 'board')['has_saved_orgs'])
    # Even with saved orgs, index.html connect-src remains strictly 'self'.
    self.assertEqual(o.call('GET', '/')[0], 200)
    self.assertIn("connect-src 'self';", o.last_headers['Content-Security-Policy'])

    # PATCH updates memo, collapsed, sort_order without losing stored token, and can clear cred_kind -> none
    p1 = self.api(o, 'PATCH', f"federation/saved-orgs/{s2['id']}", {
      'memo_name': 'Team Beta Renamed',
      'collapsed': True,
      'sort_order': 5,
    })['org']
    self.assertEqual((p1['memo_name'], p1['collapsed'], p1['sort_order'], p1['has_secret']),
                     ('Team Beta Renamed', True, 5, True))
    self.assertEqual(self.api(o, 'POST', f"federation/saved-orgs/{s2['id']}/unlock")['token'], 'lygs_team_token')

    p2 = self.api(o, 'PATCH', f"federation/saved-orgs/{s2['id']}", {'cred_kind': 'none'})['org']
    self.assertFalse(p2['has_secret'])
    self.assertIsNone(p2['cred_expires_at'])
    self.assertIsNone(self.app.db.one('SELECT cred_box FROM saved_guest_orgs WHERE id=?', (s2['id'],))[0])

    # Worker JS per-org and pre-save ?origin= strict CSP + private, no-store
    st_w1, raw_w1 = o.call('GET', f"/api/v1/federation/worker.js?org_id={s1['id']}")
    self.assertEqual(st_w1, 200)
    self.assertIn(b'sameOriginUrl', raw_w1)
    self.assertEqual(o.last_headers['Content-Type'], 'application/javascript; charset=utf-8')
    self.assertEqual(o.last_headers['Cache-Control'], 'private, no-store')
    self.assertEqual(o.last_headers['Content-Security-Policy'],
                     "default-src 'none'; script-src 'self'; connect-src 'self' https://friend.example:8443;")

    st_w2, _ = o.call('GET', '/api/v1/federation/worker.js?origin=https%3A%2F%2Fprejoin.example%3A9443')
    self.assertEqual(st_w2, 200)
    self.assertEqual(o.last_headers['Content-Security-Policy'],
                     "default-src 'none'; script-src 'self'; connect-src 'self' https://prejoin.example:9443;")
    self.assertEqual(o.call('GET', '/api/v1/federation/worker.js')[0], 422)
    self.assertEqual(o.call('GET', '/api/v1/federation/worker.js?org_id=1&origin=https://x.test')[0], 422)
    self.assertEqual(o.call('GET', '/api/v1/federation/worker.js?org_id=99999')[0], 404)
    self.assertEqual(o.call('GET', '/api/v1/federation/worker.js?origin=http://bad.test')[0], 422)

    # Cap at 16 saved orgs
    for idx in range(3, 17):
      self.api(o, 'POST', 'federation/saved-orgs', {
        'server_url': f'https://org{idx}.example', 'username': f'u{idx}',
      }, expected=201)
    self.assertEqual(self.api(o, 'POST', 'federation/saved-orgs', {
      'server_url': 'https://org17.example', 'username': 'u17',
    }, expected=422)['error'], 'too_many_saved_orgs')

    for row in self.api(o, 'GET', 'federation/saved-orgs')['orgs']:
      self.api(o, 'DELETE', f"federation/saved-orgs/{row['id']}")
    self.api(o, 'DELETE', f"federation/saved-orgs/{s1['id']}", expected=404)
    self.assertIs(self.api(o, 'GET', 'board')['has_saved_orgs'], False)
