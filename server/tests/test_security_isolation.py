"""Tests for Task #236: role/account isolation, cached thumbnails, SSE signout, and host-scoped HSTS."""

import http.client
import json
from pathlib import Path
import shutil
import socket
import sys
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
for _p in (str(ROOT), str(TESTS_DIR)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from lyra_server import config  # noqa: E402
from lyra_server.core import Lyra  # noqa: E402
from lyra_server.timeline import clear_gantt_cache  # noqa: E402
from lyra_server.web import LyraHTTPServer  # noqa: E402
from test_human_dm import next_non_heartbeat_frame  # noqa: E402
from test_server import Clock, Client, PASSWORD, ServerCase, tmpdir  # noqa: E402

JS_DIR = TESTS_DIR / 'js'
if str(JS_DIR) not in sys.path:
  sys.path.insert(0, str(JS_DIR))
from qa_board import png_bytes  # noqa: E402


class SecurityIsolationTests(ServerCase):
  admin_guests = '/api/v1/admin/guests'
  auth_guest = '/api/v1/auth/guest'

  def setUp(self):
    clear_gantt_cache()
    self.app.throttle.clear('ip:127.0.0.1')
    self.app.throttle.clear('guest-ip:127.0.0.1')
    self.app.throttle.clear('guest-code-ip:127.0.0.1')

  def _enroll_guest(self, owner, username, **grants):
    st, inv = owner.call('POST', self.admin_guests + '/invites', {'label': username, **grants})
    self.assertEqual(st, 200, inv)
    c = Client(self.base)
    st, data = c.call('POST', self.auth_guest + '/signup', {
      'code': inv['code'], 'username': username, 'password': PASSWORD, 'remember': False,
    })
    self.assertEqual(st, 200, data)
    c.pid = data['user']['principal_id']
    c.handle = data['user']['username']
    return c

  def _upload_png(self, client, *, name='sample.png', conversation_id=None):
    path = '/api/v1/attachments'
    if conversation_id is not None:
      path += f'?conversation_id={conversation_id}'
    req = urllib.request.Request(self.base + path, data=png_bytes(16, 16), method='POST')
    req.add_header('Content-Type', 'image/png')
    req.add_header('X-Filename', name)
    if client.origin:
      req.add_header('Origin', client.origin)
    if client.token:
      req.add_header('Authorization', f'Bearer {client.token}')
    with client.opener.open(req, timeout=15) as resp:
      self.assertEqual(resp.status, 200)
      return json.loads(resp.read())['attachment']

  def _upload_avatar(self, owner, pid, size=24):
    req = urllib.request.Request(f'{self.base}/api/v1/admin/principals/{pid}/avatar',
                                 data=png_bytes(size, size), method='POST')
    req.add_header('Content-Type', 'image/png')
    if owner.origin:
      req.add_header('Origin', owner.origin)
    with owner.opener.open(req, timeout=15) as resp:
      self.assertEqual(resp.status, 200)
      res = json.loads(resp.read())
      return res['avatar']['image'].rsplit('/', 1)[-1]

  def _fetch_raw(self, client, path):
    req = urllib.request.Request(self.base + path, method='GET')
    if client is not None and client.token:
      req.add_header('Authorization', f'Bearer {client.token}')
    opener = client.opener if client is not None else urllib.request.build_opener()
    try:
      with opener.open(req, timeout=15) as resp:
        return resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as err:
      return err.code, err.read(), err.headers

  def test_full_role_matrix_isolation_and_confirmed_fixes(self):
    owner = self.owner()
    reg_agent = self.agent(owner, 'reg-agent')
    senator = self.agent(owner, 'senator-s')
    consul = self.agent(owner, 'consul-c')
    worker_b = self.agent(owner, 'worker-b')
    self.checkin(reg_agent, capabilities={'images': True})
    self.checkin(worker_b, capabilities={'images': True})

    self.api(owner, 'POST', 'senate/senators', {'principal_id': senator.pid})
    self.api(owner, 'POST', 'senate/consuls', {'principal_id': consul.pid})

    # Seed two projects and tasks with distinct memberships and synthetic records.
    proj_alpha = self.api(owner, 'POST', 'projects', {
      'name': 'Project Alpha', 'member_ids': [reg_agent.pid],
    })['project']
    task_alpha = self.api(owner, 'POST', f"projects/{proj_alpha['id']}/tasks", {
      'title': 'Task Alpha Secret', 'assignee_ids': [reg_agent.pid],
    })['task']

    proj_beta = self.api(owner, 'POST', 'projects', {
      'name': 'Project Beta', 'member_ids': [worker_b.pid],
    })['project']
    task_beta = self.api(owner, 'POST', f"projects/{proj_beta['id']}/tasks", {
      'title': 'Task Beta Secret', 'assignee_ids': [worker_b.pid],
    })['task']

    # Synthetic guests: project grant, task grant, no grants, revoked grant.
    alpha = self._enroll_guest(owner, 'alpha', project_ids=[proj_alpha['id']])
    beta = self._enroll_guest(owner, 'beta', task_ids=[task_beta['id']])
    gamma = self._enroll_guest(owner, 'gamma')
    revoked_g = self._enroll_guest(owner, 'revoked-g', project_ids=[proj_alpha['id']])

    # Upload distinct avatars BEFORE revocation so we can verify revoked guest avatars stay hidden.
    alpha_av = self._upload_avatar(owner, alpha.pid, 21)
    beta_av = self._upload_avatar(owner, beta.pid, 22)
    revoked_av = self._upload_avatar(owner, revoked_g.pid, 23)
    worker_av = self._upload_avatar(owner, worker_b.pid, 24)
    self.assertEqual(len({alpha_av, beta_av, revoked_av, worker_av}), 4)

    # Seed messages, attachments (+ warm ?thumb=1 cache), pins, and comment threads.
    cid_alpha = task_alpha['conversation_id']
    cid_beta = task_beta['conversation_id']
    att_alpha = self._upload_png(alpha, name='alpha-secret.png', conversation_id=cid_alpha)
    self.api(alpha, 'POST', f'conversations/{cid_alpha}/messages', {
      'body': 'Alpha secret payload', 'attachment_ids': [att_alpha['id']],
    })

    att_beta = self._upload_png(beta, name='beta-secret.png', conversation_id=cid_beta)
    msg_beta = self.api(beta, 'POST', f'conversations/{cid_beta}/messages', {
      'body': 'Beta secret payload', 'attachment_ids': [att_beta['id']],
    })['message']
    msg_beta_secret_chat = self.api(worker_b, 'POST', f'conversations/{cid_beta}/messages', {
      'body': 'Private worker beta note',
    })['message']
    # Warm cached thumbnails and viewer WebPs as authorized users before verifying unauthorized denials.
    self.assertEqual(self._fetch_raw(alpha, f"/api/v1/attachments/{att_alpha['id']}?thumb=1")[0], 200)
    self.assertEqual(self._fetch_raw(alpha, f"/api/v1/attachments/{att_alpha['id']}?view=1")[0], 200)
    self.assertEqual(self._fetch_raw(beta, f"/api/v1/attachments/{att_beta['id']}?thumb=1")[0], 200)
    self.assertEqual(self._fetch_raw(beta, f"/api/v1/attachments/{att_beta['id']}?view=1")[0], 200)

    # Pin & inline comment thread in Task Beta.
    self.api(owner, 'POST', f'conversations/{cid_beta}/pins', {'message_id': msg_beta['id']})
    beta_thread = self.api(owner, 'POST', f"messages/{msg_beta['id']}/comments", {
      'body': 'Beta inline comment', 'quote_text': 'Beta secret',
    })['thread']

    # Private DM between Owner and worker_b + Owner <-> alpha human_dm for S4 origin/artifact tests.
    priv_dm_msg = self.api(owner, 'POST', 'messages', {
      'to': worker_b.pid, 'body': 'Owner-worker private DM secret',
    })['message']
    owner_alpha_dm = self.api(owner, 'POST', 'messages', {
      'to': alpha.pid, 'body': 'Owner-alpha human DM secret',
    })['message']

    # Set Task Beta origin_message_id to owner_alpha_dm (human_dm) and post a timeline row
    # referencing priv_dm_msg to verify S4 scrubbing across projects_view and task_timeline.
    with self.app.db.tx() as conn:
      conn.execute('UPDATE tasks SET origin_message_id=? WHERE id=?',
                   (owner_alpha_dm['id'], task_beta['id']))
    self.api(owner, 'POST', f"tasks/{task_beta['id']}/history", {
      'kind': 'note', 'summary': 'Linked private note', 'source_message_id': priv_dm_msg['id'],
    })

    # Add revoked_g message in cid_alpha, then revoke revoked_g.
    self.api(revoked_g, 'POST', f'conversations/{cid_alpha}/messages', {
      'body': 'Revoked guest alpha note',
    })
    self.api(owner, 'POST', f"tasks/{task_alpha['id']}/history", {
      'kind': 'note', 'summary': 'Task alpha checkpoint',
    })

    # Pre-warm Task Alpha Gantt timeline before revocation to test S6 cache busting.
    pre_tl = self.api(reg_agent, 'GET', f"tasks/{task_alpha['id']}/timeline")
    self.assertIn(revoked_g.pid, {p['id'] for p in pre_tl['people']})

    # Now revoke revoked_g.
    self.api(owner, 'DELETE', f"admin/guests/{revoked_g.pid}")

    # 1. Anonymous isolation across all protected surfaces.
    anon = Client(self.base, origin=None)
    for path in (
      '/api/v1/auth/me',
      '/api/v1/bootstrap',
      '/api/v1/board',
      '/api/v1/projects',
      '/api/v1/conversations',
      f'/api/v1/conversations/{cid_alpha}/messages',
      f"/api/v1/attachments/{att_alpha['id']}",
      f"/api/v1/attachments/{att_alpha['id']}?thumb=1",
      f"/api/v1/attachments/{att_alpha['id']}?view=1",
      f'/api/v1/avatars/{alpha_av}',
      f"/api/v1/tasks/{task_alpha['id']}/history",
      f"/api/v1/tasks/{task_alpha['id']}/timeline",
      f"/api/v1/comments/{beta_thread['id']}",
      '/api/v1/events',
    ):
      st, _, _ = self._fetch_raw(anon, path)
      self.assertEqual(st, 401, f'Expected 401 for anonymous GET {path}, got {st}')

    # 2. Revoked guest session immediately invalid (401).
    self.assertEqual(revoked_g.call('GET', '/api/v1/auth/me')[0], 401)
    self.assertEqual(revoked_g.call('GET', '/api/v1/projects')[0], 401)
    self.assertEqual(self._fetch_raw(revoked_g, f'/api/v1/avatars/{alpha_av}')[0], 401)
    self.assertEqual(self._fetch_raw(revoked_g, f"/api/v1/attachments/{att_alpha['id']}?thumb=1")[0], 401)
    self.assertEqual(self._fetch_raw(revoked_g, f"/api/v1/attachments/{att_alpha['id']}?view=1")[0], 401)

    # 3. Cross-guest isolation (alpha vs beta vs gamma).
    alpha_boot = self.api(alpha, 'GET', 'bootstrap')
    self.assertEqual({p['name'] for p in alpha_boot['board']['projects']}, {'Project Alpha'})
    beta_boot = self.api(beta, 'GET', 'bootstrap')
    self.assertEqual({p['id'] for p in beta_boot['board']['projects']}, {proj_beta['id']})
    self.assertEqual([t['id'] for t in beta_boot['board']['projects'][0]['tasks']], [task_beta['id']])
    gamma_boot = self.api(gamma, 'GET', 'bootstrap')
    self.assertEqual(gamma_boot['board']['projects'], [])
    self.assertEqual(gamma_boot['conversations'], [])

    # Cross-guest denials including cached ?thumb=1 and avatars.
    for client, blocked_cid, blocked_att, blocked_av, blocked_task, blocked_thread in (
      (alpha, cid_beta, att_beta['id'], beta_av, task_beta['id'], beta_thread['id']),
      (beta, cid_alpha, att_alpha['id'], alpha_av, task_alpha['id'], None),
      (gamma, cid_alpha, att_alpha['id'], alpha_av, task_alpha['id'], beta_thread['id']),
    ):
      # D34 conceals conversation existence from Guests on both read surfaces.
      for suffix in ('messages', 'pins'):
        status, error = client.call('GET', f'/api/v1/conversations/{blocked_cid}/{suffix}')
        self.assertEqual((status, error['error']), (404, 'not_found'))
        self.assertEqual((status, error), client.call('GET', f'/api/v1/conversations/99999999/{suffix}'))
      self.assertEqual(self._fetch_raw(client, f'/api/v1/attachments/{blocked_att}')[0], 403)
      self.assertEqual(self._fetch_raw(client, f'/api/v1/attachments/{blocked_att}?thumb=1')[0], 403)
      self.assertEqual(self._fetch_raw(client, f'/api/v1/attachments/{blocked_att}?view=1')[0], 403)
      self.assertEqual(self._fetch_raw(client, f'/api/v1/avatars/{blocked_av}')[0], 404)
      self.assertEqual(client.call('GET', f'/api/v1/tasks/{blocked_task}/history')[0], 404)
      self.assertEqual(client.call('GET', f'/api/v1/tasks/{blocked_task}/timeline')[0], 404)
      if blocked_thread is not None:
        self.assertEqual(client.call('GET', f'/api/v1/comments/{blocked_thread}')[0], 403)
    self.assertEqual(self._fetch_raw(beta, f'/api/v1/avatars/{revoked_av}')[0], 404)
    self.assertEqual(self._fetch_raw(gamma, f'/api/v1/avatars/{revoked_av}')[0], 404)
    self.assertEqual(self._fetch_raw(gamma, f'/api/v1/avatars/{worker_av}')[0], 404)
    self.assertEqual(self.api(alpha, 'GET', 'messages/search?q=Beta')['results'], [])

    # 4. S1: Guest <-> Guest human_dm blocked from Owner audit/cancel/pin reads.
    self._enroll_guest(owner, 'alpha-peer', project_ids=[proj_alpha['id']])
    gg_msg = self.api(alpha, 'POST', 'messages', {
      'to': 'alpha-peer', 'body': 'Strictly private guest DM',
    })['message']
    gg_cid = gg_msg['conversation_id']
    gg_convs = {c['id']: c for c in self.api(alpha, 'GET', 'conversations')['conversations']}
    self.assertIs(gg_convs[gg_cid].get('audit_notice'), False)
    gg_msgs_res = self.api(alpha, 'GET', f'conversations/{gg_cid}/messages')
    self.assertEqual(gg_msgs_res['messages'][0]['id'], gg_msg['id'])
    self.assertIs(gg_msgs_res.get('audit_notice'), False)
    self.assertEqual(owner.call('GET', f'/api/v1/conversations/{gg_cid}/messages')[0], 403)
    self.assertEqual(owner.call('GET', f'/api/v1/messages/search?q=Strictly&conversation_id={gg_cid}')[0], 403)
    self.assertEqual(owner.call('GET', f'/api/v1/conversations/{gg_cid}/pins')[0], 403)
    self.assertEqual(owner.call('POST', f"/api/v1/messages/{gg_msg['id']}/cancel", {})[0], 403)
    self.assertEqual(reg_agent.call('GET', f'/api/v1/conversations/{gg_cid}/messages')[0], 403)
    observed = self.api(consul, 'GET', f'conversations/{gg_cid}/messages')
    self.assertTrue(observed['read_only'])
    self.assertFalse(observed['can_pin'])
    self.assertEqual(observed['messages'][0]['id'], gg_msg['id'])
    self.assertEqual(consul.call('POST', f"/api/v1/messages/{gg_msg['id']}/cancel", {})[0], 403)
    # Owner <-> Guest human_dm remains accessible to Owner.
    self.assertEqual(owner.call('GET', f"/api/v1/conversations/{owner_alpha_dm['conversation_id']}/messages")[0], 200)

    # 5. S2 & S6: Regular agent people/avatar scoping & immediate post-revocation Gantt cache invalidation.
    hist_a = self.api(reg_agent, 'GET', f"tasks/{task_alpha['id']}/history")
    hist_pids = {p['id'] for p in hist_a['people']}
    self.assertIn(alpha.pid, hist_pids)
    self.assertNotIn(beta.pid, hist_pids)
    self.assertNotIn(revoked_g.pid, hist_pids)

    tl_a = self.api(reg_agent, 'GET', f"tasks/{task_alpha['id']}/timeline")
    tl_pids = {p['id'] for p in tl_a['people']}
    self.assertIn(alpha.pid, tl_pids)
    self.assertNotIn(beta.pid, tl_pids)
    self.assertNotIn(revoked_g.pid, tl_pids)
    gantt_pids = {p['id'] for p in tl_a['gantt'].get('participants', [])}
    self.assertNotIn(revoked_g.pid, gantt_pids)
    for lane in tl_a['gantt'].get('lanes', []):
      self.assertNotIn(revoked_g.pid, {p['id'] for p in lane.get('people', [])})

    self.assertEqual(self._fetch_raw(reg_agent, f'/api/v1/avatars/{alpha_av}')[0], 200)
    self.assertEqual(self._fetch_raw(reg_agent, f'/api/v1/avatars/{beta_av}')[0], 404)
    self.assertEqual(self._fetch_raw(reg_agent, f'/api/v1/avatars/{revoked_av}')[0], 404)

    # 6. S4 & S7: Regular non-member agent vs Senator/Consul oversight including human DM references.
    reg_projs = self.api(reg_agent, 'GET', 'projects')['projects']
    reg_beta = next(p for p in reg_projs if p['id'] == proj_beta['id'])
    self.assertIsNone(reg_beta['tasks'][0]['origin_message_id'])

    reg_beta_tl = self.api(reg_agent, 'GET', f"tasks/{task_beta['id']}/timeline")
    self.assertIsNone(reg_beta_tl['origin'])
    self.assertIsNone(reg_beta_tl['task']['origin_message_id'])
    for e in reg_beta_tl['entries']:
      self.assertIsNone(e.get('source_message_id'))
      self.assertIsNone(e.get('source_conversation_id'))
    # Non-member regular agent does not mine private task chat messages into Gantt.
    reg_mids = {s.get('to_mid') for ln in reg_beta_tl['gantt'].get('lanes', []) for s in ln.get('spans', [])}
    self.assertNotIn(msg_beta_secret_chat['id'], reg_mids)

    # Task #378 extends oversight to human DMs without changing ordinary agent or Owner scope.
    for overseer in (senator, consul):
      over_tl = self.api(overseer, 'GET', f"tasks/{task_beta['id']}/timeline")
      self.assertEqual(over_tl['origin']['message_id'], owner_alpha_dm['id'])
      self.assertEqual(self.app.db.one(
        "SELECT reads FROM mcp_read_all_audit WHERE principal_id=? AND conversation_id=? AND tool='rest:get_task_timeline'",
        (overseer.pid, owner_alpha_dm['conversation_id']))[0], 1)
      self.assertIn(priv_dm_msg['id'], {e.get('source_message_id') for e in over_tl['entries']})
      # S7: Senator/Consul can read non-human_dm comment thread while non-member reg_agent gets 403.
      th = self.api(overseer, 'GET', f"comments/{beta_thread['id']}")
      self.assertEqual(th['thread']['id'], beta_thread['id'])
    self.assertEqual(reg_agent.call('GET', f"/api/v1/comments/{beta_thread['id']}")[0], 403)

    # A Guest-Guest thread remains out of scope for Owner and non-Senate agents.
    gg_thread = self.api(alpha, 'POST', f"messages/{gg_msg['id']}/comments", {
      'body': 'Guest DM comment', 'quote_text': 'Strictly private',
    })['thread']
    self.assertEqual(owner.call('GET', f"/api/v1/comments/{gg_thread['id']}")[0], 403)
    self.assertEqual(reg_agent.call('GET', f"/api/v1/comments/{gg_thread['id']}")[0], 403)
    for overseer in (senator, consul):
      observed = self.api(overseer, 'GET', f"comments/{gg_thread['id']}")
      self.assertEqual(observed['thread']['id'], gg_thread['id'])
      self.api(overseer, 'POST', f"comments/{gg_thread['id']}/messages", {'body': 'no'}, 403)

    # 7. S5: conversations/delta does not leak unrelated private conversation IDs in removed_ids.
    since_id = self.app.events.latest_id()
    self.api(owner, 'PATCH', f"projects/{proj_beta['id']}", {'member_ids': [worker_b.pid]})
    delta_reg = self.api(reg_agent, 'GET', f'conversations?since_event={since_id}')
    self.assertNotIn(proj_beta['conversation_id'], delta_reg.get('removed_ids', []))
    self.assertNotIn(cid_beta, delta_reg.get('removed_ids', []))

    # Removing reg_agent from Task Alpha DOES appear in reg_agent's removed_ids.
    self.api(owner, 'PATCH', f"projects/{proj_alpha['id']}", {'member_ids': [reg_agent.pid, worker_b.pid]})
    since2 = self.app.events.latest_id()
    self.api(owner, 'PATCH', f"tasks/{task_alpha['id']}", {'assignee_ids': [worker_b.pid]})
    delta_removed = self.api(reg_agent, 'GET', f'conversations?since_event={since2}')
    self.assertIn(cid_alpha, delta_removed.get('removed_ids', []))

    # 8. S8: guest_event_visible suppresses operational principal actions, allows lifecycle updates.
    alpha_row = self.app.db.one('SELECT * FROM principals WHERE id=?', (alpha.pid,))
    self.assertFalse(self.app.guest_event_visible(
      alpha_row, {'type': 'principal', 'payload': {'id': reg_agent.pid, 'action': 'hold'}},
    ))
    self.assertFalse(self.app.guest_event_visible(
      alpha_row, {'type': 'principal', 'payload': {'id': reg_agent.pid, 'action': 'model'}},
    ))
    self.assertTrue(self.app.guest_event_visible(
      alpha_row, {'type': 'principal', 'payload': {'id': reg_agent.pid, 'action': 'updated'}},
    ))

  def test_s3_owner_sse_emits_signed_out_on_logout_and_idle_expiry(self):
    owner = self.owner(remember=False)
    cur = self.app.events.latest_id()
    with owner.opener.open(f'{self.base}/api/v1/events?last={cur}&resume=2', timeout=5) as stream:
      ev, _ = next_non_heartbeat_frame(stream)
      self.assertEqual(ev, 'replay_end')
      self.api(owner, 'POST', 'auth/logout', {})
      ev2, _ = next_non_heartbeat_frame(stream)
      self.assertEqual(ev2, 'signed-out')

    # Verify idle session expiry is NOT extended by 15s SSE ticks (touch=False).
    owner2 = self.owner(remember=False)
    before_exp = self.app.db.one('SELECT expires_at FROM web_sessions ORDER BY rowid DESC LIMIT 1')[0]
    tick2_release = threading.Event()
    calls = {'n': 0}

    def fake_wait(_last, _timeout, **_kw):
      calls['n'] += 1
      if calls['n'] == 1:
        self.clock.advance(self.settings.session_idle_hours * 3600 - 10)
        return False
      if calls['n'] == 2:
        tick2_release.wait(timeout=5)
        return False
      return False

    cur2 = self.app.events.latest_id()
    with mock.patch.object(self.app.events, 'wait', side_effect=fake_wait):
      with owner2.opener.open(f'{self.base}/api/v1/events?last={cur2}&resume=2', timeout=5) as stream:
        ev, _ = next_non_heartbeat_frame(stream)
        self.assertEqual(ev, 'replay_end')
        tick, _ = next_non_heartbeat_frame(stream)
        self.assertEqual(tick, 'tick')
        mid_exp = self.app.db.one('SELECT expires_at FROM web_sessions ORDER BY rowid DESC LIMIT 1')[0]
        self.assertEqual(mid_exp, before_exp, 'SSE tick must not extend idle deadline')
        self.clock.advance(25)
        tick2_release.set()
        ev_out, _ = next_non_heartbeat_frame(stream)
        self.assertEqual(ev_out, 'signed-out')

    # Verify reset_password() also notifies waiting SSE streams.
    owner3 = self.owner(remember=True)
    cur3 = self.app.events.latest_id()
    with owner3.opener.open(f'{self.base}/api/v1/events?last={cur3}&resume=2', timeout=5) as stream:
      ev, _ = next_non_heartbeat_frame(stream)
      self.assertEqual(ev, 'replay_end')
      self.app.reset_password('owner', PASSWORD + ' new')
      try:
        ev_pw, _ = next_non_heartbeat_frame(stream)
        self.assertEqual(ev_pw, 'signed-out')
      finally:
        self.app.reset_password('owner', PASSWORD)


class HstsPolicyTests(unittest.TestCase):
  def _raw_http(self, port, method, path, headers):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
      conn.putrequest(method, path, skip_host=True)
      for k, v in headers:
        conn.putheader(k, v)
      conn.endheaders()
      resp = conn.getresponse()
      resp.read()
      return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.headers.get_all('Strict-Transport-Security', [])
    finally:
      conn.close()

  def _start_server(self, overrides):
    d = tmpdir()
    self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
    env = {'LYRA_DATA_DIR': d, 'LYRA_PORT': '0', **overrides}
    settings = config.validate(config.load(env=env))
    clock = Clock()
    app = Lyra(settings, clock=clock)
    app.init_admin('owner', PASSWORD, display_name='Owner')
    httpd = LyraHTTPServer(app)
    port = httpd.server_address[1]
    settings.port = port
    th = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
    th.start()
    def _cleanup():
      app.stop()
      httpd.shutdown()
      httpd.server_close()
      app.db.close()
    self.addCleanup(_cleanup)
    return app, port

  def test_config_hsts_and_loopback_helpers(self):
    s_default = config.validate(config.load(env={'LYRA_DATA_DIR': '/tmp/x'}))
    self.assertEqual(s_default.hsts_max_age, 31536000)
    self.assertIn('hsts_max_age', config.describe(s_default))

    s_zero = config.validate(config.load(env={'LYRA_DATA_DIR': '/tmp/x', 'LYRA_HSTS_MAX_AGE': '0'}))
    self.assertEqual(s_zero.hsts_max_age, 0)

    with self.assertRaises(config.ConfigError):
      config.validate(config.load(env={'LYRA_DATA_DIR': '/tmp/x', 'LYRA_HSTS_MAX_AGE': '-1'}))

    self.assertTrue(config.is_loopback('::ffff:127.0.0.1'))
    self.assertFalse(config.is_loopback('::ffff:203.0.113.10'))

  def test_trusted_proxy_emits_host_scoped_hsts_and_preserves_local_http(self):
    _, port = self._start_server({
      'LYRA_PUBLIC_URL': 'https://board.example.test',
      'LYRA_TRUST_PROXY_HEADERS': '1',
      'LYRA_HSTS_MAX_AGE': '31536000',
    })
    # Sign in via trusted HTTPS proxy origin so Secure session cookie issues cleanly.
    client = Client(f'http://127.0.0.1:{port}', origin='https://board.example.test')
    st, body = client.call('POST', '/api/v1/auth/login',
                           {'username': 'owner', 'password': PASSWORD},
                           headers={'Host': 'board.example.test', 'X-Forwarded-Proto': 'https'})
    self.assertEqual(st, 200, body)
    self.assertEqual(client.last_headers.get_all('Strict-Transport-Security'), ['max-age=31536000'])
    cookie_hdr = '; '.join(f'{c.name}={c.value}' for c in client.jar)
    self.assertTrue(cookie_hdr)

    # 1. Verified HTTPS via trusted loopback proxy + public hostname emits exact host-scoped HSTS.
    https_hdrs = [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'https')]
    for method, path in (
      ('GET', '/'),
      ('GET', '/static/app.css'),
      ('GET', '/healthz'),
      ('GET', '/api/v1/auth/me'),
      ('HEAD', '/api/v1/auth/me'),
      ('TRACE', '/'),
    ):
      status, _, hsts_list = self._raw_http(port, method, path, https_hdrs)
      self.assertEqual(hsts_list, ['max-age=31536000'], (method, path, status, hsts_list))
      self.assertNotIn('includeSubDomains', hsts_list[0])
      self.assertNotIn('preload', hsts_list[0])

    # SSE response also carries host-scoped HSTS.
    sock = socket.create_connection(('127.0.0.1', port), timeout=5)
    try:
      req = (
        f'GET /api/v1/events?last=0&resume=2 HTTP/1.1\r\n'
        f'Host: board.example.test\r\n'
        f'X-Forwarded-Proto: https\r\n'
        f'Cookie: {cookie_hdr}\r\n\r\n'
      ).encode('ascii')
      sock.sendall(req)
      head = b''
      while b'\r\n\r\n' not in head:
        head += sock.recv(4096)
      head_text = head.split(b'\r\n\r\n', 1)[0].decode('latin1')
      self.assertIn('Strict-Transport-Security: max-age=31536000', head_text)
      self.assertNotIn('includeSubDomains', head_text)
    finally:
      sock.close()

    # 2. Local plain HTTP / ambiguous proto / localhost / raw IP / malformed host emit ZERO HSTS.
    for hdrs in (
      [('Host', f'127.0.0.1:{port}')],
      [('Host', 'board.example.test')],
      [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'http')],
      [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'https, http')],
      [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'https'), ('X-Forwarded-Proto', 'http')],
      [('Host', 'localhost'), ('X-Forwarded-Proto', 'https')],
      [('Host', 'dev.localhost'), ('X-Forwarded-Proto', 'https')],
      [('Host', '127.0.0.1'), ('X-Forwarded-Proto', 'https')],
      [('Host', '[::1]'), ('X-Forwarded-Proto', 'https')],
      [('Host', '[::ffff:127.0.0.1]'), ('X-Forwarded-Proto', 'https')],
      [('Host', '203.0.113.10'), ('X-Forwarded-Proto', 'https')],
      [('Host', 'bad/host'), ('X-Forwarded-Proto', 'https')],
    ):
      st_local, _, hsts_list = self._raw_http(port, 'GET', '/healthz', hdrs)
      self.assertEqual(hsts_list, [], (hdrs, st_local, hsts_list))

    # Direct local HTTP dev endpoints keep working without HSTS.
    for path in ('/', '/healthz'):
      st_h, _, hsts_h = self._raw_http(port, 'GET', path, [('Host', f'127.0.0.1:{port}')])
      self.assertEqual(st_h, 200)
      self.assertEqual(hsts_h, [])

  def test_local_http_dev_mode_without_public_url_preserves_http(self):
    _, port = self._start_server({})
    c = Client(f'http://127.0.0.1:{port}')
    st, body = c.call('POST', '/api/v1/auth/login', {'username': 'owner', 'password': PASSWORD})
    self.assertEqual(st, 200, body)
    self.assertIsNone(c.last_headers.get('Strict-Transport-Security'))
    st_me, me = c.call('GET', '/api/v1/auth/me')
    self.assertEqual(st_me, 200, me)
    self.assertIsNone(c.last_headers.get('Strict-Transport-Security'))

  def test_untrusted_proxy_and_disabled_hsts(self):
    _, port_untrusted = self._start_server({
      'LYRA_PUBLIC_URL': 'https://board.example.test',
      'LYRA_TRUST_PROXY_HEADERS': '0',
      'LYRA_HSTS_MAX_AGE': '31536000',
    })
    st, _, hsts = self._raw_http(port_untrusted, 'GET', '/healthz',
                                [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'https')])
    self.assertEqual(st, 200)
    self.assertEqual(hsts, [])

    _, port_disabled = self._start_server({
      'LYRA_PUBLIC_URL': 'https://board.example.test',
      'LYRA_TRUST_PROXY_HEADERS': '1',
      'LYRA_HSTS_MAX_AGE': '0',
    })
    st2, _, hsts2 = self._raw_http(port_disabled, 'GET', '/healthz',
                                  [('Host', 'board.example.test'), ('X-Forwarded-Proto', 'https')])
    self.assertEqual(st2, 200)
    self.assertEqual(hsts2, [])


if __name__ == '__main__':
  unittest.main()
