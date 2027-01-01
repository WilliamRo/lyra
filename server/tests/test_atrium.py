"""Task #377 Stage 1: Atrium backend, Schema v55, ACLs, REST, MCP, SSE, backup & downgrade_v54."""
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import unicodedata
import unittest
import urllib.request

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import atrium as atrium_mod  # noqa: E402
from lyra_server import backup, guest_stream  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v54  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_server import Client, ServerCase  # noqa: E402
from test_task365_guest_matrix import PASSWORD as GUEST_PASSWORD, _signup_grants  # noqa: E402


class _AtriumBase(ServerCase):
  def _trust(self, owner, guest, origin):
    self.api(owner, 'PATCH', f'admin/guests/{guest.pid}', {'trusted_origin': origin})

  def _make_widget(self, actor, cid, title='Sample Widget', *, mode='live', html='<b>hi</b>', controller=None):
    payload = {
      'html': html,
      'title': title,
      'mode': mode,
      'summary': f'Summary for {title}',
      'body': f'Widget {title}',
    }
    if mode == 'live':
      payload['public'] = {'ok': True}
    if controller is not None:
      payload['controller_principal_id'] = controller
    return self.api(actor, 'POST', f'conversations/{cid}/widgets', payload, 201)['message']['id']

  def _mcp_atrium(self, agent, arguments):
    body = {
      'jsonrpc': '2.0',
      'id': 1,
      'method': 'tools/call',
      'params': {'name': 'atrium', 'arguments': arguments},
    }
    st, res = agent.call('POST', '/mcp', body)
    self.assertEqual(st, 200, res)
    if 'error' in res:
      return 'rpc_error', res['error']
    r = res['result']
    sc = r.get('structuredContent') or {}
    return ('err' if r.get('isError') else 'ok'), sc

  def _set_role(self, owner, agent, role):
    if role == 'consul':
      self.api(owner, 'POST', 'senate/consuls', {'principal_id': agent.pid})
    elif role == 'senator':
      self.api(owner, 'POST', 'senate/senators', {'principal_id': agent.pid})
    elif role is None:
      self.api(owner, 'DELETE', f'senate/senators/{agent.pid}')
    else:
      raise AssertionError(role)

# 1. Schema v55, backup/restore, v54 -> v55 -> v54 -> v55 downgrade & 0600 private export
class AtriumSchemaAndDowngradeTests(_AtriumBase):
  def test_schema_v55_backup_restore_and_downgrade_v54(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('atrium_folders', backup.TABLES)
    self.assertIn('atrium_items', backup.TABLES)
    self.assertIn('atrium_audit', backup.TABLES)
    self.assertLess(backup.TABLES.index('atrium_folders'), backup.TABLES.index('atrium_items'))
    self.assertLess(backup.TABLES.index('widget_states'), backup.TABLES.index('atrium_items'))

    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'at_dg')
    proj = self.api(o, 'POST', 'projects', {'name': 'DG55', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    mid = self._make_widget(a, cid, 'Poker Table')

    res = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'client_op_id': 'seed-dg54',
      'ops': [
        {'op': 'folder_create', 'name': 'Games', 'temp_id': 'f1'},
        {'op': 'pin', 'widget_message_id': mid, 'folder_id': 'f1'},
      ],
    })
    self.assertEqual(res['rev'], 1)
    self.assertEqual(len(res['folders']), 1)
    self.assertEqual(len(res['items']), 1)

    script = load_script('downgrade_v54')
    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # (a) Pristine v54 -> v55 migration.
      v54_db = d / 'v54.sqlite'
      with closing(Database(v54_db)):
        pass
      as_v54(v54_db)
      with closing(sqlite3.connect(v54_db)) as raw:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('atrium_items', tables)
        self.assertIsNone(raw.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone())
      with closing(Database(v54_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='atrium_rev'")[0], '0')
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # (b) Backup live v56 DB and verify exact row preservation on restore.
      snap, copy = d / 'snap.sqlite', d / 'restored/copy.sqlite'
      counts = backup.backup(self.settings.db_path, snap)['rows']
      self.assertEqual(counts['atrium_folders'], 1)
      self.assertEqual(counts['atrium_items'], 1)
      self.assertEqual(counts['atrium_audit'], 2)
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
      self.assertEqual(load_script('downgrade_v56').main([str(copy), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v55').main([str(copy), '--yes']), 0)

      # (c) Downgrade v55 -> v54 under denied TMPDIR/SQLITE_TMPDIR with private 0600 export.
      denied_tmp = d / 'no_tmp'
      denied_tmp.mkdir(mode=0o500)
      old_tmpdir = os.environ.get('TMPDIR')
      old_sqtmp = os.environ.get('SQLITE_TMPDIR')
      os.environ['TMPDIR'] = str(denied_tmp)
      os.environ['SQLITE_TMPDIR'] = str(denied_tmp)
      export_file = d / 'atrium-export.json'
      try:
        self.assertEqual(script.main([str(d / 'missing.sqlite'), '--yes']), 2)
        dry_buf = io.StringIO()
        with redirect_stdout(dry_buf):
          self.assertEqual(script.main([str(copy), '--dry-run']), 0)
        self.assertIn('atrium_folders rows to drop: 1', dry_buf.getvalue())
        self.assertIn('atrium_items rows to drop: 1', dry_buf.getvalue())
        self.assertIn('atrium_audit rows to drop: 2', dry_buf.getvalue())
        with closing(sqlite3.connect(copy)) as raw:
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 55)

        # Mismatched user_version fails closed.
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=54')
          raw.commit()
        self.assertEqual(script.main([str(copy), '--yes']), 2)
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=55')
          raw.commit()

        # Refuse export to existing file or symlink.
        existing_exp = d / 'exists.json'
        existing_exp.write_text('{}', encoding='utf-8')
        self.assertEqual(script.main([str(copy), '--yes', '--export', str(existing_exp)]), 2)

        yes_buf = io.StringIO()
        with redirect_stdout(yes_buf):
          self.assertEqual(script.main([str(copy), '--yes', '--export', str(export_file)]), 0)
        # Second run refuses v54 DB.
        self.assertEqual(script.main([str(copy), '--yes']), 2)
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

      self.assertTrue(export_file.is_file())
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_file.stat().st_mode), 0o600)
      exported = json.loads(export_file.read_text(encoding='utf-8'))
      self.assertEqual(exported['atrium_rev'], 1)
      self.assertEqual(len(exported['atrium_folders']), 1)
      self.assertEqual(len(exported['atrium_items']), 1)
      self.assertEqual(len(exported['atrium_audit']), 2)

      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 54)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '54')
        self.assertIsNone(raw.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone())
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
        for dropped in ('atrium_folders', 'atrium_items', 'atrium_audit',
                        'atrium_audit_append_only', 'atrium_item_cascade_audit'):
          self.assertNotIn(dropped, names)

      # (d) Idempotent re-migration v54 -> v56 (twice).
      for _ in range(2):
        with closing(Database(copy)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.one("SELECT value FROM meta WHERE key='atrium_rev'")[0], '0')
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          self.assertEqual(reopened.one('SELECT COUNT(*) FROM atrium_items')[0], 0)

