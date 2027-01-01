"""Task #472: Durable non-blocking agent wakeups & task/release dependencies (schema 69)."""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import random
import sqlite3
import stat
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent.parent
for p in (str(TESTS.parent), str(TESTS), str(ROOT / 'connectors' / 'legatus' / 'scripts')):
  if p not in sys.path:
    sys.path.insert(0, p)

from legatuslib import policy as legatus_policy  # noqa: E402
from lyra_server import backup  # noqa: E402
from lyra_server.db import Database, SCHEMA_VERSION  # noqa: E402
from lyra_server.guest_stream import GuestStream  # noqa: E402
from lyra_server.wakeups import FIXED_CLAIM_REMINDER  # noqa: E402
from schema_fixtures import as_v69  # noqa: E402
from test_billing import load_script  # noqa: E402
import test_mcp as _tm  # noqa: E402
from test_server import Client, PASSWORD, ServerCase  # noqa: E402


class WakeupBase(ServerCase):
  def setUp(self):
    self.app.throttle.clear('ip:127.0.0.1')
    self.settings.watchdog_tick_sec = 0
    self.settings.agent_rate_per_hour = 30
    self.o = self.owner()
    self.tag = f'{id(self) % 100000:05d}{int(self.clock()) % 1000:03d}'
    self.dev = self.agent(self.o, f'wkd{self.tag[:5]}')
    self.peer = self.agent(self.o, f'wkp{self.tag[:5]}')
    self.consul = self.agent(self.o, f'wkc{self.tag[:5]}')
    self.outsider = self.agent(self.o, f'wko{self.tag[:5]}')
    with self.app.db.tx() as c:
      c.execute("UPDATE principals SET role='consul' WHERE id=?", (self.consul.pid,))
      c.execute('UPDATE tasks SET watchdog_enabled=0')
      c.execute('DELETE FROM agent_wakeups')
      c.execute('DELETE FROM agent_wakeup_audit')
    self.app._init_watchdog()
    self.app._init_wakeups()
    proj = self.api(self.o, 'POST', 'projects', {
      'name': f'Wakeup Lab {self._testMethodName}',
      'member_ids': [self.dev.pid, self.peer.pid, self.consul.pid],
    })['project']
    self.pid = proj['id']
    self.proj_cid = proj['conversation_id']
    task = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Target task',
      'assignee_ids': [self.dev.pid, self.peer.pid],
      'active_worker_id': self.dev.pid,
      'status': 'in_progress',
    })['task']
    self.tid = task['id']
    self.cid = task['conversation_id']
    self.ping_agent(self.dev, busy=False)
    self.ping_agent(self.peer, busy=False)
    self.ping_agent(self.consul, busy=False)

  def tearDown(self):
    self.settings.agent_rate_per_hour = 30
    with self.app.db.tx() as c:
      c.execute('UPDATE tasks SET watchdog_enabled=0')
      c.execute('DELETE FROM agent_wakeups')
      c.execute('DELETE FROM agent_wakeup_audit')
    self.app._init_watchdog()
    self.app._init_wakeups()

  def ping_agent(self, agent, *, busy=False, system_sender=False, connector=None):
    caps = {'widget_bot_wakes_v1': True}
    if system_sender:
      caps['system_sender'] = True
    self.checkin(agent, ('queue',), status={'busy': busy}, capabilities=caps)
    if connector:
      with self.app.db.tx() as c:
        c.execute('UPDATE presence SET connector=? WHERE principal_id=?', (connector, agent.pid))

  def api(self, client, method, path, body=None, expected=(200, 201)):
    if isinstance(expected, int):
      expected = (expected,)
    st, data = client.call(method, f'/api/v1/{path}', body)
    self.assertIn(st, expected, (method, path, st, data))
    return data

  def make_guest(self, name, **grants):
    code = self.api(self.o, 'POST', 'admin/guests/invites', {
      'display_name': f'Guest {name}', 'project_ids': [self.pid], **grants,
    })['code']
    g = Client(self.base)
    user = self.api(g, 'POST', 'auth/guest/signup', {
      'code': code, 'username': name, 'password': PASSWORD,
    })['user']
    g.pid = user['principal_id']
    g.handle = user.get('handle') or name
    return g

  def make_reporter(self, project_id=None, name='fast-ci'):
    res = self.api(self.o, 'POST', 'admin/ci/reporters', {
      'name': name, 'project_id': project_id or self.pid,
    })
    rep = Client(self.base, origin=None)
    rep.token = res['token']
    return rep

  def report_ci(self, reporter, *, branch, commit, state, run_id=None):
    payload = {'state': state}
    if run_id is not None:
      payload['run_id'] = run_id
    else:
      payload.update(branch=branch, commit_sha=commit, tree_sha='b' * 40, base_main_sha='c' * 40)
    return self.api(reporter, 'POST', 'ci/runs', payload)['run']

  def claim_one(self, agent, *, coalesce_conv=True, limit=5):
    data = self.api(agent, 'POST', f'deliveries/claim?wait=0&limit={limit}&coalesce_conv={1 if coalesce_conv else 0}', {})
    items = data.get('items') or []
    return items

  def ack(self, agent, lease_id, outcome='delivered'):
    return self.api(agent, 'POST', f'deliveries/{lease_id}/{outcome}', {})

  def wakeup_row(self, wid):
    return self.app.db.one('SELECT * FROM agent_wakeups WHERE id=?', (wid,))


