"""Tests for Task #175: unified Memory/Charter schema migration, RBAC, snapshot, and CLI dry-run."""

from contextlib import closing
from io import StringIO
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
SERVER_DIR = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
  sys.path.insert(0, str(TESTS_DIR))
if str(SERVER_DIR) not in sys.path:
  sys.path.insert(0, str(SERVER_DIR))

from lyra_server import cli, config, memory as mem_mod  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


def _make_pre_v24_db(path):
  """Create a realistic v23 database WITHOUT `memories.tier`, WITHOUT `charter_revisions`,
  and WITHOUT `meta.charter_migrated`."""
  db = Database(path)
  db.close()
  conn = sqlite3.connect(str(path))
  try:
    conn.executescript("""
      DROP INDEX IF EXISTS ix_memories_scope;
      CREATE TABLE memories_legacy (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL CHECK (scope IN ('org','project')),
        scope_id INTEGER,
        body TEXT NOT NULL,
        author_id INTEGER NOT NULL REFERENCES principals(id),
        updated_by_id INTEGER REFERENCES principals(id),
        status TEXT NOT NULL CHECK (status IN ('active','proposed')),
        version INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        CHECK ((scope = 'org' AND scope_id IS NULL) OR (scope = 'project' AND scope_id IS NOT NULL))
      );
      DROP TABLE memories;
      ALTER TABLE memories_legacy RENAME TO memories;
      CREATE INDEX ix_memories_scope ON memories(scope, scope_id, status, id);
      DROP TABLE IF EXISTS charter_revisions;
      DROP TABLE IF EXISTS agent_memory_revisions;
      DROP TABLE IF EXISTS agent_diary;
      DELETE FROM meta WHERE key IN ('charter_migrated', 'memory_layers_consolidated', 'legacy_owner_charter_archive');
      UPDATE meta SET value='23' WHERE key='schema_version';
    """)
    conn.commit()
  finally:
    conn.close()


