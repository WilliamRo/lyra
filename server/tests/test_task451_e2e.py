"""Chrome E2E tests for Task #451: React sits beside Reply and opens one emoji picker; nothing floats over a message.

1. The footer button, the picker beside it, two clicks to any emoji, and where the picker may be on the screen.
2. The keyboard belongs to the open picker: no board shortcut hears it, Escape always closes it.
3. The picker leaves with its chat, and a slow or failed load says so instead of acting later.
4. The message menu: a quick row, More, Star; on touch also Copy text, opened from the sender's name.
5. Fingers: a bottom sheet on phones (upright, on their side, with a keyboard), 44 px targets, and a tap outside that
   reaches nothing underneath.
6. Recent emoji belong to an account. Joined organizations' chats work the same way.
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
THUMBS, HEART, PARTY, ROCKET = '👍', '❤️', '🎉', '🚀'
PICKER = '.rx-picker'
OPEN = "!!document.querySelector('.rx-picker:popover-open')"
SHUT = "!document.querySelector('.rx-picker, .rp-scrim')"
MENU = "!document.getElementById('msg-menu').hidden"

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
# The picker's file arrives only when window.__go() is called; every other file loads as usual.
HOLD = """(() => { const real = LyraLazy.load; window.__go = null;
  LyraLazy.load = (n, ...a) => n === 'reaction-picker' ? new Promise((r) => { window.__go = r; }).then(() => real(n, ...a)) : real(n, ...a); })()"""
# The picker's box, what surrounds it, and the sizes of what can be touched in it.
BOX = """(() => {
  const r = (e) => { const b = e.getBoundingClientRect(); return { l: b.left, t: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height }; };
  const p = document.querySelector('.rx-picker'), comp = document.querySelector('#composer');
  const min = (s) => { const all = [...p.querySelectorAll(s)].filter((x) => x.getClientRects().length).map(r);
    return all.length ? [Math.min(...all.map((x) => x.w)), Math.min(...all.map((x) => x.h))] : null; };
  return { box: r(p), sheet: p.classList.contains('is-sheet'), cells: min('.rp-cell'), tabs: min('.rp-tabs button'), search: r(p.querySelector('.rp-search')),
    font: parseFloat(getComputedStyle(p.querySelector('.rp-search')).fontSize), body: r(p.querySelector('.rp-body')),
    comp: comp && comp.getClientRects().length ? r(comp).b : innerHeight, vw: innerWidth, vh: innerHeight,
    side: document.documentElement.scrollWidth - innerWidth };
})()"""


class Task451StaticTests(unittest.TestCase):
  def test_the_old_action_bar_is_gone_from_every_file(self):
    for p in sorted(STATIC.glob('*.*')):
      if p.suffix in ('.js', '.css', '.html'):
        self.assertIsNone(re.search(r'msg-tools?\b|msg-more|rx-quick|is-tools|QUICK_EMOJI\b', p.read_text(encoding='utf-8')), p.name)

  def test_the_picker_is_never_part_of_the_first_load(self):
    self.assertNotIn('reaction-picker', (STATIC / 'index.html').read_text(encoding='utf-8'))
    lazy = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertNotIn('reaction-picker', lazy[lazy.index('IDLE_PREFETCH ='):].split(']', 1)[0])


class Helpers:
  click = board_click = board.WiredBoardTests.board_click
  board_point = staticmethod(board.WiredBoardTests.board_point)

  def tap(self, c, sel):
    c.tap(*self.board_point(c, sel))

  @staticmethod
  def key(c, name, vk=0, text=None, modifiers=0):
    k = {'key': name, 'code': name, 'windowsVirtualKeyCode': vk, 'modifiers': modifiers}
    c.send('Input.dispatchKeyEvent', dict(k, type='keyDown' if text else 'rawKeyDown', **({'text': text, 'unmodifiedText': text} if text else {})))
    c.send('Input.dispatchKeyEvent', dict(k, type='keyUp'))

  def typed(self, c, text):
    for ch in text:
      self.key(c, ch, ord(ch.upper()), text=ch)

  def cell(self, emoji, part='.rp-body'):
    return f'{PICKER} {part} [data-emoji="{emoji}"]'

  def hits(self, c):
    return c.eval(f"[...document.querySelectorAll('{PICKER} .rp-body .rp-cell')].map((b) => b.dataset.emoji)")


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task451E2E(Helpers, unittest.TestCase):
  board_signin = board.WiredBoardTests.board_signin
  board_signout = board.WiredBoardTests.board_signout

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.cid = home.task_conv
    self.away = next(cv['id'] for cv in home.owner.call('GET', '/api/v1/conversations')['conversations']
                     if cv['kind'] == 'owner_agent' and any(m['handle'] == 'dario' for m in cv['members']))

  # --- helpers ---------------------------------------------------------------------------------------------------

  def say(self, body, who='dario'):
    by = self.home.owner if who == 'owner' else self.home.agents[who]
    return by.call('POST', f'/api/v1/conversations/{self.cid}/messages', {'body': body})['message']['id']

  def given(self, mid):
    page = self.home.owner.call('GET', f'/api/v1/conversations/{self.cid}/messages?after={mid - 1}&limit=1')
    return [(r['emoji'], r['by_name']) for r in page['messages'][0]['reactions']]

  def wait_given(self, mid, want):
    deadline = time.monotonic() + 6
    while self.given(mid) != want and time.monotonic() < deadline:
      time.sleep(0.05)
    self.assertEqual(self.given(mid), want)

  @staticmethod
  def row(mid):
    return f'#messages .msg[data-msg-id="{mid}"]'

  def add(self, mid):
    return self.row(mid) + ' .msg-foot .rx-add'

  def page(self, width=1440, height=900, theme='light', touch=False, script='', conv=None):
    c = Chrome().open_page(width, height, mobile=touch)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY + script})
    c.grant(self.home.base, ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for("!!S.board && document.readyState === 'complete'", timeout=20)
    self.open(c, conv or self.cid)
    return c

  def open(self, c, conv):
    c.eval(f"setTab('chats'); openConv({conv}, {{ user: true }}); true")
    c.wait_for(f"S.conv?.id === {conv} && S.msgsConvId === {conv} && !!document.querySelector('#messages .msg[data-msg-id]')", timeout=12)
    c.wait_scroll_settled('#messages')

  def picker(self, c, mid, touch=False):
    (self.tap if touch else self.click)(c, self.add(mid))
    c.wait_for(OPEN, timeout=6)
    return c.eval(BOX)

  def menu(self, c, mid):
    self.click(c, self.row(mid) + ' .msg-body', button='right')
    c.wait_for(MENU, timeout=4)

  def at(self, c, sel):
    return c.eval(f"document.activeElement === document.querySelector({J(sel)})")

  def clean(self, c):
    self.assertEqual(c.eval('window.__errs'), [])
    self.assertEqual([p for p in c.console_problems() if '/static/avatars/qa-' not in p], [])   # the fixture has no pictures

  # --- 1. the button and the picker ------------------------------------------------------------------------------

  def test_two_clicks_react_from_the_button_beside_reply(self):
    mid = self.say('Two clicks to any emoji.')
    mine = self.say('My own message.', 'owner')
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(theme=theme)
        foot = c.eval(f"""(() => {{ const b = [...document.querySelectorAll({J(self.row(mid) + ' .msg-foot button')})].filter((x) => x.getClientRects().length);
          const [a, z] = b.map((x) => x.getBoundingClientRect());
          return {{ names: b.map((x) => x.textContent || x.getAttribute('aria-label')), gap: z.left - a.right, level: Math.abs(a.top - z.top) }}; }})()""")
        self.assertEqual(foot['names'], ['Reply', 'Add a reaction'])
        self.assertTrue(0 <= foot['gap'] <= 12 and foot['level'] < 1, foot)
        self.assertFalse(c.eval(f"!!document.querySelector({J(self.row(mine) + ' .rx-add')})"), 'no React on your own message')
        # Pointing at a message changes nothing about it.
        size = f"(() => {{ const b = document.querySelector({J(self.row(mid) + ' .bubble')}); return [b.offsetWidth, b.offsetHeight, b.children.length]; }})()"
        before = c.eval(size)
        x, y = self.board_point(c, self.row(mid) + ' .msg-body')
        c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
        self.assertEqual(c.eval(size), before)
        self.picker(c, mid)
        self.assertTrue(self.at(c, PICKER + ' .rp-search'), 'ready to type')
        self.assertEqual(c.eval(f"document.querySelector({J(self.add(mid))}).getAttribute('aria-expanded')"), 'true')
        self.assertEqual(c.eval(f"document.querySelectorAll('{PICKER} .rp-quick .rp-cell').length"), 8)
        self.click(c, self.cell(PARTY, '.rp-quick'))
        c.wait_for(f"{SHUT} && document.querySelector({J(self.row(mid) + ' .rx-pill.is-mine')})?.textContent === '{PARTY}1'", timeout=4)
        self.assertTrue(self.at(c, self.add(mid)), 'the keyboard is back on React')
        self.wait_given(mid, [(PARTY, 'Owner')])
        # Your own is marked, and a second pick takes it back. An emoji from the grid works the same.
        self.picker(c, mid)
        self.assertEqual(c.eval(f"[...document.querySelectorAll('{PICKER} [aria-pressed=\"true\"]')].map((b) => b.dataset.emoji + b.dataset.tip)"),
                         [PARTY + 'Remove your ' + PARTY] * 3)                          # quick, Recent, and its category
        self.click(c, self.cell(PARTY, '.rp-quick'))
        self.wait_given(mid, [])
        self.picker(c, mid)
        self.click(c, self.cell(ROCKET))
        self.wait_given(mid, [(ROCKET, 'Owner')])
        self.home.react('owner', mid, ROCKET, remove=True)
        c.wait_for(f"!document.querySelector({J(self.row(mid) + ' .rx-pill')})", timeout=6)
        # The same button closes what it opened.
        self.picker(c, mid)
        self.click(c, self.add(mid))
        c.wait_for(SHUT, timeout=3)
        self.assertEqual(c.eval(f"document.querySelector({J(self.add(mid))}).getAttribute('aria-expanded')"), 'false')
        self.clean(c)

  def test_the_picker_stays_on_screen_and_clear_of_its_button(self):
    mids = [self.say(f'Row {i} of a thread long enough to scroll.') for i in range(24)]
    for width, height, zoom in ((1440, 900, 1), (1280, 640, 1), (1000, 760, 1), (1440, 900, 1.7)):
      with self.subTest(width=width, height=height, zoom=zoom):
        c = self.page(width, height)
        if zoom != 1:                                      # Alt and the wheel, as a person zooms the board
          alt = {'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18}
          c.send('Input.dispatchKeyEvent', dict(alt, type='keyDown', modifiers=1))
          c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 700, 'y': 450, 'deltaX': 0, 'deltaY': -240, 'modifiers': 1})
          c.wait_for('viewportScale() > 1.5', timeout=5)
          c.send('Input.dispatchKeyEvent', dict(alt, type='keyUp'))
          time.sleep(.4)
        sides = set()
        for block in ('start', 'center', 'end'):
          mid = mids[12] if block != 'end' else mids[-1]
          c.eval(f"document.querySelector({J(self.row(mid))}).scrollIntoView({{ block: '{block}', behavior: 'instant' }}); true")
          c.wait_scroll_settled('#messages')
          c.eval(f"document.querySelector({J(self.add(mid))}).click(); true")
          c.wait_for(OPEN, timeout=6)
          g = c.eval(BOX)
          b = c.eval(f"(() => {{ const r = document.querySelector({J(self.add(mid))}).getBoundingClientRect(); return [r.top, r.bottom]; }})()")
          self.assertGreaterEqual(min(g['box']['l'], g['vw'] - g['box']['r'], g['box']['t']), 0, (block, g))
          self.assertLessEqual(g['box']['b'], g['comp'], (block, g))
          self.assertTrue(g['box']['t'] >= b[1] or g['box']['b'] <= b[0], (block, b, g))
          self.assertGreater(g['body']['h'], 60, (block, g))
          sides.add('below' if g['box']['t'] >= b[1] else 'above')
          self.key(c, 'Escape', 27)
          c.wait_for(SHUT, timeout=3)
        if (width, height, zoom) == (1440, 900, 1):
          self.assertEqual(sides, {'below', 'above'})
        self.clean(c)

  def test_search_in_english_and_chinese(self):
    mid = self.say('Search.')
    c = self.page()
    self.picker(c, mid)
    # Every name a person sees or hears is English, whatever the search words are.
    self.assertEqual(c.eval(f"[...document.querySelectorAll('{PICKER} .rp-cell')].flatMap((b) => [b.getAttribute('aria-label'), b.dataset.tip])"
                            ".filter((t) => !/^[a-z][ -~]*$/.test(t))"), [])
    self.assertGreaterEqual(c.eval(f"document.querySelectorAll('{PICKER} .rp-body .rp-cell').length"), 120)
    self.assertEqual(c.eval("new Set(LyraReactionPicker.data.flatMap((s) => s.items.map((x) => x.e))).size"),
                     c.eval("LyraReactionPicker.data.flatMap((s) => s.items).length"), 'no emoji twice')

    def search(text):
      c.eval(f"document.querySelector('{PICKER} .rp-search').select(); true")
      c.send('Input.insertText', {'text': text})
      return self.hits(c)

    for word, want in (('庆祝', PARTY), ('party', PARTY), ('PARTY', PARTY), ('赞', THUMBS), ('谢', '🙏'), ('同意', '✅'), ('看', '👀'), ('火', '🔥'),
                       ('笑', '😂'), ('thanks', '🙏'), ('rocke', ROCKET), (HEART, HEART)):
      self.assertIn(want, search(word)[:12], word)
    self.assertEqual(search('fire')[0], '🔥', 'a whole word comes first')
    self.assertEqual(search('心')[0], HEART)
    self.assertEqual(search('zzzz'), [])
    self.assertIn('No emoji for', c.eval(f"document.querySelector('{PICKER} .rp-none').textContent"))
    self.key(c, 'Enter', 13, text='\r')
    self.assertTrue(c.eval(OPEN), 'nothing found, nothing picked')
    search('庆祝')
    first = self.hits(c)[0]
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for(SHUT, timeout=3)
    self.wait_given(mid, [(first, 'Owner')])
    self.clean(c)

  # --- 2. the keyboard --------------------------------------------------------------------------------------------

  def test_the_board_hears_no_key_while_the_picker_is_open(self):
    mid = self.say('Keys.')
    c = self.page()
    idle = """({ hash: location.hash, conv: S.conv?.id, search: S.ts.open, dialogs: document.querySelectorAll('dialog[open]').length,
      menus: [...document.querySelectorAll('.ctx-menu')].filter((m) => !m.hidden).length, unread: $('unread-menu') ? $('unread-menu').hidden : true })"""
    before = c.eval(idle)
    # The letters do act on the board when the picker is closed: F opens the chat's search.
    c.eval("document.activeElement.blur(); true")
    self.typed(c, 'f')
    c.wait_for('S.ts.open', timeout=3)
    c.eval("document.getElementById('ts-close').click(); true")
    c.wait_for('!S.ts.open', timeout=3)
    self.picker(c, mid)
    letters = 'jxfkgdab/?123'
    self.typed(c, letters)
    self.assertEqual(c.eval(f"document.querySelector('{PICKER} .rp-search').value"), letters)
    self.assertEqual(c.eval(idle), before)
    c.eval(f"(() => {{ const i = document.querySelector('{PICKER} .rp-search'); i.value = ''; i.dispatchEvent(new Event('input')); }})()")
    # After a click on a heading, on a category and on an emoji, the same keys go to the search box.
    for step in (lambda: self.click(c, f'{PICKER} .rp-sec h4'), lambda: self.click(c, f'{PICKER} .rp-tabs button:nth-child(2)'),
                 lambda: self.key(c, 'ArrowDown', 40)):
      step()
      self.typed(c, 'jx')
      self.assertEqual(c.eval(f"document.querySelector('{PICKER} .rp-search').value"), 'jx')
      self.assertEqual(c.eval(idle), before)
      c.eval(f"(() => {{ const i = document.querySelector('{PICKER} .rp-search'); i.value = ''; i.dispatchEvent(new Event('input')); }})()")
    # Tab goes nowhere. Arrows move by sight: down from the search box, along, and back up to it.
    self.key(c, 'Tab', 9)
    self.assertTrue(self.at(c, PICKER + ' .rp-search'))
    where = "document.activeElement.dataset.emoji || document.activeElement.className"
    seen = []
    for k, vk in (('ArrowDown', 40), ('ArrowRight', 39), ('ArrowRight', 39), ('ArrowLeft', 37), ('ArrowUp', 38)):
      self.key(c, k, vk)
      seen.append(c.eval(where))
    self.assertEqual(seen, [THUMBS, HEART, '😂', HEART, 'rp-search'])
    self.key(c, 'ArrowDown', 40)
    self.key(c, 'ArrowDown', 40)
    down = c.eval("(() => { const a = document.activeElement; return [!!a.closest('.rp-body'), a.dataset.emoji]; })()")
    self.assertTrue(down[0], down)
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for(SHUT, timeout=3)
    self.wait_given(mid, [(down[1], 'Owner')])
    self.assertEqual(c.eval(idle), before)
    self.clean(c)

  def test_an_input_methods_own_keys_pick_nothing(self):
    # Safari ends a composition before the key that confirms or cancels it, and marks that key with 229 only.
    mid = self.say('Typed with an input method.')
    c = self.page()
    for name, vk in (('Escape', 27), ('Enter', 13)):       # (the browser itself empties a search box on Escape)
      self.picker(c, mid)
      c.send('Input.insertText', {'text': '笑'})
      first = self.hits(c)[0]
      c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': name, 'code': name, 'windowsVirtualKeyCode': 229})
      c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': name, 'code': name, 'windowsVirtualKeyCode': vk})
      time.sleep(0.2)
      self.assertTrue(c.eval(OPEN), name)
      self.assertEqual(self.given(mid), [])
      # The same key pressed by itself does what it says.
      self.key(c, name, vk, text='\r' if name == 'Enter' else None)
      c.wait_for(SHUT, timeout=3)
    self.wait_given(mid, [(first, 'Owner')])
    self.clean(c)

  def test_the_react_button_and_a_held_enter_stay_with_the_picker(self):
    mid = self.say('Pressed, dragged and held.')
    # Chrome focuses a clicked button; Safari gives the focus to the nearest parent that takes one: the message.
    safari = """addEventListener('mousedown', (ev) => { const b = ev.target.closest?.('button'), p = b?.parentElement.closest('[tabindex]');
      if (b) { ev.preventDefault(); if (p) p.focus({ preventScroll: true }); else document.activeElement.blur(); } }, true);"""
    for browser, script in (('Chrome', ''), ('Safari', safari)):
      with self.subTest(browser):
        c = self.page(script=script)
        self.picker(c, mid)
        self.click(c, self.add(mid))
        time.sleep(0.2)
        self.assertTrue(c.eval(SHUT), 'the same button closes what it opened')
        # Let go beside the button: it (or its message) has the focus, typing still searches, no board shortcut hears it.
        self.picker(c, mid)
        x, y = self.board_point(c, self.add(mid))
        for kind, dx, held in (('mousePressed', 0, 1), ('mouseMoved', 160, 1), ('mouseReleased', 160, 0)):
          c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x + dx, 'y': y, 'button': 'left', 'buttons': held, 'clickCount': 1})
        self.assertTrue(c.eval(OPEN) and self.at(c, self.add(mid) if browser == 'Chrome' else self.row(mid)))
        self.typed(c, 'fire')
        self.assertEqual(c.eval(f"[document.querySelector('{PICKER} .rp-search')?.value, S.ts.open, S.conv?.id]"), ['fire', False, self.cid])
        self.key(c, 'Escape', 27)
        c.wait_for(SHUT, timeout=3)
        self.clean(c)
    # Enter held a little long is one pick: its repeats neither open the picker again (from the button) nor open the
    # message's menu and react there (from the menu).
    c.eval("""window.__seen = []; new MutationObserver((l) => l.forEach((r) => { r.addedNodes.forEach((n) => { if (n.classList?.contains('rx-picker')) __seen.push('picker'); });
      if (r.target.id === 'msg-menu' && !r.target.hidden) __seen.push('menu'); })).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'] }); true""")
    enter = {'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r', 'unmodifiedText': '\r'}
    for emoji, word, start in ((ROCKET, 'rocket', lambda: self.click(c, self.add(mid))),
                               (PARTY, 'tada', lambda: (self.menu(c, mid), self.click(c, '#msg-menu .rx-more')))):
      before = self.given(mid)
      start()
      c.wait_for(OPEN, timeout=5)
      self.typed(c, word)
      self.assertEqual(self.hits(c)[0], emoji)
      c.eval('window.__seen = []; true')
      c.send('Input.dispatchKeyEvent', dict(enter, type='keyDown'))
      for _ in range(5):                                   # an odd number: an even one would undo what it did
        c.send('Input.dispatchKeyEvent', dict(enter, type='keyDown', autoRepeat=True))
      c.send('Input.dispatchKeyEvent', dict(enter, type='keyUp'))
      self.wait_given(mid, before + [(emoji, 'Owner')])
      time.sleep(0.2)
      self.assertEqual((c.eval(f'[{SHUT}, window.__seen]'), self.given(mid)), ([True, []], before + [(emoji, 'Owner')]), word)
    # The next Enter is a new one, and the next key can be held again.
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for(MENU, timeout=3)
    self.key(c, 'Escape', 27)
    self.click(c, '#compose-body')
    a = {'key': 'a', 'code': 'KeyA', 'windowsVirtualKeyCode': 65, 'text': 'a', 'unmodifiedText': 'a'}
    for again in (False, True, True):
      c.send('Input.dispatchKeyEvent', dict(a, type='keyDown', autoRepeat=again))
    c.send('Input.dispatchKeyEvent', dict(a, type='keyUp'))
    self.assertEqual(c.eval("$('compose-body').value"), 'aaa')
    self.clean(c)

  def test_escape_always_closes_and_the_focus_returns(self):
    other = self.say('Another message.')
    mid = self.say('Escape.')
    c = self.page()
    # From the search box, after a click on a heading, and with the focus nowhere at all.
    for where in ('', f"{PICKER} .rp-sec h4", 'nowhere'):
      self.picker(c, mid)
      if where == 'nowhere':
        c.eval("document.activeElement.blur(); true")
      elif where:
        self.click(c, where)
      self.key(c, 'Escape', 27)
      c.wait_for(SHUT, timeout=3)
      self.assertTrue(self.at(c, self.add(mid)), where)
      self.assertEqual(c.eval("[S.conv?.id, document.querySelector('.tab.is-on, .tab[aria-selected=\"true\"], .tab[aria-current]')?.dataset.tab]"), [self.cid, 'chats'])
    # The last scroll of a picker reports after it has closed; that is nobody's any more.
    self.picker(c, mid)
    c.eval(f"(() => {{ const b = document.querySelector('{PICKER} .rp-body'); LyraReactionPicker.close(false); b.dispatchEvent(new Event('scroll')); }})()")
    # A menu gives the keyboard to its own message, not to a button of another one that had it before.
    # (A long press moves no focus, unlike a right click.)
    c.eval(f"""(() => {{ document.querySelector({J(self.add(other))}).focus();
      const b = document.querySelector({J(self.row(mid) + ' .msg-body')}), r = b.getBoundingClientRect();
      b.dispatchEvent(new MouseEvent('contextmenu', {{ bubbles: true, cancelable: true, clientX: r.left + 5, clientY: r.top + 5 }})); }})()""")
    c.wait_for(MENU, timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!({MENU})", timeout=3)
    self.assertTrue(self.at(c, self.row(mid)))
    # From the message menu, the message itself takes it back, after Escape and after a pick.
    for pick in (False, True):
      self.menu(c, mid)
      self.click(c, '#msg-menu .rx-more')
      c.wait_for(OPEN, timeout=6)
      self.assertFalse(c.eval(MENU))
      g = c.eval(BOX)
      self.assertTrue(g['box']['t'] >= 0 and g['box']['b'] <= g['comp'] and g['box']['r'] <= g['vw'], g)
      if pick:
        self.click(c, self.cell(ROCKET))
        self.wait_given(mid, [(ROCKET, 'Owner')])
      else:
        self.key(c, 'Escape', 27)
      c.wait_for(SHUT, timeout=3)
      self.assertTrue(self.at(c, self.row(mid)), pick)
    # Ctrl and Cmd still reach the board: the quick switcher opens, and the picker leaves.
    self.picker(c, mid)
    self.key(c, 'k', 75, modifiers=2)
    c.wait_for(f"$('qs-dialog').open && {SHUT}", timeout=4)
    self.clean(c)

  # --- 3. leaving, slow loads and failures -----------------------------------------------------------------------

  def test_it_leaves_with_its_chat_and_a_slow_load_opens_nowhere_else(self):
    mid = self.say('Leaving.')
    c = self.page()
    for go in (f'openConv({self.away}, {{ user: true }})', "setTab('projects')", "$('conv-back').click()"):
      self.picker(c, mid)
      c.eval(go + '; true')
      c.wait_for(SHUT, timeout=3)
      self.open(c, self.cid)
    # The load is held; meanwhile the person moves to another chat, or presses Escape's twin: another React.
    c.eval(HOLD)
    self.click(c, self.add(mid))
    self.assertEqual(c.eval(f"document.querySelector({J(self.add(mid))}).getAttribute('aria-busy')"), 'true')
    self.open(c, self.away)
    c.eval("window.__go(); true")
    time.sleep(0.4)
    self.assertTrue(c.eval(SHUT))
    # Away and back again counts as leaving too.
    self.open(c, self.cid)
    self.click(c, self.add(mid))
    c.wait_for('!!window.__go')
    self.open(c, self.away)
    self.open(c, self.cid)
    c.eval("window.__go(); true")
    time.sleep(0.4)
    self.assertTrue(c.eval(SHUT))
    self.assertEqual(self.given(mid), [])
    self.clean(c)

  def test_going_on_during_a_slow_load_means_no_picker(self):
    other = self.say('Another message.')
    mid = self.say('Slow to load.')
    c = self.page()
    c.eval(HOLD)
    busy = f"document.querySelector({J(self.add(mid))}).getAttribute('aria-busy')"

    def press():
      c.eval('window.__go = null; true')
      self.click(c, self.add(mid))
      c.wait_for(f"{busy} === 'true' && !!window.__go", timeout=3)

    def arrives():
      c.eval('window.__go(); true')
      c.wait_for(f'{busy} === null', timeout=6)
      time.sleep(0.2)

    def types():
      self.click(c, '#compose-body')
      self.typed(c, 'let me ')

    def switcher():
      self.key(c, 'k', 75, modifiers=2)
      c.wait_for("$('qs-dialog').open", timeout=4)

    reply = self.row(other) + ' .msg-foot .quiet:not(.rx-add)'
    for name, go_on in (('typing', types), ('reply', lambda: self.click(c, reply)), ('menu', lambda: self.menu(c, other)), ('switcher', switcher)):
      with self.subTest(name):
        press()
        go_on()
        at = c.eval("(() => { window.__at = document.activeElement; return __at.id || __at.className; })()")
        arrives()
        self.assertTrue(c.eval(SHUT), name)
        self.assertTrue(c.eval('document.activeElement === window.__at'), (name, at))
        if name == 'typing':                               # the rest of the sentence and its Enter stay in the message box
          self.typed(c, 'thanks')
          self.key(c, 'Enter', 13, text='\r')
          self.assertEqual(c.eval("$('compose-body').value"), 'let me thanks\n')
        else:
          self.key(c, 'Escape', 27)
          c.wait_for(f"!({MENU}) && !$('qs-dialog').open", timeout=4)
    press()
    self.key(c, 'Escape', 27)
    arrives()
    self.assertTrue(c.eval(SHUT), 'Escape')
    self.assertEqual(self.given(mid), [])
    # Someone who waits gets it: on the button, with the focus nowhere, after a redraw underneath it, and from the menu.
    for name in ('waits', 'nowhere', 'redrawn', 'menu'):
      with self.subTest(name):
        if name == 'menu':
          c.eval('window.__go = null; true')
          self.menu(c, mid)
          self.click(c, '#msg-menu .rx-more')
          c.wait_for('!!window.__go', timeout=3)
        else:
          press()
        if name == 'nowhere':
          c.eval('document.activeElement.blur(); true')
        if name == 'redrawn':
          c.eval(f"window.__old = document.querySelector({J(self.add(mid))}); true")
          c.eval(f"S.msgs = S.msgs.map((m) => m.id === {mid} ? {{ ...m, body: 'Slow to load, edited.' }} : m); renderMessages({{ keep: true }}); true")
          c.wait_for('!window.__old.isConnected', timeout=3)
        c.eval('window.__go(); true')
        c.wait_for(OPEN, timeout=6)
        self.key(c, 'Escape', 27)
        c.wait_for(SHUT, timeout=3)
    # A load that fails says so to someone who waits. Whoever went on keeps the keyboard and the place they read.
    last = [self.say(f'Later message {i}. ' + 'Some more words. ' * 20) for i in range(12)][-1]
    c.wait_for(f"!!document.querySelector({J(self.row(last))})", timeout=8)
    note = f"!!document.querySelector({J(self.row(mid) + ' .rx-fail')})"
    top = "document.querySelector('#messages').scrollTop"
    c.eval("""(() => { const real = LyraLazy.load;
      LyraLazy.load = (n, ...a) => n === 'reaction-picker' ? new Promise((_, no) => { window.__no = no; }) : real(n, ...a); return true; })()""")
    self.menu(c, mid)
    self.click(c, '#msg-menu .rx-more')
    c.eval(f'{top} = 1e6; true')
    c.wait_scroll_settled('#messages')
    self.click(c, '#compose-body')
    was = c.eval(top)
    c.eval("window.__no(new Error('offline')); true")
    time.sleep(0.4)
    self.assertEqual((c.eval(note), c.eval(top)), (False, was))
    self.assertTrue(self.at(c, '#compose-body'))
    self.menu(c, mid)
    self.click(c, '#msg-menu .rx-more')
    c.eval("window.__no(new Error('offline')); true")
    c.wait_for(note, timeout=3)
    self.clean(c)

  def test_what_the_person_does_during_a_slow_load_decides(self):
    mid = self.say('Slow to load.')
    # Safari on a Mac gives a clicked button's focus to its message; on an iPhone or iPad a tapped one leaves it where it was.
    mac = """addEventListener('mousedown', (ev) => { const b = ev.target.closest?.('button'), p = b?.parentElement.closest('[tabindex]');
      if (b) { ev.preventDefault(); if (p) p.focus({ preventScroll: true }); } }, true);"""
    still = "addEventListener('mousedown', (ev) => { if (ev.target.closest?.('button')) ev.preventDefault(); }, true);"
    enter = {'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r', 'unmodifiedText': '\r'}

    def asked(c, act):
      c.eval('window.__go = null; true')
      act()
      c.wait_for('!!window.__go', timeout=3)

    def arrives(c):
      c.eval('window.__go(); true')
      c.wait_for('!!window.LyraReactionPicker && !document.querySelector("[aria-busy=true].rx-add")', timeout=6)
      time.sleep(0.3)
      return c.eval(OPEN)

    def more(c):
      self.menu(c, mid)
      self.click(c, '#msg-menu .rx-more')

    c = self.page()
    c.eval(HOLD)
    asked(c, lambda: more(c))
    self.key(c, 'Escape', 27)
    self.assertFalse(arrives(c), 'Escape after More, with the focus nowhere')
    # The Enter that chose More, held a little long, is still that one press. The closed menu soon lets go of the focus,
    # and the repeats then reach the page itself.
    self.menu(c, mid)
    c.eval("document.querySelector('#msg-menu .rx-more').focus(); true")
    asked(c, lambda: c.send('Input.dispatchKeyEvent', dict(enter, type='keyDown')))
    c.wait_for('document.activeElement === document.body', timeout=3)
    for _ in range(3):
      c.send('Input.dispatchKeyEvent', dict(enter, type='keyDown', autoRepeat=True))
    c.send('Input.dispatchKeyEvent', dict(enter, type='keyUp'))
    self.assertTrue(arrives(c), 'a held Enter')
    self.key(c, 'Escape', 27)
    c.wait_for(SHUT, timeout=3)
    # A widget's frame has the keyboard: this page heard no press.
    asked(c, lambda: self.click(c, self.add(mid)))
    c.eval("(() => { const f = document.createElement('iframe'); f.id = 'w'; document.body.append(f); f.focus(); return true; })()")
    self.assertFalse(arrives(c), 'a widget has the focus')
    c.eval("document.getElementById('w').remove(); true")
    self.clean(c)

    c = self.page(script=mac)
    c.eval(HOLD)
    asked(c, lambda: self.click(c, self.add(mid)))
    c.eval(f"window.__old = document.querySelector({J(self.add(mid))}); S.msgs = S.msgs.map((m) => m.id === {mid} ? {{ ...m, body: 'Edited.' }} : m); renderMessages({{ keep: true }}); true")
    c.wait_for('!window.__old.isConnected', timeout=3)
    self.assertTrue(arrives(c), 'a redraw is not the person')
    self.clean(c)

    c = self.page(script=still)
    c.eval(HOLD)
    for name, words in (('typed', lambda t: self.typed(c, t)), ('dictated', lambda t: c.send('Input.insertText', {'text': t}))):
      c.eval("$('compose-body').value = ''; true")
      self.click(c, '#compose-body')
      asked(c, lambda: self.click(c, self.add(mid)))
      self.assertTrue(self.at(c, '#compose-body'), 'the message box kept the focus')
      words('let me ')
      self.assertFalse(arrives(c), name)
      self.typed(c, 'thanks')
      self.key(c, 'Enter', 13, text='\r')
      self.assertEqual(c.eval("$('compose-body').value"), 'let me thanks\n', name)
    self.assertEqual(self.given(mid), [])
    # The chat's search box keeps its Escape to itself; closing the search is going on all the same.
    c.eval('openThreadSearch(); true')
    asked(c, lambda: self.click(c, self.add(mid)))
    self.assertTrue(self.at(c, '#ts-input'), 'the search box kept the focus')
    self.key(c, 'Escape', 27)
    self.assertFalse(arrives(c), 'Escape in the search box')
    # A press counts from its start: the file can arrive while someone is still selecting text or placing the cursor.
    x, y = self.board_point(c, '#compose-body')
    press = lambda kind: c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    asked(c, lambda: self.click(c, self.add(mid)))
    press('mousePressed')
    self.assertFalse(arrives(c), 'a press that is still held')
    press('mouseReleased')
    self.assertTrue(self.at(c, '#compose-body'))
    # A widget that had the focus all along is no sign of going on.
    c.eval("(() => { const f = document.createElement('iframe'); f.id = 'w'; document.body.append(f); f.focus(); return true; })()")
    asked(c, lambda: self.click(c, self.add(mid)))
    self.assertTrue(self.at(c, '#w'), 'the widget kept the focus')
    self.assertTrue(arrives(c), 'a widget had the focus before')
    self.key(c, 'Escape', 27)
    c.wait_for(SHUT, timeout=3)
    c.eval("document.getElementById('w').remove(); true")
    # A load that fails at once, before the closed menu has let go of the focus: Retry takes it.
    c.eval("LyraLazy.load = () => Promise.reject(new Error('offline')); true")
    more(c)
    c.wait_for(f"document.activeElement === document.querySelector({J(self.row(mid) + ' .rx-fail button')})", timeout=3)
    self.clean(c)

    # On a phone people scroll a little while they wait. That is no press: the sheet still comes. A tap elsewhere is one.
    c = self.page(390, 844, touch=True)
    c.eval(HOLD)
    for name, want in (('scrolls', True), ('taps', False)):
      asked(c, lambda: self.tap(c, self.add(mid)))
      if want:
        for kind, y in [('touchStart', 330)] + [('touchMove', 330 + 9 * i) for i in range(1, 13)] + [('touchEnd', None)]:
          c.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [] if y is None else [{'x': 200, 'y': y}]})
      else:
        self.tap(c, '#compose-body')
      self.assertEqual(arrives(c), want, name)
      if want:
        c.eval('LyraReactions.closePicker(); true')
    self.clean(c)

  def test_a_redrawn_thread_and_a_deep_press_keep_acting_on_the_right_message(self):
    mid = self.say('Redrawn.')
    c = self.page()
    self.picker(c, mid)
    c.eval(f"window.__old = document.querySelector({J(self.add(mid))}); true")
    c.eval(f"S.msgs = S.msgs.map((m) => m.id === {mid} ? {{ ...m, body: 'Redrawn, edited.' }} : m); renderMessages({{ keep: true }}); true")
    c.wait_for("!window.__old.isConnected", timeout=3)
    self.say('A newer message arrives.')
    c.wait_for("document.querySelector('#messages').textContent.includes('A newer message arrives.')", timeout=6)
    self.assertTrue(c.eval(OPEN), 'news in the chat leaves the picker alone')
    self.click(c, self.cell(ROCKET))
    c.wait_for(SHUT, timeout=3)
    self.wait_given(mid, [(ROCKET, 'Owner')])
    self.assertTrue(self.at(c, self.add(mid)))
    self.clean(c)

  def test_the_picker_loads_on_first_interest_and_a_failure_says_so(self):
    mid = self.say('Loading.')
    c = self.page()
    loaded = "performance.getEntriesByType('resource').filter((e) => /reaction-picker\\.(js|css)/.test(e.name)).length"
    self.assertEqual(c.eval(loaded), 0)
    x, y = self.board_point(c, self.add(mid))
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.wait_for(f'{loaded} === 2', timeout=5)
    self.assertTrue(c.eval(SHUT), 'pointing only fetches')
    self.clean(c)

    c = self.page()
    c.send('Network.enable')
    c.send('Network.setBlockedURLs', {'urls': ['*reaction-picker.js*']})
    self.click(c, self.add(mid))
    note = self.row(mid) + ' .msg-foot .rx-fail'
    c.wait_for(f"document.querySelector({J(note)})?.getAttribute('role') === 'alert'", timeout=12)
    self.assertEqual(c.eval(f"[...document.querySelector({J(note)}).children].map((x) => x.textContent)"), ['Emoji didn’t load.', 'Retry'])
    self.assertIsNone(c.eval(f"document.querySelector({J(self.add(mid))}).getAttribute('aria-busy')"))
    c.send('Network.setBlockedURLs', {'urls': []})
    self.click(c, note + ' button')
    c.wait_for(f"{OPEN} && !document.querySelector({J(note)})", timeout=8)
    self.click(c, self.cell(PARTY, '.rp-quick'))
    self.wait_given(mid, [(PARTY, 'Owner')])
    # A board older than its server cannot load anything new: it says so and offers the reload.
    c.eval("LyraLazy.load = () => Promise.reject(Object.assign(new Error('old'), { code: 'version_skew' })); true")
    self.click(c, self.add(mid))
    c.wait_for(f"!!document.querySelector({J(note)})", timeout=4)
    self.assertEqual(c.eval(f"[...document.querySelector({J(note)}).children].map((x) => x.textContent)"), ['Lyra was updated.', 'Reload'])

  # --- 4. the menu and the pills ---------------------------------------------------------------------------------

  def test_the_message_menu_reacts_and_stars(self):
    mid = self.say('Menu.')
    mine = self.say('Mine, with a menu.', 'owner')
    self.home.react('owner', mid, HEART)
    c = self.page()
    self.menu(c, mid)
    strip = """[...document.querySelectorAll('#msg-menu .rx-strip button')].map((b) => [b.dataset.emoji || b.getAttribute('aria-label'), b.getAttribute('aria-checked')])"""
    got = c.eval(strip)
    self.assertEqual([x[0] for x in got], [THUMBS, HEART, '😂', PARTY, '✅', '👀', 'More reactions'])
    self.assertEqual([x[0] for x in got if x[1] == 'true'], [HEART])
    acts = "[...document.querySelectorAll('#msg-menu .ctx-item')].map((b) => b.dataset.act)"
    self.assertEqual(c.eval(acts), ['reply', 'favorite', 'pin', 'copy-id'], 'no Copy text with a mouse')
    self.click(c, f'#msg-menu [data-emoji="{HEART}"]')
    c.wait_for(f"!({MENU})", timeout=3)
    self.wait_given(mid, [])
    self.assertTrue(c.eval(f"document.querySelector({J(self.row(mid) + ' .fav-foot')}).hidden"))
    self.menu(c, mid)
    self.click(c, '#msg-menu [data-act="favorite"]')
    badge = J(self.row(mid) + ' .fav-foot:not([hidden])')
    c.wait_for(f"/Starred/.test(document.querySelector({badge})?.textContent)", timeout=5)
    # Your own message: the same row, two steps away.
    self.menu(c, mine)
    self.click(c, f'#msg-menu [data-emoji="{THUMBS}"]')
    self.wait_given(mine, [(THUMBS, 'Owner')])
    self.clean(c)

  def test_a_chat_you_only_read_offers_no_reaction(self):
    team = self.home.team_reaction
    c = self.page(conv=team['conv'])
    row = self.row(team['message'])
    self.assertEqual(c.eval("document.querySelectorAll('#messages .rx-add').length"), 0)
    self.assertEqual(c.eval(f"document.querySelector({J(row + ' .rx-pill')}).getAttribute('aria-disabled')"), 'true')
    self.menu(c, team['message'])
    self.assertFalse(c.eval("!!document.querySelector('#msg-menu .rx-strip')"))
    self.clean(c)

  def test_pills_are_small_legible_and_name_ten_people(self):
    mid = self.say('Pills.')
    self.home.react('owner', mid, THUMBS)
    self.home.react('gem', mid, PARTY)
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(theme=theme)
        got = c.eval(f"""(() => {{
          const cv = document.createElement('canvas').getContext('2d', {{ willReadFrequently: true }});
          const rgba = (s) => {{ cv.clearRect(0, 0, 1, 1); cv.fillStyle = s; cv.fillRect(0, 0, 1, 1); const d = cv.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; }};
          const over = (a, b) => a.slice(0, 3).map((x, i) => x * a[3] + b[i] * (1 - a[3]));
          const ground = (e) => {{ const all = []; for (let n = e; n; n = n.parentElement) all.push(rgba(getComputedStyle(n).backgroundColor));
            return all.reverse().reduce((b, a) => over(a, b), [255, 255, 255]); }};
          const lum = (v) => v.map((x) => x / 255).map((x) => x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4).reduce((s, x, i) => s + x * [.2126, .7152, .0722][i], 0);
          const ratio = (a, b) => {{ const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); }};
          const [own, other] = document.querySelectorAll({J(self.row(mid) + ' .rx-pill')}), s = getComputedStyle(own);
          const outside = ground(own.closest('.bubble')), inside = ground(own);
          return {{ heights: [own.offsetHeight, other.offsetHeight], border: ratio(over(rgba(s.borderTopColor), outside), outside),
            text: ratio(rgba(s.color).slice(0, 3), inside), quiet: ratio(rgba(getComputedStyle(other).color).slice(0, 3), ground(other)) }};
        }})()""")
        self.assertEqual(got['heights'], [24, 24])
        self.assertGreaterEqual(got['border'], 3.2, got)
        self.assertGreaterEqual(min(got['text'], got['quiet']), 4.5, got)
        tip = c.eval(f"""(() => {{ const m = currentMsg({mid});
          m.reactions = Array.from({{ length: 13 }}, (_, i) => ({{ emoji: '{THUMBS}', by: 9000 + i, by_name: 'P' + (i + 1) }}));
          paintReactions({mid}); return document.querySelector({J(self.row(mid) + ' .rx-pill')}).dataset.tip; }})()""")
        self.assertEqual(tip, THUMBS + ' P1, P2, P3, P4, P5, P6, P7, P8, P9, P10 and 3 more')
        self.clean(c)

  def test_your_own_message_stays_as_short_as_before(self):
    mine = self.say('Short.', 'owner')
    self.home.deliver_until('dario', mine)                 # while it waits it has a Cancel button of its own
    theirs = self.say('Short.')
    for width, touch in ((1440, False), (390, True)):
      with self.subTest(width=width):
        c = self.page(width, 844, touch=touch)
        own, other = (c.eval(f"""(() => {{ const b = document.querySelector({J(self.row(m) + ' .bubble')}), f = b.querySelector('.msg-foot');
          return {{ high: b.getBoundingClientRect().height, buttons: f.querySelectorAll('button').length,
            foot: f.getBoundingClientRect().height, line: f.querySelector('.dlv-row')?.getBoundingClientRect().height }}; }})()""") for m in (mine, theirs))
        self.assertEqual((own['buttons'], other['buttons']), (0, 2))
        self.assertAlmostEqual(own['foot'], own['line'], delta=1, msg='only its receipt')
        self.assertGreater(other['high'], own['high'] + 5)
        self.clean(c)

  # --- 5. fingers ------------------------------------------------------------------------------------------------

  def test_the_phone_sheet_and_a_tap_outside_it(self):
    mid = self.say('Phone.')
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(390, 844, theme=theme, touch=True)
        g = self.picker(c, mid, touch=True)
        self.assertTrue(g['sheet'])
        self.assertEqual((g['box']['l'], g['box']['r'], g['box']['b'], g['side']), (0, 390, 844, 0), g)
        self.assertGreater(g['box']['t'], 100, 'the chat stays in sight')
        self.assertGreaterEqual(min(g['cells'] + g['tabs'] + [g['search']['h']]), 44, g)
        self.assertGreaterEqual(g['font'], 16, 'iOS zooms into anything smaller')
        self.assertTrue(self.at(c, PICKER), 'the keyboard stays down until the search box is tapped')
        # A tap on Back above the sheet, and one on another message, only close it.
        for sel in ('#conv-back', self.add(mid)):
          if not c.eval(OPEN):
            self.picker(c, mid, touch=True)
          x, y = c.eval(f"(() => {{ const r = document.querySelector({J(sel)}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
          if y > g['box']['t'] - 4:
            y = g['box']['t'] - 30
          c.tap(x, y)
          c.wait_for(SHUT, timeout=3)
          time.sleep(0.2)
          self.assertTrue(c.eval(f"{SHUT} && document.querySelector('.chats').dataset.view === 'thread' && $('reply-to').hidden"), sel)
        # Escape from a connected keyboard, with the focus nowhere.
        self.picker(c, mid, touch=True)
        c.eval("document.activeElement.blur(); true")
        self.key(c, 'Escape', 27)
        c.wait_for(SHUT, timeout=3)
        self.picker(c, mid, touch=True)
        self.tap(c, self.cell(PARTY, '.rp-quick'))
        c.wait_for(SHUT, timeout=3)
        self.wait_given(mid, [(PARTY, 'Owner')])
        self.home.react('owner', mid, PARTY, remove=True)
        self.clean(c)

  def test_the_phone_keyboard_takes_room_but_never_closes_the_sheet(self):
    mid = self.say('Keyboard.')
    # Android shrinks the page itself; iOS only the part that can be seen.
    for system in ('android', 'ios'):
      with self.subTest(system=system):
        c = self.page(390, 844, touch=True, script=IOS if system == 'ios' else '')

        def keyboard(height):
          if system == 'ios':
            c.eval(f'window.__kb({height})')
          else:
            c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': height or 844, 'deviceScaleFactor': 1, 'mobile': True})
            c.wait_for(f'innerHeight === {height or 844}', timeout=4)

        tall = self.picker(c, mid, touch=True)['box']['h']
        self.tap(c, f'{PICKER} .rp-search')
        c.wait_for(f"document.activeElement === document.querySelector('{PICKER} .rp-search')", timeout=3)
        if system == 'ios':                                # with a keyboard of its own attached, iOS shows only a bar
          keyboard(790)
          c.wait_for(f"Math.abs(document.querySelector('{PICKER}').getBoundingClientRect().bottom - 790) <= 1", timeout=3)
        keyboard(470)
        time.sleep(0.4)
        self.assertTrue(c.eval(OPEN), 'still open')
        g = c.eval(BOX)
        self.assertTrue(g['sheet'])
        self.assertAlmostEqual(g['box']['b'], 470, delta=1, msg='on top of the keyboard')
        self.assertGreaterEqual(g['box']['t'], 0, g)
        keyboard(430)                                      # its row of suggestions appears
        c.wait_for(f"Math.abs(document.querySelector('{PICKER}').getBoundingClientRect().bottom - 430) <= 1", timeout=3)
        c.send('Input.insertText', {'text': 'fire'})
        c.wait_for(f"document.querySelector('{PICKER} .rp-body .rp-cell')?.dataset.emoji === '🔥'", timeout=3)
        g = c.eval(BOX)
        self.assertTrue(g['body']['h'] >= 44 and g['body']['b'] <= 431, g)
        self.assertGreaterEqual(min(g['cells']), 44)
        # The keyboard goes away again: the sheet is back where it was.
        c.eval("document.activeElement.blur(); true")
        keyboard(0)
        c.wait_for(f"(() => {{ const r = document.querySelector('{PICKER}').getBoundingClientRect(); return Math.abs(r.bottom - 844) <= 1 && Math.abs(r.height - {tall}) <= 1; }})()", timeout=3)
        self.tap(c, self.cell('🔥'))
        c.wait_for(SHUT, timeout=3)
        self.wait_given(mid, [('🔥', 'Owner')])
        self.home.react('owner', mid, '🔥', remove=True)
        self.clean(c)

  def test_tablets_and_phones_on_their_side(self):
    mid = self.say('Sideways.')
    for width, height, sheet in ((820, 1180, False), (1180, 820, False), (844, 390, True), (740, 360, True)):
      with self.subTest(width=width, height=height):
        c = self.page(width, height, touch=True)
        g = self.picker(c, mid, touch=True)
        self.assertEqual(g['sheet'], sheet)
        self.assertGreaterEqual(min(g['cells'] + g['tabs'] + [g['search']['h']]), 44, g)
        self.assertTrue(g['box']['l'] >= 0 and g['box']['r'] <= width and g['box']['t'] >= 0 and g['box']['b'] <= height, g)
        self.assertGreaterEqual(g['body']['h'], 80, g)
        if sheet:                                          # with the keyboard up there is still a row to pick from
          self.tap(c, f'{PICKER} .rp-search')
          c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 190, 'deviceScaleFactor': 1, 'mobile': True})
          c.wait_for('innerHeight === 190', timeout=4)
          time.sleep(0.3)
          self.assertTrue(c.eval(OPEN))
          g = c.eval(BOX)
          self.assertTrue(g['body']['h'] >= 44 and g['box']['t'] >= 0 and g['box']['b'] <= 190, g)
        self.clean(c)

  def test_a_senders_name_opens_the_menu_on_touch_and_copies_the_text(self):
    body = 'Copy **this** text.\n\nAnd this line.'
    above, mid = self.say('The message above.'), self.say(body)
    mine = self.say('Mine to copy.', 'owner')
    for width, height in ((390, 844), (820, 1180)):
      with self.subTest(width=width):
        c = self.page(width, height, touch=True)
        for m, label, first in ((mid, 'Dario actions', 'reply'), (mine, 'Your message actions', None)):
          name = self.row(m) + ' .msg-sender-btn'
          self.assertEqual(c.eval(f"document.querySelector({J(name)}).getAttribute('aria-label')"), label)
          size = c.eval(f"(() => {{ const s = getComputedStyle(document.querySelector({J(name)}), '::after'); return [parseFloat(s.width), parseFloat(s.height)]; }})()")
          self.assertGreaterEqual(min(size), 44, size)
          if m == mid:                                     # and it leaves the buttons of the message above alone
            gap = c.eval(f"""(() => {{ const n = document.querySelector({J(name)}), a = getComputedStyle(n, '::after');
              const top = n.getBoundingClientRect().top + parseFloat(a.top);
              return Math.min(...[...document.querySelectorAll({J(self.row(above) + ' .msg-foot button')})].filter((b) => b.getClientRects().length)
                .map((b) => top - b.getBoundingClientRect().bottom)); }})()""")
            self.assertGreaterEqual(gap, 0)
          self.tap(c, name)
          c.wait_for(MENU, timeout=4)
          acts = c.eval("[...document.querySelectorAll('#msg-menu .ctx-item')].map((b) => b.dataset.act)")
          self.assertEqual(acts[:2] if first else acts[:1], ['reply', 'copy-text'] if first else ['copy-text'], acts)
          g = c.eval("""(() => { const m = $('msg-menu').getBoundingClientRect(); const b = [...document.querySelectorAll('#msg-menu button')]
            .filter((x) => x.getClientRects().length).map((x) => x.getBoundingClientRect());
            return { in: m.left >= 0 && m.right <= innerWidth && m.top >= 0 && m.bottom <= innerHeight, w: Math.min(...b.map((r) => r.width)), h: Math.min(...b.map((r) => r.height)) }; })()""")
          self.assertTrue(g['in'] and g['w'] >= 44 and g['h'] >= 44, g)
          self.tap(c, '#msg-menu [data-act="copy-text"]')
          c.wait_for(f"!({MENU})", timeout=3)
          want = body if m == mid else 'Mine to copy.'
          c.wait_for(f"navigator.clipboard.readText().then((t) => t.replace(/\\r\\n/g, '\\n') === {J(want)})", timeout=4)
          self.tap(c, name)
          c.wait_for(MENU, timeout=4)
          self.key(c, 'Escape', 27)
          c.wait_for(f"!({MENU})", timeout=3)
          self.assertTrue(self.at(c, name))
        self.clean(c)
    c = self.page()                                        # with a mouse, an agent's name stays plain text
    self.assertFalse(c.eval(f"!!document.querySelector({J(self.row(mid) + ' .msg-sender-btn')})"))

  # --- 6. accounts -----------------------------------------------------------------------------------------------

  def test_recent_emoji_belong_to_an_account_and_survive_signing_out(self):
    people = self.home.seed_guests()['people']
    mid = self.say('Recents.')
    proxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(proxy.close)
    c = Chrome().open_page(1440, 900)
    self.addCleanup(c.close)

    def sign_in(who, path):
      c.navigate(proxy.base + path)
      c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=10)
      self.board_signin(c, who, guest=who != 'owner')
      c.wait_for('!!S.board', timeout=12)
      self.open(c, self.cid)

    def recent():
      self.picker(c, mid)
      out = c.eval(f"[...document.querySelectorAll('{PICKER} [data-sec=\"Recent\"] .rp-cell')].map((b) => b.dataset.emoji)")
      tabs = c.eval(f"[...document.querySelectorAll('{PICKER} .rp-tabs button')].map((b) => b.textContent)")
      self.assertEqual(tabs[0] == 'Recent', bool(out), tabs)
      return out

    sign_in('owner', '/')
    self.assertEqual(recent(), [])
    self.click(c, self.cell(ROCKET))
    self.wait_given(mid, [(ROCKET, 'Owner')])
    recent()
    self.click(c, self.cell('☕'))
    c.wait_for(SHUT, timeout=3)
    self.assertEqual(recent(), ['☕', ROCKET], 'newest first')
    self.key(c, 'Escape', 27)
    # Signing out with the picker open takes it away; the next person starts with none; yours are still yours.
    self.picker(c, mid)
    self.board_signout(c)
    c.wait_for(f"!document.querySelector('#login').hidden && {SHUT}", timeout=8)
    sign_in('alice', '/guest')
    self.assertEqual(recent(), [])
    self.click(c, self.cell('🐛'))
    c.wait_for(SHUT, timeout=3)
    self.assertEqual(recent(), ['🐛'])
    self.key(c, 'Escape', 27)
    self.board_signout(c)
    c.wait_for("!document.querySelector('#login').hidden", timeout=8)
    sign_in('owner', '/')
    self.assertEqual(recent(), ['☕', ROCKET])
    self.assertEqual(sorted(k for k in c.eval('Object.keys(localStorage)') if k.startswith('lyra.rx.recent.')),
                     sorted(f'lyra.rx.recent.{i}' for i in (c.eval('viewer().id'), people['alice'][1]['principal_id'])))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task451JoinedE2E(Helpers, t335.Task335E2E):
  """A joined organization's chat (federation.js): the same button, picker and menu, acting on that organization."""
  key = t335.Task335E2E.key
  for _name in [n for n in dir(t335.Task335E2E) if n.startswith('test_')]:
    locals()[_name] = None                                 # the fixture only, not its tests
  del _name

  def test_react_menu_and_leaving_in_a_joined_chat(self):
    o = self.orgs('rx451', second=True)
    home, partner, second = o['home'], o['partner'], o['second']
    cid, cid2 = partner['e_proj']['conversation_id'], second['e_proj']['conversation_id']
    mid = self.same_mid(partner, second)
    _, sent = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'React to this one.'})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, o['partner_org'], cid)
    add = self.row(mid) + ' .msg-foot .rx-add'
    self.click(c, add)
    c.wait_for(OPEN, timeout=8)
    g = c.eval(BOX.replace("'#composer'", "'#ext-thread-view .ext-composer'"))
    self.assertTrue(g['box']['t'] >= 0 and g['box']['b'] <= g['comp'] and g['box']['r'] <= g['vw'], g)
    self.click(c, self.cell(ROCKET))
    c.wait_for(f"{SHUT} && document.querySelector({J(self.row(mid) + ' .rx-pill.is-mine')})?.textContent === '{ROCKET}1'", timeout=6)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector({J(add)})"))
    deadline = time.monotonic() + 6
    while not self.remote_reactions(partner, mid) and time.monotonic() < deadline:
      time.sleep(0.05)
    self.assertEqual([tuple(r) for r in self.remote_reactions(partner, mid)], [(partner['guest_pid'], ROCKET)])
    # From the menu: More opens the same picker, and Escape gives the message the keyboard.
    self.menu(c, mid)
    self.click(c, '.ext-msg-menu .rx-more')
    c.wait_for(f"{OPEN} && !document.querySelector('.ext-msg-menu')", timeout=4)
    self.assertEqual(c.eval(f"document.querySelector('{self.cell(ROCKET)}').getAttribute('aria-pressed')"), 'true')
    self.key(c, 'Escape', 27)
    c.wait_for(SHUT, timeout=3)
    self.assertTrue(c.eval(f"document.activeElement === document.querySelector({J(self.row(mid))})"))
    # It leaves with its thread: for another organization's chat, a chat at home, and another tab.
    # (Script clicks: a real one outside the picker would close it by itself.)
    there = f'#ext-orgs-sidebar .conv-row[data-ext-org="{o["second_org"]}"][data-ext-conv="{cid2}"] .conv-main'
    for go in (f"document.querySelector({J(there)}).click()", "setTab('projects')"):
      self.click(c, add)
      c.wait_for(OPEN, timeout=6)
      c.eval(go + '; true')
      c.wait_for(SHUT, timeout=6)
      c.eval("setTab('chats'); true")
      self.open_thread(c, o['partner_org'], cid)
    self.assertEqual(self.remote_reactions(second, mid), [])
    self.clean_console(c, extra=('/reactions/',))

  def test_a_phone_in_a_joined_chat(self):
    o = self.orgs('rx451p')
    home, partner = o['home'], o['partner']
    cid = partner['e_proj']['conversation_id']
    _, sent = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'Copy me from a phone.'})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    c.grant(home['base'], ['clipboardReadWrite', 'clipboardSanitizedWrite'])
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, o['partner_org'], cid)
    self.menu(c, mid, phone=True)
    self.assertEqual(c.eval("[...document.querySelectorAll('.ext-msg-menu .ctx-item')].map((b) => b.dataset.act)"),
                     ['reply', 'copy-text', 'mention-person', 'copy-id'])
    self.tap(c, '.ext-msg-menu [data-act="copy-text"]')
    c.wait_for("navigator.clipboard.readText().then((t) => t === 'Copy me from a phone.')", timeout=4)
    self.tap(c, self.row(mid) + ' .msg-foot .rx-add')
    c.wait_for(OPEN, timeout=8)
    g = c.eval(BOX)
    self.assertTrue(g['sheet'] and min(g['cells']) >= 44, g)
    c.tap(195, 60)                                         # the chat's header, above the sheet
    c.wait_for(SHUT, timeout=3)
    time.sleep(0.2)
    self.assertTrue(c.eval(f"document.querySelector({J(self.row(mid))}).getClientRects().length > 0"))
    self.clean_console(c, extra=('/reactions/',))


if __name__ == '__main__':
  unittest.main()
