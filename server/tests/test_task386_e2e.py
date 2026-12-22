"""Unit + isolated headless Chromium E2E tests for Task #386:
1. Generalized html[data-kb="1"] modal dialog & drawer avoidance across all open modal
   <dialog>s (excluding full-bleed viewers .lyra-imgpop-dialog and .ext-lightbox), with
   flex-column scrollability and >=16px mobile inputs (incl. .lw-rename-input).
2. Widget iframe.lw-frame focus handling in syncKeyboard() without pinch-zoom false positives,
   plus expanded widget resizing under data-kb="1".
3. Bounded pre-handshake LyraWidget.media queue (media.get / media.list only; cap 16,
   5s timeout, flush on lw:init, reject not_ready on overflow/timeout/pagehide, mutating
   and gesture-gated calls fail fast with not_ready).
"""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import unittest
import zlib

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
STATIC = SERVER / 'lyra_server' / 'static'
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from cdp import Chrome  # noqa: E402


def make_png(w, h, rgb=(52, 122, 214)):
  """Build a valid minimal RGB PNG in pure stdlib."""
  def _chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
  ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
  row = b'\x00' + bytes(rgb) * w
  idat = zlib.compress(row * h, level=6)
  return b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', idat) + _chunk(b'IEND', b'')


SAMPLE_PNG = make_png(120, 80, (48, 128, 200))


class Task386PreHandshakeUnitTests(unittest.TestCase):
  """Fast non-browser Node VM tests for the bounded pre-handshake LyraWidget.media queue."""

  def test_pre_handshake_media_queue_in_node(self):
    node_code = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const src = fs.readFileSync(process.argv[1], 'utf8');

function extractBridge() {
  const ctx = { window: {}, document: {}, navigator: {}, Math, JSON, Date, Object, Array, Map, Set, Uint8Array, Uint32Array, TextEncoder };
  ctx.window = ctx;
  vm.runInNewContext(src, ctx);
  assert.strictEqual(typeof ctx.LyraWidgets._bridge, 'function');
  return ctx.LyraWidgets._bridge.toString();
}
const bridgeSrc = extractBridge();

