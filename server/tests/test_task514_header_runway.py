"""Task #514 in real headless Chrome: a figure in the free part of the Owner's desktop header.

1. Room: from 1100 to 2560 px, with 0 to 16 apps, nothing in the header moves for it and Search stays as it is. Words come
   first. With 120 px it walks, with 60 it stays in place, with less it is hidden, and the open widget is told.
2. A widget sends it, the Owner turns it on, and it lives on with the widget closed and after a reload.
3. Its card: by mouse and by keys, with the widget's buttons. "Sleep" is saved and holds until the Owner takes it back.
4. It stops for the pointer, notices a mention or a question and no other message, and stands still with reduced motion.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from lyra_server.atrium_bar import check_line  # noqa: E402
from lyra_server.db import dumps  # noqa: E402
import test_task444_e2e as t444  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task461_e2e as t461  # noqa: E402
import test_task485_e2e as t485  # noqa: E402
from test_task511_e2e import contrast  # noqa: E402
from test_task514_runway import wide_figure  # noqa: E402

J = json.dumps
WIDTHS = (1100, 1280, 1440, 1728, 1920, 2560)
# Shorter waits than a header has, always noon, and a count of what the figure is told. Only for a figure that is not there yet.
FAST = """(() => { let made = window.LyraRunway; Object.defineProperty(window, 'LyraRunway', { configurable: true, get: () => made, set: (v) => { made = Object.assign({}, v, { create: (env) => {
  const fig = v.create(Object.assign({}, env, { hour: () => 12, pace: Object.assign({ first: [500, 501], walk: [600, 601], small: [600000, 600001], dozes: [99, 99], quiet: 300 }, window.__pace) }));
  window.__env = env; window.__told = []; for (const k of ['notice', 'pause', 'hold']) { const real = fig[k]; fig[k] = (a) => { __told.push(a === undefined ? k : k + ' ' + a); return real(a); }; }
  return window.__fig = fig; } }); } }); return true; })()"""
SLOW = 'window.__pace = { first: [600000, 600001] };' + FAST
# Where everything in the header is, except the figure.
HEADER = """(() => [...document.querySelectorAll('.topbar > :not(#atrium-runway):not(.is-probe), .topbar .tab, .topbar .atrium-cell, #atrium-line > *')].filter((n) => n.getClientRects().length && n.id !== 'atrium-line')
  .map((n) => { const b = n.getBoundingClientRect(); return [n.id || n.className, b.left, b.top, b.width, b.height]; }))()"""
STRIP = """(() => { const q = (s) => document.querySelector(s), box = (n) => n.getBoundingClientRect(), strip = q('#atrium-runway'), fig = q('.atrium-figure');
  const tabs = Math.max(...[...document.querySelectorAll('.tabs .tab')].map((t) => box(t).right)), next = q('#atrium-line > *') || q('#atrium-bar') || q('#qs-open'), gap = box(next).left - tabs;
  const out = { state: strip ? 'hidden' : null, gap, width: 0, search: box(q('#qs-open')).width, tight: q('.topbar').classList.contains('is-line-tight'), lines: document.querySelectorAll('#atrium-line > *').length };
  if (!strip || strip.hidden) return out;
  const a = box(strip), b = box(fig), at = document.elementFromPoint(b.left - 6 > a.left ? b.left - 5 : b.right + 5, a.top + a.height / 2);
  return Object.assign(out, { state: strip.dataset.state, left: a.left - tabs, right: box(next).left - a.right, width: a.width, inside: b.left >= a.left - .1 && b.right <= a.right + .1,
    floor: box(q('.topbar')).bottom - b.bottom, size: [b.width, b.height], through: !strip.contains(at) && q('.topbar').contains(at) }); })()"""
CARD = """(() => { const c = document.getElementById('atrium-line-card'); return c && { title: c.querySelector('h3').textContent, rows: [...c.querySelectorAll('.atrium-line-row')].map((r) => r.textContent),
  acts: [...c.querySelectorAll('.atrium-line-act')].filter((b) => b.getClientRects().length).map((b) => b.textContent), now: c.querySelector('.atrium-line-now').textContent, at: document.activeElement.textContent }; })()"""
X = "document.querySelector('.atrium-figure').getBoundingClientRect().left"
IS = "document.querySelector('.atrium-figure')?.dataset.is"


def figure(**more):
  """A block on two feet, 40 px wide, that walks 16 px a second."""
  def foot(at, up):
    return [at - 6, 100 - up, at + 6, 100 - up, at + 6, 112 - up, at - 6, 112 - up]

  def pose(a, b, ua=0, ub=0, dy=0, dot=112):
    return [foot(a, ua), foot(b, ub), [30, 20 + dy, 130, 20 + dy, 130, 96, 30, 96], [dot - 8, 30 + dy, dot + 8, 30 + dy, dot, 46 + dy]]

  def way(i):
    return (16 - 8 * (i % 8), 0) if i % 8 <= 4 else (8 * (i % 8) - 48, 10)

  steps = {f'step{i}': pose(80 + way(i)[0], 80 + way(i + 4)[0], way(i)[1], way(i + 4)[1]) for i in range(8)}
  return dict({
    'size': [40, 28], 'grid': 4, 'shapes': [{'fill': 'ink2'}, {'fill': 'ink'}, {'fill': 'ink', 'edge': True}, {'fill': 'mark'}],
    'poses': {'rest': pose(60, 100, dy=20), 'stand': pose(60, 100), 'turn': pose(60, 100, dot=80), 'low': pose(60, 100, dy=40), 'lower': pose(60, 100, dy=44), 'up': pose(60, 100, dy=4), **steps},
    'clips': {'walk': {'poses': list(steps), 'ms': 1000, 'step': 64}, 'sleep': {'poses': ['low', 'lower'], 'ms': 4000}, 'nod': {'poses': ['up', 'rest'], 'ms': 300},
              'notice': {'poses': ['up', 'rest'], 'ms': 160, 'hold': [900, 0]}, 'look': {'poses': ['up'], 'ms': 380}},
    'actions': [{'text': 'Walk', 'go': 'far'}, {'text': 'Nod', 'play': 'nod'}, {'text': 'Sleep', 'mode': 'sleep', 'off': 'Wake up'}]}, **more)


def line(**extra):
  return dict({'v': 1, 'runway': figure()}, **extra)


class _Runway(t461._Line):
  """Helpers for the figure, on top of either board fixture."""

  def strip(self, c, state=None, timeout=8):
    """The strip once it stands still, and in this state if one is given."""
    end, last, same = time.time() + timeout, None, 0
    while time.time() < end:
      c.wait_for('new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))', timeout=5)
      got = c.eval(STRIP)
      same = same + 1 if got == last and (state is None or got['state'] == state) else 0
      if same == 3:
        return got
      last = got
    self.fail(f'the strip never settles in state {state}: {last}')

  def figure_is(self, c, want, timeout=8):
    c.wait_for(f'{IS} === {J(want)}', timeout=timeout)

  def tap_figure(self, c):
    at = self.at(c, '.atrium-figure')
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      self.mouse(c, kind, at)
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    return c.eval(CARD)

  def act(self, c, text):
    c.eval(f"[...document.querySelectorAll('.atrium-line-act')].find((b) => b.textContent === {J(text)}).click(), true")

  def shut(self, c):
    self.key(c, 'Escape')
    c.wait_for("!document.getElementById('atrium-line-card')", timeout=5)

  def kept(self, mid, want, timeout=9):
    """Wait until the server has this mode for the widget's figure."""
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = next(((i.get('runway') or {}).get('mode', 'auto') for i in self.bar() if i['message_id'] == mid), 'off')
      if got == want:
        return
      time.sleep(.1)
    self.assertEqual(got, want)