# 2. Triggers: append-only audit, RESTRICT folder delete, cascade_removed portable timestamp & locked empty folder
class AtriumTriggerTests(_AtriumBase):
  def test_triggers_append_only_restrict_and_cascade_audit(self):
    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'at_trg')
    proj = self.api(o, 'POST', 'projects', {'name': 'Trg', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    m1 = self._make_widget(a, cid, 'One')
    m2 = self._make_widget(a, cid, 'Two')

    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'folder_create', 'name': 'Locked Box', 'temp_id': 'lb'},
        {'op': 'pin', 'widget_message_id': m1, 'folder_id': 'lb'},
        {'op': 'pin', 'widget_message_id': m2},
        {'op': 'lock', 'target': {'kind': 'folder', 'id': 'lb'}, 'locked': True},
      ],
    })
    fid = r['folders'][0]['id']
    i1 = next(it['id'] for it in r['items'] if it['widget_message_id'] == m1)
    i2 = next(it['id'] for it in r['items'] if it['widget_message_id'] == m2)

    # Append-only trigger aborts UPDATE on atrium_audit.
    with self.assertRaises(sqlite3.DatabaseError) as cm:
      with self.app.db.tx() as c:
        c.execute("UPDATE atrium_audit SET op='tampered' WHERE id=1")
    self.assertIn('append-only', str(cm.exception))

    # ON DELETE RESTRICT prevents deleting a populated folder directly.
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as c:
        c.execute('DELETE FROM atrium_folders WHERE id=?', (fid,))

    # Normal unpin does NOT trigger cascade_removed.
    r2 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [{'op': 'unpin', 'item_id': i2}],
    })
    self.assertEqual(r2['rev'], 2)
    cascade_rows = self.app.db.all("SELECT * FROM atrium_audit WHERE op='cascade_removed'")
    self.assertEqual(cascade_rows, [])

    # Deleting underlying message cascades widget_states -> atrium_items and fires cascade_removed trigger.
    with self.app.db.tx() as c:
      c.execute('DELETE FROM messages WHERE id=?', (m1,))

    layout = self.api(o, 'GET', 'atrium')
    self.assertEqual(layout['rev'], 3)
    self.assertEqual(layout['items'], [])
    # Locked folder emptied by message deletion stays locked and empty.
    self.assertEqual(len(layout['folders']), 1)
    self.assertTrue(layout['folders'][0]['locked'])
    self.assertEqual(layout['folders'][0]['item_ids'], [])
    self.assertEqual(layout['folders'][0]['item_count'], 0)

    # Stale rev 2 now returns 409 with current_rev 3.
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 2, 'ops': [{'op': 'folder_rename', 'folder_id': fid, 'name': 'X'}],
    })
    self.assertEqual(st, 409)
    self.assertEqual(err['error'], 'stale_rev')
    self.assertEqual(err['current_rev'], 3)

    audit = self.api(o, 'GET', 'atrium/audit?limit=10')['entries']
    top = audit[0]
    self.assertEqual(top['op'], 'cascade_removed')
    self.assertIsNone(top['actor_principal_id'])
    self.assertIsNone(top['actor'])
    self.assertEqual(top['target_kind'], 'item')
    self.assertEqual(top['target_id'], i1)
    self.assertEqual(top['widget_message_id'], m1)
    self.assertEqual(top['rev'], 3)
    self.assertIsInstance(top['created_at'], float)
    self.assertGreater(top['created_at'], 1_700_000_000.0)

# 3. Dario's icon_ref allowlist, keyword table, FNV-1a mod 11, immutability, sha256 rejection
class AtriumIconAndTextTests(_AtriumBase):
  def test_icon_ref_catalog_keywords_fnv1a_and_text_validation(self):
    self.assertEqual(len(atrium_mod.ATRIUM_GLYPHS), 26)
    self.assertIn('traffic', atrium_mod.ATRIUM_GLYPH_SET)
    self.assertIn('server', atrium_mod.ATRIUM_GLYPH_SET)
    self.assertIn('spark', atrium_mod.ATRIUM_GLYPH_SET)
    self.assertEqual(len(atrium_mod.ATRIUM_PICKABLE_TONES), 11)
    self.assertEqual(len(atrium_mod.ATRIUM_TONES), 12)
    self.assertIn('graphite', atrium_mod.ATRIUM_TONE_SET)
    self.assertNotIn('graphite', atrium_mod.ATRIUM_PICKABLE_TONES)

    # Keyword precedence & false-positive checks.
    cases = [
      ("Texas Hold'em Table", 'cards'),
      ('Dice Roller', 'dice'),
      ('Chess Board', 'board'),
      ('Season Leaderboard', 'trophy'),        # must NOT match 'board'
      ('Lo-Fi Music Player', 'note'),
      ('Night Radio Stream', 'radio'),
      ('Photo Gallery', 'camera'),
      ('Sales Bar Chart', 'chart'),
      ('Growth Forecast', 'trend'),
      ('EEG Vitals Monitor', 'pulse'),
      ('Weekly Poll', 'poll'),
      ('Sprint Tasks Checklist', 'checklist'),
      ('Team Schedule', 'calendar'),
      ('Pomodoro Timer', 'timer'),
      ('Support Chat', 'chat'),
      ('API Spec Report', 'doc'),
      ('Reading Paper', 'book'),
      ('Campus Route Map', 'map'),
      ('World Translate', 'globe'),
      ('Lab Experiment', 'flask'),
      ('Code Diff Viewer', 'code'),
      ('Server Logs', 'term'),
      ('Colour Palette Studio', 'palette'),
      ('Scroll Controller Dialog', 'spark'),   # must NOT match roll/log
      ('Untitled Mystery', 'spark'),
    ]
    for idx, (title, want_glyph) in enumerate(cases, start=100):
      resolved = atrium_mod.resolve_auto_icon_ref(idx, title)
      parts = resolved.split(':')
      self.assertEqual(parts[0], 'glyph')
      self.assertEqual(parts[1], want_glyph, (title, resolved))
      expected_tone = atrium_mod.ATRIUM_PICKABLE_TONES[atrium_mod.fnv1a_32(idx) % 11]
      self.assertEqual(parts[2], expected_tone)
      self.assertNotEqual(parts[2], 'graphite')

    # Verify all 24 x 12 explicit pairs pass validation.
    for g in atrium_mod.ATRIUM_GLYPHS:
      for t in atrium_mod.ATRIUM_TONES:
        self.assertEqual(atrium_mod.validate_icon_ref(f'glyph:{g}:{t}'), f'glyph:{g}:{t}')

    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'at_ico')
    proj = self.api(o, 'POST', 'projects', {'name': 'Ico', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    mid = self._make_widget(a, cid, 'Poker Night')

    # Malformed sha256: refs rejected 422 bad_icon_ref; unknown valid sha256: returns 404 no_atrium_icon.
    for bad_v2 in ('sha256:' + 'a' * 64 + ':slate', 'sha256:' + 'b' * 64 + ':-', 'sha256:abc'):
      st, err = o.call('POST', '/api/v1/atrium/ops', {
        'expected_rev': 0,
        'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': bad_v2}],
      })
      self.assertEqual(st, 422, bad_v2)
      self.assertEqual(err['error'], 'bad_icon_ref')
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': 'sha256:' + 'c' * 64}],
    })
    self.assertEqual(st, 404)
    self.assertEqual(err['error'], 'no_atrium_icon')

    # Unknown glyph / tone / malformed rejected 422 bad_icon_ref.
    for bad_ref in ('glyph:rocket:slate', 'glyph:cards:neon', 'emoji:star', '', 'glyph:cards:slate:extra'):
      st, err = o.call('POST', '/api/v1/atrium/ops', {
        'expected_rev': 0,
        'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': bad_ref}],
      })
      self.assertEqual(st, 422, bad_ref)
      self.assertEqual(err['error'], 'bad_icon_ref')

    # Auto pin resolves and stores explicit glyph:cards:<tone>; later title change does NOT repaint stored icon_ref.
    want_auto = atrium_mod.resolve_auto_icon_ref(mid, 'Poker Night')
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [{'op': 'pin', 'widget_message_id': mid, 'icon_ref': 'auto'}],
    })
    iid = r['items'][0]['id']
    self.assertEqual(r['items'][0]['icon_ref'], want_auto)
    self.api(a, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 1, 'title': 'Music Studio'})
    after_rename = self.api(o, 'GET', 'atrium')
    self.assertEqual(after_rename['items'][0]['icon_ref'], want_auto)
    self.assertEqual(after_rename['items'][0]['effective_label'], 'Music Studio')

    # set_icon with null rejected; explicit graphite fallback accepted.
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 1, 'ops': [{'op': 'set_icon', 'item_id': iid, 'icon_ref': None}],
    })
    self.assertEqual(st, 422)
    self.assertEqual(err['error'], 'bad_icon_ref')
    r2 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1, 'ops': [{'op': 'set_icon', 'item_id': iid, 'icon_ref': 'glyph:spark:graphite'}],
    })
    self.assertEqual(r2['items'][0]['icon_ref'], 'glyph:spark:graphite')

    # NFC normalization, <= 40 chars, bidi / control / secret rejection.
    nfd_40 = ('e\u0301') * 40  # 80 codepoints NFD, 40 chars NFC -> allowed!
    r3 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 2, 'ops': [{'op': 'set_label', 'item_id': iid, 'label': nfd_40}],
    })
    self.assertEqual(r3['items'][0]['label'], unicodedata.normalize('NFC', nfd_40))
    self.assertEqual(len(r3['items'][0]['label']), 40)

    for bad_lbl in ('x' * 41, '   ', 'bad\nline', 'bad\x00null', 'bad\u202eoverride', 'bad\u2066iso', 'bad\u200frlm'):
      st, err = o.call('POST', '/api/v1/atrium/ops', {
        'expected_rev': 3, 'ops': [{'op': 'set_label', 'item_id': iid, 'label': bad_lbl}],
      })
      self.assertEqual(st, 422, repr(bad_lbl))
      self.assertEqual(err['error'], 'bad_atrium_label')

    # Secret rejected by reject_secrets.
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 3, 'ops': [{'op': 'set_label', 'item_id': iid, 'label': 'Bearer ' + 'a1' * 16}],
    })
    self.assertEqual(st, 422)
    self.assertEqual(err['error'], 'credential_rejected')

    # Clearing custom label with null restores widget title as effective_label.
    r4 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 3, 'ops': [{'op': 'set_label', 'item_id': iid, 'label': None}],
    })
    self.assertIsNone(r4['items'][0]['label'])
    self.assertEqual(r4['items'][0]['effective_label'], 'Music Studio')