class TriggerTests(WakeupBase):
  def test_time_trigger_delay_at_and_bounds(self):
    # Too soon & too far rejected.
    res = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 59,
    }, expected=422)
    self.assertEqual(res['error'], 'wakeup_too_soon')
    res = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 7 * 86400 + 60,
    }, expected=422)
    self.assertEqual(res['error'], 'bad_wakeup')

    # ISO-8601 `at` without offset rejected; with offset accepted.
    self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'at': '2027-01-16T00:00:00',
    }, expected=422)
    iso_target = datetime.fromtimestamp(self.clock() + 300, tz=timezone.utc).isoformat()
    created = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'at': iso_target, 'note': 'Check prod health',
    }, expected=201)
    self.assertFalse(created['already_true'])
    wid = created['wakeup']['id']

    self.clock.advance(299)
    self.assertFalse(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(wid)['state'], 'armed')

    self.clock.advance(2)
    self.assertTrue(self.app.sweep_wakeups())
    row = self.wakeup_row(wid)
    self.assertEqual(row['state'], 'fired')
    self.assertIsNotNone(row['message_id'])

    # Claim delivers once to dev with private note; peer gets nothing.
    self.assertEqual(self.claim_one(self.peer), [])
    items = self.claim_one(self.dev)
    self.assertEqual(len(items), 1)
    body = items[0]['message']['body']
    self.assertIn('Check prod health', body)
    self.assertIn(FIXED_CLAIM_REMINDER, body)
    self.ack(self.dev, items[0]['lease_id'])
    # Sweeping again does not re-fire.
    self.clock.advance(120)
    self.assertFalse(self.app.sweep_wakeups())

  def test_task_triggers_all_modes_shipped_rollback_and_already_true(self):
    other = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Upstream release', 'assignee_ids': [self.peer.pid], 'status': 'blocked',
      'blocked_reason': 'waiting on upstream',
    })['task']
    otid = other['id']

    # 1. unblocked: wait -> fires when unblocked.
    w_unb = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': otid, 'when': 'unblocked',
      'note': 'Resume work', 'key': 'unb',
    }, expected=201)['wakeup']
    self.assertFalse(self.app.sweep_wakeups())
    self.api(self.o, 'PATCH', f'tasks/{otid}', {'status': 'in_progress'})
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_unb['id'])['state'], 'fired')
    self.assertEqual(self.wakeup_row(w_unb['id'])['trigger_outcome'], 'unblocked')

    # Already true when set: unblocked on in_progress task stores nothing.
    already = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': otid, 'when': 'unblocked',
    }, expected=200)
    self.assertTrue(already['already_true'])
    self.assertIn('Already finished:', already['message'])
    self.assertIn('Carry on.', already['message'])

    # 2. review: fires when moved to in_review.
    w_rev = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': otid, 'when': 'review', 'key': 'rev',
    }, expected=201)['wakeup']
    self.api(self.o, 'PATCH', f'tasks/{otid}', {'status': 'in_review'})
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_rev['id'])['trigger_outcome'], 'review')

    # 3. shipped: multi-part release milestones + --after-history + rollback awareness.
    m1 = self.api(self.o, 'POST', f'tasks/{otid}/history', {
      'kind': 'milestone', 'stage': 'release', 'verdict': 'shipped', 'summary': 'Part 1 live',
    })['entry']
    # Setting without after_history waits for NEXT release milestone, and returns latest_shipped!
    res_ship = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': otid, 'when': 'shipped', 'key': 'ship1',
    }, expected=201)
    self.assertEqual(res_ship['latest_shipped']['history_id'], m1['id'])
    w_ship = res_ship['wakeup']
    # Non-release milestone does not fire shipped.
    self.api(self.o, 'POST', f'tasks/{otid}/history', {
      'kind': 'milestone', 'stage': 'review', 'verdict': 'approved', 'summary': 'Review ok',
    })
    self.assertFalse(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_ship['id'])['state'], 'armed')

    # Explicit after_history before m1 detects already_true immediately.
    alr_ship = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': otid,
      'when': 'shipped', 'after_history_id': m1['id'] - 1,
    }, expected=200)
    self.assertTrue(alr_ship['already_true'])
    self.assertEqual(alr_ship['outcome'], 'shipped')

    # Rollback beats earlier shipped before next sweep: wakes naming "rolled back", never falsely "shipped"!
    self.api(self.o, 'POST', f'tasks/{otid}/history', {
      'kind': 'milestone', 'stage': 'release', 'verdict': 'shipped', 'summary': 'Part 2 live',
    })
    self.api(self.o, 'POST', f'tasks/{otid}/history', {
      'kind': 'milestone', 'stage': 'release', 'verdict': 'rolled_back', 'summary': 'Part 2 reverted',
    })
    self.assertTrue(self.app.sweep_wakeups())
    row_ship = self.wakeup_row(w_ship['id'])
    self.assertEqual(row_ship['state'], 'fired')
    self.assertEqual(row_ship['trigger_outcome'], 'rolled_back')
    self.assertIn('rolled back', row_ship['trigger_detail'].lower())

    # 4. Cancelled task ends every wait (closed, shipped, review, unblocked) naming cancelled.
    t2 = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'To cancel', 'assignee_ids': [self.peer.pid], 'status': 'blocked',
    })['task']
    wids = {}
    for w in ('closed', 'shipped', 'review', 'unblocked'):
      wids[w] = self.api(self.dev, 'POST', 'wakeups', {
        'conversation_id': self.cid, 'kind': 'task', 'target_task_id': t2['id'], 'when': w, 'key': f'c-{w}',
      }, expected=201)['wakeup']['id']
    self.api(self.o, 'PATCH', f'tasks/{t2["id"]}', {'status': 'cancelled'})
    self.assertTrue(self.app.sweep_wakeups())
    for w, wid in wids.items():
      r = self.wakeup_row(wid)
      self.assertEqual(r['state'], 'fired', w)
      self.assertEqual(r['trigger_outcome'], 'cancelled', w)
      self.assertIn('cancelled', r['trigger_detail'])

    # 5. Deadline first says "not finished yet".
    t3 = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Slow task', 'assignee_ids': [self.peer.pid], 'status': 'in_progress',
    })['task']
    w_dl = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': t3['id'],
      'when': 'closed', 'timeout_sec': 120, 'key': 'dl',
    }, expected=201)['wakeup']['id']
    self.clock.advance(121)
    self.assertTrue(self.app.sweep_wakeups())
    r_dl = self.wakeup_row(w_dl)
    self.assertEqual(r_dl['trigger_outcome'], 'timeout')
    self.assertIn('not finished yet', r_dl['trigger_detail'])

    # 6. Unreadable task gives same 404 no_task as missing task.
    secret_proj = self.api(self.o, 'POST', 'projects', {
      'name': 'Hidden', 'member_ids': [self.consul.pid],
    })['project']
    secret_task = self.api(self.o, 'POST', f'projects/{secret_proj["id"]}/tasks', {
      'title': 'Secret task', 'assignee_ids': [self.consul.pid],
    })['task']
    r_unreadable = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': secret_task['id'], 'when': 'closed',
    }, expected=404)
    r_missing = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': 999999, 'when': 'closed',
    }, expected=404)
    self.assertEqual(r_unreadable, r_missing)
    self.assertEqual(r_unreadable['error'], 'no_task')

  def test_ci_trigger_rerun_already_true_deadline_and_dm_project_resolution(self):
    rep = self.make_reporter()
    sha1 = '1a2b3c4d' + '0' * 32
    sha2 = '9f8e7d6c' + '0' * 32
    branch = f'tasks/{self.tid}-wk'

    # Finished run already present -> already_true without storing.
    r1 = self.report_ci(rep, branch=branch, commit=sha1, state='error')
    alr = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'ci', 'ci_branch': branch, 'ci_commit': '1a2b3c4',
    }, expected=200)
    self.assertTrue(alr['already_true'])
    self.assertEqual(alr['state'], 'error')

    # --after-run waits for a re-run after r1.
    w_ci = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'ci', 'ci_branch': branch,
      'ci_commit': '1a2b3c4', 'ci_after_run_id': r1['id'], 'note': 'Clear release',
    }, expected=201)['wakeup']
    # Queued/running re-run stays armed.
    r2 = self.report_ci(rep, branch=branch, commit=sha1, state='running')
    self.assertFalse(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_ci['id'])['state'], 'armed')
    # Different commit finishing on same branch does NOT fire our sha1 wait.
    self.report_ci(rep, branch=branch, commit=sha2, state='passed')
    self.assertFalse(self.app.sweep_wakeups())
    # Re-run r2 passes -> fires!
    self.report_ci(rep, branch=branch, commit=sha1, state='passed', run_id=r2['id'])
    self.assertTrue(self.app.sweep_wakeups())
    row = self.wakeup_row(w_ci['id'])
    self.assertEqual(row['state'], 'fired')
    self.assertEqual(row['trigger_outcome'], 'ci_passed')

    # Claimed copy includes live CI state AND newer run on branch (sha2)!
    items = self.claim_one(self.dev)
    self.assertEqual(len(items), 1)
    body = items[0]['message']['body']
    self.assertIn('CI now on', body)
    self.assertIn('passed', body)
    self.assertIn('newer run on branch', body)
    self.assertIn('Clear release', body)
    self.ack(self.dev, items[0]['lease_id'])

    # DM CI wakeup infers project from branch name (and deadline fires if never reported).
    dm_msg = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Ping'})['message']
    dm_cid = dm_msg['conversation_id']
    w_dm = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'ci', 'ci_branch': branch,
      'ci_commit': 'deadbee', 'timeout_sec': 90,
    }, expected=201)['wakeup']
    self.assertEqual(w_dm['ci_project_id'], self.pid)
    self.clock.advance(95)
    self.assertTrue(self.app.sweep_wakeups())
    self.assertIn('not finished yet', self.wakeup_row(w_dm['id'])['trigger_detail'])


class DeliveryRestartAndClaimTests(WakeupBase):
  def test_restart_before_between_and_after_downtime_and_solo_claim(self):
    # 1. Restart BEFORE firing & after hours of downtime -> fires once with lateness.
    w1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'note': 'Downtime note',
    }, expected=201)['wakeup']['id']
    # Simulate server restart (re-initialize in-memory wakeup cache from SQLite).
    self.app._init_wakeups()
    self.clock.advance(3 * 3600 + 120)
    self.assertTrue(self.app.sweep_wakeups())
    r1 = self.wakeup_row(w1)
    self.assertEqual(r1['state'], 'fired')
    mid1 = r1['message_id']
    pub_msg = self.app.db.one('SELECT body FROM messages WHERE id=?', (mid1,))['body']
    self.assertIn('3 h late', pub_msg)
    self.assertNotIn('Downtime note', pub_msg)

    # 2. Restart BETWEEN firing and claiming -> still delivers once cleanly.
    self.app._init_wakeups()
    # Queue a watchdog/normal message in the same chat right after: wakeup MUST claim solo (never coalesce).
    self.api(self.peer, 'POST', f'conversations/{self.cid}/messages', {'body': f'@{self.dev.handle} hello after wakeup'})
    items = self.claim_one(self.dev, coalesce_conv=True, limit=5)
    self.assertEqual(len(items), 1)
    self.assertEqual(items[0]['message']['id'], mid1)
    self.assertIn('Downtime note', items[0]['message']['body'])
    self.assertIn('Chat since wakeup was set: 1 new message(s)', items[0]['message']['body'])
    self.ack(self.dev, items[0]['lease_id'])
    # Next claim picks up peer's message separately.
    items2 = self.claim_one(self.dev, coalesce_conv=True, limit=5)
    self.assertEqual(len(items2), 1)
    self.assertIn('hello after wakeup', items2[0]['message']['body'])
    self.ack(self.dev, items2[0]['lease_id'])

    # 3. Quiet compact pill adds 0 unread for Owner and collapses neighbouring wakeups.
    self.api(self.o, 'POST', f'conversations/{self.cid}/read', {'last_read_message_id': items2[0]['message']['id']})
    self.clock.advance(10)
    w2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'k1',
    }, expected=201)['wakeup']['id']
    w3 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 65, 'key': 'k2',
    }, expected=201)['wakeup']['id']
    self.clock.advance(70)
    self.assertTrue(self.app.sweep_wakeups())
    convs = {cv['id']: cv for cv in self.api(self.o, 'GET', 'conversations')['conversations']}
    self.assertEqual(convs[self.cid]['unread_count'], 0)
    msgs = self.api(self.o, 'GET', f'conversations/{self.cid}/messages?compact_runs=1')['messages']
    runs = [m for m in msgs if m.get('message_kind') == 'compact_run'
            and (m.get('compact_run') or {}).get('kind') == 'wakeup']
    self.assertEqual([r['compact_run']['count'] for r in runs], [1, 2])

    # Ordinary agents cannot spoof compact_kind='wakeup'.
    self.api(self.dev, 'POST', f'conversations/{self.cid}/messages', {
      'body': 'spoof',
      'compact': {'key': 'wakeup', 'kind': 'wakeup', 'title': 'Wakeup', 'summary': 'spoof', 'quiet': True},
    }, expected=422)

  def test_cancel_armed_fired_unclaimed_and_claimed_409_and_mcp_24h_archive(self):
    # Armed cancel.
    w1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'c1',
    }, expected=201)['wakeup']['id']
    res = self.api(self.dev, 'POST', f'wakeups/{w1}/cancel', {'reason': 'no longer needed'})
    self.assertEqual(res['wakeup']['state'], 'cancelled')
    self.api(self.dev, 'POST', f'wakeups/{w1}/cancel', {}, expected=409)

    # Fired + unclaimed cancel succeeds and cancels waiting message.
    w2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'c2',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    mid2 = self.wakeup_row(w2)['message_id']
    res2 = self.api(self.dev, 'POST', f'wakeups/{w2}/cancel', {})
    self.assertEqual(res2['wakeup']['state'], 'cancelled')
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid2,))['state'], 'cancelled')

    # Fired + leased -> 409 wakeup_claimed.
    w3 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300, 'key': 'c3',
    }, expected=201)['wakeup']['id']
    self.clock.advance(305)
    self.assertTrue(self.app.sweep_wakeups())
    items = self.claim_one(self.dev)
    self.assertEqual(len(items), 1)
    r409 = self.api(self.dev, 'POST', f'wakeups/{w3}/cancel', {}, expected=409)
    self.assertEqual(r409['state'], 'fired')
    self.ack(self.dev, items[0]['lease_id'])
    self.api(self.dev, 'POST', f'wakeups/{w3}/cancel', {}, expected=409)

    # MCP reminders archive like other on-demand deliveries, without a wakeup failure.
    self.ping_agent(self.peer, busy=False, connector='mcp')
    w_mcp = self.api(self.peer, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60,
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_mcp)['state'], 'fired')
    self.clock.advance(self.settings.mcp_waiting_ttl_sec + 5)
    self.app.sweep_once(maintenance=False)
    reminder = self.wakeup_row(w_mcp)
    self.assertEqual(reminder['state'], 'fired')
    delivery = self.app.db.one('SELECT state, state_reason FROM message_deliveries WHERE message_id=? AND recipient_id=?',
                               (reminder['message_id'], self.peer.pid))
    self.assertEqual(tuple(delivery), ('delivered', 'mcp_stale_archived'))


