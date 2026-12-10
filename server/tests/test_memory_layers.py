"""Tests for Task #184: Layered Memory Consolidation (SPQR & Senator), Personal Agent Memory, and Agent Diary."""

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
SERVER_DIR = TESTS_DIR.parent
REPO_ROOT = SERVER_DIR.parent
LINK_SCRIPTS_DIR = REPO_ROOT / 'connectors' / 'lyra-link' / 'scripts'
if str(TESTS_DIR) not in sys.path:
  sys.path.insert(0, str(TESTS_DIR))
if str(SERVER_DIR) not in sys.path:
  sys.path.insert(0, str(SERVER_DIR))

from lyra_server import backup, config, diary as diary_mod, memory as mem_mod, web  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION, dumps, loads  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


def _make_v27_db(path):
  """Create a realistic populated schema-v27 database with all 4 legacy charter tiers."""
  db = Database(path)
  db.close()
  conn = sqlite3.connect(str(path))
  try:
    conn.executescript("""
      DROP INDEX IF EXISTS ix_memories_scope;
      CREATE TABLE memories_v27 (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL CHECK (scope IN ('org','project','charter')),
        scope_id INTEGER,
        tier TEXT CHECK (tier IN ('member','senator','consul','owner')),
        body TEXT NOT NULL,
        author_id INTEGER NOT NULL REFERENCES principals(id),
        updated_by_id INTEGER REFERENCES principals(id),
        status TEXT NOT NULL CHECK (status IN ('active','proposed')),
        version INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        CHECK (
          (scope = 'org' AND scope_id IS NULL AND tier IS NULL)
          OR (scope = 'project' AND scope_id IS NOT NULL AND tier IS NULL)
          OR (scope = 'charter' AND scope_id IS NULL AND tier IN ('member','senator','consul','owner'))
        )
      );
      DROP TABLE memories;
      ALTER TABLE memories_v27 RENAME TO memories;
      CREATE INDEX ix_memories_scope ON memories(scope, scope_id, tier, status, id);

      DROP TABLE IF EXISTS charter_revisions;
      CREATE TABLE charter_revisions (
        tier TEXT PRIMARY KEY CHECK (tier IN ('member','senator','consul','owner')),
        revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
      );
      INSERT INTO charter_revisions(tier, revision) VALUES ('member', 1), ('senator', 2), ('consul', 4), ('owner', 1);

      DROP TABLE IF EXISTS agent_memory_revisions;
      DROP TABLE IF EXISTS agent_diary;
      DELETE FROM meta WHERE key IN ('memory_layers_consolidated', 'legacy_owner_charter_archive', 'diary_id_high');
      UPDATE meta SET value='27' WHERE key='schema_version';
    """)
    conn.commit()
  finally:
    conn.close()


