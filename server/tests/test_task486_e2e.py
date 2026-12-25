"""Task #486 end-to-end tests in real headless Chrome: five small repairs of the board and its widgets.

1. A quick drag or resize of a floating widget across a neighbor ends where the button was released, although the
   neighbor's frame took the moves. However a drag ends, no widget stays shielded from the pointer.
2. The comment count of an open widget: a late answer never replaces a newer one, a failed read is repeated, and the
   widget's own message brings what the reads could not.
3. "Clear saved data" in a widget's menu, only while the widget has some, with a question first.
4. "/task Some title" gives the text back when the task editor does not open.
5. The unread list does not open behind the quick switcher.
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

import test_task447_e2e as t447  # noqa: E402  (module imports: their TestCases do not run twice)
import test_task449_e2e as t449  # noqa: E402
import test_task454_e2e as t454  # noqa: E402
import test_task478_e2e as t478  # noqa: E402

J = json.dumps
CHROME = unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
SHIELD = """({ body: document.body.className.split(' ').filter((k) => /^is-lw-(tracking|dragging)$/.test(k)),
  frames: [...document.querySelectorAll('#widget-stage .lw-frame')].map((f) => getComputedStyle(f).pointerEvents) })"""
OPEN = {'body': [], 'frames': ['auto', 'auto']}


# === 1. Drags ===

@CHROME
class Task486DragE2E(unittest.TestCase):
  setUp = t447.Task447E2E.setUp
  widget = t447.Task447E2E.widget
  page = t447.Task447E2E.page
  settle = t447.Task447E2E.settle
  launch = t447.Task447E2E.launch
  open = t447.Task447E2E.open
  card = t447.Task447E2E.card
  float_at = t447.Task447E2E.float_at
  mouse = t447.Task447E2E.mouse
  tick = t447.Task447E2E.tick
  look = t447.Task447E2E.look
  grab = t447.Task447E2E.grab
  clean = t447.Task447E2E.clean

  def two(self):
    a, b = self.widget('One'), self.widget('Two')
    c = self.page()
    self.float_at(c, a, 520, 200, 360, 260)
    self.float_at(c, b, 900, 180, 420, 420)
    return c, a

  def quick(self, c, mid, part, dx, dy):
    """Press and move in one breath, before the shield can be drawn: the move lands on the neighbor's frame."""
    x, y = c.eval(f"(() => {{ const r = document.querySelector({J(self.card(mid) + ' ' + part)}).getBoundingClientRect(); return [r.left + Math.min(20, r.width / 2), r.top + r.height / 2]; }})()")
    self.mouse(c, 'mouseMoved', x, y)
    press = {'x': x, 'y': y, 'button': 'left', 'buttons': 1}
    c._browser.send_batch([('Input.dispatchMouseEvent', dict(press, type='mousePressed', clickCount=1)),
                           ('Input.dispatchMouseEvent', dict(press, type='mouseMoved', x=x + dx, y=y + dy))], session_id=c.session)
    self.tick(c)
    self.assertEqual(c.eval(SHIELD)['frames'], ['none', 'none'])
    self.mouse(c, 'mouseReleased', x + dx, y + dy)
    self.tick(c)

  def test_01_a_quick_drag_over_a_neighbor_lands_where_it_was_released(self):
    c, mid = self.two()
    for part, dx, dy, moved in (('.lw-grip', 300, 40, [0, 0, 300, 40]), ('.lw-grip', -40, 30, [0, 0, -40, 30]), ('.lw-title', 420, 150, [420, 150, 0, 0])):
      with self.subTest(part=part, dx=dx):
        c.eval(f"document.querySelector({J(self.card(mid))})._lw.floatRect = {{ x: 520, y: 200, w: 360, h: 260 }}, window.dispatchEvent(new Event('resize')), true")
        self.tick(c)
        before = self.look(c, mid)['at']
        self.quick(c, mid, part, dx, dy)
        now = self.look(c, mid)
        self.assertEqual([round(a - b) for a, b in zip(now['at'], before)], moved)
        self.assertEqual([round(now['saved'][k]) for k in 'xywh'], [round(now['placed'][k]) for k in 'xywh'])
        self.assertEqual(c.eval(SHIELD), OPEN)
    self.clean(c)

  def test_02_a_press_that_does_not_move_is_still_a_press(self):
    c, mid = self.two()
    before = self.look(c, mid)
    for part, dx, dy in (('.lw-title', 0, 0), ('.lw-title', 2, 2), ('.lw-grip', 0, 0)):
      with self.subTest(part=part, dx=dx):
        self.quick(c, mid, part, dx, dy)
        now = self.look(c, mid)
        self.assertEqual((now['at'], now['saved'], now['cls']), (before['at'], before['saved'], []))
        self.assertEqual(c.eval(SHIELD), OPEN)
    self.clean(c)

  def test_03_however_a_drag_ends_the_widgets_can_be_used_again(self):
    c, mid = self.two()
    lw = f'document.querySelector({J(self.card(mid))})._lw'
    c.eval("window.addEventListener('pointerdown', (e) => { window.__pid = e.pointerId; }, true), true")

    def escape():
      for kind in ('keyDown', 'keyUp'):
        c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    # How it ends, and whether the widget keeps the place it reached (an Escape gives the old one back: Task #390).
    ends = (('release', lambda x, y: self.mouse(c, 'mouseReleased', x, y), True), ('Escape', lambda x, y: escape(), False),
            ('blur', lambda x, y: c.eval("window.dispatchEvent(new Event('blur')), true"), True),
            ('pointercancel', lambda x, y: c.eval("window.dispatchEvent(new PointerEvent('pointercancel', { pointerId: __pid })), true"), True))
    for name, end, keeps in ends:
      for moves in (0, 1):
        with self.subTest(end=name, moves=moves):
          before = self.look(c, mid)['at']
          x, y = self.grab(c, mid, '.lw-title')
          if moves:
            self.mouse(c, 'mouseMoved', x + 25, y + 15)
            self.tick(c)
          self.assertEqual(c.eval(SHIELD), {'body': ['is-lw-tracking', 'is-lw-dragging'][:moves + 1], 'frames': ['none', 'none']})
          end(x + 25 * moves, y + 15 * moves)
          self.tick(c)
          self.assertEqual(c.eval(SHIELD), OPEN)
          self.mouse(c, 'mouseReleased', x + 25 * moves, y + 15 * moves)
          self.tick(c)
          moved = [25, 15] if moves and keeps else [0, 0]
          self.assertEqual([round(a - b) for a, b in zip(self.look(c, mid)['at'], before)][:2], moved)
    self.clean(c)
    # A fault in the middle of a drag (here on purpose) does not leave every widget dead.
    x, y = self.grab(c, mid, '.lw-title')
    c.eval(f"(() => {{ const W = {lw}, r = W.floatRect; Object.defineProperty(W, 'floatRect', {{ configurable: true, get: () => r, set() {{ throw new Error('on purpose'); }} }}); }})()")
    self.mouse(c, 'mouseMoved', x + 30, y + 10)
    self.tick(c)
    self.mouse(c, 'mouseReleased', x + 30, y + 10)
    self.tick(c)
    self.assertEqual(c.eval(SHIELD), OPEN)
    # The widget is closed while it is dragged.
    c.eval(f"delete {lw}.floatRect, true")
    c.eval(f"{lw}.floatRect = {{ x: 520, y: 200, w: 360, h: 260 }}, true")
    x, y = self.grab(c, mid, '.lw-title')
    self.mouse(c, 'mouseMoved', x + 30, y + 10)
    c.eval(f"widgetsUI.closeRuntime('local:{mid}'), true")
    self.tick(c)
    self.assertEqual(c.eval(SHIELD), {'body': [], 'frames': ['auto']})


