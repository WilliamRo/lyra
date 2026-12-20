"""Unit + isolated headless Chromium E2E tests for Task #382 Stage 2 Frontend:
Host-proxied LyraWidget.media bridge, zero-copy MessagePort ArrayBuffer delivery,
frame-side 32-entry / 32 MiB LRU + revokeObjectURL lifecycle, concurrency/queue caps,
non-oracle error handling, tamper resistance, Atrium float/minimize/chat-switch preservation,
instant SSE/PATCH unbind revocation, native #imgpop-dialog lightbox (gesture, bound-IDs only,
Full-View/Float top-layer Escape guard, cross-iframe focus restoration, Guest href:false & passive=1),
and unchanged WIDGET_FRAME_CSP / widget-frame.html + cold gzip-6 budget.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit
import zlib

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
STATIC = SERVER / 'lyra_server' / 'static'
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import qa_board as board  # noqa: E402
from browser_fixtures import BrowserHTTPServer, bind_for_chrome  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import web  # noqa: E402


def make_png(w, h, rgb=(40, 120, 220)):
  """Build a valid minimal RGB PNG in pure stdlib (deterministic naturalWidth/naturalHeight)."""
  def _chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
  ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
  row = b'\x00' + bytes(rgb) * w
  idat = zlib.compress(row * h, level=6)
  return b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', idat) + _chunk(b'IEND', b'')


THUMB_PNG = make_png(40, 24, (30, 140, 90))
VIEW_PNG = make_png(120, 80, (50, 90, 210))
ORIG_PNG = make_png(200, 140, (200, 60, 70))


class Task382FrontendUnitTests(unittest.TestCase):
  """Fast non-browser unit tests for CSP invariants, imgpop href:false, and bridge() media API."""

  def test_frame_csp_and_shell_unchanged(self):
    widgets_src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    m = re.search(r'const FRAME_CSP = "([^"]+)" \+\s*"([^"]+)";', widgets_src)
    self.assertIsNotNone(m, 'FRAME_CSP not found in widgets.js')
    frame_csp = m.group(1) + m.group(2)
    self.assertTrue(web.WIDGET_FRAME_CSP.startswith(frame_csp), f'FRAME_CSP mismatch: {frame_csp!r} vs {web.WIDGET_FRAME_CSP!r}')
    self.assertIn("connect-src 'none'", web.WIDGET_FRAME_CSP)
    self.assertIn('img-src data: blob:', web.WIDGET_FRAME_CSP)
    self.assertIn("require-trusted-types-for 'script'", web.WIDGET_FRAME_CSP)
    self.assertIn('trusted-types lw-boot default', web.WIDGET_FRAME_CSP)
    # Confirm Escape guard in both Full View (onDocKey) and Float (onFloatKey).
    self.assertGreaterEqual(
      widgets_src.count("document.querySelector('dialog.lw-dlg[open], #imgpop-dialog[open]')"), 2,
      'both expand onDocKey and float onFloatKey must guard #imgpop-dialog[open]',
    )

  def test_imgpop_guest_href_false_guard_in_node(self):
    node_code = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
function makeEl(tag) {
  const attrs = Object.create(null);
  const cls = new Set();
  return {
    tagName: tag.toUpperCase(),
    isConnected: true,
    style: {},
    dataset: {},
    hidden: false,
    disabled: false,
    open: false,
    children: [],
    classList: {
      add: (...a) => a.forEach((x) => cls.add(x)),
      remove: (...a) => a.forEach((x) => cls.delete(x)),
      toggle: (x, on) => (on ? cls.add(x) : cls.delete(x)),
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : null; },
    removeAttribute(k) { delete attrs[k]; },
    appendChild(c) { this.children.push(c); return c; },
    addEventListener() {},
    removeEventListener() {},
    focus() {},
    showModal() { this.open = true; },
    close() { this.open = false; },
    getBoundingClientRect: () => ({ width: 800, height: 600, left: 0, top: 0 }),
  };
}
const created = [];
const doc = {
  body: { appendChild(x) { created.push(x); return x; } },
  createElement(t) { const e = makeEl(t); created.push(e); return e; },
  createElementNS(_ns, t) { return makeEl(t); },
  activeElement: null,
  defaultView: null,
};
const sandbox = { window: null, document: doc, addEventListener() {}, setTimeout, clearTimeout };
sandbox.window = sandbox;
doc.defaultView = sandbox;
vm.runInNewContext(src, sandbox);
const pop = sandbox.LyraImgPop;
// 1. Single item with href: false -> Open original link hidden, no href attribute
pop.open('/api/v1/messages/9/widget/media/1?view=1&passive=1', { alt: 'G', href: false });
const openAnchor = created.find((e) => e.tagName === 'A');
if (!openAnchor) throw new Error('missing open anchor');
if (openAnchor.hidden !== true || openAnchor.getAttribute('href') !== null) {
  throw new Error('single href:false leaked href: ' + JSON.stringify({ hidden: openAnchor.hidden, href: openAnchor.getAttribute('href') }));
}
// 2. Gallery item with href: false -> still hidden
pop.open('/api/v1/messages/9/widget/media/1?view=1&passive=1', {
  items: [
    { src: '/api/v1/messages/9/widget/media/1?view=1&passive=1', href: false, alt: 'A' },
    { src: '/api/v1/messages/9/widget/media/2?view=1&passive=1', href: false, alt: 'B' },
  ],
  index: 0,
});
if (openAnchor.hidden !== true || openAnchor.getAttribute('href') !== null) {
  throw new Error('gallery href:false leaked href');
}
// 3. Owner item with explicit href -> shown and set
pop.open('/api/v1/messages/9/widget/media/1?view=1', {
  items: [{ src: '/api/v1/messages/9/widget/media/1?view=1', href: '/api/v1/messages/9/widget/media/1', alt: 'O' }],
  index: 0,
});
if (openAnchor.hidden !== false || openAnchor.getAttribute('href') !== '/api/v1/messages/9/widget/media/1') {
  throw new Error('owner href broken: ' + JSON.stringify({ hidden: openAnchor.hidden, href: openAnchor.getAttribute('href') }));
}
console.log('IMGPOP_HREF_OK');
"""
    res = subprocess.run(['node', '-e', node_code, str(STATIC / 'imgpop.js')], capture_output=True, text=True, check=True)
    self.assertIn('IMGPOP_HREF_OK', res.stdout)

  def test_bridge_media_lru_eviction_revocation_and_tamper_resistance_in_node(self):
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