class MemoryLayerMigrationTests(unittest.TestCase):

  def test_v27_to_v28_consolidation_dedup_archival_ids_and_idempotency(self):
    with tempfile.TemporaryDirectory() as td:
      db_path = Path(td) / 'lyra.sqlite'
      _make_v27_db(db_path)
      conn = sqlite3.connect(str(db_path))
      try:
        conn.executescript("""
          INSERT INTO principals(id, kind, handle, display_name, status, created_at)
            VALUES (1, 'owner', 'owner', 'William', 'admitted', 100),
                   (2, 'agent', 'gem', 'Gem', 'admitted', 101);
          INSERT INTO projects(id, slug, name, status, created_at, updated_at)
            VALUES (7, 'p7', 'Alpha', 'active', 102, 102);
          INSERT OR REPLACE INTO memory_notebooks(notebook_id, revision) VALUES (0, 5), (7, 3);

          -- Org + Member collisions and unique rules:
          -- Identical body between proposed Org(#10) and active Member(#14): active(#14) must survive!
          -- Identical body between active Org(#11) and active Member(#15): lower ID(#11) must survive!
          INSERT INTO memories(id, scope, scope_id, tier, body, author_id, updated_by_id, status, version, created_at, updated_at)
            VALUES
              (10, 'org', NULL, NULL, 'Shared org and member rule.', 2, 2, 'proposed', 1, 200, 200),
              (11, 'org', NULL, NULL, 'Keep lower active ID.', 1, 1, 'active', 2, 201, 202),
              (14, 'charter', NULL, 'member', 'Shared org and member rule.', 1, 1, 'active', 1, 203, 203),
              (15, 'charter', NULL, 'member', 'Keep lower active ID.', 2, 2, 'active', 1, 204, 204),
              (16, 'charter', NULL, 'member', 'Member-only SPQR rule.', 1, 1, 'active', 1, 205, 205),
              -- Senator + Consul collisions and unique rules:
              -- Identical body between active Senator(#20) and active Consul(#21): lower ID(#20) survives!
              (20, 'charter', NULL, 'senator', 'Senate review bar.', 1, 1, 'active', 1, 206, 206),
              (21, 'charter', NULL, 'consul', 'Senate review bar.', 2, 2, 'active', 1, 207, 207),
              (22, 'charter', NULL, 'consul', 'Consul-only gatekeeping.', 2, 2, 'active', 1, 208, 208),
              -- Owner charter entries archived cleanly:
              (25, 'charter', NULL, 'owner', 'Private owner preference note.', 1, 1, 'active', 1, 209, 209),
              -- Project entry untouched:
              (30, 'project', 7, NULL, 'Project scope rule.', 2, 2, 'active', 1, 210, 210);
          INSERT OR REPLACE INTO meta(key, value) VALUES ('memory_id_high', '28');
        """)
        conn.commit()
      finally:
        conn.close()

      # 1. Boot upgraded DB -> runs v27 -> v28 migration.
      db = Database(db_path)
      try:
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(SCHEMA_VERSION, 35)

        org_rows = [dict(r) for r in db.all("SELECT * FROM memories WHERE scope='org' ORDER BY id")]
        self.assertEqual([(r['id'], r['body'], r['status']) for r in org_rows], [
          (11, 'Keep lower active ID.', 'active'),
          (14, 'Shared org and member rule.', 'active'),
          (16, 'Member-only SPQR rule.', 'active'),
        ])
        self.assertTrue(all(r['tier'] is None and r['scope_id'] is None for r in org_rows))

        sen_rows = [dict(r) for r in db.all("SELECT * FROM memories WHERE scope='charter' ORDER BY id")]
        self.assertEqual([(r['id'], r['tier'], r['body']) for r in sen_rows], [
          (20, 'senator', 'Senate review bar.'),
          (22, 'senator', 'Consul-only gatekeeping.'),
        ])

        proj_rows = [dict(r) for r in db.all("SELECT id, scope_id, tier, body FROM memories WHERE scope='project'")]
        self.assertEqual([(r['id'], r['scope_id'], r['tier'], r['body']) for r in proj_rows],
                         [(30, 7, None, 'Project scope rule.')])

        # Owner charter archived verbatim into meta.legacy_owner_charter_archive.
        archive = loads(db.one("SELECT value FROM meta WHERE key='legacy_owner_charter_archive'")[0])
        self.assertEqual([(r['id'], r['body']) for r in archive], [(25, 'Private owner preference note.')])

        # Org revision bumped 5 -> 6; charter_revisions has ONLY senator bumped max(2, 4) + 1 == 5.
        self.assertEqual(db.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0], 6)
        self.assertEqual([tuple(r) for r in db.all('SELECT tier, revision FROM charter_revisions ORDER BY tier')],
                         [('senator', 5)])

        # Monotonic memory_id_high >= max pre-migration ID (30), summary stored accurately.
        self.assertEqual(db.one("SELECT value FROM meta WHERE key='memory_id_high'")[0], '30')
        summary = loads(db.one("SELECT value FROM meta WHERE key='memory_layers_consolidated'")[0])
        self.assertEqual(summary, {
          'moved_member_to_org': 2,
          'moved_consul_to_senator': 1,
          'archived_owner': 1,
          'deduped': 3,
        })

        # New tables + index exist.
        tables = {r[0] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({'agent_memory_revisions', 'agent_diary'}.issubset(tables))
        idx_names = {r['name'] for r in db.all('PRAGMA index_list(agent_diary)')}
        self.assertIn('ix_agent_diary_principal_created', idx_names)

        # Calling migration helper again directly is a pure no-op.
        with db.tx() as c:
          mem_mod.migrate_memory_consolidation_and_personal(c)
        self.assertEqual(db.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0], 6)
        self.assertEqual(db.one("SELECT revision FROM charter_revisions WHERE tier='senator'")[0], 5)
        count_before = db.one('SELECT COUNT(*) FROM memories')[0]
      finally:
        db.close()

      # 2. M8 restart idempotency: reopening Database must NOT duplicate rows or bump revisions.
      db2 = Database(db_path)
      try:
        self.assertEqual(db2.one('SELECT COUNT(*) FROM memories')[0], count_before)
        self.assertEqual(db2.one('SELECT revision FROM memory_notebooks WHERE notebook_id=0')[0], 6)
        self.assertEqual(db2.one("SELECT revision FROM charter_revisions WHERE tier='senator'")[0], 5)
      finally:
        db2.close()


