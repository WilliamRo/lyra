"""Task #356 end-to-end tests: Widget Platform v2 on the real backend, in Chrome.

Generic platform fixtures only (no example widgets). Covered: the host avatar bridge (data: URIs, 64 x 64 pictures,
presets as SVG, null for anyone the viewer cannot see, live changes); desktop full view Option A (a tall centred stage the
frame fills, minus the header and the live strip, told to the widget as availableHeight and --lw-full-h); float (the
same card as a non-modal popover with no backdrop: the frame never reloads, the composer stays usable, header drag,
corner resize with a 300 x 200 floor, Escape docks only from inside, one floating card, docked on leaving; a phone top
dock with a one-tap collapse); silent widget chat (recent lines at boot, own and others' lines once each over the stream,
gestures and limits, nothing in the conversation, closed when the widget ends); and the same chat and avatars for a
joined org's widget through that org's worker.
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

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
import test_task351_e2e as t351  # noqa: E402
from cdp import Chrome  # noqa: E402
from qa_board import png_bytes  # noqa: E402

# One generic live probe. It fills var(--lw-full-h) outside inline, says lines on a click and keeps what reached it.
PROBE = """<!doctype html><html><head><title>Probe356</title></head><body style="margin:0">
<div id="app" style="height:var(--lw-full-h,auto);min-height:120px;display:flex;flex-direction:column">
  <button id="say" style="width:140px;height:40px;flex:none">Say</button><div style="flex:1"></div>
</div>
<script>
  window.__vp = []; window.__lines = []; window.__changes = []; window.__said = null; window.__states = 0;
  LyraWidget.onViewport((v) => window.__vp.push(v));
  LyraWidget.onState(() => { window.__states += 1; });
  if (LyraWidget.chat) LyraWidget.chat.onMessage((m) => window.__lines.push(m));
  if (LyraWidget.avatars) LyraWidget.avatars.onChange((m) => window.__changes.push(m));
  document.getElementById('say').addEventListener('click', () => {
    LyraWidget.chat.send(window.__text || 'hello from the frame').then((m) => { window.__said = m; }, (e) => { window.__said = e; });
  });