# === 2. Comment counts ===

@CHROME
class Task486CommentCountE2E(unittest.TestCase):
  setUpClass = t449.Task449E2E.__dict__['setUpClass']
  setUp = t449.Task449E2E.setUp
  _widget = t449.Task449E2E._widget
  _page = t449.Task449E2E._page
  _float = t449.Task449E2E._float
  _clean = t449.Task449E2E._clean

  def note(self, mid, text='A note'):
    return self.owner.call('POST', f'/api/v1/messages/{mid}/comments', {'quote_text': 'Second line', 'anchor_kind': 'widget', 'body': text})['thread']['id']

  def begin(self, away=True):
    """A floating widget with one comment, and another chat open: only the widget's own reads keep its count."""
    mid = self._widget()
    self.note(mid)
    c = self._page()
    self._float(c, mid)
    self.shows(c, mid, 1)
    if away:
      self.go(c, self.other_cid)
    return c, mid

  def go(self, c, cid):
    c.eval(f'openConv({cid}), true')
    c.wait_for(f'S.conv?.id === {cid} && S.msgsConvId === {cid}', timeout=8)

  def count(self, c, mid):
    return c.eval(f"(() => {{ const W = document.querySelector('.lw-card[data-widget-mid=\"{mid}\"]')._lw; return W.commentBtn.hidden ? 0 : Number(W.commentNum.textContent); }})()")

  def shows(self, c, mid, n, timeout=6):
    end = time.monotonic() + timeout
    while self.count(c, mid) != n and time.monotonic() < end:
      time.sleep(.05)
    self.assertEqual(self.count(c, mid), n)

  def reads(self, c, n):
    c.wait_for(f'__reads.length === {n}', timeout=6)

  def test_01_a_late_answer_never_replaces_a_newer_one(self):
    c, mid = self.begin()
    # The next answer is taken from the server now and handed over later.
    c.eval("""(() => { const real = window.fetch; let n = 0;
      window.fetch = function (u) { const p = real.apply(this, arguments);
        if (!/around=\\d+&limit=1$/.test(String(u?.url || u)) || ++n > 1) return p;
        return p.then((r) => r.clone().text().then(() => { window.__held = true; return new Promise((go) => { window.__late = () => go(r); }); })); }; return true; })()""")
    self.note(mid)
    c.wait_for('window.__held === true', timeout=6)
    tid = self.note(mid)
    self.shows(c, mid, 3)
    c.eval('__late(), true')
    c.eval('new Promise((r) => setTimeout(r, 300))')
    self.assertEqual(self.count(c, mid), 3)
    self.owner.call('PATCH', f'/api/v1/comments/{tid}', {'dismissed': True})
    self.shows(c, mid, 2)
    self._clean(c)

  def test_02_a_failed_read_is_repeated_and_a_refused_one_is_not(self):
    c, mid = self.begin()
    c.eval("__mode = 'fail', true")
    self.note(mid)
    self.reads(c, 1)
    self.assertEqual(self.count(c, mid), 1)
    c.eval("__mode = 'ok', true")
    self.shows(c, mid, 2)                                      # nothing else happened: the widget asked again by itself
    self.reads(c, 2)
    # Refused: asking again would not change the answer.
    c.eval("""(() => { const real = window.fetch; window.__no = 0; window.fetch = function (u) {
      if (!/around=\\d+&limit=1$/.test(String(u?.url || u))) return real.apply(this, arguments);
      window.__no += 1;
      return Promise.resolve(new Response('{"error":"forbidden","message":"No"}', { status: 403, headers: { 'Content-Type': 'application/json' } })); }; return true; })()""")
    self.note(mid)
    c.wait_for('__no === 1', timeout=6)
    c.eval('new Promise((r) => setTimeout(r, 2200))')
    self.assertEqual(c.eval('__no'), 1)
    self._clean(c)

  def test_03_a_widget_reloaded_during_a_read_keeps_the_answer(self):
    c, mid = self.begin()
    c.eval("__mode = 'hold', true")
    self.note(mid)
    self.reads(c, 1)
    c.eval(f"document.querySelector('.lw-card[data-widget-mid=\"{mid}\"] .lw-tool[aria-label=\"Reload widget\"]').click(), true")
    c.wait_for(f"document.querySelector('.lw-card[data-widget-mid=\"{mid}\"]').dataset.state === 'ready'", timeout=8)
    c.eval("__mode = 'ok', __release(), true")
    self.shows(c, mid, 2)
    self._clean(c)

  def test_04_the_message_in_the_chat_brings_what_no_read_could(self):
    c, mid = self.begin()
    c.eval("__mode = 'fail', true")
    self.note(mid)
    self.reads(c, 1)
    self.assertEqual(self.count(c, mid), 1)
    self.go(c, self.cid)
    self.shows(c, mid, 2)
    self._clean(c)

  def test_05_a_comment_made_during_a_read_stays(self):
    c, mid = self.begin(away=False)
    lw = f"document.querySelector('.lw-card[data-widget-mid=\"{mid}\"]')._lw"
    c.eval("""(() => { const real = window.fetch; let n = 0;
      window.fetch = function (u) { const p = real.apply(this, arguments);
        if (!/around=\\d+&limit=1$/.test(String(u?.url || u)) || ++n > 1) return p;
        return p.then((r) => r.clone().text().then(() => { window.__held = true; return new Promise((go) => { window.__late = () => go(r); }); })); }; return true; })()""")
    # The read is answered before the new comment exists, and the chat's own window tells the widget about that comment.
    c.eval(f"widgetsUI.onEvent('comment', {{ parent_message_id: {mid} }}, 'local'), true")
    c.wait_for('window.__held === true', timeout=6)
    c.eval("(() => { const real = window.fetch; window.fetch = function (u) { return /around=\\d+&limit=1$/.test(String(u?.url || u)) ? new Promise(() => {}) : real.apply(this, arguments); }; return true; })()")
    self.note(mid)
    self.shows(c, mid, 2)
    c.eval('__late(), true')
    c.eval('new Promise((r) => setTimeout(r, 300))')
    self.assertEqual(c.eval(f'{lw}.commentThreads.length'), 2)
    self.assertEqual(self.count(c, mid), 2)


