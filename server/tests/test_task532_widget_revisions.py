"""Code history through the real HTTP/MCP transports and an offline copy of the database."""
from contextlib import closing, redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import test_task433_shared_code as shared  # noqa: E402
from schema_fixtures import as_v71  # noqa: E402


class RevisionTests(shared._SharedCodeBase):
  def history(self, mid, actor=None, status=200, suffix=''):
    return self.api(actor or self.actl, 'GET', f'messages/{mid}/widget/revisions{suffix}', None, status)

  def restore(self, mid, seq, actor=None, status=200, **opts):
    data = dict(expected_rev=self.row(mid)['rev'], target_seq=seq)
    return self.api(actor or self.actl, 'POST', f'messages/{mid}/widget/rollback', {**data, **opts}, status)

  def test_forward_restore_preserves_data(self):
    mid = self.publish(media_attachment_ids=[self.image(self.actl, 1)])
    self.api(self.actl, 'POST', f'messages/{mid}/widget/records', {'title': 'Keep this record'}, 201)
    self.api(self.o, 'POST', f'atrium/bar/{mid}', {})
    self.patch(self.actl, mid, summary='Progress', public={'completed': 42})
    self.assertEqual(len(self.history(mid)['revisions']), 1)
    self.patch(self.actl, mid, html='<b>second</b>')
    self.assertEqual(self.history(mid, suffix='/1/bundle')['html'], '<b>v1</b>')
    self.assertIn('sandbox', self.actl.last_headers['Content-Security-Policy'])
    self.assertIn('no-store', self.actl.last_headers['Cache-Control'])
    before = self.row(mid)

    def data():
      return {table: [tuple(r) for r in self.app.db.all(f'SELECT * FROM {table}')]
              for table in ('widget_private_states', 'widget_records', 'widget_attachments', 'atrium_bar')}
    saved = data()
    self.assertTrue(all(saved.values()))
    res = self.restore(mid, 1, self.o, note='Back to first')
    self.assertEqual((res['seq'], res['rev']), (3, before['rev'] + 1))
    self.assertEqual(saved, data())
    after = self.row(mid)
    for k in ('summary', 'title', 'public_json'):
      self.assertEqual(after[k], before[k])
    self.assertEqual(after['last_edited_by_principal_id'], self.o.pid)
    rows = self.history(mid)['revisions']
    self.assertEqual([r['current'] for r in rows], [True, False, False])
    self.assertEqual([r['can_restore'] for r in rows], [False, True, False])
    self.assertEqual((rows[0]['restored_from_seq'], rows[0]['change_note']), (1, 'Back to first'))
    self.assertEqual(self.restore(mid, 1, status=409)['error'], 'already_current')
    self.assertEqual(self.restore(mid, 2)['seq'], 4)

  def test_conflicts_missing_and_ended(self):
    mid = self.publish(html='<p>original version</p>')
    self.patch(self.actl, mid, html='<p>updated</p>')
    self.restore(mid, 1, status=422, expected_rev=True)
    self.restore(mid, True, status=422)
    self.assertEqual(self.restore(mid, 1, status=409, expected_rev=1)['current_rev'], 2)
    self.assertEqual(self.restore(mid, 123, status=404)['error'], 'revision_not_found')
    path = self.settings.attachments_path / shared.bundle_path(shared._sha('<p>original version</p>'))
    original = path.read_bytes()
    try:
      path.unlink()
      self.assertEqual(self.restore(mid, 1, status=410)['error'], 'widget_bundle_unavailable')
      path.write_bytes(b'broken')
      self.history(mid, status=410, suffix='/1/bundle')
      self.restore(mid, 1, status=410)
    finally:
      path.write_bytes(original)
    self.assertEqual(self.row(mid)['rev'], 2)
    self.patch(self.actl, mid, ended=True)
    self.assertFalse(self.history(mid)['can_restore'])
    self.assertEqual(self.restore(mid, 1, status=409)['error'], 'widget_ended')

  def test_shared_history_survives_link_rollback_and_detach(self):
    a = self.publish()
    self.patch(self.actl, a, html='<b>v2</b>')
    b = self.link(self.actl, a, self.b, controller_principal_id=self.bctl.pid)
    self.assertEqual(self.history(b, self.bctl)['current_seq'], 2)
    self.patch(self.actl, a, html='<b>v3</b>')
    self.patch(self.bctl, b, public={'count': 42})
    group = self.group(a)
    self.restore(b, 1, self.bctl, 403)
    old = self.row(b)
    ev = self.app.events.latest_id()
    self.restore(a, 1)
    self.assertEqual(self.group(b)['code_rev'], group['code_rev'] + 1)
    self.assertEqual(self.row(b)['rev'], old['rev'] + 1)
    self.assertEqual(self.row(b)['public_json'], old['public_json'])
    self.assertEqual(self.row(b)['bundle_sha256'], self.row(a)['bundle_sha256'])
    self.assertEqual(self.history(a)['linked_count'], 2)
    for mid in (a, b):
      evt, = self.events_since(ev, mid)
      self.assertEqual((evt['rev'], evt['bundle_sha256']), (self.row(mid)['rev'], self.row(mid)['bundle_sha256']))
    self.code(self.bctl, b, 'detach')
    for mid in (a, b):
      self.assertIsNone(self.group(mid))
      self.assertEqual([r['seq'] for r in self.history(mid, self.o)['revisions']], [4, 3, 2, 1])
    self.restore(b, 2, self.bctl)
    self.assertNotEqual(self.row(b)['bundle_sha256'], self.row(a)['bundle_sha256'])
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])

  def test_detach_all_and_local_edit_preserve_history(self):
    src, b, c = self.three(mode='static')
    self.patch(self.actl, src, html='<b>shared</b>')
    self.patch(self.o, b, html='<b>local</b>', code_scope='this')
    self.assertEqual(self.history(b, self.o)['current_seq'], 3)
    self.code(self.o, src, 'detach_all')
    for mid in (src, b, c):
      self.assertIsNone(self.group(mid))
      self.assertEqual(self.history(mid, self.o, suffix='/2/bundle')['html'], '<b>shared</b>')
      self.restore(mid, 1, self.o)
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])

  def behind_pair(self, last=2):
    src = self.publish(html='<b>behind-1</b>')
    b = self.link(self.actl, src, self.b, controller_principal_id=self.bctl.pid)
    self.patch(self.bctl, b, ended=True)
    for i in range(2, last + 1):
      self.clock.advance(3601)
      self.patch(self.actl, src, html=f'<b>behind-{i}</b>')
    self.api(self.bctl, 'POST', f'messages/{b}/widget/reopen', {'expected_rev': 2})
    self.assertTrue(self.state(self.bctl, b)['shared_code']['behind'])
    return src, b

  def test_pruned_copy_detach_keeps_an_undo_after_restore_and_gc(self):
    src, b = self.behind_pair(32)
    self.assertIsNone(self.history(b, self.bctl)['current_seq'])
    self.code(self.bctl, b, 'detach')
    local = self.history(b, self.bctl)
    self.assertFalse(local['linked'])
    self.assertEqual((local['current_seq'], len(local['revisions'])), (33, 30))
    self.assertEqual(local['revisions'][0]['widget_rev'], self.row(b)['rev'])
    self.assertEqual(self.history(src)['current_seq'], 32)
    self.assertEqual(self.restore(b, 32, self.bctl)['seq'], 34)
    self.clock.advance(2 * 86400)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.app.now())
    self.assertEqual(self.history(b, self.bctl, suffix='/33/bundle')['html'], '<b>behind-1</b>')
    self.assertEqual(self.restore(b, 33, self.bctl)['seq'], 35)
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM widget_code_revisions WHERE widget_message_id=?', (b,))[0], 30)

  def test_implicit_dissolution_keeps_oldest_code_on_next_edit(self):
    # At exactly 30 entries v1 would be evicted by the first local update.
    src, b = self.behind_pair(30)
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_states WHERE message_id=?', (src,))
    self.assertIsNone(self.group(b))
    previous = self.history(b, self.bctl)['current_seq']
    self.assertIsNotNone(previous)
    self.patch(self.bctl, b, html='<b>local</b>')
    self.restore(b, previous, self.bctl)
    self.assertEqual(self.row(b)['bundle_sha256'], shared._sha('<b>behind-1</b>'))
    self.assertEqual(self.app.db.all('PRAGMA foreign_key_check'), [])

  def test_detaching_edit_equal_to_group_tip_records_real_editor(self):
    src, b = self.behind_pair()
    self.patch(self.bctl, b, 422, html='<b>behind-2</b>', code_scope='this', title='')
    self.assertEqual(self.group(src)['id'], self.group(b)['id'])
    self.patch(self.bctl, b, html='<b>behind-2</b>', code_scope='this')
    current, inherited, old = self.history(b, self.bctl)['revisions']
    self.assertEqual((current['seq'], current['widget_rev'], current['actor_principal_id']), (3, 4, self.bctl.pid))
    self.assertEqual(current['bundle_sha256'], inherited['bundle_sha256'])
    self.assertEqual(inherited['actor_principal_id'], self.actl.pid)
    self.assertEqual(self.history(src)['current_seq'], 2)
    self.restore(b, old['seq'], self.bctl)
    self.assertEqual(self.row(b)['bundle_sha256'], shared._sha('<b>behind-1</b>'))

  def test_linked_count_counts_only_active_cards_from_either_side(self):
    src = self.publish()
    b = self.link(self.actl, src, self.b, controller_principal_id=self.bctl.pid)
    def counts():
      return [self.history(mid, self.o)['linked_count'] for mid in (src, b)]
    self.assertEqual(counts(), [2, 2])
    self.patch(self.bctl, b, ended=True)
    self.assertEqual(counts(), [1, 1])
    self.assertIsNone(self.history(b, self.bctl)['linked_count'])
    self.archive(self.a)
    self.assertEqual(counts(), [0, 0])

  def test_migrated_behind_copy_survives_detach_all(self):
    src, b = self.behind_pair()
    # Recreate the history available immediately after v71 migration (group head only).
    with self.app.db.tx() as c:
      c.execute('DELETE FROM widget_code_revisions WHERE code_group_id=?', (self.group(src)['id'],))
    with self.app.db.lock:
      self.app.db._migrate_v72()
      self.app.db._migrate_v73()
      self.app.db._migrate_v74()
      self.app.db._migrate_v75()
      self.app.db._migrate_v76()
      self.app.db._migrate_v77()
      self.app.db._migrate_v78()
      self.app.db._migrate_v79()
      self.app.db._migrate_v80()
    self.code(self.actl, src, 'detach_all')
    self.assertEqual(self.history(src)['current_seq'], 1)
    self.assertEqual(self.history(b, self.bctl)['current_seq'], 2)
    self.assertEqual(self.history(b, self.bctl, suffix='/2/bundle')['html'], '<b>behind-1</b>')

  def test_downgrade_requires_export_for_divergent_v1(self):
    src, b = self.behind_pair()
    self.code(self.actl, src, 'detach_all')
    dg = shared.load_script('downgrade_v71')
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
      path, out = Path(tmp) / 'copy.db', Path(tmp) / 'history.json'
      with closing(sqlite3.connect(path)) as c, c:
        self.app.db.conn.backup(c)
        # R1 after a v71 migration and dissolution: only the group's newer SHA survived as v1.
        c.execute('DELETE FROM widget_code_revisions WHERE widget_message_id IS NOT ? OR seq!=2', (b,))
        c.execute('UPDATE widget_code_revisions SET seq=1 WHERE widget_message_id=?', (b,))
        self.assertEqual(c.execute('SELECT COUNT(*) FROM widget_code_revisions').fetchone()[0], 1)
      self.assertEqual(shared.load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(dg.main([str(path), '--yes']), 2)
      self.assertEqual(dg.main([str(path), '--yes', '--force']), 2)
      self.assertEqual(dg.main([str(path), '--yes', '--force', '--export', str(out)]), 0)
      rows = json.loads(out.read_text('utf8'))['widget_code_revisions']
      self.assertEqual([(r['seq'], r['bundle_sha256']) for r in rows if r['widget_message_id'] == b],
                       [(1, shared._sha('<b>behind-2</b>'))])
      with closing(shared.Database(path)) as db:
        self.assertEqual(db.one('SELECT bundle_sha256 FROM widget_code_revisions WHERE widget_message_id=?',
                                (b,))[0], shared._sha('<b>behind-1</b>'))

  def test_cookie_restore_requires_origin(self):
    mid = self.publish()
    self.patch(self.actl, mid, html='<b>second</b>')
    self.o.origin = None
    self.restore(mid, 1, self.o, 403)
    self.assertEqual(self.history(mid)['current_seq'], 2)

  def test_acl_and_mcp(self):
    mid = self.publish()
    self.patch(self.actl, mid, html='<b>v2</b>')
    guest = shared._signup_grants(self, self.o, 'guest_' + self.tag, can_message_agents=True,
                                  project_grants=[dict(project_id=self.a['id'])])
    bot = self.api(self.actl, 'POST', f'messages/{mid}/widget/bot', {
      'label': 'Worker', 'scopes': ['read_state'], 'delivery_mode': 'bot_strict', 'ttl_seconds': 3600}, 201)
    bc = shared.Client(self.base, origin=None)
    bc.token = bot['token']
    for actor in (self.both, self.cctl, self.out, guest, bc):
      self.history(mid, actor, 403)
      self.history(mid, actor, 403, '/1/bundle')
      self.restore(mid, 1, actor, 403)
    with self.app.db.tx() as c:
      c.execute("UPDATE presence SET connector='mcp' WHERE principal_id=?", (self.out.pid,))
      c.execute('UPDATE principals SET mcp_read_all=1 WHERE id=?', (self.out.pid,))
    err, result = self.mcp(self.out, 'widget_revisions', dict(message_id=mid))
    self.assertFalse(err, result)
    self.assertFalse(result['can_restore'])
    args = dict(message_id=mid, expected_rev=2, target_seq=1)
    self.assertTrue(self.mcp(self.out, 'widget_rollback', args)[0])
    self.api(self.actl, 'PUT', f'messages/{mid}/widget/collaborators',
             {'collaborators': [{'principal_id': self.both.pid, 'effect': 'allow', 'scope': 'code'}]})
    self.assertTrue(self.history(mid, self.both)['can_restore'])
    err, result = self.mcp(self.both, 'widget_rollback', dict(args, note='Restore'))
    self.assertFalse(err, result)
    self.assertEqual(result['seq'], 3)

  def test_retention_and_gc(self):
    mid = self.publish(mode='static', html='<b>retention-1</b>')
    for i in range(2, 33):
      self.clock.advance(3601)
      self.patch(self.actl, mid, html=f'<b>retention-{i}</b>')
    self.clock.advance(2 * 86400)
    with self.app.db.tx() as c:
      self.app.sweep_widget_uploads(c, self.app.now())
    self.assertEqual([r['seq'] for r in self.history(mid)['revisions']], list(range(32, 2, -1)))
    self.assertFalse((self.settings.attachments_path / shared.bundle_path(shared._sha('<b>retention-2</b>'))).exists())
    self.assertEqual(self.history(mid, suffix='/3/bundle')['html'], '<b>retention-3</b>')
    self.assertEqual(self.restore(mid, 3)['seq'], 33)
    self.assertEqual(len(self.history(mid)['revisions']), 30)

  def test_upgrade_and_private_downgrade(self):
    mid = self.publish()
    self.patch(self.actl, mid, html='<b>second</b>')
    a = self.publish()
    self.link(self.actl, a, self.b, controller_principal_id=self.bctl.pid)
    dg = shared.load_script('downgrade_v71')
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
      path = Path(tmp) / 'history.db'
      out = Path(tmp) / 'export.json'
      with closing(sqlite3.connect(path)) as c:
        self.app.db.conn.backup(c)
        states = c.execute('SELECT * FROM widget_states ORDER BY message_id').fetchall()
      self.assertEqual(shared.load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(shared.load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(dg.main([str(path), '--dry-run']), 0)
      self.assertEqual(dg.main([str(path), '--yes']), 2)
      self.assertEqual(dg.main([str(path), '--yes', '--force', '--export', str(out)]), 0)
      self.assertTrue(any(r['seq'] == 2 for r in json.loads(out.read_text('utf8'))['widget_code_revisions']))
      if os.name == 'posix':
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
      for _ in range(2):
        with closing(sqlite3.connect(path)) as c:
          self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], 71)
          self.assertEqual(c.execute('SELECT * FROM widget_states ORDER BY message_id').fetchall(), states)
        with closing(shared.Database(path)) as db:
          self.assertEqual(db._version(), 80)
          db._migrate_v72()
          db._migrate_v73()
          db._migrate_v74()
          db._migrate_v75()
          db._migrate_v76()
          db._migrate_v77()
          db._migrate_v78()
          db._migrate_v79()
          db._migrate_v80()
          self.assertEqual(db.one('SELECT seq FROM widget_code_revisions WHERE widget_message_id=?', (mid,))[0], 1)
          self.assertEqual(db.one('SELECT count(*) FROM widget_code_revisions WHERE code_group_id=?',
                                  (self.group(a)['id'],))[0], 1)
          self.assertIsNone(db.one('PRAGMA foreign_key_check'))
          self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
        self.assertEqual(shared.load_script('downgrade_v79').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v78').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v77').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v76').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v75').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v74').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v73').main([str(path), '--yes']), 0)
        self.assertEqual(shared.load_script('downgrade_v72').main([str(path), '--yes']), 0)
        self.assertEqual(dg.main([str(path), '--yes']), 0)
      with closing(shared.Database(path)):
        pass
      as_v71(path)
