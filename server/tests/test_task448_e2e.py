"""Task #448: on a touch screen, one tap is enough for every button in a widget's header.

iOS can drop the click of a tap if new controls appear between its press and that click. Chrome always sends the click, so
these tests look for the cause: while the finger is down nothing in the widgets or the Atrium may change, and the click
then does its work.
1. Phone, opened from the Atrium or from the chat: every header button, also with the More menu open. The card in full view
   never looks inactive, not even behind a comment list. Each button is 44 px or more, here and in 2.
2. Docked at the top (a tablet, or a phone held sideways) and full view. On a tablet held sideways also a window behind
   another, a full view behind a window, and a card in the chat. An abandoned press changes nothing.
3. No hover style reaches the header of a touch screen, and widgets.css keeps every one of them behind (hover: hover).
4. With a mouse all is as it was: hover looks, a press raises a window at once, a double click opens full view.
"""

import contextlib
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

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

J = json.dumps
HEADER = re.compile(r'\.lw-(head|tool|tl|comment-btn)\b')

# Every page: what changed in the widgets and the Atrium between a press and its click. Writes that change nothing are left out.
SPY = r"""(() => {
  const T = window.__tap = { down: false, changes: [], notified: 0, clicks: 0 };
  const AREA = '.lw-card, .lw-menu, #widget-stage, #atrium-bar, .atrium-pop';
  const name = (n) => n.nodeType === 1 ? n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') + [...n.classList].map((c) => '.' + c).join('') : n.nodeName;
  const take = (records) => { if (!T.down) return;
    const later = new Map();
    for (const r of records.slice().reverse()) {
      const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      let now = null;
      if (r.type === 'attributes') {
        const seen = later.get(r.target) || later.set(r.target, {}).get(r.target);
        now = r.attributeName in seen ? seen[r.attributeName] : r.target.getAttribute(r.attributeName);
        seen[r.attributeName] = r.oldValue;
        if (now === r.oldValue) continue;
      }
      if (el && el.closest(AREA)) T.changes.push([name(el), r.attributeName || r.type, r.oldValue, now]);
    } };
  const mo = new MutationObserver(take);
  mo.observe(document, { subtree: true, childList: true, attributes: true, attributeOldValue: true, characterData: true, characterDataOldValue: true });
  window.addEventListener('pointerdown', () => { mo.takeRecords(); Object.assign(T, { down: true, changes: [], notified: 0, clicks: 0 }); }, true);
  window.addEventListener('click', () => { take(mo.takeRecords()); T.down = false; T.clicks += 1; }, true);
})();"""
# The computed look of every part of one card's header.
LOOK = """((sel) => { const head = document.querySelector(sel + ' .lw-head'), out = {};
  const props = ['opacity', 'visibility', 'display', 'backgroundColor', 'color', 'borderTopColor', 'boxShadow', 'filter', 'fontWeight', 'width', 'height'];
  head.getAnimations({ subtree: true }).forEach((a) => a.finish());
  [head, ...head.querySelectorAll('*')].forEach((n, i) => { for (const part of ['', '::before', '::after']) { const s = getComputedStyle(n, part || null);
    if (!part || s.content !== 'none') out[i + ' ' + (n.getAttribute('aria-label') || n.getAttribute('class') || n.tagName) + part] = props.map((p) => s[p]).join(' | '); } });
  return out; })(%s)"""


def style_rules(css):
  """(selector, the at-rules around it) for every selector of a stylesheet."""
  css, stack, out, start = re.sub(r'/\*.*?\*/', '', css, flags=re.S), [], [], 0
  for m in re.finditer(r'[{};]', css):
    text, start = ' '.join(css[start:m.start()].split()), m.end()
    if m.group() == '{':
      if not text.startswith('@'):
        depth, part = 0, ''
        for ch in text + ',':
          depth += (ch == '(') - (ch == ')')
          if ch == ',' and not depth:
            out.append((part.strip(), list(stack)))
            part = ''
          else:
            part += ch
      stack.append(text)
    elif m.group() == '}':
      stack.pop()
  return out


