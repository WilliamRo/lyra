"""Task #442 in real headless Chrome: LyraWidget.open({ message, chat }), driven by a generic sample widget.
Links to tasks, and what Guests can open since Task #485, are in test_task485_e2e.py.

- A press on a link opens the widget a message carries, or shows the message in its chat. chat: true always shows it there.
- One real press opens one thing. Scripts, forged events, held keys and bursts open none.
- It resolves to undefined before the board looks anything up, so a widget never hears whether a message exists.
- On a phone the full view gives way first, and the chat is on screen afterwards.
- Widgets a Guest wrote and joined orgs have no LyraWidget.open.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / 'lyra_server' / 'static'
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

from cdp import Chrome  # noqa: E402
import test_task400_e2e as t400  # noqa: E402
import test_task437_bridge_e2e as t437  # noqa: E402  (module import: its TestCases do not run twice)

J = json.dumps
# #go runs whatever the test put in window.__next inside a real press, and keeps how each call settled.
LINKS = """<!doctype html><html><head><title>Links</title></head><body style="margin:0">
<button id="go" style="position:absolute;left:0;top:0;width:140px;height:60px">Go</button>
<input id="k" aria-label="Key" style="position:absolute;left:150px;top:0;width:120px;height:32px"><div style="height:160px"></div>
<script>
  window.__out = []; window.__next = null; window.__t = [];
  window.__call = (arg) => { let p; try { p = LyraWidget.open(arg); } catch (e) { p = Promise.reject({ code: 'threw' }); }
    return p.then((r) => { window.__out.push(r === undefined ? 'undefined' : { got: r }); }, (e) => { window.__out.push(e.code); }); };
  go.onclick = () => { if (window.__next) window.__next(); };
  k.addEventListener('keydown', () => { if (window.__next) window.__next(); });
