"""Task #219. Managed skill permissions, lifecycle and an offline v42 rollback."""

import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest import mock

for directory in (Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]):
  if str(directory) not in sys.path:
    sys.path.insert(0, str(directory))

from lyra_server import backup
from lyra_server.db import Database
from lyra_server.events import ApiError
from lyra_server.web import personal_layer_audience
from schema_fixtures import as_v47
from test_billing import load_script
from test_server import Client, PASSWORD, ServerCase


FIELDS = {'slug': 'quick-guide', 'title': 'Quick guide', 'when_to_use': 'For local rehearsals',
          'body': 'First line\r\n\tIndented\rLast line'}


class SkillCase(ServerCase):
  def setUp(self):
    super().setUp()
    self.o = self.owner()
    self.a = self.agent(self.o, 'author')
    self.b = self.agent(self.o, 'other')

  def add(self, client, scope, **extra):
    return self.api(client, 'POST', 'skills', {**FIELDS, 'scope': scope, **extra})['skill']

  def act(self, client, row, action, expected=200, **extra):
    path = f"skills/{row['id']}"
    data = {'expected_version': row['version'], **extra}
    if action == 'delete':
      return self.api(client, 'DELETE', path + '?expected_version=' + str(data['expected_version']), None, expected)
    if action == 'edit':
      return self.api(client, 'PATCH', path, data, expected)
    return self.api(client, 'POST', path + '/' + action, data, expected)


class SkillProposalTests(SkillCase):
  def test_proposal_permissions_cas_revisions_and_slug_reuse(self):
    def rev(n):
      self.assertEqual(self.checkin(self.a)['skill_sync']['org']['revision'], n)

    proposal = self.add(self.a, 'org')
    self.assertEqual(proposal['status'], 'proposed')
    self.assertEqual(proposal['body'], 'First line\n\tIndented\nLast line')
    self.assertIn('reference', proposal['data_notice'])
    self.assertEqual(proposal['author']['id'], self.a.pid)
    self.assertEqual(self.api(self.b, 'GET', 'skills?scope=org')['skills'], [])
    self.api(self.b, 'GET', 'skills?scope=org&status=proposed', None, 403)
    self.api(self.b, 'GET', f"skills/{proposal['id']}", None, 403)
    self.api(self.b, 'GET', 'skills/lookup?scope=org&slug=quick-guide', None, 404)
    for action in ('approve', 'reject', 'archive', 'edit', 'delete'):
      self.act(self.b, proposal, action, 403, expected_version=99)
    self.assertEqual(self.api(self.o, 'GET', 'skills?scope=org&status=proposed')['skills'][0]['slug'], FIELDS['slug'])
    self.act(self.a, proposal, 'approve', 403)
    edited = self.act(self.a, proposal, 'edit', title='Revised')['skill']
    self.act(self.o, proposal, 'approve', 409)
    rev(0)
    self.api(self.o, 'POST', 'senate/senators', {'principal_id': self.b.pid})
    self.act(self.b, edited, 'approve', 403)
    self.api(self.o, 'POST', 'senate/consuls', {'principal_id': self.b.pid})
    active = self.act(self.b, edited, 'approve')['skill']
    rev(1)
    self.assertEqual((active['version'], active['status']), (3, 'active'))
    self.act(self.a, active, 'edit', 403, title='No')
    self.act(self.a, active, 'delete', 403)
    self.assertEqual(self.act(self.o, active, 'edit', title='Revised')['skill'], active)
    rev(1)
    self.assertEqual(self.api(self.a, 'GET', 'skills/lookup?scope=org&slug=quick-guide')['skill'], active)
    meta = self.api(self.a, 'GET', 'skills?scope=org&q=REVISED')['skills']
    self.assertEqual(len(meta), 1)
    self.assertNotIn('body', meta[0])
    self.assertEqual(self.api(self.a, 'GET', 'skills?scope=org&include_body=1')['skills'], [active])
    archived = self.act(self.b, active, 'archive')['skill']
    rev(2)
    replacement = self.add(self.a, 'org')
    self.act(self.b, archived, 'restore', 409)
    self.act(self.a, replacement, 'delete')
    self.act(self.o, self.add(self.a, 'org'), 'reject')
    rev(2)
    restored = self.act(self.b, archived, 'restore')['skill']
    self.assertEqual(restored['status'], 'active')
    self.act(self.b, restored, 'delete', 403)
    self.act(self.o, restored, 'delete')
    rev(4)
    self.assertGreater(self.add(self.b, 'org')['id'], restored['id'])


