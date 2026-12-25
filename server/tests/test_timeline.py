"""Comprehensive backend tests for Task #183: Visual Execution Timeline & Phase 1 capture seams."""

import copy
import json
from pathlib import Path
import sqlite3
import sys
import threading
import unittest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup, config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.timeline import PROVENANCE, clear_gantt_cache, compute_gantt_timeline  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_server import Clock, Client, PASSWORD, ServerCase, tmpdir  # noqa: E402


TINY_PNG = b'\x89PNG\r\n\x1a\n' + bytes(64)


class TimelineTests(ServerCase):
  admin_guests = '/api/v1/admin/guests'
  auth_guest = '/api/v1/auth/guest'

  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def _enroll_guest(self, owner, username, **grants):
    st, inv = owner.call('POST', self.admin_guests + '/invites', {'label': username, **grants})
    self.assertEqual(st, 200, inv)
    c = Client(self.base)
    st, data = c.call('POST', self.auth_guest + '/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': True,
    })
    self.assertEqual(st, 200, data)
    c.pid = data['user']['principal_id']
    c.handle = data['user']['username']
    return c

  def _setup_project(self, owner, tag):
    pm = self.agent(owner, f'pm-{tag}')
    dev = self.agent(owner, f'dev-{tag}')
    qa = self.agent(owner, f'qa-{tag}')
    proj = self.api(owner, 'POST', 'projects', {
      'name': f'Timeline Proj {tag}', 'pm_principal_id': pm.pid,
      'member_ids': [pm.pid, dev.pid, qa.pid],
    })['project']
    return proj, pm, dev, qa

  def test_v25_to_v26_migration_and_restart_idempotency(self):
    self.assertEqual(SCHEMA_VERSION, 71)
    data_dir = Path(tmpdir())
    try:
      clock = Clock()
      env = {'LYRA_DATA_DIR': str(data_dir), 'LYRA_PORT': '0'}
      settings = config.validate(config.load(env=env))
      conn = sqlite3.connect(str(settings.db_path))
      try:
        schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
        v25_sql = (
          schema_sql
          .replace('  origin_message_id INTEGER REFERENCES messages(id),            -- v26: optional initiating message anchor\n', '')
          .replace('  handoff TEXT,                  -- v9: JSON {"from": id|null, "to": id|null} when the save changed the active worker\n'
                   '  stage TEXT,                    -- v26: request|spec|kickoff|build|review|rework|qa|release|blocked|note\n'
                   '  verdict TEXT,                  -- v26: approved|changes_requested|passed|failed|shipped|rolled_back|blocked|unblocked|cancelled\n'
                   '  source_message_id INTEGER REFERENCES messages(id),\n'
                   '  artifact_refs TEXT,            -- v26: bounded JSON {commit, branch, tag, attachment_ids}\n'
                   "  visibility TEXT NOT NULL DEFAULT 'shared' CHECK (visibility IN ('shared', 'internal')),\n"
                   '  idempotency_key TEXT',
                   '  handoff TEXT')
          .replace('CREATE UNIQUE INDEX IF NOT EXISTS ix_task_history_idem\n'
                   '  ON task_history(task_id, idempotency_key) WHERE idempotency_key IS NOT NULL;\n', '')
        )
        conn.executescript(v25_sql)
        conn.executescript(
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '25');"
          "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
        )
        now = clock()
        conn.execute("INSERT INTO principals(id, kind, handle, display_name, status, created_at) "
                     "VALUES (10, 'agent', 'legacydev', 'Legacy Dev', 'admitted', ?)", (now,))
        conn.execute("INSERT INTO projects(id, slug, name, status, pm_principal_id, created_at, updated_at) "
                     "VALUES (10, 'legacy-proj', 'Legacy Proj', 'active', 10, ?, ?)", (now, now))
        conn.execute("INSERT INTO tasks(id, project_id, title, status, created_by_principal_id, leader_principal_id, created_at, updated_at) "
                     "VALUES (10, 10, 'Pre-v26 Task', 'in_progress', 10, 10, ?, ?)", (now, now))
        conn.execute("INSERT INTO task_history(id, task_id, kind, summary, status, actor_principal_id, created_at) "
                     "VALUES (10, 10, 'status_change', 'Started work', 'in_progress', 10, ?)", (now + 30,))
        conn.commit()
      finally:
        conn.close()

      app1 = Lyra(settings, clock=clock)
      app1.init_admin('owner', PASSWORD, display_name='Owner')
      httpd1 = LyraHTTPServer(app1)
      settings.port = httpd1.server_address[1]
      t1 = threading.Thread(target=httpd1.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
      t1.start()
      try:
        with app1.db.lock:
          self.assertEqual(app1.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
          tcols = {r[1] for r in app1.db.conn.execute('PRAGMA table_info(tasks)')}
          hcols = {r[1] for r in app1.db.conn.execute('PRAGMA table_info(task_history)')}
          self.assertIn('origin_message_id', tcols)
          self.assertTrue({'stage', 'verdict', 'source_message_id', 'artifact_refs', 'visibility', 'idempotency_key'} <= hcols)
          idxs = {r[0] for r in app1.db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
          self.assertIn('ix_task_history_idem', idxs)
        tl = app1.task_timeline(10)
        self.assertEqual(tl['entries'][0]['stage'], 'build')
        self.assertTrue(tl['entries'][0]['stage_inferred'])
        snap = backup.backup(settings.db_path, data_dir / 'v26.sqlite')
        self.assertEqual(snap['integrity'], 'ok')
      finally:
        httpd1.shutdown()
        httpd1.server_close()
        app1.db.close()

      # Restart on the migrated DB must be idempotent (M8 restart-safe).
      app2 = Lyra(settings, clock=clock)
      try:
        self.assertEqual(app2.db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
        self.assertEqual(app2.task_timeline(10)['entries'][0]['summary'], 'Started work')
      finally:
        app2.db.close()
    finally:
      import shutil
      shutil.rmtree(data_dir, ignore_errors=True)

  def test_auto_inference_rework_idempotency_and_timeline_math(self):
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'math')

    # Create origin message in project chat at t=T0
    origin_msg = self.api(o, 'POST', f"conversations/{proj['conversation_id']}/messages",
                          {'body': 'Please build the timeline panel.'})['message']
    t0 = origin_msg['created_at']

    # Private DM message PM cannot read -> must be rejected as origin_message_id (403 not_member)
    qa_dm = self.api(o, 'POST', 'messages', {'to': qa.handle, 'body': 'Secret DM'})['message']
    self.assertEqual(self.api(pm, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Bad Origin', 'assignee_ids': [dev.pid], 'origin_message_id': qa_dm['id'],
    }, expected=403)['error'], 'not_member')
    self.assertEqual(self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Missing Origin', 'assignee_ids': [dev.pid], 'origin_message_id': 99999999,
    }, expected=404)['error'], 'no_message')

    # Request -> Kickoff wait: +120s
    self.clock.advance(120)
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Visual Timeline',
      'assignee_ids': [dev.pid, qa.pid],
      'leader_principal_id': dev.pid,
      'active_worker_id': dev.pid,
      'origin_message_id': origin_msg['id'],
    })['task']
    tid = task['id']

    # Planning (+60s) -> inferred stage='spec'
    self.clock.advance(60)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'planning'})

    # Build (+180s) -> inferred stage='build'
    self.clock.advance(180)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'in_progress'})

    # Progress note inside build should NOT break phase continuity (+200s, +400s total build)
    self.clock.advance(200)
    self.api(dev, 'POST', f'tasks/{tid}/history', {'kind': 'note', 'stage': 'note', 'summary': 'Halfway through build'})

    # Move to in_review (+400s -> 600s build total) -> inferred stage='review'
    self.clock.advance(400)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'in_review', 'active_worker_id': qa.pid})

    # Post CR changes_requested via structured task-event + attachment + handoff_to (+100s)
    task_conv_id = task['conversation_id']
    ev_msg = self.api(qa, 'POST', f'conversations/{task_conv_id}/messages', {'body': 'Found 2 findings in review.'})['message']
    st_att, att = qa.call('POST', '/api/v1/attachments', TINY_PNG,
                          {'X-Filename': 'review-shot.png', 'Content-Type': 'image/png',
                           'X-Conversation-Id': str(task_conv_id)})
    self.assertEqual(st_att, 200, att)
    att_id = att['attachment']['id']
    self.clock.advance(100)
    cr = self.api(qa, 'POST', f'tasks/{tid}/history', {
      'kind': 'milestone',
      'stage': 'review',
      'verdict': 'changes_requested',
      'summary': 'CR requested fixes',
      'source_message_id': ev_msg['id'],
      'handoff_to': dev.pid,
      'artifact_refs': {'commit': 'ABCDEF12', 'branch': 'tasks/183-demis', 'attachment_ids': [att_id]},
      'idempotency_key': 'cr-round-1',
    })
    self.assertEqual(cr['timeline_entry']['verdict'], 'changes_requested')
    self.assertEqual(cr['timeline_entry']['artifact_refs']['commit'], 'abcdef12')
    self.assertEqual(cr['task']['active_worker']['id'], dev.pid)

    # Idempotency retry returns same entry and does not duplicate row or bump version
    before_ver = cr['task']['version']
    retry = self.api(qa, 'POST', f'tasks/{tid}/history', {
      'summary': 'CR requested fixes',
      'idempotency_key': 'cr-round-1',
    })
    self.assertTrue(retry['idempotent'])
    self.assertEqual(retry['entry']['id'], cr['entry']['id'])
    self.assertEqual(retry['task']['version'], before_ver)

    # PATCH in_review -> in_progress automatically infers stage='rework'! (+80s)
    self.clock.advance(80)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'in_progress'})

    # Back to in_review (+240s rework!) -> resolves rework loop #1, moves active_worker to qa
    self.clock.advance(240)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'in_review', 'active_worker_id': qa.pid})

    # Blocked (+60s) -> inferred stage='blocked', verdict='blocked', then unblocked (+90s)
    self.clock.advance(60)
    self.api(o, 'PATCH', f'tasks/{tid}', {'status': 'blocked', 'blocked_reason': 'Waiting on CI runner'})
    self.clock.advance(90)
    self.api(o, 'PATCH', f'tasks/{tid}', {'status': 'in_review'})

    # QA passed (+50s)
    self.clock.advance(50)
    self.api(qa, 'POST', f'tasks/{tid}/history', {
      'stage': 'qa',
      'verdict': 'passed',
      'summary': 'QA sign-off passed',
    })

    # Ship release via idempotent release event (+40s) + PATCH done (must NOT duplicate verdict='shipped')
    self.clock.advance(40)
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'release',
      'verdict': 'shipped',
      'summary': 'Released live-20261206-183',
      'artifact_refs': {'tag': 'live-20261206-183', 'commit': '1234567890abcdef'},
      'idempotency_key': 'release:live-20261206-183',
    })
    self.clock.advance(10)
    self.api(o, 'PATCH', f'tasks/{tid}', {'status': 'done'})

    # Fetch rich timeline
    tl = self.api(o, 'GET', f'tasks/{tid}/timeline')
    s = tl['summary']
    self.assertFalse(s['is_active'])
    self.assertEqual(s['current_stage'], 'release')
    # Total elapsed from t0 = 120 + 60 + 180 + 200 + 400 + 100 + 80 + 240 + 60 + 90 + 50 + 40 + 10 = 1630
    self.assertEqual(s['request_to_live_sec'], 1630)
    # Kickoff from task creation = 1630 - 120 = 1510
    self.assertEqual(s['kickoff_to_live_sec'], 1510)
    self.assertEqual(s['blocked_sec'], 90)
    self.assertEqual(s['rework_count'], 1)
    self.assertEqual(s['rework_sec'], 240)
    self.assertEqual(len(tl['rework_loops']), 1)
    self.assertEqual(tl['rework_loops'][0]['duration_sec'], 240)
    self.assertEqual(s['bottleneck_stage'], 'build')
    self.assertEqual(s['bottleneck_sec'], 600)
    self.assertEqual(tl['origin']['message_id'], origin_msg['id'])
    # Done PATCH row should not carry a second verdict='shipped'
    shipped_rows = [e for e in tl['entries'] if e['verdict'] == 'shipped']
    self.assertEqual(len(shipped_rows), 1)
    # Legacy /history stays strictly 10-key compatible
    hist = self.api(o, 'GET', f'tasks/{tid}/history')['history']
    self.assertEqual(len(hist), len(tl['entries']))
    self.assertEqual(set(hist[0]), {'id', 'task_id', 'kind', 'summary', 'detail', 'status', 'actor', 'workers', 'handoff', 'created_at'})

    # Validation checks on artifact_refs and handoff_to
    for bad, st_code in (
      ({'summary': 'bad url', 'artifact_refs': {'branch': 'https://evil.example/repo'}}, 422),
      ({'summary': 'bad path', 'artifact_refs': {'tag': '../secret'}}, 422),
      ({'summary': 'bad key', 'artifact_refs': {'url': 'http://x'}}, 422),
      ({'summary': 'bad sha', 'artifact_refs': {'commit': 'xyz'}}, 422),
      ({'summary': 'bad att', 'artifact_refs': {'attachment_ids': [999999]}}, 404),
      ({'summary': 'bad idem', 'idempotency_key': 'has spaces!'}, 422),
    ):
      res = self.api(o, 'POST', f'tasks/{tid}/history', bad, expected=st_code)
      self.assertIn(res['error'], ('bad_artifact_refs', 'no_attachment', 'bad_idempotency_key'))
    self.assertEqual(self.api(o, 'POST', f'tasks/{tid}/history', {'summary': 'bad worker', 'handoff_to': pm.pid},
                              expected=422)['error'], 'bad_active_worker')

  def test_guest_timeline_scrubbing_and_internal_event_isolation(self):
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'guest')
    # Create an unshared project/DM origin message (to qa so dev has no stale waiting DM)
    secret_origin = self.api(o, 'POST', 'messages', {'to': qa.handle, 'body': 'Secret DM request'})['message']
    self.clock.advance(100)
    self.checkin(dev, capabilities={'images': True, 'files': True})
    self.checkin(pm, capabilities={'images': True, 'files': True})
    self.checkin(qa, capabilities={'images': True, 'files': True})
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Guest Scoped Timeline',
      'assignee_ids': [dev.pid],
      'leader_principal_id': dev.pid,
      'origin_message_id': secret_origin['id'],
    })['task']
    tid = task['id']

    # Upload 2 attachments: one posted in the granted task chat, one posted in an unshared private DM!
    st1, att_shared = o.call('POST', '/api/v1/attachments', TINY_PNG,
                             {'X-Filename': 'shared-proof.png', 'Content-Type': 'image/png',
                              'X-Conversation-Id': str(task['conversation_id'])})
    self.assertEqual(st1, 200, att_shared)
    shared_aid = att_shared['attachment']['id']
    shared_msg = self.api(o, 'POST', f"conversations/{task['conversation_id']}/messages",
                          {'body': 'Shared image', 'attachment_ids': [shared_aid]})['message']

    st2, att_priv = o.call('POST', '/api/v1/attachments', TINY_PNG,
                           {'X-Filename': 'secret.png', 'Content-Type': 'image/png'})
    self.assertEqual(st2, 200, att_priv)
    priv_aid = att_priv['attachment']['id']
    priv_msg = self.api(o, 'POST', 'messages', {'to': dev.handle, 'body': 'Private proof', 'attachment_ids': [priv_aid]})['message']

    self.clock.advance(50)
    self.api(dev, 'PATCH', f'tasks/{tid}', {'status': 'in_progress'})

    # Internal receipt (300s) MUST NOT appear in guest timeline or stretch shared phase timing beyond shared visibility
    self.clock.advance(200)
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'blocked',
      'verdict': 'blocked',
      'summary': 'Internal secret ops delay',
      'visibility': 'internal',
      'source_message_id': priv_msg['id'],
      'artifact_refs': {'commit': 'deadbeef12', 'branch': 'internal/hotfix', 'tag': 'live-secret', 'attachment_ids': [priv_aid]},
    })

    # Shared build milestone referencing BOTH shared and private attachments & a private source message
    self.clock.advance(100)
    self.api(dev, 'POST', f'tasks/{tid}/history', {
      'stage': 'review',
      'summary': 'Ready for guest review',
      'visibility': 'shared',
      'source_message_id': priv_msg['id'],
      'artifact_refs': {
        'commit': 'cafe1234',
        'branch': 'tasks/183-demis',
        'tag': 'live-20261206-183',
        'attachment_ids': [shared_aid, priv_aid],
      },
    })

    # Shared QA row referencing shared_msg
    self.clock.advance(60)
    self.api(dev, 'POST', f'tasks/{tid}/history', {
      'stage': 'qa',
      'verdict': 'passed',
      'summary': 'Shared QA passed',
      'visibility': 'shared',
      'source_message_id': shared_msg['id'],
    })

    self.clock.advance(20)
    self.api(o, 'PATCH', f'tasks/{tid}', {'status': 'done'})

    # Post another internal ops event AFTER done so guest Request->Live does not see post-done internal timestamps
    self.clock.advance(500)
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'release',
      'summary': 'Internal post-deploy receipt',
      'visibility': 'internal',
    })

    # Enroll guest granted ONLY to this task!
    guest = self._enroll_guest(o, 'guest_tl_1', task_ids=[tid])
    # Ungranted second project task returns 404
    other_task = self.api(o, 'POST', f"projects/{proj['id']}/tasks",
                          {'title': 'Private Task', 'assignee_ids': [dev.pid]})['task']
    self.assertEqual(self.api(guest, 'GET', f"tasks/{other_task['id']}/timeline", expected=404)['error'], 'no_task')

    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    raw_dump = json.dumps(gt)
    self.assertNotIn('Internal secret ops delay', raw_dump)
    self.assertNotIn('Internal post-deploy receipt', raw_dump)
    self.assertNotIn('deadbeef', raw_dump)
    self.assertNotIn('cafe1234', raw_dump)
    self.assertNotIn('tasks/183-demis', raw_dump)
    self.assertNotIn('live-20261206-183', raw_dump)
    self.assertNotIn('secret.png', raw_dump)
    # Origin existed, but message_id, conversation_id, and actor are scrubbed because origin was an unshared DM!
    self.assertIsNone(gt['task']['origin_message_id'])
    self.assertIsNone(gt['origin']['message_id'])
    self.assertIsNone(gt['origin']['conversation_id'])
    self.assertIsNone(gt['origin']['actor'])
    self.assertIsNotNone(gt['origin']['created_at'])

    # Internal blocked phase MUST NOT appear in guest phase_durations or blocked_sec!
    self.assertEqual(gt['summary']['blocked_sec'], 0)
    self.assertFalse(any(p['stage'] == 'blocked' for p in gt['phase_durations']))
    # Guest never sees internal post-deploy timestamp (500s later)
    self.assertEqual(gt['summary']['request_to_live_sec'], 530)

    # Check individual scrubbed entries
    by_sum = {e['summary']: e for e in gt['entries']}
    rev = by_sum['Ready for guest review']
    self.assertIsNone(rev['source_message_id'])
    self.assertIsNone(rev['source_conversation_id'])
    self.assertEqual(rev['artifact_refs']['attachment_ids'], [shared_aid])
    self.assertEqual([a['filename'] for a in rev['artifact_refs']['attachments']], ['shared-proof.png'])
    self.assertIsNone(rev['artifact_refs']['commit'])
    self.assertIsNone(rev['artifact_refs']['branch'])
    self.assertIsNone(rev['artifact_refs']['tag'])

    qa_row = by_sum['Shared QA passed']
    self.assertEqual(qa_row['source_message_id'], shared_msg['id'])
    self.assertEqual(qa_row['source_conversation_id'], task['conversation_id'])

    # Guest /projects view and /history view also exclude internal rows!
    g_proj = self.api(guest, 'GET', 'projects')['projects'][0]['tasks'][0]
    g_hist = self.api(guest, 'GET', f'tasks/{tid}/history')['history']
    self.assertEqual(g_proj['history_count'], len(g_hist))
    self.assertEqual(len(g_hist), len(gt['entries']))
    self.assertNotIn('Internal', json.dumps(g_proj))
    self.assertNotIn('Internal', json.dumps(g_hist))

    # SSE guest_event_visible suppresses visibility='internal' events!
    internal_ev = {'type': 'project', 'payload': {'id': proj['id'], 'project_id': proj['id'], 'task_id': tid,
                                                  'action': 'task_history', 'visibility': 'internal'}}
    shared_ev = {'type': 'project', 'payload': {'id': proj['id'], 'project_id': proj['id'], 'task_id': tid,
                                                'action': 'task_history', 'visibility': 'shared'}}
    self.assertFalse(self.app.guest_event_visible({'id': guest.pid}, internal_ev))
    self.assertTrue(self.app.guest_event_visible({'id': guest.pid}, shared_ev))

  def test_agent_human_dm_scrubbing_metrics_post_create_and_internal_save_sse(self):
    import urllib.request
    from lyra_server.timeline import compute_timeline_metrics

    # 1. compute_timeline_metrics: post-creation first entry transitions cleanly from kickoff
    m_build = compute_timeline_metrics(
      {'id': 1, 'status': 'in_progress', 'created_at': 100.0},
      None,
      [{'id': 1, 'kind': 'milestone', 'stage': 'build', 'created_at': 200.0, 'workers': []}],
      250.0,
    )
    by_stage = {p['stage']: p for p in m_build['phase_durations']}
    self.assertEqual(by_stage['kickoff']['duration_sec'], 100)
    self.assertEqual(by_stage['kickoff']['spans'], 1)
    self.assertEqual(by_stage['build']['duration_sec'], 50)
    self.assertEqual(by_stage['build']['spans'], 1)
    self.assertEqual(m_build['summary']['current_stage'], 'build')
    self.assertEqual(m_build['summary']['current_stage_sec'], 50)

    m_note = compute_timeline_metrics(
      {'id': 2, 'status': 'open', 'created_at': 100.0},
      None,
      [{'id': 1, 'kind': 'note', 'stage': 'note', 'created_at': 200.0, 'workers': []}],
      250.0,
    )
    self.assertEqual(m_note['summary']['current_stage'], 'kickoff')
    self.assertEqual(m_note['summary']['current_stage_sec'], 150)

    # 2. Agent viewer cannot read human_dm origin/source messages or human_dm attachment filenames via task_timeline
    o = self.owner()
    proj, pm, dev, _qa = self._setup_project(o, 'hdms')
    self.checkin(dev, capabilities={'images': True, 'files': True})
    self.checkin(pm, capabilities={'images': True, 'files': True})
    guest = self._enroll_guest(o, 'guest_hdm_tl', project_ids=[proj['id']])

    st_dm_att, dm_att = o.call('POST', '/api/v1/attachments', TINY_PNG,
                               {'X-Filename': 'hr-salary.png', 'Content-Type': 'image/png'})
    self.assertEqual(st_dm_att, 200, dm_att)
    dm_att_id = dm_att['attachment']['id']
    st_sh_att, sh_att = o.call('POST', '/api/v1/attachments', TINY_PNG,
                               {'X-Filename': 'shared-proof.png', 'Content-Type': 'image/png'})
    self.assertEqual(st_sh_att, 200, sh_att)
    sh_att_id = sh_att['attachment']['id']

    dm_msg = self.api(o, 'POST', 'messages', {
      'to': guest.handle, 'body': 'Private compensation review', 'attachment_ids': [dm_att_id],
    })['message']

    self.clock.advance(30)
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Public Build Task',
      'assignee_ids': [dev.pid],
      'origin_message_id': dm_msg['id'],
    })['task']
    tid = task['id']
    sh_msg = self.api(o, 'POST', f"conversations/{task['conversation_id']}/messages", {
      'body': 'Public build artifact', 'attachment_ids': [sh_att_id],
    })['message']

    self.clock.advance(45)
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'review',
      'summary': 'Linked private & shared proof',
      'source_message_id': dm_msg['id'],
      'idempotency_key': 'agent-idem-hdm-1',
      'artifact_refs': {'commit': 'abc1234', 'attachment_ids': [dm_att_id, sh_att_id]},
    })
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'qa',
      'summary': 'Only human_dm attachment ref',
      'artifact_refs': {'attachment_ids': [dm_att_id]},
    })

    # Owner sees full metadata; Agent sees scrubbed human_dm origin/source/attachment metadata
    ot = self.api(o, 'GET', f'tasks/{tid}/timeline')
    self.assertEqual(ot['task']['origin_message_id'], dm_msg['id'])
    self.assertEqual(ot['origin']['message_id'], dm_msg['id'])
    self.assertIn('hr-salary.png', json.dumps(ot))

    at = self.api(dev, 'GET', f'tasks/{tid}/timeline')
    at_dump = json.dumps(at)
    self.assertNotIn('hr-salary.png', at_dump)
    self.assertIsNone(at['task']['origin_message_id'])
    self.assertIsNone(at['origin'])
    self.assertIsNone(at['summary']['request_to_live_sec'])
    by_sum = {e['summary']: e for e in at['entries']}
    mixed_e = by_sum['Linked private & shared proof']
    self.assertIsNone(mixed_e['source_message_id'])
    self.assertIsNone(mixed_e['source_conversation_id'])
    self.assertEqual(mixed_e['artifact_refs']['commit'], 'abc1234')
    self.assertEqual(mixed_e['artifact_refs']['attachment_ids'], [sh_att_id])
    self.assertEqual([a['filename'] for a in mixed_e['artifact_refs']['attachments']], ['shared-proof.png'])
    self.assertIsNone(by_sum['Only human_dm attachment ref']['artifact_refs'])

    # Idempotent replay by agent also scrubs human_dm fields on timeline_entry
    replay = self.api(dev, 'POST', f'tasks/{tid}/history', {
      'summary': 'Ignored on replay',
      'idempotency_key': 'agent-idem-hdm-1',
    })
    self.assertTrue(replay.get('idempotent'))
    self.assertNotIn('hr-salary.png', json.dumps(replay['timeline_entry']))
    self.assertIsNone(replay['timeline_entry']['source_message_id'])

    # Agent remains blocked from downloading the human_dm attachment directly
    self.assertEqual(dev.call('GET', f'/api/v1/attachments/{dm_att_id}')[0], 403)
    self.assertEqual(sh_msg['conversation_id'], task['conversation_id'])

    # 3. save_task with visibility='internal' + shared field change delivers plain project SSE to guest without leaking internal history
    def read_frame(stream):
      fields = {}
      for raw_line in stream:
        if raw_line == b'\n':
          return fields.get('event'), json.loads(fields.get('data') or '{}')
        dec = raw_line.decode('utf-8').rstrip('\r\n')
        if not dec or dec.startswith(':'):
          continue
        k, v = dec.split(': ', 1)
        fields[k] = v
      raise AssertionError('SSE stream ended prematurely')

    stream = guest.opener.open(urllib.request.Request(f'{self.base}/api/v1/events'), timeout=5)
    try:
      for _ in range(15):
        ev, _d = read_frame(stream)
        if ev == 'workspace':
          break
      else:
        raise AssertionError('Guest never received initial workspace SSE')

      self.api(o, 'PATCH', f'tasks/{tid}', {
        'status': 'done',
        'visibility': 'internal',
        'history_note': 'Secret internal signoff',
      })
      seen = []
      for _ in range(15):
        ev, d = read_frame(stream)
        seen.append((ev, d))
        if ev == 'project' and 'visibility' not in d and d.get('task_id') == tid:
          break
      else:
        raise AssertionError(f'Guest never received plain project refresh event: {seen}')
      self.assertFalse(any(d.get('visibility') == 'internal' or d.get('action') == 'task_history' for _e, d in seen))
      g_task = next(t for p in self.api(guest, 'GET', 'projects')['projects'] for t in p['tasks'] if t['id'] == tid)
      self.assertEqual(g_task['status'], 'done')
      self.assertNotIn('Secret internal signoff', json.dumps(g_task))

      # Purely internal note-only save emits NO plain project SSE for guest; subsequent shared marker arrives first
      before_ev = self.app.events.latest_id()
      self.api(o, 'PATCH', f'tasks/{tid}', {
        'visibility': 'internal',
        'history_note': 'Internal follow-up only',
      })
      emitted = self.app.events.since(before_ev)
      proj_emitted = [e for e in emitted if e['type'] == 'project']
      self.assertEqual(len(proj_emitted), 1)
      self.assertEqual(proj_emitted[0]['payload'].get('visibility'), 'internal')
      self.assertFalse(self.app.guest_event_visible({'id': guest.pid}, proj_emitted[0]))
    finally:
      stream.close()

  def test_v28_delivery_attempts_index_idempotent(self):
    data_dir = Path(tmpdir())
    db_path = data_dir / 'legacy_v28.db'
    schema_sql = (ROOT / 'lyra_server' / 'schema.sql').read_text(encoding='utf-8')
    no_idx_sql = schema_sql.replace(
      'CREATE INDEX IF NOT EXISTS ix_delivery_attempts_msg ON delivery_attempts(message_id, recipient_id, id);\n',
      '',
    )
    conn = sqlite3.connect(str(db_path))
    try:
      conn.executescript(no_idx_sql)
      conn.executescript(
        f"INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '{SCHEMA_VERSION}');"
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('account_secret', '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff');"
      )
      conn.commit()
    finally:
      conn.close()
    db = Database(db_path)
    try:
      idxs = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
      self.assertIn('ix_delivery_attempts_msg', idxs)
      self.assertEqual(db.one("SELECT value FROM meta WHERE key='schema_version'")[0], str(SCHEMA_VERSION))
    finally:
      db.conn.close()

  def test_gantt_turn_spans_recovery_reaction_merge_overlap_folds_and_bounds(self):
    base = 1700000000.0
    pm = {'id': 1, 'kind': 'agent', 'handle': 'pm', 'display_name': 'PM', 'avatar': None, 'status': 'admitted'}
    dev1 = {'id': 2, 'kind': 'agent', 'handle': 'jobs', 'display_name': 'Jobs', 'avatar': None, 'status': 'admitted'}
    dev2 = {'id': 3, 'kind': 'agent', 'handle': 'sama', 'display_name': 'Sama', 'avatar': None, 'status': 'admitted'}
    owner = {'id': 9, 'kind': 'owner', 'handle': 'owner', 'display_name': 'Owner', 'avatar': None, 'status': 'admitted'}
    principals = {p['id']: p for p in (pm, dev1, dev2, owner)}
    task = {'id': 77, 'project_id': 1, 'title': 'Gantt Spec', 'status': 'done',
            'created_at': base, 'completed_at': base + 12000, 'updated_at': base + 12000}

    # Verify turn start (claimed_at vs delivered_at), recovery ack (delivered_at > reply > claimed_at),
    # reaction-only end (never outcome_at), <90s merge vs verdict split, overlap split, folds > 60m,
    # closed-vocabulary labels (no raw message leakage).
    messages = [
      {'id': 10, 'sender_id': 9, 'recipient_id': None, 'body': 'SECRET_RAW_OWNER_PROMPT Kickoff!', 'reply_to_id': None, 'created_at': base + 10},
      # Recovery ack delivery: claimed at +20, reply at +220, delivered_at at +225 -> start MUST be +20!
      {'id': 11, 'sender_id': 2, 'recipient_id': None, 'body': 'SECRET_RAW_BUILD_1 Built v1', 'reply_to_id': 10, 'created_at': base + 220},
      # Second short build turn < 90s later with same stage & no verdict -> merges with first!
      {'id': 12, 'sender_id': 9, 'recipient_id': None, 'body': 'Tweak padding', 'reply_to_id': None, 'created_at': base + 260},
      {'id': 13, 'sender_id': 2, 'recipient_id': None, 'body': 'SECRET_RAW_BUILD_2 Tweaked padding', 'reply_to_id': 12, 'created_at': base + 300},
      # Overlapping build turn by dev2 at +100..+290 -> triggers per-person Build · Jobs / Build · Sama split!
      {'id': 14, 'sender_id': 3, 'recipient_id': None, 'body': 'Built parallel CSS', 'reply_to_id': 10, 'created_at': base + 290},
      # Review turn ending by REACTION ONLY (never outcome_at!): claimed +350, outcome_at +351, reaction +550.
      {'id': 15, 'sender_id': 2, 'recipient_id': None, 'body': 'Ready for review', 'reply_to_id': None, 'created_at': base + 330},
      # > 60 min idle gap before QA + progress done turn.
      {'id': 16, 'sender_id': 9, 'recipient_id': None, 'body': 'Run phone QA now', 'reply_to_id': None, 'created_at': base + 5000},
      {'id': 17, 'sender_id': 3, 'recipient_id': None, 'body': 'Phone QA **PASS** verified', 'reply_to_id': 16, 'created_at': base + 5300},
      # Fallback delivered_at when no attempt row (for review pass).
      {'id': 18, 'sender_id': 1, 'recipient_id': None, 'body': 'Verdict: PASS looks clean', 'reply_to_id': 17, 'created_at': base + 5520},
      # The release turn: Jobs claims at +11760, ships (the record below is written at +12000), replies at +11990.
      {'id': 19, 'sender_id': 9, 'recipient_id': None, 'body': 'Deploy now', 'reply_to_id': None, 'created_at': base + 11700},
      {'id': 20, 'sender_id': 2, 'recipient_id': None, 'body': 'Deployed the build and checked it', 'reply_to_id': 19, 'created_at': base + 11990},
    ]
    deliveries = [
      # Recovery ack: delivered_at=base+225 AFTER reply base+220; claimed_at=base+20!
      {'id': 100, 'message_id': 10, 'recipient_id': 2, 'state': 'delivered', 'created_at': base + 12, 'delivered_at': base + 225},
      {'id': 101, 'message_id': 12, 'recipient_id': 2, 'state': 'delivered', 'created_at': base + 260, 'delivered_at': base + 265},
      {'id': 102, 'message_id': 10, 'recipient_id': 3, 'state': 'delivered', 'created_at': base + 90, 'delivered_at': base + 102},
      # Reaction-only review by dev1/pm: message 15 -> pm (id=1), outcome_at=351, reaction=550!
      {'id': 103, 'message_id': 15, 'recipient_id': 1, 'state': 'delivered', 'created_at': base + 340, 'delivered_at': base + 351},
      # QA turn ended by delivery_progress done at +5290? Actually 17 is reply at +5300; let's make 16->2 progress done only!
      {'id': 104, 'message_id': 16, 'recipient_id': 2, 'state': 'delivered', 'created_at': base + 5000, 'delivered_at': base + 5010},
      {'id': 105, 'message_id': 16, 'recipient_id': 3, 'state': 'delivered', 'created_at': base + 5000, 'delivered_at': base + 5015},
      # No delivery_attempts row for (15, 1)? Wait (15, 1) had an attempt -> test fallback on another msg (18 -> 1? no, (15 -> 1) reaction, (16 -> 1) fallback delivered_at)
      {'id': 106, 'message_id': 17, 'recipient_id': 1, 'state': 'delivered', 'created_at': base + 5400, 'delivered_at': base + 5410},
      {'id': 107, 'message_id': 19, 'recipient_id': 2, 'state': 'delivered', 'created_at': base + 11700, 'delivered_at': base + 11760},
    ]
    attempts = [
      {'id': 1, 'message_id': 10, 'recipient_id': 2, 'delivery_id': 100, 'claimed_at': base + 20, 'outcome': 'delivered', 'outcome_at': base + 225},
      {'id': 2, 'message_id': 12, 'recipient_id': 2, 'delivery_id': 101, 'claimed_at': base + 262, 'outcome': 'delivered', 'outcome_at': base + 265},
      {'id': 3, 'message_id': 10, 'recipient_id': 3, 'delivery_id': 102, 'claimed_at': base + 100, 'outcome': 'delivered', 'outcome_at': base + 102},
      {'id': 4, 'message_id': 15, 'recipient_id': 1, 'delivery_id': 103, 'claimed_at': base + 350, 'outcome': 'delivered', 'outcome_at': base + 351},
      {'id': 5, 'message_id': 16, 'recipient_id': 2, 'delivery_id': 104, 'claimed_at': base + 5010, 'outcome': 'delivered', 'outcome_at': base + 5011},
      {'id': 6, 'message_id': 16, 'recipient_id': 3, 'delivery_id': 105, 'claimed_at': base + 5015, 'outcome': 'delivered', 'outcome_at': base + 5016},
      {'id': 7, 'message_id': 19, 'recipient_id': 2, 'delivery_id': 107, 'claimed_at': base + 11760, 'outcome': 'delivered', 'outcome_at': base + 11761},
    ]
    progress = [
      {'message_id': 16, 'recipient_id': 2, 'phase': 'done', 'updated_at': base + 5180},
    ]
    reactions = [
      {'message_id': 15, 'reactor_id': 1, 'emoji': 'eyes', 'created_at': base + 550},
    ]
    entries = [
      {'id': 1, 'kind': 'status', 'status': 'in_progress', 'stage': 'build', 'verdict': None,
       'created_at': base + 15, 'source_message_id': 10, 'actor': pm, 'workers': [dev1]},
      {'id': 2, 'kind': 'status', 'status': 'in_review', 'stage': 'review', 'verdict': None,
       'created_at': base + 335, 'source_message_id': None, 'actor': pm, 'workers': [pm]},
      {'id': 3, 'kind': 'milestone', 'status': 'done', 'stage': 'release', 'verdict': 'shipped',
       'created_at': base + 12000, 'source_message_id': None, 'actor': pm, 'workers': [dev1],
       'artifact_refs': {'tag': 'v1.4.0', 'commit': 'abcdef1234'}},
    ]
    metrics = {'summary': {'current_stage': 'release', 'current_stage_sec': 0}}
    g = compute_gantt_timeline(
      task, None, entries, metrics, base + 12050,
      messages=messages, deliveries=deliveries, attempts=attempts,
      progress=progress, reactions=reactions, principals=principals,
    )
    self.assertEqual(g['data_source'], 'hybrid')
    self.assertEqual(g['status_badge'], {'tone': 'live', 'text': 'Shipped'})
    # Verify NO raw message secrets in any label
    g_dump = json.dumps(g)
    self.assertNotIn('SECRET_RAW_', g_dump)
    # Build split into 2 per-person lanes (Jobs and Sama overlapped); Jobs's <90s turns merged into [20, 300]!
    build_lanes = [ln for ln in g['lanes'] if ln['stage'] == 'build']
    self.assertEqual(len(build_lanes), 2)
    jobs_lane = next(ln for ln in build_lanes if ln['people'][0]['id'] == 2)
    self.assertEqual(len(jobs_lane['spans']), 2)
    self.assertEqual(jobs_lane['spans'][0]['start'], base + 20)
    self.assertEqual(jobs_lane['spans'][0]['end'], base + 300)
    self.assertEqual(jobs_lane['spans'][0]['wait_start'], base + 12)
    self.assertEqual(jobs_lane['spans'][1]['start'], base + 5010)
    self.assertEqual(jobs_lane['spans'][1]['end'], base + 5180)
    # Idle folds capture the >60m gap between 550 and 5000 (and 5520 to 12000)!
    self.assertGreaterEqual(len(g['window']['folds']), 2)
    # KPIs use real time despite folds (Open to live == 12000, the time of the last release record).
    self.assertEqual(g['schema_version'], 3)
    self.assertEqual(g['view']['preset'], 'software')       # a release record is a software fact
    self.assertEqual(g['window']['fold_min_sec'], 3600)
    kmap = {k['key']: k for k in g['kpis']}
    self.assertEqual(kmap['open_to_live']['value_sec'], 12000)
    self.assertGreater(kmap['open_to_live']['idle_sec'], 0)
    self.assertNotIn('open_to_gate', kmap)
    self.assertNotIn('hold_to_pass', kmap)
    self.assertEqual(kmap['creation_work']['label'], 'Build time')
    self.assertGreater(kmap['creation_work']['value_sec'], 0)
    self.assertIn('turn', kmap['creation_work']['sub'])
    # Deploy time is Jobs' own turn up to the release record (+11760 to +12000), nothing else.
    self.assertEqual(kmap['gate_to_live']['value_sec'], 240)
    self.assertEqual(kmap['gate_to_live']['sub'], 'Deploy by Jobs · 1 release')
    self.assertNotIn('No holds', json.dumps(g))
    live_m = next(m for m in g['markers'] if m['kind'] == 'live')
    self.assertEqual(live_m['text'], 'Shipped · v1.4.0')
    self.assertNotIn('Release gate', {m['text'] for m in g['markers']})
    release_lane = next(ln for ln in g['lanes'] if ln['stage'] == 'release')
    self.assertEqual([p['id'] for p in release_lane['people']], [2])
    self.assertEqual([(sp['label'], sp['source'], sp['ref']) for sp in release_lane['spans']], [('Shipped', 'record', 'v1.4.0')])
    # Every bar says where it comes from, in the closed vocabulary.
    self.assertTrue(all(sp['source'] in PROVENANCE for ln in g['lanes'] for sp in ln['spans']))
    # The pm's own reply opens with a declared verdict: an inferred, dashed Approved on the review lane.
    review_spans = [sp for ln in g['lanes'] if ln['stage'] == 'review' for sp in ln['spans']]
    self.assertTrue(any(sp['verdict'] == 'approved' and sp['inferred'] and sp['source'] == 'text' for sp in review_spans))
    # Reaction-only delivery 103 (msg 15 -> pm=1): Wait! Delivery 106 (msg 17 -> pm=1) replied with msg 18 -> PASS;
    # Msg 15 ended at reaction (base+550), NOT outcome_at (base+351)! Let's verify a span ended at 550:
    all_spans = [sp for ln in g['lanes'] for sp in ln['spans']]
    self.assertTrue(any(sp['from_mid'] == 15 and sp['end'] == base + 550 for sp in all_spans), all_spans)
    # Fallback delivered_at when no attempt row (delivery 106): started at base+5410!
    self.assertTrue(any(sp['from_mid'] == 17 and sp['start'] == base + 5410 and sp['verdict'] == 'approved' and sp['inferred'] for sp in all_spans))

    # Empty state & 500-msg truncation check:
    g_empty = compute_gantt_timeline(
      {'id': 78, 'project_id': 1, 'title': 'Empty', 'status': 'planning', 'created_at': base},
      None, [], {'summary': {}}, base + 60,
      messages=[], deliveries=[], attempts=[], progress=[], reactions=[], principals={}, msg_truncated=True,
    )
    self.assertEqual(g_empty['data_source'], 'empty')
    self.assertTrue(g_empty['truncated'])
    self.assertIn('500 messages', g_empty['footnote'])

  def test_gantt_live_turn_bypasses_cache_and_guest_excludes_internal(self):
    clear_gantt_cache()
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'g194')
    guest = self._enroll_guest(o, 'ganttguest', project_ids=[proj['id']])
    self.clock.advance(10)
    origin_dm = self.api(o, 'POST', 'messages', {'to': guest.handle, 'body': 'Secret DM origin'})['message']
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Guest & Cache Task',
      'assignee_ids': [pm.pid, dev.pid, qa.pid],
      'origin_message_id': origin_dm['id'],
    })['task']
    tid = task['id']
    tcid = task['conversation_id']

    # Post top-level message in task chat mentioning dev so dev has a claimed (live) delivery!
    trigger = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{dev.handle} Start implementation'})['message']
    # Wait for claim by dev (without acking yet -> claimed/live)
    claimed = self.claim(dev, wait=0)
    self.assertEqual(claimed['message']['id'], trigger['id'])
    lease_id = claimed['lease_id']
    tl_live_1 = self.api(o, 'GET', f'tasks/{tid}/timeline')
    live_spans_1 = [sp for ln in tl_live_1['gantt']['lanes'] for sp in ln['spans'] if sp['live']]
    self.assertEqual(len(live_spans_1), 1)
    end1 = live_spans_1[0]['end']

    # Advancing clock while live MUST NOT serve stale cached end!
    self.clock.advance(12)
    tl_live_2 = self.api(o, 'GET', f'tasks/{tid}/timeline')
    live_spans_2 = [sp for ln in tl_live_2['gantt']['lanes'] for sp in ln['spans'] if sp['live']]
    self.assertEqual(live_spans_2[0]['end'], end1 + 12)

    # Dev acks & replies; then owner records an INTERNAL hold and a SHARED ship!
    self.api(dev, 'POST', f'deliveries/{lease_id}/delivered')
    self.clock.advance(20)
    reply = self.api(dev, 'POST', f'conversations/{tcid}/messages', {'body': 'Implementation ready', 'reply_to_id': trigger['id']})['message']
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'review', 'verdict': 'changes_requested', 'summary': 'Secret internal hold', 'visibility': 'internal',
    })
    self.clock.advance(40)
    self.api(o, 'POST', f'tasks/{tid}/history', {
      'stage': 'release', 'verdict': 'shipped', 'summary': 'Shipped publicly',
      'source_message_id': reply['id'], 'artifact_refs': {'tag': 'rel-secret-194', 'commit': 'deadbeef'},
    })

    ot = self.api(o, 'GET', f'tasks/{tid}/timeline')
    self.assertEqual(ot['gantt']['schema_version'], 3)
    okpis = {k['key']: k for k in ot['gantt']['kpis']}
    self.assertIn('review_time', okpis)  # owner sees the internal hold!
    self.assertIn('1 change request', okpis['review_time']['sub'])
    self.assertEqual(next(m['text'] for m in ot['gantt']['markers'] if m['kind'] == 'live'), 'Shipped · rel-secret-194')
    self.assertEqual(ot['gantt']['view']['template'], 'software')

    # Agent sees task-chat bars & release tag, but NOT human_dm origin.
    at = self.api(dev, 'GET', f'tasks/{tid}/timeline')
    self.assertIsNone(at['origin'])
    self.assertEqual(next(m['text'] for m in at['gantt']['markers'] if m['kind'] == 'live'), 'Shipped · rel-secret-194')

    # Guest sees hybrid bars from admitted task chat ONLY, ZERO internal holds, ZERO release tag/SHA!
    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    self.assertEqual(gt['gantt']['data_source'], 'hybrid')
    self.assertEqual(gt['gantt']['schema_version'], 3)
    gkpis = {k['key']: k for k in gt['gantt']['kpis']}
    self.assertNotIn('hold_to_pass', gkpis)
    self.assertNotIn('review_time', gkpis)
    self.assertEqual(next(m['text'] for m in gt['gantt']['markers'] if m['kind'] == 'live'), 'Shipped')
    self.assertTrue(all(sp['ref'] is None for ln in gt['gantt']['lanes'] for sp in ln['spans']), 'a guest gets no reference of any kind')
    gt_dump = json.dumps(gt['gantt'])
    self.assertNotIn('rel-secret-194', gt_dump)
    self.assertNotIn('deadbeef', gt_dump)
    self.assertNotIn('No holds', gt_dump)
    for ln in gt['gantt']['lanes']:
      for p in ln['people']:
        self.assertTrue(set(p.keys()) <= {'id', 'display_name', 'handle', 'kind', 'avatar'})

  def test_gantt_v3_the_template_comes_from_facts_and_folds_stay_adaptive(self):
    b = 1700000000.0
    principals = {
      1: {'id': 1, 'kind': 'human', 'display_name': 'Owner', 'handle': 'owner'},
      2: {'id': 2, 'kind': 'agent', 'display_name': 'Worker', 'handle': 'worker'},
    }

    def run_case(title, project_name, duration_sec, turns, stage='build', extra=(), status='done'):
      msgs = [{'id': 1, 'sender_id': 1, 'created_at': b, 'body': title, 'reply_to_id': None}]
      delivs = []
      entries = []
      mid = 2
      did = 1
      eid = 1
      for t0, t1 in turns:
        req_id = mid
        rep_id = mid + 1
        mid += 2
        msgs.append({'id': req_id, 'sender_id': 1, 'created_at': b + t0, 'body': f'step {eid}', 'reply_to_id': None})
        msgs.append({'id': rep_id, 'sender_id': 2, 'created_at': b + t1, 'body': f'done {eid}', 'reply_to_id': req_id})
        delivs.append({'id': did, 'message_id': req_id, 'recipient_id': 2, 'created_at': b + t0, 'claimed_at': b + t0 + 10, 'delivered_at': b + t0 + 15})
        did += 1
        entries.append({
          'id': eid, 'task_id': 1, 'kind': 'milestone', 'stage': stage, 'verdict': None, 'summary': f'Update {eid}',
          'created_at': b + t1, 'actor': principals[2], 'workers': [principals[2]], 'source_message_id': rep_id,
        })
        eid += 1
      end_ts = b + duration_sec
      entries.extend(extra)
      return compute_gantt_timeline(
        task={
          'id': 1, 'project_id': 1, 'project_name': project_name, 'title': title,
          'status': status, 'created_at': b, 'completed_at': end_ts if status == 'done' else None, 'updated_at': end_ts,
          'created_by_principal_id': 1,
        },
        origin=msgs[0], entries=entries, metrics=[], now=end_ts,
        messages=msgs, deliveries=delivs, principals=principals,
      )

    # 1. A general task (4 days -> 10800s threshold): 2h gap does NOT fold; the long tail folds. Three plain lanes.
    g_w1 = run_case('Write research paper draft', 'Papers', 4 * 86400, [(0, 300), (7500, 7800), (4 * 86400 - 300, 4 * 86400)])
    self.assertEqual(g_w1['schema_version'], 3)
    self.assertEqual(g_w1['view']['template'], 'general')
    self.assertEqual(g_w1['view']['stage_labels']['spec'], 'Explore')
    self.assertEqual(g_w1['view']['stage_labels']['build'], 'Work')
    self.assertEqual(g_w1['view']['stage_labels']['review'], 'Review')
    self.assertEqual(g_w1['window']['fold_min_sec'], 10800)
    self.assertEqual(len(g_w1['window']['folds']), 1)
    self.assertEqual(g_w1['status_badge'], {'tone': 'done', 'text': 'Done'})
    self.assertEqual({m['kind'] for m in g_w1['markers']}, {'open', 'done'})
    wk1 = {k['key']: k for k in g_w1['kpis']}
    self.assertIn('open_to_done', wk1)
    self.assertNotIn('gate_to_live', wk1)
    self.assertEqual(wk1['creation_work']['label'], 'Work time')
    self.assertEqual(g_w1['lanes'][0]['label'], 'Work')
    dump_w1 = json.dumps(g_w1)
    for banned in ('Shipped', 'No holds', 'No gate recorded', 'Release gate', 'Gate', 'Deploy'):
      self.assertNotIn(banned, dump_w1)

    # Boundary: 7200s (< 10800) does NOT fold, 14400s (>= 10800) DOES fold.
    g_w2 = run_case('Write research paper draft', 'Papers', 4 * 86400, [(0, 300), (7500, 7800), (22200, 22500)])
    self.assertEqual(g_w2['window']['fold_min_sec'], 10800)
    self.assertFalse(any(f['start'] < b + 7500 for f in g_w2['window']['folds']))
    self.assertTrue(any(abs(f['start'] - (b + 7800)) < 5 and abs(f['end'] - (b + 22200)) < 5 for f in g_w2['window']['folds']))

    # Words never decide: software-sounding and domain-sounding titles stay general without a software fact.
    for title in ('Build HPT lecture slides', 'Fix server bug in the Legatus connector', 'Server outage runbook', 'Deep research survey',
                  'Coordinate team trip'):
      g = run_case(title, 'Anything', 3600, [(0, 300)])
      self.assertEqual(g['view']['template'], 'general', title)
      self.assertEqual({k['key']: k for k in g['kpis']}['creation_work']['label'], 'Work time', title)
      self.assertEqual(g['status_badge'], {'tone': 'done', 'text': 'Done'}, title)

    # A bare release or test stage posted by hand is not a software fact and never a shipment.
    for bare_stage in ('release', 'qa'):
      g_bare = run_case('Write manuscript', 'Papers', 3600, [(0, 300)], stage=bare_stage)
      self.assertEqual(g_bare['view']['template'], 'general', bare_stage)
      self.assertEqual(g_bare['status_badge'], {'tone': 'done', 'text': 'Done'}, bare_stage)
      dump_bare = json.dumps(g_bare)
      for banned in ('Shipped', 'Release gate', 'Live', 'Release', 'Test'):
        self.assertNotIn(banned, dump_bare, bare_stage)
      self.assertNotIn('gate_to_live', {k['key'] for k in g_bare['kpis']})
      if bare_stage == 'release':      # a hand-posted release stage names no bar; the turn is a neutral update
        self.assertEqual(g_bare['lanes'], [])
        self.assertEqual(g_bare['coordination']['count'], 1)

    # Spec-stage turns: 'Explore' on general tasks, 'Plan' on software tasks.
    g_gen_spec = run_case('Research static frameworks', 'Research', 1800, [(0, 300), (600, 900)], stage='spec')
    self.assertEqual(g_gen_spec['view']['template'], 'general')
    self.assertEqual(g_gen_spec['lanes'][0]['label'], 'Explore')
    self.assertEqual([sp['label'] for sp in g_gen_spec['lanes'][0]['spans']], ['Explore', 'Explore v2'])
    g_sw_spec = run_case('Plan server endpoint', 'Backend', 1800, [(0, 300), (600, 900)], stage='spec', extra=[{
      'id': 91, 'kind': 'note', 'stage': 'build', 'verdict': None, 'summary': 'Committed', 'created_at': b + 910,
      'actor': principals[2], 'workers': [principals[2]], 'artifact_refs': {'commit': 'def5678'}}])
    self.assertEqual(g_sw_spec['view']['template'], 'software')
    self.assertEqual(g_sw_spec['lanes'][0]['label'], 'Plan')
    self.assertEqual([sp['label'] for sp in g_sw_spec['lanes'][0]['spans']], ['Plan', 'Plan v2'])

    # A commit reference is a software fact: the Plan / Build / Review / Test / Release labels, still not shipped.
    g_code = run_case('Fix server bug', 'Backend', 3600, [(0, 300)], extra=[{
      'id': 90, 'kind': 'note', 'stage': 'build', 'verdict': None, 'summary': 'Pushed', 'created_at': b + 310,
      'actor': principals[2], 'workers': [principals[2]], 'artifact_refs': {'commit': 'abc1234'}}])
    self.assertEqual(g_code['view']['template'], 'software')
    self.assertEqual(g_code['view']['stage_labels'], {'spec': 'Plan', 'build': 'Build', 'review': 'Review', 'qa': 'Test',
                                                       'release': 'Release', 'blocked': 'Blocked', 'other': 'Other'})
    self.assertEqual(g_code['lanes'][0]['label'], 'Build')
    self.assertEqual(g_code['status_badge'], {'tone': 'done', 'text': 'Done'})
    self.assertNotIn('Release gate', {m['text'] for m in g_code['markers']})
    self.assertFalse(g_code['view']['has_release'])

    # Idle time is clamped to the headline span: a message days after completion adds no idle to 'Open to done'.
    g_tail = run_case('Coordinate team trip', 'General', 3600, [(0, 300), (3 * 86400, 3 * 86400 + 300)])
    tail_k = {k['key']: k for k in g_tail['kpis']}
    self.assertTrue(g_tail['window']['folds'] and g_tail['window']['folds'][-1]['end'] > b + 3600)  # a real late fold exists
    self.assertEqual(tail_k['open_to_done']['value_sec'], 3600)
    self.assertLessEqual(tail_k['open_to_done']['idle_sec'], tail_k['open_to_done']['value_sec'])

  def test_gantt_v3_release_records_and_templates_are_decided_by_facts(self):
    from lyra_server import timeline as T
    record = {'kind': 'milestone', 'stage': 'release', 'verdict': 'shipped', 'artifact_refs': {'tag': 'live-1', 'commit': 'abc1234'}}
    self.assertTrue(T._is_release_record(record))
    self.assertTrue(T._is_release_record({**record, 'verdict': 'rolled_back'}))
    self.assertTrue(T._is_release_record({**record, 'artifact_refs': {'commit': 'abc1234'}}))
    # The row a status save to done writes (stage release, verdict shipped) is a status row, not a release.
    self.assertFalse(T._is_release_record({'kind': 'status_change', 'stage': 'release', 'verdict': 'shipped', 'artifact_refs': None}))
    self.assertFalse(T._is_release_record({**record, 'kind': 'status_change'}))
    # Written by hand without a tag or a commit: not a record for a viewer who can see references ...
    self.assertFalse(T._is_release_record({**record, 'artifact_refs': None}))
    self.assertFalse(T._is_release_record({**record, 'artifact_refs': {'attachment_ids': [3]}}))
    # ... but a guest's entries have their references removed, so for them the milestone itself has to do.
    self.assertTrue(T._is_release_record({**record, 'artifact_refs': None}, need_ref=False))
    self.assertFalse(T._is_release_record({**record, 'verdict': 'passed'}))
    self.assertFalse(T._is_release_record({**record, 'stage': 'qa'}))
    # The template: facts only.
    self.assertEqual(T._fact_template([], []), 'general')
    self.assertEqual(T._fact_template([{'kind': 'note', 'artifact_refs': {'attachment_ids': [1]}}], []), 'general')
    self.assertEqual(T._fact_template([{'kind': 'note', 'artifact_refs': {'branch': 'tasks/1-x'}}], []), 'software')
    self.assertEqual(T._fact_template([{'kind': 'note', 'artifact_refs': {'tag': 'v1'}}], []), 'software')
    self.assertEqual(T._fact_template([record], []), 'software')
    self.assertEqual(T._fact_template([], [{'id': 1, 'state': 'passed'}]), 'software')

  def test_gantt_v2_worker_metadata_cache_invalidation_and_guest_redaction(self):
    clear_gantt_cache()
    o = self.owner()
    proj, _pm, dev, qa = self._setup_project(o, 'wmeta')
    guest = self._enroll_guest(o, 'g_wmeta', project_ids=[proj['id']])
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {
      'title': 'Fix build bug',
      'assignee_ids': [dev.pid, qa.pid],
    })['task']
    tid = task['id']
    tcid = task['conversation_id']

    def claim_and_reply(agent, msg_id, body):
      cl = self.api(agent, 'POST', 'deliveries/claim?wait=0')
      self.api(agent, 'POST', f"deliveries/{cl['lease_id']}/delivered")
      self.clock.advance(45)
      return self.api(agent, 'POST', f'conversations/{tcid}/messages', {'body': body, 'reply_to_id': msg_id})['message']

    m1 = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{dev.handle} implement fix'})['message']
    r1 = claim_and_reply(dev, m1['id'], 'Implemented fix')
    self.api(dev, 'POST', f'tasks/{tid}/history', {'stage': 'build', 'summary': 'Built', 'source_message_id': r1['id']})

    m2 = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{qa.handle} verify fix'})['message']
    r2 = claim_and_reply(qa, m2['id'], 'Verified **PASS**')
    self.api(qa, 'POST', f'tasks/{tid}/history', {'stage': 'review', 'verdict': 'approved', 'summary': 'Reviewed', 'source_message_id': r2['id']})

    now = self.clock()
    with self.app.db.tx() as c:
      pool_id = c.execute(
        "INSERT INTO pools(provider, label, reporter_principal_id, created_at) VALUES ('openai', 'Pool Q', ?, ?)",
        (qa.pid, now),
      ).lastrowid
      c.execute('UPDATE principals SET pool_id=? WHERE id=?', (pool_id, qa.pid))
      # dev: presence.status overrides agent_model_config
      c.execute(
        "INSERT OR REPLACE INTO presence(principal_id, provider, status, online, last_checkin_at) VALUES (?, 'anthropic', ?, 1, ?)",
        (dev.pid, json.dumps({'model': 'claude-opus-4-6', 'effort': 'high'}), now),
      )
      c.execute(
        "INSERT OR REPLACE INTO agent_model_config(principal_id, request_id, desired_model, desired_effort, "
        "apply_when, status, requested_at, updated_at, confirmed_model, confirmed_effort, applied_model, applied_effort) "
        "VALUES (?, 'mc_dev', 'claude-sonnet-4-6', 'medium', 'turn_end', 'applied', ?, ?, 'claude-sonnet-4-6', 'medium', 'claude-haiku-4-5', 'low')",
        (dev.pid, now, now),
      )
      # qa: pools.provider fallback + confirmed_model precedence without effort
      c.execute(
        "INSERT OR REPLACE INTO presence(principal_id, provider, status, online, last_checkin_at) VALUES (?, NULL, '{}', 1, ?)",
        (qa.pid, now),
      )
      c.execute(
        "INSERT OR REPLACE INTO agent_model_config(principal_id, request_id, desired_model, desired_effort, "
        "apply_when, status, requested_at, updated_at, confirmed_model, confirmed_effort, applied_model, applied_effort) "
        "VALUES (?, 'mc_qa', 'gpt-5.4', NULL, 'turn_end', 'applied', ?, ?, 'gpt-5.4', NULL, 'gpt-5.3', 'low')",
        (qa.pid, now, now),
      )

    ot1 = self.api(o, 'GET', f'tasks/{tid}/timeline')
    by_id1 = {p['id']: p for ln in ot1['gantt']['lanes'] for p in ln['people']}
    self.assertEqual((by_id1[dev.pid].get('provider'), by_id1[dev.pid].get('model'), by_id1[dev.pid].get('effort')),
                     ('anthropic', 'claude-opus-4-6', 'high'))
    self.assertEqual((by_id1[qa.pid].get('provider'), by_id1[qa.pid].get('model'), by_id1[qa.pid].get('effort')),
                     ('openai', 'gpt-5.4', None))
    owner_pid = task['created_by_principal_id']
    self.assertIn(owner_pid, by_id1)
    self.assertTrue(all(k not in by_id1[owner_pid] for k in ('provider', 'model', 'effort')))
    span_actors = [sp.get('actor_id') for ln in ot1['gantt']['lanes'] for sp in ln['spans']]
    self.assertIn(dev.pid, span_actors)
    self.assertIn(qa.pid, span_actors)

    # Updating presence.status or confirmed_model must bust the timeline cache immediately.
    with self.app.db.tx() as c:
      c.execute(
        'UPDATE presence SET status=? WHERE principal_id=?',
        (json.dumps({'model': 'claude-sonnet-4-7', 'effort': 'medium'}), dev.pid),
      )
      c.execute(
        "UPDATE agent_model_config SET confirmed_model='gpt-5.5', confirmed_effort='high' WHERE principal_id=?",
        (qa.pid,),
      )
    ot2 = self.api(o, 'GET', f'tasks/{tid}/timeline')
    by_id2 = {p['id']: p for ln in ot2['gantt']['lanes'] for p in ln['people']}
    self.assertEqual((by_id2[dev.pid].get('model'), by_id2[dev.pid].get('effort')), ('claude-sonnet-4-7', 'medium'))
    self.assertEqual((by_id2[qa.pid].get('model'), by_id2[qa.pid].get('effort')), ('gpt-5.5', 'high'))

    # Guest response strips all worker metadata and never leaks provider/model/effort.
    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    gt_dump = json.dumps(gt['gantt'])
    for leak in ('anthropic', 'openai', 'claude-sonnet-4-7', 'claude-opus-4-6', 'gpt-5.5', 'gpt-5.4', 'effort'):
      self.assertNotIn(leak, gt_dump)
    for ln in gt['gantt']['lanes']:
      for p in ln['people']:
        self.assertTrue(set(p.keys()) <= {'id', 'display_name', 'handle', 'kind', 'avatar'})


