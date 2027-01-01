"""Task #473: Pure Guest Personal Atrium — backend isolation, read-time ACL, SSE, replay safety, backup & downgrade_v68."""

from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS):
  if str(path) not in __import__('sys').path:
    __import__('sys').path.insert(0, str(path))

from lyra_server import backup, guest_stream  # noqa: E402
from lyra_server.atrium import ATRIUM_GUEST_MAX_ITEMS, ATRIUM_GUEST_RATE_PER_MIN  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.web import (  # noqa: E402
  GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, h_atrium_get, h_atrium_ops, personal_layer_audience,
)
from schema_fixtures import as_v68  # noqa: E402
from test_atrium import _AtriumBase  # noqa: E402
from test_downgrade_v53 import load_script  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, _signup_grants  # noqa: E402


class GuestAtriumBase(_AtriumBase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.owner_pid = self.app.owner_principal()['id']
    self.clock.advance(610)

  def _make_guest(self, handle, *, project_ids=(), task_ids=(), can_create_live_widget=True, can_message_agents=True):
    return _signup_grants(
      self, self.o, handle,
      project_ids=list(project_ids),
      task_ids=list(task_ids),
      can_create_live_widget=can_create_live_widget,
      can_message_agents=can_message_agents,
    )

  def _guest_ops(self, guest, ops, *, expected_rev=None, client_op_id=None, expect_status=200):
    if expected_rev is None:
      expected_rev = self.api(guest, 'GET', 'atrium')['rev']
    body = {'expected_rev': expected_rev, 'ops': ops}
    if client_op_id is not None:
      body['client_op_id'] = client_op_id
    st, res = guest.call('POST', '/api/v1/atrium/ops', body)
    self.assertEqual(st, expect_status, (st, res))
    return res


class GuestAtriumIsolationAndAclTests(GuestAtriumBase):
  def test_cross_principal_isolation_live_static_ended_and_archived(self):
    o = self.o
    consul = self.agent(o, 'ga_con')
    self._set_role(o, consul, 'consul')
    p1 = self.api(o, 'POST', 'projects', {'name': 'Shared Alpha', 'member_ids': [consul.pid]})['project']
    p2 = self.api(o, 'POST', 'projects', {'name': 'Secret Beta'})['project']
    c1, c2 = p1['conversation_id'], p2['conversation_id']

    ga = self._make_guest('guest_alpha', project_ids=[p1['id']])
    gb = self._make_guest('guest_beta', project_ids=[p1['id']])

    w_static = self._make_widget(o, c1, 'Clock Static', mode='static')
    w_live = self._make_widget(o, c1, 'Board Live', mode='live', controller=consul.pid)
    w_guest_authored = self._make_widget(ga, c1, 'Guest Canvas', mode='static')
    w_secret = self._make_widget(o, c2, 'Secret Internal', mode='static')
    w_ended = self._make_widget(o, c1, 'Already Ended', mode='live', controller=consul.pid)
    self.api(consul, 'PATCH', f'messages/{w_ended}/widget', {'expected_rev': 1, 'ended': True})

    # Owner baseline before any Guest mutations.
    owner_before = self.api(o, 'GET', 'atrium')
    audit_before = self.api(o, 'GET', 'atrium/audit')['entries']
    with self.app.db.read() as c:
      local_rev_before = self.app._atrium_local_rev(c)

    # Guest A starts empty (board summary reports atrium_rev=0, atrium_count=0).
    ga_board0 = self.api(ga, 'GET', 'board')
    self.assertEqual((ga_board0['atrium_rev'], ga_board0['atrium_count']), (0, 0))
    self.assertEqual(self.api(ga, 'GET', 'atrium'), {'rev': 0, 'order': [], 'folders': [], 'items': []})

    # Guest A pins static, live, and guest-authored widgets in one atomic batch.
    r_a1 = self._guest_ops(ga, [
      {'op': 'pin', 'widget_message_id': w_static, 'label': 'My Clock', 'icon_ref': 'glyph:timer:teal'},
      {'op': 'pin', 'widget_message_id': w_live},
      {'op': 'pin', 'widget_message_id': w_guest_authored},
    ], expected_rev=0)
    self.assertEqual(r_a1['rev'], 1)
    self.assertEqual(len(r_a1['items']), 3)
    self.assertEqual(r_a1['folders'], [])
    self.assertNotIn('remote_items', r_a1)
    self.assertNotIn('bar', r_a1)
    by_mid = {it['widget_message_id']: it for it in r_a1['items']}
    self.assertEqual(by_mid[w_static]['effective_label'], 'My Clock')
    self.assertEqual(by_mid[w_static]['icon_ref'], 'glyph:timer:teal')
    self.assertFalse(by_mid[w_static]['widget']['ended'])
    self.assertEqual(by_mid[w_static]['widget']['mode'], 'static')
    self.assertTrue(by_mid[w_guest_authored]['widget']['guest_written'])
    self.assertIsNone(by_mid[w_guest_authored]['widget']['guest_author'])

    # Owner org Atrium rows, rev, local_rev, and audit are 100% untouched.
    self.assertEqual(self.api(o, 'GET', 'atrium'), owner_before)
    self.assertEqual(self.api(o, 'GET', 'atrium/audit')['entries'], audit_before)
    with self.app.db.read() as c:
      self.assertEqual(self.app._atrium_local_rev(c), local_rev_before)
      self.assertEqual(c.execute('SELECT COUNT(*) FROM atrium_items').fetchone()[0], 0)

    # Guest B still sees empty Atrium, then pins the same shared widget independently.
    self.assertEqual(self.api(gb, 'GET', 'atrium')['items'], [])
    r_b1 = self._guest_ops(gb, [{'op': 'pin', 'widget_message_id': w_static, 'label': 'Beta Clock'}], expected_rev=0)
    self.assertEqual(r_b1['rev'], 1)
    b_item_id = r_b1['items'][0]['id']

    # Guest A cannot target Guest B's item_id with any op (404 no_atrium_item).
    for bad_op in (
        {'op': 'unpin', 'item_id': b_item_id},
        {'op': 'set_label', 'item_id': b_item_id, 'label': 'Hijack'},
        {'op': 'set_icon', 'item_id': b_item_id, 'icon_ref': 'glyph:code:ink'},
        {'op': 'move', 'target': {'kind': 'item', 'id': b_item_id}, 'before': None},
    ):
      err = self._guest_ops(ga, [bad_op], expected_rev=1, expect_status=404)
      self.assertEqual(err['error'], 'no_atrium_item', bad_op)

    # Guest A reorders, renames, changes icon, and unpins shared widget — Guest B's pin & rev stay untouched.
    a_static_id = by_mid[w_static]['id']
    a_live_id = by_mid[w_live]['id']
    r_a2 = self._guest_ops(ga, [
      {'op': 'set_label', 'item_id': a_live_id, 'label': 'Live Board'},
      {'op': 'set_icon', 'item_id': a_live_id, 'icon_ref': 'glyph:board:sage'},
      {'op': 'move', 'target': {'kind': 'item', 'id': a_static_id}, 'before': {'kind': 'item', 'id': a_live_id}},
      {'op': 'unpin', 'item_id': a_static_id},
    ], expected_rev=1)
    self.assertEqual(r_a2['rev'], 2)
    self.assertEqual(len(r_a2['items']), 2)
    b_now = self.api(gb, 'GET', 'atrium')
    self.assertEqual((b_now['rev'], len(b_now['items']), b_now['items'][0]['effective_label']), (1, 1, 'Beta Clock'))

    # Uniform 404 on unreadable secret widget or nonexistent message ID (zero existence oracle; web.py maps no_widget -> not_found for guests).
    for bad_mid in (w_secret, 9999999):
      err = self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': bad_mid}], expected_rev=2, expect_status=404)
      self.assertEqual(err['error'], 'not_found', bad_mid)

    # Already-ended live widget cannot be pinned -> 409 widget_ended.
    err_end = self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w_ended}], expected_rev=2, expect_status=409)
    self.assertEqual(err_end['error'], 'widget_ended')

    # Live widget that ends AFTER pinning remains visible with ended=True; static stays ended=False.
    self.api(consul, 'PATCH', f'messages/{w_live}/widget', {'expected_rev': 1, 'ended': True})
    a_after_end = {it['widget_message_id']: it for it in self.api(ga, 'GET', 'atrium')['items']}
    self.assertTrue(a_after_end[w_live]['widget']['ended'])
    self.assertFalse(a_after_end[w_guest_authored]['widget']['ended'])

    # Archiving the granted project marks readable pins archived=True.
    self.api(o, 'PATCH', f'projects/{p1["id"]}', {'status': 'archived'})
    a_arch = {it['widget_message_id']: it for it in self.api(ga, 'GET', 'atrium')['items']}
    self.assertTrue(a_arch[w_live]['widget']['archived'])
    self.assertTrue(a_arch[w_guest_authored]['widget']['archived'])

  def test_revoke_cancel_stale_replay_redactor_and_sse_isolation(self):
    o = self.o
    p1 = self.api(o, 'POST', 'projects', {'name': 'Gamma'})['project']
    p2 = self.api(o, 'POST', 'projects', {'name': 'Delta'})['project']
    c1, c2 = p1['conversation_id'], p2['conversation_id']
    ga = self._make_guest('guest_rev', project_ids=[p1['id'], p2['id']])
    gb = self._make_guest('guest_other', project_ids=[p1['id'], p2['id']])

    w1 = self._make_widget(o, c1, 'Sensitive Alpha Tool', mode='static')
    w2 = self._make_widget(o, c2, 'Cancelable Tool', mode='static')

    # Guest A pins w1 with client_op_id='op-replay-1', and Guest B also pins w2.
    ev_before = self.app.events.latest_id()
    r1 = self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w1}], expected_rev=0, client_op_id='op-replay-1')
    self.assertEqual((r1['rev'], len(r1['items'])), (1, 1))
    self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w2}], expected_rev=1)
    self._guest_ops(gb, [{'op': 'pin', 'widget_message_id': w2}], expected_rev=0)

    # SSE isolation: Owner and Guest B never receive Guest A's guest_atrium event; Guest A gets ('atrium', {rev, count}).
    with self.app.db.read():
      owner_p = self.app.owner_principal()
      ga_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (ga.pid,))
      gb_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (gb.pid,))
      evs = [e for e in self.app.events.since(ev_before) if e['type'] == 'guest_atrium' and e['payload']['principal_id'] == ga.pid]
      self.assertTrue(evs)
      ev0 = evs[0]
      self.assertFalse(personal_layer_audience(ev0, owner_p))
      self.assertTrue(personal_layer_audience(ev0, ga_p))
      self.assertFalse(personal_layer_audience(ev0, gb_p))
      self.assertEqual(self.app.guest_event_updates(ga_p, ev0), [('atrium', {'rev': 1, 'count': 1})])
      self.assertEqual(self.app.guest_event_updates(gb_p, ev0), [])
      self.assertIn('guest_atrium', guest_stream.UPDATE_TYPES)
      gs_a = guest_stream.GuestStream(self.app, ga_p, '', False)
      gs_b = guest_stream.GuestStream(self.app, gb_p, '', False)
      gs_a.gid, gs_a.scope = ga.pid, {'convs': set(), 'chats': set(), 'projects': set(), 'pairs': set()}
      gs_b.gid, gs_b.scope = gb.pid, {'convs': set(), 'chats': set(), 'projects': set(), 'pairs': set()}
      self.assertTrue(gs_a._wants(ev0))
      self.assertFalse(gs_b._wants(ev0))

    # Conflicting replay with same client_op_id -> 409 client_op_id_conflict.
    self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w1, 'label': 'Different'}],
                    expected_rev=0, client_op_id='op-replay-1', expect_status=409)

    # Same client_op_id on exact ops returns live view with idempotent=True; after revoking p1, replay MUST NOT leak w1!
    self.api(o, 'PATCH', f'admin/guests/{ga.pid}', {'project_ids': [p2['id']]})
    ga_after_revoke = self.api(ga, 'GET', 'atrium')
    self.assertEqual([it['widget_message_id'] for it in ga_after_revoke['items']], [w2])
    self.assertNotIn('Sensitive Alpha Tool', json.dumps(ga_after_revoke))
    self.assertFalse(any(it.get('hidden') for it in ga_after_revoke['items']))
    # Board summary reflects reduced count immediately.
    self.assertEqual(self.api(ga, 'GET', 'board')['atrium_count'], 1)
    # Replaying 'op-replay-1' (which pinned w1!) returns idempotent=True and ZERO disclosure of w1.
    # (Re-pin w2? Note last_client_op_id was updated on op 2, so test fresh op-replay-2 -> revoke p2 below!)
    r_pin2 = self._guest_ops(ga, [{'op': 'set_label', 'item_id': ga_after_revoke['items'][0]['id'], 'label': 'Delta Secret'}],
                             expected_rev=ga_after_revoke['rev'], client_op_id='op-replay-2')
    self.assertEqual(r_pin2['items'][0]['effective_label'], 'Delta Secret')
    # Revoke p2 from Guest A -> replay 'op-replay-2' MUST NOT leak 'Delta Secret' or w2!
    self.api(o, 'PATCH', f'admin/guests/{ga.pid}', {'project_ids': []})
    replay = self._guest_ops(ga, [{'op': 'set_label', 'item_id': ga_after_revoke['items'][0]['id'], 'label': 'Delta Secret'}],
                             expected_rev=0, client_op_id='op-replay-2')
    self.assertTrue(replay.get('idempotent'))
    self.assertEqual(replay['items'], [])
    self.assertNotIn('Delta Secret', json.dumps(replay))
    self.assertNotIn('Cancelable Tool', json.dumps(replay))

    # Cancelled widget message cleanup (Boris #29246 Tightening #1):
    # Re-grant p2 to Guest A, pin w2, then cancel w2 -> tr_guest_atrium_msg_cancelled deletes rows, bumps both A & B revs, emits guest_atrium SSE.
    self.api(o, 'PATCH', f'admin/guests/{ga.pid}', {'project_ids': [p2['id']]})
    self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w2}])
    rev_a_pre = self.api(ga, 'GET', 'atrium')['rev']
    rev_b_pre = self.api(gb, 'GET', 'atrium')['rev']
    ev_cancel_pre = self.app.events.latest_id()
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='waiting' WHERE id=?", (w2,))
      c.execute('DELETE FROM message_deliveries WHERE message_id=?', (w2,))
    self.api(o, 'POST', f'messages/{w2}/cancel', {'reason': 'retracted'})
    a_post = self.api(ga, 'GET', 'atrium')
    b_post = self.api(gb, 'GET', 'atrium')
    self.assertEqual((a_post['items'], b_post['items']), ([], []))
    self.assertEqual(a_post['rev'], rev_a_pre + 1)
    self.assertEqual(b_post['rev'], rev_b_pre + 1)
    self.assertEqual(self.api(ga, 'GET', 'board')['atrium_count'], 0)
    cancel_evs = [e for e in self.app.events.since(ev_cancel_pre) if e['type'] == 'guest_atrium']
    self.assertEqual({e['payload']['principal_id'] for e in cancel_evs}, {ga.pid, gb.pid})
    self.assertEqual({e['payload']['count'] for e in cancel_evs}, {0})
    # Cancelled widget cannot be re-pinned -> 404 no_widget.
    self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w2}], expected_rev=a_post['rev'], expect_status=404)
    # Direct SQL cancellation is also covered by tr_guest_atrium_msg_cancelled.
    w_trig = self._make_widget(o, c2, 'Direct Cancel Trigger', mode='static')
    self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w_trig}])
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (w_trig,))
    self.assertEqual(self.api(ga, 'GET', 'atrium')['items'], [])

    # GuestRedactor projection on Guest Atrium responses (web.py automatic mask).
    w_red = self._make_widget(o, c2, 'Widget with secret-codename-xyz', mode='static')
    self.api(o, 'PUT', 'guest-redaction', {'terms': ['secret-codename-xyz']})
    self.addCleanup(self.api, o, 'PUT', 'guest-redaction', {'terms': []})
    r_red = self._guest_ops(ga, [{'op': 'pin', 'widget_message_id': w_red}])
    self.assertNotIn('secret-codename-xyz', json.dumps(r_red))
    self.assertNotIn('secret-codename-xyz', json.dumps(self.api(ga, 'GET', 'atrium')))

    # Disable Guest prunes pins and blocks API access (401/403).
    self.api(o, 'DELETE', f'admin/guests/{ga.pid}')
    with self.app.db.read() as c:
      self.assertEqual(c.execute('SELECT COUNT(*) FROM guest_atrium_items WHERE principal_id=?', (ga.pid,)).fetchone()[0], 0)
    self.assertIn(ga.call('GET', '/api/v1/atrium')[0], (401, 403))

  def test_auth_boundaries_caps_rate_limit_and_db_icon_guard(self):
    o = self.o
    # Confirm route boundary: h_atrium_get / h_atrium_ops excluded from GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API.
    for fn in (h_atrium_get, h_atrium_ops):
      self.assertNotIn(fn, GUEST_API)
      self.assertNotIn(fn, GUEST_SHELL_API)
      self.assertNotIn(fn, WIDGET_BOT_API)

    p1 = self.api(o, 'POST', 'projects', {'name': 'Limits'})['project']
    c1 = p1['conversation_id']
    g = self._make_guest('guest_lim', project_ids=[p1['id']])
    self.api(o, 'PATCH', f'admin/guests/{g.pid}', {'trusted_origin': 'https://home.example'})
    tok = self.api(o, 'POST', f'admin/guests/{g.pid}/token/rotate', {}, 201)['token']
    lyg = Client(self.base, origin=None)
    lyg.token = tok
    st_sh, res_sh = Client(self.base, origin='https://home.example').call(
      'POST', '/api/v1/auth/guest/shell-login', {'username': 'guest_lim', 'password': GUEST_PASSWORD},
    )
    self.assertEqual(st_sh, 200)
    lygs = Client(self.base, origin='https://home.example')
    lygs.token = res_sh['token']

    w1 = self._make_widget(o, c1, 'Widget 1', mode='static')

    # lyg_ and lygs_ MUST be rejected with 401 guest_token_invalid.
    for cli in (lyg, lygs):
      for method, path, body in (
          ('GET', '/api/v1/atrium', None),
          ('POST', '/api/v1/atrium/ops', {'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': w1}]}),
      ):
        st, err = cli.call(method, path, body)
        self.assertEqual((st, err.get('error')), (401, 'guest_token_invalid'), (method, path, st, err))

    # Disallowed ops & custom sha256 icon_ref rejected for browser Guest.
    for bad_op, want_status in (
        ({'op': 'folder_create', 'name': 'F'}, 403),
        ({'op': 'folder_rename', 'folder_id': 1, 'name': 'F'}, 403),
        ({'op': 'folder_delete', 'folder_id': 1, 'items': 'unpin'}, 403),
        ({'op': 'lock', 'target': {'kind': 'item', 'id': 1}, 'locked': True}, 403),
        ({'op': 'remote_pin', 'saved_guest_org_id': 1, 'remote_conv_id': 1, 'remote_message_id': 1}, 403),
        ({'op': 'pin', 'widget_message_id': w1, 'folder_id': 1}, 403),
        ({'op': 'pin', 'widget_message_id': w1, 'icon_ref': 'sha256:' + 'a' * 64}, 422),
    ):
      self._guest_ops(g, [bad_op], expected_rev=0, expect_status=want_status)

    # Owner-only / curator-only endpoints remain closed to Guest.
    self.assertEqual(g.call('GET', '/api/v1/atrium/audit')[0], 403)
    self.assertEqual(g.call('GET', '/api/v1/atrium/icons')[0], 403)
    self.assertEqual(g.call('GET', '/api/v1/atrium/icons/' + 'a' * 64)[0], 404)
    self.assertEqual(g.call('POST', f'/api/v1/atrium/bar/{w1}', {})[0], 403)

    # DB-level CHECK constraint rejects sha256: icon_ref directly.
    with self.assertRaises(sqlite3.IntegrityError), self.app.db.tx() as c:
      c.execute(
        'INSERT INTO guest_atrium_items(principal_id, widget_message_id, label, icon_ref, sort_key, pinned_at, updated_at) '
        'VALUES (?, ?, NULL, ?, 1024, 0, 0)',
        (g.pid, w1, 'sha256:' + 'b' * 64),
      )

    # Per-guest cap of 24 items -> 25th pin fails 409 atrium_full.
    wmids = [w1]
    for i in range(2, ATRIUM_GUEST_MAX_ITEMS + 2):
      if len(wmids) % 5 == 0:
        self.clock.advance(610)
      wmids.append(self._make_widget(o, c1, f'Widget {i}', mode='static'))
    res_24 = self._guest_ops(g, [{'op': 'pin', 'widget_message_id': m} for m in wmids[:ATRIUM_GUEST_MAX_ITEMS]], expected_rev=0)
    self.assertEqual(len(res_24['items']), ATRIUM_GUEST_MAX_ITEMS)
    err_25 = self._guest_ops(g, [{'op': 'pin', 'widget_message_id': wmids[ATRIUM_GUEST_MAX_ITEMS]}],
                             expected_rev=1, expect_status=409)
    self.assertEqual(err_25['error'], 'atrium_full')

    # Direct browser-cookie Guest rate limit (ATRIUM_GUEST_RATE_PER_MIN = 30/min) on a clean Guest.
    g_rl = self._make_guest('guest_rl', project_ids=[p1['id']])
    r_rl0 = self._guest_ops(g_rl, [{'op': 'pin', 'widget_message_id': w1}], expected_rev=0)
    target_id = r_rl0['items'][0]['id']
    cur_rev = r_rl0['rev']
    for i in range(ATRIUM_GUEST_RATE_PER_MIN - 1):
      cur_rev = self._guest_ops(g_rl, [{'op': 'set_label', 'item_id': target_id, 'label': f'L{i}'}], expected_rev=cur_rev)['rev']
    err_rl = self._guest_ops(g_rl, [{'op': 'set_label', 'item_id': target_id, 'label': 'Over'}],
                             expected_rev=cur_rev, expect_status=429)
    self.assertEqual(err_rl['error'], 'rate_limited')