class SkillScopeTests(SkillCase):
  def test_agent_charter_and_member_rights(self):
    own = self.add(self.a, 'agent')
    path = f"skills/{own['id']}"
    self.assertEqual(self.api(self.o, 'GET', path)['skill'], own)
    self.assertEqual(self.api(self.o, 'GET', f'skills?scope=agent&agent_id={self.a.pid}')['used'], 1)
    self.api(self.a, 'GET', 'skills?scope=charter', None, 403)
    self.api(self.a, 'POST', 'skills', {**FIELDS, 'scope': 'charter'}, 403)
    for role in (None, 'senators', 'consuls'):
      if role:
        self.api(self.o, 'POST', 'senate/' + role, {'principal_id': self.b.pid})
      self.api(self.b, 'GET', path, None, 403)
      self.api(self.b, 'GET', f'skills?scope=agent&id={self.a.pid}', None, 403)
      self.api(self.b, 'POST', 'skills', {**FIELDS, 'scope': 'agent', 'agent_id': self.a.pid}, 403)
      self.act(self.b, own, 'edit', 403, body='Cannot edit')
      self.assertEqual(self.api(self.b, 'GET', 'skills')['skills'], [])
    self.act(self.o, own, 'edit', body='Owner edit')
    charter = self.add(self.b, 'charter')
    self.assertEqual((charter['tier'], charter['status']), ('senator', 'active'))
    self.api(self.a, 'GET', f"skills/{charter['id']}", None, 403)
    p = self.api(self.o, 'POST', 'projects', {'name': 'Joined', 'member_ids': [self.a.pid]})['project']['id']
    project = self.add(self.a, 'project', project_id=p)
    self.assertEqual(project['status'], 'active')
    self.assertEqual(self.api(self.b, 'GET', f'skills?scope=project&id={p}')['used'], 1)
    archived = self.act(self.a, project, 'archive')['skill']
    self.act(self.a, archived, 'restore', 403)
    self.act(self.b, archived, 'restore')
    self.api(self.o, 'PATCH', f'projects/{p}', {'member_ids': []})
    self.api(self.a, 'GET', f'skills?scope=project&project_id={p}', None, 403)
    self.act(self.a, archived, 'edit', 403, body='Lost access')
    actor = self.app.principal_for_token(self.a.token)
    self.app.revoke(self.a.pid)
    with self.assertRaises(ApiError) as stopped:
      self.app.skill_get(actor, False, own['id'])
    self.assertEqual(stopped.exception.status, 403)


class SkillGuestTests(SkillCase):
  def test_guest_routes_and_stream(self):
    pid = self.api(self.o, 'POST', 'projects', {'name': 'Guests'})['project']['id']
    record = self.add(self.o, 'project', id=pid)
    guest = Client(self.base)
    code = self.api(self.o, 'POST', 'admin/guests/invites', {'project_ids': [pid]})['code']
    self.api(guest, 'POST', 'auth/guest/signup', {'code': code, 'username': 'skill-guest', 'password': PASSWORD})
    path = f"skills/{record['id']}"
    for verb, uri in (('GET', 'skills'), ('GET', path), ('GET', 'skills/lookup?scope=org&slug=quick-guide'),
                      ('POST', 'skills'), ('PATCH', path), ('POST', path + '/archive'), ('DELETE', path)):
      self.api(guest, verb, uri, {} if verb in ('PATCH', 'POST') else None, 403)
    for kind in ('skill', 'skill_read'):
      self.assertFalse(personal_layer_audience({'type': kind}, {'kind': 'guest'}))
    self.assertNotIn('skill_sync', self.api(guest, 'GET', 'me', None, 403))