# --- Task #263 Batch A: facts decide, prose never makes a release -------------------------------------------------------

H = 3600.0
B263 = 1796900000.0


def _person(pid, handle, name=None, kind='agent', role=None):
  return {'id': pid, 'kind': kind, 'handle': handle, 'display_name': name or handle.title(), 'avatar': None, 'status': 'admitted',
          'role': role}


# A Task #262-shaped history: a planning turn that talks about deploy/release.py and a release gate, builds that talk about a
# Tier 1 backup before deploy, a code review that mentions the backup, QA, Newton running the two real releases, and the PM
# coordinating and closing. (hours from the start: trigger, claim, reply)
P263 = {i: _person(i, h, n, k, r) for i, h, n, k, r in (
  (9, 'owner', 'Owner', 'owner', None), (2, 'gem', 'Gem', 'agent', 'consul'), (20, 'daniela', None, 'agent', None),
  (30, 'dennis', None, 'agent', None), (31, 'elon', None, 'agent', None), (32, 'tesla', None, 'agent', None),
  (40, 'newton', None, 'agent', None))}
TURNS263 = [
  (10, 9, 2, 11, 'Assigned the work to Daniela and moved the task to planning.', 0.00, 0.01, 0.10),
  (12, 2, 20, 13, 'Plan for batches A to C. Release goes through deploy/release.py with a release gate after each batch; '
                  'Tier 1 changes need a database backup first.', 0.10, 0.11, 1.40),
  (14, 20, 30, 15, 'Batch A built and pushed. Tier 1: take the database backup before deploy, then run the full E2E.', 1.40, 1.42, 4.00),
  (16, 30, 31, 17, 'Code review done. Reminder: backup before deploy.', 4.00, 4.02, 5.00),
  (18, 31, 32, 19, 'Tests are green on the exact tip, ready for the release gate.', 5.00, 5.02, 6.00),
  (20, 32, 40, 21, 'Deployed live-20261211-262-1 and verified the health check.', 6.00, 6.02, 6.30),
  (22, 40, 30, 23, 'Batch B built and pushed. Deploy needs no backup, repo only.', 6.30, 6.32, 9.00),
  (24, 30, 31, 25, 'Ready to deploy.', 9.00, 9.02, 9.60),
  (26, 31, 32, 27, 'Ready for the release gate.', 9.60, 9.62, 10.20),
  (28, 32, 40, 29, 'Deployed live-20261211-262-2 after the backup; E2E green.', 10.20, 10.22, 10.55),
  (30, 40, 2, 31, 'Batch A2 is live. Approved, closing out the stage. Deployed everything through live-20261211-262-4.', 10.55, 10.57, 12.30),
]


