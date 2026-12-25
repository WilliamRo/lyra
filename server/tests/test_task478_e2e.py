"""Task #478: menus, dialogs and agent details that only a click needs are out of the first load.

1. The page asks for none of their files, and together its files stay well below the budget.
2. Each path works on its very first click, when nothing was loaded ahead of time (Save-Data): light and dark, desktop and phone.
3. A menu that is still loading opens for the last click only. Escape, a click elsewhere and another chat drop it.
4. A file that does not load says so once, and the next click works.
5. An agent's row that was left open has its details in the first paint, never a placeholder.
6. The idle load brings every file, so nobody waits for a click. Signing out works before and after.
"""

import gzip
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
LAZY = ('chat-menus.js', 'message-details.js', 'message-details.css', 'agent-details.js', 'editor-shell.js', 'board-extra.js',
        'select.js')
SAVE_DATA = "Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true });"
# Every file the page asked for, and every placeholder it painted in an agent's row.
WATCH = """
  window.__placeholders = 0;
  document.addEventListener('DOMContentLoaded', () => new MutationObserver(() => {
    if (document.querySelector('#roster .agent-wait')) window.__placeholders += 1;
  }).observe(document.body, { childList: true, subtree: true }));
"""
ASKED = """performance.getEntriesByType('resource').map((r) => new URL(r.name).pathname)
  .filter((p) => p.startsWith('/static/')).map((p) => p.slice(8))"""
# The open menu or dialog: inside the window, on top at its own middle, and holding the keyboard.
SHOWN = """((el) => {
  const r = el.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height, innerHeight) / 2);
  return { inside: r.width > 40 && r.height > 20 && r.left >= 0 && r.top >= 0 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1,
    onTop: el.contains(at), keyboard: el.contains(document.activeElement) };
})(document.querySelector(%s))"""
GOOD = {'inside': True, 'onTop': True, 'keyboard': True}