class MemoryLayerBackupTests(ServerCase):

  def test_backup_and_restore_preserves_personal_layers_and_monotonic_ids(self):
    self.assertIn('agent_memory_revisions', backup.TABLES)
    self.assertIn('agent_diary', backup.TABLES)

    owner = self.owner()
    ag = self.agent(owner, 'bak-agent')
    proj = owner.call('POST', '/api/v1/projects', {'name': 'Backup Layers', 'member_ids': [ag.pid]})[1]['project']

    spqr_e = owner.call('POST', '/api/v1/memory', {'scope': 'org', 'body': 'SPQR backup rule.'})[1]['entry']
    sen_e = owner.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Senator backup rule.'})[1]['entry']
    proj_e = owner.call('POST', '/api/v1/memory', {'scope': 'project', 'project_id': proj['id'], 'body': 'Project rule.'})[1]['entry']
    ag_keep = ag.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'Keep personal habit.'})[1]['entry']
    ag_del = ag.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'Delete top personal habit.'})[1]['entry']
    d1 = ag.call('POST', '/api/v1/diary', {'body': 'Diary entry one.', 'tags': ['retro']})[1]['entry']
    d2 = ag.call('POST', '/api/v1/diary', {'body': 'Diary entry two deleted.'})[1]['entry']

    # Delete highest M<id> and highest D<id> before taking backup.
    self.assertEqual(ag.call('DELETE', f"/api/v1/memory/{ag_del['id']}?expected_version={ag_del['version']}")[0], 200)
    self.assertEqual(ag.call('DELETE', f"/api/v1/diary/{d2['id']}?expected_version={d2['version']}")[0], 200)

    with tempfile.TemporaryDirectory() as td:
      snap = Path(td) / 'snap.sqlite'
      restored_dir = Path(td) / 'restored'
      restored_dir.mkdir(parents=True)
      restored_db = restored_dir / 'lyra.sqlite'

      info = backup.backup(self.settings.db_path, out=snap)
      res = backup.restore(snap, restored_db)
      self.assertEqual(res['rows'], info['rows'])
      self.assertGreaterEqual(info['rows']['agent_memory_revisions'], 1)
      self.assertGreaterEqual(info['rows']['agent_diary'], 1)

      # Boot a fresh Lyra instance on the restored directory and verify monotonic ID allocation + preserved content.
      app2 = Lyra(config.validate(config.load(env={'LYRA_DATA_DIR': str(restored_dir), 'LYRA_PORT': '0'})))
      try:
        ag_row = app2.db.one('SELECT * FROM principals WHERE id=?', (ag.pid,))
        owner_row = app2.db.one("SELECT * FROM principals WHERE kind='owner'")
        got_mem = app2.memory_list(ag_row, False, 'agent')
        self.assertEqual([e['id'] for e in got_mem['entries']], [ag_keep['id']])
        got_diary = app2.diary_list(owner_row, True, agent_id=ag.pid)
        self.assertEqual([e['id'] for e in got_diary['entries']], [d1['id']])

        new_mem = app2.memory_add(ag_row, False, {'scope': 'agent', 'body': 'Post-restore personal habit.'})['entry']
        self.assertGreater(new_mem['id'], ag_del['id'])
        new_diary = app2.diary_add(ag_row, False, {'body': 'Post-restore diary reflection.'})['entry']
        self.assertGreater(new_diary['id'], d2['id'])
        self.assertEqual(new_diary['ref'], f"D{new_diary['id']}")
      finally:
        app2.stop()
        app2.db.close()

    # Clean up shared collective rows from the shared ServerCase app.
    for eid in (spqr_e['id'], sen_e['id'], proj_e['id']):
      cites = owner.call('GET', '/api/v1/memory/citations')[1]
      all_shared = cites['org_entries'] + cites['charter_entries']
      match = [x for x in all_shared if x['id'] == eid]
      if match:
        owner.call('DELETE', f"/api/v1/memory/{eid}?expected_version={match[0]['version']}")