def history_262(done=False, closeout_row=False):
  messages = [{'id': 10, 'sender_id': 9, 'recipient_id': None, 'body': 'Please plan push-triggered fast CI.', 'reply_to_id': None,
               'created_at': B263}]
  deliveries, attempts = [], []
  did = 100
  for trig, sender, rcpt, rid, text, t_trig, t_claim, t_reply in TURNS263:
    if trig != 10:
      messages.append({'id': trig, 'sender_id': sender, 'recipient_id': None, 'body': 'handoff', 'reply_to_id': None,
                       'created_at': B263 + t_trig * H})
    messages.append({'id': rid, 'sender_id': rcpt, 'recipient_id': None, 'body': text, 'reply_to_id': trig, 'created_at': B263 + t_reply * H})
    deliveries.append({'id': did, 'message_id': trig, 'recipient_id': rcpt, 'state': 'delivered', 'created_at': B263 + t_trig * H,
                       'delivered_at': B263 + t_claim * H})
    attempts.append({'id': did, 'message_id': trig, 'recipient_id': rcpt, 'delivery_id': did, 'claimed_at': B263 + t_claim * H,
                     'outcome': 'delivered', 'outcome_at': B263 + t_claim * H})
    did += 1
  entries = []

  def row(i, kind, status, stage, verdict, t, actor, workers=None, src=None, refs=None, inferred=False, posted=True):
    # The shape the history read returns: a card move is kind 'status' like a posted status line, but posted is False and the
    # save has stored the stage it inferred (so stage_inferred is False too).
    entries.append({'id': i, 'kind': kind, 'status': status, 'stage': stage, 'verdict': verdict, 'created_at': B263 + t * H,
                    'source_message_id': src, 'actor': P263[actor], 'workers': [P263[w] for w in (workers or [actor])],
                    'artifact_refs': refs, 'stage_inferred': inferred, 'posted': posted, 'summary': ''})
  row(1, 'created', 'planning', 'kickoff', None, 0.0, 2, posted=False)                # the PM created the task
  row(2, 'status', 'planning', 'spec', None, 0.1, 2, [2], posted=False)               # the PM's card moves
  row(3, 'status', 'in_progress', 'build', None, 1.4, 2, [2], posted=False)
  row(4, 'milestone', 'in_review', 'review', 'approved', 4.5, 31, [31], src=17)      # explicit rows the workers posted
  row(5, 'milestone', 'in_review', 'qa', 'passed', 5.5, 32, [32], src=19)
  row(6, 'milestone', 'in_progress', 'release', 'shipped', 6.25, 40, [40], refs={'tag': 'live-20261211-262-1', 'commit': 'a1b2c3d4e5f6'})
  row(7, 'milestone', 'in_progress', 'release', 'shipped', 10.5, 40, [40], refs={'tag': 'live-20261211-262-2', 'commit': 'b2c3d4e5f6a1'})
  task = {'id': 262, 'project_id': 1, 'title': 'Push-triggered zero-token fast CI', 'status': 'in_progress', 'created_at': B263,
          'completed_at': None, 'updated_at': B263 + 12.3 * H}
  if done:
    task.update(status='done', completed_at=B263 + 12.35 * H, updated_at=B263 + 12.35 * H)
    row(8, 'status', 'done', 'release', 'shipped', 12.35, 2, [2], posted=False)     # the closeout a status save writes
  elif closeout_row:
    row(8, 'status', 'in_progress', 'release', 'shipped', 12.35, 2, [2], posted=False)
  return task, entries, messages, deliveries, attempts


