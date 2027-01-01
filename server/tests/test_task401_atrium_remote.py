"""Task #401 Part 1: Owner-only Atrium remote widget pins (Schema v60, ACL, cascade, backup, downgrade_v59)."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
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
from unittest import mock
import urllib.parse
import urllib.request

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server import atrium as atrium_mod  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v59  # noqa: E402
from test_atrium import _AtriumBase  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402
from test_task391_custom_icons import _fake_png, _fake_webp  # noqa: E402


class _AtriumRemoteBase(_AtriumBase):
  def _save_org(self, owner, memo_name='North Org', server_url='https://north.example.test', username='alice'):
    return self.api(owner, 'POST', 'federation/saved-orgs', {
      'memo_name': memo_name,
      'server_url': server_url,
      'username': username,
      'cred_kind': 'none',
    }, 201)['org']

  def _upload_icon(self, actor, name='Remote Badge'):
    tag = name.encode('utf-8')
    out = _fake_webp(tag)
    sha = hashlib.sha256(out).hexdigest()
    path = f"/api/v1/atrium/icons?name={urllib.parse.quote(name)}"
    with mock.patch.object(atrium_mod, 'sanitize_atrium_icon', return_value=(out, sha, 'cover', 256, 256)):
      st, res = actor.call('POST', path, _fake_png(tag), {'Content-Type': 'image/png'})
    self.assertEqual(st, 201, res)
    return res['icon']


class AtriumRemoteSchemaAndDowngradeTests(_AtriumRemoteBase):
  def test_schema_v60_backup_idempotent_migrate_and_downgrade_v59(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('atrium_remote_items', backup.TABLES)
    self.assertEqual(
      backup.TABLES.index('atrium_remote_items'),
      backup.TABLES.index('saved_guest_orgs') + 1,
    )

    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'ar_dg')
    proj = self.api(o, 'POST', 'projects', {'name': 'AR DG', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    local_mid = self._make_widget(a, cid, 'Local App')
    org = self._save_org(o, memo_name='Partner Org', server_url='https://partner.example.test', username='secret_user')

    with tempfile.TemporaryDirectory(prefix='lyra-t401-dg-') as td:
      empty_db = Path(td) / 'v59_empty.db'
      with self.app.db.lock:
        with closing(sqlite3.connect(empty_db)) as dst:
          self.app.db.conn.backup(dst)
      as_v59(empty_db)
      with closing(sqlite3.connect(empty_db)) as raw:
        self.assertIsNone(raw.execute("SELECT value FROM meta WHERE key='atrium_local_rev'").fetchone())
        self.assertIsNone(raw.execute(
          "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='atrium_item_cascade_local_rev'"
        ).fetchone())
        raw.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('atrium_rev', '7')")
        raw.commit()

      # Idempotent v59 -> v60 migration twice, then open migrates to current v62.
      upgraded = Database(empty_db)
      try:
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='atrium_local_rev'")[0], '7')
        self.assertIsNotNone(upgraded.one(
          "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='atrium_item_cascade_local_rev'"
        ))
        with upgraded.tx() as c:
          c.execute("UPDATE meta SET value='9' WHERE key='atrium_rev'")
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
        self.assertEqual(upgraded.one("SELECT value FROM meta WHERE key='atrium_local_rev'")[0], '7')
      finally:
        upgraded.close()

      # Empty v62 downgrades cleanly through v61 and v60 to v59 with --yes alone.
      self.assertEqual(load_script('downgrade_v79').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(empty_db), '--yes']), 0)
      with closing(Database(empty_db)) as recheck:
        recheck.close()
      self.assertEqual(load_script('downgrade_v79').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(empty_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(empty_db), '--yes']), 0)
      mod = load_script('downgrade_v59')
      out_empty = io.StringIO()
      with redirect_stdout(out_empty):
        self.assertEqual(mod.main([str(empty_db), '--yes']), 0, out_empty.getvalue())
      with closing(sqlite3.connect(empty_db)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 59)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '59')
        self.assertIsNone(c.execute(
          "SELECT 1 FROM sqlite_master WHERE type='table' AND name='atrium_remote_items'"
        ).fetchone())
        self.assertIsNone(c.execute(
          "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='atrium_item_cascade_local_rev'"
        ).fetchone())
        self.assertIsNone(c.execute("SELECT value FROM meta WHERE key='atrium_local_rev'").fetchone())

      # Populate local + remote pins and test backup count report + non-empty downgrade guards.
      res = self.api(o, 'POST', 'atrium/ops', {
        'expected_rev': 0,
        'ops': [
          {'op': 'folder_create', 'name': 'Mix', 'temp_id': 'f1'},
          {'op': 'pin', 'widget_message_id': local_mid, 'folder_id': 'f1'},
          {
            'op': 'remote_pin',
            'saved_guest_org_id': org['id'],
            'remote_conv_id': 88,
            'remote_message_id': 501,
            'cached_title': 'Remote Board',
            'label': 'Partner Board',
            'folder_id': 'f1',
          },
        ],
      })
      self.assertEqual(len(res['items']), 1)
      self.assertEqual(len(res['remote_items']), 1)
      ri = res['remote_items'][0]

      bk_path = Path(td) / 'v60_backup.sqlite'
      bk_res = backup.backup(self.app.settings.db_path, out=bk_path)
      self.assertEqual(bk_res['integrity'], 'ok')
      self.assertEqual(bk_res['rows']['atrium_remote_items'], 1)
      self.assertEqual(bk_res['rows']['atrium_items'], 1)

      pop_db = Path(td) / 'v60_pop.db'
      with self.app.db.lock:
        with closing(sqlite3.connect(pop_db)) as dst:
          self.app.db.conn.backup(dst)
      self.assertEqual(backup.row_counts(pop_db)['atrium_remote_items'], 1)
      self.assertEqual(load_script('downgrade_v79').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v69').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v68').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v67').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v66').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v65').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v64').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v63').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v62').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v61').main([str(pop_db), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v60').main([str(pop_db), '--yes']), 0)

      # Dry run reports 1 row without modifying schema.
      dry_buf = io.StringIO()
      with redirect_stdout(dry_buf):
        self.assertEqual(mod.main([str(pop_db), '--dry-run']), 0)
      self.assertIn('atrium_remote_items rows to drop: 1', dry_buf.getvalue())

      # Refuse non-empty downgrade without --force or without --export.
      export_path = Path(td) / 'remote_export.json'
      for bad_args in (
        [str(pop_db), '--yes'],
        [str(pop_db), '--yes', '--force'],
        [str(pop_db), '--yes', '--export', str(export_path)],
      ):
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
          self.assertEqual(mod.main(bad_args), 2, bad_args)
      self.assertFalse(export_path.exists())

      # Refuse existing file and symlink for --export.
      existing = Path(td) / 'existing.json'
      existing.write_text('{}', encoding='utf-8')
      err_exist = io.StringIO()
      with redirect_stderr(err_exist):
        self.assertEqual(mod.main([str(pop_db), '--yes', '--force', '--export', str(existing)]), 2)

      if hasattr(os, 'symlink'):
        sym = Path(td) / 'sym.json'
        os.symlink(existing, sym)
        err_sym = io.StringIO()
        with redirect_stderr(err_sym):
          self.assertEqual(mod.main([str(pop_db), '--yes', '--force', '--export', str(sym)]), 2)

      # Succeed with both --force and private 0600 --export.
      ok_buf = io.StringIO()
      with redirect_stdout(ok_buf):
        self.assertEqual(mod.main([str(pop_db), '--yes', '--force', '--export', str(export_path)]), 0, ok_buf.getvalue())
      self.assertTrue(export_path.is_file())
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export_path.stat().st_mode), 0o600)
      exported = json.loads(export_path.read_text(encoding='utf-8'))
      self.assertEqual(exported['schema_version'], 60)
      self.assertEqual(len(exported['atrium_remote_items']), 1)
      exp_row = exported['atrium_remote_items'][0]
      self.assertEqual(exp_row['id'], ri['id'])
      self.assertEqual(exp_row['remote_message_id'], 501)

      # Local atrium_items, atrium_folders, atrium_audit, and atrium_rev remain intact on v59; v60 items dropped.
      with closing(sqlite3.connect(pop_db)) as c:
        self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 59)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '59')
        self.assertIsNone(c.execute("SELECT value FROM meta WHERE key='atrium_local_rev'").fetchone())
        self.assertIsNone(c.execute(
          "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='atrium_item_cascade_local_rev'"
        ).fetchone())
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='atrium_rev'").fetchone()[0], '1')
        self.assertEqual(c.execute('SELECT COUNT(*) FROM atrium_items').fetchone()[0], 1)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM atrium_folders').fetchone()[0], 1)
        self.assertGreaterEqual(c.execute('SELECT COUNT(*) FROM atrium_audit').fetchone()[0], 3)

      # Re-upgrade v59 -> v61 and reimport exported rows cleanly.
      reopened = Database(pop_db)
      try:
        self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
        self.assertEqual(reopened.one("SELECT value FROM meta WHERE key='schema_version'")[0], '80')
        self.assertEqual(
          reopened.one("SELECT value FROM meta WHERE key='atrium_local_rev'")[0],
          reopened.one("SELECT value FROM meta WHERE key='atrium_rev'")[0],
        )
        self.assertIsNotNone(reopened.one(
          "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='atrium_item_cascade_local_rev'"
        ))
        with reopened.tx() as c:
          cols = list(exp_row.keys())
          marks = ','.join('?' for _ in cols)
          c.execute(f"INSERT INTO atrium_remote_items({','.join(cols)}) VALUES ({marks})",
                    [exp_row[k] for k in cols])
        self.assertEqual(reopened.one('SELECT COUNT(*) FROM atrium_remote_items')[0], 1)
      finally:
        reopened.close()


class AtriumRemoteOpsAndCascadeTests(_AtriumRemoteBase):
  def test_owner_ops_validation_uniqueness_constraints_board_count_and_cascade_sse(self):
    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'ar_ops')
    proj = self.api(o, 'POST', 'projects', {'name': 'AR Ops', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    local_mid = self._make_widget(a, cid, 'Local Widget')
    org_named = self._save_org(o, memo_name='Alpha Org', server_url='https://alpha.example.test', username='hidden_user')
    org_host = self._save_org(o, memo_name=' ', server_url='https://host-fallback.example.test:8443', username='u2')
    org_empty = self._save_org(o, memo_name='Empty Org', server_url='https://empty.example.test', username='u3')
    icon = self._upload_icon(o, 'Org Icon')

    # Check board atrium_count starts at 0, then reflects remote-only pin!
    b0 = self.api(o, 'GET', 'board')
    self.assertEqual((b0['atrium_rev'], b0['atrium_count']), (0, 0))

    # Pin remote item with NFD title + custom sha256 icon, plus host-fallback org pin.
    nfd_title = unicodedata.normalize('NFD', 'Cafe\u0301 Tracker')
    r1 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {
          'op': 'remote_pin',
          'saved_guest_org_id': org_named['id'],
          'remote_conv_id': 11,
          'remote_message_id': 901,
          'cached_title': nfd_title,
          'icon_ref': icon['icon_ref'],
        },
        {
          'op': 'remote_pin',
          'saved_guest_org_id': org_host['id'],
          'remote_conv_id': 12,
          'remote_message_id': 901,  # same remote_message_id on different org is allowed!
        },
      ],
    })
    self.assertEqual(r1['rev'], 1)
    self.assertEqual(len(r1['remote_items']), 2)
    # Task #430: each new top-level pin goes to the left, so the second op leads.
    ri2, ri1 = r1['remote_items'][0], r1['remote_items'][1]
    self.assertEqual(r1['order'], [{'kind': 'remote_item', 'id': ri2['id']}, {'kind': 'remote_item', 'id': ri1['id']}])
    self.assertTrue(ri1['remote'])
    self.assertIsNone(ri1['widget_message_id'])
    self.assertEqual(ri1['org_name'], 'Alpha Org')
    self.assertNotIn('hidden_user', json.dumps(r1))
    self.assertEqual(ri1['cached_title'], unicodedata.normalize('NFC', nfd_title))
    self.assertEqual(ri1['effective_label'], unicodedata.normalize('NFC', nfd_title))
    self.assertEqual(ri1['icon_ref'], icon['icon_ref'])
    self.assertEqual(ri1['icon_fit'], icon['fit'])
    self.assertEqual(ri2['org_name'], 'host-fallback.example.test')
    self.assertEqual(ri2['effective_label'], 'Widget #901')
    self.assertTrue(ri2['icon_ref'].startswith('glyph:'))

    b1 = self.api(o, 'GET', 'board')
    self.assertEqual((b1['atrium_rev'], b1['atrium_count']), (1, 2))

    # Duplicate (saved_guest_org_id, remote_message_id) rejected via API & SQL UNIQUE.
    st_dup, dup_err = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 1,
      'ops': [{
        'op': 'remote_pin',
        'saved_guest_org_id': org_named['id'],
        'remote_conv_id': 99,  # even different remote_conv_id is rejected
        'remote_message_id': 901,
      }],
    })
    self.assertEqual((st_dup, dup_err['error']), (409, 'already_pinned'))
    owner_id = self.api(o, 'GET', 'board')['owner']['id']
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as c:
        c.execute(
          'INSERT INTO atrium_remote_items('
          'saved_guest_org_id, remote_conv_id, remote_message_id, folder_id, label, cached_title, '
          'icon_ref, sort_key, locked, pinned_by, pinned_at, updated_by, updated_at'
          ') VALUES (?, 99, 901, NULL, NULL, NULL, ?, 9999, 0, ?, 1.0, ?, 1.0)',
          (org_named['id'], 'glyph:spark:slate', owner_id, owner_id),
        )

    # Reject unknown org (404), bad IDs, control/bidi/secret in label and cached_title, over-length cached_title (422).
    bad_secret = 'sk-' + '1234567890' + 'abcdefghijklmnop'
    for bad_op, expected_status in (
      ({'op': 'remote_pin', 'saved_guest_org_id': 99999, 'remote_conv_id': 1, 'remote_message_id': 2}, 404),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 0, 'remote_message_id': 2}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 0}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 2,
        'label': 'bad\u202elabel'}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 2,
        'cached_title': 'bad\x00title'}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 2,
        'cached_title': 'x' * 81}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 2,
        'label': bad_secret}, 422),
      ({'op': 'remote_pin', 'saved_guest_org_id': org_named['id'], 'remote_conv_id': 1, 'remote_message_id': 2,
        'cached_title': bad_secret}, 422),
    ):
      st_bad, _ = o.call('POST', '/api/v1/atrium/ops', {'expected_rev': 1, 'ops': [bad_op]})
      self.assertEqual(st_bad, expected_status, bad_op)

    # Interleave local + remote inside a folder using temp_id, set_label, set_icon, lock, move.
    r2 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [
        {'op': 'folder_create', 'name': 'Hybrid', 'temp_id': 'hf'},
        {'op': 'pin', 'widget_message_id': local_mid, 'folder_id': 'hf'},
        {'op': 'move', 'target': {'kind': 'remote_item', 'id': ri1['id']}, 'folder_id': 'hf',
         'before': {'kind': 'item', 'id': 1}},
        {'op': 'remote_set_label', 'remote_item_id': ri1['id'], 'label': 'Renamed Remote'},
        {'op': 'remote_set_icon', 'remote_item_id': ri2['id'], 'icon_ref': 'glyph:globe:teal'},
        {'op': 'lock', 'target': {'kind': 'remote_item', 'id': ri1['id']}, 'locked': True},
      ],
    })
    fid = r2['folders'][0]['id']
    self.assertEqual(r2['folders'][0]['item_ids'], [1])
    self.assertEqual(
      r2['folders'][0]['entries'],
      [{'kind': 'remote_item', 'id': ri1['id']}, {'kind': 'item', 'id': 1}],
    )
    self.assertEqual(r2['folders'][0]['item_count'], 2)
    ri1_after = next(x for x in r2['remote_items'] if x['id'] == ri1['id'])
    ri2_after = next(x for x in r2['remote_items'] if x['id'] == ri2['id'])
    self.assertEqual((ri1_after['label'], ri1_after['effective_label'], ri1_after['locked']),
                     ('Renamed Remote', 'Renamed Remote', True))
    self.assertEqual(ri2_after['icon_ref'], 'glyph:globe:teal')

    # ON DELETE RESTRICT blocks direct folder delete while remote item references it.
    with self.assertRaises(sqlite3.IntegrityError):
      with self.app.db.tx() as c:
        c.execute('DELETE FROM atrium_folders WHERE id=?', (fid,))

    # Deleting an org with NO remote pins does NOT bump atrium_rev or emit 'atrium' SSE.
    rev_before_empty = self.api(o, 'GET', 'board')['atrium_rev']
    last_ev_empty = self.app.events.latest_id()
    self.api(o, 'DELETE', f"federation/saved-orgs/{org_empty['id']}")
    self.assertEqual(self.api(o, 'GET', 'board')['atrium_rev'], rev_before_empty)
    with self.app.db.read() as c:
      self.assertEqual(
        c.execute("SELECT COUNT(*) FROM events WHERE id > ? AND type='atrium'", (last_ev_empty,)).fetchone()[0],
        0,
      )

    # Deleting org_named cascades remote pin, bumps atrium_rev, logs remote_cascade_removed, emits Owner SSE.
    last_id = self.app.events.latest_id()
    owner_lines = []

    def read_sse():
      req = urllib.request.Request(f'{self.base}/api/v1/events?last={last_id}')
      try:
        with o.opener.open(req, timeout=4) as resp:
          for raw in resp:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            owner_lines.append(line)
            if '"rev": ' in line:
              break
      except Exception:  # noqa: BLE001
        pass

    t = threading.Thread(target=read_sse, daemon=True)
    t.start()
    self.api(o, 'DELETE', f"federation/saved-orgs/{org_named['id']}")
    t.join(timeout=5)

    self.assertTrue(any(ln == 'event: atrium' for ln in owner_lines), owner_lines)
    ev_data = next(
      json.loads(owner_lines[i + 1][len('data: '):])
      for i, ln in enumerate(owner_lines)
      if ln == 'event: atrium' and i + 1 < len(owner_lines) and owner_lines[i + 1].startswith('data: ')
    )
    self.assertEqual(ev_data['rev'], rev_before_empty + 1)
    self.assertEqual(ev_data['count'], 2)  # 1 local + 1 remaining remote (org_host)
    self.assertNotIn('hidden_user', json.dumps(ev_data))
    self.assertNotIn('remote_items', ev_data)

    audit = self.api(o, 'GET', 'atrium/audit?limit=10')['entries']
    casc = next(e for e in audit if e['op'] == 'remote_cascade_removed')
    self.assertEqual((casc['target_kind'], casc['target_id'], casc['widget_message_id']), ('item', ri1['id'], None))
    self.assertEqual(casc['before']['saved_guest_org_id'], org_named['id'])
    self.assertEqual(casc['before']['remote_message_id'], 901)

    # Owner remote_unpin works cleanly.
    cur_rev = self.api(o, 'GET', 'atrium')['rev']
    r3 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': cur_rev,
      'ops': [{'op': 'remote_unpin', 'remote_item_id': ri2['id']}],
    })
    self.assertEqual(r3['remote_items'], [])


class AtriumRemoteCapsTests(_AtriumRemoteBase):
  def test_remote_cap_32_and_combined_folder_cap_24(self):
    self.clock.advance(3601)
    o = self.owner()
    a = self.agent(o, 'ar_cap')
    self._set_role(o, a, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'AR Cap', 'member_ids': [a.pid]})['project']
    cid = proj['conversation_id']
    org = self._save_org(o)

    # 32 remote pins succeed; 33rd fails with 409 atrium_full.
    ops = [
      {'op': 'remote_pin', 'saved_guest_org_id': org['id'], 'remote_conv_id': 1, 'remote_message_id': i}
      for i in range(1, atrium_mod.ATRIUM_MAX_REMOTE_ITEMS + 1)
    ]
    r_full = self.api(o, 'POST', 'atrium/ops', {'expected_rev': 0, 'ops': ops})
    self.assertEqual(len(r_full['remote_items']), atrium_mod.ATRIUM_MAX_REMOTE_ITEMS)
    st_33, err_33 = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 1,
      'ops': [{'op': 'remote_pin', 'saved_guest_org_id': org['id'], 'remote_conv_id': 1, 'remote_message_id': 999}],
    })
    self.assertEqual((st_33, err_33['error']), (409, 'atrium_full'))

    # Folder cap oracle guard: 23 local + 1 remote inside folder -> Owner blocked at 24; Consul still pins 24th local!
    f_res = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [
        {'op': 'folder_create', 'name': 'CapFolder', 'temp_id': 'cf'},
        {'op': 'move', 'target': {'kind': 'remote_item', 'id': r_full['remote_items'][0]['id']},
         'folder_id': 'cf', 'before': None},
      ],
    })
    fid = f_res['folders'][0]['id']
    mids = []
    for i in range(25):
      if i and i % 5 == 0:
        self.clock.advance(610)
      mids.append(self._make_widget(a, cid, f'W{i}', mode='static'))
    pin_23 = [{'op': 'pin', 'widget_message_id': m, 'folder_id': fid} for m in mids[:23]]
    self.api(o, 'POST', 'atrium/ops', {'expected_rev': 2, 'ops': pin_23})

    # Owner hits combined folder cap (23 local + 1 remote == 24).
    st_o_cap, err_o_cap = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 3,
      'ops': [{'op': 'pin', 'widget_message_id': mids[23], 'folder_id': fid}],
    })
    self.assertEqual((st_o_cap, err_o_cap['error']), (409, 'atrium_full'))

    # Consul only sees 23 local items and local rev 2 (initial 32 remote-only pins did not bump atrium_local_rev).
    # Pinning the 24th local item succeeds uniformly AND silently promotes the overflow remote pin to root!
    self.assertEqual(self.api(a, 'GET', 'atrium')['rev'], 2)
    promoted_rid = r_full['remote_items'][0]['id']
    c_res = self.api(a, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'pin', 'widget_message_id': mids[23], 'folder_id': fid}],
    })
    self.assertEqual(c_res['rev'], 3)
    self.assertEqual(c_res['folders'][0]['item_count'], 24)
    self.assertNotIn('remote_items', c_res)
    self.assertNotIn('entries', c_res['folders'][0])

    # Owner postconditions: combined folder count stays <= 24 and overflow remote pin is at root with audit entry.
    owner_after = self.api(o, 'GET', 'atrium')
    owner_folder = owner_after['folders'][0]
    self.assertEqual(owner_folder['item_count'], 24)
    self.assertEqual(len(owner_folder['entries']), 24)
    self.assertNotIn({'kind': 'remote_item', 'id': promoted_rid}, owner_folder['entries'])
    promoted_row = next(x for x in owner_after['remote_items'] if x['id'] == promoted_rid)
    self.assertIsNone(promoted_row['folder_id'])
    self.assertIn({'kind': 'remote_item', 'id': promoted_rid}, owner_after['order'])
    audit_entries = self.api(o, 'GET', 'atrium/audit?limit=10')['entries']
    ov = next(e for e in audit_entries if e['op'] == 'remote_move' and (e.get('after') or {}).get('reason') == 'folder_cap_overflow')
    self.assertEqual(ov['target_id'], promoted_rid)
    self.assertEqual(ov['before']['folder_id'], fid)
    self.assertIsNone(ov['after']['folder_id'])

    # Consul now hits local cap 24 on 25th local item.
    st_c_cap, err_c_cap = a.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 3,
      'ops': [{'op': 'pin', 'widget_message_id': mids[24], 'folder_id': fid}],
    })
    self.assertEqual((st_c_cap, err_c_cap['error']), (409, 'atrium_full'))


class AtriumRemoteAclAndZeroOracleTests(_AtriumRemoteBase):
  def test_acl_zero_oracle_folder_delete_and_icon_delete(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'ar_consul')
    senator = self.agent(o, 'ar_sen')
    member = self.agent(o, 'ar_mem')
    self._set_role(o, consul, 'consul')
    self._set_role(o, senator, 'senator')
    proj = self.api(o, 'POST', 'projects', {
      'name': 'AR ACL', 'member_ids': [consul.pid, senator.pid, member.pid],
    })['project']
    cid = proj['conversation_id']
    guest = _signup_grants(self, o, 'ar_guest', project_grants=[dict(project_id=proj['id'], wake='all')])
    org = self._save_org(o, memo_name='Secret Partner Org')
    local_mid = self._make_widget(consul, cid, 'Visible Local')
    icon_c = self._upload_icon(consul, 'Shared Custom')

    # Owner creates folder with 1 local item + 1 locked remote item using Consul's icon.
    r0 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'folder_create', 'name': 'SharedFolder', 'temp_id': 'sf'},
        {'op': 'pin', 'widget_message_id': local_mid, 'folder_id': 'sf'},
        {
          'op': 'remote_pin',
          'saved_guest_org_id': org['id'],
          'remote_conv_id': 77,
          'remote_message_id': 707,
          'cached_title': 'Secret Remote App',
          'icon_ref': icon_c['icon_ref'],
          'folder_id': 'sf',
        },
      ],
    })
    fid = r0['folders'][0]['id']
    li_id = r0['items'][0]['id']
    ri_id = r0['remote_items'][0]['id']
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [{'op': 'lock', 'target': {'kind': 'remote_item', 'id': ri_id}, 'locked': True}],
    })

    # Owner remote-only lock does NOT bump atrium_local_rev (Owner rev is 2, Consul local rev is still 1).
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 2)
    self.assertEqual(self.api(consul, 'GET', 'atrium')['rev'], 1)
    # Seed a client_op_id for Consul, then ensure remote op with SAME client_op_id + stale rev still returns 403 owner_only!
    self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'client_op_id': 'con-op-1',
      'ops': [{'op': 'set_label', 'item_id': li_id, 'label': 'Local Renamed'}],
    })

    # Non-Owner remote_* ops & remote_item target/before fail with 403 owner_only BEFORE lookup/replay/stale_rev.
    for actor in (consul, senator):
      for bad_payload in (
        {'expected_rev': 999, 'client_op_id': 'con-op-1',
         'ops': [{'op': 'remote_unpin', 'remote_item_id': 999999}]},
        {'expected_rev': 999,
         'ops': [{'op': 'remote_pin', 'saved_guest_org_id': 999, 'remote_conv_id': 1, 'remote_message_id': 1}]},
        {'expected_rev': 999,
         'ops': [{'op': 'remote_set_label', 'remote_item_id': ri_id, 'label': 'Nope'}]},
        {'expected_rev': 999,
         'ops': [{'op': 'remote_set_icon', 'remote_item_id': ri_id, 'icon_ref': 'auto'}]},
        {'expected_rev': 999,
         'ops': [{'op': 'move', 'target': {'kind': 'remote_item', 'id': ri_id}, 'folder_id': None, 'before': None}]},
        {'expected_rev': 999,
         'ops': [{'op': 'lock', 'target': {'kind': 'remote_item', 'id': ri_id}, 'locked': False}]},
        # Mixed batch with valid local op + unauthorized remote op fails atomically!
        {'expected_rev': 3,
         'ops': [
           {'op': 'set_label', 'item_id': li_id, 'label': 'Should Rollback'},
           {'op': 'move', 'target': {'kind': 'item', 'id': li_id}, 'folder_id': fid,
            'before': {'kind': 'remote_item', 'id': ri_id}},
         ]},
      ):
        st, err = actor.call('POST', '/api/v1/atrium/ops', bad_payload)
        self.assertEqual((st, err.get('error')), (403, 'owner_only'), (actor, bad_payload, err))
    # Verify atomic rollback of mixed batch.
    self.assertEqual(self.api(o, 'GET', 'atrium')['items'][0]['label'], 'Local Renamed')

    # Zero remote disclosure on REST & MCP for Consul, Senator, Member, Guest.
    for seat in (consul, senator):
      lay = self.api(seat, 'GET', 'atrium')
      self.assertNotIn('remote_items', lay)
      self.assertNotIn('Secret Remote App', json.dumps(lay))
      self.assertNotIn('Secret Partner Org', json.dumps(lay))
      self.assertFalse(any(e.get('kind') == 'remote_item' for e in lay['order']))
      self.assertNotIn('entries', lay['folders'][0])
      self.assertEqual(lay['folders'][0]['item_count'], 1)
      self.assertFalse(any(i.get('hidden') for i in lay['items']))

      kind, mlay = self._mcp_atrium(seat, {'op': 'list'})
      self.assertEqual(kind, 'ok')
      self.assertNotIn('remote_items', mlay)
      self.assertNotIn('entries', mlay['folders'][0])
      self.assertEqual(mlay['folders'][0]['item_count'], 1)

      # Non-Owner icon list hides remote usage count (shows 0, whereas Owner sees 1).
      ic_seat = self.api(seat, 'GET', 'atrium/icons')['icons']
      self.assertEqual(next(x for x in ic_seat if x['id'] == icon_c['id'])['usage_count'], 0)

    self.assertEqual(next(x for x in self.api(o, 'GET', 'atrium/icons')['icons'] if x['id'] == icon_c['id'])['usage_count'], 1)
    self.assertEqual(member.call('GET', '/api/v1/atrium')[0], 403)
    # Task #473: pure browser Guest reads their own isolated personal Atrium (zero Owner/remote leakage); /audit stays 403.
    st_g_at, g_at = guest.call('GET', '/api/v1/atrium')
    self.assertEqual(st_g_at, 200)
    self.assertEqual((g_at['items'], g_at['folders']), ([], []))
    self.assertNotIn('remote_items', g_at)
    self.assertNotIn('Secret Remote App', json.dumps(g_at))
    self.assertNotIn('Secret Partner Org', json.dumps(g_at))
    self.assertEqual(guest.call('GET', '/api/v1/atrium/audit')[0], 403)
    self.assertEqual(consul.call('GET', '/api/v1/atrium/audit')[0], 403)

    # Consul deletes folder containing locked hidden remote pin with items='unpin':
    # must NOT fail with owner_locked, must NOT delete Owner's remote pin, must auto-promote to root!
    del_res = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'folder_delete', 'folder_id': fid, 'items': 'unpin'}],
    })
    self.assertEqual(del_res['rev'], 3)
    self.assertNotIn('remote_items', del_res)
    self.assertEqual(del_res['items'], [])
    owner_lay = self.api(o, 'GET', 'atrium')
    owner_rev_before_ic = owner_lay['rev']
    self.assertEqual(owner_lay['folders'], [])
    self.assertEqual(len(owner_lay['remote_items']), 1)
    self.assertIsNone(owner_lay['remote_items'][0]['folder_id'])
    self.assertEqual(owner_lay['order'], [{'kind': 'remote_item', 'id': ri_id}])

    audit_entries = self.api(o, 'GET', 'atrium/audit?limit=10')['entries']
    promo = next(e for e in audit_entries if e['op'] == 'remote_move' and (e.get('after') or {}).get('reason') == 'folder_deleted')
    self.assertEqual(promo['target_id'], ri_id)
    fdel = next(e for e in audit_entries if e['op'] == 'folder_delete')
    self.assertEqual(fdel['before']['disposed_item_ids'], [li_id])

    # Non-Owner deletes custom icon used only by Owner's remote pin:
    # succeeds with reset_count == 0 AND rev delta 0 (zero oracle), while Owner global rev advances +1!
    del_ic = self.api(consul, 'DELETE', f"atrium/icons/{icon_c['id']}")
    self.assertEqual(del_ic['reset_count'], 0)
    self.assertEqual(del_ic['rev'], 3)
    owner_after_ic = self.api(o, 'GET', 'atrium')
    self.assertEqual(owner_after_ic['rev'], owner_rev_before_ic + 1)
    ri_after_ic = owner_after_ic['remote_items'][0]
    expected_fb = atrium_mod.resolve_auto_icon_ref(
      atrium_mod._remote_auto_icon_seed(org['id'], 707), 'Secret Remote App',
    )
    self.assertEqual(ri_after_ic['icon_ref'], expected_fb)

    # Owner icon_delete enforces 409 icon_in_use (including remote) and force=True reset.
    icon_o = self._upload_icon(o, 'Owner Remote Icon')
    cur_rev = owner_after_ic['rev']
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': cur_rev,
      'ops': [{'op': 'remote_set_icon', 'remote_item_id': ri_id, 'icon_ref': icon_o['icon_ref']}],
    })
    st_inuse, err_inuse = o.call('DELETE', f"/api/v1/atrium/icons/{icon_o['id']}")
    self.assertEqual((st_inuse, err_inuse['error'], err_inuse['usage_count']), (409, 'icon_in_use', 1))
    forced = self.api(o, 'DELETE', f"atrium/icons/{icon_o['id']}?force=1")
    self.assertEqual(forced['reset_count'], 1)
    self.assertEqual(self.api(o, 'GET', 'atrium')['remote_items'][0]['icon_ref'], expected_fb)


class AtriumRemoteLocalRevIsolationTests(_AtriumRemoteBase):
  def test_local_rev_isolation_remote_ops_cascade_and_icon_delete(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'iso_consul')
    senator = self.agent(o, 'iso_sen')
    self._set_role(o, consul, 'consul')
    self._set_role(o, senator, 'senator')
    proj = self.api(o, 'POST', 'projects', {
      'name': 'AR Iso', 'member_ids': [consul.pid, senator.pid],
    })['project']
    cid = proj['conversation_id']
    local_mid = self._make_widget(consul, cid, 'Iso Local')
    org_a = self._save_org(o, memo_name='Iso Org A', server_url='https://iso-a.example.test')
    org_b = self._save_org(o, memo_name='Iso Org B', server_url='https://iso-b.example.test')
    icon_remote = self._upload_icon(consul, 'Remote Only Icon')
    icon_unused = self._upload_icon(consul, 'Unused Icon')

    # Owner runs multiple remote-only batches: remote_pin (3 on org_a, 1 on org_b), label, icon, move, lock.
    r1 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'remote_pin', 'saved_guest_org_id': org_a['id'], 'remote_conv_id': 1, 'remote_message_id': 101},
        {'op': 'remote_pin', 'saved_guest_org_id': org_a['id'], 'remote_conv_id': 1, 'remote_message_id': 102},
        {'op': 'remote_pin', 'saved_guest_org_id': org_a['id'], 'remote_conv_id': 1, 'remote_message_id': 103},
        {'op': 'remote_pin', 'saved_guest_org_id': org_b['id'], 'remote_conv_id': 2, 'remote_message_id': 201},
      ],
    })
    ri_b = next(x for x in r1['remote_items'] if x['saved_guest_org_id'] == org_b['id'])['id']
    ri_a1 = next(x for x in r1['remote_items'] if x['remote_message_id'] == 101)['id']
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [{'op': 'remote_set_label', 'remote_item_id': ri_a1, 'label': 'Labeled'}],
    })
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'remote_set_icon', 'remote_item_id': ri_b, 'icon_ref': icon_remote['icon_ref']}],
    })
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 3,
      'ops': [
        {'op': 'move', 'target': {'kind': 'remote_item', 'id': ri_a1}, 'folder_id': None, 'before': None},
        {'op': 'lock', 'target': {'kind': 'remote_item', 'id': ri_a1}, 'locked': True},
      ],
    })
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 4)

    # Curators (REST & MCP) still see local rev 0; stale_rev reports current_rev == 0.
    for seat in (consul, senator):
      self.assertEqual(self.api(seat, 'GET', 'atrium')['rev'], 0)
      kind, mlay = self._mcp_atrium(seat, {'op': 'list'})
      self.assertEqual((kind, mlay['rev']), ('ok', 0))
    st_stale, err_stale = consul.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 99,
      'ops': [{'op': 'folder_create', 'name': 'ShouldFail'}],
    })
    self.assertEqual((st_stale, err_stale['error'], err_stale['current_rev']), (409, 'stale_rev', 0))

    # Non-Owner local write succeeds using expected_rev=0 (no spurious stale_rev), and replay stays at local rev 1.
    c_write = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'client_op_id': 'c-iso-1',
      'ops': [{'op': 'pin', 'widget_message_id': local_mid}],
    })
    self.assertEqual(c_write['rev'], 1)
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 5)

    # Another remote-only Owner edit advances Owner rev to 6, leaving curator local rev at 1.
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 5,
      'ops': [{'op': 'remote_set_label', 'remote_item_id': ri_a1, 'label': 'Labeled Again'}],
    })
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 6)
    self.assertEqual(self.api(consul, 'GET', 'atrium')['rev'], 1)
    replay = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'client_op_id': 'c-iso-1',
      'ops': [{'op': 'pin', 'widget_message_id': local_mid}],
    })
    self.assertEqual(replay['rev'], 1)

    # MCP apply uses atrium_local_rev (1 -> 2), Owner advances 6 -> 7.
    kind, m_apply = self._mcp_atrium(consul, {
      'op': 'apply',
      'expected_rev': 1,
      'ops': [{'op': 'folder_create', 'name': 'MCPFolder'}],
    })
    self.assertEqual((kind, m_apply['rev']), ('ok', 2))
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 7)

    # Deleting org_a (3 remote pins) advances Owner rev by +3 (7 -> 10); curator REST & MCP stay at 2!
    self.api(o, 'DELETE', f"federation/saved-orgs/{org_a['id']}")
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 10)
    for seat in (consul, senator):
      self.assertEqual(self.api(seat, 'GET', 'atrium')['rev'], 2)
      kind, mlay = self._mcp_atrium(seat, {'op': 'list'})
      self.assertEqual((kind, mlay['rev']), ('ok', 2))

    # Non-Owner deletes unused icon: both curator and Owner rev delta 0.
    del_unused = self.api(consul, 'DELETE', f"atrium/icons/{icon_unused['id']}")
    self.assertEqual((del_unused['reset_count'], del_unused['rev']), (0, 2))
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 10)

    # Non-Owner deletes remote-only icon: reset_count == 0, curator rev delta 0, Owner rev delta +1 (10 -> 11).
    del_rem_ic = self.api(consul, 'DELETE', f"atrium/icons/{icon_remote['id']}")
    self.assertEqual((del_rem_ic['reset_count'], del_rem_ic['rev']), (0, 2))
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 11)

    # Local widget cascade delete triggers both atrium_item_cascade_audit and atrium_item_cascade_local_rev (+1 each).
    with self.app.db.tx() as c:
      c.execute('DELETE FROM messages WHERE id=?', (local_mid,))
    self.assertEqual(self.api(o, 'GET', 'atrium')['rev'], 12)
    self.assertEqual(self.api(consul, 'GET', 'atrium')['rev'], 3)
    self.assertEqual(self.api(senator, 'GET', 'atrium')['rev'], 3)


class AtriumRemoteFolderOverflowTests(_AtriumRemoteBase):
  def test_folder_cap_overflow_promotion_pin_and_move_unlocked_and_locked(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'ov_consul')
    self._set_role(o, consul, 'consul')
    proj = self.api(o, 'POST', 'projects', {'name': 'AR Overflow', 'member_ids': [consul.pid]})['project']
    cid = proj['conversation_id']
    org = self._save_org(o, memo_name='Overflow Org', server_url='https://ov.example.test')

    # 4 local widgets (2 pinned at root for move tests, 2 unpinned for pin tests).
    local_mids = [self._make_widget(consul, cid, f'OvW{i}', mode='static') for i in range(4)]

    # Create folder and fill it with 24 remote pins: first 22 locked, last 2 unlocked.
    r0 = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [
        {'op': 'folder_create', 'name': 'FullHidden', 'temp_id': 'fh'},
        {'op': 'pin', 'widget_message_id': local_mids[2]},
        {'op': 'pin', 'widget_message_id': local_mids[3]},
      ],
    })
    fid = r0['folders'][0]['id']
    root_li_1 = next(x['id'] for x in r0['items'] if x['widget_message_id'] == local_mids[2])
    root_li_2 = next(x['id'] for x in r0['items'] if x['widget_message_id'] == local_mids[3])

    pin_24_ops = [
      {'op': 'remote_pin', 'saved_guest_org_id': org['id'], 'remote_conv_id': 1,
       'remote_message_id': 1000 + i, 'folder_id': fid}
      for i in range(24)
    ]
    r1 = self.api(o, 'POST', 'atrium/ops', {'expected_rev': 1, 'ops': pin_24_ops})
    by_rmid = {x['remote_message_id']: x['id'] for x in r1['remote_items']}
    # Task #430: inside a folder, new remote pins still go last.
    self.assertEqual([e['id'] for e in r1['folders'][0]['entries']], [by_rmid[1000 + i] for i in range(24)])
    locked_ids = [by_rmid[1000 + i] for i in range(22)]
    unlocked_low_id = by_rmid[1022]
    unlocked_high_id = by_rmid[1023]
    self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'lock', 'target': {'kind': 'remote_item', 'id': rid}, 'locked': True} for rid in locked_ids],
    })

    def assert_dense_sort_keys():
      with self.app.db.read() as c:
        for container_fid in (None, fid):
          ents = atrium_mod.AtriumMixin._container_entries(c, container_fid)
          keys = []
          for kind, eid in ents:
            tbl = {'folder': 'atrium_folders', 'item': 'atrium_items', 'remote_item': 'atrium_remote_items'}[kind]
            keys.append(c.execute(f'SELECT sort_key FROM {tbl} WHERE id=?', (eid,)).fetchone()[0])
          self.assertEqual(keys, [atrium_mod.ATRIUM_SORT_STEP * (idx + 1) for idx in range(len(ents))])

    def assert_overflow_audit(target_id):
      entries = self.api(o, 'GET', 'atrium/audit?limit=10')['entries']
      hit = next(
        e for e in entries
        if e['op'] == 'remote_move' and e['target_id'] == target_id
        and (e.get('after') or {}).get('reason') == 'folder_cap_overflow'
      )
      self.assertEqual(hit['before']['folder_id'], fid)
      self.assertIsNone(hit['after']['folder_id'])

    # Curator sees local rev 1 (remote_pin + lock did not bump atrium_local_rev).
    self.assertEqual(self.api(consul, 'GET', 'atrium')['rev'], 1)

    # 1. Consul pin #1 -> promotes highest sort_key unlocked remote pin (1023), keeps folder at 24.
    c1 = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 1,
      'ops': [{'op': 'pin', 'widget_message_id': local_mids[0], 'folder_id': fid}],
    })
    self.assertEqual((c1['rev'], c1['folders'][0]['item_count']), (2, 1))
    self.assertNotIn('remote_items', c1)
    lay1 = self.api(o, 'GET', 'atrium')
    self.assertEqual(len(lay1['folders'][0]['entries']), 24)
    p1 = next(x for x in lay1['remote_items'] if x['id'] == unlocked_high_id)
    self.assertIsNone(p1['folder_id'])
    self.assertFalse(p1['locked'])
    assert_overflow_audit(unlocked_high_id)
    assert_dense_sort_keys()

    # 2. Consul move #1 -> promotes remaining unlocked remote pin (1022), keeps folder at 24.
    c2 = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 2,
      'ops': [{'op': 'move', 'target': {'kind': 'item', 'id': root_li_1}, 'folder_id': fid, 'before': None}],
    })
    self.assertEqual((c2['rev'], c2['folders'][0]['item_count']), (3, 2))
    lay2 = self.api(o, 'GET', 'atrium')
    self.assertEqual(len(lay2['folders'][0]['entries']), 24)
    p2 = next(x for x in lay2['remote_items'] if x['id'] == unlocked_low_id)
    self.assertIsNone(p2['folder_id'])
    self.assertFalse(p2['locked'])
    assert_overflow_audit(unlocked_low_id)
    assert_dense_sort_keys()

    # 3. Consul pin #2 -> all remaining remotes are locked; falls back to highest sort_key locked (1021), preserving locked=True.
    c3 = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 3,
      'ops': [{'op': 'pin', 'widget_message_id': local_mids[1], 'folder_id': fid}],
    })
    self.assertEqual((c3['rev'], c3['folders'][0]['item_count']), (4, 3))
    lay3 = self.api(o, 'GET', 'atrium')
    self.assertEqual(len(lay3['folders'][0]['entries']), 24)
    p3 = next(x for x in lay3['remote_items'] if x['id'] == by_rmid[1021])
    self.assertIsNone(p3['folder_id'])
    self.assertTrue(p3['locked'])
    assert_overflow_audit(by_rmid[1021])
    assert_dense_sort_keys()

    # 4. Consul move #2 -> falls back to next highest sort_key locked (1020), preserving locked=True.
    c4 = self.api(consul, 'POST', 'atrium/ops', {
      'expected_rev': 4,
      'ops': [{'op': 'move', 'target': {'kind': 'item', 'id': root_li_2}, 'folder_id': fid, 'before': None}],
    })
    self.assertEqual((c4['rev'], c4['folders'][0]['item_count']), (5, 4))
    lay4 = self.api(o, 'GET', 'atrium')
    self.assertEqual(len(lay4['folders'][0]['entries']), 24)
    p4 = next(x for x in lay4['remote_items'] if x['id'] == by_rmid[1020])
    self.assertIsNone(p4['folder_id'])
    self.assertTrue(p4['locked'])
    assert_overflow_audit(by_rmid[1020])
    assert_dense_sort_keys()


class AtriumRemoteUnicodeTests(_AtriumRemoteBase):
  def test_lone_surrogate_post_auth_422_and_valid_utf8_replay(self):
    self.clock.advance(3601)
    o = self.owner()
    consul = self.agent(o, 'uni_consul')
    senator = self.agent(o, 'uni_sen')
    self._set_role(o, consul, 'consul')
    self._set_role(o, senator, 'senator')
    org = self._save_org(o, memo_name='Uni Org', server_url='https://uni.example.test')

    seed = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 0,
      'ops': [{
        'op': 'remote_pin',
        'saved_guest_org_id': org['id'],
        'remote_conv_id': 5,
        'remote_message_id': 55,
        'label': 'Caf\u00e9',
      }],
    })
    ri_id = seed['remote_items'][0]['id']

    surr_remote_pin_label = (
      '{"expected_rev":1,"ops":[{"op":"remote_pin","saved_guest_org_id":%d,'
      '"remote_conv_id":5,"remote_message_id":56,"label":"bad\\ud800label"}]}' % org['id']
    ).encode('ascii')
    surr_remote_pin_title = (
      '{"expected_rev":1,"ops":[{"op":"remote_pin","saved_guest_org_id":%d,'
      '"remote_conv_id":5,"remote_message_id":57,"cached_title":"bad\\ud800title"}]}' % org['id']
    ).encode('ascii')
    surr_remote_set_label = (
      '{"expected_rev":1,"ops":[{"op":"remote_set_label","remote_item_id":%d,"label":"x\\ud800"}]}' % ri_id
    ).encode('ascii')
    surr_local_folder = b'{"expected_rev":0,"ops":[{"op":"folder_create","name":"f\\ud800"}]}'

    # Non-Owner remote op with lone surrogate hits live Owner gate FIRST -> 403 owner_only.
    for seat in (consul, senator):
      for raw in (surr_remote_pin_label, surr_remote_pin_title, surr_remote_set_label):
        st, err = seat.call('POST', '/api/v1/atrium/ops', raw)
        self.assertEqual((st, err.get('error')), (403, 'owner_only'), (seat, err))

    # Owner remote op with lone surrogate in label or cached_title -> 422 invalid_unicode (never 500).
    for raw in (surr_remote_pin_label, surr_remote_pin_title, surr_remote_set_label):
      st, err = o.call('POST', '/api/v1/atrium/ops', raw)
      self.assertEqual((st, err.get('error')), (422, 'invalid_unicode'), err)

    # Local op with lone surrogate -> 422 invalid_unicode (never 500).
    st_loc, err_loc = consul.call('POST', '/api/v1/atrium/ops', surr_local_folder)
    self.assertEqual((st_loc, err_loc.get('error')), (422, 'invalid_unicode'), err_loc)

    # Valid UTF-8 idempotency replay and conflict hashing remain unchanged.
    valid_ops = [{
      'op': 'remote_set_label',
      'remote_item_id': ri_id,
      'label': 'Caf\u00e9 \u4e2d\u5ead',
    }]
    r_ok = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 1, 'client_op_id': 'utf8-replay-1', 'ops': valid_ops,
    })
    r_rep = self.api(o, 'POST', 'atrium/ops', {
      'expected_rev': 999, 'client_op_id': 'utf8-replay-1', 'ops': valid_ops,
    })
    self.assertEqual(r_rep, r_ok)
    st_conf, err_conf = o.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': 2,
      'client_op_id': 'utf8-replay-1',
      'ops': [{'op': 'remote_set_label', 'remote_item_id': ri_id, 'label': 'Different'}],
    })
    self.assertEqual((st_conf, err_conf.get('error')), (409, 'client_op_id_conflict'))
