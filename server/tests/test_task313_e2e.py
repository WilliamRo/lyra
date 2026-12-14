"""Headless Chromium E2E tests for Task #313:
1. Render file:// Markdown links as compact filename chips reusing hash-chips.js + #hash-menu:
   - Desktop 1440x900 light/dark and mobile 390x844 layouts without horizontal overflow.
   - Hover tooltip (#lyra-tip), click inline expand/collapse persisted in `revealed` across re-renders,
     duplicate file links tracked independently.
   - Right-click, Shift+F10, and mobile touch context menu via #hash-menu with accurate File path labels,
     Copy path (clean decoded filesystem path without file://), and Show/Hide full path.
   - Hash chip, https:// link, and javascript: XSS regression parity.
2. Mandatory Guest privacy boundary:
   - Zero local host paths anywhere in Guest DOM, text, attributes, #hash-menu, or click/context actions.
   - Sign-out clears any expanded state cleanly before Guest sign-in.
"""

import json
import os
from pathlib import Path
import sys
import unittest

TESTS_DIR = Path(__file__).resolve().parent
SERVER_PKG_DIR = TESTS_DIR.parent
JS = TESTS_DIR / 'js'
for _p in (str(SERVER_PKG_DIR), str(TESTS_DIR), str(JS)):
  if _p not in sys.path:
    sys.path.insert(0, _p)

from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402
from qa_board import PASSWORD, QAProxy, SeededBoard  # noqa: E402
import test_board_e2e as tbe  # noqa: E402


