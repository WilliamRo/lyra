"""Task #345 end-to-end tests: the compact two-tab Task and Thread editor.

The project sits in the head's top-right corner on one line. Details and Agents are tabs (the Agents tab counts who is
on the task and names the leader to screen readers), and switching never changes the dialog's height. Type is a
Task / Thread toggle (no infinity sign) in the same row as Status and Priority; a Thread hides Priority and Status takes
the row. Checked at 1440 and 390 px, light and dark, with the head and actions on screen. Keyboard: the tabs take
Left, Right, Home and End; arrows move across Type without changing it, Enter or Space presses. A problem on the other
tab (an empty title, no members, an unconfirmed conversion) opens that tab, marks it and focuses the field. "Use their
version" keeps the open tab and moves the Type toggle with the record.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
from cdp import Chrome  # noqa: E402

LONG = 'Coastal observatory calibration and long-horizon harbour survey programme'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task345E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  press = staticmethod(board.WiredBoardTests.press)

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.task_path = f'/api/v1/tasks/{home.csp_task}'
    proxy = self.proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)

  def page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    board.qa_shots._start(c, self.proxy.base)
    c.wait_for(f"!!projectById({self.home.project_id})", timeout=8)
    return c

  def open_edit(self, c):
    c.eval(f"openTaskDialog(projectById({self.home.project_id}), "
           f"projectById({self.home.project_id}).tasks.find(t => t.id === {self.home.csp_task}))")
    c.wait_dialog_ready('#task-dialog', '#tf-submit')
    # The watchdog mounts lazily after the editor; let it, the layout and the fonts settle before anything is measured.
    c.wait_for("$('tf-kind').value === 'thread' || (!!$('tf-watchdog')._wd && !!document.querySelector('#tf-watchdog .wd-switch')"
               " && $('tf-watchdog').getBoundingClientRect().height > 0)", timeout=8)
    c.eval("(document.fonts ? document.fonts.ready : Promise.resolve()).then(() => new Promise((r) => requestAnimationFrame(() => r(true))))")

  def focused(self, c, selector):
    c.wait_for(f"document.activeElement.matches({json.dumps(selector)})", timeout=3)

  def arrow(self, c, direction, selector):
    self.key(c, 'Arrow' + direction, {'Left': 37, 'Up': 38, 'Right': 39, 'Down': 40}[direction])
    self.focused(c, selector)

  def clean(self, c):
    self.assertEqual(c.console_problems(), [])

  # --- layout ----------------------------------------------------------------------------------------------------

  def test_head_tabs_type_row_and_height_at_two_widths_light_and_dark(self):
    o = self.home.owner
    o.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'name': LONG})
    for width, height in ((1440, 768), (390, 844)):
      for theme in ('light', 'dark'):
        with self.subTest(width=width, theme=theme):
          c = self.page(width, height, theme)
          c.wait_for(f"projectById({self.home.project_id}).name === {json.dumps(LONG)}", timeout=8)
          self.open_edit(c)
          m = c.eval("""(() => {
            const r = (el) => el.getBoundingClientRect(), d = $('task-dialog'), head = document.querySelector('#task-form .tf-head-top');
            const proj = $('tf-project'), name = proj.querySelector('b'), title = $('task-dialog-title');
            const type = $('tf-type'), st = document.querySelector('.lyra-select:has(> #tf-status)') || $('tf-status');
            const pr = document.querySelector('.lyra-select:has(> #tf-priority)') || $('tf-priority');
            const row = document.querySelector('.tf-meta'), acts = r(document.querySelector('#task-form .sheet-actions'));
            const save = r($('tf-submit'));
            return {
              tabs: [...document.querySelectorAll('#task-form .tf-tabs [role="tab"]')].map((t) => [t.id, t.ariaSelected, t.tabIndex]),
              count: $('tf-agent-count').textContent, sr: $('tf-agent-sr').textContent,
              proj: [proj.dataset.tip, name.textContent, name.scrollWidth > name.clientWidth, getComputedStyle(name).whiteSpace],
              titleOneLine: r(title).height < parseFloat(getComputedStyle(title).fontSize) * 1.8,
              projRight: Math.abs(r(proj).right - r(head).right) <= 1, projHalf: r(proj).width <= r(head).width / 2 + 1,
              typeText: type.textContent, infinity: /∞/.test(type.textContent),
              pressed: [...type.children].map((b) => [b.dataset.kind, b.getAttribute('aria-pressed')]),
              tops: [r(type).top, r(st).top, r(pr).top].map(Math.round),
              widths: [r(type).width, r(st).width, r(pr).width, r(row).width].map(Math.round),
              rowRight: Math.round(r(row).right), stRight: Math.round(r(st).right),
              dialog: [Math.round(r(d).top), Math.round(r(d).bottom), Math.round(r(d).height)],
              actionsIn: acts.bottom <= r(d).bottom + 1 && acts.top >= r(d).top,
              saveHit: $('tf-submit').contains(document.elementFromPoint(save.left + save.width / 2, save.top + save.height / 2)),
              overflow: d.scrollWidth - d.clientWidth,
            };
          })()""")
          where = (width, theme, m)
          self.assertEqual(m['tabs'], [['tf-tab-details', 'true', 0], ['tf-tab-agents', 'false', -1]], where)
          self.assertRegex(m['count'], r'^\d+$', where)
          self.assertRegex(m['sr'], r'^, \d+ selected, led by .+', where)
          self.assertEqual(m['proj'][:2], [f'Project: {LONG}', LONG], where)
          self.assertEqual(m['proj'][3], 'nowrap', where)
          self.assertTrue(m['proj'][2], where)                          # the long name is cut with an ellipsis
          self.assertTrue(m['titleOneLine'] and m['projRight'] and m['projHalf'], where)
          self.assertEqual(m['typeText'].split(), ['Task', 'Thread'], where)
          self.assertFalse(m['infinity'], where)
          self.assertEqual(m['pressed'], [['task', 'true'], ['thread', 'false']], where)
          if width >= 640:
            self.assertLessEqual(max(m['tops']) - min(m['tops']), 2, where)            # one row
            self.assertLessEqual(m['dialog'][2], height - 32 + 1, where)
          else:
            self.assertAlmostEqual(m['widths'][0], m['widths'][3], delta=1, msg=where)  # Type spans the row
            self.assertGreater(m['tops'][1], m['tops'][0], where)
            self.assertEqual(m['tops'][1], m['tops'][2], where)                      # Status and Priority share a row
            self.assertAlmostEqual(m['dialog'][2], height - 24, delta=1, msg=where)
          self.assertTrue(m['actionsIn'] and m['saveHit'], where)
          self.assertLessEqual(m['overflow'], 1, where)
          # The two tabs share one cell: switching never changes the dialog's height.
          self.click(c, '#tf-tab-agents')
          c.wait_for("!$('tf-panel-agents').inert && $('tf-panel-details').inert && !!document.querySelector('#tf-assignees .member-strip')")
          self.assertAlmostEqual(c.eval("$('task-dialog').getBoundingClientRect().height"), m['dialog'][2], delta=1, msg=where)
          self.click(c, '#tf-tab-details')
          c.wait_for("!$('tf-panel-details').inert && $('tf-panel-agents').inert")
          # A Thread hides Priority and the watchdog; Status takes the rest of the row; the note has no infinity sign.
          self.click(c, '#tf-type [data-kind="thread"]')
          c.wait_for("$('tf-kind').value === 'thread' && $('tf-priority-wrap').hidden && !$('tf-convert-note').hidden")
          t = c.eval("""(() => {
            const r = (el) => el.getBoundingClientRect();
            const st = document.querySelector('.lyra-select:has(> #tf-status)') || $('tf-status');
            return { pressed: [...$('tf-type').children].map((b) => b.getAttribute('aria-pressed')),
              watchdog: $('tf-watchdog').hidden, note: $('tf-convert-note').textContent,
              stRight: Math.round(r(st).right), rowRight: Math.round(r(document.querySelector('.tf-meta')).right),
              title: $('task-dialog-title').textContent, submit: $('tf-submit').textContent };
          })()""")
          self.assertEqual(t['pressed'], ['false', 'true'], where)
          self.assertTrue(t['watchdog'], where)
          self.assertIn('Convert to Thread', t['note'])
          self.assertNotIn('∞', t['note'])
          self.assertAlmostEqual(t['stRight'], t['rowRight'], delta=1, msg=where)   # no gap where Priority was
          self.assertEqual([t['title'], t['submit']], ['Edit thread', 'Save thread'], where)
          self.click(c, '#tf-type [data-kind="task"]')
          c.wait_for("$('tf-kind').value === 'task' && !$('tf-priority-wrap').hidden && $('tf-convert-note').hidden")
          self.clean(c)
          c.close()

  # --- keyboard and validation -----------------------------------------------------------------------------------

  def test_tab_keys_type_toggle_and_problems_on_the_other_tab(self):
    c = self.page(1440, 900)
    pid = self.home.project_id
    c.eval(f"openTaskDialog(projectById({pid}), null)")
    c.wait_dialog_ready('#task-dialog', '#tf-submit, #tf-title')
    self.focused(c, '#tf-title')
    # i. The tabs: Up from Title reaches the open tab; Left, Right, Home and End switch; Down returns to the fields.
    self.arrow(c, 'Up', '#tf-tab-details')
    self.arrow(c, 'Right', '#tf-tab-agents')
    self.assertTrue(c.eval("!$('tf-panel-agents').inert && $('tf-panel-details').inert"))
    self.arrow(c, 'Left', '#tf-tab-details')
    self.key(c, 'End', 35)
    self.focused(c, '#tf-tab-agents')
    self.key(c, 'Home', 36)
    self.focused(c, '#tf-tab-details')
    self.arrow(c, 'Down', '#tf-title')
    # ii. Type: arrows move across Task, Thread and Status without changing Type; Enter and Space press.
    self.arrow(c, 'Down', '#tf-desc')
    self.arrow(c, 'Down', '#tf-type [data-kind="task"]')
    self.arrow(c, 'Right', '#tf-type [data-kind="thread"]')
    self.arrow(c, 'Right', '.lyra-select:has(> #tf-status) .select-trigger')
    self.assertEqual(c.eval("$('tf-kind').value"), 'task')
    self.arrow(c, 'Left', '#tf-type [data-kind="thread"]')
    self.press(c, 'Enter', 'Enter', 13, '\r')
    c.wait_for("$('tf-kind').value === 'thread' && $('tf-priority-wrap').hidden && $('tf-submit').textContent === 'Create thread'")
    self.assertEqual(c.eval("[...$('tf-type').children].map((b) => b.getAttribute('aria-pressed'))"), ['false', 'true'])
    self.focused(c, '#tf-type [data-kind="thread"]')
    self.arrow(c, 'Left', '#tf-type [data-kind="task"]')
    self.press(c, ' ', 'Space', 32, ' ')
    c.wait_for("$('tf-kind').value === 'task' && !$('tf-priority-wrap').hidden")
    # iii. Save on the Agents tab with no title: back to Details, which is marked, with the title focused.
    self.click(c, '#tf-tab-agents')
    c.wait_for("!!document.querySelector('#tf-assignees .member-grid .pick')", timeout=8)
    self.click(c, '#tf-assignees .member-grid .pick')
    c.wait_for("!$('tf-submit').disabled && $('tf-agent-count').textContent === '1'")
    self.assertRegex(c.eval("$('tf-agent-sr').textContent"), r'^, 1 selected, led by .+')
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-panel-details').inert && document.activeElement.id === 'tf-title'"
               " && !!$('tf-tab-details').querySelector('.tf-err')", timeout=3)
    self.assertEqual(c.eval("$('tf-tab-details').querySelector('.tf-err .sr-only').textContent"), ', has a problem')
    c.send('Input.insertText', {'text': 'Keyboard first'})
    c.wait_for("!$('tf-tab-details').querySelector('.tf-err')")
    # iv. No members (the picker would have disabled Save): the Agents tab opens and is marked.
    c.eval("memberPickers.get('tf-assignees').ids.length = 0; $('task-form').requestSubmit()")
    c.wait_for("!$('tf-panel-agents').inert && !!$('tf-tab-agents').querySelector('.tf-err')"
               " && $('tf-error').textContent === 'Select at least one project member.'", timeout=3)
    self.assertTrue(c.eval("$('tf-panel-agents').contains(document.activeElement)"))
    c.eval("$('task-dialog').close()")
    # v. An unconfirmed conversion, saved from the Agents tab: Details opens with the confirmation focused.
    o = self.home.owner
    task = o.call('GET', self.task_path)['task']
    o.call('PATCH', self.task_path, {'status': 'in_progress', 'expected_version': task['version']})
    c.wait_for(f"projectById({pid}).tasks.find(t => t.id === {self.home.csp_task}).status === 'in_progress'", timeout=8)
    self.open_edit(c)
    self.click(c, '#tf-type [data-kind="thread"]')
    c.wait_for("!!$('tf-convert-confirm')")
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-panel-details').inert && document.activeElement.id === 'tf-convert-confirm'"
               " && $('tf-error').textContent === 'Confirm the conversion before saving.'"
               " && !!$('tf-tab-details').querySelector('.tf-err')", timeout=3)
    c.eval("$('task-dialog').close()")
    self.clean(c)

  def test_short_phone_scrolled_save_shows_the_title_below_the_head(self):
    # CR #2817 (1): a tab opens at its top, so the focused title is never under the sticky head.
    c = self.page(390, 568, 'dark')
    self.open_edit(c)
    self.assertEqual(c.eval("$('tf-project').dataset.tip"), f"Project: {c.eval(f'projectById({self.home.project_id}).name')}")
    c.eval("$('tf-title').value = ''; true")
    self.click(c, '#tf-tab-agents')
    c.wait_for("!$('tf-panel-agents').inert")
    c.eval("(() => { const d = $('task-dialog'); d.scrollTop = d.scrollHeight; return true; })()")
    self.assertGreater(c.eval("$('task-dialog').scrollTop"), 100)
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-panel-details').inert && document.activeElement.id === 'tf-title'", timeout=3)
    g = c.eval("""(() => ({ title: $('tf-title').getBoundingClientRect().top,
      head: document.querySelector('#task-form .tf-head').getBoundingClientRect().bottom, scroll: $('task-dialog').scrollTop }))()""")
    self.assertGreater(g['title'], g['head'], g)
    self.clean(c)

  def test_sign_out_clears_the_project_label(self):
    # CR #2817 (2): signing out leaves no project name behind in the editor.
    c = self.page(1440, 900)
    self.open_edit(c)
    self.assertTrue(c.eval("'tip' in $('tf-project').dataset"))
    c.eval("$('task-dialog').close(); $('logout').click(); true")
    c.wait_for("!S.me && !$('login').hidden", timeout=8)
    self.assertEqual(c.eval("['tip' in $('tf-project').dataset, $('tf-project').textContent]"), [False, ''])
    self.clean(c)

  def test_a_removed_leader_keeps_agents_marked_until_a_leader_is_chosen(self):
    # CR #2817 (3a): no leader -> Save is disabled, Agents stays marked and the reason shows next to Save, from either tab.
    c = self.page(1440, 900)
    self.open_edit(c)
    self.click(c, '#tf-tab-agents')
    c.wait_for("!!document.querySelector('#tf-assignees .is-lead .chip-remove')")
    self.click(c, '#tf-assignees .is-lead .chip-remove')
    c.wait_for("$('tf-submit').disabled && !!$('tf-tab-agents').querySelector('.tf-err')"
               " && $('tf-error').textContent === 'Choose a new leader'", timeout=3)
    self.click(c, '#tf-tab-details')
    c.wait_for("!$('tf-panel-details').inert")
    self.assertTrue(c.eval("!!$('tf-tab-agents').querySelector('.tf-err') && $('tf-error').textContent === 'Choose a new leader'"))
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-assignees .member-chip .lead-radio')
    c.wait_for("!$('tf-submit').disabled && !$('tf-tab-agents').querySelector('.tf-err') && !$('tf-error').textContent", timeout=3)
    c.eval("$('task-dialog').close()")
    self.clean(c)

  def test_the_title_mark_survives_unrelated_edits_and_goes_with_a_title(self):
    # CR #2817 (3b): the Details mark for an empty title survives unrelated clicks and goes once there is a title.
    c = self.page(1440, 900)
    self.open_edit(c)
    self.click(c, '#tf-tab-agents')
    c.eval("$('tf-title').value = ''; true")
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-panel-details').inert && !!$('tf-tab-details').querySelector('.tf-err')", timeout=3)
    self.click(c, '#tf-desc')
    c.send('Input.insertText', {'text': ' more'})
    self.assertTrue(c.eval("!!$('tf-tab-details').querySelector('.tf-err')"))
    self.click(c, '#tf-title')
    c.send('Input.insertText', {'text': 'A title again'})
    c.wait_for("!$('tf-tab-details').querySelector('.tf-err')", timeout=3)
    c.eval("$('task-dialog').close()")
    self.clean(c)

  def test_a_resolved_conversion_warning_gives_way_to_the_leader_warning(self):
    # CR #2827 (1): a local warning goes once its cause is resolved; the next local problem takes its place.
    c = self.page(1440, 900)
    pid, o = self.home.project_id, self.home.owner
    task = o.call('GET', self.task_path)['task']
    o.call('PATCH', self.task_path, {'status': 'in_progress', 'expected_version': task['version']})
    c.wait_for(f"projectById({pid}).tasks.find(t => t.id === {self.home.csp_task}).status === 'in_progress'", timeout=8)
    self.open_edit(c)
    self.click(c, '#tf-type [data-kind="thread"]')
    c.wait_for("!!$('tf-convert-confirm')")
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-submit')
    c.wait_for("$('tf-error').textContent === 'Confirm the conversion before saving.' && document.activeElement.id === 'tf-convert-confirm'", timeout=3)
    self.click(c, '#tf-convert-confirm')
    c.wait_for("$('tf-convert-confirm').checked && !$('tf-error').textContent", timeout=3)
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-assignees .is-lead .chip-remove')
    c.wait_for("$('tf-error').textContent === 'Choose a new leader'", timeout=3)
    self.click(c, '#tf-tab-details')
    c.wait_for("!$('tf-panel-details').inert")
    self.assertEqual(c.eval("[$('tf-error').textContent, $('tf-error').dataset.why]"), ['Choose a new leader', 'picker'])
    c.eval("$('task-dialog').close()")
    self.clean(c)

  def test_short_phone_keeps_the_error_on_screen_on_both_tabs(self):
    # CR #2827 (2): the error line rides with the actions, so it is on screen without scrolling on either tab.
    c = self.page(390, 568)
    self.open_edit(c)
    self.click(c, '#tf-tab-agents')
    self.click(c, '#tf-assignees .is-lead .chip-remove')
    c.wait_for("$('tf-error').textContent === 'Choose a new leader'", timeout=3)
    on_screen = """(() => {
      const d = $('task-dialog').getBoundingClientRect(), e = $('tf-error').getBoundingClientRect();
      const a = document.querySelector('#task-form .sheet-actions').getBoundingClientRect();
      return { inside: e.height > 0 && e.top >= d.top && e.bottom <= d.bottom && a.bottom <= d.bottom + 1,
        hit: $('tf-error').contains(document.elementFromPoint(e.left + 8, e.top + e.height / 2)), scroll: $('task-dialog').scrollTop };
    })()"""
    for tab in ('agents', 'details'):
      if tab == 'details':
        self.click(c, '#tf-tab-details')
        c.wait_for("!$('tf-panel-details').inert && $('task-dialog').scrollTop === 0")
      g = c.eval(on_screen)
      self.assertTrue(g['inside'] and g['hit'], (tab, g))
    c.eval("$('task-dialog').close()")
    self.clean(c)

  # --- record refresh --------------------------------------------------------------------------------------------

  def test_use_their_version_keeps_the_tab_and_moves_the_type_toggle(self):
    c = self.page(1440, 900)
    self.open_edit(c)
    self.click(c, '#tf-tab-agents')
    c.wait_for("!$('tf-panel-agents').inert")
    o = self.home.owner
    task = o.call('GET', self.task_path)['task']
    o.call('PATCH', self.task_path, {'kind': 'thread', 'status': 'open', 'expected_version': task['version']})
    self.click(c, '#tf-submit')
    c.wait_for("!$('tf-conflict').hidden && $('tf-conflict-fields').textContent.includes('Thread')", timeout=8)
    self.assertNotIn('∞', c.eval("$('tf-conflict-fields').textContent"))
    self.assertTrue(c.eval("!$('tf-panel-agents').inert"))                 # the conflict shows on either tab
    self.click(c, '#tf-use-latest')
    c.wait_for("$('tf-conflict').hidden && $('tf-kind').value === 'thread'", timeout=5)
    self.assertEqual(c.eval("""[[...$('tf-type').children].map((b) => b.getAttribute('aria-pressed')),
      $('tf-tab-agents').ariaSelected, $('tf-priority-wrap').hidden, $('tf-submit').textContent]"""),
      [['false', 'true'], 'true', True, 'Save thread'])
    self.assertRegex(c.eval("$('tf-agent-count').textContent"), r'^\d+$')
    c.eval("$('task-dialog').close()")
    self.assertEqual([p for p in c.console_problems() if not ('409' in p and self.task_path in p)], [])


if __name__ == '__main__':
  unittest.main()
