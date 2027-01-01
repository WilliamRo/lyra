"""Task #561, Stage 3: what an agent learns of a page, what it opens in a widget and draws, and what the Owner circles for it."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import struct
import time

import unittest

import test_task351_e2e as frames
import test_task561_e2e as e2e
import test_task561_page_e2e as page

DECK = (Path(__file__).parent / 'js' / 'deck.html').read_text(encoding='utf-8')
LONG = 'The leaves by the ditch grew the most of all, about nine millimetres since Monday, and those on the hill only two.'
MARKS = """[...document.querySelectorAll('#screen-chalk [data-mark]')].map(e => { const r = (e.querySelector('canvas') || e).getBoundingClientRect();
  return { id: e.dataset.mark, by: e.dataset.by, note: e.matches('.sc-note'), gone: e.hidden, moving: e.matches('.is-moving'), at: [r.left, r.top, r.right, r.bottom] }; })"""
# How far an arrow ("m2") ends from its card, and which share of its ink lies under the card.
LEADS = """(() => { const a = q('#screen-chalk [data-mark="m2"] canvas'), card = q('#screen-chalk .sc-note').getBoundingClientRect(), r = a.getBoundingClientRect(), s = a.width / r.width;
  const { data } = a.getContext('2d').getImageData(0, 0, a.width, a.height);
  let all = 0, under = 0, near = Infinity;
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] < 120) continue;
    const x = r.left + i / 4 % a.width / s, y = r.top + Math.floor(i / 4 / a.width) / s, d = Math.hypot(Math.max(card.left - x, 0, x - card.right), Math.max(card.top - y, 0, y - card.bottom));
    all++; under += !d; near = Math.min(near, d); }
  return [near, under / all]; })()"""
# Two pictures of the page can be compared in the page itself: no picture library is needed for that.
LOOK = """window.shots = {}; window.photo = async (name, b64) => {
    const bits = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), x => x.charCodeAt(0))], { type: 'image/png' }));
    const c = new OffscreenCanvas(bits.width, bits.height).getContext('2d', { willReadFrequently: true });
    c.drawImage(bits, 0, 0);
    shots[name] = c;
    return [bits.width, bits.height]; };
  window.ink = (a, b, { left, top, right, bottom }) => {
    const x = Math.max(0, Math.ceil(left)), y = Math.max(0, Math.ceil(top)), w = Math.min(innerWidth, Math.floor(right)) - x, h = Math.min(innerHeight, Math.floor(bottom)) - y;
    const [A, B] = [a, b].map(name => shots[name].getImageData(x, y, w, h).data);
    let n = 0;
    for (let i = 0; i < A.length; i += 4) n += Math.abs(A[i] - B[i]) + Math.abs(A[i + 1] - B[i + 1]) + Math.abs(A[i + 2] - B[i + 2]) > 20;
    return n; };
  window.frame = () => new Promise(requestAnimationFrame);
  window.css = text => { const own = new CSSStyleSheet(); own.replaceSync(text); document.adoptedStyleSheets.push(own);     // the page takes no <style>
    return () => { document.adoptedStyleSheets = document.adoptedStyleSheets.filter(x => x !== own); }; };
  window.place = (s, n = 0) => document.querySelectorAll(s)[n].getBoundingClientRect().toJSON(); true"""


class Stage3(page.LivePage):
  """The helpers. The tests of the class it comes from run in their own file."""

  def page(self, mobile=False, theme='light'):
    c = super().page(mobile, theme)
    c.eval(LOOK)
    return c

  def shoot(self, c, name):
    c.eval(f"photo({json.dumps(name)}, '{c.send('Page.captureScreenshot')['data']}')")

  def ink(self, c, *places):
    """How many pixels of the chalk layer show in each of these places."""
    c.eval('document.activeElement?.blur(); frame().then(frame)')
    self.shoot(c, 'with')
    fade = 'document.querySelectorAll("#screen-chalk > *").forEach(e => { e.style.opacity = "%s"; }); frame().then(frame)'
    c.eval(fade % 0)                                                          # the layer itself stays: without it the browser smooths other edges anew
    self.shoot(c, 'without')
    c.eval(fade % '')
    return [c.eval(f'ink("with", "without", {p})') for p in places]

  def in_frame(self, c, title, expr):
    return frames.Task351E2E.frame_eval(self, c, title, expr)

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def opened(self, c, mid):
    """The widget in full view, by the agent, and what the server is told about it."""
    told = self.run_(c, ['show', dict(kind='widget', message_id=mid)], ['look'])
    self.assertEqual(told['status'], 'ok', told)
    return told['pages'][-1]

  def nav(self, here, verb, view=None):
    frame = {k: here['frame'][k] for k in ('conv_id', 'msg_id', 'bundle_sha256', 'frame_gen')}
    return ['widget_nav', {'widget': {**frame, 'verb': verb, **({'view_id': view} if view else {})}}]

  def draw(self, mark_id, kind, **fields):
    return ['draw', dict(mark=dict(kind=kind, **{k: v for k, v in fields.items() if v}), mark_id=mark_id, agent_id=self.author.pid)]


for _class, _from in ((Stage3, page.LivePage),):
  for _name in dir(_from):
    if _name.startswith('test_'):
      setattr(_class, _name, None)


class Hand:
  def start(self, c):
    """Draw in the capsule, or in its card where the capsule has no room for it."""
    if c.eval('!q("#screen-capsule .sc-pen").offsetWidth'):
      self.press(c, '#screen-capsule .sc-who')
      self.wait(c, '!!q("#screen-details .sc-pen")')
      time.sleep(.3)
      self.press(c, '#screen-details .sc-pen')
    else:
      self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, 'q("#screen-chalk")?.classList.contains("is-pen")')

  def stroke(self, c, points, finger=False, lift=True):
    if finger:
      for i, (x, y) in enumerate(points):
        c.send('Input.dispatchTouchEvent', dict(type='touchMove' if i else 'touchStart', touchPoints=[dict(x=x, y=y)]))
      if lift:
        c.send('Input.dispatchTouchEvent', dict(type='touchEnd', touchPoints=[]))
      return
    for i, (x, y) in enumerate(points):
      c.send('Input.dispatchMouseEvent', dict(type='mouseMoved' if i else 'mousePressed', x=x, y=y, button='left', buttons=1, clickCount=int(not i)))
    if lift:
      c.send('Input.dispatchMouseEvent', dict(type='mouseReleased', x=x, y=y, button='left', buttons=0, clickCount=1))

  def loop(self, place, more=6):
    l, t, r, b = place['left'] - more, place['top'] - more, place['right'] + more, place['bottom'] + more
    return [((l + r) / 2 + (r - l) / 2 * math.cos(a), (t + b) / 2 + (b - t) / 2 * math.sin(a)) for a in (i / 24 * math.tau - 2 for i in range(26))]

  def words(self, c, mid):
    """Where the text of a message is: a circle of a hand goes around that."""
    return c.eval(f"(() => {{ const r = document.createRange(); r.selectNodeContents(msgNode({mid}).querySelector('.msg-body')); return r.getBoundingClientRect().toJSON(); }})()")

  def chip(self, c, state):
    self.wait(c, f'{CHIP}?.[0] === "{state}"')
    return c.eval(CHIP)[1]


class Scene(Stage3):
  def test_a_page_is_a_short_list_without_words(self):
    """At most 15 things and a kilobyte: ids, places and states. No text, no name, no selector."""
    for i in range(20):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Zebrafish {i} in the lower pond'})
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    chat = self.run_(c, ['look'])['pages'][0]
    self.assertLessEqual(len(chat['elements']), 15)
    self.assertLess(len(json.dumps(chat['elements'])), 1024)
    self.assertNotIn('Zebrafish', json.dumps(chat))
    for x in chat['elements']:
      self.assertLessEqual(set(x), {'id', 'box', 'state'})
      self.assertRegex(x['id'], r'^[cmwtpe]:[1-9]\d*$')
      self.assertTrue(all(0 <= v <= 1 for v in x['box']), x)
    self.assertIn(f'w:{deck}', [x['id'] for x in chat['elements']])
    last = [x for x in chat['elements'] if x['id'][0] == 'm'][0]
    real = c.eval('(r => [r.left / innerWidth, r.top / innerHeight, r.width / innerWidth, r.height / innerHeight])'
                  f"(msgNode({last['id'][2:]}).querySelector('.bubble').getBoundingClientRect())")
    for a, b in zip(last['box'], real):
      self.assertAlmostEqual(a, b, delta=.002)
    # A deck: its slides, their tabs, folds and figures by number, and which of them are open.
    here = self.opened(c, deck)
    self.assertEqual((here['at'], here['message_id']), ('widget', deck))
    self.assertEqual(here['frame']['views'], ['S1', 'S2', 'S3', 'S2T1', 'S2T2', 'fig-1', 'v1'])
    self.assertEqual({x['id']: x.get('state') for x in here['elements']}, {'S1': 'active', f'w:{deck}': None})
    real = self.in_frame(c, 'Leaves', "(r => r.height / innerHeight)(document.querySelector('#cover').getBoundingClientRect())")
    self.assertAlmostEqual(here['elements'][0]['box'][3], real * here['elements'][1]['box'][3], delta=.01)   # its size in the full view, not that of before
    self.assertFalse(here['frame']['local_files'])
    # A frame that has just been given another size can still tell the places of before. Those are not passed on.
    c.eval('''{ const real = widgetsUI.agentViews; let n = 0; widgetsUI.agentViews = (card, ask) => real(card, ask).then(x => ++n > 2 ? x
      : { ...x, fits: false, views: x.views.map(v => ({ ...v, box: [0, 0, 90, 90] })) }); } true''')
    self.assertEqual(self.run_(c, ['look'])['pages'][0]['elements'], here['elements'])
    # One that never says the size it has been given is waited for once, not at every step.
    c.eval('''{ const real = widgetsUI.agentViews; window.asked = 0; widgetsUI.agentViews = (card, ask) => (asked++, real(card, ask)).then(x => ({ ...x, fits: false, size: 'its own' })); } true''')
    self.assertEqual([self.said(c, ['look']), c.eval('asked') > 9, c.eval('asked = 0'), self.said(c, ['look']), c.eval('asked')], ['ok', True, 0, 'ok', 1])
    for word in ('Leaves', 'Plot', 'Table', 'meadow', 'hpt'):
      self.assertNotIn(word, json.dumps(here))
    # The board and a task.
    r = self.run_(c, ['show', dict(kind='project', project_id=self.project['id'])], ['show', dict(kind='task', task_id=self.task)], ['look'])
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual([[x['id'] for x in p['elements']] for p in r['pages'][:2]],
                     [[f't:{self.task}', f"p:{self.project['id']}"], [f't:{self.task}']])
    self.assertNotIn('Review', json.dumps(r['pages']))
    self.calm(c)

  def test_nothing_of_a_private_page_or_a_password(self):
    secret = self.widget('<!doctype html><title>Sign in</title><details open><summary>More</summary>Text</details><input type="password">', 'Sign in')
    c = self.page()
    self.grant(c)
    self.wait(c, f"!!q('{self.card(secret)} iframe')")
    r = self.run_(c, ['show', dict(kind='widget', message_id=secret)], ['look'])
    self.assertEqual([p.get('at') for p in r['pages']], ['private'] * len(r['pages']), r)
    self.assertNotIn('elements', json.dumps(r['pages']))
    self.calm(c)


class Chalk(Stage3):
  def test_one_run_opens_a_deck_and_draws_on_it(self):
    """The first Flagship: one permission, one run, and no press in between."""
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    here = self.opened(c, deck)
    r = self.run_(c, self.nav(here, 'go', 'S2T1'), ['arrange', dict(panel='sidebar', state='closed')],
                  self.draw('m1', 'circle', anchor='fig-1', box=[.53, .13, .27, .3]),
                  self.draw('m2', 'arrow', anchor='fig-1', points=[[.81, .27], [.86, .2], [.9, .3]]),
                  self.draw('m3', 'callout', anchor='fig-1', at=[.9, .3], text='The <b>north</b> meadow has the longer leaves.'),
                  ['look'])
    self.assertEqual(r['status'], 'ok', r)
    shown = {x['id']: x.get('state') for x in r['pages'][0]['elements']}
    self.assertEqual({k: shown.get(k) for k in ('S2', 'S2T1', 'fig-1')}, {'S2': 'active', 'S2T1': 'selected', 'fig-1': 'visible'})
    marks = {m['id']: m for m in c.eval(MARKS)}
    self.assertEqual([(k, m['by'] or 'agent', m['note'], m['gone']) for k, m in marks.items()],
                     [('m1', 'agent', False, False), ('m2', 'agent', False, False), ('m3', 'agent', True, False)])
    # The circle lies where the agent wanted it, in shares of what can be seen of the figure.
    x, y, w, h = next(e['box'] for e in r['pages'][-1]['elements'] if e['id'] == 'fig-1')
    left, top, right, bottom = marks['m1']['at']
    self.assertAlmostEqual((left + right) / 2, 1440 * (x + w * (.53 + .27 / 2)), delta=12)
    self.assertAlmostEqual((top + bottom) / 2, 900 * (y + h * (.13 + .3 / 2)), delta=12)
    # Coral, and with the grain of chalk: gaps all along the line.
    grain = c.eval("""(() => { const cv = q('#screen-chalk [data-mark="m1"] canvas'), { data } = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height);
      let full = 0, half = 0, r = 0, g = 0, b = 0;
      for (let i = 0; i < data.length; i += 4) { if (data[i + 3] > 200) { full++; r += data[i]; g += data[i + 1]; b += data[i + 2]; } else if (data[i + 3] > 60) half++; }
      return { full, half, color: [r, g, b].map(x => Math.round(x / full)) }; })()""")
    self.assertTrue(all(abs(a - b) < 6 for a, b in zip(grain['color'], (0xE0, 0x5A, 0x2B))), grain)
    self.assertGreater(grain['half'], .25 * grain['full'], grain)
    # Its words are words, never markup, and it says whose it is.
    note = c.eval('(n => [n.querySelector("p").textContent, n.querySelectorAll("p *").length, n.querySelector("header b").textContent])(q("#screen-chalk .sc-note"))')
    self.assertEqual(note, ['The <b>north</b> meadow has the longer leaves.', 0, 'Iris'])
    # Each mark has its ×, the arrow goes with its card, and Clear in the capsule takes the rest.
    c.eval('window.since = performance.now(); tap("#screen-chalk .sc-note .sc-x"); window.took = performance.now() - since; true')
    self.assertEqual([m['id'] for m in c.eval(MARKS)], ['m1'])
    self.assertLess(c.eval('took'), 200)
    c.eval('window.since = performance.now(); tap("#screen-capsule .sc-clear"); window.took = performance.now() - since; true')
    self.assertFalse(c.eval('!!q("#screen-chalk")'))
    self.assertLess(c.eval('took'), 200)
    self.calm(c)

  def test_a_note_hides_no_mark(self):
    """It begins where its arrow ends. Without room there, on a phone say, it slides past the marks: each × can be pressed."""
    deck = self.widget(DECK, 'Leaves')
    for mobile in (False, True):
      with self.subTest(mobile=mobile):
        c = self.page(mobile)
        self.grant(c)
        time.sleep(2.7)
        here = self.opened(c, deck)
        r = self.run_(c, self.nav(here, 'go', 'S2T1'), self.draw('m1', 'circle', anchor='fig-1', box=[.53, .13, .27, .3]),
                      self.draw('m2', 'arrow', anchor='fig-1', points=[[.81, .27], [.86, .2], [.9, .3]]))
        own = next(m['at'] for m in c.eval(MARKS) if m['id'] == 'm2')
        self.assertEqual((r['status'], self.said(c, self.draw('m3', 'callout', anchor='fig-1', at=[.9, .3], text='The north meadow has the longer leaves: 71 mm against 42 mm.'))), ('ok', 'ok'), r)
        marks = {m['id']: m['at'] for m in c.eval(MARKS)}
        ring, arrow, note = marks['m1'], marks['m2'], marks['m3']
        self.assertTrue(note[0] >= ring[2] - 1 or note[1] >= ring[3] - 1, marks)
        self.assertTrue(note[0] >= 0 and note[2] <= (390 if mobile else 1440), marks)
        if not mobile:
          self.assertAlmostEqual(note[0], arrow[2], delta=14)
        self.assertEqual(c.eval('getComputedStyle(q("#screen-chalk .sc-group-x")).opacity'), '0')
        cx, cy = (ring[0] + ring[2]) / 2, (ring[1] + ring[3]) / 2
        if mobile:
          c.tap(cx, cy)
        else:
          c.send('Input.dispatchMouseEvent', dict(type='mouseMoved', x=cx, y=cy))
        self.wait(c, 'q("#screen-chalk .sc-group-x")?.classList.contains("is-shown")')
        self.assertEqual(c.eval("""[...document.querySelectorAll('#screen-chalk .sc-x')].filter(e => e.offsetWidth).map(e => { const r = e.getBoundingClientRect();
          return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === e; })"""), [True, True])
        # Its arrow leads to it: the last of the line is at its edge, and next to nothing of it lies under the card.
        near, under = c.eval(LEADS)
        self.assertTrue(near <= 6 and under < .1, (near, under, marks))
        self.assertEqual(arrow != own, mobile, (own, arrow))                  # where the card fits at the tip, the arrow stays as it was drawn
        c.send('Emulation.setDeviceMetricsOverride', dict(width=430 if mobile else 860, height=844 if mobile else 900, deviceScaleFactor=1, mobile=mobile))
        self.wait(c, f'({MARKS}).every(m => !m.gone && !m.moving) && Math.abs(place("#screen-chalk canvas").left - {ring[0]}) > 3')
        c.eval('frame().then(frame)')
        near, under = c.eval(LEADS)
        self.assertTrue(near <= 6 and under < .1, (near, under, c.eval(MARKS)))
        c.send('Emulation.setDeviceMetricsOverride', dict(width=390 if mobile else 1440, height=780 if mobile else 900, deviceScaleFactor=1, mobile=mobile))
        self.wait(c, f'Math.abs(place("#screen-chalk canvas").left - {ring[0]}) < 2')
        # Without its card it is as its agent drew it.
        self.assertEqual(self.said(c, ['clear_mark', dict(mark_id='m3')]), 'ok')
        again = next(m['at'] for m in c.eval(MARKS) if m['id'] == 'm2')
        self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(own, again)), (own, again))
        self.calm(c)

  def test_a_note_is_not_cut_off(self):
    """The newest message lies right above the message box, and there the layer ends. A note on it goes beside it then, on a phone above it."""
    for i in range(9):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}: the leaves by the ditch are longer again.'})
    # Which share of it can be seen, and whether it lies on the words it is about.
    seen = """(() => { const e = q('#screen-chalk .sc-note'), r = e.getBoundingClientRect(), words = msgNode(S.msgs.at(-1).id).querySelector('.msg-body').getBoundingClientRect();
      let n = 0;
      e.style.pointerEvents = 'auto';
      for (let i = .5; i < 20; i++) for (let j = .5; j < 10; j++) n += e.contains(document.elementFromPoint(r.left + r.width * i / 20, r.top + r.height * j / 10));
      e.style.pointerEvents = '';
      return [n / 200, r.left < words.right && r.right > words.left && r.top < words.bottom && r.bottom > words.top]; })()"""
    for mobile in (False, True):
      c = self.page(mobile)
      c.eval('S.view.mobileChatView = "thread"; renderTabs(); true')
      self.grant(c)
      time.sleep(2.7)
      c.eval('$("messages").scrollTop = 1e6; true')
      last = f"m:{c.eval('S.msgs.at(-1).id')}"
      for at, text in (([.1, 1], LONG), ([.9, 1], LONG), ([.5, 1], 'Longer than last week.')):
        for arrow in (False, True):
          with self.subTest(mobile=mobile, at=at, arrow=arrow):
            steps = [self.draw('m2', 'arrow', anchor=last, points=[[at[0], .2], [at[0], .6], at])] if arrow else []
            self.assertEqual(self.run_(c, *steps, self.draw('m3', 'callout', anchor=last, at=at, text=text))['status'], 'ok')
            share, on_words = c.eval(seen)
            self.assertTrue(share > .97 and not on_words, (share, on_words, c.eval(MARKS)))            # its round corners are not part of it
            if arrow:
              near, under = c.eval(LEADS)
              self.assertTrue(near <= 6 and under < .1, (near, under, c.eval(MARKS)))
            self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')
      # Put right on the message box by its agent it goes just above that box and stays by its place.
      self.assertEqual(self.said(c, self.draw('m3', 'callout', at=[.5, .97], text=LONG)), 'ok')
      self.assertGreater(c.eval(seen)[0], .97, c.eval(MARKS))
      (left, _, right, bottom), x, top = c.eval(MARKS)[0]['at'], *c.eval('[innerWidth / 2, place("#composer").top]')
      self.assertTrue(left - 20 <= x <= right + 20 and top - 20 <= bottom <= top, (left, right, bottom, x, top))
      self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')
      # The same on the chat itself, all of which it can only lie on.
      for at, text in (([.5, 1], LONG), ([.9, .95], 'Type here.')):
        self.assertEqual(self.said(c, self.draw('m3', 'callout', anchor=f'c:{self.cid}', at=at, text=text)), 'ok')
        self.assertGreater(c.eval(seen)[0], .97, c.eval(MARKS))
        (left, above, right, bottom), pane = c.eval(MARKS)[0]['at'], c.eval('place("#messages")')
        x, y = pane['left'] + at[0] * pane['width'], pane['top'] + at[1] * pane['height']
        self.assertTrue(left - 20 <= x <= right + 20 and above - 20 <= y <= bottom + 20, (at, x, y, left, above, right, bottom))
        self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')
      # Another form lies in its way above the message box.
      if not mobile:
        c.eval("""(() => { const box = place('#composer'), words = msgNode(S.msgs.at(-1).id).querySelector('.bubble').getBoundingClientRect(), form = document.createElement('form');
          form.style.cssText = `position: fixed; left: ${words.right + 8}px; top: ${box.top - 90}px; width: ${box.right - words.right - 16}px; height: 80px;`;
          document.body.append(form);
          return true; })()""")
        self.assertEqual(self.said(c, self.draw('m3', 'callout', anchor=last, at=[.5, 1], text='Longer than last week.')), 'ok')
        share, on_words = c.eval(seen)
        self.assertTrue(share > .97 and not on_words, (share, on_words, c.eval(MARKS)))
      self.calm(c)

  def test_no_ink_on_what_only_the_owner_decides(self):
    """A mark can be as large as the page: the bar, the capsule, the message box and a decision card keep every pixel."""
    self.api(self.author, 'POST', self.chat + '/messages', {'body': page.CARD})
    for mobile, theme in ((False, 'light'), (True, 'dark')):
      with self.subTest(mobile=mobile):
        c = self.page(mobile, theme)
        self.grant(c)
        self.wait(c, '!!q(".md-q [role=radio]")')
        time.sleep(2.7)
        self.assertEqual(self.run_(c, self.draw('all', 'highlight', box=[0, 0, 1, 1]), self.draw('ring', 'circle', box=[0, 0, 1, 1]),
                                   self.draw('box', 'box', box=[.02, .02, .96, .96]))['status'], 'ok')
        c.eval('toast("Saved for later"); true')
        time.sleep(.4)
        bar = '({ ...place("#main > .topbar"), left: 0, right: innerWidth })'
        places = ['({ left: 0, top: 0, right: innerWidth, bottom: 6 })', 'place("#screen-capsule")', 'place("#composer")', 'place(".md-q")',
                  'place(".toasts > *")'] + ([] if mobile else [bar])
        self.assertEqual(self.ink(c, *places), [0] * len(places))
        self.assertGreater(self.ink(c, 'place("#messages")')[0], 9000)
        # Windows of the board's own that open later get no ink either.
        c.eval(f'msgNode({self.mid}).querySelector(".bubble").dispatchEvent(new MouseEvent("contextmenu", {{ bubbles: true, cancelable: true, clientX: 200, clientY: 400 }})); true')
        if c.eval('!!q(".ctx-menu:not([hidden])")'):
          time.sleep(.3)
          self.assertEqual(self.ink(c, 'place(".ctx-menu:not([hidden])")'), [0])
        c.eval('document.querySelector(".ctx-menu:not([hidden])")?.setAttribute("hidden", ""); true')
        c.eval('''document.body.append(window.pop = h('div', { popover: 'manual', style: 'inset: auto; left: 90px; top: 300px; width: 200px; height: 90px; background: #fff' })); pop.showPopover(); frame().then(frame)''')
        self.assertEqual(self.ink(c, 'pop.getBoundingClientRect()'), [0])
        c.eval('pop.remove(); tap("#screen-capsule .sc-who"); true')
        self.wait(c, 'place("#screen-details").height > 80')
        time.sleep(.3)
        self.assertEqual(self.ink(c, 'place("#screen-details")'), [0])
        self.key(c, 'Escape', 'Escape', 27)
        # What lies behind another window is nobody's to press. The ink on that window has no hole there.
        c.eval('''document.body.append(window.over = h('div', { style: 'position: fixed; inset: 0; z-index: 9999; background: #fff' })); frame().then(frame).then(frame)''')
        self.assertGreater(self.ink(c, 'place("#composer")')[0], 900)
        c.eval('over.remove(); true')
        # Without a place of its own a mark means this page. Another one takes it away.
        time.sleep(2.7)
        self.assertGreater(len(c.eval(MARKS)), 2)
        if not mobile:                                                        # forty at most: the oldest go first
          for n in range(2):
            self.assertEqual(self.run_(c, *[self.draw(f'n{n}-{i}', 'box', box=[.3, .3, .1, .1]) for i in range(20)])['status'], 'ok')
          self.assertEqual([m['id'] for m in c.eval(MARKS)], [f'n{n}-{i}' for n in range(2) for i in range(20)])
        self.assertEqual(self.said(c, ['show', dict(kind='project', project_id=self.project['id'])]), 'ok')
        self.wait(c, f'{MARKS}.length === 0')
        self.assertEqual(self.said(c, self.draw('all', 'highlight', box=[0, 0, 1, 1])), 'ok')
        c.eval('document.querySelectorAll(".toasts > *").forEach(e => e.remove()); toast("Saved for later"); true')     # no message box beneath it here
        time.sleep(.4)
        self.assertEqual(self.ink(c, 'place(".toasts > *")'), [0])
        self.calm(c)

  def test_circle_and_box_stay_intact_above_decision_card(self):
    """Circles and boxes above .md-q clamp cleanly above its cutout with an intact bottom arc and hollow interior."""
    mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Please review this **run** before deciding.\n\n' + page.CARD})['message']['id']
    for mobile, theme in ((True, 'dark'), (False, 'light')):
      with self.subTest(mobile=mobile, theme=theme):
        c = self.page(mobile, theme)
        self.grant(c)
        self.wait(c, '!!q(".md-q [role=radio]")')
        time.sleep(2.7)
        c.eval(f"msgNode({mid}).scrollIntoView({{ block: 'center' }}); frame().then(frame)")
        geo = c.eval(f"""(() => {{
          const b = msgNode({mid}).querySelector('.bubble').getBoundingClientRect(),
                p = msgNode({mid}).querySelector('.msg-body p').getBoundingClientRect(),
                q = msgNode({mid}).querySelector('.md-q').getBoundingClientRect();
          const rel = (l, t, r, bot) => [(l - b.left) / b.width, (t - b.top) / b.height, (r - l) / b.width, (bot - t) / b.height];
          return {{
            zTop: Math.floor(q.top) - 2,
            ring: rel(p.left + 2, p.top - 4, p.left + Math.max(76, p.width * .42), q.top + 24),
            frame: rel(p.left + p.width * .52, p.top - 4, p.right - 2, q.top + 20),
            inside: rel(q.left + 16, q.top + 16, q.right - 16, q.bottom - 16),
          }}; }})()""")
        anchor = f'm:{mid}'
        r = self.run_(c, self.draw('ring', 'circle', anchor=anchor, box=geo['ring']),
                      self.draw('frame', 'box', anchor=anchor, box=geo['frame']),
                      self.draw('inside', 'circle', anchor=anchor, box=geo['inside'], group='inside'))
        self.assertEqual(r['status'], 'ok', r)
        self.assertEqual(self.ink(c, 'place(".md-q")'), [0])
        for name in ('ring', 'frame'):
          info = c.eval(f"""(() => {{
            const cv = q('#screen-chalk [data-mark="{name}"] canvas'), r = cv.getBoundingClientRect(), s = cv.width / r.width;
            const {{ data, width: w, height: h }} = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height);
            let minX = w, minY = h, maxX = -1, maxY = -1, full = 0, half = 0;
            for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {{
              const a = data[(y * w + x) * 4 + 3];
              if (a > 10) {{ if (x < minX) minX = x; if (x > maxX) maxX = x; if (y < minY) minY = y; if (y > maxY) maxY = y; }}
              if (a > 200) full++; else if (a > 60) half++;
            }}
            const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2, bw = maxX - minX, bh = maxY - minY;
            let midTop = 0, midBot = 0, centerInk = 0;
            for (let y = minY; y <= maxY; y++) for (let x = Math.round(cx - bw * .18); x <= Math.round(cx + bw * .18); x++) {{
              const a = data[(y * w + x) * 4 + 3];
              if (a > 200) {{ if (y < cy) midTop++; else midBot++; }}
              if (a > 0 && Math.abs(y - cy) < bh * .16) centerInk++;
            }}
            return {{ maxViewY: r.top + maxY / s, full, half, midTop, midBot, centerInk, hCss: bh / s }}; }})()""")
          self.assertLessEqual(info['maxViewY'], geo['zTop'], (name, info, geo))
          self.assertGreater(info['midTop'], 0, (name, info))
          self.assertGreater(info['midBot'], 0, (name, info))
          self.assertEqual(info['centerInk'], 0, (name, info))
          self.assertGreater(info['half'], .25 * info['full'], (name, info))
        inside = c.eval("""(() => {
          const el = q('#screen-chalk [data-mark="inside"]'), cv = el.querySelector('canvas');
          const { data } = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height);
          let ink = 0;
          for (let i = 3; i < data.length; i += 4) if (data[i] > 0) ink++;
          const gx = q('#screen-chalk .sc-group-x[data-group="inside"]');
          return { group: el.dataset.group, ink, innerX: el.querySelectorAll('.sc-x').length, groupX: !!gx }; })()""")
        self.assertEqual(inside, {'group': 'inside', 'ink': 0, 'innerX': 0, 'groupX': False})
        self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')
        self.calm(c)

  def test_a_mark_stays_on_its_place(self):
    """It fades while the page moves and is within 4 px two refreshes later. A mark that belongs to nothing goes away."""
    for i in range(24):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}: ' + 'wet ground, long leaves. ' * 9})
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    near = [x['id'] for x in self.run_(c, ['look'])['pages'][0]['elements'] if x['id'][0] == 'm'][2]
    at = f"msgNode({near[2:]}).querySelector('.bubble')"
    # Half of it is out of view: shares are shares of what can be seen.
    c.eval(f"$('messages').scrollTop += (r => r.top + r.height / 2)({at}.getBoundingClientRect()) - place('#messages').bottom; frame().then(frame)")
    time.sleep(2.7)
    self.assertEqual(self.said(c, self.draw('cut', 'box', anchor=near, box=[0, 0, 1, 1])), 'ok')
    shown = next(x['box'] for x in self.run_(c, ['look'])['pages'][0]['elements'] if x['id'] == near)
    cut, real = c.eval(MARKS)[0]['at'], c.eval(f'{at}.getBoundingClientRect().height')
    self.assertLess(900 * shown[3], .7 * real)
    self.assertAlmostEqual(cut[1], 900 * shown[1], delta=20)
    self.assertAlmostEqual(cut[3], 900 * (shown[1] + shown[3]), delta=20)
    self.assertEqual(self.said(c, ['clear_mark', dict(mark_id='cut')]), 'ok')
    self.assertEqual(c.eval(MARKS), [])
    c.eval("$('messages').scrollTop = 1e6; frame().then(frame)")
    time.sleep(2.7)
    self.assertEqual(self.run_(c, self.draw('on', 'circle', anchor=near, box=[.1, .1, .5, .7]), self.draw('free', 'circle', box=[.4, .4, .1, .1]))['status'], 'ok')
    self.assertEqual([m['id'] for m in c.eval(MARKS)], ['on', 'free'])
    r = c.eval(f"""(async () => {{
      const mark = q('#screen-chalk [data-mark="on"]'), pane = $('messages'), off = () => {{ const a = mark.querySelector('canvas').getBoundingClientRect(), b = {at}.getBoundingClientRect(); return [a.left - b.left, a.top - b.top]; }};
      const was = off(), faded = [];
      for (let i = 0; i < 12; i++) {{ pane.scrollTop -= 9; await frame(); await 0; faded.push(getComputedStyle(mark).opacity); }}
      await frame(); await frame();
      const now = off();
      return {{ far: Math.max(...now.map((x, i) => Math.abs(x - was[i]))), faded, after: getComputedStyle(mark).opacity, left: {MARKS}.map(m => m.id) }}; }})()""")
    self.assertLessEqual(r['far'], 4, r)
    self.assertEqual((set(r['faded'][1:]), r['after'], r['left']), ({'0'}, '1', ['on']), r)
    # Out of view it is out of sight, and it comes back with its place.
    c.eval("$('messages').scrollTop -= 1500; frame().then(frame)")
    self.assertTrue(c.eval(MARKS)[0]['gone'])
    c.eval(f"{at}.scrollIntoView({{ block: 'center' }}); frame().then(frame).then(frame)")
    self.assertFalse(c.eval(MARKS)[0]['gone'])
    # Another width breaks the words anew: the mark takes the new size of its place.
    share = f"(() => {{ const a = q('#screen-chalk [data-mark=\"on\"] canvas').getBoundingClientRect(), b = {at}.getBoundingClientRect(); return [(a.left + a.width / 2 - b.left) / b.width, (a.top + a.height / 2 - b.top) / b.height]; }})()"
    before = c.eval(share)
    c.send('Emulation.setDeviceMetricsOverride', dict(width=900, height=800, deviceScaleFactor=1, mobile=False))
    self.wait(c, 'innerWidth === 900')
    c.eval(f"{at}.scrollIntoView({{ block: 'center' }}); frame().then(frame).then(frame)")
    for a, b in zip(before, c.eval(share)):
      self.assertAlmostEqual(a, b, delta=.03)
    self.assertEqual(self.said(c, ['show', dict(kind='project', project_id=self.project['id'])]), 'ok')     # another page: out of sight as well
    self.assertTrue(c.eval(f'(m => !m.length || m[0].gone)({MARKS})'))
    self.calm(c)

  def test_a_mark_in_a_widget_follows_too(self):
    """The frame has a life of its own and says itself where its views are."""
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    here = self.opened(c, deck)
    r = self.run_(c, self.nav(here, 'go', 'S2T2'), self.draw('on', 'circle', anchor='S2T2', box=[.1, .1, .3, .1]))
    self.assertEqual(r['status'], 'ok', r)
    iframe = self.card(deck) + ' iframe'
    off = lambda: (lambda m, f: m['at'][1] - f['top'] - self.in_frame(c, 'Leaves', "document.querySelector('#p2').getBoundingClientRect().top"))(
      c.eval(MARKS)[0], c.eval(f'place({json.dumps(iframe)})'))
    was, box = off(), c.eval(f'place({json.dumps(iframe)})')
    self.in_frame(c, 'Leaves', "window.last = 0; addEventListener('scroll', () => { last = Date.now(); }, true); true")
    c.eval("""window.settled = 0; { let was = ''; const mark = q('#screen-chalk [data-mark]'); (function on() { const now = mark.style.transform + mark.className;
      if (now !== was) { was = now; settled = Date.now(); } requestAnimationFrame(on); })(); } true""")
    for _ in range(5):
      c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=box['left'] + 300, y=box['top'] + 300, deltaX=0, deltaY=60))
    time.sleep(.7)
    self.assertGreater(self.in_frame(c, 'Leaves', "document.querySelector('#shape').scrollTop"), 100)
    self.assertAlmostEqual(off(), was, delta=4)
    self.assertLess(c.eval('settled') - self.in_frame(c, 'Leaves', 'last'), 120)
    # Another slide: out of sight, and back with it.
    self.in_frame(c, 'Leaves', "document.querySelector('[data-hpt=\"next\"]').click(); true")
    self.wait(c, f'{MARKS}[0].gone')
    self.in_frame(c, 'Leaves', "document.querySelector('[data-hpt=\"previous\"]').click(); true")
    self.wait(c, f'!{MARKS}[0].gone')
    # A mark that belongs to nothing lies on what is open now. It stays until that moves.
    time.sleep(2.7)
    self.assertEqual(self.run_(c, self.draw('free', 'box', box=[.5, .2, .2, .2]), self.draw('two', 'circle', box=[.2, .2, .2, .2]))['status'], 'ok')
    time.sleep(.6)
    self.assertEqual([m['id'] for m in c.eval(MARKS)], ['on', 'free', 'two'])
    c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=box['left'] + 300, y=box['top'] + 300, deltaX=0, deltaY=-60))
    self.wait(c, f'{MARKS}.map(m => m.id).join() === "on"')
    self.calm(c)

  def test_a_place_that_scrolls_inside_itself(self):
    """A mark somewhere on it goes away once it has: other words lie there now. One around all of it stays, and one on something in it moves along."""
    for i in range(24):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}: ' + 'wet ground, long leaves. ' * 9})
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    ids, here = f'{MARKS}.filter(m => !m.gone).map(m => m.id)', lambda: self.run_(c, ['look'])['pages'][0]['elements']
    down = lambda sel: self.in_frame(c, 'Leaves', f"document.querySelector('{sel}').scrollTop += 60; true")
    # The messages of a chat, and a pane that gets another width.
    chat, text = f'c:{self.cid}', next(x['id'] for x in here() if x['id'][0] == 'm')
    part = lambda name, anchor: self.draw(name, 'circle', anchor=anchor, box=[.2, .2, .2, .1])
    self.assertEqual(self.run_(c, part('part', chat), self.draw('all', 'box', anchor=chat), part('text', text))['status'], 'ok')
    self.assertEqual(c.eval(ids), ['part', 'all', 'text'])
    c.eval("$('messages').scrollTop -= 40; frame().then(frame)")
    self.assertEqual(c.eval(ids), ['all', 'text'])
    time.sleep(1.1)
    self.assertEqual(self.said(c, part('part', chat)), 'ok')
    for width in (1200, 1440):
      c.send('Emulation.setDeviceMetricsOverride', dict(width=width, height=900, deviceScaleFactor=1, mobile=False))
      self.wait(c, f'innerWidth === {width} && ' + ids + '.join() === "all,text"')
    # A widget in the chat.
    c.eval(f"$('messages').scrollTop = 1e6; frame().then(() => msgNode({deck}).scrollIntoView({{ block: 'center' }}))")
    self.wait(c, f"q('{self.card(deck)}')?._lw?.ready")
    self.in_frame(c, 'Leaves', """document.querySelector('[data-hpt="next"]').click(); document.querySelector('#t2').click(); true""")
    time.sleep(1.1)
    frame = f'w:{deck}'
    self.assertEqual(self.run_(c, ['clear_all', {}], part('part', frame), self.draw('all', 'box', anchor=frame), part('chat', chat))['status'], 'ok')
    down('#shape')
    self.wait(c, ids + '.join() === "all,chat"')
    # The same in full view: the slide scrolls, its tab moves in it.
    full = self.opened(c, deck)
    time.sleep(1.1)
    r = self.run_(c, self.nav(full, 'go', 'S2T2'), part('slide', 'S2'), part('frame', frame), self.draw('round', 'box', anchor='S2'), part('tab', 'S2T2'), part('free', None))
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual(c.eval(ids), ['slide', 'frame', 'round', 'tab', 'free'])
    down('#shape')
    self.wait(c, ids + '.join() === "round,tab"')
    # Out of the full view they are out of sight, and back with it, without another look of the agent's.
    time.sleep(2.7)
    self.press(c, '.lw-card .lw-tl button')
    self.wait(c, '!' + ids + '.some(id => ["round", "tab"].includes(id))')
    self.assertEqual(self.run_(c, ['look'])['pages'][0]['at'], 'chat')
    self.press(c, f'{self.card(deck)} [aria-label="Open full view"]')
    self.wait(c, "!!q('.lw-card.is-expanded')")
    self.wait(c, ids + '.join() === "round,tab"', 4)
    # Another width breaks the page in the widget anew.
    time.sleep(2.7)
    self.assertEqual(self.said(c, part('frame', frame)), 'ok')
    c.send('Emulation.setDeviceMetricsOverride', dict(width=1200, height=900, deviceScaleFactor=1, mobile=False))
    self.wait(c, 'innerWidth === 1200 && ' + ids + '.join() === "round,tab"')
    self.calm(c)

  def test_a_line_grows_and_a_key_ends_it(self):
    """With motion on. The half-drawn mark goes away, the agent hears that the Owner took over, and nothing after it is drawn."""
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-reduced-motion', 'value': 'no-preference'}]})
    self.grant(c)
    time.sleep(2.7)
    # What is only opening has no place yet: the agent hears where things are once they have arrived.
    self.assertGreater(min(x['box'][3] for x in self.opened(c, deck)['elements']), .85)
    painted = """(() => { const cv = q('#screen-chalk [data-mark="%s"] canvas'), { data } = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height); let n = 0; for (let i = 3; i < data.length; i += 4) n += data[i] > 200; return n; })()"""
    steps = [self.draw('a', 'box', box=[.5, .3, .3, .3]), self.draw('b', 'box', box=[.4, .2, .5, .6]), self.draw('c', 'circle', box=[.6, .3, .1, .1])]
    c.eval(f'window.over = null; sim.runs({json.dumps(steps)}).then(r => {{ over = r; }}); true')
    grown = []
    while c.eval('!q("#screen-chalk [data-mark=b]")'):
      if c.eval('!!q("#screen-chalk [data-mark=a]")'):
        grown.append(c.eval(painted % 'a'))
    self.assertGreater(len(set(grown)), 2, grown)
    self.assertEqual(grown, sorted(grown))
    self.assertGreater(c.eval(painted % 'a'), 1.5 * grown[0])
    self.key(c, 'z', 'KeyZ', 90)                                              # no key of the board's own: J would open the next chat
    self.wait(c, '!!over')
    self.assertEqual(c.eval('[over.status, over.n, over.ops]')[:2], ['interrupted', 2])
    self.assertEqual([m['id'] for m in c.eval(MARKS)], ['a'])
    self.assertEqual(c.eval('q("#screen-details") ? "" : q("#screen-capsule").dataset.state'), 'live')
    # It can also come once a step is done and the page is only being described.
    time.sleep(2.7)
    c.eval("window.real = document.getAnimations; document.getAnimations = () => [{ playState: 'running', transitionProperty: 'width' }]; true")
    c.eval(f"window.over = null; sim.runs({json.dumps([['clear_all', {}], self.draw('d', 'box', box=[.5, .3, .1, .1])])}).then(r => {{ over = r; }}); true")
    self.wait(c, f'{MARKS}.length === 0')
    self.key(c, 'z', 'KeyZ', 90)
    self.wait(c, '!!over')
    c.eval('delete document.getAnimations; true')
    self.assertEqual(c.eval('[over.status, over.n, over.pages.length]'), ['interrupted', 1, 0])
    self.assertEqual(c.eval(MARKS), [])
    self.calm(c)


KEEPER = """<!doctype html><title>Keeper</title><style>body { margin: 0; } button { display: block; } button, div { width: 100%; height: 60px; }</style>
<div role="tablist" style="height:120px"><button role="tab" aria-controls="a">One</button><button role="tab" aria-controls="b">Two</button></div>
<div id="a">First</div><div id="b" hidden>Second</div><button id="save">Save</button>
<script>window.said = []; window.n = 0; const at = Date.now, tabs = document.querySelectorAll('[role=tab]');
  window.keep = () => { const from = Date.now(); return LyraWidget.storage.set('n', ++n).then(() => 'ok', e => e.code).then(x => { said.push([x, from]); return x; }); };
  tabs.forEach(t => { t.onclick = () => { for (const x of ['a', 'b']) document.getElementById(x).hidden = x !== t.getAttribute('aria-controls'); keep(); }; });
  save.onclick = keep;</script>"""
# A widget that puts its saves off in every way there is. The tab "Two" sets all of them off, each under a name of its own.
BUSY = """<!doctype html><title>Busy</title><style>body { margin: 0; } button, input, summary, div { display: block; box-sizing: border-box; width: 100%; height: 40px; }
  [hidden] { display: none; } #rest { transition: opacity .7s, border-radius .8s, background-color .9s, letter-spacing 1s, word-spacing 1.1s; }
  #rest.far { opacity: .4; border-radius: 9px; background-color: tan; letter-spacing: 1px; word-spacing: 1px; } #views { overflow: auto; } #late { animation: come .3s; } @keyframes come { from { opacity: 0; } }</style>
