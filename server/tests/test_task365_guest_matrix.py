"""Task #365: Guest capability matrix, per-agent wakeup, explicit live widget creation & dual trust boundary."""

from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import sys
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
REPO = ROOT.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from schema_fixtures import as_v49  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_agent_permission import _drain_claims  # noqa: E402
from test_guest_federation_b1 import (  # noqa: E402
  TRUSTED_HOME, UNTRUSTED_ORIGIN, _GuestFederationBase, _read_sse_until,
)
import test_mcp as _tm  # noqa: E402
from test_mcp_events import EVENT, FakeHook, MENTION, SECRET  # noqa: E402
from test_server import Client, PASSWORD, ServerCase, tmpdir  # noqa: E402
from lyra_server import backup, security  # noqa: E402
from lyra_server.db import SCHEMA_VERSION, Database  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.registry import clean_capabilities  # noqa: E402


SAMPLE_HOME = PurePosixPath('/', 'home', 'maskfixture')


def _load_legatus_delivery_tier():
  policy_path = REPO / 'connectors' / 'legatus' / 'scripts' / 'legatuslib' / 'policy.py'
  spec = importlib.util.spec_from_file_location('legatus_policy_test365', str(policy_path))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod.delivery_tier


def _snapshot_db(app, path):
  with app.db.lock, closing(sqlite3.connect(str(path))) as dst:
    app.db.conn.backup(dst)


def _signup_grants(case, owner, username, **grants):
  code = case.api(owner, 'POST', 'admin/guests/invites', {'label': username, **grants})['code']
  client = Client(case.base)
  user = case.api(client, 'POST', 'auth/guest/signup', {
    'code': code, 'username': username, 'password': PASSWORD,
  })['user']
  client.pid = user['principal_id']
  client.username = username
  case._trust(owner, client, TRUSTED_HOME)
  return client