class Task478SourceTests(unittest.TestCase):

  def test_the_first_load_has_none_of_the_files_and_stays_small(self):
    page = (STATIC / 'index.html').read_text(encoding='utf-8')
    cold = re.findall(r'(?:href|src)="/static/([^"?]+)', page)
    self.assertFalse(set(cold) & set(LAZY))
    size = sum(len(gzip.compress((STATIC / name).read_bytes(), 6)) for name in cold)
    self.assertLess(size, 343 * 1000)                          # it was 358,040 before; the release budget is 358,400

  def test_the_shared_rules_are_whole_with_the_lazy_file(self):
    # board-extra.js only adds: it never replaces a rule of board.js, and each name is in one of the two.
    names = {n: set(re.findall(r'^    (\w+):', (STATIC / n).read_text(encoding='utf-8').rsplit(start, 1)[1], re.M))
             for n, start in (('board.js', 'var LyraBoard = {'), ('board-extra.js', 'Object.assign(LyraBoard, {'))}
    self.assertGreater(len(names['board-extra.js']), 25)
    self.assertFalse(names['board.js'] & names['board-extra.js'])

  def test_who_uses_a_moved_rule_loads_it_first(self):
    # Rules are reached as B.rule, LB.rule or LyraBoard.rule, which no check of global names can see.
    from test_js_modules import lazy_bundles
    extra = re.findall(r'^    (\w+): \1,', (STATIC / 'board-extra.js').read_text(encoding='utf-8'), re.M)
    use = re.compile(r'\b(?:B|LB|LBro|LyraBoard)\s*(?:\?\.|\.)\s*(' + '|'.join(extra) + r')\b')
    users = {f.name: set(use.findall(f.read_text(encoding='utf-8'))) for f in STATIC.glob('*.js') if f.name != 'board-extra.js'}
    users = {name: rules for name, rules in users.items() if rules}
    self.assertIn('projects-ui.js', users)
    bundles = lazy_bundles((STATIC / 'lazy.js').read_text(encoding='utf-8'))
    for name, rules in users.items():
      homes = [files for files in bundles.values() if name in files]
      self.assertTrue(homes, f'{name} is in the first load and uses {rules}')
      for files in homes:
        self.assertIn('board-extra.js', files[:files.index(name)], f'{name} uses {rules}')

  def test_who_makes_a_dropdown_brings_its_style(self):
    # select.js styles every <select> on the page, so a file that makes one needs it in each of its bundles.
    from test_js_modules import lazy_bundles
    makers = {f.name for f in STATIC.glob('*.js') if re.search(r"\b(?:h|el|createElement)\('select'", f.read_text(encoding='utf-8'))}
    self.assertGreater(len(makers), 8)
    bundles = lazy_bundles((STATIC / 'lazy.js').read_text(encoding='utf-8'))
    for name in makers:
      homes = [files for files in bundles.values() if name in files]
      self.assertTrue(homes, f'{name} is in the first load')
      for files in homes:
        self.assertIn('select.js', files[:files.index(name)], name)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task478E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.c = None
    self.addCleanup(lambda: self.c and self.c.close())

  # --- helpers ---------------------------------------------------------------------------------------------------

  def open(self, width=1280, height=800, theme='light', *, save_data=True, view=None):
    if self.c:
      self.c.close()
    self.phone = width < 640
    self.c = c = Chrome().open_page(width, height, mobile=self.phone)
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': (SAVE_DATA if save_data else '') + WATCH + (view or '')})
    self.load()
    return c

  def load(self):
    self.c.navigate(self.home.base + '/')
    self.c.wait_for("!!S.board && S.convs.length > 3 && $('live').classList.contains('on')", timeout=20)

  def hold(self, name, status=None):
    """Keep the next requests for one file until the returned function is called; with a status they fail."""
    c = self.c
    c.send('Network.enable')
    c.send('Network.setCacheDisabled', {'cacheDisabled': True})  # the browser's own copy would not ask
    c.send('Fetch.enable', {'patterns': [{'urlPattern': f'*/static/{name}*'}]})
    seen = len(c.events)

    def paused():
      return [e['params'] for e in c.events[seen:] if e.get('method') == 'Fetch.requestPaused']

    def go():
      self.assertTrue(paused(), f'{name} was not asked for')
      for p in paused():
        if status:
          c.send('Fetch.fulfillRequest', {'requestId': p['requestId'], 'responseCode': status})
        else:
          c.send('Fetch.continueRequest', {'requestId': p['requestId']})
      c.send('Fetch.disable')

    def wait():
      end = time.monotonic() + 5
      while not paused() and time.monotonic() < end:
        c.eval('new Promise((r) => setTimeout(r, 20))')
      self.assertTrue(paused(), f'{name} was not asked for')
    go.wait = wait
    return go

  def asked(self):
    return set(self.c.eval(ASKED)) & set(LAZY)

  def chat(self, title):
    c = self.c
    c.eval(f"openConv(S.convs.find((x) => convTitle(x) === {J(title)}).id, {{ user: true }}).then(() => true)")
    c.wait_for(f"S.conv && convTitle(S.conv) === {J(title)} && S.msgsConvId === S.conv.id && !$('conv-header').hidden", timeout=10)

  def point(self, selector):
    c = self.c
    c.wait_for(f"!!document.querySelector({J(selector)})", timeout=8)
    c.eval(f"document.querySelector({J(selector)}).scrollIntoView({{ block: 'center' }})")
    return c.eval(f"""new Promise((done) => {{ let last = '';
      const look = () => {{ const r = document.querySelector({J(selector)}).getBoundingClientRect(), now = [r.left, r.top].join();
        if (now === last && r.width) return done([r.left + Math.min(r.width / 2, 60), r.top + Math.min(r.height / 2, 12)]);
        last = now; setTimeout(look, 60); }};
      look(); }})""")

  def click(self, selector, button='left'):
    x, y = self.point(selector)
    if self.phone and button == 'left':
      return self.c.tap(x, y)
    for kind in ('mousePressed', 'mouseReleased'):
      self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': button, 'clickCount': 1})

  def menu(self, selector):
    """The context menu: a right click, or on a phone the event a long press sends."""
    if not self.phone:
      return self.click(selector, 'right')
    x, y = self.point(selector)
    self.c.eval(f"document.elementFromPoint({x}, {y}).dispatchEvent(new MouseEvent('contextmenu', "
                f"{{ bubbles: true, cancelable: true, clientX: {x}, clientY: {y} }}))")

  def key(self, key, code):
    for kind in ('keyDown', 'keyUp'):
      self.c.send('Input.dispatchKeyEvent', {'type': kind, 'key': key, 'code': key, 'windowsVirtualKeyCode': code})

  def shown(self, selector, words=()):
    c = self.c
    c.wait_for(f"!!document.querySelector({J(selector)})", timeout=8)
    end = time.monotonic() + 2                                 # the menu takes the keyboard a moment after it is there
    while c.eval(SHOWN % J(selector)) != GOOD and time.monotonic() < end:
      time.sleep(.03)
    self.assertEqual(c.eval(SHOWN % J(selector)), GOOD, selector)
    text = c.eval(f"document.querySelector({J(selector)}).textContent")
    for word in words:
      self.assertIn(word, text, selector)

  def close(self, selector):
    self.key('Escape', 27)
    self.c.wait_for(f"!document.querySelector({J(selector)})", timeout=5)

  def problems(self):
    return [p for p in self.c.console_problems() if '/static/avatars/' not in p]

  # --- each path -------------------------------------------------------------------------------------------------

  def message_menu(self):
    self.chat('Dario')
    self.menu('#messages .msg[data-msg-id] .msg-body')
    self.shown('#msg-menu:not([hidden])', ['Star message', 'Details', 'Copy ID'])
    self.close('#msg-menu:not([hidden])')

  def message_details(self):
    self.chat('Dario')
    self.menu('#messages .msg.mine[data-msg-id] .msg-body, #messages .msg.is-mine[data-msg-id] .msg-body')
    self.shown('#msg-menu:not([hidden])')
    self.click('#msg-menu [data-act="details"]')
    self.c.wait_for("!!document.querySelector('#lifecycle-body .lc-steps li') && !!document.querySelector('#lifecycle-body .dur-row')", timeout=8)
    self.shown('#lifecycle-dialog[open]', ['Delivery details', 'Received by the server', 'Total round trip', 'Delivery attempts'])
    # its stylesheet has arrived with it: the steps are a list without bullets, the durations a grid
    self.assertEqual(self.c.eval("""[getComputedStyle(document.querySelector('.lc-steps')).listStyleType,
      getComputedStyle(document.querySelector('.dur-row')).display]"""), ['none', 'grid'])
    self.close('#lifecycle-dialog[open]')

  def attachment_menu(self):
    self.chat('Dario')
    self.menu('#messages .image-strip img')
    self.shown('#msg-menu.is-attach-menu:not([hidden])', ['Open image', 'Copy reference'])
    self.close('#msg-menu:not([hidden])')

  def selection_menu(self):
    c = self.c
    self.chat('Dario')
    c.eval('ensureComments().then(() => true)')
    c.eval("""(() => { const p = document.querySelector('#messages .msg[data-msg-id] .msg-body p'), r = document.createRange();
      p.scrollIntoView({ block: 'center' }); r.selectNodeContents(p); getSelection().removeAllRanges(); getSelection().addRange(r); })()""")
    self.menu('#messages .msg[data-msg-id] .msg-body p')
    self.shown('#msg-menu:not([hidden])', ['Copy'])
    self.close('#msg-menu:not([hidden])')
    c.eval('getSelection().removeAllRanges()')

  def row_menu(self):
    self.c.eval("setTab('chats'); document.querySelector('.conv-back')?.click()")
    self.menu('.conv-row[data-conv-id] .conv-main')
    self.shown('#conv-menu:not([hidden])', ['Widgets'])
    self.close('#conv-menu:not([hidden])')

  def unread_list(self):
    self.c.eval("setTab('chats'); document.querySelector('.conv-back')?.click()")
    self.click('.tab[data-tab="chats"]')
    self.shown('#unread-menu:not([hidden])', ['Unread'])
    rows = "document.querySelectorAll('#unread-menu .um-row')"
    self.key('ArrowDown', 40)
    self.assertTrue(self.c.eval(f"document.activeElement === {rows}[1]"))
    self.close('#unread-menu:not([hidden])')

  def reference_choice(self):
    self.chat('Dario')
    self.click('#messages .md-msg-ref[data-msg-id="1"]')
    self.shown('#ref-choice-menu:not([hidden])', ['Open Task #1', 'Jump to Message #1'])
    self.close('#ref-choice-menu:not([hidden])')

  def task_menu(self):
    self.chat('Write QA checklist')
    self.click('#conv-header .task-badge-btn')
    menu = '#task-prio-menu:not([hidden]), #conv-overflow-menu:not([hidden])'
    self.shown(menu)
    self.close(menu)

  def header_menu(self):
    if not self.phone:                                         # a DM's extra actions fold into one button below 380 px only
      return
    size = {'height': 844, 'deviceScaleFactor': 1, 'mobile': True}
    self.c.send('Emulation.setDeviceMetricsOverride', {'width': 360, **size})
    self.chat('Dario')
    self.click('#conv-header .conv-overflow-btn')
    self.shown('#conv-overflow-menu:not([hidden])')
    self.close('#conv-overflow-menu:not([hidden])')
    self.c.send('Emulation.setDeviceMetricsOverride', {'width': 390, **size})

  def agent_details(self):
    c = self.c
    c.eval("setTab(mqDesktop.matches ? 'chats' : 'agents')")
    row = f'#roster .agent[data-agent-id="{self.home.ids["dario"]}"]'
    self.click(row + ' .agent-main')
    c.wait_for(f"!!document.querySelector({J(row + ' .agent-details .kv')})", timeout=8)
    text = c.eval(f"document.querySelector({J(row + ' .agent-details')}).textContent")
    for word in ('Status', 'Host', 'Connection details', 'Model', 'Message', 'Hold delivery', 'Revoke'):
      self.assertIn(word, text)
    self.click(row + ' .agent-main')
    c.wait_for(f"!document.querySelector({J(row + ' .agent-details')})", timeout=5)

  def editors(self):
    c = self.c
    c.eval("openProjectTab(S.board.projects.find((p) => p.id === 1))")
    c.wait_for("!!document.querySelector('#projects .proj-detail .task')", timeout=10)
    c.eval("openTaskDialog(S.board.projects[0], S.board.projects[0].tasks.find((t) => t.id === 5))")
    c.wait_for("$('task-dialog').open && !pendingEditor && !$('tf-submit').disabled", timeout=10)
    self.shown('#task-dialog[open]', ['Edit task', 'Save task'])
    self.assertEqual(c.eval("[$('tf-title').value, $('tf-status').value, !!$('tf-status').closest('.lyra-select')]"),
                     ['Write QA checklist', 'open', True])
    self.close('#task-dialog[open]')
    c.eval('openProjectDialog(null)')
    c.wait_for("$('project-dialog').open && !pendingEditor", timeout=10)
    self.shown('#project-dialog[open]', ['New project'])
    self.close('#project-dialog[open]')

  PATHS = ('message_menu', 'message_details', 'attachment_menu', 'selection_menu', 'row_menu', 'unread_list', 'reference_choice',
           'task_menu', 'header_menu', 'agent_details', 'editors')

  def seed_reference(self):
    self.home.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': 'See #1 for the plan.', 'client_message_id': 'ref-478'})

  # --- tests -----------------------------------------------------------------------------------------------------

  def test_every_path_works_on_its_first_click(self):
    self.seed_reference()
    self.open()
    for path in self.PATHS:
      with self.subTest(path=path):
        if path != self.PATHS[0]:                              # a fresh page: nothing is loaded yet
          self.chat('Gem')                                     # (a task chat would load the project files by itself)
          self.load()
        self.assertEqual(self.asked(), set())
        getattr(self, path)()
    self.assertEqual(self.problems(), [])

  def every_path(self, width, height, theme):
    self.seed_reference()
    self.open(width, height, theme)
    self.assertEqual(self.asked(), set())
    for path in self.PATHS:
      with self.subTest(path=path):
        getattr(self, path)()
    self.assertEqual(self.problems(), [])

  def test_desktop_dark(self):
    self.every_path(1280, 800, 'dark')

  def test_phone_light(self):
    self.every_path(390, 844, 'light')

  def test_phone_dark(self):
    self.every_path(390, 844, 'dark')

  def test_a_menu_that_is_still_loading_follows_the_last_action(self):
    c = self.open()
    rows = "[...document.querySelectorAll('.conv-row[data-conv-id]')].map((r) => Number(r.dataset.convId))"

    def waiting():
      go.wait()
      self.assertTrue(c.eval("!window.LyraChatMenus && $('conv-menu').hidden"))

    # Escape, a click elsewhere, another chat
    for undo in (lambda: self.key('Escape', 27), lambda: self.click('#compose-body'), lambda: self.chat('Gem')):
      self.chat('Dario')
      go = self.hold('chat-menus.js')
      self.menu('.conv-row[data-conv-id] .conv-main')
      waiting()
      undo()
      go()
      c.wait_for('!!window.LyraChatMenus', timeout=5)
      c.eval('new Promise((r) => setTimeout(r, 120))')
      self.assertTrue(c.eval("$('conv-menu').hidden && !S.convMenu"))
      self.load()
    # two rows: the second one's menu opens, once
    ids = c.eval(rows)
    go = self.hold('chat-menus.js')
    self.menu(f'.conv-row[data-conv-id="{ids[0]}"] .conv-main')
    waiting()
    self.menu(f'.conv-row[data-conv-id="{ids[1]}"] .conv-main')
    waiting()
    go()
    self.shown('#conv-menu:not([hidden])')
    self.assertEqual(c.eval('S.convMenu.conv.id'), ids[1])
    self.assertEqual(self.problems(), [])

  def test_a_menu_opens_although_the_board_repaints_while_it_loads(self):
    # News replace the rows of the chat list and the header's buttons. That is nothing the person did, so the click counts.
    c = self.open()

    def cold(title, act, anchor, menu, width=1280, height=800):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 640})
      self.phone = width < 640
      self.chat('Dario')
      self.load()
      c.eval(f"window.__anchor = document.querySelector({J(anchor)}), true")
      go = self.hold('chat-menus.js')
      act()
      go.wait()
      self.home.agents['dario'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': title})
      self.home.checkin('dario', status={'model': title, 'busy': False})
      c.wait_for('!__anchor.isConnected', timeout=8)
      go()
      self.shown(menu)
      self.close(menu)

    row = '.conv-row[data-conv-id] .conv-main'
    with self.subTest(menu='chat row'):
      cold('News 1', lambda: self.menu(row), row, '#conv-menu:not([hidden])')
    with self.subTest(menu='unread list from a row'):
      cold('News 2', lambda: (c.eval(f'document.querySelector({J(row)}).focus()'), self.key('Tab', 9)), row, '#unread-menu:not([hidden])')
    with self.subTest(menu='header of a direct message'):
      more = '#conv-header .conv-overflow-btn'
      cold('News 3', lambda: self.click(more), more, '#conv-overflow-menu:not([hidden])', 360, 844)
    self.assertEqual(self.problems(), [])

  def test_a_stuck_file_does_not_hold_back_the_menus(self):
    c = self.open()
    go = self.hold('imgpop.js')
    self.chat('Dario')                                         # its picture asks for the image viewer
    go.wait()
    self.menu('#messages .msg[data-msg-id] .msg-body')
    self.shown('#msg-menu:not([hidden])', ['Details'])
    self.click('#msg-menu [data-act="details"]')
    c.wait_for("$('lifecycle-dialog').open", timeout=8)
    self.close('#lifecycle-dialog[open]')
    c.eval('openProjectDialog(null), true')
    c.wait_for("typeof openEditor === 'function'", timeout=8)
    self.assertFalse(c.eval('!!window.LyraImgPop'))
    go()

  def test_a_task_typed_as_a_command_keeps_its_title_while_the_editor_loads(self):
    c = self.open()
    go = self.hold('editor-shell.js')
    self.chat('Lecture notes v2')                              # a project's chat asks for the editor by itself
    go.wait()
    self.click('#compose-body')
    c.wait_for("!!document.getElementById('slash-list')", timeout=6)
    for ch in '/task Fix the budget table':
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ch, 'text': ch, 'unmodifiedText': ch})
      c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ch})
    c.wait_for("!$('slash-list').hidden", timeout=4)
    self.key('Enter', 13)
    c.wait_for("$('compose-body').value === ''", timeout=4)
    self.assertFalse(c.eval("$('task-dialog').open"))
    go()
    c.wait_for("$('task-dialog').open && !pendingEditor", timeout=10)
    self.assertEqual(c.eval("$('tf-title').value"), 'Fix the budget table')

  def test_a_file_that_does_not_load_says_so_and_the_next_click_works(self):
    c = self.open()
    self.chat('Dario')
    dario = f'#roster .agent[data-agent-id="{self.home.ids["dario"]}"] '
    cases = (('chat-menus.js', lambda: self.menu('#messages .msg[data-msg-id] .msg-body'), "!$('msg-menu').hidden"),
             ('message-details.js', lambda: c.eval('showDetails(S.msgs[0]), true'), "$('lifecycle-dialog').open"),
             ('editor-shell.js', lambda: c.eval('openProjectDialog(null), true'), "$('project-dialog').open"))
    for name, act, ready in cases:
      with self.subTest(file=name):
        go = self.hold(name, 503)
        act()
        go.wait()
        go()
        c.wait_for("!!document.querySelector('#toasts .toast.is-bad')", timeout=8)
        self.assertEqual(c.eval("document.querySelectorAll('#toasts .toast.is-bad').length"), 1)
        self.assertFalse(c.eval(ready))
        c.eval("clear($('toasts')), true")
        act()
        c.wait_for(ready, timeout=8)
        self.key('Escape', 27)
        c.wait_for(f'!({ready})', timeout=5)
    go = self.hold('agent-details.js', 503)
    self.click(dario + '.agent-main')
    c.wait_for(f"!!document.querySelector({J(dario + '.agent-wait .skel-panel')})", timeout=5)
    go.wait()
    go()
    c.wait_for(f"!!document.querySelector({J(dario + '.agent-wait .lazy-error button')})", timeout=8)
    c.eval('renderAgents()')                                   # a refresh of the board does not ask again by itself
    self.assertTrue(c.eval(f"!!document.querySelector({J(dario + '.agent-wait .lazy-error button')})"))
    self.click(dario + '.agent-wait .lazy-error button')
    c.wait_for(f"!!document.querySelector({J(dario + '.agent-details .kv')})", timeout=8)

  def test_nothing_starts_without_its_shared_file(self):
    c = self.open()
    go = self.hold('select.js', 503)
    c.eval('openProjectDialog(null), true')
    go.wait()
    c.wait_for(f"{ASKED}.includes('editor-shell.js')", timeout=5)  # it downloads side by side, but does not run yet
    self.assertEqual(c.eval('typeof openEditor'), 'undefined')
    go()
    c.wait_for("!!document.querySelector('#toasts .toast.is-bad')", timeout=8)
    self.assertEqual(c.eval("[typeof openEditor, LyraLazy.isLoaded('editor-shell'), $('project-dialog').open]"), ['undefined', False, False])
    c.eval('openProjectDialog(null), true')
    c.wait_for("$('project-dialog').open && LyraLazy.isLoaded('editor-shell')", timeout=8)

  def test_a_row_left_open_is_painted_at_once(self):
    c = self.open(save_data=False)
    row = f'#roster .agent[data-agent-id="{self.home.ids["dario"]}"] '
    self.click(row + '.agent-main')
    c.wait_for(f"!!document.querySelector({J(row + '.agent-details .kv')})", timeout=8)
    for _ in range(3):
      self.load()
      self.assertTrue(c.eval(f"!!document.querySelector({J(row + '.agent-details .kv')})"))
      self.assertTrue(c.eval(f"!!document.querySelector({J(row + '.agent-details .lyra-select, ' + row + '.agent-details .model-ctl')})"))
      self.assertEqual(c.eval('__placeholders'), 0)
    self.assertEqual(self.problems(), [])

  def test_idle_load_and_sign_out(self):
    c = self.open(save_data=False)
    c.wait_for(' && '.join(f"LyraLazy.isLoaded('{n}')" for n in ('chat-menus', 'message-details', 'agent-details', 'editor-shell')), timeout=10)
    self.assertEqual(self.asked(), set(LAZY))
    # after an editor was open its fields are empty again; before anything was loaded, signing out needs none of the files
    self.editors()
    c.eval('showLogin(false)')
    c.wait_for("!$('login').hidden", timeout=8)
    self.assertEqual(c.eval("[$('tf-title').value, $('tf-desc').value, $('pf-name').value, $('lifecycle-body').textContent]"), [''] * 4)
    c = self.open()
    c.eval('showLogin(false)')
    c.wait_for("!$('login').hidden", timeout=8)
    self.assertEqual(self.asked(), set())
    self.assertEqual(self.problems(), [])


if __name__ == '__main__':
  unittest.main()