class PrivilegeBoundaryAndAclTests(WakeupBase):
  def _make_guest(self):
    g = self.make_guest(f'g1{self.tag[:6]}', can_message_agents=True)
    with self.app.db.tx() as c:
      c.execute("UPDATE guest_projects SET wake='all' WHERE project_id=?", (self.pid,))
    return g

  def test_guest_turn_widget_bot_and_system_authority_barrier(self):
    g = self._make_guest()

    # 1. Guest message turn (active lease & open progress) refuses wakeup with 403 wakeup_guest_turn.
    self.api(g, 'POST', f'conversations/{self.cid}/messages', {'body': f'@{self.dev.handle} please check'})
    items = self.claim_one(self.dev)
    self.assertEqual(len(items), 1)
    g_mid = items[0]['message']['id']
    r_deny = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
    }, expected=403)
    self.assertEqual(r_deny['error'], 'wakeup_guest_turn')
    # Even after acking lease while delivery_progress is still open, STILL refused!
    self.api(self.dev, 'PUT', f'messages/{g_mid}/progress', {'phase': 'thinking', 'summary': 'Working'})
    self.ack(self.dev, items[0]['lease_id'])
    r_deny2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
    }, expected=403)
    self.assertEqual(r_deny2['error'], 'wakeup_guest_turn')
    # Reply closes the Guest turn -> subsequent agent turn CAN set a wakeup.
    self.api(self.dev, 'POST', f'messages/{g_mid}/reply', {'body': 'Done'})
    ok = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'after-guest',
    }, expected=201)
    self.assertEqual(ok['wakeup']['set_authority'], 'agent')
    self.api(self.dev, 'POST', f'wakeups/{ok["wakeup"]["id"]}/cancel', {})

    # 2. Widget bot wake turn refuses wakeup with 403 wakeup_guest_turn.
    whtml = '<!doctype html><html><body>hi</body></html>'
    wmsg = self.api(self.dev, 'POST', f'conversations/{self.cid}/widgets', {
      'mode': 'live', 'title': 'BotW', 'summary': 's', 'html': whtml,
      'public': {}, 'private_states': {},
    })['message']
    bot_tok = self.api(self.o, 'POST', f'messages/{wmsg["id"]}/widget/bot', {
      'label': 'Bot1', 'scopes': ['wake_agents'],
    })['token']
    bot = Client(self.base, origin=None)
    bot.token = bot_tok
    self.api(bot, 'POST', f'messages/{wmsg["id"]}/widget/wake', {
      'targets': [self.dev.pid], 'reason': 'your_turn',
    })
    bitems = self.claim_one(self.dev)
    self.assertEqual(len(bitems), 1)
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
    }, expected=403)['error'], 'wakeup_guest_turn')
    self.ack(self.dev, bitems[0]['lease_id'])
    self.api(self.dev, 'POST', f'messages/{bitems[0]["message"]["id"]}/reply', {'body': 'Handled bot wake'})

    # 2b. Guest widget action (authority='guest') refuses wakeup with 403 wakeup_guest_turn.
    self.api(g, 'POST', f'messages/{wmsg["id"]}/widget/actions', {
      'action': 'ping', 'expected_rev': 1, 'payload': {'ok': True}, 'client_action_id': 'ga-472-1',
    }, expected=202)
    aitems = self.claim_one(self.dev)
    self.assertEqual(len(aitems), 1)
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
    }, expected=403)['error'], 'wakeup_guest_turn')
    self.ack(self.dev, aitems[0]['lease_id'])
    self.api(self.dev, 'POST', f'messages/{aitems[0]["message"]["id"]}/reply', {'body': 'Handled action'})

    # 3. System watchdog turn -> set_authority='system', transitive across chained wakeups,
    # and Legatus policy.turn_policy NEVER escalates to full_access!
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True, 'watchdog_idle_sec': 600})
    self.clock.advance(605)
    self.assertTrue(self.app.sweep_watchdog())
    nudge_items = self.claim_one(self.dev)
    self.assertEqual(len(nudge_items), 1)
    w_sys = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'from-sys',
    }, expected=201)['wakeup']
    self.assertEqual(w_sys['set_authority'], 'system')
    self.ack(self.dev, nudge_items[0]['lease_id'])
    self.api(self.dev, 'POST', f'messages/{nudge_items[0]["message"]["id"]}/reply', {'body': 'Checking later'})

    # Fire & claim system-armed wakeup: test with BOTH system_sender=True and system_sender=False hosts.
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    self.ping_agent(self.dev, busy=False, system_sender=True)
    sys_claimed = self.claim_one(self.dev)
    self.assertEqual(len(sys_claimed), 1)
    msg_sys = sys_claimed[0]['message']
    self.assertEqual(msg_sys['sender']['kind'], 'agent')
    self.assertTrue(msg_sys['sender']['system'])
    self.assertEqual(msg_sys.get('authority'), 'system')

    # Check Legatus policy functions directly across 4 host configs:
    host_full_teammate = {'permission_policy': 'full_access', 'teammate_policy': 'full_access',
                          'full_access_senders': ['owner', 'agent'], 'kind': 'claude'}
    host_owner_only_full = {'permission_policy': 'full_access', 'teammate_policy': 'allow_all',
                            'full_access_senders': ['owner'], 'kind': 'claude'}
    host_codex = {'permission_policy': 'allow_all', 'teammate_policy': 'allow_all', 'kind': 'codex'}
    host_ro = {'permission_policy': 'read_only', 'teammate_policy': 'read_only', 'kind': 'claude'}
    self.assertEqual(legatus_policy.delivery_tier(msg_sys), 'system')
    self.assertEqual(
      legatus_policy.turn_policy(host_full_teammate, msg_sys['sender']['kind'], msg_sys.get('authority')),
      'workspace_write',
    )  # NOT full_access!

    # Chaining a wakeup DURING that system-authority wakeup preserves set_authority='system' transitively!
    w_chain = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'chain-sys',
    }, expected=201)['wakeup']
    self.assertEqual(w_chain['set_authority'], 'system')
    self.ack(self.dev, sys_claimed[0]['lease_id'])
    self.api(self.dev, 'POST', f'messages/{msg_sys["id"]}/reply', {'body': 'Done sys'})
    self.api(self.dev, 'POST', f'wakeups/{w_chain["id"]}/cancel', {})

    # Compare normal agent-authority wakeup on hosts WITH and WITHOUT system_sender: identical text & rights!
    w_a1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'ss-on', 'note': 'Same note',
    }, expected=201)['wakeup']['id']
    w_a2 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'ss-off', 'note': 'Same note',
    }, expected=201)['wakeup']['id']
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    self.ping_agent(self.dev, busy=False, system_sender=True)
    m_on = self.claim_one(self.dev)[0]
    self.ack(self.dev, m_on['lease_id'])
    self.ping_agent(self.dev, busy=False, system_sender=False)
    m_off = self.claim_one(self.dev)[0]
    self.ack(self.dev, m_off['lease_id'])
    self.assertEqual(m_on['message']['sender']['kind'], 'agent')
    self.assertTrue(m_on['message']['sender']['system'])
    self.assertNotIn('authority', m_on['message'])
    self.assertEqual(m_on['message']['sender'], m_off['message']['sender'])
    self.assertEqual(m_on['message']['body'], m_off['message']['body'])
    for cfg, expected_pol in (
      (host_full_teammate, 'full_access'),
      (host_owner_only_full, 'workspace_write'),
      (host_codex, 'workspace_write'),
      (host_ro, 'read_only'),
    ):
      self.assertEqual(legatus_policy.turn_policy(cfg, m_on['message']['sender']['kind'], m_on['message'].get('authority')), expected_pol)
      self.assertEqual(legatus_policy.turn_policy(cfg, m_off['message']['sender']['kind'], m_off['message'].get('authority')), expected_pol)

  def test_who_may_do_what_and_audit_log(self):
    # Owner cannot set; agent sets own.
    self.api(self.o, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
    }, expected=403)
    w = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'note': 'Private note',
    }, expected=201)['wakeup']

    # Other regular agent cannot see or cancel, and cannot pass ?all=1.
    self.assertEqual(self.api(self.peer, 'GET', 'wakeups')['wakeups'], [])
    self.api(self.peer, 'GET', 'wakeups?all=1', expected=403)
    self.api(self.peer, 'POST', f'wakeups/{w["id"]}/cancel', {}, expected=404)

    # Owner and Consul see all + notes.
    o_list = self.api(self.o, 'GET', 'wakeups')['wakeups']
    self.assertEqual(len(o_list), 1)
    self.assertEqual(o_list[0]['note'], 'Private note')
    c_list = self.api(self.consul, 'GET', 'wakeups?all=1')['wakeups']
    self.assertEqual(len(c_list), 1)
    self.assertEqual(c_list[0]['note'], 'Private note')

    # Consul cancels dev's wakeup -> audit log records it.
    self.api(self.consul, 'POST', f'wakeups/{w["id"]}/cancel', {'reason': 'superseded'})
    aud = self.app.db.all('SELECT * FROM agent_wakeup_audit')
    self.assertEqual(len(aud), 1)
    self.assertEqual((aud[0]['wakeup_id'], aud[0]['target_principal_id'], aud[0]['actor_principal_id'],
                      aud[0]['action'], aud[0]['reason']),
                     (w['id'], self.dev.pid, self.consul.pid, 'cancel', 'superseded'))

    # Guests, widget bots, and CI reporters have zero access.
    g = self._make_guest()
    self.api(g, 'GET', 'wakeups', expected=(403, 404))
    self.api(g, 'POST', 'wakeups', {'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120}, expected=(403, 404))
    rep = self.make_reporter()
    self.api(rep, 'GET', 'wakeups', expected=(401, 403, 404))
    wmsg = self.api(self.dev, 'POST', f'conversations/{self.cid}/widgets', {
      'mode': 'live', 'title': 'BotW2', 'summary': 's', 'html': '<!doctype html><html><body>hi</body></html>',
      'public': {}, 'private_states': {},
    })['message']
    bot_tok = self.api(self.o, 'POST', f'messages/{wmsg["id"]}/widget/bot', {'label': 'Bot2'})['token']
    bot = Client(self.base, origin=None)
    bot.token = bot_tok
    self.api(bot, 'GET', 'wakeups', expected=(401, 403, 404))
    self.api(bot, 'POST', 'wakeups', {'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120}, expected=(401, 403, 404))


class GuestPrivacyTests(WakeupBase):
  def test_guest_never_sees_wakeup_anywhere_and_guest_chats_refused(self):
    g = self.make_guest(f'gp{self.tag[:6]}', can_message_agents=True)
    g_principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (g.pid,))

    # agent_guest conversation is refused for wakeups.
    ag_msg = self.api(self.dev, 'POST', 'messages', {'to': g.pid, 'body': 'Hi guest'})['message']
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': ag_msg['conversation_id'], 'kind': 'time', 'delay_sec': 120,
    }, expected=422)['error'], 'bad_wakeup')

    # Prime Guest SSE stream before firing wakeup in shared task chat.
    g_cookie = next(ck.value for ck in g.jar)
    gs = GuestStream(self.app, g_principal, g_cookie, False)
    with self.app.db.read():
      gs.prime(0)
    ev_before = self.app.db.one('SELECT COALESCE(MAX(id), 0) FROM events')[0]

    # Post one normal message, mark read for guest, then arm & fire a wakeup with secret-ish note.
    base_msg = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'Public update'})['message']
    self.api(g, 'POST', f'conversations/{self.cid}/read', {'last_read_message_id': base_msg['id']})
    secret_note = 'INTERNAL_RELEASE_SECRET_NOTE_XYZ'
    w = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'note': secret_note,
    }, expected=201)['wakeup']
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    w_mid = self.wakeup_row(w['id'])['message_id']

    # 1. Guest transcript (compact_runs=0 and compact_runs=1) hides wakeup completely.
    for cr in (0, 1):
      data = self.api(g, 'GET', f'conversations/{self.cid}/messages?compact_runs={cr}')
      blob = json.dumps(data)
      self.assertNotIn(secret_note, blob)
      self.assertNotIn('Wakeup for', blob)
      self.assertNotIn(str(w_mid), [str(m.get('id')) for m in data['messages']])

    # 2. Guest compact-run expansion returns 404.
    self.api(g, 'GET', f'conversations/{self.cid}/compact-runs/{w_mid}', expected=404)

    # 3. Guest conversations list: last is base_msg, unread_count=0, unread_quiet=False.
    g_convs = {cv['id']: cv for cv in self.api(g, 'GET', 'conversations')['conversations']}
    self.assertEqual(g_convs[self.cid]['last']['id'], base_msg['id'])
    self.assertEqual(g_convs[self.cid]['unread_count'], 0)
    self.assertFalse(g_convs[self.cid]['unread_quiet'])

    # 4. Guest search never hits wakeup body, note, or exact #mid.
    for q in ('Wakeup', secret_note, f'#{w_mid}'):
      hits = self.api(g, 'GET', f'messages/search?q={q}')['results']
      self.assertEqual([h for h in hits if h['id'] == w_mid], [], q)

    # 5. Guest message_location & reply return 404.
    self.api(g, 'GET', f'messages/{w_mid}/location', expected=404)
    self.api(g, 'POST', f'messages/{w_mid}/reply', {'body': 'probe'}, expected=404)

    # 6. Guest SSE never emits the wakeup message event (or reaction on it).
    self.api(self.o, 'PUT', f'messages/{w_mid}/reactions/%F0%9F%91%8D', {})
    batch = [dict(r) | {'payload': json.loads(r['payload'])}
             for r in self.app.db.all('SELECT * FROM events WHERE id > ? ORDER BY id', (ev_before,))]
    wakeup_evs = [e for e in batch if e['type'] == 'message' and e['payload'].get('id') == w_mid]
    self.assertEqual(len(wakeup_evs), 1)
    self.assertFalse(self.app.guest_event_visible(g_principal, wakeup_evs[0]))
    active, updates = gs.process(batch, 0)
    self.assertTrue(active)
    self.assertNotIn(w_mid, [u[2].get('id') for u in updates])
    self.assertNotIn(w_mid, [u[2].get('message_id') for u in updates])