class Task365SchemaUpgradeTests(ServerCase):
  def test_v49_to_v50_parity_legacy_direct_and_widget_backfill(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('guest_project_agents', backup.TABLES)
    self.assertIn('guest_task_agents', backup.TABLES)

    o = self.owner()
    ctrl = self.agent(o, 'migctrl')
    self.checkin(ctrl, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    proj = self.api(o, 'POST', 'projects', {'name': 'Migr365', 'member_ids': [ctrl.pid]})['project']
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks",
                    {'title': 'StandaloneLegacy', 'assignee_ids': [ctrl.pid]})['task']
    code = self.api(o, 'POST', 'admin/guests/invites', {
      'label': 'LegacyTaskGuest', 'task_ids': [task['id']], 'can_message_agents': True,
    })['code']
    g = Client(self.base)
    u = self.api(g, 'POST', 'auth/guest/signup', {'code': code, 'username': 'legacymig', 'password': PASSWORD})['user']
    g.pid = u['principal_id']

    # Owner creates a live widget with upload_id so bound_message_id backfill runs too.
    up = self.api(o, 'POST', f"conversations/{proj['conversation_id']}/widget-bundles", {'html': '<b>v49</b>'}, 201)
    w_msg = self.api(o, 'POST', f"conversations/{proj['conversation_id']}/widgets", {
      'upload_id': up['upload_id'], 'mode': 'live', 'title': 'LegacyW', 'summary': 'Ready',
      'controller_principal_id': ctrl.pid,
    }, 201)['message']
    w_mid = w_msg['id']
    # Inline-created live widget (ctrl sends) to exercise fallback to messages.sender_id when needed.
    c_msg = self.api(ctrl, 'POST', f"conversations/{task['conversation_id']}/widgets", {
      'html': '<b>ctrl</b>', 'mode': 'live', 'title': 'CtrlW', 'summary': 'Go',
    }, 201)['message']
    c_mid = c_msg['id']

    d = Path(tmpdir())
    fresh_path = d / 'fresh.sqlite'
    mig_path = d / 'migrated.sqlite'
    with closing(Database(fresh_path)) as fresh:
      fresh_cols = {
        tbl: [tuple(r) for r in fresh.all(f'PRAGMA table_info({tbl})')]
        for tbl in ('role_policies', 'guest_invites', 'guest_tokens', 'guest_projects',
                    'guest_tasks', 'guest_project_agents', 'guest_task_agents',
                    'widget_states', 'widget_actions')
      }
      self.assertNotIn('can_create_live_widget', {c[1] for c in fresh_cols['role_policies']})

    _snapshot_db(self.app, mig_path)
    as_v49(mig_path)
    with closing(sqlite3.connect(str(mig_path))) as raw:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '49')

    for _ in range(2):
      with closing(Database(mig_path)) as mig:
        self.assertEqual(mig._version(), 80)
        mig_cols = {
          tbl: [tuple(r) for r in mig.all(f'PRAGMA table_info({tbl})')]
          for tbl in fresh_cols
        }
        self.assertEqual(mig_cols, fresh_cols)
        self.assertEqual(mig.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(mig.one('PRAGMA integrity_check')[0], 'ok')

        # Pre-v50 standalone task row migrated as wake='inherit', grant_mode='legacy_direct'.
        gt_row = mig.one('SELECT wake, grant_mode FROM guest_tasks WHERE task_id=?', (task['id'],))
        self.assertEqual(tuple(gt_row), ('inherit', 'legacy_direct'))

        # Provenance backfilled to original uploader / sender.
        ws_owner = mig.one(
          'SELECT original_creator_principal_id, author_principal_id, created_via_token '
          'FROM widget_states WHERE message_id=?', (w_mid,),
        )
        self.assertEqual(tuple(ws_owner), (1, 1, 0))
        ws_ctrl = mig.one(
          'SELECT original_creator_principal_id, author_principal_id, created_via_token '
          'FROM widget_states WHERE message_id=?', (c_mid,),
        )
        self.assertEqual(tuple(ws_ctrl), (ctrl.pid, ctrl.pid, 0))

    # Runtime wakeup semantics: migrated legacy_direct wakes with wake='inherit'; newly created direct fails closed.
    from lyra_server.guests import guest_can_wake
    with closing(Database(mig_path)) as mig:
      self.assertTrue(guest_can_wake(mig.conn, g.pid, task['conversation_id'], ctrl.pid, check_presence=False))
      with mig.tx() as cx:
        cx.execute("UPDATE guest_tasks SET grant_mode='direct' WHERE task_id=?", (task['id'],))
      self.assertFalse(guest_can_wake(mig.conn, g.pid, task['conversation_id'], ctrl.pid, check_presence=False))

class Task365DowngradeV49Tests(ServerCase):
  def test_backup_restore_and_fail_closed_downgrade_v49(self):
    o = self.owner()
    a1, a2 = self.agent(o, 'dg1'), self.agent(o, 'dg2')
    self.checkin(a1, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    self.checkin(a2, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})

    p1 = self.api(o, 'POST', 'projects', {'name': 'DG1', 'member_ids': [a1.pid, a2.pid]})['project']
    p2 = self.api(o, 'POST', 'projects', {'name': 'DG2', 'member_ids': [a1.pid]})['project']
    t_inh = self.api(o, 'POST', f"projects/{p1['id']}/tasks",
                     {'title': 'ChildInh', 'assignee_ids': [a1.pid, a2.pid]})['task']
    t_dir = self.api(o, 'POST', f"projects/{p2['id']}/tasks",
                     {'title': 'DirectClosed', 'assignee_ids': [a1.pid]})['task']

    def make_guest(uname, payload):
      code = self.api(o, 'POST', 'admin/guests/invites', payload)['code']
      cl = Client(self.base)
      u = self.api(cl, 'POST', 'auth/guest/signup', {'code': code, 'username': uname, 'password': PASSWORD})['user']
      cl.pid = u['principal_id']
      return cl

    g_un = make_guest('dg_un', {
      'label': 'Unnarrowed', 'can_message_agents': True,
      'project_grants': [{'project_id': p1['id'], 'wake': 'all'}],
      'task_grants': [{'task_id': t_inh['id'], 'wake': 'inherit', 'grant_mode': 'direct'}],
    })
    g_nar_proj = make_guest('dg_nar_p', {
      'label': 'NarProj', 'can_message_agents': True, 'can_create_live_widget': True,
      'project_grants': [{'project_id': p1['id'], 'wake': 'listed', 'agent_ids': [a1.pid]}],
    })
    g_nar_task = make_guest('dg_nar_t', {
      'label': 'NarTask', 'can_message_agents': True,
      'project_grants': [{'project_id': p1['id'], 'wake': 'all'}],
      'task_grants': [{'task_id': t_inh['id'], 'wake': 'listed', 'agent_ids': [a1.pid],
                       'grant_mode': 'inherit_restriction'}],
    })
    g_dir_closed = make_guest('dg_dir', {
      'label': 'DirClosed', 'can_message_agents': True,
      'task_grants': [{'task_id': t_dir['id'], 'wake': 'inherit', 'grant_mode': 'direct'}],
    })

    # Guest creates an open live widget + pending action + unclaimed controller delivery.
    gw = self.api(g_nar_proj, 'POST', f"conversations/{p1['conversation_id']}/widgets", {
      'html': '<div>Live</div>', 'mode': 'live', 'title': 'GLW', 'summary': 'S',
      'controller_principal_id': a1.pid,
    }, 201)['message']
    self.api(g_nar_proj, 'POST', f"messages/{gw['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'ping', 'client_action_id': 'dg-act-1',
    }, 202)

    d = Path(tmpdir())
    snap = d / 'snap.sqlite'
    restored = d / 'restored.sqlite'
    res_b = backup.backup(self.app.settings.db_path, snap)
    res_r = backup.restore(snap, restored)
    self.assertEqual(res_b['rows'], res_r['rows'])
    self.assertGreaterEqual(res_b['rows']['guest_project_agents'], 1)
    self.assertGreaterEqual(res_b['rows']['guest_task_agents'], 1)
    with closing(Database(restored)) as rdb:
      self.assertEqual(rdb.all('PRAGMA foreign_key_check'), [])
      self.assertEqual(len(rdb.all('SELECT * FROM guest_project_agents')), 1)
      self.assertEqual(len(rdb.all('SELECT * FROM guest_task_agents')), 1)

    copy_db = d / 'copy.sqlite'
    _snapshot_db(self.app, copy_db)
    self.assertEqual(load_script('downgrade_v79').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v78').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v77').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v76').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v75').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v74').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v73').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v72').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v71').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v70').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v69').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v68').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v67').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v66').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v65').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v64').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v63').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v62').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v61').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v60').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v59').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v58').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v57').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v56').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v55').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v54').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v53').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v52').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v51').main([str(copy_db), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v50').main([str(copy_db), '--yes']), 0)
    script = load_script('downgrade_v49')
    export = d / 'v50_export.json'

    # Dry-run leaves DB and export untouched.
    self.assertEqual(script.main([str(copy_db), '--dry-run', '--export', str(export)]), 0)
    self.assertFalse(export.exists())
    with closing(sqlite3.connect(str(copy_db))) as raw:
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '50')

    # Existing export aborts with code 2 and leaves DB untouched.
    export.write_text('keep')
    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 2)
    self.assertEqual(export.read_text(), 'keep')
    export.unlink()

    # Real downgrade to v49.
    self.assertEqual(script.main([str(copy_db), '--export', str(export), '--yes']), 0)
    if os.name != 'nt':
      self.assertEqual(export.stat().st_mode & 0o777, 0o600)
    exp_data = json.loads(export.read_text('utf-8'))
    self.assertEqual(exp_data['schema_version'], 50)
    self.assertIn('guest_project_agents', exp_data['tables'])
    self.assertIn('guest_task_agents', exp_data['tables'])

    # Second downgrade refuses v49 DB.
    self.assertEqual(script.main([str(copy_db), '--export', str(d / 'second.json'), '--yes']), 2)

    with closing(sqlite3.connect(str(copy_db))) as raw:
      raw.row_factory = sqlite3.Row
      self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '49')
      self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
      self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
      tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
      self.assertNotIn('guest_project_agents', tables)
      self.assertNotIn('guest_task_agents', tables)
      self.assertIsNone(raw.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='tr_guest_project_cleanup_task_restrictions'"
      ).fetchone())
      self.assertNotIn('can_create_live_widget', [r[1] for r in raw.execute('PRAGMA table_info(guest_invites)')])

      # Unnarrowed Guest preserved; narrowed & standalone direct fail-closed Guests forced to 0.
      perms = {
        r['guest_id']: r['can_message_agents']
        for r in raw.execute('SELECT guest_id, can_message_agents FROM guest_invites')
      }
      self.assertEqual(perms[g_un.pid], 1)
      self.assertEqual(perms[g_nar_proj.pid], 0)
      self.assertEqual(perms[g_nar_task.pid], 0)
      self.assertEqual(perms[g_dir_closed.pid], 0)

      # Inherited task restriction row was removed rather than stranded.
      self.assertEqual(raw.execute(
        'SELECT COUNT(*) FROM guest_tasks WHERE task_id=? AND invite_id=(SELECT id FROM guest_invites WHERE guest_id=?)',
        (t_inh['id'], g_nar_task.pid),
      ).fetchone()[0], 0)

      # Open Guest live widget ended, pending action rejected, unclaimed creation delivery removed.
      self.assertEqual(raw.execute('SELECT ended FROM widget_states WHERE message_id=?', (gw['id'],)).fetchone()[0], 1)
      self.assertEqual(raw.execute(
        'SELECT status FROM widget_actions WHERE widget_message_id=?', (gw['id'],)
      ).fetchone()[0], 'rejected')
      self.assertEqual(raw.execute('SELECT COUNT(*) FROM message_deliveries WHERE message_id=?', (gw['id'],)).fetchone()[0], 0)

    # Reopening via Database upgrades cleanly back to v50 twice.
    for _ in range(2):
      with closing(Database(copy_db)) as reopened:
        self.assertEqual(reopened._version(), 80)
        self.assertEqual(reopened.one('PRAGMA integrity_check')[0], 'ok')
        self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])