class SkillValidationTests(SkillCase):
  def test_validation_and_limits(self):
    base = {**FIELDS, 'scope': 'agent'}
    for patch in ({'slug': 'x'}, {'slug': 'UP'}, {'slug': '-x'}, {'slug': 'z'*49},
                  {'when_to_use': 'z'*141}, {'title': 'z'*81}, {'body': 'text '*2000 + 'x'}, {'body': '  '},
                  {'body': 'bad\x00text'}, {'title': 's\np'}, {'slug': 'a\tb'}, {'when_to_use': 'x\u2028y'},
                  {'title': 'bad\x85'}, {'scope': 'other'}, {'status': 'active'}, {'project_id': 1}):
      self.api(self.a, 'POST', 'skills', {**base, **patch}, 422)
    secret = 'sk' + '-' + 'a' * 24
    for field in FIELDS:
      self.assertEqual(self.api(self.a, 'POST', 'skills', {**base, field: secret}, 422)['error'], 'secret_rejected')
    for body in ('safe\n' + secret + '\nend', '-' * 5 + 'BEGIN\n PRIVATE KEY' + '-' * 5):
      self.api(self.a, 'POST', 'skills', {**base, 'body': body}, 422)
    one = self.add(self.a, 'agent', body='text '*2000)
    self.act(self.a, one, 'edit', 422, scope='org')
    self.act(self.a, one, 'edit', 422, body=secret)
    self.act(self.a, one, 'edit', 422, expected_version=True, title='Test')
    self.api(self.a, 'POST', 'skills', base, 409)
    self.act(self.a, one, 'archive')
    for i in range(25):
      self.add(self.a, 'agent', slug=f'item-{i}')
    err = self.api(self.a, 'POST', 'skills', base, 409)
    self.assertEqual((err['error'], err['used'], err['cap']), ('skill_limit_reached', 25, 25))
    self.act(self.a, dict(one, version=2), 'restore', 409)