# 4. Atomic batch, temp_id, dense 1024*(i+1) renumbering, rollback, actor-scoped client_op_id
class AtriumAtomicBatchTests(_AtriumBase):
  def test_atomic_batch_idempotency_dense_order_and_cache_control(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'at_con_id')
    self._set_role(o, consul, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'Atom', 'member_ids': [consul.pid]})['project']
    cid = proj['conversation_id']
    m1 = self._make_widget(consul, cid, 'Alpha')
    m2 = self._make_widget(consul, cid, 'Beta')
    m3 = self._make_widget(consul, cid, 'Gamma')

    # Verify Cache-Control: private, no-store on GET, POST ops, and GET audit.
    st, body = o.call('GET', '/api/v1/atrium')
    self.assertEqual(st, 200)
    self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual(body, {'rev': 0, 'order': [], 'folders': [], 'items': [], 'remote_items': [], 'bar': {'rev': 0, 'items': []}})

    # Atomic rollback: op 1 succeeds, op 2 fails -> nothing committed, rev stays 0.
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0,
      'client_op_id': 'rolled-back',
      'ops': [
        {'op': 'folder_create', 'name': 'Ghost', 'temp_id': 'g'},
        {'op': 'pin', 'widget_message_id': 99999999},
      ],
    })
    self.assertEqual(st, 404)
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 0)
    self.assertEqual(self.api(o, 'GET', 'atrium')['folders'], [])
    self.assertEqual(self.api(o, 'GET', 'atrium/audit')['entries'], [])

    # Valid batch using temp_id, before, and multiple ops -> single rev bump, 1024*(i+1) dense sort_keys.
    ops1 = [
      {'op': 'pin', 'widget_message_id': m1},
      {'op': 'folder_create', 'name': 'Work', 'temp_id': 'w1', 'before': {'kind': 'item', 'id': 1}},
      {'op': 'pin', 'widget_message_id': m2, 'folder_id': 'w1'},
      {'op': 'pin', 'widget_message_id': m3, 'folder_id': 'w1', 'before': {'kind': 'item', 'id': 2}},
    ]
    st, res1 = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0, 'client_op_id': 'shared-id-1', 'ops': ops1,
    })
    self.assertEqual(st, 200, res1)
    self.assertEqual(o.last_headers.get('Cache-Control'), 'private, no-store')
    self.assertEqual(res1['rev'], 1)
    f_id = res1['folders'][0]['id']
    # Folder 'Work' was placed before item 1 at top level; inside folder m3 precedes m2.
    self.assertEqual(res1['order'], [{'kind': 'folder', 'id': f_id}, {'kind': 'item', 'id': 1}])
    i2 = next(it['id'] for it in res1['items'] if it['widget_message_id'] == m2)
    i3 = next(it['id'] for it in res1['items'] if it['widget_message_id'] == m3)
    self.assertEqual(res1['folders'][0]['item_ids'], [i3, i2])
    self.assertEqual(res1['folders'][0]['item_count'], 2)
    # Check dense 1024 * (i + 1) sort_keys in DB.
    self.assertEqual(self.app.db.one('SELECT sort_key FROM atrium_folders WHERE id=?', (f_id,))[0], 1024)
    self.assertEqual(self.app.db.one('SELECT sort_key FROM atrium_items WHERE id=1')[0], 2048)
    self.assertEqual(self.app.db.one('SELECT sort_key FROM atrium_items WHERE id=?', (i3,))[0], 1024)
    self.assertEqual(self.app.db.one('SELECT sort_key FROM atrium_items WHERE id=?', (i2,))[0], 2048)
    # Every item carries canonical conversation_id.
    for it in res1['items']:
      self.assertEqual(it['conversation_id'], cid)

    # Actor-scoped idempotency: Consul uses the SAME client_op_id 'shared-id-1' -> succeeds independently!
    kind, c_res = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': 1, 'client_op_id': 'shared-id-1',
      'ops': [{'op': 'folder_rename', 'folder_id': f_id, 'name': 'Workspace'}],
    })
    self.assertEqual(kind, 'ok', c_res)
    self.assertEqual(c_res['rev'], 2)

    # Owner replays original client_op_id 'shared-id-1' with same ops EVEN AFTER rev moved to 2 -> returns cached res1!
    replay = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0, 'client_op_id': 'shared-id-1', 'ops': ops1,
    })
    self.assertEqual(replay, res1)
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 2)  # rev did NOT bump!

    # Owner reuses client_op_id 'shared-id-1' with DIFFERENT ops -> 409 client_op_id_conflict!
    st, conflict = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 2, 'client_op_id': 'shared-id-1',
      'ops': [{'op': 'folder_rename', 'folder_id': f_id, 'name': 'Other'}],
    })
    self.assertEqual(st, 409)
    self.assertEqual(conflict['error'], 'client_op_id_conflict')

    # >32 ops rejected 422, empty ops rejected 422.
    st, _ = o.call('POST', '/api/v1/atrium/ops', {'expected_rev': 2, 'ops': []})
    self.assertEqual(st, 422)
    st, _ = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 2, 'ops': [{'op': 'folder_rename', 'folder_id': f_id, 'name': 'X'}] * 33,
    })
    self.assertEqual(st, 422)

    # folder_delete move_to_top vs unpin.
    r_del = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'folder_delete', 'folder_id': f_id, 'items': 'move_to_top'}],
    })
    self.assertEqual(r_del['folders'], [])
    self.assertEqual(r_del['order'], [{'kind': 'item', 'id': i3}, {'kind': 'item', 'id': i2}, {'kind': 'item', 'id': 1}])

