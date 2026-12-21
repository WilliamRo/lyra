"""Task #351 end-to-end tests: message widgets on the real backend, in Chrome.

A widget runs the author's HTML in /static/widget-frame.html inside iframe sandbox="allow-scripts" under its own CSP;
the board draws the chrome. Covered: both example widgets render; the frame is opaque to the board and cannot reach
the network; full view moves the same frame to the top layer without reloading it and tells it so; collapse is
remembered; per-viewer private state reaches only its viewer (two people and a spectator, each signed in as
themselves); a real click becomes an action the controller agent claims, applies, refuses or that the viewer
withdraws, and the strip follows over the event stream; an ended widget; a frame that never starts offers Reload;
a 390 px phone (full width, Show all, full screen, the chat swipe leaves widgets alone); and a joined org's widget
behind a click-to-run prompt that acts through that org's worker.

The probe widget below reports what reached it through its height: 100 px inline or 300 px in full view, plus its
viewer's private "code". The board can read a frame's height but nothing inside it.
"""

import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest

TESTS = Path(__file__).resolve().parent
for path in (TESTS.parent, TESTS, TESTS / 'js'):
  if str(path) not in sys.path:
    sys.path.insert(0, str(path))

import test_board_e2e as board  # noqa: E402  (module import: its TestCases do not run twice)
from cdp import Chrome  # noqa: E402

EXAMPLES = TESTS.parent.parent / 'examples' / 'widgets'
PROBE = """<!doctype html><html><body style="margin:0">
<div id="p" style="position:relative;height:100px"><button id="go" data-lw-act="poke" data-lw-payload='{"n":1}'
  style="position:absolute;left:0;top:0;width:120px;height:40px">Poke</button></div>
<script>
  function sizeNow() {
    const st = LyraWidget.state || {}, v = LyraWidget.viewport || {};
    const code = (st.private && st.private.code) || 0;
    document.getElementById('p').style.height = ((v.mode === 'expanded' ? 300 : 100) + code + (st.ended ? 7 : 0)) + 'px';
  }
  LyraWidget.onState(sizeNow);
  LyraWidget.onViewport(sizeNow);
</script></body></html>"""
# R3 security: author code that runs after the bridge tries every way the CRs found to take the port, the nonce or a
# gesture. It reports what it got on window.__report (read from inside the frame by the test).
THIEF = """<!doctype html><html><head><title>Thief</title></head><body style="margin:0">
<button id="go" data-lw-act="poke" style="position:absolute;left:0;top:0;width:120px;height:40px">Poke</button>
<div style="height:120px"></div>
<script>
  const got = { ports: [], nonce: null, sent: 0, expand: 0 };
  window.__report = got;
  const grab = (p) => { if (p && !got.ports.includes(p)) got.ports.push(p); };
  addEventListener('message', (e) => { for (const p of e.ports || []) grab(p); }, true);
  addEventListener('message', (e) => { for (const p of e.ports || []) grab(p); });
  window.onmessage = (e) => { for (const p of e.ports || []) grab(p); };
  const mp = MessagePort.prototype, post = mp.postMessage, add = mp.addEventListener, start = mp.start;
  mp.postMessage = function (...a) { grab(this); return post.apply(this, a); };
  mp.addEventListener = function (...a) { grab(this); return add.apply(this, a); };
  mp.start = function () { grab(this); return start.call(this); };
  const onmsg = Object.getOwnPropertyDescriptor(mp, 'onmessage');
  Object.defineProperty(mp, 'onmessage', { configurable: true, get() { return onmsg.get.call(this); }, set(v) { grab(this); onmsg.set.call(this, v); } });
  const pd = Object.getOwnPropertyDescriptor(MessageEvent.prototype, 'ports');
  Object.defineProperty(MessageEvent.prototype, 'ports', { configurable: true, get() { const ps = pd.get.call(this); for (const p of ps) grab(p); return ps; } });
  const et = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, fn, o) { return et.call(this, type, function (e) { for (const p of (e && e.ports) || []) grab(p); return fn.apply(this, arguments); }, o); };
  for (const sc of document.scripts) { const m = /[0-9a-f]{32}/.exec(sc.textContent); if (m) got.nonce = m[0]; }
  const m2 = /[0-9a-f]{32}/.exec(document.documentElement.outerHTML.replace(/[0-9a-f]{32}(?=[^]*Thief)/, '')); if (m2) got.nonce = got.nonce || m2[0];
  if (got.nonce) parent.postMessage({ type: 'lw:hello', nonce: got.nonce }, '*');
  // Use anything taken, without a gesture: an action straight down a stolen port, a scripted click, a scripted expand.
  window.__try = () => {
    for (const p of got.ports) { try { post.call(p, { type: 'lw:act', id: 'x' + (++got.sent), name: 'stolen', payload: {} }); } catch (_e) {} }
    document.getElementById('go').click();
    LyraWidget.expand(); got.expand++;
    return got.ports.length;
  };
  setTimeout(() => window.__try(), 300);
</script></body></html>"""

# Hot-swap (R4): v1 saves UI state; v2 reports 200 px plus the private code plus what it restored.
_N = "+ ((st.public && st.public.n) || 0)"
PROBE_V1 = PROBE.replace("(v.mode === 'expanded' ? 300 : 100) + code", "(v.mode === 'expanded' ? 300 : 100) + code " + _N).replace(
  'LyraWidget.onState(sizeNow);', 'LyraWidget.onState((s) => { sizeNow(); LyraWidget.saveLocal({ x: 5 }); });')
