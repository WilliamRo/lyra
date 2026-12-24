"""Headless Chromium E2E tests for Task #428:
1. Atrium folder popover: focus never starts or lands on Folder options ([data-at-fopts]) when a folder opens, when a
   hovered app gets or loses a digit shortcut, or when a live update repaints the popover. Escape from the options
   menu still returns to the button the user pressed.
2. Sign-in: native Tab and Shift+Tab move through the Owner and Guest forms, while Tab on the signed-in board still
   opens the unread list or cycles the composer mode and never moves focus.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for _p in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

HOTKEYS = 'JSON.parse(localStorage.getItem("lyra.atrium.hotkeys.v1") || "{}")'
FOPTS = '.atrium-pop [data-at-fopts]'
FOCUS = """(() => {
  const a = document.activeElement, pop = document.querySelector('.atrium-pop.is-folder'), cs = a && getComputedStyle(a);
  return { pop: !!pop && a === pop, fopts: !!a?.matches('[data-at-fopts]'), inHead: !!a?.closest('.atrium-pop-head'),
    mid: a?.getAttribute('data-at-mid') || null, tag: a?.tagName, outline: cs ? cs.outlineStyle : null,
    foptsRing: !!document.querySelector('.atrium-pop [data-at-fopts]:focus-visible') };
})()"""


# === Input helpers ===
def _press(c, key, code, vk, modifiers=0, text=None):
  down = {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
  if text:
    down['text'] = text
  c.send('Input.dispatchKeyEvent', down)
  c.send('Input.dispatchKeyEvent', dict({k: v for k, v in down.items() if k != 'text'}, type='keyUp'))


def _tab(c, shift=False):
  _press(c, 'Tab', 'Tab', 9, modifiers=8 if shift else 0)


def _enter(c):
  _press(c, 'Enter', 'Enter', 13, text='\r')


def _digit(c, d):
  _press(c, str(d), f'Digit{d}', 48 + d, text=str(d))


def _center(c, selector):
  pt = c.eval(f"""(() => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null;
    const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()""")
  assert pt is not None, f'element not found: {selector}'
  return pt


def _hover(c, selector):
  x, y = _center(c, selector)
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  return x, y


def _click(c, selector):
  x, y = _hover(c, selector)
  for kind in ('mousePressed', 'mouseReleased'):
    c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task428FocusE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()

  def _page(self, width=1440, height=900, theme='light', signed_in=True, path='/'):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__errs.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    if signed_in:
      name, _, val = self.home.owner.cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + path)
    return c

  def _ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': cur['rev'], 'ops': ops})

  def _seed_folder(self):
    mids = []
    for title in ('Alpha App', 'Folder One', 'Folder Two'):
      mids.append(self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.home.task_conv}/widgets', {
        'html': f'<!doctype html><html><body><p>{title}</p></body></html>', 'mode': 'live', 'title': title,
        'summary': title, 'height_hint': 140, 'public': {}})['message']['id'])
    self._ops([
      {'op': 'pin', 'widget_message_id': mids[0], 'label': 'Alpha App'},
      {'op': 'folder_create', 'name': 'Tools', 'temp_id': 'f1'},
      {'op': 'pin', 'widget_message_id': mids[1], 'label': 'Folder One', 'folder_id': 'f1'},
      {'op': 'pin', 'widget_message_id': mids[2], 'label': 'Folder Two', 'folder_id': 'f1'},
    ])
    return mids

  def _wait_key(self, c, digit, mid):
    want = f'{HOTKEYS}["{digit}"]?.mid === {mid}' if mid else f'!{HOTKEYS}["{digit}"]'
    c.wait_for(want, timeout=4)

  def _assert_on_popover(self, c, msg):
    f = c.eval(FOCUS)
    self.assertTrue(f['pop'], f'{msg}: {f}')
    self.assertFalse(f['fopts'] or f['foptsRing'], f'{msg}: {f}')
    self.assertEqual(f['outline'], 'none', f'{msg}: the popover shows no ring {f}')

  # === 1. Atrium folder popover ===
  def test_folder_shortcuts_never_leave_folder_options_focused(self):
    alpha, one, two = self._seed_folder()
    folder = '#atrium-bar [data-at-folder]'
    app = f'.atrium-pop.is-folder [data-at-mid="{one}"]'
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self._page(theme=theme)
        c.wait_for(f'!!S.board && !!document.querySelector({json.dumps(folder)})', timeout=12)
        # 1. Pointer open rests on the popover. Bind, re-press the same digit, then clear.
        _click(c, folder)
        c.wait_for(f'!!document.querySelector({json.dumps(app)})', timeout=4)
        self._assert_on_popover(c, 'open')
        _hover(c, app)
        _digit(c, 3)
        self._wait_key(c, 3, one)
        self._assert_on_popover(c, 'bind')
        _digit(c, 3)
        self._assert_on_popover(c, 'same digit again')
        _enter(c)
        _press(c, ' ', 'Space', 32, text=' ')
        time.sleep(0.15)
        self.assertEqual(c.eval('document.querySelectorAll(".atrium-pop").length'), 1, 'Enter or Space must not open Folder options')
        # 2. A live update repaints the popover without moving focus to a header button.
        rev = self._ops([{'op': 'folder_create', 'name': f'Later {theme}'}])['rev']
        c.wait_for(f'atriumUI.getState().rev >= {rev}', timeout=8)
        time.sleep(0.15)
        self._assert_on_popover(c, 'live repaint')
        _hover(c, app)
        _digit(c, 0)
        self._wait_key(c, 3, None)
        self._assert_on_popover(c, 'clear')
        # 3. The user's own trip to Folder options still returns there; the next shortcut moves off it.
        for digit, mid in ((4, one), (4, one), (0, None)):     # set, unchanged, cleared
          _click(c, FOPTS)
          c.wait_for('!!document.querySelector(".atrium-pop.is-menu")', timeout=4)
          _press(c, 'Escape', 'Escape', 27)
          c.wait_for('!document.querySelector(".atrium-pop.is-menu")', timeout=4)
          self.assertTrue(c.eval(FOCUS)['fopts'], 'Escape returns to Folder options')
          _hover(c, app)
          _digit(c, digit)
          self._wait_key(c, 4, mid)
          self._assert_on_popover(c, f'digit {digit} after Folder options')
        # 4. From the popover, arrows still reach the apps, and Escape closes back to the folder.
        _press(c, 'ArrowDown', 'ArrowDown', 40)
        self.assertEqual(c.eval(FOCUS)['mid'], str(one))
        _press(c, 'Escape', 'Escape', 27)
        c.wait_for('!document.querySelector(".atrium-pop")', timeout=4)
        self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(folder)})'))
        # 5. A keyboard open starts on the first app.
        _enter(c)
        c.wait_for(f'!!document.querySelector({json.dumps(app)})', timeout=4)
        self.assertEqual(c.eval(FOCUS)['mid'], str(one))
        self.assertFalse(c.eval(FOCUS)['fopts'])
        self.assertEqual(c.eval('window.__errs'), [])

  def test_drawer_folder_and_more_popover_headers(self):
    alpha, one, two = self._seed_folder()
    # 1. Compact drawer: entering a folder lands on its first app.
    c = self._page(width=390, height=844)
    more = '#atrium-bar [data-at-overflow="1"]'
    c.wait_for(f'!!S.board && !!document.querySelector({json.dumps(more)})', timeout=12)
    c.eval(f'document.querySelector({json.dumps(more)}).click()')
    c.wait_for('!!document.querySelector(".atrium-pop.is-overflow [data-at-folder]")', timeout=4)
    c.eval('document.querySelector(".atrium-pop.is-overflow [data-at-folder]").click()')
    c.wait_for(f'!!document.querySelector({json.dumps(FOPTS)})', timeout=4)
    self.assertEqual(c.eval(FOCUS)['mid'], str(one))
    # 2. Desktop More popover: a mouse open rests on the popover (no Arrange button since Task #457), and so does a shortcut.
    d = self._page(width=970, height=768)                       # room for one tile, so both are in More
    d.wait_for(f'!!S.board && !!document.querySelector({json.dumps(more)})', timeout=12)
    _click(d, more)
    d.wait_for('!!document.querySelector(".atrium-pop.is-overflow .atrium-grid-cell[data-at-mid]")', timeout=4)
    self.assertTrue(d.eval('document.activeElement.matches(".atrium-pop.is-overflow")'))
    _hover(d, '.atrium-pop.is-overflow .atrium-grid-cell[data-at-mid]')
    _digit(d, 6)
    d.wait_for(f'!!{HOTKEYS}["6"]', timeout=4)
    self.assertFalse(d.eval(FOCUS)['inHead'])
    self.assertTrue(d.eval('document.activeElement.matches(".atrium-pop.is-overflow")'))
    self.assertEqual(c.eval('window.__errs') + d.eval('window.__errs'), [])

  # === 2. Sign-in and signed-in Tab ===
  def _active(self, c):
    return c.eval('document.activeElement?.id || document.activeElement?.tagName')

  def _walk(self, c, ids):
    c.eval(f'document.getElementById({json.dumps(ids[0])}).focus()')
    for want in ids[1:]:
      _tab(c)
      self.assertEqual(self._active(c), want, f'Tab through {ids}')
    for want in reversed(ids[:-1]):
      _tab(c, shift=True)
      self.assertEqual(self._active(c), want, f'Shift+Tab back through {ids}')

  def test_login_tab_order_then_board_tab_unchanged(self):
    for width, height, theme in ((1440, 900, 'light'), (390, 844, 'dark')):
      with self.subTest(width=width):
        c = self._page(width, height, theme, signed_in=False)
        c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
        # 1. Owner form, then Guest sign-in, invite and reset.
        self._walk(c, ['login-user', 'login-pass', 'login-remember', 'login-submit'])
        c.eval("document.querySelector('[data-login-role=guest]').click()")
        self._walk(c, ['login-user', 'login-pass', 'login-remember', 'login-submit'])
        for state in ('invite', 'reset'):
          c.eval(f"document.querySelector('#login-links [data-login-state={state}]').click()")
          c.wait_for("!document.getElementById('login-code').disabled", timeout=4)
          order = c.eval("""['login-code', 'login-user', 'login-pass', 'login-remember', 'login-submit']
            .filter((id) => { const e = document.getElementById(id); return !e.disabled && e.getClientRects().length; })""")
          self.assertEqual(order[0], 'login-code')
          self.assertIn('login-pass', order)
          if state == 'invite':
            self.assertEqual(order[1:3], ['login-user', 'login-pass'])
          self._walk(c, order)
          c.eval("document.querySelector('#login-links [data-login-state=login]').click()")
        # 2. Type a username, Tab, type the password and sign in.
        c.eval("document.querySelector('[data-login-role=owner]').click(); document.getElementById('login-user').value = ''; "
               "document.getElementById('login-user').focus()")
        c.send('Input.insertText', {'text': 'owner'})
        _tab(c)
        self.assertEqual(self._active(c), 'login-pass')
        c.send('Input.insertText', {'text': board.PASSWORD})
        _enter(c)
        c.wait_for("document.querySelector('#login').hidden && !document.querySelector('#main').hidden && !!S.board"
                   " && !!document.querySelector('#conv-list .conv-row')", timeout=15)
        # 3. Signed in: idle Tab opens the unread list; in the composer it never leaves the box.
        c.eval('document.activeElement?.blur()')
        _tab(c)
        c.wait_for("!document.getElementById('unread-menu').hidden", timeout=4)
        _press(c, 'Escape', 'Escape', 27)
        c.wait_for("document.getElementById('unread-menu').hidden", timeout=4)
        cid = c.eval("S.convs.find((x) => x.kind === 'owner_agent' && !x.read_only && x.members.some((m) => m.handle === 'claude')).id")
        c.eval(f'openConv({cid})')
        c.wait_for(f"S.conv?.id === {cid} && !document.getElementById('composer').hidden", timeout=8)
        c.eval("document.getElementById('compose-body').focus()")
        before = c.eval('({ mode: composeMode(), can: canTabSwitchMode() })')
        for shift in (False, True):
          _tab(c, shift=shift)
          self.assertEqual(self._active(c), 'compose-body')
          if before['can'] and not shift:
            self.assertNotEqual(c.eval('composeMode()'), before['mode'], 'Tab cycles the composer mode')
        self.assertEqual(c.eval('composeMode()'), before['mode'], 'Shift+Tab cycles back')
        if width == 1440:
          self.assertTrue(before['can'], 'the desktop fixture must exercise the mode cycle')
        self.assertEqual(c.eval('window.__errs'), [])


if __name__ == '__main__':
  unittest.main()