# 4b. Where new pins land (Task #430)
class AtriumPinPlacementTests(_AtriumBase):
  def test_new_root_pins_go_left_while_folder_pins_and_moves_append(self):
    """Task #430: a pin without `before` leads the top level; folders, moves and new folders still append."""
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'at_con_left')
    self._set_role(o, consul, 'consul')
    cid = self.api(o, 'POST', 'projects', {'name': 'Left', 'member_ids': [consul.pid]})['project']['conversation_id']
    mids = []
    for i in range(7):
      if i == 4:
        self.clock.advance(61)    # past the per-minute widget upload limit
      mids.append(self._make_widget(consul, cid, f'App {i}'))
    item = lambda res, i: {'kind': 'item', 'id': next(x['id'] for x in res['items'] if x['widget_message_id'] == mids[i])}

    # 1. Separate requests, `before` null or absent, API and MCP: each new app leads.
    r = self.api(o, 'POST', 'atrium/ops', {'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': mids[0]}]})
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': r['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mids[1], 'folder_id': None, 'before': None}]})
    self.assertEqual(r['order'], [item(r, 1), item(r, 0)])
    k, r = self._mcp_atrium(consul, {'op': 'apply', 'expected_rev': r['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mids[2]}]})
    self.assertEqual(k, 'ok', r)
    a, b, c = item(r, 0), item(r, 1), item(r, 2)
    self.assertEqual(r['order'], [c, b, a])

    # 2. An explicit `before` still wins, and a new folder still goes last.
    r = self.api(o, 'POST', 'atrium/ops', {'expected_rev': r['rev'], 'ops': [
      {'op': 'pin', 'widget_message_id': mids[3], 'before': a},
      {'op': 'folder_create', 'name': 'Tools', 'temp_id': 'f'},
      {'op': 'pin', 'widget_message_id': mids[4], 'folder_id': 'f'},
      {'op': 'pin', 'widget_message_id': mids[5], 'folder_id': 'f', 'before': None},
    ]})
    d, folder = item(r, 3), {'kind': 'folder', 'id': r['folders'][0]['id']}
    self.assertEqual(r['order'], [c, b, d, a, folder])
    # 3. Inside a folder new apps append.
    self.assertEqual(r['folders'][0]['item_ids'], [item(r, 4)['id'], item(r, 5)['id']])

    # 4. Moving to the top level without `before` still means the right end.
    r = self.api(o, 'POST', 'atrium/ops', {'expected_rev': r['rev'], 'ops': [
      {'op': 'move', 'target': c, 'folder_id': None, 'before': None},
      {'op': 'move', 'target': item(r, 4), 'folder_id': None, 'before': None},
    ]})
    self.assertEqual(r['order'], [b, d, a, folder, c, item(r, 4)])

    # 5. Sort keys stay dense, and the audit records the stored key.
    r = self.api(o, 'POST', 'atrium/ops', {'expected_rev': r['rev'], 'ops': [{'op': 'pin', 'widget_message_id': mids[6]}]})
    self.assertEqual(r['order'][0], item(r, 6))
    with self.app.db.read() as c:
      keys = [c.execute(f"SELECT sort_key FROM atrium_{e['kind']}s WHERE id=?", (e['id'],)).fetchone()[0] for e in r['order']]
    self.assertEqual(keys, [1024 * (i + 1) for i in range(7)])
    entry = self.api(o, 'GET', 'atrium/audit')['entries'][0]
    self.assertEqual((entry['op'], entry['after']['sort_key']), ('pin', 1024))


# 5. Complete ACL matrix (Owner, Consul, Senator, Agent, Guest, lyg_, lygs_, lywb_, mcp_read_all, live demotion)
class AtriumAclMatrixTests(_AtriumBase):
  def test_acl_matrix_guest_written_and_role_revocation(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'at_consul')
    sen1 = self.agent(o, 'at_sen1')
    sen2 = self.agent(o, 'at_sen2')
    plain = self.agent(o, 'at_plain')
    self._set_role(o, consul, 'consul')
    self._set_role(o, sen1, 'senator')
    self._set_role(o, sen2, 'senator')
    # Grant mcp_read_all=1 to Consul and Senator to verify Atrium strictly ignores mcp_read_all!
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET mcp_read_all=1 WHERE id IN (?, ?)', (consul.pid, sen1.pid))

    shared_proj = self.api(o, 'POST', 'projects', {
      'name': 'Shared', 'member_ids': [consul.pid, sen1.pid, sen2.pid, plain.pid],
    })['project']
    shared_cid = shared_proj['conversation_id']
    secret_proj = self.api(o, 'POST', 'projects', {'name': 'Secret', 'member_ids': [plain.pid]})['project']
    secret_cid = secret_proj['conversation_id']

    # Setup Guest account with live widget permission, lyg_ token, and lygs_ shell token.
    guest = _signup_grants(
      self, o, 'at_guest',
      can_message_agents=True, can_create_live_widget=True,
      project_grants=[dict(project_id=shared_proj['id'], edit_widget_state=1, wake='all')],
    )
    g_pid = guest.pid
    self.api(o, 'PATCH', f'admin/guests/{g_pid}', {'trusted_origin': 'https://guest.example'})
    g_tok_resp = self.api(o, 'POST', f'admin/guests/{g_pid}/token/rotate', {}, 201)
    lyg_client = Client(self.base, origin=None)
    lyg_client.token = g_tok_resp['token']
    sh_st, sh_res = Client(self.base, origin='https://guest.example').call(
      'POST', '/api/v1/auth/guest/shell-login', {'username': 'at_guest', 'password': GUEST_PASSWORD},
    )
    self.assertEqual(sh_st, 200, sh_res)
    lygs_client = Client(self.base, origin='https://guest.example')
    lygs_client.token = sh_res['token']

    m_owner_target = self._make_widget(consul, shared_cid, 'Owner Pinned')
    m_sen1 = self._make_widget(sen1, shared_cid, 'Senator One')
    m_sen2 = self._make_widget(sen2, shared_cid, 'Senator Two')
    m_secret = self._make_widget(plain, secret_cid, 'Secret Chat Widget')
    m_guest = self._make_widget(guest, shared_cid, 'Guest Game', mode='static')

    # Issue a lywb_ widget bot token on m_owner_target.
    bot_issued = self.api(consul, 'POST', f'messages/{m_owner_target}/widget/bot', {
      'label': 'Bot377', 'scopes': ['read_state'],
    }, 201)
    lywb_client = Client(self.base, origin=None)
    lywb_client.token = bot_issued['token']

    # REST isolation: unauth -> 401; plain/guest/lyg_/lygs_/lywb_ rejected on GET/POST/audit & icons;
    # Consul & Senator can reach EITHER /api/v1/atrium & /ops, while /audit stays Owner-only ADMIN_API (403).
    anon = Client(self.base)
    self.assertEqual(anon.call('GET', '/api/v1/atrium')[0], 401)
    self.assertEqual(anon.call('POST', '/api/v1/atrium/ops', {'expected_rev': 0, 'ops': []})[0], 401)
    self.assertEqual(anon.call('GET', '/api/v1/atrium/audit')[0], 401)
    self.assertEqual(anon.call('GET', '/api/v1/atrium/icons')[0], 401)
    for curator in (consul, sen1):
      self.assertEqual(curator.call('GET', '/api/v1/atrium')[0], 200)
      self.assertEqual(curator.call('GET', '/api/v1/atrium/icons')[0], 200)
      self.assertEqual(curator.call('GET', '/api/v1/atrium/audit')[0], 403)
    # REST ops enforce the same role checks as MCP without bumping rev from 0:
    # Senator cannot folder_create; Consul cannot lock (owner_only).
    st_fc, err_fc = sen1.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0, 'ops': [{'op': 'folder_create', 'name': 'X'}],
    })
    self.assertEqual((st_fc, err_fc.get('error')), (403, 'atrium_forbidden'))
    st_lk, err_lk = consul.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 0, 'ops': [{'op': 'lock', 'target': {'kind': 'item', 'id': 1}, 'locked': True}],
    })
    self.assertEqual((st_lk, err_lk.get('error')), (403, 'owner_only'))
    # Pure browser Guest gets their own isolated personal Atrium on GET /api/v1/atrium (never org Atrium),
    # while folder ops, /audit, and /icons remain 403; plain/lyg_/lygs_/lywb_ stay rejected everywhere.
    st_g_get, g_atrium = guest.call('GET', '/api/v1/atrium')
    self.assertEqual((st_g_get, g_atrium.get('items'), g_atrium.get('folders')), (200, [], []))
    for method, path, body in (
        ('POST', '/api/v1/atrium/ops', {'expected_rev': 0, 'ops': [{'op': 'folder_create', 'name': 'X'}]}),
        ('GET', '/api/v1/atrium/audit', None),
        ('GET', '/api/v1/atrium/icons', None),
    ):
      st, _ = guest.call(method, path, body)
      self.assertEqual(st, 403, (method, path, st))
    for blocked, want_statuses in (
        (plain, (403,)),
        (lyg_client, (401, 403)),
        (lygs_client, (401, 403)),
        (lywb_client, (403,)),
    ):
      for method, path, body in (
          ('GET', '/api/v1/atrium', None),
          ('POST', '/api/v1/atrium/ops', {'expected_rev': 0, 'ops': [{'op': 'folder_create', 'name': 'X'}]}),
          ('GET', '/api/v1/atrium/audit', None),
          ('GET', '/api/v1/atrium/icons', None),
      ):
        st, _ = blocked.call(method, path, body)
        self.assertIn(st, want_statuses, (method, path, st))

    # Plain agent (no role) gets 403 atrium_forbidden on MCP list & apply.
    k, sc = self._mcp_atrium(plain, {'op': 'list'})
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'atrium_forbidden', 403))
    k, sc = self._mcp_atrium(plain, {'op': 'apply', 'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': m_sen1}]})
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'atrium_forbidden', 403))

    # Guest MCP cannot invoke atrium.
    st_g, g_rpc = lyg_client.call('POST', '/mcp', {
      'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'atrium', 'arguments': {'op': 'list'}},
    })
    self.assertEqual(st_g, 200)
    self.assertTrue('error' in g_rpc or g_rpc.get('result', {}).get('isError'))

    # Consul & Senator CANNOT pin unjoined secret widget (despite mcp_read_all=1!) or nonexistent ID (same 403 not_readable).
    for seat in (consul, sen1):
      for bad_mid in (m_secret, 88888888):
        k, sc = self._mcp_atrium(seat, {
          'op': 'apply', 'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': bad_mid}],
        })
        self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'not_readable', 403))

    # Consul & Senator CANNOT pin Guest-written widget -> 403 guest_widget_owner_pin_only.
    for seat in (consul, sen1):
      k, sc = self._mcp_atrium(seat, {
        'op': 'apply', 'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': m_guest}],
      })
      self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'guest_widget_owner_pin_only', 403))

    # Even if a controller hot-swaps a Guest-created live widget's bundle, original_creator stays Guest -> STILL blocked!
    self.api(consul, 'POST', 'checkin', {
      'provider': 'test', 'runtime': 'test', 'connector': 'legatus',
      'capabilities': {'guest_widget_actions': True},
    })
    m_guest_live = self._make_widget(guest, shared_cid, 'Guest Live', mode='live', controller=consul.pid)
    self.api(consul, 'PATCH', f'messages/{m_guest_live}/widget', {
      'expected_rev': 1, 'html': '<b>swapped by consul</b>',
    })
    k, sc = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': 0, 'ops': [{'op': 'pin', 'widget_message_id': m_guest_live}],
    })
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'guest_widget_owner_pin_only', 403))

    # Owner CAN pin Guest-written (both static & swapped live) + unlocked item + unlocked & locked folders.
    r0 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'pin', 'widget_message_id': m_owner_target},
        {'op': 'pin', 'widget_message_id': m_guest_live},
        {'op': 'folder_create', 'name': 'OpenFolder', 'temp_id': 'open_f'},
        {'op': 'folder_create', 'name': 'Vault', 'temp_id': 'lock_f'},
        {'op': 'lock', 'target': {'kind': 'folder', 'id': 'lock_f'}, 'locked': True},
      ],
    })
    rev = r0['rev']
    owner_item_id = next(it['id'] for it in r0['items'] if it['widget_message_id'] == m_owner_target)
    guest_item = next(it for it in r0['items'] if it['widget_message_id'] == m_guest_live)
    self.assertTrue(guest_item['widget']['guest_written'])
    self.assertEqual(guest_item['widget']['guest_author']['id'], g_pid)
    open_fid = next(f['id'] for f in r0['folders'] if f['name'] == 'OpenFolder')
    lock_fid = next(f['id'] for f in r0['folders'] if f['name'] == 'Vault')

    # Consul edits Owner's UNLOCKED item (allowed!), renames unlocked folder (allowed!), cannot lock (403 owner_only).
    k, sc = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [
        {'op': 'set_label', 'item_id': owner_item_id, 'label': 'Consul Renamed'},
        {'op': 'set_icon', 'item_id': owner_item_id, 'icon_ref': 'glyph:code:teal'},
        {'op': 'folder_rename', 'folder_id': open_fid, 'name': 'Curated'},
      ],
    })
    self.assertEqual(k, 'ok', sc)
    rev = sc['rev']
    k, sc = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [{'op': 'lock', 'target': {'kind': 'item', 'id': owner_item_id}, 'locked': True}],
    })
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'owner_only', 403))

    # Owner locks owner_item_id -> Consul now gets 403 owner_locked!
    r_lock = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'lock', 'target': {'kind': 'item', 'id': owner_item_id}, 'locked': True}],
    })
    rev = r_lock['rev']
    for bad_op in (
        {'op': 'set_label', 'item_id': owner_item_id, 'label': 'Nope'},
        {'op': 'unpin', 'item_id': owner_item_id},
        {'op': 'move', 'target': {'kind': 'item', 'id': owner_item_id}, 'folder_id': open_fid, 'before': None},
        {'op': 'folder_rename', 'folder_id': lock_fid, 'name': 'Break'},
        {'op': 'folder_delete', 'folder_id': lock_fid, 'items': 'move_to_top'},
        {'op': 'pin', 'widget_message_id': m_sen2, 'folder_id': lock_fid},
    ):
      k, sc = self._mcp_atrium(consul, {'op': 'apply', 'expected_rev': rev, 'ops': [bad_op]})
      self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'owner_locked', 403), bad_op)

    # Senator pins own widget, reorders it BEFORE Owner-locked item (neighbor shift allowed!), moves into unlocked folder.
    k, sc = self._mcp_atrium(sen1, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [
        {'op': 'pin', 'widget_message_id': m_sen1, 'before': {'kind': 'item', 'id': owner_item_id}},
      ],
    })
    self.assertEqual(k, 'ok', sc)
    rev = sc['rev']
    sen1_item_id = next(it['id'] for it in sc['items'] if it['widget_message_id'] == m_sen1)
    pos = sc['order'].index({'kind': 'item', 'id': sen1_item_id})
    self.assertEqual(sc['order'][pos + 1], {'kind': 'item', 'id': owner_item_id})

    # Senator drops own unlocked item into existing unlocked folder and relabels it.
    k, sc = self._mcp_atrium(sen1, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [
        {'op': 'move', 'target': {'kind': 'item', 'id': sen1_item_id}, 'folder_id': open_fid, 'before': None},
        {'op': 'set_label', 'item_id': sen1_item_id, 'label': 'My Tool'},
      ],
    })
    self.assertEqual(k, 'ok', sc)
    rev = sc['rev']

    # Senator CANNOT edit/move/unpin another's item, create/rename/delete/move folders, or lock.
    for bad_op, want_err in (
        ({'op': 'set_label', 'item_id': guest_item['id'], 'label': 'Hijack'}, 'atrium_forbidden'),
        ({'op': 'unpin', 'item_id': guest_item['id']}, 'atrium_forbidden'),
        ({'op': 'folder_create', 'name': 'SenFolder'}, 'atrium_forbidden'),
        ({'op': 'folder_rename', 'folder_id': open_fid, 'name': 'SenRename'}, 'atrium_forbidden'),
        ({'op': 'folder_delete', 'folder_id': open_fid, 'items': 'move_to_top'}, 'atrium_forbidden'),
        ({'op': 'move', 'target': {'kind': 'folder', 'id': open_fid}, 'folder_id': None, 'before': None}, 'atrium_forbidden'),
        ({'op': 'lock', 'target': {'kind': 'item', 'id': sen1_item_id}, 'locked': True}, 'owner_only'),
    ):
      k, sc = self._mcp_atrium(sen1, {'op': 'apply', 'expected_rev': rev, 'ops': [bad_op]})
      self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', want_err, 403), bad_op)

    # Senator 2 cannot touch Senator 1's item.
    k, sc = self._mcp_atrium(sen2, {
      'op': 'apply', 'expected_rev': rev, 'ops': [{'op': 'unpin', 'item_id': sen1_item_id}],
    })
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'atrium_forbidden', 403))

    # Owner locks open_fid -> Senator 1's item inside locked folder now counts as locked!
    r_lf = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'lock', 'target': {'kind': 'folder', 'id': open_fid}, 'locked': True}],
    })
    rev = r_lf['rev']
    k, sc = self._mcp_atrium(sen1, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [{'op': 'move', 'target': {'kind': 'item', 'id': sen1_item_id}, 'folder_id': None, 'before': None}],
    })
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'owner_locked', 403))

    # Consul cannot delete unlocked folder if it contains an individually locked item!
    r_ul = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [
        {'op': 'lock', 'target': {'kind': 'folder', 'id': open_fid}, 'locked': False},
        {'op': 'lock', 'target': {'kind': 'item', 'id': sen1_item_id}, 'locked': True},
      ],
    })
    rev = r_ul['rev']
    for mode in ('unpin', 'move_to_top'):
      k, sc = self._mcp_atrium(consul, {
        'op': 'apply', 'expected_rev': rev,
        'ops': [{'op': 'folder_delete', 'folder_id': open_fid, 'items': mode}],
      })
      self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'owner_locked', 403), mode)

    # Live demotion immediately revokes Atrium access while keeping pinned items & pinned_by intact.
    self._set_role(o, sen1, None)
    k, sc = self._mcp_atrium(sen1, {'op': 'list'})
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'atrium_forbidden', 403))
    cur = self.api(o, 'GET', 'atrium')
    still = next(it for it in cur['items'] if it['id'] == sen1_item_id)
    self.assertEqual(still['pinned_by'], sen1.pid)

