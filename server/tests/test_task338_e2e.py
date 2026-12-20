"""Cold and delayed project/task editors, using Chrome against the real server and QA proxy."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board
from cdp import Chrome
from e2e_helpers import hold


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task338E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  pencil = '#conv-header :is(.task-badge-btn, .conv-face-btn)'

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.path = f'/api/v1/tasks/{home.csp_task}'
    self.project = f'/api/v1/projects/{home.project_id}'
    task = home.owner.call('GET', self.path)['task']
    self.task = home.owner.call('PATCH', self.path, {
      'description': 'Full task description', 'status': 'open', 'expected_version': task['version']})['task']
    proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)
    self.qa = proxy.qa
    c = self.c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    # Keep the dependencies cold regardless of when Chrome chooses to run idle callbacks.
    c.send('Page.addScriptToEvaluateOnNewDocument', {
      'source': "Object.defineProperty(navigator, 'connection', {value:{saveData:true}, configurable:true});",
    })
    board.qa_shots._start(c, proxy.base)
    c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=8)

  def chat(self, project=False):
    cid = self.home.project_conv if project else self.home.task_conv
    self.c.eval(f"openConv({cid}, {{user:true}})")
    self.c.wait_for(f"S.msgsConvId === {cid} && !!document.querySelector('{self.pencil}')", timeout=8)

  def hold(self, path):
    return hold(self, self.qa, path, timeout=30).release

  def agents(self):
    # Task #345: the picker, its placeholder and its Retry are on the Agents tab.
    self.click(self.c, '#tf-tab-agents')
    self.c.wait_for("!$('tf-panel-agents').inert && $('tf-tab-agents').ariaSelected === 'true'", timeout=3)

  def arrow(self, direction, selector):
    vk = {'Left': 37, 'Up': 38, 'Right': 39, 'Down': 40}[direction]
    board.WiredBoardTests.board_key(self.c, 'Arrow' + direction, vk)
    self.assertTrue(self.c.eval(f"document.activeElement.matches({json.dumps(selector)})"),
                    (direction, selector, self.c.eval("document.activeElement.outerHTML.slice(0, 160)")))

  def retry(self, selector, fail_again=None, *, pointer=False):
    c = self.c
    target = json.dumps(selector)
    if fail_again:
      release = self.qa.fail_held(fail_again, method='GET')
      self.addCleanup(release.set)
      c.eval(f"window.previousRetry = document.querySelector({target}); true")
    if pointer:
      self.click(c, selector)
    else:
      self.assertTrue(c.eval(f"document.activeElement.matches({target})"))
      board.WiredBoardTests.press(c, 'Enter', 'Enter', 13, '\r')
    if fail_again:
      self.assertTrue(c.eval("!previousRetry.isConnected && !!document.activeElement.closest('dialog[open]')"))
      release.set()
      c.wait_for(f"!!document.querySelector({target})", timeout=8)
      self.assertTrue(c.eval(f"document.activeElement.matches({target})"))

  def reads(self):
    with self.qa.lock:
      return [r['path'] for r in self.qa.log if r['method'] == 'GET']

  def wait_reads(self, *paths):
    until = time.monotonic() + 5
    while time.monotonic() < until:
      with self.qa.lock:
        if set(paths).issubset(r['path'] for r in self.qa.log if r.get('held')):
          return
      time.sleep(.02)
    self.fail(f'Outstanding reads never started: {set(paths) - set(self.reads())}')

  def instant(self, selector, kind, title):
    # Sample inside the click stack. Even a very fast response cannot make an async opener pass.
    self.c.wait_for(f"!!document.querySelector({json.dumps(selector)})", timeout=8)
    if selector == self.pencil:
      self.c.eval("""(() => {
        const face = document.querySelector('#conv-header :is(.task-badge-btn, .conv-face-btn)');
        face.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true }));
        return true;
      })()""")
      self.c.wait_for("!$('conv-overflow-menu').hidden && !!document.querySelector('#conv-overflow-menu [data-act=\"edit\"]')", timeout=5)
      visible, elapsed, label, disabled = self.c.eval("""(() => {
        const button = document.querySelector('#conv-overflow-menu [data-act="edit"]'), dialog = $(%s);
        const start = performance.now();
        button.click();
        return [dialog.matches(':modal') && dialog.getBoundingClientRect().height > 0,
                performance.now() - start, dialog.querySelector('h2').textContent,
                dialog.querySelector('button[type=submit]').disabled];
      })()""" % (json.dumps(kind + '-dialog')))
    else:
      visible, elapsed, label, disabled = self.c.eval("""(() => {
        const button = document.querySelector(%s), dialog = $(%s);
        const start = performance.now();
        button.click();
        return [dialog.matches(':modal') && dialog.getBoundingClientRect().height > 0,
                performance.now() - start, dialog.querySelector('h2').textContent,
                dialog.querySelector('button[type=submit]').disabled];
      })()""" % (json.dumps(selector), json.dumps(kind + '-dialog')))
    self.assertTrue(visible)
    self.assertLess(elapsed, 250)
    self.assertEqual(label, title)
    self.assertTrue(disabled)

  def test_cold_parallel_reads_keep_edits_focus_and_single_task_conflict(self):
    c = self.c
    # Task #395: group edit lives in #conv-overflow-menu (loaded via members.js); verify cold detail/ui hold keeps opener & edits.
    self.chat()
    c.wait_for("LyraLazy.isLoaded('members')", timeout=8)
    detail = self.hold(self.path)
    ui = self.hold('/static/projects-ui.js')
    self.instant(self.pencil, 'task', 'Edit task')
    self.wait_reads(self.path, '/static/projects-ui.js')
    self.assertNotIn(self.project, self.reads())
    self.assertEqual(c.eval("""[$('tf-project').dataset.tip, $('tf-title').value, $('tf-status').value,
      $('tf-priority').value, $('tf-blocked').value, $('tf-desc').disabled, $('tf-desc').ariaBusy,
      $('tf-assignees').textContent, $('tf-assignees').ariaBusy, $('tf-submit').disabled]"""),
      ['Project: Route audit', self.task['title'], self.task['status'], str(self.task['priority']),
       '', True, 'true', 'Loading assignees…', 'true', True])
    c.eval("""$('tf-title').value = 'Early edit';
      $('tf-status').value = 'blocked'; $('tf-status').dispatchEvent(new Event('change'));
      $('tf-priority').value = '0'; $('tf-blocked').focus(); $('tf-blocked').value = 'Early reason';
      $('task-form').requestSubmit()""")
    detail.set()
    c.wait_for("!$('tf-desc').disabled && $('tf-desc').value === 'Full task description'", timeout=8)
    self.assertTrue(c.eval("$('tf-submit').disabled && !$('tf-desc').hasAttribute('aria-busy')"))
    c.eval("$('tf-desc').value = 'Early description'")
    ui.set()
    c.wait_for("!$('tf-submit').disabled && !!$('tf-notify')", timeout=8)
    self.assertEqual(c.eval("""[$('tf-title').value, $('tf-status').value, $('tf-priority').value, $('tf-blocked').value,
      $('tf-desc').value, document.activeElement.id, $('tf-assignees').hasAttribute('aria-busy'), editingTaskVersion]"""),
      ['Early edit', 'blocked', '0', 'Early reason', 'Early description', 'tf-blocked', False, self.task['version']])
    latest = self.home.owner.call('PATCH', self.path, {'title': 'Someone else', 'expected_version': self.task['version']})['task']
    self.qa.fail_held(self.path, method='GET').set()
    self.click(c, '#tf-notify')
    self.click(c, '#tf-submit')
    c.wait_for("!!document.querySelector('#tf-error button') && $('tf-submit').disabled", timeout=8)
    self.assertEqual(c.eval("$('tf-title').value"), 'Early edit')
    self.retry('#tf-error button', self.path, pointer=True)
    self.click(c, '#tf-error button')
    c.wait_for("!$('tf-conflict').hidden && $('tf-conflict-fields').textContent.includes('Someone else')", timeout=8)
    self.assertEqual(c.eval("document.activeElement.id"), 'tf-use-latest')
    self.assertTrue(c.eval("!$('tf-submit').disabled && !$('tf-assignees').inert"))
    self.assertEqual(c.eval("[editingTaskVersion, $('tf-title').value]"), [latest['version'], 'Early edit'])
    self.assertEqual(self.reads().count(self.path), 4)
    self.assertNotIn(self.project, self.reads())

  def delay_detail(self):
    # The proxy's hold_next pauses an already computed response. Delay dispatch instead so the
    # server actually reads the newer version after the competing writer has committed.
    self.c.eval("""(() => {
      const original = window.fetch;
      window.fetch = async (url, opts) => {
        if (url === %s && opts.method === 'GET') {
          window.fetch = original;
          await new Promise(resolve => { window.releaseDetail = resolve; });
        }
        return original(url, opts);
      };
    })()""" % json.dumps(self.path))

  def competing_update(self, *, retry=None, overlap=True):
    c = self.c
    if retry == 'members':
      fail_members = self.qa.fail_held('/static/members.js', method='GET')
      self.addCleanup(fail_members.set)
    self.chat()
    if retry == 'detail':
      self.qa.fail_held(self.path, method='GET').set()
    else:
      self.delay_detail()
    if retry == 'members':
      visible, elapsed, label, disabled = c.eval("""(() => {
        const p = projectById(%d), t = findTaskWithProject(%d).task, dialog = $('task-dialog');
        const start = performance.now();
        openTaskDialog(p, t);
        return [dialog.matches(':modal') && dialog.getBoundingClientRect().height > 0,
                performance.now() - start, dialog.querySelector('h2').textContent,
                dialog.querySelector('button[type=submit]').disabled];
      })()""" % (self.home.project_id, self.home.csp_task))
      self.assertTrue(visible)
      self.assertLess(elapsed, 250)
      self.assertEqual(label, 'Edit task')
      self.assertTrue(disabled)
    else:
      self.instant(self.pencil, 'task', 'Edit task')
    if retry == 'detail':
      c.wait_for("!!document.querySelector('#tf-assignees .lazy-error button')", timeout=8)
    else:
      c.wait_for("typeof window.releaseDetail === 'function'", timeout=5)
    self.assertEqual(c.eval("$('tf-status').value"), 'open')
    if overlap:
      c.eval("$('tf-status').value = 'planning'; $('tf-status').dispatchEvent(new Event('change', {bubbles:true}))")
    else:
      c.eval("$('tf-title').value = 'My early title'")
    latest = self.home.owner.call('PATCH', self.path, {
      'status': 'done', 'expected_version': self.task['version']})['task']
    self.assertGreater(latest['version'], self.task['version'])
    if retry != 'detail':
      c.eval("releaseDetail()")
    if retry == 'members':
      # The retry reuses the completed detail. It still needs the original conflict baseline.
      c.wait_for("!$('tf-desc').disabled && $('tf-submit').disabled", timeout=8)
      fail_members.set()
      c.wait_for("!!document.querySelector('#tf-assignees .lazy-error button')", timeout=8)
    if retry:
      self.agents()
      self.click(c, '#tf-assignees .lazy-error button')
    c.wait_for("!$('tf-submit').disabled && !!$('tf-notify')", timeout=8)
    self.assertEqual(c.eval("[editingTask.version, editingTask.status]"), [latest['version'], 'done'])
    self.assertEqual(c.eval("$('tf-status').value"), 'planning' if overlap else 'done')
    return latest

  def patch_statuses(self):
    with self.qa.lock:
      return [r['status'] for r in self.qa.log if r['method'] == 'PATCH' and r['path'] == self.path]

  def check_overlap(self, *, retry=None):
    c = self.c
    latest = self.competing_update(retry=retry)
    self.assertEqual(c.eval('editingTaskVersion'), self.task['version'])
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden || !$('task-dialog').open", timeout=8)
    self.assertEqual(self.patch_statuses(), [409])
    self.assertEqual(self.home.owner.call('GET', self.path)['task']['status'], 'done')
    self.assertTrue(c.eval("$('task-dialog').open && $('tf-conflict-fields').textContent.includes('Done')"))
    self.assertEqual(c.eval("[$('tf-status').value, editingTaskVersion, $('tf-submit').textContent]"),
                     ['planning', latest['version'], 'Save my version'])
    self.assertNotIn(self.project, self.reads())

  def test_overlapping_delayed_detail_use_their_version(self):
    self.check_overlap()
    c = self.c
    self.click(c, '#tf-use-latest')
    self.assertEqual(c.eval("[$('tf-status').value, $('tf-conflict').hidden, $('tf-submit').textContent]"),
                     ['done', True, 'Save task'])
    self.click(c, '#tf-notify')
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=8)
    self.assertEqual(self.patch_statuses(), [409])
    self.assertEqual(self.home.owner.call('GET', self.path)['task']['status'], 'done')

  def test_overlapping_retry_save_my_version(self):
    self.check_overlap(retry='detail')
    self.click(self.c, '#tf-submit')
    self.c.wait_for("!$('task-dialog').open", timeout=8)
    self.assertEqual(self.patch_statuses(), [409, 200])
    self.assertEqual(self.home.owner.call('GET', self.path)['task']['status'], 'planning')

  def test_overlapping_members_retry_keeps_opening_version(self):
    self.check_overlap(retry='members')
    self.assertEqual(self.reads().count(self.path), 2)  # initial read, then conflict refresh

  def test_non_overlapping_delayed_detail_merges_and_saves(self):
    latest = self.competing_update(overlap=False)
    c = self.c
    self.assertEqual(c.eval("[$('tf-title').value, editingTaskVersion]"), ['My early title', latest['version']])
    self.click(c, '#tf-submit')
    c.wait_for("!$('task-dialog').open", timeout=8)
    self.assertEqual(self.patch_statuses(), [200])
    saved = self.home.owner.call('GET', self.path)['task']
    self.assertEqual((saved['title'], saved['status']), ('My early title', 'done'))

  def test_edit_project_cold_members_retry_keeps_early_draft(self):
    c = self.c
    release = self.qa.fail_held('/static/members.js', method='GET')
    self.addCleanup(release.set)
    self.click(c, '.tab[data-tab=projects]')
    self.click(c, f'.proj-card[data-project-id="{self.home.project_id}"] .proj-card-main')
    self.instant(f'[data-focus="edit-project-{self.home.project_id}"]', 'project', 'Edit project')
    self.assertEqual(c.eval("""[$('pf-name').value, $('pf-desc').value, $('pf-status').value,
      $('pf-members').textContent, $('pf-members').ariaBusy]"""),
      ['Route audit', 'Harden **static serving** and CSP for v2.', 'active', 'Loading members…', 'true'])
    c.eval("$('pf-name').value = 'Before load'; $('pf-desc').value = 'My description'; $('pf-status').value = 'paused'")
    release.set()
    c.wait_for("!!document.querySelector('#pf-members .lazy-error button')", timeout=8)
    self.assertTrue(c.eval("$('project-dialog').open && $('pf-submit').disabled"))
    self.assertTrue(c.eval("!!$('pf-tab-agents').querySelector('.tf-err')"))   # Task #349: the failed load marks Agents
    self.click(c, '#pf-tab-agents')
    self.click(c, '#pf-members .lazy-error button')
    c.wait_for("!$('pf-submit').disabled && !!$('pf-notify')", timeout=8)
    self.assertTrue(c.eval("$('project-dialog').contains(document.activeElement)"))
    self.assertEqual(c.eval("[$('pf-name').value, $('pf-desc').value, $('pf-status').value]"),
                     ['Before load', 'My description', 'paused'])
    self.click(c, '#pf-tab-details')
    self.click(c, '#pf-notify')
    self.click(c, '#pf-submit')
    c.wait_for("!$('project-dialog').open", timeout=8)
    self.assertEqual(self.home.owner.call('GET', self.project)['project']['name'], 'Before load')

  def test_new_forms_and_project_tab_edit_before_members(self):
    c = self.c
    release = self.hold('/static/members.js')
    self.click(c, '.tab[data-tab=projects]')
    self.instant('#projects [aria-label="New project"]', 'project', 'New project')
    self.assertTrue(c.eval("$('pf-members').ariaBusy === 'true' && !$('pf-name').value && $('pf-status').disabled"))
    self.click(c, '#project-form [data-close]')
    self.click(c, f'.proj-card[data-project-id="{self.home.project_id}"] .proj-card-main')
    self.instant('#projects [aria-label="New task"]', 'task', 'New task')
    self.assertTrue(c.eval("!$('tf-desc').disabled && $('tf-assignees').ariaBusy === 'true'"))
    self.click(c, '#task-form [data-close]')
    self.instant(f'[data-focus="edit-task-{self.home.csp_task}"]', 'task', 'Edit task')
    c.eval("$('tf-title').value = 'Edit from Projects'")
    release.set()
    c.wait_dialog_ready('#task-dialog', '#tf-submit')
    c.wait_for("!$('tf-desc').disabled", timeout=8)
    self.assertEqual(c.eval("[$('tf-title').value, $('tf-desc').value]"), ['Edit from Projects', 'Full task description'])
    self.assertFalse(c.eval("$('project-dialog').open"))

  def test_detail_failure_retry_then_missing_task(self):
    c = self.c
    self.chat()
    self.qa.fail_held(self.path, method='GET').set()
    self.instant(self.pencil, 'task', 'Edit task')
    c.wait_for("!!document.querySelector('#tf-assignees .lazy-error button')", timeout=8)
    self.assertTrue(c.eval("$('task-dialog').open && $('tf-submit').disabled && $('tf-desc').disabled"))
    c.eval("$('tf-title').value = 'Survive retry'")
    self.assertTrue(c.eval("!!$('tf-tab-agents').querySelector('.tf-err')"))   # the failed load marks the Agents tab
    self.agents()
    self.retry('#tf-assignees .lazy-error button', self.path, pointer=True)
    self.click(c, '#tf-assignees .lazy-error button')
    c.wait_for("!$('tf-submit').disabled && !$('tf-desc').disabled", timeout=8)
    self.assertTrue(c.eval("$('task-dialog').contains(document.activeElement)"))
    self.assertEqual(c.eval("[$('tf-title').value, $('tf-desc').value]"), ['Survive retry', 'Full task description'])
    self.click(c, '#task-form [data-close]')
    self.qa.fail_held(self.path, status=404, method='GET').set()
    self.instant(self.pencil, 'task', 'Edit task')
    c.wait_for("!$('task-dialog').open && $('toasts').textContent.includes('This task no longer exists.')", timeout=8)
    self.assertEqual(self.reads().count(self.path), 4)
    self.assertNotIn(self.project, self.reads())

  def test_keyboard_retry_without_members_bundle(self):
    c = self.c
    path = '/static/members.js'
    self.click(c, '.tab[data-tab=projects]')
    self.qa.fail_held(path, method='GET').set()
    self.instant('#projects [aria-label="New project"]', 'project', 'New project')
    retry = '#pf-members .lazy-error button'
    c.wait_for(f"!!document.querySelector('{retry}')", timeout=8)
    self.assertFalse(c.eval("LyraLazy.isLoaded('members')"))
    self.arrow('Down', '#pf-desc')
    c.eval(r"$('pf-desc').value = 'One\nTwo'; $('pf-desc').setSelectionRange(0, 0)")
    self.arrow('Down', '#pf-desc')
    self.arrow('Down', '#project-form [data-close]')  # Task #349: Retry is on the Agents tab
    self.arrow('Right', '#project-form [data-close]')  # Submit is still disabled.
    for _ in range(6):                                 # Description (its own lines first), Name, then the Details tab
      if c.eval("document.activeElement.id") == 'pf-tab-details':
        break
      board.WiredBoardTests.board_key(c, 'ArrowUp', 38)
    self.assertEqual(c.eval("document.activeElement.id"), 'pf-tab-details')
    self.arrow('Right', '#pf-tab-agents')
    self.arrow('Down', retry)
    self.retry(retry, path)
    self.retry(retry)
    c.wait_for("!$('pf-submit').disabled && !!$('pf-members').querySelector('.member-grid')", timeout=8)
    self.assertTrue(c.eval("$('project-dialog').contains(document.activeElement)"))
    self.assertEqual(c.eval("$('pf-desc').value"), 'One\nTwo')

  def test_keyboard_retry_detail_after_members_loaded(self):
    c = self.c
    self.chat()
    c.wait_for("LyraLazy.isLoaded('members')", timeout=8)
    self.qa.fail_held(self.path, method='GET').set()
    self.instant(self.pencil, 'task', 'Edit task')
    retry = '#tf-assignees .lazy-error button'
    c.wait_for(f"!!document.querySelector('{retry}')", timeout=8)
    self.arrow('Down', '#tf-type [data-kind="task"]')  # Description unavailable.
    self.arrow('Up', '#tf-title')
    self.arrow('Up', '#tf-tab-details')                # Task #345: Retry is on the Agents tab
    self.arrow('Right', '#tf-tab-agents')
    self.arrow('Down', retry)
    self.retry(retry, self.path)
    self.retry(retry)
    c.wait_for("!$('tf-submit').disabled && !$('tf-desc').disabled", timeout=8)
    self.assertTrue(c.eval("$('task-dialog').contains(document.activeElement)"))

  def test_keyboard_retry_conflict_skips_inert_picker(self):
    c = self.c
    self.chat()
    self.instant(self.pencil, 'task', 'Edit task')
    c.wait_for("!$('tf-submit').disabled && !!document.querySelector('#tf-watchdog .wd-switch')", timeout=8)
    c.eval("$('tf-title').value = 'Keep my draft'")
    self.home.owner.call('PATCH', self.path, {'title': 'Other edit', 'expected_version': self.task['version']})
    self.qa.fail_held(self.path, method='GET').set()
    self.click(c, '#tf-submit')
    retry = '#tf-error button'
    c.wait_for(f"!!document.querySelector('{retry}') && $('tf-assignees').inert", timeout=8)
    c.eval("document.querySelector('.lyra-select:has(#tf-status) .select-trigger').focus()")
    self.arrow('Down', '#tf-watchdog .wd-switch')
    self.arrow('Down', '#tf-notify')
    self.arrow('Down', retry)
    self.retry(retry, self.path)
    self.retry(retry)
    c.wait_for("!$('tf-conflict').hidden && !$('tf-submit').disabled", timeout=8)
    self.assertEqual(c.eval("[document.activeElement.id, $('tf-title').value]"), ['tf-use-latest', 'Keep my draft'])
    self.assertEqual(self.patch_statuses(), [409])

  def test_cold_cancel_and_escape_after_projects_sse_replaces_opener(self):
    c = self.c
    pid = self.home.project_id
    self.hold('/static/members.js')
    self.click(c, '.tab[data-tab=projects]')
    self.click(c, f'.proj-card[data-project-id="{pid}"] .proj-card-main')
    c.wait_for(f"""document.querySelector('#projects [data-task-id="{self.home.csp_task}"] .task-desc')
                   ?.textContent.includes('Full task description')""", timeout=8)
    for kind, rid in [('task', self.home.csp_task), ('project', pid)]:
      for cancel in ('Cancel', 'Escape'):
        with self.subTest(kind=kind, cancel=cancel):
          trigger = f'[data-focus="edit-{kind}-{rid}"]'
          self.instant(trigger, kind, 'Edit ' + kind)
          self.wait_reads('/static/members.js')
          if kind == 'task':
            c.eval("$('tf-desc').focus()")
            self.arrow('Down', '#tf-type [data-kind="task"]')     # Task #345: Type, Status and Priority are one row
            self.arrow('Right', '#tf-type [data-kind="thread"]')
            self.arrow('Right', '.lyra-select:has(#tf-status) .select-trigger')
            self.arrow('Right', '.lyra-select:has(#tf-priority) .select-trigger')
            self.arrow('Left', '.lyra-select:has(#tf-status) .select-trigger')
            self.assertEqual(c.eval("$('tf-kind').value"), 'task')  # moving across Type never changes it
            self.arrow('Down', '#task-form [data-close]')
          name = f'Repaint {kind} {cancel}'
          self.home.owner.call('PATCH', self.project, {'name': name})
          c.wait_for(f"projectById({pid}).name === '{name}' && !$('{kind}-form')._opener.isConnected", timeout=8)
          self.assertFalse(c.eval("LyraLazy.isLoaded('members')"))
          if cancel == 'Cancel':
            self.click(c, f'#{kind}-form [data-close]')
          else:
            board.WiredBoardTests.board_key(c, 'Escape', 27)
          c.wait_for(f"!$('{kind}-dialog').open && document.activeElement.matches('{trigger}')", timeout=5)
          self.assertTrue(c.eval(f"$('{kind}-form')._opener === null"))

  def test_early_cancel_focus_follows_a_replaced_trigger(self):
    c = self.c
    self.chat()
    c.wait_for("LyraLazy.isLoaded('members')", timeout=8)
    self.hold(self.path)
    self.instant(self.pencil, 'task', 'Edit task')
    self.wait_reads(self.path)
    # Simulate an SSE repaint replacing the focus target before the picker mounts.
    c.eval("""const trigger = document.querySelector('#conv-header .task-badge-btn');
      trigger.replaceWith(trigger.cloneNode(true)); true""")
    self.click(c, '#task-form [data-close]')
    c.wait_for("!$('task-dialog').open && document.activeElement.matches('#conv-header .task-badge-btn')", timeout=5)

  def test_escape_reopen_and_late_response(self):
    c = self.c
    self.chat()
    release = self.hold(self.path)
    c.eval("""const originalTaskOpen = window.openTaskDialog;
      window.openTaskDialog = (...args) => (window.lastOpen = originalTaskOpen(...args)); true""")
    self.instant(self.pencil, 'task', 'Edit task')
    self.wait_reads(self.path)
    self.assertTrue(c.eval("$('task-form')._opener === document.querySelector('#conv-header .task-badge-btn')"))
    c.eval("window.firstOpen = window.lastOpen; true")
    board.WiredBoardTests.board_key(c, 'Escape', 27)
    c.wait_for("!$('task-dialog').open", timeout=5)
    # Give the new request a distinct ETag so it cannot reuse the first (still held) body.
    self.home.owner.call('PATCH', self.path, {'description': 'New server version', 'expected_version': self.task['version']})
    self.instant(self.pencil, 'task', 'Edit task')
    c.wait_for("!$('tf-submit').disabled", timeout=8)
    self.assertEqual(c.eval("$('tf-desc').value"), 'New server version')
    c.eval("$('tf-desc').value = 'Second opening'")
    release.set()
    c.eval('window.firstOpen')
    self.assertEqual(c.eval("[$('task-dialog').open, $('tf-desc').value]"), [True, 'Second opening'])
    self.click(c, '#task-form [data-close]')
    self.assertFalse(c.eval("$('task-dialog').open"))

  def test_projects_bundle_failure_retry_and_signout(self):
    c = self.c
    self.chat()
    self.qa.fail_held('/static/projects-ui.js', method='GET').set()
    self.instant(self.pencil, 'task', 'Edit task')
    c.wait_for("!!document.querySelector('#tf-assignees .lazy-error button')", timeout=8)
    self.assertTrue(c.eval("$('task-dialog').open && $('tf-submit').disabled"))
    release = self.hold('/static/projects-ui.js')
    self.agents()
    self.click(c, '#tf-assignees .lazy-error button')
    c.wait_for("!!document.querySelector('script[src*=\"projects-ui.js\"]')", timeout=8)
    c.eval("$('logout').click()")
    c.wait_for("!S.me && !$('login').hidden", timeout=8)
    release.set()
    c.wait_for("LyraLazy.isLoaded('projects-ui')", timeout=8)
    self.assertEqual(c.eval("""[$('task-dialog').open, $('tf-title').value, $('tf-desc').value,
      $('tf-project').textContent, $('tf-assignees').textContent]"""), [False, '', '', '', ''])