class SkillMigrationTests(SkillCase):
  def test_v41_rehearsal_and_fsync_failure(self):
    self.api(self.o, 'POST', 'memory', {'scope': 'org', 'body': 'Leave this note alone.'})
    script = load_script('downgrade_v42')
    path = Path(self.dir) / 'rehearsal.sqlite'

    def copy():
      c = sqlite3.connect(path)
      try:
        with self.app.db.lock:
          self.app.db.conn.backup(c)
      finally:
        c.close()

    def check_v41():
      c = sqlite3.connect(path)
      try:
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone(), ('41',))
        self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
        self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(c.execute("SELECT count(*) FROM events WHERE type IN ('skill','skill_read')").fetchone()[0], 0)
        self.assertEqual(c.execute('SELECT * FROM memories').fetchall(), notes)
        self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%skill%'").fetchall())
      finally:
        c.close()
      self.assertTrue(set(script.TABLES).isdisjoint(backup.row_counts(path)))

    notes = [tuple(row) for row in self.app.db.all('SELECT * FROM memories')]
    copy()
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.with_suffix('.v45-a.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.with_suffix('.v44-a.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.with_suffix('.v43-a.json')), '--yes']), 0)
    self.assertEqual(script.main([str(path), '--export', str(path.with_suffix('.empty')), '--yes']), 0)
    check_v41()
    before = backup.row_counts(path)
    for i in range(2):
      db = Database(path)
      try:
        self.assertEqual(db._version(), 69)
        db._migrate_v42()
        self.assertEqual(db.all('PRAGMA foreign_key_check'), [])
        self.assertEqual(db.one('PRAGMA integrity_check')[0], 'ok')
        self.assertEqual([tuple(row) for row in db.all('SELECT * FROM memories')], notes)
        self.assertEqual({tuple(r) for r in db.all('SELECT * FROM skill_revisions')},
                         {('org', 0), ('charter:senator', 0)})
        self.assertEqual({k: v for k, v in backup.row_counts(path).items() if k in before}, before)
      finally:
        db.close()
    self.add(self.o, 'org')
    self.api(self.a, 'POST', 'memory/read', {'scope': 'org', 'revision': 1, 'skill_revision': 1})
    copy()
    out = path.with_suffix('.skills.json')
    args = [str(path), '--export', str(out)]
    as_v47(path)
    self.assertEqual(load_script('downgrade_v47').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v46').main([str(path), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v45').main(
      [str(path), '--export', str(path.with_suffix('.v45-b.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v44').main(
      [str(path), '--export', str(path.with_suffix('.v44-b.json')), '--yes']), 0)
    self.assertEqual(load_script('downgrade_v43').main(
      [str(path), '--export', str(path.with_suffix('.v43-b.json')), '--yes']), 0)
    counts = backup.row_counts(path)
    self.assertEqual([counts[t] for t in script.TABLES], [1, 2, 1])
    self.assertEqual(script.main(args), 0)
    self.assertFalse(out.exists())
    args.append('--yes')
    with mock.patch.object(script.os, 'fsync', side_effect=OSError('disk full')), self.assertRaises(OSError):
      script.main(args)
    self.assertEqual(script.main(args), 2)
    self.assertEqual(backup.row_counts(path), counts)
    out.unlink()
    self.assertEqual(script.main(args), 0)
    tables = json.loads(out.read_text('utf-8'))['tables']
    for table in script.TABLES:
      self.assertEqual(len(tables[table]), counts[table])
    self.assertEqual({r['type'] for r in tables['events']}, {'skill', 'skill_read'})
    if os.name != 'nt':
      self.assertEqual(out.stat().st_mode & 0o777, 0o600)
    check_v41()
    counts['events'] -= len(tables['events'])
    self.assertEqual(backup.row_counts(path), {k: v for k, v in counts.items() if k not in script.TABLES})


class SkillCatalogTests(SkillCase):
  def test_count_caps_catalog_truncation_and_single_line_metadata(self):
    a, o = self.a, self.o
    actor = self.app.principal_for_token(a.token)
    owner = self.app.owner_principal()
    pid = self.api(o, 'POST', 'projects', {'name': 'Catalog', 'member_ids': [a.pid]})['project']['id']
    self.api(o, 'POST', 'senate/senators', {'principal_id': a.pid})
    proposal = self.add(a, 'org', slug='pending')
    for book, cap in (({'scope': 'org'}, 30), ({'scope': 'project', 'id': pid}, 25),
                      ({'scope': 'charter', 'tier': 'senator'}, 25)):
      for i in range(cap):
        data = {**FIELDS, **book, 'slug': f'guide-{i}', 'when_to_use': 'Routine review' * 10}
        self.app.skill_add(owner, True, data)
      with self.assertRaises(ApiError) as full:
        self.app.skill_add(owner, True, {**data, 'slug': 'over-limit'})
      self.assertEqual(full.exception.code, 'skill_limit_reached')
    self.assertEqual(self.act(o, proposal, 'approve', 409)['error'], 'skill_limit_reached')
    delta = self.app.memory_delta(actor, {})
    text = delta['text'].split('# Skills (', 1)[1]
    self.assertLessEqual(len('# Skills (' + text), 3200)
    self.assertLessEqual(len(text.splitlines()), 41)
    self.assertIn('guide-24 [senator]', text.splitlines()[1])
    self.assertTrue(text.endswith('more: list_skills\n'))
    self.assertEqual(len(delta['known_skills']), 80)
    self.assertEqual(len(delta['skills_changed']), 80)
    self.assertEqual(len(self.app.skill_list(actor, False, {})['skills']), 80)
    self.assertNotIn('First line', json.dumps(delta))


class SkillCleanupTests(SkillCase):
  def test_scope_cleanup_and_db_constraints(self):
    owner = self.app.owner_principal()
    with self.app.db.tx() as c:
      c.execute("INSERT INTO projects(id,slug,name,created_at,updated_at) VALUES (901,'fresh','Fresh',0,0)")
      c.execute("INSERT INTO principals(id,kind,display_name,status,created_at) VALUES (902,'agent','Fresh','admitted',0)")
    for scope, sid in (('project', 901), ('agent', 902)):
      self.app.skill_add(owner, True, {**FIELDS, 'scope': scope, 'id': sid})
    with self.app.db.tx() as c:
      c.execute("INSERT INTO skill_reads SELECT ?,bucket,revision,0 FROM skill_revisions WHERE bucket IN ('p:901','a:902')",
                (self.a.pid,))
      self.assertEqual(c.execute('SELECT COUNT(*) FROM skill_reads').fetchone()[0], 2)
      for assignment in ("status='proposed'", "scope='charter',scope_id=NULL,tier=NULL", "scope='org'", "slug='!'"):
        with self.assertRaises(sqlite3.IntegrityError):
          c.execute(f"UPDATE skills SET {assignment} WHERE scope='agent'")
      c.execute('DELETE FROM projects WHERE id=901')
      c.execute('DELETE FROM principals WHERE id=902')
      self.assertEqual(c.execute('SELECT COUNT(*) FROM skills').fetchone()[0], 0)
      self.assertEqual(c.execute('SELECT COUNT(*) FROM skill_reads').fetchone()[0], 0)
      self.assertEqual(c.execute('SELECT COUNT(*) FROM skill_revisions').fetchone()[0], 2)
      self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
