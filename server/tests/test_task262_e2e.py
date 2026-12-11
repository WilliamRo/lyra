"""Browser coverage for the CI strip and the Execution Timeline dialog."""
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

SHOTS = os.environ.get('LYRA_TASK262_SHOTS')
VIEWPORTS = ((1440, 900), (390, 844))
PIN, TREE, BASE = '1a2b3c4d' * 5, '5e6f7a8b' * 5, '0a1b2c3d' * 5
STRIP = "document.querySelector('#task-strip')"
CI_TAB = "document.getElementById('th-ci-tab')"
CI_PANE = "document.getElementById('th-ci')"
CI_DIALOG = "document.getElementById('task-history-dialog')"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task262E2E(unittest.TestCase):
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
      'name': 'Board quality', 'member_ids': [self.board.agents['dario'].pid],
    })['project']
    token = self.owner.call('POST', '/api/v1/admin/ci/reporters', {
      'name': 'CI browser fixture', 'project_id': self.project['id'],
    })['token']
    self.runner = Http(self.board.base, token=token)
    self.proxy = QAProxy(self.board)
    self.addCleanup(self.proxy.close)

  def task(self, title):
    return self.owner.call('POST', f"/api/v1/projects/{self.project['id']}/tasks", {
      'title': title, 'assignee_ids': [self.board.agents['dario'].pid],
      'history_note': 'Current verification is ready for review',
    })['task']

  def report(self, task, state, branch=None, **fields):
    body = {'state': state, **fields}
    if 'run_id' not in fields:
      body.update(branch=branch or f"tasks/{task['id']}-ui",
                  commit_sha=PIN, tree_sha=TREE, base_main_sha=BASE)
    return self.runner.call('POST', '/api/v1/ci/runs', body)['run']

  def open_task(self, c, task):
    cid = task['conversation_id']
    c.wait_for(f"S.convs.some(conv => conv.id === {cid})")
    c.eval(f"openConv({cid}, {{user: true}})")
    c.wait_for(f"S.conv?.id === {cid} && {STRIP}.dataset.taskId === '{task['id']}'")

  def strip_state(self, c, label):
    c.wait_for(f"{STRIP}.textContent.includes({json.dumps(label + ' on ' + PIN[:7])})", timeout=8)

  def ci_reads(self, proxy):
    return [e for e in proxy.qa.log if e['path'].split('?')[0] == '/api/v1/ci/runs']

  def screenshot(self, c, name):
    if SHOTS:
      Path(SHOTS).mkdir(parents=True, exist_ok=True)
      c.screenshot(Path(SHOTS) / (name + '.png'))

  def theme(self, c, theme):
    c.send('Emulation.setEmulatedMedia', {'features': [
      {'name': 'prefers-color-scheme', 'value': theme},
      {'name': 'prefers-reduced-motion', 'value': 'reduce'},
    ]})
    c.wait_for(f"effectiveTheme() === '{theme}'")

  def test_ci_strip_status_and_lazy_report_live_in_both_viewports(self):
    plain = self.task('Prepare discussion notes')
    checks = [{'name': 'Static version stamps', 'state': 'passed', 'duration_ms': 350},
              {'name': 'Browser suite', 'state': 'running'}]
    excerpt = ('FAIL: test_task_view_restores_focus\n'
               'AssertionError: the focus did not return to the task strip\n'
               'Expected selector: #task-strip[aria-controls="task-history-dialog"]' + '.task-now' * 17)
    for width, height in VIEWPORTS:
      with self.subTest(width=width):
        task = self.task('Verify the board CI report')
        c = Chrome().open_page(width, height, mobile=width == 390)
        try:
          _start(c, self.proxy.base)
          self.open_task(c, task)
          self.assertFalse(c.eval(f"{STRIP}.textContent.includes('CI:')"))
          self.assertFalse(c.eval(f"!!{CI_TAB}"))
          reads = len(self.ci_reads(self.proxy))
          with patch.object(self.board.app, 'now', return_value=time.time() - 620):
            stale = self.report(task, 'queued')
          self.strip_state(c, 'Timed out')
          with patch.object(self.board.app, 'now', return_value=time.time() - 610):
            self.report(task, 'running', run_id=stale['id'])
          self.strip_state(c, 'Timed out')
          self.assertEqual(len(self.ci_reads(self.proxy)), reads)
          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && {CI_PANE}.textContent.includes('Timed out')")
          self.assertEqual(c.eval(f"{CI_TAB}.getAttribute('aria-selected')"), 'true')

          run = self.report(task, 'queued')
          self.strip_state(c, 'Queued')
          self.report(task, 'running', run_id=run['id'], checks=checks)
          self.strip_state(c, 'Running')
          c.wait_for(f"{CI_PANE}.querySelector('.ci-run-head').textContent.includes('Running')")
          completed = [dict(check, state='passed', duration_ms=1200) for check in checks]
          self.report(task, 'passed', run_id=run['id'], checks=completed, tier0_eligible=True,
                      cold_gzip_bytes=357_420, audit_findings=0)
          self.strip_state(c, 'Passed')
          c.wait_for(f"{CI_PANE}.textContent.includes('2/2 passed')")
          self.assertTrue(c.eval(f"{CI_DIALOG}.open && document.activeElement === {CI_PANE}"))
          self.report(task, 'cancelled')
          self.strip_state(c, 'Cancelled')
          self.report(task, 'error')
          self.strip_state(c, 'Error')
          failed = [checks[0], dict(checks[1], state='failed', duration_ms=2100, excerpt=excerpt)]
          self.report(task, 'failed', branch=f"train/{task['id']}-1", checks=failed,
                      tier0_eligible=False, cold_gzip_bytes=358_612, audit_findings=2)
          self.strip_state(c, 'Failed')
          c.wait_for(f"{CI_PANE}.querySelector('pre')?.textContent === {json.dumps(excerpt)}")
          labels = c.eval(f"{CI_PANE}.textContent")
          for expected in (PIN, TREE, BASE, 'Ineligible', '358,612 B', 'Audit findings', '350 ms',
                           'Latest per branch', f"train/{task['id']}-1", f"tasks/{task['id']}-ui", 'Earlier runs'):
            self.assertIn(expected, labels)
          self.assertEqual(c.eval(f"{CI_PANE}.querySelectorAll('.ci-run').length"), 2)
          for theme in ('light', 'dark'):
            self.theme(c, theme)
            self.assertTrue(c.eval(
              f"{CI_PANE}.scrollWidth <= {CI_PANE}.clientWidth + 1 && "
              f"{CI_PANE}.querySelector('pre').scrollWidth <= {CI_PANE}.querySelector('pre').clientWidth + 1"))
            self.screenshot(c, f'262-ci-report-{width}-{theme}')

          # Moving between tabs never changes the selected task. Reopening the strip
          # still goes directly to CI after the user read the Log.
          c.eval(f"{CI_TAB}.focus()")
          board_e2e.WiredBoardTests.board_key(c, 'ArrowLeft', 37)
          self.assertEqual(c.eval("document.activeElement.dataset.thView"), 'log')
          board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
          c.wait_for(f"!{CI_DIALOG}.open && document.activeElement === {STRIP}")
          for theme in ('light', 'dark'):
            self.theme(c, theme)
            self.assertTrue(c.eval(f"{STRIP}.scrollWidth <= {STRIP}.clientWidth + 1"))
            self.screenshot(c, f'262-ci-strip-{width}-{theme}')
          self.open_task(c, plain)
          reads = len(self.ci_reads(self.proxy))
          self.assertFalse(c.eval(f"{STRIP}.textContent.includes('CI:')"))
          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && !TH.loading")
          self.assertTrue(c.eval(f"{CI_TAB}.hidden && {CI_PANE}.hidden"))
          self.assertEqual(len(self.ci_reads(self.proxy)), reads)
          self.assertEqual(c.console_problems(), [])
        finally:
          c.close()

  def test_guests_never_see_ci_or_fetch_its_report(self):
    task = self.task('Guest-visible review')
    self.report(task, 'passed')
    alice = self.board.seed_guests()['people']['alice'][1]['principal_id']
    self.owner.call('PATCH', f'/api/v1/admin/guests/{alice}', {'project_ids': [], 'task_ids': [task['id']]})
    proxy = QAProxy(self.board, browser_auth=True)
    self.addCleanup(proxy.close)
    for width, height in VIEWPORTS:
      with self.subTest(width=width):
        c = Chrome().open_page(width, height, mobile=width == 390)
        try:
          c.navigate(proxy.base + '/guest')
          c.wait_for("!document.querySelector('#login').hidden")
          board_e2e.WiredBoardTests.board_signin(self, c, 'alice')
          self.open_task(c, task)
          self.assertFalse(c.eval(f"{STRIP}.textContent.includes('CI:')"))
          self.board_click(c, '#task-strip')
          c.wait_for(f"{CI_DIALOG}.open && !TH.loading")
          self.assertTrue(c.eval(f"{CI_TAB}.hidden && {CI_PANE}.hidden"))
          self.assertEqual(self.ci_reads(proxy), [])
          self.assertEqual([e for e in c.console_problems() if not board_e2e.expected_login_401(e)], [])
        finally:
          c.close()

  def test_zoomed_timeline_pins_both_columns_at_far_right(self):
    now = time.time()
    with patch.object(self.board.app, 'now', return_value=now - 3600):
      task = self.task('Verify timeline scrolling')
      self.owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {
        'stage': 'spec', 'summary': 'Plan ready',
      })
    self.owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {
      'stage': 'build', 'summary': 'Build ready',
    })
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    _start(c, self.proxy.base)
    self.open_task(c, task)
    self.board_click(c, '#task-strip')
    timeline_tab = '[data-th-view="timeline"]'
    c.wait_for(f"{CI_DIALOG}.open && !document.querySelector('{timeline_tab}').hidden && !TH.loading")
    self.board_click(c, timeline_tab)
    c.wait_for("!!document.querySelector('#th-gantt .tg-lane-label')")
    c.eval("""(() => {
      const ruler = document.querySelector('#th-gantt .tg-ruler-svg');
      const rect = ruler.getBoundingClientRect();
      ruler.dispatchEvent(new WheelEvent('wheel', {
        bubbles: true, cancelable: true, deltaY: -600,
        clientX: rect.left + rect.width / 2, clientY: rect.top + 4,
      }));
    })()""")
    c.wait_for("document.getElementById('th-gantt')._tgZoom?.zoom >= 4")
    edges = c.eval("""(() => {
      const viewport = document.querySelector('#th-gantt .tg-viewport');
      const label = viewport.querySelector('.tg-lane-label');
      const elapsed = viewport.querySelector('.tg-lane-elapsed');
      viewport.scrollLeft = viewport.scrollWidth;
      const bounds = viewport.getBoundingClientRect();
      return {
        scroll: viewport.scrollLeft,
        stickyLimit: viewport.clientWidth - label.offsetWidth,
        labelGap: Math.abs(label.getBoundingClientRect().left - bounds.left),
        elapsedGap: Math.abs(elapsed.getBoundingClientRect().right - bounds.right),
      };
    })()""")
    self.assertGreater(edges['scroll'], edges['stickyLimit'], edges)
    self.assertLessEqual(edges['labelGap'], 2, edges)
    self.assertLessEqual(edges['elapsedGap'], 2, edges)

  def test_timeline_resize_preserves_ci_tab_and_loaded_report(self):
    task = self.task('Verify report after resizing the timeline')
    self.owner.call('POST', f"/api/v1/tasks/{task['id']}/history", {
      'stage': 'build', 'summary': 'Build ready',
    })
    self.report(task, 'passed')
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    _start(c, self.proxy.base)
    self.open_task(c, task)
    self.strip_state(c, 'Passed')
    self.board_click(c, '#task-strip')
    report_visible = f"{CI_DIALOG}.open && !{CI_PANE}.hidden && {CI_PANE}.textContent.includes('{PIN}')"
    c.wait_for(report_visible)
    reads = len(self.ci_reads(self.proxy))
    self.board_click(c, '[data-th-view="timeline"]')
    c.wait_for("TH.view === 'timeline' && TH.ganttRendered?.width > 0")
    width = c.eval("TH.ganttRendered.width")
    c.send('Emulation.setDeviceMetricsOverride', {
      'width': 900, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False,
    })
    c.wait_for(f"TH.view === 'timeline' && TH.ganttRendered?.width < {width}")
    self.assertFalse(c.eval(f"{CI_TAB}.hidden"))
    self.board_click(c, '#th-ci-tab')
    c.wait_for(report_visible)
    self.assertEqual(len(self.ci_reads(self.proxy)), reads)

    board_e2e.WiredBoardTests.board_key(c, 'Escape', 27)
    c.wait_for(f"!{CI_DIALOG}.open && !{CI_PANE}.textContent")
