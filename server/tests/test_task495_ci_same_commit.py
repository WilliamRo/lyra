"""Task #495: preserve prior failed CI runs alongside a green rerun on the same commit."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
  sys.path.insert(0, str(TESTS_DIR))

from lyra_server import ci  # noqa: E402
from test_ci_runs import CiBase, keys_named  # noqa: E402

COMMIT_A = '1' * 40
COMMIT_B = '2' * 40
COMMIT_C = '3' * 40
BASE_CI_KEYS = {
  'id', 'branch', 'commit_sha', 'state', 'counts', 'tier0_eligible',
  'cold_gzip_bytes', 'audit_findings', 'started_at', 'finished_at', 'updated_at',
}


class CiSameCommitPriorFailureTests(CiBase):
  def board_task(self, client, tid, compact=False):
    path = 'board?compact=1' if compact else 'board'
    board = self.api(client, 'GET', path)
    return next(t for p in board['projects'] for t in p['tasks'] if t['id'] == tid)

  def project_task(self, client, tid):
    projects = self.api(client, 'GET', 'projects')['projects']
    return next(t for p in projects for t in p['tasks'] if t['id'] == tid)

  def detail_task(self, client, tid):
    return self.api(client, 'GET', f'tasks/{tid}')['task']

  def new_task(self, title):
    return self.api(self.o, 'POST', f"projects/{self.project['id']}/tasks",
                    {'title': title, 'assignee_ids': [self.dev.pid]})['task']

  def test_same_commit_failed_then_passed_enriches_board_and_single_task_detail(self):
    tid = self.task['id']
    branch = f'tasks/{tid}-larry'
    excerpt = 'FAIL test_alpha\nAssertionError: race on same commit'
    fail_run = self.report(
      branch=branch, commit_sha=COMMIT_A, state='failed',
      checks=[{'name': 'diff check', 'state': 'passed', 'duration_ms': 10},
              {'name': 'server suite', 'state': 'failed', 'duration_ms': 1200, 'excerpt': excerpt}],
    )['run']

    # Before rerun passes, the failing run carries only the original 11 keys.
    for view in (self.board_task(self.o, tid), self.board_task(self.o, tid, compact=True),
                 self.project_task(self.dev, tid), self.detail_task(self.o, tid)):
      self.assertEqual(set(view['ci']), BASE_CI_KEYS)
      self.assertEqual(view['ci']['state'], 'failed')
      self.assertNotIn('race on same commit', json.dumps(view))

    pass_run = self.report(
      branch=branch, commit_sha=COMMIT_A, state='passed',
      checks=[{'name': 'diff check', 'state': 'passed', 'duration_ms': 11},
              {'name': 'server suite', 'state': 'passed', 'duration_ms': 1100}],
    )['run']

    expected_last = {
      'id': fail_run['id'],
      'branch': branch,
      'state': 'failed',
      'counts': {'total': 2, 'passed': 1, 'failed': 1},
      'finished_at': fail_run['finished_at'],
      'updated_at': fail_run['updated_at'],
    }
    for view in (self.board_task(self.o, tid), self.board_task(self.o, tid, compact=True),
                 self.project_task(self.dev, tid), self.detail_task(self.o, tid)):
      summary = view['ci']
      self.assertEqual(set(summary), BASE_CI_KEYS | {'prior_failures', 'last_failure'})
      self.assertEqual(summary['id'], pass_run['id'])
      self.assertEqual(summary['state'], 'passed')
      self.assertEqual(summary['commit_sha'], COMMIT_A)
      self.assertEqual(summary['counts'], {'total': 2, 'passed': 2, 'failed': 0})
      self.assertEqual(summary['prior_failures'], 1)
      self.assertEqual(summary['last_failure'], expected_last)
      self.assertNotIn('checks', summary)
      self.assertNotIn('checks', summary['last_failure'])
      self.assertNotIn('race on same commit', json.dumps(view))

    # GET /ci/runs?task_id=... carries prior metadata on latest (without checks) and full checks/excerpt in runs.
    runs_view = self.api(self.o, 'GET', f'ci/runs?task_id={tid}')
    self.assertEqual(len(runs_view['latest']), 1)
    self.assertNotIn('checks', runs_view['latest'][0])
    self.assertEqual(runs_view['latest'][0]['prior_failures'], 1)
    self.assertEqual(runs_view['latest'][0]['last_failure'], expected_last)
    self.assertNotIn('prior_failed_runs', runs_view)
    self.assertEqual([r['id'] for r in runs_view['runs']], [pass_run['id'], fail_run['id']])
    self.assertEqual(runs_view['runs'][1]['checks'][1]['excerpt'], excerpt)

  def test_multi_fail_error_timed_out_and_cross_branch_same_commit(self):
    now = time.time()
    t_multi = self.new_task('Multi prior failure task')
    tid = t_multi['id']
    task_branch = f'tasks/{tid}-larry'
    train_branch = f'train/{tid}-1'

    with mock.patch.object(self.app, 'now', return_value=now - 700):
      r_stale = self.report(branch=task_branch, commit_sha=COMMIT_A, state='running',
                            checks=[{'name': 'browser suite', 'state': 'running'}])['run']
    with mock.patch.object(self.app, 'now', return_value=now - 50):
      self.report(branch=task_branch, commit_sha=COMMIT_A, state='error', checks=[])
    with mock.patch.object(self.app, 'now', return_value=now - 40):
      self.report(branch=task_branch, commit_sha=COMMIT_A, state='cancelled', checks=[])
    with mock.patch.object(self.app, 'now', return_value=now - 30):
      r_fail = self.report(branch=task_branch, commit_sha=COMMIT_A, state='failed',
                           checks=[{'name': 'server suite', 'state': 'failed', 'excerpt': 'FAIL run4'}])['run']
    with mock.patch.object(self.app, 'now', return_value=now - 20):
      # Still within 600s stale window, so active running is not a timeout yet.
      self.report(branch=task_branch, commit_sha=COMMIT_A, state='running', checks=[])
    with mock.patch.object(self.app, 'now', return_value=now - 10):
      r_pass = self.report(branch=train_branch, commit_sha=COMMIT_A, state='passed',
                           checks=[{'name': 'server suite', 'state': 'passed'}])['run']

    with mock.patch.object(self.app, 'now', return_value=now):
      for view in (self.board_task(self.o, tid), self.detail_task(self.o, tid)):
        summary = view['ci']
        self.assertEqual(summary['id'], r_pass['id'])
        self.assertEqual(summary['state'], 'passed')
        # Count = stale running (timed_out) + error + failed = 3; cancelled + fresh running excluded.
        self.assertEqual(summary['prior_failures'], 3)
        self.assertEqual(summary['last_failure']['id'], r_fail['id'])
        self.assertEqual(summary['last_failure']['state'], 'failed')
        self.assertEqual(summary['last_failure']['branch'], task_branch)

    # Sole timed-out run reports state='timed_out' in last_failure.
    t_to = self.new_task('Timed out then passed')
    with mock.patch.object(self.app, 'now', return_value=now - 620):
      to_run = self.report(branch=f"tasks/{t_to['id']}-larry", commit_sha=COMMIT_A, state='queued', checks=[])['run']
    with mock.patch.object(self.app, 'now', return_value=now):
      self.report(branch=f"tasks/{t_to['id']}-larry", commit_sha=COMMIT_A, state='passed')
      for view in (self.board_task(self.o, t_to['id']), self.detail_task(self.o, t_to['id'])):
        self.assertEqual(view['ci']['prior_failures'], 1)
        self.assertEqual(view['ci']['last_failure']['id'], to_run['id'])
        self.assertEqual(view['ci']['last_failure']['state'], 'timed_out')

    # Sole error run reports state='error' in last_failure.
    t_err = self.new_task('Error then passed')
    err_run = self.report(branch=f"tasks/{t_err['id']}-larry", commit_sha=COMMIT_A, state='error', checks=[])['run']
    self.report(branch=f"tasks/{t_err['id']}-larry", commit_sha=COMMIT_A, state='passed')
    for view in (self.board_task(self.o, t_err['id']), self.detail_task(self.o, t_err['id'])):
      self.assertEqual(view['ci']['prior_failures'], 1)
      self.assertEqual(view['ci']['last_failure']['id'], err_run['id'])
      self.assertEqual(view['ci']['last_failure']['state'], 'error')
    self.assertIsNotNone(r_stale['id'])

  def test_different_commit_failure_cancelled_only_and_later_failure_stay_clean(self):
    # 1. Failed on COMMIT_A, fixed & passed on COMMIT_B -> clean green (no prior_failures).
    t_fix = self.new_task('Fixed on new commit')
    b_fix = f"tasks/{t_fix['id']}-larry"
    self.report(branch=b_fix, commit_sha=COMMIT_A, state='failed',
                checks=[{'name': 'server suite', 'state': 'failed', 'excerpt': 'old fail'}])
    self.report(branch=b_fix, commit_sha=COMMIT_B, state='passed')
    for view in (self.board_task(self.o, t_fix['id']), self.detail_task(self.o, t_fix['id'])):
      self.assertEqual(set(view['ci']), BASE_CI_KEYS)
      self.assertEqual(view['ci']['state'], 'passed')
      self.assertNotIn('prior_failures', view['ci'])
      self.assertNotIn('last_failure', view['ci'])
    runs_fix = self.api(self.o, 'GET', f"ci/runs?task_id={t_fix['id']}")
    self.assertNotIn('prior_failures', runs_fix['latest'][0])
    self.assertNotIn('prior_failed_runs', runs_fix)

    # 2. Cancelled on COMMIT_A, then passed on COMMIT_A -> clean green.
    t_can = self.new_task('Cancelled then passed')
    b_can = f"tasks/{t_can['id']}-larry"
    self.report(branch=b_can, commit_sha=COMMIT_A, state='cancelled', checks=[])
    self.report(branch=b_can, commit_sha=COMMIT_A, state='passed')
    for view in (self.board_task(self.o, t_can['id']), self.detail_task(self.o, t_can['id'])):
      self.assertEqual(set(view['ci']), BASE_CI_KEYS)

    # 3. Passed on COMMIT_A, then later failed on COMMIT_A -> newest is failed (exact 11 keys).
    t_reg = self.new_task('Passed then failed')
    b_reg = f"tasks/{t_reg['id']}-larry"
    self.report(branch=b_reg, commit_sha=COMMIT_A, state='passed')
    self.report(branch=b_reg, commit_sha=COMMIT_A, state='failed',
                checks=[{'name': 'server suite', 'state': 'failed', 'excerpt': 'later fail'}])
    for view in (self.board_task(self.o, t_reg['id']), self.detail_task(self.o, t_reg['id'])):
      self.assertEqual(set(view['ci']), BASE_CI_KEYS)
      self.assertEqual(view['ci']['state'], 'failed')

  def test_ci_runs_surfaces_prior_failed_runs_when_outside_runs_limit(self):
    t = self.new_task('Paged prior failure')
    tid = t['id']
    branch = f'tasks/{tid}-larry'
    fail_excerpt = 'FAIL test_oldest_same_commit\nAssertionError: fell past limit'
    r_fail = self.report(
      branch=branch, commit_sha=COMMIT_A, state='failed',
      checks=[{'name': 'server suite', 'state': 'failed', 'excerpt': fail_excerpt}],
    )['run']
    self.report(branch=branch, commit_sha=COMMIT_B, state='cancelled', checks=[])
    self.report(branch=branch, commit_sha=COMMIT_C, state='cancelled', checks=[])
    r_pass = self.report(branch=branch, commit_sha=COMMIT_A, state='passed')['run']

    out = self.api(self.o, 'GET', f'ci/runs?task_id={tid}&limit=2')
    self.assertEqual(len(out['runs']), 2, 'limit is still strictly respected on runs')
    self.assertNotIn(r_fail['id'], [r['id'] for r in out['runs']])
    self.assertEqual(out['latest'][0]['id'], r_pass['id'])
    self.assertEqual(out['latest'][0]['prior_failures'], 1)
    self.assertEqual(out['latest'][0]['last_failure']['id'], r_fail['id'])
    self.assertEqual([r['id'] for r in out['prior_failed_runs']], [r_fail['id']])
    self.assertEqual(out['prior_failed_runs'][0]['checks'][0]['excerpt'], fail_excerpt)

  def test_latest_ci_by_task_uses_bounded_sql_without_n_plus_1(self):
    project = self.api(self.o, 'POST', 'projects',
                       {'name': 'Bounded SQL CI', 'member_ids': [self.dev.pid]})['project']
    _, tok = self.make_reporter(project['id'], 'bounded-ci')
    from test_server import Client
    runner = Client(self.base, origin=None)
    runner.token = tok
    expected = {}
    for i in range(10):
      t = self.api(self.o, 'POST', f"projects/{project['id']}/tasks",
                   {'title': f'Task {i}', 'assignee_ids': [self.dev.pid]})['task']
      sha = f'{i:040x}'
      br = f"tasks/{t['id']}-larry"
      f_run = self.report(runner, branch=br, commit_sha=sha, state='failed',
                          checks=[{'name': 'suite', 'state': 'failed', 'excerpt': f'err {i}'}])['run']
      self.report(runner, branch=br, commit_sha=sha, state='passed')
      expected[t['id']] = f_run['id']

    queries = []
    with self.app.db.read() as c:
      c.set_trace_callback(queries.append)
      try:
        summaries = ci.latest_ci_by_task(c, project['id'], now=self.app.now())
      finally:
        c.set_trace_callback(None)

    self.assertEqual(len(queries), 2, f'expected 2 batched queries for 10 tasks, got {len(queries)}')
    self.assertEqual(set(summaries), set(expected))
    for tid, fail_id in expected.items():
      self.assertEqual(summaries[tid]['prior_failures'], 1)
      self.assertEqual(summaries[tid]['last_failure']['id'], fail_id)
      self.assertNotIn('checks', summaries[tid])

  def test_guest_and_outsider_zero_leakage_parity(self):
    tid = self.task['id']
    branch = f'tasks/{tid}-larry'
    self.report(branch=branch, commit_sha=COMMIT_A, state='failed',
                checks=[{'name': 'suite', 'state': 'failed', 'excerpt': 'private-failure-excerpt'}])
    self.report(branch=branch, commit_sha=COMMIT_A, state='passed')

    proj_guest = self.guest('ci495-proj-guest', project_ids=[self.project['id']])
    task_guest = self.guest('ci495-task-guest', task_ids=[tid])
    for g in (proj_guest, task_guest):
      for path in ('board', 'projects', f'tasks/{tid}'):
        data = self.api(g, 'GET', path)
        for forbidden in ('ci', 'prior_failures', 'last_failure', 'prior_failed_runs'):
          self.assertEqual(keys_named(data, forbidden), [], (path, forbidden))
        self.assertNotIn('private-failure-excerpt', json.dumps(data))
      self.api(g, 'GET', f'ci/runs?task_id={tid}', expected=403)

    outsider_task = self.project_task(self.other, tid)
    self.assertNotIn('ci', outsider_task)
    self.api(self.other, 'GET', f'ci/runs?task_id={tid}', expected=403)


if __name__ == '__main__':
  unittest.main()
