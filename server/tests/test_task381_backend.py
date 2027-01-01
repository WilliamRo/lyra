"""Task #381 Stage 1: Curated widget names (Schema v57), rename RBAC/SSE/audit, conv list, Ctrl+K search, pins, Atrium & MCP."""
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

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.web import GUEST_API, GUEST_SHELL_API, WIDGET_BOT_API, h_conv_widgets_list, h_widget_rename, h_widgets_search  # noqa: E402
from schema_fixtures import as_v56  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import TRUSTED_HOME, _GuestFederationBase, _read_sse_until  # noqa: E402
from test_server import Client, PASSWORD as GUEST_PASSWORD  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


class _Task381Base(_GuestFederationBase):
  def _send_widget(self, actor, cid, title='Widget', *, mode='live', controller=None,
                   body=None, public=None, summary=None, expect=201):
    payload = {
      'html': f'<div>{title}</div>',
      'title': title,
      'mode': mode,
      'summary': summary if summary is not None else f'Summary {title}',
    }
    if body is not None:
      payload['body'] = body
    if mode == 'live':
      payload['public'] = {'ok': True} if public is None else public
      if controller is not None:
        payload['controller_principal_id'] = controller
    st, res = actor.call('POST', f'/api/v1/conversations/{cid}/widgets', payload)
    self.assertEqual(st, expect, res)
    return res

  def _mcp(self, agent, name, arguments):
    body = {
      'jsonrpc': '2.0',
      'id': 1,
      'method': 'tools/call',
      'params': {'name': name, 'arguments': arguments},
    }
    st, res = agent.call('POST', '/mcp', body)
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc_error', res['error']
    r = res['result']
    sc = r.get('structuredContent') or {}
    return ('err' if r.get('isError') else 'ok'), sc

  def _handle(self, client):
    return self.app.db.one('SELECT handle FROM principals WHERE id=?', (client.pid,))[0]

  def _guest_shell(self, guest):
    sh = Client(self.base, origin=TRUSTED_HOME)
    st, res = sh.call('POST', '/api/v1/auth/guest/shell-login', {
      'username': guest.username, 'password': GUEST_PASSWORD,
    })
    self.assertEqual(st, 200, res)
    sh.token = res['token']
    return sh