</script></body></html>"""
PLAIN = """<!doctype html><html><head><title>%s</title></head><body><p>%s</p></body></html>"""
# What the board looked up, in order, with each answer held back for window.__hold ms.
WATCH = """(() => { const real = window.fetch; window.__asked = []; window.__hold = 0; window.fetch = async function (i, o) {
  const u = String(i && i.url || i), m = u.match(/messages\\/(\\d+)\\/(widget|location)$/);
  if (m) { window.__asked.push(m[1] + '/' + m[2]); if (window.__hold) await new Promise((r) => setTimeout(r, window.__hold)); }
  return real.apply(this, arguments); }; return true; })()"""
STATE = """(() => { const card = (m) => { const n = document.querySelector('.lw-card[data-widget-mid="' + m + '"]'); return !n ? 'none'
    : n.classList.contains('is-minimized') || n.inert ? 'minimized' : n.classList.contains('is-expanded') ? 'full' : n.classList.contains('is-floating') ? 'float' : 'inline'; };
  const mark = document.querySelector('.is-jump-target'), r = mark && mark.getBoundingClientRect();
  return { conv: S.conv && S.conv.id, thread: document.documentElement.dataset.chatThread === '1',
    mark: r && r.height && r.bottom > 0 && r.top < innerHeight ? Number(mark.dataset.msgId) : null, cards: MIDS.map(card) }; })()"""


class Task442StaticTests(unittest.TestCase):
  def test_the_frame_only_ever_names_an_action_and_a_number(self):
    src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    bridge = re.search(r'  function bridge\(NONCE, FEAT\) \{.*?\n  \}\n', src, re.S).group(0)
    self.assertIn('open: !!(FEAT && FEAT.open), openTask: !!(FEAT && FEAT.open)', bridge)
    self.assertNotIn('/api/v1/', bridge)
    # The board answers before it looks: nothing about the target can reach the frame.
    call = re.search(r'    function hostCall\(W, port, m\) \{.*?\n    \}\n', src, re.S).group(0)
    self.assertLess(call.index('answer(W, port, m.id, true)'), call.index('act.run('))
    for run in ('async function openTarget(W, id, chat)', 'function openTask(W, id)'):
      self.assertNotIn('answer(', re.search(r'    ' + re.escape(run) + r' \{.*?\n    \}\n', src, re.S).group(0))
    # The table is the whole list of what a widget may ask for (Task #485).
    table = re.search(r'    const HOST_ACTIONS = new Map\(\[\n(.*?)\n    \]\);\n', src, re.S).group(1)
    self.assertEqual(re.findall(r"^      \['([\w.]+)', ", table, re.M), ['message.open', 'task.open'])
    self.assertEqual(len(table.splitlines()), 2)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task442E2E(unittest.TestCase):
  page = t437.Task437BridgeE2E.page
  open_conv = t437.Task437BridgeE2E.open_conv
  card = t437.Task437BridgeE2E.card
  ready = t437.Task437BridgeE2E.ready
  show = t437.Task437BridgeE2E.show
  frame = t437.Task437BridgeE2E.frame
  until = t437.Task437BridgeE2E.until
  press = t437.Task437BridgeE2E.press
  widget = t437.Task437BridgeE2E.widget
  board_click = t437.Task437BridgeE2E.board_click
  setUp = t437.Task437BridgeE2E.setUp

  # --- helpers ---------------------------------------------------------------------------------------------------

  def links(self, **extra):
    return self.widget(LINKS, 'Links', **extra)

  def text(self, body, conv=None, by=None):
    return (by or self.dario).call('POST', f'/api/v1/conversations/{conv or self.conv}/messages', {'body': body})['message']['id']

  def other_conv(self, handle='dario'):
    return next(cv['id'] for cv in self.owner.call('GET', '/api/v1/conversations')['conversations']
                if cv['kind'] == 'owner_agent' and any(m['handle'] == handle for m in cv['members']))

  def plain(self, title, conv=None, mode='static'):
    body = {'html': PLAIN % (title, title), 'mode': mode, 'title': title, 'summary': title, 'height_hint': 160}
    if mode == 'live':
      body['public'] = {}
    return self.dario.call('POST', f'/api/v1/conversations/{conv or self.conv}/widgets', body)['message']['id']

  def go(self, c, mid, *targets, wait=True):
    """One real press that calls LyraWidget.open for each target, and how each call settled."""
    calls = ', '.join(f'window.__call({t if isinstance(t, str) else J(t)})' for t in targets)
    self.frame(c, 'Links', f'window.__out = []; window.__next = () => {{ window.__next = null; {calls}; }}; true')
    self.press(c, mid, 'Links', '#go')
    if wait:
      self.until(c, 'Links', 'window.__out.length', len(targets))
      return self.frame(c, 'Links', 'window.__out')

  def state(self, c, *mids):
    return c.eval(STATE.replace('MIDS', J(list(mids))))

  def settles(self, c, want, *mids, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
      got = self.state(c, *mids)
      if all(got[k] == v for k, v in want.items()):
        return got
      time.sleep(.1)
    self.assertEqual({k: got[k] for k in want}, want)

  def launch(self, c, mid):
    """As from the top bar: the widget runs on its own, floating on a desktop and in full view on a phone."""
    c.eval(f'ensureWidgets().then((u) => u.openRuntime({mid}, {{ convId: {self.conv} }})), true')
    self.ready(c, mid)
    time.sleep(.5)

  # --- where a press leads ---------------------------------------------------------------------------------------

  def test_a_press_opens_a_widget_or_shows_the_message(self):
    far = self.other_conv()
    note, target = self.text('A plain note'), self.plain('Target', far)
    for i in range(12):
      self.text(f'Filler {i}')
    away = self.text('In another chat', far)
    ended = self.plain('Over', far, mode='live')
    self.dario.call('PATCH', f'/api/v1/messages/{ended}/widget', {'expected_rev': 1, 'ended': True})
    mid = self.links()
    c = self.page()
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Links', '[LyraWidget.features.open, typeof LyraWidget.open, Object.isFrozen(LyraWidget)]'), [True, 'function', True])
    # A widget opens where the viewer is, without leaving the chat.
    self.assertEqual(self.go(c, mid, {'message': target}), ['undefined'])
    self.settles(c, {'conv': self.conv, 'cards': ['float', 'inline']}, target, mid)
    # Pressed again it is the same window, brought back.
    c.eval(f'widgetsUI.minimizeRuntime({target}), true')
    self.settles(c, {'cards': ['minimized']}, target)
    self.go(c, mid, {'message': target})
    self.settles(c, {'cards': ['float']}, target)
    c.eval(f"widgetsUI.closeRuntime('local:{target}'), true")
    # A plain message is shown in its chat.
    self.go(c, mid, {'message': note})
    self.settles(c, {'conv': self.conv, 'mark': note})
    # From a floating widget: another chat's message, a widget that has ended, and chat: true for one that has not.
    self.launch(c, mid)
    for target_id, extra in ((away, {}), (ended, {}), (target, {'chat': True})):
      self.open_conv(c)
      time.sleep(.4)
      self.assertEqual(self.go(c, mid, dict({'message': target_id}, **extra)), ['undefined'])
      self.settles(c, {'conv': far, 'mark': target_id, 'cards': ['float']}, mid)
    self.assertEqual(self.state(c, target)['cards'], ['inline'])     # chat: true did not open it
    # A link to the widget itself shows it in its own chat.
    self.go(c, mid, {'message': mid})
    self.settles(c, {'conv': self.conv})
    # Chrome notes the one 404 that says "not a widget"; nothing else is logged.
    self.assertEqual([p for p in c.console_problems() if not re.search(r'404 .*/messages/\d+/widget\]$', p)], [])

  def test_desktop_full_view_gives_way_to_the_message(self):
    note = self.text('A plain note')
    target, mid = self.plain('Target', self.other_conv()), self.links()
    c = self.page()
    self.show(c, mid)
    full = J(self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.eval(f'document.querySelector({full}).click(), true')
    self.settles(c, {'cards': ['full']}, mid)
    time.sleep(.4)
    self.go(c, mid, {'message': target})                           # a window opens above the full view
    self.settles(c, {'cards': ['full', 'float']}, mid, target)
    c.eval(f"widgetsUI.closeRuntime('local:{target}'), true")
    time.sleep(.3)
    self.go(c, mid, {'message': note})
    self.settles(c, {'mark': note, 'cards': ['inline']}, mid)

  def test_on_a_phone_the_full_view_closes_before_the_jump(self):
    far = self.other_conv()
    note, target = self.text('A plain note', far), self.plain('Target', far)
    mid = self.links()
    c = self.page(390, 844)
    self.open_conv(c)
    self.launch(c, mid)
    self.settles(c, {'cards': ['full']}, mid)
    c.eval(WATCH)
    c.eval("""(() => { const real = window.jumpToMessage; window.__at = []; window.jumpToMessage = function () {
      window.__at.push(!!document.querySelector('.lw-card.is-expanded')); return real.apply(this, arguments); }; return true; })()""")
    self.go(c, mid, {'message': note}, wait=False)
    self.settles(c, {'conv': far, 'thread': True, 'mark': note, 'cards': ['minimized']}, mid)
    self.assertEqual(c.eval('window.__at'), [False])               # the full view was gone when the jump began
    self.assertNotIn(c.eval('document.activeElement.tagName'), ('TEXTAREA', 'INPUT'))   # and no keyboard came up
    # A widget takes the whole screen, and the one before it does not stay open underneath.
    self.launch(c, mid)
    self.go(c, mid, {'message': target}, wait=False)
    self.settles(c, {'cards': ['minimized', 'full']}, mid, target)
    self.launch(c, mid)
    self.go(c, mid, {'message': target, 'chat': True}, wait=False)
    self.settles(c, {'conv': far, 'thread': True, 'mark': target}, target)
    self.assertEqual(c.eval("document.querySelectorAll('.lw-card.is-expanded').length"), 0)

  def test_a_chat_that_is_open_but_off_screen_comes_into_view(self):
    old = self.text('An early note')
    for i in range(12):
      self.text(f'Filler {i}')
    recent, mid = self.text('A recent note'), self.links()
    phone, wide = self.page(390, 844), self.page()
    for c, away in ((phone, 'goBackToList()'), (phone, "setTab('projects')"), (wide, "setTab('projects')")):
      for target in (recent, old):
        self.open_conv(c)
        c.eval(f'{away}, true')
        self.launch(c, mid)
        self.go(c, mid, {'message': target}, wait=False)
        self.settles(c, {'conv': self.conv, 'mark': target})
        self.assertEqual(c.eval('[currentTab(), threadVisible()]'), ['chats', True])
        if c is phone:                                             # what was pressed is gone: the keyboard starts at Back
          self.assertEqual(c.eval('document.activeElement.id'), 'conv-back')
      c.eval(f"widgetsUI.closeRuntime('local:{mid}'), true")

  def test_the_latest_press_wins_and_a_viewer_who_moved_on_stays(self):
    far = self.other_conv()
    third = next(cv['id'] for cv in self.owner.call('GET', '/api/v1/conversations')['conversations'] if cv['id'] not in (far, self.conv))
    slow, fast = self.text('First link', far), self.text('Second link', far)
    mid = self.links()
    c = self.page()
    self.open_conv(c)
    self.launch(c, mid)
    c.eval(WATCH)
    c.eval('window.__hold = 700, true')
    self.go(c, mid, {'message': slow})
    self.go(c, mid, {'message': fast})
    self.settles(c, {'conv': far, 'mark': fast})
    time.sleep(1)
    self.assertEqual(self.state(c)['mark'], fast)
    self.assertNotIn(f'{slow}/location', c.eval('window.__asked'))
    self.open_conv(c)
    time.sleep(.3)
    self.go(c, mid, {'message': slow})
    c.eval(f'openConv({third}, {{ user: true }}), true')            # the viewer opens something else meanwhile
    time.sleep(1.8)
    self.assertEqual(self.state(c)['conv'], third)

  # --- what it takes, and what it tells --------------------------------------------------------------------------

  def test_one_press_opens_one_thing(self):
    note, mid = self.text('A plain note'), self.links()
    c = self.page()
    self.show(c, mid)
    c.eval(WATCH)
    one = {'message': note}
    # No press at all, then forged ones.
    self.frame(c, 'Links', f"""(() => {{ window.__out = []; window.__call({J(one)});
      for (const [C, t] of [[PointerEvent, 'pointerdown'], [KeyboardEvent, 'keydown'], [MouseEvent, 'click']]) window.dispatchEvent(new C(t, {{ bubbles: true, key: 'a' }}));
      window.__call({J(one)}); window.__next = () => {{ window.__next = null; window.__call({J(one)}); }}; go.click(); return true; }})()""")
    self.until(c, 'Links', 'window.__out', ['no_gesture'] * 3)
    self.assertEqual(c.eval('window.__asked'), [])
    # A real press: the first call goes, the rest of the burst and anything later do not.
    self.assertEqual(sorted(self.go(c, mid, one, one, one)), ['no_gesture', 'no_gesture', 'undefined'])
    self.frame(c, 'Links', f'window.__out = []; window.__call({J(one)}); true')
    self.until(c, 'Links', 'window.__out', ['no_gesture'])
    self.settles(c, {'mark': note})
    self.assertEqual(c.eval("window.__asked.filter((a) => a.endsWith('/widget'))"), [f'{note}/widget'])
    # A held key repeats, but it is one press.
    c.eval(f"document.querySelector({J(self.card(mid))}).scrollIntoView({{ block: 'center' }}); true")
    time.sleep(.6)
    self.press(c, mid, 'Links', '#k')
    self.frame(c, 'Links', f'window.__call({J(one)}).then(() => {{ window.__out = []; window.__next = () => window.__call({J(one)}); }})')
    time.sleep(.5)
    for auto in (False, True, True):
      c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'a', 'code': 'KeyA', 'text': 'a', 'windowsVirtualKeyCode': 65, 'autoRepeat': auto})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'a', 'code': 'KeyA', 'windowsVirtualKeyCode': 65})
    self.until(c, 'Links', 'window.__out.slice().sort()', ['no_gesture', 'no_gesture', 'undefined'])

  def test_a_press_that_saves_and_follows_a_link_does_both(self):
    note, mid = self.text('A plain note'), self.links()
    c = self.page()
    self.show(c, mid)
    self.frame(c, 'Links', f"""(() => {{ window.__out = []; window.__next = () => {{ window.__next = null;
      LyraWidget.records.create({{ title: 'Kept' }}).then(() => window.__out.push('saved'), (e) => window.__out.push(e.code)); window.__call({J({'message': note})}); }}; return true; }})()""")
    self.press(c, mid, 'Links', '#go')
    self.until(c, 'Links', 'window.__out.slice().sort()', ['saved', 'undefined'])
    self.settles(c, {'mark': note})
    self.assertEqual([r['title'] for r in self.dario.call('GET', f'/api/v1/messages/{mid}/widget/records')['records']], ['Kept'])

  def test_with_no_room_left_the_viewer_picks_what_to_close(self):
    mid, others = self.links(), []
    for i, h in enumerate(('claude', 'dario', 'gem', 'claude')):     # four windows is the most a desktop runs
      others.append(self.home.agents[h].call('POST', f"/api/v1/conversations/{self.home.conv[h]}/widgets", {
        'html': PLAIN % (f'W{i}', i), 'mode': 'static', 'title': f'W{i}', 'summary': 'A sample.'})['message']['id'])
    target = others.pop()
    c = self.page()
    self.open_conv(c)
    for m in others:
      c.eval(f'ensureWidgets().then((u) => u.openRuntime({m}, {{ focus: false }})).then(() => true)')
    self.launch(c, mid)
    self.go(c, mid, {'message': target})
    c.wait_for("!!document.querySelector('.lw-chooser-dlg[open]')", timeout=6)
    self.assertEqual(self.state(c, target)['cards'], ['none'])
    self.assertIn('W3', c.eval("document.querySelector('.lw-chooser-dlg').textContent"))   # by its title, not its number
    # Closing the very widget the link was in still opens what it pointed to.
    c.eval(f"""document.querySelector('[data-chooser-mid="{mid}"] .lw-chooser-close').click(), true""")
    self.settles(c, {'conv': self.conv, 'cards': ['float']}, target)

  def test_a_message_needs_no_room(self):
    note, mid, others = self.text('A plain note'), self.links(), []
    for i, h in enumerate(('claude', 'dario', 'gem')):
      others.append(self.home.agents[h].call('POST', f"/api/v1/conversations/{self.home.conv[h]}/widgets", {
        'html': PLAIN % (f'W{i}', i), 'mode': 'static', 'title': f'W{i}', 'summary': 'A sample.'})['message']['id'])
    for size, running in (((1440, 900), others), ((390, 844), others[:1])):     # with the links, all a board of that size runs
      with self.subTest(size=size):
        c = self.page(*size)
        self.open_conv(c)
        for m in running:
          c.eval(f'ensureWidgets().then((u) => u.openRuntime({m}, {{ focus: false }})).then(() => true)')
        self.launch(c, mid)
        c.eval("""(() => { window.__asks = 0; new MutationObserver((l) => l.forEach((r) => r.addedNodes.forEach((n) => {
          if (n.matches?.('.lw-chooser-dlg')) window.__asks++; }))).observe(document.body, { childList: true, subtree: true }); return true; })()""")
        self.assertEqual(c.eval(f"widgetsUI.openRuntime({self.plain('Spare')}).then((r) => r.reason)"), 'capacity')
        c.eval("document.querySelector('.lw-chooser-dlg').close(), true")
        self.launch(c, mid)
        self.go(c, mid, {'message': note}, wait=False)
        self.settles(c, {'conv': self.conv, 'mark': note})
        self.assertEqual(c.eval('[window.__asks, widgetsUI.stagedKeys().size]'), [1, len(running) + 1])   # only the board's own ask above

  def test_the_board_checks_again_and_limits_the_rate(self):
    note, mid = self.text('A plain note'), self.links()
    c = self.page()
    self.open_conv(c)
    self.launch(c, mid)
    c.eval(WATCH)
    # The press was real, but the board's own focus is elsewhere by the time the call arrives.
    self.frame(c, 'Links', f"window.__out = []; window.__next = () => {{ window.__next = null; setTimeout(() => window.__call({J({'message': note})}), 400); }}; true")
    self.press(c, mid, 'Links', '#go')
    c.eval("document.body.tabIndex = -1, document.activeElement.blur(), document.body.focus(), true")
    self.until(c, 'Links', 'window.__out', ['no_gesture'])
    self.assertEqual(c.eval('window.__asked'), [])
    out = []
    for _ in range(12):
      out += self.go(c, mid, {'message': note})
    self.assertEqual(out, ['undefined'] * 10 + ['rate_limited'] * 2)

  def test_a_bad_argument_never_reaches_the_board(self):
    mid = self.links()
    c = self.page()
    self.show(c, mid)
    c.eval(WATCH)
    bad = ['undefined', 'null', '5', "'5'", '{}', '[]', "{ message: '5' }", '{ message: 0 }', '{ message: -1 }', '{ message: 1.5 }', '{ message: NaN }',
           '{ message: 2 ** 60 }', '{ message: null }', "{ message: '1/../../x' }", "{ task: '5' }", '{ task: 0 }', '{ task: -1 }', '{ task: 1.5 }',
           '{ task: null }', '{ task: { id: 5 } }', '{ message: 5, task: 5 }', "{ message: 5, task: 'x' }", '{ message: 0, task: 5 }']
    self.assertEqual(self.go(c, mid, *bad), ['bad_args'] * len(bad))
    self.assertEqual(c.eval('window.__asked'), [])

  def test_a_widget_never_learns_whether_a_message_exists(self):
    readable, hidden = self.text('A plain note'), None
    peers = [h for h in self.home.agents if h != 'dario']
    sent = self.home.agents[peers[0]].call('POST', '/api/v1/messages', {'to': 'dario', 'body': 'Between two agents'})
    hidden = (sent.get('message') or sent)['id']
    mid = self.links()
    c = self.page()
    self.open_conv(c)
    self.launch(c, mid)
    # The owner's board can read agent chats, so a 403 is played by the test.
    c.eval(WATCH)
    c.eval(f"""(() => {{ const real = window.fetch; window.fetch = async function (i, o) {{ const u = String(i && i.url || i);
      return /messages\\/{hidden}\\/(widget|location)$/.test(u) ? new Response(JSON.stringify({{ error: 'not_member', message: 'no' }}), {{ status: 403, headers: {{ 'Content-Type': 'application/json' }} }}) : real.apply(this, arguments); }}; return true; }})()""")
    c.eval('window.__hold = 600, true')
    toast = "[...document.querySelectorAll('.toast')].map((t) => t.textContent.replace('×', '')).pop() || ''"
    # The viewer reads the same words for both, whoever they are (Task #485).
    for target, said in ((readable, None), (999999, 'Message #999999 is not available.'), (hidden, f'Message #{hidden} is not available.')):
      c.eval("document.querySelectorAll('.toast').forEach((t) => t.remove()), true")
      # Every one settles the same way, before the first answer is back.
      self.assertEqual(self.go(c, mid, {'message': target}), ['undefined'], target)
      if said:
        c.wait_for(f'({toast}) === {J(said)}', timeout=6)
      else:
        self.settles(c, {'mark': readable})
      self.assertEqual(self.state(c, mid)['cards'], ['float'])
    self.assertEqual(self.frame(c, 'Links', 'window.__out'), ['undefined'])   # and nothing arrives later

  def test_offline_says_so_and_keeps_the_widget_open(self):
    note, mid = self.text('A plain note'), self.links()
    c = self.page(390, 844)
    self.open_conv(c)
    self.launch(c, mid)
    c.eval('S.conn.up = false, true')
    self.assertEqual(self.go(c, mid, {'message': note}), ['offline'])
    self.assertEqual(self.state(c, mid)['cards'], ['full'])

  # --- who has it ------------------------------------------------------------------------------------------------

  def test_widgets_a_guest_wrote_have_no_open(self):
    offered = '[LyraWidget.features.open, LyraWidget.features.openTask, typeof LyraWidget.open]'
    mid = self.links(by=self.owner)
    # The same widget as if a Guest had written it, on the owner's board; then a member's own.
    c = self.page()
    c.eval("""(() => { const real = window.fetch; window.fetch = async function (i, o) { const res = await real.apply(this, arguments);
      if (!/\\/widget$/.test(String(i && i.url || i)) || !res.ok) return res;
      const st = await res.json(); st.is_guest_author = true; return new Response(JSON.stringify(st), { status: 200, headers: { 'Content-Type': 'application/json' } }); }; return true; })()""")
    self.show(c, mid)
    self.assertEqual(self.frame(c, 'Links', offered), [False, False, 'undefined'])
    d = self.page()
    self.show(d, mid)
    self.assertEqual(self.frame(d, 'Links', offered), [True, True, 'function'])


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task442JoinedOrgE2E(unittest.TestCase):
  board_click = t400.Task400JoinedOrgDME2E.board_click
  board_point = staticmethod(t400.Task400JoinedOrgDME2E.board_point)
  _click_and_wait_reload = t400.Task400JoinedOrgDME2E._click_and_wait_reload
  _start_tls_server = t400.Task400JoinedOrgDME2E._start_tls_server
  _stop_server = t400.Task400JoinedOrgDME2E._stop_server
  _setup_partner_org = t400.Task400JoinedOrgDME2E._setup_partner_org
  _login_chrome_owner = t400.Task400JoinedOrgDME2E._login_chrome_owner
  orgs = t400.Task400JoinedOrgDME2E.orgs
  open_thread = t400.Task400JoinedOrgDME2E.open_thread

  @classmethod
  def setUpClass(cls):
    t400.Task400JoinedOrgDME2E.setUpClass.__func__(cls)

  def test_a_joined_orgs_widget_has_no_open(self):
    o = self.orgs('t442')
    partner = o['partner']
    _, dm = partner['e_agent'].call('POST', '/api/v1/messages', {'to': partner['guest_pid'], 'body': 'Hello.'})
    cid = dm['message']['conversation_id']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {'html': LINKS, 'mode': 'static', 'title': 'Links', 'summary': 'A sample.', 'height_hint': 200})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, o['home']['base'])
    self.open_thread(c, o['partner_org'], cid, tab='dm')
    card = f'.lw-card[data-widget-mid="{sent["message"]["id"]}"]'
    c.wait_for(f'!!document.querySelector({J(card)})', timeout=10)
    # Another org's widget waits for the viewer's own yes before it runs.
    self.board_click(c, card + ' .lw-run')
    c.wait_for(f"document.querySelector({J(card)})?.dataset.state === 'ready'", timeout=12)
    self.assertEqual(t437.t351.Task351E2E.frame_eval(self, c, 'Links', '[LyraWidget.features.open, LyraWidget.features.openTask, typeof LyraWidget.open]'),
                     [False, False, 'undefined'])


if __name__ == '__main__':
  unittest.main()
