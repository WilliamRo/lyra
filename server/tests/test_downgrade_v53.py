"""Task #373 Stage 1: Fail-closed offline rollback scripts/downgrade_v53.py."""
from contextlib import closing, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS, TESTS.parent):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from schema_fixtures import as_v53  # noqa: E402
from test_billing import load_script  # noqa: E402
from test_guest_federation_b1 import _GuestFederationBase  # noqa: E402
from test_task365_guest_matrix import _signup_grants  # noqa: E402


class DowngradeV53Tests(_GuestFederationBase):
  def test_downgrade_v54_to_v53_and_remigrate_with_denied_tmp(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    script = load_script('downgrade_v53')
    self.clock.advance(3601)
    o = self.owner()
    ctrl = self.agent(o, 'ctrl_dg53')
    proj = self.api(o, 'POST', 'projects', {'name': 'DG53', 'member_ids': [ctrl.pid]})['project']
    cid = proj['conversation_id']
    _signup_grants(
      self, o, 'guest_dg53',
      can_message_agents=True,
      project_grants=[dict(project_id=proj['id'], edit_widget_state=1, wake='all')],
    )
    mid = self.api(ctrl, 'POST', f'conversations/{cid}/widgets', {
      'html': '<b>audio</b>', 'title': 'Audio', 'mode': 'live',
      'public': {}, 'body': 'Intro', 'summary': 'Ready',
    }, 201)['message']['id']
    # Populate allow_guest_audio=1, scope_audio_source=1, and widget_audio_assets row.
    self.api(o, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 1, 'allow_guest_audio': True})
    issued = self.api(ctrl, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'AudioBot', 'scopes': ['audio_source'],
    }, 201)
    from test_server import Client
    bot = Client(self.base, origin=None)
    bot.token = issued['token']
    self.api(bot, 'POST', f'messages/{mid}/widget/audio/assets', {
      'sha256': 'a' * 64, 'size': 4096, 'mime': 'audio/mp4', 'codec': 'mp4a.40.2',
      'duration_ms': 1500, 'title': 'Sample Clip',
    }, 201)

    with tempfile.TemporaryDirectory() as tmp:
      d = Path(tmp)
      # 1) Pristine v53 -> v54 migration check.
      v53_db = d / 'v53.sqlite'
      with closing(Database(v53_db)):
        pass
      as_v53(v53_db)
      with closing(sqlite3.connect(v53_db)) as raw:
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('widget_audio_assets', tables)
      with closing(Database(v53_db)) as upgraded:
        self.assertEqual(upgraded._version(), 80)
        self.assertEqual(upgraded.one('PRAGMA user_version')[0], 80)
        self.assertEqual(upgraded.all('PRAGMA foreign_key_check'), [])

      # 2) Backup live v55 DB, step down v55 -> v54, and test v54 -> v53 downgrade under denied TMPDIR / SQLITE_TMPDIR.
      from lyra_server import backup
      snap, copy = d / 'snap.sqlite', d / 'copy.sqlite'
      backup.backup(self.settings.db_path, snap)
      backup.restore(snap, copy)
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
      self.assertEqual(load_script('downgrade_v54').main([str(copy), '--yes']), 0)

      denied_tmp = d / 'no_write_tmp'
      denied_tmp.mkdir(mode=0o500)
      old_tmpdir = os.environ.get('TMPDIR')
      old_sqtmp = os.environ.get('SQLITE_TMPDIR')
      os.environ['TMPDIR'] = str(denied_tmp)
      os.environ['SQLITE_TMPDIR'] = str(denied_tmp)
      try:
        # Missing DB fails closed.
        self.assertEqual(script.main([str(d / 'missing.sqlite'), '--yes']), 2)

        # Dry-run prints asset count and leaves v54 intact.
        dry_buf = io.StringIO()
        with redirect_stdout(dry_buf):
          self.assertEqual(script.main([str(copy), '--dry-run']), 0)
        self.assertIn('widget_audio_assets rows to drop: 1', dry_buf.getvalue())
        with closing(sqlite3.connect(copy)) as raw:
          self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 54)

        # Mismatched user_version fails closed.
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=53')
          raw.commit()
        self.assertEqual(script.main([str(copy), '--yes']), 2)
        with closing(sqlite3.connect(copy)) as raw:
          raw.execute('PRAGMA user_version=54')
          raw.commit()

        # Real downgrade with --yes drops table & columns and restores v53.
        yes_buf = io.StringIO()
        with redirect_stdout(yes_buf):
          self.assertEqual(script.main([str(copy), '--yes']), 0)
        self.assertIn('widget_audio_assets rows to drop: 1', yes_buf.getvalue())
        # Second downgrade refuses v53 DB.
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

      with closing(sqlite3.connect(copy)) as raw:
        self.assertEqual(raw.execute('PRAGMA user_version').fetchone()[0], 53)
        self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '53')
        self.assertEqual(raw.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(raw.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('widget_audio_assets', tables)
        bt_cols = {r[1] for r in raw.execute('PRAGMA table_info(widget_bot_tokens)')}
        ws_cols = {r[1] for r in raw.execute('PRAGMA table_info(widget_states)')}
        self.assertNotIn('scope_audio_source', bt_cols)
        self.assertNotIn('allow_guest_audio', ws_cols)

      # 3) Idempotent re-migration v53 -> v55.
      for _ in range(2):
        with closing(Database(copy)) as reopened:
          self.assertEqual(reopened._version(), 80)
          self.assertEqual(reopened.one('PRAGMA user_version')[0], 80)
          self.assertEqual(reopened.all('PRAGMA foreign_key_check'), [])
          self.assertEqual(reopened.one('SELECT COUNT(*) FROM widget_audio_assets')[0], 0)
          self.assertEqual(reopened.one('SELECT allow_guest_audio FROM widget_states WHERE message_id=?', (mid,))[0], 0)


if __name__ == '__main__':
  unittest.main()