<div role="tablist" style="height:80px"><button role="tab" aria-controls="a">One</button><button role="tab" aria-controls="b" id="two">Two</button></div>
<div id="rest">Nothing here</div><button id="now">Save</button><button id="later">Save later</button><input id="field"><input id="plain">
<details id="fold"><summary>More</summary>Text</details><details id="mine"><summary>Mine</summary>Text</details><dialog id="card">Card</dialog>
<div id="views"><div style="height:200px"></div><div id="a">First</div><div id="b" hidden>Second</div></div><div id="late" hidden>Late</div><input type="checkbox" id="box"><label for="box" id="tag" hidden></label>
<script>
  window.said = {};
  const note = (way, ask) => ask.then(() => 'ok', e => e.code).then(x => { (said[way] ||= []).push(x); });
  const save = (way, what = way) => note(way, LyraWidget.storage.set('kept', what));
  const wait = ms => new Promise(done => setTimeout(done, ms)), { port1, port2 } = new MessageChannel();
  const again = (ms, go) => { const step = () => { go(); setTimeout(step, ms); }; step(); };
  const shut = () => { card.show(); card.close(); };
  port1.onmessage = () => { save('message'); tag.click(); };
  rest.ontransitionend = () => save('fade');
  late.onanimationend = () => save('come');
  rest.onwheel = () => save('wheel');
  let moves = 0, rolled, soon;
  rest.onpointermove = e => { if (e.buttons && !(++moves % 8)) save('drawn'); };
  onkeydown = e => { if (e.key === 'k') save('key'); };
  onblur = () => save('left');
  onbeforeunload = () => { save('led away'); };
  views.onscroll = () => { clearTimeout(rolled); rolled = setTimeout(save, 1500, 'scrolled'); };
  box.onchange = () => save('ticked');
  card.onclose = () => save('closed');
  for (const [x, ms] of [[b, 1500], [late, 0]]) new IntersectionObserver(([e]) => { if (e.isIntersecting) setTimeout(save, ms, 'seen ' + x.id); }).observe(x);
  new IntersectionObserver(([e]) => { if (e.isIntersecting) save('seen'); }).observe(late);
  new ResizeObserver(([e]) => { if (e.contentRect.height) save('sized'); }).observe(late);
  for (const x of [fold, mine]) x.ontoggle = () => { save(x.id); setTimeout(save, 1500, x.id + ' later'); };
  setInterval(save, 400, 'old loop');
  (function spin() { requestAnimationFrame(spin); })();
  two.onclick = () => {
    a.hidden = true; b.hidden = false; rest.className = 'far';
    save('at once'); note('link', LyraWidget.open({ message: 1 }));
    for (const ms of [900, 3000, 5200]) setTimeout(save, ms, 'after ' + ms);
    setTimeout(async () => { await LyraWidget.storage.get('kept'); save('after 11000', plain.value); }, 11000);
    setTimeout(() => { port2.postMessage(0); late.hidden = false; views.scrollTo({ top: 0, behavior: 'smooth' }); box.click(); shut(); }, 900);
    setTimeout(() => { note('entry', LyraWidget.records.create({ title: 'by itself' })); LyraWidget.saveLocal({ by: 'itself' }); }, 1700);
    (async () => { await wait(900); await LyraWidget.storage.get('kept'); await null; await save('answered'); })();
    setInterval(save, 400, 'loop');
    again(400, () => save('chain'));
    again(400, () => requestAnimationFrame(() => save('frame')));
    again(400, () => requestIdleCallback(() => save('idle')));
  };
  now.onclick = async () => { save('now', plain.value); LyraWidget.saveLocal({ by: 'hand' }); shut(); await wait(700); note('mine too', LyraWidget.records.create({ title: 'by hand' })); };
  later.onclick = () => setTimeout(async () => { await LyraWidget.storage.get('kept'); save('later'); }, 300);
  field.oninput = () => { clearTimeout(soon); soon = setTimeout(() => save('typed', field.value), 300); };
