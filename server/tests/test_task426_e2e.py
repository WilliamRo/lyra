"""Unit + headless Chromium E2E tests for Task #426:
Maximized widget 1–9 hotkeys, unified OS-native top-layer floating stack (zero iframe reload),
active focus tracking & Light/Dark focus contrast, LyraWidget.captureKeys + preventDefault
strictly scoped to focusedWidget, and Backquote (`) close shortcut.
"""

import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
STATIC = SERVER / 'lyra_server' / 'static'
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402


def _press(c, key, code, vk, modifiers=0, text=''):
  for typ in ('keyDown', 'keyUp'):
    ev = {
      'type': typ,
      'key': key,
      'code': code,
      'windowsVirtualKeyCode': vk,
      'nativeVirtualKeyCode': vk,
      'modifiers': modifiers,
    }
    if typ == 'keyDown' and text:
      ev['text'] = text
    c.send('Input.dispatchKeyEvent', ev)


def _click_pt(c, x, y, button='left'):
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
  c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': 1})
  c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': 1})


def _click_el(c, selector):
  pt = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
  }})()""")
  assert pt is not None, f'element not found: {selector}'
  _click_pt(c, pt['x'], pt['y'])
  return pt


def _move_to_el(c, selector):
  pt = c.eval(f"""(() => {{
    const el = document.querySelector({json.dumps(selector)});
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
  }})()""")
  assert pt is not None, f'element not found: {selector}'
  c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt['x'], 'y': pt['y']})
  return pt


def _attach_widget_frame(c, widget_mid):
  """Attach CDP session to the sandboxed OOPIF matching the card's data-widget-mid."""
  # Identify iframe target by evaluating a nonce token check or matching srcdoc/title tag.
  targets = c._browser.send('Target.getTargets')['targetInfos']
  iframe_targets = [t for t in targets if t.get('type') == 'iframe']
  for t in iframe_targets:
    res = c._browser.send('Target.attachToTarget', {'targetId': t['targetId'], 'flatten': True})
    sid = res['sessionId']
    try:
      ev = c._browser.send(
        'Runtime.evaluate',
        {'expression': 'document.body && document.body.dataset ? (document.body.dataset.wid || "") : ""', 'returnByValue': True},
        session_id=sid,
      )
      wid = ev.get('result', {}).get('value')
      if wid == str(widget_mid):
        return sid
    except Exception:
      pass
  return None


def _eval_frame(c, sid, expr, user_gesture=False):
  res = c._browser.send(
    'Runtime.evaluate',
    {'expression': expr, 'returnByValue': True, 'awaitPromise': True, 'userGesture': user_gesture},
    session_id=sid,
  )
  if 'exceptionDetails' in res:
    raise AssertionError(f'frame eval error: {res["exceptionDetails"]}')
  return res.get('result', {}).get('value')


class Task426BridgeUnitTests(unittest.TestCase):
  """Fast Node vm unit tests for captureKeys, Backquote (`), and lw:activate."""

  def test_bridge_capture_keys_close_shortcut_and_activate_in_node(self):
    node_code = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
function extractBridge() {
  const ctx = { window: {}, document: {}, navigator: {}, Math, JSON, Date, Object, Array, Map, Set, Uint8Array, Uint32Array, TextEncoder };
  ctx.window = ctx;
  vm.runInNewContext(src, ctx);
  assert.strictEqual(typeof ctx.LyraWidgets._bridge, 'function');
  return ctx.LyraWidgets._bridge.toString();
}
const bridgeSrc = extractBridge();

