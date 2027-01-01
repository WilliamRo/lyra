"""Task #461 in real headless Chrome: a widget's line in the Owner's desktop header (LyraWidget.island).

1. A widget describes its line as data. Nothing shows until the Owner turns it on, and then it also shows with the widget
   closed, after a reload, with the clock running. It never costs a network call while it is off.
2. The opened card: arrow keys, Escape, clicks outside; Tab stays put, Ctrl+K still searches. Text that changes under a
   press or the focus takes neither away.
3. Saving: the first change at once, then one every 5 s at most; a phone that is locked sends what still waits.
4. Lines from code a Guest wrote, from ended widgets, or made after reading local files are not shown or not saved.
5. Room: the apps never move or leave for a line. When they fill the row, Search becomes an icon, and that depends only on
   the window, the pinned apps and which widgets are on.
"""

import itertools
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.events import ApiError  # noqa: E402
import test_task422_phase1_e2e as t422  # noqa: E402
import test_task437_bridge_e2e as t437  # noqa: E402  (module import: its TestCases do not run twice)
import test_task444_e2e as t444  # noqa: E402

J = json.dumps
SHOTS = os.environ.get('TASK461_SHOT_DIR')
HTML = """<!doctype html><html><head><title>%s</title></head><body style="margin:0;height:160px"><button id="b">Hi</button>
<script>
  window.code = (p) => p.then((r) => (r === undefined ? 'ok' : r), (e) => e.code);
  const first = %s;
  if (first && LyraWidget.island) window.__boot = code(LyraWidget.island.set(first));
</script></body></html>"""
# The header as drawn: each line's text from left to right, and whether anything lies over anything else.
SEEN = """(() => { const box = (n) => n.getBoundingClientRect(), bar = document.getElementById('atrium-line');
  if (!bar) return null;
  return [...bar.querySelectorAll('.atrium-line-item')].map((b) => [...b.children].map((x) => x.textContent || (x.className.includes('ring') ? '(ring)' : '(icon)')).join(' ')); })()"""
CARD = """(() => { const c = document.getElementById('atrium-line-card'); return c && { title: c.querySelector('h3').textContent,
  rows: [...c.querySelectorAll('.atrium-line-row')].map((r) => [r.tagName, ...[...r.children].filter((x) => !x.hidden).map((x) => x.textContent)].join('|')),
  note: c.querySelector('.atrium-line-foot > span').textContent, at: document.activeElement.textContent }; })()"""
# Every request to the header bar from here on.
SPY = """(() => { const real = window.fetch; window.__bar = []; window.fetch = function (i, o) { const u = String(i && i.url || i);
  if (/atrium\\/bar/.test(u)) window.__bar.push([(o && o.method) || 'GET', o && o.body ? JSON.parse(o.body) : null, !!(o && o.keepalive), performance.now()]);
  return real.apply(this, arguments); }; return true; })()"""


def words(text, **extra):
  return {'v': 1, 'frames': [dict({'icon': 'checklist', 'text': text}, **extra)]}


def clock_line(**extra):
  return dict({'v': 1, 'frames': [{'lead': [{'day': 'short'}], 'text': [{'clock': 'hms'}], 'short': {'text': [{'clock': 'hms'}]},
                                   'min': {'text': [{'clock': 'hm'}]}}],
               'rows': [{'text': 'London', 'end': [{'clock': 'hm', 'zone': 'Europe/London'}]}]}, **extra)


def ms(seconds=0):
  return int((time.time() + seconds) * 1000)


