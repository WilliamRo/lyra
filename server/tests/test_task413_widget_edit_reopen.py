"""Task #413: Flexible Widget Editing, Scoped Collaborators, Edit Leases, Reopen & Schema v61."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_stream import GuestStream  # noqa: E402
from schema_fixtures import as_v60  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


class Task413WidgetEditReopenTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(3601)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ctrl = self.agent(self.o, 'ctrl413_' + self.tag)
    self.sen = self.agent(self.o, 'sen413_' + self.tag)
    self.con = self.agent(self.o, 'con413_' + self.tag)
    self.reg = self.agent(self.o, 'reg413_' + self.tag)
    self.out = self.agent(self.o, 'out413_' + self.tag)
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='senator' WHERE id=?", (self.sen.pid,))
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (self.con.pid,))
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': 'Edit413 ' + self.tag,
      'member_ids': [self.ctrl.pid, self.sen.pid, self.con.pid, self.reg.pid],
    })['project']
    self.pid, self.cid = self.project['id'], self.project['conversation_id']
    self.g = _signup_grants(
      self, self.o, 'guest413_' + self.tag,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1)],
    )
    self.admin = f'admin/guests/{self.g.pid}'

  def publish(self, sender=None, mode='live', html='<b>v1</b>', **extra):
    spec = dict(html=html, title='Widget ' + self.tag, mode=mode, body='Intro', summary='Ready')
    if mode == 'live':
      spec['public'] = {'count': 1}
      if sender is None:
        spec['private_states'] = {str(self.ctrl.pid): {'secret': 'ctrl-only'}}
    spec.update(extra)
    return self.api(sender or self.ctrl, 'POST', f'conversations/{self.cid}/widgets', spec, 201)['message']['id']

  def checkin_guest_cap(self, agent):
    self.checkin(agent, capabilities={'guest_widget_actions': True})

  def issue_bot(self, mid, label='Bot413'):
    return self.api(self.ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': label,
      'scopes': ['read_state', 'write_public', 'consume_actions', 'checkpoint'],
      'delivery_mode': 'bot_strict',
      'ttl_seconds': 3600,
    }, 201)

  def test_default_editor_acl_and_static_editing(self):
    mid = self.publish(mode='live')
    path = f'messages/{mid}/widget'

    # Senator, Consul, Owner can read caps & edit title/summary/public/html; regular member & non-member cannot.
    for editor in (self.o, self.con, self.sen):
      st = self.api(editor, 'GET', path)
      self.assertTrue(st['can_edit_state'])
      self.assertTrue(st['can_edit_code'])
      self.assertTrue(st['can_edit'])
      self.assertTrue(st['can_takeover_lease'])
    # Only Owner, Consul, controller can manage collaborators — Senator cannot.
    self.assertTrue(self.api(self.o, 'GET', path)['can_manage_collaborators'])
    self.assertTrue(self.api(self.con, 'GET', path)['can_manage_collaborators'])
    self.assertTrue(self.api(self.ctrl, 'GET', path)['can_manage_collaborators'])
    self.assertFalse(self.api(self.sen, 'GET', path)['can_manage_collaborators'])
    self.api(self.sen, 'PUT', path + '/collaborators', {'everyone': True}, 403)

    self.api(self.reg, 'PATCH', path, {'expected_rev': 1, 'title': 'Nope'}, 403)
    self.api(self.out, 'PATCH', path, {'expected_rev': 1, 'title': 'Nope'}, 403)
    # Controller-only fields rejected for Senator/Consul/Owner.
    for non_ctrl in (self.o, self.con, self.sen):
      self.api(non_ctrl, 'PATCH', path, {'expected_rev': 1, 'ended': True}, 403)
      self.api(non_ctrl, 'PATCH', path, {'expected_rev': 1, 'private_states': {}}, 403)
    r = self.api(self.sen, 'PATCH', path, {'expected_rev': 1, 'title': 'SenTitle', 'public': {'count': 2}})
    self.assertEqual(r['rev'], 2)

    # Archived chat blocks default editors.
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'status': 'archived'})
    try:
      self.api(self.sen, 'PATCH', path, {'expected_rev': 2, 'title': 'Archived'}, 403)
      self.assertFalse(self.api(self.sen, 'GET', path)['can_edit'])
    finally:
      self.api(self.o, 'PATCH', f'projects/{self.pid}', {'status': 'active'})

    # Static widget editing: default editors + original creator (reg), never Guest; live fields return 400 static_widget.
    smid = self.publish(sender=self.reg, mode='static', html='<p>s1</p>')
    spath = f'messages/{smid}/widget'
    self.assertTrue(self.api(self.reg, 'GET', spath)['can_edit_code'])
    self.assertTrue(self.api(self.sen, 'GET', spath)['can_edit_code'])
    self.assertFalse(self.api(self.g, 'GET', spath)['can_edit'])
    self.assertTrue(self.api(self.o, 'GET', spath)['can_view_audit'])
    self.api(self.g, 'PATCH', spath, {'expected_rev': 1, 'title': 'Bad'}, 403)
    self.api(self.sen, 'PATCH', spath, {'expected_rev': 1, 'public': {'x': 1}}, 400)
    self.assertEqual(self.api(self.sen, 'PATCH', spath, {'expected_rev': 2, 'title': 'Stale'}, 409)['current_rev'], 1)
    start_ev = self.app.events.latest_id()
    s1 = self.api(self.reg, 'PATCH', spath, {'expected_rev': 1, 'title': 'Static v2', 'html': '<p>s2</p>'})
    self.assertEqual(s1['rev'], 2)
    self.assertEqual(s1['bundle_sha256'], hashlib.sha256(b'<p>s2</p>').hexdigest())
    evs = [e for e in self.app.events.since(start_ev) if e['type'] == 'widget' and e['payload'].get('message_id') == smid]
    self.assertEqual(evs[-1]['payload']['bundle_sha256'], s1['bundle_sha256'])
    self.assertGreaterEqual(len(self.api(self.o, 'GET', spath + '/audit')['entries']), 1)

  def test_scoped_collaborators_bot_revoke_and_identical_swap(self):
    mid = self.publish(mode='live', html='<b>orig</b>')
    path = f'messages/{mid}/widget'

    # DB CHECK enforces principal_id IS NULL => scope='state'.
    with self.app.db.tx() as c:
      with self.assertRaises(sqlite3.IntegrityError):
        c.execute(
          "INSERT INTO widget_collaborators(message_id,principal_id,effect,scope,granted_by,granted_at) "
          "VALUES(?,NULL,'allow','code',?,1)", (mid, self.ctrl.pid),
        )
    # API rejects 'code' grant for Guest (422).
    err = self.api(self.con, 'PUT', path + '/collaborators', {
      'collaborators': [{'principal_id': self.g.pid, 'effect': 'allow', 'scope': 'code'}],
    }, 422)
    self.assertEqual(err['error'], 'guest_code_edit_forbidden')

    # Consul grants reg 'code' scope.
    self.api(self.con, 'PUT', path + '/collaborators', {
      'collaborators': [{'principal_id': self.reg.pid, 'effect': 'allow', 'scope': 'code'}],
    })
    st_reg = self.api(self.reg, 'GET', path)
    self.assertTrue(st_reg['can_edit_state'])
    self.assertTrue(st_reg['can_edit_code'])

    # Issue active bot and submit a pending action claimed by bot.
    issued = self.issue_bot(mid, label='SwapBot')
    bot = Client(self.base, origin=None)
    bot.token = issued['token']
    act = self.api(self.o, 'POST', path + '/actions', {
      'expected_rev': 1, 'action': 'poke', 'client_action_id': 'c1', 'payload': {},
    }, 202)
    self.api(bot, 'POST', f'{path}/actions/claim?wait=0', {})

    # Identical-byte swap preserves bot & author & does NOT wake controller.
    before_msgs = self.app.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (self.cid,))[0]
    self.api(self.reg, 'PATCH', path, {'expected_rev': 1, 'html': '<b>orig</b>', 'title': 'SameBytes'})
    self.assertEqual(self.api(self.o, 'GET', path)['bot']['status'], 'active')
    self.assertEqual(self.app.db.one('SELECT author_principal_id FROM widget_states WHERE message_id=?', (mid,))[0], self.ctrl.pid)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (self.cid,))[0], before_msgs)

    # Non-identical internal swap updates author_principal_id, last_edited_by, revokes bot (bundle_swapped), rejects claimed action, wakes controller.
    upd = self.api(self.reg, 'PATCH', path, {'expected_rev': 2, 'html': '<b>new-internal</b>'})
    self.assertEqual(upd['author_principal_id'], self.reg.pid)
    self.assertEqual(upd['last_edited_by']['id'], self.reg.pid)
    self.assertIn(act['action']['id'], upd['rejected_actions'])
    self.assertEqual(bot.call('GET', f'/api/v1/{path}')[0], 401)
    bot_row = self.app.db.one(
      'SELECT revoked_reason FROM widget_bot_tokens WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,),
    )
    self.assertEqual(bot_row[0], 'bundle_swapped')
    self.assertGreater(self.app.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (self.cid,))[0], before_msgs)

  def test_edit_lease_takeover_guest_mask_bot_block_and_controller_bypass(self):
    mid = self.publish(mode='live', html='<b>lease-v1</b>')
    path = f'messages/{mid}/widget'

    # Bots cannot hold edit leases.
    issued = self.issue_bot(mid)
    bot = Client(self.base, origin=None)
    bot.token = issued['token']
    self.assertEqual(bot.call('POST', f'/api/v1/{path}/lease', {'scope': 'state'})[0], 403)
    self.assertEqual(bot.call('DELETE', f'/api/v1/{path}/lease')[0], 403)

    # Grant Guest 'state' access so we can check lease masking & Guest SSE projection.
    self.api(self.o, 'PUT', path + '/collaborators', {
      'collaborators': [{'principal_id': self.g.pid, 'effect': 'allow', 'scope': 'state'}],
    })
    start_ev = self.app.events.latest_id()
    lease = self.api(self.con, 'POST', path + '/lease', {'scope': 'code'})
    tok = lease['lease_token']
    self.assertEqual(lease['ttl_seconds'], 180)
    self.assertNotIn('lease_token', self.api(self.o, 'GET', path)['edit_lease'])

    # Guest sees visible member normally, and masked {'display_name': 'Member'} for revoked/non-visible holder.
    gst = self.api(self.g, 'GET', path)
    self.assertEqual(gst['edit_lease']['holder']['id'], self.con.pid)
    self.app.revoke(self.con.pid)
    gst_masked = self.api(self.g, 'GET', path)
    self.assertEqual(gst_masked['edit_lease']['holder'], {'display_name': 'Member'})
    shell, _ = self._shell_login(self.g.username)
    gp = self.app.guest_shell_bearer(shell.token, TRUSTED_HOME, '127.0.0.1')
    stream = GuestStream(self.app, gp, shell.token, True, auth_mode='shell_bearer')
    with self.app.db.read():
      stream.prime(self.app.events.session_seq)
    _, frames = stream.process(self.app.events.since(start_ev), self.app.events.session_seq)
    lease_frames = [p for _, kind, p in frames if kind == 'widget_lease']
    self.assertTrue(lease_frames)
    self.assertEqual(lease_frames[-1]['holder'], {'display_name': 'Member'})

    # Lease locks editor fields for non-holders, never live public/actions (bot_managed still governs public writes).
    self.assertEqual(self.api(self.sen, 'PATCH', path, {'expected_rev': 1, 'title': 'Blocked'}, 409)['error'], 'edit_locked')
    self.assertEqual(self.api(self.sen, 'PATCH', path, {'expected_rev': 1, 'public': {'count': 99}}, 409)['error'], 'bot_managed')
    self.api(self.ctrl, 'DELETE', f'{path}/bot')
    self.api(self.sen, 'PATCH', path, {'expected_rev': 1, 'public': {'count': 99}})

    # Controller agent API hot-swap bypasses the human lease; stale rev fails cleanly with 409 stale_rev, current rev hits 409 edit_locked.
    swap = self.api(self.ctrl, 'PATCH', path, {'expected_rev': 2, 'html': '<b>ctrl-hot</b>'})
    self.assertEqual(swap['rev'], 3)
    self.assertEqual(self.api(self.o, 'PATCH', path, {'expected_rev': 2, 'title': 'Late'}, 409)['error'], 'stale_rev')
    self.assertEqual(self.api(self.o, 'PATCH', path, {'expected_rev': 3, 'title': 'Late'}, 409)['error'], 'edit_locked')

    # Senator takes over lease -> audited in widget_lifecycle_audit & releases cleanly.
    to = self.api(self.sen, 'POST', path + '/lease', {'scope': 'code', 'takeover': True})
    self.assertTrue(to['taken_over'])
    self.assertEqual(self.api(self.o, 'PATCH', path, {'expected_rev': 3, 'title': 'Displaced'}, 409)['error'], 'edit_locked')
    aud = self.api(self.o, 'GET', path + '/audit')
    self.assertTrue(any(e['event_kind'] == 'lease_takeover' for e in aud['lifecycle_events']))

    # Save releases matching lease token; expired lease treated as free on read.
    saved = self.api(self.sen, 'PATCH', path, {'expected_rev': 3, 'lease_token': to['lease_token'], 'title': 'Winner'})
    self.assertEqual(saved['rev'], 4)
    self.assertIsNone(self.api(self.o, 'GET', path)['edit_lease'])

    l2 = self.api(self.o, 'POST', path + '/lease', {'scope': 'state'})
    self.clock.advance(181)
    self.assertIsNone(self.api(self.o, 'GET', path)['edit_lease'])
    self.assertEqual(self.api(self.sen, 'PATCH', path, {'expected_rev': 4, 'title': 'AfterExpiry'})['rev'], 5)
    self.assertFalse(self.api(self.o, 'DELETE', path + '/lease', {'lease_token': l2['lease_token']})['released'])

  def test_reopen_clean_slate_and_policy_refusals(self):
    mid = self.publish(mode='live', html='<b>reopen-me</b>')
    path = f'messages/{mid}/widget'
    issued = self.issue_bot(mid)
    bot = Client(self.base, origin=None)
    bot.token = issued['token']
    act = self.api(self.o, 'POST', path + '/actions', {
      'expected_rev': 1, 'action': 'go', 'client_action_id': 'r1', 'payload': {},
    }, 202)
    self.api(bot, 'PATCH', path, {'expected_rev': 1, 'checkpoint': {'k': 1}})
    self.api(self.ctrl, 'PATCH', path, {'expected_rev': 2, 'ended': True})
    self.assertEqual(tuple(self.app.db.one('SELECT ended_reason, ended_by_principal_id FROM widget_states WHERE message_id=?', (mid,))), ('controller', self.ctrl.pid))

    # Collaborators and Guests cannot reopen; default editors can.
    self.api(self.reg, 'POST', path + '/reopen', {'expected_rev': 3}, 403)
    self.api(self.g, 'POST', path + '/reopen', {'expected_rev': 3}, 403)
    self.assertTrue(self.api(self.sen, 'GET', path)['can_reopen'])

    start_ev = self.app.events.latest_id()
    before_msgs = self.app.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (self.cid,))[0]
    ro = self.api(self.sen, 'POST', path + '/reopen', {'expected_rev': 3})
    self.assertFalse(ro['ended'])
    self.assertTrue(ro['reopened'])
    self.assertEqual(ro['rev'], 4)
    self.assertIsNone(self.app.db.one('SELECT ended_reason, ended_by_principal_id FROM widget_states WHERE message_id=?', (mid,))[0])
    # Public state kept by default; deleted private/checkpoint/revoked bot/rejected action stay gone; controller woken.
    self.assertEqual(self.api(self.o, 'GET', path)['public'], {'count': 1})
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_private_states WHERE message_id=?', (mid,))[0], 0)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_bot_checkpoints WHERE widget_message_id=?', (mid,))[0], 0)
    self.assertEqual(bot.call('GET', f'/api/v1/{path}')[0], 401)
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (act['action']['id'],))[0], 'rejected')
    self.assertGreater(self.app.db.one('SELECT COUNT(*) FROM messages WHERE conversation_id=?', (self.cid,))[0], before_msgs)
    evs = [e for e in self.app.events.since(start_ev) if e['type'] == 'widget' and e['payload'].get('message_id') == mid]
    self.assertTrue(evs[-1]['payload'].get('reopened'))

    # reset_public: true clears public state.
    self.api(self.ctrl, 'PATCH', path, {'expected_rev': 4, 'ended': True})
    self.api(self.o, 'POST', path + '/reopen', {'expected_rev': 5, 'reset_public': True})
    self.assertEqual(self.api(self.o, 'GET', path)['public'], {})

    # Archived chat denies reopen (409).
    self.api(self.ctrl, 'PATCH', path, {'expected_rev': 6, 'ended': True})
    self.api(self.o, 'PATCH', f'projects/{self.pid}', {'status': 'archived'})
    try:
      self.assertFalse(self.api(self.o, 'GET', path)['can_reopen'])
      self.assertEqual(self.api(self.o, 'POST', path + '/reopen', {'expected_rev': 7}, 409)['error'], 'conversation_archived')
    finally:
      self.api(self.o, 'PATCH', f'projects/{self.pid}', {'status': 'active'})

    # Guest-originated widgets: legacy ended_reason IS NULL permanently refused; revoked/limit refused.
    self.checkin_guest_cap(self.ctrl)
    gmid = self.publish(sender=self.g, mode='live', controller_principal_id=self.ctrl.pid)
    gpath = f'messages/{gmid}/widget'
    self.api(self.ctrl, 'PATCH', gpath, {'expected_rev': 1, 'ended': True})
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET ended_reason=NULL, ended_by_principal_id=NULL WHERE message_id=?', (gmid,))
    self.assertFalse(self.api(self.o, 'GET', gpath)['can_reopen'])
    self.assertEqual(self.api(self.o, 'POST', gpath + '/reopen', {'expected_rev': 2}, 409)['error'], 'legacy_guest_widget_permanent')

    g2 = self.publish(sender=self.g, mode='live', controller_principal_id=self.ctrl.pid)
    g2path = f'messages/{g2}/widget'
    self.api(self.o, 'PATCH', self.admin, {'can_create_live_widget': False})
    self.assertEqual(self.api(self.o, 'POST', g2path + '/reopen', {'expected_rev': 2}, 409)['error'], 'guest_live_widget_disabled')
    self.api(self.o, 'PATCH', self.admin, {'can_create_live_widget': True})
    # Open 3 guest live widgets to trigger guest_live_widget_limit on reopen.
    for _ in range(3):
      self.publish(sender=self.g, mode='live', controller_principal_id=self.ctrl.pid)
    self.assertEqual(self.api(self.o, 'POST', g2path + '/reopen', {'expected_rev': 2}, 409)['error'], 'guest_live_widget_limit')

  def test_migration_roundtrip_downgrade_v60_and_backup(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    mid = self.publish(mode='live')
    path = f'messages/{mid}/widget'
    self.api(self.con, 'PUT', path + '/collaborators', {
      'collaborators': [{'principal_id': self.reg.pid, 'effect': 'allow', 'scope': 'code'}],
    })
    self.api(self.sen, 'POST', path + '/lease', {'scope': 'code'})
    self.api(self.con, 'POST', path + '/lease', {'scope': 'code', 'takeover': True})
    self.api(self.ctrl, 'PATCH', path, {'expected_rev': 1, 'ended': True})

    script = load_script('downgrade_v60')
    with tempfile.TemporaryDirectory() as tmp:
      snap, copy, export = (Path(tmp) / n for n in ('snap.sqlite', 'restored/copy.sqlite', 'v61_export.json'))
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertGreaterEqual(counts['widget_lifecycle_audit'], 2)
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)

      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy), '--yes', '--force', '--export', str(copy) + '.history']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(copy), '--yes']), 0)
      # Dry-run succeeds without creating export; non-empty --yes without --force/--export fails.
      self.assertEqual(script.main([str(copy), '--dry-run']), 0)
      self.assertEqual(script.main([str(copy), '--yes']), 2)
      self.assertFalse(export.exists())

      # Existing file or symlink export rejected.
      existing = Path(tmp) / 'exists.json'
      existing.write_text('keep')
      self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(existing)]), 2)

      # Full v61 -> v60 downgrade with private 0600 JSON export.
      self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(export)]), 0)
      self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      exported = json.loads(export.read_text())
      self.assertGreaterEqual(len(exported['widget_lifecycle_audit']), 2)
      self.assertEqual(len(exported['code_collaborators']), 1)

      with closing(sqlite3.connect(copy)) as raw:
        raw.execute('PRAGMA temp_store=MEMORY')
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 60)
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])

      # Re-upgrade v60 -> v62 cleanly (legacy rows default to scope='state').
      with closing(Database(copy)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(upgraded.one('SELECT scope FROM widget_collaborators WHERE principal_id=?', (self.reg.pid,))[0], 'state')

      # v60 fixture roundtrip: v60 -> v62 -> v61 -> v60 -> v62.
      rt = Path(tmp) / 'rt.sqlite'
      with closing(Database(rt)):
        pass
      as_v60(rt)
      with closing(Database(rt)) as db1:
        self.assertEqual(db1._version(), 80)
      self.assertEqual(load_script('downgrade_v79').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(rt), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(rt), '--yes']), 0)
      self.assertEqual(script.main([str(rt), '--yes']), 0)
      with closing(Database(rt)) as db2:
        self.assertEqual(db2._version(), 80)
        self.assertEqual(db2.all('PRAGMA foreign_key_check'), [])