# === 1. Room ===

@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task514RoomE2E(_Runway, unittest.TestCase):
  setUpClass = classmethod(t444.t440.Task440E2E.setUpClass.__func__)
  setUp = t444.t440.Task440E2E.setUp
  _widget, _ops, _layout, _top_order, _page, _clean = (getattr(t444.Task444E2E, n) for n in ('_widget', '_ops', '_layout', '_top_order', '_page', '_clean'))
  pin, row, own_badges = t444.Task444E2E.pin, t444.Task444E2E.row, t444.Task444E2E.own_badges
  resize, fresh, look, LOOK, owner = (t461.Task461RoomE2E.__dict__[n] for n in ('resize', 'fresh', 'look', 'LOOK', 'owner'))

  def off(self, *mids):
    for mid in mids:
      self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')

  def drawn(self, c, mid, doc=None):
    self.turn_on(mid, doc or line())
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=10)

  def test_nothing_in_the_header_moves(self):
    seen = set()
    for apps in (0, 5, 16):
      with self.subTest(apps=apps):
        self.pin(apps - len(self._top_order())) if apps else None
        c = self._page(width=2560, height=900, reduced=True, atrium=bool(apps))
        was = {}
        for w in WIDTHS:
          self.resize(c, w)
          self.look(c)
          was[w] = c.eval(HEADER)
        self.resize(c, 2560)
        mid = self._widget('Figure', mode='static')
        self.drawn(c, mid)
        for w in WIDTHS:
          self.resize(c, w)
          got, note = self.strip(c), (apps, w)
          self.assertEqual(c.eval(HEADER), was[w], note)
          self.assertEqual((got['tight'], round(got['search'])), (False, 180), note)
          self.assertEqual(got['state'], 'roam' if got['width'] >= 120 else 'still' if got['width'] else 'hidden', (note, got))
          seen.add(got['state'])
          if got['state'] == 'hidden':
            self.assertLess(got['gap'], 60 + 2 * 12 + 24, note)                              # 24: room that is kept for the number on Chats
          else:
            self.assertTrue(12 <= got['left'] < 40 and 11.5 <= got['right'] <= 13 and got['width'] >= 60, (note, got))
            self.assertEqual((got['inside'], got['floor'], got['size'], got['through']), (True, 1, [40, 28], True), note)
        self._clean(c)
        self.off(mid)
        c.wait_for("!document.getElementById('atrium-line') && !document.getElementById('atrium-runway')", timeout=8)
        self.assertEqual(c.eval(HEADER), was[2560])
    self.assertTrue({'roam', 'hidden'} <= seen, seen)

  def test_walks_stays_or_hides_by_the_px(self):
    """The last tab grows px by px: 120 to walk, 60 to be there. The room comes back, and so does the figure."""
    mid = self._widget('Figure', mode='static')
    c = self._page(width=1440, height=900, atrium=False)
    c.eval(FAST)
    self.drawn(c, mid)
    wide = self.strip(c, 'roam')['width']
    c.eval("window.__grow = (px) => { const t = [...document.querySelectorAll('.tabs .tab')].filter((n) => n.getClientRects().length).at(-1); t.style.marginLeft = px + 'px'; }; true")
    for width, state in ((120, 'roam'), (119, 'still'), (60, 'still'), (59, 'hidden'), (61, 'still'), (130, 'roam')):
      c.eval(f'__grow({wide - width}), true')
      got = self.strip(c, state)
      self.assertEqual(got['width'], width if state != 'hidden' else 0, (width, got))
      if state != 'hidden':
        c.wait_for(f'{STRIP}.inside', timeout=3)
      if state == 'still':                                                                   # it never gets up there
        x = c.eval(X)
        c.eval(f"new Promise((r) => {{ window.__up = false; const t0 = performance.now(), look = () => {{ __up = __up || {IS} === 'up'; performance.now() - t0 < 1500 ? requestAnimationFrame(look) : r(1); }}; look(); }})")
        self.assertEqual((c.eval('__up'), c.eval(X)), (False, x))
    self._clean(c)

  def test_words_come_first(self):
    self.pin(5)
    c = self._page(width=1920, height=900, reduced=True)
    words = self._widget('Clock', mode='static')
    self.turn_on(words, t461.words('A line of words that wants its room'))
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    was = {}
    for w in WIDTHS:
      self.resize(c, w)
      self.look(c)
      was[w] = c.eval(HEADER)
    self.resize(c, 1920)
    self.drawn(c, self._widget('Figure', mode='static'))
    states = []
    for w in WIDTHS:
      self.resize(c, w)
      got = self.strip(c)
      self.assertEqual((c.eval(HEADER), got['lines']), (was[w], 1), w)
      if got['state'] != 'hidden':
        self.assertTrue(11.5 <= got['right'] <= 13 and got['inside'], (w, got))
      states.append(got['state'])
    self.assertEqual((states[0], states[-1]), ('hidden', 'roam'), states)
    self._clean(c)

  def test_a_mention_or_a_question_and_nothing_else(self):
    self.pin(3)
    mid = self._widget('Figure', mode='static')
    c = self._page(width=1440, height=900)
    c.eval(SLOW)
    self.own_badges(c)
    self.drawn(c, mid)
    c.eval('__told.length = 0, true')
    calls = lambda: c.eval("new Promise((r) => setTimeout(() => r(__told.filter((x) => x === 'notice').length), 250))")
    for badge, text, want in (('tab-unread', '4', 0), ('tab-unread', '48', 0), ('tab-mentions', '@', 1), ('tab-mentions', '@', 1), ('tab-mentions', '@2', 2), ('tab-unread', '49', 2),
                              ('tab-mentions', '@1', 2), ('tab-questions', '?1', 3), ('tab-questions', '', 3), ('tab-mentions', '', 3), ('tab-questions', '?1', 4)):
      c.eval(f"__badge('{badge}', '{text}'), true")
      self.assertEqual(calls(), want, (badge, text))
    # Without room it hears nothing, and what came meanwhile is no news: first behind a longer tab, then in a small window.
    c.eval("window.__last = [...document.querySelectorAll('.tabs .tab')].filter((n) => n.getClientRects().length).at(-1), __last.style.marginLeft = '%dpx', true" % c.eval(STRIP)['width'])
    self.strip(c, 'hidden')
    c.eval("__badge('tab-mentions', '@9'), true")
    self.assertEqual(calls(), 4)
    c.eval("__last.style.marginLeft = '', true")
    self.strip(c, 'roam')
    self.assertEqual(calls(), 4)
    self.resize(c, 900)
    c.wait_for("!document.getElementById('atrium-runway')", timeout=5)
    c.eval("__badge('tab-mentions', '@12'), true")
    self.resize(c, 1440)
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=8)
    self.assertEqual(calls(), 0)                                                             # a new figure, and it has heard nothing
    self._clean(c)

  def test_a_walk_costs_nothing_while_it_rests(self):
    """It walks, nothing else moves, and between two walks there is not one frame. A hidden page stops it."""
    self.pin(3)
    mid = self._widget('Figure', mode='static')
    c = self._page(width=1440, height=900)
    c.eval('window.__pace = { walk: [7000, 7001], stroll: 2500 };' + FAST)
    self.drawn(c, mid)
    was, x = c.eval(HEADER), c.eval(X)
    self.figure_is(c, 'up')
    self.assertEqual(c.eval("document.querySelector('.atrium-figure').dataset.tip ?? null"), None)
    self.assertEqual(c.eval(HEADER), was)
    self.figure_is(c, 'rest', timeout=40)
    self.assertGreater(abs(c.eval(X) - x), 20)
    self.assertEqual(c.eval(HEADER), was)
    self.assertEqual(c.eval("document.querySelector('.atrium-figure').dataset.tip"), 'Figure')
    c.eval("window.__frames = 0; (() => { const real = window.requestAnimationFrame; window.requestAnimationFrame = (fn) => real((t) => { __frames += /tick/.test(fn.name) ? 1 : 0; fn(t); }); })(), true")
    time.sleep(1.2)                                                                          # it sits down
    c.eval('__frames = 0, true')
    time.sleep(1.5)
    self.assertEqual((c.eval('__frames'), c.eval(IS)), (0, 'rest'))
    self.figure_is(c, 'up')
    self.assertGreater(c.eval('new Promise((r) => setTimeout(() => r(__frames), 300))'), 5)
    for hidden in (True, False):
      c.eval(f"Object.defineProperty(document, 'hidden', {{ configurable: true, get: () => {J(hidden)} }}), document.dispatchEvent(new Event('visibilitychange')), __frames = 0, true")
      time.sleep(.5)
      self.assertEqual(c.eval('__frames') > 5, not hidden)
    self._clean(c)