class _Line:
  """Helpers for the header line, on top of either board fixture."""

  def island(self, c, title, call):
    return self.frame(c, title, f'code(LyraWidget.island.{call})')

  def seen(self, c, want=None, timeout=8):
    if want is None:
      return c.eval(SEEN)
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = c.eval(SEEN)
      if got == want:
        return got
      time.sleep(.1)
    self.assertEqual(got, want)

  def bar(self, who=None):
    return (who or self.owner).call('GET', '/api/v1/atrium')['bar']['items']

  def saved(self, mid, want, timeout=9):
    """Wait until the server keeps this for the widget: a stored text, None for an empty line, 'off'."""
    end, got = time.time() + timeout, None
    while time.time() < end:
      item = next((i for i in self.bar() if i['message_id'] == mid), None)
      got = 'off' if item is None else item['doc'] and ''.join(p if isinstance(p, str) else '?' for p in item['doc']['frames'][0]['text'])
      if got == want:
        return item
      time.sleep(.1)
    self.assertEqual(got, want)

  def turn_on(self, mid, doc=None):
    return self.owner.call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': doc} if doc else {})

  def key(self, c, name, mods=0, **extra):
    codes = {'Enter': 13, 'Escape': 27, 'Tab': 9, 'ArrowLeft': 37, 'ArrowUp': 38, 'ArrowRight': 39, 'ArrowDown': 40, 'Home': 36, 'End': 35, 'k': 75}
    base = {'key': name, 'code': 'KeyK' if name == 'k' else name, 'windowsVirtualKeyCode': codes[name], 'modifiers': mods}
    c.send('Input.dispatchKeyEvent', dict(base, type='rawKeyDown', **extra))
    if name == 'Enter':
      c.send('Input.dispatchKeyEvent', {'type': 'char', 'text': '\r', 'key': 'Enter'})
    c.send('Input.dispatchKeyEvent', dict(base, type='keyUp'))

  def at(self, c, selector):
    return c.eval(f"(() => {{ const r = document.querySelector({J(selector)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")

  def mouse(self, c, kind, at):
    c.send('Input.dispatchMouseEvent', dict({'type': kind, 'x': at[0], 'y': at[1]}, **({} if kind == 'mouseMoved' else {'button': 'left', 'clickCount': 1})))

  def tap_line(self, c, mid):
    at = self.at(c, f'[data-at-line="{mid}"]')
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      self.mouse(c, kind, at)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task461E2E(_Line, unittest.TestCase):
  page = t437.Task437BridgeE2E.page
  open_conv = t437.Task437BridgeE2E.open_conv
  card = t437.Task437BridgeE2E.card
  ready = t437.Task437BridgeE2E.ready
  show = t437.Task437BridgeE2E.show
  frame = t437.Task437BridgeE2E.frame
  until = t437.Task437BridgeE2E.until
  press = t437.Task437BridgeE2E.press
  widget = t437.Task437BridgeE2E.widget
  click = board_click = t437.Task437BridgeE2E.board_click
  guest_page = t437.Task437BridgeE2E.guest_page
  board_signin = t437.Task437BridgeE2E.board_signin
  seed_opfs_stubs = t437.Task437BridgeE2E.seed_opfs_stubs

  def setUp(self):
    t437.Task437BridgeE2E.setUp(self)
    self.me = self.owner_id

  def talker(self, title, line=None, **extra):
    return self.widget(HTML % (title, J(line)), title, **extra)

  def reload(self, c):
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)

  def menu(self, c, mid):
    """Open the widget's own menu and return what its header entry says, or None."""
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    self.click(c, self.card(mid) + ' [aria-haspopup=menu]')
    c.wait_for("!!document.querySelector('[role=menu] [role=menuitem]')", timeout=5)
    return c.eval("document.querySelector('[data-lw-act=line]')?.textContent.trim() || null")

  # --- 1. On, off, and after a reload ----------------------------------------------------------------------------

  def test_the_owner_turns_a_line_on_and_it_outlives_the_widget(self):
    mid = self.talker('Zones', clock_line())
    quiet = self.talker('Quiet')
    c = self.page()
    c.eval(SPY)
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Zones', '[LyraWidget.features.island, Object.isFrozen(LyraWidget.island), Object.keys(LyraWidget.island)]'),
                     [True, True, ['set', 'clear', 'onRunway']])
    self.assertEqual(self.frame(c, 'Zones', '__boot'), {'on': False})
    self.assertIsNone(self.seen(c))
    self.assertEqual(c.eval('__bar'), [])                                      # off means no request at all
    self.assertEqual(self.menu(c, mid), 'Show in header bar')
    self.click(c, '[data-lw-act=line]')
    c.wait_for(f'!!document.querySelector("[data-at-line=\\"{mid}\\"]")', timeout=8)
    self.assertRegex(self.seen(c)[0], r'^\w{3} \d{1,2} \w{3,4} \d\d:\d\d:\d\d$')
    self.assertEqual(self.menu(c, mid), 'Remove from header bar')
    self.key(c, 'Escape')
    # The same line again asks for nothing.
    self.assertEqual(self.island(c, 'Zones', f'set({J(clock_line())})'), {'on': True})
    self.assertEqual([r[0] for r in c.eval('__bar')], ['POST'])
    # A widget that never sent a line has no entry.
    self.show(c, quiet)
    self.assertIsNone(self.menu(c, quiet))
    self.key(c, 'Escape')

    # Another chat, a fresh page, no widget code at all: the time runs and nothing is asked of the server.
    c.eval(f"openConv(S.convs.find((x) => x.id !== {self.conv} && x.kind === 'agent_agent').id), true")
    c.wait_for(f"S.msgsConvId && S.msgsConvId !== {self.conv}", timeout=8)
    self.reload(c)
    c.wait_for(f'!!document.querySelector("[data-at-line=\\"{mid}\\"]")', timeout=10)
    c.eval(SPY)
    first = self.seen(c)[0]
    c.eval("""(() => { const line = document.querySelector('.atrium-line-item'); window.__node = line; window.__writes = 0; window.__names = new Set([line.getAttribute('aria-label')]);
      new MutationObserver((l) => { window.__writes += l.length; window.__names.add(line.getAttribute('aria-label')); }).observe(document.getElementById('atrium-line'), { childList: true, subtree: true, characterData: true, attributes: true }); return true; })()""")
    time.sleep(3.2)
    self.assertNotEqual(self.seen(c)[0], first)
    self.assertTrue(c.eval("__node === document.querySelector('.atrium-line-item')"))
    self.assertLessEqual(c.eval('__writes'), 8)                                # about one text a second (two at a minute)
    self.assertLessEqual(c.eval('__names.size'), 2)                            # a screen reader hears no seconds
    self.assertRegex(c.eval("__node.getAttribute('aria-label')"), r'^Zones: \w{3} \d{1,2} \w{3,4} \d\d:\d\d$')
    self.assertEqual(c.eval("[__node.closest('[aria-live], [role=status], [role=timer]'), document.querySelectorAll('.lw-card iframe').length, __bar]"), [None, 0, []])
    self.assertEqual(c.console_problems(), [])

    # Off again, from the card.
    self.tap_line(c, mid)
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.click(c, '.atrium-line-off')
    c.wait_for("!document.getElementById('atrium-line') && !document.getElementById('atrium-line-card')", timeout=8)
    self.assertEqual(self.bar(), [])

  def test_frames_change_by_themselves(self):
    mid = self.talker('List')
    soon = ms(4)
    self.turn_on(mid, {'v': 1, 'frames': [{'icon': 'checklist', 'text': 'Call the shop'},
                                          {'from': soon, 'icon': 'timer', 'tone': 'warn', 'text': 'Call the shop', 'end': 'now', 'progress': {'from': soon, 'to': soon + 4000}}]})
    late = self.talker('Later')
    self.turn_on(late, {'v': 1, 'frames': [{'from': ms(3600), 'text': 'Not yet'}]})
    c = self.page()
    self.seen(c, ['(icon) Call the shop'])
    self.seen(c, ['(ring) Call the shop now'], timeout=6)
    self.assertLess(abs(c.eval('Date.now()') - soon), 1500)
    self.assertEqual(c.eval("document.querySelector('.atrium-line-item').dataset.tone"), 'warn')
    c.wait_for("+document.querySelector('.atrium-line-ring').style.getPropertyValue('--p') === 1", timeout=7)
    # The computer slept, or its clock was set back: what shows follows the clock.
    c.eval("(() => { const real = Date.now; Date.now = () => real() - 60000; return true; })()")
    self.seen(c, ['(icon) Call the shop'], timeout=7)
    self.assertEqual(c.console_problems(), [])

  def test_the_computer_may_change_its_time_zone(self):
    mid = self.talker('Zones')
    self.turn_on(mid, clock_line())
    c = self.page()
    for zone in ('Asia/Tokyo', 'America/New_York'):
      c.send('Emulation.setTimezoneOverride', {'timezoneId': zone})
      c.wait_for("document.querySelector('.atrium-line-item')?.textContent.includes(new Date().toTimeString().slice(0, 5))", timeout=5)

  def test_clear_keeps_it_on_and_errors_are_plain(self):
    mid = self.talker('List', words('One'))
    self.turn_on(mid)
    c = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) One'])
    self.saved(mid, 'One')
    self.assertEqual(self.island(c, 'List', 'clear()'), {'on': True})
    self.seen(c, [])
    self.saved(mid, None)
    for call, code in (('set(null)', 'bad_line'), ('set()', 'bad_line'), ("set({ v: 1, frames: [{ text: '<b>x</b>', link: 'x' }] })", 'bad_line'),
                       ("set({ v: 1, frames: [{ text: [{ clock: 'hm', zone: 'Mars/Base' }] }] })", 'bad_line'), ("set({ v: 1, frames: [{ text: ' ' }] })", 'bad_line'),
                       ('set((() => { const o = {}; o.o = o; return o; })())', 'bad_line'), ("set({ v: 1, frames: [{ text: 'x'.repeat(150000) }] })", 'too_large'),
                       ("set({ v: 1, frames: Array.from({ length: 12 }, (_, i) => ({ from: 1.7e12 + i, lead: '好'.repeat(80), text: '好'.repeat(80) })) })", 'too_large')):
      self.assertEqual(self.island(c, 'List', call), code, call)
    self.seen(c, [])
    # Marks up nothing: a line is text.
    self.assertEqual(self.island(c, 'List', "set({ v: 1, frames: [{ text: '<b>x</b> & \\u202e y' }] })"), {'on': True})
    self.seen(c, ['<b>x</b> & y'])
    self.assertEqual(self.frame(c, 'List', "(async () => { const got = []; for (let i = 0; i < 25; i++) got.push(await code(LyraWidget.island.clear())); return got.at(-1); })()"), 'rate_limited')
    self.assertEqual(c.console_problems(), [])

  def test_no_more_than_four(self):
    for i in range(4):
      self.turn_on(self.talker(f'W{i}'), words(f'W{i}'))
    mid = self.talker('Fifth', words('Fifth'))
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Fifth', '__boot'), {'on': False})
    self.menu(c, mid)
    self.click(c, '[data-lw-act=line]')
    c.wait_for("/Up to 4 widgets can be in the header bar/.test(document.getElementById('toasts')?.textContent || document.body.textContent)", timeout=5)
    self.assertEqual(len(self.bar()), 4)

  # --- 2. The card -----------------------------------------------------------------------------------------------

  def test_the_card_by_keyboard_and_mouse(self):
    target = self.owner.call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': 'The printer code', 'client_id': 'printer'})
    target = (target.get('message') or target)['id']
    mid = self.talker('List')
    self.turn_on(mid, dict(words('Printer'), rows=[
      {'lead': 'Today', 'text': 'Printer', 'open': {'message': target}}, {'text': 'Soon gone', 'till': ms(9), 'open': {'message': target}},
      {'text': 'Only text', 'end': 'x'}, {'text': 'Not there', 'open': {'message': 999999}}]))
    c = self.page()
    self.open_conv(c)
    self.seen(c, ['(icon) Printer'])
    item = f'[data-at-line="{mid}"]'
    self.assertEqual(c.eval(f"['tabindex', 'aria-haspopup', 'aria-expanded'].map((a) => document.querySelector({J(item)}).getAttribute(a))"), ['0', 'dialog', 'false'])
    c.eval(f"document.querySelector({J(item)}).focus(); true")
    self.key(c, 'Enter')
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    card = c.eval(CARD)
    self.assertEqual((card['title'], card['at'], card['note']), ('List', 'Open', ''))
    self.assertEqual(card['rows'], ['BUTTON|Today|Printer', 'BUTTON||Soon gone', 'DIV||Only text|x', 'BUTTON||Not there'])
    box = c.eval("(() => { const a = document.getElementById('atrium-line-card').getBoundingClientRect(), b = document.querySelector('.atrium-line-item').getBoundingClientRect(); return [a.width, Math.round(a.right - b.right), a.top - b.bottom]; })()")
    self.assertEqual(box[:2], [332, 0])
    self.assertAlmostEqual(box[2], 6, delta=1)
    where = lambda: c.eval(CARD)['at']
    for key, want in (('Tab', 'Open'), ('ArrowDown', 'TodayPrinter'), ('ArrowDown', 'Soon gone'), ('End', 'Remove from header bar'), ('ArrowDown', 'Open'),
                      ('ArrowUp', 'Remove from header bar'), ('Home', 'Open'), ('ArrowDown', 'TodayPrinter'), ('ArrowDown', 'Soon gone')):
      self.key(c, key)
      self.assertEqual(where(), want, key)
    # The row under the focus runs out: the focus stays in the card.
    c.wait_for("document.querySelectorAll('.atrium-line-row').length === 3", timeout=12)
    self.assertTrue(c.eval("document.getElementById('atrium-line-card').contains(document.activeElement)"))
    self.key(c, 'Escape')
    self.assertEqual(c.eval(f"[document.getElementById('atrium-line-card'), document.activeElement === document.querySelector({J(item)}), document.activeElement.getAttribute('aria-expanded')]"), [None, True, 'false'])
    # Ctrl+K is the board's, with the card open too.
    self.key(c, 'Enter')
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.key(c, 'k', mods=2)
    c.wait_for("!!document.querySelector('dialog[open]') && !document.getElementById('atrium-line-card')", timeout=5)
    self.key(c, 'Escape')
    c.wait_for("!document.querySelector('dialog[open]')", timeout=5)
    # Outside, and on the line again.
    for shut in (lambda: [self.mouse(c, k, (900, 500)) for k in ('mousePressed', 'mouseReleased')], lambda: self.tap_line(c, mid)):
      self.tap_line(c, mid)
      c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
      shut()
      c.wait_for("!document.getElementById('atrium-line-card')", timeout=5)
    # A row goes to its message. One that names nothing leaves the board as it is.
    self.tap_line(c, mid)
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.click(c, '.atrium-line-row')
    c.wait_for("!document.getElementById('atrium-line-card') && !!document.querySelector('.is-jump-target')", timeout=8)
    self.assertIn('The printer code', c.eval("document.querySelector('.is-jump-target').textContent"))
    self.tap_line(c, mid)
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.click(c, '.atrium-line-open')
    self.ready(c, mid)
    c.wait_for('widgetsUI.stagedKeys().size === 1', timeout=8)
    self.assertIsNone(c.eval("document.getElementById('atrium-line-card')"))

  def test_a_press_and_the_focus_survive_new_text(self):
    mid = self.talker('List', dict(words('One'), rows=[{'text': 'Row'}]))
    self.turn_on(mid, dict(words('One'), rows=[{'text': 'Row'}]))
    c = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) One'])
    item = f'[data-at-line="{mid}"]'
    c.eval(f"window.__node = document.querySelector({J(item)}); __node.focus(); true")
    at = self.at(c, item)
    self.mouse(c, 'mouseMoved', at)
    self.mouse(c, 'mousePressed', at)
    self.island(c, 'List', f"set({J(dict(words('One and some more words'), rows=[{'text': 'Row'}]))})")
    other = self.talker('Other')
    self.turn_on(other, words('Extra'))                                                        # a new neighbour waits for the press to end
    time.sleep(.6)
    self.mouse(c, 'mouseReleased', at)
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.seen(c, ['(icon) Extra', '(icon) One and some more words'])
    self.assertTrue(c.eval(f"__node === document.querySelector({J(item)})"))
    # The card follows too, and keeps its rows.
    self.key(c, 'End')
    c.eval("window.__row = document.querySelector('.atrium-line-row'); true")
    self.island(c, 'List', f"set({J(dict(words('Two'), rows=[{'text': 'New text'}, {'text': 'Second'}]))})")
    c.wait_for("document.querySelectorAll('.atrium-line-row').length === 2", timeout=5)
    self.assertEqual(c.eval("[__row === document.querySelector('.atrium-line-row'), __row.textContent, document.activeElement.textContent]"), [True, 'New text', 'Remove from header bar'])
    self.assertEqual(self.frame(c, 'List', "document.title"), 'List')
    # A press inside a widget closes it.
    self.press(c, mid, 'List', '#b')
    c.wait_for("!document.getElementById('atrium-line-card')", timeout=5)
    self.assertEqual(c.console_problems(), [])

  # --- 3. Saving -------------------------------------------------------------------------------------------------

  def test_saves_are_few_and_the_latest_wins(self):
    mid = self.talker('List', words('0'))
    self.turn_on(mid, words('0'))
    c = self.page()
    other = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) 0'])
    self.seen(other, ['(icon) 0'])
    c.eval(SPY)
    other.eval(SPY)
    for i in range(1, 9):
      self.assertEqual(self.island(c, 'List', f"set({J(words(str(i)))})"), {'on': True})
    self.seen(c, ['(icon) 8'])                                                 # this tab shows it at once
    self.saved(mid, '8')
    sent = c.eval('__bar')
    self.assertEqual([(m, b['doc']['frames'][0]['text'][0]) for m, b, _k, _t in sent], [('PUT', '1'), ('PUT', '8')])
    self.assertGreater(sent[1][3] - sent[0][3], 4800)
    self.seen(other, ['(icon) 8'])                                             # and the other tab follows, without saving
    self.assertEqual(other.eval('__bar'), [])
    # Turned off elsewhere: this tab cannot turn it on again by sending.
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')
    c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    self.assertEqual(self.island(c, 'List', f"set({J(words('9'))})"), {'on': False})
    self.assertEqual(self.bar(), [])
    self.assertEqual(c.console_problems(), [])

  def test_an_older_save_that_arrives_last_does_not_win(self):
    mid = self.talker('List', words('0'))
    self.turn_on(mid, words('0'))
    c = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) 0'])
    real, slow = self.home.app.atrium_bar_refresh, [1.5]
    with mock.patch.object(self.home.app, 'atrium_bar_refresh', lambda *a: (time.sleep(slow.pop() if slow else 0), real(*a))[1]):
      self.island(c, 'List', f"set({J(words('First'))})")
      self.island(c, 'List', f"set({J(words('Second'))})")
      # The tab is hidden while the first save is still on its way, so the second overtakes it.
      c.eval("Object.defineProperty(document, 'hidden', { value: true, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); true")
      self.saved(mid, 'Second', timeout=1.2)
      self.saved(mid, 'First', timeout=4)
      self.saved(mid, 'Second', timeout=8)
    self.seen(c, ['(icon) Second'])
    self.assertEqual(c.console_problems(), [])

  def clear_and_leave(self, puts, overtaken=False, close=False, lost=False):
    """Clear the line, hide the tab before the answer, and count the saves.

    overtaken: an older line is still on its way and lands last. lost: the server keeps it, but its answer never arrives.
    """
    mid = self.talker('List', words('0'))
    self.turn_on(mid, words('0'))
    c = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) 0'])
    c.eval(SPY)
    real, calls = self.home.app.atrium_bar_refresh, itertools.count(1)

    def refresh(*args):
      n = next(calls)
      time.sleep((1 if overtaken else .5) if n == 1 else 0)
      answer = real(*args)
      time.sleep(2 if lost and n == 2 else 0)                                  # the newer save hears back after the older one
      if lost and n == 1:
        raise ApiError(503, 'lost', 'The answer got lost')
      return answer

    with mock.patch.object(self.home.app, 'atrium_bar_refresh', refresh):
      if overtaken:
        self.island(c, 'List', f"set({J(words('Old'))})")
      self.island(c, 'List', 'clear()')
      c.eval("Object.defineProperty(document, 'hidden', { value: true, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); true")
      if close:
        c.eval(f"atriumUI.on('line', {{ mid: {mid}, gone: true }}); true")
      if overtaken:
        self.saved(mid, 'Old', timeout=4)
      self.saved(mid, None)
      time.sleep(6)                                                            # longer than the wait between two saves
    self.assertEqual(len(c.eval('__bar')), puts)
    self.saved(mid, None, timeout=.1)
    self.assertEqual([p for p in c.console_problems() if not (lost and '503' in str(p))], [])

  def test_a_cleared_line_is_not_saved_too_often(self):
    self.clear_and_leave(puts=2)

  def test_an_older_save_does_not_bring_back_a_cleared_line(self):
    self.clear_and_leave(puts=3, overtaken=True)

  def test_an_older_save_does_not_win_when_the_widget_closes(self):
    self.clear_and_leave(puts=3, overtaken=True, close=True)

  def test_an_older_save_whose_answer_got_lost_does_not_win(self):
    self.clear_and_leave(puts=3, overtaken=True, close=True, lost=True)

  def test_a_failed_save_is_tried_again(self):
    mid = self.talker('List', words('0'))
    self.turn_on(mid, words('0'))
    c = self.page()
    self.show(c, mid)
    self.seen(c, ['(icon) 0'])
    c.eval("(() => { const real = window.fetch; window.__fail = 1; window.fetch = function (i, o) { if (/atrium\\/bar/.test(String(i)) && window.__fail-- > 0) return Promise.reject(new TypeError('offline')); return real.apply(this, arguments); }; return true; })()")
    self.island(c, 'List', f"set({J(words('Kept'))})")
    self.seen(c, ['(icon) Kept'])
    self.assertEqual(self.bar()[0]['doc']['frames'][0]['text'], ['0'])
    c.eval("atriumUI.on('sync'); true")                                        # the board is back online
    self.saved(mid, 'Kept')
    self.seen(c, ['(icon) Kept'])

  def test_a_phone_sends_and_a_locked_phone_loses_nothing(self):
    mid = self.talker('List', words('0'))
    self.turn_on(mid, words('0'))
    desk = self.page()
    self.seen(desk, ['(icon) 0'])
    c = self.page(width=390, height=844)
    # Task #475: on narrow phones (< 640px), inline widgets stay native preview cards until Full View is opened.
    self.open_conv(c)
    c.wait_for(f"!!document.querySelector({J(self.card(mid))})", timeout=10)
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    if c.eval(f"document.querySelector({J(self.card(mid))})?.classList.contains('is-phone-card')"):
      self.click(c, self.card(mid) + ' .lw-showall')
      c.wait_for(f"document.querySelector({J(self.card(mid))})?.classList.contains('is-expanded')", timeout=8)
    self.ready(c, mid)
    time.sleep(.4)
    self.assertIsNone(self.seen(c))                                            # Task #526: not here unless the Owner wants it on mobile
    self.assertTrue(self.frame(c, 'List', 'LyraWidget.features.island'))
    c.eval(SPY)
    self.assertEqual(self.island(c, 'List', f"set({J(words('From the phone'))})"), {'on': True})
    self.seen(desk, ['(icon) From the phone'], timeout=4)
    self.island(c, 'List', f"set({J(words('And one more'))})")
    self.assertEqual(len(c.eval('__bar')), 1)
    # The screen locks before the 5 s are over.
    c.eval("Object.defineProperty(document, 'hidden', { value: true, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); true")
    self.seen(desk, ['(icon) And one more'], timeout=3)
    self.assertEqual([(m, k) for m, _b, k, _t in c.eval('__bar')], [('PUT', False), ('PUT', True)])
    self.island(c, 'List', f"set({J(words('Last'))})")
    c.eval("window.dispatchEvent(new Event('pagehide')); true")
    self.saved(mid, 'Last', timeout=3)
    self.assertEqual(self.menu(c, mid), 'Remove from header bar')               # from a phone too
    self.assertEqual(c.console_problems(), [])

  # --- 4. Who may ------------------------------------------------------------------------------------------------

  def test_only_the_owners_own_widgets(self):
    mid = self.talker('List', words('Mine'), mode='live')
    self.turn_on(mid, words('Mine'))
    c = self.page()
    self.seen(c, ['(icon) Mine'])
    # Renamed, the board says so. Ended, the line leaves; opened again, it returns.
    name = "document.querySelector('.atrium-line-item')?.getAttribute('aria-label')"
    self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/name', {'name': 'Notes'})
    c.wait_for(f"{name} === 'Notes: Mine'", timeout=8)
    self.dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ended': True})
    c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    self.dario.call('POST', f'/api/v1/messages/{mid}/widget/reopen', {'expected_rev': 2})
    self.seen(c, ['(icon) Mine'])
    # Nobody else has a header bar: not a Guest's page, and not a widget whose code a Guest wrote.
    self.people = self.home.seed_guests()['people']
    g = self.guest_page('alice')
    self.assertIsNone(self.seen(g))
    self.assertFalse(g.eval("!!window.LyraAtrium"))
    theirs = self.talker('Theirs', words('Theirs'))
    c.eval("""(() => { const real = window.fetch; window.fetch = async function (i, o) { const res = await real.apply(this, arguments);
      if (!/messages\\/%d\\/widget(\\?|$)/.test(String(i && i.url || i))) return res;
      const st = await res.json(); st.is_guest_author = true; return new Response(JSON.stringify(st), { status: 200, headers: { 'Content-Type': 'application/json' } }); }; return true; })()""" % theirs)
    self.show(c, theirs)
    self.assertEqual(self.frame(c, 'Theirs', '[LyraWidget.features.island, typeof LyraWidget.island]'), [False, 'undefined'])
    # The board refuses a frame that asks anyway.
    self.assertEqual(c.eval("""new Promise((resolve) => { const port = document.querySelector('.lw-card[data-widget-mid="%d"]')._lw.port, real = port.postMessage;
      port.postMessage = function (m) { if (m.id !== 'forged') return real.apply(port, arguments); port.postMessage = real; resolve(m.ok ? 'ok' : m.error.code); };
      port.onmessage({ data: { type: 'lw:island', id: 'forged', json: '{"v":1,"frames":[{"text":"x"}]}' } }); })""" % theirs), 'not_allowed')

  def test_after_reading_local_files_nothing_is_saved(self):
    html = t422.FILES_WIDGET_HTML.format(title='Tainted').replace("window.__restored = 'NONE';", "window.__restored = 'NONE'; window.code = (p) => p.then((r) => (r === undefined ? 'ok' : r), (e) => e.code);")
    mid = self.widget(html, 'Tainted')
    self.turn_on(mid, words('Before'))
    c = self.page()
    self.seed_opfs_stubs(c)
    self.show(c, mid)
    self.press(c, mid, 'Tainted', '#pick-file')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.until(c, 'Tainted', '!!window.__lastPick', True)
    self.assertEqual(self.frame(c, 'Tainted', 'LyraWidget.files.readText(window.__lastPick.id)'), 'Hello OPFS!')
    c.eval(SPY)
    self.assertEqual(self.island(c, 'Tainted', f"set({J(words('Hello OPFS!'))})"), {'on': True})
    self.seen(c, ['(icon) Hello OPFS!'])
    self.assertEqual(self.island(c, 'Tainted', 'clear()'), {'on': True})
    self.seen(c, [])
    self.island(c, 'Tainted', f"set({J(words('Hello again'))})")
    self.menu(c, mid)
    self.click(c, '[data-lw-act=line]')                                        # off, and on again: still not its text
    c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    self.menu(c, mid)
    self.click(c, '[data-lw-act=line]')
    self.seen(c, ['(icon) Hello again'])
    c.eval("document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('pagehide')); true")
    time.sleep(.5)
    self.assertEqual([(m, b) for m, b, _k, _t in c.eval('__bar')], [('DELETE', None), ('POST', {})])
    self.assertIsNone(self.bar()[0]['doc'])
    self.reload(c)
    c.wait_for("!!atriumUI", timeout=8)
    time.sleep(.5)
    self.assertIn(self.seen(c), (None, []))
    self.assertNotIn('Hello', J(self.owner.call('GET', '/api/v1/atrium')))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task461RoomE2E(_Line, unittest.TestCase):
  setUpClass = classmethod(t444.t440.Task440E2E.setUpClass.__func__)
  setUp = t444.t440.Task440E2E.setUp
  _widget, _ops, _layout, _top_order, _page, _clean = (getattr(t444.Task444E2E, n) for n in ('_widget', '_ops', '_layout', '_top_order', '_page', '_clean'))
  pin, row, own_badges = t444.Task444E2E.pin, t444.Task444E2E.row, t444.Task444E2E.own_badges
  WIDTHS = (1024, 1100, 1200, 1280, 1366, 1440, 1512, 1600, 1728, 1920)
  LOOK = """(() => { const q = (s) => document.querySelector(s), box = (n) => n.getBoundingClientRect(), bar = q('#atrium-bar'), line = q('#atrium-line');
    const tabs = Math.max(...[...document.querySelectorAll('.tabs .tab')].map((t) => box(t).right)), items = line ? [...line.children] : [];
    const cut = items.some((b) => [...b.children].some((s) => s.classList.contains('is-time') && s.scrollWidth > s.clientWidth + 1));
    return { apps: bar ? [...bar.querySelectorAll('.atrium-cell')].map((n) => box(n).left) : [], tight: q('.topbar').classList.contains('is-line-tight'), search: box(q('#qs-open')).width,
      lines: items.length, left: items.length ? Math.round(box(items[0]).left - tabs) : null, right: items.length ? Math.round(box(bar || q('#qs-open')).left - box(items.at(-1)).right) : null, cut,
      sideways: document.documentElement.scrollWidth - innerWidth, clipped: q('.tabs').scrollWidth - q('.tabs').clientWidth }; })()"""

  @property
  def owner(self):
    return self.home.owner

  def resize(self, c, width):
    c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})

  def fresh(self, width):
    return self._page(width=width, height=900, atrium=bool(self._top_order()))

  def look(self, c):
    last = None
    for _ in range(40):
      c.wait_for('new Promise((done) => { let n = 6; const step = () => (n-- ? requestAnimationFrame(step) : done(true)); step(); })', timeout=5)
      now = c.eval(self.LOOK)
      if now == last:
        return now
      last = now
    self.fail(f'the header never settles: {last}')

  def lines(self, n=2):
    a, b = self._widget('Zones', mode='static'), self._widget('List', mode='static')
    at = ms(5400)
    self.turn_on(a, clock_line())
    if n > 1:
      self.turn_on(b, {'v': 1, 'frames': [{'icon': 'checklist', 'lead': [{'at': at}], 'text': 'Call the print shop about the posters', 'end': [{'in': at}],
                                           'short': {'lead': [{'at': at}], 'text': 'Call the print shop about the posters'}, 'min': {'text': [{'at': at}]}}], 'rows': [{'text': 'x'}]})
    return a, b

  def test_the_apps_never_move_or_leave(self):
    for apps in (0, 4, 10, 16):
      with self.subTest(apps=apps):
        self.pin(apps - len(self._top_order())) if apps else None
        c = self.fresh(1920)
        before = {}
        for w in self.WIDTHS:
          self.resize(c, w)
          before[w] = self.look(c)
        a, b = self.lines()
        c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
        for w in self.WIDTHS:
          self.resize(c, w)
          got, was = self.look(c), before[w]
          note = (apps, w, got)
          moved = was['search'] - got['search']
          self.assertEqual(len(got['apps']), len(was['apps']), note)
          self.assertTrue(all(abs(x + moved - y) < .1 for x, y in zip(was['apps'], got['apps'])), note)      # the same apps, moved only by the search box
          self.assertEqual(moved, (was['search'] - 36) if got['tight'] else 0, note)
          self.assertGreaterEqual(got['lines'], 1, note)                                       # the clock shows at every width
          self.assertGreaterEqual(got['left'], 12, note)
          self.assertGreaterEqual(got['right'], 7, note)
          self.assertEqual((got['cut'], got['sideways'], got['clipped']), (False, 0, 0), note)
        self._clean(c)
        for mid in (a, b):
          self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')
        c.wait_for("!document.getElementById('atrium-line')", timeout=8)
        self.resize(c, 1280)
        self.assertEqual(self.look(c), before[1280])                                           # off: exactly as it was

  def test_a_narrow_window_and_back(self):
    for apps in (0, 4):
      with self.subTest(apps=apps):
        self.pin(apps) if apps else None
        c, bare = self.fresh(1440), {}
        for w in (1000, 390, 1440):
          self.resize(c, w)
          bare[w] = self.look(c)
        a, b = self.lines()
        c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
        start = self.look(c)
        for w in (1000, 390):
          self.resize(c, w)
          c.wait_for("!document.getElementById('atrium-line')", timeout=5)
          self.assertEqual(self.look(c), bare[w], (apps, w))                                   # as if no widget were turned on
          self.resize(c, 1440)
          c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=5)
          self.assertEqual(self.look(c), start, (apps, w))
        self._clean(c)
        for mid in (a, b):
          self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')

  def test_nothing_jumps_for_text_badges_or_open_widgets(self):
    self.pin(6)
    a, b = self.lines()
    c = self._page(width=1440, height=900)
    self.own_badges(c)
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    flips = 0
    for w in range(1180, 1620, 20):
      self.resize(c, w)
      start = self.look(c)
      flips += start['tight']
      for badge, text in (('tab-unread', '7'), ('tab-unread', '48'), ('tab-mentions', '3'), ('tab-questions', '2')):
        c.eval(f"__badge('{badge}', '{text}'); true")
        now = self.look(c)
        self.assertEqual((now['tight'], now['search']), (start['tight'], start['search']), (w, badge, text))
        self.assertGreaterEqual(now['left'] if now['lines'] else 12, 12, (w, badge, text))
      c.eval("__badge('tab-unread', ''); __badge('tab-mentions', ''); __badge('tab-questions', ''); true")
      # A fresh start at this width decides the same, whatever the badges say.
      self.turn_on(b, words('A much longer line than before, for the same widget'))
      now = self.look(c)
      self.assertEqual((now['tight'], now['apps']), (start['tight'], start['apps']), w)
      self.turn_on(b, words('x'))
    self.assertTrue(0 < flips < 22, flips)
    self._clean(c)

  def test_search_as_an_icon_still_searches(self):
    self.pin(16)
    a, _b = self.lines(1)
    c = self._page(width=1440, height=900)
    c.wait_for("!!document.querySelector('.topbar.is-line-tight .atrium-line-item')", timeout=8)
    self.assertEqual(c.eval("(() => { const q = document.getElementById('qs-open'); return [q.offsetWidth, /^Search \\((⌘|Ctrl) K\\)$/.test(q.dataset.tip), q.getAttribute('aria-label')]; })()"),
                     [36, True, 'Search agents, conversations and messages'])
    at = self.at(c, '#qs-open')
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      self.mouse(c, kind, at)
    c.wait_for("!!document.querySelector('dialog[open]')", timeout=5)
    self.key(c, 'Escape')
    c.wait_for("!document.querySelector('dialog[open]')", timeout=5)
    # One row for the arrow keys: from the first app to the lines and round again.
    c.eval("document.querySelector('#atrium-bar .atrium-cell').focus(); true")
    self.key(c, 'ArrowLeft')
    self.assertEqual(c.eval('document.activeElement.dataset.atLine'), str(a))
    self.key(c, 'ArrowLeft')
    self.assertTrue(c.eval("document.activeElement === [...document.querySelectorAll('#atrium-bar .atrium-cell')].at(-1)"))
    self.key(c, 'ArrowRight')
    self.key(c, 'ArrowRight')
    self.assertTrue(c.eval("document.activeElement === document.querySelector('#atrium-bar .atrium-cell')"))
    self.assertEqual(c.eval("document.querySelector('.atrium-line-item').tabIndex"), -1)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{a}')
    c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    self.assertTrue(self.look(c)['tight'])                                                      # 16 apps fill the row by themselves (Task #561)
    self.resize(c, 2560)
    c.wait_for("!document.querySelector('.is-line-tight')", timeout=5)
    self.assertFalse(c.eval("document.getElementById('qs-open').hasAttribute('data-tip')"))
    self._clean(c)


if __name__ == '__main__':
  unittest.main()