class Task365WakeMatrixTests(_GuestFederationBase):
  serial = 0
  _http = _tm.McpPhase1Tests._http
  _json_req = _tm.McpPhase1Tests._json_req
  _login_owner = _tm.McpPhase1Tests._login_owner
  _dcr_to_token = _tm.McpPhase1Tests._dcr_to_token
  _rpc = _tm.McpPhase1Tests._rpc

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    tag = str(self.serial)
    self.tag = tag
    self.clock.advance(3601)
    self._old_coalesce = self.settings.mcp_events_coalesce_sec
    self.settings.mcp_events_coalesce_sec = 0.0
    self.addCleanup(setattr, self.settings, 'mcp_events_coalesce_sec', self._old_coalesce)
    self.o = self.owner()
    self.a1 = self.agent(self.o, 'wk1_' + tag)
    self.a2 = self.agent(self.o, 'wk2_' + tag)
    self.a3 = self.agent(self.o, 'wk3_' + tag)
    self.checkin(self.a1, capabilities={'guest_widget_actions': True})
    self.checkin(self.a2, capabilities={'guest_widget_actions': True})
    self.checkin(self.a3, capabilities={'guest_widget_actions': True})
    self.p1 = self.api(self.o, 'POST', 'projects', {
      'name': 'MatrixP1_' + tag, 'member_ids': [self.a1.pid, self.a2.pid, self.a3.pid],
      'pm_principal_id': self.a2.pid,
    })['project']
    self.p2 = self.api(self.o, 'POST', 'projects', {
      'name': 'MatrixP2_' + tag, 'member_ids': [self.a1.pid, self.a2.pid],
    })['project']
    self.t1 = self.api(self.o, 'POST', f"projects/{self.p1['id']}/tasks", {
      'title': 'MatrixT1_' + tag, 'assignee_ids': [self.a1.pid, self.a2.pid, self.a3.pid],
      'leader_principal_id': self.a2.pid,
    })['task']
    self.t2 = self.api(self.o, 'POST', f"projects/{self.p1['id']}/tasks", {
      'title': 'MatrixT2_' + tag, 'assignee_ids': [self.a1.pid, self.a2.pid],
    })['task']
    self.t3_standalone = self.api(self.o, 'POST', f"projects/{self.p2['id']}/tasks", {
      'title': 'MatrixT3_' + tag, 'assignee_ids': [self.a1.pid],
    })['task']

  def _new_mcp_seat(self, handle, display_name):
    old_pub, old_cs = self.settings.public_url, self.settings.cookie_secure
    self.settings.public_url = _tm.PUBLIC_URL
    self.settings.cookie_secure = '0'
    try:
      jar, _ = self._login_owner(self.base, self.settings)
      _cid, tok, seat = self._dcr_to_token(
        self.base, self.app, self.settings, owner_jar=jar,
        display_name=display_name, handle=handle, client_name=f'c_{handle}', state=f's_{handle}',
      )
      return tok['access_token'], seat
    finally:
      self.settings.public_url = old_pub
      self.settings.cookie_secure = old_cs

  def _ack_drain(self, agent_client):
    items = []
    while True:
      res = agent_client.call('POST', '/api/v1/deliveries/claim?wait=0', {})[1]
      if not res or not res.get('message'):
        return items
      self.api(agent_client, 'POST', f"deliveries/{res['lease_id']}/delivered")
      items.append(res)

  def _deliveries(self, mid):
    return self.app.db.all('SELECT recipient_id, state FROM message_deliveries WHERE message_id=? ORDER BY id', (mid,))

  def test_wake_intersection_restrictions_set_diff_and_cascade(self):
    # listed with empty agent_ids wakes nobody, even when can_message_agents=True.
    g = _signup_grants(self, self.o, 'matrixg_' + self.tag, can_message_agents=True, project_grants=[
      {'project_id': self.p1['id'], 'wake': 'listed', 'agent_ids': []},
      {'project_id': self.p2['id'], 'wake': 'none'},
    ], task_grants=[
      {'task_id': self.t1['id'], 'wake': 'listed', 'agent_ids': [self.a1.pid], 'grant_mode': 'inherit_restriction'},
      {'task_id': self.t3_standalone['id'], 'wake': 'inherit', 'grant_mode': 'direct'},
    ])
    convs = {c['id']: c for c in self.api(g, 'GET', 'conversations')['conversations']}
    self.assertIsNone(convs[self.p1['conversation_id']]['default_lead'])
    self.assertIsNone(convs[self.t1['conversation_id']]['default_lead'])
    m0 = self.api(g, 'POST', f"conversations/{self.p1['conversation_id']}/messages",
                  {'body': f'@{self.a1.handle} @{self.a2.handle}'})['message']
    self.assertEqual(self._deliveries(m0['id']), [])
    # Standalone task with wake='inherit' and grant_mode='direct' fails closed.
    m_st = self.api(g, 'POST', f"conversations/{self.t3_standalone['conversation_id']}/messages",
                    {'body': f'@{self.a1.handle}'})['message']
    self.assertEqual(self._deliveries(m_st['id']), [])

    # Intersect project (listed: [a1, a2]) ∩ task t1 (listed: [a2, a3]) -> ONLY a2!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_grants': [
        {'project_id': self.p1['id'], 'wake': 'listed', 'agent_ids': [self.a1.pid, self.a2.pid]},
        {'project_id': self.p2['id'], 'wake': 'none'},
      ],
      'task_grants': [
        {'task_id': self.t1['id'], 'wake': 'listed', 'agent_ids': [self.a2.pid, self.a3.pid],
         'grant_mode': 'inherit_restriction'},
        {'task_id': self.t2['id'], 'wake': 'all', 'grant_mode': 'direct'},
        {'task_id': self.t3_standalone['id'], 'wake': 'inherit', 'grant_mode': 'direct'},
      ],
    })
    convs = {c['id']: c for c in self.api(g, 'GET', 'conversations')['conversations']}
    self.assertEqual(convs[self.p1['conversation_id']]['default_lead']['id'], self.a2.pid)
    self.assertEqual(convs[self.t1['conversation_id']]['default_lead']['id'], self.a2.pid)
    # In t1, only a2 is in (project [a1,a2] ∩ task [a2,a3]).
    mt1 = self.api(g, 'POST', f"conversations/{self.t1['conversation_id']}/messages",
                   {'body': f'@{self.a1.handle} @{self.a2.handle} @{self.a3.handle}'})['message']
    self.assertEqual([r['recipient_id'] for r in self._deliveries(mt1['id'])], [self.a2.pid])
    # In p1, both a1 and a2 wake; a3 does not.
    mp1 = self.api(g, 'POST', f"conversations/{self.p1['conversation_id']}/messages",
                   {'body': f'@{self.a1.handle} @{self.a2.handle} @{self.a3.handle}'})['message']
    self.assertEqual({r['recipient_id'] for r in self._deliveries(mp1['id'])}, {self.a1.pid, self.a2.pid})

    # inherit_restriction does not inflate legacy task_ids / task_count, and invalid grant_mode fails closed.
    detail = self.api(self.o, 'GET', f'admin/guests/{g.pid}')
    self.assertEqual(detail['task_ids'], [self.t2['id'], self.t3_standalone['id']])
    page = self.api(self.o, 'GET', 'admin/guests?page=1&limit=20')
    g_page = next(r for r in page['guests'] if r['guest_id'] == g.pid)
    self.assertEqual(g_page['task_count'], 2)
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'task_grants': [{'task_id': self.t1['id'], 'grant_mode': 'inherit_restriction', 'wake': 'all'}],
      'project_grants': [],
    }, 422)

    # Transactional set-diff: legacy project_ids / task_ids edit preserves existing project & task wake + agent_ids!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_ids': [self.p1['id'], self.p2['id']],
    })
    after_diff = self.api(self.o, 'GET', f'admin/guests/{g.pid}')
    pg_by_id = {x['project_id']: x for x in after_diff['project_grants']}
    self.assertEqual(pg_by_id[self.p1['id']]['wake'], 'listed')
    self.assertEqual(sorted(pg_by_id[self.p1['id']]['agent_ids']), sorted([self.a1.pid, self.a2.pid]))
    self.assertEqual(pg_by_id[self.p2['id']]['wake'], 'none')

    # Removing parent project p1 auto-deletes inherit_restriction t1 (+ guest_task_agents), while keeping direct t2!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_ids': [self.p2['id']],
    })
    self.assertIsNone(self.app.db.one('SELECT 1 FROM guest_tasks WHERE task_id=?', (self.t1['id'],)))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM guest_task_agents WHERE task_id=?', (self.t1['id'],))[0], 0)
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM guest_tasks WHERE task_id=?', (self.t2['id'],)))
    self.api(g, 'GET', f"conversations/{self.t1['conversation_id']}/messages", expected=404)
    self.api(g, 'GET', f"conversations/{self.t2['conversation_id']}/messages", expected=200)
    # Invalid agent_ids rollback completely.
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_grants': [{'project_id': self.p2['id'], 'wake': 'all', 'agent_ids': [self.a1.pid]}],
    }, 422)
    pg_after_err = {x['project_id']: x for x in self.api(self.o, 'GET', f'admin/guests/{g.pid}')['project_grants']}
    self.assertEqual(pg_after_err[self.p2['id']]['wake'], 'none')

  def test_uniform_enforcement_mcp_events_recheck_and_targeted_cancellation(self):
    hook = FakeHook()
    self.app._mcp_events_post = hook
    tok_dm, mcp_dm_seat = self._new_mcp_seat('mcpdm_' + self.tag, 'McpDm ' + self.tag)
    tok_m, mcp_m_seat = self._new_mcp_seat('mcpmen_' + self.tag, 'McpMention ' + self.tag)
    self.api(self.o, 'PATCH', f"projects/{self.p1['id']}", {
      'member_ids': [self.a1.pid, self.a2.pid, self.a3.pid, mcp_dm_seat['id'], mcp_m_seat['id']],
    })
    for tok, ev_name in ((tok_dm, EVENT), (tok_m, MENTION)):
      st, _h, res = self._rpc(self.base, tok, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'events/subscribe',
        'params': {'name': ev_name,
                   'arguments': {'conversation_id': self.p1['conversation_id']},
                   'delivery': {'mode': 'webhook', 'url': 'https://hooks.example.test/cb', 'secret': SECRET},
                   'cursor': None},
      })
      self.assertEqual(st, 200, res)

    g = _signup_grants(self, self.o, 'matrixenf_' + self.tag, can_message_agents=True, project_grants=[
      {'project_id': self.p1['id'], 'wake': 'listed',
       'agent_ids': [self.a1.pid, self.a2.pid, mcp_dm_seat['id'], mcp_m_seat['id']]},
    ])
    shell, _ = self._shell_login(g.username)
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'api_ceiling': 'read_post'})
    bearer = Client(self.base, origin=None)
    bearer.token = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']

    pcid = self.p1['conversation_id']
    seed = self.api(self.o, 'POST', f'conversations/{pcid}/messages', {'body': 'Seed for comments'})['message']
    for ag in (self.a1, self.a2, self.a3):
      self._ack_drain(ag)

    # Widget controlled by a1, a2 and a3 (Owner created) -> Guest can act on a1 & a2, NOT a3!
    w_a1 = self.api(self.o, 'POST', f'conversations/{pcid}/widgets', {
      'html': '<b>A1</b>', 'mode': 'live', 'title': 'WA1', 'summary': 's', 'controller_principal_id': self.a1.pid,
    }, 201)['message']
    w_a2 = self.api(self.o, 'POST', f'conversations/{pcid}/widgets', {
      'html': '<b>A2</b>', 'mode': 'live', 'title': 'WA2', 'summary': 's', 'controller_principal_id': self.a2.pid,
    }, 201)['message']
    w_a3 = self.api(self.o, 'POST', f'conversations/{pcid}/widgets', {
      'html': '<b>A3</b>', 'mode': 'live', 'title': 'WA3', 'summary': 's', 'controller_principal_id': self.a3.pid,
    }, 201)['message']
    for ag in (self.a1, self.a2, self.a3):
      self._ack_drain(ag)
    with self.app.db.tx() as cx:
      cx.execute('DELETE FROM mcp_event_outbox')

    self.assertEqual(self.api(shell, 'POST', f"messages/{w_a3['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'go', 'client_action_id': 'no-a3',
    }, 403)['error'], 'guest_agent_disabled')
    act_a1 = self.api(shell, 'POST', f"messages/{w_a1['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'go', 'client_action_id': 'ok-a1',
    }, 202)['action']
    act_a2 = self.api(shell, 'POST', f"messages/{w_a2['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'go', 'client_action_id': 'ok-a2',
    }, 202)['action']

    # REST + Guest MCP + Comment create/post with allowed & disallowed targets (max 2 agent mentions/msg for Guests)
    m_shell = self.api(shell, 'POST', f'conversations/{pcid}/messages', {
      'body': f'@{self.a1.handle} @{self.a2.handle} via shell',
    })['message']
    self.assertEqual({r['recipient_id'] for r in self._deliveries(m_shell['id'])}, {self.a1.pid, self.a2.pid})
    m_ment = self.api(shell, 'POST', f'conversations/{pcid}/messages', {
      'body': f'@{self.a3.handle} @mcpmen_{self.tag} mention ping',
    })['message']
    self.assertEqual([r['recipient_id'] for r in self._deliveries(m_ment['id'])], [mcp_m_seat['id']])

    st_mcp, mcp_res = bearer.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
      'params': {'name': 'send_message', 'arguments': {
        'conversation_id': pcid, 'body': f'@{self.a1.handle} @{self.a3.handle} via mcp',
      }},
    })
    self.assertEqual(st_mcp, 200, mcp_res)
    m_mcp = mcp_res['result']['structuredContent']['message']
    self.assertEqual([r['recipient_id'] for r in self._deliveries(m_mcp['id'])], [self.a1.pid])
    self.clock.advance(61)
    for ag in (self.a1, self.a2, self.a3):
      self.checkin(ag, capabilities={'guest_widget_actions': True})

    # Comment create & post: disallowed @a3 mention wakes nobody; allowed target_principal_id wakes a2;
    # subsequent disallowed target_principal_id=a3 is ignored while preserved default_target a2 wakes!
    c_disallowed = self.api(shell, 'POST', f"messages/{seed['id']}/comments", {
      'quote_text': 'Seed', 'body': f'@{self.a3.handle} disallowed ping',
    })
    self.assertEqual(self._deliveries(c_disallowed['message']['id']), [])
    c1 = self.api(shell, 'POST', f"messages/{seed['id']}/comments", {
      'quote_text': 'Seed', 'body': 'allowed target override', 'target_principal_id': self.a2.pid,
    })
    tid = c1['thread']['id']
    self.assertEqual([r['recipient_id'] for r in self._deliveries(c1['message']['id'])], [self.a2.pid])
    c2 = self.api(shell, 'POST', f'comments/{tid}/messages', {
      'body': 'followup', 'target_principal_id': self.a3.pid,
    })
    self.assertEqual([r['recipient_id'] for r in self._deliveries(c2['message']['id'])], [self.a2.pid])

    # Both MCP subscriptions (dm.received & mention.received) have outbox rows queued.
    outbox_before = self.app.db.all(
      'SELECT o.id, o.subscription_id, o.state, s.event_name '
      'FROM mcp_event_outbox o JOIN mcp_event_subscriptions s ON s.id=o.subscription_id '
      "WHERE o.state='pending'"
    )
    self.assertEqual({r['event_name'] for r in outbox_before}, {EVENT, MENTION})
    claimed_outbox = self.app.mcp_events_claim(limit=1)
    self.assertTrue(claimed_outbox)

    # Now narrow wake list from [a1, a2, mcp_dm, mcp_m] to [a1] ONLY!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_grants': [{'project_id': self.p1['id'], 'wake': 'listed', 'agent_ids': [self.a1.pid]}],
    })

    # Targeted cancellation: a1's unclaimed deliveries remain waiting; a2's are cancelled!
    self.assertEqual([(r['recipient_id'], r['state']) for r in self._deliveries(m_shell['id'])],
                     [(self.a1.pid, 'waiting')])
    self.assertEqual(self._deliveries(c1['message']['id']), [])
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (act_a1['id'],))[0], 'pending')
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (act_a2['id'],))[0], 'rejected')

    # a1 still claims its preserved unclaimed deliveries & action cleanly.
    a1_claimed = {c['message']['id'] for c in self._ack_drain(self.a1)}
    self.assertIn(m_shell['id'], a1_claimed)
    self.assertIn(m_mcp['id'], a1_claimed)
    self.assertIn(act_a1['action_message_id'], a1_claimed)
    self.assertEqual(self._ack_drain(self.a2), [])

    # Re-evaluate claimed & pending mcp_events after wake narrowing: both dm.received and mention.received drop cleanly!
    while True:
      batch = claimed_outbox or self.app.mcp_events_claim(limit=20)
      claimed_outbox = []
      if not batch:
        break
      for cl in batch:
        self.app.mcp_events_process(cl)
    self.assertEqual(hook.events(), [])
    rem_pending = self.app.db.one("SELECT COUNT(*) FROM mcp_event_outbox WHERE state='pending'")[0]
    self.assertEqual(rem_pending, 0)
    self.assertEqual(
      {r['last_error'] for r in self.app.db.all('SELECT last_error FROM mcp_event_outbox')},
      {'guest_agent_disabled'},
    )

    # New sends after narrowing never enqueue MCP outbox rows or deliveries for disallowed seats.
    before_ev_id = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM mcp_event_outbox')[0]
    m_after = self.api(shell, 'POST', f'conversations/{pcid}/messages', {
      'body': f'@{self.a2.handle} @mcpmen_{self.tag} after narrowing',
    })['message']
    self.assertEqual(self._deliveries(m_after['id']), [])
    after_ev_id = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM mcp_event_outbox')[0]
    self.assertEqual(after_ev_id, before_ev_id)


class Task365GuestLiveWidgetsAndTrustTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    tag = str(self.serial)
    self.tag = tag
    self.clock.advance(3601)
    self.delivery_tier = _load_legatus_delivery_tier()
    self.o = self.owner()
    self.ctrl = self.agent(self.o, 'gwctrl_' + tag)
    self.ctrl2 = self.agent(self.o, 'gwctrl2_' + tag)
    self.no_wa = self.agent(self.o, 'gwnowa_' + tag)
    self.off = self.agent(self.o, 'gwoff_' + tag, checkin=False)
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    self.checkin(self.ctrl2, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    self.checkin(self.no_wa, capabilities={'guest_widget_actions': False})
    self.p1 = self.api(self.o, 'POST', 'projects', {
      'name': 'LiveW1_' + tag,
      'member_ids': [self.ctrl.pid, self.ctrl2.pid, self.no_wa.pid, self.off.pid],
    })['project']
    self.p2 = self.api(self.o, 'POST', 'projects', {
      'name': 'LiveW2_' + tag, 'member_ids': [self.ctrl.pid],
    })['project']
    self.cid = self.p1['conversation_id']
    self.cid2 = self.p2['conversation_id']

  def _bearer(self, g):
    b = Client(self.base, origin=None)
    b.token = self.api(g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    return b

  def test_per_guest_and_token_toggles_rotation_revocation_and_shell_parity(self):
    inv = self.api(self.o, 'POST', 'admin/guests/invites', {
      'label': 'DefaultOff', 'project_ids': [self.p1['id']],
    })
    self.assertFalse(inv['can_create_live_widget'])
    g = Client(self.base)
    su = self.api(g, 'POST', 'auth/guest/signup', {
      'code': inv['code'], 'username': 'toklive', 'password': PASSWORD,
    })['user']
    g.pid = su['principal_id']
    g.username = 'toklive'
    self._trust(self.o, g, TRUSTED_HOME)

    # All endpoints default False for live widget creation.
    self.assertFalse(self.api(g, 'GET', 'board')['viewer']['can_create_live_widget'])
    shell, sh_res = self._shell_login(g.username)
    self.assertFalse(sh_res['user']['can_create_live_widget'])
    self.assertFalse(self.api(shell, 'GET', 'me')['can_create_live_widget'])
    tok_meta = self.api(g, 'GET', 'me/guest-token')
    self.assertEqual((tok_meta['can_create_live_widget'], tok_meta['invite_can_create_live_widget'],
                      tok_meta['effective_can_create_live_widget']), (False, False, False))

    # Guest cannot self-elevate capabilities.
    self.api(g, 'PATCH', 'me/guest-token', {'enabled': True, 'can_create_live_widget': True}, 422)
    b = self._bearer(g)
    self.assertFalse(self.api(b, 'GET', 'me')['can_create_live_widget'])

    # Owner elevates invite live widget + wake permission ONLY -> Shell & browser ON, lyg_ bearer still OFF!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'can_message_agents': True,
      'can_create_live_widget': True,
      'api_ceiling': 'read_post',
    })
    self.assertTrue(self.api(g, 'GET', 'board')['viewer']['can_create_live_widget'])
    self.assertTrue(self.api(shell, 'GET', 'me')['can_create_live_widget'])
    self.assertFalse(self.api(b, 'GET', 'me')['can_create_live_widget'])

    live_spec = {
      'html': '<b>Hi</b>', 'mode': 'live', 'title': 'GL', 'summary': 'Sum',
      'controller_principal_id': self.ctrl.pid,
    }
    self.assertEqual(self.api(b, 'POST', f'conversations/{self.cid}/widgets', live_spec, 403)['error'],
                     'guest_live_widget_disabled')

    # Joined Org CORS preflight + upload + live creation via Shell work when invite flag is ON.
    for path in (f'/api/v1/conversations/{self.cid}/widget-bundles', f'/api/v1/conversations/{self.cid}/widgets'):
      st_ok, h_ok, _ = self._http_raw('OPTIONS', path, {
        'Origin': TRUSTED_HOME, 'Access-Control-Request-Method': 'POST',
      })
      self.assertEqual(st_ok, 204)
      self.assertEqual(dict(h_ok)['Access-Control-Allow-Origin'], TRUSTED_HOME)
      st_bad, _, _ = self._http_raw('OPTIONS', path, {
        'Origin': UNTRUSTED_ORIGIN, 'Access-Control-Request-Method': 'POST',
      })
      self.assertEqual(st_bad, 403)
    up_shell = self.api(shell, 'POST', f'conversations/{self.cid}/widget-bundles', {'html': '<b>ShellLive</b>'}, 201)
    sh_created = self.api(shell, 'POST', f'conversations/{self.cid}/widgets', {
      'upload_id': up_shell['upload_id'], 'mode': 'live', 'title': 'SHL', 'summary': 'Sum',
      'controller_principal_id': self.ctrl.pid,
    }, 201)['message']
    self.assertTrue(sh_created['widget']['is_guest_author'])

    # Enable token_can_create_live_widget -> survives Guest & Owner rotation!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'token_can_create_live_widget': True})
    self.assertTrue(self.api(b, 'GET', 'me')['can_create_live_widget'])
    rot_g = self.api(g, 'POST', 'me/guest-token/rotate', {}, 201)
    self.assertTrue(rot_g['can_create_live_widget'])
    b.token = rot_g['token']
    rot_o = self.api(self.o, 'POST', f'admin/guests/{g.pid}/token/rotate', {}, 201)
    self.assertTrue(rot_o['can_create_live_widget'])
    b.token = rot_o['token']

    # Guest MCP widget_send works, redacts secrets in echoed output, and uses REST/MCP write budget.
    mcp_res = b.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': 'widget_send', 'arguments': {
        'conversation_id': self.cid, 'mode': 'live', 'title': 'MCP Widget',
        'summary': f'Look {SAMPLE_HOME}/priv.txt', 'html': '<b>MCP</b>',
        'controller_principal_id': self.ctrl.pid,
      }},
    })
    self.assertEqual(mcp_res[0], 200, mcp_res[1])
    mc_sc = mcp_res[1]['result']['structuredContent']
    self.assertFalse(mcp_res[1]['result']['isError'], mc_sc)
    self.assertIn(MASK, mc_sc['message']['widget']['summary'])
    self.assertNotIn('maskfixture', json.dumps(mc_sc))

    # Drop ceiling to read_only -> token cannot create, Shell STILL CAN!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'api_ceiling': 'read_only'})
    self.assertFalse(self.api(b, 'GET', 'me')['can_create_live_widget'])
    self.api(b, 'POST', f'conversations/{self.cid}/widgets', live_spec, 403)
    self.api(shell, 'POST', f'conversations/{self.cid}/widgets', {**live_spec, 'title': 'ShellReadOnly'}, 201)

    # Restore read_post then disable invite-level flag -> BOTH token and Shell disabled (`effective=False`).
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'api_ceiling': 'read_post', 'can_create_live_widget': False,
    })
    self.assertFalse(self.api(g, 'GET', 'me/guest-token')['effective_can_create_live_widget'])
    self.api(shell, 'POST', f'conversations/{self.cid}/widgets', live_spec, 403)
    self.api(b, 'POST', f'conversations/{self.cid}/widgets', live_spec, 403)

    # Revoke resets token.can_create_live_widget to 0; ceiling='disabled' rejects enabling token flag (422).
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'can_create_live_widget': True})
    self.api(self.o, 'POST', f'admin/guests/{g.pid}/token/revoke', {})
    self.assertFalse(self.api(g, 'GET', 'me/guest-token')['can_create_live_widget'])
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'api_ceiling': 'disabled', 'token_can_create_live_widget': True,
    }, 422)

  def test_clean_capabilities_and_controller_selection_matrix(self):
    caps = clean_capabilities({
      'guest_turns': False,
      'guest_widget_actions': True,
      'guest_tool_mode': ' none ',
      'compact': 'yes',
      'unknown': True,
    })
    self.assertEqual(caps, {'images': False, 'files': False, 'guest_turns': False,
                            'guest_widget_actions': True, 'guest_tool_mode': 'none'})
    bad_caps = clean_capabilities({
      'guest_widget_actions': 'yes',
      'guest_tool_mode': 'bad mode!',
    })
    self.assertEqual(bad_caps, {'images': False, 'files': False})
    too_long = clean_capabilities({'guest_tool_mode': 'x' * 33})
    self.assertEqual(too_long, {'images': False, 'files': False})

    g1 = _signup_grants(self, self.o, 'ctrlg1', can_message_agents=False, can_create_live_widget=True,
                        project_ids=[self.p1['id']])
    g2 = _signup_grants(self, self.o, 'ctrlg2', can_message_agents=True, can_create_live_widget=True,
                        project_ids=[self.p1['id']])

    # Missing controller -> 422; controller is Guest -> 403 guest_controller_forbidden; non-member -> 422 bad_controller
    self.assertEqual(self.api(g2, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>x</b>', 'mode': 'live', 'title': 'T', 'summary': 'S',
    }, 422)['error'], 'controller_required')
    self.assertEqual(self.api(g2, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>x</b>', 'mode': 'live', 'title': 'T', 'summary': 'S',
      'controller_principal_id': g1.pid,
    }, 403)['error'], 'guest_controller_forbidden')
    other_agent = self.agent(self.o, 'outsider')
    self.assertEqual(self.api(g2, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>x</b>', 'mode': 'live', 'title': 'T', 'summary': 'S',
      'controller_principal_id': other_agent.pid,
    }, 422)['error'], 'bad_controller')

    # Wake denied -> 403 guest_agent_disabled
    self.assertEqual(self.api(g1, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>x</b>', 'mode': 'live', 'title': 'T', 'summary': 'S',
      'controller_principal_id': self.ctrl.pid,
    }, 403)['error'], 'guest_agent_disabled')

    # Offline controller or missing guest_widget_actions -> 409 controller_unavailable
    for bad_ctrl in (self.off.pid, self.no_wa.pid):
      self.assertEqual(self.api(g2, 'POST', f'conversations/{self.cid}/widgets', {
        'html': '<b>x</b>', 'mode': 'live', 'title': 'T', 'summary': 'S',
        'controller_principal_id': bad_ctrl,
      }, 409)['error'], 'controller_unavailable')

    # Valid creation -> controller receives creation delivery turn with Guest badge & coarse audience.
    created = self.api(g2, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>Hello Ctrl</b>', 'mode': 'live', 'title': 'NotifyCtrl', 'summary': 'Please run',
      'controller_principal_id': self.ctrl.pid,
    }, 201)['message']
    self.assertEqual(created['widget']['original_creator_principal_id'], g2.pid)
    self.assertEqual(created['widget']['author_principal_id'], g2.pid)
    self.assertTrue(created['widget']['is_guest_author'])

    claim = self.claim(self.ctrl)
    self.assertEqual(claim['message']['id'], created['id'])
    self.assertEqual(claim['message']['sender']['kind'], 'guest')
    self.assertEqual(claim['message']['sender_badge'], 'Guest')
    self.assertEqual(claim['message']['progress_audience'], 'coarse')
    self.api(self.ctrl, 'POST', f"deliveries/{claim['lease_id']}/delivered")

    # Controller can decline by ending the widget.
    self.api(self.ctrl, 'PATCH', f"messages/{created['id']}/widget", {'expected_rev': 1, 'ended': True})
    self.assertTrue(self.api(g2, 'GET', f"messages/{created['id']}/widget")['ended'])

  def test_dual_trust_boundary_authority_identical_swap_and_private_lock(self):
    g = _signup_grants(self, self.o, 'trustg', can_message_agents=True, can_create_live_widget=True,
                       project_ids=[self.p1['id']])
    shell, _ = self._shell_login(g.username)
    b = self._bearer(g)

    # Hard private_states lock on Guest widget creation.
    self.assertEqual(self.api(g, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>Static</b>', 'mode': 'static', 'title': 'S', 'summary': 'S', 'private_states': {str(g.pid): {}},
    }, 403)['error'], 'guest_private_states_forbidden')
    self.assertEqual(self.api(g, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>Live</b>', 'mode': 'live', 'title': 'L', 'summary': 'S',
      'controller_principal_id': self.ctrl.pid, 'private_states': {},
    }, 403)['error'], 'guest_private_states_forbidden')

    raw_html = '<b>Untrusted Guest HTML</b>'
    gw = self.api(g, 'POST', f'conversations/{self.cid}/widgets', {
      'html': raw_html, 'mode': 'live', 'title': 'TrustW', 'summary': 'Check',
      'controller_principal_id': self.ctrl.pid,
    }, 201)['message']
    wid = gw['id']
    _drain_claims(self.app, self.ctrl)

    # Controller cannot write private_states while author_principal_id is still Guest.
    self.assertEqual(self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 1, 'private_states': {str(self.app.owner_principal()['id']): {'k': 1}},
    }, 403)['error'], 'guest_private_states_forbidden')

    # Check Owner/Guest/Shell state reads have zero private data.

    # Check Owner/Controller/Guest/Shell state reads & bearer conversation card have zero private data.
    for viewer in (self.o, self.ctrl, g, shell):
      st = self.api(viewer, 'GET', f'messages/{wid}/widget')
      self.assertIsNone(st['private'])
    for viewer in (self.o, g, shell, b):
      msgs = self.api(viewer, 'GET', f'conversations/{self.cid}/messages')['messages']
      w_card = next(m for m in msgs if m['id'] == wid)['widget']
      self.assertFalse(w_card['has_private'])
      self.assertEqual(w_card['original_creator_principal_id'], g.pid)
      self.assertEqual(w_card['author_principal_id'], g.pid)
      self.assertTrue(w_card['is_guest_author'])

    # Loss of guest_widget_actions blocks actions even from Owner on Guest-authored widgets!
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': False})
    self.assertEqual(self.api(self.o, 'POST', f'messages/{wid}/widget/actions', {
      'expected_rev': 1, 'action': 'blocked', 'client_action_id': 'no-cap',
    }, 409)['error'], 'controller_unavailable')
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': True, 'guest_tool_mode': 'none'})

    # Owner AND Agent clicks on Guest-authored widget stamp authority='guest' on envelope + widget_action!
    act_owner = self.api(self.o, 'POST', f'messages/{wid}/widget/actions', {
      'expected_rev': 1, 'action': 'approve', 'client_action_id': 'o-1',
    }, 202)['action']
    self.assertEqual(act_owner['authority'], 'guest')
    act_agent = self.api(self.ctrl2, 'POST', f'messages/{wid}/widget/actions', {
      'expected_rev': 1, 'action': 'ping', 'client_action_id': 'a-1',
    }, 202)['action']
    self.assertEqual(act_agent['authority'], 'guest')

    # Queue an Owner normal message right after -> must NOT coalesce with authority='guest' widget action!
    o_norm = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {
      'body': f'@{self.ctrl.handle} normal owner ping',
    })['message']

    c1 = self.claim(self.ctrl)
    m1 = c1['message']
    self.assertEqual(m1['id'], act_owner['action_message_id'])
    self.assertEqual(m1['sender']['kind'], 'owner')
    self.assertEqual(m1['authority'], 'guest')
    self.assertEqual(m1['widget_action']['authority'], 'guest')
    self.assertEqual(m1['progress_audience'], 'coarse')
    self.assertEqual(self.delivery_tier(m1), 'guest')
    # PUT /progress also enforces coarse audience on Guest-authority action messages.
    self.assertEqual(self.api(self.ctrl, 'PUT', f"messages/{m1['id']}/progress", {
      'phase': 'working', 'bullets': [{'state': 'active', 'text': 'Checked'}],
    })['progress_audience'], 'coarse')
    self.api(self.ctrl, 'POST', f"deliveries/{c1['lease_id']}/delivered")

    c2 = self.claim(self.ctrl)
    m2 = c2['message']
    self.assertEqual(m2['id'], act_agent['action_message_id'])
    self.assertEqual(m2['sender']['kind'], 'agent')
    self.assertEqual(m2['authority'], 'guest')
    self.assertEqual(m2['widget_action']['authority'], 'guest')
    self.assertEqual(self.delivery_tier(m2), 'guest')
    self.api(self.ctrl, 'POST', f"deliveries/{c2['lease_id']}/delivered")

    c3 = self.claim(self.ctrl)
    self.assertEqual(c3['message']['id'], o_norm['id'])
    self.assertNotIn('authority', c3['message'])
    self.assertEqual(self.delivery_tier(c3['message']), 'owner')
    self.api(self.ctrl, 'POST', f"deliveries/{c3['lease_id']}/delivered")

    # Withdraw act_owner so Owner can queue pre_swap pending action BEFORE bundle swap!
    self.api(self.o, 'DELETE', f"messages/{wid}/widget/actions/{act_owner['id']}")
    pre_swap = self.api(self.o, 'POST', f'messages/{wid}/widget/actions', {
      'expected_rev': 1, 'action': 'preswap', 'client_action_id': 'pre-swap',
    }, 202)['action']

    # Identical-byte swap via inline html AND upload_id NEVER elevates trust or unlocks private_states!
    self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 1, 'html': raw_html, 'summary': 'SameBytes1',
    })
    self.assertTrue(self.api(self.o, 'GET', f'messages/{wid}/widget')['is_guest_author'])
    self.assertEqual(self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 2, 'private_states': {'1': {'bad': True}},
    }, 403)['error'], 'guest_private_states_forbidden')

    up_same = self.api(self.ctrl, 'POST', f'conversations/{self.cid}/widget-bundles', {'html': raw_html}, 201)
    self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 2, 'upload_id': up_same['upload_id'], 'summary': 'SameBytes2',
    })
    st_same = self.api(self.o, 'GET', f'messages/{wid}/widget')
    self.assertEqual(st_same['author_principal_id'], g.pid)
    self.assertTrue(st_same['is_guest_author'])
    self.assertEqual(self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 3, 'private_states': {'1': {'bad': True}},
    }, 403)['error'], 'guest_private_states_forbidden')

    # Non-identical trusted bundle swap resets author_principal_id to ctrl (keeping original_creator=g.pid) & unlocks!
    owner_pid = self.app.owner_principal()['id']
    patched = self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 3,
      'html': '<b>Trusted Controller HTML</b>',
      'private_states': {str(owner_pid): {'secret': 'ok'}, str(g.pid): {'guest_slot': 7}},
    })
    self.assertEqual(patched['author_principal_id'], self.ctrl.pid)
    self.assertFalse(patched['is_guest_author'])
    st_trusted = self.api(self.o, 'GET', f'messages/{wid}/widget')
    self.assertEqual(st_trusted['original_creator_principal_id'], g.pid)
    self.assertEqual(st_trusted['author_principal_id'], self.ctrl.pid)
    self.assertFalse(st_trusted['is_guest_author'])
    self.assertEqual(st_trusted['private'], {'secret': 'ok'})
    self.assertEqual(self.api(g, 'GET', f'messages/{wid}/widget')['private'], {'guest_slot': 7})

    # Claim and ACK pre-swap Owner action (must preserve 'authority': 'guest' across swap), then submit post-swap!
    c_pre = self.claim(self.ctrl)
    self.assertEqual(c_pre['message']['id'], pre_swap['action_message_id'])
    self.assertEqual(c_pre['message']['authority'], 'guest')
    self.assertEqual(c_pre['message']['widget_action']['authority'], 'guest')
    self.assertEqual(self.delivery_tier(c_pre['message']), 'guest')
    self.api(self.ctrl, 'POST', f"deliveries/{c_pre['lease_id']}/delivered")

    # Post-swap Owner action omits 'authority' completely once controller acknowledges pre_swap & act_agent!
    self.api(self.ctrl, 'PATCH', f'messages/{wid}/widget', {
      'expected_rev': 4, 'ack_actions': [act_agent['id'], pre_swap['id']],
    })
    post_swap = self.api(self.o, 'POST', f'messages/{wid}/widget/actions', {
      'expected_rev': 5, 'action': 'postswap', 'client_action_id': 'post-swap',
    }, 202)['action']
    self.assertNotIn('authority', post_swap)

    c_post = self.claim(self.ctrl)
    self.assertEqual(c_post['message']['id'], post_swap['action_message_id'])
    self.assertNotIn('authority', c_post['message'])
    self.assertNotIn('authority', c_post['message']['widget_action'])
    self.assertEqual(self.delivery_tier(c_post['message']), 'owner')
    self.api(self.ctrl, 'POST', f"deliveries/{c_post['lease_id']}/delivered")

    # Non-guest-created widget also omits 'authority' key on actions.
    cw = self.api(self.ctrl, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>CtrlOwn</b>', 'mode': 'live', 'title': 'CtrlOwn', 'summary': 'ok',
    }, 201)['message']
    c_act = self.api(self.o, 'POST', f"messages/{cw['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'go', 'client_action_id': 'ctrl-own-act',
    }, 202)['action']
    self.assertNotIn('authority', c_act)
    c_claim = self.claim(self.ctrl)
    self.assertEqual(c_claim['message']['id'], c_act['action_message_id'])
    self.assertNotIn('authority', c_claim['message'])
    self.assertNotIn('authority', c_claim['message']['widget_action'])
    self.api(self.ctrl, 'POST', f"deliveries/{c_claim['lease_id']}/delivered")

  def test_rate_caps_and_atomic_revocation_cleanup(self):
    g = _signup_grants(self, self.o, 'capg', can_message_agents=True, can_create_live_widget=True,
                       project_ids=[self.p1['id'], self.p2['id']])
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'api_ceiling': 'read_post', 'token_can_create_live_widget': True,
    })
    shell, _ = self._shell_login(g.username)
    b = self._bearer(g)

    def create_live(client, cid, title, ctrl_id=None, expected=201):
      return self.api(client, 'POST', f'conversations/{cid}/widgets', {
        'html': f'<b>{title}</b>', 'mode': 'live', 'title': title, 'summary': title,
        'controller_principal_id': ctrl_id or self.ctrl.pid,
      }, expected)

    # Cap 1: at most 3 open Guest-created live widgets per Guest per chat.
    w1 = create_live(g, self.cid, 'Cap1')['message']
    w2 = create_live(shell, self.cid, 'Cap2')['message']
    self.clock.advance(65)
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': True})
    self.checkin(self.ctrl2, capabilities={'guest_widget_actions': True})
    w3 = create_live(b, self.cid, 'Cap3')['message']
    self.assertEqual(create_live(g, self.cid, 'Cap4', expected=429)['error'], 'guest_live_widget_limit')
    # Separate chat has its own quota of 3.
    w_chat2 = create_live(g, self.cid2, 'OtherChat')['message']
    # Ending one frees a slot.
    self.api(self.ctrl, 'PATCH', f"messages/{w1['id']}/widget", {'expected_rev': 1, 'ended': True})
    w4 = create_live(b, self.cid, 'Cap4Freed')['message']

    # Cap 2: 30 actions/min per Guest-authored widget across all viewers!
    self.clock.advance(65)
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': True})
    target_w = w4['id']
    # Create 7 human/agent/guest viewers to submit 30 distinct actions without hitting per-viewer 5/10s cap.
    viewers = [self.o, self.ctrl, self.ctrl2]
    for idx in range(5):
      ag = self.agent(self.o, f'actv{idx}')
      self.api(self.o, 'PATCH', f"projects/{self.p1['id']}", {
        'member_ids': [v.pid for v in viewers[1:]] + [self.no_wa.pid, self.off.pid, ag.pid],
      })
      viewers.append(ag)
    total_ok = 0
    for idx in range(30):
      viewer = viewers[idx % len(viewers)]
      r = self.api(viewer, 'POST', f'messages/{target_w}/widget/actions', {
        'expected_rev': 1, 'action': 'tap', 'client_action_id': f'cap-{idx}',
      }, 202)['action']
      # Withdraw immediately so next action by the same viewer is allowed by 1-pending-action lock.
      self.api(viewer, 'DELETE', f"messages/{target_w}/widget/actions/{r['id']}")
      total_ok += 1
    self.assertEqual(total_ok, 30)
    # Advance past 10s per-viewer window (still inside 60s widget window) so 31st triggers 60s widget cap!
    self.clock.advance(11)
    over = self.api(self.o, 'POST', f'messages/{target_w}/widget/actions', {
      'expected_rev': 1, 'action': 'tap', 'client_action_id': 'cap-31',
    }, 429)
    self.assertEqual(over['error'], 'widget_action_rate')
    self.assertEqual(self.o.last_headers['Retry-After'], '60')
    self.clock.advance(61)
    self.checkin(self.ctrl, capabilities={'guest_widget_actions': True})
    self.checkin(self.ctrl2, capabilities={'guest_widget_actions': True})
    self.api(self.o, 'POST', f'messages/{target_w}/widget/actions', {
      'expected_rev': 1, 'action': 'tap', 'client_action_id': 'cap-after',
    }, 202)
    self.api(self.ctrl, 'PATCH', f"messages/{target_w}/widget", {'expected_rev': 1, 'ended': True})

    # Cleanup Matrix 1: token_can_create_live_widget=False ends ONLY token-created widgets; shell stays open!
    self.api(self.ctrl, 'PATCH', f"messages/{w2['id']}/widget", {'expected_rev': 1, 'ended': True})
    _drain_claims(self.app, self.ctrl)
    w_tok = create_live(b, self.cid, 'TokOnly')['message']
    w_sh = create_live(shell, self.cid, 'ShellKeep', ctrl_id=self.ctrl2.pid)['message']
    self.api(self.o, 'POST', f'conversations/{self.cid}/pins', {'message_id': w_tok['id']})
    self.api(self.o, 'POST', f"messages/{w_tok['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'pend', 'client_action_id': 'clean-tok',
    }, 202)
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'token_can_create_live_widget': False})
    self.assertTrue(self.api(self.o, 'GET', f"messages/{w_tok['id']}/widget")['ended'])
    self.assertFalse(self.api(self.o, 'GET', f"messages/{w_sh['id']}/widget")['ended'])
    self.assertEqual(self.app.db.one("SELECT status FROM widget_actions WHERE client_action_id='clean-tok'")[0], 'rejected')
    # Pin on w_tok is preserved even after ending + deleting unclaimed delivery!
    pins = [p['message_id'] for p in self.api(self.o, 'GET', f'conversations/{self.cid}/pins')['pins']]
    self.assertIn(w_tok['id'], pins)

    # Cleanup Matrix 2: removing ctrl2 from wake list ends w_sh while keeping widgets in unaffected scope!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'project_grants': [
        {'project_id': self.p1['id'], 'wake': 'listed', 'agent_ids': [self.ctrl.pid]},
        {'project_id': self.p2['id'], 'wake': 'all'},
      ],
    })
    self.assertTrue(self.api(self.o, 'GET', f"messages/{w_sh['id']}/widget")['ended'])
    self.assertFalse(self.api(self.o, 'GET', f"messages/{w_chat2['id']}/widget")['ended'])

    # Cleanup Matrix 3: disabling invite.can_create_live_widget ends remaining Guest live widgets.
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {'can_create_live_widget': False})
    self.assertTrue(self.api(self.o, 'GET', f"messages/{w_chat2['id']}/widget")['ended'])
    self.assertTrue(self.api(self.o, 'GET', f"messages/{w3['id']}/widget")['ended'])

    # Cleanup Matrix 4: SSE widget event delivered cleanly + disable_guest ends widgets & rejects guest's pending action!
    self.api(self.o, 'PATCH', f'admin/guests/{g.pid}', {
      'can_create_live_widget': True, 'token_can_create_live_widget': True,
      'project_grants': [{'project_id': self.p1['id'], 'wake': 'all'}],
    })
    b2 = Client(self.base, origin=None)
    b2.token = self.api(g, 'POST', 'me/guest-token/rotate', {}, 201)['token']
    w_dis = create_live(b2, self.cid, 'DisableCleanup')['message']
    w_owner_ctrl = self.api(self.o, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<b>OwnerLive</b>', 'mode': 'live', 'title': 'OwnerLive', 'summary': 's',
      'controller_principal_id': self.ctrl.pid,
    }, 201)['message']
    g_act_on_owner = self.api(shell, 'POST', f"messages/{w_owner_ctrl['id']}/widget/actions", {
      'expected_rev': 1, 'action': 'g-pend', 'client_action_id': 'g-pend-dis',
    }, 202)['action']

    conn, resp = self._open_sse('/api/v1/events?resume=2', {'Authorization': 'Bearer ' + b2.token})
    try:
      _read_sse_until(resp, lambda evs: any(e.get('event') == 'replay_end' for e in evs), timeout=2.0)
      self.api(self.o, 'DELETE', f'admin/guests/{g.pid}')
      evs = _read_sse_until(resp, lambda evs: any(e.get('event') in ('signed-out', 'widget') for e in evs), timeout=2.0)
      self.assertTrue(evs)
    finally:
      resp.close()
      conn.close()

    self.assertTrue(self.api(self.o, 'GET', f"messages/{w_dis['id']}/widget")['ended'])
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (g_act_on_owner['id'],))[0],
                     'rejected')
    self.assertEqual(self.app.db.one('SELECT can_create_live_widget FROM guest_tokens WHERE principal_id=?', (g.pid,))[0], 0)
