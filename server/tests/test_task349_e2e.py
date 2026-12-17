"""Task #349 end-to-end tests: the project editor takes the task editor's compact two-tab layout (Task #345).

A sticky head with Details and Agents tabs (the Agents tab counts the members and names the project manager to screen
readers), the two tabs sharing one cell so switching never changes the height and always starts at the top, Name and
Status on one row on desktop (stacked on a phone; Status disabled for a new project), the avatar row on Edit only, the
watchdog and the chat notification inside Details, and the error line riding in the sticky foot with the actions.
An empty name saved from the Agents tab opens Details, marks it until there is a name, and shows the name below the
head even on a 390 x 568 phone. Change avatar returns the keyboard to its button. A cold members bundle that fails
marks the Agents tab, and its Retry is reachable with the arrows. Signing out resets the editor.
"""

import json
import os
import threading
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
from cdp import Chrome  # noqa: E402

LAYOUT = """(() => {
  const r = (el) => el.getBoundingClientRect(), d = $('project-dialog');
  const st = document.querySelector('.lyra-select:has(> #pf-status)') || $('pf-status');
  const acts = r(document.querySelector('#project-form .sheet-actions')), save = r($('pf-submit'));
  return {
    tabs: [...document.querySelectorAll('#project-form .tf-tabs [role="tab"]')].map((t) => [t.id, t.ariaSelected, t.tabIndex]),
    panels: [$('pf-panel-details').inert, $('pf-panel-agents').inert],
    count: $('pf-agent-count').textContent, sr: $('pf-agent-sr').textContent,
    nameTop: Math.round(r($('pf-name')).top), statusTop: Math.round(r(st).top),
    statusDisabled: $('pf-status').disabled, avatar: !$('pf-avatar-row').hidden,
    notify: !!$('pf-notify') && $('pf-panel-details').contains($('pf-notify')),
    watchdog: $('pf-panel-details').contains($('pf-watchdog')),
    height: Math.round(r(d).height), scroll: d.scrollTop, overflow: d.scrollWidth - d.clientWidth,
    actionsIn: acts.bottom <= r(d).bottom + 1 && acts.top >= r(d).top,
    saveHit: $('pf-submit').contains(document.elementFromPoint(save.left + save.width / 2, save.top + save.height / 2)),
  };
})()"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task349E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  press = staticmethod(board.WiredBoardTests.press)

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    proxy = self.proxy = board.QAProxy(home)
    self.addCleanup(proxy.close)
    self.qa = proxy.qa

  def page(self, width, height, theme='light'):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    board.qa_shots._start(c, self.proxy.base)
    c.wait_for(f"!!projectById({self.home.project_id})", timeout=8)
    return c

  def open_project(self, c, edit, pid=None, notify=True):
    c.eval(f"openProjectDialog({'projectById(%d)' % (pid or self.home.project_id) if edit else 'null'})")
    c.wait_dialog_ready('#project-dialog', '#pf-submit')
    c.wait_for("!!document.querySelector('#pf-watchdog .wd-switch') && !!document.querySelector('#pf-members .member-grid, #pf-members .member-strip')"
               + (" && !!$('pf-notify')" if edit and notify else ''), timeout=8)
    c.eval("(document.fonts ? document.fonts.ready : Promise.resolve()).then(() => new Promise((r) => requestAnimationFrame(() => r(true))))")

  def focused(self, c, selector):
    c.wait_for(f"document.activeElement.matches({json.dumps(selector)})", timeout=3)

  def arrow(self, c, direction, selector):
    self.key(c, 'Arrow' + direction, {'Left': 37, 'Up': 38, 'Right': 39, 'Down': 40}[direction])
    self.focused(c, selector)

  def clean(self, c, allow=()):
    self.assertEqual([p for p in c.console_problems() if not any(a in p for a in allow)], [])

  # --- layout ----------------------------------------------------------------------------------------------------

  def test_new_and_edit_layout_tabs_count_and_scroll_at_desktop_and_short_phone(self):
    for width, height, theme in ((1440, 900, 'light'), (390, 568, 'dark')):
      for edit in (False, True):
        with self.subTest(width=width, edit=edit):
          c = self.page(width, height, theme)
          self.open_project(c, edit)
          m = c.eval(LAYOUT)
          where = (width, edit, m)
          self.assertEqual(m['tabs'], [['pf-tab-details', 'true', 0], ['pf-tab-agents', 'false', -1]], where)
          self.assertEqual(m['panels'], [False, True], where)
          self.assertRegex(m['count'], r'^\d+$', where)
          self.assertRegex(m['sr'], r'^, \d+ selected', where)
          self.assertEqual(m['statusDisabled'], not edit, where)
          self.assertEqual(m['avatar'], edit, where)
          self.assertEqual(m['notify'], edit, where)                # mounted inside Details, never after the tabs
          self.assertTrue(m['watchdog'], where)
          if width >= 640:
            self.assertLessEqual(abs(m['nameTop'] - m['statusTop']), 2, where)       # Name and Status share a row
            self.assertLessEqual(m['height'], height - 32 + 1, where)
          else:
            self.assertGreater(m['statusTop'], m['nameTop'], where)                 # stacked on a phone
            self.assertAlmostEqual(m['height'], height - 24, delta=1, msg=where)
          self.assertTrue(m['actionsIn'] and m['saveHit'], where)
          self.assertLessEqual(m['overflow'], 1, where)
          # A scrolled Details: Agents opens at its top, at the same height; Details opens at its top again.
          # (A DOM click: the pointer helper would scroll the tab into view by itself.)
          c.eval("$('project-dialog').scrollTop = 9999, true")
          scrolled = c.eval("$('project-dialog').scrollTop")
          c.eval("$('pf-tab-agents').click(), true")
          c.wait_for("!$('pf-panel-agents').inert && $('pf-panel-details').inert")
          a = c.eval(LAYOUT)
          self.assertEqual((a['scroll'], a['height']), (0, m['height']), (where, scrolled, a))
          if width < 640:
            self.assertGreater(scrolled, 20, where)            # the short phone really was scrolled
          self.click(c, '#pf-tab-details')
          c.wait_for("!$('pf-panel-details').inert && $('project-dialog').scrollTop === 0")
          # The count follows the picker; the project manager is named to screen readers.
          if edit:
            self.click(c, '#pf-tab-agents')
            before = int(c.eval("$('pf-agent-count').textContent"))
            self.click(c, '#pf-members .member-grid .pick')
            c.wait_for(f"$('pf-agent-count').textContent === '{before + 1}'", timeout=3)
            self.assertIn('project manager', c.eval("$('pf-agent-sr').textContent"))
          c.eval("$('project-dialog').close()")
          self.clean(c)
          c.close()

  # --- validation ------------------------------------------------------------------------------------------------

  def test_empty_name_from_agents_on_a_short_phone_and_marks_clear_only_with_a_name(self):
    c = self.page(390, 568)
    self.open_project(c, True)
    self.click(c, '#pf-tab-agents')
    c.wait_for("!$('pf-panel-agents').inert")
    c.eval("$('pf-name').value = ''; $('project-dialog').scrollTop = 9999; true")
    self.assertGreater(c.eval("$('project-dialog').scrollTop"), 20)
    c.eval("$('pf-submit').click(), true")                   # a DOM click: no pointer-helper scrolling
    c.wait_for("!$('pf-panel-details').inert && document.activeElement.id === 'pf-name'"
               " && !!$('pf-tab-details').querySelector('.tf-err')", timeout=3)
    g = c.eval("""(() => { const d = $('project-dialog').getBoundingClientRect(), e = $('pf-error').getBoundingClientRect();
      return { name: $('pf-name').getBoundingClientRect().top, head: document.querySelector('#project-form .tf-head').getBoundingClientRect().bottom,
        scroll: $('project-dialog').scrollTop, error: $('pf-error').textContent,
        errorIn: e.height > 0 && e.top >= d.top && e.bottom <= d.bottom }; })()""")
    self.assertGreater(g['name'], g['head'], g)                 # below the sticky head (the tab opened at its top)
    self.assertTrue(g['error'] == 'Enter a project name.' and g['errorIn'], g)
    # The required field speaks for itself (the browser's message); a whitespace name gets the editor's line.
    c.send('Input.insertText', {'text': '   '})
    self.click(c, '#pf-tab-agents')
    self.click(c, '#pf-submit')
    c.wait_for("!$('pf-panel-details').inert && $('pf-error').textContent === 'Enter a project name.'"
               " && $('pf-error').dataset.why === 'name'", timeout=3)
    e = c.eval("""(() => { const d = $('project-dialog').getBoundingClientRect(), e = $('pf-error').getBoundingClientRect();
      return e.height > 0 && e.top >= d.top && e.bottom <= d.bottom && $('pf-error').contains(document.elementFromPoint(e.left + 8, e.top + e.height / 2)); })()""")
    self.assertTrue(e)
    # Unrelated edits keep the mark and the line; a name clears both.
    self.click(c, '#pf-desc')
    c.send('Input.insertText', {'text': ' more'})
    self.assertTrue(c.eval("!!$('pf-tab-details').querySelector('.tf-err') && $('pf-error').textContent === 'Enter a project name.'"))
    self.click(c, '#pf-name')
    c.eval("$('pf-name').select(), true")
    c.send('Input.insertText', {'text': 'Renamed survey'})
    c.wait_for("!$('pf-tab-details').querySelector('.tf-err') && !$('pf-error').textContent", timeout=3)
    c.eval("$('project-dialog').close()")
    self.clean(c)

  # --- member refusals and the project manager (CR #2895) ---------------------------------------------------------

  def test_a_refusal_for_members_already_restored_leaves_the_reader_in_place(self):
    # (1) The server refuses the roster that was sent; it is fixed while the answer is out. Say so, but do not move.
    c = self.page(1440, 900)
    self.open_project(c, True)
    person = self.home.ids['claude']                       # the sole assignee of an unfinished task in this project
    self.click(c, '#pf-tab-agents')
    self.click(c, f'#pf-members .member-chip[data-agent-id="{person}"] .chip-remove')
    path = f'/api/v1/projects/{self.home.project_id}'
    seen = threading.Event()
    release = self.qa.hold_next(path, method='PATCH', timeout=15, seen=seen)
    self.addCleanup(release.set)
    self.click(c, '#pf-tab-details')
    c.eval("$('pf-submit').click(), true")
    self.assertTrue(seen.wait(timeout=8), 'the save never reached the server')   # its refusal is held back
    self.click(c, '#pf-tab-agents')
    self.click(c, f'#pf-members .member-grid [data-agent-id="{person}"]')
    self.click(c, '#pf-tab-details')
    self.click(c, '#pf-desc')
    c.send('Input.insertText', {'text': ' edited meanwhile'})
    release.set()
    c.wait_for("$('pf-error').textContent.includes('only assignee')", timeout=8)
    self.assertEqual(c.eval("""[!$('pf-panel-details').inert, document.activeElement.id, !!$('pf-tab-agents').querySelector('.tf-err'),
      'why' in $('pf-error').dataset]"""), [True, 'pf-desc', False, False])
    c.eval("$('project-dialog').close()")
    self.clean(c, allow=(path,))

  def test_edits_during_a_slow_project_read_never_reach_the_save(self):
    # (1b, CR #2910) Save reads the latest project before it writes. Members picked and Status changed while that read
    # is out belong to the next Save: they neither leak into this one nor turn its refusal into a stale mark.
    c = self.page(1440, 900)
    self.open_project(c, True)
    pid, person = self.home.project_id, self.home.ids['claude']    # claude: the sole assignee of an unfinished task
    c.eval("""(() => { window.__sent = []; const f = window.fetch;
      window.fetch = (u, o) => { if (o && o.method === 'PATCH' && /\\/api\\/v1\\/projects\\/\\d+$/.test(String(u))) __sent.push(JSON.parse(o.body));
        return f(u, o); }; return true; })()""")
    members = lambda: sorted(m['id'] for m in self.home.owner.call('GET', f'/api/v1/projects/{pid}')['project']['members'])
    start = members()
    picked = lambda: c.eval("memberPickers.get('pf-members').ids.slice().sort((a, b) => a - b)")
    candidate = lambda: int(c.eval("document.querySelector('#pf-members .member-grid [data-agent-id]').dataset.agentId"))
    path = f'/api/v1/projects/{pid}'

    def save_with_a_slow_read(during_read):
      read, wrote = threading.Event(), threading.Event()
      release_read = self.qa.hold_next('/api/v1/projects', method='GET', timeout=15, seen=read)
      release_write = self.qa.hold_next(path, method='PATCH', timeout=15, seen=wrote)
      self.addCleanup(release_read.set)
      self.addCleanup(release_write.set)
      self.click(c, '#pf-tab-details')
      sent, writes = picked(), c.eval("__sent.length")
      c.send('Network.clearBrowserCache', {})        # a cached list comes back 304, which has no body to hold
      c.eval("$('pf-submit').click(), true")
      self.assertTrue(read.wait(timeout=8), 'the save never read the project')
      during_read()
      self.assertEqual(c.eval("__sent.length"), writes, 'the read was not held: the save wrote before the edits')
      release_read.set()
      self.assertTrue(wrote.wait(timeout=8), 'the save never wrote')
      self.assertEqual(sorted(c.eval("__sent.at(-1).member_ids")), sent)   # exactly the roster on screen at Save
      return release_write

    # i. A refused save: claude removed, then restored and someone added during the read, Description edited during
    #    the write. The refusal is for the roster sent: said, but no tab switch, focus move or mark.
    self.click(c, '#pf-tab-agents')
    self.click(c, f'#pf-members .member-chip[data-agent-id="{person}"] .chip-remove')
    added = []

    def restore_and_add():
      self.click(c, '#pf-tab-agents')
      added.append(candidate())
      self.click(c, f'#pf-members .member-grid [data-agent-id="{added[0]}"]')
      self.click(c, f'#pf-members .member-grid [data-agent-id="{person}"]')
    release = save_with_a_slow_read(restore_and_add)
    self.assertNotIn(person, c.eval("__sent.at(-1).member_ids"))
    self.click(c, '#pf-tab-details')
    self.click(c, '#pf-desc')
    c.send('Input.insertText', {'text': ' edited meanwhile'})
    release.set()
    c.wait_for("$('pf-error').textContent.includes('only assignee')", timeout=8)
    self.assertEqual(c.eval("""[!$('pf-panel-details').inert, document.activeElement.id, !!$('pf-tab-agents').querySelector('.tf-err'),
      'why' in $('pf-error').dataset]"""), [True, 'pf-desc', False, False])
    self.assertEqual(members(), start)                                     # nothing was saved
    self.assertTrue({person, added[0]} <= set(picked()))                  # the reader's picks stay on screen
    # ii. Saving again keeps what is now on screen. Another pick and a Status change during the read wait for the next Save.
    later, status = [], self.home.owner.call('GET', path)['project']['status']

    def add_and_pause():
      self.click(c, '#pf-tab-agents')
      later.append(candidate())
      self.click(c, f'#pf-members .member-grid [data-agent-id="{later[0]}"]')
      c.eval("$('pf-status').value = 'paused'; $('pf-status').dispatchEvent(new Event('change', {bubbles: true})); true")
    save_with_a_slow_read(add_and_pause).set()
    self.assertEqual(c.eval("__sent.at(-1).status"), status)
    c.wait_for("!$('project-dialog').open", timeout=8)
    saved = self.home.owner.call('GET', path)['project']
    self.assertEqual(sorted(m['id'] for m in saved['members']), sorted(set(start) | {added[0]}))
    self.assertNotIn(later[0], [m['id'] for m in saved['members']])
    self.assertEqual(saved['status'], status)
    self.clean(c, allow=(path,))

  def test_a_member_refusal_on_a_small_project_focuses_a_control_that_is_there(self):
    # (2) One member, a hidden search: the refusal opens Agents on a reachable control, and the arrows go on from it.
    o = self.home.owner
    keep = self.home.ids['dario']
    c = self.page(1440, 900)
    for pid in set(self.home.ids.values()) - {keep}:
      try:
        o.call('POST', f'/api/v1/admin/principals/{pid}/revoke', {})
      except Exception:  # noqa: BLE001  (already gone, or not an agent)
        pass
    proj = o.call('POST', '/api/v1/projects', {'name': 'Small survey', 'member_ids': [keep], 'pm_principal_id': keep})['project']
    o.call('POST', f"/api/v1/projects/{proj['id']}/tasks", {'title': 'Only Dario can do this', 'assignee_ids': [keep]})
    c.eval("loadBoard(), true")
    c.wait_for(f"!!projectById({proj['id']}) && S.board.agents.filter((a) => a.status === 'admitted').length <= 6", timeout=8)
    self.open_project(c, True, proj['id'], notify=False)   # its chat is not in the list yet
    self.click(c, '#pf-tab-agents')
    self.click(c, f'#pf-members .member-chip[data-agent-id="{keep}"] .chip-remove')
    self.assertTrue(c.eval("""!document.querySelector('#pf-members .member-chip')
      && document.querySelector('#pf-members input[type="search"]').hidden"""))
    self.click(c, '#pf-tab-details')
    self.click(c, '#pf-desc')
    c.send('Input.insertText', {'text': 'A small change'})
    c.eval("$('pf-submit').click(), true")
    c.wait_for("$('pf-error').textContent.includes('only assignee') && !$('pf-panel-agents').inert", timeout=8)
    landed = c.eval("""(() => { const a = document.activeElement;
      return { body: a === document.body, inPicker: $('pf-panel-agents').contains(a) || a.id === 'pf-tab-agents', visible: a.getClientRects().length > 0 }; })()""")
    self.assertEqual(landed, {'body': False, 'inPicker': True, 'visible': True}, landed)
    self.key(c, 'ArrowDown', 40)
    self.assertFalse(c.eval("document.activeElement === document.body"))
    c.eval("$('project-dialog').close()")
    self.clean(c, allow=(f"/api/v1/projects/{proj['id']}",))

  def test_the_owner_as_project_manager_is_named_to_screen_readers(self):
    # (3) The project manager need not be an agent.
    c = self.page(1440, 900)
    owner_id, owner_name = c.eval("[S.board.owner.id, S.board.owner.display_name]")
    o = self.home.owner
    project = o.call('GET', f'/api/v1/projects/{self.home.project_id}')['project']
    ids = sorted({m['id'] for m in project['members']} | {owner_id})
    o.call('PATCH', f'/api/v1/projects/{self.home.project_id}', {'member_ids': ids, 'pm_principal_id': owner_id})
    c.wait_for(f"projectById({self.home.project_id}).pm_principal_id === {owner_id}", timeout=8)
    self.open_project(c, True)
    self.assertEqual(c.eval("$('pf-agent-sr').textContent"), f', {len(ids)} selected, project manager {owner_name}')
    c.eval("$('project-dialog').close()")
    self.clean(c)

  # --- avatar, cold Retry, sign-out ------------------------------------------------------------------------------

  def test_avatar_returns_focus_cold_retry_by_keyboard_and_sign_out_resets(self):
    c = self.page(1440, 900)
    # i. Change avatar opens the avatar editor; closing it returns the keyboard to the button on Details.
    self.open_project(c, True)
    self.click(c, '#pf-avatar')
    c.wait_for("$('avatar-dialog').open", timeout=5)
    c.eval("$('avatar-dialog').close()")
    c.wait_for("!$('avatar-dialog').open && $('project-dialog').open && document.activeElement.id === 'pf-avatar'", timeout=5)
    self.assertFalse(c.eval("$('pf-panel-details').inert"))
    c.eval("$('project-dialog').close()")
    self.clean(c)
    # ii. A cold members bundle that fails: Agents is marked; Up to the tabs, Right to Agents, Down to Retry, Enter.
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.send('Page.addScriptToEvaluateOnNewDocument', {   # keep the bundles cold whatever Chrome does when idle
      'source': "Object.defineProperty(navigator, 'connection', {value:{saveData:true}, configurable:true});"})
    board.qa_shots._start(c, self.proxy.base)
    c.wait_for(f"!!projectById({self.home.project_id}) && !LyraLazy.isLoaded('members')", timeout=10)
    self.qa.fail_held('/static/members.js', method='GET').set()
    c.eval("openProjectDialog(null)")
    retry = '#pf-members .lazy-error button'
    c.wait_for(f"!!document.querySelector('{retry}') && !!$('pf-tab-agents').querySelector('.tf-err')", timeout=8)
    self.focused(c, '#pf-name')
    self.arrow(c, 'Up', '#pf-tab-details')
    self.arrow(c, 'Right', '#pf-tab-agents')
    self.arrow(c, 'Down', retry)
    self.press(c, 'Enter', 'Enter', 13, '\r')
    c.wait_for("!$('pf-submit').disabled && !!$('pf-members').querySelector('.member-grid')"
               " && !$('pf-tab-agents').querySelector('.tf-err')", timeout=8)
    self.assertTrue(c.eval("$('project-dialog').contains(document.activeElement)"))
    # iii. Leave a problem behind, then sign out: the editor is reset (Details, no count, marks or tagged error).
    c.eval("$('pf-name').value = ''; true")
    self.click(c, '#pf-tab-agents')
    c.eval("$('project-form').requestSubmit(); true")
    c.eval("$('project-dialog').close(); $('logout').click(); true")
    c.wait_for("!S.me && !$('login').hidden", timeout=8)
    self.assertEqual(c.eval("""[$('pf-tab-details').ariaSelected, $('pf-panel-agents').inert, $('pf-agent-count').textContent,
      $('pf-agent-sr').textContent, document.querySelectorAll('#project-form .tf-err').length, $('pf-error').textContent,
      'why' in $('pf-error').dataset, $('pf-avatar').hasAttribute('aria-label'), $('pf-name').value]"""),
      ['true', True, '', '', 0, '', False, False, ''])
    self.clean(c, allow=('/static/members.js',))


if __name__ == '__main__':
  unittest.main()