class Task448StyleTests(unittest.TestCase):
  def test_every_header_hover_style_needs_a_pointer_that_can_hover(self):
    css = (TESTS.parent / 'lyra_server' / 'static' / 'widgets.css').read_text(encoding='utf-8')
    hovers = [(sel, around) for sel, around in style_rules(css) if ':hover' in sel and HEADER.search(sel)]
    self.assertGreaterEqual(len(hovers), 12, 'the header still has its hover styles')
    loose = [sel for sel, around in hovers if not any(re.fullmatch(r'@media ([^,]* and )?\(hover: hover\)', a) for a in around)]
    self.assertEqual(loose, [], 'put these inside @media (hover: hover)')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task448E2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.senders = [(m['handle'], cv['id']) for cv in self.home.owner.call('GET', '/api/v1/conversations')['conversations']
                    if cv['kind'] == 'owner_agent' for m in cv['members'] if m['handle'] in self.home.agents and m['handle'] != 'old']
    self.conv, self.c = {}, None
    self.addCleanup(lambda: self.c and self.c.close())

  # --- helpers ---------------------------------------------------------------------------------------------------

  def widgets(self, *titles):
    """Live widgets with one comment each, pinned in the Atrium."""
    for title in titles:
      handle, conv = self.senders[len(self.conv)]
      mid = self.home.agents[handle].call('POST', f'/api/v1/conversations/{conv}/widgets', {
        'html': f'<!doctype html><html><body style="height:700px"><p>{title} quoted phrase</p></body></html>',
        'mode': 'live', 'title': title, 'summary': title, 'height_hint': 200, 'public': {}})['message']['id']
      self.home.owner.call('POST', f'/api/v1/messages/{mid}/comments', {'quote_text': 'quoted phrase', 'anchor_kind': 'widget', 'body': 'A note'})
      self.conv[mid] = conv
    rev = self.home.owner.call('GET', '/api/v1/atrium')['rev']
    self.home.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': rev, 'ops': [{'op': 'pin', 'widget_message_id': m} for m in self.conv]})
    return list(self.conv)

  def page(self, width, height, touch=True, theme='light'):
    if self.c:
      self.c.close()
    c = self.c = Chrome().open_page(width, height, mobile=touch)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': SPY})
    name, _, value = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=20)
    c.eval('ensureWidgets().then((u) => { u.subscribeRuntimes(() => { if (window.__tap.down) window.__tap.notified += 1; }); return true; })')
    self.assertEqual(c.eval("matchMedia('(hover: none)').matches && matchMedia('(pointer: coarse)').matches"), touch)
    return c

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def button(self, mid, label):
    return f'{self.card(mid)} .lw-head button[aria-label={J(label)}]'

  def buttons(self, mid):
    return self.c.eval(f"[...document.querySelectorAll({J(self.card(mid) + ' .lw-head button')})].filter((b) => b.getClientRects().length).map((b) => b.getAttribute('aria-label'))")

  def matches(self, mid, selector):
    return self.c.eval(f'!!document.querySelector({J(self.card(mid))})?.matches({J(selector)})')

  def ready(self, mid):
    """Loaded, and holding the keyboard as every opened widget does."""
    self.c.wait_for(f'(() => {{ const e = document.querySelector({J(self.card(mid))}), w = e && e._lw; return !!(w && w.ready && e.dataset.state === "ready"); }})()', timeout=15)
    time.sleep(.3)

  def center(self, selector):
    p = self.c.eval(f"""(() => {{ const e = [...document.querySelectorAll({J(selector)})].find((n) => n.getClientRects().length); if (!e) return null;
      const r = e.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2, hit = document.elementFromPoint(x, y);
      return [x, y, !!hit && e.contains(hit)]; }})()""")
    self.assertTrue(p and p[2], f'{selector} is there and nothing covers it: {p}')
    return p[0], p[1]

  def touch(self, kind, *at):
    self.c.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [{'x': at[0], 'y': at[1]}] if at else []})

  def tap(self, selector):
    """A finger: down long enough for any timer the press started to run, then up."""
    self.touch('touchStart', *self.center(selector))
    time.sleep(.12)
    self.touch('touchEnd')
    self.c.wait_for('!window.__tap.down', timeout=3)

  def quiet_tap(self, selector):
    self.tap(selector)
    got = self.c.eval('window.__tap')
    self.assertEqual((got['clicks'], got['notified'], got['changes']), (1, 0, []), f'nothing may change before the click of {selector}')

  def finger_sized(self, mid):
    """Every header button is at least 44 px each way and in line with the first."""
    off = self.c.eval(f"""(() => {{ const all = [...document.querySelectorAll({J(self.card(mid) + ' .lw-head button')})].filter((b) => b.getClientRects().length);
      const box = all.map((b) => b.getBoundingClientRect()), line = (r) => r.top + r.height / 2;
      return all.map((b, i) => [b.getAttribute('aria-label'), Math.round(box[i].width), Math.round(box[i].height), Math.round(line(box[i]) - line(box[0]))])
        .filter(([, w, h, y]) => w < 44 || h < 44 || y); }})()""")
    self.assertEqual(off, [], 'too small, or out of line')

  def open_from_atrium(self, mid):
    tile = f'#atrium-bar [data-at-mid="{mid}"]'
    if self.c.eval(f'!document.querySelector({J(tile)})'):          # a small screen has one launcher, which opens a sheet or a list
      self.tap('#atrium-bar [data-at-overflow="1"]')
      tile = f'#atrium-drawer-sheet [data-at-mid="{mid}"], .atrium-pop [data-at-mid="{mid}"]'
      self.c.wait_for(f'!!document.querySelector({J(tile)})', timeout=5)
      time.sleep(.3)
    self.tap(tile)
    self.ready(mid)

  def show_in_chat(self, mid, part):
    c, sel = self.c, f'#messages {self.card(mid)}'
    c.eval(f'openConv({self.conv[mid]}, {{ user: true }}), true')
    c.wait_for(f'S.msgsConvId === {self.conv[mid]} && !!document.querySelector({J(sel)})', timeout=15)
    # Task #475: < 640px inline widgets render as native cards with zero inline iframe until opened in Full View.
    if not c.eval(f'document.querySelector({J(sel)}).classList.contains("is-phone-card")'):
      self.ready(mid)
    c.eval(f"""(() => {{ const mid = (n) => {{ const r = n.getBoundingClientRect(); return r.top + r.height / 2; }}, m = document.querySelector('#messages');
      m.scrollTop += mid(document.querySelector({J(sel + ' ' + part)})) - mid(m); return true; }})()""")
    time.sleep(.2)

  def open_from_chat(self, mid):
    self.show_in_chat(mid, '.lw-showall')
    self.tap(f'{self.card(mid)} .lw-showall')
    self.c.wait_for(f"document.querySelector({J(self.card(mid))}).matches('.is-expanded')", timeout=5)
    self.ready(mid)

  def acted(self, mid, label):
    """What each button is for has happened."""
    want = {
      'More': "!!document.querySelector('.lw-menu')",
      '1 comment': "[...document.querySelectorAll('.float-shell')].some((n) => n.getClientRects().length && n.textContent.includes('A note'))",
      'Minimize widget': f"document.querySelector({J(self.card(mid))}).matches('.is-minimized')",
      'Close widget': f"!document.querySelector({J('#widget-stage ' + self.card(mid))})",
      'Close full view': f"!document.querySelector({J(self.card(mid) + '.is-expanded')})",
      'Open full view': f"document.querySelector({J(self.card(mid))}).matches('.is-expanded')",
      'Collapse dock': f"document.querySelector({J(self.card(mid))}).matches('.is-dock.is-min')",
    }[label]
    self.c.wait_for(want, timeout=5)

  def put_away(self, *mids):
    """Back to no open widget, menu or comment list."""
    if self.c.eval("!!document.querySelector('.lw-menu')"):
      self.tap('.lw-card.has-menu .lw-title')
    self.c.eval(f"""(() => {{ document.querySelectorAll('.float-shell').forEach((s) => s.querySelector('[aria-label^="Close"]')?.click());
      for (const mid of {J(mids)}) {{ const w = document.querySelector(`.lw-card[data-widget-mid="${{mid}}"]`)?._lw;
        if (w && w.staged) widgetsUI.closeRuntime(mid); else if (w && w.expanded) w.closeBtn.click(); }}
      return true; }})()""")
    self.c.wait_for("!document.querySelector('.lw-menu, #widget-stage .lw-card, .lw-card.is-expanded')", timeout=5)
    if self.c.eval("document.documentElement.dataset.chatThread === '1'"):
      self.tap('#conv-back')
      self.c.wait_for("document.documentElement.dataset.chatThread !== '1'", timeout=5)

  @contextlib.contextmanager
  def case(self, *mids, **what):
    """One subtest, which leaves nothing open for the next even when it fails."""
    with self.subTest(**what):
      try:
        yield
      finally:
        self.put_away(*mids)

  # --- 1. phone --------------------------------------------------------------------------------------------------

  def every_button(self, mid, open_it, labels):
    for label in labels:
      with self.case(mid, button=label, how=open_it.__name__):
        open_it(mid)
        self.assertEqual(self.buttons(mid), labels)
        self.finger_sized(mid)
        self.quiet_tap(self.button(mid, label))
        self.acted(mid, label)

  def test_01_phone_every_header_button_acts_on_the_first_tap(self):
    mid, = self.widgets('Notes')
    self.page(390, 844)
    self.every_button(mid, self.open_from_atrium, ['More', '1 comment', 'Minimize widget', 'Close widget'])
    self.every_button(mid, self.open_from_chat, ['More', '1 comment', 'Minimize widget', 'Close full view'])

  def test_02_phone_full_view_never_looks_inactive_and_no_press_redraws_the_atrium(self):
    mid, = self.widgets('Notes')
    c = self.page(390, 844)
    self.open_from_atrium(mid)
    self.assertTrue(self.matches(mid, '.is-expanded.is-focused:not(.is-unfocused)'))
    # Any part of the card, not only its buttons.
    self.tap(self.card(mid) + ' .lw-title')
    self.assertEqual((c.eval('window.__tap.notified'), c.eval("window.__tap.changes.filter((x) => x[0].includes('atrium'))")), (0, []))
    # The keyboard is in the comment list, the widget behind it keeps its look, and the next tap finds nothing to repaint.
    self.quiet_tap(self.button(mid, '1 comment'))
    self.acted(mid, '1 comment')
    self.assertTrue(c.eval("!!document.activeElement.closest('.float-shell')"))
    self.assertTrue(self.matches(mid, '.is-focused:not(.is-unfocused)'))
    self.put_away(mid)
    # Opened without the keyboard, as a restore can.
    c.eval(f'widgetsUI.openRuntime({mid}, {{ convId: {self.conv[mid]}, focus: false }}).then(() => true)')
    self.ready(mid)
    self.assertTrue(self.matches(mid, '.is-expanded.is-focused:not(.is-unfocused)'))
    self.quiet_tap(self.button(mid, 'Minimize widget'))
    self.acted(mid, 'Minimize widget')

  def test_03_an_open_menu_waits_for_the_click_too(self):
    mid, = self.widgets('Notes')
    c = self.page(390, 844)
    for label in ('More', '1 comment', 'Minimize widget', 'Close widget'):
      with self.case(mid, button=label):
        self.open_from_atrium(mid)
        self.quiet_tap(self.button(mid, 'More'))
        self.acted(mid, 'More')
        time.sleep(.1)
        self.quiet_tap(self.button(mid, label))
        c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
        if label != 'More':
          self.acted(mid, label)
    # A tap anywhere else still closes the menu at the press.
    self.open_from_atrium(mid)
    self.tap(self.button(mid, 'More'))
    self.acted(mid, 'More')
    time.sleep(.1)
    self.touch('touchStart', *self.center(self.card(mid) + ' .lw-title'))
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)
    self.touch('touchEnd')

  # --- 2. touch tablet -------------------------------------------------------------------------------------------

  def test_04_docked_at_the_top_and_full_view(self):
    mid, = self.widgets('Notes')
    for width, height in ((820, 1180), (844, 390)):
      with self.subTest(width=width, height=height):
        self.page(width, height)
        self.every_button(mid, self.open_from_atrium, ['More', 'Collapse dock', 'Close widget'])
        self.every_button(mid, self.open_from_chat, ['More', '1 comment', 'Close full view'])

  def two_windows(self, left, right):
    for mid, x, y in ((left, 60, 130), (right, 620, 330)):
      self.c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', {J(J({'x': x, 'y': y, 'w': 420, 'h': 300}))}), true")
      self.open_from_atrium(mid)

  def test_05_tablet_held_sideways_a_window_behind_another(self):
    back, front = self.widgets('Notes', 'Timer')
    self.page(1180, 820)
    for label in ('More', '1 comment', 'Close widget', 'Minimize widget', 'Open full view'):
      with self.case(front, back, button=label):
        self.two_windows(back, front)
        self.assertTrue(self.matches(back, '.is-unfocused:not(.is-top-card)'))
        self.finger_sized(back)
        self.quiet_tap(self.button(back, label))
        self.acted(back, label)
        if label in ('More', '1 comment', 'Open full view'):
          self.assertTrue(self.matches(back, '.is-top-card') and self.matches(front, '.is-unfocused:not(.is-top-card)'), 'the click raised the window')
          self.assertEqual(self.matches(back, '.is-focused'), label != '1 comment', 'only the comment list takes the keyboard away')
    with self.case(front, back, button='More', by='stylus'):
      self.two_windows(back, front)
      x, y = self.center(self.button(back, 'More'))
      for kind in ('mousePressed', 'mouseReleased'):
        self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1, 'pointerType': 'pen'})
        time.sleep(.12)
      self.assertEqual(self.c.eval('[window.__tap.clicks, window.__tap.notified, window.__tap.changes]'), [1, 0, []])
      self.acted(back, 'More')

  def test_06_tablet_held_sideways_full_view_and_the_chat(self):
    full, over = self.widgets('Notes', 'Timer')
    c = self.page(1180, 820)
    for label in ('More', '1 comment', 'Minimize widget', 'Close widget'):
      with self.case(over, full, button=label, where='full view behind a window'):
        self.two_windows(over, full)
        self.quiet_tap(self.button(full, 'Open full view'))
        self.acted(full, 'Open full view')
        c.eval(f'widgetsUI.openRuntime({over}, {{ convId: {self.conv[over]} }}).then(() => true)')      # as its Atrium key does
        c.wait_for(f"document.querySelector({J(self.card(over))}).matches('.is-focused.is-top-card')", timeout=5)
        self.assertTrue(self.matches(full, '.is-expanded.is-unfocused'))
        self.finger_sized(full)
        self.quiet_tap(self.button(full, label))
        self.acted(full, label)
    for label in ('More', 'Open full view'):
      with self.case(over, full, button=label, where='a card in the chat'):
        self.two_windows(full, over)
        c.eval(f'widgetsUI.closeRuntime({full}), true')
        self.show_in_chat(full, '.lw-head')
        c.eval(f'widgetsUI.focusRuntime({over}, {{ focus: true }}), true')
        self.assertTrue(self.matches(over, '.is-focused'))
        self.quiet_tap(self.button(full, label))
        self.acted(full, label)
        self.assertTrue(self.matches(over, '.is-unfocused'))

  def test_07_an_abandoned_press_changes_nothing_and_holds_nothing_back(self):
    back, front = self.widgets('Notes', 'Timer')
    c = self.page(1180, 820)
    self.two_windows(back, front)
    x, y = self.center(self.button(back, 'Close widget'))
    self.touch('touchStart', x, y)
    time.sleep(.05)
    self.touch('touchMove', x + 90, y + 160)
    time.sleep(.05)
    self.touch('touchEnd')
    time.sleep(.3)
    self.assertEqual(c.eval('[window.__tap.clicks, window.__tap.notified, window.__tap.changes]'), [0, 0, []])
    self.assertTrue(self.matches(back, '.is-unfocused') and self.matches(front, '.is-focused'))
    # A press the browser takes back (a scroll, a system gesture) lets the next focus change through at once.
    self.touch('touchStart', x, y)
    self.touch('touchCancel')
    c.eval(f"document.querySelector({J(self.button(back, 'More'))}).focus(), true")
    self.assertTrue(self.matches(back, '.is-focused.is-top-card'))

  # --- 3. no hover on touch ----------------------------------------------------------------------------------------

  def looks(self, mid):
    """The header's look at rest, and with the pointer over each of its controls."""
    c, sel, out = self.c, self.card(mid), {}
    top = c.send('DOM.getDocument', {'depth': 0})['root']['nodeId']
    for label in [None] + self.buttons(mid):
      over = [] if label is None else [self.button(mid, label), sel + ' .lw-head', sel + ' .lw-tl']
      nodes = [c.send('DOM.querySelector', {'nodeId': top, 'selector': s})['nodeId'] for s in over]
      for state in (['hover'], []):
        for node in nodes:
          c.send('CSS.forcePseudoState', {'nodeId': node, 'forcedPseudoClasses': state})
        if state:
          out[label] = c.eval(LOOK % J(sel))
    return out

  def test_08_hover_styles_reach_a_mouse_and_never_a_touch_screen(self):
    back, front = self.widgets('Notes', 'Timer')
    for width, height, touch, theme in ((820, 1180, True, 'light'), (1180, 820, True, 'light'), (1180, 820, True, 'dark'),
                                        (1440, 900, False, 'light'), (1440, 900, False, 'dark')):
      with self.subTest(width=width, touch=touch, theme=theme):
        c = self.page(width, height, touch=touch, theme=theme)
        c.send('DOM.enable')
        c.send('CSS.enable')
        for mid in (back, front):
          c.eval(f'ensureWidgets().then((u) => u.openRuntime({mid}, {{ convId: {self.conv[mid]}, skipAnim: true }})).then(() => true)')
          self.ready(mid)
        for mid in (back, front) if width >= 960 else (front,):          # docked at the top, only one is on screen
          seen = self.looks(mid)
          self.assertEqual(len(seen), 6 if width >= 960 else 4)
          changed = [label for label in seen if label and seen[label] != seen[None]]
          self.assertEqual(changed, [] if touch else [label for label in seen if label], 'the front window' if mid == front else 'the window behind')

  # --- 4. a mouse, as before ---------------------------------------------------------------------------------------

  def mouse(self, kind, x, y, count=1):
    self.c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'none' if kind == 'mouseMoved' else 'left',
                                             'buttons': int(kind == 'mousePressed'), 'clickCount': 0 if kind == 'mouseMoved' else count})

  def test_09_mouse_hover_press_and_double_click_are_unchanged(self):
    back, front = self.widgets('Notes', 'Timer')
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(1440, 900, touch=False, theme=theme)
        for mid, x, y in ((back, 90, 160), (front, 800, 380)):
          c.eval(f"localStorage.setItem('lyra.widgets.floatRect.v1:local:{mid}', {J(J({'x': x, 'y': y, 'w': 420, 'h': 300}))}), true")
          c.eval(f'ensureWidgets().then((u) => u.openRuntime({mid}, {{ convId: {self.conv[mid]}, skipAnim: true }})).then(() => true)')
          self.ready(mid)
        # The symbols in the three window buttons show while the pointer is over them, also on the window behind.
        symbols = f"[...document.querySelectorAll({J(self.card(back) + ' .lw-tl-g')})].filter((g) => getComputedStyle(g).opacity === '1').length"
        self.mouse('mouseMoved', 720, 860)
        c.wait_for(f'{symbols} === 0', timeout=3)
        x, y = self.center(self.button(back, 'Minimize widget'))
        self.mouse('mouseMoved', x, y)
        c.wait_for(f'{symbols} === 3', timeout=3)
        self.assertTrue(self.matches(back, '.is-unfocused'), 'pointing at a window does not raise it')
        # The press raises the window; the button acts at the release.
        self.mouse('mousePressed', x, y)
        self.assertTrue(self.matches(back, '.is-focused.is-top-card') and self.matches(front, '.is-unfocused'))
        self.assertFalse(self.matches(back, '.is-minimized'))
        self.mouse('mouseReleased', x, y)
        c.wait_for(f"document.querySelector({J(self.card(back))}).matches('.is-minimized')", timeout=3)
        # A double click on the title opens full view and leaves it again.
        for state in ('.is-expanded', '.is-floating'):
          x, y = self.center(self.card(front) + ' .lw-title')
          for count in (1, 2):
            self.mouse('mousePressed', x, y, count)
            self.mouse('mouseReleased', x, y, count)
          c.wait_for(f"document.querySelector({J(self.card(front))}).matches({J(state)})", timeout=3)
          time.sleep(.6)


if __name__ == '__main__':
  unittest.main()