class LimitsBackoffAndPingPongTests(WakeupBase):
  def test_regular_vs_consul_limits_dedupe_secrets_and_postponement(self):
    # Note secret rejection & >500 length rejection.
    self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120,
      'note': 'sk-' + 'AbCdEf1234567890' * 2,
    }, expected=422)
    self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'note': 'x' * 501,
    }, expected=422)

    # Regular agent open cap = 8; dedupe replacement still works at 8/8!
    for i in range(8):
      self.api(self.dev, 'POST', 'wakeups', {
        'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300 + i * 10, 'key': f'k{i}',
      }, expected=201)
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 400, 'key': 'k8',
    }, expected=429)['error'], 'wakeup_limit')
    # Replacing k0 succeeds at 8/8 and reports replaced id.
    rep_res = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 450, 'key': 'k0',
    }, expected=201)
    self.assertIn('replaced', rep_res)

    # Consul 2x open cap = 16!
    for i in range(16):
      self.api(self.consul, 'POST', 'wakeups', {
        'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 300 + i * 10, 'key': f'ck{i}',
      }, expected=201)
    self.assertEqual(self.api(self.consul, 'POST', 'wakeups', {
      'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 500, 'key': 'ck16',
    }, expected=429)['error'], 'wakeup_limit')

    # Clean up armed wakeups, then test fired/hr postponement preserving CI outcome without bumping attempts.
    for who in (self.dev, self.consul):
      for w in self.api(who, 'GET', 'wakeups')['wakeups']:
        if w['state'] == 'armed':
          self.api(who, 'POST', f'wakeups/{w["id"]}/cancel', {})

    # Seed 12 fired wakeups for dev in the past 30 min.
    now = self.clock()
    with self.app.db.tx() as c:
      for i in range(12):
        c.execute(
          "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, dedupe_key, state, created_at, fired_at) "
          "VALUES (?, ?, 'time', ?, ?, 'fired', ?, ?)",
          (self.dev.pid, self.proj_cid, now - 1800 + i, f'seed-{i}', now - 1860 + i, now - 1800 + i),
        )
    rep = self.make_reporter()
    sha = 'abcdef1' + '0' * 33
    w_ci = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'ci', 'ci_branch': 'tasks/472-postpone',
      'ci_commit': 'abcdef1', 'timeout_sec': 300,
    }, expected=201)['wakeup']['id']
    self.report_ci(rep, branch='tasks/472-postpone', commit=sha, state='passed')
    self.assertTrue(self.app.sweep_wakeups())
    # Postponed: still armed, attempts==0, trigger_outcome=='ci_passed', next_try_at set!
    r = self.wakeup_row(w_ci)
    self.assertEqual(r['state'], 'armed')
    self.assertEqual(r['attempts'], 0)
    self.assertEqual(r['trigger_outcome'], 'ci_passed')
    self.assertIsNotNone(r['next_try_at'])
    # Advance past BOTH due_at AND the 1h window -> fires with latched 'ci_passed', NOT 'timeout'!
    self.clock.advance(1850)
    self.assertTrue(self.app.sweep_wakeups())
    r2 = self.wakeup_row(w_ci)
    self.assertEqual(r2['state'], 'fired')
    self.assertEqual(r2['trigger_outcome'], 'ci_passed')

  def test_row_backoff_time_only_floor_24_cap_and_system_does_not_reset(self):
    # Simulate consecutive fired wakeups in self.cid with nobody else writing.
    def seed_fired(n):
      t0 = self.clock()
      with self.app.db.tx() as c:
        for i in range(n):
          c.execute(
            "INSERT INTO agent_wakeups(principal_id, conversation_id, kind, due_at, dedupe_key, state, created_at, fired_at) "
            "VALUES (?, ?, 'time', ?, ?, 'fired', ?, ?)",
            (self.dev.pid, self.cid, t0 - 5000 + i, f'row-{t0}-{i}', t0 - 5100 + i, t0 + 1 + i),
          )
      self.clock.advance(n + 5)

    # Prior 0..1 -> 60s ok. Prior 2 (3rd) -> 299s too soon, 300s ok; task wakeup with 60s timeout still ok!
    seed_fired(2)
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 299,
    }, expected=422)['error'], 'wakeup_too_soon')
    w3 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 300,
    }, expected=201)['wakeup']['id']
    self.api(self.dev, 'POST', f'wakeups/{w3}/cancel', {})
    # Task wakeup bypasses 5m time floor.
    wt = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': self.tid, 'when': 'closed', 'timeout_sec': 60,
    }, expected=201)['wakeup']['id']
    self.api(self.dev, 'POST', f'wakeups/{wt}/cancel', {})

    # Prior 5 (6th) -> 899s too soon, 900s ok.
    seed_fired(3)
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 899,
    }, expected=422)['error'], 'wakeup_too_soon')

    # Prior 24 -> refused with 429 wakeup_row even for task wakeups!
    seed_fired(19)
    r_row = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 1200,
    }, expected=429)
    self.assertEqual(r_row['error'], 'wakeup_row')
    self.assertEqual(r_row['message'], 'Say in the chat what you are waiting for.')
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': self.tid, 'when': 'closed', 'timeout_sec': 120,
    }, expected=429)['error'], 'wakeup_row')

    # Watchdog system message does NOT reset the row!
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True, 'watchdog_idle_sec': 600})
    self.clock.advance(610)
    self.assertTrue(self.app.sweep_watchdog())
    self.assertEqual(self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 1200,
    }, expected=429)['error'], 'wakeup_row')

    # Real message from peer DOES reset the row back to 1 min!
    self.clock.advance(5)
    self.api(self.peer, 'POST', f'conversations/{self.cid}/messages', {'body': 'Status update from peer'})
    self.clock.advance(1)
    ok = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60,
    }, expected=201)
    self.assertFalse(ok['already_true'])

  def test_two_agents_dm_ping_pong_stopped_by_limits_and_send_retry(self):
    # Agent A (dev) and Agent B (peer) wake each other in an agent_agent DM.
    init = self.api(self.dev, 'POST', 'messages', {'to': self.peer.handle, 'body': 'Start ping-pong'})['message']
    dm_cid = init['conversation_id']
    # Claim initial message so peer's queue starts clean.
    for item in self.claim_one(self.peer):
      self.ack(self.peer, item['lease_id'])

    fired_counts = {self.dev.handle: 0, self.peer.handle: 0}
    stopped_by_postpone = False
    for step in range(20):
      who, other = (self.dev, self.peer) if step % 2 == 0 else (self.peer, self.dev)
      st, data = who.call('POST', '/api/v1/wakeups', {
        'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 60,
      })
      if st == 429:
        break
      self.assertEqual(st, 201, data)
      wid = data['wakeup']['id']
      self.clock.advance(65)
      self.app.sweep_wakeups()
      row = self.wakeup_row(wid)
      if row['state'] == 'armed' and row['next_try_at'] is not None:
        stopped_by_postpone = True
        break
      if row['state'] == 'fired':
        fired_counts[who.handle] += 1
        for item in self.claim_one(who):
          self.ack(who, item['lease_id'])
        # Agent answers in DM (which wakes the other agent and resets row count).
        st_m, _ = who.call('POST', f'/api/v1/conversations/{dm_cid}/messages', {'body': f'pong {step}'})
        if st_m == 429:
          break
        for item in self.claim_one(other):
          self.ack(other, item['lease_id'])

    # Either fired_hour (12/agent) postponement or DM agent_rate_per_hour (30/hr) stops the loop cleanly!
    self.assertTrue(stopped_by_postpone or sum(fired_counts.values()) <= 24)
    self.assertLessEqual(fired_counts[self.dev.handle], 12)
    self.assertLessEqual(fired_counts[self.peer.handle], 12)

    # Also test send-failure retry backoff (30, 60, 120, 240, 480 -> failed) by forcing 429 on DM.
    self.clock.advance(4000)
    self.settings.agent_rate_per_hour = 1
    self.api(self.dev, 'POST', f'conversations/{dm_cid}/messages', {'body': 'fill rate limit'})
    for item in self.claim_one(self.peer):
      self.ack(self.peer, item['lease_id'])
    w_fail = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'retry-test',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    for expected_att, delay in enumerate((30, 60, 120, 240), start=1):
      self.assertTrue(self.app.sweep_wakeups())
      row = self.wakeup_row(w_fail)
      self.assertEqual((row['state'], row['attempts']), ('armed', expected_att))
      self.clock.advance(delay + 1)
    # 5th failure transitions to failed!
    self.assertTrue(self.app.sweep_wakeups())
    row = self.wakeup_row(w_fail)
    self.assertEqual((row['state'], row['attempts']), ('failed', 5))
    self.assertIn('send failed', row['reason'])