class GuestAtriumSchemaBackupDowngradeTests(GuestAtriumBase):
  def _to_v69(self, path):
    with redirect_stdout(io.StringIO()):
      self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(path), '--yes']), 0)

  def _run_downgrade(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = load_script('downgrade_v68').main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  @staticmethod
  def _shape(conn):
    return sorted(
      (r[0], r[1], ''.join((r[2] or '').split()))
      for r in conn.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
    )

  def test_schema_v69_backup_restore_and_downgrade_v68_safety(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('guest_atrium_items', backup.TABLES)
    self.assertIn('guest_atrium_state', backup.TABLES)
    script = TESTS.parents[1] / 'scripts/downgrade_v68.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)

    o = self.o
    p1 = self.api(o, 'POST', 'projects', {'name': 'Persist'})['project']
    g = self._make_guest('guest_bak', project_ids=[p1['id']])
    w1 = self._make_widget(o, p1['conversation_id'], 'Clock App', mode='static')
    self._guest_ops(g, [{'op': 'pin', 'widget_message_id': w1, 'label': '私人时钟', 'icon_ref': 'glyph:timer:teal'}], expected_rev=0)

    with tempfile.TemporaryDirectory() as td:
      tmp = Path(td)
      snap, copy, empty, fixture = (tmp / f'{n}.sqlite' for n in ('snap', 'copy', 'empty', 'fixture'))
      backup.backup(self.settings.db_path, snap)
      counts = backup.row_counts(snap)
      self.assertEqual((counts['guest_atrium_items'], counts['guest_atrium_state']), (1, 1))
      backup.restore(snap, copy)
      with closing(Database(copy)) as db:
        rows = db.all('SELECT principal_id, widget_message_id, label, icon_ref FROM guest_atrium_items')
        self.assertEqual([tuple(r) for r in rows], [(g.pid, w1, '私人时钟', 'glyph:timer:teal')])
        self.assertEqual(db.one('SELECT rev FROM guest_atrium_state WHERE principal_id=?', (g.pid,))[0], 1)
        # Ensure last_response_json column does NOT exist (Boris #29246 Tightening #3).
        cols = {r[1] for r in db.all('PRAGMA table_info(guest_atrium_state)')}
        self.assertNotIn('last_response_json', cols)

      # Empty DB: --dry-run -> --yes -> re-migrate -> repeat + fixture parity.
      with closing(Database(empty)) as db:
        current = self._shape(db.conn)
      down_shape = None
      for _ in range(2):
        self._to_v69(empty)
        code, out, _ = self._run_downgrade(empty, '--dry-run')
        self.assertEqual((code, 'pins: 0' in out, 'Dry run' in out), (0, True, True))
        self.assertEqual(self._run_downgrade(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual({r for r in set(self._shape(raw)) ^ set(current)
                            if 'guest_atrium' not in r[1] and 'agent_wakeup' not in r[1]
                            and 'calendar_' not in r[1] and 'screen_draft' not in r[1] and 'screen_access' not in r[1] and r[1] != 'screen_leases' and 'widget_share' not in r[1]
                            and 'widget_code_revisions' not in r[1] and r[1] != 'widget_code_history_unlink'
                            and r[1] not in ('external_store', 'remote_files', 'ix_remote_files_state', 'store_deletes')}, set())
          self.assertEqual((raw.execute('PRAGMA user_version').fetchone()[0],
                            raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]), (68, '68'))
          self.assertIn(down_shape, (None, self._shape(raw)))
          down_shape = self._shape(raw)
        self.assertEqual(self._run_downgrade(empty, '--yes')[0], 2)  # already v68
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), db.one('PRAGMA user_version')[0], self._shape(db.conn)), (80, 80, current))
          db._migrate_v69(), db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
          db._migrate_v75()
          db._migrate_v76()
          db._migrate_v77()
          db._migrate_v78()
          db._migrate_v79()  # idempotent
          db._migrate_v80()
          self.assertEqual(self._shape(db.conn), current)

      with closing(Database(fixture)):
        pass
      as_v68(fixture)
      with closing(sqlite3.connect(fixture)) as raw:
        self.assertEqual(self._shape(raw), down_shape)

      # Non-empty DB: refuses without BOTH --force AND --export; rejects existing/symlink; writes 0600 export.
      export = tmp / 'guest_atrium.json'
      self._to_v69(copy)
      raw_bytes = copy.read_bytes()
      for bad_args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self._run_downgrade(copy, *bad_args)[0], 2, bad_args)
      self.assertEqual((export.exists(), copy.read_bytes()), (False, raw_bytes))

      # Symlink export path rejected without modifying DB.
      sym = tmp / 'sym.json'
      sym.symlink_to(tmp / 'target.json')
      self.assertEqual(self._run_downgrade(copy, '--yes', '--force', '--export', sym)[0], 2)
      self.assertEqual(copy.read_bytes(), raw_bytes)

      # Valid --yes --force --export succeeds with 0600 permissions and complete export payload.
      self.assertEqual(self._run_downgrade(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual(saved['schema_version'], 69)
      self.assertEqual(saved['guest_atrium_items'][0]['label'], '私人时钟')
      self.assertEqual(saved['guest_atrium_state'][0]['rev'], 1)

      # Never overwrites existing export file.
      self._to_v69(snap)
      self.assertEqual(self._run_downgrade(snap, '--yes', '--force', '--export', export)[0], 2)

      # Re-upgrade downgraded DB back to v71 cleanly (empty Guest Atrium, healthy integrity).
      with closing(Database(copy)) as db:
        self.assertEqual((db._version(), self._shape(db.conn)), (80, current))
        self.assertEqual(db.one('SELECT COUNT(*) FROM guest_atrium_items')[0], 0)
        self.assertEqual((db.all('PRAGMA foreign_key_check'), db.one('PRAGMA integrity_check')[0]), ([], 'ok'))


if __name__ == '__main__':
  unittest.main()
