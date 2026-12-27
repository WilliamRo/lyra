"""Task #526 in real headless Chrome: the Owner's header bar on phones and tablets.

1. A window under 1024 px shows, fetches and times only the widgets the Owner wants there. A tablet held sideways shows all of them.
2. Room: at any width nothing wraps, nothing lies over anything else, and on a phone nothing in the header moves.
3. "Show on mobile": in the card and in the widget's own menu, on a phone too. Every open window follows, and the last press counts.
4. On a phone the card is a sheet with room for a finger. While a chat covers the header nothing runs, and afterwards all is there.
5. A finger on the figure opens its card and makes it look round. It never counts as a pointer that stays near.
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

from cdp import Chrome  # noqa: E402
import test_task437_bridge_e2e as t437  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task444_e2e as t444  # noqa: E402
import test_task461_e2e as t461  # noqa: E402
import test_task514_header_runway as t514  # noqa: E402
from test_task511_e2e import contrast  # noqa: E402

J = json.dumps
SHOTS = os.environ.get('TASK526_SHOT_DIR')
KINDS = {'phone': (390, 844), 'tablet': (1024, 768), 'desk': (1280, 800)}
# From the first moment on: errors, every request, and how often the header has set its clock and drawn its figure.
WATCH = """window.__errs = []; window.__net = []; window.__ticks = { line: 0, figure: 0 };
  window.addEventListener('error', (e) => __errs.push(String(e.message || e.error || e))); window.addEventListener('unhandledrejection', (e) => __errs.push(String(e.reason || e)));
  (() => { const real = window.fetch, later = window.setTimeout, frame = window.requestAnimationFrame;
    window.fetch = async function (path, o = {}) { const name = `${o.method || 'GET'} ${path && path.url || path}`; __net.push([name, o.body || null]);
      if (window.__stop?.test(name)) await new Promise((go) => { window.__go = go; }); return real.apply(window, arguments); };
    window.setTimeout = function (fn) { if (fn && fn.name === 'lineTick') __ticks.line += 1; return later.apply(window, arguments); };
    window.requestAnimationFrame = function (fn) { if (fn && fn.name === 'tick') __ticks.figure += 1; return frame.call(window, fn); }; })();"""
ASKED = """((what) => __net.filter(([n]) => n.includes(what)).map(([n]) => n))"""
# The header as it is drawn: its height, every part, what comes from widgets, and what of that lies over something else or leaves the first row.
LOOK = """(() => { const box = (n) => { const b = n.getBoundingClientRect(); return [b.left, b.top, b.width, b.height].map((v) => Math.round(v * 10) / 10); }, there = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const strip = document.getElementById('atrium-runway'), words = [...document.querySelectorAll('#atrium-line > *')], mine = words.concat(strip && !strip.hidden ? [strip] : []).map(box);
  const parts = [...document.querySelectorAll('.topbar > :not(#atrium-line, #atrium-runway, .is-probe, .tabs), .topbar .tab, .topbar .atrium-cell')].filter(there).map((n) => [n.id || n.dataset.tab || n.className.split(' ')[0], ...box(n)]);
  const over = (a, b) => Math.min(a[0] + a[2], b[0] + b[2]) - Math.max(a[0], b[0]) > .6 && Math.min(a[1] + a[3], b[1] + b[3]) - Math.max(a[1], b[1]) > .6;
  const all = parts.map((p) => p.slice(1)).concat(mine), hits = mine.flatMap((m, i) => all.filter((p, k) => k !== parts.length + i && over(m, p)));
  const height = box(document.querySelector('.topbar'))[3], tabs = box(document.querySelector('.tabs'))[1], foot = tabs > 30 ? tabs : height, s = strip && !strip.hidden && box(strip), f = s && box(document.querySelector('.atrium-figure'));
  const out = words.map(box).concat(f ? [f] : []).filter((b) => b[1] < 0 || b[1] + b[3] > foot + .6 || b[2] < 20 || b[3] < 20).concat(f && (f[0] < s[0] - .6 || f[0] + f[2] > s[0] + s[2] + .6) ? [f] : []);
  return { height, out, wide: document.documentElement.scrollWidth - innerWidth, parts, mine, hits, words: words.map((n) => n.textContent), strip: strip && !strip.hidden ? [strip.dataset.state, box(strip)[2]] : null }; })()"""
# How many px across and down take a finger for this, through its middle.
WIDE = """((what) => { const r = document.querySelector(what).getBoundingClientRect(), hit = (dx, dy) => Number(!!document.elementFromPoint(r.left + r.width / 2 + dx, r.top + r.height / 2 + dy)?.closest(what)), px = Array.from({ length: 121 }, (_, i) => i - 60);
  return [px.reduce((n, d) => n + hit(d, 0), 0), px.reduce((n, d) => n + hit(0, d), 0)]; })"""
SHEET = """(() => { const c = document.getElementById('atrium-line-card'); if (!c) return null; const r = c.getBoundingClientRect(), dark = document.querySelector('.atrium-scrim');
  return { sheet: c.classList.contains('is-sheet'), at: [r.left, r.width, innerHeight - r.bottom].map(Math.round), dark: !!dark && dark.getClientRects().length > 0, still: document.documentElement.classList.contains('atrium-sheet-open'), sideways: c.scrollWidth - c.clientWidth,
    on: c.querySelector('[role=switch]').getAttribute('aria-checked'), at_top: document.elementFromPoint(r.left + r.width / 2, r.top + 20)?.closest('#atrium-line-card') === c }; })()"""
# The buttons of the card that a finger misses when it is 21 px beside their middle.
REACH = """(() => { const c = document.getElementById('atrium-line-card'); return [...c.querySelectorAll('button')].filter((b) => b.getClientRects().length).map((b) => { const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  return [b.getAttribute('aria-label') || b.textContent, ...[[-21, 0], [21, 0], [0, -21], [0, 21]].map(([dx, dy]) => b.contains(document.elementFromPoint(x + dx, y + dy)))]; }).filter((b) => b.includes(false)); })()"""


def words(text='Release 12 is on its way to the stores', short='Release 12', least='R 12', **more):
  return dict(t461.words(text, short={'text': short}, min={'text': least}), **more)


def figure(**more):
  return t514.line(runway=dict(t514.figure(), **more))


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task526HeaderE2E(t514._Runway, unittest.TestCase):
  setUpClass = classmethod(t444.t440.Task440E2E.setUpClass.__func__)
  setUp = t444.t440.Task440E2E.setUp
  _widget, _ops, _clean, _open_conv = (getattr(t444.t440.Task440E2E, n) for n in ('_widget', '_ops', '_clean', '_open_conv'))
  pin, owner = t444.Task444E2E.pin, t461.Task461RoomE2E.__dict__['owner']

  # === Helpers ===

  def page(self, kind, theme='light', calm=True, before=''):
    c = Chrome().open_page(*KINDS[kind], mobile=kind != 'desk')
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}, {'name': 'prefers-reduced-motion', 'value': 'reduce' if calm else 'no-preference'}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': f"localStorage.setItem('lyra.theme', '{theme}');" + WATCH + before})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    self.loaded(c)
    return c

  def loaded(self, c):
    c.wait_for("typeof S !== 'undefined' && !!S.board && S.convs.length > 0 && document.fonts.status === 'loaded'", timeout=15)

  def resize(self, c, width, height=844, mobile=True):
    c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': mobile})

  def look(self, c):
    """The header once it stands still."""
    last, same = None, 0
    for _ in range(60):
      c.wait_for('new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))', timeout=5)
      now = c.eval(LOOK)
      same = same + 1 if now == last else 0
      if same == 4:
        return now
      last = now
    self.fail(f'the header never settles: {last}')

  def mobile(self, mid, on):
    self.owner.call('PATCH', f'/api/v1/atrium/bar/{mid}', {'mobile': on})

  def on(self, mid, doc, mobile):
    self.owner.call('POST', f'/api/v1/atrium/bar/{mid}', {'doc': doc, 'mobile': mobile})

  def kept_mobile(self, mid, want, timeout=6):
    end, got = time.time() + timeout, None
    while time.time() < end:
      got = next((i['mobile'] for i in self.bar() if i['message_id'] == mid), 'off')
      if got == want:
        return
      time.sleep(.05)
    self.assertEqual(got, want)

  def asked(self, c, what):
    return c.eval(f'{ASKED}({J(what)})')

  def wait_words(self, c, want):
    c.wait_for(f"[...document.querySelectorAll('#atrium-line > *')].map((n) => n.textContent).join('|') === {J(want)}", timeout=8)

  def finger(self, c, selector):
    c.tap(*self.at(c, selector))

  def drawn(self, c, count=1):
    c.wait_for(f"document.querySelectorAll('#atrium-line > *').length === {count}", timeout=8)

  def figure_there(self, c):
    c.wait_for("!!document.querySelector('.atrium-figure path[d]')", timeout=8)

  def opened(self, c):
    c.wait_for("!!document.getElementById('atrium-line-card')", timeout=5)
    c.eval("Promise.all(document.getElementById('atrium-line-card').getAnimations().map((a) => a.finished)).then(() => true)")
    return c.eval(SHEET)

  def shut_now(self, c):
    c.wait_for("!document.getElementById('atrium-line-card')", timeout=5)
    self.assertEqual(c.eval("[!!document.querySelector('.atrium-scrim'), document.documentElement.classList.contains('atrium-sheet-open')]"), [False, False])

  def shot(self, c, name):
    if SHOTS:
      c.screenshot(os.path.join(SHOTS, name + '.png'))

  # === 1. Which window shows what ===

  def test_a_phone_does_nothing_for_the_others(self):
    """Three widgets are on: words, words from another widget's state, and a figure. The phone draws, asks and times only what is wanted there."""
    handle, conv = self.senders[0]
    agent = self.home.agents[handle]
    make = lambda title, **more: agent.call('POST', f'/api/v1/conversations/{conv}/widgets', dict({'html': f'<!doctype html><p>{title}</p>', 'mode': 'static', 'title': title, 'summary': title, 'height_hint': 200}, **more))['message']['id']
    source = make('Numbers', mode='live', public={'n': 'Seven'})
    live = make('Live')
    text, fig = self._widget('Words', mode='static'), self._widget('Figure', mode='static')
    self.on(text, words(), False), self.on(live, t461.words([{'widget': source, 'field': 'n', 'fallback': 'nothing'}]), False), self.on(fig, figure(), False)
    desk, tablet, phone = self.page('desk'), self.page('tablet', 'dark'), self.page('phone', calm=False)
    for c in (desk, tablet):
      c.wait_for("[...document.querySelectorAll('#atrium-line > *')].length === 2 && document.getElementById('atrium-line').textContent.includes('Seven')", timeout=10)
      c.wait_for(f"{ASKED}('/runway?v=').length === 1", timeout=5)
      self.assertEqual(self.asked(c, '/widget/public'), [f'GET /api/v1/messages/{source}/widget/public?by={live}'])
      self.assertEqual(self.look(c)['hits'], [])
    time.sleep(.6)
    nothing = "[!!document.getElementById('atrium-line'), !!document.getElementById('atrium-runway'), __ticks.line, __ticks.figure, %s('/widget/public').length, %s('/runway').length]" % (ASKED, ASKED)
    self.assertEqual(phone.eval(nothing), [False, False, 0, 0, 0, 0])
    # The words are wanted now. The others still cost nothing, also when what they show changes.
    self.mobile(text, True)
    self.drawn(phone)
    agent.call('PATCH', f'/api/v1/messages/{source}/widget', {'expected_rev': 1, 'public': {'n': 'Eight'}})
    desk.wait_for("document.getElementById('atrium-line').textContent.includes('Eight')", timeout=8)
    time.sleep(.3)
    self.assertEqual(phone.eval(nothing)[3:], [0, 0, 0])
    self.assertGreater(phone.eval('__ticks.line'), 0)
    self.assertEqual(self.look(phone)['hits'], [])
    # Each in its turn, and each fetched once.
    self.mobile(text, False), self.mobile(live, True)
    self.wait_words(phone, 'Eight')
    self.assertEqual((len(self.asked(phone, '/widget/public')), self.asked(phone, '/runway')), (1, []))
    self.mobile(live, False), self.mobile(fig, True)
    self.figure_there(phone)
    self.assertEqual((len(self.asked(phone, '/widget/public')), len(self.asked(phone, '/runway?v='))), (1, 1))
    self.mobile(fig, False)
    phone.wait_for("!document.getElementById('atrium-line') && !document.getElementById('atrium-runway')", timeout=8)
    drawn = phone.eval('__ticks.figure')
    # Held upright a tablet is a narrow window too, and held sideways it shows all of them again.
    self.mobile(text, True)
    self.resize(tablet, 768, 1024)
    tablet.wait_for("document.querySelectorAll('#atrium-line > *').length === 1 && !document.getElementById('atrium-line').textContent.includes('Eight')", timeout=8)
    self.assertIsNone(tablet.eval("document.getElementById('atrium-runway')"))
    self.resize(tablet, 1024, 768)
    self.drawn(tablet, 2), self.drawn(phone)
    self.assertEqual(phone.eval('__ticks.figure'), drawn)
    for c in (desk, tablet, phone):
      self._clean(c)

  # === 2. Room ===

  def test_nothing_wraps_moves_or_overlaps(self):
    """With a finger from 320 to 1180 px. Words get shorter and leave before anything gives way to them. Under 640 px not one part of the header moves.
    From there on only Search gives way, which fills the row or becomes an icon, and the apps beside it follow."""
    widths = (320, 344, 360, 390, 430, 480, 639, 640, 700, 768, 834, 959, 960, 1023, 1024, 1180)
    text, fig = self._widget('Words', mode='static'), self._widget('Figure', mode='static')
    c = self.page('phone')
    forms, states = set(), set()
    for apps in (0, 5):
      if apps:
        self.pin(apps)                                                                       # five messages: loaded after them, the number on the Chats tab stays the same
        c.navigate(self.home.base + '/')
        self.loaded(c)
        c.wait_for("!!document.querySelector('#atrium-bar .atrium-cell')", timeout=8)
      was = {}
      for w in widths:
        self.resize(c, w)
        was[w] = self.look(c)
      for docs in ({text: words()}, {fig: figure()}, {text: words(), fig: figure()}):
        self.resize(c, 2560)                                                                 # room for all of it, so it is drawn once
        for mid, doc in docs.items():
          self.on(mid, doc, True)
        self.drawn(c, int(text in docs))
        if fig in docs:
          self.figure_there(c)
        for w in widths:
          self.resize(c, w)
          got, note = self.look(c), (apps, w, list(docs) == [fig])
          self.assertEqual((got['hits'], got['out'], got['height'], got['wide']), ([], [], was[w]['height'], was[w]['wide']), note)
          moved = {a[0] for a, b in zip(was[w]['parts'], got['parts']) if a != b}
          self.assertEqual(len(was[w]['parts']), len(got['parts']), note)
          self.assertLessEqual(moved, {'qs-open', 'atrium-bar', 'atrium-cell'} if w >= 640 else set(), note)
          forms |= {t for t in got['words']}
          if got['strip']:
            state, room = got['strip']
            self.assertEqual(state, 'roam' if room >= 120 else 'still', (note, room))
            self.assertGreaterEqual(room, 60, note)
            states.add(state)
        for mid in docs:
          self.owner.call('DELETE', f'/api/v1/atrium/bar/{mid}')
        c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    self.assertEqual((forms, states), ({'Release 12 is on its way to the stores', 'Release 12', 'R 12'}, {'roam', 'still'}))
    self._clean(c)

  def test_enlarged_text_and_a_mouse_in_a_small_window(self):
    """Text at 200 % leaves less room, not another row. A narrow window with a mouse has the card as a popover."""
    text = self._widget('Words', mode='static')
    c = self.page('phone')
    c.eval("document.documentElement.style.fontSize = '200%', true")
    was = {}
    for w in (390, 640, 768, 959):
      self.resize(c, w)
      was[w] = self.look(c)
    self.on(text, words(rows=[{'text': 'Print shop'}]), True)
    c.wait_for("!!document.getElementById('atrium-line')", timeout=8)
    for w in was:
      self.resize(c, w)
      got = self.look(c)
      self.assertEqual((got['hits'], got['out'], got['height'], got['wide']), ([], [], was[w]['height'], was[w]['wide']), w)
    d = self.page('desk', 'dark')
    self.resize(d, 900, 800, False)
    self.drawn(d)
    self.assertEqual(self.look(d)['hits'], [])
    self.tap_line(d, text)
    got = self.opened(d)
    self.assertEqual((got['sheet'], got['dark'], got['on']), (False, False, 'true'))
    for page in (c, d):
      self._clean(page)

  # === 3. The switch in the card ===

  def test_every_window_follows_the_switch(self):
    text = self._widget('Words', mode='static')
    self.turn_on(text, words(rows=[{'text': 'Print shop'}]))
    desk, phone = self.page('desk'), self.page('phone')
    checked = "document.querySelector('.atrium-line-mobile').getAttribute('aria-checked')"
    self.drawn(desk)
    # By mouse: it turns at once, the card stays open, and the phone shows the line without a reload.
    self.tap_line(desk, text)
    self.assertEqual({k: self.opened(desk)[k] for k in ('sheet', 'dark', 'on')}, {'sheet': False, 'dark': False, 'on': 'false'})
    desk.eval("window.__stop = /PATCH/, true")
    self.mouse(desk, 'mouseMoved', self.at(desk, '.atrium-line-mobile'))
    for kind in ('mousePressed', 'mouseReleased'):
      self.mouse(desk, kind, self.at(desk, '.atrium-line-mobile'))
    desk.wait_for(f"{checked} === 'true' && !!window.__go", timeout=5)
    self.assertFalse(self.bar()[0]['mobile'])                                                # not there yet, and already shown
    # Pressed three more times while the first is on its way: the last press counts, and one more request is enough for all of them.
    for want in ('false', 'true', 'false'):
      desk.eval("document.querySelector('.atrium-line-mobile').click(), true")
      self.assertEqual(desk.eval(checked), want)
    desk.eval('window.__stop = null, __go(), true')
    self.kept_mobile(text, False)
    desk.wait_for(f"{ASKED}('PATCH').length === 2", timeout=5)
    self.assertEqual([json.loads(b)['mobile'] for n, b in desk.eval('__net') if n.startswith('PATCH')], [True, False])
    # By keys: Tab stays where it is, arrows move, Enter presses.
    desk.eval("document.querySelector('.atrium-line-open').focus(), true")
    self.key(desk, 'Tab')
    self.assertEqual(desk.eval('document.activeElement.className'), 'atrium-line-open')
    self.key(desk, 'ArrowDown')
    self.assertEqual(desk.eval("[document.activeElement.getAttribute('role'), document.activeElement.textContent]"), ['switch', 'Show on mobile'])
    self.key(desk, 'Enter')
    self.kept_mobile(text, True)
    self.drawn(phone)
    self.assertTrue(desk.eval(f"!!document.getElementById('atrium-line-card') && {checked} === 'true'"))
    # The other way round, from the phone: the line leaves it together with its sheet, and the open card at the desk says so.
    self.finger(phone, '.atrium-line-item')
    self.assertEqual(self.opened(phone)['on'], 'true')
    self.finger(phone, '.atrium-line-mobile')
    self.shut_now(phone)
    phone.wait_for("!document.getElementById('atrium-line')", timeout=5)
    phone.wait_for("document.querySelector('.toast')?.textContent.includes('It no longer shows on mobile. The widget\\u2019s own menu brings it back.')", timeout=5)
    desk.wait_for(f"{checked} === 'false'", timeout=8)
    # It cannot be saved: the switch goes back, and the board says why.
    desk.eval("(() => { const real = window.fetch; window.fetch = (path, o = {}) => (o.method === 'PATCH' ? Promise.reject(new TypeError('offline')) : real(path, o)); return true; })()")
    desk.eval("document.querySelector('.atrium-line-mobile').click(), true")
    desk.wait_for(f"{checked} === 'false' && !!document.querySelector('.toast')", timeout=5)
    self.assertFalse(self.bar()[0]['mobile'])
    for page in (desk, phone):
      self._clean(page)

  def test_the_newest_state_counts_whatever_arrives_last(self):
    """The bar changes again before a window has heard back: neither its own answer nor an older one may hide or undo what is newer."""
    text = self._widget('Words', mode='static')
    self.turn_on(text, words('One', 'One', 'One'))
    # Answers can be kept back after the server has given them. heard: how often the board has been told that something changed.
    c = self.page('phone', before="""(() => { const real = window.fetch; window.__heard = window.__held = 0; window.fetch = async function (path, o = {}) { const name = `${o.method || 'GET'} ${path}`, res = await real.apply(window, arguments);
      if (window.__keep?.test(name)) { __held += 1; await new Promise((go) => { window.__let = go; }); __held -= 1; } return res; }; })();""")
    c.wait_for('!!atriumUI', timeout=8)
    c.eval("(() => { const on = atriumUI.on; atriumUI.on = (kind, ...more) => { const out = on(kind, ...more); if (kind === 'atrium') __heard += 1; return out; }; return true; })()")
    press = lambda on: c.eval(f"atriumUI.on('act', 'mobile', {{ mid: {text}, on: {J(on)} }}), true")
    # Its own answer is older than what another window has said since. News is not asked for meanwhile, so it has to be afterwards.
    c.eval('window.__keep = /PATCH/, true')
    press(True)
    c.wait_for('__held === 1 && __heard >= 1', timeout=8)
    self.owner.call('PUT', f'/api/v1/atrium/bar/{text}', {'doc': words('Two', 'Two', 'Two')})
    c.wait_for('__heard >= 2', timeout=8)
    c.eval('window.__keep = null, __let(), true')
    self.wait_words(c, 'Two')
    # An older answer to a question comes after its own: the line stays away.
    c.eval(r'window.__keep = /GET .*\/atrium$/, true')
    self.owner.call('PUT', f'/api/v1/atrium/bar/{text}', {'doc': words('Three', 'Three', 'Three')})
    c.wait_for('__held === 1', timeout=8)
    press(False)
    c.wait_for("!document.getElementById('atrium-line')", timeout=8)
    c.eval('window.__keep = null, __let(), new Promise((done) => setTimeout(() => done(true), 300))')
    self.assertEqual(c.eval(f"[__held, !!document.getElementById('atrium-line'), atriumUI.on('pin', {{ mobile: {text} }})]"), [0, False, False])
    self._clean(c)

  # === 4. The sheet ===

  def test_the_card_is_a_sheet_on_a_phone(self):
    """For words and for a figure, in both themes: from edge to edge, dark behind it, everything 44 px for a finger, and a tap on the dark goes no further."""
    text, fig = self._widget('Words', mode='static'), self._widget('Figure', mode='static')
    self.on(text, words(rows=[{'lead': '9:30', 'text': 'Print shop', 'end': 'Bangsar', 'open': {'message': text}}, {'text': 'Post office'}]), True)
    self.on(fig, figure(label='Cube'), False)
    for theme in ('light', 'dark'):
      c = self.page('phone', theme)
      for mid, item, first in ((text, '.atrium-line-item', 'Print shop'), (fig, '.atrium-figure', 'Cube')):
        self.mobile(text, mid == text), self.mobile(fig, mid == fig)
        c.wait_for(f"!!document.querySelector('{item}') && !document.querySelector('{'.atrium-figure' if mid == text else '.atrium-line-item'}')", timeout=8)
        self.look(c)
        self.assertGreaterEqual(min(c.eval(f"{WIDE}('{item}')")), 43, item)
        self.finger(c, item)
        got = self.opened(c)
        self.assertEqual(got, {'sheet': True, 'at': [0, 390, 0], 'dark': True, 'still': True, 'sideways': 0, 'on': 'true', 'at_top': True}, (theme, item))
        self.assertIn(first, c.eval("document.getElementById('atrium-line-card').textContent"))
        self.assertEqual(c.eval(REACH), [], (theme, item))
        self.shot(c, f'sheet-{theme}-{item[8:]}')
        for what, ink, under, least in c.eval("""(() => { const css = (n) => getComputedStyle(n), card = document.getElementById('atrium-line-card'), ground = css(card).backgroundColor;
            return [['title', 'h3', 7], ['switch', '.atrium-line-mobile', 7], ['remove', '.atrium-line-off', 4.5], ['close', '.atrium-line-shut', 4.5]].map(([n, s, least]) => [n, css(card.querySelector(s)).color, ground, least]); })()"""):
          self.assertGreaterEqual(contrast(ink, under), least, (theme, what, ink, under))
        # Closed by its button, by the dark part of the screen (a chat row is below it, and stays closed) and by Escape.
        self.finger(c, '.atrium-line-shut')
        self.shut_now(c)
        self.finger(c, item)
        self.opened(c)
        at = c.eval("(() => { const r = document.querySelector('#pane-chats .conv-row, .conv-row').getBoundingClientRect(); return [r.left + 60, r.top + r.height / 2]; })()")
        self.assertTrue(c.eval(f"document.elementFromPoint({at[0]}, {at[1]}).classList.contains('atrium-scrim')"))
        c.tap(*at)
        self.shut_now(c)
        time.sleep(.3)
        self.assertGreater(c.eval("document.querySelector('.topbar').offsetWidth"), 0)       # no chat has opened
        self.finger(c, item)
        self.opened(c)
        self.key(c, 'Escape')
        self.shut_now(c)
      self._clean(c)

  def test_a_tablet_and_a_phone_held_sideways(self):
    """At 1024 px with a finger the card is a popover with the same room for it. A phone held sideways has the sheet, no wider than is good to read."""
    text = self._widget('Words', mode='static')
    self.on(text, words(rows=[{'text': 'Print shop', 'open': {'message': text}}]), True)
    c = self.page('tablet')
    self.drawn(c)
    self.finger(c, '.atrium-line-item')
    got = self.opened(c)
    self.assertEqual((got['sheet'], got['dark'], got['sideways']), (False, False, 0))
    self.assertFalse(c.eval("!!document.querySelector('.atrium-line-shut')?.getClientRects().length"))
    self.assertEqual(c.eval(REACH), [])
    self.shot(c, 'tablet')
    self.resize(c, 844, 390)                                                                 # the open card becomes the sheet, and all of it can be reached
    c.wait_for("document.getElementById('atrium-line-card')?.classList.contains('is-sheet')", timeout=5)
    got = c.eval(SHEET)
    self.assertEqual((got['at'], got['sideways']), ([0, 844, 0], 0))
    inner = c.eval("[...document.querySelectorAll('#atrium-line-card > *')].map((n) => Math.round(n.getBoundingClientRect().width))")
    self.assertLessEqual(max(inner), 560)
    self.assertGreaterEqual(c.eval("document.getElementById('atrium-line-card').getBoundingClientRect().top"), 0)
    self.shot(c, 'sideways')
    self._clean(c)

  def test_open_figure_card_follows_resize(self):
    """Height alone can change a popover into a sheet. Back at desktop width it belongs under the newly placed figure."""
    self.on(self._widget('Figure', mode='static'), figure(label='Cube'), True)
    c = self.page('tablet')
    self.figure_there(c)
    self.look(c)
    self.finger(c, '.atrium-figure')
    self.opened(c)
    for width, height, sheet, lock in ((1024, 500, True, False), (1024, 501, False, False),
                                       (1024, 768, False, False), (390, 844, True, True), (1280, 800, False, False)):
      with self.subTest(width=width, height=height):
        self.resize(c, width, height)
        self.look(c)
        got = self.opened(c)
        self.assertEqual((got['sheet'], got['dark'], got['still']), (sheet, sheet, lock))
    offset = c.eval("""(() => { const center = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return r.left + r.width / 2; };
      return center('#atrium-line-card') - center('.atrium-figure'); })()""")
    self.assertAlmostEqual(offset, 0, delta=1)
    self._clean(c)

  def test_a_chat_covers_the_header(self):
    """On a phone a chat takes the whole screen. The line, its clock, the figure and the news of other widgets rest until the header is back, and then all is right at once."""
    handle, conv = self.senders[0]
    agent = self.home.agents[handle]
    make = lambda title, **more: agent.call('POST', f'/api/v1/conversations/{conv}/widgets', dict({'html': f'<!doctype html><p>{title}</p>', 'mode': 'static', 'title': title, 'summary': title, 'height_hint': 200}, **more))['message']['id']
    source, live = make('Numbers', mode='live', public={'n': '7'}), make('Live')
    self.on(live, t461.words([{'widget': source, 'field': 'n', 'fallback': 'nothing'}]), True)
    fig = self._widget('Figure', mode='static')
    self.on(fig, figure(), True)
    c = self.page('phone', calm=False)
    self.wait_words(c, '7')
    self.figure_there(c)
    was = self.look(c)
    covered = "!document.querySelector('.topbar').offsetWidth"
    self._open_conv(c, conv)
    c.wait_for(covered, timeout=5)
    time.sleep(.3)
    c.eval('__ticks.line = __ticks.figure = __net.length = 0, true')
    agent.call('PATCH', f'/api/v1/messages/{source}/widget', {'expected_rev': 1, 'public': {'n': '8'}})
    time.sleep(1.2)
    nothing = f"[__ticks.line, __ticks.figure, {ASKED}('/widget/public').length, {ASKED}('/runway').length]"
    self.assertEqual(c.eval(nothing), [0, 0, 0, 0])
    self.finger(c, '#conv-back')
    c.wait_for("document.querySelector('.topbar').offsetWidth > 0", timeout=5)
    self.wait_words(c, '8')
    got = self.look(c)
    self.assertEqual((got['parts'][0], got['height'], got['hits'], got['strip']), (was['parts'][0], was['height'], [], was['strip']))
    self.assertEqual(len(self.asked(c, '/widget/public')), 1)
    # The same when the page is loaded again in the chat.
    self._open_conv(c, conv)
    c.wait_for(covered, timeout=5)
    c.eval('window.__before = true')
    c.send('Page.reload')
    c.wait_for('!window.__before', timeout=10)
    self.loaded(c)
    time.sleep(.8)
    self.assertEqual((c.eval(covered), c.eval(nothing)), (True, [0, 0, 0, 0]))
    self.finger(c, '#conv-back')
    self.wait_words(c, '8')
    self.figure_there(c)
    self.assertEqual(self.look(c)['hits'], [])
    self._clean(c)

  # === 5. A finger on the figure ===

  def test_a_finger_is_no_pointer_that_stays(self):
    fig = self._widget('Figure', mode='static')
    self.on(fig, figure(), True)
    spy = "(() => { window.__heard = []; for (const k of ['point', 'touch']) { const real = __fig[k]; __fig[k] = (px) => { if (px !== null) __heard.push(k); return real(px); }; } return true; })()"
    for kind in ('phone', 'tablet'):
      c = self.page(kind, calm=False, before='window.__pace = { first: [600000, 600001] };' + t514.FAST + ';')
      c.wait_for("!!window.__fig && !!document.querySelector('.atrium-figure path[d]')", timeout=8)
      self.figure_is(c, 'rest')
      c.eval(spy)
      drawn = "document.querySelector('.atrium-figure').innerHTML.replace(/<svg[^>]*>/, '')"
      still = c.eval(drawn)
      self.finger(c, '.atrium-figure')
      self.opened(c)
      self.assertEqual(c.eval('__heard'), ['touch'], kind)
      c.wait_for(f'{drawn} !== {J(still)}', timeout=3)                                       # it looks up
      c.wait_for(f'{drawn} === {J(still)}', timeout=6)                                       # and that was all
      self.finger(c, '.atrium-figure') if kind == 'tablet' else self.finger(c, '.atrium-line-shut')
      self.shut_now(c)
      # Closing it is no touch, and a finger that slides past it is no mouse.
      c.eval("(() => { window.__slid = 0; addEventListener('pointermove', (e) => { __slid += Number(e.pointerType === 'touch'); }, true); return true; })()")
      x, y = self.at(c, '.atrium-figure')
      for what, dx in (('touchStart', 36), ('touchMove', 24), ('touchMove', 12), ('touchMove', 0), ('touchMove', -12), ('touchEnd', None)):
        c.send('Input.dispatchTouchEvent', {'type': what, 'touchPoints': [] if dx is None else [{'x': x + dx, 'y': y}]})
      self.assertGreater(c.eval('__slid'), 0)
      self.assertEqual(c.eval('__heard'), ['touch'], kind)
      if kind == 'tablet':                                                                   # one with a mouse as well
        x, y = self.at(c, '.atrium-figure')
        self.mouse(c, 'mouseMoved', [x + 6, y])
        c.wait_for("__heard.includes('point')", timeout=3)
      self._clean(c)