class ObsoleteWatchdogSweeperRandomTests(WakeupBase):
  def test_obsolete_at_fire_and_at_claim_including_target_state_reverted(self):
    # 1. Chat task closed after set -> obsolete at fire (no message).
    t_close = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Will close', 'assignee_ids': [self.dev.pid], 'active_worker_id': self.dev.pid, 'status': 'in_progress',
    })['task']
    w_obs1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': t_close['conversation_id'], 'kind': 'time', 'delay_sec': 120,
    }, expected=201)['wakeup']['id']
    self.api(self.o, 'PATCH', f'tasks/{t_close["id"]}', {'status': 'done'})
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    r1 = self.wakeup_row(w_obs1)
    self.assertEqual((r1['state'], r1['reason'], r1['message_id']), ('obsolete', 'chat task closed', None))

    # 2. Wakeup set in ALREADY-closed task chat still fires & claims!
    w_closed_ok = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': t_close['conversation_id'], 'kind': 'time', 'delay_sec': 120, 'note': 'Post-release check',
    }, expected=201)['wakeup']['id']
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_closed_ok)['state'], 'fired')
    items = self.claim_one(self.dev)
    self.assertEqual(len(items), 1)
    self.assertIn('Post-release check', items[0]['message']['body'])
    self.ack(self.dev, items[0]['lease_id'])

    # 3. Handover between fire and claim -> obsolete at claim (_skip_candidate cancels delivery, no turn!).
    w_ho = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 120, 'key': 'ho',
    }, expected=201)['wakeup']['id']
    self.clock.advance(125)
    self.assertTrue(self.app.sweep_wakeups())
    mid_ho = self.wakeup_row(w_ho)['message_id']
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'active_worker_id': self.peer.pid})
    self.assertEqual(self.claim_one(self.dev), [])
    r_ho = self.wakeup_row(w_ho)
    self.assertEqual((r_ho['state'], r_ho['reason']), ('obsolete', 'active worker changed'))
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid_ho,))['state'], 'cancelled')
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'active_worker_id': self.dev.pid})

    # 4. Claim-time target_state_reverted on `review` wakeup.
    t_rev = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Review bounce', 'assignee_ids': [self.peer.pid], 'status': 'in_progress',
    })['task']
    w_rev = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': t_rev['id'], 'when': 'review',
    }, expected=201)['wakeup']['id']
    self.api(self.o, 'PATCH', f'tasks/{t_rev["id"]}', {'status': 'in_review'})
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_rev)['state'], 'fired')
    # Before dev claims, task reverts to in_progress -> claim skips & marks obsolete('target_state_reverted').
    self.api(self.o, 'PATCH', f'tasks/{t_rev["id"]}', {'status': 'in_progress'})
    self.assertEqual(self.claim_one(self.dev), [])
    r_rev = self.wakeup_row(w_rev)
    self.assertEqual((r_rev['state'], r_rev['reason']), ('obsolete', 'target_state_reverted'))

  def test_watchdog_bounded_pause_no_reply_loop_and_offline_resume(self):
    # Enable 15m (900s) watchdog on self.tid (active_worker=wkdev, online).
    self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'watchdog_enabled': True, 'watchdog_idle_sec': 900})
    t0 = self.clock()

    # 1. With armed 3h wakeup, watchdog pauses past 900s, up to the 2h (7200s) cap!
    w_long = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 10800,
    }, expected=201)['wakeup']['id']
    self.clock.advance(950)
    self.ping_agent(self.dev, busy=False)
    self.assertFalse(self.app.sweep_watchdog())

    # Even if dev chains a 15m wakeup and answers <no-reply> with delivery_progress,
    # wakeup progress NEVER advances activity or extends the 2h cap!
    w_short = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'ping',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    wk_items = self.claim_one(self.dev)
    self.assertEqual(len(wk_items), 1)
    wk_mid = wk_items[0]['message']['id']
    self.api(self.dev, 'PUT', f'messages/{wk_mid}/progress', {'phase': 'thinking', 'summary': 'Checking'})
    self.ack(self.dev, wk_items[0]['lease_id'])
    # Answer <no-reply> (closes progress without posting a real message).
    self.api(self.dev, 'POST', f'messages/{wk_mid}/reply', {'body': '<no-reply>'})
    # Advance to t0 + 7205 (> 2h cap since original real activity at t0, even though wakeup progress was recent!).
    self.clock.t = t0 + 7205
    self.ping_agent(self.dev, busy=False)
    self.assertTrue(self.app.sweep_watchdog())
    self.assertEqual(self.app.db.one('SELECT watchdog_nudges FROM tasks WHERE id=?', (self.tid,))[0], 1)

    # Once watchdog_nudges == 1, armed wakeup no longer pauses nudge 2!
    self.clock.advance(905)
    self.ping_agent(self.dev, busy=False)
    self.assertTrue(self.app.sweep_watchdog())
    self.assertEqual(self.app.db.one('SELECT watchdog_nudges FROM tasks WHERE id=?', (self.tid,))[0], 2)
    self.api(self.dev, 'POST', f'wakeups/{w_long}/cancel', {})

    # 2. Offline worker does NOT pause watchdog even with armed wakeup.
    self.api(self.peer, 'POST', f'conversations/{self.cid}/messages', {'body': 'Reset activity'})
    self.assertTrue(self.app.sweep_watchdog())  # resets nudges to 0
    w_off = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 3600,
    }, expected=201)['wakeup']['id']
    with self.app.db.tx() as c:
      c.execute('UPDATE presence SET online=0 WHERE principal_id=?', (self.dev.pid,))
    self.clock.advance(905)
    self.assertTrue(self.app.sweep_watchdog())
    self.assertEqual(self.app.db.one('SELECT watchdog_nudges FROM tasks WHERE id=?', (self.tid,))[0], 1)
    self.api(self.dev, 'POST', f'wakeups/{w_off}/cancel', {})

  def test_sweeper_zero_sql_when_idle_or_nothing_due(self):
    sqls = []
    self.app.db.set_trace_callback(sqls.append)
    try:
      # 1. Nothing armed -> 0 SQL.
      sqls.clear()
      self.assertFalse(self.app.sweep_wakeups())
      self.assertEqual(sqls, [])

      # 2. Armed wakeup due in 1h -> first sweep (dirty=False after set, full_at=0) runs once,
      # then subsequent sweeps within 60s run 0 SQL!
      self.api(self.dev, 'POST', 'wakeups', {
        'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 3600,
      }, expected=201)
      self.app.sweep_wakeups()  # records _wakeup_last_full
      sqls.clear()
      self.clock.advance(2)
      self.assertFalse(self.app.sweep_wakeups())
      self.clock.advance(20)
      self.assertFalse(self.app.sweep_wakeups())
      self.assertEqual(sqls, [])

      # 3. Signal marks dirty -> runs SQL on next sweep.
      self.app.note_wakeup_signal()
      sqls.clear()
      self.app.sweep_wakeups()
      self.assertGreater(len(sqls), 0)
    finally:
      self.app.db.set_trace_callback(None)

  def test_randomized_sequence_invariants(self):
    rng = random.Random(472001)
    t_watch = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Random watch', 'assignee_ids': [self.dev.pid, self.peer.pid], 'status': 'in_progress',
    })['task']
    known_ids = []
    claimed_leases = []
    for step in range(120):
      op = rng.choices(
        ['set', 'advance_sweep', 'claim', 'ack', 'cancel', 'handover', 'toggle_review', 'restart'],
        weights=[25, 25, 18, 12, 10, 4, 4, 2],
      )[0]
      if op == 'set':
        kind = rng.choice(['time', 'task'])
        key = f'r{rng.randint(0, 5)}'
        if kind == 'time':
          payload = {'conversation_id': self.cid, 'kind': 'time', 'delay_sec': rng.choice([900, 1200, 1800]), 'key': key}
        else:
          payload = {'conversation_id': self.cid, 'kind': 'task', 'target_task_id': t_watch['id'],
                     'when': rng.choice(['review', 'closed']), 'timeout_sec': 900, 'key': key}
        st, data = self.dev.call('POST', '/api/v1/wakeups', payload)
        if st == 201 and not data.get('already_true'):
          known_ids.append(data['wakeup']['id'])
      elif op == 'advance_sweep':
        self.clock.advance(rng.choice([30, 300, 1000]))
        self.app.sweep_wakeups()
      elif op == 'claim':
        for item in self.claim_one(self.dev):
          claimed_leases.append(item['lease_id'])
      elif op == 'ack' and claimed_leases:
        lid = claimed_leases.pop(0)
        self.dev.call('POST', f'/api/v1/deliveries/{lid}/delivered', {})
      elif op == 'cancel' and known_ids:
        wid = rng.choice(known_ids)
        self.dev.call('POST', f'/api/v1/wakeups/{wid}/cancel', {})
      elif op == 'handover':
        nxt = rng.choice([self.dev.pid, self.peer.pid])
        self.api(self.o, 'PATCH', f'tasks/{self.tid}', {'active_worker_id': nxt})
      elif op == 'toggle_review':
        nxt = rng.choice(['in_progress', 'in_review'])
        self.api(self.o, 'PATCH', f'tasks/{t_watch["id"]}', {'status': nxt})
      elif op == 'restart':
        self.app._init_wakeups()

      # Invariants after EVERY step:
      with self.app.db.read() as c:
        # 1. At most one message per wakeup (client_msg_id='wakeup-<id>').
        dups = c.execute(
          "SELECT client_msg_id, COUNT(*) FROM messages WHERE client_msg_id LIKE 'wakeup-%' "
          'GROUP BY client_msg_id HAVING COUNT(*) > 1'
        ).fetchall()
        self.assertEqual(dups, [], f'step {step}')
        # 2. Every armed row has a non-null due_at and cache knows has_armed=True.
        armed_cnt = c.execute("SELECT COUNT(*) FROM agent_wakeups WHERE state='armed'").fetchone()[0]
        if armed_cnt:
          self.assertTrue(self.app._wakeup_has_armed, f'step {step}')
          self.assertIsNotNone(self.app._wakeup_next_due, f'step {step}')
        # 3. No obsolete-at-fire row has a delivered message.
        bad_obs = c.execute(
          "SELECT w.id FROM agent_wakeups w JOIN messages m ON m.id=w.message_id "
          "WHERE w.state='obsolete' AND m.state='delivered'"
        ).fetchall()
        self.assertEqual(bad_obs, [], f'step {step}')