class Task263TimelineFactTests(unittest.TestCase):
  def gantt(self, **over):
    task, entries, messages, deliveries, attempts = history_262(**{k: over.pop(k) for k in ('done', 'closeout_row') if k in over})
    before = copy.deepcopy(entries)
    g = compute_gantt_timeline(task, None, entries, {}, B263 + 12.4 * H, messages=messages, deliveries=deliveries, attempts=attempts,
                               principals=P263, coordinator_ids=over.pop('coordinator_ids', {2, 9}), **over)
    self.assertEqual(entries, before, 'computing the timeline must not write to the entries it was given')
    return g

  def people(self, lane):
    return [p['handle'] for p in lane['people']]

  def test_task_262_only_newton_is_in_release_and_deploy_by_and_the_task_is_not_shipped(self):
    g = self.gantt()
    lanes = {ln['stage']: ln for ln in g['lanes']}
    self.assertEqual(g['view']['template'], 'software')
    self.assertEqual([ln['label'] for ln in g['lanes']], ['Plan', 'Build', 'Review', 'Test', 'Release'])
    self.assertEqual(self.people(lanes['release']), ['newton'])
    self.assertEqual([(sp['label'], sp['verdict'], sp['source']) for sp in lanes['release']['spans']],
                     [('Shipped', 'shipped', 'record')] * 2)
    self.assertEqual([sp['ref'] for sp in lanes['release']['spans']], ['live-20261211-262-1', 'live-20261211-262-2'])
    # Planning, building, review and test talk about deploy and the release gate: none of it makes a release bar.
    self.assertEqual(self.people(lanes['spec']), ['daniela', 'owner'])          # the Owner's messages are dots on the first lane
    self.assertEqual(self.people(lanes['build']), ['dennis'])
    self.assertEqual(self.people(lanes['review']), ['elon'])
    self.assertEqual(self.people(lanes['qa']), ['tesla'])
    kpis = {k['key']: k for k in g['kpis']}
    self.assertEqual(kpis['gate_to_live']['sub'], 'Deploy by Newton · 2 releases')
    # Deploy time: Newton's own turns up to each release record: (6.25 - 6.02) h + (10.5 - 10.22) h = 30 m 36 s.
    self.assertEqual(kpis['gate_to_live']['value_sec'], round((6.25 - 6.02) * H) + round((10.5 - 10.22) * H))
    self.assertEqual(g['status_badge'], {'tone': 'active', 'text': 'In progress · 2 shipped'})
    self.assertIn('open_to_now', kpis)
    self.assertNotIn('open_to_live', kpis)
    texts = [m['text'] for m in g['markers']]
    self.assertNotIn('Release gate', texts)
    self.assertEqual([m['text'] for m in g['markers'] if m['kind'] == 'live'],
                     ['Shipped · live-20261211-262-1', 'Shipped · live-20261211-262-2'])
    self.assertEqual(g['markers'][-1]['kind'], 'now')
    self.assertTrue(g['view']['has_release'])
    self.assertTrue(all(sp['source'] in PROVENANCE for ln in g['lanes'] for sp in ln['spans']))
    # No internal vocabulary anywhere in the payload.
    dump = json.dumps(g)
    for banned in ('Gate', 'Go-ahead', 'QA Pass', 'QA Hold', 'Server QA', 'Phone QA', 'Browser QA', 'Kickoff', 'CR v2', 'Deploy ·'):
      self.assertNotIn(banned, dump)

  def test_task_262_the_pm_is_coordination_and_never_touches_a_duration(self):
    g = self.gantt()
    co = g['coordination']
    self.assertEqual([p['handle'] for p in co['people']], ['gem'])
    self.assertEqual((co['count'], [sp['label'] for sp in co['spans']]), (2, ['Update', 'Update']))
    for ln in g['lanes']:
      self.assertNotIn('gem', self.people(ln))
      self.assertTrue(all(sp['actor_id'] != 2 for sp in ln['spans']))
    # Without the coordinator list the same history has no coordination block and puts the PM on a lane (old callers).
    plain = self.gantt(coordinator_ids=())
    self.assertNotIn('coordination', plain)
    # Build time is the builders' own: 2.58 h + 2.68 h, whatever the PM wrote.
    self.assertEqual({k['key']: k for k in g['kpis']}['creation_work']['value_sec'], round((4.0 - 1.42) * H) + round((9.0 - 6.32) * H))

  def test_task_262_once_done_it_is_shipped_and_an_inferred_closeout_row_alone_is_not(self):
    g = self.gantt(done=True)
    self.assertEqual(g['status_badge'], {'tone': 'live', 'text': 'Shipped'})
    kpis = {k['key']: k for k in g['kpis']}
    self.assertEqual(kpis['open_to_live']['value_sec'], round(10.5 * H))           # to the last release record
    self.assertEqual(g['markers'][-1]['kind'], 'done')
    # An in-progress task whose only "shipped" row is a status save's closeout is not shipped.
    inferred = self.gantt(closeout_row=True)
    self.assertEqual(inferred['status_badge'], {'tone': 'active', 'text': 'In progress · 2 shipped'})   # the two real records only
    task, entries, messages, deliveries, attempts = history_262()
    only_closeout = [e for e in entries if e['kind'] != 'milestone' or e['stage'] != 'release'] + [
      {'id': 99, 'kind': 'status', 'posted': False, 'status': 'done', 'stage': 'release', 'verdict': 'shipped', 'created_at': B263 + 12.35 * H,
       'actor': P263[2], 'workers': [P263[2]], 'artifact_refs': None}]
    done_task = {**task, 'status': 'done', 'completed_at': B263 + 12.35 * H}
    g2 = compute_gantt_timeline(done_task, None, only_closeout, {}, B263 + 12.4 * H, messages=messages, deliveries=deliveries,
                                attempts=attempts, principals=P263, coordinator_ids={2, 9})
    self.assertEqual(g2['status_badge'], {'tone': 'done', 'text': 'Done'})
    self.assertNotIn('release', [ln['stage'] for ln in g2['lanes']])
    self.assertNotIn('gate_to_live', {k['key'] for k in g2['kpis']})
    self.assertFalse(g2['view']['has_release'])

  def test_coordinators_are_hands_on_for_build_rework_and_test_rows_and_for_verdictless_plan_or_review_rows(self):
    task, entries, messages, deliveries, attempts = history_262()
    # The PM approves the plan with a posted row (a decision: coordination) ...
    approval = {'id': 50, 'kind': 'milestone', 'status': 'planning', 'stage': 'spec', 'verdict': 'approved', 'created_at': B263 + 1.3 * H,
                'source_message_id': None, 'actor': P263[2], 'workers': [P263[2]], 'artifact_refs': None}
    def lanes_of(extra):
      g = compute_gantt_timeline(task, None, entries + [extra], {}, B263 + 12.4 * H, messages=messages, deliveries=deliveries,
                                 attempts=attempts, principals=P263, coordinator_ids={2, 9})
      return {ln['stage']: [p['handle'] for p in ln['people']] for ln in g['lanes']}
    self.assertNotIn('gem', [h for hs in lanes_of(approval).values() for h in hs])
    # ... a plan row with no verdict means they wrote that plan, and a real build row means they built.
    self.assertIn('gem', lanes_of({**approval, 'id': 51, 'verdict': None, 'created_at': B263 + 12.0 * H})['spec'])
    lanes = lanes_of({**approval, 'id': 52, 'stage': 'build', 'verdict': None, 'created_at': B263 + 12.0 * H})
    self.assertIn('gem', lanes['build'])
    self.assertNotIn('gem', lanes['release'])
    # An explicit row cites the reply it is about: it belongs to that reply's author, whoever posted it.
    by_owner = {'id': 53, 'kind': 'milestone', 'status': 'in_progress', 'stage': 'build', 'verdict': None, 'created_at': B263 + 12.0 * H,
                'source_message_id': 15, 'actor': P263[9], 'workers': [P263[9]], 'artifact_refs': None}
    lanes = lanes_of(by_owner)
    self.assertEqual(lanes['build'], ['dennis'])

  def test_a_card_move_is_not_a_posted_row_whatever_it_is_called_and_a_posted_status_line_is(self):
    from lyra_server import timeline as T
    move = {'kind': 'status', 'posted': False, 'stage': 'spec', 'stage_inferred': False, 'verdict': None}
    self.assertFalse(T._is_posted(move))
    self.assertTrue(T._is_posted({**move, 'posted': True}))           # the same row, hand-posted as a status line
    for kind in ('milestone', 'note', 'status'):                       # no flag: the kind decides
      self.assertTrue(T._is_posted({'kind': kind}))
    for kind in ('created', 'status_change', 'assignees', 'handoff', 'blocked'):
      self.assertFalse(T._is_posted({'kind': kind}))
    # The PM's two card moves carry a stored stage and no inferred flag. As posted rows they would make her hands-on
    # (Plan, then Work, her usual stage); as card moves they name nobody and her replies stay in coordination.
    task, entries, messages, deliveries, attempts = history_262()
    moved = [{**e, 'posted': True} if e['id'] in (2, 3) else e for e in entries]
    def pm_lane(rows):
      g = compute_gantt_timeline(task, None, rows, {}, B263 + 12.4 * H, messages=messages, deliveries=deliveries, attempts=attempts,
                                 principals=P263, coordinator_ids={2, 9})
      return ('gem' in [p['handle'] for ln in g['lanes'] for p in ln['people']], (g.get('coordination') or {}).get('count', 0))
    self.assertEqual(pm_lane(entries), (False, 2))                     # card moves: coordination, nobody on a lane
    self.assertEqual(pm_lane(moved), (True, 0))                        # the same rows posted by hand: hands-on

  def test_opening_line_verdicts_in_three_languages_and_the_neutral_fallback(self):
    b = 1700000000.0
    owner, rev, worker, boss = _person(1, 'owner', 'Owner', 'owner'), _person(2, 'rev'), _person(3, 'wrk'), _person(4, 'boss')
    principals = {p['id']: p for p in (owner, rev, worker, boss)}
    bodies = [
      ('Approved. Looks clean.', 'approved', True), ('**PASS** all green', 'approved', True), ('Verdict: CHANGES REQUESTED: fix the clamp', 'changes_requested', True),
      ('Failed: two checks', 'changes_requested', True), ('通过，没有问题', 'approved', True), ('不通过：需要修改', 'changes_requested', True),
      ('承認します', 'approved', True), ('修正が必要です', 'changes_requested', True),
      # Not declarations: a mention of the word further in, a quote, a code fence, a handoff request.
      ('The plan was approved by someone else.', None, False), ('> Approved earlier', None, False), ('```\nApproved\n```', None, False),
      ('@boss Ready for review, please take over', None, False), ('Thanks! Approved.', None, False),
      ('@boss approved by me, please take over', 'approved', True), ('@boss, HOLD on the clamp', 'changes_requested', True),
    ]
    messages = [{'id': 1, 'sender_id': 1, 'recipient_id': None, 'body': 'start', 'reply_to_id': None, 'created_at': b}]
    deliveries, entries, mid = [], [], 10
    for i, (body, want, _) in enumerate(bodies):
      t0 = b + 100 + i * 4000
      messages.append({'id': mid, 'sender_id': 1, 'recipient_id': None, 'body': 'review please', 'reply_to_id': None, 'created_at': t0})
      messages.append({'id': mid + 1, 'sender_id': 2, 'recipient_id': None, 'body': body, 'reply_to_id': mid, 'created_at': t0 + 600})
      deliveries.append({'id': 100 + i, 'message_id': mid, 'recipient_id': 2, 'state': 'delivered', 'created_at': t0, 'delivered_at': t0 + 5})
      mid += 2
    entries.append({'id': 1, 'kind': 'milestone', 'status': 'in_review', 'stage': 'review', 'verdict': None, 'created_at': b + 50,
                    'actor': rev, 'workers': [rev], 'source_message_id': None, 'artifact_refs': None})
    g = compute_gantt_timeline({'id': 5, 'project_id': 1, 'title': 'Review round', 'status': 'in_review', 'created_at': b},
                               None, entries, {}, b + 100 + len(bodies) * 4000 + 900, messages=messages, deliveries=deliveries,
                               principals=principals, coordinator_ids={4})
    spans = sorted((sp for ln in g['lanes'] for sp in ln['spans']), key=lambda sp: sp['start'])
    self.assertEqual(len(spans), len(bodies))
    for sp, (body, want, inferred) in zip(spans, bodies):
      self.assertEqual((sp['verdict'], sp['inferred']), (want, inferred), body)
      self.assertEqual(sp['source'], 'text' if want else 'activity', body)
    # Uncertain turns (the task is done, no row, no usual stage) are neutral and sit outside the durations.
    done = {'id': 6, 'project_id': 1, 'title': 'Closed', 'status': 'done', 'created_at': b, 'completed_at': b + 9000}
    msgs = [{'id': 1, 'sender_id': 1, 'recipient_id': None, 'body': 'x', 'reply_to_id': None, 'created_at': b}]
    dl = []
    for i, (who, body) in enumerate(((3, 'Done, thanks'), (3, '@boss please look at this'), (4, 'Noted'), (3, '交接给 boss'))):
      t0 = b + 100 + i * 500
      msgs += [{'id': 10 + 2 * i, 'sender_id': 1, 'recipient_id': None, 'body': 'ping', 'reply_to_id': None, 'created_at': t0},
               {'id': 11 + 2 * i, 'sender_id': who, 'recipient_id': None, 'body': body, 'reply_to_id': 10 + 2 * i, 'created_at': t0 + 60}]
      dl.append({'id': 200 + i, 'message_id': 10 + 2 * i, 'recipient_id': who, 'state': 'delivered', 'created_at': t0, 'delivered_at': t0 + 5})
    g2 = compute_gantt_timeline(done, None, [], {}, b + 9500, messages=msgs, deliveries=dl, principals=principals, coordinator_ids={4})
    self.assertEqual(g2['lanes'], [])
    self.assertEqual([sp['label'] for sp in g2['coordination']['spans']], ['Work', 'Handoff', 'Update', 'Handoff'])
    self.assertEqual(g2['data_source'], 'hybrid')

  def test_chat_only_reviewers_and_testers_are_placed_by_the_verdict_they_open_with(self):
    b = 1700000000.0
    P = {i: _person(i, h, kind=k) for i, h, k in ((1, 'owner', 'owner'), (2, 'pm', 'agent'), (30, 'dennis', 'agent'), (31, 'elon', 'agent'),
                                                   (32, 'tesla', 'agent'), (33, 'rev', 'agent'), (34, 'tj', 'agent'), (35, 'tc', 'agent'),
                                                   (36, 'rj', 'agent'))}
    # The card says in progress and nobody posted a stage row: every turn has only the status to go on.
    moves = [{'id': 1, 'kind': 'status', 'posted': False, 'status': 'planning', 'stage': 'spec', 'stage_inferred': False, 'verdict': None,
              'created_at': b + 5, 'actor': P[2], 'workers': [P[2]], 'artifact_refs': None},
             {'id': 2, 'kind': 'status', 'posted': False, 'status': 'in_progress', 'stage': 'build', 'stage_inferred': False, 'verdict': None,
              'created_at': b + 60, 'actor': P[2], 'workers': [P[2]], 'artifact_refs': None},
             # a commit reference makes it a software task, so Test is its own lane (as on the real tasks)
             {'id': 3, 'kind': 'note', 'posted': True, 'status': 'in_progress', 'stage': None, 'stage_inferred': True, 'verdict': None,
              'created_at': b + 70, 'actor': P[30], 'workers': [P[30]], 'artifact_refs': {'commit': 'abc1234'}}]
    # (replier, opening of the reply, lane, verdict, source)
    turns = [
      (30, 'Batch built and pushed. Ready for review, QA and deploy after the backup.', 'build', None, 'activity'),
      (31, '@dennis PASS on `abc1234`', 'review', 'approved', 'text'),
      (31, '@dennis, HOLD on the clamp: it overflows at 390', 'review', 'changes_requested', 'text'),
      (31, 'Changes requested: the label is cut off', 'review', 'changes_requested', 'text'),
      (32, '@elon QA pass on the exact tip', 'qa', 'passed', 'text'),
      (32, 'QA hold on the phone layout', 'qa', 'failed', 'text'),
      (32, 'Tests passed: 49 of 49', 'qa', 'passed', 'text'),
      (32, 'Tests failed: two in the guest suite', 'qa', 'failed', 'text'),
      (33, '通过，可以合并', 'review', 'approved', 'text'),
      (33, '需要修改：边距不对', 'review', 'changes_requested', 'text'),
      (35, '测试通过：全部用例', 'qa', 'passed', 'text'),
      (34, 'テスト不合格です', 'qa', 'failed', 'text'),
      (36, '承認します', 'review', 'approved', 'text'),
      # Builders and handoffs stay where the status put them, whatever they say about review, QA or deploy.
      (30, 'Tests were green. Ready for CR; the deploy needs a backup first.', 'build', None, 'activity'),
      (30, 'Deploy is approved by Gem, so I am building the next batch.', 'build', None, 'activity'),
      (30, '@elon ready for review, then QA and deploy', 'build', None, 'activity'),
      (30, 'Built it and pushed.\nPASS on my own laptop, QA pass next.', 'build', None, 'activity'),
      (30, 'Deployed to the test host and verified PASS there.', 'build', None, 'activity'),
    ]
    messages = [{'id': 1, 'sender_id': 1, 'recipient_id': None, 'body': 'start', 'reply_to_id': None, 'created_at': b}]
    deliveries, expect = [], {}
    for i, (who, body, lane, verdict, source) in enumerate(turns):
      t0, mid = b + 600 + i * 1800, 10 + 2 * i
      messages += [{'id': mid, 'sender_id': 1, 'recipient_id': None, 'body': 'please', 'reply_to_id': None, 'created_at': t0},
                   {'id': mid + 1, 'sender_id': who, 'recipient_id': None, 'body': body, 'reply_to_id': mid, 'created_at': t0 + 300}]
      deliveries.append({'id': 100 + i, 'message_id': mid, 'recipient_id': who, 'state': 'delivered', 'created_at': t0, 'delivered_at': t0 + 5})
      expect[mid + 1] = (body, lane, verdict, source)
    # The PM, a coordinator, also opens with a verdict: it is still coordination.
    pm_mid = 10 + 2 * len(turns)
    t0 = b + 600 + len(turns) * 1800
    messages += [{'id': pm_mid, 'sender_id': 1, 'recipient_id': None, 'body': 'please', 'reply_to_id': None, 'created_at': t0},
                 {'id': pm_mid + 1, 'sender_id': 2, 'recipient_id': None, 'body': '@dennis PASS on the plan', 'reply_to_id': pm_mid, 'created_at': t0 + 300}]
    deliveries.append({'id': 900, 'message_id': pm_mid, 'recipient_id': 2, 'state': 'delivered', 'created_at': t0, 'delivered_at': t0 + 5})
    g = compute_gantt_timeline({'id': 7, 'project_id': 1, 'title': 'Chat only', 'status': 'in_progress', 'created_at': b}, None, moves, {},
                               t0 + 2000, messages=messages, deliveries=deliveries, principals=P, coordinator_ids={2})
    got = {sp['to_mid']: (ln['stage'], sp['verdict'], sp['source'], sp['inferred']) for ln in g['lanes'] for sp in ln['spans']}
    for reply_id, (body, lane, verdict, source) in expect.items():
      self.assertEqual(got[reply_id][:3], (lane, verdict, source), body)
      self.assertEqual(got[reply_id][3], source == 'text', body)
    self.assertEqual({sp['to_mid'] for sp in g['coordination']['spans']}, {pm_mid + 1})
    self.assertNotIn(pm_mid + 1, got)
    # Nothing in the prose about deploy, release or backup made a release, a deploy time or a shipment.
    self.assertNotIn('release', [ln['stage'] for ln in g['lanes']])
    self.assertNotIn('gate_to_live', {k['key'] for k in g['kpis']})
    self.assertEqual((g['status_badge'], g['view']['has_release']), ({'tone': 'active', 'text': 'In progress'}, False))
    self.assertEqual({lane for lane in (ln['stage'] for ln in g['lanes'])}, {'build', 'review', 'qa'})

  def test_an_opening_verdict_never_overrides_a_record_or_a_known_lane(self):
    b = 1700000000.0
    P = {i: _person(i, h, kind=k) for i, h, k in ((1, 'owner', 'owner'), (31, 'elon', 'agent'), (32, 'tesla', 'agent'), (33, 'sam', 'agent'))}
    def run(rows, who, body):
      messages = [{'id': 10, 'sender_id': 1, 'recipient_id': None, 'body': 'please', 'reply_to_id': None, 'created_at': b + 100},
                  {'id': 11, 'sender_id': who, 'recipient_id': None, 'body': body, 'reply_to_id': 10, 'created_at': b + 400}]
      deliveries = [{'id': 1, 'message_id': 10, 'recipient_id': who, 'state': 'delivered', 'created_at': b + 100, 'delivered_at': b + 105}]
      moves = [{'id': 1, 'kind': 'status', 'posted': False, 'status': 'in_progress', 'stage': 'build', 'stage_inferred': False,
                'verdict': None, 'created_at': b + 5, 'actor': P[1], 'workers': [P[1]], 'artifact_refs': None}]
      g = compute_gantt_timeline({'id': 8, 'project_id': 1, 'title': 'T', 'status': 'in_progress', 'created_at': b}, None, moves + rows, {},
                                 b + 900, messages=messages, deliveries=deliveries, principals=P)
      return [(ln['stage'], sp['verdict'], sp['source']) for ln in g['lanes'] for sp in ln['spans']]
    def row(stage, verdict, who=31, src=11):
      return {'id': 5, 'kind': 'milestone', 'posted': True, 'status': 'in_progress', 'stage': stage, 'verdict': verdict, 'stage_inferred': False,
              'created_at': b + 300, 'source_message_id': src, 'actor': P[who], 'workers': [P[who]], 'artifact_refs': None}
    # No record: the opening verdict places the turn.
    self.assertEqual(run([], 31, '@dennis PASS on tip'), [('review', 'approved', 'text')])
    # A record for the turn wins, in its lane and in its verdict.
    self.assertEqual(run([row('build', None)], 31, '@dennis PASS on tip'), [('build', None, 'record')])
    self.assertEqual(run([row('review', 'changes_requested')], 31, '@dennis PASS on tip'), [('review', 'changes_requested', 'record')])
    self.assertEqual(run([row('review', None, who=32)], 32, 'QA pass on tip'), [('review', None, 'record')])
    # A verdict inside the body, or after a line of builder talk, is not an opening.
    self.assertEqual(run([], 33, 'Built the fix.\nPASS on tip'), [('build', None, 'activity')])
    self.assertEqual(run([], 33, 'I think the plan PASS is premature'), [('build', None, 'activity')])

  def test_old_tasks_with_no_history_or_only_status_moves_stay_readable(self):
    b = 1700000000.0
    empty = compute_gantt_timeline({'id': 1, 'project_id': 1, 'title': 'Old', 'status': 'open', 'created_at': b}, None, [], {}, b + 60)
    self.assertEqual((empty['data_source'], empty['lanes'], empty['view']['template']), ('empty', [], 'general'))
    self.assertNotIn('coordination', empty)
    self.assertEqual(empty['status_badge'], {'tone': 'muted', 'text': 'Open'})
    pm, w = _person(1, 'pm'), _person(2, 'w')
    status_only = [{'id': 1, 'kind': 'status_change', 'status': 'planning', 'stage': 'spec', 'created_at': b + 10, 'actor': pm, 'workers': [pm]},
                   {'id': 2, 'kind': 'status_change', 'status': 'in_progress', 'stage': 'build', 'created_at': b + 3600, 'actor': w, 'workers': [w]},
                   {'id': 3, 'kind': 'status_change', 'status': 'done', 'stage': 'release', 'verdict': 'shipped', 'created_at': b + 7200,
                    'actor': pm, 'workers': [pm]}]
    g = compute_gantt_timeline({'id': 2, 'project_id': 1, 'title': 'Old', 'status': 'done', 'created_at': b, 'completed_at': b + 7200},
                               None, status_only, {}, b + 8000, principals={1: pm, 2: w}, coordinator_ids={1})
    self.assertEqual(g['data_source'], 'history_only')
    self.assertEqual([(ln['label'], [p['handle'] for p in ln['people']]) for ln in g['lanes']], [('Explore', []), ('Work', ['w'])])
    self.assertEqual(g['status_badge'], {'tone': 'done', 'text': 'Done'})
    self.assertIn('older tasks have no handoff times', g['footnote'])
    # A release record of an old task, nobody's turn contains it: a point on the Release lane, no invented Deploy time.
    rec = {'id': 4, 'kind': 'milestone', 'status': 'done', 'stage': 'release', 'verdict': 'shipped', 'created_at': b + 7100,
           'actor': pm, 'workers': [w], 'artifact_refs': {'tag': 'v1'}}
    g2 = compute_gantt_timeline({'id': 2, 'project_id': 1, 'title': 'Old', 'status': 'done', 'created_at': b, 'completed_at': b + 7200},
                                None, status_only + [rec], {}, b + 8000, principals={1: pm, 2: w}, coordinator_ids={1})
    release = next(ln for ln in g2['lanes'] if ln['stage'] == 'release')
    self.assertEqual([(sp['start'] == sp['end'], sp['source'], sp['ref']) for sp in release['spans']], [(True, 'record', 'v1')])
    self.assertNotIn('gate_to_live', {k['key'] for k in g2['kpis']})
    self.assertEqual(g2['status_badge'], {'tone': 'live', 'text': 'Shipped'})