# 6. Caps (64 items, 16 folders, 24/folder) and rate limits (30/min curator, 120/min Owner)
class AtriumCapsAndRatesTests(_AtriumBase):
  def test_caps_and_rate_limits(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'at_cap')
    self._set_role(o, consul, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'Caps', 'member_ids': [consul.pid]})['project']
    cid = proj['conversation_id']

    # 16 folders cap -> 17th fails 409 atrium_full.
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [{'op': 'folder_create', 'name': f'F{i}'} for i in range(16)],
    })
    rev = r['rev']
    f0 = r['folders'][0]['id']
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev, 'ops': [{'op': 'folder_create', 'name': 'F16'}],
    })
    self.assertEqual(st, 409)
    self.assertEqual(err['error'], 'atrium_full')

    # Seed 65 static widgets across clock ticks (respecting widget_upload_rate) for cap testing.
    mids = []
    for i in range(65):
      if i and i % 5 == 0:
        self.clock.advance(610)
      mids.append(self._make_widget(consul, cid, f'W{i}', mode='static'))
    # 24 items in folder f0 -> 25th fails 409 atrium_full.
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mids[i], 'folder_id': f0} for i in range(24)],
    })
    rev = r['rev']
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mids[24], 'folder_id': f0}],
    })
    self.assertEqual(st, 409)
    self.assertEqual(err['error'], 'atrium_full')

    # Fill to 64 total items across 2 batches (24 + 20 + 20 = 64) -> 65th fails 409 atrium_full.
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mids[i]} for i in range(24, 44)],
    })
    rev = r['rev']
    r = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'pin', 'widget_message_id': mids[i]} for i in range(44, 64)],
    })
    rev = r['rev']
    self.assertEqual(len(r['items']), 64)
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev, 'ops': [{'op': 'pin', 'widget_message_id': mids[64]}],
    })
    self.assertEqual(st, 409)
    self.assertEqual(err['error'], 'atrium_full')

    # Curator rate limit: 30 changes/min -> 31st returns 429 rate_limited; +61s recovers.
    self.clock.advance(65)
    for i in range(30):
      k, sc = self._mcp_atrium(consul, {
        'op': 'apply', 'expected_rev': rev,
        'ops': [{'op': 'folder_rename', 'folder_id': f0, 'name': f'C{i}'}],
      })
      self.assertEqual(k, 'ok', (i, sc))
      rev = sc['rev']
    k, sc = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [{'op': 'folder_rename', 'folder_id': f0, 'name': 'Over'}],
    })
    self.assertEqual((k, sc.get('error'), sc.get('status')), ('err', 'rate_limited', 429))
    self.assertGreaterEqual(sc.get('retry_after', 0), 1)
    self.clock.advance(61)
    k, sc = self._mcp_atrium(consul, {
      'op': 'apply', 'expected_rev': rev,
      'ops': [{'op': 'folder_rename', 'folder_id': f0, 'name': 'Recovered'}],
    })
    self.assertEqual(k, 'ok', sc)
    rev = sc['rev']

    # Owner rate limit: 120 changes/min -> 121st returns 429 with Retry-After header; +61s recovers.
    self.clock.advance(65)
    for i in range(120):
      r = self.api(o, 'POST', 'atrium/ops', {
        'expected_rev': rev,
        'ops': [{'op': 'folder_rename', 'folder_id': f0, 'name': f'O{i}'}],
      })
      rev = r['rev']
    st, err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': rev,
      'ops': [{'op': 'folder_rename', 'folder_id': f0, 'name': 'OverOwner'}],
    })
    self.assertEqual(st, 429)
    self.assertEqual(err['error'], 'rate_limited')
    self.assertTrue(o.last_headers.get('Retry-After'))

