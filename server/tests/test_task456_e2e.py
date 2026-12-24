"""Task #456 in real headless Chrome: a chat's Widgets menu, with the static widgets someone added to it.

- A static widget is in the list only once someone puts it there: from its header, its menu, or out again from the list.
- One list: every live widget first, then the static ones, newest first in each, five to a page. A page may hold both.
- Each row says Live, Floating, Minimized or Static. Headings and a separator show only where a chat has both kinds.
- The same list in DM, Task and Project chats: the W dialog, the desktop submenu and the phone sheet, for members and Guests.
- A static widget floats on a click, and Shift+Enter or the arrow button shows its message, however old it is.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from cdp import Chrome  # noqa: E402
import test_task360_e2e as t360  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task437_bridge_e2e as t437  # noqa: E402

J = json.dumps
HTML = '<!doctype html><html><head><title>%s</title></head><body><p>%s</p></body></html>'
SHOTS = os.environ.get('LYRA_SHOTS_456')
# What the dialog shows: its heading count, each section with its rows as "name: badge", and the page.
DIALOG = """(() => { const m = document.querySelector('.lw-live-menu[role=dialog]'), t = (n) => n ? n.textContent : null; return {
  title: t(m.querySelector('.lw-live-title')), count: t(m.querySelector('.lw-live-count')),
  heads: [...m.querySelectorAll('.lw-live-sec')].map((h) => [...h.children].map(t).join(' ')),
  lists: [...m.querySelectorAll('.lw-live-list')].map((l) => l.getAttribute('aria-label')),
  rows: [...m.querySelectorAll('.lw-live-row')].map((r) => t(r.querySelector('.lw-live-name')) + ': ' + t(r.querySelector('.lw-sub-state'))),
  page: m.querySelector('.lw-live-foot').hidden ? null : t(m.querySelector('.lw-live-page')) }; })()"""
# What a short list shows, in order: rows, separators and the last button.
SHORT = """[...document.querySelectorAll('%s > *')].map((n) => n.classList.contains('ctx-sep') ? '-' : n.classList.contains('lw-sub-item')
  ? n.querySelector('.lw-sub-name').textContent + ': ' + n.querySelector('.lw-sub-state').textContent : (n.querySelector('span') || n).textContent)"""
EMPTY = 'No widgets listed here yet', 'Live widgets are listed automatically. To list a static one, choose \u201cAdd to chat widgets\u201d in its menu.'
SUBMENU, SHEET = SHORT % '#lw-widgets-submenu', SHORT % '#conv-ov-widgets-list'


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task456E2E(unittest.TestCase):
  page = t437.Task437BridgeE2E.page
  open_conv = t437.Task437BridgeE2E.open_conv
  card = t437.Task437BridgeE2E.card
  click = board_click = t437.Task437BridgeE2E.board_click
  board_signin = t437.Task437BridgeE2E.board_signin
  guest_page = t437.Task437BridgeE2E.guest_page

  def setUp(self):
    t437.Task437BridgeE2E.setUp(self)
    self.dm, self.task, self.project = self.home.conv['dario'], self.home.task_conv, self.home.project_conv
    # More widgets than one sender may upload in a minute: the cap is not what these tests are about.
    lift = mock.patch.object(self.home.app, '_check_widget_upload_limits', lambda *a, **k: None)
    lift.start()
    self.addCleanup(lift.stop)

  # --- helpers -----------------------------------------------------------------------------------------------------

  def send(self, conv, mode, *titles, listed=True):
    """Oldest first; returns the message ids in the same order. Static ones are put in the list unless told not to."""
    out = []
    for title in titles:
      body = {'html': HTML % (title, title), 'mode': mode, 'title': title, 'summary': title, 'height_hint': 120}
      body.update({'public': {}} if mode == 'live' else {'quick_listed': listed})
      out.append(self.dario.call('POST', f'/api/v1/conversations/{conv}/widgets', body)['message']['id'])
    return out

  def chat(self, conv, n):
    for i in range(n):
      self.dario.call('POST', f'/api/v1/conversations/{conv}/messages', {'body': f'Note {i + 1}'})

  def key(self, c, key, vk, code=None, shift=False, text=None):
    down = {'type': 'keyDown', 'key': key, 'code': code or key, 'windowsVirtualKeyCode': vk, 'modifiers': 8 if shift else 0}
    c.send('Input.dispatchKeyEvent', dict(down, **({'text': text} if text else {})))
    c.send('Input.dispatchKeyEvent', dict(down, type='keyUp'))

  def press_w(self, c):
    c.eval("document.activeElement && document.activeElement.blur(); true")
    self.key(c, 'w', 87, 'KeyW', text='w')
    self.loaded(c)

  def loaded(self, c):
    c.wait_for("!!document.querySelector('.lw-live-menu[role=dialog] :is(.lw-live-row, .lw-live-empty:not(:empty), .lw-live-err)')"
               " && !/Loading/.test(document.querySelector('.lw-live-menu').textContent)", timeout=8)

  def leave(self, c):
    self.key(c, 'Escape', 27)
    c.wait_for("!document.querySelector('.lw-live-menu')", timeout=4)

  def submenu(self, c):
    c.eval("document.querySelector('#conv-header :is(.conv-face-btn, .task-badge-btn)').dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true, cancelable: true })), true")
    c.wait_for("!!document.querySelector('#conv-overflow-menu:not([hidden]) [data-act=widgets]')", timeout=5)
    self.pill = c.eval("document.querySelector('#conv-overflow-menu [data-act=widgets] .ctx-count').textContent")
    self.click(c, '#conv-overflow-menu [data-act=widgets]')
    c.wait_for("!!document.querySelector('#lw-widgets-submenu [data-act=all-widgets]')", timeout=8)

  def sheet(self, c):
    self.click(c, '#conv-header .conv-overflow-btn')
    c.wait_for("!!document.querySelector('#conv-overflow-menu.is-sheet [data-act=widgets]')", timeout=5)
    self.click(c, '#conv-overflow-menu [data-act=widgets]')
    c.wait_for("!!document.querySelector('#conv-ov-widgets-list [data-act=all-widgets]')", timeout=8)

  def walk(self, c):
    """Every page of the open dialog, from the first, through the Next button."""
    pages = [c.eval(DIALOG)]
    while c.eval("!!document.querySelector('.lw-live-pg[data-dir=next]:not(:disabled)')"):
      before = pages[-1]['page']
      self.click(c, '.lw-live-pg[data-dir=next]')
      c.wait_for(f"document.querySelector('.lw-live-page')?.textContent !== {J(before)}", timeout=5)
      pages.append(c.eval(DIALOG))
    return pages

  def fail_once(self, c, part, status=500, body='{}'):
    """The next request whose address holds `part` fails in the browser."""
    c.eval("(() => { const real = window.fetch; window.fetch = function (u) { if (String(u && u.url || u).includes(%s)) { window.fetch = real;"
           " return Promise.resolve(new Response(%s, { status: %d, headers: { 'Content-Type': 'application/json' } })); }"
           " return real.apply(this, arguments); }; return true; })()" % (J(part), J(body), status))

  def listed(self, mid):
    return self.dario.call('GET', f'/api/v1/messages/{mid}/widget')['quick_listed']

  def put(self, mid, listed):
    """Someone else, somewhere else, changes the list."""
    return self.dario.call('POST', f'/api/v1/messages/{mid}/widget/quick-list', {'listed': listed})

  def toggle(self, c, mid):
    """The header button of a card: whether it shows, what it says and whether it is on."""
    return c.eval(f"(() => {{ const b = document.querySelector({J(self.card(mid) + ' .lw-list-btn')}); return b && b.getClientRects().length"
                  " ? [b.getAttribute('aria-label'), b.dataset.tip, b.getAttribute('aria-pressed')] : null; })()")

  def drawn(self, c, conv, *mids):
    self.open_conv(c, conv)
    for mid in mids:
      c.wait_for(f"!!document.querySelector({J(self.card(mid) + ' .lw-tools')})", timeout=10)
    c.eval(f"document.querySelector({J(self.card(mids[-1]))}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.3)

  def more(self, c, mid):
    """Opens the widget's own menu; returns what its list item says, or None."""
    self.click(c, f'{self.card(mid)} .lw-head button[aria-label^="More"]')
    c.wait_for("!!document.querySelector('.lw-menu [role^=menuitem], .lw-menu button')", timeout=5)
    return c.eval("document.querySelector('.lw-menu [data-lw-act=quick-list]')?.textContent.trim() || null")

  def toast(self, c, text):
    c.wait_for(f"[...document.querySelectorAll('.toast')].some((t) => t.textContent.includes({J(text)}))", timeout=5)

  def shot(self, c, name):
    if SHOTS:
      time.sleep(.3)
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  # --- in the list or not ----------------------------------------------------------------------------------------------

  def test_a_static_widget_is_listed_only_once_someone_adds_it(self):
    self.send(self.task, 'live', 'Board')
    first, second = self.send(self.task, 'static', 'Chart 1', 'Chart 2', listed=False)
    c = self.page()
    self.drawn(c, self.task, first, second)
    off, on = ['Show in chat widgets', 'Add to chat widgets', 'false'], ['Show in chat widgets', 'Remove from chat widgets', 'true']
    self.assertEqual((self.toggle(c, first), self.toggle(c, second)), (off, off))
    self.press_w(c)
    self.assertEqual(c.eval(DIALOG)['rows'], ['Board: Live'])
    self.leave(c)
    self.submenu(c)
    self.assertEqual((self.pill, c.eval(SUBMENU)), ('1', ['Board: Live', '-', 'All widgets']))
    c.eval('closeConvOverflowMenu(false); true')
    # One click on its header puts it in both lists, for everyone and for good.
    self.click(c, self.card(second) + ' .lw-list-btn')
    self.toast(c, 'Added to chat widgets')
    self.assertEqual((self.toggle(c, first), self.toggle(c, second), self.listed(second)), (off, on, True))
    self.press_w(c)
    self.assertEqual((c.eval(DIALOG)['rows'], c.eval(DIALOG)['heads']), (['Board: Live', 'Chart 2: Static'], ['Live 1', 'Static 1']))
    self.leave(c)
    self.submenu(c)
    self.assertEqual((self.pill, c.eval(SUBMENU)), ('2', ['Board: Live', '-', 'Chart 2: Static', '-', 'All widgets']))
    c.eval('closeConvOverflowMenu(false); true')
    c.navigate(self.proxy.base + '/')
    c.wait_for('!!S.board', timeout=12)
    self.drawn(c, self.task, first, second)
    self.assertEqual((self.toggle(c, first), self.toggle(c, second)), (off, on))
    self.press_w(c)
    self.assertEqual(c.eval(DIALOG)['rows'], ['Board: Live', 'Chart 2: Static'])
    self.leave(c)
    # Its menu does the same, and so does the header of its window.
    self.assertEqual(self.more(c, second), 'Remove from chat widgets')
    self.click(c, '.lw-menu [data-lw-act=quick-list]')
    self.toast(c, 'Removed from chat widgets')
    self.assertEqual((self.toggle(c, second), self.listed(second)), (off, False))
    c.eval(f"widgetsUI.openRuntime({second}, {{ convId: {self.task}, title: 'Chart 2' }}); true")
    c.wait_for(f"document.querySelector({J(self.card(second))}).classList.contains('is-floating')", timeout=8)
    time.sleep(.5)
    self.assertEqual(self.toggle(c, second), off)
    self.click(c, self.card(second) + ' .lw-list-btn')
    c.wait_for(f"document.querySelector({J(self.card(second) + ' .lw-list-btn')}).getAttribute('aria-pressed') === 'true'", timeout=5)
    self.assertEqual(self.more(c, second), 'Remove from chat widgets')
    self.key(c, 'Escape', 27)
    self.assertEqual(c.console_problems(), [])

  def test_another_device_follows_at_once(self):
    self.send(self.task, 'live', 'Board')
    a, b = self.send(self.task, 'static', 'Chart 1', 'Chart 2', listed=False)
    c = self.page()
    self.drawn(c, self.task, a, b)
    pressed = f"document.querySelector({J(self.card(a) + ' .lw-list-btn')}).getAttribute('aria-pressed') === '%s'"
    self.press_w(c)
    self.put(a, True)
    c.wait_for("document.querySelectorAll('.lw-live-row').length === 2", timeout=5)
    c.wait_for(pressed % 'true', timeout=3)
    # The keyboard stays on its row while others come and go around it.
    self.key(c, 'ArrowDown', 40)
    self.key(c, 'ArrowRight', 39)
    self.key(c, 'ArrowRight', 39)
    at = "[document.activeElement.dataset.mid, document.activeElement.classList.contains('lw-live-unlist'), document.activeElement.classList.contains('lw-live-jump')]"
    self.assertEqual(c.eval(at), [str(a), False, True])
    self.put(b, True)
    c.wait_for("document.querySelectorAll('.lw-live-row').length === 3", timeout=5)
    self.assertEqual((c.eval(DIALOG)['rows'], c.eval(at)), (['Board: Live', 'Chart 2: Static', 'Chart 1: Static'], [str(a), False, True]))
    self.put(a, False)
    c.wait_for("document.querySelectorAll('.lw-live-row').length === 2", timeout=5)
    c.wait_for(pressed % 'false', timeout=3)
    self.assertEqual(c.eval(at), [str(b), False, False])                     # its row went: the one that took its place
    self.leave(c)
    self.submenu(c)
    self.key(c, 'ArrowDown', 40)
    self.assertEqual(c.eval('document.activeElement.dataset.mid'), str(b))
    self.put(a, True)
    c.wait_for("document.querySelectorAll('#lw-widgets-submenu .lw-sub-item').length === 3", timeout=5)
    self.assertEqual((c.eval(SUBMENU), c.eval('document.activeElement.dataset.mid')),
                     (['Board: Live', '-', 'Chart 2: Static', 'Chart 1: Static', '-', 'All widgets'], str(b)))
    self.assertEqual(c.eval("document.querySelector('#conv-overflow-menu [data-act=widgets] .ctx-count').textContent"), '3')
    c.eval('closeConvOverflowMenu(false); true')
    # The board read the message again meanwhile, and holds a newer copy than the card: the count follows all the same.
    c.eval(f"window.__old = S.msgs.find((m) => m.id === {b}); invalidate({{ convDirtyId: {b} }}); true")
    c.wait_for(f"S.msgs.find((m) => m.id === {b}) !== window.__old", timeout=5)
    self.put(b, False)
    c.wait_for(f"document.querySelector({J(self.card(b) + ' .lw-list-btn')}).getAttribute('aria-pressed') === 'false'", timeout=5)
    self.submenu(c)
    self.assertEqual(self.pill, '2')
    c.eval('closeConvOverflowMenu(false); true')
    self.put(b, True)
    # A change in a chat that is not open shows when it opens.
    self.open_conv(c, self.dm)
    self.put(a, False)
    time.sleep(.5)
    self.drawn(c, self.task, a, b)
    self.assertEqual((self.toggle(c, a)[2], self.toggle(c, b)[2]), ('false', 'true'))
    self.assertEqual(c.console_problems(), [])

  def test_remove_from_the_dialog_by_mouse_and_keyboard(self):
    board, = self.send(self.task, 'live', 'Board')
    mids = self.send(self.task, 'static', *[f'Chart {i}' for i in range(1, 7)])
    c = self.page()
    self.drawn(c, self.task, mids[-1])
    self.press_w(c)
    got = c.eval("[...document.querySelectorAll('.lw-live-row')].map((r) => [...r.querySelectorAll('.lw-live-jump')].map((b) => b.getAttribute('aria-label')))")
    self.assertEqual(got[0], [got[0][0]])                                    # a live one cannot be taken out
    self.assertEqual([r[0] for r in got[1:]], [f'Remove Chart {i} from this list' for i in (6, 5, 4, 3)])
    self.assertEqual({len(r) for r in got[1:]}, {2})
    self.click(c, f'.lw-live-unlist[data-mid="{mids[4]}"]')
    self.toast(c, 'Removed from chat widgets')
    c.wait_for(f"!document.querySelector('.lw-live-row [data-mid=\"{mids[4]}\"]')", timeout=5)
    self.assertEqual((c.eval(DIALOG)['rows'][1:], c.eval(DIALOG)['count'], self.listed(mids[4])), ([f'Chart {i}: Static' for i in (6, 4, 3, 2)], '6', False))
    self.assertEqual(c.eval('document.activeElement.dataset.mid'), str(mids[3]))
    # On page 2 the last one goes: page 1 shows. The keyboard is still in the list all the way to the empty one.
    self.key(c, 'PageDown', 34)
    c.wait_for("document.querySelector('.lw-live-page').textContent === '2 / 2'", timeout=5)
    c.eval("document.querySelector('.lw-live-item').focus(); true")
    self.key(c, 'ArrowRight', 39)
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for("document.querySelector('.lw-live-foot').hidden && document.querySelectorAll('.lw-live-row').length === 5", timeout=5)
    self.dario.call('PATCH', f'/api/v1/messages/{board}/widget', {'expected_rev': 1, 'ended': True})
    self.leave(c)
    self.press_w(c)
    for left in (3, 2, 1, 0):
      self.key(c, 'ArrowRight', 39)
      self.assertTrue(c.eval("document.activeElement.classList.contains('lw-live-unlist')"))
      self.key(c, 'Enter', 13, text='\r')
      c.wait_for(f"document.querySelectorAll('.lw-live-row').length === {left}", timeout=5)
      time.sleep(.2)
      self.assertTrue(c.eval("document.querySelector('.lw-live-menu').contains(document.activeElement)"))
    self.assertEqual(c.eval("[...document.querySelectorAll('.lw-live-empty p')].map((p) => p.textContent)"), list(EMPTY))
    self.shot(c, 'empty-desktop-light')
    self.leave(c)
    self.submenu(c)
    self.assertEqual(c.eval("[...document.querySelector('#lw-widgets-submenu .lw-sub-empty').children].map((n) => n.textContent)"), list(EMPTY))
    self.assertTrue(c.eval("document.querySelector('#conv-overflow-menu [data-act=widgets] .ctx-count').hidden"))
    self.assertEqual(c.console_problems(), [])

  def test_a_refusal_and_a_late_answer_never_show_what_is_not_so(self):
    a, b = self.send(self.task, 'static', 'Chart 1', 'Chart 2', listed=False)
    c = self.page()
    self.drawn(c, self.task, a, b)
    self.fail_once(c, '/widget/quick-list', 429, J({'error': 'quick_list_rate', 'detail': 'Too many changes. Try again in a minute.'}))
    self.click(c, self.card(a) + ' .lw-list-btn')
    c.wait_for("!!document.querySelector('.toast')", timeout=5)
    self.assertEqual((self.toggle(c, a)[2], self.listed(a)), ('false', False))
    # Added here, and taken out elsewhere before the answer is back: the answer is older than what came since.
    c.eval("(() => { const real = window.fetch; window.fetch = async function (u) { const res = await real.apply(this, arguments);"
           " if (String(u && u.url || u).includes('/widget/quick-list')) { window.fetch = real; await new Promise((r) => { window.__let = r; }); } return res; }; return true; })()")
    self.click(c, self.card(b) + ' .lw-list-btn')
    c.wait_for('!!window.__let', timeout=5)
    c.wait_for(f"document.querySelector({J(self.card(b) + ' .lw-list-btn')}).getAttribute('aria-pressed') === 'true'", timeout=5)
    self.put(b, False)
    c.wait_for(f"document.querySelector({J(self.card(b) + ' .lw-list-btn')}).getAttribute('aria-pressed') === 'false'", timeout=5)
    c.eval('window.__let(), true')
    time.sleep(.5)
    self.assertEqual((self.toggle(c, b)[2], self.listed(b)), ('false', False))
    # Events missed while the connection was away: an open window reads its state again and falls in line.
    c.eval(f"widgetsUI.openRuntime({a}, {{ convId: {self.task}, title: 'Chart 1' }}); true")
    c.wait_for(f"document.querySelector({J(self.card(a))}).classList.contains('is-floating')", timeout=8)
    c.eval("widgetsUI.onEvent = ((real) => function (type, d) { return type === 'widget' ? undefined : real.apply(this, arguments); })(widgetsUI.onEvent); true")
    self.put(a, True)
    time.sleep(.4)
    self.assertEqual(self.toggle(c, a)[2], 'false')
    c.eval('widgetsUI.connection(false); widgetsUI.connection(true); true')
    c.wait_for(f"document.querySelector({J(self.card(a) + ' .lw-list-btn')}).getAttribute('aria-pressed') === 'true'", timeout=8)

  def test_who_can_and_where_it_shows(self):
    self.home.seed_guests()
    live, = self.send(self.task, 'live', 'Board')
    chart, = self.send(self.task, 'static', 'Chart', listed=False)
    c = self.page()
    self.drawn(c, self.task, live, chart)
    self.assertIsNone(self.toggle(c, live))                                  # live ones are always in the list
    self.assertIsNone(self.more(c, live))
    self.key(c, 'Escape', 27)
    g = self.guest_page('alice')
    self.drawn(g, self.task, live, chart)
    self.assertEqual((self.toggle(g, chart), self.more(g, chart)), (None, None))
    self.key(g, 'Escape', 27)
    self.press_w(g)
    self.assertEqual(g.eval(DIALOG)['rows'], ['Board: Live'])
    self.put(chart, True)
    g.wait_for("document.querySelectorAll('.lw-live-row').length === 2", timeout=5)
    self.assertFalse(g.eval("!!document.querySelector('.lw-live-unlist')"))
    self.dario.call('PATCH', f'/api/v1/messages/{live}/widget', {'expected_rev': 1, 'ended': True})
    self.put(chart, False)
    g.wait_for("!!document.querySelector('.lw-live-empty p')", timeout=5)
    self.assertEqual(g.eval("document.querySelector('.lw-live-empty').textContent"), 'No widgets listed here yetWidgets listed in this chat will appear here.')
    # A narrow window and a phone leave it to the menu, and a wider one brings it back.
    self.assertIsNotNone(self.toggle(c, chart))
    for width, there in ((620, False), (390, False), (1200, True)):
      c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False})
      time.sleep(.5)
      self.assertEqual(c.eval(f"!document.querySelector({J(self.card(chart) + ' .lw-list-btn')}).hidden"), there, width)
      if width == 620:                                             # on a phone the card is wide enough in Full View, and still leaves it out
        c.eval(f"widgetsUI.openRuntime({chart}, {{ convId: {self.task}, title: 'Chart' }}); true")
        c.wait_for(f"document.querySelector({J(self.card(chart))}).classList.contains('is-expanded')", timeout=8)
        time.sleep(.3)
        self.assertIsNone(self.toggle(c, chart))
        c.eval(f"widgetsUI.closeRuntime({chart}); true")
        c.wait_for(f"!document.querySelector({J(self.card(chart))})?.classList.contains('is-expanded')", timeout=5)
    c.eval(f"widgetsUI.openRuntime({chart}, {{ convId: {self.task}, title: 'Chart' }}); true")
    c.wait_for(f"document.querySelector({J(self.card(chart))}).classList.contains('is-floating')", timeout=8)
    for width, there in ((340, False), (420, True)):      # one side of 380 px and the other
      self.resize_to(c, chart, width)
      self.assertEqual(self.toggle(c, chart) is not None, there, width)
      self.assertEqual(self.more(c, chart), 'Add to chat widgets')
      self.key(c, 'Escape', 27)

  def resize_to(self, c, mid, width):
    """Drags the corner of a window until it is about that wide."""
    time.sleep(.6)                                                 # opened windows glide into place
    x, y, w = c.eval(f"(() => {{ const k = document.querySelector({J(self.card(mid))}), g = k.querySelector('.lw-grip').getBoundingClientRect(); return [g.left + g.width / 2, g.top + g.height / 2, k.offsetWidth]; }})()")
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    for i in range(1, 9):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + (width - w) * i / 8, 'y': y, 'button': 'left', 'buttons': 1})
      time.sleep(.02)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + width - w, 'y': y, 'button': 'left', 'clickCount': 1})
    time.sleep(.5)
    self.assertLess(abs(c.eval(f"document.querySelector({J(self.card(mid))}).offsetWidth") - width), 12)

  def test_a_phone_uses_the_widgets_own_menu(self):
    self.send(self.task, 'live', 'Board')
    chart, = self.send(self.task, 'static', 'Chart', listed=False)
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(390, 844, theme)
        self.drawn(c, self.task, chart)
        self.assertIsNone(self.toggle(c, chart))
        self.assertEqual(self.more(c, chart), 'Add to chat widgets')
        self.shot(c, f'phone-menu-{theme}')
        self.assertGreaterEqual(c.eval("document.querySelector('.lw-menu [data-lw-act=quick-list]').getBoundingClientRect().height"), 44)
        self.click(c, '.lw-menu [data-lw-act=quick-list]')
        self.toast(c, 'Added to chat widgets')
        self.sheet(c)
        self.assertEqual(c.eval(SHEET), ['Board: Live', '-', 'Chart: Static', 'All widgets'])
        # The open sheet follows another device too.
        self.put(chart, False)
        c.wait_for("document.querySelectorAll('#conv-ov-widgets-list .lw-sub-item').length === 1", timeout=5)
        self.assertEqual(c.console_problems(), [])
        c.close()

  def test_the_button_is_big_enough_and_reads_in_both_themes(self):
    chart, = self.send(self.dm, 'static', 'Chart', listed=False)
    for touch, theme in ((False, 'light'), (False, 'dark'), (True, 'light')):
      with self.subTest(touch=touch, theme=theme):
        self.put(chart, False)
        c = self.page(1180, 820, theme)
        if touch:
          c.send('Emulation.setDeviceMetricsOverride', {'width': 1180, 'height': 820, 'deviceScaleFactor': 1, 'mobile': True})
          c.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
          c.wait_for("matchMedia('(pointer: coarse)').matches", timeout=5)
        self.drawn(c, self.dm, chart)
        look = f"""(() => {{ const b = document.querySelector({J(self.card(chart) + ' .lw-list-btn')}), r = b.getBoundingClientRect(), s = getComputedStyle(b.querySelector('path')), h = b.closest('.lw-head').getBoundingClientRect();
          const cv = document.createElement('canvas').getContext('2d', {{ willReadFrequently: true }});
          const rgb = (col, on) => {{ cv.fillStyle = on || '#000'; cv.fillRect(0, 0, 1, 1); cv.fillStyle = col; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data].slice(0, 3); }};
          const lum = (p) => p.map((v) => {{ v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }}).reduce((t, v, i) => t + v * [.2126, .7152, .0722][i], 0);
          const under = (n) => {{ for (; n; n = n.parentElement) {{ const g = getComputedStyle(n).backgroundColor; if (!/, 0\)$|transparent/.test(g)) return g; }} return '#fff'; }};
          const a = lum(rgb(s.color, under(b))), z = lum(rgb(under(b)));
          return {{ w: Math.round(r.width), h: Math.round(r.height), filled: s.fill !== 'none', ratio: (Math.max(a, z) + .05) / (Math.min(a, z) + .05), inHead: r.top >= h.top - .5 && r.bottom <= h.bottom + .5,
            wide: document.documentElement.scrollWidth > innerWidth }}; }})()"""
        for place in ('chat', 'window'):
          if place == 'window':
            c.eval(f"widgetsUI.openRuntime({chart}, {{ convId: {self.dm}, title: 'Chart' }}); true")
            c.wait_for(f"document.querySelector({J(self.card(chart))}).classList.contains('is-floating')", timeout=8)
            time.sleep(.6)
          for on in (False, True):
            self.put(chart, on)
            c.wait_for(f"document.querySelector({J(self.card(chart) + ' .lw-list-btn')}).getAttribute('aria-pressed') === '{str(on).lower()}'", timeout=5)
            time.sleep(.3)
            got = c.eval(look)
            self.assertEqual((got['filled'], got['inHead'], got['wide']), (on, True, False), (place, got))
            self.assertGreaterEqual(min(got['w'], got['h']), 44 if touch and place == 'window' else 28, (place, got))
            if touch and place == 'chat':                          # 44 px for a finger, and in line with its neighbours
              self.assertEqual(c.eval(f"""(() => {{ const b = document.querySelector({J(self.card(chart) + ' .lw-list-btn')}), r = b.getBoundingClientRect(), n = b.parentElement.querySelector('.lw-tool.expand, .lw-tool:not([hidden]):not(.lw-list-btn)').getBoundingClientRect();
                const at = (x, y) => b.contains(document.elementFromPoint(x, y)); return [at(r.right - 43, r.top + r.height / 2), at(r.right - 43, r.top - 6), at(r.right - 1, r.bottom + 6), Math.round(r.top - n.top)]; }})()"""), [True, True, True, 0])
            self.assertGreaterEqual(got['ratio'], 3, (place, got))
            self.shot(c, f"button-{place}-{'touch' if touch else 'mouse'}-{theme}-{'on' if on else 'off'}")
        c.close()

  # --- the dialog ----------------------------------------------------------------------------------------------------

  def test_live_first_then_static_on_every_page(self):
    """Each step adds widgets to one chat. Newer static widgets never push a live one back, wherever a page is cut."""
    live, static = [], []
    c = self.page()
    self.open_conv(c, self.task)
    self.press_w(c)
    self.assertEqual(c.eval("document.querySelector('.lw-live-menu').textContent"), 'Widgets' + ''.join(EMPTY))
    self.leave(c)
    for add_live, add_static in ((0, 2), (3, 0), (0, 7), (4, 0), (3, 0)):    # 0+2, 3+2, 3+9, 7+9, 10+9
      names = [f'Live {len(live) + i + 1}' for i in range(add_live)], [f'Static {len(static) + i + 1}' for i in range(add_static)]
      self.send(self.task, 'live', *names[0])
      self.send(self.task, 'static', *names[1])
      live, static = names[0][::-1] + live, names[1][::-1] + static
      both = bool(live and static)
      want = [f'{n}: Live' for n in live] + [f'{n}: Static' for n in static]
      with self.subTest(live=len(live), static=len(static)):
        self.press_w(c)
        pages = self.walk(c)
        self.assertEqual([p['rows'] for p in pages], [want[i:i + 5] for i in range(0, len(want), 5)])
        self.assertEqual([p['page'] for p in pages], [f'{i + 1} / {len(pages)}' for i in range(len(pages))] if len(pages) > 1 else [None])
        for p in pages:
          kinds = [k for k in ('Live', 'Static') if any(r.endswith(': ' + k) for r in p['rows'])]
          self.assertEqual((p['title'], p['count']), ('Widgets', str(len(want))))
          self.assertEqual(p['lists'], [k + ' widgets' for k in kinds])
          self.assertEqual(p['heads'], [f"{k} {len(live if k == 'Live' else static)}" for k in kinds] if both else [])
        # And back again with the keyboard, onto the same pages.
        for p in reversed(pages[:-1]):
          self.key(c, 'PageUp', 33)
          c.wait_for(f"document.querySelector('.lw-live-page').textContent === {J(p['page'])}", timeout=5)
          self.assertEqual(c.eval(DIALOG), p)
        self.leave(c)
    self.assertEqual(c.console_problems(), [])

  def test_the_same_menu_in_every_kind_of_chat(self):
    self.send(self.dm, 'live', 'Old live')
    self.send(self.dm, 'static', *[f'Chart {i}' for i in range(1, 7)])
    self.send(self.task, 'live', 'Only live')
    self.send(self.project, 'static', 'Only static')
    c = self.page()
    want = {self.dm: ['Old live: Live', 'Chart 6: Static', 'Chart 5: Static', 'Chart 4: Static', 'Chart 3: Static'],
            self.task: ['Only live: Live'], self.project: ['Only static: Static']}
    for conv, rows in want.items():
      with self.subTest(conv=conv):
        self.open_conv(c, conv)
        self.press_w(c)
        got = c.eval(DIALOG)
        self.assertEqual((got['rows'], got['heads']), (rows, ['Live 1', 'Static 6'] if conv == self.dm else []))
        self.leave(c)
    # The DM has a button of its own, and the chat list's menu opens the same dialog for a chat that is not open.
    self.open_conv(c, self.dm)
    self.assertEqual(c.eval("(() => { const b = document.querySelector('#conv-header .conv-widgets-btn'); return [b.getAttribute('aria-label'), b.dataset.tip, b.getAttribute('aria-keyshortcuts')]; })()"),
                     ['Widgets', 'Widgets (W)', 'W'])
    self.click(c, '#conv-header .conv-widgets-btn')
    self.loaded(c)
    self.assertEqual(c.eval(DIALOG)['rows'], want[self.dm])
    self.leave(c)
    c.eval(f"document.querySelector('.conv-row[data-conv-id=\"{self.dm}\"] .conv-main')"
           ".dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 120, clientY: 300 })), true")
    c.wait_for("!!document.querySelector('#conv-menu:not([hidden]) [data-act=live-widgets]')", timeout=5)
    self.assertEqual(c.eval("document.querySelector('#conv-menu [data-act=live-widgets]').textContent"), 'Widgets')
    self.click(c, '#conv-menu [data-act=live-widgets]')
    self.loaded(c)
    self.assertEqual(c.eval(DIALOG)['rows'], want[self.dm])

  def test_a_page_that_emptied_and_a_read_that_failed(self):
    mids = self.send(self.task, 'live', *[f'Live {i}' for i in range(1, 7)])
    c = self.page()
    self.open_conv(c, self.task)
    self.press_w(c)
    self.assertEqual(c.eval(DIALOG)['page'], '1 / 2')
    # The only widget of page 2 ends before anyone turns to it: the page that is left shows, not an empty one.
    self.dario.call('PATCH', f'/api/v1/messages/{mids[2]}/widget', {'expected_rev': 1, 'ended': True})
    self.click(c, '.lw-live-pg[data-dir=next]')
    c.wait_for("document.querySelector('.lw-live-foot').hidden", timeout=5)
    got = c.eval(DIALOG)
    self.assertEqual((got['rows'], got['count']), ([f'Live {i}: Live' for i in (6, 5, 4, 2, 1)], '5'))
    self.leave(c)
    self.send(self.task, 'static', 'Chart')
    self.fail_once(c, 'mode=all')
    self.press_w(c)
    self.assertEqual(c.eval("document.querySelector('.lw-live-body').textContent"), 'Could not load widgets.Retry')
    self.click(c, '.lw-live-retry')
    c.wait_for("document.querySelectorAll('.lw-live-row').length === 5", timeout=5)
    self.assertEqual(c.eval(DIALOG)['count'], '6')

  def test_live_widgets_that_arrive_while_paging_move_the_static_ones(self):
    self.send(self.task, 'live', *[f'Live {i}' for i in range(1, 6)])
    self.send(self.task, 'static', *[f'Static {i}' for i in range(1, 12)])
    c = self.page()
    self.open_conv(c, self.task)
    self.press_w(c)
    self.key(c, 'PageDown', 34)
    c.wait_for("document.querySelector('.lw-live-page').textContent === '2 / 4'", timeout=5)
    self.assertEqual(c.eval(DIALOG)['rows'], [f'Static {i}: Static' for i in range(11, 6, -1)])
    # Page 3 now starts at another static widget than the last read told: the rows still match the new order.
    self.send(self.task, 'live', *[f'Late {i}' for i in range(1, 6)])
    self.key(c, 'PageDown', 34)
    c.wait_for("document.querySelector('.lw-live-page').textContent === '3 / 5'", timeout=5)
    got = c.eval(DIALOG)
    self.assertEqual((got['rows'], got['heads'], got['count']), ([f'Static {i}: Static' for i in range(11, 6, -1)], ['Static 11'], '21'))

  # --- opening and finding a widget ------------------------------------------------------------------------------------

  def test_a_static_widget_floats_minimizes_and_is_found_in_the_chat(self):
    old, = self.send(self.task, 'static', 'Old chart')
    self.chat(self.task, 60)                                       # far above the messages the page loads
    self.send(self.task, 'live', 'Board')
    c = self.page()
    self.open_conv(c, self.task)
    self.assertFalse(c.eval(f"S.msgs.some((m) => m.id === {old})"))
    self.press_w(c)
    self.click(c, f'.lw-live-item[data-mid="{old}"]')
    c.wait_for(f"document.querySelector({J(self.card(old))})?.classList.contains('is-floating')", timeout=8)
    # Both open or closed, it stays among the static ones; its badge follows the window.
    self.press_w(c)
    self.assertEqual(c.eval(DIALOG)['rows'], ['Board: Live', 'Old chart: Floating'])
    self.assertEqual(c.eval(DIALOG)['heads'], ['Live 1', 'Static 1'])
    self.leave(c)
    c.eval(f"widgetsUI.minimizeRuntime({old}); true")
    self.press_w(c)
    self.assertEqual(c.eval(DIALOG)['rows'][1], 'Old chart: Minimized')
    self.click(c, f'.lw-live-item[data-mid="{old}"]')
    c.wait_for(f"!document.querySelector({J(self.card(old))}).classList.contains('is-minimized')", timeout=5)
    c.eval(f"widgetsUI.closeRuntime({old}); true")
    seen = f"document.querySelector('.msg.is-jump-target')?.dataset.msgId === '{old}'"
    for how in ('button', 'Shift+Enter'):
      with self.subTest(how=how):
        self.open_conv(c, self.dm)
        self.open_conv(c, self.task)
        self.press_w(c)
        if how == 'button':
          self.click(c, f'.lw-live-jump:not(.lw-live-unlist)[data-mid="{old}"]')
        else:
          self.key(c, 'ArrowDown', 40)
          self.assertEqual(c.eval("document.activeElement.dataset.mid"), str(old))
          self.key(c, 'Enter', 13, shift=True)
        c.wait_for(seen, timeout=10)
        self.assertFalse(c.eval("!!document.querySelector('.lw-live-menu')"))
        c.wait_for("!document.querySelector('.is-jump-target')", timeout=12)
    self.assertEqual(c.console_problems(), [])

  # --- the short lists -------------------------------------------------------------------------------------------------

  def test_the_submenu_fills_up_with_static_widgets(self):
    self.send(self.project, 'live', 'Board 1', 'Board 2')
    charts = self.send(self.project, 'static', *[f'Chart {i}' for i in range(1, 6)])
    self.send(self.task, 'static', 'Lonely')
    self.owner.call('POST', '/api/v1/atrium/ops', {'expected_rev': self.owner.call('GET', '/api/v1/atrium')['rev'],
                    'ops': [{'op': 'pin', 'widget_message_id': charts[-1], 'label': 'Chart 5', 'icon_ref': 'glyph:spark:teal'}]})
    c = self.page()
    self.open_conv(c, self.project)
    c.eval("ensureWidgets(); callAtrium(1, 'sync'); true")
    c.wait_for('(atriumUI?.getState().layout?.items?.length || 0) === 1', timeout=8)
    self.submenu(c)
    self.assertEqual(self.pill, '7')                                # static ones on the page count before the first read too
    self.assertEqual(c.eval(SUBMENU), ['Board 2: Live', 'Board 1: Live', '-', 'Chart 5: Static', 'Chart 4: Static', 'Chart 3: Static', '-', 'All widgets (7)…'])
    self.assertEqual(c.eval("[...document.querySelectorAll('#lw-widgets-submenu .lw-sub-tile')].map((t) => t.dataset.tone || null)"), [None, None, 'teal', None, None])   # pinned in the Atrium
    self.shot(c, 'submenu-light')
    # The arrows step over the line between the two kinds.
    for want in ('Board 1', 'Chart 5'):
      self.key(c, 'ArrowDown', 40)
      self.assertEqual(c.eval("document.activeElement.querySelector('.lw-sub-name')?.textContent"), want)
    self.key(c, 'Enter', 13, text='\r')
    c.wait_for(f"document.querySelector({J(self.card(charts[-1]))})?.classList.contains('is-floating')", timeout=8)
    self.submenu(c)
    self.assertEqual(c.eval(SUBMENU)[3], 'Chart 5: Floating')
    self.click(c, '#lw-widgets-submenu [data-act=all-widgets]')
    self.loaded(c)
    self.assertEqual((c.eval(DIALOG)['count'], c.eval(DIALOG)['page']), ('7', '1 / 2'))
    self.leave(c)
    # Five live ones leave no room, yet the count still tells about the rest. One kind alone needs no line.
    self.send(self.project, 'live', 'Board 3', 'Board 4', 'Board 5')
    self.submenu(c)
    self.assertEqual(c.eval(SUBMENU), [f'Board {i}: Live' for i in (5, 4, 3, 2, 1)] + ['-', 'All widgets (10)…'])
    self.assertEqual(c.eval("document.querySelector('#conv-overflow-menu [data-act=widgets] .ctx-count').textContent"), '10')
    c.eval('closeConvOverflowMenu(false); true')
    self.open_conv(c, self.task)
    self.submenu(c)
    self.assertEqual(c.eval(SUBMENU), ['Lonely: Static', '-', 'All widgets'])

  def test_phone_sheet_and_dialog(self):
    self.send(self.task, 'live', 'A live board with a name far too long for one line on any phone')
    charts = self.send(self.task, 'static', *[f'Chart {i} with a name far too long for one line on any phone' for i in range(1, 6)])
    for width, theme in ((390, 'light'), (320, 'dark')):
      with self.subTest(width=width, theme=theme):
        c = self.page(width, 844, theme)
        self.open_conv(c, self.task)
        self.sheet(c)
        got = c.eval(SHEET)
        self.assertEqual([x if ':' not in x else x.split(' ')[0] + ':' + x.rsplit(':', 1)[1] for x in got],
                         ['A: Live', '-'] + ['Chart: Static'] * 4 + ['All widgets (6)…'])
        ring = "(() => { const s = getComputedStyle(document.querySelector('#conv-ov-widgets-list .is-%s .lw-sub-dot')); return [s.backgroundColor !== 'rgba(0, 0, 0, 0)', s.boxShadow !== 'none']; })()"
        self.assertEqual((c.eval(ring % 'live'), c.eval(ring % 'static')), ([True, False], [False, True]))   # a full dot and an empty ring
        self.shot(c, f'sheet-{width}-{theme}')
        self.click(c, '#conv-ov-widgets-list [data-act=all-widgets]')
        self.loaded(c)
        self.shot(c, f'dialog-{width}-{theme}')
        size = c.eval("""(() => { const m = document.querySelector('.lw-live-menu'), r = m.getBoundingClientRect(), box = (s) => [...m.querySelectorAll(s)].map((n) => n.getBoundingClientRect());
          return { inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight, wide: document.documentElement.scrollWidth > innerWidth || m.scrollWidth > m.clientWidth,
            rows: Math.min(...box('.lw-live-item').map((b) => b.height)), jump: Math.min(...box('.lw-live-jump').map((b) => Math.min(b.width, b.height))),
            name: Math.min(...box('.lw-live-name').map((b) => b.width)), page: Math.min(...box('.lw-live-pg').map((b) => b.height)) }; })()""")
        self.assertEqual((size['inside'], size['wide']), (True, False), size)
        self.assertGreaterEqual(min(size['rows'], size['jump'], size['page']), 44, size)
        self.assertGreaterEqual(size['name'], 90, size)
        self.assertEqual([r.rsplit(': ', 1)[1] for r in c.eval(DIALOG)['rows']], ['Live'] + ['Static'] * 4)
        self.click(c, f'.lw-live-item[data-mid="{charts[-1]}"]')
        c.wait_for(f"!!document.querySelector({J(self.card(charts[-1]))})?.matches('.is-floating, .is-expanded')", timeout=8)
        self.assertEqual(c.console_problems(), [])
        c.close()

  def test_a_guest_sees_both_kinds(self):
    self.home.seed_guests()
    self.send(self.task, 'live', 'Board')
    chart, = self.send(self.task, 'static', 'Chart')
    g = self.guest_page('alice')
    self.open_conv(g, self.task)
    self.press_w(g)
    self.assertEqual(g.eval(DIALOG)['rows'], ['Board: Live', 'Chart: Static'])
    self.leave(g)
    self.submenu(g)
    self.assertEqual(g.eval(SUBMENU), ['Board: Live', '-', 'Chart: Static', '-', 'All widgets'])
    self.click(g, f'#lw-widgets-submenu .lw-sub-item[data-mid="{chart}"]')
    g.wait_for(f"document.querySelector({J(self.card(chart))})?.classList.contains('is-floating')", timeout=8)

  # --- looks -------------------------------------------------------------------------------------------------------------

  def test_badges_read_in_both_themes_without_colour(self):
    self.send(self.dm, 'live', 'Board 1', 'Board 2')
    self.send(self.dm, 'static', 'Chart 1', 'Chart 2', 'Chart 3', 'Chart 4')
    for theme in ('light', 'dark'):
      with self.subTest(theme=theme):
        c = self.page(theme=theme)
        self.open_conv(c, self.dm)
        self.click(c, '#conv-header .conv-widgets-btn')
        self.loaded(c)
        self.shot(c, f'dialog-desktop-{theme}')
        # members.css has the same badge for the phone sheet. A DM can open this dialog before that file is there.
        c.eval("[...document.styleSheets].filter((s) => /members\\.css/.test(s.href || '')).forEach((s) => { s.disabled = true; }); true")
        look = c.eval("""(() => { const cv = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
          const rgb = (col, on) => { cv.fillStyle = on || '#000'; cv.fillRect(0, 0, 1, 1); cv.fillStyle = col; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data].slice(0, 3); };
          const lum = (p) => p.map((v) => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }).reduce((s, v, i) => s + v * [.2126, .7152, .0722][i], 0);
          const bg = getComputedStyle(document.querySelector('.lw-live-menu')).backgroundColor;
          const ratio = (n) => { const a = lum(rgb(getComputedStyle(n).color, bg)), b = lum(rgb(bg)); return (Math.max(a, b) + .05) / (Math.min(a, b) + .05); };
          const dot = (k) => { const s = getComputedStyle(document.querySelector('.lw-live-menu .lw-sub-state.is-' + k + ' .lw-sub-dot')); return [s.backgroundColor !== 'rgba(0, 0, 0, 0)', s.boxShadow !== 'none']; };
          return { text: Math.min(...[...document.querySelectorAll('.lw-live-menu :is(.lw-sub-state, .lw-live-sec, .lw-live-sub)')].map(ratio)), live: dot('live'), still: dot('static'),
            gap: Math.min(...[...document.querySelectorAll('.lw-live-row')].map((r) => r.querySelector('.lw-live-jump').getBoundingClientRect().left - r.querySelector('.lw-sub-state').getBoundingClientRect().right)) }; })()""")
        self.assertGreaterEqual(look['text'], 4.5, look)
        self.assertEqual((look['live'], look['still']), ([True, False], [False, True]), look)   # a full dot and an empty ring
        self.assertGreaterEqual(look['gap'], 0, look)
        c.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task456JoinedOrgE2E(unittest.TestCase):
  _j = t360.Task360JoinedOrgE2E
  setUpClass = _j.__dict__['setUpClass']
  board_click, board_point, _click_and_wait_reload = _j.board_click, _j.board_point, _j._click_and_wait_reload
  _start_tls_server, _stop_server, _setup_partner_org = _j._start_tls_server, _j._stop_server, _j._setup_partner_org
  _login_chrome_owner, orgs, open_thread, go = _j._login_chrome_owner, _j.orgs, _j.open_thread, _j.go
  del _j

  def test_a_joined_orgs_widget_has_no_toggle(self):
    o = self.orgs('list')
    home, partner = o['home'], o['partner']
    cid = partner['e_proj']['conversation_id']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': HTML % ('Partner', 'Partner'), 'mode': 'static', 'title': 'Partner chart', 'summary': 'A chart', 'height_hint': 140, 'quick_listed': True})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.go(c, o['partner_org'], cid)
    card = f'#ext-thread-view .lw-card[data-widget-mid="{sent["message"]["id"]}"]'
    c.wait_for(f"document.querySelector({J(card)})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, card + ' .lw-run')
    c.wait_for(f"document.querySelector({J(card)})?.dataset.state === 'ready'", timeout=12)
    self.assertTrue(c.eval(f"document.querySelector({J(card + ' .lw-list-btn')}).hidden"))
    self.board_click(c, card + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu .ctx-item')", timeout=3)
    self.assertFalse(c.eval("!!document.querySelector('.lw-menu [data-lw-act=quick-list]')"))


if __name__ == '__main__':
  unittest.main()