class Task263TimelineDatabaseTests(ServerCase):
  """The same rules through the real routes: CI runs, the cache, guests, and who counts as a coordinator."""
  admin_guests = TimelineTests.admin_guests
  auth_guest = TimelineTests.auth_guest
  setUp = TimelineTests.setUp
  _enroll_guest = TimelineTests._enroll_guest
  _setup_project = TimelineTests._setup_project

  def _ci_runner(self, owner, project_id):
    token = self.api(owner, 'POST', 'admin/ci/reporters', {'name': 'timeline', 'project_id': project_id}, expected=201)['token']
    runner = Client(self.base, origin=None)
    runner.token = token
    return runner

  def _report(self, runner, tid, state, run_id=None, **extra):
    body = {'state': state, **extra}
    if run_id is None:
      body.update(branch=f'tasks/{tid}-ci', commit_sha='a' * 40, tree_sha='b' * 40, base_main_sha='c' * 40)
    else:
      body['run_id'] = run_id
    status, out = runner.call('POST', '/api/v1/ci/runs', body)
    self.assertIn(status, (200, 201), out)
    return out['run']

  def test_ci_runs_feed_the_test_lane_invalidate_the_cache_and_stay_away_from_guests(self):
    clear_gantt_cache()
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'g263ci')
    guest = self._enroll_guest(o, 'g263guest', project_ids=[proj['id']])
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'CI feeds the timeline', 'assignee_ids': [dev.pid]})['task']
    tid = task['id']
    runner = self._ci_runner(o, proj['id'])
    plain = self.api(o, 'GET', f'tasks/{tid}/timeline')['gantt']
    self.assertEqual((plain['view']['template'], plain['data_source']), ('general', 'history_only'))     # only its creation row

    run = self._report(runner, tid, 'running')
    self.clock.advance(30)
    live = self.api(o, 'GET', f'tasks/{tid}/timeline')['gantt']
    self.assertEqual(live['view']['template'], 'software')
    self.assertEqual(live['data_source'], 'history_only')        # the creation row, plus the CI run
    test_lane = next(ln for ln in live['lanes'] if ln['stage'] == 'qa')
    self.assertEqual(test_lane['label'], 'Test')
    self.assertEqual([(sp['label'], sp['source'], sp['ref'], sp['live'], sp['actor_id']) for sp in test_lane['spans']],
                     [('Running', 'ci', f"run #{run['id']}", True, None)])
    self._report(runner, tid, 'passed', run_id=run['id'])
    self.clock.advance(5)
    done = self.api(o, 'GET', f'tasks/{tid}/timeline')['gantt']
    self.assertEqual([(sp['label'], sp['verdict'], sp['live']) for ln in done['lanes'] if ln['stage'] == 'qa' for sp in ln['spans']],
                     [('Passed', 'passed', False)])
    # A second run changes nothing else, yet a cached copy would hide it: the CI fingerprint is part of the cache key.
    self.api(o, 'GET', f'tasks/{tid}/timeline')
    second = self._report(runner, tid, 'running')
    self._report(runner, tid, 'failed', run_id=second['id'])
    after = self.api(o, 'GET', f'tasks/{tid}/timeline')['gantt']
    self.assertEqual([sp['label'] for ln in after['lanes'] if ln['stage'] == 'qa' for sp in ln['spans']], ['Passed', 'Failed'])

    member = self.api(dev, 'GET', f'tasks/{tid}/timeline')['gantt']
    self.assertEqual([sp['source'] for ln in member['lanes'] if ln['stage'] == 'qa' for sp in ln['spans']], ['ci', 'ci'])
    # A guest never sees a CI run, not even as a hint that the task is software.
    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')['gantt']
    dump = json.dumps(gt)
    self.assertEqual(gt['view']['template'], 'general')
    self.assertNotIn('run #', dump)
    self.assertNotIn('"ci"', dump)
    self.assertNotIn('qa', [ln['stage'] for ln in gt['lanes']])

  def _claim(self, agent, mid):
    while True:
      cl = self.api(agent, 'POST', 'deliveries/claim?wait=0')
      self.assertTrue(cl.get('message'), f'message {mid} was never delivered')
      self.api(agent, 'POST', f"deliveries/{cl['lease_id']}/delivered")
      if cl['message']['id'] == mid:
        return

  def test_a_pm_card_move_through_the_save_route_names_nobody_and_her_reply_stays_coordination(self):
    clear_gantt_cache()
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'g263move')
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Card moves are not work', 'assignee_ids': [dev.pid]})['task']
    tid, tcid = task['id'], task['conversation_id']
    # The PM moves the card twice through the real save route: each stores a status_change row with an inferred stage.
    t1 = self.api(pm, 'PATCH', f'tasks/{tid}', {'status': 'planning', 'expected_version': task['version']})['task']
    self.api(pm, 'PATCH', f'tasks/{tid}', {'status': 'in_progress', 'expected_version': t1['version']})
    stored = [r['kind'] for r in self.app.db.all('SELECT kind FROM task_history WHERE task_id=? ORDER BY id', (tid,))]
    self.assertEqual(stored.count('status_change'), 2, stored)
    # The PM answers in the chat; the developer answers and posts a real status line naming their own stage.
    ask_pm = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{pm.handle} where are we?'})['message']
    self._claim(pm, ask_pm['id'])
    self.clock.advance(60)
    self.api(pm, 'POST', f'conversations/{tcid}/messages', {'body': 'Moved to in progress, Dev has it.', 'reply_to_id': ask_pm['id']})
    ask_dev = self.api(o, 'POST', f'conversations/{tcid}/messages', {'body': f'@{dev.handle} please build it'})['message']
    self._claim(dev, ask_dev['id'])
    self.clock.advance(90)
    reply = self.api(dev, 'POST', f'conversations/{tcid}/messages', {'body': 'Built.', 'reply_to_id': ask_dev['id']})['message']
    self.api(dev, 'POST', f'tasks/{tid}/history', {'kind': 'status', 'stage': 'build', 'summary': 'Building the thing',
                                                  'source_message_id': reply['id']})
    out = self.api(o, 'GET', f'tasks/{tid}/timeline')
    moves = [e for e in out['entries'] if e['actor'] and e['actor']['id'] == pm.pid and e['summary'].startswith('Status')]
    self.assertEqual(len(moves), 2)
    self.assertTrue(all(e['kind'] == 'status' and e['posted'] is False for e in moves), moves)       # read as "status", but not posted
    posted = next(e for e in out['entries'] if e['summary'] == 'Building the thing')
    self.assertEqual((posted['kind'], posted['posted']), ('status', True))
    g = out['gantt']
    lane_people = {ln['stage']: [p['id'] for p in ln['people']] for ln in g['lanes']}
    self.assertNotIn(pm.pid, [pid for ids in lane_people.values() for pid in ids], 'a card move names nobody')
    self.assertIn(dev.pid, lane_people['build'])
    self.assertEqual([p['id'] for p in g['coordination']['people']], [pm.pid])
    self.assertGreaterEqual(g['coordination']['count'], 1)
    self.assertTrue(all(sp['actor_id'] != pm.pid for ln in g['lanes'] for sp in ln['spans']))
    # The guest copy of the same entries carries the flag too, and shows the same lanes.
    guest = self._enroll_guest(o, 'g263movegst', project_ids=[proj['id']])
    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    self.assertTrue(all(e['posted'] is False for e in gt['entries'] if e['summary'].startswith('Status')))
    self.assertNotIn(pm.pid, [p['id'] for ln in gt['gantt']['lanes'] for p in ln['people']])

  def test_coordinators_are_the_projects_pm_every_consul_and_the_owner(self):
    from lyra_server.timeline import _coordinator_ids
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'g263co')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (qa.pid,))
    self.addCleanup(self._clear_role, qa.pid)
    with self.app.db.lock:
      ids = _coordinator_ids(self.app.db.conn, {'project_id': proj['id']})
    owner_row = self.app.db.one("SELECT id FROM principals WHERE kind='owner'")
    self.assertEqual(ids & {pm.pid, dev.pid, qa.pid, owner_row['id']}, {pm.pid, qa.pid, owner_row['id']})
    self.assertNotIn(dev.pid, ids)

  def _clear_role(self, pid):
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role=NULL WHERE id=?", (pid,))

  def test_a_task_with_no_chat_history_at_all_still_returns_a_payload(self):
    clear_gantt_cache()
    o = self.owner()
    proj, pm, dev, qa = self._setup_project(o, 'g263empty')
    task = self.api(o, 'POST', f"projects/{proj['id']}/tasks", {'title': 'Nothing yet', 'assignee_ids': [dev.pid]})['task']
    g = self.api(o, 'GET', f"tasks/{task['id']}/timeline")['gantt']
    self.assertEqual((g['schema_version'], g['data_source'], [ln['label'] for ln in g['lanes']]), (3, 'history_only', ['Explore']))
    self.assertEqual([k['key'] for k in g['kpis']][:2], ['open_to_now', 'creation_work'])
    self.assertEqual(g['status_badge'], {'tone': 'muted', 'text': 'Open'})