# 7. Owner-only board() counts (ended incl., empty folders excl.), audit pagination, and SSE isolation
class AtriumBoardAuditSseTests(_AtriumBase):
  def test_board_summary_audit_pagination_and_owner_only_sse(self):
    self.assertNotIn('atrium', guest_stream.UPDATE_TYPES)
    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'at_sse')
    proj = self.api(o, 'POST', 'projects', {'name': 'Sse', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    guest = _signup_grants(
      self, o, 'at_sse_guest',
      project_grants=[dict(project_id=proj['id'], wake='all')],
    )
    m1 = self._make_widget(a, cid, 'Live App')

    b0 = self.api(o, 'GET', 'board')
    self.assertEqual(b0['atrium_rev'], 0)
    self.assertEqual(b0['atrium_count'], 0)

    # Empty folder does NOT increment atrium_count!
    r1 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0, 'ops': [{'op': 'folder_create', 'name': 'Empty'}],
    })
    self.assertEqual(r1['rev'], 1)
    b1 = self.api(o, 'GET', 'board')
    self.assertEqual(b1['atrium_rev'], 1)
    self.assertEqual(b1['atrium_count'], 0)

    # Pin live widget, then end it -> ended widget stays pinned & counted in atrium_count!
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1, 'ops': [{'op': 'pin', 'widget_message_id': m1}],
    })
    self.api(a, 'PATCH', f'messages/{m1}/widget', {'expected_rev': 1, 'ended': True})
    b2 = self.api(o, 'GET', 'board')
    self.assertEqual(b2['atrium_rev'], 2)
    self.assertEqual(b2['atrium_count'], 1)
    lay = self.api(o, 'GET', 'atrium')
    self.assertTrue(lay['items'][0]['widget']['ended'])

    # Owner SSE receives 'atrium' event {rev, count}; Guest SSE NEVER receives 'atrium'.
    last_id = self.app.events.latest_id()
    owner_lines = []
    guest_lines = []

    def read_sse(client, out_list, target_substr):
      req = urllib.request.Request(f'{self.base}/api/v1/events?last={last_id}')
      try:
        with client.opener.open(req, timeout=4) as resp:
          for raw in resp:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            out_list.append(line)
            if target_substr and target_substr in line:
              break
      except Exception:  # noqa: BLE001
        pass

    t_o = threading.Thread(target=read_sse, args=(o, owner_lines, '"rev": 3'), daemon=True)
    t_g = threading.Thread(target=read_sse, args=(guest, guest_lines, 'event: message'), daemon=True)
    t_o.start()
    t_g.start()
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 2, 'ops': [{'op': 'set_label', 'item_id': lay['items'][0]['id'], 'label': 'Ended App'}],
    })
    # Also emit a visible message so Guest SSE finishes promptly and proves stream worked without leaking 'atrium'.
    self.api(o, 'POST', f'conversations/{cid}/messages', {'body': 'ping guest'})
    t_o.join(timeout=5)
    t_g.join(timeout=5)

    self.assertTrue(any(ln == 'event: atrium' for ln in owner_lines), owner_lines)
    atrium_data = next(
      json.loads(owner_lines[i + 1][len('data: '):])
      for i, ln in enumerate(owner_lines)
      if ln == 'event: atrium' and i + 1 < len(owner_lines) and owner_lines[i + 1].startswith('data: ')
    )
    self.assertEqual(atrium_data['rev'], 3)
    self.assertEqual(atrium_data['count'], 1)
    self.assertFalse(any('atrium' in ln for ln in guest_lines), guest_lines)

    # Audit pagination (before & limit <= 100) + bad param rejection.
    p1 = self.api(o, 'GET', 'atrium/audit?limit=2')
    self.assertEqual(len(p1['entries']), 2)
    self.assertTrue(p1['has_more'])
    self.assertEqual(p1['next_before'], p1['entries'][-1]['id'])
    p2 = self.api(o, 'GET', f"atrium/audit?before={p1['next_before']}&limit=2")
    self.assertEqual(len(p2['entries']), 1)
    self.assertFalse(p2['has_more'])
    self.assertEqual([e['op'] for e in p1['entries'] + p2['entries']], ['set_label', 'pin', 'folder_create'])
    self.assertEqual(o.call('GET', '/api/v1/atrium/audit?limit=101')[0], 422)
    self.assertEqual(o.call('GET', '/api/v1/atrium/audit?limit=0')[0], 422)
    self.assertEqual(o.call('GET', '/api/v1/atrium/audit?unknown=1')[0], 422)