function boot(sendInit = true) {
  const hostSent = [];
  const winListeners = new Map();
  const docListeners = new Map();
  const portListeners = [];
  const addL = (m, t, fn) => { if (!m.has(t)) m.set(t, []); m.get(t).push(fn); };
  const remL = (m, t, fn) => { const a = m.get(t); if (a) { const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); } };
  class FakeEventTarget {}
  FakeEventTarget.prototype.addEventListener = function (t, fn) {
    if (this === doc) addL(docListeners, t, fn);
    else if (this === port) portListeners.push(fn);
    else addL(winListeners, t, fn);
  };
  FakeEventTarget.prototype.removeEventListener = function (t, fn) {
    if (this === doc) remL(docListeners, t, fn);
    else if (this !== port) remL(winListeners, t, fn);
  };
  class FakeEvent {
    constructor(type, init = {}) {
      this._type = type;
      this._prevented = false;
      this._target = init.target || null;
      this.isTrusted = init.isTrusted !== false;
    }
  }
  Object.defineProperty(FakeEvent.prototype, 'type', { get() { return this._type; } });
  Object.defineProperty(FakeEvent.prototype, 'target', { get() { return this._target || null; } });
  Object.defineProperty(FakeEvent.prototype, 'defaultPrevented', { get() { return this._prevented; } });
  FakeEvent.prototype.stopImmediatePropagation = function () {};
  FakeEvent.prototype.preventDefault = function () { this._prevented = true; };
  class FakeMessageEvent extends FakeEvent {
    constructor(data, source, ports) { super('message'); this._data = data; this._source = source; this._ports = ports || []; }
  }
  Object.defineProperty(FakeMessageEvent.prototype, 'source', { get() { return this._source; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'data', { get() { return this._data; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'ports', { get() { return this._ports; } });
  class FakeKeyEvent extends FakeEvent {
    constructor(init = {}) { super('keydown', init); this._i = init; }
  }
  for (const p of ['key', 'code', 'altKey', 'metaKey', 'ctrlKey', 'shiftKey', 'isComposing', 'repeat', 'keyCode']) {
    Object.defineProperty(FakeKeyEvent.prototype, p, {
      get() { return this._i[p] !== undefined ? this._i[p] : (p === 'keyCode' ? 0 : (p === 'key' || p === 'code' ? '' : false)); },
    });
  }
  class FakeMouseEvent extends FakeEvent {
    constructor(type, init = {}) { super(type, init); this._i = init; }
  }
  for (const p of ['button', 'buttons', 'screenX', 'screenY', 'clientX', 'clientY']) {
    Object.defineProperty(FakeMouseEvent.prototype, p, { get() { return this._i[p] || 0; } });
  }
  class FakeNode {}
  Object.defineProperty(FakeNode.prototype, 'nodeType', { get() { return 1; } });
  Object.defineProperty(FakeNode.prototype, 'parentElement', { get() { return null; } });
  class FakeElement extends FakeNode {}
  FakeElement.prototype.setPointerCapture = function () {};
  FakeElement.prototype.releasePointerCapture = function () {};
  Object.defineProperty(FakeElement.prototype, 'shadowRoot', { get() { return this._sr || null; } });
  FakeElement.prototype.matches = function (sel) {
    if (!this._tag) return false;
    return sel.split(',').some((s) => s.trim() === this._tag || (this._role && s.trim() === `[role="${this._role}"]`));
  };
  class FakeShadowRoot {
    constructor(activeEl) { this._activeEl = activeEl || null; }
  }
  Object.defineProperty(FakeShadowRoot.prototype, 'activeElement', { get() { return this._activeEl; } });
  class FakeHTMLElement extends FakeElement {
    constructor(tag = 'div', role = '') { super(); this._tag = tag; this._role = role; this._editable = false; }
  }
  Object.defineProperty(FakeHTMLElement.prototype, 'isContentEditable', { get() { return !!this._editable; } });
  FakeHTMLElement.prototype.focus = function () {};
  class FakeDOMTokenList {}
  FakeDOMTokenList.prototype.add = function () {};
  FakeDOMTokenList.prototype.remove = function () {};
  class FakeDocument extends FakeEventTarget {
    constructor() {
      super();
      this.readyState = 'complete';
      this.currentScript = { remove() {} };
      this.documentElement = { dataset: {}, style: { setProperty() {} }, classList: new FakeDOMTokenList(), getBoundingClientRect: () => ({ height: 100 }) };
      this.body = new FakeHTMLElement('body');
      this._activeEl = this.body;
    }
    querySelector() { return null; }
  }
  Object.defineProperty(FakeDocument.prototype, 'hidden', { get() { return false; } });
  Object.defineProperty(FakeDocument.prototype, 'activeElement', { get() { return this._activeEl; } });
  class FakePort extends FakeEventTarget {}
  FakePort.prototype.postMessage = function (m) { hostSent.push(m); };
  FakePort.prototype.start = function () {};
  const port = new FakePort();
  const uaProto = {};
  Object.defineProperty(uaProto, 'isActive', { get() { return true; } });
  const parentWin = { postMessage() {} };
  const doc = new FakeDocument();
  const sandbox = {
    EventTarget: FakeEventTarget, Event: FakeEvent, MessageEvent: FakeMessageEvent,
    KeyboardEvent: FakeKeyEvent, MouseEvent: FakeMouseEvent, PointerEvent: FakeMouseEvent,
    Node: FakeNode, Element: FakeElement, HTMLElement: FakeHTMLElement, ShadowRoot: FakeShadowRoot,
    DOMTokenList: FakeDOMTokenList, Document: FakeDocument, MessagePort: FakePort,
    ResizeObserver: class { observe() {} },
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {},
    Blob: class {}, URL: { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} }, ArrayBuffer,
    document: doc,
    navigator: { userActivation: Object.create(uaProto), platform: 'MacIntel', userAgent: 'Chrome' },
    parent: parentWin,
    setTimeout: (fn) => fn(),
    clearTimeout: () => {},
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext('(' + bridgeSrc + ')("n426", { float: true });', sandbox);
  const doInit = () => {
    const initEv = new FakeMessageEvent({
      type: 'lw:init', nonce: 'n426',
      theme: { scheme: 'light', tokens: {} },
      viewport: { mode: 'floating', pointer: 'fine', capped: false },
      state: { rev: 1, mode: 'live', public: {}, private: null, recent_chat: [] },
      viewer: { id: 1, name: 'Owner', kind: 'owner', isController: true },
    }, parentWin, [port]);
    (winListeners.get('message') || []).slice().forEach((fn) => fn(initEv));
  };
  if (sendInit) doInit();
  const emitWin = (type, ev) => (winListeners.get(type) || []).slice().forEach((fn) => fn(ev));
  return { sandbox, doc, hostSent, doInit, emitWin, FakeKeyEvent, FakeMouseEvent, FakeEvent, FakeHTMLElement, FakeShadowRoot };
}

const same = (a, b, msg) => assert.deepStrictEqual(JSON.parse(JSON.stringify(a)), b, msg);

// 1. Pending captureKeys before lw:init flushes on handshake, normalized & deduplicated.
const pre = boot(false);
const retPre = pre.sandbox.LyraWidget.captureKeys([' 2 ', 1, '1', 'x', 10, -1, '9', '0', 'foo', null]);
same(Array.from(retPre), ['0', '1', '2', '9']);
assert.strictEqual(Object.isFrozen(retPre), true);
assert.strictEqual(pre.hostSent.length, 0);
pre.doInit();
assert(pre.hostSent.some((m) => m.type === 'lw:capture-keys' && JSON.stringify(m.keys) === '["0","1","2","9"]'),
  'expected pending lw:capture-keys flushed on init, got ' + JSON.stringify(pre.hostSent));

// 2. Live captureKeys accepts Set/string/null/[] and suppresses lw:hotkey only for captured digits.
const env = boot(true);
env.hostSent.length = 0;
same(Array.from(env.sandbox.LyraWidget.captureKeys(new Set(['3', 1, '3', 'z']))), ['1', '3']);
same(env.hostSent[env.hostSent.length - 1], { type: 'lw:capture-keys', keys: ['1', '3'] });
env.hostSent.length = 0;
env.emitWin('keydown', new env.FakeKeyEvent({ key: '1', code: 'Digit1' }));
env.emitWin('keydown', new env.FakeKeyEvent({ key: '3', code: 'Digit3' }));
env.emitWin('keydown', new env.FakeKeyEvent({ key: '4', code: 'Digit4' }));
same(env.hostSent, [{ type: 'lw:hotkey', key: '4' }]);

// Clear with [] and null; verify '1' emits again.
same(Array.from(env.sandbox.LyraWidget.captureKeys([])), []);
same(env.hostSent[env.hostSent.length - 1], { type: 'lw:capture-keys', keys: [] });
env.hostSent.length = 0;
env.sandbox.LyraWidget.captureKeys(null);
same(env.hostSent[env.hostSent.length - 1], { type: 'lw:capture-keys', keys: [] });
env.hostSent.length = 0;
env.emitWin('keydown', new env.FakeKeyEvent({ key: '1', code: 'Digit1' }));
same(env.hostSent, [{ type: 'lw:hotkey', key: '1' }]);

// Cap at 64 entries on huge iterable.
const huge = new Array(80).fill('5');
huge[79] = '8';
same(Array.from(env.sandbox.LyraWidget.captureKeys(huge)), ['5']);

// 3. preventDefault() still suppresses lw:hotkey even when not captured.
env.hostSent.length = 0;
const pdEv = new env.FakeKeyEvent({ key: '6', code: 'Digit6' });
pdEv.preventDefault();
env.emitWin('keydown', pdEv);
same(env.hostSent, []);

// 4. Plain Backquote (`) and macOS Chinese physical Backquote ('·') emit lw:close-shortcut;
// blocked by Alt+W/Option+W, modifiers, editable/menu/listbox/combobox, IME, repeat, untrusted, or preventDefault.
for (const ok of [
  { key: '`', code: 'Backquote', keyCode: 192 },
  { key: '\u00b7', code: 'Backquote', keyCode: 192, isComposing: false },
  { key: '`', code: '' },
]) {
  env.hostSent.length = 0;
  env.emitWin('keydown', new env.FakeKeyEvent(ok));
  same(env.hostSent, [{ type: 'lw:close-shortcut' }], JSON.stringify(ok));
}
for (const bad of [
  { key: 'w', code: 'KeyW', altKey: true },
  { key: '\u2211', code: 'KeyW', altKey: true },
  { key: '~', code: 'Backquote', shiftKey: true },
  { key: '`', code: 'Backquote', metaKey: true },
  { key: '`', code: 'Backquote', ctrlKey: true },
  { key: '`', code: 'Backquote', altKey: true },
  { key: '`', code: 'Backquote', repeat: true },
  { key: '`', code: 'Backquote', isComposing: true },
  { key: '\u00b7', code: 'Backquote', keyCode: 229 },
  { key: '`', code: 'Backquote', isTrusted: false },
]) {
  env.hostSent.length = 0;
  env.emitWin('keydown', new env.FakeKeyEvent(bad));
  same(env.hostSent, [], 'should block ' + JSON.stringify(bad));
}
env.hostSent.length = 0;
const pdCloseEv = new env.FakeKeyEvent({ key: '`', code: 'Backquote', keyCode: 192 });
pdCloseEv.preventDefault();
env.emitWin('keydown', pdCloseEv);
same(env.hostSent, [], 'preventDefault must suppress Backquote');
for (const blocker of [
  { label: 'input', make: () => new env.FakeHTMLElement('input') },
  { label: 'textarea', make: () => new env.FakeHTMLElement('textarea') },
  { label: 'select', make: () => new env.FakeHTMLElement('select') },
  { label: 'contenteditable', make: () => { const el = new env.FakeHTMLElement('div'); el._editable = true; return el; } },
  { label: 'role=menu', make: () => new env.FakeHTMLElement('div', 'menu') },
  { label: 'role=listbox', make: () => new env.FakeHTMLElement('div', 'listbox') },
  { label: 'role=combobox', make: () => new env.FakeHTMLElement('div', 'combobox') },
]) {
  env.doc._activeEl = blocker.make();
  env.hostSent.length = 0;
  env.emitWin('keydown', new env.FakeKeyEvent({ key: '`', code: 'Backquote', keyCode: 192 }));
  same(env.hostSent, [], blocker.label + ' must suppress Backquote');
}
env.doc._activeEl = env.doc.body;

// 5. Shadow DOM active element walk blocks Backquote (`), macOS Chinese Backquote ('·'), and digit hotkeys inside nested open Shadow DOM.
const shadowInput = new env.FakeHTMLElement('input');
const innerSR = new env.FakeShadowRoot(shadowInput);
const innerHost = new env.FakeHTMLElement('div');
innerHost._sr = innerSR;
const outerSR = new env.FakeShadowRoot(innerHost);
const outerHost = new env.FakeHTMLElement('div');
outerHost._sr = outerSR;
env.doc._activeEl = outerHost;
env.hostSent.length = 0;
env.emitWin('keydown', new env.FakeKeyEvent({ key: '`', code: 'Backquote', keyCode: 192 }));
env.emitWin('keydown', new env.FakeKeyEvent({ key: '\u00b7', code: 'Backquote', keyCode: 192 }));
env.emitWin('keydown', new env.FakeKeyEvent({ key: '1', code: 'Digit1' }));
same(env.hostSent, [], 'nested Shadow DOM input must suppress Backquote, macOS Chinese Backquote, and digits');
env.doc._activeEl = env.doc.body;
env.hostSent.length = 0;
env.emitWin('keydown', new env.FakeKeyEvent({ key: '1', code: 'Digit1' }));
same(env.hostSent, [{ type: 'lw:hotkey', key: '1' }], 'digits fire again after leaving Shadow DOM');

// 6. Trusted pointerdown & focus emit lw:activate; untrusted ignored.
env.hostSent.length = 0;
env.emitWin('pointerdown', new env.FakeMouseEvent('pointerdown', { button: 0, isTrusted: false }));
env.emitWin('focus', new env.FakeEvent('focus', { isTrusted: false }));
same(env.hostSent, []);
env.emitWin('pointerdown', new env.FakeMouseEvent('pointerdown', { button: 0, isTrusted: true }));
env.emitWin('focus', new env.FakeEvent('focus', { isTrusted: true }));
same(env.hostSent, [
  { type: 'lw:activate', via: 'pointer' },
  { type: 'lw:activate', via: 'focus' },
]);
console.log('NODE_426_OK');
"""
    res = subprocess.run(['node', '-e', node_code, str(STATIC / 'widgets.js')], capture_output=True, text=True)
    self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
    self.assertIn('NODE_426_OK', res.stdout)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task426MaximizedHotkeysE2E(unittest.TestCase):
  """Real headless Chromium E2E tests for Task #426."""

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv
    self.other_conv = self.home.project_conv

  def _send_widget(self, title, html_body='', script='', mode='live', mid_tag=None):
    tag = str(mid_tag or title)
    html = (
      '<!doctype html><html><head><style>'
      'html,body{margin:0;padding:8px;font:14px system-ui}'
      '#scroller{height:1200px;background:linear-gradient(#eef,#dde);padding:8px}'
      '</style></head>'
      f'<body data-wid="{tag}">'
      f'<button id="inc" type="button">Count: <span id="cnt">0</span></button>'
      f'<div id="scroller">{html_body or title}</div>'
      '<script>'
      'window.__count = 0;'
      'document.getElementById("inc").addEventListener("click", () => {'
      '  window.__count++; document.getElementById("cnt").textContent = String(window.__count);'
      '});'
      + script +
      '</script></body></html>'
    )
    return self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': html,
      'mode': mode,
      'title': title,
      'summary': f'Summary for {title}.',
      'height_hint': 200,
      'public': {},
    })['message']

  def _api_ops(self, ops):
    cur = self.home.owner.call('GET', '/api/v1/atrium')
    return self.home.owner.call('POST', '/api/v1/atrium/ops', {
      'expected_rev': cur['rev'],
      'ops': ops,
    })

  def _open_page(self, width=1440, height=900, theme='light'):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = self.home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate(self.home.base + '/')
    c.wait_for('!!S.board && !!document.querySelector("#atrium-bar .atrium-cell")', timeout=12)
    return c

  def _assert_clean(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'console/page errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'CSP violations: {res["csp"]}')

  def _card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def test_01_unified_stack_zero_reload_escape_and_demotion(self):
    wa = self._send_widget('App Alpha', mid_tag='alpha')
    wb = self._send_widget('App Beta', mid_tag='beta')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'App Alpha'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'App Beta'},
    ])
    c = self._open_page()
    ka = self._card(wa['id'])
    kb = self._card(wb['id'])
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}}}})); true')

    # Open A via hotkey 1 and maximize A.
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible && !!document.querySelector({json.dumps(ka + " iframe")}) && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _click_el(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.expanded', timeout=4)
    time.sleep(0.2)
    sid_a = _attach_widget_frame(c, 'alpha')
    self.assertIsNotNone(sid_a, 'failed to attach Alpha iframe')
    sa0 = _eval_frame(c, sid_a, 'document.getElementById("inc").click(); window.scrollTo(0, 260); ({ c: window.__count, y: window.scrollY })', user_gesture=True)
    self.assertEqual(sa0['c'], 1)
    self.assertGreater(sa0['y'], 200, sa0)
    c.wait_for(f'!!document.querySelector({json.dumps(ka + ".is-focused")})', timeout=3)

    # Press 2 while A is maximized -> B floats above A (:popover-open, undistorted bounds, A state intact).
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI?.getRuntime({wb["id"]})?.visible && widgetsUI.isRuntimeTopmost({wb["id"]}) && !!document.querySelector({json.dumps(kb + ":popover-open iframe")})', timeout=8)
    time.sleep(0.2)
    sid_b = _attach_widget_frame(c, 'beta')
    self.assertIsNotNone(sid_b, 'failed to attach Beta iframe')
    sb0 = _eval_frame(c, sid_b, 'document.getElementById("inc").click(); document.getElementById("inc").click(); window.scrollTo(0, 180); ({ c: window.__count, y: window.scrollY })', user_gesture=True)
    self.assertEqual(sb0['c'], 2)
    self.assertGreater(sb0['y'], 100, sb0)

    b_pos = c.eval(f"""(() => {{
      const a = document.querySelector({json.dumps(ka)});
      const b = document.querySelector({json.dumps(kb)});
      const r = b.getBoundingClientRect();
      const cx = r.left + r.width / 2, cy = r.top + 16;
      const hit = document.elementFromPoint(cx, cy);
      return {{
        bPopover: b.matches(':popover-open'),
        bW: Math.round(r.width), bH: Math.round(r.height),
        hitB: !!(hit && b.contains(hit)),
        aFocused: a.classList.contains('is-focused'),
        aUnfocused: a.classList.contains('is-unfocused'),
        bFocused: b.classList.contains('is-focused'),
        bCenter: [cx, cy],
      }};
    }})()""")
    self.assertTrue(b_pos['bPopover'] and b_pos['hitB'] and b_pos['bFocused'] and b_pos['aUnfocused'] and not b_pos['aFocused'], b_pos)
    self.assertGreater(b_pos['bW'], 250)
    self.assertLess(b_pos['bW'], 1400)

    # Escape inside B's iframe moves focus to B.box; B stays open & A stays maximized.
    _eval_frame(c, sid_b, 'document.getElementById("inc").focus({ preventScroll: true })', user_gesture=True)
    _press(c, 'Escape', 'Escape', 27)
    time.sleep(0.2)
    esc_state = c.eval(f'({{ aExp: !!widgetsUI.getRuntime({wa["id"]}).expanded, bMin: !!widgetsUI.getRuntime({wb["id"]}).minimized, bTop: widgetsUI.isRuntimeTopmost({wb["id"]}) }})')
    self.assertTrue(esc_state['aExp'] and not esc_state['bMin'] and esc_state['bTop'], esc_state)

    # Click A's card chrome (far left of header, outside B) -> raises A above B; B stays floating underneath!
    _click_pt(c, 160, 18)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wa["id"]})', timeout=4)
    hit_after_chrome = c.eval(f"""(() => {{
      const a = document.querySelector({json.dumps(ka)});
      const b = document.querySelector({json.dumps(kb)});
      const hit = document.elementFromPoint({b_pos["bCenter"][0]}, {b_pos["bCenter"][1]});
      return {{ hitA: !!(hit && a.contains(hit)), bMin: !!widgetsUI.getRuntime({wb["id"]}).minimized, aFoc: a.classList.contains('is-focused'), bUnf: b.classList.contains('is-unfocused') }};
    }})()""")
    self.assertTrue(hit_after_chrome['hitA'] and not hit_after_chrome['bMin'] and hit_after_chrome['aFoc'] and hit_after_chrome['bUnf'], hit_after_chrome)

    # Press 2 -> B raises back above A, zero reload on both.
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=4)
    self.assertEqual(_eval_frame(c, sid_a, 'window.__count'), 1)
    self.assertEqual(_eval_frame(c, sid_b, 'window.__count'), 2)
    self.assertGreater(_eval_frame(c, sid_a, 'window.scrollY'), 200)
    self.assertGreater(_eval_frame(c, sid_b, 'window.scrollY'), 100)

    # Click inside A's iframe directly (far from B) -> lw:activate raises A above B with zero reload!
    _click_pt(c, 80, 400)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wa["id"]})', timeout=4)
    self.assertFalse(c.eval(f'!!widgetsUI.getRuntime({wb["id"]}).minimized'))
    self.assertEqual(_eval_frame(c, sid_a, 'window.__count'), 1)
    self.assertEqual(_eval_frame(c, sid_b, 'window.__count'), 2)

    # Press 2 then 1 -> 1 raises A above B (not minimized); press 1 again -> minimizes A revealing B, demoted to .lw-stage!
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wa["id"]}) && !widgetsUI.getRuntime({wb["id"]}).minimized', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]}).minimized && !document.querySelector({json.dumps(kb)}).hasAttribute("popover")', timeout=4)
    demoted = c.eval(f"""(() => {{
      const b = document.querySelector({json.dumps(kb)});
      return {{
        hasPop: b.hasAttribute('popover'),
        popOpen: b.matches(':popover-open'),
        inStage: !!b.closest('#widget-stage'),
        bFocused: b.classList.contains('is-focused'),
      }};
    }})()""")
    self.assertTrue(not demoted['hasPop'] and not demoted['popOpen'] and demoted['inStage'] and demoted['bFocused'], demoted)
    self.assertEqual(_eval_frame(c, sid_b, 'window.__count'), 2)
    self.assertGreater(_eval_frame(c, sid_b, 'window.scrollY'), 100)

    # Restore A: it was minimized from Full View, so it returns to Full View (Task #430). Then exit -> B demotes cleanly back to .lw-stage.
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]}).expanded && document.querySelector({json.dumps(kb)}).matches(":popover-open")', timeout=4)
    _click_el(c, f'{ka} .lw-tool[aria-label="Exit full view"]')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}).expanded && !document.querySelector({json.dumps(kb)}).hasAttribute("popover")', timeout=4)
    self.assertEqual(_eval_frame(c, sid_a, 'window.__count'), 1)
    self.assertEqual(_eval_frame(c, sid_b, 'window.__count'), 2)
    self._assert_clean(c)

  def test_02_focus_tracking_light_dark_and_backquote_close(self):
    wb = self._send_widget('Single Float', mid_tag='single')
    self._api_ops([{'op': 'pin', 'widget_message_id': wb['id'], 'label': 'Single Float'}])
    for theme, grey_rgb in (('light', 'rgb(213, 214, 217)'), ('dark', 'rgb(74, 76, 82)')):
      c = self._open_page(theme=theme)
      kb = self._card(wb['id'])
      c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"2":{{"kind":"item","mid":{wb["id"]}}}}})); true')
      _press(c, '2', 'Digit2', 50)
      c.wait_for(f'!!widgetsUI?.getRuntime({wb["id"]})?.visible && !!document.querySelector({json.dumps(kb + ".is-focused iframe")})', timeout=8)
      foc_style = c.eval(f"""(() => {{
        const b = document.querySelector({json.dumps(kb)});
        return {{
          foc: b.classList.contains('is-focused'),
          unf: b.classList.contains('is-unfocused'),
          weight: getComputedStyle(b.querySelector('.lw-title')).fontWeight,
          dot: getComputedStyle(b.querySelector('.lw-tl .is-tl-red'), '::before').backgroundColor,
          bd: getComputedStyle(b).borderColor,
          sh: getComputedStyle(b).boxShadow,
        }};
      }})()""")
      self.assertTrue(foc_style['foc'] and not foc_style['unf'], (theme, foc_style))
      self.assertEqual(foc_style['dot'], 'rgb(255, 95, 87)', (theme, foc_style))

      # Click chat group in sidebar -> single float becomes unfocused & Backquote (`) does NOT close it!
      _click_el(c, f'.conv-row[data-conv-id="{self.other_conv}"] .conv-main, #conv-list .conv-main')
      c.wait_for(f'widgetsUI.getFocusedKey() === null && document.querySelector({json.dumps(kb)}).classList.contains("is-unfocused")', timeout=4)
      c.wait_for(f'getComputedStyle(document.querySelector({json.dumps(kb + " .lw-tl .is-tl-red")}), "::before").backgroundColor === {json.dumps(grey_rgb)}', timeout=3)
      unf_style = c.eval(f"""(() => {{
        const b = document.querySelector({json.dumps(kb)});
        return {{
          weight: getComputedStyle(b.querySelector('.lw-title')).fontWeight,
          dot: getComputedStyle(b.querySelector('.lw-tl .is-tl-red'), '::before').backgroundColor,
          bd: getComputedStyle(b).borderColor,
          sh: getComputedStyle(b).boxShadow,
        }};
      }})()""")
      self.assertEqual(unf_style['weight'], '500', (theme, unf_style))
      self.assertEqual(unf_style['dot'], grey_rgb, (theme, unf_style))
      self.assertNotEqual(unf_style['bd'], foc_style['bd'], (theme, foc_style, unf_style))
      # Task #431: neutral rim plus elevation, no accent ring. An invalid shadow falls back silently, so pin the drawn layers.
      rim, foc_sh, unf_sh = {
        'light': ('rgba(31, 35, 40, 0.2)', ['rgba(255, 255, 255, 0.85) 0px 1px 0px 0px inset', 'rgba(32, 33, 36, 0.22) 0px 20px 46px 0px',
                                            'rgba(32, 33, 36, 0.12) 0px 4px 12px 0px'], ['rgba(32, 33, 36, 0.09) 0px 6px 18px 0px']),
        'dark': ('rgba(255, 255, 255, 0.22)', ['rgba(255, 255, 255, 0.12) 0px 1px 0px 0px inset', 'rgba(0, 0, 0, 0.72) 0px 22px 54px 0px',
                                               'rgba(0, 0, 0, 0.48) 0px 4px 14px 0px'], ['rgba(0, 0, 0, 0.34) 0px 6px 20px 0px']),
      }[theme]
      drawn = lambda sh: [x for x in re.split(r', (?=rgb)', sh) if not x.startswith('rgba(0, 0, 0, 0) ')]
      self.assertEqual(foc_style['bd'], rim, theme)
      self.assertEqual(drawn(foc_style['sh']), foc_sh, theme)
      self.assertEqual(drawn(unf_style['sh']), unf_sh, theme)

      _press(c, '`', 'Backquote', 192, text='`')
      time.sleep(0.2)
      self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), f'{theme}: Backquote must not close unfocused float')

      # Click back onto B card chrome -> focused again -> Alt+W, Option+W, modified Backquote, and IME do NOT close B.
      _click_el(c, f'{kb} .lw-title')
      c.wait_for(f'document.querySelector({json.dumps(kb)}).classList.contains("is-focused")', timeout=3)
      for key, code, vk, mods, txt in (
        ('w', 'KeyW', 87, 1, ''),
        ('\u2211', 'KeyW', 87, 1, ''),
        ('~', 'Backquote', 192, 8, '~'),
        ('`', 'Backquote', 192, 4, ''),
        ('`', 'Backquote', 192, 2, ''),
        ('`', 'Backquote', 192, 1, ''),
      ):
        _press(c, key, code, vk, modifiers=mods, text=txt)
      c.eval("""(() => {
        const ae = document.activeElement || document.body;
        ae.dispatchEvent(new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, isComposing: true, bubbles: true, cancelable: true }));
        ae.dispatchEvent(new KeyboardEvent('keydown', { key: '\u00b7', code: 'Backquote', keyCode: 229, isComposing: false, bubbles: true, cancelable: true }));
        return true;
      })()""")
      time.sleep(0.2)
      self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), f'{theme}: blocked combos/IME must not close focused float')

      # Plain Backquote (`) closes B from host chrome.
      _press(c, '`', 'Backquote', 192, text='`')
      c.wait_for(f'!widgetsUI.getRuntime({wb["id"]})', timeout=4)

      # Re-open B, click card chrome -> macOS Chinese layout physical Backquote ('·') closes B from host chrome.
      _press(c, '2', 'Digit2', 50)
      c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
      _click_el(c, f'{kb} .lw-title')
      c.wait_for(f'document.querySelector({json.dumps(kb)}).classList.contains("is-focused")', timeout=3)
      _press(c, '\u00b7', 'Backquote', 192, text='\u00b7')
      c.wait_for(f'!widgetsUI.getRuntime({wb["id"]})', timeout=4)

      # Re-open B, focus inside iframe -> Alt+W, Option+W, and modified Backquote do NOT close B; plain Backquote closes B.
      _press(c, '2', 'Digit2', 50)
      c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.activeElement?.tagName === "IFRAME"', timeout=8)
      for key, code, vk, mods, txt in (
        ('w', 'KeyW', 87, 1, ''),
        ('\u2211', 'KeyW', 87, 1, ''),
        ('~', 'Backquote', 192, 8, '~'),
        ('`', 'Backquote', 192, 4, ''),
        ('`', 'Backquote', 192, 2, ''),
        ('`', 'Backquote', 192, 1, ''),
      ):
        _press(c, key, code, vk, modifiers=mods, text=txt)
      time.sleep(0.2)
      self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), f'{theme}: blocked combos inside iframe must not close float')
      _press(c, '`', 'Backquote', 192, text='`')
      c.wait_for(f'!widgetsUI.getRuntime({wb["id"]})', timeout=4)

      # Re-open B, focus inside iframe -> macOS Chinese layout physical Backquote ('·', Backquote, 192) closes B from iframe!
      _press(c, '2', 'Digit2', 50)
      c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.activeElement?.tagName === "IFRAME"', timeout=8)
      _press(c, '\u00b7', 'Backquote', 192, text='\u00b7')
      c.wait_for(f'!widgetsUI.getRuntime({wb["id"]})', timeout=4)

      # Verify inline card never acquires .is-unfocused/.is-focused across expand -> exit -> float,
      # and Dark float traffic-light rimShadow is immediately 0.5px with no stale transition.
      c.eval(f'openConv({self.conv}); true')
      c.wait_for(f'document.querySelector({json.dumps(kb)})?.dataset.state === "ready"', timeout=8)
      c.eval(f"""(() => {{
        const card = document.querySelector({json.dumps(kb)});
        window.__inlineBad = [];
        new MutationObserver(() => {{
          if (!card.classList.contains('is-expanded') && !card.classList.contains('is-floating')) {{
            if (card.classList.contains('is-unfocused') || card.classList.contains('is-focused')) {{
              window.__inlineBad.push(card.className);
            }}
          }}
        }}).observe(card, {{ attributes: true, attributeFilter: ['class'] }});
        return true;
      }})()""")
      _click_el(c, f'{kb} .lw-tool[aria-label="Open full view"]')
      c.wait_for(f'document.querySelector({json.dumps(kb)}).classList.contains("is-expanded")', timeout=4)
      # Non-staged expanded widget closes back inline on Backquote (`)!
      _press(c, '`', 'Backquote', 192, text='`')
      c.wait_for(f'!document.querySelector({json.dumps(kb)}).classList.contains("is-expanded")', timeout=4)
      self.assertEqual(c.eval('window.__inlineBad'), [], theme)
      _click_el(c, f'{kb} .lw-tool[aria-label="Float widget"]')
      c.wait_for(f'document.querySelector({json.dumps(kb)}).matches(".is-staged.is-floating.is-focused")', timeout=5)
      if theme == 'dark':
        rim = c.eval(f'getComputedStyle(document.querySelector({json.dumps(kb + " .lw-tl .is-tl-red")}), "::before").boxShadow')
        self.assertIn('0.5px', rim, rim)
      self.assertEqual(c.eval('window.__inlineBad'), [], theme)
      self._assert_clean(c)

  def test_03_capture_keys_and_prevent_default_topmost_only(self):
    wa = self._send_widget('Capture A', mid_tag='capA', script='LyraWidget.captureKeys(["1","2"]);')
    wb = self._send_widget(
      'Prevent B',
      mid_tag='prevB',
      script=(
        'window.addEventListener("keydown", (e) => {'
        '  if (e.key === "3") { e.preventDefault(); window.__pd3 = (window.__pd3 || 0) + 1; }'
        '  if (e.code === "Backquote" || e.key === "`") { e.preventDefault(); window.__pdBackquote = (window.__pdBackquote || 0) + 1; }'
        '});'
      ),
    )
    wc = self._send_widget('Target C', mid_tag='targC')
    wd = self._send_widget('Target D', mid_tag='targD')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'Capture A'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'Prevent B'},
      {'op': 'pin', 'widget_message_id': wc['id'], 'label': 'Target C'},
      {'op': 'pin', 'widget_message_id': wd['id'], 'label': 'Target D'},
    ])
    c = self._open_page()
    ka = self._card(wa['id'])
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}},"3":{{"kind":"item","mid":{wc["id"]}}},"4":{{"kind":"item","mid":{wd["id"]}}}}})); true')

    # Maximize A (captures 1 and 2). Pressing 1 or 2 inside iframe or card chrome does NOT trigger Atrium.
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible && document.activeElement?.tagName === "IFRAME" && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _click_el(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded', timeout=4)
    c.eval(f'document.querySelector({json.dumps(ka + " iframe")}).focus(); true')
    time.sleep(0.15)
    _press(c, '1', 'Digit1', 49)
    _press(c, '2', 'Digit2', 50)
    time.sleep(0.2)
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wa["id"]}).expanded && !widgetsUI.getRuntime({wa["id"]}).minimized'))
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wb["id"]}) || null'))
    # Card chrome also enforces captureKeys.
    _click_el(c, f'{ka} .lw-title')
    _press(c, '2', 'Digit2', 50)
    time.sleep(0.15)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wb["id"]}) || null'))
    # Uncaptured digit 4 still opens D!
    _press(c, '4', 'Digit4', 52)
    c.wait_for(f'!!widgetsUI.getRuntime({wd["id"]})?.visible && widgetsUI.isRuntimeTopmost({wd["id"]})', timeout=8)
    c.eval(f'widgetsUI.closeRuntime({wd["id"]}); true')

    # Open floating B above maximized A -> A's captureKeys(['1','2']) is ignored!
    c.eval(f'widgetsUI.openRuntime({wb["id"]}, {{ focus: true }}); true')
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=8)
    # In B, '3' is preventDefault'd -> does not open C; Backquote (`) is preventDefault'd -> does not close B.
    c.eval(f'document.querySelector({json.dumps(self._card(wb["id"]) + " iframe")}).focus(); true')
    time.sleep(0.15)
    _press(c, '3', 'Digit3', 51)
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.2)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wc["id"]}) || null'))
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wb["id"]})?.visible'), 'widget preventDefault must block Backquote close')
    sid_b = _attach_widget_frame(c, 'prevB')
    self.assertIsNotNone(sid_b)
    self.assertGreaterEqual(_eval_frame(c, sid_b, 'window.__pdBackquote || 0'), 1)
    # In B, '1' raises A despite A's captureKeys(['1','2'])!
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wa["id"]})', timeout=4)

    # Clear A's captureKeys and confirm '2' now opens/raises B from A.
    sid_a = _attach_widget_frame(c, 'capA')
    _eval_frame(c, sid_a, 'LyraWidget.captureKeys([])', user_gesture=True)
    time.sleep(0.15)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=4)

    # Unfocused floating A with captureKeys(['1']) -> clicking chat disables captureKeys so '1' triggers Atrium!
    _eval_frame(c, sid_a, 'LyraWidget.captureKeys(["1"])', user_gesture=True)
    c.eval(f'widgetsUI.closeRuntime({wb["id"]}); widgetsUI.focusRuntime({wa["id"]}, {{ focus: true }}); true')
    _click_el(c, f'{ka} .lw-tool[aria-label="Exit full view"]')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}).expanded', timeout=4)
    _click_el(c, f'.conv-row[data-conv-id="{self.other_conv}"] .conv-main, #conv-list .conv-main')
    c.wait_for('widgetsUI.getFocusedKey() === null', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]}).minimized', timeout=4)

    # Reload (teardownFrame) clears W.captureKeys cleanly when the reloaded frame does not re-capture.
    c.eval(f'widgetsUI.openRuntime({wc["id"]}, {{ focus: true }}); true')
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.visible && !!document.querySelector({json.dumps(self._card(wc["id"]) + " iframe")})', timeout=8)
    time.sleep(0.2)
    sid_c = _attach_widget_frame(c, 'targC')
    self.assertIsNotNone(sid_c)
    _eval_frame(c, sid_c, 'LyraWidget.captureKeys(["5"])', user_gesture=True)
    c.wait_for('widgetsUI.capturesKey("5")', timeout=3)
    kc = self._card(wc['id'])
    c.eval(f'document.querySelector({json.dumps(kc)} + \' .lw-tool[aria-label="More"]\').click(); true')
    c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=3)
    c.eval('[...document.querySelectorAll(".lw-menu:popover-open [role=menuitem]")].find((b) => /Reload/i.test(b.textContent)).click(); true')
    c.wait_for('!widgetsUI.capturesKey("5")', timeout=4)
    self._assert_clean(c)

  def test_04_top_layer_z_order_coexistence(self):
    wa = self._send_widget('Stack A', mid_tag='stackA')
    wb = self._send_widget('Stack B', mid_tag='stackB')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'Stack A'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'Stack B'},
    ])
    c = self._open_page()
    ka = self._card(wa['id'])
    kb = self._card(wb['id'])
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}}}})); true')
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible', timeout=8)
    _click_el(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded', timeout=4)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.querySelector({json.dumps(kb)}).matches(":popover-open")', timeout=8)

    # Open #help-dialog -> dialog paints above floating B and maximized A.
    c.eval('document.getElementById("help-dialog").showModal(); true')
    dlg_top = c.eval("""(() => {
      const dlg = document.getElementById('help-dialog');
      const r = dlg.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!(hit && dlg.contains(hit));
    })()""")
    self.assertTrue(dlg_top)
    # Backquote while #help-dialog is open must NOT close A or B.
    _press(c, '`', 'Backquote', 192)
    time.sleep(0.2)
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wa["id"]}) && !!widgetsUI.getRuntime({wb["id"]})'), '#help-dialog must block Backquote close')
    # Check help dialog displays Backquote (`) for Close or reopen the focused widget (desktop) with no Alt/W.
    help_entry = c.eval("""(() => {
      const dlg = document.getElementById('help-dialog');
      for (const dd of dlg.querySelectorAll('dd')) {
        if (dd.textContent.trim() === 'Close or reopen the focused widget (desktop)') {
          const dt = dd.previousElementSibling;
          return dt ? { text: dt.textContent, kbds: [...dt.querySelectorAll('kbd')].map((k) => k.textContent) } : null;
        }
      }
      return null;
    })()""")
    self.assertEqual(help_entry, {'text': '`', 'kbds': ['`']}, help_entry)
    c.eval('document.getElementById("help-dialog").close(); true')

    # Open B's widget menu -> .lw-menu is open in top layer above B and stays above after raising A.
    _click_el(c, f'{kb} .lw-tool.is-head-left, {kb} .lw-tool[aria-label="Widget actions"]')
    c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=4)
    c.eval(f'widgetsUI.focusRuntime({wa["id"]}); true')
    menu_top = c.eval("""(() => {
      const m = document.querySelector('.lw-menu:popover-open');
      const r = m.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!(hit && m.contains(hit));
    })()""")
    self.assertTrue(menu_top)
    _press(c, '`', 'Backquote', 192)
    time.sleep(0.2)
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wa["id"]}) && !!widgetsUI.getRuntime({wb["id"]})'), '.lw-menu must block Backquote close')
    _press(c, 'Escape', 'Escape', 27)

    # Verify .lw-toasts and .float-shell popovers remain above promoted B and maximized A after re-raising.
    top_order = c.eval(f"""(() => {{
      const toast = document.createElement('div');
      toast.className = 'toasts lw-toasts';
      toast.setAttribute('popover', 'manual');
      toast.style.cssText = 'position:fixed;inset:auto;left:24px;top:24px;width:120px;height:40px;margin:0;padding:0;';
      const tItem = document.createElement('div');
      tItem.className = 'toast';
      tItem.style.cssText = 'width:120px;height:40px;background:#111;color:#fff;pointer-events:auto;';
      tItem.textContent = 'Notice';
      toast.append(tItem);
      document.body.append(toast);
      toast.showPopover();
      const fs = document.createElement('div');
      fs.className = 'float-shell';
      fs.setAttribute('popover', 'manual');
      fs.style.cssText = 'position:fixed;inset:auto;left:200px;top:200px;width:220px;height:120px;margin:0;padding:0;background:#222;color:#fff;';
      document.body.append(fs);
      fs.showPopover();
      widgetsUI.focusRuntime({wb["id"]});
      widgetsUI.focusRuntime({wa["id"]});
      const hitT = document.elementFromPoint(60, 44);
      const hitF = document.elementFromPoint(260, 240);
      const ok = !!(hitT && toast.contains(hitT)) && !!(hitF && fs.contains(hitF));
      toast.hidePopover(); toast.remove();
      fs.hidePopover(); fs.remove();
      return ok;
    }})()""")
    self.assertTrue(top_order)
    self._assert_clean(c)

  def test_05_r2_regressions(self):
    wa = self._send_widget('R2 Alpha', mid_tag='r2A')
    wb = self._send_widget(
      'R2 Input B',
      mid_tag='r2B',
      html_body='<input id="b-in" type="text" style="width:200px;font-size:16px" /><div id="sh-host" style="margin-top:8px"></div>',
      script=(
        'const sr = document.getElementById("sh-host").attachShadow({ mode: "open" });'
        'const si = document.createElement("input"); si.id = "s-in"; si.type = "text"; si.style.width = "200px";'
        'sr.appendChild(si); window.__shIn = si;'
      ),
    )
    wc = self._send_widget('R2 Gamma', mid_tag='r2C')
    wd = self._send_widget('R2 Delta', mid_tag='r2D')
    wi = self._send_widget('R2 Inline I', mid_tag='r2I')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'R2 Alpha'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'R2 Input B'},
      {'op': 'pin', 'widget_message_id': wc['id'], 'label': 'R2 Gamma'},
      {'op': 'pin', 'widget_message_id': wd['id'], 'label': 'R2 Delta'},
    ])
    c = self._open_page()
    ka, kb, kc, kd, ki = (self._card(w['id']) for w in (wa, wb, wc, wd, wi))
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}},"3":{{"kind":"item","mid":{wc["id"]}}},"4":{{"kind":"item","mid":{wd["id"]}}}}})); true')

    # --- P2 #1: Cross-widget title click moves keyboard focus from B's input to A; same-widget preserves caret/drag ---
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI?.getRuntime({wb["id"]})?.visible && !!document.querySelector({json.dumps(kb + " iframe")}) && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
    # Position A and B side by side so both titles are unobstructed.
    c.eval(f"""(() => {{
      const a = document.querySelector({json.dumps(ka)}), b = document.querySelector({json.dumps(kb)});
      a.style.left = '80px'; a.style.top = '120px';
      b.style.left = '620px'; b.style.top = '120px';
      return true;
    }})()""")
    time.sleep(0.15)
    sid_b = _attach_widget_frame(c, 'r2B')
    self.assertIsNotNone(sid_b)
    _eval_frame(c, sid_b, '(() => { const inp = document.getElementById("b-in"); inp.focus(); inp.value = "x"; inp.setSelectionRange(1, 1); })()', user_gesture=True)
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    # Regular iframe <input> blocks Backquote close and receives '`'.
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), 'iframe input must block Backquote close')
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'x`')
    _eval_frame(c, sid_b, '(() => { const inp = document.getElementById("b-in"); inp.value = "x"; inp.setSelectionRange(1, 1); })()', user_gesture=True)

    # 0px click on floating A's title bar (cross-widget from B's focused input).
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).contains(document.activeElement)', timeout=3)
    self.assertNotEqual(c.eval(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})'), True)
    # Unclaimed digit 3 opens C and does NOT type into B's input.
    _press(c, '3', 'Digit3', 51)
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.visible && document.querySelector({json.dumps(kc)}).getAnimations().length === 0', timeout=8)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'x')
    c.eval(f'widgetsUI.closeRuntime({wc["id"]}); true')
    # Click A's title again and Backquote (`) closes A (leaving B open).
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).contains(document.activeElement)', timeout=3)
    _press(c, '`', 'Backquote', 192)
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && !!widgetsUI.getRuntime({wb["id"]})', timeout=4)

    # Same-widget Task #402 preservation: caret stays at index 2 across 0px title click & >4px drag!
    _eval_frame(c, sid_b, '(() => { const inp = document.getElementById("b-in"); inp.focus(); inp.value = "hello"; inp.setSelectionRange(2, 2); })()', user_gesture=True)
    _click_el(c, f'{kb} .lw-title')
    time.sleep(0.1)
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})'))
    self.assertEqual(_eval_frame(c, sid_b, '[document.getElementById("b-in").selectionStart, document.getElementById("b-in").selectionEnd]'), [2, 2])
    pt_b = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb + " .lw-title")}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt_b[0], 'y': pt_b[1]})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': pt_b[0], 'y': pt_b[1], 'button': 'left', 'clickCount': 1})
    for step in range(1, 5):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': pt_b[0] - step * 15, 'y': pt_b[1] + step * 5, 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': pt_b[0] - 60, 'y': pt_b[1] + 20, 'button': 'left', 'clickCount': 1})
    time.sleep(0.15)
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})'))
    self.assertEqual(_eval_frame(c, sid_b, '[document.getElementById("b-in").selectionStart, document.getElementById("b-in").selectionEnd]'), [2, 2])

    # --- P2 #4: Shadow DOM <input> inside B blocks Backquote (`), macOS Chinese Backquote ('·'), and digit hotkeys ---
    _eval_frame(c, sid_b, 'window.__shIn.focus(); window.__shIn.value = "";', user_gesture=True)
    _press(c, '`', 'Backquote', 192, text='`')
    _press(c, '\u00b7', 'Backquote', 192, text='\u00b7')
    _press(c, '1', 'Digit1', 49, text='1')
    time.sleep(0.2)
    self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), 'Shadow DOM input must block Backquote')
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wa["id"]}) || null'), 'Shadow DOM input must block digit 1')
    self.assertEqual(_eval_frame(c, sid_b, 'window.__shIn.value'), '`\u00b71')

    # --- Host editable #compose-body blocks Backquote (`) and keeps floating B open ---
    c.eval(f'openConv({self.conv}); true')
    c.wait_for('!!document.getElementById("compose-body") && !document.getElementById("compose-body").disabled', timeout=8)
    c.eval('(() => { const cb = document.getElementById("compose-body"); cb.focus(); cb.value = ""; return true; })()')
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertIsNotNone(c.eval(f'widgetsUI.getRuntime({wb["id"]})'), 'host #compose-body must block Backquote close')
    self.assertEqual(c.eval('document.getElementById("compose-body").value'), '`')
    c.eval('document.getElementById("compose-body").value = ""; true')

    # --- P3 #2: Clicking inside inline chat widget clears focusedWidget so floating B becomes .is-unfocused ---
    c.eval(f'openConv({self.conv}); true')
    c.wait_for(f'!!document.querySelector({json.dumps(ki + " iframe")})', timeout=8)
    _click_el(c, f'{kb} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}" && document.querySelector({json.dumps(kb)}).classList.contains("is-focused")', timeout=3)
    c.eval(f'const b = document.querySelector({json.dumps(kb)}); b.style.left = "40px"; b.style.top = "120px"; document.querySelector({json.dumps(ki)}).scrollIntoView({{ block: "center", behavior: "instant" }}); true')
    time.sleep(0.15)
    _click_el(c, f'{ki} iframe')
    c.wait_for(f'widgetsUI.getFocusedKey() === null && document.querySelector({json.dumps(kb)}).classList.contains("is-unfocused")', timeout=4)
    c.eval('document.getElementById("messages").focus({ preventScroll: true }); true')

    # --- P2 #2: Opening 4th window (2, 3, 4) while A is maximized evicts a float (B), never maximized A ---
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _click_el(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded', timeout=4)
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=8)
    _press(c, '3', 'Digit3', 51)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wc["id"]})', timeout=8)
    _press(c, '4', 'Digit4', 52)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wd["id"]})', timeout=8)
    cap_state = c.eval(f"""({{
      aExp: !!widgetsUI.getRuntime({wa["id"]}).expanded,
      aMin: !!widgetsUI.getRuntime({wa["id"]}).minimized,
      bMin: !!widgetsUI.getRuntime({wb["id"]}).minimized,
      cVis: !!widgetsUI.getRuntime({wc["id"]}).visible,
      dVis: !!widgetsUI.getRuntime({wd["id"]}).visible,
    }})""")
    self.assertEqual(cap_state, {'aExp': True, 'aMin': False, 'bMin': True, 'cVis': True, 'dVis': True}, cap_state)

    # --- P3 #1: Background shortcut shield stays active when expW exists even if float D is topmost ---
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '?', 'Slash', 191, modifiers=8)
    time.sleep(0.15)
    self.assertFalse(c.eval('document.getElementById("help-dialog").open'), 'background ? must stay blocked while Full View exists')
    # Pressing 1 still raises A above D!
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wa["id"]})', timeout=4)

    # --- P2 #3: Rapid <=80ms minimize + Full View exit leaves zero leaked popover attributes ---
    c.eval(f'widgetsUI.closeRuntime({wc["id"]}); widgetsUI.closeRuntime({wd["id"]}); true')
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.querySelector({json.dumps(kb)}).matches(":popover-open")', timeout=8)
    _press(c, '2', 'Digit2', 50)
    time.sleep(0.03)
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.03)
    # Task #430: A returns to Full View, so minimize it again; B must then come back with no Full View left above it.
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.03)
    _press(c, '1', 'Digit1', 49)
    time.sleep(0.03)
    _press(c, '2', 'Digit2', 50)
    time.sleep(0.3)
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wa["id"]}).minimized'))
    leaked = c.eval("""[...document.querySelectorAll('.lw-card.is-staged:not(.is-expanded)')].filter((el) => el.hasAttribute('popover') || el.matches(':popover-open')).map((el) => el.dataset.widgetMid)""")
    self.assertEqual(leaked, [], f'popover leaked on staged floats: {leaked}')
    self.assertTrue(c.eval(f'!!widgetsUI.getRuntime({wb["id"]}).visible && !!document.querySelector({json.dumps(kb)}).closest("#widget-stage")'))
    # Restore A and verify A raises cleanly above B (no stale top-layer float covering A).
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}).minimized && widgetsUI.isRuntimeTopmost({wa["id"]})', timeout=4)
    time.sleep(0.2)
    a_above_b = c.eval(f"""(() => {{
      const a = document.querySelector({json.dumps(ka)}), b = document.querySelector({json.dumps(kb)});
      const r = b.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 16);
      return !!(hit && a.contains(hit));
    }})()""")
    self.assertTrue(a_above_b, 'restored A must paint above B with no leaked popover')
    self._assert_clean(c)

  def _drag_pt(self, c, x, y, dx, dy, steps=6):
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    for i in range(1, steps + 1):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x + dx * i / steps, 'y': y + dy * i / steps, 'buttons': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x + dx, 'y': y + dy, 'button': 'left', 'clickCount': 1})

  def _click_frame_el(self, c, card_sel, sid, inner_sel):
    # Wait for the OOPIF compositor frame to sync hit-test geometry after any host move/drag.
    _eval_frame(c, sid, 'new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))')
    fr = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(card_sel + " iframe")}).getBoundingClientRect(); return {{ x: r.left, y: r.top }}; }})()')
    ir = _eval_frame(c, sid, f'(() => {{ const r = document.querySelector({json.dumps(inner_sel)}).getBoundingClientRect(); return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }}; }})()')
    self.assertIsNotNone(ir, f'inner element not found: {inner_sel}')
    _click_pt(c, fr['x'] + ir['x'], fr['y'] + ir['y'])
    _eval_frame(c, sid, 'new Promise((r) => requestAnimationFrame(r))')

  def test_06_r3_reversed_order_oopif_focus_zoom_and_polishes(self):
    wa = self._send_widget(
      'R3 Alpha',
      mid_tag='r3A',
      html_body='<div style="margin-top:8px"><button id="a-btn" type="button">Btn A</button> <input id="a-in" type="text" style="width:160px" /></div>',
    )
    wb = self._send_widget(
      'R3 Beta',
      mid_tag='r3B',
      html_body='<div style="margin-top:8px"><input id="b-in" type="text" style="width:180px;font-size:16px" /> <button id="b-btn" type="button">Btn B</button></div>',
    )
    wc = self._send_widget('R3 Gamma', mid_tag='r3C')
    wd = self._send_widget('R3 Delta', mid_tag='r3D')
    wi = self._send_widget('R3 Inline Zoom Anchor', mid_tag='r3I')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'R3 Alpha'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'R3 Beta'},
      {'op': 'pin', 'widget_message_id': wc['id'], 'label': 'R3 Gamma'},
      {'op': 'pin', 'widget_message_id': wd['id'], 'label': 'R3 Delta'},
    ])
    c = self._open_page()
    ka, kb, kc, kd, ki = (self._card(w['id']) for w in (wa, wb, wc, wd, wi))
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}},"3":{{"kind":"item","mid":{wc["id"]}}},"4":{{"kind":"item","mid":{wd["id"]}}}}})); true')

    # --- (a1) P2 #1 reversed order: open B (2), then A (1), drag A aside, click B input/button, click A title (0px) ---
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI?.getRuntime({wb["id"]})?.visible && !!document.querySelector({json.dumps(kb + " iframe")}) && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible && !!document.querySelector({json.dumps(ka + " iframe")}) && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    sid_b = _attach_widget_frame(c, 'r3B')
    self.assertIsNotNone(sid_b)

    # Wait for B and A to settle, then position B left (40, 120) and A right (>= 760, 120) with real drags.
    def _settle_rect(sel):
      c.wait_for(f"""(async () => {{
        const el = document.querySelector({json.dumps(sel)});
        if (!el || el.getAnimations().length > 0) return false;
        const r0 = el.getBoundingClientRect();
        await new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(res)));
        const r1 = el.getBoundingClientRect();
        return r0.left === r1.left && r0.top === r1.top && r0.width === r1.width && r0.height === r1.height && el.getAnimations().length === 0;
      }})()""", timeout=6)
    def _real_move_card(sel, target_x, target_y):
      _settle_rect(sel)
      info = c.eval(f'(() => {{ const h = document.querySelector({json.dumps(sel + " .lw-head")}); const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); const t = document.querySelector({json.dumps(sel + " .lw-title")}).getBoundingClientRect(); const tx = t.left + t.width / 2, ty = t.top + t.height / 2; const hit = document.elementFromPoint(tx, ty); return {{ x: r.left, y: r.top, tx, ty, ok: !!(hit && h.contains(hit) && !hit.closest("button")) }}; }})()')
      self.assertTrue(info['ok'], (sel, info))
      self._drag_pt(c, info['tx'], info['ty'], target_x - info['x'], target_y - info['y'])
      _settle_rect(sel)
      return c.eval(f'(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return {{ left: r.left, top: r.top, width: r.width, height: r.height }}; }})()')

    a_moved = _real_move_card(ka, 760, 120)
    self.assertGreaterEqual(a_moved['left'], 740, a_moved)
    b_moved = _real_move_card(kb, 40, 120)
    self.assertTrue(abs(b_moved['left'] - 40) <= 12 and abs(b_moved['top'] - 120) <= 12, b_moved)

    # Peter #5009: In reversed order (B then A), B's same-window title click/drag preserves caret and keeps C/D closed.
    self._click_frame_el(c, kb, sid_b, '#b-in')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    for ch, code, vk in (('b', 'KeyB', 66), ('e', 'KeyE', 69), ('t', 'KeyT', 84), ('a', 'KeyA', 65)):
      _press(c, ch, code, vk, text=ch)
    for _ in range(2):
      _press(c, 'ArrowLeft', 'ArrowLeft', 37)
    time.sleep(0.1)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'beta')
    self.assertEqual(_eval_frame(c, sid_b, '[document.getElementById("b-in").selectionStart, document.getElementById("b-in").selectionEnd]'), [2, 2])
    _click_el(c, f'{kb} .lw-title')
    time.sleep(0.1)
    _press(c, '3', 'Digit3', 51, text='3')
    time.sleep(0.15)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'be3ta')
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wc["id"]}) || null'), '0px click on B title must keep C closed')
    tb0 = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb + " .lw-title")}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
    self._drag_pt(c, tb0[0], tb0[1], 40, 20)
    time.sleep(0.15)
    _press(c, '4', 'Digit4', 52, text='4')
    time.sleep(0.15)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'be34ta')
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({wd["id"]}) || null'), 'drag on B title must keep D closed')

    # Click A's title without dragging -> must STILL move real keyboard focus out of B's OOPIF (#5000).
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).contains(document.activeElement)', timeout=3)
    _press(c, '3', 'Digit3', 51, text='3')
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.visible && document.querySelector({json.dumps(kc)}).getAnimations().length === 0', timeout=8)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'be34ta', 'digit 3 must not type into B after clicking A title')
    c.eval(f'widgetsUI.closeRuntime({wc["id"]}); true')
    c.wait_for(f'!document.querySelector({json.dumps(kc)})', timeout=4)

    # Peter #5009: Backquote (`) from B's <button> in reversed-order OOPIF state closes B (leaving A open).
    self._click_frame_el(c, kb, sid_b, '#b-btn')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    _press(c, '`', 'Backquote', 192)
    c.wait_for(f'!widgetsUI.getRuntime({wb["id"]}) && !!widgetsUI.getRuntime({wa["id"]})', timeout=4)
    c.wait_for(f'!document.querySelector({json.dumps(kb)})', timeout=4)

    # Reopen B and test cross-window Backquote (`) closing A (leaving B open).
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && !!document.querySelector({json.dumps(kb + " iframe")}) && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
    sid_b = _attach_widget_frame(c, 'r3B')
    self.assertIsNotNone(sid_b)
    _real_move_card(kb, 40, 120)
    self._click_frame_el(c, kb, sid_b, '#b-btn')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).contains(document.activeElement)', timeout=3)
    _press(c, '`', 'Backquote', 192)
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && !!widgetsUI.getRuntime({wb["id"]})', timeout=4)
    c.wait_for(f'!document.querySelector({json.dumps(ka)})', timeout=4)

    # --- (a2) Normal order A then B (with stale A.card activeElement) + Task #402 same-widget caret/drag preservation ---
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && !!document.querySelector({json.dumps(ka + " iframe")}) && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _real_move_card(ka, 760, 120)
    _real_move_card(kb, 40, 120)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'document.activeElement === document.querySelector({json.dumps(ka)})', timeout=3)
    self._click_frame_el(c, kb, sid_b, '#b-in')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    _eval_frame(c, sid_b, '(() => { const inp = document.getElementById("b-in"); inp.value = "beta"; inp.setSelectionRange(4, 4); })()', user_gesture=True)
    for ch, code, vk in (('o', 'KeyO', 79), ('k', 'KeyK', 75)):
      _press(c, ch, code, vk, text=ch)
    time.sleep(0.1)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'betaok')
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).contains(document.activeElement)', timeout=3)
    _press(c, '3', 'Digit3', 51, text='3')
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.visible && document.querySelector({json.dumps(kc)}).getAnimations().length === 0', timeout=8)
    self.assertEqual(_eval_frame(c, sid_b, 'document.getElementById("b-in").value'), 'betaok')
    c.eval(f'widgetsUI.closeRuntime({wc["id"]}); true')
    c.wait_for(f'!document.querySelector({json.dumps(kc)})', timeout=4)
    _click_el(c, f'{ka} .lw-title')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=3)
    _press(c, '`', 'Backquote', 192)
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && !!widgetsUI.getRuntime({wb["id"]})', timeout=4)
    c.wait_for(f'!document.querySelector({json.dumps(ka)})', timeout=4)

    # Same-widget Task #402 preservation on B (prevFocused === B): caret stays at index 2 across 0px title click & drag.
    _eval_frame(c, sid_b, '(() => { const inp = document.getElementById("b-in"); inp.focus(); inp.setSelectionRange(2, 2); })()', user_gesture=True)
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    _click_el(c, f'{kb} .lw-title')
    time.sleep(0.1)
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})'))
    self.assertEqual(_eval_frame(c, sid_b, '[document.getElementById("b-in").selectionStart, document.getElementById("b-in").selectionEnd]'), [2, 2])
    tb = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb + " .lw-title")}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
    self._drag_pt(c, tb[0], tb[1], 40, 20)
    time.sleep(0.15)
    self.assertTrue(c.eval(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})'))
    self.assertEqual(_eval_frame(c, sid_b, '[document.getElementById("b-in").selectionStart, document.getElementById("b-in").selectionEnd]'), [2, 2])

    # --- (b) P2 #2: Zoomed-board title press/drag, resize grip, and expanded header cause zero pan jump ---
    c.eval(f'openConv({self.conv}); true')
    c.wait_for('!!window.LyraViewportZoom && !!document.getElementById("messages")', timeout=8)
    bp1 = _real_move_card(kb, 300, 30)
    self.assertTrue(abs(bp1['left'] - 300) <= 12 and abs(bp1['top'] - 30) <= 12, bp1)
    zh = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb + " .lw-head")}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': zh[0], 'y': zh[1], 'modifiers': 1})
    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.wait_for('document.documentElement.classList.contains("lw-zoom-armed")', timeout=3)
    for _ in range(2):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': zh[0], 'y': zh[1], 'deltaX': 0, 'deltaY': -110, 'modifiers': 1})
    c.wait_for('viewportScale() > 1.35', timeout=6)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 0})
    time.sleep(0.1)

    c.eval('document.getElementById("messages").focus({ preventScroll: true }); true')
    c.wait_for('widgetsUI.getFocusedKey() === null', timeout=3)
    st0 = c.eval('LyraViewportZoom.getActiveState()')
    r0 = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()')
    hp = c.eval(f'(() => {{ const h = document.querySelector({json.dumps(kb + " .lw-head")}); const t = document.querySelector({json.dumps(kb + " .lw-title")}); const r = t.getBoundingClientRect(); const x = Math.min(Math.max(r.left + r.width / 2, 120), 1200); const y = Math.min(Math.max(r.top + r.height / 2, 20), 860); const hit = document.elementFromPoint(x, y); return {{ x, y, ok: !!(hit && h.contains(hit) && !hit.closest("button")) }}; }})()')
    self.assertTrue(hp['ok'], (hp, r0))
    self._drag_pt(c, hp['x'], hp['y'], -60, -35)
    time.sleep(0.15)
    st1 = c.eval('LyraViewportZoom.getActiveState()')
    r1 = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()')
    self.assertAlmostEqual(st1['tx'], st0['tx'], delta=1, msg=(st0, st1))
    self.assertAlmostEqual(st1['ty'], st0['ty'], delta=1, msg=(st0, st1))
    self.assertAlmostEqual(r1[0] - r0[0], -60, delta=4, msg=(r0, r1))
    self.assertAlmostEqual(r1[1] - r0[1], -35, delta=4, msg=(r0, r1))

    c.eval('document.getElementById("messages").focus({ preventScroll: true }); true')
    c.wait_for('widgetsUI.getFocusedKey() === null', timeout=3)
    st1 = c.eval('LyraViewportZoom.getActiveState()')
    g = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb + " .lw-grip")}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()')
    self.assertTrue(0 < g[0] < 1440 and 0 < g[1] < 900, (g, r1))
    self._drag_pt(c, g[0], g[1], 48, 36)
    time.sleep(0.15)
    st2 = c.eval('LyraViewportZoom.getActiveState()')
    r2 = c.eval(f'(() => {{ const r = document.querySelector({json.dumps(kb)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()')
    self.assertAlmostEqual(st2['tx'], st1['tx'], delta=1, msg=(st1, st2))
    self.assertAlmostEqual(st2['ty'], st1['ty'], delta=1, msg=(st1, st2))
    self.assertAlmostEqual(r2[2] - r1[2], 48, delta=4, msg=(r1, r2))
    self.assertAlmostEqual(r2[3] - r1[3], 36, delta=4, msg=(r1, r2))

    # Reset zoom, open & maximize A, zoom over A's header at y=20 so header remains in view, then click A's header from focused B -> zero pan jump.
    _press(c, '0', 'Digit0', 48, modifiers=1)
    c.wait_for('viewportScale() === 1', timeout=4)
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    full_sel = json.dumps(ka + ' .lw-tool[aria-label="Open full view"]')
    c.eval(f'document.querySelector({full_sel}).click(); true')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded', timeout=4)
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': 120, 'y': 20, 'modifiers': 1})
    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 1})
    c.wait_for('document.documentElement.classList.contains("lw-zoom-armed")', timeout=3)
    for _ in range(2):
      c.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': 120, 'y': 20, 'deltaX': 0, 'deltaY': -110, 'modifiers': 1})
    c.wait_for('viewportScale() > 1.35', timeout=6)
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Alt', 'code': 'AltLeft', 'windowsVirtualKeyCode': 18, 'modifiers': 0})
    time.sleep(0.1)
    c.eval(f'widgetsUI.focusRuntime({wb["id"]}); true')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    ste0 = c.eval('LyraViewportZoom.getActiveState()')
    ep = c.eval(f'(() => {{ const h = document.querySelector({json.dumps(ka + " .lw-head")}); const r = h.getBoundingClientRect(); const y = Math.min(Math.max(r.top + r.height / 2, 12), 880); for (const frac of [0.15, 0.5, 0.8, 0.08, 0.92]) {{ const x = Math.min(Math.max(r.left + r.width * frac, 12), 1400); const hit = document.elementFromPoint(x, y); if (hit && h.contains(hit) && !hit.closest("button")) return {{ x, y, ok: true }}; }} return {{ ok: false, r: [r.left, r.top, r.width, r.height] }}; }})()')
    self.assertTrue(ep['ok'], ep)
    _click_pt(c, ep['x'], ep['y'])
    time.sleep(0.15)
    ste1 = c.eval('LyraViewportZoom.getActiveState()')
    self.assertAlmostEqual(ste1['tx'], ste0['tx'], delta=1, msg=(ste0, ste1))
    self.assertAlmostEqual(ste1['ty'], ste0['ty'], delta=1, msg=(ste0, ste1))

    # Reset zoom to 100%.
    _press(c, '0', 'Digit0', 48, modifiers=1)
    c.wait_for('viewportScale() === 1', timeout=4)

    # --- (c) P3 #2: Tab from document.body while float B sits atop maximized A routes into B ---
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'widgetsUI.isRuntimeTopmost({wb["id"]})', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, 'Tab', 'Tab', 9)
    c.wait_for(f'document.querySelector({json.dumps(kb)}).contains(document.activeElement)', timeout=3)

    # --- (d) Chris #5010 P2 & P3 + lruVisibleStaged() fallback when 3 Full View apps are open ---
    _click_el(c, f'{kb} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.expanded', timeout=4)

    # Chris #5010 P2: With A & B both expanded (B topmost), Enter/Space on B's actions button work and Escape->Enter re-enters B.
    b_act_sel = f'{kb} .lw-tool.is-head-left, {kb} .lw-tool[aria-label="Widget actions"]'
    c.eval(f'document.querySelector({json.dumps(b_act_sel)}).focus({{ preventScroll: true }}); true')
    _press(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=3)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".lw-menu:popover-open")', timeout=3)
    c.eval(f'document.querySelector({json.dumps(b_act_sel)}).focus({{ preventScroll: true }}); true')
    _press(c, ' ', 'Space', 32, text=' ')
    c.wait_for('!!document.querySelector(".lw-menu:popover-open")', timeout=3)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for('!document.querySelector(".lw-menu:popover-open")', timeout=3)
    self._click_frame_el(c, kb, sid_b, '#b-btn')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=3)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for(f'document.activeElement === document.querySelector({json.dumps(kb + " .lw-frame-box")}) && !!widgetsUI.getRuntime({wb["id"]})?.expanded', timeout=3)
    _press(c, 'Enter', 'Enter', 13, text='\r')
    c.wait_for(f'document.activeElement === document.querySelector({json.dumps(kb + " iframe")})', timeout=3)

    # Chris #5010 P3: Tab from a toast button while Full View is open enters B (never opens unread menu or blocks 1-9).
    c.eval("""(() => {
      const t = document.createElement('div');
      t.className = 'toasts lw-toasts';
      t.setAttribute('popover', 'manual');
      t.style.cssText = 'position:fixed;inset:auto;left:24px;top:64px;margin:0;padding:4px;';
      const btn = document.createElement('button');
      btn.id = 'r4-toast-btn';
      btn.type = 'button';
      btn.textContent = 'Dismiss';
      t.append(btn);
      document.body.append(t);
      t.showPopover();
      btn.focus({ preventScroll: true });
      return true;
    })()""")
    _press(c, 'Tab', 'Tab', 9)
    c.wait_for(f'document.querySelector({json.dumps(kb)}).contains(document.activeElement)', timeout=3)
    self.assertFalse(c.eval('!!document.querySelector("#unread-pop:popover-open, .unread-pop:popover-open, #unread-btn[aria-expanded=\\"true\\"]")'))
    c.eval('(() => { const b = document.getElementById("r4-toast-btn"); const t = b && b.closest(".lw-toasts"); if (t) { try { t.hidePopover(); } catch (_e) {} t.remove(); } return true; })()')

    _press(c, '3', 'Digit3', 51)
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.visible && widgetsUI.isRuntimeTopmost({wc["id"]}) && !!document.querySelector({json.dumps(kc + " iframe")}) && document.querySelector({json.dumps(kc)}).getAnimations().length === 0', timeout=8)
    _settle_rect(kc)
    _click_el(c, f'{kc} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wc["id"]})?.expanded', timeout=4)
    # All three (A, B, C) are expanded with A as LRU; opening D (4) must minimize A and keep 3 visible.
    _press(c, '4', 'Digit4', 52)
    c.wait_for(f'!!widgetsUI.getRuntime({wd["id"]})?.visible && widgetsUI.isRuntimeTopmost({wd["id"]})', timeout=8)
    evict_state = c.eval(f"""({{
      aMin: !!widgetsUI.getRuntime({wa["id"]}).minimized,
      bVis: !!widgetsUI.getRuntime({wb["id"]}).visible,
      cVis: !!widgetsUI.getRuntime({wc["id"]}).visible,
      dVis: !!widgetsUI.getRuntime({wd["id"]}).visible,
    }})""")
    self.assertEqual(evict_state, {'aMin': True, 'bVis': True, 'cVis': True, 'dVis': True}, evict_state)
    self._assert_clean(c)

  def test_07_backquote_reopen_toggle_modes_and_guards(self):
    wa = self._send_widget('Reopen Alpha', mid_tag='reopenA')
    wb = self._send_widget('Reopen Beta', mid_tag='reopenB')
    wc = self._send_widget('Reopen Inline Static', mode='static', mid_tag='reopenC')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': wa['id'], 'label': 'Reopen Alpha'},
      {'op': 'pin', 'widget_message_id': wb['id'], 'label': 'Reopen Beta'},
    ])
    c = self._open_page()
    ka, kb, kc = self._card(wa['id']), self._card(wb['id']), self._card(wc['id'])
    c.eval(f'localStorage.setItem("lyra.atrium.hotkeys.v1", JSON.stringify({{"1":{{"kind":"item","mid":{wa["id"]}}},"2":{{"kind":"item","mid":{wb["id"]}}}}})); true')

    # 1) Floating Atrium/staged widget A: full toggle loop across conversation switch + macOS Chinese '·'.
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI?.getRuntime({wa["id"]})?.visible && !widgetsUI.getRuntime({wa["id"]}).expanded && widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)

    # Switch to another conversation so A is not inline in #messages, then reopen via Backquote.
    c.eval(f'openConv({self.other_conv}); true')
    c.wait_for(f'S.conv?.id === {self.other_conv} && !document.querySelector({json.dumps(ka)})', timeout=8)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && !widgetsUI.getRuntime({wa["id"]}).expanded && widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)

    # Backquote closes again, then macOS Chinese physical Backquote ('·') reopens floating A & closes it again.
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '\u00b7', 'Backquote', 192, text='\u00b7')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && !widgetsUI.getRuntime({wa["id"]}).expanded && widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)

    # 2) Expanded Full View staged widget A: close -> reopen directly in Full View -> close again.
    _click_el(c, f'{ka} .lw-tool[aria-label="Open full view"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded && widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.expanded && widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)

    # 3) Already reopened & minimized (restores & focuses), and already visible & unfocused (focuses without closing).
    _press(c, '1', 'Digit1', 49)
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=8)
    _click_el(c, f'{ka} .lw-tool[aria-label="Minimize widget"]')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.minimized && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && !widgetsUI.getRuntime({wa["id"]}).minimized && widgetsUI.getFocusedKey() === "local:{wa["id"]}" && document.querySelector({json.dumps(ka)}).getAnimations().length === 0', timeout=6)
    _click_el(c, f'.conv-row[data-conv-id="{self.other_conv}"] .conv-main, #conv-list .conv-main')
    c.wait_for('widgetsUI.getFocusedKey() === null', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=4)

    # 4) Two widgets A & B: manual X click does NOT overwrite lastClosedWidget; Backquote sequence remembers last closed (B).
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
    c.eval(f'widgetsUI.focusRuntime({wa["id"]}, {{ focus: true }}); true')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=3)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=4)
    # Close B manually via X button -> must NOT overwrite lastClosedWidget (A).
    _click_el(c, f'{kb} .lw-tool.is-tl-red')
    c.wait_for(f'!widgetsUI.getRuntime({wb["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wa["id"]})?.visible && !widgetsUI.getRuntime({wb["id"]}) && widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=8)

    # Open B alongside A -> Backquote closes A -> focus moves to B -> Backquote closes B -> Backquote reopens B (not A).
    _press(c, '2', 'Digit2', 50)
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && document.querySelector({json.dumps(kb)}).getAnimations().length === 0', timeout=8)
    c.eval(f'widgetsUI.focusRuntime({wa["id"]}, {{ focus: true }}); true')
    c.wait_for(f'widgetsUI.getFocusedKey() === "local:{wa["id"]}"', timeout=3)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wb["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && !widgetsUI.getRuntime({wa["id"]}) && widgetsUI.getFocusedKey() === "local:{wb["id"]}"', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({wb["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)

    # 5) Non-staged inline chat widget C closed from Full View (reopens in Full View; Escape does NOT overwrite B).
    c.eval(f'openConv({self.conv}); true')
    c.wait_for(f'S.conv?.id === {self.conv} && !!document.querySelector({json.dumps(kc)})', timeout=8)
    c.eval(f'document.querySelector({json.dumps(kc)}).scrollIntoView({{ block: "center" }}); true')
    c.wait_for(f'document.querySelector({json.dumps(kc)})?.dataset.state === "ready"', timeout=8)
    kc_exp = f'{kc} .lw-tool[aria-label="Open full view"]'
    c.wait_for(f"""(async () => {{
      const el = document.querySelector({json.dumps(kc_exp)});
      if (!el) return false;
      el.scrollIntoView({{ block: 'center', behavior: 'instant' }});
      const r0 = el.getBoundingClientRect();
      await new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(res)));
      const r1 = el.getBoundingClientRect();
      if (Math.abs(r1.top - r0.top) > 1 || Math.abs(r1.left - r0.left) > 1) return false;
      const hit = document.elementFromPoint(r1.left + r1.width / 2, r1.top + r1.height / 2);
      return !!(hit && el.contains(hit));
    }})()""", timeout=8)
    _click_el(c, kc_exp)
    c.wait_for(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")', timeout=4)
    self.assertEqual(c.eval(f'({{ exp: document.querySelector({json.dumps(kc)}).classList.contains("is-expanded"), rt: !!widgetsUI.getRuntime({wc["id"]}), foc: widgetsUI.getFocusedKey() }})'),
                     {'exp': True, 'rt': False, 'foc': f'local:{wc["id"]}'})
    # Escape exits Full View (first Escape leaves iframe to card box, second exits Full View; non-Backquote -> lastClosedWidget remains B!).
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for(f'document.activeElement !== document.querySelector({json.dumps(kc + " iframe")})', timeout=3)
    _press(c, 'Escape', 'Escape', 27)
    c.wait_for(f'!document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!!widgetsUI.getRuntime({wb["id"]})?.visible && !document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")', timeout=8)
    _click_el(c, f'{kb} .lw-tool.is-tl-red')
    c.wait_for(f'!widgetsUI.getRuntime({wb["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)

    # Now expand inline C and close via Backquote -> Backquote toggles C back into Full View & closes again!
    c.eval(f'document.querySelector({json.dumps(kc_exp)}).scrollIntoView({{ block: "center", behavior: "instant" }}); true')
    _click_el(c, kc_exp)
    c.wait_for(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === "local:{wc["id"]}"', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && !widgetsUI.getRuntime({wc["id"]}) && widgetsUI.getFocusedKey() === "local:{wc["id"]}"', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)

    # 6) Safety guards block Backquote reopen (compose-body, input, Shadow DOM input, modifiers, repeat, IME, #help-dialog, popover).
    c.eval('(() => { const cb = document.getElementById("compose-body"); cb.focus(); cb.value = ""; return true; })()')
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertEqual(c.eval('document.getElementById("compose-body").value'), '`')
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")'))
    c.eval('document.getElementById("compose-body").value = ""; document.getElementById("compose-body").blur(); true')

    # Host open Shadow DOM <input> must block Backquote reopen.
    c.eval("""(() => {
      const host = document.createElement('div');
      host.id = 't477-shadow-host';
      const sr = host.attachShadow({ mode: 'open' });
      const inp = document.createElement('input');
      inp.id = 't477-shadow-in';
      sr.append(inp);
      document.body.append(host);
      inp.focus();
      return true;
    })()""")
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertEqual(c.eval('document.getElementById("t477-shadow-host").shadowRoot.getElementById("t477-shadow-in").value'), '`')
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")'))
    c.eval('document.getElementById("t477-shadow-host").remove(); document.body.focus(); true')

    # Modifiers, repeat, and IME must block Backquote reopen.
    for key, code, vk, mods, txt in (
      ('~', 'Backquote', 192, 8, '~'),
      ('`', 'Backquote', 192, 4, ''),
      ('`', 'Backquote', 192, 2, ''),
      ('`', 'Backquote', 192, 1, ''),
    ):
      _press(c, key, code, vk, modifiers=mods, text=txt)
    c.eval("""(() => {
      const ae = document.activeElement || document.body;
      ae.dispatchEvent(new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, repeat: true, bubbles: true, cancelable: true }));
      ae.dispatchEvent(new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, isComposing: true, bubbles: true, cancelable: true }));
      ae.dispatchEvent(new KeyboardEvent('keydown', { key: '\u00b7', code: 'Backquote', keyCode: 229, isComposing: false, bubbles: true, cancelable: true }));
      return true;
    })()""")
    time.sleep(0.15)
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")'))

    # Open #help-dialog blocks reopen.
    c.eval('document.getElementById("help-dialog").showModal(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")'))
    c.eval('document.getElementById("help-dialog").close(); true')

    # Open popover menu blocks reopen.
    c.eval("""(() => {
      const pop = document.createElement('div');
      pop.id = 't477-pop';
      pop.setAttribute('popover', 'manual');
      pop.textContent = 'Menu';
      document.body.append(pop);
      pop.showPopover();
      return true;
    })()""")
    _press(c, '`', 'Backquote', 192, text='`')
    time.sleep(0.15)
    self.assertFalse(c.eval(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")'))
    c.eval('(() => { const p = document.getElementById("t477-pop"); p.hidePopover(); p.remove(); document.body.focus(); return true; })()')

    # With guards clear, Backquote still reopens C cleanly.
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'document.querySelector({json.dumps(kc)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === "local:{wc["id"]}"', timeout=4)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!document.querySelector({json.dumps(kc)}).classList.contains("is-expanded")', timeout=4)
    self._assert_clean(c)

  def test_08_backquote_reopen_privacy_cancel_and_revocation(self):
    # Prepare widgets: cancelable waiting widget (in owner-to-agent DM), deletable widget, endable live widget, and guest widget.
    html_tpl = lambda tag: f'<!doctype html><html><body><div data-wid="{tag}">{tag}</div></body></html>'
    dm_conv = self.home.conv['claude']
    w_cancel = self.home.owner.call('POST', f'/api/v1/conversations/{dm_conv}/widgets', {
      'html': html_tpl('t477cancel'), 'mode': 'static', 'title': 'Cancelable Widget', 'summary': 'Cancelable.', 'height_hint': 160, 'public': {},
    })['message']
    w_del = self._send_widget('Deletable Widget', mid_tag='t477del')
    w_end = self._send_widget('Endable Widget', mid_tag='t477end')
    w_guest = self._send_widget('Guest Shared Widget', mode='static', mid_tag='t477guest')
    self._api_ops([
      {'op': 'pin', 'widget_message_id': w_cancel['id'], 'label': 'Cancelable'},
      {'op': 'pin', 'widget_message_id': w_del['id'], 'label': 'Deletable'},
      {'op': 'pin', 'widget_message_id': w_end['id'], 'label': 'Endable'},
    ])
    seeded_guests = self.home.seed_guests()
    alice_http, alice_user = seeded_guests['people']['alice']
    bob_http, bob_user = seeded_guests['people']['bob']

    def _shield_prevented(page):
      return page.eval("""(() => {
        document.activeElement?.blur();
        document.body.focus();
        const ev = new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, bubbles: true, cancelable: true });
        document.body.dispatchEvent(ev);
        return ev.defaultPrevented;
      })()""")

    # --- Part 1: Cancelled widget (SSE message_state cancelled), deleted widget (404), ended live widget (d.ended) ---
    c = self._open_page()
    c.eval(f'openConv({self.other_conv}); true')
    c.wait_for(f'S.conv?.id === {self.other_conv}', timeout=8)

    # (a) Cancel via real API -> SSE message_state 'cancelled' clears lastClosedWidget & detaches shield.
    c.eval(f'ensureWidgets().then((ui) => ui.openRuntime({w_cancel["id"]}, {{ focus: true }})); true')
    c.wait_for(f'!!widgetsUI?.getRuntime({w_cancel["id"]})?.visible && widgetsUI.getFocusedKey() === "local:{w_cancel["id"]}" && document.querySelector({json.dumps(self._card(w_cancel["id"]))}).getAnimations().length === 0', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({w_cancel["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    self.home.owner.call('POST', f'/api/v1/messages/{w_cancel["id"]}/cancel', {'reason': 'cancelled by owner'})
    c.wait_for("""(() => {
      document.activeElement?.blur();
      document.body.focus();
      const ev = new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, bubbles: true, cancelable: true });
      document.body.dispatchEvent(ev);
      return !ev.defaultPrevented;
    })()""", timeout=6)
    time.sleep(0.15)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({w_cancel["id"]}) || null'))

    # (b) Deleted/missing widget -> reopen hits 404 no_widget, fails closed cleanly, detaches shield on subsequent press.
    c.eval(f'widgetsUI.openRuntime({w_del["id"]}, {{ focus: true }}); true')
    c.wait_for(f'!!widgetsUI.getRuntime({w_del["id"]})?.visible && widgetsUI.getFocusedKey() === "local:{w_del["id"]}" && document.querySelector({json.dumps(self._card(w_del["id"]))}).getAnimations().length === 0', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({w_del["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    with self.home.app.db.tx() as conn:
      conn.execute('DELETE FROM widget_states WHERE message_id=?', (w_del['id'],))
    c.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for("""(() => {
      const ev = new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, bubbles: true, cancelable: true });
      document.body.dispatchEvent(ev);
      return !ev.defaultPrevented;
    })()""", timeout=6)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({w_del["id"]}) || null'))

    # (c) Ended live widget -> SSE widget ended clears lastClosedWidget & detaches shield.
    c.eval(f'widgetsUI.openRuntime({w_end["id"]}, {{ focus: true }}); true')
    c.wait_for(f'!!widgetsUI.getRuntime({w_end["id"]})?.visible && widgetsUI.getFocusedKey() === "local:{w_end["id"]}" && document.querySelector({json.dumps(self._card(w_end["id"]))}).getAnimations().length === 0', timeout=8)
    _press(c, '`', 'Backquote', 192, text='`')
    c.wait_for(f'!widgetsUI.getRuntime({w_end["id"]}) && widgetsUI.getFocusedKey() === null', timeout=4)
    self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{w_end["id"]}/widget', {'expected_rev': w_end['widget']['rev'], 'ended': True})
    c.wait_for("""(() => {
      const ev = new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, bubbles: true, cancelable: true });
      document.body.dispatchEvent(ev);
      return !ev.defaultPrevented;
    })()""", timeout=6)
    self.assertIsNone(c.eval(f'widgetsUI.getRuntime({w_end["id"]}) || null'))
    self._assert_clean(c)

    # --- Part 2: Sign-out / account switch (Guest A -> Sign-out -> Guest B) & Guest revocation (403) ---
    cg = Chrome().open_page(1440, 900, mobile=False)
    self.addCleanup(cg.close)
    cg.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False})
    cg.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    aname, _, aval = alice_http.cookie.partition('=')
    cg.send('Network.setCookie', {'name': aname, 'value': aval, 'domain': '127.0.0.1', 'path': '/'})
    cg.navigate(self.home.base + '/guest')
    kg = self._card(w_guest['id'])
    cg.wait_for('!!S.me && S.role === "guest"', timeout=12)
    cg.eval(f'openConv({self.conv}); true')
    cg.wait_for(f'S.conv?.id === {self.conv} && !!document.querySelector({json.dumps(kg)})', timeout=10)
    cg.eval(f'document.querySelector({json.dumps(kg)}).scrollIntoView({{ block: "center" }}); true')
    cg.wait_for(f'document.querySelector({json.dumps(kg)})?.dataset.state === "ready"', timeout=8)

    # Alice opens Guest Shared Widget in Full View, closes via Backquote, reopens via Backquote, closes again.
    _click_el(cg, f'{kg} .lw-tool[aria-label="Open full view"]')
    cg.wait_for(f'document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === "local:{w_guest["id"]}"', timeout=4)
    _press(cg, '`', 'Backquote', 192, text='`')
    cg.wait_for(f'!document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)
    _press(cg, '`', 'Backquote', 192, text='`')
    cg.wait_for(f'document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === "local:{w_guest["id"]}"', timeout=4)
    _press(cg, '`', 'Backquote', 192, text='`')
    cg.wait_for(f'!document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)

    # Sign out Alice (same tab, no reload): showLogin -> dropScope('local') clears lastClosedWidget & detaches shield.
    cg.eval('showLogin(false); true')
    cg.wait_for('S.me === null', timeout=4)
    self.assertFalse(_shield_prevented(cg), 'sign-out must clear lastClosedWidget and detach widgetKeyShield')

    # Switch to Bob in the same tab: Backquote must NOT reopen Alice's closed widget.
    bname, _, bval = bob_http.cookie.partition('=')
    cg.send('Network.setCookie', {'name': bname, 'value': bval, 'domain': '127.0.0.1', 'path': '/'})
    cg.eval('boot(); true')
    cg.wait_for(f'S.me?.principal_id === {bob_user["principal_id"]}', timeout=10)
    self.assertFalse(_shield_prevented(cg), 'account switch to Guest B must have zero cross-user Backquote reopen')

    # Bob opens widget, closes via Backquote, switches away, then Owner revokes Bob's access -> 403 fails closed cleanly.
    cg.eval(f'openConv({self.conv}); true')
    cg.wait_for(f'S.conv?.id === {self.conv} && !!document.querySelector({json.dumps(kg)})', timeout=10)
    cg.eval(f'document.querySelector({json.dumps(kg)}).scrollIntoView({{ block: "center" }}); true')
    cg.wait_for(f'document.querySelector({json.dumps(kg)})?.dataset.state === "ready"', timeout=8)
    kg_exp = f'{kg} .lw-tool[aria-label="Open full view"]'
    cg.eval(f'document.querySelector({json.dumps(kg_exp)}).scrollIntoView({{ block: "center" }}); true')
    _click_el(cg, kg_exp)
    cg.wait_for(f'document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === "local:{w_guest["id"]}"', timeout=4)
    _press(cg, '`', 'Backquote', 192, text='`')
    cg.wait_for(f'!document.querySelector({json.dumps(kg)}).classList.contains("is-expanded") && widgetsUI.getFocusedKey() === null', timeout=4)

    # Switch Bob to his other granted conversation (shared task), then Owner revokes Bob's grant to project_id!
    other_task_conv = seeded_guests['task']['conversation_id']
    cg.eval(f'openConv({other_task_conv}); true')
    cg.wait_for(f'S.conv?.id === {other_task_conv} && !document.querySelector({json.dumps(kg)})', timeout=8)
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{bob_user["principal_id"]}', {
      'project_ids': [], 'task_ids': [seeded_guests['task']['id']],
    })
    cg.eval('document.activeElement?.blur(); document.body.focus(); true')
    _press(cg, '`', 'Backquote', 192, text='`')
    cg.wait_for("""(() => {
      const ev = new KeyboardEvent('keydown', { key: '`', code: 'Backquote', keyCode: 192, bubbles: true, cancelable: true });
      document.body.dispatchEvent(ev);
      return !ev.defaultPrevented;
    })()""", timeout=6)
    self.assertIsNone(cg.eval(f'widgetsUI.getRuntime({w_guest["id"]}) || null'))

    # Also verify onAuthPurge directly clears lastClosedWidget and detaches shield.
    cg.eval(f'widgetsUI.openRuntime({w_guest["id"]}); true')  # no-op 403
    cg.eval(f'widgetsUI.onAuthPurge({bob_user["principal_id"]}); true')
    self.assertFalse(_shield_prevented(cg))
    self._assert_clean(cg)


if __name__ == '__main__':
  unittest.main()