class CharterMigrationTests(unittest.TestCase):

  def test_split_charter_text_rules_and_boundaries(self):
    self.assertEqual(mem_mod.split_charter_text('', '   \n\t  '), [])
    info = 'General info.\n\nContinuation\nline here.'
    charter = (
      '## Duties\n'
      '- Answer every thread\n  with citations.\n'
      '* Escalate blockers.\n'
      '1. Verify locally first.\n'
      '2) Keep PRs clean.\n'
    )
    self.assertEqual(
      mem_mod.split_charter_text(info, charter),
      [
        'General info.',
        'Continuation line here.',
        'Duties',
        'Answer every thread with citations.',
        'Escalate blockers.',
        'Verify locally first.',
        'Keep PRs clean.',
      ],
    )
    # 300-char sentence boundary split, space fallback, and hard continuous cut.
    sentence_block = ('Alpha sentence ends clearly. ' * 8) + ('Beta clause stays clear. ' * 8)
    parts = mem_mod.split_charter_text('', sentence_block)
    self.assertGreater(len(parts), 1)
    self.assertTrue(all(1 <= len(p) <= mem_mod.ENTRY_MAX for p in parts))
    self.assertTrue(parts[0].endswith('.'))

    words = ' '.join(['word' + str(i) for i in range(90)])
    word_parts = mem_mod.split_charter_text('', words)
    self.assertEqual(' '.join(word_parts), words)
    self.assertTrue(all(len(p) <= mem_mod.ENTRY_MAX for p in word_parts))

    cjk_unbroken = '规' * 350
    cjk_parts = mem_mod.split_charter_text('', cjk_unbroken)
    self.assertEqual([len(p) for p in cjk_parts], [300, 50])
    self.assertEqual(''.join(cjk_parts), cjk_unbroken)

  def test_v23_to_v24_lossless_backfill_over_cap_warnings_and_dry_run(self):
    with tempfile.TemporaryDirectory() as td:
      data_dir = Path(td)
      db_path = data_dir / 'lyra.sqlite'
      _make_pre_v24_db(db_path)

      over_cap_member = '\n\n'.join(f'Member rule {i:02d}: ' + ('k' * 240) + '.' for i in range(25))
      secret_line = 'Legacy secret note lyra_ws_' + ('Ab3' * 10)
      conn = sqlite3.connect(str(db_path))
      try:
        conn.executescript(f"""
          INSERT INTO principals(id, kind, handle, display_name, status, created_at)
            VALUES (1, 'owner', 'owner', 'William', 'admitted', 100),
                   (2, 'agent', 'gem', 'Gem', 'admitted', 101);
          INSERT INTO projects(id, slug, name, status, created_at, updated_at)
            VALUES (7, 'p7', 'Alpha', 'active', 102, 102);
          INSERT INTO memories(id, scope, scope_id, body, author_id, updated_by_id, status, version, created_at, updated_at)
            VALUES (11, 'org', NULL, 'Existing org note.', 1, 1, 'active', 1, 103, 103),
                   (12, 'project', 7, 'Existing project note.', 2, 2, 'active', 1, 104, 104);
          INSERT OR REPLACE INTO memory_notebooks(notebook_id, revision) VALUES (0, 3), (7, 2);
          INSERT INTO memory_reads(principal_id, notebook_id, revision, read_at) VALUES (2, 0, 3, 105);
          INSERT OR REPLACE INTO meta(key, value) VALUES ('memory_id_high', '12');
          UPDATE role_policies
             SET info='Consul summary.',
                 charter='- Guide reviews.\n- Keep gate green.',
                 updated_at=200,
                 updated_by_principal_id=2
           WHERE role='consul';
          UPDATE role_policies
             SET info='Legacy warning section.',
                 charter='{secret_line}',
                 updated_at=210,
                 updated_by_principal_id=NULL
           WHERE role='senator';
        """)
        conn.execute("UPDATE role_policies SET info='', charter=?, updated_at=220, updated_by_principal_id=1 WHERE role='member'",
                     (over_cap_member,))
        conn.commit()
      finally:
        conn.close()

      # 1. Dry run must inspect read-only without upgrading schema or writing rows.
      buf = StringIO()
      with patch('sys.stdout', buf), patch.dict('os.environ', {'LYRA_DATA_DIR': str(data_dir)}, clear=False):
        rc = cli.main(['charter-migrate', '--dry-run'])
      self.assertEqual(rc, 0)
      preview = json.loads(buf.getvalue())
      self.assertFalse(preview['already_migrated'])
      by_tier = {t['tier']: t for t in preview['tiers']}
      self.assertTrue(by_tier['member']['over_cap'])
      self.assertGreater(by_tier['member']['chars'], 4000)
      self.assertEqual(by_tier['consul']['entries'], ['Consul summary.', 'Guide reviews.', 'Keep gate green.'])
      self.assertEqual(by_tier['senator']['secret_like_warnings'], 1)
      self.assertEqual(by_tier['owner']['entry_count'], 0)

      with closing(sqlite3.connect(str(db_path))) as check_ro:
        self.assertEqual(check_ro.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '23')
        self.assertEqual(check_ro.execute('SELECT COUNT(*) FROM memories').fetchone()[0], 2)

      # Non-dry-run refused cleanly without modifying DB.
      err_buf = StringIO()
      with patch('sys.stderr', err_buf), patch.dict('os.environ', {'LYRA_DATA_DIR': str(data_dir)}, clear=False):
        self.assertEqual(cli.main(['charter-migrate']), 2)
      self.assertIn('--dry-run', err_buf.getvalue())

      # 2. Boot Lyra -> triggers atomic migration v23->v24->v25->v26->v27->v28 with warning log.
      settings = config.validate(config.load(env={'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}))
      with self.assertLogs('lyra_server.memory', level='WARNING') as logs:
        app = Lyra(settings)
      try:
        self.assertTrue(any('secret-like' in msg for msg in logs.output))
        self.assertEqual(app.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        # Existing Org/Project IDs and memory_reads preserved untouched; org revision bumped from 3 -> 4 when member rows moved into SPQR.
        self.assertEqual(app.db.one('SELECT id, body, tier FROM memories WHERE id=11')[:], (11, 'Existing org note.', None))
        self.assertEqual(app.db.one('SELECT id, body, scope_id, tier FROM memories WHERE id=12')[:],
                         (12, 'Existing project note.', 7, None))
        self.assertEqual(app.db.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0], 4)
        self.assertEqual(app.db.one('SELECT revision FROM memory_reads WHERE principal_id=2 AND notebook_id=0')[0], 3)
        # Forensic backup kept read-only in role_policies.
        self.assertEqual(app.db.one("SELECT info FROM role_policies WHERE role='consul'")[0], 'Consul summary.')

        revs = app.charter_revisions_view()
        self.assertEqual(set(revs.keys()), {'senator'})
        self.assertGreaterEqual(revs['senator'], 2)
        notice = app.charter_migration_notice()
        self.assertIsNotNone(notice)
        self.assertGreater(notice['imported_count'], 25)

        senator_rows = app.db.all("SELECT id, body, author_id, updated_by_id, created_at FROM memories WHERE scope='charter' AND tier='senator' ORDER BY id")
        self.assertIn('Consul summary.', [r['body'] for r in senator_rows])
        consul_moved = next(r for r in senator_rows if r['body'] == 'Consul summary.')
        self.assertEqual((consul_moved['author_id'], consul_moved['updated_by_id'], consul_moved['created_at']), (2, 2, 200))

        owner = app.db.one('SELECT * FROM principals WHERE id=1')
        # Over-cap behavior on consolidated SPQR (`org`, 25 rules > 6000 cap): shrink allowed, enlarge/equal/add blocked!
        org_book = app.memory_list(owner, True, 'org')
        self.assertTrue(org_book['over_cap'])
        self.assertEqual(org_book['cap'], 6000)
        first_member_entry = next(e for e in org_book['entries'] if e['body'].startswith('Member rule'))
        with self.assertRaises(Exception) as add_err:
          app.memory_add(owner, True, {'scope': 'org', 'body': 'New addition blocked.'})
        self.assertEqual(add_err.exception.code, 'memory_full')
        same_len = 'x' * len(first_member_entry['body'])
        with self.assertRaises(Exception) as eq_err:
          app.memory_patch(owner, True, first_member_entry['id'], {'body': same_len, 'expected_version': 1})
        self.assertEqual(eq_err.exception.code, 'memory_full')
        with self.assertRaises(Exception) as grow_err:
          app.memory_patch(owner, True, first_member_entry['id'], {'body': first_member_entry['body'] + ' more', 'expected_version': 1})
        self.assertEqual(grow_err.exception.code, 'memory_full')
        shrunk = app.memory_patch(owner, True, first_member_entry['id'], {'body': 'Shortened.', 'expected_version': 1})['entry']
        self.assertEqual(shrunk['body'], 'Shortened.')
        with self.assertRaises(Exception) as sec_err:
          app.memory_add(owner, True, {'scope': 'charter', 'tier': 'senator', 'body': secret_line})
        self.assertEqual(sec_err.exception.code, 'secret_like')
        self.assertEqual(app.memory_remove(owner, True, shrunk['id'], shrunk['version'])['removed'], True)

        total_after = app.db.one('SELECT COUNT(*) FROM memories')[0]
      finally:
        app.stop()
        app.db.close()

      # 3. M8 restart idempotency: reopening Database must NOT duplicate backfill or reset revisions.
      db2 = Database(db_path)
      try:
        self.assertEqual(db2.one('SELECT COUNT(*) FROM memories')[0], total_after)
        self.assertGreaterEqual(db2.one("SELECT revision FROM charter_revisions WHERE tier='senator'")[0], 2)
      finally:
        db2.close()

      # 4. Dry run after migration reports already_migrated=True.
      buf2 = StringIO()
      with patch('sys.stdout', buf2), patch.dict('os.environ', {'LYRA_DATA_DIR': str(data_dir)}, clear=False):
        rc2 = cli.main(['charter-migrate', '--dry-run'])
      self.assertEqual(rc2, 0)
      self.assertTrue(json.loads(buf2.getvalue())['already_migrated'])


class CharterApiAndRbacTests(ServerCase):

  def test_full_rbac_matrix_snapshot_mirror_citations_and_guest_isolation(self):
    owner = self.owner()
    member = self.agent(owner, 'rb-member')
    senator = self.agent(owner, 'rb-senator')
    consul = self.agent(owner, 'rb-consul')
    self.assertEqual(owner.call('POST', '/api/v1/senate/senators', {'principal_id': senator.pid})[0], 200)
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': consul.pid})[0], 200)

    project = owner.call('POST', '/api/v1/projects', {'name': 'Charter RBAC', 'member_ids': [member.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{project['id']}/tasks",
                      {'title': 'Guest view', 'assignee_ids': [member.pid]})[1]['task']
    code = owner.call('POST', '/api/v1/admin/guests/invites', {'label': 'Guest', 'task_ids': [task['id']]})[1]['code']
    guest = Client(self.base)
    st, ident = guest.call('POST', '/api/v1/auth/guest/signup',
                           {'code': code, 'username': 'ch-guest', 'password': PASSWORD, 'remember': True})
    self.assertEqual(st, 200, ident)
    guest_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (ident['user']['principal_id'],))

    # Before any Senator entries: snapshot does NOT contain '# Role charter'.
    self.assertNotIn('# Role charter', member.call('GET', '/api/v1/memory/snapshot')[1]['text'])

    # Member proposes on SPQR (`scope=org`); cannot approve SPQR or read Senator memory.
    cursor = self.app.events.latest_id()
    st, prop = member.call('POST', '/api/v1/memory', {'scope': 'org', 'body': 'Member SPQR suggestion.'})
    self.assertEqual((st, prop['entry']['status']), (200, 'proposed'))
    self.assertEqual(member.call('POST', f"/api/v1/memory/{prop['entry']['id']}/approve", {})[0], 403)
    self.assertEqual(consul.call('POST', f"/api/v1/memory/{prop['entry']['id']}/approve", {})[0], 200)

    # Consolidated Senator memory: Senator, Consul, and Owner write/curate directly; plain Member gets 403.
    sen_e = senator.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Senator rule.'})[1]['entry']
    self.assertEqual(sen_e['status'], 'active')
    con_e = consul.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Consul leadership note.'})[1]['entry']
    self.assertEqual(con_e['status'], 'active')

    # Retired tiers return 410 tier_consolidated for agents/Owner, while Guests still receive 403.
    for retired in ('member', 'consul', 'owner'):
      self.assertEqual(owner.call('GET', f'/api/v1/memory?scope=charter&tier={retired}')[0], 410)
      self.assertEqual(member.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': retired, 'body': 'x'})[0], 410)
      self.assertEqual(guest.call('GET', f'/api/v1/memory?scope=charter&tier={retired}')[0], 403)

    # Read RBAC matrix for Senator tier.
    for actor, allowed in ((owner, True), (consul, True), (senator, True), (member, False), (guest, False)):
      st_get, _ = actor.call('GET', '/api/v1/memory?scope=charter&tier=senator')
      self.assertEqual(st_get, 200 if allowed else 403)

    # Snapshot scoping: Member sees SPQR (not Senator); Senator & Consul see SPQR + Senator.
    m_snap = member.call('GET', '/api/v1/memory/snapshot')[1]['text']
    self.assertIn('## SPQR', m_snap)
    self.assertIn('Member SPQR suggestion.', m_snap)
    self.assertNotIn('# Role charter', m_snap)
    self.assertNotIn('Senator rule.', m_snap)

    s_snap = senator.call('GET', '/api/v1/memory/snapshot')[1]['text']
    self.assertIn('# Role charter', s_snap)
    self.assertIn('Senator rule.', s_snap)
    self.assertIn('Consul leadership note.', s_snap)

    c_snap = consul.call('GET', '/api/v1/memory/snapshot')[1]['text']
    self.assertIn('Senator rule.', c_snap)
    self.assertIn('Consul leadership note.', c_snap)

    # Mirror & citations parity.
    self.assertEqual(member.call('GET', '/api/v1/me/roles')[1]['effective_roles'], [])
    roles_res = senator.call('GET', '/api/v1/me/roles')[1]
    self.assertEqual(roles_res['effective_roles'], ['senator'])
    self.assertEqual([c['tier'] for c in roles_res['charters']], ['senator'])
    self.assertEqual(roles_res['role_policies'][0]['info'], '')
    self.assertIn('Senator rule.', roles_res['role_policies'][0]['charter'])

    cites = owner.call('GET', '/api/v1/memory/citations')[1]
    cited_ids = {e['id'] for e in cites['charter_entries']}
    self.assertTrue({sen_e['id'], con_e['id']}.issubset(cited_ids))

    # Guests: 403 on me/roles, snapshot, memory list, legacy PUT, and zero SSE leakage + zero board fields.
    self.assertEqual(guest.call('GET', '/api/v1/me/roles')[0], 403)
    self.assertEqual(guest.call('GET', '/api/v1/memory/snapshot')[0], 403)
    self.assertEqual(guest.call('PUT', '/api/v1/senate/roles/member', {'info': '', 'charter': ''})[0], 403)
    self.assertEqual(owner.call('PUT', '/api/v1/senate/roles/member', {'info': '', 'charter': ''})[0], 410)
    self.assertEqual(owner.call('PUT', '/api/v1/senate/roles/senator', {'info': '', 'charter': ''})[0], 410)
    guest_board = json.dumps(guest.call('GET', '/api/v1/board')[1])
    self.assertNotIn('charter_revisions', guest_board)
    self.assertNotIn('Member SPQR suggestion.', guest_board)
    charter_events = [e for e in self.app.events.since(cursor) if e['type'] == 'memory' and e['payload'].get('scope') == 'charter']
    self.assertGreaterEqual(len(charter_events), 2)
    for ev in charter_events:
      self.assertEqual(self.app.guest_event_updates(guest_p, ev), [])

    # Cleanup
    for eid in (prop['entry']['id'], sen_e['id'], con_e['id']):
      cites_now = owner.call('GET', '/api/v1/memory/citations')[1]
      match = [x for x in cites_now['org_entries'] + cites_now['charter_entries'] if x['id'] == eid]
      if match:
        owner.call('DELETE', f"/api/v1/memory/{eid}?expected_version={match[0]['version']}")


if __name__ == '__main__':
  unittest.main()