</script></body></html>"""
STATIC = PROBE.replace('<title>Probe356</title>', '<title>Static356</title>')
SECOND = PROBE.replace('<title>Probe356</title>', '<title>Second356</title>')
DRAFT = PROBE.replace('<title>Probe356</title>', '<title>Draft356</title>').replace(
  '<div style="flex:1"></div>', '<input id="draft" aria-label="Draft" style="width:220px;height:32px;flex:none"><div style="flex:1"></div>')
FRAME_VALUE = "(() => { const v = LyraWidget.viewport; return [v.mode, v.availableHeight, getComputedStyle(document.documentElement).getPropertyValue('--lw-full-h').trim()]; })()"


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task356E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  key = staticmethod(board.WiredBoardTests.board_key)
  setUp = t351.Task351E2E.setUp
  page = t351.Task351E2E.page
  open_conv = t351.Task351E2E.open_conv
  send_widget = t351.Task351E2E.send_widget
  card = t351.Task351E2E.card
  ready = t351.Task351E2E.ready
  frame_h = t351.Task351E2E.frame_h
  click_frame = t351.Task351E2E.click_frame
  frame_eval = t351.Task351E2E.frame_eval
  clean = t351.Task351E2E.clean

  def probe(self, html=PROBE, **extra):
    return self.send_widget('dario', html, 'live', title=extra.pop('title', 'Probe'), summary='Probe ready', height_hint=160,
                            public={'n': 0}, private_states={str(self.owner_id): {'code': 1}}, **extra)

  def show(self, c, mid, timeout=10):
    """Scroll a widget card into view once the board has mounted it (the widgets bundle and the mount are async: a
    message row starts as a slot until then)."""
    k = json.dumps(self.card(mid))
    c.wait_for(f"!!document.querySelector({k})", timeout=timeout)
    c.eval(f"document.querySelector({k}).scrollIntoView({{block: 'center'}}), true")

  def watch_loads(self, c, mid):
    c.eval(f"(() => {{ const f = document.querySelector({json.dumps(self.card(mid) + ' iframe')}); window.__f = f; f.__loads = 0;"
           " f.addEventListener('load', () => f.__loads++); return true; })()")

  def same_frame(self, c, mid):
    return c.eval(f"[document.querySelector({json.dumps(self.card(mid) + ' iframe')}) === window.__f, window.__f.__loads]")

  def rect(self, c, sel):
    return c.eval(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect();"
                  " return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; })()")

  def drag(self, c, x, y, dx, dy):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    for i in range(1, 6):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + dx * i / 5, 'y': y + dy * i / 5, 'button': 'left', 'buttons': 1})
      time.sleep(0.03)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + dx, 'y': y + dy, 'button': 'left', 'clickCount': 1})
    time.sleep(0.15)

  # --- host avatar bridge ------------------------------------------------------------------------------------------

  def test_avatars_reach_the_frame_as_data_uris_for_visible_people_only(self):
    gem, dario = self.home.agents['gem'], self.home.agents['dario']
    gem.call('PATCH', '/api/v1/agent/avatar', {'icon': 'star', 'color': 'teal'})
    dario.call('POST', '/api/v1/agent/avatar', raw=png_bytes(120, 80), headers={'Content-Type': 'image/png'})
    w = self.probe()
    c = self.page()
    self.open_conv(c)
    self.ready(c, w['id'])
    ids = [self.owner_id, self.home.ids['gem'], self.home.ids['dario'], 987654321]
    got = json.loads(self.frame_eval(c, 'Probe356', f"LyraWidget.avatars.get({json.dumps(ids)}).then((m) => JSON.stringify(m))"))
    own, g, d, nobody = (got[str(i)] for i in ids)
    # i. Presets are inline SVG, a picture is a 64 x 64 copy drawn by the board; an unknown id is null, like anyone unseen.
    self.assertTrue(own.startswith('data:image/svg+xml'), own[:40])
    self.assertTrue(g.startswith('data:image/svg+xml') and '%E2%98%85' in g and '0f6e66' in g, g[:200])
    self.assertRegex(d, r'^data:image/(webp|png);base64,')
    self.assertIsNone(nobody)
    self.assertFalse(any('/api/' in v or 'blob:' in v or 'http' in v.replace('http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg', '') for v in (own, g, d)), got)
    dims = self.frame_eval(c, 'Probe356', f"new Promise((r) => {{ const i = new Image(); i.onload = () => r([i.naturalWidth, i.naturalHeight]); i.src = {json.dumps(d)}; }})")
    self.assertEqual(dims, [64, 64])
    # ii. url() answers from what the host gave, synchronously; an id never asked for is null.
    self.assertEqual(self.frame_eval(c, 'Probe356', f"[LyraWidget.avatars.url({self.home.ids['gem']}) === {json.dumps(g)}, LyraWidget.avatars.url(424242)]"), [True, None])
    # iii. A new face for an id the frame asked for arrives through onChange; nothing else is pushed.
    gem.call('PATCH', '/api/v1/agent/avatar', {'icon': 'moon', 'color': 'crimson'})
    c.wait_for("true", timeout=1)
    deadline = time.time() + 8
    while time.time() < deadline:
      changes = self.frame_eval(c, 'Probe356', 'JSON.stringify(window.__changes)')
      if 'b4233c' in changes:
        break
      time.sleep(0.3)
    changes = json.loads(changes)
    self.assertTrue(changes and set(changes[-1]) == {str(self.home.ids['gem'])} and 'b4233c' in changes[-1][str(self.home.ids['gem'])], changes)
    self.clean(c)

  # --- desktop full view, Option A ---------------------------------------------------------------------------------

  def test_full_view_is_a_tall_stage_the_frame_fills_above_the_live_strip(self):
    w = self.probe()
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['inline', None, 'auto'])
    self.watch_loads(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    k = json.dumps(self.card(mid))
    c.wait_for(f"document.querySelector({k}).matches(':popover-open')", timeout=3)

    def stage():
      return c.eval(f"""(() => {{ const k = document.querySelector({k}), r = k.getBoundingClientRect(), s = k.querySelector('.lw-strip').getBoundingClientRect();
        const f = k.querySelector('iframe').getBoundingClientRect();
        return {{ card: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)], vw: innerWidth, vh: innerHeight,
          frame: Math.round(f.height), want: Math.round(innerHeight - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight),
          strip: [Math.round(s.top), Math.round(s.bottom)], frameBottom: Math.round(f.bottom) }}; }})()""")
    c.wait_for(f"(() => {{ const k = document.querySelector({k}); return Math.round(k.querySelector('iframe').getBoundingClientRect().height)"
               " === Math.round(innerHeight - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight); })()", timeout=6)
    st = stage()
    # i. Task #402: edge-to-edge full view (inset: 0, width/height: auto, border: 0); the strip sits under the frame, inside it.
    self.assertEqual(st['card'], [0, 0, 1440, 900], st)
    self.assertEqual(st['frame'], st['want'], st)
    self.assertLessEqual(st['frameBottom'], st['strip'][0], st)
    self.assertLessEqual(st['strip'][1], st['card'][1] + st['card'][3], st)
    # ii. The widget hears the frame's height: availableHeight in JS and --lw-full-h in CSS (its 100% layout fills it).
    c.wait_for("true", timeout=1)
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE) != ['expanded', st['frame'], f"{st['frame']}px"] and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['expanded', st['frame'], f"{st['frame']}px"])
    # iii. A smaller window: the stage and the frame follow; the same frame, never reloaded.
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1200, 'height': 760, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for(f"(() => {{ const k = document.querySelector({k}); return innerHeight === 760 && Math.round(k.querySelector('iframe').getBoundingClientRect().height)"
               " === Math.round(innerHeight - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight); })()", timeout=6)
    st2 = stage()
    self.assertEqual(st2['card'], [0, 0, 1200, 760], st2)
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE)[1] != st2['frame'] and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['expanded', st2['frame'], f"{st2['frame']}px"])
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.key(c, 'Escape', 27)
    c.wait_for("document.activeElement.classList.contains('lw-frame-box')", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).matches(':popover-open')", timeout=3)
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE) != ['inline', None, 'auto'] and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['inline', None, 'auto'])
    self.clean(c)

  # --- float ------------------------------------------------------------------------------------------------------

  def test_float_keeps_the_frame_and_the_composer_and_drags_resizes_and_docks(self):
    w, other = self.probe(), self.probe(SECOND, title='Second')
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.watch_loads(c, mid)
    k = json.dumps(self.card(mid))
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches(':popover-open.is-floating')", timeout=3)
    time.sleep(0.6)                                   # long enough for any observer to have unloaded a far frame
    # i. A non-modal popover with no backdrop, above the composer; the frame stays the same one; the widget hears 'float'.
    info = c.eval(f"""(() => {{ const k = document.querySelector({k}), r = k.getBoundingClientRect(), cb = document.getElementById('compose-body').getBoundingClientRect();
      return {{ backdrop: getComputedStyle(k, '::backdrop').display, held: !!document.querySelector('.lw-held'), above: r.bottom <= cb.top,
        pressed: k.querySelector('.lw-tool.float').getAttribute('aria-pressed'), label: k.querySelector('.lw-tool.float').getAttribute('aria-label') }}; }})()""")
    self.assertEqual(info, {'backdrop': 'none', 'held': True, 'above': True, 'pressed': 'true', 'label': 'Dock widget'})
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    fh = self.frame_h(c, mid)
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE)[:2] != ['float', fh] and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['float', fh, f'{fh}px'])
    # ii. The composer is clickable and takes typing while the card floats; a live update never takes its focus.
    self.click(c, '#compose-body')
    c.send('Input.insertText', {'text': 'typing beside a floating widget'})
    self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{mid}/widget", {'expected_rev': 1, 'public': {'n': 1}})
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', 'window.__states') < 2 and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(c.eval("[document.activeElement.id, document.getElementById('compose-body').value]"),
                     ['compose-body', 'typing beside a floating widget'])
    # Escape in the composer leaves the card floating.
    self.key(c, 'Escape', 27)
    self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-floating')"))
    # iii. Drag by the header (not its buttons); resize from the corner, never below 300 x 200 nor over the composer.
    x0, y0, w0, h0 = self.rect(c, self.card(mid))
    self.drag(c, x0 + 60, y0 + 18, -300, -150)
    x1, y1, w1, h1 = self.rect(c, self.card(mid))
    self.assertEqual((x1, y1, w1, h1), (x0 - 300, y0 - 150, w0, h0))
    self.drag(c, x1 + w1 - 5, y1 + h1 - 5, -600, -600)
    self.assertEqual(self.rect(c, self.card(mid))[2:], [300, 200])
    c.wait_for(f"(() => {{ const k = document.querySelector({k}); return Math.round(k.querySelector('iframe').getBoundingClientRect().height)"
               " === 198 - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight; })()", timeout=4)
    fh = self.frame_h(c, mid)
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE)[1] != fh and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['float', fh, f'{fh}px'])
    self.drag(c, x1 + 295, y1 + 195, 5000, 5000)
    r = self.rect(c, self.card(mid))
    self.assertLessEqual(r[1] + r[3], c.eval("document.getElementById('compose-body').getBoundingClientRect().top"))
    self.assertLessEqual(r[0] + r[2], 1440 - 8)
    self.drag(c, r[0] + r[2] - 5, r[1] + r[3] - 5, -5000, -5000)    # back to the floor: out of the way of the next card
    small = self.rect(c, self.card(mid))
    self.assertEqual(small[2:], [300, 200])
    # iv. Full view and float take turns without a reload; one card floats at a time.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open') && !document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating:popover-open') && !document.querySelector({k}).classList.contains('is-expanded')", timeout=3)
    self.assertEqual(self.rect(c, self.card(mid)), small)          # the rect is remembered for the session
    self.show(c, other['id'])
    self.ready(c, other['id'])
    self.click(c, self.card(other['id']) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(other['id']))}).classList.contains('is-floating')"
               f" && !document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.assertEqual(c.eval("document.querySelectorAll('.lw-card.is-floating').length"), 1)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    # v. Escape inside the card docks it: back inline, the space it held goes, the frame is the same one.
    c.eval(f"document.querySelector({k} + ' .lw-tool.float').focus(), true")
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating') && !document.querySelector({k}).matches(':popover-open')", timeout=3)
    self.assertEqual(c.eval("[document.querySelectorAll('.lw-held').length, document.activeElement.getAttribute('aria-label')]"), [0, 'Float widget'])
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    deadline = time.time() + 6
    while self.frame_eval(c, 'Probe356', FRAME_VALUE) != ['inline', None, 'auto'] and time.time() < deadline:
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', FRAME_VALUE), ['inline', None, 'auto'])
    # vi. Leaving the chat docks a floating card: nothing of it stays above the next chat.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    other_conv = self.home.owner.call('GET', '/api/v1/conversations')
    cid2 = next(cv['id'] for cv in (other_conv.get('conversations') or other_conv) if cv['id'] != self.conv)
    self.open_conv(c, cid2)
    c.wait_for("document.querySelectorAll(':popover-open').length === 0 && !document.querySelector('.lw-card.is-floating')", timeout=4)
    self.clean(c)

  def test_phone_top_dock_collapses_in_one_tap_and_keeps_the_composer(self):
    w = self.probe()
    mid = w['id']
    c = self.page(390, 844)
    self.open_conv(c)
    self.ready(c, mid)
    self.watch_loads(c, mid)
    k = json.dumps(self.card(mid))
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    c.wait_for(f"document.querySelector({k}).matches('.is-floating.is-dock:popover-open')", timeout=3)
    info = c.eval(f"""(() => {{ const k = document.querySelector({k}), r = k.getBoundingClientRect(), m = document.getElementById('messages');
      const cb = document.getElementById('compose-body').getBoundingClientRect();
      return {{ top: Math.round(r.top) === Math.round(m.getBoundingClientRect().top), w: Math.round(r.width), h: Math.round(r.height),
        want: Math.round(innerHeight * 0.44), pad: getComputedStyle(m).paddingTop, composer: document.elementFromPoint(cb.left + cb.width / 2, cb.top + cb.height / 2)?.id,
        toggle: !k.querySelector('.lw-tool.dockt').hidden, backdrop: getComputedStyle(k, '::backdrop').display }}; }})()""")
    self.assertEqual(info, {'top': True, 'w': 390, 'h': info['want'], 'want': info['want'], 'pad': f"{info['want']}px",
                            'composer': 'compose-body', 'toggle': True, 'backdrop': 'none'})
    # One tap collapses the dock to its header and one tap opens it again; the frame never reloads.
    self.click(c, self.card(mid) + ' .lw-tool.dockt')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-min')", timeout=3)
    self.assertEqual(c.eval(f"(() => {{ const k = document.querySelector({k}); return [Math.round(k.getBoundingClientRect().height) === k.querySelector('.lw-head').offsetHeight + 1,"
                            " getComputedStyle(k.querySelector('.lw-frame-box')).display]; })()"), [True, 'none'])
    self.click(c, self.card(mid) + ' .lw-tool.dockt')
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-min')", timeout=3)
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.click(c, '#compose-body')
    c.send('Input.insertText', {'text': 'phone line'})
    self.assertEqual(c.eval("[document.activeElement.id, document.getElementById('compose-body').value]"), ['compose-body', 'phone line'])
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Put back in the chat"]')
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating') && getComputedStyle(document.getElementById('messages')).paddingTop !== '{info['want']}px'", timeout=3)
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.clean(c)

  # --- silent widget chat ------------------------------------------------------------------------------------------

  def test_silent_chat_lines_arrive_once_and_never_touch_the_conversation(self):
    w = self.probe()
    mid = w['id']
    gem = self.home.agents['gem']
    gem.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'an earlier line'})
    stat = self.send_widget('gem', STATIC, 'static', title='Static', height_hint=160)
    before = self.home.app.db.one('SELECT count(*) FROM messages WHERE conversation_id=?', (self.conv,))[0]
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    rows = c.eval("document.querySelectorAll('#messages .msg').length")
    # i. The boot state carries the recent lines; a static widget has no chat at all.
    recent = self.frame_eval(c, 'Probe356', "JSON.stringify(LyraWidget.state.recent_chat.map((m) => [m.body, m.sender.display_name]))")
    self.assertEqual(json.loads(recent), [['an earlier line', 'Gem']])
    self.show(c, stat['id'])
    self.ready(c, stat['id'])
    self.assertEqual(self.frame_eval(c, 'Static356', '[typeof LyraWidget.chat, LyraWidget.features.chat, typeof LyraWidget.avatars.get]'),
                     ['undefined', False, 'function'])
    # ii. Before any click: a scripted send has no gesture; empty or over 300 characters is refused in the frame anyway.
    codes = self.frame_eval(c, 'Probe356', """Promise.all([LyraWidget.chat.send('no click'), LyraWidget.chat.send('  '), LyraWidget.chat.send('x'.repeat(301))]
      .map((p) => p.then(() => 'sent', (e) => e.code)))""")
    self.assertEqual(codes, ['no_gesture', 'bad_body', 'bad_body'])
    # iii. A real click says a line: it is the viewer's, it comes back once through onMessage, and no message is made.
    self.show(c, mid)
    self.click_frame(c, mid, 40, 18)
    deadline = time.time() + 8
    while time.time() < deadline and not self.frame_eval(c, 'Probe356', 'window.__said && window.__said.id'):
      time.sleep(0.2)
    said = json.loads(self.frame_eval(c, 'Probe356', 'JSON.stringify(window.__said)'))
    self.assertEqual((said['body'], said['sender']['id'], said['widget_message_id']), ('hello from the frame', self.owner_id, mid), said)
    # iv. Another member's line arrives over the stream; each line reaches the frame exactly once.  list() pages.
    gem.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'gem answers'})
    deadline = time.time() + 8
    while time.time() < deadline and 'gem answers' not in self.frame_eval(c, 'Probe356', 'JSON.stringify(window.__lines)'):
      time.sleep(0.2)
    time.sleep(0.8)
    lines = json.loads(self.frame_eval(c, 'Probe356', 'JSON.stringify(window.__lines.map((m) => [m.body, m.sender.handle]))'))
    self.assertEqual(lines, [['hello from the frame', 'owner'], ['gem answers', 'gem']])
    page = self.frame_eval(c, 'Probe356', 'LyraWidget.chat.list({ limit: 2 }).then((l) => l.map((m) => m.body))')
    self.assertEqual(page, ['hello from the frame', 'gem answers'])
    first = self.home.app.db.one('SELECT min(id) FROM widget_chat_messages WHERE widget_message_id=?', (mid,))[0]
    self.assertEqual(self.frame_eval(c, 'Probe356', f'LyraWidget.chat.list({{ afterId: {first} }}).then((l) => l.length)'), 2)
    self.assertEqual(self.home.app.db.one('SELECT count(*) FROM messages WHERE conversation_id=?', (self.conv,))[0], before)
    self.assertEqual(c.eval("document.querySelectorAll('#messages .msg').length"), rows)
    # v. Ended: a click is refused (history stays readable).
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ended': True})
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid) + ' .lw-badge')}).textContent === 'Ended'", timeout=8)
    self.frame_eval(c, 'Probe356', "window.__said = null, true")
    self.click_frame(c, mid, 40, 18)
    deadline = time.time() + 6
    while time.time() < deadline and not self.frame_eval(c, 'Probe356', 'window.__said && window.__said.code'):
      time.sleep(0.2)
    self.assertEqual(self.frame_eval(c, 'Probe356', 'window.__said.code'), 'ended')
    self.assertEqual(self.frame_eval(c, 'Probe356', 'LyraWidget.chat.list().then((l) => l.length)'), 3)
    self.assertEqual(self.home.app.db.one('SELECT count(*) FROM widget_chat_messages WHERE widget_message_id=?', (mid,))[0], 3)
    self.clean(c, allow=('409',))

  # --- R3 regressions ----------------------------------------------------------------------------------------------

  def wait_frame(self, expr, want, title='Probe356', timeout=8, c=None):
    deadline = time.time() + timeout
    got = None
    while time.time() < deadline:
      got = self.frame_eval(c, title, expr)
      if got == want:
        return got
      time.sleep(0.2)
    self.assertEqual(got, want)

  def test_r3_faces_only_for_chat_participants_and_a_late_picture_never_wins(self):
    import hashlib
    gem = self.home.agents['gem']                     # a member who did not send the widget (a sender's new face redraws its row)
    db = self.home.app.db
    inside = {r[0] for r in db.all('SELECT principal_id FROM conversation_members WHERE conversation_id=?', (self.conv,))}
    inside |= {r[0] for r in db.all('SELECT DISTINCT sender_id FROM messages WHERE conversation_id=?', (self.conv,))}
    outsider = next(h for h, pid in self.home.ids.items() if pid not in inside)
    self.home.agents[outsider].call('PATCH', '/api/v1/agent/avatar', {'icon': 'sun', 'color': 'plum'})
    gem.call('PATCH', '/api/v1/agent/avatar', {'icon': 'star', 'color': 'teal'})
    w = self.probe()
    c = self.page()
    self.open_conv(c)
    self.ready(c, w['id'])
    did, oid = self.home.ids['gem'], self.home.ids[outsider]
    # i. Item 2: an agent the board lists but who is not in this chat is null, like an unknown id.
    got = self.frame_eval(c, 'Probe356', f"LyraWidget.avatars.get([{did}, {oid}])")
    self.assertTrue(got[str(did)].startswith('data:image/'), got)
    self.assertIsNone(got[str(oid)], (outsider, got))
    # ii. Item 4: a new picture is still decoding (its request paused) when the face is reset to initials; the picture
    # then arrives late and never replaces the newer face, in onChange or in url().
    pic = png_bytes(130, 90)
    name = hashlib.sha256(pic).hexdigest()[:16]
    c.send('Fetch.enable', {'patterns': [{'urlPattern': f'*{name}*'}]})
    c.events.clear()
    gem.call('POST', '/api/v1/agent/avatar', raw=pic, headers={'Content-Type': 'image/png'})
    deadline = time.time() + 8
    while time.time() < deadline and not any(m.get('method') == 'Fetch.requestPaused' for m in list(c.events)):
      time.sleep(0.1)
    self.assertTrue(any(m.get('method') == 'Fetch.requestPaused' for m in list(c.events)), 'the picture was never requested')
    gem.call('DELETE', '/api/v1/agent/avatar')
    deadline = time.time() + 8
    while time.time() < deadline and not self.frame_eval(c, 'Probe356', f"window.__changes.some((m) => '{did}' in m)"):
      time.sleep(0.2)
    initials = self.frame_eval(c, 'Probe356', f"window.__changes.filter((m) => '{did}' in m).pop()['{did}']")
    self.assertTrue(initials.startswith('data:image/svg+xml') and '0f6e66' not in initials, initials[:120])
    for m in [m for m in list(c.events) if m.get('method') == 'Fetch.requestPaused']:
      try:
        c.send('Fetch.continueRequest', {'requestId': m['params']['requestId']})
      except Exception:  # noqa: BLE001  (a request the page already gave up on)
        pass
    c.send('Fetch.disable', {})
    time.sleep(1.2)
    last = self.frame_eval(c, 'Probe356', f"[window.__changes.filter((m) => '{did}' in m).length, window.__changes.filter((m) => '{did}' in m).pop()['{did}'], LyraWidget.avatars.url({did})]")
    self.assertEqual(last, [1, initials, initials])
    self.clean(c, allow=('net::ERR',))

  def test_r3_leaving_the_thread_docks_and_a_hidden_thread_never_takes_the_dock(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    floating = f"document.querySelector({k})?.classList.contains('is-floating')"
    for leave in ("setTab('projects')", "openSectionFromQuick('projects')"):
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
      c.wait_for(floating, timeout=3)
      c.eval(f"{leave}, true")
      c.wait_for(f"!{floating} && document.querySelectorAll(':popover-open').length === 0", timeout=3)
      c.eval("setTab('chats'), true")
      c.wait_for(f"!!document.querySelector({k})?.getClientRects().length", timeout=6)
    c.close()
    p = self.page(390, 844)
    self.open_conv(p)
    self.ready(p, mid)
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    p.wait_for(floating, timeout=3)
    p.eval("goBackToList(), true")
    p.wait_for(f"!{floating} && document.querySelectorAll(':popover-open').length === 0", timeout=3)
    p.eval(f"openConv({self.conv}, {{ user: true }}), true")          # tapping the chat again, as a phone does
    p.wait_for(f"!!document.querySelector({k})?.getClientRects().length", timeout=6)
    self.ready(p, mid)
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    p.wait_for(floating, timeout=3)
    # The thread goes away under the dock (no layout): a resize puts the card back instead of pinning it at top: 0.
    p.eval("document.getElementById('messages').style.display = 'none', window.dispatchEvent(new Event('resize')), true")
    p.wait_for(f"!{floating} && !document.querySelector({k}).style.top && !document.getElementById('messages').classList.contains('lw-dock-pad')", timeout=3)
    p.eval("document.getElementById('messages').style.display = '', true")
    self.clean(p)

  def test_r3_chat_lines_wait_for_a_cold_or_a_swapped_frame(self):
    import threading
    w = self.probe()
    mid = w['id']
    gem = self.home.agents['gem']
    seen = threading.Event()
    go = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', seen=seen)
    c = self.page()
    self.open_conv(c)
    self.assertTrue(seen.wait(10), 'the bundle read was never made')
    time.sleep(0.5)                                   # its state read (sent alongside) has answered
    gem.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'said while the frame loads'})
    time.sleep(0.8)
    go.set()
    self.ready(c, mid)
    got = self.frame_eval(c, 'Probe356', '[LyraWidget.state.recent_chat.map((m) => m.body), window.__lines.map((m) => m.body)]')
    self.assertEqual(sum(x.count('said while the frame loads') for x in got), 1, got)
    # A hot swap: the new bundle's read is held while a line comes; the new frame hears it once.
    self.watch_loads(c, mid)
    seen2 = threading.Event()
    go2 = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', seen=seen2)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': PROBE + '<!-- v2 -->'})
    self.assertTrue(seen2.wait(10), 'the new bundle was never read')
    time.sleep(0.5)
    gem.call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'said during the swap'})
    time.sleep(0.8)
    go2.set()
    c.wait_for(f"(() => {{ const f = document.querySelector({json.dumps(self.card(mid) + ' iframe')}); return !!f && f !== window.__f; }})()", timeout=8)
    self.ready(c, mid)
    deadline = time.time() + 8
    while time.time() < deadline:
      got = self.frame_eval(c, 'Probe356', '[LyraWidget.state.recent_chat.map((m) => m.body), window.__lines.map((m) => m.body)]')
      if any('said during the swap' in x for x in got):
        break
      time.sleep(0.2)
    self.assertEqual(sum(x.count('said during the swap') for x in got), 1, got)
    self.clean(c)

  def test_r3_docking_far_away_unloads_and_a_swap_after_leaving_builds_no_frame(self):
    import threading
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    tall = '\n\n'.join(f'Line {j} of a long note that keeps the widget far above.' for j in range(6))
    for i in range(30):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Note {i + 1}.\n\n' + tall})
    c.wait_for("S.msgs.filter((m) => m.body && m.body.startsWith('Note ')).length === 30", timeout=12)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.4)
    self.assertTrue(c.eval(f"!!document.querySelector({k} + ' iframe')"))      # floating: never unloaded for distance
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Dock widget"]')
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    far = c.eval(f"(() => {{ const r = document.querySelector({k}).getBoundingClientRect(), b = document.getElementById('messages').getBoundingClientRect();"
                 " return b.top - r.bottom > 3 * b.height; })()")
    self.assertTrue(far)
    c.wait_for(f"!document.querySelector({k} + ' iframe') && document.querySelector({k}).dataset.state === 'unmounted'", timeout=3)
    self.assertEqual(c.eval("[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"), [0, 0])
    # A swap staged while the viewer leaves the chat: the old frame is retired and no new one is built off screen.
    self.show(c, mid)
    self.ready(c, mid)
    seen = threading.Event()
    go = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', seen=seen)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': PROBE + '<!-- v3 -->'})
    self.assertTrue(seen.wait(10))
    convs = self.home.owner.call('GET', '/api/v1/conversations')
    cid2 = next(cv['id'] for cv in (convs.get('conversations') or convs) if cv['id'] != self.conv)
    self.open_conv(c, cid2)
    go.set()
    time.sleep(1.2)
    self.assertEqual(c.eval("[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"), [0, 0])
    self.clean(c)

  def test_r3_text_view_reflows_the_stage_and_float_follows_a_growing_composer(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({k}).matches(':popover-open')", timeout=3)
    fill = (f"(() => {{ const k = document.querySelector({k}), t = k.querySelector('.lw-text'), s = k.querySelector('.lw-strip').getBoundingClientRect();"
            " const want = Math.round(innerHeight - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight - (t.hidden ? 0 : t.offsetHeight));"
            " return Math.round(k.querySelector('iframe').getBoundingClientRect().height) === want && s.bottom <= k.getBoundingClientRect().bottom + 0.5; })()")
    c.wait_for(fill, timeout=4)
    for label in ('View as text', 'Hide text'):
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
      c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
      c.eval(f"[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === {json.dumps(label)}).click(), true")
      c.wait_for(f"document.querySelector({k} + ' .lw-text').hidden === {json.dumps(label == 'Hide text')}", timeout=3)
      c.wait_for(fill, timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).matches(':popover-open')", timeout=3)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    # Task #440: a float is free to cover the composer, so a growing draft no longer pushes it up; it stays put.
    rect = f"JSON.stringify((({{left, top, width, height}}) => [left, top, width, height].map(Math.round))(document.querySelector({k}).getBoundingClientRect()))"
    before = c.eval(rect)
    self.click(c, '#compose-body')
    c.send('Input.insertText', {'text': '\n'.join(f'draft line {i}' for i in range(8))})
    c.wait_for("document.getElementById('compose-body').getBoundingClientRect().height > 80", timeout=4)
    time.sleep(0.2)
    self.assertEqual(c.eval(rect), before)
    self.clean(c)

  def test_r3_crossing_the_phone_breakpoint_while_floating(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.watch_loads(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    state = (f"(() => {{ const k = document.querySelector({k}), d = k.querySelector('.lw-tool.dockt');"
             " return [k.classList.contains('is-dock'), k.classList.contains('is-min'), d.hidden, d.getAttribute('aria-label'),"
             " k.querySelector('.lw-tool.float').getAttribute('aria-label'), document.getElementById('messages').classList.contains('lw-dock-pad'),"
             " document.querySelector('.lw-held span')?.textContent]; })()")
    c.eval("S.view.mobileChatView = 'thread', saveView(), true")    # the thread is what a phone shows (not the list)
    phone = [True, False, False, 'Collapse dock', 'Put back in the chat', True, 'Docked at the top']
    desk = [False, False, True, 'Collapse dock', 'Dock widget', False, 'Floating']
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for(f"JSON.stringify({state}) === {json.dumps(json.dumps(phone, separators=(',', ':')))}", timeout=4)
    self.click(c, self.card(mid) + ' .lw-tool.dockt')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-min')", timeout=3)
    c.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    c.wait_for(f"JSON.stringify({state}) === {json.dumps(json.dumps(desk, separators=(',', ':')))}", timeout=4)
    self.assertEqual(c.eval(f"document.querySelector({k}).style.width"), f"{self.rect(c, self.card(mid))[2]}px")
    c.send('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True})
    c.wait_for(f"JSON.stringify({state}) === {json.dumps(json.dumps(phone, separators=(',', ':')))}", timeout=4)
    self.assertEqual(self.same_frame(c, mid), [True, 0])
    self.clean(c)

  def test_r3_the_collapsed_dock_menu_is_whole_and_the_pin_follows_float_at_once(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    p = self.page(390, 844)
    self.open_conv(p)
    self.ready(p, mid)
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    p.wait_for(f"document.querySelector({k}).classList.contains('is-dock')", timeout=3)
    self.click(p, self.card(mid) + ' .lw-tool.dockt')
    p.wait_for(f"document.querySelector({k}).classList.contains('is-min')", timeout=3)
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="More"]')
    p.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    whole = p.eval("""[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => { const r = b.getBoundingClientRect();
      return [b.textContent, document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === b]; })""")
    # Task #357/#377/#381: floating, More holds Reload (never Collapse), unified Pin message (never Pin to banner), and Copy link.
    names = [name for name, _ in whole]
    self.assertIn('Reload widget', names, whole)
    self.assertIn('View as text', names, whole)
    self.assertIn('Pin message', names, whole)
    self.assertIn('Copy link', names, whole)
    self.assertNotIn('Collapse widget', names, whole)
    self.assertNotIn('Pin to banner', names, whole)
    self.assertTrue(all(ok for _, ok in whole), whole)
    p.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'View as text').click(), true")
    p.wait_for(f"!document.querySelector({k} + ' .lw-text').hidden && !document.querySelector('.lw-menu')"
               f" && !document.querySelector({k}).classList.contains('has-menu')", timeout=3)
    p.close()
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    for i in range(14):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Later note {i + 1}, to push the widget up.'})
    c.wait_for("S.msgs.filter((m) => m.body && m.body.startsWith('Later note')).length === 14", timeout=10)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.2)
    self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))
    c.eval(f"widgetsUI.openRuntime({mid}, {{ convId: {self.conv} }}), true")
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating') && !document.querySelector('.lw-pin')", timeout=3)
    c.eval(f"document.querySelector({k} + ' .lw-tool.float').focus(), true")
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating') && !document.querySelector('.lw-pin')", timeout=3)
    self.clean(c)

  # --- R4 regressions ----------------------------------------------------------------------------------------------

  def push_far(self, c, tag, n=30):
    tall = '\n\n'.join(f'Line {j} of a long note that keeps the widget far above.' for j in range(6))
    for i in range(n):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Note {tag}-{i + 1}.\n\n' + tall})
    c.wait_for(f"S.msgs.filter((m) => m.body && m.body.startsWith('Note {tag}-')).length === {n}", timeout=15)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.4)

  def test_r4_float_to_full_view_far_away_keeps_the_frame_and_the_draft(self):
    for width, height, float_label in ((1440, 900, 'Float widget'), (390, 844, 'Dock at the top')):
      w = self.probe(DRAFT)                         # each pass sends its own widget, the newest message in the chat
      mid = w['id']
      k = json.dumps(self.card(mid))
      c = self.page(width, height)
      self.open_conv(c)
      self.show(c, mid)
      self.ready(c, mid)
      self.watch_loads(c, mid)
      self.click(c, self.card(mid) + f' .lw-tool[aria-label="{float_label}"]')
      c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
      self.frame_eval(c, 'Draft356', "document.getElementById('draft').value = 'a draft typed while floating', true")
      self.push_far(c, width)
      far = c.eval(f"(() => {{ const r = document.querySelector('.lw-held').getBoundingClientRect(), b = document.getElementById('messages').getBoundingClientRect();"
                   " return b.top - r.bottom > 3 * b.height; })()")
      self.assertTrue(far, width)
      # Item 1: float to full view is not a return inline: the far placeholder never unloads the frame or its draft.
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Open full view"]')
      c.wait_for(f"document.querySelector({k}).matches('.is-expanded:popover-open')", timeout=3)
      time.sleep(0.4)
      self.assertEqual(self.same_frame(c, mid), [True, 0], width)
      self.assertEqual(self.frame_eval(c, 'Draft356', "document.getElementById('draft').value"), 'a draft typed while floating')
      self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"), width)       # no pinned bar beside full view
      # Closing full view is a return inline: far away, the distance rule applies there.
      self.click(c, self.card(mid) + ' .lw-tool[aria-label="Close full view"]')
      c.wait_for(f"!document.querySelector({k}).classList.contains('is-expanded') && !document.querySelector({k} + ' iframe')", timeout=3)
      self.clean(c)
      c.close()

  def test_r4_a_chat_switch_or_a_late_first_bundle_leaves_no_frame(self):
    import threading
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    cid2 = c.eval(f"[...document.querySelectorAll('#conv-list .conv-row[data-conv-id]')].map((r) => +r.dataset.convId).find((x) => x !== {self.conv})")
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.assertEqual(c.eval('widgetsUI.frames()'), 1)
    # Item 2: switching chats in the sidebar while floating (the keyboard was in the frame) retires the frame and its port
    # at once.
    self.frame_eval(c, 'Probe356', "document.getElementById('say').focus(), true")
    self.click(c, f'#conv-list .conv-row[data-conv-id="{cid2}"]')
    c.wait_for(f"S.conv && S.conv.id === {cid2} && S.msgsConvId === {cid2}", timeout=10)
    self.assertEqual(c.eval("[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length, document.querySelectorAll(':popover-open').length]"), [0, 0, 0])
    # Back: the card mounts and runs again.
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    c.close()
    # A first bundle read still out when the viewer switches chats: once it answers, no frame is built off the page.
    seen = threading.Event()
    go = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', seen=seen)
    c = self.page()
    self.open_conv(c)
    self.assertTrue(seen.wait(10), 'the bundle read was never made')
    self.open_conv(c, cid2)
    go.set()
    c.wait_for(f"performance.getEntriesByType('resource').some((e) => e.name.includes('/messages/{mid}/widget/bundle') && e.responseEnd > 0)", timeout=6)
    time.sleep(0.3)
    self.assertEqual(c.eval("[widgetsUI.frames(), document.querySelectorAll('.lw-frame').length]"), [0, 0])
    self.clean(c)

  # --- Task #357: the Dock-back button in a floating card ----------------------------------------------------------

  def test_357_float_shows_a_dock_pill_on_a_desktop_and_a_dock_icon_on_the_phone(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    face = (f"(() => {{ const k = document.querySelector({k}), b = k.querySelector('.lw-tool.float'), r = b.getBoundingClientRect();"
            " const vis = [...k.querySelectorAll('.lw-tools .lw-tool')].filter((x) => x.getClientRects().length);"
            " return { icon: b.querySelector('svg').dataset.icon || null, text: b.textContent.trim(), pill: b.classList.contains('is-pill'),"
            " label: b.getAttribute('aria-label'), tip: b.dataset.tip, pressed: b.getAttribute('aria-pressed'),"
            " tools: vis.map((x) => x.getAttribute('aria-label')), rightmost: vis.every((x) => x === b || x.getBoundingClientRect().right <= r.left + 1),"
            " seen: vis.slice().sort((p, q) => p.getBoundingClientRect().left - q.getBoundingClientRect().left).map((x) => x.getAttribute('aria-label')) }; })()")
    inline = c.eval(face)
    self.assertEqual({x: inline[x] for x in ('text', 'pill', 'label')}, {'text': '', 'pill': False, 'label': 'Float widget'})
    self.assertEqual(inline['tools'], ['Open full view', 'Float widget', 'Reload widget', 'Collapse widget', 'More'])
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    # i. Desktop float: the dock icon and "Dock" as a pill at the far right; Reload and Collapse step aside (DOM order kept).
    got = c.eval(face)
    self.assertEqual(got, {'icon': 'dock', 'text': 'Dock', 'pill': True, 'label': 'Dock widget', 'tip': 'Dock back into the chat (Esc)',
                           'pressed': 'true', 'tools': ['Open full view', 'Dock widget', 'More'], 'rightmost': True,
                           'seen': ['Open full view', 'More', 'Dock widget']})
    self.assertEqual(c.eval(f"[...document.querySelector({k} + ' .lw-tools').children].map((x) => x.classList.contains('float') ? 'float' : '').indexOf('float')"), 2)
    # ii. More holds Reload (never Collapse) while floating, and Reload reruns the frame in place, still floating.
    self.watch_loads(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    menu_desk = c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")
    self.assertIn('Reload widget', menu_desk)
    self.assertIn('View as text', menu_desk)
    self.assertIn('Pin message', menu_desk)
    self.assertIn('Copy link', menu_desk)
    self.assertNotIn('Collapse widget', menu_desk)
    self.assertNotIn('Pin to banner', menu_desk)
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Reload widget').click(), true")
    c.wait_for(f"(() => {{ const f = document.querySelector({k} + ' iframe'); return !!f && f !== window.__f; }})()", timeout=6)
    self.ready(c, mid)
    self.assertTrue(c.eval(f"document.querySelector({k}).classList.contains('is-floating')"))
    # iii. At the 300 px floor the header still fits: nothing overflows, the title shows whole, the private chip moves to the strip.
    x, y, wd, ht = self.rect(c, self.card(mid))
    self.drag(c, x + wd - 5, y + ht - 5, -5000, -5000)
    self.assertEqual(self.rect(c, self.card(mid))[2], 300)
    fit = c.eval(f"""(() => {{ const k = document.querySelector({k}), h = k.querySelector('.lw-head'), r = k.getBoundingClientRect();
      const vis = [...h.querySelectorAll('.lw-tool')].filter((x) => x.getClientRects().length);
      return {{ overflow: h.scrollWidth > h.clientWidth + 1, inside: vis.every((x) => {{ const b = x.getBoundingClientRect(); return b.left >= r.left && b.right <= r.right - 1; }}),
        title: (() => {{ const e = h.querySelector('.lw-title'); return e.clientWidth >= 30 && e.scrollWidth <= e.clientWidth + 1; }})(),
        chip: k.querySelector('.lw-head .lw-private').hidden,
        strip: !!k.querySelector('.lw-strip .lw-private') }}; }})()""")
    self.assertEqual(fit, {'overflow': False, 'inside': True, 'title': True, 'chip': True, 'strip': True})
    # iv. Task #402 Option B 2-step Escape inside a floating iframe: first Escape moves focus out to chrome (still floating);
    #     second Escape docks it back to the Float icon with focus on the Float button.
    self.click_frame(c, mid, 40, 18)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating') && document.activeElement.tagName !== 'IFRAME'"
               f" && document.querySelector({k}).contains(document.activeElement)", timeout=3)
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    back = c.eval(face)
    self.assertEqual({x: back[x] for x in ('icon', 'text', 'pill', 'label', 'pressed', 'tools')},
                     {'icon': 'float', 'text': '', 'pill': False, 'label': 'Float widget', 'pressed': 'false',
                      'tools': ['Open full view', 'Float widget', 'Reload widget', 'Collapse widget', 'More']})
    self.assertEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'Float widget')
    self.clean(c)
    c.close()
    # v. Phone top dock: the dock icon alone, labelled "Put back in the chat", paired with the dock's collapse button at the right.
    p = self.page(390, 844)
    self.open_conv(p)
    self.ready(p, mid)
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="Dock at the top"]')
    p.wait_for(f"document.querySelector({k}).classList.contains('is-dock')", timeout=3)
    ph = p.eval(face)
    self.assertEqual({x: ph[x] for x in ('icon', 'text', 'pill', 'label', 'tip', 'rightmost')},
                     {'icon': 'dock', 'text': '', 'pill': False, 'label': 'Put back in the chat', 'tip': 'Put back in the chat', 'rightmost': True})
    self.assertEqual(ph['seen'][-2:], ['Collapse dock', 'Put back in the chat'])
    self.click(p, self.card(mid) + ' .lw-tool[aria-label="More"]')
    p.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    menu_phone = p.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].map((b) => b.textContent)")
    self.assertIn('Reload widget', menu_phone)
    self.assertIn('View as text', menu_phone)
    self.assertIn('Pin message', menu_phone)
    self.assertIn('Copy link', menu_phone)
    self.assertNotIn('Collapse widget', menu_phone)
    self.assertNotIn('Pin to banner', menu_phone)
    self.clean(p)

  def test_357_r2_a_menu_action_keeps_the_keyboard_in_the_floating_card(self):
    w = self.probe()
    mid = w['id']
    k = json.dumps(self.card(mid))
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.watch_loads(c, mid)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    self.assertEqual(c.eval("document.querySelector('.lw-menu .ctx-item:nth-child(1)').textContent"), 'Reload widget')
    self.click(c, '.lw-menu .ctx-item:nth-child(1)')           # a real click: the item takes focus, then goes with the menu
    c.wait_for(f"(() => {{ const f = document.querySelector({k} + ' iframe'); return !!f && f !== window.__f; }})()", timeout=6)
    self.ready(c, mid)
    # The keyboard is back on More, inside the card; Escape docks at once without a click in the frame first.
    self.assertEqual(c.eval("[document.querySelector('.lw-menu'), document.activeElement.getAttribute('aria-label')]"), [None, 'More'])
    self.key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({k}).classList.contains('is-floating')", timeout=3)
    self.assertEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'Float widget')
    self.clean(c)

  # --- Task #359: a cached widget bundle never claims a newer build ------------------------------------------------

  def test_359_a_cached_bundle_after_a_deploy_never_shows_the_update_banner(self):
    from lyra_server import web
    w = self.send_widget('gem', STATIC, 'static', title='Static', height_hint=160)
    mid = w['id']
    c = self.page()
    c.send('Network.setCacheDisabled', {'cacheDisabled': False})      # the HTTP cache is what serves the old header
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    skew = "[document.getElementById('build-skew-banner').hidden, LyraLazy.isSkewed()]"
    self.assertEqual(c.eval(skew), [True, False])
    # A deploy: fresh answers now carry another build; the bundle stays cached under the old one.
    # (index.html recomputes the build on every load, so the deploy replaces the function the headers call.)
    old = web.static_build_id()
    self.addCleanup(setattr, web, 'static_build_id', web.static_build_id)
    new = 'f00dfeed' if old != 'f00dfeed' else 'feedf00d'
    web.static_build_id = lambda refresh=False: new
    # Task #447: the board's own store would answer first; without it the HTTP cache does, which is what this test is about.
    c.eval("new Promise((r) => { const q = indexedDB.deleteDatabase('lyra-widget-bundles-v1-' + S.me.principal_id); q.onsuccess = q.onerror = () => r(true); })")
    c.send('Page.reload', {})
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c)
    self.show(c, mid)
    self.ready(c, mid)
    hit = c.eval(f"""(() => {{ const e = performance.getEntriesByType('resource').filter((x) => x.name.includes('/messages/{mid}/widget/bundle')).pop();
      return !!e && e.transferSize === 0 && e.decodedBodySize > 0; }})()""")
    self.assertTrue(hit, 'the bundle should come from the HTTP cache (with the old X-Lyra-Build)')
    self.assertEqual(c.eval("fetch('/api/v1/board').then((r) => r.headers.get('X-Lyra-Build'))"), new)
    time.sleep(0.4)
    self.assertEqual(c.eval(skew), [True, False])
    # Positive control: a fresh (no-store) answer under yet another build still says Lyra was updated.
    web.static_build_id = lambda refresh=False: 'abcd1234'
    c.eval("api('GET', '/api/v1/board').then(() => true)")
    c.wait_for("!document.getElementById('build-skew-banner').hidden && LyraLazy.isSkewed() === true", timeout=5)
    self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task356JoinedOrgE2E(unittest.TestCase):
  """A joined org's widget gets the same chat and avatars, only through that org's worker (the Task #335 harness)."""

  _j = t351.Task351JoinedOrgE2E
  board_click = _j.board_click
  board_point = _j.board_point
  _click_and_wait_reload = _j._click_and_wait_reload
  _start_tls_server = _j._start_tls_server
  _stop_server = _j._stop_server
  _setup_partner_org = _j._setup_partner_org
  _login_chrome_owner = _j._login_chrome_owner
  orgs = _j.orgs
  open_thread = _j.open_thread
  go = _j.go
  frame_eval = t351.Task351E2E.frame_eval
  del _j

  @classmethod
  def setUpClass(cls):
    base = t351.Task351JoinedOrgE2E._base
    base.setUpClass()                      # Chrome and an openssl binary for the test certificates, or skip
    cls.openssl = base.openssl

  def test_a_joined_widget_chats_and_shows_faces_through_that_org_only(self):
    o = self.orgs('v2', second=True)
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, gpid, epid = partner['e_proj']['conversation_id'], partner['guest_pid'], partner['e_pid']
    with partner['ext']['app'].db.tx() as conn:           # the guest may already message agents (chat needs a post grant)
      conn.execute('UPDATE guest_invites SET can_message_agents=1 WHERE guest_id=?', (gpid,))
    # Someone in that org this guest never sees: an agent that joined but is in no chat of the guest's.
    import ssl
    from test_task310_b2_e2e import _HttpsClient
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    _, inv = partner['e_owner'].call('POST', '/api/v1/admin/invites', {'display_name': 'Hidden', 'handle': 'hidden'})
    _, joined = _HttpsClient(partner['ext']['base'], ctx).call('POST', '/api/v1/join', {
      'invite_code': inv['code'], 'client_key': 'hidden-client-key-356', 'handle': 'hidden', 'host': 'ext-box', 'provider': 'codex',
      'runtime': 'codex', 'connector': 'lyra-link', 'address': 'codex://ext-box/hidden', 'modes': ['queue']})
    hid = joined['principal']['id']
    owner_pid = partner['ext']['app'].db.one("SELECT id FROM principals WHERE kind='owner' ORDER BY id LIMIT 1")[0]
    members = {r[0] for r in partner['ext']['app'].db.all('SELECT principal_id FROM conversation_members WHERE conversation_id=?', (cid,))}
    self.assertNotIn(hid, members)
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': PROBE, 'mode': 'live', 'title': 'Partner probe', 'summary': 'A probe from the partner org', 'height_hint': 160,
      'public': {}, 'private_states': {str(gpid): {'code': 1}}})
    mid = sent['message']['id']
    partner['e_agent'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'partner line one'})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.go(c, org_id, cid)
    card = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, card + ' .lw-run')
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'ready'", timeout=12)
    # i. Chat: the boot lines and a new partner line arrive through that org's worker; a click posts as this guest there.
    self.assertEqual(self.frame_eval(c, 'Probe356', 'LyraWidget.state.recent_chat.map((m) => m.body)'), ['partner line one'])
    partner['e_agent'].call('POST', f'/api/v1/messages/{mid}/widget/chat', {'body': 'partner line two'})
    deadline = time.time() + 10
    while time.time() < deadline and 'partner line two' not in json.dumps(self.frame_eval(c, 'Probe356', 'window.__lines.map((m) => m.body)')):
      time.sleep(0.3)
    self.assertEqual(self.frame_eval(c, 'Probe356', 'window.__lines.map((m) => m.body)'), ['partner line two'])
    c.eval(f"document.querySelector({json.dumps(card + ' iframe')}).scrollIntoView({{block: 'center'}}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))")
    x, y = c.eval(f"(() => {{ const b = document.querySelector({json.dumps(card + ' iframe')}).getBoundingClientRect(); return [b.left + 40, b.top + 18]; }})()")
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    deadline = time.time() + 10
    while time.time() < deadline and not self.frame_eval(c, 'Probe356', 'window.__said && window.__said.id'):
      time.sleep(0.3)
    self.assertEqual(self.frame_eval(c, 'Probe356', 'window.__said.sender.id'), gpid)
    self.assertEqual([tuple(r) for r in partner['ext']['app'].db.all(
      'SELECT sender_principal_id, body FROM widget_chat_messages WHERE widget_message_id=? ORDER BY id', (mid,))],
      [(epid, 'partner line one'), (epid, 'partner line two'), (gpid, 'hello from the frame')])
    time.sleep(0.8)
    self.assertEqual(self.frame_eval(c, 'Probe356', 'window.__lines.map((m) => m.body)'), ['partner line two', 'hello from the frame'])
    # ii. Faces: this guest and the chat's agent (a picture fetched by the worker, drawn as 64 x 64); the org's Owner
    # only if this chat shows them; an agent outside the chat and an unknown id are null.
    ids = [gpid, epid, owner_pid, hid, 987654321]
    got = self.frame_eval(c, 'Probe356', f"LyraWidget.avatars.get({json.dumps(ids)})")
    self.assertTrue(got[str(gpid)].startswith('data:image/'), got)
    self.assertRegex(got[str(epid)], r'^data:image/(webp|png);base64,')
    self.assertIsNone(got['987654321'])
    self.assertIsNone(got[str(hid)])
    if owner_pid not in members:
      self.assertIsNone(got[str(owner_pid)])
    self.assertFalse(any(isinstance(v, str) and ('/api/' in v or 'blob:' in v or 'http' in v.replace('http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg', ''))
                         for v in got.values()), got)
    # iii. Float works here too, and switching to another org's chat docks it.
    self.board_click(c, card + ' .lw-tool[aria-label="Float widget"]')
    c.wait_for(f"document.querySelector({json.dumps(card)}).matches('.is-floating:popover-open')", timeout=4)
    cid2 = o['second']['e_proj']['conversation_id']
    o['second']['e_owner'].call('POST', f'/api/v1/conversations/{cid2}/messages', {'body': 'A note in the other org.'})
    self.go(c, o['second_org'], cid2)
    c.wait_for("document.querySelectorAll(':popover-open').length === 0 && !document.querySelector('.lw-card.is-floating')", timeout=6)
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)

  def test_r3_home_sign_out_drops_every_joined_widget(self):
    o = self.orgs('r3')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, gpid = partner['e_proj']['conversation_id'], partner['guest_pid']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': PROBE, 'mode': 'live', 'title': 'Partner probe', 'summary': 'A probe from the partner org', 'height_hint': 160,
      'public': {}, 'private_states': {str(gpid): {'code': 1}}})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.go(c, org_id, cid)
    card = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, card + ' .lw-run')
    c.wait_for(f"document.querySelector({json.dumps(card)})?.dataset.state === 'ready'", timeout=12)
    self.assertEqual(self.frame_eval(c, 'Probe356', "LyraWidget.avatars.get([" + str(gpid) + "]).then((m) => typeof m['" + str(gpid) + "'])"), 'string')
    self.assertGreater(c.eval('widgetsUI.count()'), 0)
    # Item 1: signing out of Home drops every joined org's cards, frames, run approvals and avatar copies.
    c.eval("showLogin(true), true")
    c.wait_for("!document.querySelector('#login').hidden", timeout=6)
    c.wait_for("widgetsUI.count() === 0 && widgetsUI.frames() === 0 && document.querySelectorAll('.lw-frame').length === 0", timeout=4)


if __name__ == '__main__':
  unittest.main()