def _theme(chrome, theme):
  chrome.send('Emulation.setEmulatedMedia', {'features': [
    {'name': 'prefers-color-scheme', 'value': theme},
    {'name': 'prefers-reduced-motion', 'value': 'reduce'},
  ]})
  chrome.wait_for(f"effectiveTheme() === '{theme}'", timeout=5)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task313FileChipsE2ETests(unittest.TestCase):
  board_point = staticmethod(tbe.WiredBoardTests.board_point)
  board_click = tbe.WiredBoardTests.board_click
  board_key = staticmethod(tbe.WiredBoardTests.board_key)
  board_signin = tbe.WiredBoardTests.board_signin
  open_chat = tbe.WiredBoardTests.open_chat

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    b = self.board = SeededBoard()
    self.addCleanup(b.close)
    b.seed()
    self.fixture = b.seed_guests()
    self.proxy = QAProxy(b, browser_auth=True)
    self.addCleanup(self.proxy.close)

  def _clean_console(self, chrome):
    errs = [e for e in chrome.console_problems() if not tbe.expected_login_401(e)]
    self.assertEqual(errs, [], errs)

  def test_owner_file_chips_light_dark_mobile_and_hash_regression(self):
    commit_hash = 'a1b2c3d4' * 5
    body = '\n\n'.join([
      'Check [app.js](file:///workspace/src/app.js#L10-L20) and [foo](file:///C:/dir/dev/My%20Docs/foo.py).',
      'Also [bad](file:///dir/bad%ZZ%20name.py) and [doc](file:///dir/%E6%96%87%E6%A1%A3.md#L3).',
      "More [outline.md](file:///docs/O'Brien/outline.md), [notes](file:///docs/Tuesday's%20notes.md), [outline.md](file:///docs/Report%20(Review%20(2))/outline.md).",
      'Repeat [app.js](file:///workspace/src/app.js#L10-L20).',
      f'Commit {commit_hash} and [docs](https://example.org/docs) and [x](javascript:alert(1)).',
    ])
    m = self.board.agents['kimi'].call('POST', '/api/v1/messages', {'to': 'owner', 'body': body})['message']
    row = f'#messages .msg[data-msg-id="{m["id"]}"]'

    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.grant(self.proxy.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    c.navigate(self.proxy.base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, 'owner', PASSWORD, guest=False)
    self.open_chat(c, 'Kimi', f'!!document.querySelector({json.dumps(row + " .md-file")})')
    c.eval(f'window.fRow = () => document.querySelector({json.dumps(row)}), true')

    # Verify collapsed labels, no 8ch ellipsis pseudo-content, https & XSS intact, light & dark parity.
    for theme in ('light', 'dark'):
      _theme(c, theme)
      texts = c.eval("[...fRow().querySelectorAll('.md-file')].map(b => b.textContent)")
      self.assertEqual(texts, [
        'app.js:L10-L20', 'foo.py', 'bad%ZZ name.py', '文档.md:L3',
        'outline.md', "Tuesday's notes.md", 'outline.md', 'app.js:L10-L20',
      ])
      after_content = c.eval("getComputedStyle(fRow().querySelector('.md-file'), '::after').content")
      self.assertEqual(after_content, 'none')
      self.assertEqual(c.eval("fRow().querySelectorAll('a.md-link').length"), 1)
      self.assertEqual(c.eval("fRow().querySelector('a.md-link').getAttribute('href')"), 'https://example.org/docs')
      self.assertIn('[x](javascript:alert(1))', c.eval("fRow().querySelector('.msg-body').textContent"))

    _theme(c, 'light')

    # Hover tooltip shows full decoded path + line range.
    first_sel = row + ' .md-file'
    px, py = c.eval(f"""(() => {{
      const el = document.querySelector({json.dumps(first_sel)});
      el.scrollIntoView({{block:'center', behavior:'instant'}});
      const r = el.getBoundingClientRect();
      return [r.left + r.width / 2, r.top + r.height / 2];
    }})()""")
    c.eval("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 1, 'y': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px, 'y': py})
    c.wait_for("!document.querySelector('#lyra-tip').hidden && document.querySelector('#lyra-tip').textContent.includes('/workspace/src/app.js:L10-L20')")
    self.assertTrue(c.eval("document.querySelector('#lyra-tip').classList.contains('hash-hint')"))

    # Single click toggles expand inline and leaves duplicate second file chip collapsed; persists across re-render.
    self.board_click(c, first_sel)
    c.wait_for(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded') === 'true'")
    self.assertEqual(c.eval("[...fRow().querySelectorAll('.md-file')].map(b => b.textContent)"), [
      '/workspace/src/app.js:L10-L20', 'foo.py', 'bad%ZZ name.py', '文档.md:L3',
      'outline.md', "Tuesday's notes.md", 'outline.md', 'app.js:L10-L20',
    ])
    c.eval('renderMessages(); true')
    c.wait_for(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded') === 'true'")
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(first_sel)}).textContent"), '/workspace/src/app.js:L10-L20')

    # Single click collapses back to short label.
    self.board_click(c, first_sel)
    c.wait_for(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded') === 'false'")
    self.assertEqual(c.eval(f"document.querySelector({json.dumps(first_sel)}).textContent"), 'app.js:L10-L20')

    # Right-click opens #hash-menu with File path labels & Copy path copies decoded filesystem path without file://.
    c.eval("window._copied = []; navigator.clipboard.writeText = async (t) => { window._copied.push(t); }; true")
    self.board_click(c, first_sel, button='right')
    c.wait_for("!document.getElementById('hash-menu').hidden")
    self.assertEqual(c.eval("document.querySelector('#hash-menu .hash-menu-header span').textContent"), 'File path')
    self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), '/workspace/src/app.js')
    self.assertEqual(c.eval("document.querySelector('#hash-menu [data-act=copy] .ctx-label').textContent"), 'Copy path')
    self.assertEqual(c.eval("document.querySelector('#hash-menu [data-act=reveal] .ctx-label').textContent"), 'Show full path')
    self.board_click(c, '#hash-menu [data-act=copy]')
    c.wait_for("document.getElementById('hash-menu').hidden && document.querySelector('#toasts').textContent.includes('Copied path')")
    self.assertEqual(c.eval('window._copied'), ['/workspace/src/app.js'])

    # Second chip (Windows path with %20) copies clean decoded path via right-click.
    c.eval("document.querySelector('#toasts').replaceChildren(); true")
    win_sel = f'{row} .md-file:nth-of-type(2)'
    self.board_click(c, win_sel, button='right')
    c.wait_for("!document.getElementById('hash-menu').hidden")
    self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), 'C:/dir/dev/My Docs/foo.py')
    self.board_click(c, '#hash-menu [data-act=copy]')
    c.wait_for("document.getElementById('hash-menu').hidden && document.querySelector('#toasts').textContent.includes('Copied path')")
    self.assertEqual(c.eval('window._copied'), ['/workspace/src/app.js', 'C:/dir/dev/My Docs/foo.py'])

    # Keyboard ContextMenu & Shift+F10 open #hash-menu; Escape restores focus; Show full path expands cleanly.
    c.eval(f"getSelection().removeAllRanges(); document.querySelector({json.dumps(first_sel)}).focus(); true")
    self.board_key(c, 'ContextMenu', 93)
    c.wait_for("!document.getElementById('hash-menu').hidden && document.activeElement.matches('#hash-menu [data-act=copy]')")
    self.board_key(c, 'Escape', 27)
    c.wait_for(f"document.getElementById('hash-menu').hidden && document.activeElement === document.querySelector({json.dumps(first_sel)})")
    self.board_key(c, 'F10', 121, modifiers=8)
    c.wait_for("!document.getElementById('hash-menu').hidden && document.activeElement.matches('#hash-menu [data-act=copy]')")
    self.board_click(c, '#hash-menu [data-act=reveal]')
    c.wait_for(f"document.getElementById('hash-menu').hidden && document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded') === 'true'")
    self.assertEqual(c.eval("document.activeElement.textContent"), '/workspace/src/app.js:L10-L20')

    # Apostrophe & nested-paren file chips: verify expand text + Copy path values.
    for idx, expected_path in (
      (1, "/docs/O'Brien/outline.md"),
      (2, "/docs/Tuesday's notes.md"),
      (3, '/docs/Report (Review (2))/outline.md'),
    ):
      sel = f'{row} .md-p:nth-child(3) .md-file:nth-of-type({idx})'
      self.board_click(c, sel)
      c.wait_for(f"document.querySelector({json.dumps(sel)}).getAttribute('aria-expanded') === 'true'")
      self.assertEqual(c.eval(f"document.querySelector({json.dumps(sel)}).textContent"), expected_path)
      c.eval("document.querySelector('#toasts').replaceChildren(); true")
      self.board_click(c, sel, button='right')
      c.wait_for("!document.getElementById('hash-menu').hidden")
      self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), expected_path)
      self.board_click(c, '#hash-menu [data-act=copy]')
      c.wait_for("document.getElementById('hash-menu').hidden && document.querySelector('#toasts').textContent.includes('Copied path')")
      self.assertEqual(c.eval('window._copied[window._copied.length - 1]'), expected_path)

    # Hash chip regression AFTER file menu usage: labels & copy restore properly.
    c.eval("document.querySelector('#toasts').replaceChildren(); true")
    hash_sel = f'{row} .md-hash:not(.md-file)'
    self.board_click(c, hash_sel, button='right')
    c.wait_for("!document.getElementById('hash-menu').hidden")
    self.assertEqual(c.eval("document.querySelector('#hash-menu .hash-menu-header span').textContent"), 'Hash (40 characters)')
    self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), commit_hash)
    self.assertEqual(c.eval("document.querySelector('#hash-menu [data-act=copy] .ctx-label').textContent"), 'Copy full hash')
    self.assertEqual(c.eval("document.querySelector('#hash-menu [data-act=reveal] .ctx-label').textContent"), 'Show full hash')
    self.board_click(c, '#hash-menu [data-act=copy]')
    c.wait_for("document.getElementById('hash-menu').hidden && document.querySelector('#toasts').textContent.includes('Copied full hash')")
    self.assertEqual(c.eval('window._copied[window._copied.length - 1]'), commit_hash)
    # Owner sign-out clears #hash-menu header/code and resets revealed chips cleanly.
    self.board_click(c, hash_sel, button='right')
    c.wait_for("!document.getElementById('hash-menu').hidden")
    c.eval("document.getElementById('logout').click(); true")
    c.wait_for("!document.querySelector('#login').hidden")
    self.assertTrue(c.eval("document.getElementById('hash-menu').hidden"))
    self.assertEqual(c.eval("document.querySelector('#hash-menu .hash-menu-header span').textContent"), '')
    self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), '')
    self._clean_console(c)

    # Mobile 390x844 touch viewport: no overflow (collapsed & expanded) and touch long-press opens File path menu.
    cm = Chrome().open_page(390, 844, mobile=True, dpr=2)
    self.addCleanup(cm.close)
    cm.navigate(self.proxy.base + '/')
    cm.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(cm, 'owner', PASSWORD, guest=False)
    self.open_chat(cm, 'Kimi', f'!!document.querySelector({json.dumps(row + " .md-file")})')
    _theme(cm, 'dark')
    # Because previous owner browser signed out, local revealed state on this fresh session starts collapsed.
    self.assertEqual(cm.eval(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded')"), 'false')
    self.board_click(cm, first_sel)
    cm.wait_for(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded') === 'true'")
    overflow = cm.eval("document.documentElement.scrollWidth > document.documentElement.clientWidth")
    self.assertFalse(overflow)
    tx, ty = self.board_point(cm, first_sel)
    cm.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': tx, 'y': ty}]})
    try:
      cm.wait_for("!document.getElementById('hash-menu').hidden", timeout=3)
    finally:
      cm.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    self.assertEqual(cm.eval("document.querySelector('#hash-menu .hash-menu-header span').textContent"), 'File path')
    self.assertEqual(cm.eval("document.querySelector('#hash-menu [data-act=copy] .ctx-label').textContent"), 'Copy path')
    self.assertEqual(cm.eval("document.querySelector('#hash-menu [data-act=reveal] .ctx-label').textContent"), 'Hide full path')
    # Releasing long-press must not accidentally toggle the chip shut.
    self.assertEqual(cm.eval(f"document.querySelector({json.dumps(first_sel)}).getAttribute('aria-expanded')"), 'true')
    self._clean_console(cm)

  def test_guest_privacy_boundary_zero_path_leakage(self):
    endpoint = f'/api/v1/conversations/{self.board.task_conv}/messages'
    body = '\n\n'.join([
      'Check [app.js](file:///workspace/private-host/secret-repo/app.js#L10-L20).',
      'And [/opt/private-host/secret-repo/win.py](file:///C:/dir/private-host/secret/win.py).',
      'And [unc](file://internal-srv/private-share/report.md).',
      "And [outline.md](file:///docs/O'Brien/outline.md), [notes](file:///docs/Tuesday's%20notes.md), [outline.md](file:///docs/Report%20(Review%20(2))/outline.md).",
      '## [head](file:///var/private-path/head.py)',
    ])
    m = self.board.agents['gem'].call('POST', endpoint, {'body': body})['message']
    row = f'#messages .msg[data-msg-id="{m["id"]}"]'

    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)
    c.navigate(self.proxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, 'alice', PASSWORD, guest=True)
    c.eval(f"openConv({self.board.task_conv}, {{ user: true }})")
    c.wait_for(f'!!document.querySelector({json.dumps(row + " .md-file")})', timeout=8)

    # All 4 file links render as non-interactive <span class="md-code md-file"> with filename only.
    info = c.eval(f"""(() => {{
      const r = document.querySelector({json.dumps(row)});
      const chips = [...r.querySelectorAll('.md-file')];
      const msgHtml = document.getElementById('messages').innerHTML;
      const attrs = [];
      for (const el of r.querySelectorAll('*')) {{
        for (const a of el.attributes) attrs.push(a.name + '=' + a.value);
      }}
      return {{
        tags: chips.map(n => n.tagName),
        texts: chips.map(n => n.textContent),
        buttons: chips.filter(n => n.tagName === 'BUTTON').length,
        hasTipOrKey: chips.some(n => n.hasAttribute('data-tip') || n.hasAttribute('data-hash-key') || n.hasAttribute('aria-label')),
        html: msgHtml,
        text: document.getElementById('messages').textContent,
        attrs: attrs.join('\\n'),
      }};
    }})()""")

    self.assertEqual(info['tags'], ['SPAN', 'SPAN', 'SPAN', 'SPAN', 'SPAN', 'SPAN', 'SPAN'])
    self.assertEqual(info['texts'], [
      'app.js:L10-L20', 'win.py', 'report.md',
      'outline.md', "Tuesday's notes.md", 'outline.md', 'head.py',
    ])
    self.assertEqual(info['buttons'], 0)
    self.assertFalse(info['hasTipOrKey'])

    for secret in ('workspace', 'private-host', 'secret-repo', 'internal-srv', 'private-share', 'private-path', '/docs/', "O'Brien", 'Report', 'Review', 'C:', 'file://'):
      self.assertNotIn(secret, info['html'])
      self.assertNotIn(secret, info['text'])
      self.assertNotIn(secret, info['attrs'])

    # Clicking or dispatching contextmenu / Shift+F10 on guest file chips never opens #hash-menu.
    c.eval(f"""(() => {{
      const chip = document.querySelector({json.dumps(row + ' .md-file')});
      chip.click();
      chip.dispatchEvent(new MouseEvent('contextmenu', {{bubbles: true, cancelable: true, clientX: 50, clientY: 50}}));
      chip.dispatchEvent(new KeyboardEvent('keydown', {{key: 'F10', shiftKey: true, bubbles: true, cancelable: true}}));
      return true;
    }})()""")
    self.assertTrue(c.eval("document.getElementById('hash-menu').hidden"))
    self.assertEqual(c.eval("document.querySelector('#hash-menu code').textContent"), '')
    self._clean_console(c)


if __name__ == '__main__':
  unittest.main()