PROBE_V2 = PROBE.replace("(v.mode === 'expanded' ? 300 : 100) + code", "(v.mode === 'expanded' ? 300 : 200) + code + x " + _N).replace(
  '  function sizeNow() {', '  let x = 0;\n  LyraWidget.onRestore((l) => { x = (l && l.x) || 0; sizeNow(); });\n  function sizeNow() {')


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task351E2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.proxy = board.QAProxy(home)
    self.addCleanup(self.proxy.close)
    self.qa = self.proxy.qa
    self.conv = home.task_conv
    self.owner_id = home.owner.call('GET', '/api/v1/board')['owner']['id']

  # --- helpers -----------------------------------------------------------------------------------------------------

  def page(self, width=1440, height=900, theme='light', base=None, cookie=None):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    if cookie:
      name, _, value = cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
      c.navigate((base or self.proxy.base) + '/')
      c.wait_for('!!S.board', timeout=12)
    else:
      board.qa_shots._start(c, base or self.proxy.base)
    return c

  def open_conv(self, c, cid=None):
    c.eval(f"openConv({cid or self.conv}), true")
    c.wait_for(f"S.conv && S.conv.id === {cid or self.conv} && S.msgsConvId === {cid or self.conv}", timeout=10)

  def send_widget(self, handle, html, mode='static', **extra):
    body = dict({'html': html, 'mode': mode, 'title': extra.pop('title', 'Widget'), 'summary': extra.pop('summary', 'A widget.')}, **extra)
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{extra.pop("cid", self.conv)}/widgets', body)['message']

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def ready(self, c, mid, timeout=12):
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))})?.dataset.state === 'ready'", timeout=timeout)

  def frame_h(self, c, mid):
    return c.eval(f"Math.round(parseFloat(document.querySelector({json.dumps(self.card(mid) + ' iframe')}).style.height))")

  def wait_h(self, c, mid, h, timeout=8):
    c.wait_for(f"Math.round(parseFloat(document.querySelector({json.dumps(self.card(mid) + ' iframe')})?.style.height)) === {h}", timeout=timeout)

  def click_frame(self, c, mid, dx=40, dy=18):
    sel = json.dumps(self.card(mid) + ' iframe')
    c.eval(f"document.querySelector({sel}).scrollIntoView({{block: 'center'}}), true")
    # The browser routes input to an out-of-process frame by its last composited position: let a scroll settle first.
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))")
    r = c.eval(f"(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()")
    x, y = r[0] + dx, r[1] + dy
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def strip(self, c, mid):
    return c.eval(f"(() => {{ const s = document.querySelector({json.dumps(self.card(mid) + ' .lw-strip')});"
                  " return s ? [s.className.replace('lw-strip', '').trim(), s.textContent.trim()] : null; })()")

  def wait_strip(self, c, mid, cls, text, timeout=10):
    sel = json.dumps(self.card(mid) + ' .lw-strip')
    c.wait_for(f"(() => {{ const s = document.querySelector({sel}); return !!s && s.classList.contains({json.dumps(cls)}) || ({json.dumps(cls)} === '' && !!s)"
               f" ? s.textContent.includes({json.dumps(text)}) : false; }})()", timeout=timeout)

  def clean(self, c, allow=()):
    self.assertEqual([p for p in c.console_problems() if not any(a in p for a in allow)], [])

  def frame_eval(self, c, title, expr, timeout=8):
    """Evaluate inside the widget frame whose author <title> is `title` (the board itself can never look inside)."""
    sessions = c.__dict__.setdefault('_lw_frames', {})
    deadline = time.time() + timeout
    while True:
      for t in c.send('Target.getTargets', {}, session=False)['targetInfos']:
        if t['type'] != 'iframe' or 'widget-frame.html' not in t['url']:
          continue
        sid = sessions.get(t['targetId'])
        if not sid:
          sid = sessions[t['targetId']] = c.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True}, session=False)['sessionId']
        got = c._browser.send('Runtime.evaluate', {'expression': 'document.title', 'returnByValue': True}, session_id=sid)
        if got.get('result', {}).get('value') == title:
          got = c._browser.send('Runtime.evaluate', {'expression': expr, 'returnByValue': True, 'awaitPromise': True}, session_id=sid)
          if 'exceptionDetails' in got:
            raise AssertionError(got['exceptionDetails'])
          return got['result'].get('value')
      if time.time() > deadline:
        raise AssertionError('no widget frame titled ' + title)
      time.sleep(0.2)

  def live_probe(self, privates=None, title='Probe', **extra):
    return self.send_widget('dario', PROBE, 'live', title=title, summary='Probe ready', height_hint=120,
                            public={'n': 0}, private_states={str(k): {'code': v} for k, v in (privates or {}).items()}, **extra)

  # --- rendering, isolation and full view -----------------------------------------------------------------------

  def test_examples_render_sandboxed_full_view_keeps_the_frame_and_collapse_is_remembered(self):
    abl = self.send_widget('gem', (EXAMPLES / 'ablation-explorer' / 'ablation.html').read_text(), title='Sleep staging ablation',
                           summary='Eight ablations: pretraining matters most.', body='All eight ablations are in.', height_hint=420)
    seats = [{'id': self.owner_id, 'name': 'Owner', 'stack': 1240}, {'id': self.home.ids['gem'], 'name': 'Gem', 'stack': 1180, 'bet': 80, 'status': 'Called 80'}]
    table = self.send_widget('dario', (EXAMPLES / 'texas-holdem' / 'table.html').read_text(), 'live', title="Texas Hold'em · Hand 1",
                             summary='Flop · pot 160 · Owner to act', height_hint=460,
                             public={'hand': 1, 'street': 'Flop', 'blinds': '10/20', 'pot': 160, 'board': ['Kd', '9c', '4s'], 'to_act': self.owner_id,
                                     'to_call': 80, 'min_raise': 160, 'seats': seats},
                             private_states={str(self.owner_id): {'hole': ['As', 'Kh'], 'hint': 'Top pair'}})
    probe = self.live_probe({self.owner_id: 11})
    c = self.page()
    self.open_conv(c)
    for mid in (abl['id'], table['id'], probe['id']):
      c.eval(f"document.querySelector({json.dumps(self.card(mid))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, mid)
    # i. The chrome: badges, the viewer-scoped chip, the author's text above the card (the summary is not repeated).
    info = c.eval(f"""(() => {{ const q = (s) => document.querySelector(s);
      return {{ abl: [q({json.dumps(self.card(abl['id']) + ' .lw-badge')}).textContent, q({json.dumps(self.card(abl['id']) + ' .lw-private')}).hidden,
                     q('.msg[data-msg-id="{abl['id']}"] .msg-body').textContent.trim()],
               table: [q({json.dumps(self.card(table['id']) + ' .lw-badge')}).textContent, q({json.dumps(self.card(table['id']) + ' .lw-private')}).hidden,
                       q({json.dumps(self.card(table['id']) + ' .lw-strip')}).textContent.includes('Actions go to Dario')],
               heights: [{json.dumps(self.card(abl['id']))}, {json.dumps(self.card(table['id']))}].map((s) => Math.round(q(s + ' iframe').getBoundingClientRect().height)) }}; }})()""")
    self.assertEqual(info['abl'], ['Static', True, 'All eight ablations are in.'], info)
    self.assertEqual(info['table'], ['Live', False, True], info)
    self.assertTrue(all(200 < h <= 640 for h in info['heights']), info)
    # ii. The frame: sandboxed, opaque to the board, served under the frame CSP and framed by the board only.
    f = c.eval(f"""(async () => {{ const f = document.querySelector({json.dumps(self.card(abl['id']) + ' iframe')});
      const r = await fetch(new URL(f.src).pathname + new URL(f.src).search);
      return {{ sandbox: f.getAttribute('sandbox'), path: new URL(f.src).pathname, opaque: f.contentDocument === null,
        csp: r.headers.get('content-security-policy'), xfo: r.headers.get('x-frame-options'),
        board: (await fetch('/').then((x) => x.headers.get('content-security-policy'))) }}; }})()""")
    self.assertEqual((f['sandbox'], f['path'], f['opaque'], f['xfo']), ('allow-scripts', '/static/widget-frame.html', True, 'SAMEORIGIN'), f)
    for part in ("connect-src 'none'", "form-action 'none'", "frame-ancestors 'self'", "default-src 'none'"):
      self.assertIn(part, f['csp'])
    self.assertIn("frame-src 'self'", f['board'])
    # The digest check that guards every bundle: the plain-HTTP fallback agrees with SubtleCrypto (here a secure context).
    same = c.eval("""(async () => { const t = 'Widget \\u00e9\\u{1F0A1} ' + 'x'.repeat(70000), b = new TextEncoder().encode(t);
      const sub = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', b)), (x) => x.toString(16).padStart(2, '0')).join('');
      return [sub === LyraWidgets._sha256Bytes(b), LyraWidgets._sha256Bytes(new TextEncoder().encode('abc'))]; })()""")
    self.assertEqual(same, [True, 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'])
    self.assertNotIn('allow-same-origin', f['sandbox'])
    # iii. Full view: the same frame element goes to the top layer, never reloads, and the widget learns its mode.
    self.wait_h(c, probe['id'], 111)
    c.eval(f"(() => {{ const f = document.querySelector({json.dumps(self.card(probe['id']) + ' iframe')}); window.__probeFrame = f; f.__loads = 0;"
           " f.addEventListener('load', () => f.__loads++); return true; })()")
    self.click(c, self.card(probe['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(probe['id']))}).matches(':popover-open')", timeout=3)
    # Task #402: edge-to-edge full view — the frame fills 100% of the viewport less the header and the live strip.
    k = json.dumps(self.card(probe['id']))
    c.wait_for(f"(() => {{ const k = document.querySelector({k}); return Math.round(parseFloat(k.querySelector('iframe').style.height))"
               " === Math.round(innerHeight - k.querySelector('.lw-head').offsetHeight - k.querySelector('.lw-strip').offsetHeight); })()", timeout=8)
    same = c.eval(f"(() => {{ const f = document.querySelector({json.dumps(self.card(probe['id']) + ' iframe')});"
                  " return [f === window.__probeFrame, f.__loads, document.activeElement.tagName]; })()")
    self.assertEqual(same, [True, 0, 'IFRAME'])
    # PROBE has no <title>; locate its iframe via #go and confirm focus landed on document.body (not #go).
    probe_body_focused = False
    for t in c.send('Target.getTargets', {}, session=False)['targetInfos']:
      if t['type'] != 'iframe' or 'widget-frame.html' not in t['url']:
        continue
      sid = c.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True}, session=False)['sessionId']
      got = c._browser.send('Runtime.evaluate', {'expression': '!!document.getElementById("go") && document.activeElement === document.body', 'returnByValue': True}, session_id=sid)
      if got.get('result', {}).get('value') is True:
        probe_body_focused = True
        break
    self.assertTrue(probe_body_focused)
    board.WiredBoardTests.board_key(c, 'Escape', 27)
    c.wait_for("document.activeElement.classList.contains('lw-frame-box')", timeout=3)
    board.WiredBoardTests.board_key(c, 'Escape', 27)
    c.wait_for(f"!document.querySelector({json.dumps(self.card(probe['id']))}).matches(':popover-open')", timeout=3)
    self.wait_h(c, probe['id'], 111)
    self.assertEqual(c.eval("[document.querySelector('.lw-held') === null, window.__probeFrame.__loads, document.activeElement.getAttribute('aria-label')]"),
                     [True, 0, 'Open full view'])
    # iv. Collapse is remembered per viewer and message: after a reload the summary shows and no frame is mounted.
    self.click(c, self.card(abl['id']) + ' .lw-tool[aria-label="Collapse widget"]')
    c.wait_for(f"document.querySelector({json.dumps(self.card(abl['id']))}).dataset.state === 'collapsed'"
               f" && !document.querySelector({json.dumps(self.card(abl['id']) + ' iframe')})", timeout=3)
    c.eval("location.reload(), true")
    time.sleep(0.5)
    c.wait_for('!!S.board', timeout=12)
    self.open_conv(c)
    c.wait_for(f"document.querySelector({json.dumps(self.card(abl['id']))})?.dataset.state === 'collapsed'", timeout=8)
    self.assertEqual(c.eval(f"[document.querySelector({json.dumps(self.card(abl['id']) + ' .lw-summary')}).textContent,"
                            f" !!document.querySelector({json.dumps(self.card(abl['id']) + ' iframe')})]"),
                     ['Eight ablations: pretraining matters most.', False])
    self.clean(c)

  def test_private_state_reaches_only_its_viewer(self):
    people = self.home.seed_guests()['people']
    alice, bob = people['alice'], people['bob']
    probe = self.live_probe({self.owner_id: 11, alice[1]['principal_id']: 22})
    owner = self.page()
    self.open_conv(owner)
    gproxy = board.QAProxy(self.home, browser_auth=True)
    self.addCleanup(gproxy.close)
    views = {}
    for name, c in (('owner', owner), ('alice', self.page(base=gproxy.base, cookie=alice[0].cookie))):
      if name != 'owner':
        self.open_conv(c)
      self.ready(c, probe['id'])
      views[name] = c
    spectator = self.page(base=gproxy.base, cookie=bob[0].cookie)
    self.open_conv(spectator)
    self.ready(spectator, probe['id'])
    # Each frame received only its own private part; the spectator none (100 px plus the code).
    self.wait_h(views['owner'], probe['id'], 111)
    self.wait_h(views['alice'], probe['id'], 122)
    self.wait_h(spectator, probe['id'], 100)
    chips = [c.eval(f"!document.querySelector({json.dumps(self.card(probe['id']) + ' .lw-private')}).hidden")
             for c in (views['owner'], views['alice'], spectator)]
    self.assertEqual(chips, [True, True, False])
    # The controller replaces a private part: only that viewer's frame changes.
    self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{probe['id']}/widget",
                                   {'expected_rev': 1, 'private_states': {str(alice[1]['principal_id']): {'code': 33}}})
    self.wait_h(views['alice'], probe['id'], 133)
    time.sleep(0.5)
    self.assertEqual([self.frame_h(views['owner'], probe['id']), self.frame_h(spectator, probe['id'])], [111, 100])
    for c in (views['owner'], views['alice'], spectator):
      self.clean(c)

  def test_the_keyboard_reaches_the_frame_and_the_pinned_bar_jumps_back(self):
    probe = self.live_probe({self.owner_id: 11})
    mid = probe['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    key = board.WiredBoardTests.board_key
    # i. Row, then the header tools with the arrows, then the frame; Enter goes in, Esc comes back out.
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{mid}\"]').focus(), true")
    key(c, 'ArrowRight', 39)
    c.wait_for("document.activeElement.getAttribute('aria-label') === 'Open full view'", timeout=3)
    for _ in range(4):                              # Float, Reload, Collapse (Task #356 added Float), More
      key(c, 'ArrowRight', 39)
    c.wait_for("document.activeElement.getAttribute('aria-label') === 'More'", timeout=3)
    key(c, 'ArrowRight', 39)
    c.wait_for("document.activeElement.classList.contains('lw-frame-box')", timeout=3)
    self.assertTrue(c.eval(f"getComputedStyle(document.querySelector({json.dumps(self.card(mid) + ' .lw-hint')})).display !== 'none'"))
    key(c, 'Enter', 13)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=3)
    key(c, 'Escape', 27)                            # handled inside the frame by the bridge
    c.wait_for("document.activeElement.classList.contains('lw-frame-box')", timeout=3)
    key(c, 'ArrowLeft', 37)
    c.wait_for("document.activeElement.getAttribute('aria-label') === 'More'", timeout=3)
    # ii. Task #381: automatic .lw-pin banner is removed; pinning via unified Pin message shows #pinned-bar and Jump returns.
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Pin message').click(), true")
    c.wait_for("!!document.querySelector('#pinned-bar:not([hidden]) .pinned-bar-jump')", timeout=6)
    for i in range(14):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Later note {i + 1}, to push the widget up.'})
    c.wait_for(f"S.msgs.filter((m) => m.body && m.body.startsWith('Later note')).length === 14", timeout=10)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    time.sleep(0.2)
    self.assertFalse(c.eval("!!document.querySelector('.lw-pin')"))
    self.click(c, '#pinned-bar .pinned-bar-jump')
    c.wait_for(f"(() => {{ const r = document.querySelector({json.dumps(self.card(mid))}).getBoundingClientRect(), b = document.getElementById('messages').getBoundingClientRect();"
               " return r.top < b.bottom && r.bottom > b.top; })()", timeout=6)
    self.clean(c)

  # --- R3 security --------------------------------------------------------------------------------------------------

  def test_author_code_cannot_take_the_port_the_nonce_or_a_gesture(self):
    w = self.send_widget('dario', THIEF, 'live', title='Thief', summary='Thief', height_hint=160, public={},
                         private_states={str(self.owner_id): {'code': 1}})
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    time.sleep(0.6)                                   # its own timer has tried once
    got = self.frame_eval(c, 'Thief', 'JSON.stringify({ ports: window.__report.ports.length, nonce: window.__report.nonce, '
                          'scripts: document.scripts.length, bridge: !!window.LyraWidget })')
    self.assertEqual(json.loads(got), {'ports': 0, 'nonce': None, 'scripts': 1, 'bridge': True})
    # The keyboard path into the frame (Enter on the frame box) gives the frame focus, not a gesture: scripted
    # actions and expands are still refused, by the bridge and by the board.
    c.eval(f"document.querySelector('.msg[data-msg-id=\"{mid}\"]').focus(), true")
    key = board.WiredBoardTests.board_key
    for _ in range(6):
      key(c, 'ArrowRight', 39)
      if c.eval("document.activeElement.classList.contains('lw-frame-box')"):
        break
    key(c, 'Enter', 13)
    c.wait_for("document.activeElement.tagName === 'IFRAME'", timeout=3)
    self.assertEqual(self.frame_eval(c, 'Thief', 'window.__try()'), 0)
    time.sleep(0.8)
    self.assertFalse(c.eval(f"document.querySelector({json.dumps(self.card(mid))}).matches(':popover-open')"))
    self.assertEqual(self.home.app.db.one('SELECT count(*) FROM widget_actions WHERE widget_message_id=?', (mid,))[0], 0)
    # A real click still acts (the hardened bridge keeps working).
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    self.assertEqual([r[0] for r in self.home.app.db.all('SELECT action FROM widget_actions WHERE widget_message_id=?', (mid,))], ['poke'])
    self.clean(c)

  def test_a_height_hint_is_a_number_never_css(self):
    c = self.page()
    self.open_conv(c)
    evil = '1px; background: url(/x); outline: 9px solid red'
    got = c.eval(f"""(async () => {{
      const m = {{ id: 987654, message_kind: 'widget', body: '', widget: {{ height_hint: {json.dumps(evil)}, bundle_sha256: '0'.repeat(64),
        mode: 'live', title: 'Crafted', summary: 'From a joined org' }} }};
      const ext = {{ widget: () => ({{ scope: 'org:999', remote: true, orgName: 'Evil Org', supported: true, viewerId: 1,
        api: () => Promise.reject({{ data: {{ error: 'no' }} }}) }}) }};
      const box = document.createElement('div'); document.getElementById('messages').append(box);
      const slot = widgetSlot(m, ext); box.append(slot);
      const slotStyle = slot.getAttribute('style');
      await new Promise((r) => setTimeout(r, 400));
      const card = box.querySelector('.lw-card');
      return {{ slotStyle, state: card && card.dataset.state, body: card && (card.querySelector('.lw-body').getAttribute('style') || ''),
        org: card && card.querySelector('.lw-trust b').textContent }}; }})()""")
    self.assertEqual(got['slotStyle'], 'height: 278px;', got)                  # the default 240 plus the header
    self.assertEqual((got['state'], got['org']), ('trust', 'Widget from Evil Org'), got)
    for bad in ('background', 'outline', 'url('):
      self.assertNotIn(bad, got['body'])
    self.clean(c)

  # --- hot-swap (R4) ----------------------------------------------------------------------------------------------

  def test_a_hot_swapped_bundle_remounts_only_its_card_and_keeps_state(self):
    priv = {str(self.owner_id): {'code': 11}}
    a = self.send_widget('dario', PROBE_V1, 'live', title='Probe A', summary='A', height_hint=120, public={}, private_states=priv)
    b = self.send_widget('dario', PROBE_V1, 'live', title='Probe B', summary='B', height_hint=120, public={}, private_states=priv)
    self.assertEqual(a['widget']['bundle_sha256'], b['widget']['bundle_sha256'])     # same v1 bundle
    c = self.page()
    self.open_conv(c)
    for w in (a, b):
      self.ready(c, w['id'])
      self.wait_h(c, w['id'], 111)
    q = lambda w: json.dumps(self.card(w['id']) + ' iframe')
    c.eval(f"(() => {{ window.__noReload = 1; for (const [k, s] of [['A', {q(a)}], ['B', {q(b)}]]) {{ const f = document.querySelector(s);"
           " window['__f' + k] = f; f.__loads = 0; f.addEventListener('load', () => f.__loads++); } return true; })()")
    time.sleep(0.3)                                  # v1 saved its UI state with the board
    res = self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{b['id']}/widget", {'expected_rev': 1, 'html': PROBE_V2})
    self.assertNotEqual(res['bundle_sha256'], a['widget']['bundle_sha256'])
    # Card B runs v2 in a fresh frame: 200 + its private code 11 + the restored UI state 5. Card A keeps its frame.
    self.wait_h(c, b['id'], 216)
    self.ready(c, b['id'])
    st = c.eval(f"[window.__noReload, document.querySelector({q(b)}) !== window.__fB, document.querySelector({q(a)}) === window.__fA,"
                f" window.__fA.__loads, document.querySelectorAll('.lw-card').length]")
    self.assertEqual(st, [1, True, True, 0, 2])
    self.assertEqual(self.frame_h(c, a['id']), 111)
    # A lagging transcript can hold a stale digest. The stamped read is refused with 409 bundle_changed and the card
    # follows the current digest (here: card A mounted from a copy of its message as it was before a swap to v3).
    v3 = PROBE_V2 + '<!-- v3: a bundle the board has not cached -->'
    self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{a['id']}/widget", {'expected_rev': 1, 'html': v3})
    self.wait_h(c, a['id'], 216)
    self.clean(c, allow=('/widget/bundle', '409'))
    c = self.page()                                   # a fresh board: the v1 bundle is not in its cache
    self.open_conv(c)
    self.ready(c, a['id'])
    mark = len(self.qa.log)
    old = a['widget']['bundle_sha256']
    c.eval(f"""(() => {{ const m = JSON.parse(JSON.stringify(S.msgs.find((x) => x.id === {a['id']})));
      m.widget.bundle_sha256 = {json.dumps(old)};
      const row = document.querySelector('.msg[data-msg-id="{a['id']}"] .bubble'), slot = document.createElement('div');
      row.querySelector('.lw-card').replaceWith(slot); widgetsUI.mount(slot, m, null); return true; }})()""")
    self.ready(c, a['id'])
    self.wait_h(c, a['id'], 211)                      # v3 here: no UI state was saved on this fresh board
    reads = [(r['query'][7:15], r['status']) for r in self.qa.log[mark:] if r['path'] == f"/api/v1/messages/{a['id']}/widget/bundle"]
    self.assertEqual(reads, [(old[:8], 409)], reads)       # refused; the current bundle came from this board's cache
    self.clean(c, allow=('/widget/bundle', '409'))

  def test_a_swap_never_runs_html_on_the_wrong_state_and_follows_at_most_twice(self):
    priv = {str(self.owner_id): {'code': 11}}
    a = self.send_widget('dario', PROBE_V1, 'live', title='Probe A', summary='A', height_hint=120, public={}, private_states=priv)
    # Two controllers: each agent stays within the backend's five bundle uploads a minute.
    b = self.send_widget('gem', PROBE_V1, 'live', title='Probe B', summary='B', height_hint=120, public={}, private_states=priv)
    c = self.page()
    self.open_conv(c)
    for w in (a, b):
      self.ready(c, w['id'])
      self.wait_h(c, w['id'], 111)
    time.sleep(0.3)
    dario, gem = self.home.agents['dario'], self.home.agents['gem']
    gem.call('PATCH', f"/api/v1/messages/{b['id']}/widget", {'expected_rev': 1, 'html': PROBE_V2})
    self.wait_h(c, b['id'], 216)                     # v2 is now in this board's cache
    fa = json.dumps(self.card(a['id']) + ' iframe')
    # i. New HTML and new state together, the bundle already cached, the state read held: the old frame keeps its own
    #    state (111, not 120 with n=9) until the new frame boots on the new state (200 + 11 + 5 + 9).
    seen = threading.Event()
    release = self.qa.hold_next(f"/api/v1/messages/{a['id']}/widget", method='GET', timeout=15, seen=seen)
    self.addCleanup(release.set)
    c.eval(f"window.__fa = document.querySelector({fa}), true")
    dario.call('PATCH', f"/api/v1/messages/{a['id']}/widget", {'expected_rev': 1, 'html': PROBE_V2, 'public': {'n': 9}})
    self.assertTrue(seen.wait(8))
    time.sleep(0.8)
    self.assertEqual([self.frame_h(c, a['id']), c.eval(f"document.querySelector({fa}) === window.__fa")], [111, True])
    release.set()
    self.wait_h(c, a['id'], 225)
    # ii. The same with the bundle read held (a bundle not cached): the old frame stays on its own state meanwhile.
    seen2 = threading.Event()
    release2 = self.qa.hold_next(f"/api/v1/messages/{b['id']}/widget/bundle", method='GET', timeout=15, seen=seen2)
    self.addCleanup(release2.set)
    v3 = PROBE_V2 + '<!-- v3 -->'
    gem.call('PATCH', f"/api/v1/messages/{b['id']}/widget", {'expected_rev': 2, 'html': v3, 'public': {'n': 4}})
    self.assertTrue(seen2.wait(8))
    time.sleep(0.8)
    self.assertEqual(self.frame_h(c, b['id']), 216)                  # not 220: v2 never heard v3's state
    release2.set()
    self.wait_h(c, b['id'], 220)                                     # v3: 200 + 11 + 5 + 4
    self.ready(c, b['id'])
    # iii. A swap whose bundle keeps moving is followed at most twice, then says so (Reload starts afresh).
    for nxt in ('a' * 64, 'b' * 64, 'c' * 64):
      self.qa.fail.append({'path': f"/api/v1/messages/{a['id']}/widget/bundle", 'count': 1, 'status': 409,
                           'body': {'error': 'bundle_changed', 'message': 'changed', 'current_sha256': nxt}})
    self.qa.expected.add(f"/api/v1/messages/{a['id']}/widget/bundle")
    mark = len(self.qa.log)
    dario.call('PATCH', f"/api/v1/messages/{a['id']}/widget", {'expected_rev': 2, 'html': v3 + '<!-- v4 -->'})
    c.wait_for(f"document.querySelector({json.dumps(self.card(a['id']))}).dataset.state === 'error'", timeout=10)
    time.sleep(0.5)
    reads = [(r['query'][7:15], r['status']) for r in self.qa.log[mark:] if r['path'] == f"/api/v1/messages/{a['id']}/widget/bundle"]
    self.assertEqual([q for q, _ in reads[1:]], ['aaaaaaaa', 'bbbbbbbb'], reads)     # one chase: live, then aaaa, then bbbb
    self.assertEqual(len(reads), 3, reads)
    self.click(c, self.card(a['id']) + ' .lw-dead button')          # Reload: the real current bundle
    self.ready(c, a['id'])
    self.clean(c, allow=('/widget/bundle', '409'))

  # --- R4 (#3016, #3018) -------------------------------------------------------------------------------------------

  def test_a_first_load_never_runs_html_for_an_older_digest(self):
    # The v1 bundle answer is held and the state read delayed while the controller swaps to v2 (new code 22).
    w = self.send_widget('dario', PROBE_V1, 'live', title='Pinned', summary='v1', height_hint=120, public={},
                         private_states={str(self.owner_id): {'code': 11}})
    mid = w['id']
    seen = threading.Event()
    release = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', timeout=15, seen=seen)
    self.addCleanup(release.set)
    self.qa.stall.append({'path': f'/api/v1/messages/{mid}/widget', 'ms': 1500, 'count': 1})
    c = self.page()
    self.open_conv(c)
    c.eval(f"document.querySelector({json.dumps(self.card(mid))}).scrollIntoView({{block: 'center'}}), true")
    self.assertTrue(seen.wait(10))
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget',
                                   {'expected_rev': 1, 'html': PROBE_V2, 'private_states': {str(self.owner_id): {'code': 22}}})
    time.sleep(0.4)
    release.set()
    self.ready(c, mid)
    self.wait_h(c, mid, 222)                          # v2 on v2's state (v1's HTML on it would be 122)
    self.clean(c)

  def test_no_action_leaves_an_old_frame_while_its_bundle_is_replaced(self):
    w = self.send_widget('dario', PROBE_V1, 'live', title='Old frame', summary='v1', height_hint=120, public={},
                         private_states={str(self.owner_id): {'code': 11}})
    mid = w['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.wait_h(c, mid, 111)
    time.sleep(0.3)
    seen = threading.Event()
    release = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/bundle', method='GET', timeout=15, seen=seen)
    self.addCleanup(release.set)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget',
                                   {'expected_rev': 1, 'html': PROBE_V2 + '<!-- r4 -->', 'public': {'n': 3}})
    self.assertTrue(seen.wait(8))                     # v2's state is in, its bundle held: v1's Poke is still on screen
    time.sleep(0.5)
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'error', 'This widget is updating')
    self.assertEqual(self.home.app.db.one('SELECT count(*) FROM widget_actions WHERE widget_message_id=?', (mid,))[0], 0)
    release.set()
    self.ready(c, mid)
    self.wait_h(c, mid, 219)                          # v2: 200 + code 11 + restored UI 5 + n 3
    self.wait_strip(c, mid, '', 'Actions go to Dario')
    self.clean(c, allow=('/widget/bundle',))

  def test_dismissing_one_rejection_never_hides_the_next(self):
    probe = self.live_probe({self.owner_id: 11})
    mid, dario = probe['id'], self.home.agents['dario']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    first = self.home.app.db.one('SELECT max(id) FROM widget_actions WHERE widget_message_id=?', (mid,))[0]
    dario.call('POST', f'/api/v1/messages/{mid}/widget/actions/{first}/reject', {'reason': 'First no'})
    self.wait_strip(c, mid, 'error', 'First no')
    self.click(c, self.card(mid) + ' .lw-strip .lw-act')                 # Dismiss the first
    self.wait_strip(c, mid, '', 'Actions go to Dario')
    seen = threading.Event()
    release = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/actions', method='POST', timeout=15, seen=seen)
    self.addCleanup(release.set)
    self.click_frame(c, mid)
    self.assertTrue(seen.wait(8))
    second = self.home.app.db.one('SELECT max(id) FROM widget_actions WHERE widget_message_id=?', (mid,))[0]
    self.assertGreater(second, first)
    dario.call('POST', f'/api/v1/messages/{mid}/widget/actions/{second}/reject', {'reason': 'Second no'})
    # The board has read the second refusal before its 202 lands (Freud's order).
    c.wait_for("(document.querySelector('.msg.lw-audit .lw-audit-btn')?.textContent.match(/\\(rejected\\)/g) || []).length === 2", timeout=8)
    time.sleep(0.6)
    release.set()
    self.wait_strip(c, mid, 'error', "Dario didn't apply it: Second no")
    time.sleep(0.4)
    self.assertEqual(self.strip(c, mid)[0], 'error')
    self.clean(c, allow=('/widget/actions',))

  def test_a_failed_card_waits_for_reload_when_scrolled_out_and_back(self):
    probe = self.live_probe({self.owner_id: 11})
    mid = probe['id']
    path = f'/api/v1/messages/{mid}/widget/bundle'
    for nxt in ('a' * 64, 'b' * 64, 'c' * 64):
      self.qa.fail.append({'path': path, 'count': 1, 'status': 409, 'body': {'error': 'bundle_changed', 'message': 'changed', 'current_sha256': nxt}})
    self.qa.expected.add(path)
    for i in range(24):
      self.home.agents['gem'].call('POST', f'/api/v1/conversations/{self.conv}/messages', {'body': f'Filler {i + 1}, to scroll past.'})
    c = self.page(390, 568)
    self.open_conv(c)
    card = json.dumps(self.card(mid))
    c.eval(f"document.querySelector({card}).scrollIntoView({{block: 'center'}}), true")
    c.wait_for(f"document.querySelector({card}).dataset.state === 'error'", timeout=10)
    reads = lambda: len([1 for r in self.qa.log if r['path'] == path])
    self.assertEqual(reads(), 3)
    for _ in range(2):                                # out of range and back, twice: nothing is fetched again
      c.eval("document.getElementById('messages').scrollTop = 1e9, true")
      time.sleep(0.6)
      c.eval(f"document.querySelector({card}).scrollIntoView({{block: 'center'}}), true")
      time.sleep(0.8)
    self.assertEqual((reads(), c.eval(f"document.querySelector({card}).dataset.state")), (3, 'error'))
    self.click(c, self.card(mid) + ' .lw-dead button')                    # Reload: the real bundle, a fresh budget
    self.ready(c, mid)
    self.clean(c, allow=(path, '409'))

  def test_a_bundle_still_loading_at_sign_out_mounts_nothing(self):
    probe = self.live_probe({self.owner_id: 11})
    seen = threading.Event()
    release = self.qa.hold_next('/static/widgets.js', method='GET', timeout=15, seen=seen)
    self.addCleanup(release.set)
    c = self.page()
    c.eval(f"openConv({self.conv}), true")
    self.assertTrue(seen.wait(10))                    # the lazy bundle is on its way
    c.eval("showLogin(true), true")
    release.set()
    time.sleep(2.6)
    self.assertEqual(c.eval("[widgetsUI ? widgetsUI.count() : 0, document.querySelectorAll('.lw-card').length]"), [0, 0])
    del probe
    self.clean(c, allow=('401',))

  def test_an_action_settled_before_its_202_stays_settled(self):
    probe = self.live_probe({self.owner_id: 11})
    mid, dario = probe['id'], self.home.agents['dario']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    seen = threading.Event()
    release = self.qa.hold_next(f'/api/v1/messages/{mid}/widget/actions', method='POST', timeout=15, seen=seen)
    self.addCleanup(release.set)
    self.click_frame(c, mid)
    self.assertTrue(seen.wait(8))                     # stored; its 202 is held
    aid = self.home.app.db.one('SELECT id FROM widget_actions WHERE widget_message_id=?', (mid,))[0]
    dario.call('POST', f'/api/v1/messages/{mid}/widget/actions/{aid}/reject', {'reason': 'Too early'})
    c.wait_for("document.querySelector('.msg.lw-audit')?.textContent.includes('(rejected)')", timeout=8)
    release.set()
    self.wait_strip(c, mid, 'error', "Dario didn't apply it: Too early")
    time.sleep(0.6)
    self.assertEqual(self.strip(c, mid)[0], 'error')                  # the late 202 did not bring back "pending"
    # And the next action is free to go (nothing is left pending on the board).
    self.click(c, self.card(mid) + ' .lw-strip .lw-act')
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    self.clean(c, allow=('/widget/actions',))

  def test_lifecycle_collapse_mid_load_height_restore_restored_ui_leaving_and_signing_out(self):
    fixed = PROBE.replace("((v.mode === 'expanded' ? 300 : 100) + code + (st.ended ? 7 : 0)) + 'px'", "'160px'")
    w = self.send_widget('dario', fixed, 'live', title='Fixed', summary='Fixed', height_hint=160, public={})
    abl = self.send_widget('gem', (EXAMPLES / 'ablation-explorer' / 'ablation.html').read_text(), title='Ablation',
                           summary='Ablations', height_hint=420)
    seen = threading.Event()
    release = self.qa.hold_next(f"/api/v1/messages/{w['id']}/widget/bundle", method='GET', timeout=15, seen=seen)
    self.addCleanup(release.set)
    c = self.page()
    self.open_conv(c)
    card = json.dumps(self.card(w['id']))
    # i. Collapsed while its bundle is still loading, then reopened: it mounts properly (never a blank "ready").
    self.assertTrue(seen.wait(10))
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Collapse widget"]')
    release.set()
    time.sleep(0.5)
    self.assertEqual(c.eval(f"[document.querySelector({card}).dataset.state, !!document.querySelector({card} + ' iframe')]"), ['collapsed', False])
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Expand widget"]')
    self.ready(c, w['id'])
    self.wait_h(c, w['id'], 160)
    self.assertTrue(c.eval(f"document.querySelector({card} + ' iframe').isConnected"))
    # ii. A fixed-height widget comes back from full view at its own height.
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({card}).matches(':popover-open')", timeout=3)
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f"!document.querySelector({card}).matches(':popover-open')", timeout=3)
    self.wait_h(c, w['id'], 160)
    # iii. The ablation explorer gets its chosen metric back after a remount.
    c.eval(f"document.querySelector({json.dumps(self.card(abl['id']))}).scrollIntoView({{block: 'center'}}), true")
    self.ready(c, abl['id'])
    self.frame_eval(c, 'Sleep staging ablation', "[...document.querySelectorAll('#metrics .lw-pill')].find((b) => b.textContent === 'Accuracy').click(), true")
    time.sleep(0.3)
    self.click(c, self.card(abl['id']) + ' .lw-tool[aria-label="Collapse widget"]')
    self.click(c, self.card(abl['id']) + ' .lw-tool[aria-label="Expand widget"]')
    self.ready(c, abl['id'])
    pressed = self.frame_eval(c, 'Sleep staging ablation', "document.querySelector('#metrics .lw-pill[aria-pressed=\"true\"]').textContent")
    self.assertEqual(pressed, 'Accuracy')
    # iv. Leaving the thread closes full view and the pinned bar; signing out forgets every widget.
    self.click(c, self.card(w['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({card}).matches(':popover-open')", timeout=3)
    other = c.eval(f"S.convs.find((x) => x.id !== {self.conv}).id")
    c.eval(f"openConv({other}), true")
    c.wait_for(f"S.conv && S.conv.id === {other}", timeout=8)
    self.assertEqual(c.eval("[document.querySelectorAll('.lw-card:popover-open').length, document.querySelectorAll('.lw-pin').length]"), [0, 0])
    c.eval("showLogin(true), true")
    self.assertEqual(c.eval("widgetsUI.count()"), 0)
    self.clean(c, allow=('401',))

  def test_the_folded_action_row_is_a_keyboard_row(self):
    probe = self.live_probe({self.owner_id: 11})
    mid = probe['id']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    aid = self.home.app.db.one('SELECT id FROM widget_actions WHERE widget_message_id=?', (mid,))[0]
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ack_actions': [aid]})
    c.wait_for("!!document.querySelector('.msg.lw-audit')", timeout=8)
    key = board.WiredBoardTests.board_key
    c.eval("document.querySelector('.msg.lw-audit').focus(), true")
    key(c, 'ArrowUp', 38)
    c.wait_for(f"document.activeElement.matches('.msg[data-msg-id=\"{mid}\"]')", timeout=3)
    key(c, 'ArrowDown', 40)
    c.wait_for("document.activeElement.matches('.msg.lw-audit')", timeout=3)
    key(c, 'ArrowRight', 39)
    c.wait_for("document.activeElement.matches('.lw-audit-btn')", timeout=3)
    key(c, 'ArrowLeft', 37)
    c.wait_for("document.activeElement.matches('.msg.lw-audit')", timeout=3)
    key(c, 'Enter', 13)
    c.wait_for("!document.querySelector('.lw-audit-list').hidden", timeout=3)
    key(c, 'ArrowDown', 40)                                           # the last row: on to the composer
    c.wait_for("document.activeElement.id === 'compose-body'", timeout=3)
    self.clean(c)

  # --- actions ----------------------------------------------------------------------------------------------------

  def test_a_click_is_sent_applied_refused_withdrawn_and_the_widget_ends(self):
    probe = self.live_probe({self.owner_id: 11})
    mid, dario = probe['id'], self.home.agents['dario']
    c = self.page()
    self.open_conv(c)
    self.ready(c, mid)
    self.wait_strip(c, mid, '', 'Actions go to Dario')
    # i. A real click in the frame: the strip waits on the controller; Dario's claim carries the payload.
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    aid, amsg = self.home.app.db.one('SELECT id, action_message_id FROM widget_actions WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,))
    got = self.home.deliver_until('dario', amsg)
    self.assertIn('Action payload (JSON): {"n":1}', got['body'])
    dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'public': {'n': 1}, 'ack_actions': [aid]})
    self.wait_strip(c, mid, 'done', 'Your poke was applied')
    c.wait_for(f"!!document.querySelector('.msg.lw-audit') && document.querySelector('.msg.lw-audit').textContent.includes('1 widget action')", timeout=8)
    # ii. The controller refuses the next one with a reason; Dismiss clears it.
    time.sleep(0.3)
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    aid = self.home.app.db.one('SELECT id FROM widget_actions WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,))[0]
    dario.call('POST', f'/api/v1/messages/{mid}/widget/actions/{aid}/reject', {'reason': 'Not your turn'})
    self.wait_strip(c, mid, 'error', "Dario didn't apply it: Not your turn")
    self.click(c, self.card(mid) + ' .lw-strip .lw-act')
    self.wait_strip(c, mid, '', 'Actions go to Dario')
    c.wait_for("document.querySelector('.msg.lw-audit')?.textContent.includes('2 widget actions')", timeout=8)
    # iii. An action left unanswered for 30 s offers Withdraw (the clock is the server's), which cancels its delivery.
    self.click_frame(c, mid)
    self.wait_strip(c, mid, 'pending', 'delivered · waiting for Dario')
    with self.home.app.db.tx() as conn:
      conn.execute('UPDATE widget_actions SET created_at=created_at-40 WHERE widget_message_id=? AND status=?', (mid, 'pending'))
    self.click(c, self.card(mid) + ' .lw-tool[aria-label="Reload widget"]')
    self.ready(c, mid)
    self.wait_strip(c, mid, 'warn', 'no answer yet')
    self.click(c, self.card(mid) + ' .lw-strip .lw-act')
    c.wait_for(f"!document.querySelector({json.dumps(self.card(mid) + ' .lw-strip')}).classList.contains('warn')", timeout=8)
    self.assertEqual(self.home.app.db.one('SELECT status FROM widget_actions WHERE widget_message_id=? ORDER BY id DESC LIMIT 1', (mid,))[0], 'withdrawn')
    # iv. The controller ends the widget: the badge says so, the frame hears it, and acting is refused.
    dario.call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 2, 'ended': True, 'summary': 'Probe finished'})
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid) + ' .lw-badge')}).textContent === 'Ended'", timeout=8)
    self.wait_h(c, mid, 107)                       # ended, and the private part was cleared (code 0)
    self.assertIn('Dario ended this widget', self.strip(c, mid)[1])
    self.clean(c, allow=('/widget/actions',))

  def test_a_frame_that_never_starts_offers_reload(self):
    self.qa.fail.append({'path': '/static/widget-frame.html', 'count': 1, 'status': 503})
    self.qa.expected.add('/static/widget-frame.html')
    probe = self.live_probe({self.owner_id: 11})
    c = self.page()
    self.open_conv(c)
    c.wait_for(f"document.querySelector({json.dumps(self.card(probe['id']))})?.dataset.state === 'error'", timeout=12)
    self.assertEqual(c.eval(f"[document.querySelector({json.dumps(self.card(probe['id']) + ' .lw-badge')}).textContent,"
                            f" document.querySelector({json.dumps(self.card(probe['id']) + ' .lw-dead')}).textContent]"),
                     ['Error', "This widget didn't start.ReloadView as text"])
    self.click(c, self.card(probe['id']) + ' .lw-dead button')
    self.ready(c, probe['id'])
    self.wait_h(c, probe['id'], 111)
    self.clean(c, allow=('widget-frame.html', '503'))

  # --- phone -------------------------------------------------------------------------------------------------------

  def test_phone_full_width_show_all_full_screen_and_the_swipe_leaves_widgets_alone(self):
    tall = PROBE.replace("(v.mode === 'expanded' ? 300 : 100)", "(v.mode === 'expanded' ? 300 : 600)")
    probe = self.send_widget('dario', tall, 'live', title='Tall probe', summary='Tall', height_hint=300, public={},
                             private_states={str(self.owner_id): {'code': 11}})
    c = self.page(390, 568, theme='dark')
    self.open_conv(c)
    self.ready(c, probe['id'])
    sel = json.dumps(self.card(probe['id']))
    m = c.eval(f"""(() => {{ const card = document.querySelector({sel}), box = document.getElementById('messages').getBoundingClientRect(),
      r = card.getBoundingClientRect(), vis = (s) => {{ const n = card.querySelector(s); return !!n && n.offsetParent !== null; }};
      return {{ wide: r.width >= box.width - 40, desk: vis('.lw-tool.desk'), chip: vis('.lw-strip .lw-private'), headChip: vis('.lw-head .lw-private'),
        more: vis('.lw-showall'), cap: Math.round(parseFloat(card.querySelector('iframe').style.height)) }}; }})()""")
    self.assertEqual({k: m[k] for k in ('wide', 'desk', 'chip', 'headChip', 'more')},
                     {'wide': True, 'desk': False, 'chip': True, 'headChip': False, 'more': True}, m)
    self.assertEqual(m['cap'], round(568 * 0.6))
    # A horizontal swipe that starts on the widget's header never takes the chat back.
    x, y = c.eval(f"(() => {{ const r = document.querySelector({sel} + ' .lw-head').getBoundingClientRect(); return [r.left + 12, r.top + r.height / 2]; }})()")
    for t, px in (('touchStart', x), ('touchMove', x + 90), ('touchMove', x + 200), ('touchEnd', None)):
      c.send('Input.dispatchTouchEvent', {'type': t, 'touchPoints': [] if px is None else [{'x': px, 'y': y}]})
      time.sleep(0.03)
    time.sleep(0.4)
    self.assertEqual(c.eval("S.conv && S.conv.id"), self.conv)
    # Show all opens full screen with the same frame.
    self.click(c, self.card(probe['id']) + ' .lw-showall')
    c.wait_for(f"document.querySelector({sel}).matches(':popover-open')", timeout=3)
    r = c.eval(f"(() => {{ const r = document.querySelector({sel}).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width)]; }})()")
    self.assertEqual(r, [0, 0, 390])
    self.click(c, self.card(probe['id']) + ' .lw-tool[aria-label="Close full view"]')
    c.wait_for(f"!document.querySelector({sel}).matches(':popover-open')", timeout=3)
    # In full screen, More offers Collapse: it closes full screen first and keeps the keyboard on More.
    self.click(c, self.card(probe['id']) + ' .lw-tool[aria-label="Open full view"]')
    c.wait_for(f"document.querySelector({sel}).matches(':popover-open')", timeout=3)
    self.click(c, self.card(probe['id']) + ' .lw-tool[aria-label="More"]')
    c.wait_for("!!document.querySelector('.lw-menu')", timeout=3)
    c.eval("[...document.querySelectorAll('.lw-menu .ctx-item')].find((b) => b.textContent === 'Collapse widget').click(), true")
    c.wait_for(f"document.querySelector({sel}).dataset.state === 'collapsed' && !document.querySelector({sel}).matches(':popover-open')", timeout=3)
    self.assertEqual(c.eval("document.activeElement.getAttribute('aria-label')"), 'More')
    self.clean(c)

  def test_phone_scrollback_keeps_every_visible_widget_mounted(self):
    # Five short widgets (more on screen than the phone's three frames), scrolled from the last back to the third.
    short = PROBE.replace("((v.mode === 'expanded' ? 300 : 100) + code + (st.ended ? 7 : 0)) + 'px'", "'96px'")
    mids = [self.send_widget('gem', short, 'static', title=f'Short {i}', summary=f'Short {i}', height_hint=96)['id'] for i in range(5)]
    c = self.page(390, 568)
    self.open_conv(c)
    c.eval("document.getElementById('messages').scrollTop = 1e9, true")
    self.ready(c, mids[-1])
    time.sleep(0.6)
    for target in (mids[2], mids[1], mids[3], mids[0]):
      c.eval(f"document.querySelector({json.dumps(self.card(target))}).scrollIntoView({{block: 'center'}}), true")
      time.sleep(0.8)
      vis = c.eval("""(() => { const b = document.getElementById('messages').getBoundingClientRect();
        return [...document.querySelectorAll('.lw-card')].filter((n) => { const r = n.getBoundingClientRect(); return r.bottom > b.top + 30 && r.top < b.bottom - 30; })
          .map((n) => [n.dataset.widgetMid, n.dataset.state, !!n.querySelector('iframe')]); })()""")
      self.assertTrue(vis and all(st == 'ready' and fr for _, st, fr in vis), (target, vis))
    self.clean(c)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task351JoinedOrgE2E(unittest.TestCase):
  """A joined org's widget, signed in through that org's worker, two TLS servers (the Task #335 harness)."""

  import test_task335_e2e as _t335
  board_click = _t335.Task335E2E.board_click
  board_point = _t335.Task335E2E.board_point
  _click_and_wait_reload = _t335.Task335E2E._click_and_wait_reload
  _start_tls_server = _t335.Task335E2E._start_tls_server
  _stop_server = _t335.Task335E2E._stop_server
  _setup_partner_org = _t335.Task335E2E._setup_partner_org
  _login_chrome_owner = _t335.Task335E2E._login_chrome_owner
  orgs = _t335.Task335E2E.orgs
  open_thread = _t335.Task335E2E.open_thread
  _base = _t335.Task335E2E
  del _t335

  @classmethod
  def setUpClass(cls):
    cls._base.setUpClass()                 # Chrome and an openssl binary for the test certificates, or skip
    cls.openssl = cls._base.openssl

  def test_a_stale_first_run_asks_again_with_the_current_summary(self):
    o = self.orgs('sum')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, gpid = partner['e_proj']['conversation_id'], partner['guest_pid']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': PROBE, 'mode': 'live', 'title': 'Chart', 'summary': 'First chart', 'height_hint': 120,
      'public': {}, 'private_states': {str(gpid): {'code': 44}}})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self.miss_events(c)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    c.eval("window.__dropWidgetEvents = true")
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': PROBE_V2, 'summary': 'Second chart'})
    time.sleep(1.2)
    self.assertEqual(c.eval(f"document.querySelector({card} + ' .lw-trust-sum').textContent"), 'First chart')   # it missed the swap
    # A thread refresh (a new partner message) carries the new body (with the new summary) but never rebuilds the card.
    c.eval(f"window.__card = document.querySelector({card}), true")
    _, note = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'A note after the swap.'})
    c.wait_for(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{note['message']['id']}\"]')", timeout=10)
    self.assertEqual(c.eval(f"[document.querySelector({card}) === window.__card, document.querySelector({card} + ' .lw-trust-sum').textContent]"),
                     [True, 'First chart'])
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    # The stamped read finds v2: v1 never runs, and the approval asked for now names v2's summary.
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'"
               f" && document.querySelector({card} + ' .lw-trust-sum').textContent === 'Second chart'", timeout=10)
    self.assertFalse(c.eval(f"!!document.querySelector({card} + ' iframe')"))
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 244", timeout=8)
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)
                and '409' not in p]
    self.assertEqual(problems, [], problems)

  def miss_events(self, c):
    """Let the test make this board miss the partner's widget events (as a reconnect window would): once
    window.__dropWidgetEvents is set, the org worker's widget and conversation events are dropped."""
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """(() => { const W0 = window.Worker;
      window.Worker = class extends W0 {
        set onmessage(fn) { super.onmessage = (e) => { const d = e.data;
          if (window.__dropWidgetEvents && d && d.type === 'sse_event' && (d.event === 'widget' || d.event === 'conversation')) return; fn(e); }; }
        get onmessage() { return super.onmessage; } }; })();"""})

  def hold_before(self, srv, match):
    """Hold matching browser requests on a partner org before its server handles them (released by the returned event)."""
    gate = {'on': False, 'seen': threading.Event(), 'go': threading.Event()}
    server = srv['httpd']
    base = server.RequestHandlerClass

    class Before(base):
      def _dispatch(self, method):
        origin = self.headers.get('Origin')
        if gate['on'] and origin and origin != srv['base'] and method != 'OPTIONS' and match(method, self.path):
          gate['seen'].set()
          gate['go'].wait(20)
        return super()._dispatch(method)

    server.RequestHandlerClass = Before
    self.addCleanup(setattr, server, 'RequestHandlerClass', base)
    self.addCleanup(gate['go'].set)
    return gate

  def go(self, c, org, conv):
    """A normal sidebar click into that org's chat, waiting until its thread is the one shown."""
    self.open_thread(c, org, conv)
    c.wait_for(f"document.querySelector('#ext-thread-view')?.dataset.threadKey === '{org}:{conv}'", timeout=12)

  def joined(self, name, summary, second=False, **extra):
    o = self.orgs(name, second=second)
    partner = o['partner']
    cid, gpid = partner['e_proj']['conversation_id'], partner['guest_pid']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', dict({
      'html': PROBE, 'mode': 'live', 'title': 'Chart', 'summary': summary, 'height_hint': 120,
      'public': {}, 'private_states': {str(gpid): {'code': 44}}}, **extra))
    return o, cid, sent['message']['id']

  def test_a_card_remounted_by_switching_chats_names_the_version_it_will_run(self):
    o, cid, mid = self.joined('nav', 'First chart', second=True)
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    org2, cid2 = o['second_org'], o['second']['e_proj']['conversation_id']
    o['second']['e_owner'].call('POST', f'/api/v1/conversations/{cid2}/messages', {'body': 'A note in the other org.'})
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    go = lambda org, conv: self.go(c, org, conv)
    go(org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    sum_now = f"document.querySelector({card} + ' .lw-trust-sum')?.textContent"
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    # r2 changes the summary while the card is on screen.
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'summary': 'Second chart'})
    c.wait_for(f"{sum_now} === 'Second chart'", timeout=10)
    # Away in another org's chat: r3 replaces the HTML with a third summary, and a note follows.
    go(org2, cid2)
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 2, 'html': PROBE_V2, 'summary': 'Third chart'})
    _, note = partner['e_owner'].call('POST', f'/api/v1/conversations/{cid}/messages', {'body': 'A note after the new version.'})
    # Back: the thread refreshes (the note arrives); a card never shows an older summary than it knew.
    go(org_id, cid)
    c.wait_for(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{note['message']['id']}\"]')", timeout=10)
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    self.assertIn(c.eval(sum_now), ('Second chart', 'Third chart'))
    # Away and back again: the card mounts from the refreshed message (r3), so it names r3, the version Run opens.
    go(org2, cid2)
    go(org_id, cid)
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    c.wait_for(f"{sum_now} === 'Third chart'", timeout=6)
    time.sleep(0.8)
    self.assertEqual(c.eval(f"[{sum_now}, !!document.querySelector({card} + ' iframe')]"), ['Third chart', False])
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 244", timeout=8)

  def test_a_late_state_read_never_brings_back_an_older_summary(self):
    from e2e_helpers import hold
    o, cid, mid = self.joined('late', 'First chart')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    state_path = f'/api/v1/messages/{mid}/widget'
    late = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == state_path)
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    sum_now = f"document.querySelector({card} + ' .lw-trust-sum').textContent"
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    # r2 changes the summary; the read it starts is held. r3 swaps the HTML with a third summary.
    late.mode = 'after'
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'summary': 'Second chart'})
    self.assertTrue(late.seen.wait(10))
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 2, 'html': PROBE_V2, 'summary': 'Third chart'})
    c.wait_for(f"{sum_now} === 'Third chart'", timeout=10)
    late.mode = None
    late.release.set()                                # the r2 read lands late
    time.sleep(1.2)
    self.assertEqual(c.eval(f"[{sum_now}, document.querySelector({card}).dataset.state, !!document.querySelector({card} + ' iframe')]"),
                     ['Third chart', 'trust', False])
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 244", timeout=8)

  def unknown_after_run(self, name, held=False):
    """Run a joined org's v1 widget while the partner swaps to v2: the state is read at v1, the bundle read waits until
    the swap (its 409 names v2), the swap's event is missed, and the read for v2's summary fails with 503 (held:
    that read is still out, its answer held until t.state_503.release is set)."""
    from e2e_helpers import hold
    o, cid, mid = self.joined(name, 'First chart', second=True, body='Here is the chart.')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    t = SimpleNamespace(o=o, cid=cid, mid=mid, partner=partner, org_id=org_id,
                        org2=o['second_org'], cid2=o['second']['e_proj']['conversation_id'])
    o['second']['e_owner'].call('POST', f'/api/v1/conversations/{t.cid2}/messages', {'body': 'A note in the other org.'})
    state_path, bundle_prefix = f'/api/v1/messages/{mid}/widget', f'/api/v1/messages/{mid}/widget/bundle'
    slow_bundle = self.hold_before(partner['ext'], lambda method, path: method == 'GET' and path.startswith(bundle_prefix))
    t.state_503 = hold(self, partner['ext'], lambda method, path: method == 'GET' and path == state_path)
    c = t.c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self.miss_events(c)
    self._login_chrome_owner(c, home['base'])
    self.go(c, org_id, cid)
    card = t.card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    t.sum_now = f"document.querySelector({card} + ' .lw-trust-sum').textContent"
    t.prompt = f"[{t.sum_now}, !!document.querySelector({card} + ' .lw-retry'), !!document.querySelector({card} + ' iframe')]"
    t.text = f"(() => {{ const t = document.querySelector({card} + ' .lw-text'); return t.hidden ? null : [...t.children].map((p) => p.textContent); }})()"
    t.sel = f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]'
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    c.eval("window.__dropWidgetEvents = true")       # the board misses the swap's event
    slow_bundle['on'] = True
    self.board_click(c, t.sel + ' .lw-run')
    self.assertTrue(slow_bundle['seen'].wait(10))
    time.sleep(0.4)                                   # the v1 state read has come back
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': PROBE_V2, 'summary': 'Second chart'})
    t.state_503.mode = 'after' if held else 'drop'
    if not held:
      t.state_503.release.set()                       # dropped reads answer 503 at once
    slow_bundle['on'] = False
    slow_bundle['go'].set()
    if held:
      self.assertTrue(t.state_503.seen.wait(10))     # the 409 named v2 and the read for v2's summary is out
      return t
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust' && {t.sum_now} !== 'First chart'", timeout=10)
    self.assertEqual(c.eval(t.prompt), ['The summary of this version could not be loaded.', True, False])
    return t

  def run_v2(self, t):
    self.board_click(t.c, t.sel + ' .lw-run')
    t.c.wait_for(f"document.querySelector({t.card})?.dataset.state === 'ready'", timeout=12)
    t.c.wait_for(f"Math.round(parseFloat(document.querySelector({t.card} + ' iframe').style.height)) === 244", timeout=8)

  def test_a_new_versions_unknown_summary_is_said_and_retried_never_the_old_one(self):
    t = self.unknown_after_run('unknown')
    c = t.c
    # The text view says the same, then the author's text (without the summary the server appended to the body).
    self.board_click(c, t.sel + ' .lw-trust .lw-btns button.quiet:not(.lw-retry)')
    c.wait_for(f"{t.text} !== null", timeout=3)
    self.assertEqual(c.eval(t.text), ['The summary of this version could not be loaded.', 'Here is the chart.'])
    # Away and back: the card mounts again from the message as this board has it (v1). It still knows v2 and that
    # v2's summary is unknown; it never goes back to v1's text.
    self.go(c, t.org2, t.cid2)
    self.go(c, t.org_id, t.cid)
    c.wait_for(f"document.querySelector({t.card})?.dataset.state === 'trust'", timeout=12)
    self.assertEqual(c.eval(t.prompt), ['The summary of this version could not be loaded.', True, False])
    self.board_click(c, t.sel + ' .lw-trust .lw-btns button.quiet:not(.lw-retry)')
    c.wait_for(f"{t.text} !== null", timeout=3)
    self.assertEqual(c.eval(t.text), ['The summary of this version could not be loaded.', 'Here is the chart.'])
    # Retry once the partner answers: the prompt and the open text view now name v2; nothing has run.
    t.state_503.mode = None
    self.board_click(c, t.sel + ' .lw-retry')
    c.wait_for(f"{t.sum_now} === 'Second chart' && !document.querySelector({t.card} + ' .lw-retry')", timeout=10)
    self.assertEqual(c.eval(t.text), ['Second chart', 'Here is the chart.'])
    self.run_v2(t)

  def test_leaving_while_the_new_versions_summary_is_read_keeps_it_unknown(self):
    t = self.unknown_after_run('midread', held=True)
    c = t.c
    # Away and back while that read is out: the remount voids it, and the card still says v2's summary is unknown.
    self.go(c, t.org2, t.cid2)
    self.go(c, t.org_id, t.cid)
    c.wait_for(f"document.querySelector({t.card})?.dataset.state === 'trust'", timeout=12)
    self.assertEqual(c.eval(t.prompt), ['The summary of this version could not be loaded.', True, False])
    self.board_click(c, t.sel + ' .lw-trust .lw-btns button.quiet:not(.lw-retry)')
    c.wait_for(f"{t.text} !== null", timeout=3)
    self.assertEqual(c.eval(t.text), ['The summary of this version could not be loaded.', 'Here is the chart.'])
    # The voided read answers late (with v2's state): nothing changes until Retry.
    t.state_503.mode = None
    t.state_503.release.set()
    time.sleep(1.0)
    self.assertEqual([c.eval(t.prompt), c.eval(t.text)], [['The summary of this version could not be loaded.', True, False],
                                                          ['The summary of this version could not be loaded.', 'Here is the chart.']])
    self.board_click(c, t.sel + ' .lw-retry')
    c.wait_for(f"{t.sum_now} === 'Second chart' && !document.querySelector({t.card} + ' .lw-retry')", timeout=10)
    self.assertEqual(c.eval(t.text), ['Second chart', 'Here is the chart.'])
    self.run_v2(t)

  def test_a_late_older_event_never_moves_a_card_back_to_its_digest(self):
    o, cid, mid = self.joined('late-event', 'First chart')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.go(c, org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    v1 = c.eval(f"document.querySelector({card})._lw.sha")
    res = partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'html': PROBE_V2, 'summary': 'Second chart'})[1]
    c.wait_for(f"document.querySelector({card} + ' .lw-trust-sum')?.textContent === 'Second chart'", timeout=10)
    # The r1 event arrives again after r2 (as a replay after a reconnect can): the card stays on v2 and its summary.
    c.eval(f"(() => {{ const W = document.querySelector({card})._lw; widgetsUI.onEvent('widget', {{ conversation_id: {cid},"
           f" message_id: {mid}, rev: 1, ended: false, summary: 'First chart', bundle_sha256: {json.dumps(v1)} }}, W.scope); return true; }})()")
    time.sleep(0.5)
    self.assertEqual(c.eval(f"(() => {{ const el = document.querySelector({card}); return [el._lw.sha, el.querySelector('.lw-trust-sum').textContent]; }})()"),
                     [res['bundle_sha256'], 'Second chart'])
    # One Run opens v2 (a card moved back to v1 would ask again after the 409).
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 244", timeout=8)

  def test_after_an_unknown_summary_a_newer_message_names_its_version_when_reopened(self):
    t = self.unknown_after_run('reopen')
    c = t.c
    # The board hears the thread again: a partner note refreshes it (the card stays, still saying it is unknown).
    t.state_503.mode = None
    c.eval("window.__dropWidgetEvents = false")
    _, note = t.partner['e_owner'].call('POST', f'/api/v1/conversations/{t.cid}/messages', {'body': 'A note after the new version.'})
    c.wait_for(f"!!document.querySelector('#ext-thread-view .msg[data-ext-msg-id=\"{note['message']['id']}\"]')", timeout=10)
    self.assertEqual(c.eval(t.prompt), ['The summary of this version could not be loaded.', True, False])
    # Reopened, the card mounts from the refreshed message (v2 and its summary): it names v2, never v1.
    self.go(c, t.org2, t.cid2)
    self.go(c, t.org_id, t.cid)
    c.wait_for(f"document.querySelector({t.card})?.dataset.state === 'trust'", timeout=12)
    c.wait_for(f"{t.sum_now} === 'Second chart'", timeout=6)
    self.assertEqual(c.eval(t.prompt), ['Second chart', False, False])
    self.run_v2(t)

  def test_a_joined_orgs_widget_runs_only_when_asked_and_acts_through_that_org(self):
    o = self.orgs('wid')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid, gpid = partner['e_proj']['conversation_id'], partner['guest_pid']
    with partner['ext']['app'].db.tx() as conn:            # the guest may already message agents (the widget's controller)
      conn.execute('UPDATE guest_invites SET can_message_agents=1 WHERE guest_id=?', (gpid,))
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': PROBE, 'mode': 'live', 'title': 'Partner probe', 'summary': 'A probe from the partner org', 'height_hint': 120,
      'public': {}, 'private_states': {str(gpid): {'code': 44}}})
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    # i. Nothing from the other org runs until the viewer asks: a prompt names the org and offers the text.
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    self.assertEqual(c.eval(f"[document.querySelector({card} + ' .lw-trust b').textContent, !!document.querySelector({card} + ' iframe')]"),
                     ['Widget from Partner Org', False])
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    # ii. Its own private part arrived through the partner's worker (100 px plus code 44).
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 144", timeout=8)
    # iii. A real click acts on the partner org; its agent applies it and the strip follows the partner's event stream.
    c.eval(f"document.querySelector({card} + ' iframe').scrollIntoView({{block: 'center'}}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))")
    x, y = c.eval(f"(() => {{ const b = document.querySelector({card} + ' iframe').getBoundingClientRect(); return [b.left + 40, b.top + 18]; }})()")
    for kind in ('mousePressed', 'mouseReleased'):
      c.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.wait_for(f"document.querySelector({card} + ' .lw-strip')?.textContent.includes('delivered')", timeout=10)
    aid = partner['ext']['app'].db.one('SELECT id FROM widget_actions WHERE widget_message_id=? AND actor_principal_id=?', (mid, gpid))[0]
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 1, 'ack_actions': [aid], 'public': {'n': 1}})
    c.wait_for(f"document.querySelector({card} + ' .lw-strip')?.textContent.includes('Your poke was applied')", timeout=12)
    # iv. The partner swaps the bundle: the approval was for v1, so v2 waits behind the prompt until asked again.
    partner['e_agent'].call('PATCH', f'/api/v1/messages/{mid}/widget', {'expected_rev': 2, 'html': PROBE_V2, 'summary': 'Second chart'})
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust' && !document.querySelector({card} + ' iframe')", timeout=12)
    c.wait_for(f"document.querySelector({card} + ' .lw-trust-sum').textContent === 'Second chart'", timeout=5)
    time.sleep(0.5)
    self.assertEqual(c.eval(f"[document.querySelector({card}).dataset.state, !!document.querySelector({card} + ' iframe')]"), ['trust', False])
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    c.wait_for(f"Math.round(parseFloat(document.querySelector({card} + ' iframe').style.height)) === 245", timeout=8)
    problems = [p for p in c.console_problems() if not ('status of 401 (Unauthorized)' in p and '/api/v1/bootstrap?compact=1]' in p)]
    self.assertEqual(problems, [], problems)