</script>"""
# What all of them are told, whatever the Owner presses. The one after eleven seconds comes when the Owner has drawn something.
SET_OFF = ['after 3000', 'after 5200', 'after 900', 'answered', 'at once', 'chain', 'closed', 'come', 'entry', 'fade', 'fold', 'fold later', 'frame', 'from outside', 'idle', 'left',
           'link', 'loop', 'message', 'scrolled', 'seen', 'seen b', 'seen late', 'sized', 'ticked']
LOOPS = ['chain', 'frame', 'idle', 'loop']


class Views(Hand, Stage3):
  def ready(self, html, title, **more):
    mid = self.widget(html, title)
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    return c, mid, self.opened(c, mid)

  def test_a_view_opens_after_five_quiet_seconds_and_saves_nothing(self):
    """A press lets a widget act for the Owner for five seconds. The agent's own press in there may not use that, nor set off
    any change of data later on: until the Owner presses in the widget again it can only read."""
    c, mid, here = self.ready(KEEPER, 'Keeper')
    frame = self.card(mid) + ' iframe'
    self.assertEqual(here['frame']['views'], ['v1', 'v2'])
    self.press(c, frame, 200, 210)                                            # the Owner's own Save works
    self.wait(c, 'LyraScreen.watching()')
    time.sleep(.6)
    self.assertEqual([x[0] for x in self.in_frame(c, 'Keeper', 'said')], ['ok'])
    pressed = self.in_frame(c, 'Keeper', 'said[0][1]')
    self.assertEqual(self.said(c, self.nav(here, 'go', 'v2')), 'owner_active')
    told = c.eval(f"widgetsUI.agentViews(q('{self.card(mid)}'), {{ open: 'v2', wait: 4000 }}).then(x => [x.ok, x.busy])")
    self.assertEqual(told, [False, True])                                     # the frame itself says no as well
    time.sleep(2.2)
    r = self.run_(c, self.nav(here, 'go', 'v2'))                              # a run may start by now, and waits for the rest of the five
    self.assertEqual(r['status'], 'ok', r)
    self.assertFalse(self.in_frame(c, 'Keeper', 'document.getElementById("b").hidden'))
    said = self.in_frame(c, 'Keeper', 'said')
    self.assertEqual([x[0] for x in said], ['ok', 'no_gesture'])
    self.assertGreaterEqual(said[1][1] - pressed, 4950)
    opened = time.time()
    for wait in (0, 3, 5.2):                                                  # neither at once nor later, by a timer of its own
      time.sleep(max(0, opened + wait - time.time()))
      c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=700, y=400, deltaX=0, deltaY=20))     # scrolling is no press
      self.assertEqual((wait, self.in_frame(c, 'Keeper', 'keep()')), (wait, 'no_gesture'))
      self.assertEqual((wait, self.in_frame(c, 'Keeper', "LyraWidget.storage.get('n')")), (wait, 1))
    time.sleep(max(0, opened + 10.6 - time.time()))
    self.in_frame(c, 'Keeper', 'setTimeout(keep, 900)')                       # nobody has pressed since, so this is not the Owner's either
    self.press(c, frame, 200, 150)
    time.sleep(1.4)
    self.assertEqual(self.in_frame(c, 'Keeper', 'said.at(-1)[0]'), 'no_gesture')
    self.press(c, frame, 200, 210)
    time.sleep(.6)
    self.assertEqual(self.in_frame(c, 'Keeper', 'said.at(-1)[0]'), 'ok')
    self.calm(c)

  def busy(self, c, here, *views):
    """The agent opens some of its views, and the time counts from then."""
    r = self.run_(c, *(self.nav(here, 'go', v) for v in views))
    self.assertEqual(r['status'], 'ok', r)
    opened = time.time()
    return self.card(here['message_id']) + ' iframe', lambda seconds: time.sleep(max(0, opened + seconds - time.time()))

  def heard(self, c, *ways, fresh=False):
    """What each way of saving has been told, once all of these have been told something."""
    self.once(c, f'{json.dumps(ways)}.every(way => said[way])')
    return {way: set(x) for way, x in self.in_frame(c, 'Busy', f'(x => {{ if ({json.dumps(fresh)}) said = {{}}; return x; }})(said)').items()}

  def once(self, c, true, title='Busy'):
    """Waits until this is true in the widget."""
    end = time.time() + 5
    while not self.in_frame(c, title, f'!!({true})') and time.time() < end:
      time.sleep(.05)

  def test_what_the_agent_set_off_is_never_saved(self):
    """Whatever the Owner presses meanwhile. What was going on before the agent came saves again, and so do loops in the view
    once the Owner has changed something there."""
    c, _, here = self.ready(BUSY, 'Busy')
    c.eval(f"(port => {{ window.marked = new Set(); const take = port.onmessage; port.onmessage = e => {{ if (e.data.led) marked.add(e.data.type); take(e); }}; }})(q('{self.card(here['message_id'])}')._lw.port)")
    frame, until = self.busy(c, here, 'v2', 'v3')
    self.once(c, "said['old loop'].at(-1) === 'no_gesture'")                  # nobody has pressed yet, so nothing at all is saved
    l, t = c.eval(f"(r => [r.left, r.top])(place({json.dumps(frame)}))")      # a long press on nothing at all, by a hand that trembles
    mouse = lambda kind, x, held: c.send('Input.dispatchMouseEvent', dict(type=kind, x=l + 200 + x, y=t + 100, button='left', buttons=held, clickCount=1))
    mouse('mousePressed', 0, 1)
    end, n = time.time() + 1.3, 0
    while time.time() < end:
      n += 1
      mouse('mouseMoved', n % 3, 1)
    mouse('mouseReleased', 0, 0)
    for seconds in (3, 5.2):
      until(seconds)
      self.in_frame(c, 'Busy', "save('from outside')")
    c.eval('box().focus(); true')                                             # the Owner has pressed in it, but changed nothing
    until(6)
    self.assertEqual(self.in_frame(c, 'Busy', "said['old loop'].at(-1)"), 'ok')
    now = self.heard(c, *SET_OFF, fresh=True)
    self.assertEqual((now.pop('old loop'), now.pop('drawn')), ({'ok', 'no_gesture'}, {'ok'}))
    self.assertEqual(now, {way: {'no_gesture'} for way in SET_OFF})
    self.assertFalse(c.eval(f"q('{self.card(here['message_id'])}')._lw.local"))
    self.assertEqual(self.in_frame(c, 'Busy', "LyraWidget.records.list().then(x => x.records)"), [])
    self.stroke(c, [(l + 200 + 10 * i, t + 100) for i in range(6)])
    time.sleep(.5)
    self.heard(c, fresh=True)
    self.assertEqual(self.heard(c, 'old loop', *LOOPS, fresh=True), {way: {'ok'} for way in ('old loop', *LOOPS)})
    self.press(c, frame, 200, 260)
    c.send('Input.insertText', {'text': 'Half an hour of notes'})
    until(12)
    self.in_frame(c, 'Busy', "save('from outside')")
    self.assertEqual(self.heard(c, 'after 11000', *LOOPS), {**{way: {'ok'} for way in ('old loop', 'from outside', *LOOPS)}, 'after 11000': {'no_gesture'}})
    held = "widgetsUI.holdsText(document)"                                    # that one would have saved the notes: they still count as not saved
    self.assertTrue(c.eval(held))
    self.press(c, frame, 200, 140)
    self.wait(c, '!' + held, 3)
    self.assertEqual(sorted(c.eval('[...marked]')), ['lw:local', 'lw:records', 'lw:storage'])     # never what the frame itself says, or no text could be picked for a comment
    self.calm(c)

  def test_what_the_owner_does_is_saved(self):
    """At once, by a timer, after an answer, with the wheel, in a fold or a dialog, and with the press that the agent's work
    would have liked to use."""
    c, mid, here = self.ready(BUSY, 'Busy')
    frame, until = self.busy(c, here, 'v2')
    self.press(c, frame, 200, 180)                                            # Save later
    self.heard(c, fresh=True)
    l, t = c.eval(f"(r => [r.left, r.top])(place({json.dumps(frame)}))")
    c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=l + 200, y=t + 100, deltaX=0, deltaY=20))
    self.press(c, frame, 200, 220)
    time.sleep(.1)
    c.send('Input.insertText', {'text': 'Eleven notes'})                      # as a phone or a dictation does it, without a key
    for _ in range(3):
      self.press(c, frame, 200, self.in_frame(c, 'Busy', 'mine.getBoundingClientRect().top + 10'))
      time.sleep(.1)
    self.key(c, 'k', 'KeyK', 75)
    until(1.3)
    self.press(c, frame, 200, 140)                                            # Save, which also writes an entry, 0.7 s later
    self.heard(c, 'mine too', 'entry')
    self.once(c, f"{json.dumps(LOOPS)}.every(way => said[way]?.at(-1) === 'ok')")
    said = self.in_frame(c, 'Busy', 'said')
    self.assertEqual({way: said.get(way) for way in ('later', 'wheel', 'typed', 'key', 'mine', 'now', 'closed', 'mine too', 'entry')},
                     {'later': ['ok'], 'wheel': ['ok'], 'typed': ['ok'], 'key': ['ok'], 'mine': ['ok'] * 3, 'now': ['ok'], 'closed': ['no_gesture', 'ok'], 'mine too': ['ok'],
                      'entry': ['no_gesture']})
    self.assertEqual(c.eval(f"q('{self.card(mid)}')._lw.local"), {'by': 'hand'})
    self.assertEqual([x['title'] for x in self.in_frame(c, 'Busy', "LyraWidget.records.list().then(x => x.records)")], ['by hand'])
    self.assertEqual({said[way][-1] for way in ('old loop', *LOOPS)}, {'ok'})
    c.eval('box().focus(); true')
    self.assertEqual(self.heard(c, 'left').get('left'), {'ok'})
    c.eval(f"(port => {{ const take = port.onmessage; port.onmessage = e => {{ if (/led away/.test(e.data.json)) window.away = !!e.data.led; take(e); }}; }})(q('{self.card(mid)}')._lw.port)")
    self.assertEqual(c.eval('widgetsUI.mayLeave(document).then(() => window.away)'), False)        # asked before an agent goes on to another chat
    self.calm(c)

  def test_it_scrolls_opens_a_fold_or_comes_back(self):
    """Going to a place that is open already only scrolls. A fold is opened without a press. And when the agent comes again
    after the Owner has typed something, what it sets off is its own again."""
    other = self.widget(BUSY.replace('<title>Busy', '<title>Other'), 'Other')
    c, mid, here = self.ready(BUSY, 'Busy')
    frame, _ = self.busy(c, here, 'v1')
    self.press(c, frame, 200, 100)
    self.assertEqual(self.heard(c, 'scrolled').get('scrolled'), {'no_gesture'})
    self.press(c, frame, 200, 220)
    c.send('Input.insertText', {'text': 'Seven'})
    time.sleep(5.2)
    frame, until = self.busy(c, here, 'v2')
    self.press(c, frame, 200, 100)
    until(.5)
    self.heard(c, fresh=True)
    now = self.heard(c, 'old loop', *LOOPS)
    self.assertEqual({way: now.get(way) for way in ('old loop', *LOOPS)}, {'old loop': {'ok'}, **{way: {'no_gesture'} for way in LOOPS}})
    time.sleep(2.6)
    frame, _ = self.busy(c, self.opened(c, other), 'v3')
    self.press(c, frame, 200, 100)
    self.once(c, "said['fold later']", 'Other')
    self.assertEqual(self.in_frame(c, 'Other', "[said.fold, said['fold later']]"), [['no_gesture']] * 2)
    self.calm(c)

  def test_an_action_is_the_owners_own(self):
    """What its viewer does in a live widget goes to the agent behind it, in the viewer's name."""
    html = """<!doctype html><title>Table</title><style>body { margin: 0; } button, div { display: block; width: 100%; height: 60px; } [hidden] { display: none; }</style>
      <button role="tab" aria-controls="a">One</button><button role="tab" aria-controls="b" id="two">Two</button><div>Nothing here</div><button id="go">Bet</button><div id="a">First</div><div id="b" hidden>Second</div>
      <script>window.said = []; const bet = by => LyraWidget.act('bet', { by }).then(() => { LyraWidget.saveLocal({ by }); return 'ok'; }, e => e.code).then(x => { said.push([by, x]); });
        two.onclick = () => { b.hidden = false; for (const ms of [0, 1000, 2000]) setTimeout(bet, ms, 'agent'); }; go.onclick = () => bet('owner');
        LyraWidget.onTheme(() => bet('board')); window.work = n => { const from = Date.now(); while (Date.now() - from < 60); if (n) setTimeout(work, 0, n - 1); };</script>"""
    mid = self.api(self.author, 'POST', self.chat + '/widgets', {'html': html, 'mode': 'live', 'title': 'Table', 'summary': 'Table', 'height_hint': 300, 'public': {}}, 201)['message']['id']
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    frame, _ = self.busy(c, self.opened(c, mid), 'v2')
    c.eval("setTimeout(clearInterval, 900, setInterval(() => document.documentElement.classList.toggle('dusk'), 5)); true")
    self.in_frame(c, 'Table', 'work(6)')                                      # so what the board has said meanwhile comes right after the press
    self.press(c, frame, 200, 150)
    self.once(c, "said.filter(([who]) => who === 'agent').length === 3", 'Table')
    said = self.in_frame(c, 'Table', 'said')
    self.assertEqual([x for x in said if x[0] == 'agent'], [['agent', 'no_gesture']] * 3)
    self.assertEqual({x for who, x in said if who == 'board'}, {'no_gesture'})
    self.press(c, frame, 200, 210)
    self.wait(c, f"q('{self.card(mid)}')._lw.local")
    self.assertEqual((self.in_frame(c, 'Table', 'said.at(-1)'), c.eval(f"q('{self.card(mid)}')._lw.local")), (['owner', 'ok'], {'by': 'owner'}))
    self.calm(c)

  def test_the_agent_lets_go_when_the_owner_presses(self):
    """On the way to a slide far away it presses "Next" again and again, but not once the Owner has the widget."""
    html = '<!doctype html><title>Slow</title><div class="hpt-viewer">' + '<section class="hpt-slide">Leaves</section>' * 16 + """<button data-hpt="next">Next</button></div>
      <script>window.at = 0; const all = [...document.querySelectorAll('section')], show = n => { at = n; all.forEach((s, i) => { s.hidden = i !== n; }); }; show(0);
      document.querySelector('button').onclick = () => setTimeout(() => show(at + 1), 100);</script>"""
    c, mid, here = self.ready(html, 'Slow')
    c.eval(f"window.over = null; sim.runs({json.dumps([self.nav(here, 'go', 'S16')])}).then(r => {{ over = r; }}); true")
    while self.in_frame(c, 'Slow', 'at') < 2:
      time.sleep(.01)
    self.press(c, self.card(mid) + ' iframe', 200, 300)
    self.wait(c, '!!over')
    self.assertIn(c.eval('over.reason || over.status'), ('interrupted', 'owner_active'))
    time.sleep(.3)
    at = self.in_frame(c, 'Slow', 'at')
    time.sleep(1)
    self.assertEqual((self.in_frame(c, 'Slow', 'at'), at < 14), (at, True), at)
    self.calm(c)

  def test_a_frame_from_before_the_switch_is_left_alone(self):
    """It could not tell whose work is whose, so no agent opens anything in it."""
    c = self.page()
    self.grant(c)
    c.eval('S.board.settings.screen_live = false; true')
    mid = self.widget(BUSY, 'Busy')
    self.wait(c, f"q('{self.card(mid)}')?._lw?.ready", 12)
    c.eval('S.board.settings.screen_live = true; true')
    time.sleep(2.7)
    here = self.opened(c, mid)
    own = "[setTimeout, setInterval, requestAnimationFrame].map(f => /native code/.test(f))"
    self.assertEqual(self.in_frame(c, 'Busy', own), [True] * 3)
    self.assertEqual(self.said(c, self.nav(here, 'go', 'v2')), 'unavailable')
    self.assertEqual(self.in_frame(c, 'Busy', 'b.hidden'), True)
    self.calm(c)

  def test_a_new_version_of_a_widget_is_another_page(self):
    c, mid, here = self.ready(DECK, 'Leaves')
    self.assertEqual(self.said(c, self.nav(here, 'go', 'S3')), 'ok')
    before = c.eval(f'q({json.dumps(self.card(mid))})._lw.frameGen')
    self.assertEqual(self.run_(c, self.draw('m1', 'circle', anchor='S3', box=[.1, .1, .3, .3]))['status'], 'ok')
    self.api(self.author, 'PATCH', f'messages/{mid}/widget', {'expected_rev': 1, 'html': DECK.replace('Leaves of', 'Leaves from')})
    self.wait(c, f'q({json.dumps(self.card(mid))})._lw.frameGen > {before} && q({json.dumps(self.card(mid))})._lw.ready', 12)
    self.assertEqual(c.eval(MARKS), [])                                       # what the mark lay on is gone
    self.assertEqual(self.said(c, self.nav(here, 'go', 'S2')), 'stale')
    frame = {k: here['frame'][k] for k in ('conv_id', 'msg_id', 'bundle_sha256', 'frame_gen')}
    step = self.draw('m2', 'circle', anchor='S1')
    step[1]['frame'] = frame
    self.assertEqual(self.said(c, step), 'stale')
    now = self.run_(c, ['look'])['pages'][0]
    self.assertNotEqual(now['frame']['bundle_sha256'], here['frame']['bundle_sha256'])
    self.assertEqual([x['id'] for x in now['elements'] if x.get('state') == 'active'], ['S1'])     # and nothing was opened in it
    self.assertEqual(self.said(c, self.nav(now, 'go', 'S2')), 'ok')
    self.assertEqual(self.said(c, self.nav(now, 'go', 'S9')), 'view_not_found')
    self.calm(c)

  def test_a_tab_that_is_a_link_is_not_pressed(self):
    """A press on it would lead the whole widget away. The other tabs still work."""
    html = """<!doctype html><title>Links</title><a role="tab" aria-controls="a" href="https://example.org/">One</a><a href="/"><span role="tab" aria-controls="b">Two</span></a>
      <a role="tab" aria-controls="c" href="#c">Three</a><div id="a" hidden>A</div><div id="b" hidden>B</div><div id="c" hidden>C</div>
      <script>window.pressed = []; onclick = e => { pressed.push(e.target.textContent); if (e.target.hash) c.hidden = false; };</script>"""
    c, _, here = self.ready(html, 'Links')
    self.assertEqual(here['frame']['views'], ['v1', 'v2', 'v3'])
    self.assertEqual([self.said(c, self.nav(here, 'go', v)) for v in ('v1', 'v2', 'v3')], ['view_not_found', 'view_not_found', 'ok'])
    self.assertEqual(self.in_frame(c, 'Links', 'pressed'), ['Three'])
    self.calm(c)

  def test_ten_thousand_views_and_a_widget_that_hangs(self):
    flood = """<!doctype html><title>Flood</title><body><script>for (let i = 0; i < 10000; i++) { const x = document.createElement('details');
      x.textContent = 'Text ' + i; x.append(document.createElement('summary')); document.body.append(x); }</script>"""
    hang = """<!doctype html><title>Hang</title><details><summary>More</summary>Text</details>
      <script>onmessage = null; window.hang = ms => setTimeout(() => { const t = Date.now(); while (Date.now() < t + ms); }, 50);</script>"""
    stuck = self.widget(hang, 'Hang')
    c, mid, here = self.ready(flood, 'Flood')
    self.assertEqual(len(here['frame']['views']), 24)
    self.assertLessEqual(len(here['elements']), 15)
    since = time.time()
    self.assertEqual(self.said(c, self.nav(here, 'go', here['frame']['views'][3])), 'ok')
    self.assertLess(time.time() - since, 5)
    here = self.opened(c, stuck)
    self.in_frame(c, 'Hang', 'hang(7000); true')
    time.sleep(.2)
    since = time.time()
    self.assertIn(self.said(c, self.nav(here, 'go', 'v1')), ('unavailable', 'view_not_found'))
    self.assertLess(time.time() - since, 5)
    self.assertLess(c.eval('(async () => { const t = performance.now(); await frame(); await frame(); return performance.now() - t; })()'), 300)   # the board itself is alive
    self.calm(c)

  def test_a_guests_widget_and_an_open_file(self):
    """Nothing of a Guest's widget. With a local file open only plain numbers are left: a view can carry its name."""
    files = """<!doctype html><title>Reader</title><button id="pick" style="display:block;width:100%;height:60px">Open</button><p id="name"></p>
      <div class="hpt-viewer"><section class="hpt-slide">Page <figure>Plot</figure></section></div><details><summary>secret-notes.txt</summary>Text</details>
      <script>pick.onclick = () => LyraWidget.files.pick({ kind: 'file' }).then(async f => { window.text = await LyraWidget.files.readText(f.id); }, e => { window.err = e.code; });</script>"""
    mid = self.widget(files, 'Reader')
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    here = self.opened(c, mid)
    self.assertEqual(here['frame']['views'], ['S1', 'fig-1', 'v1'])
    about = c.eval(f"place('{self.card(mid)} iframe')")
    def ask(right, bottom):
      self.start(c)
      self.stroke(c, self.loop(dict(left=about['left'] + 20, top=about['top'] + 20, right=about['left'] + right, bottom=about['top'] + bottom), 0))
      self.chip(c, 'ready')
      self.press(c, '.sc-ask')
      said = self.chip(c, 'no')
      self.key(c, 'Escape', 'Escape', 27)
      return said
    self.assertEqual(ask(about['width'] - 20, about['height'] - 20), 'Circle a smaller part.×')
    picture = f"""widgetsUI.agentPicture(q('{self.card(mid)}'), String(LyraScreenPaint), {{ crop: {{ left: 0, top: 0, right: 90, bottom: 90 }}, width: 90, height: 90, base: '#fff',
      loops: [[[0, 0], [90, 0], [90, 90]]] }}).then(Boolean)"""
    self.assertTrue(c.eval(picture))
    c.eval("""(async () => { const root = await navigator.storage.getDirectory(), file = await root.getFileHandle('secret-notes.txt', { create: true });
      const w = await file.createWritable(); await w.write('Nobody else reads this.'); await w.close(); window.showOpenFilePicker = async () => [file]; return true; })()""")
    self.press(c, self.card(mid) + ' iframe', 200, 30)
    self.wait(c, "!!q('dialog.lw-files-dlg[open]')")
    self.press(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    self.wait(c, "!q('dialog.lw-files-dlg[open]')")
    deadline = time.time() + 5
    while not self.in_frame(c, 'Reader', 'window.text || window.err || ""'):
      self.assertLess(time.time(), deadline)
      time.sleep(.1)
    self.assertEqual(self.in_frame(c, 'Reader', 'window.text'), 'Nobody else reads this.')
    time.sleep(5.2)
    now = self.run_(c, ['look'])['pages'][0]
    self.assertEqual((now['frame']['local_files'], now['frame']['views']), (True, ['v1', 'v2', 'v3']))
    self.assertNotIn('secret', json.dumps(now))
    self.assertEqual(ask(400, 160), 'A file of yours is open in this widget. It stays private.×')
    self.assertFalse(c.eval(picture))
    time.sleep(2.7)
    c.eval(f"q('{self.card(mid)}')._lw.m.sender = {{ ...q('{self.card(mid)}')._lw.m.sender, kind: 'guest' }}; true")
    self.assertEqual(self.said(c, self.nav(now, 'go', 'v3')), 'stale')
    other = self.run_(c, ['look'])['pages'][0]
    self.assertEqual((other['at'], 'frame' in other, 'elements' in other), ('widget', False, False))
    self.assertEqual(ask(400, 160), 'Nothing here can be shown to Iris.×')
    self.assertEqual(c.eval(SENT), [])
    self.calm(c)

  def test_a_form_the_widget_empties_holds_nobody(self):
    """The widget's own Clear button and a reset leave nothing to lose. A reset the widget prevents does."""
    html = """<!doctype html><title>Form</title><style>body { margin: 0; } textarea, button { display: block; width: 100%; height: 50px; }</style>
      <form id="f"><textarea id="t"></textarea><button type="reset">Reset</button></form><button onclick="t.value = ''">Clear</button><button onclick="hold = !hold">Hold</button><textarea form="f">As it was given</textarea>
      <script>let hold = false; f.onreset = e => { if (hold) e.preventDefault(); };</script>"""
    mid = self.widget(html, 'Form')
    c = self.page()
    self.grant(c)
    frame, held = self.card(mid) + ' iframe', "widgetsUI.holdsText($('messages'))"
    self.wait(c, f"!!q('{frame}')")
    c.eval(f"q('{frame}').scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.6)
    for field, button in ((20, 125), (20, 75), (225, 75)):                    # Clear, then Reset, which can also bring back words of the widget's own
      self.press(c, frame, 100, field)
      c.send('Input.insertText', {'text': 'Half an hour of notes'})
      self.wait(c, held)
      self.press(c, frame, 100, button)
      self.wait(c, '!' + held, 3)
    self.press(c, frame, 100, 175)
    self.press(c, frame, 100, 20)
    c.send('Input.insertText', {'text': 'Half an hour of notes'})
    self.wait(c, held)
    self.press(c, frame, 100, 75)
    time.sleep(1.4)
    self.assertTrue(c.eval(held))
    self.calm(c)


CHIP = '(e => e && !e.hidden ? [e.dataset.state, e.textContent] : null)(q(".sc-chip"))'
SENT = 'sim.calls.filter(x => x.op === "capture")'


class Pen(Hand, Stage3):
  def test_the_owner_circles_a_message_and_asks(self):
    """Nothing leaves before the press on "Explain". Then one picture goes, of that message alone, and what it stands for."""
    other = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Quagmire: the second note is about something else.'})['message']['id']
    c = self.page()
    self.grant(c)
    time.sleep(.3)
    self.start(c)
    self.assertEqual(self.chip(c, 'hint'), 'Circle or underline what you mean×')
    self.assertEqual(c.eval('q("#screen-capsule .sc-pen").getAttribute("aria-pressed")'), 'true')
    place = self.words(c, self.mid)
    self.stroke(c, self.loop(place, 7))
    self.assertEqual(self.chip(c, 'ready'), 'You circledExplain → IrisUndo×')
    self.assertEqual([(m['by'], m['gone']) for m in c.eval(MARKS)], [('owner', False)])
    self.assertEqual(c.eval(SENT), [])
    self.press(c, '.sc-ask')
    self.wait(c, SENT + '.length === 1')
    asked = c.eval(SENT)[0]
    self.assertEqual((asked['owner_draw'], asked['page']['at'], asked['page']['message_ids'], [x['id'] for x in asked['page']['elements']], asked['page']['protected']),
                     (True, 'chat', [self.mid], [f'm:{self.mid}'], False))
    self.assertEqual(asked['quote'], 'The field journal is ready.')
    self.assertNotIn('Quagmire', json.dumps({k: v for k, v in asked.items() if k != 'image_b64'}))
    self.assertNotIn('path', asked)
    x, y, w, h = asked['bounds']
    self.assertTrue(1440 * x <= place['left'] and 1440 * (x + w) >= place['right'] and 900 * y <= place['top'] and 900 * (y + h) >= place['bottom'])
    self.assertLess(900 * h, place['height'] + 60)
    self.assertTrue(asked['excluded'])
    for l, t, a, b in asked['excluded']:
      self.assertTrue(l + a <= x or l >= x + w or t + b <= y or t >= y + h, (asked['bounds'], (l, t, a, b)))
    png = base64.b64decode(asked['image_b64'])
    self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
    size = struct.unpack('>II', png[16:24])
    self.assertAlmostEqual(size[0], asked['viewport'][0] * w, delta=2)
    self.assertAlmostEqual(size[1], asked['viewport'][1] * h, delta=2)
    self.assertLess(len(png), 512 * 1024)
    # The page is free again. The circle stays until somebody clears it.
    self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
    self.assertFalse(c.eval('q("#screen-chalk").classList.contains("is-pen")'))
    self.wait(c, CHIP + ' === null', 8)
    self.assertEqual(len(c.eval(MARKS)), 1)
    time.sleep(1)
    self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')
    self.assertEqual(c.eval(MARKS), [])
    self.assertIsNotNone(other)
    self.calm(c)

  def test_lines_presses_and_second_thoughts(self):
    text = 'The north meadow has the longer leaves this year.'
    mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': text})['message']['id']
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    self.start(c)
    here = self.words(c, mid)
    # The hint is in nobody's way: a line can begin on it.
    self.assertEqual(c.eval('(r => document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2).id)(place(".sc-chip span"))'), 'screen-chalk')
    # A press alone is no line, and Escape takes back a line that is being drawn, then the pen.
    self.press(c, '#messages', 300, 200)
    self.assertEqual((self.chip(c, 'hint') and c.eval(MARKS)), [])
    self.stroke(c, self.loop(here)[:12], lift=False)
    self.wait(c, f'{MARKS}.length === 1')
    self.key(c, 'Escape', 'Escape', 27)
    self.assertEqual(c.eval(MARKS), [])
    self.assertTrue(c.eval('q("#screen-chalk").classList.contains("is-pen")'))
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, '!q("#screen-chalk")')
    c.send('Input.dispatchMouseEvent', dict(type='mouseReleased', x=5, y=5, button='left', buttons=0, clickCount=1))
    # A line under words means the words.
    self.start(c)
    flat = [(here['left'] + here['width'] * i / 12, here['bottom'] + 1 + i % 2) for i in range(13)]
    self.stroke(c, flat)
    self.chip(c, 'ready')
    self.press(c, '.sc-ask')
    self.wait(c, SENT + '.length === 1')
    self.assertEqual(c.eval(SENT)[0]['quote'], text)
    self.chip(c, 'sent')
    # While the pen is out the page belongs to the Owner. An unsent circle is work the agent may not lead away from.
    time.sleep(2.7)
    self.start(c)
    away = ['show', dict(kind='project', project_id=self.project['id'])]
    self.assertEqual((self.said(c, away), self.said(c, ['look'])), ('owner_active', 'ok'))
    first = self.words(c, self.mid)
    self.stroke(c, self.loop(here))
    self.stroke(c, self.loop(first))
    self.wait(c, f'{MARKS}.length === 3')
    self.press(c, '#screen-capsule .sc-pen')                                  # the pen away, the circles stay
    self.assertEqual(self.chip(c, 'ready'), 'You circledExplain → IrisUndo×')
    time.sleep(2.7)
    self.assertEqual(self.said(c, away), 'owner_writing')
    self.assertEqual(self.said(c, self.draw('m1', 'circle', anchor=f'm:{mid}')), 'ok')
    self.assertEqual(self.said(c, ['clear_all', {}]), 'ok')                    # its own marks and the answered one
    mine = c.eval(MARKS)
    self.assertEqual(len(mine), 2)
    self.assertEqual(self.said(c, ['clear_mark', dict(mark_id=mine[0]['id'])]), 'ok')     # not even by its name
    self.assertEqual(c.eval(MARKS), mine)
    self.press(c, '.sc-ask')                                                   # both circles are one question
    self.wait(c, SENT + '.length === 2')
    asked = c.eval(SENT)[1]
    self.assertEqual({x['id'] for x in asked['page']['elements']}, {f'm:{mid}', f'm:{self.mid}'})
    self.assertIn('The field journal is ready.', asked['quote'])
    self.assertIn(text, asked['quote'])
    self.press(c, '#screen-capsule .sc-clear')
    self.assertEqual(c.eval(MARKS), [])
    self.wait(c, '!q("#screen-chalk")')
    # Stop takes everything along at once: the agent's marks, the circle, the chip and the pen.
    time.sleep(2.7)
    self.assertEqual(self.said(c, self.draw('m2', 'circle', anchor=f'm:{mid}')), 'ok')
    self.start(c)
    self.stroke(c, self.loop(first))
    self.chip(c, 'ready')
    self.assertEqual(c.eval('''(() => { const t = performance.now(); tap("#screen-capsule .sc-stop"); return [performance.now() - t < 200, !!q("#screen-chalk"), !!q(".sc-chip"), !!q("#screen-capsule")]; })()'''), [True, False, False, False])
    self.calm(c)

  def test_the_chip_leaves_a_card_alone(self):
    """What an agent has written stays readable when the Owner circles something next to it."""
    for huge in (False, True):
      c = self.page()
      c.send('Emulation.setDeviceMetricsOverride', dict(width=1024, height=700, deviceScaleFactor=1, mobile=False))
      if huge:
        c.eval("css('.sc-note { min-width: 96vw; min-height: 90vh; }'); true")
      self.grant(c)
      time.sleep(2.7)
      self.assertEqual(self.said(c, self.draw('m3', 'callout', anchor=f'm:{self.mid}', at=[.1, 1], text=LONG)), 'ok')
      self.start(c)
      self.stroke(c, self.loop(self.words(c, self.mid)))
      self.chip(c, 'ready')
      chip, note, box = c.eval('[".sc-chip", ".sc-note", "#composer"].map(s => { const r = place(s); return [r.left, r.top, r.right, r.bottom]; })')
      apart = chip[2] <= note[0] or chip[0] >= note[2] or chip[3] <= note[1] or chip[1] >= note[3]
      self.assertEqual(apart, not huge, (chip, note))
      self.assertTrue(chip[1] > 56 and chip[3] <= box[1], (chip, box))       # with no room beside the card it lies on it: never off the page
      self.calm(c)

  def test_escape_closes_the_card_first(self):
    c = self.page()
    self.grant(c)
    time.sleep(.3)
    self.start(c)
    self.stroke(c, self.loop(self.words(c, self.mid)))
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-who')
    self.wait(c, '!!q("#screen-details")?.matches(":popover-open")')
    time.sleep(.3)
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, '!q("#screen-details")?.matches(":popover-open")')
    self.assertEqual((len(c.eval(MARKS)), self.chip(c, 'ready')), (1, 'You circledExplain → IrisUndo×'))
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, '!q("#screen-chalk")')
    self.calm(c)

  def test_what_cannot_be_seen_costs_nothing(self):
    """A mark that has scrolled away waits. It must not keep the page at work, sixty times a second for half an hour."""
    for i in range(14):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}: the leaves by the ditch are longer again.'})
    c = self.page()
    self.grant(c)
    time.sleep(2.7)
    mid = c.eval('S.msgs.at(-2).id')
    self.assertEqual(self.said(c, self.draw('m1', 'circle', anchor=f'm:{mid}')), 'ok')
    c.eval('window.frames = 0; { const next = requestAnimationFrame; window.requestAnimationFrame = f => { frames++; return next(f); }; } true')
    def rest():
      time.sleep(.7)
      return c.eval('frames = 0; new Promise(done => setTimeout(() => done(frames), 500))')
    self.assertLess(rest(), 5)
    c.eval('$("messages").scrollTop = 0; true')
    self.wait(c, f'{MARKS}[0].gone')
    self.assertLess(rest(), 5)
    c.eval('$("messages").scrollTop = 1e6; true')
    self.wait(c, f'!{MARKS}[0].gone')
    self.start(c)                                                             # and the same with the Owner's circle and its chip
    self.stroke(c, self.loop(self.words(c, mid)))
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-pen')
    c.eval("setTab('projects'); true")
    self.wait(c, 'q(".sc-chip")?.hidden')
    self.assertLess(rest(), 5)
    c.eval("setTab('chats'); true")
    self.chip(c, 'ready')
    self.calm(c)

  def test_what_is_taken_back_is_not_sent(self):
    """Clear, the circle's own ×, Escape and Stop also count while the picture is being painted. Then nothing goes and nothing more is said."""
    c = self.page()
    self.grant(c)
    time.sleep(.3)
    circle = self.loop(self.words(c, self.mid), 7)
    def ask():
      self.start(c)
      self.stroke(c, circle)
      self.chip(c, 'ready')
      c.eval("""{ if (!window.slow) { const paint = LyraScreenPaint; window.LyraScreenPaint = (...a) => new Promise(r => setTimeout(r, slow)).then(() => paint(...a)); } window.slow = 500; } true""")
      self.press(c, '.sc-ask')
      self.assertEqual(self.chip(c, 'sending'), 'Sending to Iris…')
    for way, then in (('#screen-capsule .sc-clear', ['hint', 'Circle or underline what you mean×']), ('Undo', ['hint', 'Circle or underline what you mean×']), ('Escape', None)):
      with self.subTest(way=way):
        ask()
        if way == 'Escape':
          self.key(c, 'Escape', 'Escape', 27)
        elif way == 'Undo':
          self.key(c, 'z', 'KeyZ', 90, 2)
        else:
          self.press(c, way)
        self.assertEqual((c.eval(CHIP), c.eval(MARKS)), (then, []))
        time.sleep(.9)
        self.assertEqual((c.eval(CHIP), c.eval(SENT)), (then, []))
        if then:
          self.key(c, 'Escape', 'Escape', 27)
        self.assertFalse(c.eval('!!q("#screen-chalk")'))
    # Once it is on its way it cannot be taken back, and the page says so. After Stop the server gives it to nobody.
    for stop in (False, True):
      with self.subTest(stop=stop):
        c.eval('sim.late.capture = { ms: 700, early: true }; true')
        ask()
        self.wait(c, f'{SENT}.length === {1 + stop}')
        self.press(c, '#screen-capsule .sc-stop') if stop else self.key(c, 'Escape', 'Escape', 27)
        self.assertEqual((c.eval(CHIP), c.eval(MARKS)), (None, []))
        time.sleep(1)
        self.assertEqual(c.eval(CHIP), None if stop else ['sent', 'Sent. Iris answers in your chat.×'])
    self.assertFalse(c.eval('!!q("#screen-chalk")'))
    self.grant(c)                                                              # and while it is painted
    c.eval('sim.late = {}; true')
    ask()
    self.press(c, '#screen-capsule .sc-stop')
    time.sleep(.9)
    self.assertEqual((c.eval(CHIP), c.eval(SENT + '.length'), c.eval('!!q("#screen-chalk")')), (None, 2, False))
    self.calm(c)

  def test_one_question_and_one_escape(self):
    """A second press while a slow widget is still asked sends nothing twice. Escape is for what can be seen: not for a circle on another page."""
    deck = self.widget(DECK, 'Leaves')
    c = self.page()
    self.grant(c)
    time.sleep(.3)
    self.start(c)
    self.stroke(c, self.loop(self.words(c, self.mid), 7))
    self.chip(c, 'ready')
    self.press(c, '#screen-capsule .sc-pen')
    c.eval('void openCalendar()')
    self.wait(c, "!!q('dialog.calendar') && " + CHIP + ' === null')
    time.sleep(.6)
    self.key(c, 'Escape', 'Escape', 27)
    self.wait(c, "!q('dialog.calendar')", 2)
    self.assertEqual(self.chip(c, 'ready'), 'You circledExplain → IrisUndo×')
    self.key(c, 'Escape', 'Escape', 27)
    self.assertEqual((c.eval(CHIP), c.eval(MARKS)), (None, []))
    time.sleep(2.7)
    self.opened(c, deck)
    self.start(c)
    self.stroke(c, self.loop(dict(left=60, top=120, right=400, bottom=300)))
    self.chip(c, 'ready')
    c.eval('{ const real = widgetsUI.agentViews; widgetsUI.agentViews = (card, ask) => new Promise(r => setTimeout(r, 500)).then(() => real(card, ask)); } true')
    for _ in range(2):
      self.press(c, '.sc-ask')
      time.sleep(.1)
    self.chip(c, 'sent')
    time.sleep(1)
    self.assertEqual(c.eval(SENT + '.length'), 1)
    # The pen can be put away meanwhile. The chip goes on saying that it is on its way.
    self.start(c)
    self.stroke(c, self.loop(dict(left=60, top=120, right=400, bottom=300)))
    self.chip(c, 'ready')
    c.eval('sim.late.capture = { ms: 700 }; true')
    self.press(c, '.sc-ask')
    self.chip(c, 'sending')
    self.press(c, '#screen-capsule .sc-pen')
    self.assertEqual((c.eval(CHIP), c.eval('q("#screen-chalk").classList.contains("is-pen")')), (['sending', 'Sending to Iris…'], False))
    self.chip(c, 'sent')
    self.calm(c)

  def test_what_is_never_part_of_it(self):
    """The message box, a decision card, a page the agent may not see, a widget with a file of the Owner's open."""
    card = self.api(self.author, 'POST', self.chat + '/messages', {'body': page.CARD})['message']['id']
    c = self.page()
    self.grant(c)
    self.wait(c, '!!q(".md-q [role=radio]")')
    self.start(c)
    zone, box = c.eval('place(".md-q")'), c.eval('place("#composer")')
    self.assertGreater(box['top'], zone['bottom'] + 60)
    around = lambda l, t, r, b: [(l + (r - l) * i / 9, t) for i in range(9)] + [(r, t + (b - t) * i / 9) for i in range(9)] + [(r - (r - l) * i / 9, b) for i in range(9)] + [(l, b - (b - t) * i / 9) for i in range(10)]
    shut = 'There is a field or a button in it that agents never see. Circle less.'
    for name, points, words in (
        ('a decision card', around(zone['left'] - 9, zone['top'] - 9, zone['right'] + 9, zone['bottom'] + 9), shut),
        ('only its question', around(zone['left'] - 9, zone['top'] - 9, zone['left'] + 240, zone['top'] + 40), shut),
      ('the message box', around(box['left'] + 60, zone['top'] - 30, box['left'] + 300, box['top'] + 40), shut),
        ('an empty place', around(400, 400, 460, 450), 'Nothing here can be shown to Iris.')):
      with self.subTest(name):
        self.stroke(c, points)
        self.chip(c, 'ready')
        self.press(c, '.sc-ask')
        self.assertEqual(self.chip(c, 'no'), words + '×')
        self.press(c, '.sc-chip .sc-x')
        self.assertEqual(c.eval(MARKS), [])
        self.start(c)
    self.assertEqual(c.eval(SENT), [])
    # The next circle takes the place of a refused one.
    self.stroke(c, around(zone['left'] - 9, zone['top'] - 9, zone['left'] + 240, zone['top'] + 40))
    self.chip(c, 'ready')
    self.press(c, '.sc-ask')
    self.chip(c, 'no')
    self.stroke(c, self.loop(self.words(c, self.mid)))
    self.chip(c, 'ready')
    self.assertEqual(len(c.eval(MARKS)), 1)
    self.press(c, '.sc-chip .sc-x')
    # Pages no agent may see: the pen goes away with the page, and Draw says why it stays away.
    self.guest('Mira')
    mira = self.app.db.one("SELECT id FROM principals WHERE display_name LIKE 'mira%'")[0]
    human = self.api(self.own, 'POST', 'messages', {'to': mira, 'body': 'Between us'})['message']['conversation_id']
    back = f'setTab("chats"); openConv({self.cid}, {{passive: true}})'
    for name, go, there in (('human chat', f'openConv({human}, {{passive: true}})', f'S.msgsConvId === {human}'), ('Senate', 'setTab("senate")', 'currentTab() === "senate"'),
                            ('password', """document.body.append(window.pw = h('dialog', {}, h('input', {type: 'password'}))); pw.showModal()""", 'pw.open')):
      with self.subTest(name):
        self.start(c)
        self.stroke(c, self.loop(self.words(c, self.mid)))
        self.chip(c, 'ready')
        self.press(c, '#screen-capsule .sc-pen')
        self.start(c)
        c.eval(f'void (() => {{ {go} }})()')
        self.wait(c, there)
        self.wait(c, f'!q("#screen-chalk")?.classList.contains("is-pen") && {CHIP} === null')
        self.assertTrue(c.eval(f'{MARKS}.every(m => m.gone)'))
        c.eval('document.querySelectorAll(".toasts > *").forEach(e => e.remove()); true')
        self.press(c, '#screen-capsule .sc-pen')
        self.wait(c, '!!q(".toasts > *")')
        self.assertIn('Nothing on this page can be shown to Iris.', c.eval('q(".toasts").textContent'))
        self.assertFalse(c.eval('!!q("#screen-chalk.is-pen")'))
        c.eval(f'void (() => {{ document.querySelectorAll("dialog[open]").forEach(d => d.close()); {back} }})()')
        self.wait(c, f'S.msgsConvId === {self.cid} && {CHIP}?.[0] === "ready"')   # still there, on its own page
        self.key(c, 'Escape', 'Escape', 27)
        self.assertEqual(c.eval(MARKS), [])
    self.assertEqual(c.eval(SENT), [])
    self.assertIsNotNone(card)
    self.calm(c)

  def test_in_the_calendar_only_the_entry_that_is_open(self):
    day = time.strftime('%Y-%m-%d', time.localtime(time.time() + 86400))
    walk, doctor = [self.api(self.own, 'POST', 'calendar/entries', dict(day_date=day, title=title, locked=locked, start_minute=start,
                             end_minute=start + 60, timezone='UTC'), 201)['entry']['id'] for title, locked, start in (('Walk along the ditch', False, 600), ('Doctor', True, 675))]
    c = self.page()
    self.grant(c)
    block = 'dialog.calendar .cal-b[data-id="{}"]'.format
    c.eval('void openCalendar()')
    self.wait(c, f"!!q('{block(walk)}') && !!q('{block(doctor)}')")
    c.eval(f"q('{block(doctor)}').scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.6)
    def ask(state, *places):
      self.start(c)
      r = [c.eval(f"place('{p}')") for p in places]
      self.stroke(c, self.loop(dict(left=min(x['left'] for x in r), top=min(x['top'] for x in r), right=max(x['right'] for x in r), bottom=max(x['bottom'] for x in r)), 8))
      self.chip(c, 'ready')
      self.press(c, '.sc-ask')
      said = self.chip(c, state)
      if state == 'no':
        self.key(c, 'Escape', 'Escape', 27)
      return said
    self.assertEqual(ask('no', block(walk), block(doctor)), 'Open an entry first, then circle something in it.×')
    self.press(c, block(walk))
    self.wait(c, "!!q('dialog.calendar .cal-slip')")
    time.sleep(.4)
    self.assertEqual(ask('no', block(doctor)), 'Circle something in the entry that is open.×')
    self.assertEqual(c.eval(SENT), [])
    ask('sent', block(walk), block(doctor), 'dialog.calendar .cal-slip')           # around all of it: only the card of that entry goes
    asked, card = c.eval(SENT)[0], c.eval("place('dialog.calendar .cal-slip')")
    self.assertEqual((asked['page']['at'], asked['page']['entry_id'], [x['id'] for x in asked['page']['elements']]), ('calendar', walk, [f'e:{walk}']))
    x, y, w, h = asked['bounds']
    self.assertTrue(card['left'] - 1 <= 1440 * x and 1440 * (x + w) <= card['right'] + 1 and card['top'] - 1 <= 900 * y and 900 * (y + h) <= card['bottom'] + 1, (asked['bounds'], card))
    self.assertIn('Walk along the ditch', asked['quote'])
    self.assertNotIn('Doctor', asked['quote'])
    self.press(c, block(doctor))                                              # a locked one: the whole page is private
    self.wait(c, 'LyraCalendar.page()?.at === "private"')
    c.eval('document.querySelectorAll(".toasts > *").forEach(e => e.remove()); true')
    self.press(c, '#screen-capsule .sc-pen')
    self.wait(c, '!!q(".toasts > *")')
    self.assertFalse(c.eval('!!q("#screen-chalk.is-pen")'))
    self.calm(c)

  def test_what_goes_is_short_and_still_true(self):
    """Two widgets are two questions. A page that moves while the picture is painted sends nothing. The words are plain and few."""
    long = 'Leaves <b>of</b> the \N{LEAF FLUTTERING IN WIND} ditch, wet all year. ' * 24
    one, two = self.widget(KEEPER, 'Keeper'), self.widget(DECK, 'Leaves')
    mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': long})['message']['id']
    for i in range(12):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}'})
    c = self.page()
    self.grant(c)
    c.eval(f"msgNode({two}).scrollIntoView({{ block: 'center' }}); true")
    self.wait(c, f"q('{self.card(one)}')?._lw?.ready && q('{self.card(two)}')?._lw?.ready")
    c.eval(f"msgNode({two}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.4)
    a, b = [c.eval(f"place('{self.card(x)} iframe')") for x in (one, two)]
    self.start(c)
    self.stroke(c, self.loop(dict(left=a['left'] + 30, right=a['left'] + 330, top=a['bottom'] - 70, bottom=b['top'] + 70), 0))
    self.chip(c, 'ready')
    self.press(c, '.sc-ask')
    self.assertEqual(self.chip(c, 'no'), 'Circle one widget at a time.×')
    self.press(c, '.sc-chip .sc-x')
    c.eval(f"msgNode({mid}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.4)
    self.start(c)
    self.stroke(c, self.loop(self.words(c, mid), 30))
    self.chip(c, 'ready')
    c.eval("""{ const real = LyraScreenPaint; LyraScreenPaint = async x => { window.skipped = x.skip; LyraScreenPaint = real; $('messages').scrollTop -= 40; await frame(); return real(x); }; } true""")
    self.press(c, '.sc-ask')
    self.assertEqual(self.chip(c, 'again'), 'The page has moved meanwhile.Try again×')
    self.assertEqual(c.eval(SENT), [])
    self.assertTrue(all(x in c.eval('skipped') for x in ('.md-q', 'form', 'input', 'textarea', '#screen-chalk')))
    # Scrolled half away, it waits until all of it can be seen again.
    self.press(c, '#screen-capsule .sc-pen')
    top, pane, (_, above, _, below) = c.eval('$("messages").scrollTop'), c.eval('place("#messages")'), c.eval(MARKS)[0]['at']
    half = (above + below) / 2
    for by, words in ((half - pane['bottom'], 'Scroll until all of it can be seen.'), (half - pane['top'], 'Scroll until all of it can be seen.'),
                      (-2000, 'Go back to what you have circled first.'), (30, None)):
      c.eval(f'$("messages").scrollTop = {top + by}; frame().then(frame).then(frame).then(frame)')
      if words:
        self.press(c, '.sc-ask')
        self.wait(c, f'{CHIP}?.[1] === {json.dumps(words + "Try again×")}', 3)
    self.assertEqual(c.eval(SENT), [])
    self.press(c, '.sc-ask')
    self.chip(c, 'sent')
    asked = c.eval(SENT)[0]
    self.assertIn('Leaves ‹b›of‹/b› the ditch, wet all year. Leaves', asked['quote'])
    self.assertTrue(400 < len(asked['quote']) <= 480 and asked['quote'].isprintable() and '<' not in asked['quote'], asked['quote'])
    self.calm(c)

  def test_when_the_server_says_no(self):
    c = self.page()
    self.grant(c)
    time.sleep(.3)
    said = {}
    for status in (409, 429, 422, 503, 0):
      c.eval(f'sim.refuse = {status}; sim.down = {json.dumps(not status)}; true')
      self.start(c)
      self.stroke(c, self.loop(self.words(c, self.mid), 7))
      self.chip(c, 'ready')
      self.press(c, '.sc-ask')
      self.wait(c, f'["again", "no"].includes({CHIP}?.[0])')
      said[status] = c.eval(CHIP)
      if status == 409:                                                       # "Try again" sends the same circle once more, for the grant as it is now
        self.wait(c, 'sim.calls.at(-1).op === "status"')
        c.eval('sim.refuse = 0; true')
        self.press(c, '.sc-ask')
        self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
      self.press(c, '.sc-chip .sc-x')
      self.wait(c, f'{CHIP} === null')
      c.eval('LyraScreen && tap("#screen-capsule .sc-clear"); true')
    self.assertEqual(said, {
      409: ['again', 'This did not reach Lyra.Try again×'], 429: ['again', 'Iris has not looked at the last ones yet.Try again×'],
      422: ['no', 'Nothing here can be shown to Iris.×'], 503: ['no', 'This server cannot take pictures.×'], 0: ['again', 'This did not reach Lyra.Try again×']})

  def test_with_a_finger_on_a_phone(self):
    for i in range(8):
      self.api(self.author, 'POST', self.chat + '/messages', {'body': f'Entry {i}: the leaves by the ditch are longer again.'})
    c = self.page(True, 'dark')
    self.grant(c)
    time.sleep(.3)
    self.start(c)
    self.assertEqual(self.chip(c, 'hint'), 'Circle or underline what you mean×')
    mid = c.eval('S.msgs.at(-3).id')
    c.eval("window.taken = []; addEventListener('touchstart', e => taken.push([e.target.className || e.target.id, e.defaultPrevented])); true")
    self.stroke(c, self.loop(self.words(c, mid), 5), finger=True)
    self.assertEqual(self.chip(c, 'ready'), 'CircledAsk Iris to explainUndoClear')
    bar, composer = c.eval('place(".sc-chip")'), c.eval('place("#composer")')
    self.assertLessEqual(bar['bottom'], composer['top'])
    self.assertGreater(bar['top'], composer['top'] - 80)
    self.assertGreater(bar['width'], 340)
    self.assertTrue(c.eval('(e => e.scrollWidth <= e.clientWidth)(q(".sc-chip"))'))
    reach = c.eval("""[...document.querySelectorAll('.sc-chip button')].map(b => { const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
      let up = 0, down = 0; while (up < 40 && b.contains(document.elementFromPoint(x, y - up - 1))) up++; while (down < 40 && b.contains(document.elementFromPoint(x, y + down + 1))) down++;
      return [Math.round(r.width), up + down + 1]; })""")
    self.assertTrue(all(w >= 44 and h >= 43 for w, h in reach), reach)
    self.assertEqual(c.eval('$("messages").scrollTop + $("messages").clientHeight - $("messages").scrollHeight > -40'), True)   # drawing scrolls nothing
    x, y = c.eval('(r => [r.left + r.width / 2, r.top + r.height / 2])(place(".sc-ask"))')
    c.tap(x, y)                                                               # down and up in one go: two messages can become a long press
    self.wait(c, SENT + '.length === 1')
    self.assertEqual(c.eval(SENT)[0]['page']['message_ids'], [mid])
    self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
    # The stroke is no swipe to the browser. Chrome on Android, Windows and Linux would let that swallow the press right after it.
    self.assertEqual(c.eval('taken'), [['is-pen', True], ['sc-ask', False]])
    self.calm(c)


RICH = """<!doctype html><title>Rich</title><style>
  body { margin: 0; padding: 16px; font: 15px/1.5 system-ui, sans-serif; color: #223; background: linear-gradient(160deg, #f7fbff, #cfe0f4); } h1 { font: italic 700 26px Georgia, serif; margin: 0 0 10px; }
  .card { position: relative; display: inline-block; width: 200px; vertical-align: top; margin: 0 12px 12px 0; padding: 12px; background: #fff; border-radius: 12px; border: 1px solid #bcd; box-shadow: 0 0 0 3px #1f5fae33; }
  .card::before { content: ''; position: absolute; left: 0; top: 14px; bottom: 14px; width: 5px; background: #c2442f; } .half { opacity: .5; } s { color: #a33; } .left { border-left: 4px solid #2c7fb8; padding-left: 8px; }
  .tag { display: inline-block; padding: 1px 9px; border-radius: 9px; background: #1f5fae; color: #fff; font-size: 12px; text-transform: uppercase; letter-spacing: .08em; }
  .turn { display: inline-block; transform: rotate(-8deg); background: #fde68a; padding: 4px 10px; } td, th { border: 1px solid #9ab; padding: 3px 9px; } table { border-collapse: collapse; } input { display: block; width: 300px; height: 30px; }
  .over { position: relative; height: 60px; } .over i, .over b { position: absolute; left: 40px; top: 16px; width: 80px; height: 40px; background: #c2442fcc; } .over i { left: 0; top: 0; background: #2c7fb8; }</style>
  <h1>Notes on the ditch</h1><div class="card"><span class="tag">North</span><p>Seventy-one millimetres, <u>measured</u> twice, <s>not once</s>.</p><ul><li>wet</li><li>shaded</li></ul></div>
  <div class="card"><span class="turn">Turned</span><p class="half">Half as strong.</p><p class="left">With a line at the side of the words, over two rows.</p></div>
  <div class="card"><canvas id="c" width="352" height="200" style="width:176px;height:100px"></canvas><div class="over"><i></i><b></b></div><svg viewBox="0 0 90 30" width="176"><circle cx="15" cy="15" r="12" fill="#0a7"/><text x="34" y="20" font-size="14">Plot</text></svg></div>
  <table><tr><th>Meadow<th>Length<tr><td>North<td>71<tr><td>South<td>42</table><input id="i">
  <script>{ const x = c.getContext('2d'); x.fillStyle = '#e8f1fb'; x.fillRect(0, 0, 352, 200); x.strokeStyle = '#c2442f'; x.lineWidth = 5; x.beginPath(); for (let i = 0; i < 352; i += 4) x.lineTo(i, 100 + 60 * Math.sin(i / 30)); x.stroke(); }</script>"""
NOTE = '# Leaves\n\nThe **north** meadow has *longer* leaves, see [the plot](https://example.org) and `leaf.csv`:\n\n| Meadow | Length |\n|---|---|\n| North | 71 |\n| South | 42 |\n\n' \
       '- wet ground\n- shade\n\n> Measured twice.\n\n```python\nfor leaf in leaves:\n  print(leaf.length)\n```'
ALIKE = """window.alike = async (name, b64, [x, y, w, h]) => {                    // both at a third of their size: letters may be smoothed differently
    const bits = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), x => x.charCodeAt(0))], { type: 'image/png' }));
    const at = [x * innerWidth, y * innerHeight, w * innerWidth, h * innerHeight], W = Math.floor(at[2] / 3), H = Math.floor(at[3] / 3);
    const small = (from, ...part) => { const c = new OffscreenCanvas(W, H).getContext('2d'); c.imageSmoothingQuality = 'high'; c.drawImage(from, ...part, 0, 0, W, H); return c.getImageData(0, 0, W, H).data; };
    const A = small(bits, 0, 0, bits.width, bits.height), B = small(shots[name].canvas, ...at);
    let sum = 0, far = 0;
    for (let i = 0; i < A.length; i += 4) { const d = Math.abs(A[i] - B[i]) + Math.abs(A[i + 1] - B[i + 1]) + Math.abs(A[i + 2] - B[i + 2]); sum += d / 3; far += d > 90; }
    return [sum / (W * H), 100 * far / (W * H)]; }; true"""


class Picture(Hand, Stage3):
  def test_it_shows_what_the_page_shows(self):
    """It is painted anew, not captured, and yet it looks like the page: a message, a widget, in both themes and on a phone."""
    note = self.api(self.author, 'POST', self.chat + '/messages', {'body': NOTE})['message']['id']
    rich = self.widget(RICH, 'Rich')
    for mobile, theme in ((False, 'light'), (False, 'dark'), (True, 'light')):
      c = self.page(mobile, theme)
      self.grant(c)
      c.eval(ALIKE)
      for name, there in (('note', f'[data-msg-id="{note}"] .bubble'), ('widget', self.card(rich) + ' iframe')):
        with self.subTest(name, mobile=mobile, theme=theme):
          time.sleep(2.7)
          if name == 'note':
            c.eval(f"msgNode({note}).scrollIntoView({{ block: 'start' }}); true")
          else:
            self.opened(c, rich)
          time.sleep(.3)
          r = c.eval(f'place({json.dumps(there)})')
          l, t, e, b = r['left'] + 6, max(r['top'] + 6, 80), r['right'] - 6, min(r['bottom'] - 6, r['top'] + .7 * c.eval('innerHeight'))
          self.start(c)
          self.stroke(c, [(l + (e - l) * i / 9, t) for i in range(9)] + [(e, t + (b - t) * i / 9) for i in range(9)] + [(e - (e - l) * i / 9, b) for i in range(9)] + [(l, b - (b - t) * i / 9) for i in range(10)])
          self.chip(c, 'ready')
          c.eval("window.off = css('.sc-chip, .sc-x { visibility: hidden !important }'); true")
          self.shoot(c, 'real')
          sent = c.eval(SENT + '.length')
          c.eval('off(); tap(".sc-ask"); true')
          self.wait(c, f'{SENT}.length > {sent}')
          asked = c.eval(SENT)[-1]
          mean, far = c.eval(f'alike("real", "{asked["image_b64"]}", {asked["bounds"]})')
          self.assertLess(mean, 7, (mean, far))
          self.assertLess(far, 4, (mean, far))
          self.assertIn('Measured twice.' if name == 'note' else 'measured twice', asked['quote'])
          read = [asked['quote'].find(x) for x in (('Leaves', 'North', 'wet ground', 'Measured', 'for leaf') if name == 'note' else ('Seventy-one', 'Turned') + (() if mobile else ('Plot', 'Length')))]
          self.assertGreaterEqual(min(read), 0, asked['quote'])
          self.assertEqual(read, sorted(read), asked['quote'])                # in the order in which it is read, not painted
          self.assertNotIn('Reply', asked['quote'])
          self.assertNotIn('Iris', asked['quote'])                            # the words of the message, not its head
          self.chip(c, 'sent')
          c.eval('tap("#screen-capsule .sc-clear"); true')
      self.calm(c)
      c.close()

  def test_also_under_the_magnifier(self):
    mid = self.api(self.author, 'POST', self.chat + '/messages', {'body': '**North** meadow, see `leaf.csv`:\n\n| Meadow | Length |\n|---|---|\n| North | 71 |\n\nMeasured twice, by the ditch and on the hill.'})['message']['id']
    c = self.page()
    self.grant(c)
    for _ in range(4):
      c.send('Input.dispatchMouseEvent', dict(type='mouseWheel', x=900, y=200, deltaX=0, deltaY=-60, modifiers=4 if c.eval('IS_MAC') else 1))
      time.sleep(.1)
    self.wait(c, 'S.zoomScale > 1.5')
    time.sleep(1.3)
    r = c.eval(f"place('[data-msg-id=\"{mid}\"] .msg-body')")
    l, t, e, b = r['left'] - 4, r['top'] - 4, min(r['right'] + 4, c.eval('innerWidth') - 6), r['bottom'] + 4
    self.start(c)
    self.stroke(c, [(l + (e - l) * i / 9, t) for i in range(9)] + [(e, t + (b - t) * i / 9) for i in range(9)] + [(e - (e - l) * i / 9, b) for i in range(9)] + [(l, b - (b - t) * i / 9) for i in range(10)])
    self.chip(c, 'ready')
    c.eval("window.off = css('.sc-chip, .sc-x { visibility: hidden !important }'); true")
    self.shoot(c, 'real')
    c.eval('off(); tap(".sc-ask"); true')
    self.wait(c, f'{SENT}.length === 1')
    asked = c.eval(SENT)[0]
    # The words are as large as on the page: as much of it is dark.
    real, sent = c.eval("""(async (b64, [x, y, w, h]) => {
      const bits = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), x => x.charCodeAt(0))], { type: 'image/png' })), size = [x * innerWidth, y * innerHeight, w * innerWidth, h * innerHeight].map(Math.round);
      const dark = (from, ...part) => { const c = new OffscreenCanvas(size[2], size[3]).getContext('2d'); c.drawImage(from, ...part, 0, 0, size[2], size[3]);
        const { data } = c.getImageData(0, 0, size[2], size[3]); let n = 0; for (let i = 0; i < data.length; i += 4) n += data[i] + data[i + 1] + data[i + 2] < 250; return n; };
      return [dark(shots.real.canvas, ...size), dark(bits, 0, 0, bits.width, bits.height)]; })""" + f'("{asked["image_b64"]}", {asked["bounds"]})')
    self.assertGreater(real, 1000)
    self.assertLess(abs(sent / real - 1), .2, (real, sent))
    self.calm(c)

  def test_it_holds_nothing_else(self):
    """Not what is typed, not what lies over it, not the message beside it, nothing of a page with a password field."""
    card = self.api(self.author, 'POST', self.chat + '/messages', {'body': 'Before the question.\n\n' + page.CARD})['message']['id']
    form = self.widget('<!doctype html><title>Form</title><body style="margin:0;background:#fff"><p>Name</p><input id="i"><textarea id="t"></textarea><p id="rich" contenteditable></p><select><option>One<option selected>Two</select><input id="p" type="password" hidden>', 'Form')
    c = self.page()
    self.grant(c)
    self.wait(c, f"q('{self.card(form)}')?._lw?.ready && !!q('.md-q [role=radio]')")
    c.eval("MOD.lazy.load('screen-pen').then(() => true)")
    c.eval(f"q('{self.card(form)}').scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.3)
    get = f"""(async () => {{ const got = await widgetsUI.agentPicture(q('{self.card(form)}'), String(LyraScreenPaint), {{ crop: {{ left: 0, top: 0, right: 400, bottom: 200 }}, width: 400, height: 200,
      base: '#fff', loops: [[[0, 0], [400, 0], [400, 200], [0, 200]]] }}); return got && [btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.digest('SHA-256', got.pixels)))), got.quote]; }})()"""
    empty = c.eval(get)
    self.assertEqual(empty[1], 'Name')
    self.in_frame(c, 'Form', "i.value = 'My own words'; t.value = 'Three more of them'; true")
    self.assertEqual(c.eval(get), empty)
    self.in_frame(c, 'Form', "document.querySelector('select').value = 'One'; true")
    self.assertNotEqual(c.eval(get)[0], empty[0])                              # a menu is no secret: its word is painted
    self.in_frame(c, 'Form', 'p.hidden = false; true')
    self.assertIsNone(c.eval(get))
    # On the board: the given elements alone, and of those no field, no form and no decision card.
    paint = f"""(async skip => {{ const root = msgNode({card}), crop = place('[data-msg-id="{card}"]'), quiz = place('.md-q');
      document.body.append(window.over = h('div', {{ style: 'position:fixed;inset:0;background:magenta;z-index:99999' }}));
      const {{ canvas, quote }} = await LyraScreenPaint({{ roots: [{{ el: root }}], crop, width: Math.round(crop.width), height: Math.round(crop.height), base: '#fff', skip,
        loops: [[[crop.left, crop.top], [crop.right, crop.top], [crop.right, crop.bottom], [crop.left, crop.bottom]]] }});
      over.remove();
      const all = [...canvas.getContext('2d').getImageData(Math.ceil(quiz.left - crop.left) + 1, Math.ceil(quiz.top - crop.top) + 1, Math.floor(quiz.width) - 2, Math.floor(quiz.height) - 2).data], colors = new Set();
      for (let i = 0; i < all.length; i += 4) colors.add(all.slice(i, i + 3).join());
      return [colors.size, quote.includes('Monday'), quote.includes('Before the question'), colors.has('255,0,255')]; }})"""
    self.assertEqual(c.eval(paint + "('.md-q')"), [1, False, True, False])
    shown = c.eval(paint + "('')")
    self.assertEqual((shown[0] > 5, shown[1:]), (True, [True, True, False]))   # the same without that rule: the test would see it
    self.calm(c)


class Flagships(Hand, e2e.OneGrant):
  """Both against the real server: what the page says there has to be accepted, and what the Owner circles has to arrive."""
  press, key = page.LivePage.press, page.LivePage.key

  def deck(self):
    return self.api(self.author, 'POST', self.chat + '/widgets', {'html': DECK, 'mode': 'static', 'title': 'Leaves', 'summary': 'Leaves', 'height_hint': 300}, 201)['message']['id']

  def open_figure(self, deck):
    return self.tool('run', run_id='open_1', steps=[dict(op='go', target=dict(kind='widget', message_id=deck)),
                     dict(op='widget_nav', widget=dict(conv_id=self.cid, msg_id=deck, verb='go', view_id='S2T1')), dict(op='arrange', panel='sidebar', state='closed')])

  def test_1_one_permission_and_one_run(self):
    deck = self.deck()
    c = self.page()
    self.allow(c)
    time.sleep(e2e.REST)
    since = time.time()
    r = self.tool('run', run_id='walk_1', steps=[
      dict(op='go', target=dict(kind='widget', message_id=deck)),
      dict(op='widget_nav', widget=dict(conv_id=self.cid, msg_id=deck, verb='go', view_id='S2T1')),
      dict(op='arrange', panel='sidebar', state='closed'),
      dict(op='draw', mark=dict(kind='circle', anchor='fig-1', box=[.53, .13, .27, .3])),
      dict(op='draw', mark=dict(kind='arrow', anchor='fig-1', points=[[.81, .27], [.86, .2], [.9, .3]])),
      dict(op='draw', mark=dict(kind='callout', anchor='fig-1', at=[.9, .3], text='The north meadow has the longer leaves.')),
      dict(op='look')])
    self.assertEqual(r['status'], 'ok', r)
    self.assertEqual([x['status'] for x in r['results']], ['ok'] * 7, r)
    self.assertTrue({'S2', 'S2T1', 'fig-1'} <= {x['id'] for x in r['scene']['elements']}, r)
    self.assertLess(time.time() - since, 10)
    self.assertEqual([(m['note'], m['gone']) for m in c.eval(MARKS)], [(False, False), (False, False), (True, False)])
    time.sleep(1.1)                                                           # one call a second
    self.assertEqual(self.said('run', run_id='wipe_1', steps=[dict(op='clear_all')]), 'ok')
    self.assertEqual(c.eval(MARKS), [])
    self.calm(c)

  def collect(self):
    """What the agent gets: the first letter is about the permission itself."""
    for _ in range(3):
      m = self.claim(self.author)
      self.assertIsNotNone(m.get('message'), m)
      self.api(self.author, 'POST', f"deliveries/{m['lease_id']}/delivered", {})
      if m['message'].get('attachments'):
        status, data = self.author.call('GET', f"/api/v1/attachments/{m['message']['attachments'][0]['id']}")
        self.assertEqual((status, data[:4]), (200, b'\x89PNG'))
        return m['message'], json.loads(m['message']['body'].splitlines()[-1])
    self.fail('no picture came')

  @unittest.skipUnless(__import__('importlib.util').util.find_spec('PIL'), 'this server cannot take pictures without Pillow')
  def test_2_the_owner_asks_about_a_figure(self):
    deck = self.deck()
    for mobile in (False, True):
      with self.subTest(mobile=mobile):
        c = self.page(mobile)
        self.allow(c)
        time.sleep(e2e.REST)
        self.assertEqual(self.open_figure(deck)['status'], 'ok')
        c.eval(LOOK)
        r = c.eval(f"place('.lw-card[data-widget-mid=\"{deck}\"] iframe')")
        x, y = frames.Task351E2E.frame_eval(self, c, 'Leaves', "(r => [(r.left + r.right) / 2, r.top])([...document.querySelectorAll('text')].at(-1).getBoundingClientRect())")
        spot = dict(left=r['left'] + x - 80, right=r['left'] + x + 80, top=r['top'] + y - 90, bottom=r['top'] + y + 24)
        self.start(c)
        self.stroke(c, self.loop(spot, 0), finger=mobile)
        self.assertIn('Iris', self.chip(c, 'ready'))
        self.press(c, '.sc-ask')
        self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
        message, about = self.collect()
        self.assertEqual(self.api(self.own, 'GET', f"conversations/{message['conversation_id']}")['conversation']['kind'], 'owner_agent')
        self.assertEqual(about['path'], ['S2', 'S2T1', 'fig-1'])
        self.assertIn(f'w:{deck}', json.dumps(about['elements']))
        self.assertEqual(about['quote'], 'South meadow')
        self.calm(c)
        c.eval('tap("#screen-capsule .sc-stop"); true')
        self.until(lambda: self.app.screen.active is None)
        c.close()

  @unittest.skipUnless(__import__('importlib.util').util.find_spec('PIL'), 'this server cannot take pictures without Pillow')
  def test_3_and_about_a_message_or_a_widget_in_the_chat(self):
    deck = self.deck()
    c = self.page()
    self.allow(c)
    c.eval(LOOK)
    c.eval(f"msgNode({deck}).scrollIntoView({{ block: 'end' }}); true")
    self.wait(c, f"q('.lw-card[data-widget-mid=\"{deck}\"]')?._lw?.ready")
    time.sleep(e2e.REST)
    for name, where, quote in ((f'm:{self.mid}', self.words(c, self.mid), 'The field journal is ready.'),
                               (f'w:{deck}', c.eval(f"(r => ({{ left: r.left + 20, right: r.left + 380, top: r.top + 20, bottom: r.top + 110 }}))(place('.lw-card[data-widget-mid=\"{deck}\"] iframe'))"), 'Leaves of two meadows')):
      with self.subTest(name):
        self.start(c)
        self.stroke(c, self.loop(where, 6))
        self.chip(c, 'ready')
        self.press(c, '.sc-ask')
        self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
        _, about = self.collect()
        self.assertEqual(about['elements'], [name])
        self.assertIn(quote, about['quote'])
        self.press(c, '#screen-capsule .sc-clear')
    self.calm(c)

  @unittest.skipUnless(__import__('importlib.util').util.find_spec('PIL'), 'this server cannot take pictures without Pillow')
  def test_4_and_right_after_ending_a_run(self):
    # An ended run asks the agent to look again. The Owner's own circle does not wait for that.
    c = self.page()
    self.allow(c)
    c.eval(LOOK)
    c.send('Emulation.setEmulatedMedia', dict(features=[dict(name='prefers-reduced-motion', value='no-preference')]))
    time.sleep(e2e.REST)
    with ThreadPoolExecutor(1) as pool:
      run = pool.submit(self.tool, 'run', run_id='walk_1', steps=[dict(op='draw', mark=dict(kind='circle', box=[.2, .2, .5, .5])) for _ in range(6)])
      self.wait(c, f'{MARKS}.length > 0')
      self.press(c, '#messages', 300, 500)
      self.assertEqual((run.result()['status'], run.result()['blocked_reason']), ('interrupted', 'interrupted'))
    self.assertTrue(self.app.screen.active.lease.must_reobserve)
    self.start(c)
    self.stroke(c, self.loop(self.words(c, self.mid), 6))
    self.chip(c, 'ready')
    self.press(c, '.sc-ask')
    self.assertEqual(self.chip(c, 'sent'), 'Sent. Iris answers in your chat.×')
    self.assertEqual(self.collect()[1]['elements'], [f'm:{self.mid}'])
    self.assertEqual(self.said('run', run_id='walk_2', steps=[dict(op='clear_all')]), 'must_reobserve')
    self.calm(c)

  def test_5_without_the_switch_none_of_it_is_loaded(self):
    self.switch(False)
    deck = self.deck()
    c = self.page(live=False)
    c.eval(f"msgNode({deck}).scrollIntoView({{ block: 'center' }}); true")
    self.wait(c, f"q('.lw-card[data-widget-mid=\"{deck}\"]')?._lw?.ready")
    self.assertEqual(self.said('ask'), 'pending')
    self.wait(c, '!!q("[data-screen=allow]")')
    time.sleep(.7)
    c.eval('q("[data-screen=allow]").click(); true')
    self.wait(c, '!!q("[data-screen=stop]")')
    self.assertEqual(self.said('look'), 'chat')
    time.sleep(1)
    files = set(c.eval("performance.getEntriesByType('resource').map(r => r.name.split('/').pop().split('?')[0]).filter(n => /^screen-.*js$/.test(n))"))
    self.assertIn('screen-control.js', files)
    self.assertFalse(files & {f'screen-{n}.js' for n in ('live', 'capsule', 'scene', 'chalk', 'pen', 'paint')}, files)
    self.assertEqual(c.eval('[!!q("#screen-capsule"), !!q("#screen-chalk"), !!window.LyraScreenScene]'), [False] * 3)
    self.assertTrue(frames.Task351E2E.frame_eval(self, c, 'Leaves', '/native code/.test(setTimeout)'))
    self.calm(c)


for _name in dir(e2e.OneGrant):
  if _name.startswith('test_'):
    setattr(Flagships, _name, None)
