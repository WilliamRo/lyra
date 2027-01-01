"""Task #397 Part 1: Compact Small-Message Coalescing (Schema v59, ?compact_runs=1, expansion, ACL, downgrade_v58)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path, PurePosixPath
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
from lyra_server.events import ApiError  # noqa: E402
from lyra_server.guest_redact import MASK  # noqa: E402
from lyra_server.messaging import _assert_compact_edit_eligible  # noqa: E402
from schema_fixtures import as_v58  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_server import Client, ServerCase  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, TRUSTED_HOME, _signup_grants  # noqa: E402

SAMPLE_SECRET_PATH = str(PurePosixPath('/', 'home', 'maskfixture', 'secret.txt'))


class CompactRunsSchemaAndDowngradeTests(ServerCase):
  def test_schema_v59_backup_idempotent_migrate_and_downgrade_v58(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('message_compact_meta', backup.TABLES)
    self.assertEqual(
      backup.TABLES.index('message_compact_meta'),
      backup.TABLES.index('messages') + 1,
    )

    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'cr_dg')
    proj = self.api(o, 'POST', 'projects', {'name': 'CR Schema', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']

    with tempfile.TemporaryDirectory(prefix='lyra-t397-dg-') as td:
      empty_db = Path(td) / 'v58_empty.db'
      snap_empty = self.app.db.conn.execute('SELECT 1').fetchone()
      self.assertIsNotNone(snap_empty)
      with closing(sqlite3.connect(empty_db)) as dst:
        self.app.db.conn.backup(dst)
      as_v58(empty_db)
      # Idempotent v58 -> v59 migration twice, then open migrates to current v62.
      upgraded = Database(empty_db)
      try:
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
        upgraded._migrate_v59()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 59)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '59')
        upgraded._migrate_v59()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 59)
        upgraded._migrate_v60()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 60)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '60')
        upgraded._migrate_v61()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 61)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '61')
        upgraded._migrate_v62()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 62)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '62')
        upgraded._migrate_v63()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 63)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '63')
        upgraded._migrate_v64()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 64)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '64')
        upgraded._migrate_v65()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 65)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '65')
        upgraded._migrate_v66()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 66)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '66')
        upgraded._migrate_v67()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 67)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '67')
        upgraded._migrate_v68(), upgraded._migrate_v69(), upgraded._migrate_v70(), upgraded._migrate_v71(), upgraded._migrate_v72(), upgraded._migrate_v73(), upgraded._migrate_v74()
        upgraded._migrate_v75()
        upgraded._migrate_v76()
        upgraded._migrate_v77()
        upgraded._migrate_v78()
        upgraded._migrate_v79()
        upgraded._migrate_v80()
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
      finally:
        upgraded.close()

      # Now insert compact rows and exercise dry-run, force-refusal, 0600 export, downgrade, and re-upgrade.
      m1 = self.api(a, 'POST', f'conversations/{cid}/messages', {
        'body': 'Hand 1 complete',
        'compact': {'key': 'holdem:table1', 'kind': 'hand', 'title': 'Table 1', 'quiet': True},
      })['message']
      m2 = self.api(a, 'POST', f'conversations/{cid}/messages', {
        'body': 'Hand 2 complete',
        'compact': {'key': 'holdem:table1', 'kind': 'hand', 'title': 'Table 1', 'quiet': True},
      })['message']
      self.assertEqual(m2['compact']['run_id'], m1['id'])

      populated_db = Path(td) / 'v59_pop.db'
      with self.app.db.lock:
        with closing(sqlite3.connect(populated_db)) as dst:
          self.app.db.conn.backup(dst)

      # Backup roundtrip row count check includes message_compact_meta.
      counts = backup.row_counts(populated_db)
      self.assertEqual(counts['message_compact_meta'], 2)

      self.assertEqual(load_script('downgrade_v79').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(populated_db), '--yes']), 0)

      self.assertEqual(load_script('downgrade_v60').main([str(populated_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v59').main([str(populated_db), '--yes']), 0)
      mod = load_script('downgrade_v58')
      export_path = Path(td) / 'compact_export.json'

      buf = io.StringIO()
      with redirect_stdout(buf):
        rc = mod.main([str(populated_db), '--dry-run'])
      self.assertEqual(rc, 0)
      self.assertIn('message_compact_meta rows to drop: 2', buf.getvalue())

      err_buf = io.StringIO()
      with redirect_stderr(err_buf):
        rc_refuse = mod.main([str(populated_db), '--yes'])
      self.assertEqual(rc_refuse, 2)
      self.assertIn('--force', err_buf.getvalue())

      out_buf = io.StringIO()
      with redirect_stdout(out_buf):
        rc_ok = mod.main([str(populated_db), '--yes', '--force', '--export', str(export_path)])
      self.assertEqual(rc_ok, 0, out_buf.getvalue())
      self.assertTrue(export_path.is_file())
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_path.stat().st_mode), 0o600)
      exported = json.loads(export_path.read_text(encoding='utf-8'))
      self.assertEqual(exported['schema_version'], 59)
      self.assertEqual(len(exported['message_compact_meta']), 2)

      with closing(sqlite3.connect(populated_db)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 58)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '58')
        self.assertIsNone(c.execute(
          "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_compact_meta'"
        ).fetchone())
        # Raw message rows are preserved as ordinary messages.
        bodies = [r[0] for r in c.execute('SELECT body FROM messages WHERE conversation_id=? ORDER BY id', (cid,)).fetchall()]
        self.assertEqual(bodies, ['Hand 1 complete', 'Hand 2 complete'])

      # Re-opening on v62 cleanly re-migrates.
      reopened = Database(populated_db)
      try:
        self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
        self.assertEqual(reopened.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
        self.assertEqual(reopened.one('SELECT COUNT(*) FROM message_compact_meta')[0], 0)
      finally:
        reopened.close()


class CompactRunsTests(_GuestFederationBase):
  serial = 0

  def setUp(self):
    super().setUp()
    type(self).serial += 1
    self.tag = str(self.serial)
    self.clock.advance(86401)
    self.o = self.owner()
    self.o.pid = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")[0]
    self.a1_handle = 'cr_a1_' + self.tag
    self.a2_handle = 'cr_a2_' + self.tag
    self.g_handle = 'crguest' + self.tag
    self.a1 = self.agent(self.o, self.a1_handle)
    self.a2 = self.agent(self.o, self.a2_handle)
    self.proj = self.api(self.o, 'POST', 'projects', {
      'name': 'CompactProj ' + self.tag, 'member_ids': [self.a1.pid, self.a2.pid],
    })['project']
    self.pid, self.cid = self.proj['id'], self.proj['conversation_id']
    self.other_proj = self.api(self.o, 'POST', 'projects', {
      'name': 'OtherProj ' + self.tag, 'member_ids': [self.a1.pid],
    })['project']
    self.other_cid = self.other_proj['conversation_id']
    self.g = _signup_grants(
      self, self.o, self.g_handle,
      can_message_agents=True,
      can_create_live_widget=True,
      can_edit_widget_state=True,
      project_grants=[dict(project_id=self.pid, edit_widget_state=1, wake='all')],
    )
    self.api(self.o, 'PATCH', f'admin/guests/{self.g.pid}', {'trusted_origin': TRUSTED_HOME, 'api_ceiling': 'read_post'})
    self.g_api = Client(self.base, origin=None)
    self.g_api.token = self.api(self.o, 'POST', f'admin/guests/{self.g.pid}/token/rotate', {}, 201)['token']
    self.g_shell, self.g_shell_login = self._shell_login(self.g_handle, origin=TRUSTED_HOME, password=GUEST_PASSWORD)
    self.widget_mid = self.api(self.a1, 'POST', f'conversations/{self.cid}/widgets', {
      'html': '<div>table</div>', 'title': 'Table Widget', 'mode': 'live',
      'public': {'rev': 1}, 'summary': 'Ready', 'body': 'Widget intro',
    }, 201)['message']['id']

  def _post_compact(self, sender, body, *, key='table:1', kind='hand', title='Table 1',
                    summary=None, quiet=True, important=False, widget_message_id=None,
                    widget_rev=None, client_msg_id=None, conv_id=None, expect=200, extra=None):
    cid = self.cid if conv_id is None else conv_id
    compact = {'key': key, 'quiet': quiet, 'important': important}
    if kind is not None:
      compact['kind'] = kind
    if title is not None:
      compact['title'] = title
    if summary is not None:
      compact['summary'] = summary
    if widget_message_id is not None:
      compact['widget_message_id'] = widget_message_id
    if widget_rev is not None:
      compact['widget_rev'] = widget_rev
    payload = {'body': body, 'compact': compact}
    if client_msg_id is not None:
      payload['client_msg_id'] = client_msg_id
    if extra:
      payload.update(extra)
    return self.api(sender, 'POST', f'conversations/{cid}/messages', payload, expect)

  def _mcp(self, client, name, arguments):
    st, res = client.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
      'params': {'name': name, 'arguments': arguments},
    })
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc_error', res['error']
    r = res['result']
    return ('err' if r.get('isError') else 'ok'), (r.get('structuredContent') or {})

  def _conv_of(self, viewer, cid=None):
    target = self.cid if cid is None else cid
    convs = self.api(viewer, 'GET', 'conversations')['conversations']
    return next(c for c in convs if c['id'] == target)

  def test_write_acl_validation_idempotency_and_mcp(self):
    # Only agents may send compact metadata.
    for client, label in ((self.o, 'owner'), (self.g, 'guest_cookie'), (self.g_api, 'guest_api'), (self.g_shell, 'guest_shell')):
      with self.subTest(sender=label):
        st, err = client.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
          'body': 'spoof', 'compact': {'key': 'table:1', 'quiet': True},
        })
        self.assertEqual((st, err['error']), (403, 'compact_agent_only'))

    # Key regex forbids slash, uppercase, >64.
    for bad_key in ('table/1', 'Table:1', 'a' * 65, '-bad', ''):
      with self.subTest(bad_key=bad_key):
        st, err = self.a1.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
          'body': 'bad key', 'compact': {'key': bad_key},
        })
        self.assertEqual((st, err['error']), (422, 'bad_compact_key'))

    # Secret rejection in title/summary.
    st_sec, err_sec = self.a1.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
      'body': 'secret title', 'compact': {'key': 'sec:1', 'title': 'sk-' + '1234567890' + 'abcdefghijklmnop'},
    })
    self.assertEqual(st_sec, 422, err_sec)
    st_sec2, err_sec2 = self.a1.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
      'body': 'secret sum', 'compact': {'key': 'sec:1', 'summary': 'lyg_' + ('a' * 43)},
    })
    self.assertEqual(st_sec2, 422, err_sec2)

    # widget_message_id must be a widget in the SAME conversation.
    other_w = self.api(self.a1, 'POST', f'conversations/{self.other_cid}/widgets', {
      'html': '<div>other</div>', 'title': 'Other', 'mode': 'live', 'public': {}, 'summary': 'S', 'body': 'B',
    }, 201)['message']['id']
    normal_mid = self.api(self.a1, 'POST', f'conversations/{self.cid}/messages', {'body': 'plain'})['message']['id']
    for bad_w in (other_w, normal_mid, 999999):
      st_w, err_w = self.a1.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
        'body': 'bad widget', 'compact': {'key': 'w:1', 'widget_message_id': bad_w},
      })
      self.assertEqual((st_w, err_w['error']), (422, 'bad_compact_widget'))

    # Comment threads reject compact metadata.
    ct = self.api(self.o, 'POST', f'messages/{normal_mid}/comments', {
      'quote_text': 'plain', 'body': 'Comment root',
    })['thread']
    st_ct, err_ct = self.a1.call('POST', f'/api/v1/messages/{ct["latest_message_id"]}/reply', {
      'body': 'in thread', 'compact': {'key': 'ct:1'},
    })
    self.assertEqual((st_ct, err_ct['error']), (422, 'compact_top_level_only'))

    # client_msg_id idempotency vs conflict on changed compact fields.
    first = self._post_compact(self.a1, 'idem body', client_msg_id='cmid-397-1', key='idem:1', widget_rev=1)
    dup = self._post_compact(self.a1, 'idem body', client_msg_id='cmid-397-1', key='idem:1', widget_rev=1)
    self.assertTrue(dup['duplicate'])
    self.assertEqual(dup['message']['id'], first['message']['id'])
    st_cf, err_cf = self.a1.call('POST', f'/api/v1/conversations/{self.cid}/messages', {
      'body': 'idem body', 'client_msg_id': 'cmid-397-1',
      'compact': {'key': 'idem:1', 'quiet': True, 'important': False, 'widget_rev': 2},
    })
    self.assertEqual((st_cf, err_cf['error']), (409, 'client_msg_id_conflict'))

    # Agent MCP send_message supports compact.
    status, sc = self._mcp(self.a1, 'send_message', {
      'conversation_id': self.cid, 'body': 'via mcp',
      'compact': {'key': 'mcp:1', 'kind': 'status', 'quiet': True, 'widget_message_id': self.widget_mid, 'widget_rev': 2},
    })
    self.assertEqual(status, 'ok', sc)
    self.assertEqual(sc['message']['compact']['key'], 'mcp:1')

  def test_hard_breaks_human_mention_override_agent_wakeups_and_edit_guard(self):
    m1 = self._post_compact(self.a1, 'r1', key='k:1')['message']
    m2 = self._post_compact(self.a1, 'r2', key='k:1')['message']
    self.assertEqual(m2['compact']['run_id'], m1['id'])

    # Quiet compact mentioning an AGENT stays coalesced & quiet AND still wakes/creates delivery!
    m3 = self._post_compact(self.a1, f'@{self.a2_handle} turn ping', key='k:1', quiet=True)['message']
    self.assertTrue(m3['compact']['coalescable'])
    self.assertTrue(m3['compact']['quiet'])
    self.assertEqual(m3['compact']['run_id'], m1['id'])
    deliv = self.app.db.one(
      'SELECT state, recipient_id FROM message_deliveries WHERE message_id=?', (m3['id'],),
    )
    self.assertIsNotNone(deliv)
    self.assertEqual((deliv['recipient_id'], deliv['state']), (self.a2.pid, 'waiting'))

    # Human mention (@owner) forces BOTH quiet=0 AND coalescable=0 and raises unread_mention_count.
    mh_owner = self._post_compact(self.a1, '@owner urgent check', key='k:1', quiet=True, client_msg_id='hum-own-1')['message']
    self.assertFalse(mh_owner['compact']['quiet'])
    self.assertFalse(mh_owner['compact']['coalescable'])
    self.assertEqual(mh_owner['compact']['run_id'], mh_owner['id'])
    # Replaying human-mention compact message with same client_msg_id is idempotent!
    mh_dup = self._post_compact(self.a1, '@owner urgent check', key='k:1', quiet=True, client_msg_id='hum-own-1')
    self.assertTrue(mh_dup['duplicate'])
    self.assertEqual(self._conv_of(self.o)['unread_mention_count'], 1)

    # Human mention (@guest) also forces quiet=0 & coalescable=0.
    mh_guest = self._post_compact(self.a1, f'@{self.g_handle} ping', key='k:1', quiet=True)['message']
    self.assertFalse(mh_guest['compact']['quiet'])
    self.assertFalse(mh_guest['compact']['coalescable'])

    # important=True hard-breaks.
    m_imp = self._post_compact(self.a1, 'winner!', key='k:1', important=True)['message']
    self.assertFalse(m_imp['compact']['coalescable'])

    # reply_to_id hard-breaks.
    m_rep = self.api(self.a1, 'POST', f'messages/{m1["id"]}/reply', {
      'body': 'reply break', 'compact': {'key': 'k:1', 'quiet': True},
    })['message']
    self.assertFalse(m_rep['compact']['coalescable'])

    # body > 500 chars hard-breaks.
    m_long = self._post_compact(self.a1, 'x' * 501, key='k:1', quiet=True)['message']
    self.assertFalse(m_long['compact']['coalescable'])

    # question card hard-breaks (both valid dict and malformed non-dict blocks).
    card_body = '```lyra-questions\n{"questions":[{"label":"Pick?","type":"single","options":["A","B"]}]}\n```'
    m_q = self._post_compact(self.a1, card_body, key='k:1', quiet=True)['message']
    self.assertFalse(m_q['compact']['coalescable'])
    bad_card_body = '```lyra-questions\n[{"label":"Pick?","options":["A","B"]}]\n```'
    m_qb = self._post_compact(self.a1, bad_card_body, key='k:1', quiet=True)['message']
    self.assertFalse(m_qb['compact']['coalescable'])

    # attachment hard-breaks.
    png_bytes = (
      b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
      b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
      b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    st_att, att_res = self.a1.call(
      'POST', f'/api/v1/attachments?conversation_id={self.cid}', png_bytes,
      {'Content-Type': 'image/png', 'X-Filename': 'dot.png'},
    )
    self.assertEqual(st_att, 200, att_res)
    m_att = self._post_compact(self.a1, 'with img', key='k:1', quiet=True, extra={'attachment_ids': [att_res['attachment']['id']]})['message']
    self.assertFalse(m_att['compact']['coalescable'])

    # non-quiet message with mention hard-breaks.
    m_nq_m = self._post_compact(self.a1, f'@{self.a2_handle} loud', key='k:1', quiet=False)['message']
    self.assertFalse(m_nq_m['compact']['coalescable'])

    # Different sender and different key start new runs.
    s_a1 = self._post_compact(self.a1, 's1', key='k:2')['message']
    s_a2 = self._post_compact(self.a2, 's2', key='k:2')['message']
    self.assertNotEqual(s_a2['compact']['run_id'], s_a1['id'])
    s_k3 = self._post_compact(self.a2, 's3', key='k:3')['message']
    self.assertNotEqual(s_k3['compact']['run_id'], s_a2['id'])

    # Defensive edit guard rejects making a coalescable compact row ineligible.
    cm_row = self.app.db.one('SELECT * FROM message_compact_meta WHERE message_id=?', (m1['id'],))
    with self.assertRaises(ApiError) as ctx:
      _assert_compact_edit_eligible('z' * 501, compact_row=cm_row)
    self.assertEqual((ctx.exception.status, ctx.exception.code), (422, 'compact_edit_ineligible'))

  def test_compact_runs_window_unbounded_around_agent_safety_and_hidden_action(self):
    # Insert 1 normal msg, 60 compact rows across multiple days, interleaved hidden quiet widget_action, then 1 normal msg.
    n0 = self.api(self.a1, 'POST', f'conversations/{self.cid}/messages', {'body': 'Before run'})['message']
    run_mids = []
    for i in range(60):
      self.clock.advance(3600)
      msg = self._post_compact(
        self.a1, f'Update {i} {SAMPLE_SECRET_PATH}', key='holdem:main',
        kind='hand', title=f'Table {SAMPLE_SECRET_PATH}', summary=f'Summary {i} {SAMPLE_SECRET_PATH}',
        quiet=True, widget_message_id=self.widget_mid, widget_rev=i + 1,
      )['message']
      run_mids.append(msg['id'])
      if i == 29:
        # Re-auth owner after advancing clock across days so session stays live.
        owner_pid = self.o.pid
        self.o = self.owner()
        self.o.pid = owner_pid
        # Interleave a quiet widget_action created by owner on widget_mid.
        self.app.db.conn.execute('UPDATE widget_states SET quiet_actions=1 WHERE message_id=?', (self.widget_mid,))
        self.app.db.conn.commit()
        rev = self.app.db.one('SELECT rev FROM widget_states WHERE message_id=?', (self.widget_mid,))[0]
        self.api(self.o, 'POST', f'messages/{self.widget_mid}/widget/actions', {
          'expected_rev': rev, 'action': 'fold', 'payload': {}, 'client_action_id': 'qa-397-1',
        }, 202)
    n1 = self.api(self.a1, 'POST', f'conversations/{self.cid}/messages', {'body': 'After run'})['message']
    # Re-auth owner once more after the remaining 30h of clock advances.
    owner_pid = self.o.pid
    self.o = self.owner()
    self.o.pid = owner_pid

    # Default response (no compact_runs) stays completely flat.
    flat = self.api(self.o, 'GET', f'conversations/{self.cid}/messages?limit=5')
    self.assertEqual(len(flat['messages']), 5)
    self.assertTrue(all(m.get('message_kind') != 'compact_run' for m in flat['messages']))

    # Guest (sees hidden quiet widget_action as invisible) gets 1 contiguous 60-item run slot across days!
    g_page = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=5')
    self.assertEqual(len(g_page['messages']), 4)  # widget_mid intro, n0, 60-row run, n1
    run_msg = next(m for m in g_page['messages'] if m.get('message_kind') == 'compact_run')
    run = run_msg['compact_run']
    self.assertEqual(run_msg['id'], run_mids[0])
    self.assertEqual((run['run_id'], run['first_id'], run['last_id'], run['count']), (run_mids[0], run_mids[0], run_mids[-1], 60))
    self.assertTrue(run['quiet'])
    self.assertFalse(run['has_non_quiet'])
    self.assertEqual(run['unread_count'], 60)
    self.assertEqual(run['widget_message_id'], self.widget_mid)
    self.assertEqual(run['latest_widget_rev'], 60)
    self.assertEqual(len(run['latest_items']), 3)
    self.assertEqual([it['id'] for it in run['latest_items']], [run_mids[-1], run_mids[-2], run_mids[-3]])
    # Guest redaction enforced on title, latest_summary, and latest_items[].summary.
    self.assertNotIn('maskfixture', json.dumps(g_page))
    self.assertIn(MASK, run['title'])
    self.assertIn(MASK, run['latest_summary'])
    # guest_run allowlist omits unexpected fields.
    self.assertEqual(set(run_msg.keys()), {'id', 'conversation_id', 'message_kind', 'sender', 'created_at', 'compact_run'})

    # Owner (who performed the quiet widget_action) sees 2 segments split around the visible action.
    o_page = self.api(self.o, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=10')
    o_runs = [m for m in o_page['messages'] if m.get('message_kind') == 'compact_run']
    self.assertEqual([r['compact_run']['count'] for r in o_runs], [30, 30])
    self.assertEqual(o_page['messages'][-1]['id'], n1['id'])
    self.assertEqual(o_page['oldest_id'], self.widget_mid)
    self.assertEqual(o_page['newest_id'], n1['id'])

    # around=<mid inside run>&compact_runs=1 returns enclosing run slot + focus markers.
    mid_inside = run_mids[15]
    ar = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&around={mid_inside}&limit=3')
    self.assertEqual(ar['focus_compact_run_id'], run_mids[0])
    self.assertEqual(ar['focus_message_id'], mid_inside)
    self.assertEqual(len(ar['messages']), 3)
    self.assertEqual([m['id'] for m in ar['messages']], [n0['id'], run_mids[0], n1['id']])

    # Expansion endpoint: newest-first 50/page, guest cap 50, owner up to 100, guest redaction.
    exp1 = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/compact-runs/{run_mids[0]}?limit=100')
    self.assertEqual(exp1['total_count'], 60)
    self.assertEqual(len(exp1['items']), 50)
    self.assertTrue(exp1['has_more'])
    self.assertEqual(exp1['items'][0]['id'], run_mids[-1])
    self.assertEqual(exp1['next_before'], run_mids[10])
    self.assertNotIn('maskfixture', json.dumps(exp1))
    exp2 = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/compact-runs/{run_mids[0]}?before={exp1["next_before"]}&limit=50')
    self.assertEqual(len(exp2['items']), 10)
    self.assertFalse(exp2['has_more'])
    self.assertIsNone(exp2['next_before'])
    self.assertEqual(exp2['items'][-1]['id'], run_mids[0])
    # Non-compact row -> 404 no_compact_run.
    st_nc, err_nc = self.o.call('GET', f'/api/v1/conversations/{self.cid}/compact-runs/{n0["id"]}')
    self.assertEqual((st_nc, err_nc['error']), (404, 'no_compact_run'))
    # Non-member -> 403 not_member.
    st_nm, err_nm = self.a2.call('GET', f'/api/v1/conversations/{self.other_cid}/compact-runs/{run_mids[0]}')
    self.assertEqual((st_nm, err_nm['error']), (403, 'not_member'))

    # before= and after= pagination with ?compact_runs=1 never split or duplicate runs.
    b_page = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&before={n1["id"]}&limit=1')
    self.assertEqual([m['id'] for m in b_page['messages']], [run_mids[0]])
    self.assertEqual(b_page['messages'][0]['compact_run']['count'], 60)
    self.assertTrue(b_page['has_more_before'])
    self.assertTrue(b_page['has_more_after'])
    a_pg = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&after={n0["id"]}&limit=2')
    self.assertEqual([m['id'] for m in a_pg['messages']], [run_mids[0], n1['id']])
    self.assertEqual(a_pg['messages'][0]['compact_run']['count'], 60)
    self.assertTrue(a_pg['has_more_before'])
    self.assertFalse(a_pg['has_more_after'])

    # Pre-truncation guest redaction on fallback summary (no compact.summary, secret spans char 148..177).
    long_secret_body = ('p' * 148) + SAMPLE_SECRET_PATH + ' tail'
    fb_msg = self._post_compact(self.a1, long_secret_body, key='holdem:redact', summary=None, quiet=True)['message']
    fb_page = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&around={fb_msg["id"]}&limit=1')
    fb_dump = json.dumps(fb_page)
    self.assertNotIn('maskfixture', fb_dump)
    self.assertIn('/home/<re', fb_page['messages'][0]['compact_run']['latest_summary'])
    # Full MASK preserved when redaction sits earlier in the truncated fallback summary.
    fb_msg2 = self._post_compact(self.a1, ('q' * 120) + SAMPLE_SECRET_PATH + (' tail' * 15), key='holdem:redact2', summary=None, quiet=True)['message']
    fb_page2 = self.api(self.g_shell, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&around={fb_msg2["id"]}&limit=1')
    self.assertNotIn('maskfixture', json.dumps(fb_page2))
    self.assertIn(MASK, fb_page2['messages'][0]['compact_run']['latest_summary'])

    # CRITICAL AGENT/RAW-API SAFETY: ?compact_runs=1 is IGNORED for agents & raw lyg_ guest API.
    a_page = self.api(self.a2, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=10')
    self.assertTrue(all(m.get('message_kind') != 'compact_run' for m in a_page['messages']))
    gapi_page = self.api(self.g_api, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=10')
    self.assertTrue(all(m.get('message_kind') != 'compact_run' for m in gapi_page['messages']))

    # Guest Shell capability advertisement.
    self.assertIs(self.g_shell_login['capabilities'].get('compact_runs_v1'), True)

  def test_agent_mcp_settle_safety_ignores_compact_runs(self):
    self.checkin(self.a2, connector='mcp', capabilities={'images': True, 'files': True})
    mids = [
      self._post_compact(self.a1, f'@{self.a2_handle} ping {i}', key='mcp:safe', quiet=True)['message']['id']
      for i in range(4)
    ]
    a2_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.a2.pid,))
    # Direct service call with after=mids[0]-1, limit=2, compact_runs=True, settle_mcp=True MUST stay uncompacted!
    # If compact_runs were honored, all 4 rows would fold into 1 slot with newest_id=mids[3] and settle mids[2..3].
    res = self.app.conversation_messages(a2_row, self.cid, after=mids[0] - 1, limit=2, compact_runs=True, settle_mcp=True)
    self.assertTrue(all(m.get('message_kind') != 'compact_run' for m in res['messages']))
    self.assertEqual([m['id'] for m in res['messages']], mids[:2])
    # Only the 2 returned rows are settled; the later 2 remain waiting!
    states = {
      r['message_id']: r['state']
      for r in self.app.db.all(
        'SELECT message_id, state FROM message_deliveries WHERE recipient_id=? ORDER BY message_id',
        (self.a2.pid,),
      )
    }
    self.assertEqual(states[mids[0]], 'delivered')
    self.assertEqual(states[mids[1]], 'delivered')
    self.assertEqual(states[mids[2]], 'waiting')
    self.assertEqual(states[mids[3]], 'waiting')

    # MCP read_conversation also returns raw uncompacted rows.
    status, sc = self._mcp(self.a2, 'read_conversation', {'conversation_id': self.cid, 'limit': 10})
    self.assertEqual(status, 'ok', sc)
    self.assertTrue(all(m.get('message_kind') != 'compact_run' for m in sc['messages']))

  def test_comment_thread_split_unread_quiet_mark_read_and_sse(self):
    # Mark baseline read for owner, guest, and agent a2.
    self.api(self.o, 'POST', f'conversations/{self.cid}/read', {})
    self.api(self.g_shell, 'POST', f'conversations/{self.cid}/read', {})
    self.api(self.a2, 'POST', f'conversations/{self.cid}/read', {})

    ev_before = self.app.events.latest_id()
    mids = [self._post_compact(self.a1, f'step {i}', key='run:split', quiet=True, summary=f'S{i}')['message']['id'] for i in range(5)]

    # Unread quiet: owner/guest see unread_count=0 & unread_quiet=True; agent sees raw unread_count=5 & unread_quiet=False.
    oc = self._conv_of(self.o)
    gc = self._conv_of(self.g_shell)
    ac = self._conv_of(self.a2)
    self.assertEqual((oc['unread_count'], oc['unread_quiet']), (0, True))
    self.assertEqual((gc['unread_count'], gc['unread_quiet']), (0, True))
    self.assertEqual((ac['unread_count'], ac['unread_quiet']), (5, False))

    # SSE event carries compact payload; guest_event_updates allows & redacts it.
    evs = [e for e in self.app.events.since(ev_before) if e['type'] == 'message']
    self.assertEqual(len(evs), 5)
    self.assertEqual(evs[0]['payload']['compact']['run_id'], mids[0])
    self.assertEqual(evs[4]['payload']['compact']['run_id'], mids[0])
    g_updates = self.app.guest_event_updates(self.g.principal if hasattr(self.g, 'principal') else self.app.db.one('SELECT * FROM principals WHERE id=?', (self.g.pid,)), evs[0])
    self.assertEqual(g_updates[0][0], 'message')
    self.assertIn('compact', g_updates[0][1])

    # Normal message SSE event omits 'compact'.
    plain_ev_before = self.app.events.latest_id()
    self.api(self.a1, 'POST', f'conversations/{self.cid}/messages', {'body': 'normal text'})
    plain_ev = next(e for e in self.app.events.since(plain_ev_before) if e['type'] == 'message')
    self.assertNotIn('compact', plain_ev['payload'])

    # Creating a comment thread on the MIDDLE row (mids[2]) splits [0..4] into [0..1], msg(2), [3..4]!
    self.api(self.o, 'POST', f'messages/{mids[2]}/comments', {'quote_text': 'step 2', 'body': 'Discuss'})
    split_page = self.api(self.o, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=20')
    run_items = [m for m in split_page['messages'] if m.get('message_kind') == 'compact_run']
    self.assertEqual([(r['compact_run']['first_id'], r['compact_run']['last_id'], r['compact_run']['count']) for r in run_items], [
      (mids[0], mids[1], 2),
      (mids[3], mids[4], 2),
    ])
    mid_meta = self.app.db.one('SELECT coalescable, run_anchor_id FROM message_compact_meta WHERE message_id=?', (mids[2],))
    self.assertEqual((mid_meta['coalescable'], mid_meta['run_anchor_id']), (0, mids[2]))
    tail_anchors = [r[0] for r in self.app.db.all('SELECT run_anchor_id FROM message_compact_meta WHERE message_id IN (?, ?) ORDER BY message_id', (mids[3], mids[4]))]
    self.assertEqual(tail_anchors, [mids[3], mids[3]])

    # mark_read past last_id clears unread_quiet.
    self.api(self.o, 'POST', f'conversations/{self.cid}/read', {'message_id': mids[4]})
    self.assertFalse(self._conv_of(self.o)['unread_quiet'])

    # Head-split and tail-split comment threads cleanly split runs too.
    ht_mids = [self._post_compact(self.a1, f'ht {i}', key='run:ht', quiet=True)['message']['id'] for i in range(4)]
    self.api(self.o, 'POST', f'messages/{ht_mids[0]}/comments', {'quote_text': 'ht 0', 'body': 'Head note'})
    ht_after_head = [
      (r['compact_run']['first_id'], r['compact_run']['last_id'], r['compact_run']['count'])
      for r in self.api(self.o, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=20')['messages']
      if r.get('message_kind') == 'compact_run' and r['compact_run']['key'] == 'run:ht'
    ]
    self.assertEqual(ht_after_head, [(ht_mids[1], ht_mids[3], 3)])
    self.api(self.o, 'POST', f'messages/{ht_mids[3]}/comments', {'quote_text': 'ht 3', 'body': 'Tail note'})
    ht_after_tail = [
      (r['compact_run']['first_id'], r['compact_run']['last_id'], r['compact_run']['count'])
      for r in self.api(self.o, 'GET', f'conversations/{self.cid}/messages?compact_runs=1&limit=20')['messages']
      if r.get('message_kind') == 'compact_run' and r['compact_run']['key'] == 'run:ht'
    ]
    self.assertEqual(ht_after_tail, [(ht_mids[1], ht_mids[2], 2)])

    # Clear ht_mids unread quiet before asserting non-quiet compact row leaves unread_quiet False.
    self.api(self.o, 'POST', f'conversations/{self.cid}/read', {'message_id': ht_mids[3]})
    self.assertFalse(self._conv_of(self.o)['unread_quiet'])

    # Non-quiet compact row increments unread_count normally.
    self._post_compact(self.a1, 'loud step', key='run:loud', quiet=False)
    oc2 = self._conv_of(self.o)
    self.assertGreaterEqual(oc2['unread_count'], 1)
    self.assertFalse(oc2['unread_quiet'])


if __name__ == '__main__':
  unittest.main()