# 8. Curator readability projection & live redaction on list, apply, and client_op_id replay (#3666 P2)
class AtriumCuratorRedactionTests(_AtriumBase):
  REDACTED_KEYS = frozenset({'id', 'folder_id', 'locked', 'pinned_by', 'icon_ref', 'hidden'})
  FORBIDDEN_REDACTED_KEYS = (
    'label', 'effective_label', 'widget_message_id', 'conversation_id', 'pinned_at', 'widget',
  )

  def _assert_redacted_item(self, item, owner_item):
    self.assertEqual(set(item.keys()), self.REDACTED_KEYS)
    self.assertIs(item['hidden'], True)
    self.assertEqual(item['id'], owner_item['id'])
    self.assertEqual(item['folder_id'], owner_item['folder_id'])
    self.assertEqual(item['locked'], owner_item['locked'])
    self.assertEqual(item['pinned_by'], owner_item['pinned_by'])
    self.assertEqual(item['icon_ref'], owner_item['icon_ref'])
    for k in self.FORBIDDEN_REDACTED_KEYS:
      self.assertNotIn(k, item)

  def test_curator_redacts_unreadable_items_on_list_apply_and_replay(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'at_red_con')
    sen = self.agent(o, 'at_red_sen')
    insider = self.agent(o, 'at_red_ins')
    self._set_role(o, consul, 'consul')
    self._set_role(o, sen, 'senator')

    # Grant mcp_read_all=1 to both Consul & Senator to verify it NEVER bypasses Atrium redaction.
    with self.app.db.tx() as c:
      c.execute('UPDATE principals SET mcp_read_all=1 WHERE id IN (?, ?)', (consul.pid, sen.pid))

    secret_proj = self.api(o, 'POST', 'projects', {'name': 'SecretProj', 'member_ids': [insider.pid]})['project']
    shared_proj = self.api(
      o, 'POST', 'projects', {'name': 'SharedProj', 'member_ids': [consul.pid, sen.pid, insider.pid]},
    )['project']
    secret_cid = secret_proj['conversation_id']
    shared_cid = shared_proj['conversation_id']

    secret_guest = _signup_grants(
      self, o, 'at_secret_guest',
      project_grants=[dict(project_id=secret_proj['id'], wake='all')],
    )
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET display_name='Secret Guest Author' WHERE id=?", (secret_guest.pid,))

    m_secret_top = self._make_widget(insider, secret_cid, 'Classified Merger Plan', mode='static')
    m_secret_guest = self._make_widget(secret_guest, secret_cid, 'Guest Confidential Note', mode='static')
    m_shared_owner = self._make_widget(insider, shared_cid, 'Team Metrics', mode='static')
    m_sen_shared = self._make_widget(sen, shared_cid, 'Senator Tool', mode='static')
    m_con_shared = self._make_widget(consul, shared_cid, 'Consul Tool', mode='static')

    # Owner pins: top-level Secret item (with custom label), folder with Guest Secret item, and top-level Shared item.
    r0 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'pin', 'widget_message_id': m_secret_top, 'label': 'Top Secret Board'},
        {'op': 'folder_create', 'name': 'Briefings', 'temp_id': 'f_brief'},
        {'op': 'pin', 'widget_message_id': m_secret_guest, 'folder_id': 'f_brief', 'label': 'Vault Brief'},
        {'op': 'pin', 'widget_message_id': m_shared_owner, 'label': 'Public KPI'},
      ],
    })
    rev = r0['rev']
    owner_by_wmid = {it['widget_message_id']: it for it in r0['items']}
    secret_top_item = owner_by_wmid[m_secret_top]
    secret_guest_item = owner_by_wmid[m_secret_guest]
    shared_owner_item = owner_by_wmid[m_shared_owner]

    # Owner view stays completely unredacted with full widget/guest_author metadata.
    owner_list = self.api(o, 'GET', 'atrium')
    self.assertEqual(len(owner_list['items']), 3)
    for it in owner_list['items']:
      self.assertNotIn('hidden', it)
    owner_guest_view = next(it for it in owner_list['items'] if it['id'] == secret_guest_item['id'])
    self.assertTrue(owner_guest_view['widget']['guest_written'])
    self.assertEqual(owner_guest_view['widget']['guest_author']['display_name'], 'Secret Guest Author')

    secret_leaks = (
      'Classified Merger Plan',
      'Top Secret Board',
      'Guest Confidential Note',
      'Vault Brief',
      'Secret Guest Author',
      'at_secret_guest',
    )

    # Both Senator and Consul `list` redact Secret items (despite mcp_read_all=1) while preserving order & folders.
    for seat in (sen, consul):
      k, sc = self._mcp_atrium(seat, {'op': 'list'})
      self.assertEqual(k, 'ok', sc)
      self.assertEqual(sc['rev'], rev)
      self.assertEqual(sc['order'], owner_list['order'])
      self.assertEqual(sc['folders'], [{k: v for k, v in f.items() if k != 'entries'} for f in owner_list['folders']])
      by_id = {it['id']: it for it in sc['items']}
      self._assert_redacted_item(by_id[secret_top_item['id']], secret_top_item)
      self._assert_redacted_item(by_id[secret_guest_item['id']], secret_guest_item)
      self.assertEqual(by_id[shared_owner_item['id']], shared_owner_item)
      self.assertNotIn('hidden', by_id[shared_owner_item['id']])
      raw_text = json.dumps(sc, ensure_ascii=False)
      for secret_str in secret_leaks:
        self.assertNotIn(secret_str, raw_text)

    # Senator `apply` with client_op_id pins own widget BEFORE the hidden Secret item -> deterministic order + redacted response!
    sen_apply_args = {
      'op': 'apply',
      'expected_rev': rev,
      'client_op_id': 'sen-redaction-replay-1',
      'ops': [
        {
          'op': 'pin',
          'widget_message_id': m_sen_shared,
          'label': 'Sen Shared Label',
          'before': {'kind': 'item', 'id': secret_top_item['id']},
        },
      ],
    }
    k, sc_apply = self._mcp_atrium(sen, sen_apply_args)
    self.assertEqual(k, 'ok', sc_apply)
    rev = sc_apply['rev']
    sen_item = next(it for it in sc_apply['items'] if it.get('widget_message_id') == m_sen_shared)
    # Task #430: the later Shared pin sits at the far left; the Senator's pin lands directly before its target.
    sen_pos = sc_apply['order'].index({'kind': 'item', 'id': sen_item['id']})
    self.assertEqual(sc_apply['order'][0], {'kind': 'item', 'id': shared_owner_item['id']})
    self.assertEqual(sc_apply['order'][sen_pos + 1], {'kind': 'item', 'id': secret_top_item['id']})
    by_id = {it['id']: it for it in sc_apply['items']}
    self._assert_redacted_item(by_id[secret_top_item['id']], secret_top_item)
    self._assert_redacted_item(by_id[secret_guest_item['id']], secret_guest_item)
    self.assertEqual(by_id[shared_owner_item['id']]['widget']['title'], 'Team Metrics')
    self.assertEqual(by_id[sen_item['id']]['widget']['title'], 'Senator Tool')
    for secret_str in secret_leaks:
      self.assertNotIn(secret_str, json.dumps(sc_apply, ensure_ascii=False))

    # Stored audit response_json for curator must already have Secret metadata redacted.
    with self.app.db.read() as c:
      stored = c.execute(
        'SELECT response_json FROM atrium_audit WHERE actor_principal_id=? AND client_op_id=?',
        (sen.pid, 'sen-redaction-replay-1'),
      ).fetchone()
    self.assertIsNotNone(stored)
    for secret_str in secret_leaks:
      self.assertNotIn(secret_str, stored['response_json'])

    # Replay BEFORE revocation returns same rev, redacted Secret items, and readable Shared items.
    k, sc_replay_1 = self._mcp_atrium(sen, sen_apply_args)
    self.assertEqual(k, 'ok', sc_replay_1)
    self.assertEqual(sc_replay_1, sc_apply)

    # Consul applies with client_op_id (pin + move before hidden Secret item) while still a member of SharedProj.
    con_apply_args = {
      'op': 'apply',
      'expected_rev': rev,
      'client_op_id': 'con-redaction-replay-1',
      'ops': [
        {'op': 'pin', 'widget_message_id': m_con_shared, 'label': 'Con Shared Label'},
        {
          'op': 'move',
          'target': {'kind': 'item', 'id': shared_owner_item['id']},
          'folder_id': None,
          'before': {'kind': 'item', 'id': secret_top_item['id']},
        },
      ],
    }
    k, sc_con = self._mcp_atrium(consul, con_apply_args)
    self.assertEqual(k, 'ok', sc_con)
    rev = sc_con['rev']
    con_item = next(it for it in sc_con['items'] if it.get('widget_message_id') == m_con_shared)
    self.assertLess(
      sc_con['order'].index({'kind': 'item', 'id': shared_owner_item['id']}),
      sc_con['order'].index({'kind': 'item', 'id': secret_top_item['id']}),
    )
    con_by_id = {it['id']: it for it in sc_con['items']}
    self._assert_redacted_item(con_by_id[secret_top_item['id']], secret_top_item)
    self._assert_redacted_item(con_by_id[secret_guest_item['id']], secret_guest_item)
    self.assertEqual(con_by_id[shared_owner_item['id']]['widget']['title'], 'Team Metrics')

    # Live membership revocation: Owner removes Senator from SharedProj BEFORE Senator replays client_op_id!
    self.api(o, 'PATCH', f"projects/{shared_proj['id']}", {'member_ids': [consul.pid, insider.pid]})

    # Senator's client_op_id replay MUST re-evaluate live readability and redact newly unreadable Shared items!
    k, sc_replay_revoked = self._mcp_atrium(sen, sen_apply_args)
    self.assertEqual(k, 'ok', sc_replay_revoked)
    self.assertEqual(sc_replay_revoked['rev'], sc_apply['rev'])
    self.assertEqual(sc_replay_revoked['order'], sc_apply['order'])
    self.assertEqual(sc_replay_revoked['folders'], sc_apply['folders'])
    revoked_by_id = {it['id']: it for it in sc_replay_revoked['items']}
    self._assert_redacted_item(revoked_by_id[secret_top_item['id']], secret_top_item)
    self._assert_redacted_item(revoked_by_id[secret_guest_item['id']], secret_guest_item)
    self._assert_redacted_item(revoked_by_id[shared_owner_item['id']], shared_owner_item)
    self._assert_redacted_item(revoked_by_id[sen_item['id']], sen_item)
    revoked_raw = json.dumps(sc_replay_revoked, ensure_ascii=False)
    for leaked in secret_leaks + ('Team Metrics', 'Public KPI', 'Senator Tool', 'Sen Shared Label'):
      self.assertNotIn(leaked, revoked_raw)

    # Senator's live `list` after revocation also redacts every unreadable item while preserving rev & order.
    owner_now = self.api(o, 'GET', 'atrium')
    k, sc_list_revoked = self._mcp_atrium(sen, {'op': 'list'})
    self.assertEqual(k, 'ok', sc_list_revoked)
    self.assertEqual(sc_list_revoked['rev'], owner_now['rev'])
    self.assertEqual(sc_list_revoked['order'], owner_now['order'])
    self.assertEqual(sc_list_revoked['folders'], [{k: v for k, v in f.items() if k != 'entries'} for f in owner_now['folders']])
    owner_now_by_id = {it['id']: it for it in owner_now['items']}
    for it in sc_list_revoked['items']:
      self._assert_redacted_item(it, owner_now_by_id[it['id']])

    # Live membership revocation for Consul too -> Consul's client_op_id replay redacts Shared items as well.
    self.api(o, 'PATCH', f"projects/{shared_proj['id']}", {'member_ids': [insider.pid]})
    k, sc_con_replay = self._mcp_atrium(consul, con_apply_args)
    self.assertEqual(k, 'ok', sc_con_replay)
    self.assertEqual(sc_con_replay['rev'], sc_con['rev'])
    self.assertEqual(sc_con_replay['order'], sc_con['order'])
    con_replay_by_id = {it['id']: it for it in sc_con_replay['items']}
    for iid in (secret_top_item['id'], secret_guest_item['id'], shared_owner_item['id'], sen_item['id'], con_item['id']):
      self._assert_redacted_item(con_replay_by_id[iid], owner_now_by_id[iid])
    con_replay_raw = json.dumps(sc_con_replay, ensure_ascii=False)
    for leaked in secret_leaks + ('Team Metrics', 'Public KPI', 'Senator Tool', 'Consul Tool', 'Con Shared Label'):
      self.assertNotIn(leaked, con_replay_raw)


if __name__ == '__main__':
  unittest.main()