# === 2. A widget and its figure ===

@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task514FigureE2E(_Runway, t485._Links):
  HTML = """<!doctype html><html><head><title>%s</title></head><body style="margin:0;height:160px"><script>
  window.code = (p) => p.then((r) => (r === undefined ? 'ok' : r), (e) => e.code + ': ' + e.message); window.told = [];
  if (LyraWidget.features.headerRunway) window.off = LyraWidget.island.onRunway((s) => told.push(s));
  const first = %s; if (first) window.__boot = code(LyraWidget.island.set(first));
</script></body></html>"""

  def tap(self, c, selector):
    at = self.at(c, selector)
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
      self.mouse(c, kind, at)

  def bare(self, doc=None, title='Figure', width=1440, fast=FAST, theme='light', calm=False):
    """A figure of a widget nobody has opened, over a chat without widgets."""
    mid = self.widget(self.HTML % (title, 'null'), title, by=self.owner)
    conv = self.other_conv()
    self.text('Only words here', conv)
    c = self.page(width, 900, theme)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce' if calm else 'no-preference'}]})
    c.eval(f'openConv({conv}, {{ user: true }}), true')
    self.settles(c, {'conv': conv})
    c.eval(fast)
    self.turn_on(mid, doc or line())
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=10)
    return mid, c

  def test_a_widget_sends_it_and_it_outlives_the_widget(self):
    mid = self.widget(self.HTML % ('Figure', J(line())), 'Figure')
    c = self.page()
    c.eval(FAST)
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Figure', '[LyraWidget.features.headerRunway, Object.isFrozen(LyraWidget.island), Object.keys(LyraWidget.island).join()]'), [5, True, 'set,clear,onRunway'])
    off = {'on': False, 'mobile': False, 'state': 'hidden', 'width': 0, 'taken': False, 'mode': 'auto', 'label': ''}
    self.assertEqual(self.frame(c, 'Figure', '__boot'), {'on': False, 'runway': off})
    self.assertEqual(self.frame(c, 'Figure', 'told'), [off])
    self.assertIsNone(c.eval("document.getElementById('atrium-runway')"))
    self.board_click(c, self.card(mid) + ' [aria-haspopup=menu]')
    c.wait_for("!!document.querySelector('[data-lw-act=line]')", timeout=5)
    c.eval("document.querySelector('[data-lw-act=line]').click(), true")
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=10)
    at = self.strip(c, 'roam')
    last = lambda: self.frame(c, 'Figure', 'told.at(-1)')
    self.assertEqual(last(), dict(off, on=True, state='roam', width=at['width']))
    # A narrower window: the widget is told at once, and what set() answers says the same.
    c.eval("document.querySelectorAll('.tabs .tab').forEach((t, i) => { if (i === 1) t.style.marginRight = '%dpx'; }), true" % (at['width'] - 90))
    self.strip(c, 'still')
    self.assertEqual(last(), dict(off, on=True, state='still', width=90))
    self.assertEqual(self.frame(c, 'Figure', f'code(LyraWidget.island.set({J(line())}))'), {'on': True, 'runway': dict(off, on=True, state='still', width=90)})
    n = self.frame(c, 'Figure', 'told.length')
    self.assertEqual(self.frame(c, 'Figure', "[off(), told.length, (() => { const late = []; LyraWidget.island.onRunway((s) => late.push(s.width)); return late; })()]")[1:], [n, [90]])
    c.eval("document.querySelectorAll('.tabs .tab').forEach((t) => { t.style.marginRight = ''; }), true")
    self.strip(c, 'roam')
    self.assertEqual(self.frame(c, 'Figure', 'told.length'), n)                              # it no longer listens
    self.assertEqual(self.frame(c, 'Figure', f"code(LyraWidget.island.set({J(line(runway=figure(shapes=[{'fill': 'red'}] * 4)))}))"),
                     'bad_line: runway.shapes[0].fill: ink, ink2, mark, accent, ok, warn, muted, under')
    self.assertRegex(self.frame(c, 'Figure', "code(LyraWidget.island.set({ v: 1, runway: 'x'.repeat(150000) }))"), '^too_large: ')
    # The largest line there is: 4 KB of words and 128 KB of figure.
    full = line(runway=wide_figure(40, 134, 3), frames=[{'from': 1767225600000 + i, 'text': 'x' * 80, 'lead': 'y' * 80, 'end': 'z' * 80} for i in range(12)], rows=[{'text': 'x' * 64, 'end': 'z' * 74}] * 3)
    self.assertGreater(len(dumps(check_line(full))), 134_500)
    self.assertEqual(self.frame(c, 'Figure', f'code(LyraWidget.island.set({J(full)})).then((r) => [r.on, r.runway && r.runway.state])'), [True, 'roam'])
    self.assertEqual(self.frame(c, 'Figure', f'code(LyraWidget.island.set({J(line())})).then((r) => r.on)'), True)
    # Without the widget, and after a reload.
    self.kept(mid, 'auto')
    c.eval('window.__old = true')
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': FAST})
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=10)
    self.assertEqual(self.strip(c, 'roam')['width'], at['width'])
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Figure', '__boot.then(() => told.at(-1).on)'), True)
    self.assertEqual(self.frame(c, 'Figure', 'code(LyraWidget.island.clear())'), {'on': True})
    c.wait_for("!document.getElementById('atrium-runway')", timeout=5)
    self.clean(c)

  def test_its_card_by_mouse(self):
    quick = figure(clips={**figure()['clips'], 'walk': {**figure()['clips']['walk'], 'step': 160}})
    mid, c = self.bare({'v': 1, 'rows': [{'text': 'All is well'}], 'runway': quick}, fast=SLOW)
    self.assertEqual(self.tap_figure(c), {'title': 'Figure', 'rows': ['All is well'], 'acts': ['Walk', 'Nod', 'Sleep'], 'now': 'Resting', 'at': 'Walk'})
    self.assertEqual(c.eval("(() => { const f = document.querySelector('.atrium-figure'), c = document.getElementById('atrium-line-card').getBoundingClientRect(), r = f.getBoundingClientRect(); return [f.getAttribute('aria-expanded'), f.getAttribute('aria-haspopup'), f.getAttribute('aria-label'), c.top > r.bottom, c.left < r.right && c.right > r.left]; })()"),
                     ['true', 'dialog', 'Figure', True, True])
    self.tap(c, '.atrium-figure')                                                            # once more closes it
    c.wait_for("!document.getElementById('atrium-line-card')", timeout=5)
    # Walk: to the other end of its room, and it sits down there. The card stays open, in its place.
    self.tap_figure(c)
    x, place = c.eval(X), "Object.values(document.getElementById('atrium-line-card').getBoundingClientRect().toJSON())"
    was = c.eval(place)
    self.act(c, 'Walk')
    self.figure_is(c, 'up')
    c.wait_for(f"{CARD}.now === 'Walking'", timeout=5)
    self.figure_is(c, 'rest', timeout=40)
    self.assertGreater(abs(c.eval(X) - x), 60)
    self.assertEqual((c.eval(CARD)['now'], c.eval(place)), ('Resting', was))
    # Sleep is a switch: it is kept by the server, holds after a reload, and says how to take it back.
    self.act(c, 'Sleep')
    self.figure_is(c, 'asleep')
    self.kept(mid, 'sleep')
    self.assertEqual((c.eval(CARD)['acts'], c.eval(CARD)['now']), (['Walk', 'Nod', 'Wake up'], 'Asleep'))
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)
    c.wait_for(f"!!document.querySelector('.atrium-figure path[d]') && {IS} === 'asleep'", timeout=10)
    self.assertEqual(self.tap_figure(c)['acts'], ['Walk', 'Nod', 'Wake up'])
    self.act(c, 'Wake up')
    self.kept(mid, 'auto')
    # Not enough room to walk: the card says so while it is open.
    wide = c.eval(STRIP)['width']
    c.eval("[...document.querySelectorAll('.tabs .tab')].filter((n) => n.getClientRects().length).at(-1).style.marginLeft = '%dpx', true" % (wide - 90))
    c.wait_for(f"{CARD}?.now === 'No room to walk'", timeout=5)
    self.assertEqual(c.eval(CARD)['acts'], ['Nod', 'Sleep'])
    c.eval("[...document.querySelectorAll('.atrium-line-foot button')].at(-1).click(), true")
    c.wait_for("!document.getElementById('atrium-runway') && !document.getElementById('atrium-line-card')", timeout=5)
    self.kept(mid, 'off')
    self.clean(c)

  def test_its_card_by_keys(self):
    """Left and Right run from the figure to the lines and the apps. Enter opens, Escape goes back, Tab stays."""
    mid, c = self.bare(fast=FAST)
    clock = self.widget(self.HTML % ('Clock', 'null'), 'Clock', by=self.owner)
    self.assertEqual(c.eval("document.querySelector('.atrium-figure').tabIndex"), 0)            # alone it can be reached by itself
    self.turn_on(clock, t461.words('Words'))
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    now = lambda: c.eval("document.activeElement.className")
    self.assertEqual(c.eval("document.querySelector('.atrium-figure').tabIndex"), -1)
    c.eval("document.querySelector('.atrium-line-item').focus(), true")
    self.key(c, 'ArrowLeft')
    self.assertEqual(now(), 'atrium-figure')
    self.figure_is(c, 'rest')
    x = c.eval(X)
    time.sleep(1.5)                                                                          # it stays where it is while the keys are on it
    self.assertEqual((c.eval(X), c.eval(IS)), (x, 'rest'))
    self.key(c, 'Enter')
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.assertEqual(c.eval(CARD)['at'], 'Walk')
    for key, want in (('Tab', 'Walk'), ('ArrowRight', 'Nod'), ('ArrowRight', 'Sleep'), ('ArrowDown', 'Show on mobile'), ('ArrowDown', 'Remove from header bar'), ('ArrowLeft', 'Open'), ('ArrowUp', 'Show on mobile'), ('ArrowUp', 'Nod'), ('ArrowLeft', 'Walk'),
                      ('ArrowUp', 'Open'), ('ArrowDown', 'Walk'), ('ArrowLeft', 'Remove from header bar'), ('Home', 'Walk'), ('End', 'Remove from header bar'), ('ArrowRight', 'Walk')):
      self.key(c, key)
      self.assertEqual(c.eval(CARD)['at'], want, key)
    self.key(c, 'Escape')
    self.assertEqual((c.eval(CARD), now()), (None, 'atrium-figure'))
    self.key(c, 'ArrowRight')
    self.assertEqual(now(), 'atrium-line-item')
    self.figure_is(c, 'up')                                                                  # and then it walks again
    # Its room goes while the keys are on it: they go to what is still there.
    c.eval("document.querySelector('.atrium-figure').focus(), true")
    c.eval("[...document.querySelectorAll('.tabs .tab')].filter((n) => n.getClientRects().length).at(-1).style.marginLeft = '%dpx', true" % c.eval(STRIP)['width'])
    c.wait_for("document.getElementById('atrium-runway').hidden", timeout=5)
    self.assertEqual(now(), 'atrium-line-item')
    self.clean(c)

  def test_the_owners_choice_outlives_what_the_widget_sends(self):
    mid = self.widget(self.HTML % ('Figure', J(line())), 'Figure')
    self.turn_on(mid, line())
    c = self.page()
    c.eval(SLOW)
    self.show(c, mid)
    self.frame(c, 'Figure', '__boot')
    self.tap_figure(c)
    self.act(c, 'Sleep')
    self.kept(mid, 'sleep')
    self.assertEqual(self.frame(c, 'Figure', 'told.at(-1).mode'), 'sleep')
    said = lambda **more: self.frame(c, 'Figure', f"code(LyraWidget.island.set({J(line(runway=figure(**more)))})).then((r) => r.runway.mode)")
    self.assertEqual(said(idle=['nod']), 'sleep')                                            # an update that says nothing about it
    self.kept(mid, 'sleep')
    awake = {k: v for k, v in figure()['clips'].items() if k != 'sleep'}
    self.assertEqual(said(clips=awake, actions=figure()['actions'][:2]), 'auto')             # a figure that cannot sleep
    self.assertEqual(said(mode='rest'), 'rest')                                              # the widget has asked the reader
    self.kept(mid, 'rest')
    self.clean(c)

  def test_authored_curves_outlive_the_app(self):
    """Pin two paths, close the second app mid-stroke and reload in a chat without widgets."""
    def drawing(curve=None):
      # A stationary first dot provides exactly the same root and nib on every board clock.
      pen = {'size': [36, 12], 'fill': 'ink', 'strokes': [[32, 0, 32, 0], [0, 0, 80, 0]], 'ms': 3600,
             'brush': {'shape': 3, 'reach': 40, 'timing': [[3, 1], [9, 1]]}}
      scene = {'steps': [{'wait': 3800, 'props': {'pen': [[0, 0]]}}]}
      fig = figure(props={'pen': pen}, scenes={'draw': scene})
      if curve is not None:
        fig['curve'] = curve
      return line(runway=fig)

    # Shorten idle waits and disable random travel between scenes. Measure the actual SVG ribbon between its two edges.
    clock = 'window.__pace = { scene: 1, stroll: 0, walk: [4600, 4601] };' + FAST
    measure = r"""window.sample = () => {
      const p = document.querySelectorAll('.atrium-figure path')[3], prop = document.querySelector('.atrium-prop');
      const d = p?.getAttribute('d')?.match(/-?[\d.]+/g)?.map(Number);
      if (!prop || d?.length !== 100) return;
      const point = j => [0, 1].map(k => (d[2*j+k] + d[2*(49-j)+k]) / 2);
      const [[x,y],[mx,my],[tx,ty]] = [0,12,24].map(point);
      if (x !== 108 || y !== 58 || ty !== 64 || tx <= 0 || tx >= 80) return;
      const dx = tx - x, dy = ty - y;
      return {tx, prop, d, mid: [mx, my], bend: ((my-y)*dx - (mx-x)*dy) / (dx*dx + dy*dy)};
    }; true"""
    first, c = self.bare(drawing([0, 0]), fast=clock)
    c.eval(measure)
    c.wait_for('sample()?.tx === 32 && Math.abs(sample().bend) < .001 && (window.straight = sample().d, true)', timeout=10)
    second = self.widget(self.HTML % ('Second', J(drawing([20, 20]))), 'Second')
    self.turn_on(second)
    self.launch(c, second)
    self.assertTrue(self.frame(c, 'Second', '__boot.then(r => r.on)'))
    end = time.time() + 8
    while time.time() < end:
      saved = [i['runway']['sha'] for i in self.bar() if i.get('runway')]
      if len(saved) == 2:
        break
      time.sleep(.1)
    self.assertEqual(len(set(saved)), 2)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{first}')
    arc = "document.querySelector('.atrium-figure')?.ariaLabel === 'Second' && Math.abs(sample()?.bend - .15) < .001"
    c.wait_for(arc + ' && sample().tx === 32 && sample().d.join() !== straight.join()', timeout=12)
    c.wait_for(arc + """ && sample().tx < 25 && (() => {
      window.beforeClose = sample();
      document.querySelector('.lw-card.is-floating .is-tl-red').click();
      return true;
    })()""", timeout=10)
    closed = "!document.querySelector('.lw-card, iframe')"
    c.wait_for(closed, timeout=5)
    c.wait_for(arc + ' && sample().prop === beforeClose.prop && sample().tx > beforeClose.tx + 8', timeout=3)
    c.wait_for(arc + ' && !beforeClose.prop.isConnected && sample().tx < 35', timeout=10)
    self.assertTrue(c.eval(closed))
    self.clean(c)

    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': clock})
    c.send('Page.reload')
    c.wait_for('!window.beforeClose && typeof S !== "undefined" && !!S.board', timeout=20)
    c.eval(measure)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    c.wait_for(arc + ' && sample().tx < 35', timeout=12)
    c.wait_for(arc + ' && sample().tx > 45', timeout=4)
    self.assertTrue(c.eval(closed))
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.wait_for("!document.querySelector('.atrium-prop') && !sample()", timeout=5)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'no-preference'}]})
    c.wait_for(arc, timeout=10)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{second}')
    c.wait_for("!document.querySelector('#atrium-runway, .atrium-prop')", timeout=8)
    self.assertEqual(self.bar(), [])

    # Re-pin with no curve. At the same dot this is the original version 4 midpoint.
    c.send('Emulation.setEmulatedMedia', {'features': []})
    self.turn_on(first, drawing())
    c.wait_for("sample()?.tx === 32 && (window.legacy = sample().mid, true)", timeout=10)
    for got, want in zip(c.eval('legacy'), (66.77, 9.65)):
      self.assertAlmostEqual(got, want, delta=.02)
    self.clean(c)

  def test_one_figure_at_a_time(self):
    first, c = self.bare(fast=SLOW)
    second = self.widget(self.HTML % ('Second', J(line())), 'Second')
    self.show(c, second)
    self.frame(c, 'Second', '__boot')
    self.board_click(c, self.card(second) + ' [aria-haspopup=menu]')
    c.wait_for("!!document.querySelector('[data-lw-act=line]')", timeout=5)
    c.eval("document.querySelector('[data-lw-act=line]').click(), true")
    self.said(c, 'It is on, but another widget already uses the free part of the header.')
    self.assertEqual(c.eval("[document.querySelectorAll('.atrium-figure').length, document.querySelector('.atrium-figure').ariaLabel]"), [1, 'Figure'])
    state = self.frame(c, 'Second', 'told.at(-1)')
    self.assertEqual((state['on'], state['state'], state['taken']), (True, 'hidden', True))
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{first}')
    c.wait_for("document.querySelector('.atrium-figure')?.ariaLabel === 'Second'", timeout=8)
    state = self.frame(c, 'Second', 'told.at(-1)')
    self.assertEqual((state['state'], state['taken']), ('roam', False))
    self.clean(c)

  def test_an_open_card_goes_with_its_figure(self):
    """Another widget's figure takes the place while the card is open. The card closes, so none of its buttons can reach the wrong widget."""
    first, c = self.bare(fast=SLOW)
    second = self.widget('<title>Second</title>Second', 'Second')
    self.turn_on(second, line(frames=[{'text': 'Hello'}], rows=[{'text': 'Row of Second'}]))
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    after = """(() => { const b = document.querySelector('.atrium-figure'), at = document.activeElement;
      return { label: b.ariaLabel, open: b.getAttribute('aria-expanded'), of: b.getAttribute('aria-controls'), card: !!document.getElementById('atrium-line-card'), lost: at === document.body }; })()"""
    shut = lambda label: {'label': label, 'open': 'false', 'of': None, 'card': False, 'lost': False}
    now = lambda label: c.wait_for(f"document.querySelector('.atrium-figure').ariaLabel === {J(label)}", timeout=8)
    self.assertEqual(self.tap_figure(c)['title'], 'Figure')
    self.owner.call('PUT', '/api/v1/atrium/bar/order', {'message_ids': [second, first]})     # in another tab
    now('Second')
    self.assertEqual(c.eval(after), shut('Second'))
    card = self.tap_figure(c)
    self.assertEqual((card['title'], card['rows']), ('Second', ['Row of Second']))
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{second}')
    now('Figure')
    self.assertEqual(c.eval(after), shut('Figure'))
    self.assertEqual(self.tap_figure(c)['title'], 'Figure')
    c.eval("[...document.querySelectorAll('.atrium-line-foot button')].at(-1).click(), true")
    c.wait_for("!document.getElementById('atrium-runway')", timeout=5)
    self.kept(first, 'off')
    # The card of words alone has no buttons of a figure, and no empty row for them.
    self.turn_on(second, {'v': 1, 'frames': [{'text': 'Hello'}], 'rows': [{'text': 'Row of Second'}]})
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    self.tap(c, '.atrium-line-item')
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    self.assertEqual(c.eval("[...document.getElementById('atrium-line-card').children].map((n) => [n.className, n.getClientRects().length])"),
                     [['atrium-line-head', 1], ['atrium-line-rows', 1], ['atrium-line-foot', 1]])
    self.clean(c)

  def test_it_stops_for_the_pointer(self):
    """A pointer on its way there finds a figure that stands still, and one press opens the card."""
    _mid, c = self.bare()
    self.figure_is(c, 'up')
    time.sleep(1.6)
    x0, x1 = c.eval(X), c.eval('new Promise((r) => setTimeout(() => r(%s), 200))' % X)
    way = 1 if x1 > x0 else -1
    at = x1 + 20 + way * 90
    self.mouse(c, 'mouseMoved', (at, 300))                                                   # below the header it does not count
    self.mouse(c, 'mouseMoved', (at, 40))
    self.figure_is(c, 'rest')
    time.sleep(2.5)
    x = c.eval(X)
    self.assertGreater((at - x - 20) * way, 20)
    time.sleep(1)
    self.assertEqual((c.eval(X), c.eval(IS)), (x, 'rest'))
    self.tap_figure(c)
    self.assertEqual(c.eval(X), x)
    self.key(c, 'Escape')
    self.mouse(c, 'mouseMoved', (at, 500))
    c.eval('document.activeElement.blur(), true')
    self.figure_is(c, 'up')
    self.clean(c)

  def test_no_walk_while_typing(self):
    _mid, c = self.bare(fast='window.__pace = { first: [1200, 1201], typing: 700 };' + FAST)
    c.eval("document.querySelector('.composer textarea').focus(), true")
    self.assertEqual(c.eval('document.activeElement.tagName'), 'TEXTAREA')
    for _ in range(8):
      c.send('Input.insertText', {'text': 'a'})
      time.sleep(.25)
      self.assertEqual((c.eval(IS), c.eval('__env.typing()')), ('rest', True))
    self.clean(c)

  def test_reduced_motion(self):
    _mid, c = self.bare(calm=True)
    look = lambda: c.eval("[...document.querySelectorAll('.atrium-figure path')].map((p) => p.getAttribute('d')).join()")
    was, x = look(), c.eval(X)
    time.sleep(1.5)
    self.assertEqual((look(), c.eval(X), c.eval(IS), c.eval("getComputedStyle(document.querySelector('.atrium-figure')).animationName")), (was, x, 'rest', 'none'))
    self.assertEqual(self.tap_figure(c)['acts'], ['Walk', 'Sleep'])                          # what only plays is left out
    self.act(c, 'Walk')
    self.assertGreater(abs(c.eval(X) - x), 60)                                               # there at once
    self.act(c, 'Sleep')
    self.figure_is(c, 'asleep')
    low = look()
    self.assertNotEqual(low, was)
    time.sleep(.8)
    self.assertEqual(look(), low)
    # The reader turns it off again: it moves from then on.
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'no-preference'}]})
    c.eval(f"new Promise((r) => {{ const t0 = Date.now(), was = {J(low)}, look = () => {{ const now = [...document.querySelectorAll('.atrium-figure path')].map((p) => p.getAttribute('d')).join(); now !== was || Date.now() - t0 > 4000 ? r(now !== was) : setTimeout(look, 50); }}; look(); }})")
    self.assertNotEqual(look(), low)
    self.clean(c)

  def test_light_and_dark(self):
    fills = ['ink', 'ink2', 'mark', 'accent', 'ok', 'warn', 'muted']
    shapes = [{'fill': f, 'edge': True} for f in fills]
    box = [[0, 0, 8, 0, 8, 8, 0, 8]] * len(fills)
    doc = line(runway={'size': [40, 28], 'shapes': shapes, 'poses': {'rest': box}})
    _mid, c = self.bare(doc)
    for theme in ('light', 'dark'):
      c.eval(f"document.documentElement.dataset.theme = '{theme}', true")
      c.eval('new Promise((r) => setTimeout(() => r(true), 400))')
      got = c.eval("""(() => { const css = (n) => getComputedStyle(n), under = css(document.querySelector('.topbar')).backgroundColor;
        return { under, paths: [...document.querySelectorAll('.atrium-figure path')].map((p) => [p.dataset.fill, css(p).fill, css(p).stroke, css(p).paintOrder]) }; })()""")
      self.assertEqual([p[0] for p in got['paths']], fills)
      for fill, colour, edge, order in got['paths']:
        self.assertGreater(contrast(colour, got['under']), 4.5 if fill == 'ink' else 3, (theme, fill, colour))
        self.assertEqual((edge, order), (got['under'], 'stroke'), (theme, fill))
      self.assertEqual(len({p[1] for p in got['paths'][:3]}), 3)
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