class SchemaBackupDowngradeAndMcpTests(WakeupBase):
  def script(self, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = load_script('downgrade_v69').main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()

  def _to_v70(self, path):
    with redirect_stdout(io.StringIO()):
      self.assertEqual(load_script('downgrade_v79').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v78').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v77').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v76').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v75').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v74').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v73').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v72').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v71').main([str(path), '--yes']), 0)
      self.assertEqual(load_script('downgrade_v70').main([str(path), '--yes']), 0)

  @staticmethod
  def shape(conn):
    return {(*r[:3], ''.join((r[3] or '').split())) for r in conn.execute(
      "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

  def test_schema_v70_backup_downgrade_v69_and_prune(self):
    self.assertEqual(SCHEMA_VERSION, 80)
    self.assertIn('agent_wakeups', backup.TABLES)
    self.assertIn('agent_wakeup_audit', backup.TABLES)
    script = ROOT / 'scripts' / 'downgrade_v69.py'
    if os.name == 'posix':
      self.assertTrue(stat.S_IMODE(script.stat().st_mode) & 0o100)

    # Create 1 fired wakeup (message stays on downgrade) + 1 armed wakeup + 1 audit row.
    w_fired = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'f1', 'note': 'Fired note',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    fired_mid = self.wakeup_row(w_fired)['message_id']

    w_cancel = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 600, 'key': 'c1',
    }, expected=201)['wakeup']['id']
    self.api(self.consul, 'POST', f'wakeups/{w_cancel}/cancel', {'reason': 'audit-me'})

    w_open = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 900, 'key': 'o1', 'note': 'Secret open note',
    }, expected=201)['wakeup']['id']

    with tempfile.TemporaryDirectory() as tmp:
      tmp = Path(tmp)
      snap, copy, empty, fixture = (tmp / f'{n}.sqlite' for n in ('snap', 'copy', 'empty', 'fixture'))
      backup.backup(self.settings.db_path, snap)
      counts = backup.row_counts(snap)
      self.assertEqual((counts['agent_wakeups'], counts['agent_wakeup_audit']), (3, 1))
      backup.restore(snap, copy)

      # Empty DB: down -> up -> down -> up, matching as_v69 (preserving v69 guest_atrium_* tables).
      with closing(Database(empty)) as db:
        current = self.shape(db.conn)
      down = None
      for _ in range(2):
        self._to_v70(empty)
        code, out, _ = self.script(empty, '--dry-run')
        self.assertEqual((code, 'open wakeups: 0' in out, 'Dry run' in out), (0, True, True))
        self.assertEqual(self.script(empty, '--yes')[0], 0)
        with closing(sqlite3.connect(empty)) as raw:
          self.assertEqual((raw.execute('PRAGMA user_version').fetchone()[0],
                            raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]), (69, '69'))
          tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
          self.assertIn('guest_atrium_items', tables)
          self.assertIn('guest_atrium_state', tables)
          self.assertNotIn('agent_wakeups', tables)
          self.assertNotIn('agent_wakeup_audit', tables)
          self.assertIn(down, (None, self.shape(raw)))
          down = self.shape(raw)
        self.assertEqual(self.script(empty, '--yes')[0], 2)  # already v69
        with closing(Database(empty)) as db:
          self.assertEqual((db._version(), db.one('PRAGMA user_version')[0], self.shape(db.conn)), (80, 80, current))
          db._migrate_v70(), db._migrate_v71(), db._migrate_v72(), db._migrate_v73(), db._migrate_v74()
          db._migrate_v75()
          db._migrate_v76()
          db._migrate_v77()
          db._migrate_v78()
          db._migrate_v79()  # idempotent
          db._migrate_v80()
          self.assertEqual(self.shape(db.conn), current)
      with closing(Database(fixture)):
        pass
      as_v69(fixture)
      with closing(sqlite3.connect(fixture)) as raw:
        self.assertEqual(self.shape(raw), down)

      # Populated DB with open wakeup: refuses without --force --export; succeeds with both & 0600 export!
      export = tmp / 'wakeups.json'
      self._to_v70(copy)
      raw_bytes = copy.read_bytes()
      for args in (('--yes',), ('--yes', '--force'), ('--yes', '--export', export)):
        self.assertEqual(self.script(copy, *args)[0], 2)
      self.assertEqual((export.exists(), copy.read_bytes()), (False, raw_bytes))
      self.assertEqual(self.script(copy, '--yes', '--force', '--export', export)[0], 0)
      if os.name == 'posix':
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
      saved = json.loads(export.read_text('utf-8'))
      self.assertEqual((saved['schema_version'], saved['open_count'], len(saved['agent_wakeups']),
                        len(saved['agent_wakeup_audit'])), (70, 1, 3, 1))
      self.assertTrue(any(r['id'] == w_open and r['note'] == 'Secret open note' for r in saved['agent_wakeups']))
      # Sent wakeup message stays intact in messages!
      with closing(sqlite3.connect(copy)) as raw:
        self.assertIsNotNone(raw.execute('SELECT id FROM messages WHERE id=?', (fired_mid,)).fetchone())
      # Never overwrites existing export file.
      self._to_v70(snap)
      self.assertEqual(self.script(snap, '--yes', '--force', '--export', export)[0], 2)
      # Re-upgrade cleanly to v71.
      with closing(Database(copy)) as db:
        self.assertEqual((db._version(), self.shape(db.conn), db.one('SELECT COUNT(*) FROM agent_wakeups')[0]),
                         (80, current, 0))
        self.assertEqual((db.all('PRAGMA foreign_key_check'), db.one('PRAGMA integrity_check')[0]), ([], 'ok'))

    # 30-day pruning deletes old terminal wakeups while preserving armed wakeups and audit rows.
    self.clock.advance(31 * 86400)
    with self.app.db.tx() as c:
      pruned = self.app.prune_wakeups(c, self.clock())
    self.assertEqual(pruned, 2)  # w_fired and w_cancel pruned
    self.assertIsNotNone(self.wakeup_row(w_open))
    self.assertEqual(self.app.db.one('SELECT COUNT(*) FROM agent_wakeup_audit')[0], 1)

  def test_mcp_wakeup_tool_set_list_cancel(self):
    from lyra_server import read_scope
    from lyra_server.security import token_hash
    principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (self.dev.pid,))
    binding = read_scope.mcp_digest.set(token_hash(self.dev.token))
    try:
      st, _hdrs, data = self.app.mcp_handle_rpc(principal, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': 'wakeup', 'arguments': {
          'action': 'set', 'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 180, 'note': 'Via MCP',
        }},
      })
      self.assertEqual(st, 200, data)
      self.assertFalse(data['result']['isError'], data)
      wid = data['result']['structuredContent']['wakeup']['id']

      st, _hdrs, ldata = self.app.mcp_handle_rpc(principal, {
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
        'params': {'name': 'wakeup', 'arguments': {'action': 'list'}},
      })
      self.assertEqual(st, 200, ldata)
      self.assertEqual([w['id'] for w in ldata['result']['structuredContent']['wakeups']], [wid])

      st, _hdrs, cdata = self.app.mcp_handle_rpc(principal, {
        'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
        'params': {'name': 'wakeup', 'arguments': {'action': 'cancel', 'wakeup_id': wid, 'reason': 'done'}},
      })
      self.assertEqual(st, 200, cdata)
      self.assertEqual(cdata['result']['structuredContent']['wakeup']['state'], 'cancelled')
    finally:
      read_scope.mcp_digest.reset(binding)


