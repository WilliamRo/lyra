"""Chrome E2E tests for Task #460: "/" in an empty message box lists what the open chat can do.

1. Which commands each kind of chat offers, and who sees them.
2. Only a typed "/" opens the list: paths, links, pastes and undo stay text.
3. Enter, Tab, a click, a tap and Send run the highlighted command; Escape gives the text back.
4. What the commands do: /search and /task take text, /compact asks once and never twice.
5. A slow file, another chat and a composing keyboard.
6. Phones, both themes, and a joined organization's box, which has no commands.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
import test_task335_e2e as t335  # noqa: E402  (module import: its TestCase does not run twice)
from cdp import Chrome  # noqa: E402

J = json.dumps
STATIC = TESTS.parent / 'lyra_server' / 'static'
VK = {'Enter': 13, 'Tab': 9, 'Escape': 27, 'ArrowDown': 40, 'ArrowUp': 38, 'Backspace': 8}
CTRL, ALT = 2, 1

SPY = """
  window.__errs = [];
  window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
  window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
"""
# iOS keeps the page's size when its keyboard opens and shrinks only the visual viewport: window.__kb(height).
IOS = """(() => {
  const v = new EventTarget();
  let h = 0;
  for (const [k, get] of Object.entries({ width: () => innerWidth, height: () => h || innerHeight, scale: () => 1,
    offsetTop: () => 0, offsetLeft: () => 0, pageTop: () => scrollY, pageLeft: () => scrollX })) Object.defineProperty(v, k, { get });
  Object.defineProperty(window, 'visualViewport', { value: v, configurable: true });
  window.__kb = (height) => { h = height; v.dispatchEvent(new Event('resize')); return true; };
})();"""
# The commands file arrives only when window.__go() is called; every other file loads as usual.
HOLD = """document.addEventListener('DOMContentLoaded', () => { const real = LyraLazy.load; let go; const gate = new Promise((r) => { go = r; });
  window.__go = () => { go(); return true; };
  LyraLazy.load = (n, ...a) => n === 'quick-refs' ? gate.then(() => real(n, ...a)) : real(n, ...a); });"""
LIST = """(() => { const p = document.getElementById('slash-list');
  return !p || p.hidden ? null : [...p.children].map((x) => x.dataset.cmd + (x.getAttribute('aria-selected') === 'true' ? '*' : '')); })()"""
DIALOG = "document.querySelector('dialog.alert-dialog[open]')"
FACE = """(() => {
  const p = document.getElementById('slash-list'), r = (e) => { const b = e.getBoundingClientRect(); return { l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height }; };
  const rgb = (s) => s.match(/[\\d.]+/g).map(Number), lum = (c) => c.slice(0, 3).map((v) => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4)
    .reduce((s, v, i) => s + v * [.2126, .7152, .0722][i], 0);
  const flat = (e) => { const chain = []; for (let n = e; n; n = n.parentElement) chain.unshift(rgb(getComputedStyle(n).backgroundColor));
    return chain.reduce((u, c) => { const a = c[3] ?? 1; return u.map((v, i) => c[i] * a + v * (1 - a)); }, [255, 255, 255]); };
  const ratio = (e) => { const a = lum(rgb(getComputedStyle(e).color)), b = lum(flat(e)); return (Math.max(a, b) + .05) / (Math.min(a, b) + .05); };
  const clear = [...p.children].every((e) => { const b = e.getBoundingClientRect(), y = b.top + b.height / 2;
    return [b.left + 4, b.left + b.width / 2, b.right - 4].every((x) => e.contains(document.elementFromPoint(x, y))); });
  return { box: r(p), rows: [...p.children].map((e) => r(e).h), clear, scrolls: p.scrollHeight > p.clientHeight + 1,
    cut: [...p.querySelectorAll('.slash-name, .slash-note, .slash-text')].filter((e) => e.getClientRects().length && e.scrollWidth > e.clientWidth + 1).map((e) => e.textContent),
    ratio: Math.min(...[...p.querySelectorAll('.slash-name, .slash-text, .slash-note')].filter((e) => e.getClientRects().length).map(ratio)),
    ta: r(document.getElementById('compose-body')), head: r(document.getElementById('conv-header')).b, vw: innerWidth,
    side: document.documentElement.scrollWidth - innerWidth };
})()"""


class Task460StaticTests(unittest.TestCase):
  def test_the_commands_are_never_part_of_the_first_load(self):
    self.assertNotIn('quick-refs', (STATIC / 'index.html').read_text(encoding='utf-8'))
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertNotIn('quick-refs', lazy[lazy.index('IDLE_PREFETCH ='):].split(']', 1)[0])
    self.assertNotIn('slash-', (STATIC / 'app.css').read_text(encoding='utf-8'))

  def test_three_at_most_and_one_letter_is_enough(self):
    names = re.findall(r"\{ name: '([a-z]+)', icon:", (STATIC / 'quick-refs.js').read_text(encoding='utf-8'))
    self.assertEqual(names, ['search', 'widgets', 'task', 'compact'])
    self.assertEqual(len({n[0] for n in names}), len(names))


class Helpers:
  click = board_click = board.WiredBoardTests.board_click
  board_point = staticmethod(board.WiredBoardTests.board_point)

  def tap(self, c, sel):
    c.tap(*self.board_point(c, sel))

  @staticmethod
  def press(c, name, modifiers=0, code=None):
    k = {'key': name, 'code': name, 'windowsVirtualKeyCode': code or VK[name], 'modifiers': modifiers}
    c.send('Input.dispatchKeyEvent', dict(k, type='rawKeyDown' if name != 'Enter' or modifiers else 'keyDown',
                                          **({'text': '\r'} if name == 'Enter' and not modifiers else {})))
    c.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))

  @staticmethod
  def typed(c, text):
    for ch in text:
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ch, 'text': ch, 'unmodifiedText': ch, 'windowsVirtualKeyCode': ord(ch.upper()) if ch.isalnum() else 0})
      c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ch})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task460E2E(Helpers, unittest.TestCase):
  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.checkin()
    self.convs = home.owner.call('GET', '/api/v1/conversations')['conversations']
    self.task = home.task_conv
    self.proj = home.project_conv
    self.dm = self.dm_with('dario')
    for cid in (self.proj, self.task):
      home.agents['gem'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'The budget is ready for a last look.'})

  # --- helpers ---------------------------------------------------------------------------------------------------

  def checkin(self, compact=None, **extra):
    """Dario's session offers compaction and is 72% full. extra: a compaction acknowledgement."""
    live = self.home.live['dario']
    self.home.checkin('dario', metrics=live['metrics'], images=True, compact=True, status=dict(live['status'], context_pct=72))
    if compact:
      self.home.agents['dario'].call('POST', '/api/v1/me/compact/ack', dict(compact, **extra))

  def dm_with(self, handle):
    return next(cv['id'] for cv in self.convs if cv['kind'] == 'owner_agent' and any(m['handle'] == handle for m in cv['members']))

  def page(self, width=1440, height=900, theme='light', touch=False, script='', conv=None, who=None, focus=True):
    c = Chrome().open_page(width, height, mobile=touch)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY + script})
    c.grant(self.home.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    name, _, value = (who or self.home.owner).cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, conv or self.dm, focus and not script.count('__go'))
    return c

  def open(self, c, conv, ready=True):
    c.eval(f"setTab('chats'); openConv({conv}, {{ user: true }}); true")
    c.wait_for(f'S.conv?.id === {conv} && S.msgsConvId === {conv}', timeout=12)
    c.wait_scroll_settled('#messages')
    if ready:
      self.empty(c)
      c.wait_for("!!document.getElementById('slash-list')", timeout=6)

  def empty(self, c):
    c.eval("""(() => { const t = document.getElementById('compose-body'); t.blur(); t.value = '';
      t.dispatchEvent(new Event('input', { bubbles: true })); t.focus(); return true; })()""")

  def rows(self, c, want, text=None):
    """The list shows exactly these commands (None: it is closed), and the box holds this text."""
    c.wait_for(f'JSON.stringify({LIST}) === {J(J(want, separators=(",", ":")))}', timeout=4, diagnose=lambda: c.eval(f'JSON.stringify({LIST})'))
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))')
    self.assertEqual(c.eval(LIST), want)
    if text is not None:
      self.assertEqual(self.text(c), text)

  @staticmethod
  def text(c):
    return c.eval("document.getElementById('compose-body').value")

  @staticmethod
  def focus(c):
    return c.eval("document.activeElement.id")

  def last(self, conv=None):
    return self.home.owner.call('GET', f'/api/v1/conversations/{conv or self.dm}/messages?limit=1')['messages'][-1]['body']

  def answer(self, c, yes, act, press=None):
    """act() asks before compacting, in Lyra's own dialog. A real press answers it."""
    act()
    c.wait_for(f'!!{DIALOG}', timeout=6)
    self.assertTrue(c.eval(f'{DIALOG}.innerText').startswith("Compact Dario's context?"))
    time.sleep(0.45)                                       # until then a press counts as the second half of a double-click
    (press or self.click)(c, f"dialog.alert-dialog[open] .sheet-actions button:{'last' if yes else 'first'}-child")
    c.wait_for(f'!{DIALOG}', timeout=5)

  def clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual([p for p in c.console_problems() if '/static/avatars/qa-' not in p], [])   # the fixture has no pictures

  # --- 1. what each chat offers ----------------------------------------------------------------------------------

  def test_each_chat_lists_only_what_works_there(self):
    c = self.page()
    task_name = c.eval(f"findProjectById({self.home.project_id}).name")
    for conv, want in ((self.dm, ['search*', 'widgets', 'compact']), (self.dm_with('kimi'), ['search*', 'widgets']),
                       (self.proj, ['search*', 'widgets', 'task']), (self.task, ['search*', 'widgets', 'task'])):
      with self.subTest(conv=conv):
        self.open(c, conv)
        self.typed(c, '/')
        self.rows(c, want, '/')
        if 'task' in want:
          self.assertEqual(c.eval("document.querySelector('[data-cmd=task] .slash-text').textContent"), f'New task in {task_name}')
        if 'compact' in want:
          self.assertEqual(c.eval("document.querySelector('[data-cmd=compact]').innerText.split('\\n')"),
                           ['/compact', "Compact Dario's context", '72% used'])
    # An agent on hold cannot compact now; one whose session no longer offers it cannot either.
    self.open(c, self.dm)
    for change in ("agentById(S.conv.peer?.id ?? recipientAgent().id).status = 'held'", "Object.assign(recipientAgent(), { status: 'admitted' }).presence.capabilities.compact = false"):
      c.eval(change + '; true')
      self.empty(c)
      self.typed(c, '/')
      self.rows(c, ['search*', 'widgets'])
    self.clean(c)

  def test_guests_people_and_read_only_chats(self):
    people = self.home.seed_guests()['people']
    alice, me = people['alice']
    c = self.page(who=alice, conv=self.task)
    for conv in (self.task, self.proj):
      with self.subTest(guest=conv):
        self.open(c, conv)
        self.typed(c, '/')
        self.rows(c, ['search*', 'widgets'], '/')
        self.typed(c, 'c')
        self.rows(c, None, '/c')
    self.clean(c)
    # A person: a chat that starts with the first message has nothing to search yet, one with messages does.
    c = self.page()
    c.eval(f"openWithHuman(personById({me['principal_id']})); true")
    c.wait_for("S.conv?.kind === 'human_dm' && S.conv.id == null && document.activeElement.id === 'compose-body'", timeout=8)
    self.typed(c, '/')
    self.rows(c, None, '/')
    self.empty(c)
    hdm = self.home.owner.call('POST', '/api/v1/messages', {'to': me['principal_id'], 'body': 'Hello Alice'})['message']['conversation_id']
    c.wait_for(f'!!convById({hdm})', timeout=8)
    self.open(c, hdm)
    self.typed(c, '/')
    self.rows(c, ['search*', 'widgets'], '/')
    # Two agents' chat is read-only: there is no box to type in.
    agents = next(cv['id'] for cv in self.home.owner.call('GET', '/api/v1/conversations')['conversations'] if cv['kind'] == 'agent_agent')
    self.open(c, agents, ready=False)
    self.assertTrue(c.eval("document.getElementById('composer').hidden || document.getElementById('compose-body').disabled || !document.getElementById('compose-body').getClientRects().length"))
    self.assertIsNone(c.eval(LIST))
    self.clean(c)

  # --- 2. only a typed "/" ---------------------------------------------------------------------------------------

  def test_paths_links_pastes_and_undo_stay_text(self):
    c = self.page(conv=self.proj)
    for text in ('/var/log/notes.txt', '//', '/nothing', '/s earch', 'and/or', 'see /search', 'https://example.org/', '/search/', '/widgets now', '/task,'):
      with self.subTest(text=text):
        self.empty(c)
        self.typed(c, text)
        self.rows(c, None, text)
    # Deleting the letter that ruled the commands out brings the list back; deleting the "/" does not.
    self.empty(c)
    self.typed(c, '/wx')
    self.rows(c, None)
    self.press(c, 'Backspace')
    self.rows(c, ['widgets*'], '/w')
    self.press(c, 'Backspace')
    self.rows(c, ['search*', 'widgets', 'task'], '/')      # another filter starts at its first command
    self.press(c, 'Backspace')
    self.rows(c, None, '')
    # A leading space is still an empty message, and phones like to capitalise a first word.
    self.typed(c, '  /Ta')
    self.rows(c, ['task*'])
    for text in ('/', '/search', '/task Buy milk'):
      with self.subTest(pasted=text):
        self.empty(c)
        c.eval(f'navigator.clipboard.writeText({J(text)})')
        c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'v', 'code': 'KeyV', 'windowsVirtualKeyCode': 86, 'modifiers': CTRL, 'commands': ['paste']})
        c.wait_for(f"document.getElementById('compose-body').value === {J(text)}", timeout=4)
        self.rows(c, None, text)
        if text != '/':
          self.typed(c, 'x')
          self.press(c, 'Backspace')                       # editing a pasted command does not turn it into one
          self.rows(c, None, text)
    # Undo and a restored draft are not typing either.
    self.empty(c)
    c.eval("""(() => { const t = document.getElementById('compose-body'); t.value = '/';
      t.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'historyUndo' })); return true; })()""")
    self.rows(c, None, '/')
    self.clean(c)

  # --- 3. running and closing ------------------------------------------------------------------------------------

  def test_every_way_to_run_the_highlighted_command(self):
    c = self.page(conv=self.proj)
    count = c.eval('S.msgs.length')
    box = "document.getElementById('compose-body')"

    def ran(how):
      c.wait_for("document.getElementById('task-dialog').open", timeout=5)
      self.assertEqual((self.text(c), c.eval(LIST)), ('', None), how)
      self.assertIn(c.eval(f'findProjectById({self.home.project_id}).name'), c.eval("document.getElementById('task-dialog').innerText"))
      self.press(c, 'Escape')
      c.wait_for("!document.getElementById('task-dialog').open", timeout=4)
      self.assertEqual(self.focus(c), 'compose-body', how)

    for how in ('Enter', 'Tab', 'click', 'Send', 'Ctrl+Enter', 'arrows'):
      with self.subTest(how=how):
        self.empty(c)
        self.typed(c, '/' if how == 'arrows' else '/t')
        self.rows(c, ['search*', 'widgets', 'task'] if how == 'arrows' else ['task*'])
        if how == 'click':                                 # a slow one: the box keeps the focus while the button is down
          x, y = self.board_point(c, '#slash-list [data-cmd="task"]')
          for kind in ('mousePressed', 'mouseReleased'):
            c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
            time.sleep(0.25 if kind == 'mousePressed' else 0)
        elif how == 'Send':
          self.click(c, '#compose-send')
        elif how == 'Ctrl+Enter':
          self.press(c, 'Enter', CTRL)
        elif how == 'arrows':
          self.press(c, 'ArrowUp')                         # up from the first goes to the last
          self.rows(c, ['search', 'widgets', 'task*'])
          self.press(c, 'ArrowDown')
          self.rows(c, ['search*', 'widgets', 'task'])
          self.press(c, 'ArrowDown')
          self.press(c, 'ArrowDown')
          self.rows(c, ['search', 'widgets', 'task*'])
          self.assertEqual(c.eval(f"[{box}.getAttribute('aria-controls'), {box}.getAttribute('aria-activedescendant'), "
                                  "document.querySelector('#slash-list [aria-selected=true]').id, document.getElementById('mention-status').textContent]"),
                           ['slash-list', 'slash-opt-2', 'slash-opt-2', c.eval("'3 commands, task, ' + document.querySelector('[data-cmd=task] .slash-text').textContent + ', selected'")])
          self.press(c, 'Enter')
        else:
          self.press(c, how)
        ran(how)
    self.assertEqual(c.eval(f"[{box}.getAttribute('aria-controls'), {box}.getAttribute('aria-activedescendant'), document.getElementById('mention-status').textContent]"),
                     [None, None, ''])
    self.assertEqual(c.eval('[S.msgs.length, S.optimistic.length]'), [count, 0], 'no command was posted')
    self.clean(c)

  def test_escape_gives_the_text_back_and_send_posts_it(self):
    c = self.page()
    self.typed(c, '/compact')
    self.rows(c, ['compact*'])
    self.press(c, 'Escape')
    self.rows(c, None, '/compact')
    self.assertEqual(self.focus(c), 'compose-body')
    self.press(c, 'Backspace')                             # the list does not come back for this text
    self.rows(c, None, '/compac')
    self.typed(c, 't')
    self.rows(c, None, '/compact')
    self.press(c, 'Enter', CTRL)
    c.wait_for("S.msgs.at(-1)?.body === '/compact' && document.getElementById('compose-body').value === ''", timeout=6)
    self.assertEqual(self.last(), '/compact')
    self.assertFalse(c.eval(f'!!{DIALOG}'))
    # Text that is no command is sent as usual, by the button too.
    self.typed(c, '/var/log/notes.txt')
    self.click(c, '#compose-send')
    c.wait_for("S.msgs.at(-1)?.body === '/var/log/notes.txt'", timeout=6)
    # A press outside, or leaving the box, closes the list and keeps the text.
    self.empty(c)
    self.typed(c, '/w')
    self.rows(c, ['widgets*'])
    self.click(c, '#messages')
    self.rows(c, None, '/w')
    self.empty(c)
    self.typed(c, '/w')
    self.rows(c, ['widgets*'])
    c.eval("document.getElementById('compose-body').blur(); true")
    self.rows(c, None, '/w')
    # Without the list, Escape leaves the box and Tab does what it did before.
    self.empty(c)
    self.press(c, 'Escape')
    self.assertNotEqual(self.focus(c), 'compose-body')
    self.clean(c)

  # --- 4. what they do -------------------------------------------------------------------------------------------

  def test_search_takes_text_and_gives_the_box_back(self):
    c = self.page(conv=self.proj)
    self.typed(c, '/search')
    self.rows(c, ['search*'])
    self.press(c, 'Enter')
    c.wait_for("S.ts.open && document.activeElement.id === 'ts-input'", timeout=4)
    self.press(c, 'Escape')
    c.wait_for("!S.ts.open && document.activeElement.id === 'compose-body'", timeout=4)
    self.typed(c, '/search budget')
    self.rows(c, ['search*'])
    self.assertEqual(c.eval("document.querySelector('#slash-list .slash-text').textContent"), 'Search this chat for “budget”')
    self.click(c, '#compose-send')
    c.wait_for("S.ts.open && document.getElementById('ts-input').value === 'budget' && document.activeElement.id === 'ts-input'", timeout=4)
    c.wait_for("document.getElementById('thread-search').innerText.startsWith('1 match')", timeout=6)
    self.press(c, 'Escape')                                # closes the matches, the next one the search
    self.press(c, 'Escape')
    c.wait_for("!S.ts.open && document.activeElement.id === 'compose-body'", timeout=4)
    self.press(c, 'Escape')
    # Opened the usual way, the search still hands the focus to its own button.
    self.click(c, '.conv-search-btn')
    c.wait_for("S.ts.open", timeout=4)
    c.eval("document.getElementById('ts-input').value = ''; document.getElementById('ts-input').dispatchEvent(new Event('input')); true")
    c.wait_for('!S.ts.shown || !S.ts.results.length', timeout=4)
    self.press(c, 'Escape')
    c.wait_for("!S.ts.open && document.activeElement.matches('.conv-search-btn')", timeout=4)
    # Nor does a search left open in one chat reach the box of the next.
    self.empty(c)
    self.typed(c, '/search')
    self.press(c, 'Enter')
    c.wait_for('S.ts.open', timeout=4)
    self.open(c, self.task, ready=False)
    c.wait_for('!S.ts.open', timeout=4)
    self.assertNotEqual(self.focus(c), 'compose-body')
    self.clean(c)

  def test_task_and_widgets(self):
    c = self.page(conv=self.task)
    mentions = "[S.mention.open, document.getElementById('mention-list').getClientRects().length]"
    self.typed(c, '/task Ask @ge')
    self.rows(c, ['task*'])
    time.sleep(0.2)
    self.assertEqual(c.eval(mentions), [False, 0], 'the text belongs to the command')
    self.typed(c, 'm about the header')
    self.rows(c, ['task*'])
    self.assertEqual(c.eval("document.querySelector('#slash-list .slash-text').textContent"), 'New task: Ask @gem about the header')
    self.press(c, 'Enter')
    c.wait_for("document.getElementById('task-dialog').open", timeout=5)
    self.assertEqual(c.eval("document.getElementById('tf-title').value"), 'Ask @gem about the header')
    self.press(c, 'Escape')
    c.wait_for("!document.getElementById('task-dialog').open", timeout=4)
    self.empty(c)
    self.typed(c, '/w')
    self.press(c, 'Enter')
    c.wait_for("!!document.querySelector('.lw-live-menu')", timeout=8)
    self.assertEqual(self.text(c), '')
    self.press(c, 'Escape')
    c.wait_for("!document.querySelector('.lw-live-menu') && document.activeElement.id === 'compose-body'", timeout=4)
    # An @mention works as before, also after a command.
    self.typed(c, '@ge')
    c.wait_for("S.mention.open && document.getElementById('mention-list').getClientRects().length > 0", timeout=4)
    self.assertIsNone(c.eval(LIST))
    self.press(c, 'Enter')
    self.assertEqual(self.text(c), '@gem ')
    self.clean(c)

  def test_compact_asks_once_and_never_twice(self):
    c = self.page()
    pid = self.home.ids['dario']
    status = f"(agentById({pid}).compact?.status || '')"

    def pick(key='Enter'):
      self.empty(c)
      self.typed(c, '/c')
      self.rows(c, ['compact*'])
      self.press(c, key)

    toasts = "document.getElementById('toasts').innerText"
    self.answer(c, False, pick)
    c.wait_for("document.activeElement.id === 'compose-body'", timeout=4)
    time.sleep(0.2)
    self.assertEqual((c.eval(status), c.eval(toasts).strip(), self.text(c)), ('', '', ''), 'Cancel changes nothing and says nothing')
    self.answer(c, True, pick)
    c.wait_for(f"/^(queued|pending_turn_end)$/.test({status}) && /Dario will compact after the current turn/.test({toasts})", timeout=5)
    # Waiting: the row says so, and choosing it asks nothing and requests nothing.
    rid = c.eval(f'agentById({pid}).compact.request_id')
    note = "document.querySelector('#slash-list .slash-note').textContent"
    self.empty(c)
    self.typed(c, '/c')
    self.rows(c, ['compact*'])
    self.assertEqual(c.eval(note), 'queued')
    self.press(c, 'Enter')
    c.wait_for(f"/A compaction is already queued for Dario/.test({toasts})", timeout=4)
    self.checkin({'request_id': rid, 'status': 'applying'}, before_pct=72)
    c.wait_for(f"{status} === 'applying'", timeout=6)
    self.empty(c)
    self.typed(c, '/c')
    self.rows(c, ['compact*'])
    self.assertEqual(c.eval(note), 'compacting')
    self.press(c, 'Enter')
    c.wait_for(f"/Dario is compacting now/.test({toasts})", timeout=4)
    self.assertEqual(c.eval(f'[!!{DIALOG}, agentById({pid}).compact.request_id]'), [False, rid])
    # Done: it can be asked again. A refusal is shown.
    self.checkin({'request_id': rid, 'status': 'applied'}, after_pct=9)
    c.wait_for(f"{status} === 'applied'", timeout=6)
    c.eval("""(() => { const real = window.fetch; window.fetch = (url, ...a) => !String(url).endsWith('/compact') ? real(url, ...a)
      : Promise.resolve(new Response(JSON.stringify({ error: 'busy', message: 'Not now' }), { status: 409, headers: { 'Content-Type': 'application/json' } }));
      return true; })()""")
    self.answer(c, True, pick)
    c.wait_for("document.querySelector('#toasts .is-bad')?.innerText.includes('Not now')", timeout=5, diagnose=lambda: c.eval(toasts))
    self.assertEqual(c.eval(f'agentById({pid}).compact.request_id'), rid)
    self.assertEqual(c.eval('window.__errs'), [])

  def test_the_next_message_can_be_typed_at_once(self):
    # Chrome gives the box its focus back when a dialog closes, but leaves the text cursor where the last press or word was.
    # No self.empty() before the typing here: it enters the box again, which is what the page has to do by itself.
    for width, touch in ((1440, False), (390, True)):
      with self.subTest(width=width):
        c = self.page(width, 844, touch=touch)
        press = self.tap if touch else self.click

        def run(text):
          self.empty(c)
          self.typed(c, text)
          self.rows(c, [text[1:].split()[0] + '*'])
          self.press(c, 'Enter')

        def goes_on(after):
          c.wait_for("!document.querySelector('dialog[open]') && document.activeElement.id === 'compose-body'", timeout=5)
          self.rows(c, None, '')                           # two frames later the dialog's close event has come, too
          self.typed(c, 'next')
          self.assertEqual(self.text(c), 'next', after)

        self.answer(c, False, lambda: run('/compact'), press)
        goes_on('/compact, Cancel pressed')
        if touch:
          self.answer(c, True, lambda: run('/compact'), press)
          goes_on('/compact, Compact pressed')
        self.open(c, self.task)
        run('/task Fix it')
        c.wait_for("document.getElementById('task-dialog').open && document.activeElement.id === 'tf-title'", timeout=5)
        self.typed(c, ' now')
        self.assertEqual(c.eval("document.getElementById('tf-title').value"), 'Fix it now')
        press(c, '#task-dialog .sheet-actions [data-close]')
        goes_on('/task, a word typed in the form, Cancel pressed')
        self.clean(c)
        c.close()

  # --- 5. a slow file, another chat, a composing keyboard --------------------------------------------------------

  def test_a_late_file_opens_the_list_only_for_someone_still_typing(self):
    late = lambda c: c.eval("__go()") and c.wait_for("!!document.getElementById('slash-list')", timeout=6)
    for width, touch in ((1440, False), (390, True)):
      with self.subTest(width=width):
        c = self.page(width, 844, touch=touch, script=HOLD)
        self.empty(c)
        self.typed(c, '/w')
        late(c)
        self.rows(c, ['widgets*'], '/w')
        c.close()
        c = self.page(width, 844, touch=touch, script=HOLD)
        self.empty(c)
        self.typed(c, '/w')
        self.press(c, 'Escape')                            # on a phone this leaves the focus in the box
        c.eval("document.getElementById('compose-body').focus(); true")
        late(c)
        self.rows(c, None, '/w')
        c.close()
    for leave in ("openThreadSearch()", "document.getElementById('compose-body').blur()", f"openConv({self.proj}, {{ user: true }})"):
      with self.subTest(leave=leave):
        c = self.page(script=HOLD)
        self.empty(c)
        self.typed(c, '/')
        c.eval(leave + '; true')
        if 'openConv' in leave:
          c.wait_for(f'S.msgsConvId === {self.proj}', timeout=8)
          c.eval("document.getElementById('compose-body').focus(); true")
        late(c)
        self.rows(c, None)
        self.clean(c)
        c.close()
    # Sent before the file came, a command is a message like any other: no list opens over it, or stays when it is gone.
    c = self.page(script=HOLD)
    c.eval("""(() => { const real = window.fetch, gate = new Promise((r) => { window.__post = () => (r(), true); });
      window.fetch = (url, o) => o?.method === 'POST' && String(url).endsWith('/messages') ? gate.then(() => real(url, o)) : real(url, o);
      return true; })()""")
    self.empty(c)
    self.typed(c, '/compact')
    self.press(c, 'Enter', CTRL)
    late(c)
    self.rows(c, None, '/compact')
    c.eval('__post()')
    c.wait_for("S.msgs.at(-1)?.body === '/compact' && document.getElementById('compose-body').value === ''", timeout=6)
    self.rows(c, None)
    c.close()
    # Not a character is lost while it loads, and a file that never comes changes nothing.
    c = self.page(script=HOLD)
    self.empty(c)
    self.typed(c, '/compact is a word')
    self.press(c, 'Enter', CTRL)
    c.wait_for("S.msgs.at(-1)?.body === '/compact is a word'", timeout=6)

  def test_the_list_leaves_with_its_chat(self):
    c = self.page()
    self.typed(c, '/c')
    self.rows(c, ['compact*'])
    # News in this chat does not close it.
    self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.dm}/messages', {'body': 'One more thing.'})
    c.wait_for("S.msgs.at(-1)?.body === 'One more thing.'", timeout=6)
    self.checkin()
    time.sleep(0.4)
    self.rows(c, ['compact*'], '/c')
    # A notice opens another chat without moving the focus out of the box.
    c.eval(f'openConv({self.proj}); true')
    c.wait_for(f'S.conv?.id === {self.proj} && S.msgsConvId === {self.proj}', timeout=8)
    self.rows(c, None)
    c.eval("document.getElementById('compose-body').focus(); true")
    self.press(c, 'Enter')
    time.sleep(0.3)
    self.assertFalse(c.eval(f'!!{DIALOG}'), 'nothing is left to run')
    # The draft waits in its own chat, as text.
    self.open(c, self.dm, ready=False)
    c.wait_for("document.getElementById('compose-body').value === '/c'", timeout=4)
    self.rows(c, None)
    # Alt+Down moves to another chat at once, with the list open or not.
    self.empty(c)
    self.typed(c, '/')
    self.rows(c, ['search*', 'widgets', 'compact'])
    self.press(c, 'ArrowDown', ALT)
    self.rows(c, None)
    self.clean(c)

  def test_composing_keyboards(self):
    c = self.page(390, 844, touch=True)
    ime = lambda text: c.send('Input.imeSetComposition', {'text': text, 'selectionStart': len(text), 'selectionEnd': len(text)})
    commit = lambda text: c.send('Input.insertText', {'text': text})

    def process(key='Process'):
      c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': key, 'code': 'Enter', 'windowsVirtualKeyCode': 229})
      c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': key, 'code': 'Enter', 'windowsVirtualKeyCode': 229})

    # Android composes every word: the list follows it, and Send runs what is highlighted.
    self.typed(c, '/')
    self.rows(c, ['search*', 'widgets', 'compact'])
    for i in range(1, 5):
      ime('comp'[:i])
    self.rows(c, ['compact*'], '/comp')
    process('Enter')                                       # a key the keyboard itself is using runs nothing
    self.rows(c, ['compact*'], '/comp')
    self.answer(c, False, lambda: self.tap(c, '#compose-send'))
    self.assertEqual(self.text(c), '')
    self.assertNotEqual(self.last(), '/comp')
    # A Chinese keyboard's 、 or ／ starts the list like "/", and its syllable marks do not end it.
    for mark in ('、', '／'):
      with self.subTest(mark=mark):
        self.empty(c)
        ime(mark)
        commit(mark)
        self.rows(c, ['search*', 'widgets', 'compact'], mark)
        ime("co'm")
        self.rows(c, ['compact*'])
        ime('co m p')
        self.rows(c, ['compact*'])
        ime('')
        self.rows(c, ['search*', 'widgets', 'compact'], mark)
        ime('你好')
        commit('你好')
        self.rows(c, None, mark + '你好')
    # The suggestion's trailing space keeps the command; text after it is the command's.
    self.empty(c)
    self.typed(c, '/')
    ime('search')
    commit('search ')
    self.rows(c, ['search*'], '/search ')
    ime('预算')
    self.rows(c, ['search*'])
    commit('预算')
    self.tap(c, '#compose-send')
    c.wait_for("S.ts.open && document.getElementById('ts-input').value === '预算'", timeout=4)
    # Safari sends the Enter that confirms a word with no composition open, but with key code 229.
    c = self.page()
    self.typed(c, '/w')
    self.rows(c, ['widgets*'])
    process('Enter')
    self.rows(c, ['widgets*'], '/w')
    self.clean(c)

  # --- 6. phones, themes, joined organizations -------------------------------------------------------------------

  def test_phones_with_a_keyboard(self):
    for width, height, left in ((390, 844, 508), (320, 568, 300), (844, 390, 190), (820, 1180, 800)):
      for theme in ('light', 'dark'):
        with self.subTest(size=(width, height), theme=theme):
          c = self.page(width, height, theme=theme, touch=True, script=IOS)
          hint = c.eval("(() => { const t = document.getElementById('compose-body'); return [t.placeholder, t.scrollHeight <= t.clientHeight + 1]; })()")
          self.assertEqual(hint, ['Message, / for commands', True])
          c.eval(f'__kb({left})')
          self.typed(c, '/')
          self.rows(c, ['search*', 'widgets', 'compact'])
          time.sleep(0.2)
          g = c.eval(FACE)
          self.assertTrue(all(h >= 44 for h in g['rows']), g)
          self.assertTrue(g['box']['l'] >= 0 and g['box']['r'] <= g['vw'] and g['side'] <= 0 and g['box']['t'] >= 0, g)
          self.assertTrue(g['box']['b'] <= g['ta']['t'] + 1 and g['ta']['b'] <= left, g)
          self.assertGreaterEqual(g['ratio'], 4.5, g)
          self.assertEqual(g['cut'], [], g)
          if left >= 300:
            self.assertTrue(g['box']['t'] >= g['head'] and g['clear'] and not g['scrolls'], g)
          self.tap(c, '#slash-list [data-cmd="search"]')
          c.wait_for("S.ts.open && document.getElementById('compose-body').value === ''", timeout=4)
          self.clean(c)
          c.close()
    # In a group the hint stays about @mentions, which already fills the box at 320 px.
    c = self.page(320, 568, touch=True, conv=self.proj)
    self.assertEqual(c.eval("document.getElementById('compose-body').placeholder"), 'Message the chat, @ to mention')
    self.typed(c, '/')
    self.rows(c, ['search*', 'widgets', 'task'])
    self.tap(c, '#messages')
    self.rows(c, None, '/')
    # A chat that starts with its first message has nothing to list yet, so its hint promises nothing.
    hint = "document.getElementById('compose-body').placeholder"
    c.eval(f"openWith(agentById({self.home.ids['iris']})); true")
    c.wait_for("S.conv?.kind === 'owner_agent' && S.conv.id == null", timeout=6)
    self.assertEqual(c.eval(hint), 'Write a message')
    self.empty(c)
    self.typed(c, '/')
    self.rows(c, None, '/')
    self.empty(c)
    self.typed(c, 'Hello')
    self.tap(c, '#compose-send')
    c.wait_for(f"S.conv?.id != null && {hint} === 'Message, / for commands'", timeout=6)

  def test_desktop_in_both_themes(self):
    for theme in ('light', 'dark'):
      for conv, want in ((self.dm, ['search*', 'widgets', 'compact']), (self.proj, ['search*', 'widgets', 'task'])):
        with self.subTest(theme=theme, conv=conv):
          c = self.page(theme=theme, conv=conv)
          self.typed(c, '/')
          self.rows(c, want)
          g = c.eval(FACE)
          self.assertTrue(g['clear'] and not g['scrolls'] and g['cut'] == [], g)
          self.assertTrue(g['box']['b'] <= g['ta']['t'] + 1 and g['box']['t'] >= g['head'], g)
          self.assertGreaterEqual(g['ratio'], 4.5, g)
          self.assertTrue(all(h <= 40 for h in g['rows']), g)
          self.assertIn('Show commands', c.eval("[...document.querySelectorAll('dl dd')].map((e) => e.textContent).join('|')"))
          self.clean(c)
          c.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task460JoinedE2E(Helpers, t335.Task335E2E):
  """A joined organization's box (federation.js) has no commands in this version: "/" is text there."""
  for _name in [n for n in dir(t335.Task335E2E) if n.startswith('test_')]:
    locals()[_name] = None                                 # the fixture only, not its tests
  del _name

  def test_a_slash_is_text_in_a_joined_chat(self):
    o = self.orgs('sl460')
    partner, cid = o['partner'], o['partner']['e_proj']['conversation_id']
    partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Hello from the partner.'})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, o['home']['base'])
    self.open_thread(c, o['partner_org'], cid)
    box = '#ext-thread-view .ext-composer textarea'
    self.click(c, box)
    self.typed(c, '/search')
    time.sleep(0.3)
    self.assertIsNone(c.eval(LIST))
    self.press(c, 'Enter', CTRL)
    c.wait_for("[...document.querySelectorAll('#ext-thread-view .ext-msg-list .msg')].some((m) => m.textContent.includes('/search'))", timeout=8)
    self.clean_console(c)


if __name__ == '__main__':
  unittest.main()
