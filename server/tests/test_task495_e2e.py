"""Browser E2E coverage for Task #495: same-commit prior failed CI runs alongside a green rerun."""
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'js'))
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import Http, QAProxy, SeededBoard  # noqa: E402
from qa_shots import _start  # noqa: E402
import test_board_e2e as board_e2e  # noqa: E402

SHOTS = os.environ.get('LYRA_TASK495_SHOTS')
VIEWPORTS = ((1440, 900), (390, 844))
PIN_SAME = '11223344' * 5
PIN_CLEAN = '55667788' * 5
PIN_OLD = '99aabbcc' * 5
PIN_NEW = 'ddeeff00' * 5
TREE, BASE = '5e6f7a8b' * 5, '0a1b2c3d' * 5
STRIP = "document.querySelector('#task-strip')"
CI_TAB = "document.getElementById('th-ci-tab')"
CI_PANE = "document.getElementById('th-ci')"
CI_DIALOG = "document.getElementById('task-history-dialog')"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task495E2E(unittest.TestCase):
  board_click = board_e2e.WiredBoardTests.board_click

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.board = SeededBoard()
    self.addCleanup(self.board.close)
    self.board.seed()
    self.owner = self.board.owner
    self.project = self.owner.call('POST', '/api/v1/projects', {
      'name': 'CI rerun visibility', 'member_ids': [self.board.agents['dario'].pid],
    })['project']
    token = self.owner.call('POST', '/api/v1/admin/ci/reporters', {
      'name': 'Task 495 CI fixture', 'project_id': self.project['id'],
    })['token']
    self.runner = Http(self.board.base, token=token)
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def task(self, title):
    return self.owner.call('POST', f"/api/v1/projects/{self.project['id']}/tasks", {
      'title': title, 'assignee_ids': [self.board.agents['dario'].pid],
      'history_note': 'Verification pass in progress',
    })['task']

  def report(self, task, state, commit_sha, branch=None, **fields):
    body = {
      'state': state,
      'branch': branch or f"tasks/{task['id']}-larry",
      'commit_sha': commit_sha,
      'tree_sha': TREE,
      'base_main_sha': BASE,
      **fields,
    }
    return self.runner.call('POST', '/api/v1/ci/runs', body)['run']

  def open_task(self, c, task):
    cid = task['conversation_id']
    c.wait_for(f"S.convs.some(conv => conv.id === {cid})")
    c.eval(f"openConv({cid}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {cid} && {STRIP}.dataset.taskId === '{task['id']}'")

  def theme(self, c, theme):
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    c.wait_for(f"effectiveTheme() === '{theme}'")

  def ci_reads(self, proxy):
    return [e for e in proxy.qa.log if e['path'].split('?')[0] == '/api/v1/ci/runs']

  def screenshot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / (name + '.png'))

  def test_same_commit_prior_failures_vs_clean_commits_in_both_viewports(self):
    # 1. Clean first-pass commit
    t_clean = self.task('Clean first pass')
    self.report(t_clean, 'passed', PIN_CLEAN, checks=[
      {'name': 'Static version stamps', 'state': 'passed', 'duration_ms': 120},
      {'name': 'Server suite', 'state': 'passed', 'duration_ms': 900},
    ])

    # 2. Same-commit multi-fail -> green rerun
    t_same = self.task('Same commit red then green')
    excerpt_1 = ('FAIL: test_flaky_same_commit\n'
                 'AssertionError: transient lock timeout on ' + 'segment-' * 14)
    excerpt_2 = 'ERROR: test_runner_crash\nRuntimeError: shard worker exited 137'
    r_fail1 = self.report(t_same, 'failed', PIN_SAME, checks=[
      {'name': 'Static version stamps', 'state': 'passed', 'duration_ms': 120},
      {'name': 'Server suite', 'state': 'failed', 'duration_ms': 2400, 'excerpt': excerpt_1},
    ])
    r_fail2 = self.report(t_same, 'error', PIN_SAME, checks=[
      {'name': 'Browser shard', 'state': 'error', 'duration_ms': 1800, 'excerpt': excerpt_2},
    ])
    self.report(t_same, 'passed', PIN_SAME, checks=[
      {'name': 'Static version stamps', 'state': 'passed', 'duration_ms': 110},
      {'name': 'Server suite', 'state': 'passed', 'duration_ms': 2100},
      {'name': 'Browser shard', 'state': 'passed', 'duration_ms': 1700},
    ], tier0_eligible=False, cold_gzip_bytes=333_100, audit_findings=0)

    # 3. Different-commit failure -> clean new commit pass
    t_diff = self.task('New commit fixes old red')
    self.report(t_diff, 'failed', PIN_OLD, checks=[
      {'name': 'Server suite', 'state': 'failed', 'duration_ms': 1500, 'excerpt': 'FAIL old commit only'},
    ])
    self.report(t_diff, 'passed', PIN_NEW, checks=[
      {'name': 'Server suite', 'state': 'passed', 'duration_ms': 1400},
    ])

    for width, height in VIEWPORTS:
      with self.subTest(width=width):
        c = Chrome().open_page(width, height, mobile=width == 390)
        try:
          _start(c, self.proxy.base)

          # --- Case 1: Clean first-pass commit ---
          self.open_task(c, t_clean)
          c.wait_for(f"{STRIP}.textContent.includes('Passed on {PIN_CLEAN[:7]}')")
          self.assertFalse(c.eval(f"!!{STRIP}.querySelector('.strip-ci-prior')"))
          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && !{CI_PANE}.hidden && {CI_PANE}.textContent.includes('{PIN_CLEAN}')")
          self.assertFalse(c.eval(f"!!{CI_PANE}.querySelector('.ci-prior-panel')"))
          self.assertFalse(c.eval(f"!!{CI_PANE}.querySelector('.ci-prior-pill')"))
          board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
          c.wait_for(f"!{CI_DIALOG}.open")

          # --- Case 2: Same-commit red -> green rerun ---
          self.open_task(c, t_same)
          c.wait_for(f"{STRIP}.textContent.includes('Passed on {PIN_SAME[:7]}')")
          strip_info = c.eval(f"""(() => {{
            const s = {STRIP};
            const ciLabel = [...s.querySelectorAll('.strip-label')].find(n => n.textContent === 'CI');
            const prior = s.querySelector('.strip-ci-prior');
            return {{
              labelClass: ciLabel?.className || '',
              priorText: prior?.textContent || '',
              tip: s.dataset.tip || '',
              text: s.textContent || '',
            }};
          }})()""")
          self.assertIn('is-ok', strip_info['labelClass'])
          self.assertEqual(strip_info['priorText'], '(after 2 failed)')
          self.assertIn('on same commit', strip_info['tip'])
          self.assertIn(f"run #{r_fail2['id']}", strip_info['tip'])

          for theme in ('light', 'dark'):
            self.theme(c, theme)
            self.assertTrue(c.eval(f"{STRIP}.scrollWidth <= {STRIP}.clientWidth + 1"))
            self.screenshot(c, f'495-strip-{width}-{theme}')

          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && !{CI_PANE}.hidden && !!{CI_PANE}.querySelector('.ci-prior-panel')")
          ci_info = c.eval(f"""(() => {{
            const p = {CI_PANE};
            return {{
              headText: p.querySelector('.ci-run-head')?.textContent || '',
              pillText: p.querySelector('.ci-prior-pill')?.textContent || '',
              panelHeading: p.querySelector('.ci-prior-heading')?.textContent || '',
              itemIds: [...p.querySelectorAll('.ci-prior-item')].map(n => n.dataset.runId),
              pres: [...p.querySelectorAll('.ci-prior-panel pre')].map(n => n.textContent),
              hasEarlier: !!p.querySelector('.ci-earlier'),
              panelText: p.querySelector('.ci-prior-panel')?.textContent || '',
            }};
          }})()""")
          self.assertIn('Passed', ci_info['headText'])
          self.assertEqual(ci_info['pillText'], 'After 2 failed')
          self.assertIn(f'Prior failed runs on {PIN_SAME[:7]} (2)', ci_info['panelHeading'])
          self.assertEqual(ci_info['itemIds'], [str(r_fail2['id']), str(r_fail1['id'])])
          self.assertEqual(ci_info['pres'], [excerpt_2, excerpt_1])
          self.assertIn('Browser shard', ci_info['panelText'])
          self.assertIn('Server suite', ci_info['panelText'])
          self.assertFalse(ci_info['hasEarlier'], 'surfaced same-commit failures should not duplicate in Earlier runs')

          for theme in ('light', 'dark'):
            self.theme(c, theme)
            self.assertTrue(c.eval(
              f"{CI_PANE}.scrollWidth <= {CI_PANE}.clientWidth + 1 && "
              f"[...{CI_PANE}.querySelectorAll('.ci-prior-panel pre')].every(n => n.scrollWidth <= n.clientWidth + 1)"
            ))
            self.screenshot(c, f'495-ci-{width}-{theme}')

          board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
          c.wait_for(f"!{CI_DIALOG}.open")

          # --- Case 3: Different-commit failure -> clean new commit pass ---
          self.open_task(c, t_diff)
          c.wait_for(f"{STRIP}.textContent.includes('Passed on {PIN_NEW[:7]}')")
          self.assertFalse(c.eval(f"!!{STRIP}.querySelector('.strip-ci-prior')"))
          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && !{CI_PANE}.hidden && {CI_PANE}.textContent.includes('{PIN_NEW}')")
          self.assertFalse(c.eval(f"!!{CI_PANE}.querySelector('.ci-prior-panel')"))
          self.assertFalse(c.eval(f"!!{CI_PANE}.querySelector('.ci-prior-pill')"))
          self.assertTrue(c.eval(f"{CI_PANE}.querySelector('.ci-earlier')?.textContent.includes('{PIN_OLD[:7]}')"))
          self.assertEqual(c.console_problems(), [])
        finally:
          c.close()

  def test_live_sse_red_to_green_and_timed_out_and_cross_branch_same_commit(self):
    # 1. Live SSE transition: Failed -> Passed on same commit while dialog is open
    t_live = self.task('Live red to green')
    excerpt = 'FAIL: test_live_transition\nAssertionError: first attempt failed'
    r_fail = self.report(t_live, 'failed', PIN_SAME, checks=[
      {'name': 'Server suite', 'state': 'failed', 'duration_ms': 900, 'excerpt': excerpt},
    ])

    # 2. Timed-out -> Passed on same commit shows warn tone
    t_warn = self.task('Timed out then passed')
    with patch.object(self.board.app, 'now', return_value=time.time() - 620):
      self.report(t_warn, 'running', PIN_SAME, checks=[
        {'name': 'Browser suite', 'state': 'running'},
      ])
    self.report(t_warn, 'passed', PIN_SAME, checks=[
      {'name': 'Browser suite', 'state': 'passed', 'duration_ms': 1100},
    ])

    # 3. Cross-branch same-commit: tasks/<id> failed, train/<id>-1 passed
    t_cross = self.task('Cross branch same commit')
    r_task_fail = self.report(t_cross, 'failed', PIN_SAME, branch=f"tasks/{t_cross['id']}-larry", checks=[
      {'name': 'Server suite', 'state': 'failed', 'duration_ms': 800, 'excerpt': 'FAIL task branch'},
    ])
    self.report(t_cross, 'passed', PIN_SAME, branch=f"train/{t_cross['id']}-1", checks=[
      {'name': 'Server suite', 'state': 'passed', 'duration_ms': 750},
    ])

    c = Chrome().open_page(1440, 900)
    try:
      _start(c, self.proxy.base)

      # Live SSE red -> green while CI dialog stays open
      self.open_task(c, t_live)
      c.wait_for(f"{STRIP}.textContent.includes('Failed on {PIN_SAME[:7]}')")
      self.board_click(c, '#task-strip')
      c.wait_for(f"{CI_DIALOG}.open && {CI_PANE}.textContent.includes('FAIL: test_live_transition')")
      self.report(t_live, 'passed', PIN_SAME, checks=[
        {'name': 'Server suite', 'state': 'passed', 'duration_ms': 850},
      ])
      c.wait_for(f"{STRIP}.querySelector('.strip-ci-prior')?.textContent === '(after 1 failed)'", timeout=8)
      c.wait_for(f"!!{CI_PANE}.querySelector('.ci-prior-panel') && {CI_PANE}.querySelector('.ci-prior-pill')?.textContent === 'After 1 failed'", timeout=8)
      self.assertEqual(c.eval(f"{CI_PANE}.querySelector('.ci-prior-panel pre')?.textContent"), excerpt)
      self.assertEqual(c.eval(f"{CI_PANE}.querySelector('.ci-prior-item')?.dataset.runId"), str(r_fail['id']))
      board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
      c.wait_for(f"!{CI_DIALOG}.open")

      # Timed-out -> passed warn cue
      self.open_task(c, t_warn)
      c.wait_for(f"{STRIP}.querySelector('.strip-ci-prior.is-warn')?.textContent === '(after 1 timed out)'")
      self.board_click(c, '#task-strip')
      c.wait_for(f"{CI_DIALOG}.open && !!{CI_PANE}.querySelector('.ci-prior-panel.is-warn')")
      self.assertEqual(c.eval(f"{CI_PANE}.querySelector('.ci-prior-pill')?.textContent"), 'After 1 timed out')
      self.assertIn('Browser suite', c.eval(f"{CI_PANE}.querySelector('.ci-prior-panel')?.textContent"))
      board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
      c.wait_for(f"!{CI_DIALOG}.open")

      # Cross-branch same-commit: failed branch is rendered once as its own card; passing branch cross-references it
      self.open_task(c, t_cross)
      c.wait_for(f"{STRIP}.querySelector('.strip-ci-prior')?.textContent === '(after 1 failed)'")
      self.assertIn(f"on tasks/{t_cross['id']}-larry", c.eval(f"{STRIP}.dataset.tip"))
      self.board_click(c, '#task-strip')
      c.wait_for(f"{CI_DIALOG}.open && {CI_PANE}.querySelectorAll('.ci-run').length === 2")
      cross = c.eval(f"""(() => {{
        const p = {CI_PANE};
        return {{
          note: p.querySelector('.ci-prior-note')?.textContent || '',
          preCount: p.querySelectorAll('pre').length,
          preText: p.querySelector('pre')?.textContent || '',
        }};
      }})()""")
      self.assertIn(f"Run #{r_task_fail['id']}", cross['note'])
      self.assertIn('shown below', cross['note'])
      self.assertEqual(cross['preCount'], 1, 'failure excerpt should not be duplicated across branch cards')
      self.assertEqual(cross['preText'], 'FAIL task branch')
      self.assertEqual(c.console_problems(), [])
    finally:
      c.close()

  def test_guest_sees_zero_ci_or_prior_failure_on_same_commit_rerun(self):
    task = self.task('Guest isolated rerun')
    self.report(task, 'failed', PIN_SAME, checks=[
      {'name': 'Server suite', 'state': 'failed', 'excerpt': 'FAIL private guest check'},
    ])
    self.report(task, 'passed', PIN_SAME, checks=[
      {'name': 'Server suite', 'state': 'passed'},
    ])
    alice = self.board.seed_guests()['people']['alice'][1]['principal_id']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{alice}', {'project_ids': [], 'task_ids': [task['id']]})
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    c = Chrome().open_page(1440, 900)
    try:
      c.navigate(proxy.base + '/guest')
      c.wait_for("!document.querySelector('#login').hidden")
      board_e2e.WiredBoardTests.board_signin(self, c, 'alice')
      self.open_task(c, task)
      self.assertFalse(c.eval(f"{STRIP}.textContent.includes('CI:')"))
      self.assertFalse(c.eval(f"!!{STRIP}.querySelector('.strip-ci-prior')"))
      self.board_click(c, '#task-strip')
      c.wait_for(f"{CI_DIALOG}.open && !TH.loading")
      self.assertTrue(c.eval(f"{CI_TAB}.hidden && {CI_PANE}.hidden"))
      self.assertEqual(self.ci_reads(proxy), [])
      self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])
    finally:
      c.close()


if __name__ == '__main__':
  unittest.main()
