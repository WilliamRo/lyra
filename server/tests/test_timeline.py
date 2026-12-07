"""Comprehensive backend tests for Task #183: Visual Execution Timeline & Phase 1 capture seams."""

import json
from pathlib import Path
import sqlite3
import sys
import threading

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import backup, config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.timeline import clear_gantt_cache, compute_gantt_timeline  # noqa: E402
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
    self.assertEqual(SCHEMA_VERSION, 30)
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
    ]
    attempts = [
      {'id': 1, 'message_id': 10, 'recipient_id': 2, 'delivery_id': 100, 'claimed_at': base + 20, 'outcome': 'delivered', 'outcome_at': base + 225},
      {'id': 2, 'message_id': 12, 'recipient_id': 2, 'delivery_id': 101, 'claimed_at': base + 262, 'outcome': 'delivered', 'outcome_at': base + 265},
      {'id': 3, 'message_id': 10, 'recipient_id': 3, 'delivery_id': 102, 'claimed_at': base + 100, 'outcome': 'delivered', 'outcome_at': base + 102},
      {'id': 4, 'message_id': 15, 'recipient_id': 1, 'delivery_id': 103, 'claimed_at': base + 350, 'outcome': 'delivered', 'outcome_at': base + 351},
      {'id': 5, 'message_id': 16, 'recipient_id': 2, 'delivery_id': 104, 'claimed_at': base + 5010, 'outcome': 'delivered', 'outcome_at': base + 5011},
      {'id': 6, 'message_id': 16, 'recipient_id': 3, 'delivery_id': 105, 'claimed_at': base + 5015, 'outcome': 'delivered', 'outcome_at': base + 5016},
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
    # KPIs use real time despite folds (Open to live == 12000), using Gantt v2 model!
    self.assertEqual(g['schema_version'], 2)
    self.assertEqual(g['view']['preset'], 'coding')
    self.assertEqual(g['window']['fold_min_sec'], 3600)
    kmap = {k['key']: k for k in g['kpis']}
    self.assertEqual(kmap['open_to_live']['value_sec'], 12000)
    self.assertGreater(kmap['open_to_live']['idle_sec'], 0)
    self.assertNotIn('open_to_gate', kmap)
    self.assertNotIn('hold_to_pass', kmap)
    self.assertEqual(kmap['creation_work']['label'], 'Build time')
    self.assertGreater(kmap['creation_work']['value_sec'], 0)
    self.assertIn('turn', kmap['creation_work']['sub'])
    self.assertIn('Deploy', kmap['gate_to_live']['sub'])
    self.assertIn('v1.4.0', kmap['gate_to_live']['sub'])
    self.assertNotIn('No holds', json.dumps(g))
    # Live pill includes tag!
    live_m = next(m for m in g['markers'] if m['kind'] == 'live')
    self.assertEqual(live_m['text'], 'Live · v1.4.0')
    # Check QA lane has server/phone/progress done + inferred PASS chip on review/QA!
    qa_lanes = [ln for ln in g['lanes'] if ln['stage'] == 'qa']
    self.assertTrue(len(qa_lanes) >= 1)
    qa_spans = [sp for ln in qa_lanes for sp in ln['spans']]
    self.assertTrue(any(sp['verdict'] == 'passed' and sp['inferred'] for sp in qa_spans))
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
    self.assertEqual(ot['gantt']['schema_version'], 2)
    okpis = {k['key']: k for k in ot['gantt']['kpis']}
    self.assertIn('review_time', okpis)  # owner sees the internal hold!
    self.assertIn('1 hold', okpis['review_time']['sub'])
    self.assertEqual(next(m['text'] for m in ot['gantt']['markers'] if m['kind'] == 'live'), 'Live · rel-secret-194')
    self.assertEqual(okpis['gate_to_live'].get('rel_ref'), 'rel-secret-194')

    # Agent sees task-chat bars & release tag, but NOT human_dm origin.
    at = self.api(dev, 'GET', f'tasks/{tid}/timeline')
    self.assertIsNone(at['origin'])
    self.assertEqual(next(m['text'] for m in at['gantt']['markers'] if m['kind'] == 'live'), 'Live · rel-secret-194')

    # Guest sees hybrid bars from admitted task chat ONLY, ZERO internal holds, ZERO release tag/SHA!
    gt = self.api(guest, 'GET', f'tasks/{tid}/timeline')
    self.assertEqual(gt['gantt']['data_source'], 'hybrid')
    self.assertEqual(gt['gantt']['schema_version'], 2)
    gkpis = {k['key']: k for k in gt['gantt']['kpis']}
    self.assertNotIn('hold_to_pass', gkpis)
    self.assertNotIn('review_time', gkpis)
    self.assertIsNone(gkpis['gate_to_live'].get('rel_ref'))
    self.assertEqual(next(m['text'] for m in gt['gantt']['markers'] if m['kind'] == 'live'), 'Live')
    gt_dump = json.dumps(gt['gantt'])
    self.assertNotIn('rel-secret-194', gt_dump)
    self.assertNotIn('deadbeef', gt_dump)
    self.assertNotIn('No holds', gt_dump)
    for ln in gt['gantt']['lanes']:
      for p in ln['people']:
        self.assertTrue(set(p.keys()) <= {'id', 'display_name', 'handle', 'kind', 'avatar'})

  def test_gantt_v2_multi_domain_presets_and_adaptive_folds(self):
    b = 1700000000.0
    principals = {
      1: {'id': 1, 'kind': 'human', 'display_name': 'Owner', 'handle': 'owner'},
      2: {'id': 2, 'kind': 'agent', 'display_name': 'Worker', 'handle': 'worker'},
    }

    def run_case(title, project_name, duration_sec, turns, stage='build'):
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
          'id': eid, 'task_id': 1, 'kind': 'comment', 'stage': stage, 'verdict': None,
          'summary': f'Update {eid}', 'created_at': b + t1, 'actor_principal_id': 2, 'source_message_id': rep_id,
        })
        eid += 1
      end_ts = b + duration_sec
      return compute_gantt_timeline(
        task={
          'id': 1, 'project_id': 1, 'project_name': project_name, 'title': title,
          'status': 'done', 'created_at': b, 'completed_at': end_ts, 'updated_at': end_ts,
          'created_by_principal_id': 1,
        },
        origin=msgs[0], entries=entries, metrics=[], now=end_ts,
        messages=msgs, deliveries=delivs, principals=principals,
      )

    # 1. Writing preset (4 days -> 10800s threshold): 2h gap does NOT fold; 14400s+ tail folds.
    g_w1 = run_case('Write research paper draft', 'Papers', 4 * 86400, [(0, 300), (7500, 7800), (4 * 86400 - 300, 4 * 86400)])
    self.assertEqual(g_w1['schema_version'], 2)
    self.assertEqual(g_w1['view']['preset'], 'writing')
    self.assertEqual(g_w1['view']['stage_labels']['build'], 'Draft')
    self.assertEqual(g_w1['view']['stage_labels']['review'], 'Peer review')
    self.assertEqual(g_w1['window']['fold_min_sec'], 10800)
    self.assertEqual(len(g_w1['window']['folds']), 1)
    self.assertEqual(g_w1['status_badge'], {'tone': 'done', 'text': 'Done'})
    self.assertEqual({m['kind'] for m in g_w1['markers']}, {'open', 'done'})
    wk1 = {k['key']: k for k in g_w1['kpis']}
    self.assertIn('open_to_done', wk1)
    self.assertNotIn('gate_to_live', wk1)
    self.assertEqual(wk1['creation_work']['label'], 'Draft time')
    self.assertEqual(g_w1['lanes'][0]['label'], 'Draft')
    dump_w1 = json.dumps(g_w1)
    self.assertNotIn('Shipped', dump_w1)
    self.assertNotIn('No holds', dump_w1)
    self.assertNotIn('No gate recorded', dump_w1)

    # Writing preset boundary check: 7200s (< 10800) does NOT fold, 14400s (>= 10800) DOES fold.
    g_w2 = run_case('Write research paper draft', 'Papers', 4 * 86400, [(0, 300), (7500, 7800), (22200, 22500)])
    self.assertEqual(g_w2['window']['fold_min_sec'], 10800)
    self.assertFalse(any(f['start'] < b + 7500 for f in g_w2['window']['folds']))
    self.assertTrue(any(abs(f['start'] - (b + 7800)) < 5 and abs(f['end'] - (b + 22200)) < 5 for f in g_w2['window']['folds']))

    # 2. Slides preset
    g_sl = run_case('Build HPT lecture slides', 'Teaching', 3600, [(0, 300)])
    self.assertEqual(g_sl['view']['preset'], 'slides')
    sl_k = {k['key']: k for k in g_sl['kpis']}
    self.assertEqual(sl_k['creation_work']['label'], 'Authoring time')
    self.assertEqual(g_sl['status_badge'], {'tone': 'done', 'text': 'Done'})

    # 3. Study preset (> 7d -> 43200s threshold): 6h gap (21600s) must NOT fold.
    g_st = run_case('Deep research survey', 'Knowledge', 10 * 86400, [(0, 300), (21900, 22200), (10 * 86400 - 300, 10 * 86400)])
    self.assertEqual(g_st['view']['preset'], 'study')
    self.assertEqual(g_st['window']['fold_min_sec'], 43200)
    self.assertEqual(len(g_st['window']['folds']), 1)
    self.assertGreaterEqual(g_st['window']['folds'][0]['start'], b + 22200 - 1)
    st_k = {k['key']: k for k in g_st['kpis']}
    self.assertEqual(st_k['creation_work']['label'], 'Research time')

    # 4. Ops preset
    g_ops = run_case('Server outage runbook', 'Infra', 3600, [(0, 300)])
    self.assertEqual(g_ops['view']['preset'], 'ops')
    self.assertEqual({k['key']: k for k in g_ops['kpis']}['creation_work']['label'], 'Execution time')

    # A bare release or QA stage must not turn a manuscript into a shipped coding task (John, 7818da68).
    for bare_stage in ('release', 'qa'):
      g_bare = run_case('Write manuscript', 'Papers', 3600, [(0, 300)], stage=bare_stage)
      self.assertEqual(g_bare['view']['preset'], 'writing', bare_stage)
      self.assertEqual(g_bare['status_badge'], {'tone': 'done', 'text': 'Done'}, bare_stage)
      dump_bare = json.dumps(g_bare)
      self.assertNotIn('Shipped', dump_bare)
      self.assertNotIn('Release gate', dump_bare)
      self.assertNotIn('Live', dump_bare)
      self.assertNotIn('gate_to_live', {k['key'] for k in g_bare['kpis']})
    g_code = run_case('Fix server bug', 'Backend', 3600, [(0, 300)], stage='release')
    self.assertEqual(g_code['view']['preset'], 'coding')
    self.assertIn('Release gate', {m['text'] for m in g_code['markers']})

    # Idle time is clamped to the headline span: a message days after completion adds no idle to 'Open to done'.
    g_tail = run_case('Coordinate team trip', 'General', 3600, [(0, 300), (3 * 86400, 3 * 86400 + 300)])
    tail_k = {k['key']: k for k in g_tail['kpis']}
    self.assertTrue(g_tail['window']['folds'] and g_tail['window']['folds'][-1]['end'] > b + 3600)  # a real late fold exists
    self.assertEqual(tail_k['open_to_done']['value_sec'], 3600)
    self.assertLessEqual(tail_k['open_to_done']['idle_sec'], tail_k['open_to_done']['value_sec'])

    # 5. Generic preset
    g_gen = run_case('Coordinate team trip', 'General', 3600, [(0, 300)])
    self.assertEqual(g_gen['view']['preset'], 'generic')
    self.assertEqual({k['key']: k for k in g_gen['kpis']}['creation_work']['label'], 'Work time')

  def test_gantt_v2_domain_cue_beats_a_bare_qa_stage(self):
    from lyra_server import timeline as T
    ms = T._detect_timeline_view
    # A manuscript that has a QA/check step stays a writing timeline (review of a9451e75, P2).
    self.assertEqual(ms({'title': 'Write manuscript'}, [{'stage': 'qa'}], [], False), 'writing')
    self.assertEqual(ms({'title': 'Build HPT lecture slides'}, [{'stage': 'release'}], [], False), 'slides')
    # Hard shipping evidence still means coding, whatever the words say.
    self.assertEqual(ms({'title': 'Write manuscript'}, [{'artifact_refs': {'commit': 'abc1234'}}], [], False), 'coding')
    self.assertEqual(ms({'title': 'Write manuscript'}, [{'verdict': 'shipped'}], [], False), 'coding')
    self.assertEqual(ms({'title': 'Write manuscript'}, [], [], True), 'coding')
    # No domain words: a QA or release stage is a weak coding hint, otherwise generic.
    self.assertEqual(ms({'title': 'Coordinate team trip'}, [{'stage': 'qa'}], [], False), 'coding')
    self.assertEqual(ms({'title': 'Coordinate team trip'}, [], [], False), 'generic')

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
