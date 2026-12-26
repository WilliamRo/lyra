"""Task #508: failed-run history visibility across ci.py, multi-project latest, wakeups, and lyra_link ci-status."""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
LYRA_LINK_DIR = REPO_ROOT / 'connectors' / 'lyra-link' / 'scripts'
for _p in (TESTS_DIR, LYRA_LINK_DIR):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import lyra_link  # noqa: E402
from lyra_server import ci  # noqa: E402
from test_ci_runs import CiBase, keys_named  # noqa: E402
from test_server import Client  # noqa: E402

COMMIT_A = 'a' * 40
COMMIT_B = 'b' * 40
TREE_A = 'c' * 40
BASE_A = 'd' * 40


class Task508CiHistoryVisibilityTests(CiBase):
  def test_reused_excerpt_survives_scrub_and_prior_failures_stay_visible_in_api_and_cli(self):
    tid = self.task['id']
    task_branch = f'tasks/{tid}-boris'
    train_branch = f'train/{tid}-1'
    reused_excerpt = f'reused from {task_branch} @ {COMMIT_A[:7]} (420 tests in 6 shards)'
    self.assertEqual(ci.scrub_text(reused_excerpt), reused_excerpt)

    now = time.time()
    with mock.patch.object(self.app, 'now', return_value=now - 300):
      r_fail1 = self.report(
        branch=task_branch, commit_sha=COMMIT_A, tree_sha=TREE_A, base_main_sha=BASE_A, state='failed',
        checks=[{'name': 'diff check', 'state': 'passed', 'duration_ms': 10},
                {'name': 'server suite', 'state': 'failed', 'duration_ms': 4200,
                 'excerpt': 'FAIL: test_race (test_x.T.test_race)\nAssertionError: timing flake'}],
      )['run']
    with mock.patch.object(self.app, 'now', return_value=now - 180):
      r_fail2 = self.report(
        branch=task_branch, commit_sha=COMMIT_A, tree_sha=TREE_A, base_main_sha=BASE_A, state='error',
        checks=[{'name': 'server suite', 'state': 'error', 'duration_ms': 5000,
                 'excerpt': 'timed out after 240s'}],
      )['run']
    with mock.patch.object(self.app, 'now', return_value=now - 120):
      r_task_pass = self.report(
        branch=task_branch, commit_sha=COMMIT_A, tree_sha=TREE_A, base_main_sha=BASE_A, state='passed',
        checks=[{'name': 'diff check', 'state': 'passed', 'duration_ms': 10},
                {'name': 'server suite', 'state': 'passed', 'duration_ms': 4100,
                 'excerpt': '420 tests in 6 shards'}],
      )['run']
    with mock.patch.object(self.app, 'now', return_value=now - 30):
      r_train_pass = self.report(
        branch=train_branch, commit_sha=COMMIT_A, tree_sha=TREE_A, base_main_sha=BASE_A, state='passed',
        checks=[{'name': 'diff check', 'state': 'passed', 'duration_ms': 9},
                {'name': 'server suite', 'state': 'passed', 'duration_ms': 0,
                 'excerpt': reused_excerpt}],
      )['run']

    # Full task query: both passed branches carry prior_failures=2 and last_failure=r_fail2; all 4 runs stay in runs.
    with mock.patch.object(self.app, 'now', return_value=now):
      full = self.api(self.o, 'GET', f'ci/runs?task_id={tid}&limit=10')
      limited = self.api(self.o, 'GET', f'ci/runs?task_id={tid}&limit=1')

    self.assertEqual([r['id'] for r in full['runs']], [r_train_pass['id'], r_task_pass['id'], r_fail2['id'], r_fail1['id']])
    latest_by_branch = {r['branch']: r for r in full['latest']}
    self.assertEqual(latest_by_branch[train_branch]['state'], 'passed')
    self.assertEqual(latest_by_branch[train_branch]['prior_failures'], 2)
    self.assertEqual(latest_by_branch[train_branch]['last_failure']['id'], r_fail2['id'])
    self.assertEqual(latest_by_branch[task_branch]['prior_failures'], 2)
    self.assertEqual(full['runs'][0]['checks'][1]['excerpt'], reused_excerpt)

    # Even with limit=1, prior failed runs remain visible via prior_failed_runs with full checks.
    self.assertEqual([r['id'] for r in limited['runs']], [r_train_pass['id']])
    self.assertEqual([r['id'] for r in limited['prior_failed_runs']], [r_fail2['id'], r_fail1['id']])

    # lyra_link ci-status human formatting surfaces prior failures even when limit=1 pushed them into prior_failed_runs.
    summary_short = lyra_link.ci_summary(limited, now=now, checks=False)
    self.assertIn('PASSED', summary_short)
    self.assertIn('2 prior failures', summary_short)
    self.assertIn(f'prior failure: #{r_fail2["id"]} error on {task_branch}', summary_short)
    self.assertIn('server suite: timed out after 240s', summary_short)
    self.assertIn('[+1 older on commit]', summary_short)

    summary_verbose = lyra_link.ci_summary(limited, now=now, checks=True)
    self.assertIn(reused_excerpt, summary_verbose)
    self.assertIn(f'prior failure: #{r_fail2["id"]} error on {task_branch}', summary_verbose)
    self.assertIn(f'prior failure: #{r_fail1["id"]} failed on {task_branch}', summary_verbose)
    self.assertIn('FAIL: test_race', summary_verbose)

    # Wakeup evaluation still triggers ci_passed on the latest green train run cleanly.
    with self.app.db.read() as c:
      outcome, detail, row = self.app._eval_ci_trigger(c, self.project['id'], train_branch, COMMIT_A[:8], 0)
    self.assertEqual(outcome, 'ci_passed')
    self.assertEqual(row['id'], r_train_pass['id'])
    self.assertIn('passed', detail)

  def test_non_task_branch_failed_then_passed_and_multi_project_main_latest_isolation(self):
    # 1. Non-task branch ('main') fails then passes on same commit -> prior failure preserved even at limit=1.
    r_fail = self.report(
      branch='main', commit_sha=COMMIT_A, state='failed',
      checks=[{'name': 'server suite', 'state': 'failed', 'excerpt': 'FAIL: test_main_flake'}],
    )['run']
    r_pass = self.report(branch='main', commit_sha=COMMIT_A, state='passed')['run']

    out = self.api(self.o, 'GET', 'ci/runs?branch=main&limit=1')
    self.assertEqual(len(out['latest']), 1)
    self.assertEqual(out['latest'][0]['id'], r_pass['id'])
    self.assertEqual(out['latest'][0]['prior_failures'], 1)
    self.assertEqual(out['latest'][0]['last_failure']['id'], r_fail['id'])
    self.assertEqual([r['id'] for r in out['prior_failed_runs']], [r_fail['id']])

    # 2. A second project also pushing 'main' must NOT shadow project 1's 'main' in latest.
    _, tok2 = self.make_reporter(self.hidden['id'], 'fast-ci-2')
    runner2 = Client(self.base, origin=None)
    runner2.token = tok2
    r_proj2 = self.report(runner2, branch='main', commit_sha=COMMIT_B, state='passed')['run']

    all_main = self.api(self.o, 'GET', 'ci/runs?branch=main')
    latest_pairs = {(r['project_id'], r['id']) for r in all_main['latest']}
    self.assertEqual(latest_pairs, {(self.project['id'], r_pass['id']), (self.hidden['id'], r_proj2['id'])})

    # ACL: dev (only in self.project) sees only self.project's main; guests see nothing.
    dev_main = self.api(self.dev, 'GET', 'ci/runs?branch=main')
    self.assertEqual([(r['project_id'], r['id']) for r in dev_main['latest']], [(self.project['id'], r_pass['id'])])
    g = self.guest('ci508-guest', project_ids=[self.project['id']])
    self.api(g, 'GET', 'ci/runs?branch=main', expected=403)
    self.assertEqual(keys_named(self.api(g, 'GET', 'board'), 'prior_failures'), [])


if __name__ == '__main__':
  unittest.main()