# === 3. Saved data ===

# Keeps its best score in memory and saves it again whenever it can, also on its way out.
STUBBORN = t454.GAME.replace('window.__boot.then(', """let best = null;
  window.play = (n) => { best = n; return st.set('best', n); };
  setInterval(() => { if (best !== null) st.set('best', best); }, 50);
  window.addEventListener('pagehide', () => { if (best !== null) st.set('best', best); });
  window.__boot.then(""")


@CHROME
class Task486SavedDataE2E(unittest.TestCase):
  page = t454.Task454E2E.page
  open_conv = t454.Task454E2E.open_conv
  card = t454.Task454E2E.card
  ready = t454.Task454E2E.ready
  show = t454.Task454E2E.show
  frame = t454.Task454E2E.frame
  until = t454.Task454E2E.until
  widget = t454.Task454E2E.widget
  click = t454.Task454E2E.click
  setUp = t454.Task454E2E.setUp
  key = t454.Task454E2E.key
  stored = t454.Task454E2E.stored
  seed_opfs_stubs = t454.Task454E2E.seed_opfs_stubs

  def menu(self, c, mid):
    """Open the widget's menu; its first rows, its height, and the rows under Details."""
    c.eval(f"""[...document.querySelectorAll({J(self.card(mid))} + ' .lw-head button')]
      .find((b) => b.getAttribute('aria-label') === 'More' && b.getClientRects().length).click(), true""")
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=4)
    rows = "[...document.querySelectorAll('.lw-menu .ctx-item')].filter((e) => e.getClientRects().length).map((e) => e.querySelector('.ctx-label').textContent)"
    first, height = c.eval(rows), c.eval("document.querySelector('.lw-menu').getBoundingClientRect().height")
    c.eval("document.querySelector('.lw-menu-details-btn').click(), true")
    return first, height, [r for r in c.eval(rows) if r not in first]

  def leave(self, c):
    c.eval("document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })), true")
    c.wait_for("!document.querySelector('.lw-menu')", timeout=3)

  def ask(self, c, mid):
    self.menu(c, mid)
    c.eval("document.querySelector('.lw-menu [data-lw-act=\"saved\"]').click(), true")
    c.wait_for("!!document.querySelector('dialog.alert-dialog[open]') && !document.querySelector('.lw-menu')", timeout=4)

  def press_key(self, c, key, code):
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', dict({'type': kind, 'key': key, 'code': key, 'windowsVirtualKeyCode': code},
                                            **({'text': '\r'} if key == 'Enter' and kind == 'keyDown' else {})))

  def test_01_only_a_widget_with_saved_data_offers_it_and_only_an_answer_clears(self):
    mid, other = self.widget(STUBBORN % 'Game', 'Game'), self.widget(t454.GAME % 'Other', 'Other')
    live = self.widget('<!doctype html><title>Live</title><p>x</p>', 'Live', mode='live', public={})
    c = self.page()
    self.show(c, live)
    self.assertNotIn('Clear saved data…', self.menu(c, live)[2])
    self.leave(c)
    self.show(c, other)
    self.frame(c, 'Other', "LyraWidget.storage.set('best', 7).then(() => 1)")
    self.show(c, mid)
    first, height, more = self.menu(c, mid)
    self.assertNotIn('Clear saved data…', more)
    self.leave(c)
    self.frame(c, 'Game', 'play(120).then(() => 1)')
    now, tall, more = self.menu(c, mid)
    self.assertEqual((now, tall), (first, height), 'the menu opens as compact as before')
    self.assertEqual(more[-1], 'Clear saved data…')
    self.leave(c)
    kept = {self.key(mid): {'best': 120}, self.key(other): {'best': 7}}

    # 1. The question is the board's own (Task #453) and starts on Cancel. Enter, Escape and a press outside keep the data.
    for way in ('Enter', 'Escape', 'outside'):
      with self.subTest(way=way):
        self.ask(c, mid)
        self.assertEqual(c.eval("""(() => { const d = document.querySelector('dialog.alert-dialog[open]');
          return [d.getAttribute('role'), d.querySelector('h2').textContent, document.activeElement.textContent]; })()"""),
                         ['alertdialog', "Clear Game's saved data?", 'Cancel'])
        if way == 'outside':
          time.sleep(.45)                                              # the second half of a double-click would not count
          for kind in ('mousePressed', 'mouseReleased'):
            c.send('Input.dispatchMouseEvent', {'type': kind, 'x': 4, 'y': 400, 'button': 'left', 'clickCount': 1})
        else:
          self.press_key(c, way, 13 if way == 'Enter' else 27)
        c.wait_for("!document.querySelector('dialog.alert-dialog')", timeout=3)
        self.assertEqual(self.stored(c), kept)
        self.assertEqual(self.frame(c, 'Game', 'best'), 120)          # the same run goes on

    # 2. The answer clears this widget's data and starts it again, so what it still held does not come back.
    self.ask(c, mid)
    self.press_key(c, 'ArrowRight', 39)
    self.assertEqual(c.eval("document.activeElement.textContent"), 'Clear saved data')
    self.press_key(c, 'Enter', 13)
    self.until(c, 'Game', "document.querySelector('#best').textContent", 'best null')
    c.wait_for("[...document.querySelectorAll('.toast')].some((t) => t.textContent.includes('Saved data cleared.'))", timeout=3)
    time.sleep(.3)
    self.assertEqual(self.stored(c), {self.key(other): {'best': 7}})
    self.assertEqual(self.frame(c, 'Game', 'best'), None)
    self.assertEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'More')
    self.assertNotIn('Clear saved data…', self.menu(c, mid)[2])
    self.leave(c)
    self.assertEqual(c.console_problems(), [])

  def test_02_phone_and_desktop_floating_and_in_full_view(self):
    mid = self.widget(STUBBORN % 'Game', 'Game')
    for width, height, view in ((390, 844, 'full'), (1280, 800, 'float'), (1280, 800, 'full')):
      with self.subTest(width=width, view=view):
        c = self.page(width, height)
        self.open_conv(c)
        k = J(self.card(mid))
        c.wait_for(f"!!document.querySelector({k})?._lw?.state", timeout=10)
        way = ' .lw-phone-card' if width < 640 else ' .lw-tool.float' if view == 'float' else ' .lw-tool[aria-label="Open full view"]'
        there = f"document.querySelector({k}).matches('{'.is-floating' if view == 'float' else '.is-expanded'}')"
        c.eval(f"document.querySelector({k} + {J(way)}).click(), true")
        c.wait_for(f"{there} && document.querySelector({k}).dataset.state === 'ready'", timeout=10)
        self.frame(c, 'Game', 'play(5).then(() => 1)')
        self.ask(c, mid)
        seen = c.eval("""(() => { const d = document.querySelector('dialog.alert-dialog[open]'), r = d.getBoundingClientRect();
          return { inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight,
            top: d.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)),
            buttons: [...d.querySelectorAll('.sheet-actions button')].map((b) => Math.round(b.getBoundingClientRect().height)),
            wide: d.scrollWidth > d.clientWidth + 1 }; })()""")
        self.assertEqual((seen['inside'], seen['top'], seen['wide']), (True, True, False), seen)
        self.assertTrue(all(h >= (44 if width < 640 else 30) for h in seen['buttons']), seen)
        c.eval("document.querySelector('dialog.alert-dialog[open] .danger').click(), true")
        self.until(c, 'Game', "document.querySelector('#best').textContent", 'best null')
        self.assertEqual(self.stored(c), {})
        self.assertTrue(c.eval(there), 'the widget stays where it was')
        c.close()


