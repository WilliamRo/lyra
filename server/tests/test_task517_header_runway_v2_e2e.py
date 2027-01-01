"""Task #517 in real headless Chrome: the card of a figure in the header, its scenes, its name, and how the figure gets there.

1. The card: what the figure can do, drawn with its own poses, in light, dark and forced colours, with only what there is room for.
2. Scenes: props come up beside the figure, never leave its strip and are gone with the scene. Writing appears stroke by stroke.
3. A name of its own in the tooltip, for a screen reader and in the card.
4. The figure itself travels once and stays in the browser. Its mode is saved without it, also while the page closes.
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

from lyra_server.db import dumps  # noqa: E402
import test_task461_e2e as t461  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task485_e2e as t485  # noqa: E402
import test_task514_header_runway as t514  # noqa: E402
from test_task511_e2e import contrast  # noqa: E402
from test_task514_runway import wide_figure  # noqa: E402
from test_task514_header_runway import CARD, FAST, HEADER, IS, SLOW, X, figure  # noqa: E402

J = json.dumps
ACTS = [{'text': 'Greet', 'play': 'nod', 'pose': 'up'}, {'text': 'Play', 'scene': ['ball', 'far'], 'pose': 'stand', 'prop': 'ball', 'at': [44, 0]}, {'text': 'A crate', 'scene': 'crate', 'prop': 'crate', 'at': [34, 0]},
        {'text': 'Sleep', 'mode': 'sleep', 'off': 'Wake up'}]
# What the page has asked the server for since this was run, as [method, path, length of what it sent].
CALLS = """(() => { if (window.__calls) return true; window.__calls = []; const real = window.fetch; window.fetch = (path, o = {}) => { if (/atrium\\/bar/.test(path)) __calls.push([o.method || 'GET', path, (o.body || '').length, o.body || '']); return real(path, o); }; return true; })()"""
# From here on what fits __stop waits before it leaves the page, and the answer to what fits __late before it gets there. __go lets them go.
HELD = """(() => { const real = window.fetch, any = /./; window.__held = [];
  const wait = (name) => new Promise((go) => __held.push([name, go])); window.__go = (what = any) => { __held = __held.filter(([name, go]) => !what.test(name) || go()); return true; };
  window.fetch = async (path, o = {}) => { const name = `${o.method || 'GET'} ${path}`; if (window.__stop?.test(name)) await wait(name); const res = await real(path, o); if (window.__late?.test(name)) await wait(name); return res; };
  return true; })()"""
WIDE = "document.querySelector('.atrium-figure').offsetWidth"
PROPS = """[...document.querySelectorAll('.atrium-prop')].map((n) => { const b = n.getBoundingClientRect(), s = getComputedStyle(n); return { x: b.left, y: b.bottom, w: b.width, h: b.height, shade: +s.opacity, hit: s.pointerEvents, back: !!(n.compareDocumentPosition(document.querySelector('.atrium-figure')) & 4), long: [...n.querySelectorAll('path')].reduce((m, p) => m + p.getTotalLength(), 0) }; })"""
# Each button: its text, the corners of every outline drawn on it, and where its picture stands.
DRAWN = """[...document.querySelectorAll('.atrium-line-act')].map((b) => { const strip = b.parentNode.getBoundingClientRect(), r = b.querySelector('svg').getBoundingClientRect(), t = b.querySelector('span'), s = t.getBoundingClientRect();
  return { text: b.textContent, shapes: [...b.querySelectorAll('svg > path')].map((p) => [...p.getAttribute('d').matchAll(/Q(-?[\\d.]+) (-?[\\d.]+) /g)].flatMap((m) => [+m[1], +m[2]])), props: b.querySelectorAll('svg > g > path').length, ground: Math.round((r.bottom - strip.top) * 10) / 10,
    middle: Math.abs(r.left + r.width / 2 - b.getBoundingClientRect().left - b.offsetWidth / 2) < 1, below: s.top >= r.bottom, cut: t.scrollHeight > t.clientHeight + 1 || t.scrollWidth > t.clientWidth + 1 }; })"""


def lively(**more):
  """The block with a ball, a crate, a sum on the wall, two thin lines, and some scenes."""
  base = figure()
  return dict(base, **dict({
    'shapes': base['shapes'] + [{'fill': 'ink', 'open': True, 'width': 3}, {'fill': 'ink2', 'open': True}],
    'poses': {name: pose + [[pose[3][0], pose[3][1], pose[3][0] + 24, pose[3][1] - 8], [pose[3][0], pose[3][1] + 6, pose[3][0] + 24, pose[3][1] + 10]] for name, pose in base['poses'].items()},
    'props': {
      'ball': {'size': [4, 4], 'shapes': [{'fill': 'mark'}], 'poses': {'rest': [[0, 0, 16, 0, 16, 16, 0, 16]]}},
      'crate': {'size': [12, 6], 'shapes': [{'fill': 'ink2'}, {'fill': 'mark', 'open': True, 'width': 2}], 'poses': {'rest': [[0, 0, 48, 0, 40, 24, 8, 24], [8, 4, 40, 4]]}, 'back': True},
      'sum': {'size': [40, 12], 'fill': 'ink2', 'width': 3, 'strokes': [[0, 40, 40, 0], [60, 20, 100, 20], [160, 0, 160, 40]], 'ms': 900, 'back': True}},
    'scenes': {'ball': {'text': 'With the ball', 'steps': [{'play': 'nod', 'times': 3, 'props': {'ball': [[44, 0], [60, 0, 1200]]}}, {'go': 16}, {'play': 'nod', 'props': {'ball': None}}]},
               'far': {'text': 'Far away', 'steps': [{'wait': 1500, 'props': {'ball': [[-400, 20], [800, 20, 1500]], 'crate': [[60, 4]]}}, {'go': 4}]},
               'crate': {'text': 'A crate', 'room': [0, 12], 'steps': [{'wait': 1200, 'props': {'crate': [[40, 0]]}}]},
               'sum': {'text': 'A sum', 'steps': [{'play': 'nod', 'times': 6, 'props': {'sum': [[0, 28]]}}]}},
    'actions': ACTS}, **more))


def line(**more):
  return {'v': 1, 'runway': lively(**more)}


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task517RunwayV2E2E(t514._Runway, t485._Links):
  HTML, tap, bare = (t514.Task514FigureE2E.__dict__[n] for n in ('HTML', 'tap', 'bare'))

  def narrow(self, c, width):
    """Leave the figure so many px."""
    c.eval("(() => { const t = [...document.querySelectorAll('.tabs .tab')].filter((n) => n.getClientRects().length).at(-1); t.style.marginLeft = (parseFloat(t.style.marginLeft) || 0) + %s.width - %d + 'px'; return true; })()" % (t514.STRIP, width))
    c.wait_for(f'{t514.STRIP}.width === {width}', timeout=5)

  def beside(self, c):
    """The pixels of the header 180 px before and behind the strip."""
    left, right, high = c.eval("(() => { const s = document.getElementById('atrium-runway').getBoundingClientRect(); return [s.left, s.right, document.querySelector('.topbar').offsetHeight]; })()")
    return [c.send('Page.captureScreenshot', {'format': 'png', 'clip': {'x': x, 'y': 0, 'width': 180, 'height': high, 'scale': 1}})['data'] for x in (left - 180, right)]

  def changed(self, c, before):
    """By how many of 255 steps a pixel there differs now. Chrome draws a round edge a little lighter or darker the next time."""
    return c.eval('''(async (pairs) => {
      const read = async (s) => {
        const bits = await createImageBitmap(new Blob([Uint8Array.from(atob(s), (x) => x.charCodeAt(0))])), on = new OffscreenCanvas(bits.width, bits.height).getContext('2d');
        on.drawImage(bits, 0, 0);
        return on.getImageData(0, 0, bits.width, bits.height).data;
      };
      let most = 0;
      for (const [a, b] of pairs) { const [p, q] = [await read(a), await read(b)]; p.forEach((v, i) => { most = Math.max(most, Math.abs(v - q[i])); }); }
      return most;
    })(%s)''' % J(list(zip(before, self.beside(c)))))

  def another(self, mid, **more):
    """Another device sends another figure."""
    self.owner.call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': line(**more)})

  def unheard(self, mid, **more):
    """The server has another figure, and nobody is told."""
    with self.home.app.db.tx() as tx:
      tx.execute('UPDATE meta SET value=? WHERE key=?', (dumps(lively(**more)), f'atrium_bar_runway:{mid}'))

  def back(self, c):
    """The page loses Lyra and finds it again."""
    c.eval('dropConnection(S.es); clearTimeout(S.conn.timer); clearInterval(S.conn.tick); connectEvents(), true')

  def now(self, c, text, timeout=8):
    c.wait_for(f'{CARD}?.now === {J(text)}', timeout=timeout)

  # === 1. The card ===

  def test_a_card_of_poses(self):
    """Its buttons are the figure in its own poses, on one ground, each over its word. It fits, and every word can be read."""
    _mid, c = self.bare(line(label='Cube'), fast=SLOW)
    poses = lively()['poses']
    for theme in ('light', 'dark'):
      c.eval(f"document.documentElement.dataset.theme = '{theme}', true")
      self.assertEqual({k: v for k, v in self.tap_figure(c).items() if k != 'rows'}, {'title': 'Cube', 'acts': ['Greet', 'Play', 'A crate', 'Sleep'], 'now': 'Resting', 'at': 'Greet'})
      c.eval('new Promise((r) => setTimeout(() => r(true), 350))')
      got = c.eval(DRAWN)
      for b, pose, props in zip(got, ('up', 'stand', 'rest', 'low'), (0, 1, 2, 0)):
        want = poses[pose][:4] + [poses[pose][4][2:2], poses[pose][5][2:2]]                  # a line of two points has no corner between them
        self.assertEqual((b['shapes'][:4], b['props'], b['ground'], b['middle'], b['below'], b['cut']), (want[:4], props, 47, True, True, False), (theme, b['text']))
      self.assertEqual(c.eval("""(() => { const card = document.getElementById('atrium-line-card'), r = card.getBoundingClientRect(), f = document.querySelector('.atrium-figure').getBoundingClientRect(), css = (n) => getComputedStyle(n);
        return [r.width, card.scrollWidth <= card.clientWidth, Math.abs(r.left + r.width / 2 - f.left - f.width / 2) < 1, [...card.querySelectorAll('.atrium-line-foot button')].map((b) => [b.textContent, css(b).borderTopWidth, b.offsetHeight]), css(card.querySelector('.atrium-line-foot')).borderTopWidth, [...card.querySelectorAll('.atrium-line-act')].every((b) => b.offsetHeight >= 74 && b.offsetWidth >= 60)]; })()"""),
                       [284, True, True, [['Show on mobile', '0px', 26], ['Open', '0px', 26], ['Remove from header bar', '0px', 26]], '0px', True])
      # What is read against what is behind it, and what is drawn against the strip of paper.
      for what, ink, under, least in c.eval("""(() => { const css = (n) => getComputedStyle(n), card = document.getElementById('atrium-line-card'), q = (s) => card.querySelector(s), ground = css(card).backgroundColor, paper = css(q('.atrium-line-acts')).backgroundColor;
          return [['title', css(q('h3')).color, ground, 7], ['now', css(q('.atrium-line-now')).color, ground, 4.5], ['foot', css(q('.atrium-line-foot button')).color, ground, 4.5], ['word', css(q('.atrium-line-act')).color, paper, 7],
            ['line', css(q('.atrium-line-act path[data-open]')).stroke, paper, 7], ['edge', css(q('.atrium-line-act path[data-edge]')).stroke, paper, 0], ['ink', css(q('.atrium-line-act path')).fill, paper, 3]]; })()"""):
        self.assertGreaterEqual(contrast(ink, under), max(least, 1), (theme, what, ink, under))
        if what == 'edge':
          self.assertEqual(ink, under)
      self.shut(c)
    self.clean(c)

  def test_a_figure_from_before(self):
    """One without any of the new keys: its buttons show the pose a clip is known by. Three of them make a narrower card."""
    _mid, c = self.bare(fast=SLOW)
    self.assertEqual(self.tap_figure(c)['acts'], ['Walk', 'Nod', 'Sleep'])
    poses = figure()['poses']
    self.assertEqual([b['shapes'] for b in c.eval(DRAWN)], [poses['step0'], poses['up'], poses['low']])
    self.assertEqual(c.eval("document.getElementById('atrium-line-card').offsetWidth"), 236)
    self.clean(c)

  def test_lines_and_forced_colours(self):
    """An open line is a stroke with round ends and nothing inside. In forced colours all is drawn in the colour of text."""
    _mid, c = self.bare(line(), fast=SLOW)
    self.tap_figure(c)
    look = """['.atrium-figure', '.atrium-line-act'].map((at) => [...document.querySelector(at).querySelectorAll('path')].slice(2).map((p) => { const s = getComputedStyle(p); return [s.fill, s.stroke, s.strokeWidth, s.strokeLinecap, s.paintOrder]; }))"""
    canvas, text = c.eval("(() => { const n = document.body.appendChild(document.createElement('i')); n.style.cssText = 'color:CanvasText;background:Canvas'; const s = getComputedStyle(n), out = [s.backgroundColor, s.color]; n.remove(); return out; })()")
    header, card = c.eval(look)
    ink, ink2 = header[2][1], header[3][1]
    self.assertNotEqual(ink, ink2)
    for at in (header, card):
      self.assertEqual([p[0] for p in at[2:]], ['none', 'none'])
      self.assertEqual([p[1:] for p in at[2:]], [[ink, '3px', 'round', 'normal'], [ink2, '4px', 'round', 'normal']])        # 1 px on a grid of 4 if it does not say
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
    canvas, text = c.eval("(() => { const n = document.body.appendChild(document.createElement('i')); n.style.cssText = 'color:CanvasText;background:Canvas'; const s = getComputedStyle(n), out = [s.backgroundColor, s.color]; n.remove(); return out; })()")
    for at in c.eval(look):
      self.assertEqual([p[:2] for p in at], [[text, canvas], [text, 'none'], ['none', text], ['none', text]])
    self.clean(c)

  def test_under_matches_each_ground(self):
    """The same drawing uses the header behind it, the paper in the card and Canvas in forced colours."""
    doc = line()
    fig = doc['runway']
    fig['shapes'][3:5] = [{'fill': 'under'}, {'fill': 'under', 'open': True, 'width': 1}]
    fig['props']['crate']['shapes'] = [{'fill': 'under', 'edge': True}, {'fill': 'under', 'open': True, 'width': 2}]
    fig['scenes']['crate']['steps'][0]['wait'] = 10000
    _mid, c = self.bare(doc, fast=SLOW)
    self.tap_figure(c)
    self.act(c, 'A crate')
    c.wait_for("!!document.querySelector('.atrium-prop path[data-open]')", timeout=5)
    look = """(() => {
      const paint = (selector) => [...document.querySelectorAll(selector + '[data-fill="under"]')].map((p) => {
        const s = getComputedStyle(p); return [s.color, s.fill, s.stroke, s.strokeWidth];
      });
      const ground = (selector) => getComputedStyle(document.querySelector(selector)).backgroundColor;
      return [[ground('.topbar'), paint('.atrium-figure path'), paint('.atrium-prop path')],
              [ground('.atrium-line-acts'), paint('.atrium-line-act:first-child svg > path'), paint('.atrium-line-act svg > g > path')]];
    })()"""
    grounds = []
    for theme in ('light', 'dark', 'forced'):
      if theme == 'forced':
        c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'forced-colors', 'value': 'active'}]})
        self.assertTrue(c.eval("matchMedia('(forced-colors: active)').matches"))
      else:
        c.eval(f"document.documentElement.dataset.theme = '{theme}', true")
      header, card = c.eval(look)
      if theme != 'forced':
        self.assertNotEqual(header[0], card[0])
        grounds.append((header[0], card[0]))
      else:
        self.assertEqual(header[0], card[0])
      for ground, drawing, prop in (header, card):
        self.assertEqual(drawing, [[ground, ground, 'none', '1px'], [ground, 'none', ground, '1px']], theme)
        self.assertEqual(prop, [[ground, ground, ground, '2.8px'], [ground, 'none', ground, '2px']], theme)
    self.assertNotEqual(grounds[0], grounds[1])
    self.clean(c)

  def test_only_what_there_is_room_for(self):
    """The card follows the header while it is open. A button that goes takes the keys to its neighbor, not out of the card."""
    acts = [{'text': 'Walk', 'go': 'far'}] + ACTS[1:]
    _mid, c = self.bare(line(actions=acts, scenes={**lively()['scenes'], 'ball': {'text': 'With the ball', 'room': [0, 90], 'steps': [{'wait': 400}]}}), fast=SLOW)
    self.assertEqual(self.tap_figure(c)['acts'], ['Walk', 'Play', 'A crate', 'Sleep'])
    for width, want, note in ((119, ['A crate', 'Sleep'], 'No room to walk'), (62, ['A crate', 'Sleep'], 'No room to walk'), (600, ['Walk', 'Play', 'A crate', 'Sleep'], 'Resting')):
      self.narrow(c, min(width, 400))
      self.now(c, note)
      c.wait_for("(() => { const f = document.querySelector('.atrium-figure').getBoundingClientRect(), s = document.getElementById('atrium-runway').getBoundingClientRect(); return f.left > s.left - .5 && f.right < s.right + .5; })()", timeout=5)
      if width < 100:                                                                        # only now it stands still, and there is room for the crate or not
        want = c.eval(f"__fig.can({J(acts[2])}) ? {J(want)} : ['Sleep']")
      c.wait_for(f'{J(want)}.join() === {CARD}.acts.join()', timeout=5)
      self.assertIn(c.eval(CARD)['at'], want)
      self.assertEqual(c.eval("document.getElementById('atrium-line-card').offsetWidth"), 284 if len(want) == 4 else 236)
    self.clean(c)

  # === 2. Scenes ===

  def test_a_scene_from_a_button(self):
    """The card stays open and says what is going on. Nothing in the header moves for it, and when it is over nothing is left."""
    _mid, c = self.bare(line(), fast=SLOW)
    self.assertEqual(c.eval("(() => { const p = LyraRunway.picture(document, %s, %s, false); return [p.querySelectorAll('g > path').length, p.innerHTML.includes('<text')]; })()" % (J(lively()), J(ACTS[1]))), [1, False])
    was, x = c.eval(HEADER), c.eval(X)
    self.tap_figure(c)
    c.eval("window.__frames = 0; (() => { const real = window.requestAnimationFrame; window.requestAnimationFrame = (fn) => real((t) => { __frames += /tick/.test(fn.name) ? 1 : 0; fn(t); }); })(), true")
    c.eval(f"__fig.act({J({'scene': 'ball'})}), true")
    self.now(c, 'With the ball')
    c.wait_for(f'{PROPS}.length === 1 && {PROPS}[0].shade === 1', timeout=5)
    ball = c.eval(PROPS)[0]
    self.assertEqual((round(ball['w'], 1), round(ball['h'], 1), ball['hit'], ball['back']), (4, 4, 'none', False))
    self.assertAlmostEqual(ball['y'], c.eval("document.querySelector('.atrium-figure').getBoundingClientRect().bottom"), delta=.6)
    side = 1 if ball['x'] > x else -1
    self.assertTrue(4 <= (ball['x'] - x - 40 if side > 0 else x - ball['x'] - 4) <= 21, ball)
    self.assertEqual(c.eval(HEADER), was)
    self.now(c, 'Resting', 12)
    c.wait_for(f'!{PROPS}.length', timeout=3)
    self.assertAlmostEqual((c.eval(X) - x) * side, 16, delta=.2)
    time.sleep(1.3)
    c.eval('__frames = 0, true')
    time.sleep(1.2)
    self.assertEqual((c.eval('__frames'), c.eval(HEADER)), (0, was))
    self.act(c, 'A crate')                                                                     # another, and Sleep in the middle of it
    self.now(c, 'A crate')
    self.assertTrue(c.eval(PROPS)[0]['back'])
    self.act(c, 'Sleep')
    self.now(c, 'Asleep')
    c.wait_for(f'!{PROPS}.length', timeout=2)
    self.clean(c)

  def test_a_prop_never_leaves_its_strip(self):
    """One that flies far across the header is not seen over the tabs, the apps or Search, and nothing there can be hit by mistake."""
    _mid, c = self.bare(line(), fast=SLOW)
    self.mouse(c, 'mouseMoved', (700, 600))
    self.narrow(c, 300)
    before = self.beside(c)
    c.eval(f"__fig.act({J({'scene': 'far'})}), true")
    c.wait_for(f'{PROPS}.length === 2', timeout=5)
    seen, over, end = set(), 0, time.time() + 4
    while 'gone' not in seen and time.time() < end:
      spot = c.eval(f"(() => {{ const p = {PROPS}, s = document.getElementById('atrium-runway').getBoundingClientRect(); return p.length ? Math.min(...p.map((q) => q.x)) < s.left ? 'before' : Math.max(...p.map((q) => q.x + q.w)) > s.right ? 'behind' : 'inside' : 'gone'; }})()")
      seen.add(spot)
      if spot in ('before', 'behind'):
        over += 1
        self.assertLess(self.changed(c, before), 40, spot)                                     # the ball differs by more than 100
    self.assertTrue(over > 1 and seen >= {'before', 'inside', 'behind', 'gone'}, (over, seen))
    self.clean(c)

  def test_writing(self):
    """Stroke by stroke behind the figure, as plain lines: no text, no markup. Then it fades."""
    _mid, c = self.bare(line(), fast=SLOW)
    c.eval(f"__fig.act({J({'scene': 'sum'})}), true")
    c.wait_for(f'{PROPS}.length === 1', timeout=5)
    long = []
    for _ in range(12):
      long.append(c.eval(f'({PROPS}[0] || {{}}).long || 0'))
      time.sleep(.1)
    self.assertEqual(sorted(long), long)
    self.assertAlmostEqual(long[-1], 40 * 2 ** .5 + 40 + 40, delta=.5)
    self.assertGreater(len(set(long)), 5)
    self.assertEqual(c.eval("(() => { const n = document.querySelector('.atrium-prop'); return [n.children.length, n.firstChild.tagName, n.textContent, getComputedStyle(n.firstChild).fill, n.style.transform.includes('scale')]; })()"), [1, 'path', '', 'none', False])
    self.assertTrue(c.eval(PROPS)[0]['back'])
    c.wait_for(f'{PROPS}.length && {PROPS}[0].shade < .8', timeout=8)
    c.wait_for(f'!{PROPS}.length', timeout=3)
    self.clean(c)

  def test_by_itself(self):
    """Now and then a scene takes the place of a walk. A hidden page ends it at once, and there is none with reduced motion."""
    _mid, c = self.bare(line(), fast='window.__pace = { scene: 1 };' + FAST)
    self.narrow(c, 200)                                                                      # it walks to where the scene is played: a short way
    c.wait_for(f'{PROPS}.length > 0', timeout=15)
    c.eval("Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }), document.dispatchEvent(new Event('visibilitychange')), true")
    self.assertEqual((c.eval(PROPS), c.eval('__fig.state().text')), ([], ''))
    c.eval("Object.defineProperty(document, 'hidden', { configurable: true, get: () => false }), document.dispatchEvent(new Event('visibilitychange')), true")
    c.wait_for(f'{PROPS}.length > 0', timeout=20)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'reduce'}]})
    c.wait_for(f'!{PROPS}.length', timeout=3)
    for _ in range(12):
      self.assertEqual((c.eval(PROPS), c.eval(IS)), ([], 'rest'))
      time.sleep(.1)
    self.assertEqual(self.tap_figure(c)['acts'], ['Sleep'])                                  # the others would only play something
    self.clean(c)

  # === 3. Its name ===

  def test_a_name_of_its_own(self):
    mid = self.widget(self.HTML % ('Figure', J(line(label='Cube'))), 'Figure')
    self.turn_on(mid, line())
    c = self.page()
    c.eval(SLOW)
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=10)
    c.eval(CALLS)
    tip = lambda: c.eval("(() => { const b = document.querySelector('.atrium-figure'); return [b.dataset.tip, b.ariaLabel, document.querySelectorAll('.atrium-figure').length]; })()")
    self.assertEqual(tip(), ['Figure', 'Figure', 1])
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Figure', '__boot').get('runway')['label'], 'Cube')
    self.assertEqual(tip(), ['Cube', 'Cube', 1])
    self.assertEqual(self.tap_figure(c)['title'], 'Cube')
    said = lambda **more: self.frame(c, 'Figure', f"code(LyraWidget.island.set({J(line(**more))})).then((r) => r.runway ? r.runway.label : r)")
    kept = lambda: next((i['runway'].get('label') for i in self.bar() if i['message_id'] == mid), None)
    self.assertEqual((said(), tip()[0]), ('Cube', 'Cube'))                                   # it says nothing about it
    self.assertEqual((said(label='  忘 \n 忘 '), tip()[0], c.eval(CARD)['title'], self.frame(c, 'Figure', 'told.at(-1).label')), ('忘 忘',) * 4)
    self.assertEqual(said(label='<b>x</b>'), '<b>x</b>')
    self.assertEqual(c.eval("[document.querySelector('#atrium-line-card h3').innerHTML, document.querySelector('#atrium-line-card b')]"), ['&lt;b&gt;x&lt;/b&gt;', None])
    self.assertEqual(said(label='a' * 41), 'bad_line: runway.label: up to 40 characters of text')
    self.assertEqual((said(label=''), tip()[0]), ('', 'Figure'))                              # and now it has none
    end = time.time() + 9
    while kept() is not None and time.time() < end:
      time.sleep(.1)
    self.assertIsNone(kept())
    # A new title of the widget is the name of a figure without its own.
    self.assertEqual(self.owner.call('PUT', f'/api/v1/messages/{mid}/widget/name', {'name': 'Other name'}) and self.owner.call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': {**line(), 'frames': [{'text': 'Hi'}]}})['bar']['items'][0]['title'], 'Other name')
    c.wait_for("document.querySelector('.atrium-figure').ariaLabel === 'Other name'", timeout=8)
    self.assertEqual((tip()[0], c.eval(CARD)['title']), ('Other name', 'Other name'))
    self.assertEqual(c.eval("__calls.filter((x) => x[0] === 'GET' && x[1].includes('/runway')).length"), 0)      # none of that has fetched the figure again
    self.assertEqual(c.eval("__calls.filter((x) => x[3].includes('poses')).length"), 0)
    self.clean(c)

  # === 4. How it travels ===

  def test_it_travels_once(self):
    """The bar says which figure it is. The page asks for it once, and later the browser has it."""
    mid, c = self.bare(line(), fast=SLOW)
    item = next(i for i in self.bar() if i['message_id'] == mid)
    self.assertEqual((sorted(item), list(item['runway'])), (['conversation_id', 'doc', 'message_id', 'mobile', 'runway', 'title', 'updated_at'], ['sha']))
    got = lambda: c.eval("performance.getEntriesByType('resource').filter((r) => /\\/runway\\?v=/.test(r.name)).map((r) => [new URL(r.name).pathname, new URL(r.name).search, r.transferSize > 0])")
    path = f'/api/v1/atrium/bar/{mid}/runway'
    self.assertEqual(got(), [[path, '?v=' + item['runway']['sha'], True]])
    # The bar changes in many ways, and the figure is the same.
    clock = self.widget(self.HTML % ('Clock', 'null'), 'Clock', by=self.owner)
    self.turn_on(clock, t461.words('Words'))
    c.wait_for("!!document.querySelector('.atrium-line-item')", timeout=8)
    self.owner.call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': {'v': 1, 'frames': [], 'runway': {'sha': item['runway']['sha'], 'mode': 'sleep', 'label': 'Cube'}}})
    self.figure_is(c, 'asleep')
    self.owner.call('PUT', '/api/v1/atrium/bar/order', {'message_ids': [clock, mid]})
    c.wait_for("document.querySelector('.atrium-figure').ariaLabel === 'Cube'", timeout=8)
    self.assertEqual(len(got()), 1)
    c.eval('window.__old = true')
    c.send('Page.reload')
    c.wait_for('!window.__old && typeof S !== "undefined" && !!S.board', timeout=20)
    c.wait_for(f"!!document.querySelector('.atrium-figure path[d]') && {IS} === 'asleep'", timeout=10)
    self.assertEqual(got(), [[path, '?v=' + item['runway']['sha'], False]])                   # from the browser's cache
    # Another figure takes its place. Until it is here the one from before is shown.
    other = self.owner.call('PUT', f'/api/v1/atrium/bar/{mid}', {'doc': line(size=[44, 28])})['bar']['items']
    sha = next(i['runway']['sha'] for i in other if i['message_id'] == mid)
    c.wait_for("document.querySelector('.atrium-figure').offsetWidth === 44", timeout=8)
    self.assertEqual(got()[1:], [[path, '?v=' + sha, True]])
    self.clean(c)

  def test_a_press_is_saved_without_the_figure(self):
    """Also while the page closes, when a browser takes no more than 64 KB, and with the largest figure there can be."""
    big = wide_figure(40, 130, 3)
    big.update(clips={'sleep': {'poses': ['p1', 'rest'], 'ms': 4000}}, actions=[{'text': 'Sleep', 'mode': 'sleep', 'off': 'Wake up'}])
    self.assertGreater(len(dumps(big)), 126_000)
    mid, c = self.bare({'v': 1, 'runway': big}, fast=SLOW)
    c.eval(CALLS)
    self.tap_figure(c)
    self.act(c, 'Sleep')
    self.kept(mid, 'sleep')
    sent = c.eval("__calls.filter((x) => x[0] === 'PUT')")
    self.assertEqual((len(sent), json.loads(sent[0][3])['doc']['runway'].keys()), (1, {'sha', 'mode'}))
    self.assertLess(sent[0][2], 200)
    self.act(c, 'Wake up')                                                                   # this one waits, as there was one just now
    self.act(c, 'Sleep')
    self.act(c, 'Wake up')
    c.wait_for(f"{CARD}.acts.join() === 'Sleep'", timeout=3)
    self.assertEqual(c.eval("__calls.filter((x) => x[0] === 'PUT').length"), 1)
    c.send('Page.navigate', {'url': 'about:blank'})
    self.kept(mid, 'auto', timeout=4)

  def test_a_press_after_another_tab_has_changed_it(self):
    """This tab has not heard of the other figure yet, so it names the old one. The server asks for all of it, and the press is not lost."""
    mid, c = self.bare(line(), fast=SLOW)
    mine = next(i for i in self.bar() if i['message_id'] == mid)['runway']['sha']
    c.eval(CALLS)
    self.unheard(mid, actions=ACTS[:1])
    self.assertNotEqual(next(i for i in self.bar() if i['message_id'] == mid)['runway']['sha'], mine)
    self.tap_figure(c)
    self.act(c, 'Sleep')
    self.kept(mid, 'sleep')
    self.assertEqual(next(i for i in self.bar() if i['message_id'] == mid)['runway'], {'sha': mine, 'mode': 'sleep'})
    self.assertEqual(c.eval("__calls.filter((x) => x[0] === 'PUT').map((x) => x[3].includes('poses'))"), [False, True])
    self.now(c, 'Asleep')
    self.assertEqual(c.eval(CARD)['acts'][-1], 'Wake up')
    self.clean(c)

  def test_a_press_while_the_next_figure_is_on_its_way(self):
    """The figure is replaced twice before this tab has the next one. What that one can do is not known, so a press waits for it. The answer is the second one, and it is asked for only once."""
    mid, c = self.bare(line(), fast=SLOW)
    c.eval(CALLS)
    c.eval(HELD)
    c.eval('window.__stop = /runway/, true')
    self.another(mid, size=[44, 28])
    c.wait_for('__held.length === 1', timeout=8)
    self.unheard(mid, size=[48, 28])
    self.tap_figure(c)
    self.act(c, 'Sleep')
    time.sleep(.5)
    self.assertEqual((c.eval(f'[{WIDE}, {IS}, {CARD}.acts.at(-1), __calls.length]')), [40, 'rest', 'Sleep', 0])
    c.eval('window.__stop = null, __go()')
    c.wait_for(f'{WIDE} === 48', timeout=8)
    self.act(c, 'Sleep')
    self.kept(mid, 'sleep')
    self.now(c, 'Asleep')
    self.assertEqual(c.eval('__calls.map((x) => x[0])'), ['GET', 'PUT'])
    self.clean(c)

  def test_a_save_without_its_figure_ends(self):
    """The server does not know the figure a save names, and this tab has lost it as well. Nothing leads there today, but it must never go round in circles: one save, then this tab shows what the server has."""
    mid, c = self.bare(line(), fast=SLOW)
    mine = next(i for i in self.bar() if i['message_id'] == mid)['runway']['sha']
    c.eval(CALLS)
    self.unheard(mid, size=[48, 28])
    self.tap_figure(c)
    c.eval("""(() => { const { has, get } = Map.prototype, lost = %s; [...document.querySelectorAll('.atrium-line-act')].at(-1).click();
      Map.prototype.has = function (k) { return k !== lost && has.call(this, k); }; Map.prototype.get = function (k) { return k === lost ? undefined : get.call(this, k); }; return true; })()""" % J(mine))
    c.wait_for(f'{WIDE} === 48', timeout=8)
    time.sleep(1)
    self.assertEqual(c.eval('__calls.map((x) => x[0])'), ['PUT', 'GET'])
    self.clean(c)

  def test_the_answer_is_another_figure(self):
    """Another device changes it there and back while this tab asks: the answer is another one, then the line names the first one again. The tab asks again after a while, or as soon as Lyra is back."""
    mid, c = self.bare(line(), fast=SLOW)
    c.eval(HELD)
    c.eval("(() => { const real = window.setTimeout; window.setTimeout = (f, ms, ...more) => real(f, /runAsked/.test(f) ? window.__wait : ms, ...more); return true; })()")
    for wide, wait in ((44, 1000), (52, 600000)):
      c.eval(f'window.__wait = {wait}, window.__stop = /runway/, true')
      self.another(mid, size=[wide, 28])
      c.wait_for('__held.length === 1', timeout=8)
      self.unheard(mid, size=[48, 28])
      c.eval('window.__stop = /atrium$/, __go()')                                            # the figure comes, and what the line says waits
      c.wait_for("__held.length === 1 && __held[0][0].endsWith('/atrium')", timeout=8)
      self.unheard(mid, size=[wide, 28])
      c.eval('window.__stop = null, __go()')
      if wait > 9999:
        time.sleep(1.5)
        self.assertEqual(c.eval(WIDE), 44)
        self.back(c)
      c.wait_for(f'{WIDE} === {wide}', timeout=8)
    self.clean(c)

  def test_taken_off_while_it_is_on_its_way(self):
    """Another widget with the same figure shows it at once, and so does the first one when it is turned on again. Nobody waits half a minute for a request that is over."""
    one, c = self.bare(line(), title='One', fast=SLOW)
    two = self.widget(self.HTML % ('Two', 'null'), 'Two', by=self.owner)
    self.turn_on(two, line())
    c.eval(HELD)
    c.eval('window.__stop = /runway/, true')
    for mid in (two, one):
      self.another(mid, size=[44, 28])
    c.wait_for('__held.length === 1', timeout=8)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{one}')
    c.wait_for('__held.length === 2', timeout=8)
    c.eval('window.__stop = null, __go()')
    shown = "(() => { const f = document.querySelector('.atrium-figure path[d]')?.closest('.atrium-figure'); return f && f.getClientRects().length ? [f.ariaLabel, f.offsetWidth] : null; })()"
    c.wait_for(f"({shown} || []).join() === 'Two,44'", timeout=8)
    c.eval('window.__stop = /runway/, true')
    self.another(two, size=[48, 28])
    c.wait_for('__held.length === 1', timeout=8)
    self.owner.call('DELETE', f'/api/v1/atrium/bar/{two}')
    c.wait_for(f'!{shown}', timeout=8)
    c.eval('window.__stop = null, __go()')
    self.turn_on(two, line(size=[48, 28]))
    c.wait_for(f"({shown} || []).join() === 'Two,48'", timeout=8)
    self.clean(c)

  def test_news_overtake_the_answer_to_a_save(self):
    """This tab hears of another device's figure before it hears that its own press was saved. From then on it shows the other one."""
    mid, c = self.bare(line(), fast=SLOW)
    c.eval(HELD)
    c.eval('window.__late = /^PUT/, true')
    self.tap_figure(c)
    self.act(c, 'Sleep')
    self.kept(mid, 'sleep')
    self.now(c, 'Asleep')
    self.another(mid, size=[44, 28])
    c.eval("window.__late = /^(PUT|GET .*atrium$)/, true")
    self.back(c)
    c.wait_for("__held.some(([name]) => name.endsWith('/atrium'))", timeout=8)
    c.eval('window.__late = null, __go(/^GET/)')
    time.sleep(.5)
    self.assertEqual(c.eval(f'[__held.length, {WIDE}, {IS}]'), [1, 40, 'asleep'])            # its own press still counts
    c.eval('__go()')
    c.wait_for(f'{WIDE} === 44', timeout=8)
    self.clean(c)

  def test_what_is_no_figure(self):
    """A page that has not loaded the rules for figures yet says what is wrong all the same."""
    words = t461.words('Hi')
    mid = self.widget(self.HTML % ('Figure', J(words)), 'Figure')
    self.turn_on(mid, words)
    c = self.page()
    self.show(c, mid)
    self.assertFalse(c.eval('!!window.LyraRunway'))
    said = [self.frame(c, 'Figure', f'code(LyraWidget.island.set({J(dict(words, runway=none))}))') for none in (False, 0, '')]
    self.assertEqual(said, ['bad_line: runway: expected an object'] * 3)
    self.clean(c)


if __name__ == '__main__':
  unittest.main()