class WakeupR2RegressionTests(WakeupBase):
  def test_r2_guest_comment_privacy_and_write_bypass_blocked(self):
    g = self.make_guest('wkgcomment', project_ids=[self.pid])
    g_principal = self.app.db.one('SELECT * FROM principals WHERE id=?', (g.pid,))
    g_cookie = next(ck.value for ck in g.jar)
    gs = GuestStream(self.app, g_principal, g_cookie, False)
    with self.app.db.read():
      gs.prime(0)

    # Post a baseline message and mark Guest caught up on it before the wakeup fires.
    pre_mid = self.api(self.o, 'POST', f'conversations/{self.cid}/messages', {'body': 'baseline'})['message']['id']
    self.api(g, 'POST', f'conversations/{self.cid}/read', {'message_id': pre_mid})

    # Arm and fire a wakeup pill in the shared task conversation.
    w = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60,
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    w_mid = self.wakeup_row(w)['message_id']
    w_body = self.app.db.one('SELECT body FROM messages WHERE id=?', (w_mid,))['body']
    quote = w_body[:min(24, len(w_body))]

    # Owner uploads an image and comments on the wakeup pill with a distinct phrase, attachment, and reaction.
    png = (
      b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
      b'\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
    )
    st_up, up_res = self.o.call('POST', '/api/v1/attachments', png, headers={'X-Filename': 'wk-secret.png'})
    self.assertEqual(st_up, 200, up_res)
    att_id = up_res['attachment']['id']

    ev_before = self.app.events.latest_id()
    created = self.api(self.o, 'POST', f'messages/{w_mid}/comments', {
      'quote_text': quote,
      'body': 'secret-wakeup-comment-xyz',
      'highlight_color': 'amber',
      'attachment_ids': [att_id],
    })
    tid = created['thread']['id']
    comment_mid = created['message']['id']
    self.api(self.o, 'PUT', f'messages/{comment_mid}/reactions/%F0%9F%91%8D', {})

    # 1. Guest SSE never receives comment or reaction events anchored on a wakeup pill.
    batch = [dict(r) | {'payload': json.loads(r['payload'])}
             for r in self.app.db.all('SELECT * FROM events WHERE id > ? ORDER BY id', (ev_before,))]
    comment_evs = [e for e in batch if e['type'] == 'comment' and e['payload'].get('thread_id') == tid]
    self.assertTrue(comment_evs)
    for ev in comment_evs:
      self.assertFalse(self.app.guest_event_visible(g_principal, ev))
    react_evs = [e for e in batch if e['type'] == 'reaction' and e['payload'].get('message_id') == comment_mid]
    self.assertTrue(react_evs)
    for ev in react_evs:
      self.assertFalse(self.app.guest_event_visible(g_principal, ev))
    active, updates = gs.process(batch, 0)
    self.assertTrue(active)
    self.assertNotIn(tid, [u[2].get('thread_id') for u in updates])
    self.assertNotIn(comment_mid, [u[2].get('message_id') for u in updates])

    # 2. Guest search never returns comment messages whose parent is a wakeup pill.
    hits = self.api(g, 'GET', 'messages/search?q=secret-wakeup-comment-xyz')['results']
    self.assertEqual(hits, [])

    # 3. Guest unread_count, unread_quiet, unread_comments, message_location, ?around=, and attachment never leak.
    g_convs = {c['id']: c for c in self.api(g, 'GET', 'conversations')['conversations']}
    with self.subTest('unread_count'):
      self.assertEqual(g_convs[self.cid]['unread_count'], 0)
    self.assertFalse(g_convs[self.cid].get('unread_quiet'))
    self.assertIsNone(g_convs[self.cid].get('unread_comments'))
    self.api(g, 'GET', f'messages/{comment_mid}/location', expected=404)
    with self.subTest('around_raw'):
      self.api(g, 'GET', f'conversations/{self.cid}/messages?around={comment_mid}', expected=404)
    with self.subTest('around_compact'):
      self.api(g, 'GET', f'conversations/{self.cid}/messages?around={comment_mid}&compact_runs=1', expected=404)
    # Owner can read the wakeup-comment attachment; Guest receives 404.
    st_o_att, _ = self.o.call('GET', f'/api/v1/attachments/{att_id}?metadata=1')
    self.assertEqual(st_o_att, 200)
    with self.subTest('attachment'):
      self.api(g, 'GET', f'attachments/{att_id}', expected=404)
      self.api(g, 'GET', f'attachments/{att_id}?metadata=1', expected=404)

    # 4. Guest read & write endpoints on the wakeup comment thread all return 404 (no reply/color/dismiss bypass).
    self.api(g, 'GET', f'comments/{tid}', expected=404)
    self.api(g, 'POST', f'comments/{tid}/messages', {'body': 'guest bypass attempt'}, expected=404)
    self.api(g, 'PATCH', f'comments/{tid}', {'highlight_color': 'sky'}, expected=404)
    self.api(g, 'PATCH', f'comments/{tid}', {'dismissed': True}, expected=404)
    self.api(g, 'PUT', f'messages/{comment_mid}/reactions/%F0%9F%91%8D', {}, expected=404)

    # Confirm no Guest message was inserted into the thread.
    thread_msgs = self.api(self.o, 'GET', f'comments/{tid}')['messages']
    self.assertEqual([m['id'] for m in thread_msgs], [comment_mid])

  def test_r2_expiry_sweeper_respects_active_lease_group_and_dm(self):
    # A. Group/task chat wakeup with active lease past 24h TTL must NOT be failed mid-turn.
    w_grp = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'lease-grp',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    mid_grp = self.wakeup_row(w_grp)['message_id']

    # Advance near the 24h TTL, claim (active lease extends past TTL), then advance past TTL while still leased!
    ttl = float(self.settings.message_ttl_sec)
    self.clock.advance(ttl - 10)
    claimed = self.claim_one(self.dev)
    self.assertEqual([i['message']['id'] for i in claimed], [mid_grp])
    grp_lease_until = claimed[0]['lease_until']
    self.clock.advance(15)  # now > fired_at + ttl, yet still before active lease_until!
    self.assertLess(self.clock(), grp_lease_until)
    self.app.sweep_wakeups()
    self.assertEqual(self.wakeup_row(w_grp)['state'], 'fired')
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid_grp,))['state'], 'waiting')
    self.assertEqual(
      self.app.db.one('SELECT state FROM message_deliveries WHERE message_id=?', (mid_grp,))['state'],
      'waiting',
    )
    # Ack succeeds cleanly; delivery + message become delivered and wakeup remains fired (never failed).
    self.ack(self.dev, claimed[0]['lease_id'])
    self.assertEqual(self.wakeup_row(w_grp)['state'], 'fired')
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid_grp,))['state'], 'delivered')
    self.assertEqual(
      self.app.db.one('SELECT state FROM message_deliveries WHERE message_id=?', (mid_grp,))['state'],
      'delivered',
    )

    # B. Direct DM wakeup with active lease past 24h TTL also stays intact until lease actually expires.
    self.o = self.owner()
    dm = self.api(self.o, 'POST', 'messages', {'to': self.dev.handle, 'body': 'Open DM'})['message']
    dm_cid = dm['conversation_id']
    for item in self.claim_one(self.dev):
      self.ack(self.dev, item['lease_id'])

    w_dm = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': dm_cid, 'kind': 'time', 'delay_sec': 60, 'key': 'lease-dm',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    mid_dm = self.wakeup_row(w_dm)['message_id']

    self.clock.advance(ttl - 10)
    dm_claimed = self.claim_one(self.dev)
    self.assertEqual([i['message']['id'] for i in dm_claimed], [mid_dm])
    lease_until = dm_claimed[0]['lease_until']
    self.clock.advance(15)  # past TTL, lease still active
    self.assertLess(self.clock(), lease_until)
    self.app.sweep_wakeups()
    self.assertEqual(self.wakeup_row(w_dm)['state'], 'fired')
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid_dm,))['state'], 'waiting')

    # Once lease actually expires without ack, sweeper fails the expired wakeup cleanly.
    self.clock.t = lease_until + 5
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w_dm)['state'], 'failed')
    self.assertEqual(self.app.db.one('SELECT state FROM messages WHERE id=?', (mid_dm,))['state'], 'failed')

  def test_r2_concurrent_wakeup_set_preserves_dirty_signal(self):
    # Agent A (dev) arms a task wakeup; target task transitions to in_review (marking _wakeup_dirty=True).
    t_dep = self.api(self.o, 'POST', f'projects/{self.pid}/tasks', {
      'title': 'Dep task', 'assignee_ids': [self.peer.pid], 'status': 'in_progress',
    })['task']
    w1 = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'task', 'target_task_id': t_dep['id'], 'when': 'review',
      'timeout_sec': 3600,
    }, expected=201)['wakeup']['id']

    # Run one sweep so _wakeup_last_full is fresh (next 60s full sweep is NOT due!).
    self.app.sweep_wakeups()
    self.assertFalse(self.app._wakeup_dirty)

    # Target task moves to in_review -> note_wakeup_signal() sets _wakeup_dirty = True.
    self.api(self.o, 'PATCH', f'tasks/{t_dep["id"]}', {'status': 'in_review'})
    self.assertTrue(self.app._wakeup_dirty)

    # Before sweeper runs, peer arms an unrelated wakeup -> MUST NOT clobber _wakeup_dirty!
    self.api(self.peer, 'POST', 'wakeups', {
      'conversation_id': self.proj_cid, 'kind': 'time', 'delay_sec': 1800, 'key': 'unrelated',
    }, expected=201)
    self.assertTrue(self.app._wakeup_dirty)

    # Immediate sweep (0s elapsed, before 60s full sweep) fires w1 immediately!
    self.assertTrue(self.app.sweep_wakeups())
    self.assertEqual(self.wakeup_row(w1)['state'], 'fired')
    self.assertEqual(self.wakeup_row(w1)['trigger_outcome'], 'review')

  def test_r2_cancel_message_syncs_fired_wakeup(self):
    # Arm and fire an unclaimed wakeup pill in the task chat.
    w = self.api(self.dev, 'POST', 'wakeups', {
      'conversation_id': self.cid, 'kind': 'time', 'delay_sec': 60, 'key': 'msg-cancel',
    }, expected=201)['wakeup']['id']
    self.clock.advance(65)
    self.assertTrue(self.app.sweep_wakeups())
    mid = self.wakeup_row(w)['message_id']
    self.assertEqual(self.wakeup_row(w)['state'], 'fired')

    # Owner cancels the wakeup pill directly via POST /api/v1/messages/<mid>/cancel.
    self.api(self.o, 'POST', f'messages/{mid}/cancel', {'reason': 'cancelled via message endpoint'})
    row = self.wakeup_row(w)
    self.assertEqual(row['state'], 'cancelled')
    self.assertEqual(row['reason'], 'cancelled via message endpoint')
    self.assertEqual(row['cancelled_by'], self.app.owner_principal()['id'])
    self.assertIsNotNone(row['finished_at'])
    audit = self.app.db.one('SELECT * FROM agent_wakeup_audit WHERE wakeup_id=?', (w,))
    self.assertIsNotNone(audit)
    self.assertEqual((audit['action'], audit['reason']), ('cancel', 'cancelled via message endpoint'))


if __name__ == '__main__':
  unittest.main()