function bootBridgeDeferred(feat, withTimers) {
  const createdUrls = [];
  const revokedUrls = [];
  const hostSent = [];
  const timers = new Map();
  let timerSeq = 0;
  let now = 0;
  let clearedCount = 0;
  let urlSeq = 0;
  let userActive = true;
  const winListeners = new Map();
  const docListeners = new Map();
  const portListeners = [];

  function addL(map, t, fn) { if (!map.has(t)) map.set(t, []); map.get(t).push(fn); }
  function remL(map, t, fn) { const a = map.get(t); if (a) { const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); } }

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
  class FakeEvent { constructor(type) { this._type = type; this._prevented = false; } }
  Object.defineProperty(FakeEvent.prototype, 'type', { get() { return this._type; } });
  Object.defineProperty(FakeEvent.prototype, 'target', { get() { return this._target || null; } });
  Object.defineProperty(FakeEvent.prototype, 'defaultPrevented', { get() { return this._prevented; } });
  FakeEvent.prototype.preventDefault = function () { this._prevented = true; };
  FakeEvent.prototype.stopImmediatePropagation = function () {};
  class FakeMessageEvent extends FakeEvent {
    constructor(data, source, ports) { super('message'); this._data = data; this._source = source; this._ports = ports || []; }
  }
  Object.defineProperty(FakeMessageEvent.prototype, 'data', { get() { return this._data; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'source', { get() { return this._source; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'ports', { get() { return this._ports; } });
  class FakeKeyEvent extends FakeEvent {}
  for (const k of ['key', 'code', 'altKey', 'metaKey', 'ctrlKey', 'shiftKey', 'isComposing', 'repeat']) {
    Object.defineProperty(FakeKeyEvent.prototype, k, { get() { return false; } });
  }
  class FakeMouseEvent extends FakeEvent {}
  for (const k of ['button', 'buttons', 'screenX', 'screenY', 'clientX', 'clientY']) {
    Object.defineProperty(FakeMouseEvent.prototype, k, { get() { return 0; } });
  }
  class FakeNode {}
  Object.defineProperty(FakeNode.prototype, 'nodeType', { get() { return 1; } });
  Object.defineProperty(FakeNode.prototype, 'parentElement', { get() { return null; } });
  class FakeElement extends FakeNode {}
  FakeElement.prototype.setPointerCapture = function () {};
  FakeElement.prototype.releasePointerCapture = function () {};
  class FakeHTMLElement extends FakeElement {}
  FakeHTMLElement.prototype.focus = function () {};
  class FakeDOMTokenList {}
  FakeDOMTokenList.prototype.add = function () {};
  FakeDOMTokenList.prototype.remove = function () {};
  class FakeDocument extends FakeEventTarget {
    constructor() {
      super();
      this.readyState = 'complete';
      this.currentScript = null;
      this.documentElement = {
        dataset: {},
        style: { setProperty() {}, colorScheme: '' },
        classList: new FakeDOMTokenList(),
        getBoundingClientRect() { return { height: 100 }; },
      };
      this.body = { focus() {} };
    }
    querySelector() { return null; }
  }
  Object.defineProperty(FakeDocument.prototype, 'hidden', { get() { return false; } });
  Object.defineProperty(FakeDocument.prototype, 'activeElement', { get() { return null; } });
  class FakePort extends FakeEventTarget {}
  FakePort.prototype.start = function () {};
  FakePort.prototype.postMessage = function (msg) { hostSent.push(msg); };
  const port = new FakePort();
  const ua = {};
  Object.defineProperty(ua, 'isActive', { get() { return userActive; } });
  class FakeBlob {
    constructor(parts, opts) { this.parts = parts; this.type = opts && opts.type; }
  }
  const FakeURL = {
    createObjectURL(blob) {
      const u = 'blob:null/' + (++urlSeq);
      createdUrls.push({ url: u, blob });
      return u;
    },
    revokeObjectURL(u) { revokedUrls.push(u); },
  };
  const parentWin = { postMessage() {} };
  const doc = new FakeDocument();
  const sandbox = {
    EventTarget: FakeEventTarget, Event: FakeEvent, MessageEvent: FakeMessageEvent,
    KeyboardEvent: FakeKeyEvent, MouseEvent: FakeMouseEvent, PointerEvent: FakeMouseEvent,
    Node: FakeNode, Element: FakeElement, HTMLElement: FakeHTMLElement,
    DOMTokenList: FakeDOMTokenList, Document: FakeDocument, MessagePort: FakePort,
    ResizeObserver: class { observe() {} },
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {},
    Blob: FakeBlob, URL: FakeURL, ArrayBuffer,
    document: doc,
    navigator: { userActivation: ua, platform: 'MacIntel', userAgent: 'Chrome' },
    parent: parentWin,
  };
  if (withTimers) {
    sandbox.setTimeout = (fn, ms) => {
      const id = ++timerSeq;
      timers.set(id, { fn, at: now + (Number(ms) || 0) });
      return id;
    };
    sandbox.clearTimeout = (id) => {
      if (timers.delete(id)) clearedCount += 1;
    };
  }
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext('(' + bridgeSrc + ')("nonce386", ' + JSON.stringify(feat) + ');', sandbox);

  const sendInit = () => {
    const initEv = new FakeMessageEvent({
      type: 'lw:init', nonce: 'nonce386',
      theme: { scheme: 'light', tokens: {} },
      viewport: { mode: 'inline', pointer: 'coarse', capped: false },
      state: { rev: 1, mode: 'live', public: {}, private: null, recent_chat: [] },
      viewer: { id: 1, name: 'Owner', kind: 'owner', isController: true },
    }, parentWin, [port]);
    (winListeners.get('message') || []).slice().forEach((fn) => fn(initEv));
  };
  const deliver = (msg) => {
    const ev = new FakeMessageEvent(msg, null, []);
    portListeners.slice().forEach((fn) => fn(ev));
  };
  const advance = (ms) => {
    now += ms;
    const due = [...timers.entries()].filter(([, v]) => v.at <= now).sort((a, b) => a[1].at - b[1].at);
    for (const [id, v] of due) {
      if (timers.delete(id)) v.fn();
    }
  };
  const firePageHide = () => (winListeners.get('pagehide') || []).slice().forEach((fn) => fn(new FakeEvent('pagehide')));
  return {
    api: sandbox.LyraWidget,
    hostSent, createdUrls, revokedUrls, timers,
    getClearedCount: () => clearedCount,
    sendInit, deliver, advance, firePageHide,
  };
}

async function expectNotReady(p, label) {
  let caught = null;
  try { await p; } catch (e) { caught = e; }
  assert.ok(caught && caught.code === 'not_ready', label + ': expected not_ready, got ' + JSON.stringify(caught));
}

(async () => {
  const feat = { avatars: true, chat: true, float: true, audio: true, media: true };

  // 1. Flush + dedupe on lw:init, mutating & gesture-gated calls fail fast
  const f1 = bootBridgeDeferred(feat, true);
  const pList = f1.api.media.list();
  const pGetA = f1.api.media.get(1, { size: 'view' });
  const pGetB = f1.api.media.get(1, { size: 'view' });
  assert.strictEqual(pGetA, pGetB, 'duplicate pre-handshake media.get must dedupe');
  assert.strictEqual(f1.hostSent.length, 0, 'nothing sent before lw:init');
  await expectNotReady(f1.api.act('save', {}), 'act');
  await expectNotReady(f1.api.chat.send('hi'), 'chat.send');
  await expectNotReady(f1.api.chat.list({}), 'chat.list');
  await expectNotReady(f1.api.media.open(1), 'media.open');
  await expectNotReady(f1.api.audio.present(1), 'audio.present');
  await expectNotReady(f1.api.audio.play(1), 'audio.play');
  assert.strictEqual(f1.timers.size, 2, 'only list + deduped get queued timers');
  f1.sendInit();
  assert.strictEqual(f1.timers.size, 0, 'lw:init clears all queued timers');
  assert.strictEqual(f1.getClearedCount(), 2, 'both queued timers cleared');
  const sentList = f1.hostSent.find((m) => m.type === 'lw:media-list');
  const sentGet = f1.hostSent.find((m) => m.type === 'lw:media-get');
  assert.ok(sentList && sentGet, 'flushed both list and get on lw:init');
  assert.strictEqual(f1.hostSent.filter((m) => m.type === 'lw:media-get').length, 1, 'only 1 media-get sent after dedupe');
  f1.deliver({ type: 'lw:call-result', id: sentList.id, ok: true, result: [{ id: 1 }] });
  const raw = new Uint8Array([137, 80, 78, 71]).buffer;
  f1.deliver({ type: 'lw:call-result', id: sentGet.id, ok: true, result: { buf: raw, mime: 'image/png' } });
  const listRes = await pList;
  const [urlA, urlB] = await Promise.all([pGetA, pGetB]);
  assert.deepStrictEqual(listRes, [{ id: 1 }]);
  assert.ok(urlA && urlA.startsWith('blob:') && urlA === urlB, 'both callers receive same blob URL');

  // 2. Cap overflow at 16
  const f2 = bootBridgeDeferred(feat, true);
  const queued = [f2.api.media.list()];
  for (let i = 1; i <= 15; i++) queued.push(f2.api.media.get(i, { size: 'thumb' }));
  await expectNotReady(f2.api.media.get(16, { size: 'thumb' }), '17th media.get cap overflow');
  assert.strictEqual(f2.timers.size, 16, 'cap stays at 16');
  f2.sendInit();
  const flushedGets = f2.hostSent.filter((m) => m.type === 'lw:media-get');
  const flushedLists = f2.hostSent.filter((m) => m.type === 'lw:media-list');
  assert.strictEqual(flushedLists.length, 1);
  assert.strictEqual(flushedGets.length, 15);
  f2.deliver({ type: 'lw:call-result', id: flushedLists[0].id, ok: true, result: [] });
  for (const g of flushedGets) {
    f2.deliver({ type: 'lw:call-result', id: g.id, ok: true, result: { buf: new Uint8Array([1, 2, 3, 4]).buffer, mime: 'image/png' } });
  }
  await Promise.all(queued);

  // 3. 5s timeout clears queue and mediaInflight
  const f3 = bootBridgeDeferred(feat, true);
  const pSlowGet = f3.api.media.get(99, { size: 'view' });
  const pSlowList = f3.api.media.list();
  f3.advance(4999);
  assert.strictEqual(f3.timers.size, 2, 'still pending at 4999ms');
  f3.advance(1);
  await expectNotReady(pSlowGet, 'timeout media.get');
  await expectNotReady(pSlowList, 'timeout media.list');
  assert.strictEqual(f3.timers.size, 0);
  f3.sendInit();
  assert.strictEqual(f3.hostSent.filter((m) => m.type === 'lw:media-get' || m.type === 'lw:media-list').length, 0, 'late init sends nothing after timeout');
  const pRetry = f3.api.media.get(99, { size: 'view' });
  const retryMsg = f3.hostSent.find((m) => m.type === 'lw:media-get');
  assert.ok(retryMsg, 'mediaInflight cleared on timeout so retry dispatches');
  f3.deliver({ type: 'lw:call-result', id: retryMsg.id, ok: true, result: { buf: new Uint8Array([9, 8, 7, 6]).buffer, mime: 'image/png' } });
  assert.ok((await pRetry).startsWith('blob:'));

  // 4. pagehide before lw:init clears timers, rejects queued & subsequent calls, ignores late lw:init
  const f4 = bootBridgeDeferred(feat, true);
  const pHideGet = f4.api.media.get(7, { size: 'view' });
  const pHideList = f4.api.media.list();
  f4.firePageHide();
  assert.strictEqual(f4.timers.size, 0, 'pagehide clears timers');
  assert.strictEqual(f4.getClearedCount(), 2);
  await expectNotReady(pHideGet, 'pagehide media.get');
  await expectNotReady(pHideList, 'pagehide media.list');
  await expectNotReady(f4.api.media.get(8, { size: 'view' }), 'post-pagehide media.get');
  await expectNotReady(f4.api.media.list(), 'post-pagehide media.list');
  assert.strictEqual(f4.timers.size, 0, 'post-pagehide calls do not enqueue timers');
  f4.sendInit();
  assert.strictEqual(f4.hostSent.length, 0, 'late lw:init after pagehide is ignored');

  // 5. Missing setTimeout/clearTimeout (minimal sandbox) still queues and flushes safely
  const f5 = bootBridgeDeferred(feat, false);
  const pNoTimer = f5.api.media.list();
  f5.sendInit();
  const ntMsg = f5.hostSent.find((m) => m.type === 'lw:media-list');
  assert.ok(ntMsg);
  f5.deliver({ type: 'lw:call-result', id: ntMsg.id, ok: true, result: [] });
  assert.deepStrictEqual(await pNoTimer, []);

  console.log('TASK386_NODE_OK');
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
"""
    proc = subprocess.run(
      ['node', '-e', node_code, str(STATIC / 'widgets.js')],
      capture_output=True, text=True, timeout=20,
    )
    self.assertEqual(proc.returncode, 0, f'stdout={proc.stdout}\nstderr={proc.stderr}')
    self.assertIn('TASK386_NODE_OK', proc.stdout)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task386MobileKbAndMediaE2E(unittest.TestCase):
  """Real headless Chromium checks for mobile keyboard dialog avoidance, iframe focus, and pre-handshake media."""

  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.conv = self.home.task_conv

  def _upload_png(self, actor, raw, filename, cid=None):
    q = f'?conversation_id={cid}' if cid is not None else ''
    return actor.call('POST', f'/api/v1/attachments{q}', raw=raw, headers={
      'Content-Type': 'image/png', 'X-Filename': filename,
    })['attachment']

  def _open_mobile_page(self, width=390, height=844):
    c = Chrome().open_page(width, height, mobile=True)
    self.addCleanup(c.close)
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'pointer', 'value': 'coarse'}]})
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
    c.wait_for('!!S.board', timeout=12)
    return c

  def _open_conv(self, c, cid=None):
    target = self.conv if cid is None else cid
    c.eval(f'openConv({target}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {target} && S.msgsConvId === {target}', timeout=10)

  def _assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'host CSP violations: {res["csp"]}')

  def test_mobile_kb_modal_dialogs_and_drawers_geometry(self):
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': '<!doctype html><html><body><p>Synthetic widget</p></body></html>',
      'mode': 'live',
      'title': 'Synthetic Widget',
      'summary': 'Keyboard geometry probe',
      'height_hint': 140,
      'public': {},
    })['message']
    mid = msg['id']

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)

    # Load all lazy CSS stylesheets relevant to modal dialogs and drawers.
    c.eval("""(async () => {
      for (const href of ['/static/guest.css', '/static/hooks-admin.css', '/static/comments.css', '/static/spend.css', '/static/members.css', '/static/work-inspector.css', '/static/quick-switcher.css']) {
        if (document.querySelector(`link[href^="${href}"]`)) continue;
        await new Promise((res, rej) => {
          const l = document.createElement('link');
          l.rel = 'stylesheet';
          l.href = href;
          l.onload = res;
          l.onerror = () => rej(new Error('load failed: ' + href));
          document.head.append(l);
        });
      }
      return true;
    })()""")

    # Activate mobile keyboard state (simulating 424px keyboard + iOS 26 Safari bar leaving 420px).
    c.eval("""(() => {
      document.documentElement.dataset.kb = '1';
      document.documentElement.style.setProperty('--app-top', '0px');
      document.documentElement.style.setProperty('--app-h', '420px');
      return true;
    })()""")

    def assert_box(name, js_open, sel, input_sel=None, footer_sel=None, js_close=None):
      info = c.eval(f"""(() => {{
        {js_open}
        const dlg = document.querySelector({json.dumps(sel)});
        if (!dlg) return {{ missing: true }};
        const r = dlg.getBoundingClientRect();
        const cs = getComputedStyle(dlg);
        const inp = {json.dumps(input_sel)} ? dlg.querySelector({json.dumps(input_sel)}) : null;
        const fbtns = {json.dumps(footer_sel)} ? [...dlg.querySelectorAll({json.dumps(footer_sel)})].map((b) => ({{
          text: (b.textContent || '').trim(),
          bottom: b.getBoundingClientRect().bottom,
        }})) : [];
        return {{
          top: r.top, bottom: r.bottom, height: r.height,
          display: cs.display, flexDirection: cs.flexDirection,
          fontSize: inp ? parseFloat(getComputedStyle(inp).fontSize) : null,
          footer: fbtns,
        }};
      }})()""")
      self.assertNotIn('missing', info, f'{name} missing ({sel})')
      self.assertGreaterEqual(info['top'], -0.5, f'{name}: top={info["top"]}')
      self.assertLessEqual(info['bottom'], 420.5, f'{name}: bottom={info["bottom"]}')
      self.assertEqual(info['display'], 'flex', f'{name}: display={info["display"]}')
      self.assertEqual(info['flexDirection'], 'column', f'{name}: flexDirection={info["flexDirection"]}')
      if input_sel:
        self.assertIsNotNone(info['fontSize'], f'{name}: input missing ({input_sel})')
        self.assertGreaterEqual(info['fontSize'], 16.0, f'{name}: fontSize={info["fontSize"]}')
      if footer_sel:
        self.assertTrue(info['footer'], f'{name}: footer missing ({footer_sel})')
        for b in info['footer']:
          self.assertLessEqual(b['bottom'], 420.5, f'{name} footer {b["text"]!r} clipped: bottom={b["bottom"]}')
      if js_close:
        c.eval(js_close)
      else:
        c.eval(f'document.querySelector({json.dumps(sel)})?.close(), true')

    # 1. Real Rename widget dialog (Clear name / Cancel / Save visible + >=16px input)
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="More"]\').click(), true')
    c.wait_for('!![...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Rename"))', timeout=6)
    assert_box(
      'Rename widget',
      '[...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Rename")).click();',
      'dialog.lw-dlg',
      input_sel='.lw-rename-input',
      footer_sel='.lw-dlg-foot button',
    )

    # 2. Real Collaborators dialog
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="More"]\').click(), true')
    c.wait_for('!![...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Collaborators"))', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Collaborators")).click(), true')
    c.wait_for('!!document.querySelector("dialog.lw-dlg[open] .lw-dlg-foot button")', timeout=6)
    assert_box(
      'Collaborators',
      '',
      'dialog.lw-dlg[open]',
      footer_sel='.lw-dlg-foot button',
    )

    # 3. Real Quick Switcher (#qs-dialog)
    assert_box(
      'qs-dialog',
      'document.getElementById("qs-dialog").showModal();',
      '#qs-dialog',
      input_sel='input',
    )

    # 4. Real Comment Sheet (#comment-sheet)
    assert_box(
      'comment-sheet',
      'document.getElementById("comment-sheet").showModal();',
      '#comment-sheet',
      input_sel='#comment-sheet-body',
      footer_sel='.comment-composer-bar button',
    )

    # 5. Real Members Drawer (#members-drawer)
    assert_box(
      'members-drawer',
      'document.getElementById("members-drawer").showModal();',
      '#members-drawer',
    )

    # 6. Synthetic exact-structure modals for lazy panes (chooser, guest-date, spend, cfg, hooks)
    synthetic_modals = [
      (
        'lw-chooser-dlg',
        'const d = document.createElement("dialog"); d.id = "t386-chooser"; d.className = "lw-dlg lw-chooser-dlg";'
        'd.innerHTML = \'<div class="lw-dlg-head"><h2 class="lw-dlg-title">Close</h2></div><div class="lw-dlg-body" style="height:600px">x</div><div class="lw-dlg-foot"><button type="button">Close</button></div>\';'
        'document.body.append(d); d.showModal();',
        '#t386-chooser', None, '.lw-dlg-foot button',
        'document.getElementById("t386-chooser").remove(), true',
      ),
      (
        'guest-date-dialog',
        'const d = document.createElement("dialog"); d.id = "t386-gdate"; d.className = "guest-date-dialog";'
        'd.innerHTML = \'<div class="guest-date-head">Month</div><div class="guest-date-grid"><div style="height:600px">Days</div></div><div class="guest-date-foot"><button type="button">Clear</button><button type="button">Close</button></div>\';'
        'document.body.append(d); d.showModal();',
        '#t386-gdate', None, '.guest-date-foot button',
        'document.getElementById("t386-gdate").remove(), true',
      ),
      (
        'spend-sheet',
        'const d = document.createElement("dialog"); d.id = "t386-spend"; d.className = "spend-sheet";'
        'd.innerHTML = \'<div class="sp-shell"><div class="sp-head">Spend</div><div class="sp-body"><input type="text" value="12"><div style="height:600px">rows</div></div></div>\';'
        'document.body.append(d); d.showModal();',
        '#t386-spend', 'input[type="text"]', None,
        'document.getElementById("t386-spend").remove(), true',
      ),
      (
        'cfg-drawer',
        'const d = document.createElement("dialog"); d.id = "t386-cfg"; d.className = "cfg-drawer";'
        'd.innerHTML = \'<div class="cfg-shell"><div class="cfg-head">Config</div><div class="cfg-body"><input type="text" value="val"><div style="height:600px">rows</div></div></div>\';'
        'document.body.append(d); d.showModal();',
        '#t386-cfg', 'input[type="text"]', None,
        'document.getElementById("t386-cfg").remove(), true',
      ),
      (
        'hooks-dialog',
        'const d = document.createElement("dialog"); d.id = "t386-hooks"; d.className = "hooks-dialog";'
        'd.innerHTML = \'<header><h2>Hooks</h2></header><div class="hooks-body"><input type="text" value="https://example.invalid"><div style="height:600px">rows</div><div class="hooks-actions"><button type="button">Save</button></div></div>\';'
        'document.body.append(d); d.showModal();',
        '#t386-hooks', 'input[type="text"]', None,
        'document.getElementById("t386-hooks").remove(), true',
      ),
    ]
    for args in synthetic_modals:
      assert_box(*args)

    # 7. Confirm full-bleed viewers (.lyra-imgpop-dialog, .ext-lightbox) are excluded from the kb clamp rule.
    excl = c.eval("""(() => {
      const out = {};
      for (const cls of ['lyra-imgpop-dialog', 'ext-lightbox']) {
        const d = document.createElement('dialog');
        d.className = cls;
        d.style.cssText = 'position:fixed;inset:0;width:100vw;height:100dvh;max-height:none;margin:0;';
        document.body.append(d);
        d.showModal();
        out[cls] = {
          maxH: getComputedStyle(d).maxHeight,
          top: d.getBoundingClientRect().top,
          bottom: d.getBoundingClientRect().bottom,
        };
        d.close();
        d.remove();
      }
      return out;
    })()""")
    for cls in ('lyra-imgpop-dialog', 'ext-lightbox'):
      self.assertEqual(excl[cls]['maxH'], 'none', f'{cls} should not be clamped by data-kb rule: {excl[cls]}')
      self.assertGreaterEqual(excl[cls]['bottom'], 800, f'{cls} should remain full-bleed: {excl[cls]}')

    # 8. Verify non-zero --app-top offset (scrolled iOS visualViewport) on #qs-dialog and #members-drawer.
    c.eval("""(() => {
      document.documentElement.style.setProperty('--app-top', '80px');
      document.documentElement.style.setProperty('--app-h', '360px');
      return true;
    })()""")
    for nm, sel in (('qs-dialog', '#qs-dialog'), ('members-drawer', '#members-drawer')):
      off = c.eval(f"""(() => {{
        const d = document.querySelector({json.dumps(sel)});
        d.showModal();
        const r = d.getBoundingClientRect();
        d.close();
        return {{ top: r.top, bottom: r.bottom }};
      }})()""")
      self.assertGreaterEqual(off['top'], 79.5, f'{nm} non-zero --app-top: {off}')
      self.assertLessEqual(off['bottom'], 440.5, f'{nm} non-zero --app-top bottom: {off}')

    self._assert_clean_page(c)

  def test_widget_iframe_focus_triggers_kb_and_ignores_pinch_zoom(self):
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': '<!doctype html><html><body><input id="wi" type="text" placeholder="Type"></body></html>',
      'mode': 'live',
      'title': 'Iframe KB Probe',
      'summary': 'Widget iframe keyboard test',
      'height_hint': 160,
      'public': {},
    })['message']
    mid = msg['id']

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)

    # Install a controllable visualViewport stub and ensure coarse pointer matching.
    c.eval(f"""(() => {{
      const listeners = new Map();
      const vv = {{
        height: 844,
        offsetTop: 0,
        scale: 1,
        addEventListener(t, fn) {{
          if (!listeners.has(t)) listeners.set(t, []);
          listeners.get(t).push(fn);
        }},
        removeEventListener(t, fn) {{
          const a = listeners.get(t);
          if (a) {{ const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); }}
        }},
        emit(t) {{ (listeners.get(t) || []).slice().forEach((fn) => fn()); }},
      }};
      Object.defineProperty(window, 'visualViewport', {{ configurable: true, get: () => vv }});
      window.__vv = vv;
      KB.coarse = {{ matches: true }};
      const fr = document.querySelector('.lw-card[data-widget-mid="{mid}"] iframe.lw-frame');
      Object.defineProperty(document, 'activeElement', {{ configurable: true, get: () => fr }});
      window.dispatchEvent(new Event('blur'));
      return true;
    }})()""")

    def set_vv(height, scale=1):
      c.eval(f"""(() => {{
        window.__vv.height = {height};
        window.__vv.scale = {scale};
        window.__vv.offsetTop = 0;
        window.__vv.emit('resize');
        syncKeyboard();
        return true;
      }})()""")
      return c.eval("""({
        kb: document.documentElement.dataset.kb || null,
        appH: document.documentElement.style.getPropertyValue('--app-h') || null,
      })""")

    # 1. Shrunk visualViewport while iframe.lw-frame is focused -> data-kb="1"
    s1 = set_vv(760, 1)
    self.assertEqual(s1['kb'], '1', s1)
    self.assertEqual(s1['appH'], '760px', s1)

    # 2. Pinch-zoom (scale 1.25) -> must NOT set data-kb
    s2 = set_vv(500, 1.25)
    self.assertIsNone(s2['kb'], s2)

    # 3. Full viewport height (keyboard closed) -> no data-kb
    s3 = set_vv(844, 1)
    self.assertIsNone(s3['kb'], s3)

    # 4. Expand the widget (Open full view) and shrink visualViewport when data-kb="1"
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="Open full view"]\').click(), true')
    c.wait_for(f'!!document.querySelector(\'.lw-card[data-widget-mid="{mid}"].is-expanded\')', timeout=6)
    s4 = set_vv(420, 1)
    self.assertEqual(s4['kb'], '1', s4)
    exp_bottom = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      return card.getBoundingClientRect().bottom;
    }})()""")
    self.assertLessEqual(exp_bottom, 420.5, f'expanded card bottom={exp_bottom} exceeded 420px')

    # Dismiss keyboard and confirm expanded card + frame height restore cleanly via lyra:kb.
    s5 = set_vv(844, 1)
    self.assertIsNone(s5['kb'], s5)
    c.wait_for(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      const fr = card && card.querySelector('iframe.lw-frame');
      return !!fr && card.getBoundingClientRect().bottom >= 800 && fr.getBoundingClientRect().height >= 700;
    }})()""", timeout=3)
    restored = c.eval(f"""(() => {{
      const card = document.querySelector('.lw-card[data-widget-mid="{mid}"].is-expanded');
      const fr = card.querySelector('iframe.lw-frame');
      return {{ bottom: card.getBoundingClientRect().bottom, frameH: fr.getBoundingClientRect().height, styleH: fr.style.height }};
    }})()""")
    self.assertGreaterEqual(restored['bottom'], 800, f'expanded card failed to restore: {restored}')
    self.assertGreaterEqual(restored['frameH'], 700, f'expanded frame failed to restore height: {restored}')

    self._assert_clean_page(c)

  def test_real_browser_pre_handshake_media_get_and_list_flush(self):
    att = self._upload_png(self.home.agents['dario'], SAMPLE_PNG, 'pre_handshake.png', cid=self.conv)
    aid = att['id']
    widget_html = f"""<!doctype html><html><body>
<img id="pic" alt="probe">
<script>
(() => {{
  const out = {{ listIds: null, imgUrl: null, w: 0, h: 0, earlyActErr: null, ready: false }};
  const save = () => {{ if (out.ready) LyraWidget.saveLocal(Object.assign({{}}, out)); }};
  // Called synchronously before lw:init delivers the MessagePort:
  LyraWidget.media.list().then((items) => {{
    out.listIds = Array.isArray(items) ? items.map((x) => x.id) : [];
    save();
  }}, (e) => {{ out.listErr = e && e.code || String(e); save(); }});
  LyraWidget.media.get({aid}, {{ size: 'view' }}).then((url) => {{
    out.imgUrl = url;
    const im = document.getElementById('pic');
    im.onload = () => {{ out.w = im.naturalWidth; out.h = im.naturalHeight; save(); }};
    im.onerror = () => {{ out.imgErr = 'load_failed'; save(); }};
    im.src = url;
    save();
  }}, (e) => {{ out.getErr = e && e.code || String(e); save(); }});
  LyraWidget.act('early', {{}}).then(() => {{
    out.earlyActErr = 'unexpected_ok';
    save();
  }}, (e) => {{
    out.earlyActErr = e && e.code || String(e);
    save();
  }});
  LyraWidget.onState(() => {{ out.ready = true; save(); }});
}})();
</script></body></html>"""

    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': widget_html,
      'mode': 'live',
      'title': 'Pre-Handshake Media Probe',
      'summary': 'Early media queue E2E',
      'height_hint': 160,
      'public': {},
      'media_attachment_ids': [aid],
    })['message']
    mid = msg['id']

    c = self._open_mobile_page(390, 844)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)

    deadline = time.time() + 12
    last = None
    while time.time() < deadline:
      last = c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?._lw?.local || null')
      if isinstance(last, dict) and last.get('listIds') is not None and last.get('w', 0) > 0 and last.get('earlyActErr') is not None:
        break
      time.sleep(0.08)
    self.assertIsInstance(last, dict, f'missing local output: {last}')
    self.assertEqual(last.get('listIds'), [aid], last)
    self.assertEqual(last.get('earlyActErr'), 'not_ready', last)
    self.assertTrue(str(last.get('imgUrl', '')).startswith('blob:'), last)
    self.assertEqual(last.get('w'), 120, last)
    self.assertEqual(last.get('h'), 80, last)

    self._assert_clean_page(c)

  def test_landscape_155px_minimal_kb_rename_comment_and_guest_date(self):
    msg = self.home.agents['dario'].call('POST', f'/api/v1/conversations/{self.conv}/widgets', {
      'html': '<!doctype html><html><body><p>Synthetic landscape widget</p></body></html>',
      'mode': 'live',
      'title': 'Landscape Probe',
      'summary': 'Short landscape keyboard regression',
      'height_hint': 140,
      'public': {},
    })['message']
    mid = msg['id']
    self.home.owner.call('PUT', f'/api/v1/messages/{mid}/widget/name', {'name': 'Initial Probe Name'})

    c = self._open_mobile_page(844, 390)
    self._open_conv(c)
    c.wait_for(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"]\')?.dataset.state === "ready"', timeout=12)

    # Load lazy stylesheets for comment sheet and guest date dialog.
    c.eval("""(async () => {
      for (const href of ['/static/comments.css', '/static/guest.css']) {
        if (document.querySelector(`link[href^="${href}"]`)) continue;
        await new Promise((res, rej) => {
          const l = document.createElement('link');
          l.rel = 'stylesheet';
          l.href = href;
          l.onload = res;
          l.onerror = () => rej(new Error('load failed: ' + href));
          document.head.append(l);
        });
      }
      const listeners = new Map();
      const vv = {
        height: 155,
        offsetTop: 0,
        scale: 1,
        addEventListener(t, fn) {
          if (!listeners.has(t)) listeners.set(t, []);
          listeners.get(t).push(fn);
        },
        removeEventListener(t, fn) {
          const a = listeners.get(t);
          if (a) { const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); }
        },
        emit(t) { (listeners.get(t) || []).slice().forEach((fn) => fn()); },
      };
      Object.defineProperty(window, 'visualViewport', { configurable: true, get: () => vv });
      window.__vv = vv;
      KB.coarse = { matches: true };
      return true;
    })()""")

    # 1. Rename widget dialog at 155px visible landscape viewport (minimal).
    c.eval(f'document.querySelector(\'.lw-card[data-widget-mid="{mid}"] button[aria-label="More"]\').click(), true')
    c.wait_for('!![...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Rename"))', timeout=6)
    c.eval('[...document.querySelectorAll(".lw-menu button")].find((b) => b.textContent.includes("Rename")).click(), true')
    c.wait_for('!!document.querySelector("dialog.lw-dlg[open] .lw-rename-input")', timeout=6)
    ren = c.eval("""(() => {
      const dlg = document.querySelector('dialog.lw-dlg[open]');
      const inp = dlg.querySelector('.lw-rename-input');
      const head = dlg.querySelector('.lw-dlg-head');
      const foot = dlg.querySelector('.lw-dlg-foot');
      inp.focus();
      syncKeyboard();
      const dr = dlg.getBoundingClientRect();
      const ir = inp.getBoundingClientRect();
      const hr = head.getBoundingClientRect();
      const fr = foot.getBoundingClientRect();
      const cx = ir.left + ir.width / 2;
      const hits = [ir.top + 4, ir.top + ir.height / 2, ir.bottom - 4].map((y) => {
        const el = document.elementFromPoint(cx, y);
        return el === inp;
      });
      const beforeScroll = {
        kb: document.documentElement.dataset.kb || null,
        fit: document.documentElement.dataset.kbFit || null,
        scrollTop: dlg.scrollTop,
        dlg: { top: dr.top, bottom: dr.bottom },
        inp: { top: ir.top, bottom: ir.bottom, height: ir.height },
        headBottom: hr.bottom,
        footTop: fr.top,
        hits,
      };
      dlg.scrollTop = dlg.scrollHeight;
      const saveBtn = dlg.querySelector('.lw-rename-save');
      const footBtns = [...foot.querySelectorAll('button')].map((b) => {
        const br = b.getBoundingClientRect();
        return { text: (b.textContent || '').trim(), top: br.top, bottom: br.bottom };
      });
      const sr = saveBtn.getBoundingClientRect();
      const saveHit = document.elementFromPoint(sr.left + sr.width / 2, sr.top + sr.height / 2) === saveBtn;
      dlg.close();
      return { beforeScroll, footBtns, saveHit };
    })()""")
    bs = ren['beforeScroll']
    self.assertEqual(bs['kb'], '1', ren)
    self.assertEqual(bs['fit'], 'minimal', ren)
    self.assertEqual(bs['scrollTop'], 0, ren)
    self.assertGreaterEqual(bs['dlg']['top'], -0.5, ren)
    self.assertLessEqual(bs['dlg']['bottom'], 155.5, ren)
    self.assertGreaterEqual(bs['inp']['height'], 43.5, ren)
    self.assertGreaterEqual(bs['inp']['top'], bs['dlg']['top'] - 0.5, ren)
    self.assertLessEqual(bs['inp']['bottom'], bs['dlg']['bottom'] + 0.5, ren)
    self.assertLessEqual(bs['inp']['bottom'], 155.5, ren)
    self.assertGreaterEqual(bs['inp']['top'], bs['headBottom'] - 0.5, ren)
    self.assertLessEqual(bs['inp']['bottom'], bs['footTop'] + 0.5, ren)
    self.assertEqual(bs['hits'], [True, True, True], ren)
    self.assertEqual({b['text'] for b in ren['footBtns']}, {'Clear name', 'Cancel', 'Save'}, ren)
    for b in ren['footBtns']:
      self.assertGreaterEqual(b['top'], -0.5, ren)
      self.assertLessEqual(b['bottom'], 155.5, ren)
    self.assertTrue(ren['saveHit'], ren)

    # 2. Comment sheet at 155px visible landscape viewport (minimal), on focus AND after multi-line typing.
    com = c.eval("""(() => {
      const sheet = document.getElementById('comment-sheet');
      const quote = document.getElementById('comment-sheet-quote');
      const ta = document.getElementById('comment-sheet-body');
      const actions = sheet.querySelector('.comment-composer-bar');
      quote.textContent = 'Synthetic quoted passage line one. Synthetic quoted passage line two. Synthetic quoted passage line three.';
      ta.value = '';
      sheet.showModal();
      ta.focus();
      syncKeyboard();
      const probe = () => {
        const sr = sheet.getBoundingClientRect();
        const tr = ta.getBoundingClientRect();
        const ar = actions.getBoundingClientRect();
        const cx = tr.left + tr.width / 2;
        const hits = [tr.top + 4, tr.top + tr.height / 2, tr.bottom - 4].map((y) => document.elementFromPoint(cx, y) === ta);
        return {
          kb: document.documentElement.dataset.kb || null,
          fit: document.documentElement.dataset.kbFit || null,
          scrollTop: sheet.scrollTop,
          actPos: getComputedStyle(actions).position,
          sheet: { top: sr.top, bottom: sr.bottom },
          ta: { top: tr.top, bottom: tr.bottom, height: tr.height },
          actTop: ar.top,
          hits,
        };
      };
      const onFocus = probe();
      ta.value = 'Line one\\nLine two\\nLine three';
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      syncKeyboard();
      const afterType = probe();
      sheet.scrollTop = sheet.scrollHeight;
      const sendBtn = document.getElementById('comment-sheet-send');
      const cancelBtn = document.getElementById('comment-sheet-cancel');
      const sendR = sendBtn.getBoundingClientRect();
      const cancelR = cancelBtn.getBoundingClientRect();
      const sendHit = document.elementFromPoint(sendR.left + sendR.width / 2, sendR.top + sendR.height / 2) === sendBtn;
      sheet.close();
      return {
        onFocus,
        afterType,
        send: { top: sendR.top, bottom: sendR.bottom, hit: sendHit },
        cancel: { top: cancelR.top, bottom: cancelR.bottom },
      };
    })()""")
    for label in ('onFocus', 'afterType'):
      st = com[label]
      self.assertEqual(st['kb'], '1', com)
      self.assertEqual(st['fit'], 'minimal', com)
      self.assertEqual(st['scrollTop'], 0, com)
      self.assertEqual(st['actPos'], 'static', com)
      self.assertLessEqual(st['sheet']['bottom'], 155.5, com)
      self.assertGreaterEqual(st['ta']['top'], st['sheet']['top'] - 0.5, com)
      self.assertLessEqual(st['ta']['bottom'], st['sheet']['bottom'] + 0.5, com)
      self.assertLessEqual(st['ta']['bottom'], st['actTop'] + 0.5, com)
      self.assertEqual(st['hits'], [True, True, True], f'{label}: {com}')
    self.assertGreaterEqual(com['send']['top'], -0.5, com)
    self.assertLessEqual(com['send']['bottom'], 155.5, com)
    self.assertTrue(com['send']['hit'], com)
    self.assertGreaterEqual(com['cancel']['top'], -0.5, com)
    self.assertLessEqual(com['cancel']['bottom'], 155.5, com)

    # 3. guest-date-dialog at 155px landscape: grid is not crushed and footer buttons are reachable via scroll.
    gd = c.eval("""(() => {
      const dlg = document.createElement('dialog');
      dlg.id = 't386-r2-gdate';
      dlg.className = 'guest-date-dialog';
      const weeks = Array.from({ length: 6 }, (_, w) =>
        `<div class="guest-date-week">${Array.from({ length: 7 }, (_, d) => `<button type="button" class="guest-date-day">${w * 7 + d + 1}</button>`).join('')}</div>`
      ).join('');
      dlg.innerHTML = `<div class="guest-date-head"><span>Month</span></div><div class="guest-date-grid">${weeks}</div><div class="guest-date-foot"><button type="button">Clear</button><button type="button">Close</button></div>`;
      const wrap = document.createElement('div');
      wrap.id = 'pane-guests';
      wrap.append(dlg);
      document.body.append(wrap);
      dlg.showModal();
      syncKeyboard();
      const gridH = dlg.querySelector('.guest-date-grid').getBoundingClientRect().height;
      const scrollable = dlg.scrollHeight > dlg.clientHeight;
      dlg.scrollTop = dlg.scrollHeight;
      const footBtn = dlg.querySelector('.guest-date-foot button');
      const br = footBtn.getBoundingClientRect();
      const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2) === footBtn;
      dlg.close();
      wrap.remove();
      return { gridH, scrollable, footTop: br.top, footBottom: br.bottom, hit };
    })()""")
    self.assertGreaterEqual(gd['gridH'], 120.0, gd)
    self.assertTrue(gd['scrollable'], gd)
    self.assertGreaterEqual(gd['footTop'], -0.5, gd)
    self.assertLessEqual(gd['footBottom'], 155.5, gd)
    self.assertTrue(gd['hit'], gd)

    self._assert_clean_page(c)


if __name__ == '__main__':
  unittest.main()