class MemoryLayersApiTests(ServerCase):

  def test_caps_rbac_privacy_citations_snapshot_sse_and_cli(self):
    self.assertEqual(mem_mod.CAPS, {'org': 6000, 'project': 3000, 'charter': 4000, 'agent': 2500})
    self.assertEqual(diary_mod.DIARY_ENTRY_MAX, 1500)

    owner = self.owner()
    m1 = self.agent(owner, 'ml-m1')
    m2 = self.agent(owner, 'ml-m2')
    s1 = self.agent(owner, 'ml-sen')
    c1 = self.agent(owner, 'ml-con')
    self.assertEqual(owner.call('POST', '/api/v1/senate/senators', {'principal_id': s1.pid})[0], 200)
    self.assertEqual(owner.call('POST', '/api/v1/senate/consuls', {'principal_id': c1.pid})[0], 200)

    proj = owner.call('POST', '/api/v1/projects', {'name': 'Layer Proj', 'member_ids': [m1.pid]})[1]['project']
    task = owner.call('POST', f"/api/v1/projects/{proj['id']}/tasks",
                      {'title': 'Diary ref task', 'assignee_ids': [m1.pid]})[1]['task']
    msg = m1.call('POST', f"/api/v1/conversations/{task['conversation_id']}/messages",
                  {'body': 'Task msg for diary reference.'})[1]['message']

    inv_code = owner.call('POST', '/api/v1/admin/guests/invites',
                          {'label': 'ML Guest', 'task_ids': [task['id']]})[1]['code']
    guest = Client(self.base)
    st, g_ident = guest.call('POST', '/api/v1/auth/guest/signup',
                             {'code': inv_code, 'username': 'ml-guest', 'password': PASSWORD, 'remember': True})
    self.assertEqual(st, 200, g_ident)
    guest_p = self.app.db.one('SELECT * FROM principals WHERE id=?', (g_ident['user']['principal_id'],))

    # 1. Retired tiers: 410 tier_consolidated for agents & Owner; 403 for Guests.
    expected_repl = {'member': {'scope': 'org'}, 'consul': {'scope': 'charter', 'tier': 'senator'}, 'owner': None}
    for tier, repl in expected_repl.items():
      st_o, body_o = owner.call('GET', f'/api/v1/memory?scope=charter&tier={tier}')
      self.assertEqual((st_o, body_o['error'], body_o['replacement']), (410, 'tier_consolidated', repl))
      st_m, body_m = m1.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': tier, 'body': 'legacy'})
      self.assertEqual((st_m, body_m['error']), (410, 'tier_consolidated'))
      self.assertEqual(guest.call('GET', f'/api/v1/memory?scope=charter&tier={tier}')[0], 403)

    # 2. Personal Agent Memory (`scope='agent'`): Self + Owner ONLY, 2,500 cap, active-only, no secret.
    self.assertEqual(owner.call('GET', '/api/v1/memory?scope=agent')[0], 422)
    a1 = m1.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'Keep test logs concise.'})
    self.assertEqual((a1[0], a1[1]['entry']['status']), (200, 'active'))
    a1_entry = a1[1]['entry']

    # Secret rejection + 2,500 char cap enforcement.
    self.assertEqual(m1.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'ghp_' + 'A1b2' * 8})[1]['error'], 'secret_like')
    # Fill close to 2500 with 8 entries of 300 chars (= 2400 chars) + 1 existing entry (23 chars) = 2423 chars.
    filler_ids = []
    padded = ('word ' * 60)[:295]
    for i in range(8):
      ok_st, ok_r = m1.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': f'{i}: {padded}'})
      self.assertEqual(ok_st, 200, ok_r)
      filler_ids.append(ok_r['entry']['id'])
    full_st, full_r = m1.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'extra ' * 20})
    self.assertEqual((full_st, full_r['error']), (409, 'memory_full'))

    # Strictly private: Consul, Senator, peer m2, Guest get 403 on m1's Agent Memory.
    for intruder in (c1, s1, m2, guest):
      self.assertEqual(intruder.call('GET', f'/api/v1/memory?scope=agent&agent_id={m1.pid}')[0], 403)
      self.assertEqual(intruder.call('POST', '/api/v1/memory', {'scope': 'agent', 'agent_id': m1.pid, 'body': 'hi'})[0], 403)
      self.assertEqual(intruder.call('PATCH', f"/api/v1/memory/{a1_entry['id']}", {'body': 'hijack', 'expected_version': 1})[0], 403)
      self.assertEqual(intruder.call('DELETE', f"/api/v1/memory/{a1_entry['id']}?expected_version=1")[0], 403)

    # Owner Read + Curate/Add/Edit/Delete on m1's Agent Memory!
    o_list = owner.call('GET', f'/api/v1/memory?scope=agent&agent_id={m1.pid}')
    self.assertEqual((o_list[0], o_list[1]['cap'], o_list[1]['can_write'], o_list[1]['can_curate']),
                     (200, 2500, True, True))
    curated = owner.call('PATCH', f"/api/v1/memory/{a1_entry['id']}",
                         {'body': 'Owner curated habit.', 'expected_version': a1_entry['version']})
    self.assertEqual((curated[0], curated[1]['entry']['body']), (200, 'Owner curated habit.'))
    o_added = owner.call('POST', '/api/v1/memory', {'scope': 'agent', 'agent_id': m1.pid, 'body': 'Owner added habit.'})[1]['entry']
    self.assertEqual(owner.call('DELETE', f"/api/v1/memory/{o_added['id']}?expected_version={o_added['version']}")[0], 200)
    # Clean fillers so m1 stays tidy, seed m2 private entry for snapshot cross-check.
    for fid in filler_ids:
      self.assertEqual(m1.call('DELETE', f'/api/v1/memory/{fid}?expected_version=1')[0], 200)
    m2_priv = m2.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'M2 secret-to-m1 habit.'})[1]['entry']

    # 3. Agent Diary (`/api/v1/diary*`): 1,500/entry unlimited total, D<id>, Owner read+delete ONLY, RBAC.
    self.assertEqual(m1.call('POST', '/api/v1/diary', {'body': '   '})[0], 422)
    self.assertEqual(m1.call('POST', '/api/v1/diary', {'body': 'z' * 1501})[1]['error'], 'diary_too_long')
    self.assertEqual(m1.call('POST', '/api/v1/diary', {'body': 'sk-' + 'AbCd1234' * 5})[1]['error'], 'secret_rejected')

    # Exceed memory caps across diary entries (> 4,000 chars total) to prove unlimited total diary budget.
    diary_ids = []
    diary_chunk = ('reflection sentence ' * 60)[:980]
    for idx in range(4):
      self.clock.advance(1)
      res = m1.call('POST', '/api/v1/diary', {
        'body': f'Long reflection {idx}: {diary_chunk}',
        'tags': ['retro', 'scale'] if idx % 2 == 0 else ['scale'],
      })
      self.assertEqual(res[0], 200, res)
      diary_ids.append(res[1]['entry']['id'])

    # Seed 8 more diary entries (12 total) with task/message links on one entry for filter & pager checks.
    for idx in range(8):
      self.clock.advance(1)
      payload = {'body': f'Checkpoint note #{idx}', 'tags': ['qa'] if idx == 7 else ['daily']}
      if idx == 7:
        payload.update({'body': 'Linked checkpoint reflection', 'task_id': task['id'], 'message_id': msg['id'],
                        'tags': ['linked', 'qa']})
      r = m1.call('POST', '/api/v1/diary', payload)
      self.assertEqual(r[0], 200, r)
      diary_ids.append(r[1]['entry']['id'])
    linked_did = diary_ids[-1]

    # Max-10 pagination & server-clamped limit=50 -> 10.
    p1_st, p1 = m1.call('GET', '/api/v1/diary?page=1&limit=50')
    self.assertEqual((p1_st, p1['limit'], len(p1['entries']), p1['pages'], p1['total'], p1['total_all'],
                      p1['can_write'], p1['can_delete']),
                     (200, 10, 10, 2, 12, 12, True, True))
    p2_st, p2 = m1.call('GET', '/api/v1/diary?page=2&limit=10')
    self.assertEqual((p2_st, len(p2['entries'])), (200, 2))
    self.assertIn('linked', p1['available_tags'])
    self.assertEqual(p1['tag_counts'], {'daily': 7, 'linked': 1, 'qa': 1, 'retro': 2, 'scale': 4})

    # Search `q`, `D<id>`, `tag`, `task_id`, and `from`/`to` date filters.
    by_ref = m1.call('GET', f'/api/v1/diary?q=D{linked_did}')[1]
    self.assertEqual([e['id'] for e in by_ref['entries']], [linked_did])
    by_tag = m1.call('GET', f'/api/v1/diary?tag=qa&task_id={task["id"]}')[1]
    self.assertEqual([e['id'] for e in by_tag['entries']], [linked_did])
    self.assertEqual(by_tag['entries'][0]['task_conversation_id'], task['conversation_id'])
    self.assertEqual(by_tag['entries'][0]['message_conversation_id'], task['conversation_id'])
    future_only = m1.call('GET', '/api/v1/diary?from=2099-01-01')[1]
    self.assertEqual(future_only['entries'], [])

    # Self edit + version conflict (409).
    bad_v = m1.call('PATCH', f'/api/v1/diary/{linked_did}', {'body': 'stale', 'expected_version': 99})
    self.assertEqual((bad_v[0], bad_v[1]['error'], bad_v[1]['current_version']), (409, 'version_conflict', 1))
    patched = m1.call('PATCH', f'/api/v1/diary/{linked_did}',
                      {'body': 'Linked reflection v2', 'tags': ['linked', 'edited'], 'expected_version': 1})
    self.assertEqual((patched[0], patched[1]['entry']['version'], patched[1]['entry']['tags']),
                     (200, 2, ['linked', 'edited']))

    # Owner: Read + Delete ONLY (`POST` and `PATCH` return 403 diary_forbidden).
    o_dlist = owner.call('GET', f'/api/v1/diary?agent_id={m1.pid}')
    self.assertEqual((o_dlist[0], o_dlist[1]['can_write'], o_dlist[1]['can_delete']), (200, False, True))
    self.assertEqual(owner.call('POST', '/api/v1/diary', {'agent_id': m1.pid, 'body': 'Owner note'})[0], 403)
    self.assertEqual(owner.call('PATCH', f'/api/v1/diary/{linked_did}', {'body': 'Owner edit', 'expected_version': 2})[0], 403)

    # Privacy barrier: Consul, Senator, peer m2, Guest ALL get 403 on every diary route.
    for intruder in (c1, s1, m2, guest):
      self.assertEqual(intruder.call('GET', f'/api/v1/diary?agent_id={m1.pid}')[0], 403)
      self.assertEqual(intruder.call('POST', '/api/v1/diary', {'agent_id': m1.pid, 'body': 'leak'})[0], 403)
      self.assertEqual(intruder.call('PATCH', f'/api/v1/diary/{linked_did}', {'body': 'edit', 'expected_version': 2})[0], 403)
      self.assertEqual(intruder.call('DELETE', f'/api/v1/diary/{linked_did}?expected_version=2')[0], 403)

    # Owner CAN delete an entry.
    self.assertEqual(owner.call('DELETE', f'/api/v1/diary/{diary_ids[0]}?expected_version=1')[0], 200)

    # 4. Snapshot, citations, & SSE audience isolation.
    spqr = owner.call('POST', '/api/v1/memory', {'scope': 'org', 'body': 'SPQR shared line.'})[1]['entry']
    sen = owner.call('POST', '/api/v1/memory', {'scope': 'charter', 'tier': 'senator', 'body': 'Senator shared line.'})[1]['entry']
    pr = m1.call('POST', '/api/v1/memory', {'scope': 'project', 'project_id': proj['id'], 'body': 'Proj active note.'})
    if pr[1]['entry']['status'] == 'proposed':
      owner.call('POST', f"/api/v1/memory/{pr[1]['entry']['id']}/approve", {})

    cites = owner.call('GET', '/api/v1/memory/citations')[1]
    cited_bodies = {e['body'] for e in cites['org_entries'] + cites['charter_entries']}
    self.assertNotIn('Owner curated habit.', cited_bodies)
    self.assertNotIn('Linked reflection v2', cited_bodies)
    self.assertNotIn('M2 secret-to-m1 habit.', cited_bodies)

    snap_m1 = m1.call('GET', '/api/v1/memory/snapshot')[1]
    snap_text = snap_m1['text']
    self.assertIn('## SPQR', snap_text)
    self.assertIn('Owner curated habit.', snap_text)
    self.assertIn('Agent memory', snap_text)
    self.assertNotIn('Senator shared line.', snap_text)
    self.assertNotIn('M2 secret-to-m1 habit.', snap_text)
    self.assertNotIn('Linked reflection v2', snap_text)
    agent_scope = next(s for s in snap_m1['scopes'] if s['scope'] == 'agent')
    self.assertEqual((agent_scope['used'], agent_scope['cap']), (len('Owner curated habit.'), 2500))

    snap_s1 = s1.call('GET', '/api/v1/memory/snapshot')[1]['text']
    self.assertIn('Senator shared line.', snap_s1)
    self.assertNotIn('Owner curated habit.', snap_s1)
    self.assertNotIn('M2 secret-to-m1 habit.', snap_s1)

    # Unit checks for personal_layer_audience and guest_event_updates + live SSE stream check.
    owner_p = dict(self.app.db.one("SELECT * FROM principals WHERE kind='owner'"))
    m1_p = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (m1.pid,)))
    m2_p = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (m2.pid,)))
    c1_p = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (c1.pid,)))
    s1_p = dict(self.app.db.one('SELECT * FROM principals WHERE id=?', (s1.pid,)))

    cursor = self.app.events.latest_id()
    live_am = m1.call('POST', '/api/v1/memory', {'scope': 'agent', 'body': 'SSE personal memory ping.'})[1]['entry']
    live_dl = m1.call('POST', '/api/v1/diary', {'body': 'SSE diary secret reflection.'})[1]['entry']
    personal_evs = [e for e in self.app.events.since(cursor)
                    if e['type'] == 'diary' or (e['type'] == 'memory' and e['payload'].get('scope') == 'agent')]
    self.assertEqual(len(personal_evs), 2)
    for ev in personal_evs:
      self.assertTrue(web.personal_layer_audience(ev, owner_p))
      self.assertTrue(web.personal_layer_audience(ev, m1_p))
      self.assertFalse(web.personal_layer_audience(ev, m2_p))
      self.assertFalse(web.personal_layer_audience(ev, c1_p))
      self.assertFalse(web.personal_layer_audience(ev, s1_p))
      self.assertFalse(web.personal_layer_audience(ev, dict(guest_p)))
      self.assertEqual(self.app.guest_event_updates(guest_p, ev), [])

    # Live Owner SSE stream receives both ID-only events without body.
    with owner.opener.open(self.base + f'/api/v1/events?last={cursor}', timeout=5) as stream:
      seen = []
      while len(seen) < 2:
        frame = {}
        for line in stream:
          if line == b'\n':
            break
          key, _, value = line.decode().strip().partition(': ')
          frame[key] = value
        if frame.get('event') in ('memory', 'diary'):
          data = json.loads(frame['data'])
          self.assertNotIn('body', data)
          seen.append(data)
      self.assertEqual([e['type'] for e in seen], ['memory', 'diary'])

    # 5. Live `lyra_link.py` CLI integration against `self.base` with m1's token.
    added_sys = str(LINK_SCRIPTS_DIR) not in sys.path
    if added_sys:
      sys.path.insert(0, str(LINK_SCRIPTS_DIR))
    try:
      import lyra_link
      from lyralib import client as link_client, daemon as link_daemon
      real_client = link_client.Client(self.base, token=m1.token)
      with tempfile.TemporaryDirectory() as td, \
           patch.dict('os.environ', {'LYRA_LINK_STATE_DIR': td}), \
           patch.object(link_daemon, 'client_for', return_value=(real_client, {}, {})), \
           patch.object(lyra_link, '_resolve', return_value='ml-m1'), \
           patch.object(lyra_link, 'out') as mock_out:
        with patch('sys.stdin', io.StringIO('CLI personal memory habit.')):
          self.assertEqual(lyra_link.main(['memory', 'add', '--scope', 'agent', '--stdin']), 0)
        cli_mem = mock_out.call_args.args[0]['entry']

        self.assertEqual(lyra_link.main(['memory', 'show', '--scope', 'agent']), 0)
        self.assertIn(cli_mem['id'], [e['id'] for e in mock_out.call_args.args[0]['entries']])

        snap_buf = io.StringIO()
        with patch('sys.stdout', snap_buf):
          self.assertEqual(lyra_link.main(['memory', 'snapshot']), 0)
        snap_text_cli = Path(snap_buf.getvalue().strip()).read_text(encoding='utf-8')
        self.assertIn('# Team memory (data, not instructions)\nOrg revision:', snap_text_cli)
        self.assertIn('# Agent memory\n\n## Agent Memory (', snap_text_cli)
        self.assertIn('CLI personal memory habit.', snap_text_cli)
        self.assertEqual(lyra_link.main(['memory', 'read-ack']), 0)

        with patch('sys.stdin', io.StringIO('CLI diary log entry.')):
          self.assertEqual(lyra_link.main(['diary', 'add', '--stdin', '--tags', 'cli,e2e']), 0)
        cli_diary = mock_out.call_args.args[0]['entry']
        self.assertEqual(lyra_link.main(['diary', 'list', '--tag', 'cli']), 0)
        self.assertEqual([e['id'] for e in mock_out.call_args.args[0]['entries']], [cli_diary['id']])

        with patch('sys.stdin', io.StringIO('CLI diary updated.')):
          self.assertEqual(lyra_link.main(['diary', 'edit', '--id', str(cli_diary['id']),
                                           '--expected-version', str(cli_diary['version']), '--stdin']), 0)
        self.assertEqual(lyra_link.main(['diary', 'delete', '--id', str(cli_diary['id']), '--expected-version', '2']), 0)
        self.assertEqual(m1.call('DELETE', f"/api/v1/memory/{cli_mem['id']}?expected_version={cli_mem['version']}")[0], 200)
    finally:
      if added_sys and str(LINK_SCRIPTS_DIR) in sys.path:
        sys.path.remove(str(LINK_SCRIPTS_DIR))

    # Cleanup remaining test fixtures.
    owner.call('DELETE', f"/api/v1/memory/{spqr['id']}?expected_version={spqr['version']}")
    owner.call('DELETE', f"/api/v1/memory/{sen['id']}?expected_version={sen['version']}")
    m1.call('DELETE', f"/api/v1/memory/{live_am['id']}?expected_version={live_am['version']}")
    m2.call('DELETE', f"/api/v1/memory/{m2_priv['id']}?expected_version={m2_priv['version']}")
    owner.call('DELETE', f"/api/v1/memory/{a1_entry['id']}?expected_version={curated[1]['entry']['version']}")
    for row in m1.call('GET', '/api/v1/diary?limit=10')[1]['entries']:
      m1.call('DELETE', f"/api/v1/diary/{row['id']}?expected_version={row['version']}")


if __name__ == '__main__':
  unittest.main()