class Task381SchemaBackupDowngradeTests(_Task381Base):
  def test_schema_v57_backup_cancel_trigger_cascade_and_downgrade_v56(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('widget_names', backup.TABLES)
    self.assertEqual(backup.TABLES.index('widget_names'), backup.TABLES.index('widget_attachments') + 1)
    self.assertLess(backup.TABLES.index('widget_states'), backup.TABLES.index('widget_names'))
    self.assertLess(backup.TABLES.index('conversations'), backup.TABLES.index('widget_names'))
    self.assertLess(backup.TABLES.index('principals'), backup.TABLES.index('widget_names'))

    o = self.owner()
    a = self.agent(o, 'w381_dg')
    proj = self.api(o, 'POST', 'projects', {'name': 'W381DG', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    w1 = self._send_widget(a, cid, 'Named One', controller=a.pid)['message']['id']
    w2 = self._send_widget(a, cid, 'Named Two', controller=a.pid)['message']['id']
    self.api(o, 'PUT', f'messages/{w1}/widget/name', {'name': 'Alpha Board'})
    self.api(o, 'PUT', f'messages/{w2}/widget/name', {'name': 'Beta Board'})

    script = load_script('downgrade_v56')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # (a) Pristine v56 -> v57 migration via as_v56().
      v56_db = d / 'v56.sqlite'
      with closing(Database(v56_db)):
        pass
      as_v56(v56_db)
      with closing(sqlite3.connect(v56_db)) as raw:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('widget_names', tables)
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 56)
      with closing(Database(v56_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # Empty v58 DB steps down cleanly v58 -> v57 -> v56 without requiring --force.
      self.assertEqual(load_script('downgrade_v79').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(v56_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(v56_db), '--yes']), 0)
      self.assertEqual(script.main([str(v56_db), '--yes']), 0)
      with closing(sqlite3.connect(v56_db)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 56)

      # (b) Backup live v57 DB and verify widget_names rows preserved on restore.
      snap, copy = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(counts['widget_names'], 2)
      self.assertEqual(backup.restore(snap, copy)['rows'], counts)
      self.assertEqual(load_script('downgrade_v79').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(copy), '--yes']), 0)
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
      self.assertEqual(load_script('downgrade_v60').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v58').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v57').main([str(copy), '--yes']), 0)

      # (c) Downgrade non-empty v57 -> v56 under denied TMPDIR/SQLITE_TMPDIR.
      denied_tmp = d / 'no_tmp'
      denied_tmp.mkdir(mode=0o500)
      old_tmpdir = os.environ.get('TMPDIR')
      old_sqtmp = os.environ.get('SQLITE_TMPDIR')
      os.environ['TMPDIR'] = str(denied_tmp)
      os.environ['SQLITE_TMPDIR'] = str(denied_tmp)
      export_file = d / 'wn-export.json'
      try:
        self.assertEqual(script.main([str(d / 'missing.sqlite'), '--yes']), 2)
        dry_buf = io.StringIO()
        with redirect_stdout(dry_buf):
          self.assertEqual(script.main([str(copy), '--dry-run']), 0)
        self.assertIn('widget_names rows to drop: 2', dry_buf.getvalue())

        # Refuse non-empty downgrade without --force.
        err_buf = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
          self.assertEqual(script.main([str(copy), '--yes']), 2)
        self.assertIn('--force', err_buf.getvalue())
        with closing(sqlite3.connect(copy)) as raw:
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 57)

        # Refuse wrong user_version.
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=56')
          raw.commit()
        with redirect_stderr(io.StringIO()):
          self.assertEqual(script.main([str(copy), '--yes', '--force']), 2)
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=57')
          raw.commit()

        # Refuse existing file & symlink export targets.
        existing_exp = d / 'exists.json'
        existing_exp.write_text('{}', encoding='utf-8')
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
          self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(existing_exp)]), 2)
        sym_exp = d / 'link.json'
        sym_exp.symlink_to(existing_exp)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
          self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(sym_exp)]), 2)

        # Succeed with --yes --force --export (mode 0600).
        yes_buf = io.StringIO()
        with redirect_stdout(yes_buf):
          self.assertEqual(script.main([str(copy), '--yes', '--force', '--export', str(export_file)]), 0)
        self.assertIn('Downgraded to schema 56.', yes_buf.getvalue())
      finally:
        if old_tmpdir is None:
          os.environ.pop('TMPDIR', None)
        else:
          os.environ['TMPDIR'] = old_tmpdir
        if old_sqtmp is None:
          os.environ.pop('SQLITE_TMPDIR', None)
        else:
          os.environ['SQLITE_TMPDIR'] = old_sqtmp
        os.chmod(denied_tmp, 0o700)

      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_file.stat().st_mode), 0o600)
      exported = json.loads(export_file.read_text(encoding='utf-8'))
      self.assertEqual(exported['schema_version'], 57)
      self.assertEqual([r['name'] for r in exported['widget_names']], ['Alpha Board', 'Beta Board'])

      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 56)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '56')
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master")}
        for dropped in ('widget_names', 'uq_widget_names_norm', 'ix_widget_names_conv',
                        'ix_messages_conv_widget', 'tr_widget_names_msg_cancelled'):
          self.assertNotIn(dropped, names)

      # (d) Idempotent re-upgrade v56 -> v57 (twice).
      for _ in range(2):
        with closing(Database(copy)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          self.assertEqual(reopened.one('SELECT COUNT(*) FROM widget_names')[0], 0)

    # Cancel trigger frees the unique name immediately.
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (w1,))
      self.assertIsNone(c.execute('SELECT 1 FROM widget_names WHERE message_id=?', (w1,)).fetchone())
    reused = self.api(o, 'PUT', f'messages/{w2}/widget/name', {'name': 'Alpha Board'})
    self.assertTrue(reused['ok'])
    self.assertEqual(reused['custom_name'], 'Alpha Board')

    # ON DELETE CASCADE removes widget_names when widget_states row is deleted.
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_states WHERE message_id=?', (w2,))
      self.assertIsNone(c.execute('SELECT 1 FROM widget_names WHERE message_id=?', (w2,)).fetchone())


