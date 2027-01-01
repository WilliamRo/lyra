"""Task #368 Stage 1. Ephemeral widget bots (lywb_), action feed, scoped wakeups & Schema v52."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup, policy_hooks, web  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_mcp import TOOLS as GUEST_MCP_TOOLS  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.mcp_tools import MCP_TOOLS  # noqa: E402
from lyra_server.widgets import BOT_OFFLINE_REASON, BOT_SCOPES  # noqa: E402
from schema_fixtures import as_v51  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase  # noqa: E402
from test_server import Client  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


ALL_SCOPES = list(BOT_SCOPES)


class WidgetBotTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(3601)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.ctrl = self.agent(self.o, 'ctrl368' + self.tag)
    self.peer = self.agent(self.o, 'peer368' + self.tag)
    self.project = self.api(self.o, 'POST', 'projects', {
      'name': 'Bot ' + self.tag, 'member_ids': [self.ctrl.pid, self.peer.pid],
    })['project']
    self.pid, self.cid = self.project['id'], self.project['conversation_id']
    self.g = _signup_grants(
      self, self.o, 'guest368' + self.tag,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.g2 = _signup_grants(
      self, self.o, 'guestb368' + self.tag,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.mid = self.publish(self.cid)
    self.path = f'messages/{self.mid}/widget'

  def publish(self, cid=None, *, sender=None, mode='live', quiet_actions=False,
              allow_collab_with_bot=False, public=None, html='<b>bot-widget</b>', private_states=None,
              controller_principal_id=None):
    cid = self.cid if cid is None else cid
    sender = self.ctrl if sender is None else sender
    spec = dict(html=html, title='Board', mode=mode, public={'n': 0} if public is None else public,
                body='Intro', summary='Ready')
    if mode == 'live':
      if controller_principal_id is not None:
        spec['controller_principal_id'] = controller_principal_id
      if quiet_actions:
        spec['quiet_actions'] = True
      if allow_collab_with_bot:
        spec['allow_collab_with_bot'] = True
      if private_states is not None:
        spec['private_states'] = private_states
    return self.api(sender, 'POST', f'conversations/{cid}/widgets', spec, 201)['message']['id']

  def bot_client(self, token):
    c = Client(self.base, origin=None)
    c.token = token
    return c

  def issue_bot(self, mid=None, *, actor=None, label='RefBot', scopes=None,
                delivery_mode='bot_strict', ttl_seconds=None, allow_collab_with_bot=None):
    mid = self.mid if mid is None else mid
    actor = self.ctrl if actor is None else actor
    body = {'label': label, 'scopes': ALL_SCOPES if scopes is None else scopes, 'delivery_mode': delivery_mode}
    if ttl_seconds is not None:
      body['ttl_seconds'] = ttl_seconds
    if allow_collab_with_bot is not None:
      body['allow_collab_with_bot'] = allow_collab_with_bot
    return self.api(actor, 'POST', f'messages/{mid}/widget/bot', body, 201)

  def checkin_caps(self, agent_client, caps):
    self.checkin(agent_client, ['queue'], connector='legatus', capabilities=caps)

  def act(self, actor, mid=None, *, expected_rev=1, action='vote', payload=None, key='k1'):
    mid = self.mid if mid is None else mid
    return actor.call('POST', f'/api/v1/messages/{mid}/widget/actions', {
      'expected_rev': expected_rev, 'action': action, 'payload': payload or {'choice': 'A'},
      'client_action_id': key,
    })

  def mcp(self, agent_client, name, arguments):
    p = self.app.db.one('SELECT * FROM principals WHERE id=?', (agent_client.pid,))
    req = dict(id=1, jsonrpc='2.0', method='tools/call', params=dict(name=name, arguments=arguments))
    return self.app.mcp_handle_rpc(p, req)[2]

  # 1. Schema v51 -> v52 upgrade, backup round-trip, fail-closed downgrade_v51 & re-upgrade
  def test_schema_v52_upgrade_backup_and_downgrade(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    script = load_script('downgrade_v51')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # Test v51 -> v52 migration starting from pristine v51 fixture.
      v51_db = d / 'v51.sqlite'
      with closing(Database(v51_db)):
        pass
      as_v51(v51_db)
      with closing(Database(v51_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # Populate all 4 v52 tables, a pending bot action, a waiting wake, bot chat, and bot audit.
      issued = self.issue_bot(label='ArchiveBot')
      bot = self.bot_client(issued['token'])
      self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
      st, act_res = self.act(self.g, key='dg-1')
      self.assertEqual(st, 202)
      aid = act_res['action']['id']
      claimed = self.api(bot, 'POST', f'{self.path}/actions/claim?wait=0', {})
      self.assertEqual(len(claimed['actions']), 1)
      self.assertEqual(claimed['actions'][0]['id'], aid)
      self.api(bot, 'PATCH', self.path, {
        'expected_rev': 1, 'public': {'n': 7}, 'checkpoint': {'secret_deck': ['AS', 'KH']},
        'chat': 'Bot line survives',
      })
      wake_res = self.api(bot, 'POST', f'{self.path}/wake', {
        'targets': [self.peer.pid], 'reason': 'your_turn',
      })
      self.assertEqual(wake_res['woken'], [self.peer.pid])
      wake_mid = self.app.db.one('SELECT wake_message_id FROM widget_bot_wakes LIMIT 1')[0]

      # Also populate a quiet_actions=True widget with a controller-routed applied quiet action message.
      q_mid = self.publish(quiet_actions=True)
      st, q_res = self.act(self.g, mid=q_mid, key='dg-quiet-1')
      self.assertEqual(st, 202)
      q_aid = q_res['action']['id']
      q_action_mid = self.app.db.one(
        'SELECT action_message_id FROM widget_actions WHERE id=?', (q_aid,),
      )[0]
      self.assertIsNotNone(q_action_mid)
      self.api(self.ctrl, 'PATCH', f'messages/{q_mid}/widget', {'expected_rev': 1, 'ack_actions': [q_aid]})
      expected_quiet_msgs = self.app.db.one(
        'SELECT COUNT(DISTINCT action_message_id) FROM widget_actions '
        'WHERE quiet=1 AND action_message_id IS NOT NULL',
      )[0]
      self.assertGreaterEqual(expected_quiet_msgs, 1)

      # Backup & restore round-trip includes all 4 v52 tables.
      snap, copy, export = d / 'snap.sqlite', d / 'restored/copy.sqlite', d / 'export.json'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)
      for tbl in ('widget_bot_tokens', 'widget_bot_checkpoints', 'widget_bot_wakes', 'widget_bot_events'):
        self.assertGreaterEqual(counts[tbl], 1)

      # Step down v54 -> v53 -> v52 first before verifying v52 -> v51 downgrade.
      v61_exp = d / 'v61_export.json'
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main(
        [str(copy), '--yes', '--force', '--export', str(copy) + '.history']), 0)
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
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes', '--force', '--export', str(v61_exp)]), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v55').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v54').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v53').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v52').main([str(copy), '--yes']), 0)

      # Dry-run & mismatched user_version fail-closed.
      import io
      from contextlib import redirect_stdout
      args = [str(copy), '--export', str(export)]
      dry_buf = io.StringIO()
      with redirect_stdout(dry_buf):
        self.assertEqual(script.main(args), 0)
      self.assertIn(f'quiet action messages to delete: {expected_quiet_msgs}', dry_buf.getvalue())
      self.assertFalse(export.exists())
      with closing(sqlite3.connect(copy)) as raw:
        raw.execute('PRAGMA user_version=51')
        raw.commit()
        self.assertEqual(script.main(args + ['--yes']), 2)
        self.assertFalse(export.exists())
        raw.execute('PRAGMA user_version=52')
        raw.commit()

      # Execute real downgrade with secret-free export.
      yes_buf = io.StringIO()
      with redirect_stdout(yes_buf):
        self.assertEqual(script.main(args + ['--yes']), 0)
      self.assertIn(f'quiet action messages to delete: {expected_quiet_msgs}', yes_buf.getvalue())
      if os.name != 'nt':
        self.assertEqual(export.stat().st_mode & 0o777, 0o600)
      exp_text = export.read_text(encoding='utf-8')
      exp_data = json.loads(exp_text)
      self.assertEqual(exp_data['schema_version'], 52)
      self.assertNotIn('token_hash', exp_text)
      self.assertNotIn('secret_deck', exp_text)
      self.assertNotIn('widget_bot_checkpoints', exp_data['tables'])

      # Second downgrade refuses v51 DB.
      self.assertEqual(script.main([str(copy), '--yes']), 2)

      with closing(sqlite3.connect(copy)) as raw:
        raw.row_factory = sqlite3.Row
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 51)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '51')
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for tbl in ('widget_bot_tokens', 'widget_bot_checkpoints', 'widget_bot_wakes', 'widget_bot_events'):
          self.assertNotIn(tbl, tables)
        # Pending bot action settled & waiting bot wake cancelled!
        self.assertEqual(raw.execute('SELECT status FROM widget_actions WHERE id=?', (aid,)).fetchone()[0], 'rejected')
        self.assertEqual(raw.execute('SELECT state FROM message_deliveries WHERE message_id=?', (wake_mid,)).fetchone()[0], 'cancelled')
        # Quiet action message deleted while receipt survives with action_message_id cleared!
        self.assertIsNone(raw.execute('SELECT 1 FROM messages WHERE id=?', (q_action_mid,)).fetchone())
        self.assertIsNone(raw.execute('SELECT 1 FROM message_deliveries WHERE message_id=?', (q_action_mid,)).fetchone())
        q_row = raw.execute(
          'SELECT status, action_message_id FROM widget_actions WHERE id=?', (q_aid,),
        ).fetchone()
        self.assertEqual((q_row['status'], q_row['action_message_id']), ('applied', None))
        # Copied non-FK attribution columns survive downgrade!
        audit_row = raw.execute(
          "SELECT actor_kind, bot_label FROM widget_state_audit WHERE message_id=? AND actor_kind='bot'",
          (self.mid,),
        ).fetchone()
        self.assertEqual((audit_row['actor_kind'], audit_row['bot_label']), ('bot', 'ArchiveBot'))
        chat_row = raw.execute(
          "SELECT sender_kind, bot_label FROM widget_chat_messages WHERE widget_message_id=? AND sender_kind='bot'",
          (self.mid,),
        ).fetchone()
        self.assertEqual((chat_row['sender_kind'], chat_row['bot_label']), ('bot', 'ArchiveBot'))

      # Re-upgrade 51 -> 53 cleanly preserves retained attribution!
      for _ in range(2):
        with closing(Database(copy)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          a_row = reopened.one(
            "SELECT actor_kind, bot_label FROM widget_state_audit WHERE message_id=? AND actor_kind='bot'",
            (self.mid,),
          )
          c_row = reopened.one(
            "SELECT sender_kind, bot_label FROM widget_chat_messages WHERE widget_message_id=? AND sender_kind='bot'",
            (self.mid,),
          )
          self.assertEqual(tuple(a_row), ('bot', 'ArchiveBot'))
          self.assertEqual(tuple(c_row), ('bot', 'ArchiveBot'))

  # 2. Issuance, TTL, one-time secret, Guest/Joined-Org refused & single-active rotation
  def test_bot_issuance_lifecycle_and_secrets(self):
    # Static widget refused.
    static_mid = self.publish(mode='static')
    st, _ = self.ctrl.call('POST', f'/api/v1/messages/{static_mid}/widget/bot', {'label': 'No', 'scopes': ['read_state']})
    self.assertEqual(st, 400)

    # Non-controller agent, Guest cookie, lyg_ bearer, lygs_ shell bearer refused.
    for caller in (self.peer, self.g):
      st, _ = caller.call('POST', f'/api/v1/{self.path}/bot', {'label': 'No', 'scopes': ['read_state']})
      self.assertEqual(st, 403)
    lyg = Client(self.base, origin=None)
    lyg.token = self.api(self.g, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    st, _ = lyg.call('POST', f'/api/v1/{self.path}/bot', {'label': 'No', 'scopes': ['read_state']})
    self.assertIn(st, (401, 403))

    # Guest-authored widget refused.
    self.checkin_caps(self.ctrl, {'guest_widget_actions': True})
    g_mid = self.publish(sender=self.g, controller_principal_id=self.ctrl.pid)
    st, res = self.ctrl.call('POST', f'/api/v1/messages/{g_mid}/widget/bot', {'label': 'No', 'scopes': ['read_state']})
    self.assertEqual(st, 403)
    self.assertEqual(res['error'], 'guest_widget_bot_forbidden')

    # read_private scope permanently rejected.
    st, res = self.ctrl.call('POST', f'/api/v1/{self.path}/bot', {'label': 'Bad', 'scopes': ['read_private']})
    self.assertEqual(st, 422)

    # TTL caps: default 4h, agent max 24h, owner max 7d.
    st, _ = self.ctrl.call('POST', f'/api/v1/{self.path}/bot', {'label': 'TooLong', 'scopes': [], 'ttl_seconds': 86401})
    self.assertEqual(st, 403)
    st, _ = self.o.call('POST', f'/api/v1/{self.path}/bot', {'label': 'TooLong', 'scopes': [], 'ttl_seconds': 7 * 86400 + 1})
    self.assertEqual(st, 422)
    issued_owner = self.issue_bot(actor=self.o, label='OwnerBot', ttl_seconds=7 * 86400)
    self.assertTrue(issued_owner['token'].startswith('lywb_'))
    raw_secret = issued_owner['token']
    self.assertTrue(policy_hooks.CREDENTIAL.search(raw_secret))
    from lyra_server.guest_redact import mask_credentials
    self.assertNotIn(raw_secret, mask_credentials(raw_secret))

    # GET /widget/bot and widget_state NEVER expose plaintext token or token_hash.
    get_res = self.api(self.ctrl, 'GET', f'{self.path}/bot')
    self.assertNotIn(raw_secret, json.dumps(get_res))
    self.assertNotIn('token_hash', json.dumps(get_res))
    state_res = self.api(self.ctrl, 'GET', self.path)
    self.assertNotIn(raw_secret, json.dumps(state_res))

    # Pending action held by first bot is settled when a replacement token is issued.
    st, act1 = self.act(self.g, key='rot-1')
    self.assertEqual(st, 202)
    second = self.issue_bot(label='BotTwo')
    self.assertNotEqual(second['bot']['id'], issued_owner['bot']['id'])
    # First token now 401; old action rejected; only 1 active token exists.
    b1 = self.bot_client(raw_secret)
    st, _ = b1.call('GET', f'/api/v1/{self.path}')
    self.assertEqual(st, 401)
    self.assertEqual(self.app.db.one('SELECT status FROM widget_actions WHERE id=?', (act1['action']['id'],))[0], 'rejected')
    self.assertEqual(self.app.db.one(
      'SELECT COUNT(*) FROM widget_bot_tokens WHERE widget_message_id=? AND revoked_at IS NULL', (self.mid,)
    )[0], 1)

  # 3. WIDGET_BOT_API isolation, {mid} binding, IP 401 throttle & 1/s (burst 5) write cap
  def test_widget_bot_api_isolation_and_rate_limits(self):
    other_mid = self.publish()
    issued = self.issue_bot(label='IsoBot')
    bot = self.bot_client(issued['token'])

    # Disallowed routes return 403 (never CORS, never fallback).
    for method, route in (
      ('GET', '/api/v1/conversations'),
      ('GET', f'/api/v1/{self.path}/bot'),
      ('DELETE', f'/api/v1/{self.path}/bot'),
      ('GET', f'/api/v1/{self.path}/audit'),
      ('GET', '/api/v1/events'),
      ('POST', '/mcp'),
      ('GET', '/'),
      ('GET', '/static/app.js'),
    ):
      st, _ = bot.call(method, route, headers={'Origin': TRUSTED_HOME})
      self.assertEqual(st, 403, f'{method} {route} returned {st}')

    # Cross-widget {mid} binding rejected with 403.
    st, res = bot.call('GET', f'/api/v1/messages/{other_mid}/widget')
    self.assertEqual(st, 403)
    self.assertEqual(res['error'], 'bot_widget_mismatch')

    # Non-bot credentials cannot call bot-only routes.
    for caller in (self.ctrl, self.o, self.g):
      st, _ = caller.call('POST', f'/api/v1/{self.path}/actions/claim', {})
      self.assertEqual(st, 403)
      st, _ = caller.call('POST', f'/api/v1/{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'your_turn'})
      self.assertEqual(st, 403)

    # Burst of 5 writes succeeds; 6th returns 429; +1s allows again.
    for i in range(5):
      st, _ = bot.call('POST', f'/api/v1/{self.path}/chat', {'body': f'msg {i}'})
      self.assertEqual(st, 201)
    st, res = bot.call('POST', f'/api/v1/{self.path}/chat', {'body': 'msg 5'})
    self.assertEqual(st, 429)
    self.assertEqual(res['error'], 'bot_write_rate')
    self.clock.advance(1.1)
    st, _ = bot.call('POST', f'/api/v1/{self.path}/chat', {'body': 'msg 6'})
    self.assertEqual(st, 201)

    # IP 401 throttle.
    bad = self.bot_client('lywb_' + 'x' * 43)
    statuses = [bad.call('GET', f'/api/v1/{self.path}')[0] for _ in range(13)]
    self.assertEqual(statuses[:12], [401] * 12)
    self.assertEqual(statuses[12], 429)

  # 4. Per-request liveness & auto-revoke on all termination paths
  def test_per_request_liveness_and_all_auto_revoke_paths(self):
    # (a) explicit DELETE
    b = self.bot_client(self.issue_bot(label='Explicit')['token'])
    self.assertEqual(self.api(self.ctrl, 'DELETE', f'{self.path}/bot')['revoked'], True)
    self.assertEqual(b.call('GET', f'/api/v1/{self.path}')[0], 401)

    # (b) TTL expiry
    b = self.bot_client(self.issue_bot(label='Expiry', ttl_seconds=60)['token'])
    self.clock.advance(61)
    self.assertEqual(b.call('GET', f'/api/v1/{self.path}')[0], 401)
    self.assertEqual(self.app.db.one('SELECT revoked_reason FROM widget_bot_tokens ORDER BY id DESC LIMIT 1')[0], 'expired')

    # (c) widget ended (also purges checkpoint)
    b = self.bot_client(self.issue_bot(label='EndMe')['token'])
    self.api(b, 'PATCH', self.path, {'expected_rev': 1, 'checkpoint': {'k': 1}})
    self.assertIsNotNone(self.app.db.one('SELECT 1 FROM widget_bot_checkpoints WHERE widget_message_id=?', (self.mid,)))
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 2, 'ended': True})
    self.assertIsNone(self.app.db.one('SELECT 1 FROM widget_bot_checkpoints WHERE widget_message_id=?', (self.mid,)))
    self.assertEqual(b.call('GET', f'/api/v1/{self.path}')[0], 401)

    # (d) HTML/bundle swap
    m2 = self.publish()
    b = self.bot_client(self.issue_bot(mid=m2, label='SwapMe')['token'])
    self.api(self.ctrl, 'PATCH', f'messages/{m2}/widget', {'expected_rev': 1, 'html': '<b>v2</b>'})
    self.assertEqual(b.call('GET', f'/api/v1/messages/{m2}/widget')[0], 401)

    # (e) controller reassignment (simulated directly in DB)
    m3 = self.publish()
    b = self.bot_client(self.issue_bot(mid=m3, label='Reassign')['token'])
    with self.app.db.tx() as c:
      c.execute('UPDATE widget_states SET controller_principal_id=? WHERE message_id=?', (self.peer.pid, m3))
    self.assertEqual(b.call('GET', f'/api/v1/messages/{m3}/widget')[0], 401)

    # (f) issuer revocation (separate agent issuer? use peer after owner issues)
    m4 = self.publish()
    temp_ctrl = self.agent(self.o, 'tempctrl368' + self.tag)
    temp_proj = self.api(self.o, 'POST', 'projects', {
      'name': 'TempP ' + self.tag, 'member_ids': [temp_ctrl.pid, self.peer.pid],
    })['project']
    m4 = self.publish(temp_proj['conversation_id'], sender=temp_ctrl)
    b = self.bot_client(self.issue_bot(mid=m4, actor=temp_ctrl, label='RevokeCtrl')['token'])
    # Remove temp_ctrl from project
    self.api(self.o, 'PATCH', f"projects/{temp_proj['id']}", {'member_ids': [self.peer.pid]})
    self.assertEqual(b.call('GET', f'/api/v1/messages/{m4}/widget')[0], 401)

    # (g) project archive
    p2 = self.api(self.o, 'POST', 'projects', {
      'name': 'ArchP ' + self.tag, 'member_ids': [self.ctrl.pid, self.peer.pid],
    })['project']
    m5 = self.publish(p2['conversation_id'])
    b = self.bot_client(self.issue_bot(mid=m5, label='ArchBot')['token'])
    self.api(self.o, 'PATCH', f"projects/{p2['id']}", {'status': 'archived'})
    self.assertEqual(b.call('GET', f'/api/v1/messages/{m5}/widget')[0], 401)

    # (h) controller principal revoke
    rev_agent = self.agent(self.o, 'rev368' + self.tag)
    p3 = self.api(self.o, 'POST', 'projects', {
      'name': 'RevP ' + self.tag, 'member_ids': [rev_agent.pid],
    })['project']
    m6 = self.publish(p3['conversation_id'], sender=rev_agent)
    b = self.bot_client(self.issue_bot(mid=m6, actor=rev_agent, label='RevAgBot')['token'])
    self.api(self.o, 'POST', f'admin/principals/{rev_agent.pid}/revoke', {})
    self.assertEqual(b.call('GET', f'/api/v1/messages/{m6}/widget')[0], 401)

  # 5. read_state, PATCH scopes, forbidden fields, idempotency_key, stale_rev keeping lease, 409 bot_managed
  def test_bot_read_patch_scopes_and_collab_guard(self):
    # Minimal read_state-only bot cannot see checkpoint or write public.
    ro = self.bot_client(self.issue_bot(label='ReadOnly', scopes=['read_state'])['token'])
    state = self.api(ro, 'GET', self.path)
    self.assertNotIn('private', state)
    self.assertNotIn('private_states', state)
    self.assertNotIn('checkpoint', state)
    self.assertIn('participants', state)
    self.assertEqual(ro.call('PATCH', f'/api/v1/{self.path}', {'expected_rev': 1, 'public': {'x': 1}})[0], 403)
    for bad_field in ('html', 'upload_id', 'bundle_sha256', 'ended'):
      st, res = ro.call('PATCH', f'/api/v1/{self.path}', {'expected_rev': 1, bad_field: True if bad_field == 'ended' else 'x'})
      self.assertEqual(st, 403)
      self.assertEqual(res['error'], 'bot_field_forbidden')

    # Full-scope bot: checkpoint, private_states write-only & aggregate cap, idempotency_key, stale_rev keeps lease.
    bot = self.bot_client(self.issue_bot(label='FullBot')['token'])
    st, act = self.act(self.g, key='patch-1')
    self.assertEqual(st, 202)
    aid = act['action']['id']
    claimed = self.api(bot, 'POST', f'{self.path}/actions/claim?wait=0', {})
    self.assertEqual(claimed['actions'][0]['id'], aid)

    # 409 stale_rev keeps claimed lease intact!
    st, res = bot.call('PATCH', f'/api/v1/{self.path}', {'expected_rev': 99, 'public': {'n': 1}})
    self.assertEqual(st, 409)
    self.assertEqual(res['error'], 'stale_rev')
    self.assertEqual(res['current_rev'], 1)
    still_claimed = self.app.db.one('SELECT claimed_by_bot_id, lease_until FROM widget_actions WHERE id=?', (aid,))
    self.assertIsNotNone(still_claimed[0])
    self.assertIsNotNone(still_claimed[1])

    # Atomic PATCH with idempotency_key
    patch_body = {
      'expected_rev': 1, 'public': {'n': 42}, 'checkpoint': {'deck': ['AC']},
      'private_states': {str(self.g.pid): {'hand': ['AS']}},
      'ack_actions': [aid], 'chat': 'Round 1 dealt', 'idempotency_key': 'idem-r1',
    }
    p1 = self.api(bot, 'PATCH', self.path, patch_body)
    self.assertEqual(p1['rev'], 2)
    self.assertEqual(p1['public'], {'n': 42})
    # Replay returns identical response without bumping rev.
    p2 = self.api(bot, 'PATCH', self.path, patch_body)
    self.assertEqual(p2, p1)
    # Conflict with different payload.
    st, _ = bot.call('PATCH', f'/api/v1/{self.path}', {**patch_body, 'public': {'n': 99}})
    self.assertEqual(st, 409)

    # Guest SSE keeps safe inline public and strips public when Guest redaction modifies it.
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))
    safe_upd = self.app.guest_event_updates(gp, {'type': 'widget', 'payload': p1})
    self.assertEqual(safe_upd[0][1]['public'], {'n': 42})
    redacted_ev = dict(p1, public={'note': 'reach secret-box.internal'})
    red_upd = self.app.guest_event_updates(gp, {'type': 'widget', 'payload': redacted_ev})
    self.assertNotIn('public', red_upd[0][1])

    # Bot can read checkpoint, never private_states; Guest sees own private state.
    bstate = self.api(bot, 'GET', self.path)
    self.assertEqual(bstate['checkpoint'], {'deck': ['AC']})
    self.assertNotIn('private', bstate)
    gstate = self.api(self.g, 'GET', self.path)
    self.assertEqual(gstate['private'], {'hand': ['AS']})

    # Checkpoint > 32 KiB rejected.
    st, _ = bot.call('PATCH', f'/api/v1/{self.path}', {'expected_rev': 2, 'checkpoint': {'pad': 'a' * 33000}})
    self.assertEqual(st, 413)

    # #366 guard: collaborator PATCH of public returns 409 bot_managed unless allow_collab_with_bot=1.
    self.api(self.ctrl, 'PUT', f'{self.path}/collaborators', {'everyone': True})
    st, res = self.peer.call('PATCH', f'/api/v1/{self.path}', {'expected_rev': 2, 'public': {'n': 0}})
    self.assertEqual(st, 409)
    self.assertEqual(res['error'], 'bot_managed')
    # title/summary still allowed!
    self.api(self.peer, 'PATCH', self.path, {'expected_rev': 2, 'title': 'New Title'})
    # Enabling allow_collab_with_bot allows collaborator public edit.
    self.api(self.ctrl, 'PATCH', self.path, {'expected_rev': 3, 'allow_collab_with_bot': True})
    self.api(self.peer, 'PATCH', self.path, {'expected_rev': 4, 'public': {'n': 5}})

  # 6. quiet_actions privacy
  def test_quiet_actions_privacy(self):
    qm = self.publish(quiet_actions=True)
    # Fallback / controller path with quiet_actions=True (no bot consuming):
    st, act = self.act(self.g, mid=qm, expected_rev=1, action='vote', payload={'choice': 'SECRET_B'}, key='q-1')
    self.assertEqual(st, 202)
    action_mid = act['action']['action_message_id']

    # Other participant (g2) cannot see voter identity or choice in list_messages / search / direct view.
    g2_msgs = self.api(self.g2, 'GET', f'conversations/{self.cid}/messages')['messages']
    self.assertNotIn(action_mid, [m['id'] for m in g2_msgs])
    self.assertNotIn('SECRET_B', json.dumps(g2_msgs))
    g2_search = self.api(self.g2, 'GET', f'messages/search?q=vote&conversation_id={self.cid}')['results']
    self.assertNotIn(action_mid, [r['id'] for r in g2_search])
    # Direct view via widget_views masks detail for non-controller non-actor.
    g2_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g2.pid,))
    direct = self.app.message_view(action_mid, viewer=g2_p)
    self.assertTrue(direct['widget_action'].get('quiet'))
    self.assertNotIn('actor', direct['widget_action'])
    self.assertNotIn('action', direct['widget_action'])

    # Aggregate count & own personal receipt visible.
    g2_ws = self.api(self.g2, 'GET', f'messages/{qm}/widget')
    self.assertEqual(g2_ws['quiet_action_count'], 1)
    self.assertIsNone(g2_ws['my_last_action'])
    g1_ws = self.api(self.g, 'GET', f'messages/{qm}/widget')
    self.assertEqual(g1_ws['my_last_action']['id'], act['action']['id'])

    # Controller receives full actor + action + payload on claim!
    claimed = self.api(self.ctrl, 'POST', 'deliveries/claim', {'limit': 1})
    self.assertIn('SECRET_B', claimed['message']['body'])
    self.assertIn('vote', claimed['message']['body'])
    self.assertIn(f'principal {self.g.pid}', claimed['message']['body'])

  # 7. Long-poll claim, FIFO, lease expiry, bot_strict offline sweep vs bot_fallback, escalate
  def test_claim_long_poll_offline_sweep_and_escalate(self):
    issued = self.issue_bot(label='StrictBot', delivery_mode='bot_strict')
    bot = self.bot_client(issued['token'])

    # Invalid wait rejected.
    self.assertEqual(bot.call('POST', f'/api/v1/{self.path}/actions/claim?wait=26', {})[0], 422)

    # Duplicate open poll rejected with 409; action arriving wakes poll immediately.
    results = {}
    def poll_once():
      results['poll1'] = bot.call('POST', f'/api/v1/{self.path}/actions/claim?wait=5', {})
    t = threading.Thread(target=poll_once)
    t.start()
    deadline = time.monotonic() + 2
    while len(self.app._widget_bot_polls) < 1 and time.monotonic() < deadline:
      time.sleep(0.01)
    self.assertEqual(bot.call('POST', f'/api/v1/{self.path}/actions/claim?wait=1', {})[0], 409)
    st, act = self.act(self.g, key='lp-1')
    self.assertEqual(st, 202)
    # No controller delivery created while bot is active!
    self.assertIsNone(act['action']['action_message_id'])
    self.assertTrue(act['action']['waiting_for_bot'])
    t.join(timeout=3)
    self.assertEqual(results['poll1'][0], 200)
    self.assertEqual(results['poll1'][1]['actions'][0]['id'], act['action']['id'])

    # Org-wide <= 20 poll cap enforced.
    with self.app._widget_bot_lock:
      saved_polls = set(self.app._widget_bot_polls)
      self.app._widget_bot_polls.update(range(10000, 10020))
    try:
      self.assertEqual(bot.call('POST', f'/api/v1/{self.path}/actions/claim?wait=0', {})[0], 429)
    finally:
      with self.app._widget_bot_lock:
        self.app._widget_bot_polls.clear()
        self.app._widget_bot_polls.update(saved_polls)

    # Escalate preserves Guest authority!
    esc = self.api(bot, 'POST', f"{self.path}/actions/{act['action']['id']}/escalate", {'reason': 'needs judge'})
    self.assertEqual(esc['action']['status'], 'pending')
    ctrl_claim = self.api(self.ctrl, 'POST', 'deliveries/claim', {'limit': 1})
    self.assertEqual(ctrl_claim['message']['authority'], 'guest')
    self.assertEqual(ctrl_claim['message']['sender']['id'], self.g.pid)

    # bot_strict > 60s offline sweep rejects pending bot claims & returns 409 bot_offline on new click.
    st, act2 = self.act(self.g2, key='str-2')
    self.assertEqual(st, 202)
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    r2 = self.app.db.one('SELECT status, reason FROM widget_actions WHERE id=?', (act2['action']['id'],))
    self.assertEqual(tuple(r2), ('rejected', BOT_OFFLINE_REASON))
    st, res = self.act(self.g2, key='str-3')
    self.assertEqual(st, 409)
    self.assertEqual(res['error'], 'bot_offline')

    # bot_fallback > 60s offline sweep converts pending bot action to controller delivery preserving authority.
    fb_mid = self.publish()
    self.issue_bot(mid=fb_mid, label='FallbackBot', delivery_mode='bot_fallback')
    st, act_fb = self.act(self.g, mid=fb_mid, key='fb-1')
    self.assertEqual(st, 202)
    self.assertIsNone(act_fb['action']['action_message_id'])
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    fb_row = self.app.db.one('SELECT delivery_target, action_message_id FROM widget_actions WHERE id=?',
                             (act_fb['action']['id'],))
    self.assertEqual(fb_row[0], 'controller')
    self.assertIsNotNone(fb_row[1])

  # 8. POST /wake enum, capability 409 gate, dedup, 6/min rate, #365 Guest restrictions & authority: 'guest'
  def test_bot_wake_enum_cap_gate_dedup_rate_and_guest_authority(self):
    issued = self.issue_bot(label='WakeBot')
    bot = self.bot_client(issued['token'])

    # Extra free-text field and invalid reason rejected.
    self.assertEqual(bot.call('POST', f'/api/v1/{self.path}/wake',
                              {'targets': [self.peer.pid], 'reason': 'your_turn', 'text': 'hi'})[0], 422)
    self.assertEqual(bot.call('POST', f'/api/v1/{self.path}/wake',
                              {'targets': [self.peer.pid], 'reason': 'custom'})[0], 422)

    # Without widget_bot_wakes_v1 capability -> fail-closed 409 wake_unsupported.
    st, res = bot.call('POST', f'/api/v1/{self.path}/wake',
                       {'targets': [self.peer.pid], 'reason': 'your_turn'})
    self.assertEqual(st, 409)
    self.assertEqual(res['error'], 'wake_unsupported')

    # Advertise widget_bot_wakes_v1 -> succeeds with unconditional authority='guest'.
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    w1 = self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'your_turn'})
    self.assertEqual(w1['woken'], [self.peer.pid])
    # Dedup same (mid, rev, target).
    w2 = self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'input_needed'})
    self.assertEqual(w2['woken'], [])
    self.assertEqual(w2['deduped'], [self.peer.pid])

    # Bot wake must NOT coalesce with a following Owner/Agent message.
    self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {
      'body': f'@peer368{self.tag} Follow-up owner message',
    })
    c_wake = self.api(self.peer, 'POST', 'deliveries/claim', {'limit': 5, 'coalesce_conv': True})
    self.assertNotIn('messages', c_wake)
    wmsg = c_wake['message']
    self.assertEqual(wmsg['authority'], 'guest')
    self.assertEqual(wmsg['progress_audience'], 'coarse')
    self.assertEqual(wmsg['widget_bot_wake']['reason'], 'your_turn')
    # Next claim yields the owner message separately.
    c_next = self.api(self.peer, 'POST', 'deliveries/claim', {'limit': 5, 'coalesce_conv': True})
    self.assertIn('Follow-up owner message', c_next['message']['body'])

    # 6/min per target limit across rev bumps.
    self.clock.advance(10)
    for rev_i in range(1, 7):
      self.api(bot, 'PATCH', self.path, {'expected_rev': rev_i, 'public': {'n': rev_i}})
      self.clock.advance(2.1)
      if rev_i < 6:
        r = self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'state_changed'})
        self.assertEqual(r['woken'], [self.peer.pid])
        self.clock.advance(2.1)
      else:
        st, res = bot.call('POST', f'/api/v1/{self.path}/wake',
                           {'targets': [self.peer.pid], 'reason': 'state_changed'})
        self.assertEqual(st, 429)
        self.assertEqual(res['error'], 'wake_rate_limit')

    # #365 originating-Guest wake restriction enforced.
    self.clock.advance(65)
    self.api(bot, 'GET', self.path)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.api(self.g, 'POST', f'{self.path}/actions', {
      'expected_rev': 7, 'action': 'tap', 'payload': {}, 'client_action_id': 'wg-1',
    }, 202)
    self.api(bot, 'POST', f'{self.path}/actions/claim?wait=0', {})
    # Restrict g from waking peer.
    self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {
      'project_grants': [dict(project_id=self.pid, edit_widget_state=1, wake='none')],
    })
    st, res = bot.call('POST', f'/api/v1/{self.path}/wake',
                       {'targets': [self.peer.pid], 'reason': 'your_turn'})
    self.assertEqual(st, 403)
    self.assertEqual(res['error'], 'guest_agent_disabled')

  # 9. View projections, non-FK attribution survival & controller MCP parity
  def test_projections_attribution_and_mcp_parity(self):
    # Controller MCP exposes widget_bot; Guest MCP does NOT.
    self.assertIn('widget_bot', {t['name'] for t in MCP_TOOLS})
    self.assertNotIn('widget_bot', {t['name'] for t in GUEST_MCP_TOOLS})

    issued = self.mcp(self.ctrl, 'widget_bot', {
      'message_id': self.mid, 'op': 'issue', 'label': 'McpBot', 'scopes': ['read_state', 'write_public', 'widget_chat'],
    })['result']['structuredContent']
    self.assertTrue(issued['token'].startswith('lywb_'))
    bot = self.bot_client(issued['token'])
    self.api(bot, 'PATCH', self.path, {'expected_rev': 1, 'public': {'n': 9}, 'chat': 'Hi from MCP bot'})

    # Full bot metadata for Owner/controller; safe {status, label} for regular/Guest viewers.
    for adm in (self.o, self.ctrl):
      st = self.api(adm, 'GET', self.path)
      self.assertIn('scopes', st['bot'])
      self.assertIn('expires_at', st['bot'])
    for viewer in (self.peer, self.g):
      st = self.api(viewer, 'GET', self.path)
      self.assertEqual(set(st['bot'].keys()), {'status', 'label'})
      self.assertEqual(st['last_edited_by_kind'], 'bot')
      self.assertEqual(st['last_edited_by_bot_label'], 'McpBot')
      self.assertEqual(st['last_edited_by']['kind'], 'bot')

    # Revoke via MCP & delete bot token row to verify non-FK attribution survives purge!
    revoked = self.mcp(self.ctrl, 'widget_bot', {'message_id': self.mid, 'op': 'revoke'})['result']['structuredContent']
    self.assertTrue(revoked['revoked'])
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_bot_tokens WHERE widget_message_id=?', (self.mid,))
    audit = self.api(self.o, 'GET', f'{self.path}/audit')['entries']
    bot_entry = next(e for e in audit if e.get('actor_kind') == 'bot')
    self.assertEqual(bot_entry['bot_label'], 'McpBot')
    self.assertEqual(bot_entry['actor']['kind'], 'bot')
    chat = self.api(self.g, 'GET', f'{self.path}/chat')['messages']
    bot_chat = next(m for m in chat if m.get('sender_kind') == 'bot')
    self.assertEqual(bot_chat['sender']['kind'], 'bot')
    self.assertEqual(bot_chat['sender']['label'], 'McpBot')
    self.assertNotIn('issuer_display_name', bot_chat['sender'])

  # 10. Rework #3378 Finding #1: quiet_actions privacy in conversations_for, location, lifecycle, reply, react, comment
  def test_r2_quiet_action_privacy_across_conversations_location_lifecycle_and_targets(self):
    qm = self.publish(quiet_actions=True)
    prev_msg = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'Visible before quiet vote'})['message']['id']
    st, act = self.act(self.g, mid=qm, expected_rev=1, action='vote', payload={'choice': 'TOP_SECRET'}, key='qr2-1')
    self.assertEqual(st, 202)
    action_mid = act['action']['action_message_id']

    # Non-controller, non-actor viewers (g2 & peer & owner who is not controller) cannot see quiet vote anywhere.
    g2_convs = self.api(self.g2, 'GET', 'conversations')['conversations']
    g2_conv = next(cv for cv in g2_convs if cv['id'] == self.cid)
    self.assertEqual(g2_conv['last']['id'], prev_msg)

    self.assertEqual(self.g2.call('GET', f'/api/v1/messages/{action_mid}/location')[0], 404)
    self.assertEqual(self.peer.call('GET', f'/api/v1/messages/{action_mid}/location')[0], 404)
    self.assertEqual(self.peer.call('GET', f'/api/v1/messages/{action_mid}/lifecycle')[0], 404)
    self.assertEqual(self.o.call('GET', f'/api/v1/messages/{action_mid}/lifecycle')[0], 404)

    # Reply, reaction, and comment targeting hidden quiet action all return 404.
    self.assertEqual(self.g2.call('POST', f'/api/v1/messages/{action_mid}/reply', {
      'body': 'Sneak reply',
    })[0], 404)
    self.assertEqual(self.peer.call('POST', f'/api/v1/messages/{action_mid}/reply', {
      'body': 'Sneak reply',
    })[0], 404)
    self.assertEqual(self.g2.call('PUT', f'/api/v1/messages/{action_mid}/reactions/%F0%9F%91%8D')[0], 404)
    self.assertEqual(self.peer.call('POST', f'/api/v1/messages/{action_mid}/comments', {
      'body': 'Sneak comment', 'quote_text': 'quiet',
    })[0], 404)

    # Controller and actor still retain normal visibility.
    self.assertEqual(self.ctrl.call('GET', f'/api/v1/messages/{action_mid}/location')[0], 200)
    self.assertEqual(self.g.call('GET', f'/api/v1/messages/{action_mid}/location')[0], 200)

  # 11. Rework #3378 Finding #2: two waiting bot wakes never coalesce with each other
  def test_r2_two_bot_wakes_never_coalesce(self):
    issued = self.issue_bot(label='SoloWake')
    bot = self.bot_client(issued['token'])
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    w1 = self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'your_turn'})
    self.assertEqual(w1['woken'], [self.peer.pid])
    self.clock.advance(2.1)
    self.api(bot, 'PATCH', self.path, {'expected_rev': 1, 'public': {'n': 2}})
    self.clock.advance(2.1)
    w2 = self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'state_changed'})
    self.assertEqual(w2['woken'], [self.peer.pid])

    with self.app.db.read() as c:
      batch = self.app._next_coalesce_batch(c, self.peer.pid, self.app.now(), limit=5)
      self.assertEqual(len(batch), 1)
    c1 = self.api(self.peer, 'POST', 'deliveries/claim', {'limit': 5, 'coalesce_conv': True})
    self.assertNotIn('messages', c1)
    self.assertEqual(c1['message']['widget_bot_wake']['rev'], 1)
    c2 = self.api(self.peer, 'POST', 'deliveries/claim', {'limit': 5, 'coalesce_conv': True})
    self.assertNotIn('messages', c2)
    self.assertEqual(c2['message']['widget_bot_wake']['rev'], 2)

  # 12. Rework #3378 Finding #3 & #5: offline -> active SSE transition + uniform editor fields
  def test_r2_offline_to_active_sse_and_uniform_editor_fields(self):
    issued = self.issue_bot(label='ReconBot', delivery_mode='bot_strict')
    bot = self.bot_client(issued['token'])
    editor_keys = {'last_edited_by', 'last_edited_by_kind', 'last_edited_by_bot_label', 'last_edited_at'}

    def widget_events_after(cursor):
      return [
        ev for ev in self.app.db.all('SELECT id, payload FROM events WHERE id>? ORDER BY id', (cursor,))
        if json.loads(ev['payload']).get('message_id') == self.mid
      ]

    # Issue event carries uniform editor fields.
    issue_evs = [
      json.loads(ev['payload']) for ev in self.app.db.all("SELECT payload FROM events WHERE type='widget' ORDER BY id")
      if json.loads(ev['payload']).get('message_id') == self.mid
    ]
    self.assertTrue(editor_keys <= issue_evs[-1].keys())

    # Sweep marks silent bot offline with uniform editor fields.
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    off_evs = [json.loads(e['payload']) for e in widget_events_after(cur)]
    off_ev = next(e for e in off_evs if (e.get('bot') or {}).get('status') == 'offline')
    self.assertTrue(editor_keys <= off_ev.keys())

    # Reconnect via claim emits active SSE event with uniform editor fields.
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(bot, 'POST', f'{self.path}/actions/claim?wait=0', {})
    on_evs = [json.loads(e['payload']) for e in widget_events_after(cur)]
    on_ev = next(e for e in on_evs if (e.get('bot') or {}).get('status') == 'active')
    self.assertEqual(on_ev['bot']['label'], 'ReconBot')
    self.assertTrue(editor_keys <= on_ev.keys())

    # Second cycle: reconnect via read_state emits active SSE event.
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(bot, 'GET', self.path)
    on_evs2 = [json.loads(e['payload']) for e in widget_events_after(cur)]
    self.assertTrue(any((e.get('bot') or {}).get('status') == 'active' for e in on_evs2))

  # 13. Rework #3378 Finding #4: inside-tx liveness TOCTOU across all 4 bot write handlers
  def test_r2_in_tx_liveness_toctou_persists_revoke_and_returns_401(self):
    orig_charge = self.app._charge_bot_write
    try:
      for label, setup_fn, call_fn in (
        ('patch', lambda m, b: None,
         lambda m, b: b.call('PATCH', f'/api/v1/messages/{m}/widget', {'expected_rev': 1, 'public': {'x': 1}})),
        ('chat', lambda m, b: None,
         lambda m, b: b.call('POST', f'/api/v1/messages/{m}/widget/chat', {'body': 'late'})),
        ('escalate',
         lambda m, b: (
           self.act(self.g, mid=m, key=f'esc-{m}'),
           self.api(b, 'POST', f'messages/{m}/widget/actions/claim?wait=0', {}),
         ),
         lambda m, b: b.call(
           'POST',
           f"/api/v1/messages/{m}/widget/actions/"
           f"{self.app.db.one('SELECT id FROM widget_actions WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (m,))[0]}/escalate",
           {'reason': 'late'},
         )),
        ('wake',
         lambda m, b: self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True}),
         lambda m, b: b.call('POST', f'/api/v1/messages/{m}/widget/wake',
                             {'targets': [self.peer.pid], 'reason': 'your_turn'})),
      ):
        mid = self.publish()
        issued = self.issue_bot(mid=mid, label=f'Toctou{label}', ttl_seconds=60)
        bot = self.bot_client(issued['token'])
        setup_fn(mid, bot)
        def expire_during_charge(_mid, _orig=orig_charge):
          self.clock.advance(61)
          return _orig(_mid)
        self.app._charge_bot_write = expire_during_charge
        st, res = call_fn(mid, bot)
        self.assertEqual(st, 401, (label, st, res))
        self.assertEqual(res['error'], 'invalid_bot_token', label)
        revoked_row = self.app.db.one(
          'SELECT revoked_at, revoked_reason FROM widget_bot_tokens WHERE id=?', (issued['bot']['id'],),
        )
        self.assertIsNotNone(revoked_row[0], label)
        self.assertEqual(revoked_row[1], 'expired', label)
        self.assertEqual(self.app.db.one('SELECT rev FROM widget_states WHERE message_id=?', (mid,))[0], 1, label)
        self.app._charge_bot_write = orig_charge
    finally:
      self.app._charge_bot_write = orig_charge

  # 14. Rework #3378 Finding #5: Guest widget_chat SSE parity + Guest-collaborator wake origin
  def test_r2_guest_widget_chat_sse_parity_and_guest_collab_wake_origin(self):
    wm = self.publish(allow_collab_with_bot=True)
    issued = self.issue_bot(mid=wm, label='Bot host.internal', allow_collab_with_bot=True)
    bot = self.bot_client(issued['token'])
    self.api(bot, 'POST', f'messages/{wm}/widget/chat', {'body': 'check host.internal'}, 201)

    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))
    ev_row = self.app.db.one("SELECT id, payload FROM events WHERE type='widget_chat' ORDER BY id DESC LIMIT 1")
    ev_payload = json.loads(ev_row['payload'])
    sse_upd = self.app.guest_event_updates(gp, {'type': 'widget_chat', 'payload': ev_payload})
    self.assertEqual(len(sse_upd), 1)
    sse_msg = sse_upd[0][1]
    page_msg = self.api(self.g, 'GET', f'messages/{wm}/widget/chat')['messages'][-1]
    self.assertEqual(sse_msg['sender_kind'], 'bot')
    self.assertEqual(sse_msg['bot_label'], page_msg['bot_label'])
    self.assertNotIn('host.internal', sse_msg['bot_label'])
    self.assertEqual(sse_msg['sender'], page_msg['sender'])

    # Guest collaborator edits widget state -> later restricted wake=none blocks bot wake to peer.
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.api(self.ctrl, 'PUT', f'messages/{wm}/widget/collaborators', {'everyone': True})
    self.api(self.g, 'PATCH', f'messages/{wm}/widget', {'expected_rev': 1, 'title': 'Guest Edited'})
    self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {
      'project_grants': [dict(project_id=self.pid, edit_widget_state=1, wake='none')],
    })
    self.clock.advance(2.1)
    st, res = bot.call('POST', f'/api/v1/messages/{wm}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'state_changed',
    })
    self.assertEqual(st, 403)
    self.assertEqual(res['error'], 'guest_agent_disabled')

  # 15. Rework #3378 Finding #6: downgrade_v51 cancels mid-lease claimed bot wakes
  def test_r2_downgrade_v51_cancels_claimed_bot_wake(self):
    issued = self.issue_bot(label='ClaimedWakeBot')
    bot = self.bot_client(issued['token'])
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.api(bot, 'POST', f'{self.path}/wake', {'targets': [self.peer.pid], 'reason': 'your_turn'})
    wake_mid = self.app.db.one(
      'SELECT wake_message_id FROM widget_bot_wakes WHERE widget_message_id=? ORDER BY id DESC LIMIT 1',
      (self.mid,),
    )[0]
    script = load_script('downgrade_v51')
    with tempfile.TemporaryDirectory() as tmp:
      snap, copy = Path(tmp) / 'snap.sqlite', Path(tmp) / 'copy.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, copy)
      v61_exp = Path(tmp) / 'v61_export.json'
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main(
        [str(copy), '--yes', '--force', '--export', str(copy) + '.history']), 0)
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
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes', '--force', '--export', str(v61_exp)]), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v55').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v54').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v53').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v52').main([str(copy), '--yes']), 0)
      with closing(sqlite3.connect(copy)) as raw:
        raw.execute(
          "UPDATE message_deliveries SET state='claimed', lease_id='ls_mid', lease_until=9999999999 WHERE message_id=?",
          (wake_mid,),
        )
        raw.execute(
          "UPDATE messages SET state='claimed', lease_id='ls_mid', lease_until=9999999999 WHERE id=?",
          (wake_mid,),
        )
        raw.commit()
      import io
      from contextlib import redirect_stdout
      buf = io.StringIO()
      with redirect_stdout(buf):
        self.assertEqual(script.main([str(copy)]), 0)
      with closing(sqlite3.connect(copy)) as raw:
        total_wakes = raw.execute(
          "SELECT count(*) FROM widget_bot_wakes wb JOIN messages m ON m.id=wb.wake_message_id "
          "WHERE m.state IN ('waiting','claimed') OR EXISTS ("
          "  SELECT 1 FROM message_deliveries md WHERE md.message_id=m.id AND md.state IN ('waiting','claimed')"
          ')'
        ).fetchone()[0]
      self.assertGreaterEqual(total_wakes, 1)
      self.assertIn(f'waiting bot wakes to cancel: {total_wakes}', buf.getvalue())
      self.assertEqual(script.main([str(copy), '--yes']), 0)
      with closing(sqlite3.connect(copy)) as raw:
        raw.row_factory = sqlite3.Row
        md = raw.execute(
          'SELECT state, lease_id, lease_until FROM message_deliveries WHERE message_id=?', (wake_mid,),
        ).fetchone()
        msg = raw.execute('SELECT state, lease_id, lease_until FROM messages WHERE id=?', (wake_mid,)).fetchone()
        self.assertEqual((md['state'], md['lease_id'], md['lease_until']), ('cancelled', None, None))
        self.assertEqual((msg['state'], msg['lease_id'], msg['lease_until']), ('cancelled', None, None))
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

  # 16. Micro-rework #3382: bot_fallback offline SSE (incl. zero pending actions, no dup, reconnect)
  def test_r2a_bot_fallback_offline_and_reconnect_sse(self):
    wm = self.publish()
    issued = self.issue_bot(mid=wm, label='FallbackSSE', delivery_mode='bot_fallback')
    bot = self.bot_client(issued['token'])
    editor_keys = {'last_edited_by', 'last_edited_by_kind', 'last_edited_by_bot_label', 'last_edited_at'}

    def widget_events_after(cursor):
      return [
        json.loads(ev['payload'])
        for ev in self.app.db.all("SELECT id, payload FROM events WHERE id>? AND type='widget' ORDER BY id", (cursor,))
        if json.loads(ev['payload']).get('message_id') == wm
      ]

    # Zero pending actions: first sweep logs bot_offline and emits offline SSE with editor fields.
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    off_evs = widget_events_after(cur)
    self.assertEqual(len(off_evs), 1)
    self.assertEqual(off_evs[0]['bot'], {'status': 'offline', 'label': 'FallbackSSE'})
    self.assertTrue(editor_keys <= off_evs[0].keys())
    self.assertEqual(
      self.app.db.one(
        "SELECT COUNT(*) FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=? AND event_kind='bot_offline'",
        (wm, issued['bot']['id']),
      )[0],
      1,
    )

    # Repeat sweep without new pending actions must not emit duplicate SSE or bot_offline events.
    cur2 = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.app.sweep_widget_bots()
    self.assertEqual(widget_events_after(cur2), [])
    self.assertEqual(
      self.app.db.one(
        "SELECT COUNT(*) FROM widget_bot_events WHERE widget_message_id=? AND bot_token_id=? AND event_kind='bot_offline'",
        (wm, issued['bot']['id']),
      )[0],
      1,
    )

    # Reconnect emits active SSE event.
    cur3 = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(bot, 'GET', f'messages/{wm}/widget')
    on_evs = widget_events_after(cur3)
    self.assertTrue(any(e.get('bot') == {'status': 'active', 'label': 'FallbackSSE'} for e in on_evs))
    self.assertTrue(all(editor_keys <= e.keys() for e in on_evs))

  # 17. Micro-rework #3382: quiet_action_count in widget SSE across Home & Guest projections
  def test_r2a_quiet_action_count_in_widget_sse_home_and_guest(self):
    wm = self.publish(quiet_actions=True)
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))

    def latest_widget_event_after(cursor):
      rows = [
        json.loads(ev['payload'])
        for ev in self.app.db.all("SELECT id, payload FROM events WHERE id>? AND type='widget' ORDER BY id", (cursor,))
        if json.loads(ev['payload']).get('message_id') == wm
      ]
      self.assertTrue(rows, 'expected widget SSE event')
      return rows[-1]

    def guest_proj(payload):
      upds = self.app.guest_event_updates(gp, {'type': 'widget', 'payload': payload})
      self.assertEqual(len(upds), 1)
      return upds[0][1]

    # 1) widget_bot_issue -> quiet_action_count == 0
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    issued = self.issue_bot(mid=wm, label='QuietSSE', delivery_mode='bot_strict')
    bot = self.bot_client(issued['token'])
    ev_issue = latest_widget_event_after(cur)
    self.assertEqual(ev_issue['quiet_action_count'], 0)
    self.assertEqual(guest_proj(ev_issue)['quiet_action_count'], 0)

    # Create 3 quiet actions: ack 1, reject 1, leave 1 pending -> count == 2 (1 applied + 1 pending).
    a1 = self.act(self.g, mid=wm, key='qcnt-1')[1]['action']['id']
    a2 = self.act(self.g2, mid=wm, key='qcnt-2')[1]['action']['id']
    a3 = self.act(self.o, mid=wm, key='qcnt-3')[1]['action']['id']
    self.api(bot, 'POST', f'messages/{wm}/widget/actions/claim?wait=0', {})

    # 2) widget_bot_patch (ack a1 + reject a2 + public update) -> count == 2, inline public preserved
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(2.1)
    self.api(bot, 'PATCH', f'messages/{wm}/widget', {
      'expected_rev': 1, 'public': {'tally': 1}, 'ack_actions': [a1],
      'reject_actions': [{'id': a2, 'reason': 'dup'}],
    })
    ev_patch = latest_widget_event_after(cur)
    self.assertEqual(ev_patch['quiet_action_count'], 2)
    self.assertEqual(ev_patch['public'], {'tally': 1})
    g_patch = guest_proj(ev_patch)
    self.assertEqual(g_patch['quiet_action_count'], 2)
    self.assertEqual(g_patch['public'], {'tally': 1})

    # 3) sweep_widget_bots (bot_strict rejects pending a3) -> count == 1
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    ev_sweep = latest_widget_event_after(cur)
    self.assertEqual(ev_sweep['bot']['status'], 'offline')
    self.assertEqual(ev_sweep['rejected_actions'], [a3])
    self.assertEqual(ev_sweep['quiet_action_count'], 1)
    self.assertEqual(guest_proj(ev_sweep)['quiet_action_count'], 1)

    # 4) _touch_bot_seen_in_tx (reconnect) -> count == 1
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(bot, 'GET', f'messages/{wm}/widget')
    ev_recon = latest_widget_event_after(cur)
    self.assertEqual(ev_recon['bot']['status'], 'active')
    self.assertEqual(ev_recon['quiet_action_count'], 1)
    self.assertEqual(guest_proj(ev_recon)['quiet_action_count'], 1)

    # 5) _revoke_widget_bot_in_tx (revoke) -> count == 1
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(self.ctrl, 'DELETE', f'messages/{wm}/widget/bot')
    ev_rev = latest_widget_event_after(cur)
    self.assertIsNone(ev_rev['bot'])
    self.assertEqual(ev_rev['quiet_action_count'], 1)
    self.assertEqual(guest_proj(ev_rev)['quiet_action_count'], 1)

    # 6) controller patch_widget -> count == 1
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(self.ctrl, 'PATCH', f'messages/{wm}/widget', {'expected_rev': 2, 'public': {'tally': 2}})
    ev_ctrl = latest_widget_event_after(cur)
    self.assertEqual(ev_ctrl['quiet_action_count'], 1)
    self.assertEqual(guest_proj(ev_ctrl)['quiet_action_count'], 1)

  # 18. R3a #3397 (Claude #3391 P2 #1): reject paired chat on quiet_actions widgets
  def test_r3a_quiet_action_rejects_paired_chat(self):
    # Controller-routed quiet widget
    q_ctrl = self.publish(quiet_actions=True)
    # Bot-routed quiet widget
    q_bot = self.publish(quiet_actions=True)
    self.issue_bot(mid=q_bot, label='QuietChatBot')
    for mid, label in ((q_ctrl, 'controller'), (q_bot, 'bot')):
      for idx, chat_val in enumerate(('I voted A', '')):
        st, res = self.g.call('POST', f'/api/v1/messages/{mid}/widget/actions', {
          'expected_rev': 1, 'action': 'vote', 'payload': {'choice': 'A'},
          'client_action_id': f'qchat-{label}-{idx}', 'chat': chat_val,
        })
        self.assertEqual(st, 422, (label, idx, st, res))
        self.assertEqual(res['error'], 'quiet_action_chat', (label, idx, res))
      self.assertEqual(
        self.app.db.one('SELECT COUNT(*) FROM widget_actions WHERE widget_message_id=?', (mid,))[0], 0, label,
      )
      self.assertEqual(
        self.app.db.one('SELECT COUNT(*) FROM widget_chat_messages WHERE widget_message_id=?', (mid,))[0], 0, label,
      )

  # 19. R3a #3397: monotonic bot_event_seq & bot_lifecycle flag across transitions
  def test_r3a_bot_event_seq_monotonic_and_lifecycle_flag(self):
    wm = self.publish()
    gp = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,))

    def latest_widget_event_after(cursor):
      rows = [
        json.loads(ev['payload'])
        for ev in self.app.db.all("SELECT id, payload FROM events WHERE id>? AND type='widget' ORDER BY id", (cursor,))
        if json.loads(ev['payload']).get('message_id') == wm
      ]
      self.assertTrue(rows, 'expected widget SSE event')
      return rows[-1]

    def guest_proj(payload):
      upds = self.app.guest_event_updates(gp, {'type': 'widget', 'payload': payload})
      self.assertEqual(len(upds), 1)
      return upds[0][1]

    def view_seq():
      msgs = self.api(self.ctrl, 'GET', f'conversations/{self.cid}/messages')['messages']
      msg = next(m for m in msgs if m['id'] == wm)
      return msg['widget']['bot_event_seq']

    # Initially 0 on both widget_state and _widget_views.
    self.assertEqual(self.api(self.ctrl, 'GET', f'messages/{wm}/widget')['bot_event_seq'], 0)
    self.assertEqual(view_seq(), 0)

    # 1) issue (lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    issued = self.issue_bot(mid=wm, label='SeqBot', delivery_mode='bot_strict')
    bot = self.bot_client(issued['token'])
    ev_issue = latest_widget_event_after(cur)
    s_issue = ev_issue['bot_event_seq']
    self.assertGreater(s_issue, 0)
    self.assertIs(ev_issue.get('bot_lifecycle'), True)
    self.assertEqual(guest_proj(ev_issue)['bot_event_seq'], s_issue)
    self.assertIs(guest_proj(ev_issue).get('bot_lifecycle'), True)
    self.assertEqual(self.api(self.ctrl, 'GET', f'messages/{wm}/widget')['bot_event_seq'], s_issue)
    self.assertEqual(view_seq(), s_issue)

    # 2) routine widget_bot_patch (NOT lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(2.1)
    self.api(bot, 'PATCH', f'messages/{wm}/widget', {'expected_rev': 1, 'public': {'step': 1}})
    ev_bpatch = latest_widget_event_after(cur)
    self.assertGreater(ev_bpatch['bot_event_seq'], s_issue)
    self.assertNotIn('bot_lifecycle', ev_bpatch)
    self.assertNotIn('bot_lifecycle', guest_proj(ev_bpatch))

    # 3) offline via sweep_widget_bots (lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.clock.advance(65)
    self.app.sweep_widget_bots()
    ev_off = latest_widget_event_after(cur)
    s_off = ev_off['bot_event_seq']
    self.assertGreater(s_off, ev_bpatch['bot_event_seq'])
    self.assertIs(ev_off.get('bot_lifecycle'), True)
    self.assertIs(guest_proj(ev_off).get('bot_lifecycle'), True)

    # 4) reconnect via GET (lifecycle, logs reconnected row so seq strictly advances)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(bot, 'GET', f'messages/{wm}/widget')
    ev_recon = latest_widget_event_after(cur)
    s_recon = ev_recon['bot_event_seq']
    self.assertGreater(s_recon, s_off)
    self.assertIs(ev_recon.get('bot_lifecycle'), True)
    self.assertEqual(self.api(self.ctrl, 'GET', f'messages/{wm}/widget')['bot_event_seq'], s_recon)
    self.assertEqual(view_seq(), s_recon)

    # 5) routine controller patch_widget (NOT lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(self.ctrl, 'PATCH', f'messages/{wm}/widget', {'expected_rev': 2, 'public': {'step': 2}})
    ev_cpatch = latest_widget_event_after(cur)
    self.assertEqual(ev_cpatch['bot_event_seq'], s_recon)
    self.assertNotIn('bot_lifecycle', ev_cpatch)

    # 6) routine widget_collaborators (NOT lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(self.ctrl, 'PUT', f'messages/{wm}/widget/collaborators', {'everyone': True})
    ev_collab = latest_widget_event_after(cur)
    self.assertEqual(ev_collab['bot_event_seq'], s_recon)
    self.assertNotIn('bot_lifecycle', ev_collab)

    # 7) revoke (lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.api(self.ctrl, 'DELETE', f'messages/{wm}/widget/bot')
    ev_rev = latest_widget_event_after(cur)
    s_rev = ev_rev['bot_event_seq']
    self.assertGreater(s_rev, s_recon)
    self.assertIs(ev_rev.get('bot_lifecycle'), True)

    # 8) reissue (lifecycle)
    cur = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]
    self.issue_bot(mid=wm, label='SeqBot2', delivery_mode='bot_strict')
    ev_reissue = latest_widget_event_after(cur)
    s_reissue = ev_reissue['bot_event_seq']
    self.assertGreater(s_reissue, s_rev)
    self.assertIs(ev_reissue.get('bot_lifecycle'), True)
    self.assertEqual(self.api(self.ctrl, 'GET', f'messages/{wm}/widget')['bot_event_seq'], s_reissue)
    self.assertEqual(view_seq(), s_reissue)
    self.assertTrue(s_issue < s_off < s_recon < s_rev < s_reissue)

  # 20. Task #376 R2 (#3576): next-hop guest-authority preservation on wake replies & actions
  def test_r2_next_hop_guest_authority_on_wake_replies_and_actions(self):
    from lyra_server.messaging import _WAITING_CANDIDATES_SQL

    def claim_now(agent_client):
      return self.api(agent_client, 'POST', 'deliveries/claim?wait=0', {})

    def ack_claim(agent_client, claimed):
      self.api(agent_client, 'POST', f"deliveries/{claimed['lease_id']}/delivered", {})

    # Setup: peer advertises widget_bot_wakes_v1; ctrl initially does NOT advertise guest_widget_actions.
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True})

    # 1. Plain-text wake reply suppression (group chat reply endpoint + messages reply_to_id + agent_agent DM).
    wm_wake = self.publish()
    bot_wake_only = self.bot_client(self.issue_bot(
      mid=wm_wake, label='WakeOnlyBot', scopes=['read_state', 'write_public', 'wake_agents'],
    )['token'])
    w_res = self.api(bot_wake_only, 'POST', f'messages/{wm_wake}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    self.assertEqual(w_res['woken'], [self.peer.pid])
    c_wake = claim_now(self.peer)
    self.assertIsNotNone(c_wake['message'])
    self.assertEqual(c_wake['message']['authority'], 'guest')
    wmid1 = c_wake['message']['id']

    # Group reply via /messages/<wake_mid>/reply and /conversations/<cid>/messages with reply_to_id -> 0 ctrl deliveries.
    r_reply = self.api(self.peer, 'POST', f'messages/{wmid1}/reply', {
      'body': 'Holding steady, ＠ctrl',
    })['message']
    self.assertEqual(r_reply['state'], 'delivered')
    self.assertEqual(r_reply['deliveries'], [])
    r_conv = self.api(self.peer, 'POST', f'conversations/{self.cid}/messages', {
      'body': 'Second comment without mentions', 'reply_to_id': wmid1,
    })['message']
    self.assertEqual(r_conv['state'], 'delivered')
    self.assertEqual(r_conv['deliveries'], [])
    self.assertIsNone(claim_now(self.ctrl)['message'])

    # agent_agent DM wake reply also posts delivered with zero controller delivery.
    dm_seed = self.api(self.ctrl, 'POST', 'messages', {
      'to': self.peer.handle, 'body': 'Open DM for widget',
    })['message']
    dm_cid = dm_seed['conversation_id']
    ack_claim(self.peer, claim_now(self.peer))
    wm_dm = self.publish(cid=dm_cid)
    ack_claim(self.peer, claim_now(self.peer))
    bot_dm = self.bot_client(self.issue_bot(
      mid=wm_dm, label='DmWakeBot', scopes=['read_state', 'wake_agents'],
    )['token'])
    self.api(bot_dm, 'POST', f'messages/{wm_dm}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'input_needed',
    })
    c_dm_wake = claim_now(self.peer)
    self.assertIsNotNone(c_dm_wake['message'].get('widget_bot_wake'))
    dm_wmid = c_dm_wake['message']['id']
    r_dm = self.api(self.peer, 'POST', f'messages/{dm_wmid}/reply', {
      'body': 'DM wake reply without waking controller',
    })['message']
    self.assertEqual(r_dm['state'], 'delivered')
    self.assertIsNone(claim_now(self.ctrl)['message'])
    ack_claim(self.peer, c_dm_wake)

    # 2. Bound action after wake on wake_agents-only bot:
    #    - ctrl lacks guest_widget_actions -> 409 controller_unavailable & zero deliveries.
    st, err = self.act(self.peer, mid=wm_wake, expected_rev=1, action='call', key='wake-only-fail')
    self.assertEqual(st, 409, err)
    self.assertEqual(err['error'], 'controller_unavailable')
    self.assertIsNone(claim_now(self.ctrl)['message'])

    #    - ctrl advertises guest_widget_actions -> 202, effective_tier='guest', authority='guest'.
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    st, act1 = self.act(self.peer, mid=wm_wake, expected_rev=1, action='call', key='wake-only-1')
    self.assertEqual(st, 202, act1)
    aid1 = act1['action']['id']
    self.assertEqual(self.app.db.one('SELECT authority FROM widget_actions WHERE id=?', (aid1,))[0], 'guest')
    cand = self.app.db.one(
      f'SELECT effective_tier FROM ({_WAITING_CANDIDATES_SQL}) WHERE msg_id=?',
      (self.ctrl.pid, self.app.now(), self.ctrl.pid, self.app.now(), act1['action']['action_message_id']),
    )
    self.assertEqual(cand['effective_tier'], 'guest')
    c_ctrl1 = claim_now(self.ctrl)
    self.assertIsNotNone(c_ctrl1['message'])
    self.assertEqual(c_ctrl1['message']['authority'], 'guest')
    self.assertEqual(c_ctrl1['message']['widget_action']['authority'], 'guest')
    self.assertEqual(c_ctrl1['message']['progress_audience'], 'coarse')
    ack_claim(self.ctrl, c_ctrl1)

    #    - Post-ack idempotent retry (after peer acks wake) keeps authority='guest'.
    ack_claim(self.peer, c_wake)
    st, act1_dup = self.act(self.peer, mid=wm_wake, expected_rev=1, action='call', key='wake-only-1')
    self.assertEqual(st, 202, act1_dup)
    self.assertEqual(act1_dup['action']['id'], aid1)
    self.assertEqual(self.app.db.one('SELECT authority FROM widget_actions WHERE id=?', (aid1,))[0], 'guest')
    #    - Exact-rev fresh action after wake ack (md.delivered_at IS NOT NULL, wb.rev == w['rev']) keeps authority='guest'.
    wm_postack = self.publish()
    bot_postack = self.bot_client(self.issue_bot(
      mid=wm_postack, label='PostAckBot', scopes=['read_state', 'wake_agents'],
    )['token'])
    self.api(bot_postack, 'POST', f'messages/{wm_postack}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    ack_claim(self.peer, claim_now(self.peer))
    st, act1_postack = self.act(self.peer, mid=wm_postack, expected_rev=1, action='check', key='wake-only-postack')
    self.assertEqual(st, 202, act1_postack)
    c_postack = claim_now(self.ctrl)
    self.assertEqual(c_postack['message']['authority'], 'guest')
    self.assertEqual(c_postack['message']['widget_action']['authority'], 'guest')
    ack_claim(self.ctrl, c_postack)

    # 3. Originating Guest guest_can_wake enforcement on next-hop controller route (applied_rev guest origin).
    wm_gorig = self.publish()
    st, g_act = self.act(self.g, mid=wm_gorig, expected_rev=1, action='join', key='g-orig-1')
    self.assertEqual(st, 202, g_act)
    ack_claim(self.ctrl, claim_now(self.ctrl))
    self.api(self.ctrl, 'PATCH', f'messages/{wm_gorig}/widget', {
      'expected_rev': 1, 'ack_actions': [g_act['action']['id']], 'public': {'n': 1},
    })
    bot_gorig = self.bot_client(self.issue_bot(
      mid=wm_gorig, label='GuestOrigBot', scopes=['read_state', 'wake_agents'],
    )['token'])
    self.api(bot_gorig, 'POST', f'messages/{wm_gorig}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_gorig_wake = claim_now(self.peer)
    self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {
      'project_grants': [dict(project_id=self.pid, edit_widget_state=1, wake='none')],
    })
    try:
      st, err_g = self.act(self.peer, mid=wm_gorig, expected_rev=2, action='call', key='g-orig-blocked')
      self.assertEqual(st, 403, err_g)
      self.assertEqual(err_g['error'], 'guest_agent_disabled')
      self.assertIsNone(claim_now(self.ctrl)['message'])
    finally:
      self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {
        'project_grants': [dict(project_id=self.pid, edit_widget_state=1, wake='all')],
      })
    ack_claim(self.peer, c_gorig_wake)

    # 4. Bound action after wake on bot_fallback while offline + active bot_strict + escalate.
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    wm_fb = self.publish()
    bot_fb = self.bot_client(self.issue_bot(
      mid=wm_fb, label='FbWakeBot', delivery_mode='bot_fallback',
      scopes=['read_state', 'write_public', 'consume_actions', 'wake_agents'],
    )['token'])
    self.api(bot_fb, 'POST', f'messages/{wm_fb}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_fb_wake = claim_now(self.peer)
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True})
    st, err_fb = self.act(self.peer, mid=wm_fb, expected_rev=1, action='call', key='fb-off-fail')
    self.assertEqual(st, 409, err_fb)
    self.assertEqual(err_fb['error'], 'controller_unavailable')
    self.assertIsNone(claim_now(self.ctrl)['message'])
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    st, act_fb = self.act(self.peer, mid=wm_fb, expected_rev=1, action='call', key='fb-off-ok')
    self.assertEqual(st, 202, act_fb)
    c_fb_ctrl = claim_now(self.ctrl)
    self.assertEqual(c_fb_ctrl['message']['authority'], 'guest')
    self.assertEqual(c_fb_ctrl['message']['widget_action']['authority'], 'guest')
    ack_claim(self.ctrl, c_fb_ctrl)
    ack_claim(self.peer, c_fb_wake)

    # bot_fallback offline sweep also enforces guest_widget_actions on queued bot-woken actions.
    wm_fbs = self.publish()
    bot_fbs = self.bot_client(self.issue_bot(
      mid=wm_fbs, label='FbSweepBot', delivery_mode='bot_fallback',
      scopes=['read_state', 'write_public', 'consume_actions', 'wake_agents'],
    )['token'])
    self.api(bot_fbs, 'POST', f'messages/{wm_fbs}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_fbs_wake = claim_now(self.peer)
    st, act_fbs = self.act(self.peer, mid=wm_fbs, expected_rev=1, action='call', key='fbs-sweep-1')
    self.assertEqual(st, 202, act_fbs)
    self.assertTrue(act_fbs['action']['waiting_for_bot'])
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True})
    self.app.sweep_widget_bots()
    self.assertEqual(
      self.app.db.one('SELECT status, reason FROM widget_actions WHERE id=?', (act_fbs['action']['id'],))[:],
      ('rejected', 'Widget controller is unavailable'),
    )
    self.assertIsNone(claim_now(self.ctrl)['message'])
    ack_claim(self.peer, c_fbs_wake)

    # Active bot_strict with consume_actions -> routed to bot with authority='guest', zero ctrl deliveries;
    # and escalating that bot-woken action enforces guest_widget_actions & preserves guest authority.
    wm_strict = self.publish()
    bot_strict = self.bot_client(self.issue_bot(
      mid=wm_strict, label='StrictWakeBot', delivery_mode='bot_strict',
      scopes=['read_state', 'write_public', 'consume_actions', 'escalate_actions', 'wake_agents'],
    )['token'])
    self.api(bot_strict, 'POST', f'messages/{wm_strict}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_strict_wake = claim_now(self.peer)
    st, act_strict = self.act(self.peer, mid=wm_strict, expected_rev=1, action='raise', key='strict-1')
    self.assertEqual(st, 202, act_strict)
    self.assertTrue(act_strict['action']['waiting_for_bot'])
    self.assertIsNone(act_strict['action']['action_message_id'])
    self.assertEqual(
      self.app.db.one('SELECT delivery_target, authority FROM widget_actions WHERE id=?',
                      (act_strict['action']['id'],))[:],
      ('bot', 'guest'),
    )
    self.assertIsNone(claim_now(self.ctrl)['message'])
    claimed_bot = self.api(bot_strict, 'POST', f'messages/{wm_strict}/widget/actions/claim?wait=0', {})
    self.assertEqual(claimed_bot['actions'][0]['id'], act_strict['action']['id'])
    self.checkin_caps(self.ctrl, {'images': True})
    st_esc, err_esc = bot_strict.call(
      'POST', f"/api/v1/messages/{wm_strict}/widget/actions/{act_strict['action']['id']}/escalate",
      {'reason': 'judge'},
    )
    self.assertEqual(st_esc, 409, err_esc)
    self.assertEqual(err_esc['error'], 'controller_unavailable')
    self.assertIsNone(claim_now(self.ctrl)['message'])
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    self.api(bot_strict, 'POST', f"messages/{wm_strict}/widget/actions/{act_strict['action']['id']}/escalate",
             {'reason': 'judge'})
    c_esc_ctrl = claim_now(self.ctrl)
    self.assertEqual(c_esc_ctrl['message']['authority'], 'guest')
    self.assertEqual(c_esc_ctrl['message']['widget_action']['authority'], 'guest')
    ack_claim(self.ctrl, c_esc_ctrl)
    ack_claim(self.peer, c_strict_wake)

    # 5. Advanced-rev in-flight wake (rev advances while wake delivery is claimed/unacked) + post-ack retry.
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    wm_adv = self.publish()
    bot_adv = self.bot_client(self.issue_bot(
      mid=wm_adv, label='AdvWakeBot', scopes=['read_state', 'wake_agents'],
    )['token'])
    self.api(bot_adv, 'POST', f'messages/{wm_adv}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_adv_wake = claim_now(self.peer)
    self.api(self.ctrl, 'PATCH', f'messages/{wm_adv}/widget', {'expected_rev': 1, 'public': {'n': 2}})
    st, act_adv = self.act(self.peer, mid=wm_adv, expected_rev=2, action='fold', key='adv-1')
    self.assertEqual(st, 202, act_adv)
    self.assertEqual(self.app.db.one('SELECT authority FROM widget_actions WHERE id=?',
                                     (act_adv['action']['id'],))[0], 'guest')
    c_adv_ctrl = claim_now(self.ctrl)
    self.assertEqual(c_adv_ctrl['message']['authority'], 'guest')
    self.assertEqual(c_adv_ctrl['message']['widget_action']['authority'], 'guest')
    ack_claim(self.ctrl, c_adv_ctrl)
    ack_claim(self.peer, c_adv_wake)
    st, act_adv_dup = self.act(self.peer, mid=wm_adv, expected_rev=2, action='fold', key='adv-1')
    self.assertEqual(st, 202, act_adv_dup)
    self.assertEqual(act_adv_dup['action']['id'], act_adv['action']['id'])
    self.assertEqual(self.app.db.one('SELECT authority FROM widget_actions WHERE id=?',
                                     (act_adv['action']['id'],))[0], 'guest')

    # 6. Ordinary non-woken agent action on an agent-authored widget stays unchanged (authority=None).
    wm_plain = self.publish()
    self.checkin_caps(self.ctrl, {'images': True})
    st, act_plain = self.act(self.peer, mid=wm_plain, expected_rev=1, action='vote', key='plain-1')
    self.assertEqual(st, 202, act_plain)
    self.assertIsNone(self.app.db.one('SELECT authority FROM widget_actions WHERE id=?',
                                      (act_plain['action']['id'],))[0])
    cand_plain = self.app.db.one(
      f'SELECT effective_tier FROM ({_WAITING_CANDIDATES_SQL}) WHERE msg_id=?',
      (self.ctrl.pid, self.app.now(), self.ctrl.pid, self.app.now(), act_plain['action']['action_message_id']),
    )
    self.assertEqual(cand_plain['effective_tier'], 'agent')
    c_plain = claim_now(self.ctrl)
    self.assertIsNotNone(c_plain['message'])
    self.assertNotIn('authority', c_plain['message'])
    self.assertNotIn('authority', c_plain['message']['widget_action'])
    self.assertEqual(c_plain['message']['progress_audience'], 'private')
    ack_claim(self.ctrl, c_plain)

  # 21. Task #376 R3 (#3608): immutable action provenance, fail-closed conversion, multi-hop & positive control
  def test_r3_action_provenance_fail_closed_multihop_and_positive_control(self):
    def claim_now(agent_client):
      return self.api(agent_client, 'POST', 'deliveries/claim?wait=0', {})

    def ack_claim(agent_client, claimed):
      self.api(agent_client, 'POST', f"deliveries/{claimed['lease_id']}/delivered", {})

    def set_guest_wake(mode):
      self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {
        'project_grants': [dict(project_id=self.pid, edit_widget_state=1, wake=mode)],
      })

    def get_prov(mid, aid):
      row = self.app.db.one(
        'SELECT bot_token_id, detail_json FROM widget_bot_events '
        "WHERE widget_message_id=? AND event_kind='action_provenance' AND idempotency_key=?",
        (mid, f'action_provenance:{aid}'),
      )
      self.assertIsNotNone(row)
      self.assertEqual(row['bot_token_id'], 0)
      return json.loads(row['detail_json'])

    def view_bot_seq(mid):
      msgs = self.api(self.ctrl, 'GET', f'conversations/{self.cid}/messages')['messages']
      return next(m for m in msgs if m['id'] == mid)['widget']['bot_event_seq']

    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})

    # (a.1) Dennis's exact advanced-rev + acked-wake + Guest-revoked repro on bot escalation.
    wm_esc = self.publish()
    bot_esc = self.bot_client(self.issue_bot(
      mid=wm_esc, label='EscProvBot', delivery_mode='bot_strict',
      scopes=['read_state', 'write_public', 'consume_actions', 'escalate_actions', 'wake_agents'],
    )['token'])
    st, g_a0 = self.act(self.g, mid=wm_esc, expected_rev=1, action='join', key='r3-esc-g0')
    self.assertEqual(st, 202, g_a0)
    self.api(bot_esc, 'POST', f'messages/{wm_esc}/widget/actions/claim?wait=0', {})
    self.clock.advance(2.1)
    self.api(bot_esc, 'PATCH', f'messages/{wm_esc}/widget', {
      'expected_rev': 1, 'ack_actions': [g_a0['action']['id']], 'public': {'n': 1},
    })
    self.clock.advance(2.1)
    self.api(bot_esc, 'POST', f'messages/{wm_esc}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    wake_ev = self.app.db.one(
      "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='wake' ORDER BY id DESC LIMIT 1",
      (wm_esc,),
    )
    self.assertEqual(json.loads(wake_ev['detail_json'])['guest_origins'], [self.g.pid])
    c_wake_esc = claim_now(self.peer)
    # Advance rev while wake is in-flight (rev 2 -> 3).
    self.api(self.ctrl, 'PATCH', f'messages/{wm_esc}/widget', {'expected_rev': 2, 'public': {'n': 2}})
    seq_before = self.api(self.ctrl, 'GET', f'messages/{wm_esc}/widget')['bot_event_seq']
    self.assertEqual(view_bot_seq(wm_esc), seq_before)
    st, act_esc = self.act(self.peer, mid=wm_esc, expected_rev=3, action='call', key='r3-esc-p1')
    self.assertEqual(st, 202, act_esc)
    aid_esc = act_esc['action']['id']
    prov_esc = get_prov(wm_esc, aid_esc)
    self.assertEqual(prov_esc['action_id'], aid_esc)
    self.assertEqual(prov_esc['expected_rev'], 3)
    self.assertTrue(prov_esc['from_bot_wake'])
    self.assertFalse(prov_esc['is_guest_author'])
    self.assertEqual(prov_esc['wake_revs'], [2])
    self.assertEqual(prov_esc['guest_origins'], [self.g.pid])
    # action_provenance must NOT alter _bot_event_seq in widget_state or _widget_views.
    self.assertEqual(self.api(self.ctrl, 'GET', f'messages/{wm_esc}/widget')['bot_event_seq'], seq_before)
    self.assertEqual(view_bot_seq(wm_esc), seq_before)
    # Bot idempotency_key using the same string must never collide with bot_token_id=0 provenance row.
    self.clock.advance(2.1)
    self.api(bot_esc, 'PATCH', f'messages/{wm_esc}/widget', {
      'expected_rev': 3, 'public': {'n': 3}, 'idempotency_key': f'action_provenance:{aid_esc}',
    })
    # Acknowledge wake (md.delivered_at IS NOT NULL), claim action, advance rev again (4 -> 5), then revoke Guest.
    ack_claim(self.peer, c_wake_esc)
    self.api(bot_esc, 'POST', f'messages/{wm_esc}/widget/actions/claim?wait=0', {})
    self.api(self.ctrl, 'PATCH', f'messages/{wm_esc}/widget', {'expected_rev': 4, 'public': {'n': 4}})
    set_guest_wake('none')
    try:
      self.clock.advance(2.1)
      st_e, err_e = bot_esc.call(
        'POST', f'/api/v1/messages/{wm_esc}/widget/actions/{aid_esc}/escalate', {'reason': 'judge'},
      )
      self.assertEqual(st_e, 403, err_e)
      self.assertEqual(err_e['error'], 'guest_agent_disabled')
      self.assertIsNone(claim_now(self.ctrl)['message'])
    finally:
      set_guest_wake('all')

    # (a.2) Same advanced-rev + acked-wake + Guest-revoked repro on offline bot_fallback sweep.
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    wm_fb = self.publish()
    bot_fb = self.bot_client(self.issue_bot(
      mid=wm_fb, label='FbProvBot', delivery_mode='bot_fallback',
      scopes=['read_state', 'write_public', 'consume_actions', 'wake_agents'],
    )['token'])
    st, g_fb = self.act(self.g, mid=wm_fb, expected_rev=1, action='join', key='r3-fb-g0')
    self.assertEqual(st, 202, g_fb)
    self.api(bot_fb, 'POST', f'messages/{wm_fb}/widget/actions/claim?wait=0', {})
    self.clock.advance(2.1)
    self.api(bot_fb, 'PATCH', f'messages/{wm_fb}/widget', {
      'expected_rev': 1, 'ack_actions': [g_fb['action']['id']], 'public': {'n': 1},
    })
    self.clock.advance(2.1)
    self.api(bot_fb, 'POST', f'messages/{wm_fb}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_wake_fb = claim_now(self.peer)
    self.api(self.ctrl, 'PATCH', f'messages/{wm_fb}/widget', {'expected_rev': 2, 'public': {'n': 2}})
    st, act_fb = self.act(self.peer, mid=wm_fb, expected_rev=3, action='call', key='r3-fb-p1')
    self.assertEqual(st, 202, act_fb)
    aid_fb = act_fb['action']['id']
    self.assertEqual(get_prov(wm_fb, aid_fb)['guest_origins'], [self.g.pid])
    ack_claim(self.peer, c_wake_fb)
    self.api(self.ctrl, 'PATCH', f'messages/{wm_fb}/widget', {'expected_rev': 3, 'public': {'n': 3}})
    set_guest_wake('none')
    try:
      self.clock.advance(65)
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      self.app.sweep_widget_bots()
      self.assertEqual(
        self.app.db.one('SELECT status, reason FROM widget_actions WHERE id=?', (aid_fb,))[:],
        ('rejected', 'Agent wakeup permission revoked'),
      )
      self.assertIsNone(claim_now(self.ctrl)['message'])
    finally:
      set_guest_wake('all')

    # (b) Missing and malformed action_provenance fail closed on BOTH escalation and bot_fallback sweep.
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    wm_bad_esc = self.publish()
    bot_bad_esc = self.bot_client(self.issue_bot(
      mid=wm_bad_esc, label='BadProvEsc', delivery_mode='bot_strict',
      scopes=['read_state', 'write_public', 'consume_actions', 'escalate_actions', 'wake_agents'],
    )['token'])
    self.api(bot_bad_esc, 'POST', f'messages/{wm_bad_esc}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_bad_e = claim_now(self.peer)
    st, act_be = self.act(self.peer, mid=wm_bad_esc, expected_rev=1, action='call', key='r3-bad-e1')
    self.assertEqual(st, 202, act_be)
    aid_be = act_be['action']['id']
    self.api(bot_bad_esc, 'POST', f'messages/{wm_bad_esc}/widget/actions/claim?wait=0', {})
    # Corrupt detail_json in multiple malformed ways, then delete row completely.
    for bad_json in (
      '{not-json',
      json.dumps({'action_id': aid_be + 1, 'guest_origins': [], 'wake_revs': [1]}),
      json.dumps({'action_id': aid_be, 'wake_revs': [1]}),
      json.dumps({'action_id': aid_be, 'guest_origins': [True], 'wake_revs': [1]}),
      json.dumps({'action_id': aid_be, 'guest_origins': [], 'wake_revs': 'bad'}),
    ):
      with self.app.db.tx() as c:
        c.execute(
          "UPDATE widget_bot_events SET detail_json=? WHERE widget_message_id=? AND idempotency_key=?",
          (bad_json, wm_bad_esc, f'action_provenance:{aid_be}'),
        )
      self.clock.advance(2.1)
      st_m, err_m = bot_bad_esc.call(
        'POST', f'/api/v1/messages/{wm_bad_esc}/widget/actions/{aid_be}/escalate', {'reason': 'check'},
      )
      self.assertEqual(st_m, 403, (bad_json, err_m))
      self.assertEqual(err_m['error'], 'guest_agent_disabled')
      self.assertIsNone(claim_now(self.ctrl)['message'])
    with self.app.db.tx() as c:
      c.execute(
        "DELETE FROM widget_bot_events WHERE widget_message_id=? AND event_kind='action_provenance' AND idempotency_key=?",
        (wm_bad_esc, f'action_provenance:{aid_be}'),
      )
    self.clock.advance(2.1)
    st_del, err_del = bot_bad_esc.call(
      'POST', f'/api/v1/messages/{wm_bad_esc}/widget/actions/{aid_be}/escalate', {'reason': 'missing'},
    )
    self.assertEqual(st_del, 403, err_del)
    self.assertEqual(err_del['error'], 'guest_agent_disabled')
    self.assertIsNone(claim_now(self.ctrl)['message'])
    ack_claim(self.peer, c_bad_e)

    # Missing & malformed provenance on bot_fallback sweep.
    for mode_label, corrupt_fn in (
      ('missing', lambda c, mid, aid: c.execute(
        "DELETE FROM widget_bot_events WHERE widget_message_id=? AND event_kind='action_provenance' AND idempotency_key=?",
        (mid, f'action_provenance:{aid}'),
      )),
      ('malformed', lambda c, mid, aid: c.execute(
        "UPDATE widget_bot_events SET detail_json='{bad' WHERE widget_message_id=? AND idempotency_key=?",
        (mid, f'action_provenance:{aid}'),
      )),
    ):
      self.clock.advance(65)
      self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      wm_bf = self.publish()
      bot_bf = self.bot_client(self.issue_bot(
        mid=wm_bf, label='BadFb_' + mode_label, delivery_mode='bot_fallback',
        scopes=['read_state', 'write_public', 'consume_actions', 'wake_agents'],
      )['token'])
      self.api(bot_bf, 'POST', f'messages/{wm_bf}/widget/wake', {
        'targets': [self.peer.pid], 'reason': 'your_turn',
      })
      c_bf = claim_now(self.peer)
      st, act_bf = self.act(self.peer, mid=wm_bf, expected_rev=1, action='call', key='r3-bf-' + mode_label)
      self.assertEqual(st, 202, act_bf)
      aid_bf = act_bf['action']['id']
      with self.app.db.tx() as c:
        corrupt_fn(c, wm_bf, aid_bf)
      self.clock.advance(65)
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      self.app.sweep_widget_bots()
      self.assertEqual(
        self.app.db.one('SELECT status, reason FROM widget_actions WHERE id=?', (aid_bf,))[:],
        ('rejected', 'Agent wakeup permission revoked'),
        mode_label,
      )
      self.assertIsNone(claim_now(self.ctrl)['message'])
      ack_claim(self.peer, c_bf)

    # (c) Multi-hop transitive provenance: Guest action -> applied rev 2 -> wake peer -> peer guest-authority
    #     action A1 applied rev 3 -> next wake rev 3 -> action A2 -> rev advances + wake acked + Guest revoked -> blocked.
    self.clock.advance(65)
    self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
    self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
    wm_mh = self.publish()
    bot_mh = self.bot_client(self.issue_bot(
      mid=wm_mh, label='MultiHopBot', delivery_mode='bot_fallback',
      scopes=['read_state', 'write_public', 'consume_actions', 'escalate_actions', 'wake_agents'],
    )['token'])
    # Hop 0: Guest acts at rev 1 -> bot applies -> rev 2.
    st, mh_g0 = self.act(self.g, mid=wm_mh, expected_rev=1, action='deal', key='r3-mh-g0')
    self.assertEqual(st, 202, mh_g0)
    self.api(bot_mh, 'POST', f'messages/{wm_mh}/widget/actions/claim?wait=0', {})
    self.clock.advance(2.1)
    self.api(bot_mh, 'PATCH', f'messages/{wm_mh}/widget', {
      'expected_rev': 1, 'ack_actions': [mh_g0['action']['id']], 'public': {'hop': 1},
    })
    # Hop 1: Bot wakes peer at rev 2 -> peer (agent!) submits A1 -> bot applies A1 -> rev 3.
    self.clock.advance(2.1)
    self.api(bot_mh, 'POST', f'messages/{wm_mh}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    c_mh1 = claim_now(self.peer)
    st, mh_a1 = self.act(self.peer, mid=wm_mh, expected_rev=2, action='bet', key='r3-mh-a1')
    self.assertEqual(st, 202, mh_a1)
    self.assertEqual(get_prov(wm_mh, mh_a1['action']['id'])['guest_origins'], [self.g.pid])
    ack_claim(self.peer, c_mh1)
    self.api(bot_mh, 'POST', f'messages/{wm_mh}/widget/actions/claim?wait=0', {})
    self.clock.advance(2.1)
    self.api(bot_mh, 'PATCH', f'messages/{wm_mh}/widget', {
      'expected_rev': 2, 'ack_actions': [mh_a1['action']['id']], 'public': {'hop': 2},
    })
    # Transitive check at rev 3 (where only agent-actor A1 was applied!): revoking Guest blocks the next wake too.
    set_guest_wake('none')
    try:
      self.clock.advance(2.1)
      st_w3, err_w3 = bot_mh.call('POST', f'/api/v1/messages/{wm_mh}/widget/wake', {
        'targets': [self.peer.pid], 'reason': 'your_turn',
      })
      self.assertEqual(st_w3, 403, err_w3)
      self.assertEqual(err_w3['error'], 'guest_agent_disabled')
    finally:
      set_guest_wake('all')
    # Hop 2: Re-enabled Guest allows rev-3 wake, which records transitive guest_origins=[self.g.pid].
    self.clock.advance(2.1)
    self.api(bot_mh, 'POST', f'messages/{wm_mh}/widget/wake', {
      'targets': [self.peer.pid], 'reason': 'your_turn',
    })
    wake3_ev = self.app.db.one(
      "SELECT detail_json FROM widget_bot_events WHERE widget_message_id=? AND event_kind='wake' ORDER BY id DESC LIMIT 1",
      (wm_mh,),
    )
    self.assertEqual(json.loads(wake3_ev['detail_json'])['guest_origins'], [self.g.pid])
    c_mh2 = claim_now(self.peer)
    st, mh_a2 = self.act(self.peer, mid=wm_mh, expected_rev=3, action='call', key='r3-mh-a2')
    self.assertEqual(st, 202, mh_a2)
    aid_mh2 = mh_a2['action']['id']
    self.assertEqual(get_prov(wm_mh, aid_mh2)['guest_origins'], [self.g.pid])
    ack_claim(self.peer, c_mh2)
    self.api(bot_mh, 'POST', f'messages/{wm_mh}/widget/actions/claim?wait=0', {})
    self.api(self.ctrl, 'PATCH', f'messages/{wm_mh}/widget', {'expected_rev': 3, 'public': {'hop': 3}})
    set_guest_wake('none')
    try:
      # Escalation fails closed (403) AND subsequent offline bot_fallback sweep rejects with 0 ctrl deliveries.
      self.clock.advance(2.1)
      st_me, err_me = bot_mh.call(
        'POST', f'/api/v1/messages/{wm_mh}/widget/actions/{aid_mh2}/escalate', {'reason': 'judge'},
      )
      self.assertEqual(st_me, 403, err_me)
      self.assertEqual(err_me['error'], 'guest_agent_disabled')
      self.assertIsNone(claim_now(self.ctrl)['message'])
      self.clock.advance(65)
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      self.app.sweep_widget_bots()
      self.assertEqual(
        self.app.db.one('SELECT status, reason FROM widget_actions WHERE id=?', (aid_mh2,))[:],
        ('rejected', 'Agent wakeup permission revoked'),
      )
      self.assertIsNone(claim_now(self.ctrl)['message'])
    finally:
      set_guest_wake('all')

    # (d) Owner/agent-only wake (explicit guest_origins=[]) positive control on both escalate and bot_fallback sweep.
    set_guest_wake('none')
    try:
      # Escalation positive control.
      self.clock.advance(65)
      self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      wm_pos_e = self.publish()
      bot_pos_e = self.bot_client(self.issue_bot(
        mid=wm_pos_e, label='PosEscBot', delivery_mode='bot_strict',
        scopes=['read_state', 'write_public', 'consume_actions', 'escalate_actions', 'wake_agents'],
      )['token'])
      self.api(bot_pos_e, 'POST', f'messages/{wm_pos_e}/widget/wake', {
        'targets': [self.peer.pid], 'reason': 'your_turn',
      })
      c_pe = claim_now(self.peer)
      st, act_pe = self.act(self.peer, mid=wm_pos_e, expected_rev=1, action='check', key='r3-pos-e1')
      self.assertEqual(st, 202, act_pe)
      aid_pe = act_pe['action']['id']
      self.assertEqual(get_prov(wm_pos_e, aid_pe)['guest_origins'], [])
      ack_claim(self.peer, c_pe)
      self.api(bot_pos_e, 'POST', f'messages/{wm_pos_e}/widget/actions/claim?wait=0', {})
      self.api(self.ctrl, 'PATCH', f'messages/{wm_pos_e}/widget', {'expected_rev': 1, 'public': {'n': 1}})
      self.clock.advance(2.1)
      self.api(bot_pos_e, 'POST', f'messages/{wm_pos_e}/widget/actions/{aid_pe}/escalate', {'reason': 'ok'})
      c_ctrl_pe = claim_now(self.ctrl)
      self.assertIsNotNone(c_ctrl_pe['message'])
      self.assertEqual(c_ctrl_pe['message']['authority'], 'guest')
      self.assertEqual(c_ctrl_pe['message']['widget_action']['authority'], 'guest')
      ack_claim(self.ctrl, c_ctrl_pe)

      # Offline bot_fallback sweep positive control.
      self.clock.advance(65)
      self.checkin_caps(self.peer, {'widget_bot_wakes_v1': True})
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      wm_pos_fb = self.publish()
      bot_pos_fb = self.bot_client(self.issue_bot(
        mid=wm_pos_fb, label='PosFbBot', delivery_mode='bot_fallback',
        scopes=['read_state', 'write_public', 'consume_actions', 'wake_agents'],
      )['token'])
      self.api(bot_pos_fb, 'POST', f'messages/{wm_pos_fb}/widget/wake', {
        'targets': [self.peer.pid], 'reason': 'your_turn',
      })
      c_pfb = claim_now(self.peer)
      st, act_pfb = self.act(self.peer, mid=wm_pos_fb, expected_rev=1, action='check', key='r3-pos-fb1')
      self.assertEqual(st, 202, act_pfb)
      aid_pfb = act_pfb['action']['id']
      self.assertEqual(get_prov(wm_pos_fb, aid_pfb)['guest_origins'], [])
      ack_claim(self.peer, c_pfb)
      self.api(self.ctrl, 'PATCH', f'messages/{wm_pos_fb}/widget', {'expected_rev': 1, 'public': {'n': 1}})
      self.clock.advance(65)
      self.checkin_caps(self.ctrl, {'images': True, 'guest_widget_actions': True})
      self.app.sweep_widget_bots()
      c_ctrl_pfb = claim_now(self.ctrl)
      self.assertIsNotNone(c_ctrl_pfb['message'])
      self.assertEqual(c_ctrl_pfb['message']['authority'], 'guest')
      self.assertEqual(c_ctrl_pfb['message']['widget_action']['authority'], 'guest')
      ack_claim(self.ctrl, c_ctrl_pfb)
    finally:
      set_guest_wake('all')


if __name__ == '__main__':
  unittest.main()