function bootBridge(feat) {
  const createdUrls = [];
  const revokedUrls = [];
  const hostSent = [];
  let urlSeq = 0;
  let userActive = false;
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
  FakeEvent.prototype.stopImmediatePropagation = function () {};
  FakeEvent.prototype.preventDefault = function () { this._prevented = true; };
  class FakeMessageEvent extends FakeEvent {
    constructor(data, source, ports) { super('message'); this._data = data; this._source = source; this._ports = ports || []; }
  }
  Object.defineProperty(FakeMessageEvent.prototype, 'source', { get() { return this._source; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'data', { get() { return this._data; } });
  Object.defineProperty(FakeMessageEvent.prototype, 'ports', { get() { return this._ports; } });
  class FakeKeyEvent extends FakeEvent {}
  for (const p of ['key', 'code', 'altKey', 'metaKey', 'ctrlKey', 'shiftKey', 'isComposing', 'repeat']) {
    Object.defineProperty(FakeKeyEvent.prototype, p, { get() { return false; } });
  }
  class FakeMouseEvent extends FakeEvent {}
  for (const p of ['button', 'buttons', 'screenX', 'screenY', 'clientX', 'clientY']) {
    Object.defineProperty(FakeMouseEvent.prototype, p, { get() { return 0; } });
  }
  class FakeNode {}
  Object.defineProperty(FakeNode.prototype, 'nodeType', { get() { return 1; } });
  Object.defineProperty(FakeNode.prototype, 'parentElement', { get() { return null; } });
  class FakeElement extends FakeNode {}
  FakeElement.prototype.setPointerCapture = function () {};
  FakeElement.prototype.releasePointerCapture = function () {};
  class FakeHTMLElement extends FakeElement {}
  const focused = [];
  FakeHTMLElement.prototype.focus = function () { focused.push(this); };
  class FakeDOMTokenList {}
  FakeDOMTokenList.prototype.add = function () {};
  FakeDOMTokenList.prototype.remove = function () {};
  class FakeDocument extends FakeEventTarget {
    constructor() {
      super();
      this.readyState = 'complete';
      this.currentScript = { remove() {} };
      this.documentElement = { dataset: {}, style: { setProperty() {} }, classList: new FakeDOMTokenList(), getBoundingClientRect: () => ({ height: 100 }) };
      this.body = new FakeHTMLElement();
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
  Object.defineProperty(uaProto, 'isActive', { get() { return userActive; } });
  const ua = Object.create(uaProto);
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
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext('(' + bridgeSrc + ')("nonce123", ' + JSON.stringify(feat) + ');', sandbox);
  // Handshake init
  const initEv = new FakeMessageEvent({
    type: 'lw:init', nonce: 'nonce123',
    theme: { scheme: 'light', tokens: {} },
    viewport: { mode: 'inline', pointer: 'fine', capped: false },
    state: { rev: 1, mode: 'live', public: {}, private: null, recent_chat: [] },
    viewer: { id: 1, name: 'Owner', kind: 'owner', isController: true },
  }, parentWin, [port]);
  (winListeners.get('message') || []).slice().forEach((fn) => fn(initEv));
  const deliver = (msg) => {
    const ev = new FakeMessageEvent(msg, null, []);
    portListeners.slice().forEach((fn) => fn(ev));
  };
  return {
    sandbox, doc, hostSent, createdUrls, revokedUrls, focused, deliver,
    setUserActive: (v) => { userActive = !!v; },
    firePageHide: () => (winListeners.get('pagehide') || []).slice().forEach((fn) => fn(new FakeEvent('pagehide'))),
  };
}

(async () => {
  // 1. Fail-closed when feat.media === false
  const fOff = bootBridge({ avatars: true, chat: false, float: true, audio: false, media: false });
  assert.strictEqual(fOff.sandbox.LyraWidget.features.media, false);
  assert.strictEqual(fOff.sandbox.LyraWidget.media, undefined);

  // 2. Enabled when feat.media === true + frozen API
  const env = bootBridge({ avatars: true, chat: false, float: true, audio: false, media: true });
  const media = env.sandbox.LyraWidget.media;
  assert.strictEqual(env.sandbox.LyraWidget.features.media, true);
  assert.strictEqual(Object.isFrozen(media), true);

  // 3. Invalid IDs resolve null without touching port; bad size rejects bad_size
  const sentBefore = env.hostSent.length;
  for (const badId of [0, -1, 1.5, 'abc', '01', '', null, undefined, 9007199254740993]) {
    assert.strictEqual(await media.get(badId), null);
  }
  assert.strictEqual(env.hostSent.length, sentBefore, 'malformed IDs must not send port messages');
  for (const badSz of [{ size: 'original' }, { size: '../x' }, 'view', 123]) {
    let err = null;
    try { await media.get(1, badSz); } catch (e) { err = e; }
    assert.strictEqual(err && err.code, 'bad_size');
  }
  assert.strictEqual(env.hostSent.length, sentBefore, 'bad sizes must not send port messages');

  // 4. In-flight dedupe + sync url() + revoke()
  const p1 = media.get(10, { size: 'view' });
  const p2 = media.get('10', { size: 'view' });
  const reqs10 = env.hostSent.filter((m) => m.type === 'lw:media-get' && m.mediaId === 10);
  assert.strictEqual(reqs10.length, 1, 'simultaneous get() must dedupe');
  env.deliver({ type: 'lw:call-result', id: reqs10[0].id, ok: true, result: { buf: new ArrayBuffer(128), mime: 'image/webp' } });
  const [u1, u2] = await Promise.all([p1, p2]);
  assert.strictEqual(u1, 'blob:null/1');
  assert.strictEqual(u1, u2);
  assert.strictEqual(media.url(10), u1);
  assert.strictEqual(media.url('10', 'view'), u1);
  assert.strictEqual(media.url(10, { size: 'view' }), u1);
  assert.strictEqual(media.url(10, 'thumb'), null);

  media.revoke(10, 'view');
  assert.strictEqual(media.url(10), null);
  assert.deepStrictEqual(env.revokedUrls, ['blob:null/1']);

  // 5. 32-entry LRU eviction order (touching #1 promotes it so #2 is evicted on #33)
  env.revokedUrls.length = 0;
  const lruUrls = {};
  for (let i = 1; i <= 32; i++) {
    const p = media.get(i, { size: 'thumb' });
    const req = env.hostSent[env.hostSent.length - 1];
    env.deliver({ type: 'lw:call-result', id: req.id, ok: true, result: { buf: new ArrayBuffer(100), mime: 'image/png' } });
    lruUrls[i] = await p;
  }
  assert.strictEqual(env.revokedUrls.length, 0);
  const uFirst = lruUrls[1], uSecond = lruUrls[2];
  assert.ok(uFirst && uSecond);
  // Touch #1 again so #2 is the oldest LRU entry
  assert.strictEqual(media.url(1, 'thumb'), uFirst);
  const p33 = media.get(33, { size: 'thumb' });
  env.deliver({ type: 'lw:call-result', id: env.hostSent[env.hostSent.length - 1].id, ok: true, result: { buf: new ArrayBuffer(100), mime: 'image/png' } });
  await p33;
  assert.strictEqual(media.url(2, 'thumb'), null, 'LRU entry #2 should be evicted');
  assert.strictEqual(media.url(1, 'thumb'), uFirst, 'touched entry #1 must remain');
  assert.strictEqual(env.revokedUrls.includes(uSecond), true, 'evicted LRU URL must be revoked');

  // 6. 32 MiB byte-cap eviction (4 x 9 MiB = 36 MiB -> evicts oldest)
  env.firePageHide(); // clears all 32 entries
  assert.strictEqual(media.url(1, 'thumb'), null);
  const urlsBig = [];
  for (let i = 101; i <= 104; i++) {
    const p = media.get(i, { size: 'view' });
    env.deliver({ type: 'lw:call-result', id: env.hostSent[env.hostSent.length - 1].id, ok: true, result: { buf: new ArrayBuffer(9 * 1024 * 1024), mime: 'image/webp' } });
    urlsBig.push(await p);
  }
  assert.strictEqual(media.url(101, 'view'), null, 'entry #101 should be evicted by 32 MiB cap');
  assert.strictEqual(env.revokedUrls.includes(urlsBig[0]), true);
  assert.strictEqual(media.url(102, 'view'), urlsBig[1]);
  assert.strictEqual(media.url(104, 'view'), urlsBig[3]);

  // 7. lw:media-revoke evicts cached + discards late in-flight response for revoked ID
  const pLate = media.get(200, { size: 'view' });
  const lateReq = env.hostSent[env.hostSent.length - 1];
  env.deliver({ type: 'lw:media-revoke', ids: [102, 200], rev: 5 });
  assert.strictEqual(media.url(102, 'view'), null);
  assert.strictEqual(env.revokedUrls.includes(urlsBig[1]), true);
  env.deliver({ type: 'lw:call-result', id: lateReq.id, ok: true, result: { buf: new ArrayBuffer(64), mime: 'image/png' } });
  assert.strictEqual(await pLate, null, 'late response for revoked ID must resolve null');
  assert.strictEqual(media.url(200, 'view'), null);

  // 8. Tamper resistance: monkey-patching Blob, URL, Map, MessagePort, userActivation AFTER boot
  let hijackCalled = false;
  env.sandbox.Blob = function () { hijackCalled = true; };
  env.sandbox.URL.createObjectURL = function () { hijackCalled = true; return 'evil:url'; };
  env.sandbox.URL.revokeObjectURL = function () { hijackCalled = true; };
  env.sandbox.MessagePort.prototype.postMessage = function () { hijackCalled = true; };
  Object.defineProperty(env.sandbox.navigator, 'userActivation', { get: () => ({ isActive: true }) });
  // Gesture forgery must STILL fail open() when real userActive === false!
  env.setUserActive(false);
  let openErr = null;
  try { await media.open(104); } catch (e) { openErr = e; }
  assert.strictEqual(openErr && openErr.code, 'no_gesture', 'monkey-patched userActivation must not forge gesture');
  // Valid get() + revoke() must still use pre-captured Blob / URL / MessagePort
  // Also verify Object.prototype pollution cannot bypass MIME allowlist
  vm.runInContext("Object.prototype['image/svg+xml'] = 1;", env.sandbox);
  const pSvg = media.get(299, { size: 'view' });
  env.deliver({ type: 'lw:call-result', id: env.hostSent[env.hostSent.length - 1].id, ok: true, result: { buf: new ArrayBuffer(32), mime: 'image/svg+xml' } });
  assert.strictEqual(await pSvg, null, 'Object.prototype pollution must not widen MIME allowlist');
  vm.runInContext("delete Object.prototype['image/svg+xml'];", env.sandbox);
  const pT = media.get(300, { size: 'view' });
  const reqT = env.hostSent[env.hostSent.length - 1];
  env.deliver({ type: 'lw:call-result', id: reqT.id, ok: true, result: { buf: new ArrayBuffer(64), mime: 'image/jpeg' } });
  const uT = await pT;
  assert.ok(uT && uT.startsWith('blob:null/'));
  media.revoke(300);
  assert.strictEqual(hijackCalled, false, 'author monkey-patches must never be invoked');

  // 9. open() strips arbitrary URL fields + restores focus on lw:media-lightbox-closed
  env.setUserActive(true);
  const triggerBtn = new env.sandbox.HTMLElement();
  triggerBtn.isConnected = true;
  env.doc._activeEl = triggerBtn;
  const pOpen = media.open(104, {
    alt: 'Figure 1',
    src: 'https://evil.example/a.png',
    href: 'javascript:alert(1)',
    gallery: [{ id: 104, alt: 'Fig 1', src: 'https://evil.example/x.png' }, 103, 'bad'],
  });
  const openMsg = env.hostSent[env.hostSent.length - 1];
  assert.strictEqual(openMsg.type, 'lw:media-open');
  assert.strictEqual(openMsg.mediaId, 104);
  assert.strictEqual('src' in openMsg, false);
  assert.strictEqual('href' in openMsg, false);
  assert.strictEqual(JSON.stringify(openMsg.gallery), JSON.stringify([{ id: 104, alt: 'Fig 1' }, { id: 103, alt: '' }]));
  env.deliver({ type: 'lw:call-result', id: openMsg.id, ok: true, result: true });
  assert.strictEqual(await pOpen, true);
  env.deliver({ type: 'lw:media-lightbox-closed' });
  assert.strictEqual(env.focused[env.focused.length - 1], triggerBtn, 'focus must restore to pre-open activeElement');

  console.log('BRIDGE_MEDIA_UNIT_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    res = subprocess.run(['node', '-e', node_code, str(STATIC / 'widgets.js')], capture_output=True, text=True, check=True)
    self.assertIn('BRIDGE_MEDIA_UNIT_OK', res.stdout)


# --- Mocked Widget Media Backend Proxy for Isolated Stage 2 Chrome E2E ---

MEDIA_LIST_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/media$')
MEDIA_GET_RE = re.compile(r'^/api/v1/messages/(\d+)/widget/media/(\d+)$')
WIDGET_STATE_RE = re.compile(r'^/api/v1/messages/(\d+)/widget$')


class MediaBrokerState:
  """In-memory mock for Stage 1 widget media endpoints + SSE media_ids injection."""

  def __init__(self):
    self.lock = threading.Lock()
    self.bindings = {}      # mid -> list of dicts {id, filename, mime_type, size_bytes, thumb, view, orig}
    self.rev = {}           # mid -> int
    self.overrides = {}     # (mid, aid) -> {status, mime, body, content_length, delay}
    self.delay_sec = 0.0
    self.gate_event = None       # optional threading.Event to pause media GETs for abort/revoke tests
    self.list_gate = None        # optional threading.Event to pause first GET /widget/media (P2-1)
    self.list_started = None     # optional threading.Event signaled when first GET /widget/media enters gate
    self.imgpop_gate = None      # optional threading.Event to pause /static/imgpop.js (P2-2, P2-3)
    self.imgpop_started = None   # optional threading.Event signaled when /static/imgpop.js enters gate
    self.omit_state_media = False
    self.requests = []           # recorded media requests
    self.in_flight = 0
    self.max_in_flight = 0
    self.aborted = 0

  def bind(self, mid, items, rev=1):
    with self.lock:
      self.bindings[mid] = [dict(it) for it in items]
      self.rev[mid] = rev

  def set_override(self, mid, aid, **kw):
    with self.lock:
      self.overrides[(mid, aid)] = kw

  def manifest_for(self, mid, is_guest=False):
    with self.lock:
      items = list(self.bindings.get(mid, []))
      rev = self.rev.get(mid, 1)
    out = []
    for idx, it in enumerate(items):
      out.append({
        'id': it['id'],
        'position': idx,
        'mime_type': it.get('mime_type', 'image/png'),
        'filename': 'image.png' if is_guest else it.get('filename', f'fig_{it["id"]}.png'),
        'size_bytes': len(it.get('orig', ORIG_PNG)),
        'sha256': hashlib.sha256(it.get('orig', ORIG_PNG)).hexdigest(),
        'created_at': 1700000000.0 + idx,
        'url': f'/api/v1/messages/{mid}/widget/media/{it["id"]}',
      })
    return rev, out


class _MediaProxyHandler(board._ProxyHandler):
  broker = None
  guest_cookies = set()

  def _is_guest_cookie(self):
    ck = self.headers.get('Cookie') or ''
    return any(g in ck for g in self.guest_cookies)

  def _relay(self, conn, u, path, body, headers, entry):
    # Inject media + media_ids on GET /api/v1/messages/<mid>/widget JSON responses,
    # and attach media_ids on event: widget SSE lines for bound widgets.
    m_st = WIDGET_STATE_RE.match(u.path)
    if m_st and self.command == 'GET':
      mid = int(m_st.group(1))
      try:
        conn.request(self.command, path, body=body, headers=headers)
        resp = conn.getresponse()
      except OSError:
        self._json(502, {'error': 'upstream_gone'})
        return
      raw = resp.read()
      entry['status'] = resp.status
      if resp.status == 200 and mid in self.broker.bindings:
        try:
          obj = json.loads(raw.decode('utf-8'))
          _, items = self.broker.manifest_for(mid, is_guest=self._is_guest_cookie())
          if not self.broker.omit_state_media:
            obj['media'] = items
          else:
            obj.pop('media', None)
          obj['media_ids'] = [it['id'] for it in items]
          raw = json.dumps(obj).encode('utf-8')
        except Exception:
          pass
      self.send_response(resp.status)
      for k, v in resp.getheaders():
        kl = k.lower()
        if kl in ('content-length', 'transfer-encoding', 'connection') or (kl == 'set-cookie' and not self.browser_auth):
          continue
        self.send_header(k, v)
      self.send_header('Content-Length', str(len(raw)))
      self.end_headers()
      self.wfile.write(raw)
      return

    if u.path == '/api/v1/events' and self.command == 'GET':
      try:
        conn.request(self.command, path, body=body, headers=headers)
        resp = conn.getresponse()
      except OSError:
        self._json(502, {'error': 'upstream_gone'})
        return
      entry['status'] = resp.status
      self.send_response(resp.status)
      for k, v in resp.getheaders():
        kl = k.lower()
        if kl in ('content-length', 'transfer-encoding', 'connection') or (kl == 'set-cookie' and not self.browser_auth):
          continue
        self.send_header(k, v)
      self.send_header('Connection', 'close')
      self.end_headers()
      self.close_connection = True
      buf = b''
      try:
        while True:
          chunk = resp.read1(4096)
          if not chunk:
            break
          buf += chunk
          while b'\n\n' in buf:
            frame, buf = buf.split(b'\n\n', 1)
            out_frame = self._rewrite_sse_frame(frame)
            self.wfile.write(out_frame + b'\n\n')
            self.wfile.flush()
      except (OSError, ValueError):
        pass
      return

    return super()._relay(conn, u, path, body, headers, entry)

  def _rewrite_sse_frame(self, frame):
    if b'event: widget\n' not in frame and b'event: widget\r\n' not in frame:
      return frame
    lines = frame.split(b'\n')
    out = []
    for ln in lines:
      if ln.startswith(b'data: '):
        try:
          d = json.loads(ln[6:].decode('utf-8'))
          mid = d.get('message_id')
          if mid in self.broker.bindings:
            with self.broker.lock:
              d['media_ids'] = [it['id'] for it in self.broker.bindings.get(mid, [])]
            ln = b'data: ' + json.dumps(d).encode('utf-8')
        except Exception:
          pass
      out.append(ln)
    return b'\n'.join(out)

  def _forward(self):
    u = urlsplit(self.path)
    qs = parse_qs(u.query, keep_blank_values=True)
    is_guest = self._is_guest_cookie()

    if u.path == '/static/imgpop.js' and self.command == 'GET':
      with self.broker.lock:
        ig = self.broker.imgpop_gate
        ist = self.broker.imgpop_started
      if ig is not None:
        if ist is not None:
          ist.set()
        ig.wait(timeout=8.0)

    m_list = MEDIA_LIST_RE.match(u.path)
    if m_list and self.command == 'GET':
      mid = int(m_list.group(1))
      # Snapshot manifest BEFORE any gate wait so a delayed GET /widget/media returns the older rev (P2-1).
      rev, items = self.broker.manifest_for(mid, is_guest=is_guest)
      with self.broker.lock:
        self.broker.requests.append({'kind': 'list', 'mid': mid, 'rev': rev, 'query': u.query, 'guest': is_guest})
        lg = self.broker.list_gate
        lst = self.broker.list_started
        if lg is not None:
          self.broker.list_gate = None
      if lg is not None:
        if lst is not None:
          lst.set()
        lg.wait(timeout=8.0)
      payload = json.dumps({'widget_message_id': mid, 'rev': rev, 'media': items}).encode('utf-8')
      self.send_response(200)
      self.send_header('Content-Type', 'application/json')
      self.send_header('Cache-Control', 'private, no-store')
      self.send_header('Content-Length', str(len(payload)))
      self.end_headers()
      self.wfile.write(payload)
      return

    m_get = MEDIA_GET_RE.match(u.path)
    if m_get and self.command == 'GET':
      mid, aid = int(m_get.group(1)), int(m_get.group(2))
      allowed_keys = {'thumb', 'view', 'passive'}
      if set(qs.keys()) - allowed_keys or ('thumb' in qs and 'view' in qs):
        self._json(422, {'error': 'bad_query'})
        return
      variant = 'thumb' if qs.get('thumb') == ['1'] else ('view' if qs.get('view') == ['1'] else 'orig')
      with self.broker.lock:
        self.broker.in_flight += 1
        if self.broker.in_flight > self.broker.max_in_flight:
          self.broker.max_in_flight = self.broker.in_flight
        self.broker.requests.append({
          'kind': 'get', 'mid': mid, 'aid': aid, 'variant': variant,
          'query': u.query, 'passive': qs.get('passive') == ['1'], 'guest': is_guest,
        })
        delay = self.broker.delay_sec
        gate = self.broker.gate_event
        ov = self.broker.overrides.get((mid, aid))
        items = list(self.broker.bindings.get(mid, []))
      try:
        if ov and ov.get('delay'):
          time.sleep(ov['delay'])
        elif delay > 0:
          time.sleep(delay)
        if gate is not None:
          gate.wait(timeout=4.0)
        if ov:
          status = ov.get('status', 200)
          data = ov.get('body', b'')
          self.send_response(status)
          self.send_header('Content-Type', ov.get('mime', 'application/octet-stream'))
          self.send_header('Cache-Control', 'private, no-store' if is_guest else 'private, no-cache')
          cl = ov.get('content_length')
          self.send_header('Content-Length', str(cl if cl is not None else len(data)))
          self.end_headers()
          if data:
            self.wfile.write(data)
          return
        item = next((x for x in items if x['id'] == aid), None)
        if not item:
          self._json(404, {'error': 'no_widget_media'})
          return
        body = item.get(variant) or (THUMB_PNG if variant == 'thumb' else (VIEW_PNG if variant == 'view' else ORIG_PNG))
        mime = item.get('mime_type', 'image/png')
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('X-Content-Type-Options', 'nosniff')
        if is_guest:
          self.send_header('Cache-Control', 'private, no-store')
          self.send_header('Content-Disposition', 'inline; filename="image.png"')
        else:
          self.send_header('Cache-Control', 'private, no-cache')
          self.send_header('ETag', f'"{hashlib.sha256(body).hexdigest()}-{variant}"')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
      except (BrokenPipeError, ConnectionResetError, OSError):
        with self.broker.lock:
          self.broker.aborted += 1
      finally:
        with self.broker.lock:
          self.broker.in_flight = max(0, self.broker.in_flight - 1)
      return

    return super()._forward()

  do_HEAD = do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _forward


class MediaProxy:
  def __init__(self, board_obj, broker, *, browser_auth=False):
    self.qa = board.QAState()
    self.broker = broker
    self.guest_cookies = set()
    handler = type('BoundMediaProxy', (_MediaProxyHandler,), {
      'board': board_obj, 'sse': set(), 'sse_lock': threading.Lock(),
      'qa': self.qa, 'browser_auth': browser_auth, 'broker': broker,
      'guest_cookies': self.guest_cookies,
    })
    self.httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), handler)
    self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
    threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

  def close(self):
    self.httpd.shutdown()
    self.httpd.server_close()


MEDIA_PROBE_WIDGET_HTML = """<!doctype html><html><head><title>Media Probe</title></head><body style="margin:0;padding:0;font:13px sans-serif">
<div style="position:relative;height:36px">
  <button id="btn-run" type="button" style="position:absolute;left:8px;top:4px;width:72px;height:28px;padding:0">Run</button>
  <button id="btn-open" type="button" style="position:absolute;left:88px;top:4px;width:72px;height:28px;padding:0">Open Fig</button>
  <button id="btn-open-bad" type="button" style="position:absolute;left:168px;top:4px;width:72px;height:28px;padding:0">Open Bad</button>
  <button id="btn-open-gal" type="button" style="position:absolute;left:248px;top:4px;width:72px;height:28px;padding:0">Open Gal</button>
</div>
<img id="img-thumb" alt="thumb" style="width:40px;height:24px;display:block;margin-top:4px">
<img id="img-view" alt="view" style="width:120px;height:80px;display:block;margin-top:4px">
<pre id="out" style="margin:4px 0 0;font-size:11px">init</pre>
<script>
  window.__loads = (window.__loads || 0) + 1;
  window.__res = { loads: window.__loads };
  window.__refocused = 0;
  const out = document.getElementById('out');
  const setOut = (obj) => {
    window.__res = Object.assign({ loads: window.__loads, refocused: window.__refocused }, obj);
    out.textContent = JSON.stringify(window.__res);
    LyraWidget.saveLocal(window.__res);
  };
  document.getElementById('btn-open').addEventListener('focus', () => {
    window.__refocused += 1;
    setOut(Object.assign({}, window.__res, { refocused: window.__refocused, activeId: document.activeElement && document.activeElement.id }));
  });
  const imgDims = (img, url) => new Promise((resolve) => {
    img.onload = () => resolve({ ok: true, w: img.naturalWidth, h: img.naturalHeight });
    img.onerror = () => resolve({ ok: false, w: 0, h: 0 });
    img.src = url;
  });
  async function runCore() {
    const feat = LyraWidget.features;
    const list = await LyraWidget.media.list();
    const id1 = list[0].id;
    const tUrl = await LyraWidget.media.get(id1, { size: 'thumb' });
    const vUrl = await LyraWidget.media.get(id1, { size: 'view' });
    const tDims = await imgDims(document.getElementById('img-thumb'), tUrl);
    const vDims = await imgDims(document.getElementById('img-view'), vUrl);
    const syncT = LyraWidget.media.url(id1, 'thumb');
    const syncV = LyraWidget.media.url(id1, 'view');
    // Revoke thumb only
    LyraWidget.media.revoke(id1, 'thumb');
    const afterRevT = LyraWidget.media.url(id1, 'thumb');
    const afterRevV = LyraWidget.media.url(id1, 'view');
    // Non-oracle null checks (404 unbound, 403 denied, svg, html, oversized, malformed)
    const n404 = await LyraWidget.media.get(999001);
    const n403 = await LyraWidget.media.get(999002);
    const nSvg = await LyraWidget.media.get(999003);
    const nHtml = await LyraWidget.media.get(999004);
    const nBig = await LyraWidget.media.get(999005);
    const nBadId = await LyraWidget.media.get('not-a-number');
    let badSizeCode = null;
    try { await LyraWidget.media.get(id1, { size: 'original' }); } catch (e) { badSizeCode = e && e.code; }
    let directFetchBlocked = false;
    try { await fetch('/api/v1/messages/1/widget/media/' + id1); } catch (_e) { directFetchBlocked = true; }
    setOut({
      done: true, featMedia: feat.media, frozen: Object.isFrozen(LyraWidget.media),
      list, tUrl, vUrl, tDims, vDims, syncTMatch: syncT === tUrl, syncVMatch: syncV === vUrl,
      afterRevT, afterRevVMatch: afterRevV === vUrl,
      nulls: [n404, n403, nSvg, nHtml, nBig, nBadId],
      badSizeCode, directFetchBlocked, noGestureCode: window.__bootNoGestureCode || null,
    });
  }
  document.getElementById('btn-run').onclick = () => runCore().catch((e) => setOut({ err: String(e) }));
  document.getElementById('btn-open').onclick = () => {
    const id = (window.__openId) || 101;
    LyraWidget.media.open(id, {
      alt: 'Custom Fig 1',
      src: 'https://evil.invalid/hijack.png',
      href: 'javascript:alert(1)',
      gallery: [101, 102, 999999],
    }).then((ok) => setOut({ opened: ok, focusedId: document.activeElement && document.activeElement.id }),
            (e) => setOut({ openErr: e && e.code }));
  };
  document.getElementById('btn-open-bad').onclick = () => {
    LyraWidget.media.open(999999).then((ok) => setOut({ badOpened: ok }), (e) => setOut({ badOpenErr: e && e.code }));
  };
  document.getElementById('btn-open-gal').onclick = () => {
    LyraWidget.media.open(102, { gallery: true }).then((ok) => setOut({ galOpened: ok }), (e) => setOut({ galErr: e && e.code }));
  };
  LyraWidget.onState((st) => {
    if (!window.__bootChecked) {
      window.__bootChecked = true;
      LyraWidget.media.open(101).then(() => { window.__bootNoGestureCode = 'unexpected_ok'; }, (e) => { window.__bootNoGestureCode = e && e.code; });
    }
    if (st && st.public && st.public.cmd === 'runCore') runCore().catch((e) => setOut({ err: String(e) }));
    if (st && st.public && st.public.cmd === 'primeBoth') {
      Promise.all([LyraWidget.media.get(101, { size: 'view' }), LyraWidget.media.get(102, { size: 'view' })])
        .then(([u1, u2]) => setOut({ primed: true, u1, u2 }));
    }
    if (st && st.public && st.public.cmd === 'checkCache') {
      setOut({ checked: true, c101: LyraWidget.media.url(101, 'view'), c102: LyraWidget.media.url(102, 'view'), focusedId: document.activeElement && document.activeElement.id });
    }
    if (st && st.public && st.public.cmd === 'slow102') {
      LyraWidget.media.get(102, { size: 'thumb' }).then((u) => setOut({ slow102: u }), (e) => setOut({ slow102Err: e && e.code }));
    }
    if (st && st.public && st.public.cmd === 'burst') {
      const ids = [];
      for (let i = 1; i <= 12; i++) ids.push(200 + i);
      // Include duplicates for dedupe check
      const ps = ids.concat([201, 202, 203]).map((id) => LyraWidget.media.get(id, { size: 'thumb' }));
      Promise.all(ps).then((urls) => setOut({ burstDone: true, count: urls.filter((x) => typeof x === 'string' && x.startsWith('blob:null/')).length }));
    }
    if (st && st.public && st.public.cmd === 'overflow') {
      const ps = [];
      for (let i = 1; i <= 40; i++) {
        ps.push(LyraWidget.media.get(300 + i, { size: 'thumb' }).then(() => 'ok', (e) => (e && e.code) || 'err'));
      }
      Promise.all(ps).then((res) => setOut({ overflowDone: true, busyCount: res.filter((x) => x === 'busy').length, okCount: res.filter((x) => x === 'ok').length }));
    }
    if (st && st.public && st.public.cmd === 'guestFetch') {
      Promise.all([LyraWidget.media.list(), LyraWidget.media.get(101, { size: 'thumb' })])
        .then(([list, u]) => setOut({ guestDone: true, list, u }));
    }
    if (st && st.public && st.public.cmd === 'listNow') {
      LyraWidget.media.list().then((list) => setOut({ listNowDone: true, listIds: list.map((x) => x.id) }),
                                   (e) => setOut({ listNowErr: e && e.code }));
    }
  });
</script></body></html>"""


REMOTE_PROBE_HTML = """<!doctype html><html><head><title>Remote Probe</title></head><body>
<pre id="out">init</pre>
<script>
  const res = {
    mediaFeat: LyraWidget.features.media,
    hasMediaObj: LyraWidget.media !== undefined,
  };
  document.getElementById('out').textContent = JSON.stringify(res);
  LyraWidget.onState(() => LyraWidget.saveLocal(res));
</script></body></html>"""


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task382FrontendE2E(unittest.TestCase):
  def setUp(self):
    self.home = board.SeededBoard()
    self.addCleanup(self.home.close)
    self.home.seed()
    self.broker = MediaBrokerState()
    self.proxy = MediaProxy(self.home, self.broker, browser_auth=False)
    self.addCleanup(self.proxy.close)
    self.conv = self.home.task_conv
    convs = self.home.owner.call('GET', '/api/v1/conversations')['conversations']
    self.other_conv = next(cv['id'] for cv in convs if cv['id'] != self.conv)

  def send_widget(self, html, title='Media Widget', mode='live', public=None):
    handle = 'dario' if mode == 'live' else 'gem'
    body = {'html': html, 'mode': mode, 'title': title, 'summary': f'Summary for {title}.', 'height_hint': 160}
    if mode == 'live':
      body['public'] = {} if public is None else public
    return self.home.agents[handle].call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def patch_public(self, mid, rev, public):
    return self.home.agents['dario'].call('PATCH', f'/api/v1/messages/{mid}/widget', {
      'expected_rev': rev, 'public': public,
    })

  def open_page(self, width=1440, height=900, base=None, cookie=None, cache_disabled=False, block_idle_prefetch=False):
    c = Chrome().open_page(width, height, mobile=width < 640)
    self.addCleanup(c.close)
    if cache_disabled:
      c.send('Network.enable')
      c.send('Network.setCacheDisabled', {'cacheDisabled': True})
    if block_idle_prefetch:
      c.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.requestIdleCallback = () => 0;'})
    c.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = [];
      window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    if cookie:
      name, _, value = cookie.partition('=')
      c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.navigate((base or self.proxy.base) + '/')
    c.wait_for('!!S.board', timeout=12)
    return c

  def open_conv(self, c, cid=None):
    target = self.conv if cid is None else cid
    c.eval(f'openConv({target}, {{ user: true }}), true')
    c.wait_for(f'S.conv && S.conv.id === {target} && S.msgsConvId === {target}', timeout=10)

  def card_sel(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def wait_ready(self, c, mid):
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.dataset.state === "ready"', timeout=12)

  BTN_COORDS = {
    'btn-run': (44, 18),
    'btn-open': (124, 18),
    'btn-open-bad': (204, 18),
    'btn-open-gal': (284, 18),
  }

  def read_frame_out(self, c, mid):
    val = c.eval(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.local || null')
    return val if isinstance(val, dict) else {}

  def wait_frame_out(self, c, mid, pred, timeout=12):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
      last = self.read_frame_out(c, mid)
      if pred(last):
        return last
      time.sleep(0.08)
    raise AssertionError(f'timed out waiting for frame out; last={last}')

  def click_in_frame(self, c, mid, btn_id):
    sel = json.dumps(self.card_sel(mid) + ' iframe')
    c.eval(f'document.querySelector({sel}).scrollIntoView({{block: "center"}}), true')
    c.eval('new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 120))))')
    fr = c.eval(f'(() => {{ const r = document.querySelector({sel}).getBoundingClientRect(); return [r.left, r.top]; }})()')
    dx, dy = self.BTN_COORDS[btn_id]
    x, y = fr[0] + dx, fr[1] + dy
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})

  def assert_clean_page(self, c):
    res = c.eval('({ errs: window.__errs || [], csp: window.__csp || [] })')
    self.assertEqual(res['errs'], [], f'uncaught JS errors: {res["errs"]}')
    self.assertEqual(res['csp'], [], f'host CSP violations: {res["csp"]}')

  def test_static_and_live_media_get_url_list_and_csp_isolation(self):
    # Static widget
    msg_s = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='Static Media', mode='static')
    mid_s = msg_s['id']
    self.broker.bind(mid_s, [
      {'id': 101, 'filename': 'fig1.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'fig2.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)
    self.broker.set_override(mid_s, 999002, status=403, mime='application/json', body=b'{"error":"forbidden"}')
    self.broker.set_override(mid_s, 999003, status=200, mime='image/svg+xml', body=b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    self.broker.set_override(mid_s, 999004, status=200, mime='text/html', body=b'<h1>nope</h1>')
    self.broker.set_override(mid_s, 999005, status=200, mime='image/png', body=b'x', content_length=11 * 1024 * 1024)

    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid_s)
    self.click_in_frame(c, mid_s, 'btn-run')
    res = self.wait_frame_out(c, mid_s, lambda d: d.get('done') is True)
    self.assertTrue(res['featMedia'])
    self.assertTrue(res['frozen'])
    self.assertEqual([x['id'] for x in res['list']], [101, 102])
    self.assertEqual(res['list'][0]['filename'], 'fig1.png')
    self.assertNotIn('url', res['list'][0])
    self.assertTrue(res['tUrl'].startswith('blob:null/'))
    self.assertTrue(res['vUrl'].startswith('blob:null/'))
    self.assertNotEqual(res['tUrl'], res['vUrl'])
    self.assertEqual(res['tDims'], {'ok': True, 'w': 40, 'h': 24})
    self.assertEqual(res['vDims'], {'ok': True, 'w': 120, 'h': 80})
    self.assertTrue(res['syncTMatch'])
    self.assertTrue(res['syncVMatch'])
    self.assertIsNone(res['afterRevT'])
    self.assertTrue(res['afterRevVMatch'])
    self.assertEqual(res['nulls'], [None, None, None, None, None, None])
    self.assertEqual(res['badSizeCode'], 'bad_size')
    self.assertTrue(res['directFetchBlocked'])
    self.assertEqual(res['noGestureCode'], 'no_gesture')
    # Verify exact query params (?thumb=1 and ?view=1, no passive=1 for Owner)
    get_reqs = [r for r in self.broker.requests if r['kind'] == 'get' and r['mid'] == mid_s and r['aid'] == 101]
    self.assertEqual({r['variant'] for r in get_reqs}, {'thumb', 'view'})
    self.assertTrue(all(not r['passive'] for r in get_reqs))
    self.assert_clean_page(c)

  def test_remote_org_fail_closed(self):
    c = self.open_page()
    self.open_conv(c)
    sha = hashlib.sha256(REMOTE_PROBE_HTML.encode('utf-8')).hexdigest()
    c.eval(f"""(async () => {{
      const ui = await ensureWidgets();
      const host = document.createElement('div');
      host.id = 'qa-remote-host';
      document.getElementById('messages').append(host);
      const slot = document.createElement('div');
      host.append(slot);
      const html = {json.dumps(REMOTE_PROBE_HTML)};
      const sha = {json.dumps(sha)};
      ui.mount(slot, {{
        id: 88001, conversation_id: 1, body: '',
        widget: {{ mode: 'static', rev: 1, bundle_sha256: sha, title: 'Remote Probe', summary: 'Remote', height_hint: 120 }},
      }}, {{
        scope: 'remote:testorg', remote: true, orgName: 'Remote Org', convId: 1, viewerId: 1,
        api: async (_m, path) => {{
          if (path.includes('/widget/bundle')) return {{ sha256: sha, html }};
          return {{ rev: 1, mode: 'static', bundle_sha256: sha, title: 'Remote Probe', summary: 'Remote', ended: false, public: {{}}, private: null, viewer: {{ id: 1, display_name: 'Owner', kind: 'owner' }} }};
        }},
      }});
      return true;
    }})()""")
    # Click "Run widget" on remote trust gate
    c.wait_for('!!document.querySelector(\'.lw-card[data-widget-mid="88001"] .lw-run\')', timeout=8)
    c.eval('document.querySelector(\'.lw-card[data-widget-mid="88001"] .lw-run\').click(), true')
    self.wait_ready(c, 88001)
    out = self.wait_frame_out(c, 88001, lambda d: 'mediaFeat' in d)
    self.assertEqual(out, {'mediaFeat': False, 'hasMediaObj': False})
    self.assert_clean_page(c)

  def test_concurrency_cap_4_queue_32_dedupe_and_teardown_abort(self):
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='Conc Widget', mode='live')
    mid = msg['id']
    items = [{'id': 200 + i, 'filename': f'f{i}.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG} for i in range(1, 13)]
    items += [{'id': 300 + i, 'filename': f'q{i}.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG} for i in range(1, 41)]
    self.broker.bind(mid, items, rev=1)
    self.broker.delay_sec = 0.08

    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid)

    # Burst of 12 unique + 3 duplicate requests -> max_in_flight <= 4, exactly 12 server GETs (deduped!)
    self.patch_public(mid, 1, {'cmd': 'burst'})
    res = self.wait_frame_out(c, mid, lambda d: d.get('burstDone') is True, timeout=15)
    self.assertEqual(res['count'], 15)
    self.assertLessEqual(self.broker.max_in_flight, 4, f'peak concurrency exceeded 4: {self.broker.max_in_flight}')
    burst_gets = [r for r in self.broker.requests if r['kind'] == 'get' and r['mid'] == mid and 201 <= r['aid'] <= 212]
    self.assertEqual(len(burst_gets), 12, f'duplicates must coalesce; got {len(burst_gets)} requests')

    # Queue overflow: 40 simultaneous slow requests -> 4 active + 32 queued + 4 busy rejections
    self.broker.delay_sec = 0.25
    self.patch_public(mid, 2, {'cmd': 'overflow'})
    res_ov = self.wait_frame_out(c, mid, lambda d: d.get('overflowDone') is True, timeout=20)
    self.assertEqual(res_ov['busyCount'], 4, f'expected 4 busy rejections past 4+32 cap: {res_ov}')
    self.assertEqual(res_ov['okCount'], 36)
    self.assertLessEqual(self.broker.max_in_flight, 4)

    # Teardown aborts in-flight slow fetch cleanly (zero console errors)
    gate = threading.Event()
    self.broker.gate_event = gate
    self.broker.delay_sec = 0.0
    self.patch_public(mid, 3, {'cmd': 'slow102'})
    deadline = time.time() + 5
    while time.time() < deadline and self.broker.in_flight == 0:
      time.sleep(0.03)
    # Trigger reload while fetch is stalled -> teardownFrame aborts active AbortController
    reload_sel = self.card_sel(mid) + ' .lw-tool[aria-label="Reload widget"]'
    c.eval(f'document.querySelector({json.dumps(reload_sel)}).click(), true')
    gate.set()
    self.broker.gate_event = None
    self.wait_ready(c, mid)
    self.assert_clean_page(c)

  def test_atrium_lifecycle_and_live_manifest_revocation(self):
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='Atrium Media', mode='live')
    mid = msg['id']
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'a.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'b.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)

    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid)

    # Prime both images into frame LRU
    self.patch_public(mid, 1, {'cmd': 'primeBoth'})
    primed = self.wait_frame_out(c, mid, lambda d: d.get('primed') is True)
    u101, u102 = primed['u1'], primed['u2']
    self.assertTrue(u101.startswith('blob:null/') and u102.startswith('blob:null/'))
    gets_before = len([r for r in self.broker.requests if r['kind'] == 'get' and r['mid'] == mid])

    # Float -> Minimize -> Switch chat -> Switch back -> Restore: frame + cache must survive with 0 reloads / 0 extra fetches!
    c.eval(f'document.querySelector({json.dumps(self.card_sel(mid) + " .lw-tool.float")}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-staged")', timeout=8)
    c.eval(f'widgetsUI.minimizeRuntime({mid}), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    self.open_conv(c, self.other_conv)
    self.open_conv(c, self.conv)
    c.eval(f'widgetsUI.restoreRuntime({mid}), true')
    c.wait_for(f'!document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)

    self.patch_public(mid, 2, {'cmd': 'checkCache'})
    chk = self.wait_frame_out(c, mid, lambda d: d.get('checked') is True)
    self.assertEqual(chk['loads'], 1, 'Atrium float/minimize/chat-switch must not reload iframe')
    self.assertEqual(chk['c101'], u101)
    self.assertEqual(chk['c102'], u102)
    self.assertEqual(len([r for r in self.broker.requests if r['kind'] == 'get' and r['mid'] == mid]), gets_before)

    # Open lightbox on 102 via real click inside floating widget, verify Escape closes ONLY lightbox (not floating widget!)
    self.click_in_frame(c, mid, 'btn-open-gal')
    c.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    self.assertIn(f'/api/v1/messages/{mid}/widget/media/102?view=1', c.eval('document.querySelector("#imgpop-dialog .lyra-imgpop-img").getAttribute("src")'))
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for('!document.querySelector("#imgpop-dialog[open]")', timeout=6)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-floating")'),
                    'Escape on #imgpop-dialog must keep Floating Atrium widget open')
    # Re-open lightbox on 102 before live revoke test
    self.click_in_frame(c, mid, 'btn-open-gal')
    c.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)

    # Start a slow fetch for 102 thumb while removing 102 via live PATCH + SSE media_ids:[101]!
    gate = threading.Event()
    self.broker.gate_event = gate
    self.patch_public(mid, 3, {'cmd': 'slow102'})
    deadline = time.time() + 5
    while time.time() < deadline and self.broker.in_flight == 0:
      time.sleep(0.03)

    # Unbind 102 -> update broker + live PATCH emits widget SSE with media_ids: [101]
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'a.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=5)
    self.patch_public(mid, 4, {'cmd': 'revoked102'})

    # Lightbox showing removed ID 102 MUST close immediately!
    c.wait_for('!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    gate.set()
    self.broker.gate_event = None
    # Pending fetch for 102 must resolve null (discarded!), and frame LRU must have evicted 102 while keeping 101!
    self.patch_public(mid, 5, {'cmd': 'checkCache'})
    after = self.wait_frame_out(c, mid, lambda d: d.get('checked') is True and d.get('c102') is None)
    self.assertEqual(after['c101'], u101, 'retained ID 101 must remain cached')
    self.assertIsNone(after['c102'], 'removed ID 102 must be evicted from frame LRU')
    self.assert_clean_page(c)

  def test_native_lightbox_escape_focus_gallery_and_guest_rules(self):
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='Lightbox Media', mode='live')
    mid = msg['id']
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'fig1.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'fig2.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)

    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid)

    # Unbound ID click rejects not_found and never opens #imgpop-dialog
    self.click_in_frame(c, mid, 'btn-open-bad')
    bad = self.wait_frame_out(c, mid, lambda d: 'badOpenErr' in d)
    self.assertEqual(bad['badOpenErr'], 'not_found')
    self.assertFalse(c.eval('!!document.querySelector("#imgpop-dialog[open]")'))

    # Expand widget into Full View (top-layer popover), then open lightbox from inside iframe!
    expand_sel = self.card_sel(mid) + ' .lw-tool[aria-label="Open full view"]'
    c.eval(f'document.querySelector({json.dumps(expand_sel)}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-expanded")', timeout=8)
    self.click_in_frame(c, mid, 'btn-open')
    c.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    pop_info = c.eval("""(() => {
      const dlg = document.getElementById('imgpop-dialog');
      const img = dlg.querySelector('.lyra-imgpop-img');
      const a = dlg.querySelector('.lyra-imgpop-bar a');
      const pos = dlg.querySelector('.lyra-imgpop-pos');
      return { src: img.getAttribute('src'), alt: img.getAttribute('alt'), href: a.getAttribute('href'), openHidden: a.hidden, pos: pos.textContent };
    })()""")
    # Arbitrary evil src/href stripped; unbound 999999 stripped -> 2-item gallery
    self.assertEqual(pop_info['src'], f'/api/v1/messages/{mid}/widget/media/101?view=1')
    self.assertEqual(pop_info['alt'], 'Custom Fig 1')
    self.assertEqual(pop_info['href'], f'/api/v1/messages/{mid}/widget/media/101')
    self.assertFalse(pop_info['openHidden'])
    self.assertEqual(pop_info['pos'], '1 / 2')

    # Keyboard nav ArrowRight -> 2 / 2
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'ArrowRight', 'code': 'ArrowRight', 'windowsVirtualKeyCode': 39})
    c.wait_for('document.querySelector("#imgpop-dialog .lyra-imgpop-pos")?.textContent === "2 / 2"', timeout=6)
    self.assertEqual(c.eval('document.querySelector("#imgpop-dialog .lyra-imgpop-img").getAttribute("src")'), f'/api/v1/messages/{mid}/widget/media/102?view=1')

    # Pressing Escape MUST close ONLY #imgpop-dialog, keep Full View OPEN, and restore focus to #btn-open inside iframe!
    c.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Escape', 'code': 'Escape', 'windowsVirtualKeyCode': 27})
    c.wait_for('!document.querySelector("#imgpop-dialog[open]")', timeout=6)
    self.assertTrue(c.eval(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-expanded")'),
                    'Escape on #imgpop-dialog must leave Full View open')
    c.wait_for(f'document.activeElement === document.querySelector({json.dumps(self.card_sel(mid) + " iframe")})', timeout=6)
    refoc = self.wait_frame_out(c, mid, lambda d: d.get('refocused', 0) >= 2 and d.get('activeId') == 'btn-open', timeout=6)
    self.assertEqual(refoc['activeId'], 'btn-open')
    self.assert_clean_page(c)

    # Guest shell: passive=1 on media fetches, href:false hides Open Original link in #imgpop-dialog
    auth_proxy = MediaProxy(self.home, self.broker, browser_auth=True)
    self.addCleanup(auth_proxy.close)
    guests = self.home.seed_guests()['people']
    alice_http, _ = guests['alice']
    auth_proxy.guest_cookies.add(alice_http.cookie)

    cg = Chrome().open_page(1440, 900)
    self.addCleanup(cg.close)
    cg.send('Page.addScriptToEvaluateOnNewDocument', {'source': """
      window.__errs = []; window.__csp = [];
      window.addEventListener('error', (e) => window.__errs.push(String(e.message || e.error || e)));
      window.addEventListener('unhandledrejection', (e) => window.__errs.push(String(e.reason || e)));
      document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));
    """})
    name, _, val = alice_http.cookie.partition('=')
    cg.send('Network.setCookie', {'name': name, 'value': val, 'domain': '127.0.0.1', 'path': '/'})
    cg.navigate(auth_proxy.base + '/guest')
    cg.wait_for('!!S.board && S.role === "guest"', timeout=12)
    self.open_conv(cg)
    self.wait_ready(cg, mid)

    self.patch_public(mid, 1, {'cmd': 'guestFetch'})
    gr = self.wait_frame_out(cg, mid, lambda d: d.get('guestDone') is True)
    self.assertTrue(gr['u'].startswith('blob:null/'))
    self.assertEqual(gr['list'][0]['filename'], 'image.png')
    guest_gets = [r for r in self.broker.requests if r['kind'] == 'get' and r['mid'] == mid and r['guest']]
    self.assertTrue(guest_gets and all(r['passive'] for r in guest_gets), f'Guest media fetches must send passive=1: {guest_gets}')

    # Guest opens lightbox -> ?view=1&passive=1, Open Original anchor HIDDEN with no href
    self.click_in_frame(cg, mid, 'btn-open')
    cg.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    gpop = cg.eval("""(() => {
      const dlg = document.getElementById('imgpop-dialog');
      const img = dlg.querySelector('.lyra-imgpop-img');
      const a = dlg.querySelector('.lyra-imgpop-bar a');
      return { src: img.getAttribute('src'), href: a.getAttribute('href'), openHidden: a.hidden };
    })()""")
    self.assertEqual(gpop['src'], f'/api/v1/messages/{mid}/widget/media/101?view=1&passive=1')
    self.assertTrue(gpop['openHidden'], 'Guest lightbox must hide Open Original anchor')
    self.assertIsNone(gpop['href'], 'Guest lightbox must not set href on Open Original anchor')
    self.assert_clean_page(cg)

  def test_r2_p2_1_delayed_manifest_never_returns_removed_ids(self):
    # P2-1: delayed GET /widget/media returning an older rev after SSE unbind must never return removed IDs.
    self.broker.omit_state_media = True
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='R2 P2-1 Manifest', mode='live', public={'cmd': 'listNow'})
    mid = msg['id']
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'keep.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'drop.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)
    list_gate = threading.Event()
    list_started = threading.Event()
    self.broker.list_gate = list_gate
    self.broker.list_started = list_started

    c = self.open_page()
    self.open_conv(c)
    self.wait_ready(c, mid)
    self.assertTrue(list_started.wait(timeout=8.0), 'expected GET /widget/media #1 to pause on list_gate at rev 1')

    # While GET /widget/media #1 holds stale rev 1 [101, 102], unbind 102 and bump to rev 2 via live PATCH + SSE!
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'keep.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=2)
    self.patch_public(mid, 1, {'cmd': 'rev2'})
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.mediaRev >= 2', timeout=8)

    # Release delayed GET /widget/media #1 (which returns stale rev 1 [101, 102]).
    list_gate.set()
    res = self.wait_frame_out(c, mid, lambda d: d.get('listNowDone') is True, timeout=10)
    self.assertEqual(res['listIds'], [101], f'stale rev 1 manifest leaked removed ID: {res}')
    list_reqs = [r for r in self.broker.requests if r['kind'] == 'list' and r['mid'] == mid]
    self.assertGreaterEqual(len(list_reqs), 2, f'expected host to reject stale rev 1 and re-fetch rev 2: {list_reqs}')
    self.assertEqual(list_reqs[0]['rev'], 1)
    self.assertEqual(list_reqs[-1]['rev'], 2)
    self.assert_clean_page(c)

  def test_r2_p2_2_minimize_and_restore_race_on_pending_media_open(self):
    # P2-2: pending media.open() during delayed loadImgPop() must reject cleanly on minimize
    # AND must NOT open a stale pre-minimize lightbox even if restored before imgpop finishes loading.
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='R2 P2-2 MinRestore', mode='live')
    mid = msg['id']
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'a.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'b.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)

    # Sub-case A: minimize while imgpop.js is delayed -> Promise rejects 'minimized', lightbox never opens.
    ig1 = threading.Event()
    self.addCleanup(ig1.set)
    ist1 = threading.Event()
    self.broker.imgpop_gate = ig1
    self.broker.imgpop_started = ist1
    c1 = self.open_page(cache_disabled=True, block_idle_prefetch=True)
    self.open_conv(c1)
    self.wait_ready(c1, mid)
    c1.eval(f'document.querySelector({json.dumps(self.card_sel(mid) + " .lw-tool.float")}).click(), true')
    c1.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-staged")', timeout=8)
    self.click_in_frame(c1, mid, 'btn-open')
    c1.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.pendingOpens?.size === 1', timeout=6)
    self.assertTrue(ist1.wait(timeout=8.0), 'expected /static/imgpop.js to enter gate')
    c1.eval(f'widgetsUI.minimizeRuntime({mid}), true')
    c1.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    err_min = self.wait_frame_out(c1, mid, lambda d: 'openErr' in d, timeout=8)
    self.assertEqual(err_min['openErr'], 'minimized')
    ig1.set()
    c1.wait_for('!!window.LyraImgPop', timeout=8)
    time.sleep(0.15)
    self.assertFalse(c1.eval('!!document.querySelector("#imgpop-dialog[open]")'), 'minimized widget must not pop lightbox')
    self.assert_clean_page(c1)

    # Sub-case B: minimize THEN restore BEFORE imgpop.js finishes loading -> stale pre-minimize open MUST NOT fire!
    ig2 = threading.Event()
    self.addCleanup(ig2.set)
    ist2 = threading.Event()
    self.broker.imgpop_gate = ig2
    self.broker.imgpop_started = ist2
    c2 = self.open_page(cache_disabled=True, block_idle_prefetch=True)
    self.open_conv(c2)
    self.wait_ready(c2, mid)
    c2.eval(f'document.querySelector({json.dumps(self.card_sel(mid) + " .lw-tool.float")}).click(), true')
    c2.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-staged")', timeout=8)
    self.click_in_frame(c2, mid, 'btn-open')
    c2.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.pendingOpens?.size === 1', timeout=6)
    self.assertTrue(ist2.wait(timeout=8.0), 'expected /static/imgpop.js to enter gate (sub-case B)')
    c2.eval(f'widgetsUI.minimizeRuntime({mid}); widgetsUI.restoreRuntime({mid}); true')
    c2.wait_for(f'!document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-minimized")', timeout=8)
    err_b = self.wait_frame_out(c2, mid, lambda d: 'openErr' in d, timeout=8)
    self.assertIn(err_b['openErr'], ('minimized', 'cancelled'))
    ig2.set()
    c2.wait_for('!!window.LyraImgPop', timeout=8)
    time.sleep(0.15)
    self.assertFalse(c2.eval('!!document.querySelector("#imgpop-dialog[open]")'),
                     'minimize->restore before loadImgPop completes must not pop stale lightbox')
    # Fresh click after restore MUST succeed normally.
    self.click_in_frame(c2, mid, 'btn-open')
    c2.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    self.assert_clean_page(c2)

  def test_r2_p2_3_inline_tab_switch_race_on_pending_media_open(self):
    # P2-3: inline (!W.staged) media.open() during delayed load followed by leave() / tab switch to Projects
    # must reject cleanly, must NOT open #imgpop-dialog, and must NOT steal focus from Projects;
    # while floating staged Atrium widgets still open across tab switches.
    msg = self.send_widget(MEDIA_PROBE_WIDGET_HTML, title='R2 P2-3 TabSwitch', mode='live')
    mid = msg['id']
    self.broker.bind(mid, [
      {'id': 101, 'filename': 'a.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
      {'id': 102, 'filename': 'b.png', 'mime_type': 'image/png', 'thumb': THUMB_PNG, 'view': VIEW_PNG, 'orig': ORIG_PNG},
    ], rev=1)

    # Sub-case A: leave() while inline frame is still mounted -> iframe Promise rejects 'cancelled', no popup on load.
    ig1 = threading.Event()
    self.addCleanup(ig1.set)
    ist1 = threading.Event()
    self.broker.imgpop_gate = ig1
    self.broker.imgpop_started = ist1
    c1 = self.open_page(cache_disabled=True, block_idle_prefetch=True)
    self.open_conv(c1)
    self.wait_ready(c1, mid)
    self.click_in_frame(c1, mid, 'btn-open')
    c1.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.pendingOpens?.size === 1', timeout=6)
    self.assertTrue(ist1.wait(timeout=8.0), 'expected /static/imgpop.js to enter gate (sub-case A)')
    c1.eval('widgetsUI.leave(), true')
    err_leave = self.wait_frame_out(c1, mid, lambda d: 'openErr' in d, timeout=8)
    self.assertEqual(err_leave['openErr'], 'cancelled')
    ig1.set()
    c1.wait_for('!!window.LyraImgPop', timeout=8)
    time.sleep(0.15)
    self.assertFalse(c1.eval('!!document.querySelector("#imgpop-dialog[open]")'),
                     'cancelled inline media.open() must not pop after imgpop finishes loading')
    self.assert_clean_page(c1)

    # Sub-case B: real tab switch to Projects while imgpop.js is gated -> no popup over Projects, no focus theft.
    ig = threading.Event()
    self.addCleanup(ig.set)
    ist = threading.Event()
    self.broker.imgpop_gate = ig
    self.broker.imgpop_started = ist
    c = self.open_page(cache_disabled=True, block_idle_prefetch=True)
    self.open_conv(c)
    self.wait_ready(c, mid)

    self.click_in_frame(c, mid, 'btn-open')
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.pendingOpens?.size === 1', timeout=6)
    self.assertTrue(ist.wait(timeout=8.0), 'expected /static/imgpop.js to enter gate (sub-case B)')
    c.eval("""(() => {
      const btn = document.querySelector('button[data-tab="projects"]');
      btn.click();
      btn.focus();
      return true;
    })()""")
    c.wait_for('document.querySelector("#pane-projects") && !document.querySelector("#pane-projects").hidden', timeout=8)
    c.wait_for(f'(document.querySelector({json.dumps(self.card_sel(mid))})?._lw?.pendingOpens?.size || 0) === 0', timeout=6)

    # Release imgpop.js -> lightbox MUST NOT pop over Projects, focus MUST stay on Projects tab button
    ig.set()
    c.wait_for('!!window.LyraImgPop', timeout=8)
    time.sleep(0.15)
    self.assertFalse(c.eval('!!document.querySelector("#imgpop-dialog[open]")'),
                     'inline media.open() after tab switch must not open #imgpop-dialog over Projects')
    self.assertEqual(c.eval('document.activeElement?.dataset?.tab || ""'), 'projects',
                     'cancelled inline media.open() must not steal focus from Projects')

    # Positive control: switch back to Chats, float into Atrium, switch to Projects -> floating widget STILL opens lightbox!
    c.eval('document.querySelector(\'button[data-tab="chats"]\').click(), true')
    self.wait_ready(c, mid)
    c.eval(f'document.querySelector({json.dumps(self.card_sel(mid) + " .lw-tool.float")}).click(), true')
    c.wait_for(f'document.querySelector({json.dumps(self.card_sel(mid))})?.classList.contains("is-staged")', timeout=8)
    c.eval('document.querySelector(\'button[data-tab="projects"]\').click(), true')
    c.wait_for('!document.querySelector("#pane-projects").hidden', timeout=8)
    self.click_in_frame(c, mid, 'btn-open')
    c.wait_for('!!document.querySelector("#imgpop-dialog[open]")', timeout=8)
    self.assert_clean_page(c)


if __name__ == '__main__':
  unittest.main()