class Task381RenameSecurityAndSseTests(_Task381Base):
  def test_rbac_check_order_normalization_rate_limit_audit_and_sse(self):
    self.assertNotIn(h_widget_rename, GUEST_API)
    self.assertNotIn(h_widget_rename, GUEST_SHELL_API)
    self.assertNotIn(h_widget_rename, WIDGET_BOT_API)

    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'w381_consul')
    senator = self.agent(o, 'w381_senator')
    spectator = self.agent(o, 'w381_spec')
    ordinary = self.agent(o, 'w381_ord')
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    self.api(o, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.api(o, 'POST', 'senate/senators', {'principal_id': spectator.pid})
    self.api(spectator, 'POST', 'checkin', {'connector': 'mcp'})
    self.api(o, 'PATCH', f'admin/principals/{spectator.pid}', {'mcp_read_all': True})

    proj = self.api(o, 'POST', 'projects', {
      'name': 'W381RBAC', 'member_ids': [consul.pid, senator.pid, ordinary.pid],
    })['project']
    cid = proj['conversation_id']
    self.api(o, 'PUT', 'guest-redaction', {'terms': ['secret-host-xyz']})
    guest = _signup_grants(self, o, 'w381_guest', project_ids=[proj['id']])
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_post'})
    gtok = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    gapi = Client(self.base)
    gapi.token = gtok
    gshell = self._guest_shell(guest)

    w_live = self._send_widget(consul, cid, 'Live Title', mode='live', controller=consul.pid)['message']['id']
    w_static = self._send_widget(consul, cid, 'Static Title', mode='static')['message']['id']
    w_ended = self._send_widget(consul, cid, 'Ended Title', mode='live', controller=consul.pid)['message']['id']
    self.api(consul, 'PATCH', f'messages/{w_ended}/widget', {'expected_rev': 1, 'ended': True})

    # Guest-Guest human_dm: Owner is NOT a member and must get 403 not_member.
    guest2 = _signup_grants(self, o, 'w381_guest2', project_ids=[proj['id']])
    self.api(guest, 'POST', 'messages', {'to': self._handle(guest2), 'body': 'hello peer'})
    gg_cid = self.api(guest, 'GET', 'conversations')['conversations']
    gg_cid = next(cv['id'] for cv in gg_cid if cv['kind'] == 'human_dm')
    gg_w = self._send_widget(guest, gg_cid, 'GG Widget', mode='static')['message']['id']

    # Member Senator renames live widget, checks Cache-Control: private, no-store.
    st, r = senator.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': 'Alpha  Board', 'expected_name': None})
    self.assertEqual(st, 200, r)
    self.assertEqual(senator.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual((r['custom_name'], r['display_name'], r['changed']), ('Alpha Board', 'Alpha Board', True))

    # Member Consul renames static & ended widgets, and clears ended widget name.
    self.assertEqual(self.api(consul, 'PUT', f'messages/{w_static}/widget/name', {'name': 'Static Guide'})['display_name'], 'Static Guide')
    self.assertEqual(self.api(consul, 'PUT', f'messages/{w_ended}/widget/name', {'name': 'Archived Run'})['display_name'], 'Archived Run')
    cleared = self.api(consul, 'PUT', f'messages/{w_ended}/widget/name', {'name': None, 'expected_name': 'Archived Run'})
    self.assertIsNone(cleared['custom_name'])
    self.assertEqual(cleared['display_name'], 'Ended Title')

    # Claude Lock #3: strict check order BEFORE any 409 uniqueness oracle!
    # Ordinary agent gets 403 rename_forbidden even with a taken name.
    st_o, err_o = ordinary.call('PUT', f'/api/v1/messages/{w_ended}/widget/name', {'name': 'Alpha Board'})
    self.assertEqual((st_o, err_o['error']), (403, 'rename_forbidden'))
    # Unjoined Senator spectator (even with mcp_read_all=1) gets 403 not_member even with a taken name!
    st_s, err_s = spectator.call('PUT', f'/api/v1/messages/{w_ended}/widget/name', {'name': 'Alpha Board'})
    self.assertEqual((st_s, err_s['error']), (403, 'not_member'))
    # Spectator sees can_rename=False on widget_state and message views.
    self.assertIs(self.api(spectator, 'GET', f'messages/{w_live}/widget')['can_rename'], False)
    spec_msgs = self.api(spectator, 'GET', f'conversations/{cid}/messages')['messages']
    self.assertIs(next(m for m in spec_msgs if m['id'] == w_live)['widget']['can_rename'], False)
    # Member Senator sees can_rename=True, ordinary agent & Guest see False.
    self.assertIs(self.api(senator, 'GET', f'messages/{w_live}/widget')['can_rename'], True)
    self.assertIs(self.api(ordinary, 'GET', f'messages/{w_live}/widget')['can_rename'], False)
    self.assertIs(self.api(guest, 'GET', f'messages/{w_live}/widget')['can_rename'], False)
    # Owner on Guest-Guest human_dm gets 403 not_member.
    st_gg, err_gg = o.call('PUT', f'/api/v1/messages/{gg_w}/widget/name', {'name': 'OwnerProbe'})
    self.assertEqual((st_gg, err_gg['error']), (403, 'not_member'))

    # Guest cookie, lyg_*, lygs_*, and lywb_* bot are all denied 403.
    bot_tok = self.api(consul, 'POST', f'messages/{w_live}/widget/bot', {
      'label': 'RBot', 'scopes': ['read_state', 'write_public'], 'ttl_seconds': 3600,
    }, 201)['token']
    bot_c = Client(self.base)
    bot_c.token = bot_tok
    st_gc, _ = guest.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': 'BadActor'})
    self.assertEqual(st_gc, 403)
    for bad_client in (gapi, gshell, bot_c):
      st_b, _ = bad_client.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': 'BadActor'})
      self.assertIn(st_b, (401, 403))
    self.api(consul, 'DELETE', f'messages/{w_live}/widget/bot')

    # Demoted Senator gets 403 rename_forbidden even with taken name.
    self.api(o, 'DELETE', f'senate/senators/{senator.pid}')
    st_dem, err_dem = senator.call('PUT', f'/api/v1/messages/{w_ended}/widget/name', {'name': 'Alpha Board'})
    self.assertEqual((st_dem, err_dem['error']), (403, 'rename_forbidden'))
    self.api(o, 'POST', 'senate/senators', {'principal_id': senator.pid})

    # Normalization: NFKC(casefold(NFKC(s))) + whitespace collapse -> anti-oracle 409 widget_name_taken.
    for collision in ('\uff21\uff4c\uff50\uff48\uff41   board', 'alpha board'):
      st_c, err_c = o.call('PUT', f'/api/v1/messages/{w_ended}/widget/name', {'name': collision})
      self.assertEqual((st_c, err_c['error']), (409, 'widget_name_taken'), err_c)
      self.assertNotIn('message_id', err_c)
      self.assertNotIn('conversation_id', err_c)
      self.assertNotIn('Live Title', json.dumps(err_c))
    # Ligature ﬁle vs FILE and German ẞ vs ss.
    self.assertEqual(o.call('PUT', f'/api/v1/messages/{w_ended}/widget/name', {'name': '\ufb01le \u1e9e'})[0], 200)
    w_extra = self._send_widget(consul, cid, 'Extra', mode='static')['message']['id']
    st_lig, err_lig = o.call('PUT', f'/api/v1/messages/{w_extra}/widget/name', {'name': 'FILE ss'})
    self.assertEqual((st_lig, err_lig['error']), (409, 'widget_name_taken'))

    # Same-widget casing/spacing change succeeds.
    same = self.api(o, 'PUT', f'messages/{w_live}/widget/name', {'name': 'ALPHA board', 'expected_name': 'Alpha Board'})
    self.assertEqual((same['changed'], same['custom_name']), (True, 'ALPHA board'))

    # Validation rejects empty, >80, Cc, Cf, bidi, surrogate, non-str, secrets.
    for bad in ('', '   ', 'x' * 81, 'bad\nname', 'bad\tname', 'bad\x00name', 'bad\u200bname',
                'bad\u202ename', 'bad\ud800name', 123, 'ghp_' + 'a' * 36):
      st_bad, _ = o.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': bad})
      self.assertEqual(st_bad, 422, repr(bad))

    # expected_name mismatch -> 409 widget_name_conflict with current_name.
    st_cf, err_cf = o.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {
      'name': 'NewName', 'expected_name': 'WrongOld',
    })
    self.assertEqual((st_cf, err_cf['error'], err_cf['current_name']), (409, 'widget_name_conflict', 'ALPHA board'))

    # No-op rename returns changed=False without extra audit row.
    audit_before = len(self.api(o, 'GET', f'messages/{w_live}/widget/audit')['entries'])
    noop = self.api(o, 'PUT', f'messages/{w_live}/widget/name', {'name': 'ALPHA board'})
    self.assertIs(noop['changed'], False)
    self.assertEqual(len(self.api(o, 'GET', f'messages/{w_live}/widget/audit')['entries']), audit_before)

    # Claude Lock #4: IDs-only rename SSE for BOTH Owner and Guest + masked audit history!
    owner_events_before = self.app.events.latest_id()
    conn_g, resp_g = self._open_sse('/api/v1/events?resume=2', {'Authorization': 'Bearer ' + gapi.token})
    try:
      _read_sse_until(resp_g, lambda evs: any(e.get('event') == 'replay_end' for e in evs), timeout=2.0)
      self.api(o, 'PUT', f'messages/{w_live}/widget/name', {'name': 'secret-host-xyz Renamed'})
      emitted = [e for e in self.app.events.since(owner_events_before) if e['type'] == 'widget']
      self.assertEqual(len(emitted), 1)
      payload = emitted[0]['payload']
      self.assertIs(payload.get('renamed'), True)
      self.assertEqual(set(payload), {'conversation_id', 'message_id', 'rev', 'ended', 'renamed'})
      self.assertNotIn('secret-host-xyz', json.dumps(payload))

      # Guest SSE stream receives IDs-only renamed=True event (no custom_name/title).
      g_evs = _read_sse_until(resp_g, lambda evs: any(e.get('event') == 'widget' for e in evs), timeout=3.0)
      ev_g = next(json.loads(e['data']) for e in g_evs if e.get('event') == 'widget')
      self.assertEqual(ev_g['message_id'], w_live)
      self.assertIs(ev_g.get('renamed'), True)
      self.assertNotIn('secret-host-xyz', json.dumps(ev_g))
      self.assertNotIn('custom_name', ev_g)
      self.assertNotIn('display_name', ev_g)
      self.assertNotIn('title', ev_g)
    finally:
      resp_g.close()
      conn_g.close()

    # Audit rows have rev=None and Guest widget_audit redacts secret-host-xyz in before/after!
    o_audit = self.api(o, 'GET', f'messages/{w_live}/widget/audit')['entries']
    rename_entries = [e for e in o_audit if e['fields'] == ['name']]
    self.assertGreaterEqual(len(rename_entries), 3)
    self.assertTrue(all(e['rev'] is None and e['event_kind'] == 'state_edit' for e in rename_entries))
    g_audit = self.api(guest, 'GET', f'messages/{w_live}/widget/audit')['entries']
    g_latest_rename = next(e for e in g_audit if e['fields'] == ['name'])
    self.assertIn(MASK, g_latest_rename['after']['name'])
    self.assertNotIn('secret-host-xyz', json.dumps(g_audit))

    # Owner-Guest human_dm rename SSE carries conversation_kind & member_ids (never leaks to non-members).
    self.api(o, 'POST', 'messages', {'to': self._handle(guest), 'body': 'Owner DM'})
    dm_cid = next(cv['id'] for cv in self.api(o, 'GET', 'conversations')['conversations']
                  if cv['kind'] == 'human_dm')
    dm_w = self._send_widget(o, dm_cid, 'DM Widget', mode='static')['message']['id']
    ev_before_dm = self.app.events.latest_id()
    self.api(o, 'PUT', f'messages/{dm_w}/widget/name', {'name': 'Private DM Board'})
    dm_ev = next(e['payload'] for e in self.app.events.since(ev_before_dm) if e['type'] == 'widget')
    self.assertEqual(dm_ev['conversation_kind'], 'human_dm')
    owner_pid = self.app.owner_principal()['id']
    self.assertEqual(sorted(dm_ev['member_ids']), sorted([owner_pid, guest.pid]))
    self.assertNotIn('Private DM Board', json.dumps(dm_ev))

    # 30/min per-actor rename rate limit + independence from collaborator 5/10s state_edit throttle!
    self.clock.advance(61)
    self.api(o, 'PUT', f'messages/{w_live}/widget/collaborators', {'everyone': True})
    for i in range(5):
      self.api(senator, 'PUT', f'messages/{w_live}/widget/name', {'name': f'Burst {i}'})
    # Collaborator patch still succeeds immediately after 5 renames (AND rev IS NOT NULL!).
    st_patch, res_patch = senator.call('PATCH', f'/api/v1/messages/{w_live}/widget', {
      'expected_rev': 1, 'public': {'ok': True, 'step': 1},
    })
    self.assertEqual(st_patch, 200, res_patch)
    for i in range(5, 30):
      self.api(senator, 'PUT', f'messages/{w_live}/widget/name', {'name': f'Burst {i}'})
    st_rl, err_rl = senator.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': 'Burst 30'})
    self.assertEqual((st_rl, err_rl['error']), (429, 'widget_rename_rate'))
    self.assertIsNotNone(senator.last_headers.get('Retry-After'))
    self.clock.advance(61)
    self.assertEqual(senator.call('PUT', f'/api/v1/messages/{w_live}/widget/name', {'name': 'After Cool'})[0], 200)


class Task381ListSearchPinsAtriumMcpTests(_Task381Base):
  def test_list_search_guest_redaction_audit_pins_atrium_and_mcp(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'w381_c2')
    senator_mem = self.agent(o, 'w381_smem')
    senator_spec = self.agent(o, 'w381_sspec')
    ordinary = self.agent(o, 'w381_o2')
    self.api(o, 'POST', 'senate/consul', {'principal_id': consul.pid})
    self.api(o, 'POST', 'senate/senators', {'principal_id': senator_mem.pid})
    self.api(o, 'POST', 'senate/senators', {'principal_id': senator_spec.pid})
    self.api(senator_spec, 'POST', 'checkin', {'connector': 'mcp'})
    self.api(o, 'PATCH', f'admin/principals/{senator_spec.pid}', {'mcp_read_all': True})

    proj_a = self.api(o, 'POST', 'projects', {
      'name': 'W381A', 'member_ids': [consul.pid, senator_mem.pid, ordinary.pid],
    })['project']
    proj_b = self.api(o, 'POST', 'projects', {'name': 'W381B', 'member_ids': [consul.pid]})['project']
    cid_a, cid_b = proj_a['conversation_id'], proj_b['conversation_id']
    self.api(o, 'PUT', 'guest-redaction', {'terms': ['secret-host-xyz']})
    guest = _signup_grants(self, o, 'w381_g2', project_ids=[proj_a['id']])
    self.api(o, 'PATCH', f'admin/guests/{guest.pid}', {'api_ceiling': 'read_only'})
    gtok = self.api(guest, 'PATCH', 'me/guest-token', {'enabled': True})['token']
    gapi = Client(self.base)
    gapi.token = gtok
    gshell = self._guest_shell(guest)

    # Create 7 live widgets + 1 static + 1 ended + 1 cancelled in cid_a (advance clock for 5/min upload cap).
    live_ids = []
    for i in range(7):
      if i == 4:
        self.clock.advance(61)
      w = self._send_widget(consul, cid_a, f'Live {i}', mode='live', controller=consul.pid, body='')['message']['id']
      live_ids.append(w)
    self.clock.advance(61)
    w_static = self._send_widget(consul, cid_a, 'Static Card', mode='static')['message']['id']
    w_ended = self._send_widget(consul, cid_a, 'Ended Card', mode='live', controller=consul.pid)['message']['id']
    self.api(consul, 'PATCH', f'messages/{w_ended}/widget', {'expected_rev': 1, 'ended': True})
    w_cancel = self._send_widget(consul, cid_a, 'Cancelled Card', mode='live', controller=consul.pid)['message']['id']
    with self.app.db.tx() as c:
      c.execute("UPDATE messages SET state='cancelled' WHERE id=?", (w_cancel,))
    # Hidden widget in proj_b (unreadable to guest & ordinary).
    w_hidden = self._send_widget(consul, cid_b, 'Hidden Widget', mode='live', controller=consul.pid)['message']['id']

    # Guest-Guest human_dm named widget (invisible even to Owner).
    guest2 = _signup_grants(self, o, 'w381_g3', project_ids=[proj_a['id']])
    self.api(guest, 'POST', 'messages', {'to': self._handle(guest2), 'body': 'peer hi'})
    gg_cid = next(cv['id'] for cv in self.api(guest, 'GET', 'conversations')['conversations'] if cv['kind'] == 'human_dm')
    gg_w = self._send_widget(guest, gg_cid, 'GG Hidden', mode='static')['message']['id']
    with self.app.db.tx() as c:
      c.execute(
        'INSERT INTO widget_names(message_id,conversation_id,name,name_norm,renamed_by,renamed_at) VALUES(?,?,?,?,?,?)',
        (gg_w, gg_cid, 'GGSecretBoard', 'ggsecretboard', guest.pid, self.clock()),
      )

    # Pin an empty-body widget (empty-body guard bypassed for widgets!) and verify pin payload.
    p_res = self.api(o, 'PUT', f'conversations/{cid_a}/pins/{live_ids[-1]}', {})
    self.assertEqual(p_res['pin']['message']['message_kind'], 'widget')
    self.assertEqual(p_res['pin']['message']['excerpt'], 'Live 6')
    self.assertEqual(p_res['pin']['message']['widget'], {
      'mode': 'live', 'title': 'Live 6', 'custom_name': None, 'display_name': 'Live 6',
      'ended': False, 'floatable': True,
    })

    # Blank-space conversation widget list (default limit=5, newest-first, Cache-Control: private, no-store).
    st_l1, l1 = o.call('GET', f'/api/v1/conversations/{cid_a}/widgets')
    self.assertEqual(st_l1, 200, l1)
    self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual((l1['page'], l1['limit'], l1['total_count'], l1['total_pages'], l1['has_more']), (1, 5, 7, 2, True))
    self.assertEqual([w['message_id'] for w in l1['widgets']], list(reversed(live_ids[-5:])))
    self.assertIs(l1['widgets'][0]['is_pinned'], True)
    self.assertIs(l1['widgets'][0]['can_rename'], True)
    self.assertIs(l1['widgets'][0]['floatable'], True)
    l2 = self.api(o, 'GET', f'conversations/{cid_a}/widgets?page=2')
    self.assertEqual([w['message_id'] for w in l2['widgets']], list(reversed(live_ids[:2])))
    self.assertIs(l2['has_more'], False)
    self.assertEqual(self.api(o, 'GET', f'conversations/{cid_a}/widgets?active=0&limit=20')['total_count'], 8)
    static_list = self.api(o, 'GET', f'conversations/{cid_a}/widgets?mode=static')['widgets']
    self.assertEqual([w['message_id'] for w in static_list], [w_static])
    self.assertEqual((static_list[0]['mode'], static_list[0]['ended'], static_list[0]['floatable']), ('static', False, True))
    all_list = self.api(o, 'GET', f'conversations/{cid_a}/widgets?mode=all&active=0&limit=20')['widgets']
    self.assertEqual(len(all_list), 9)
    all_by_id = {w['message_id']: w for w in all_list}
    self.assertEqual((all_by_id[w_static]['ended'], all_by_id[w_static]['floatable']), (False, True))
    self.assertEqual((all_by_id[w_ended]['ended'], all_by_id[w_ended]['floatable']), (True, False))
    self.assertNotIn(w_static, [w['message_id'] for w in self.api(o, 'GET', f'conversations/{cid_a}/widgets?limit=20')['widgets']])
    for bad_q in ('?extra=1', '?limit=0', '?limit=21', '?page=0', '?mode=bad', '?active=2', '?passive=0'):
      self.assertEqual(o.call('GET', f'/api/v1/conversations/{cid_a}/widgets{bad_q}')[0], 422, bad_q)
    # Guest cookie, lyg_*, lygs_* can list with can_rename=False.
    for gc in (guest, gapi, gshell):
      st_gl, gl = gc.call('GET', f'/api/v1/conversations/{cid_a}/widgets?passive=1')
      self.assertEqual(st_gl, 200, gl)
      self.assertEqual(gc.last_headers.get('Cache-Control'), 'private, no-store')
      self.assertTrue(all(w['can_rename'] is False for w in gl['widgets']))

    # Name widgets for ranking & Claude Lock #2 Guest redaction search test.
    self.api(o, 'PUT', f'messages/{live_ids[0]}/widget/name', {'name': 'secret-host-xyz Dashboard'})
    self.clock.advance(1)
    self.api(o, 'PUT', f'messages/{live_ids[1]}/widget/name', {'name': 'Ops Dash'})
    self.clock.advance(1)
    self.api(o, 'PUT', f'messages/{live_ids[2]}/widget/name', {'name': 'Dash'})
    self.clock.advance(1)
    self.api(o, 'PUT', f'messages/{w_ended}/widget/name', {'name': 'Dash Archive'})
    self.clock.advance(1)
    self.api(o, 'PUT', f'messages/{w_hidden}/widget/name', {'name': 'Dash SecretB'})
    self.clock.advance(1)
    self.api(o, 'PUT', f'messages/{w_static}/widget/name', {'name': 'StaticView Board'})

    # Renamed pinned widget updates pin excerpt & widget.custom_name/display_name; Guest pin preserves & redacts.
    self.api(o, 'PUT', f'messages/{live_ids[-1]}/widget/name', {'name': 'secret-host-xyz PinBoard'})
    # P1-1: named static widget stays floatable=True in Owner & Guest pins.
    sp_res = self.api(o, 'PUT', f'conversations/{cid_a}/pins/{w_static}', {})
    self.assertEqual(sp_res['pin']['message']['widget'], {
      'mode': 'static', 'title': 'Static Card', 'custom_name': 'StaticView Board',
      'display_name': 'StaticView Board', 'ended': False, 'floatable': True,
    })
    g_pins = self.api(guest, 'GET', f'conversations/{cid_a}/pins')['pins']
    gp = next(p for p in g_pins if p['message_id'] == live_ids[-1])
    self.assertEqual(gp['message']['message_kind'], 'widget')
    self.assertEqual(gp['message']['excerpt'], f'{MASK} PinBoard')
    self.assertEqual(gp['message']['widget']['custom_name'], f'{MASK} PinBoard')
    self.assertEqual(gp['message']['widget']['display_name'], f'{MASK} PinBoard')
    self.assertIs(gp['message']['widget']['floatable'], True)
    gp_static = next(p for p in g_pins if p['message_id'] == w_static)
    self.assertEqual((gp_static['message']['widget']['mode'], gp_static['message']['widget']['ended'], gp_static['message']['widget']['floatable']), ('static', False, True))

    # Search ranking: exact -> prefix -> substring -> renamed_at DESC, message_id DESC.
    st_sr, sr = o.call('GET', '/api/v1/widgets/search?q=dash&limit=10')
    self.assertEqual(st_sr, 200, sr)
    self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual([r['message_id'] for r in sr['results']],
                     [live_ids[2], w_hidden, w_ended, live_ids[1], live_ids[0]])
    sr_ended = next(r for r in sr['results'] if r['message_id'] == w_ended)
    self.assertEqual((sr_ended['ended'], sr_ended['floatable']), (True, False))
    # floatable_only=1 excludes ended live w_ended, while keeping named static widgets floatable=True.
    sf = self.api(o, 'GET', 'widgets/search?q=dash&floatable_only=1')
    self.assertNotIn(w_ended, [r['message_id'] for r in sf['results']])
    for fo_flag in ('0', '1'):
      st_sv = self.api(o, 'GET', f'widgets/search?q=StaticView&floatable_only={fo_flag}')['results']
      self.assertEqual([r['message_id'] for r in st_sv], [w_static], fo_flag)
      self.assertEqual((st_sv[0]['mode'], st_sv[0]['ended'], st_sv[0]['floatable']), ('static', False, True), fo_flag)
    # Owner cannot see Guest-Guest human_dm named widget.
    self.assertEqual(self.api(o, 'GET', 'widgets/search?q=GGSecretBoard')['results'], [])
    # Ordinary agent sees joined cid_a only (excludes w_hidden in cid_b).
    ord_sr = self.api(ordinary, 'GET', 'widgets/search?q=dash')
    self.assertNotIn(w_hidden, [r['message_id'] for r in ord_sr['results']])
    # Bad query params rejected with 422.
    for bad_q in ('?extra=1', '?limit=0', '?limit=26', '?floatable_only=2', '?passive=0', f'?q={"a" * 101}'):
      self.assertEqual(o.call('GET', f'/api/v1/widgets/search{bad_q}')[0], 422, bad_q)

    # Claude Lock #2: Guest search matches masked name only (no oracle on redacted term or literal 'redacted')!
    for probe in ('secret-host-xyz', 'redacted'):
      st_gp, gp_res = guest.call('GET', f'/api/v1/widgets/search?q={probe}')
      self.assertEqual(st_gp, 200, gp_res)
      self.assertEqual(gp_res['query'], '')
      self.assertEqual(gp_res['results'], [], probe)
    g_hit = self.api(guest, 'GET', 'widgets/search?q=Dashboard')['results']
    self.assertEqual([r['message_id'] for r in g_hit], [live_ids[0]])
    self.assertEqual(g_hit[0]['custom_name'], f'{MASK} Dashboard')
    self.assertEqual(g_hit[0]['display_name'], f'{MASK} Dashboard')
    self.assertNotIn('secret-host-xyz', json.dumps(g_hit))
    # Guest never sees cid_b's w_hidden.
    self.assertNotIn(w_hidden, [r['message_id'] for r in self.api(guest, 'GET', 'widgets/search?q=dash')['results']])

    # Claude Lock #1: _read_conversations logs exact conversation IDs for REST agent reads (no message_convs fallback or IndexError)!
    with self.app.db.tx() as c:
      c.execute('DELETE FROM mcp_read_all_audit')
    self.assertEqual(senator_spec.call('GET', f'/api/v1/conversations/{cid_b}/widgets')[0], 200)
    self.assertEqual(senator_spec.call('GET', '/api/v1/widgets/search?q=SecretB')[0], 200)
    audits = self.app.db.all('SELECT conversation_id, tool FROM mcp_read_all_audit')
    self.assertIn((cid_b, 'rest:list_conversation_widgets'), [(r['conversation_id'], r['tool']) for r in audits])
    self.assertIn((cid_b, 'rest:search_widgets'), [(r['conversation_id'], r['tool']) for r in audits])

    # Claude Lock #5: Atrium effective_label falls back custom_label -> custom_name -> title; redacted stays 6 keys!
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'pin', 'widget_message_id': live_ids[2]},
        {'op': 'pin', 'widget_message_id': w_hidden},
        {'op': 'pin', 'widget_message_id': live_ids[1], 'label': 'Atrium Override'},
      ],
    })
    o_atrium = {it['widget_message_id']: it for it in self.api(o, 'GET', 'atrium')['items']}
    self.assertEqual(o_atrium[live_ids[2]]['effective_label'], 'Dash')
    self.assertEqual(o_atrium[live_ids[1]]['effective_label'], 'Atrium Override')
    k_at, at_res = self._mcp(senator_mem, 'atrium', {'op': 'list'})
    self.assertEqual(k_at, 'ok', at_res)
    ord_atrium = at_res['items']
    redacted_item = next(it for it in ord_atrium if it.get('hidden') is True)
    self.assertEqual(set(redacted_item), {'id', 'folder_id', 'locked', 'pinned_by', 'icon_ref', 'hidden'})
    self.assertNotIn('Dash SecretB', json.dumps(redacted_item))

    # MCP parity: 73 tools for agents, omitted from guest_mcp (lyg_*), plus audit logs & RBAC!
    st_tl, tl = consul.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}})
    self.assertEqual(st_tl, 200)
    agent_tools = {t['name'] for t in tl['result']['tools']}
    self.assertEqual(len(agent_tools), 73)
    self.assertTrue({'widget_rename', 'widget_list', 'widget_search'} <= agent_tools)

    st_gtl, gtl = gapi.call('POST', '/mcp', {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}})
    self.assertEqual(st_gtl, 200)
    guest_tools = {t['name'] for t in gtl['result']['tools']}
    self.assertFalse({'widget_rename', 'widget_list', 'widget_search'} & guest_tools)

    k, ok_r = self._mcp(senator_mem, 'widget_rename', {'message_id': live_ids[3], 'name': 'MCP Renamed'})
    self.assertEqual((k, ok_r['custom_name']), ('ok', 'MCP Renamed'))
    k, err_sr = self._mcp(senator_spec, 'widget_rename', {'message_id': live_ids[3], 'name': 'SpecFail'})
    self.assertEqual((k, err_sr['error']), ('err', 'not_member'))
    k, err_or = self._mcp(ordinary, 'widget_rename', {'message_id': live_ids[3], 'name': 'OrdFail'})
    self.assertEqual((k, err_or['error']), ('err', 'rename_forbidden'))

    with self.app.db.tx() as c:
      c.execute('DELETE FROM mcp_read_all_audit')
    k, ml = self._mcp(senator_spec, 'widget_list', {'conversation_id': cid_b, 'limit': 5})
    self.assertEqual((k, ml['total_count']), ('ok', 1))
    k, ms = self._mcp(senator_spec, 'widget_search', {'q': 'Dash SecretB'})
    self.assertEqual((k, [r['message_id'] for r in ms['results']]), ('ok', [w_hidden]))
    mcp_audits = [(r['conversation_id'], r['tool'])
                  for r in self.app.db.all('SELECT conversation_id, tool FROM mcp_read_all_audit')]
    self.assertIn((cid_b, 'widget_list'), mcp_audits)
    self.assertIn((cid_b, 'widget_search'), mcp_audits)


if __name__ == '__main__':
  unittest.main()