# === 6. The widget's own menu, on a phone and at the desk ===

@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task526MenuE2E(t461._Line, unittest.TestCase):
  page, open_conv, card, ready, show, frame, until, widget, seed_opfs_stubs = (getattr(t437.Task437BridgeE2E, n) for n in ('page', 'open_conv', 'card', 'ready', 'show', 'frame', 'until', 'widget', 'seed_opfs_stubs'))
  click = board_click = t437.Task437BridgeE2E.board_click
  setUp, menu = t461.Task461E2E.setUp, t461.Task461E2E.menu

  ENTRY = """(() => { const b = document.querySelector('[data-lw-act=line-mobile]'); return b && [b.textContent.trim(), b.getAttribute('role'), b.getAttribute('aria-checked'), b.nextElementSibling.dataset.lwAct, b.offsetHeight >= 44]; })()"""

  def press(self, c, act):
    self.click(c, f'[data-lw-act={act}]')
    c.wait_for("!document.querySelector('.lw-menu')", timeout=5)

  def full(self, c, mid):
    """The widget's full view on a phone."""
    self.open_conv(c)
    c.wait_for(f"!!document.querySelector({J(self.card(mid))})", timeout=10)
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    self.click(c, self.card(mid) + ' .lw-showall')
    c.wait_for(f"document.querySelector({J(self.card(mid))})?.classList.contains('is-expanded')", timeout=8)
    self.ready(c, mid)
    time.sleep(.4)

  def mobile(self):
    return {i['message_id']: i['mobile'] for i in self.bar()}

  def test_from_a_phone(self):
    """Turned on there, it is wanted there. The switch beside "Remove" takes it away again and brings it back, and the widget hears of it."""
    html = t514.Task514FigureE2E.HTML % ('Figure', J(t514.line(frames=[{'text': 'Hi'}])))
    mid = self.widget(html, 'Figure')
    c = self.page(width=390, height=844)
    self.full(c, mid)
    c.eval(t461.SPY)
    self.assertEqual((self.menu(c, mid), c.eval(self.ENTRY)), ('Show in header bar', None))
    self.press(c, 'line')
    c.wait_for("document.querySelector('.toast')?.textContent.includes('It is on. The header shows it when you leave this chat.')", timeout=5)
    self.assertEqual(self.mobile(), {mid: True})
    self.assertEqual([(r[0], r[1].get('mobile')) for r in c.eval('__bar')], [('POST', True)])
    last = lambda: self.frame(c, 'Figure', 'told.at(-1)')
    self.assertEqual({k: last()[k] for k in ('on', 'mobile', 'state', 'taken')}, {'on': True, 'mobile': True, 'state': 'hidden', 'taken': False})
    self.assertEqual((self.menu(c, mid), c.eval(self.ENTRY)), ('Remove from header bar', ['Show on mobile', 'menuitemcheckbox', 'true', 'line', True]))
    self.press(c, 'line-mobile')
    c.wait_for("[...document.querySelectorAll('.toast')].some((t) => /^It no longer shows on mobile\\.\\W*$/.test(t.textContent))", timeout=5)
    self.assertEqual((self.mobile(), last()['mobile'], last()['on']), ({mid: False}, False, True))
    self.menu(c, mid)
    self.assertEqual(c.eval(self.ENTRY)[2], 'false')
    self.press(c, 'line-mobile')
    self.until(c, 'Figure', 'told.at(-1).mobile', True)
    self.assertEqual([r[0] for r in c.eval('__bar')], ['POST', 'PATCH', 'PATCH'])
    self.click(c, self.card(mid) + ' [aria-label^="Close"]')
    c.wait_for(f"!document.querySelector({J(self.card(mid))}).classList.contains('is-expanded')", timeout=8)
    self.click(c, '#conv-back')
    c.wait_for("document.querySelector('.topbar').offsetWidth > 0 && document.querySelectorAll('#atrium-line > *').length === 1", timeout=8)
    self.assertEqual(c.console_problems(), [])

  def test_from_the_desk(self):
    """There it starts without the phone. A widget sends the same line as before and cannot turn the switch."""
    mid = self.widget(t461.HTML % ('List', J(t461.words('One'))), 'List')
    c = self.page()
    self.show(c, mid)
    c.eval(t461.SPY)
    self.assertEqual(self.menu(c, mid), 'Show in header bar')
    self.press(c, 'line')
    self.seen(c, ['(icon) One'])
    self.assertEqual((self.mobile(), 'mobile' in c.eval('__bar')[0][1]), ({mid: False}, False))
    self.menu(c, mid)
    self.assertEqual(c.eval(self.ENTRY)[:4], ['Show on mobile', 'menuitemcheckbox', 'false', 'line'])
    for _ in range(20):                                                                      # the arrow keys reach it, and Enter turns it
      if c.eval('document.activeElement.dataset.lwAct') == 'line-mobile':
        break
      self.key(c, 'ArrowDown')
    self.assertEqual(c.eval('document.activeElement.dataset.lwAct'), 'line-mobile')
    self.key(c, 'Enter')
    c.wait_for("!document.querySelector('.lw-menu')", timeout=5)
    c.wait_for("document.querySelector('.toast')?.textContent.includes('It shows on mobile as well.')", timeout=5)
    self.assertEqual(self.mobile(), {mid: True})
    self.assertEqual(self.island(c, 'List', "set({ v: 1, mobile: false, frames: [{ text: 'Two' }] })"), 'bad_line')
    self.assertEqual(self.island(c, 'List', f"set({J(t461.words('Two'))})"), {'on': True})
    self.saved(mid, 'Two')
    self.assertEqual((self.mobile(), sorted(self.frame(c, 'List', 'Object.keys(LyraWidget.island)'))), ({mid: True}, ['clear', 'onRunway', 'set']))
    # Another device has taken it away: a press here finds nothing to turn, and does not bring it back.
    self.menu(c, mid)
    with self.home.app.db.tx() as tx:
      tx.execute('DELETE FROM atrium_bar')
    self.press(c, 'line-mobile')
    c.wait_for("[...document.querySelectorAll('.toast')].some((t) => t.textContent.includes('This widget is no longer in the header bar.'))", timeout=5)
    self.assertEqual(self.bar(), [])


if __name__ == '__main__':
  unittest.main()