# === 4 and 5. Files that are still loading ===

@CHROME
class Task486LazyE2E(unittest.TestCase):
  setUpClass = t478.Task478E2E.__dict__['setUpClass']
  setUp = t478.Task478E2E.setUp
  open = t478.Task478E2E.open
  load = t478.Task478E2E.load
  hold = t478.Task478E2E.hold
  chat = t478.Task478E2E.chat
  point = t478.Task478E2E.point
  click = t478.Task478E2E.click
  menu = t478.Task478E2E.menu
  key = t478.Task478E2E.key
  shown = t478.Task478E2E.shown
  problems = t478.Task478E2E.problems
  TEXT = '/task Fix the budget table'

  def command(self, status=None):
    """Type the command and press Enter while the editor's file is held."""
    c = self.c
    go = self.hold('editor-shell.js', status)
    self.chat('Lecture notes v2')                              # a project's chat asks for the editor by itself
    go.wait()
    self.click('#compose-body')
    c.wait_for("!!document.getElementById('slash-list')", timeout=6)
    self.type(self.TEXT)
    c.wait_for("!$('slash-list').hidden", timeout=4)
    self.key('Enter', 13)
    c.wait_for("$('compose-body').value === ''", timeout=4)
    return go

  def type(self, text):
    for ch in text:
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ch, 'text': ch, 'unmodifiedText': ch})
      self.c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ch})

  def settle(self):
    self.c.eval('new Promise((r) => setTimeout(r, 250))')

  def test_01_a_title_comes_back_when_the_editor_does_not_load(self):
    c = self.open()
    sent = "S.msgs.filter((m) => /budget table/.test(m.body || '')).length"
    self.command(503)()
    c.wait_for(f"$('compose-body').value === {J(self.TEXT)}", timeout=6)
    c.wait_for("[...document.querySelectorAll('#toasts .toast.is-bad')].some((t) => t.textContent.includes('Try again'))", timeout=4)
    # The command is back too: Enter opens the editor and does not send the text to the chat.
    self.assertTrue(c.eval("!$('slash-list').hidden && document.activeElement === $('compose-body')"))
    self.key('Enter', 13)
    c.wait_for("$('task-dialog').open && !pendingEditor", timeout=10)
    self.assertEqual(c.eval("[$('tf-title').value, $('compose-body').value]"), ['Fix the budget table', ''])
    self.key('Escape', 27)                                     # closing the editor is a choice: nothing comes back
    c.wait_for("!$('task-dialog').open", timeout=4)
    self.settle()
    self.assertEqual(c.eval(f"[$('compose-body').value, {sent}]"), ['', 0])

  def test_02_the_title_goes_back_to_its_own_chat_and_never_over_newer_text(self):
    c = self.open()
    go = self.command(503)
    home = c.eval('S.conv.id')
    self.chat('Dario')
    go()
    self.settle()
    self.assertEqual(c.eval("$('compose-body').value"), '')
    self.chat('Lecture notes v2')
    self.assertEqual(c.eval("[S.conv.id, $('compose-body').value]"), [home, self.TEXT])
    # Newer text stays; the title is shown instead.
    c.eval("$('compose-body').value = '', $('compose-body').dispatchEvent(new Event('input', { bubbles: true })), true")
    self.chat('Gem')
    self.load()
    go = self.command(503)
    self.type('Hello')
    go()
    c.wait_for("[...document.querySelectorAll('#toasts .toast')].some((t) => t.textContent.includes('Fix the budget table'))", timeout=6)
    self.assertEqual(c.eval("$('compose-body').value"), 'Hello')
    # Newer text in the first chat, and another chat on screen: the title is shown there, not dropped.
    c.eval("document.querySelectorAll('#toasts .toast').forEach((t) => t.remove()), $('compose-body').value = '', $('compose-body').dispatchEvent(new Event('input', { bubbles: true })), true")
    self.chat('Gem')
    self.load()
    go = self.command(503)
    self.type('Hello again')
    self.chat('Dario')
    go()
    c.wait_for("[...document.querySelectorAll('#toasts .toast')].some((t) => t.textContent.includes('Fix the budget table'))", timeout=6)
    self.chat('Lecture notes v2')
    self.assertEqual(c.eval("$('compose-body').value"), 'Hello again')

  def test_02b_the_command_that_came_back_is_never_sent_to_the_chat(self):
    c = self.open()
    posted = "S.msgs.filter((m) => /budget table/.test(m.body || '')).length"
    no_toast = lambda: c.wait_for("!document.querySelector('#toasts .toast')", timeout=12)
    ctrl_enter = lambda: [c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'modifiers': 2})
                          for kind in ('rawKeyDown', 'keyUp')]

    # A real Enter: where nothing takes it, it starts a new line, and the text is no longer just the command.
    enter = lambda: [c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, **text})
                     for kind, text in (('keyDown', {'text': '\r'}), ('keyUp', {}))]

    def close_toast():                                         # the error covers Send: closing it takes the focus from the box
      self.click('#toasts .toast-close')
      no_toast()
      self.settle()
    for name, before, after, send in (
        ('error closed, Send', None, close_toast, lambda: self.click('#compose-send')),
        ('error closed, box clicked, Enter', None, close_toast, lambda: (self.click('#compose-body'), self.key('Enter', 13))),
        ('focus lost, Ctrl+Enter', lambda: c.eval("$('compose-body').blur(), true"), lambda: self.click('#compose-body'), ctrl_enter),
        ('another chat and back, Send', lambda: self.chat('Dario'), lambda: (self.chat('Lecture notes v2'), no_toast()), lambda: self.click('#compose-send')),
        ('another chat and back, Enter', lambda: self.chat('Dario'), lambda: self.chat('Lecture notes v2'), enter)):
      with self.subTest(way=name):
        go = self.command(503)
        if before:
          before()
        go()
        self.settle()
        after()
        self.assertEqual(c.eval("$('compose-body').value"), self.TEXT)
        send()
        c.wait_for("$('task-dialog').open && !pendingEditor", timeout=10)
        self.assertEqual(c.eval(f"[$('tf-title').value, $('compose-body').value, {posted}]"), ['Fix the budget table', '', 0])
        self.key('Escape', 27)
        c.wait_for("!$('task-dialog').open", timeout=4)
        self.chat('Gem')
        self.load()
    # Escape closes the list: from then on it is ordinary text.
    go = self.command(503)
    go()
    c.wait_for("!$('slash-list').hidden", timeout=6)
    self.key('Escape', 27)
    close_toast()
    self.click('#compose-send')
    c.wait_for(f'{posted} === 1', timeout=6)

  def test_03_the_unread_list_stays_away_from_the_quick_switcher(self):
    c = self.open()
    c.eval("setTab('chats'), document.activeElement.blur(), true")
    row = '.conv-row[data-conv-id] .conv-main'
    ctrl_k = lambda: [c.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'k', 'code': 'KeyK', 'windowsVirtualKeyCode': 75, 'modifiers': 2})
                      for kind in ('rawKeyDown', 'keyUp')]
    for name, act, menu in (('unread list', lambda: self.key('Tab', 9), '#unread-menu'), ('chat row', lambda: self.menu(row), '#conv-menu')):
      with self.subTest(menu=name):
        go = self.hold('chat-menus.js')
        act()
        go.wait()
        ctrl_k()
        c.wait_for("$('qs-dialog').open", timeout=4)
        go()
        c.wait_for('!!window.LyraChatMenus && !!window.LyraQuickSwitcher', timeout=8)
        self.settle()
        self.assertEqual(c.eval(f"[document.querySelector('{menu}').hidden, $('qs-dialog').open, document.activeElement === $('qs-input')]"), [True, True, True])
        self.key('Escape', 27)
        c.wait_for("!$('qs-dialog').open", timeout=4)
        self.assertTrue(c.eval(f"document.querySelector('{menu}').hidden && !S.unreadMenu && !S.convMenu"))
        self.load()
    # Without the switcher the same key still opens the list.
    c.eval("setTab('chats'), document.activeElement.blur(), true")
    go = self.hold('chat-menus.js')
    self.key('Tab', 9)
    go.wait()
    go()
    self.shown('#unread-menu:not([hidden])', ['Unread'])
    self.assertEqual(self.problems(), [])


if __name__ == '__main__':
  unittest.main()
