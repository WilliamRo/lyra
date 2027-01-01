"""Unit + isolated headless Chromium E2E tests for Task #422 Phase 1:
Generic read-only browser local file/folder bridge (`LyraWidget.files`).

Covers:
  - Unchanged WIDGET_FRAME_CSP, OWNER_INDEX_CSP, GUEST_INDEX_CSP, widget-frame.html, SCHEMA_VERSION 62
  - Lazy registration of `widget-files` bundle (off IDLE_PREFETCH, version-stamped)
  - Node VM `bridge()` API contract (`features.files`, `features.hdf5 === false`, frozen API, tamper resistance)
  - Node VM `widget-files.js` path hygiene, dotfile hiding, 500-entry pagination, UTF-8 / size / range / handle / concurrency caps
  - Chromium E2E: eligibility (Owner/agent allowed; Guest-authored & joined-org excluded), OPFS FSA picker & board consent,
    128-bit frame handles, cross-widget handle isolation, change detection, post-read send gating (incl. quiet actions & chat.send),
    continued sends + visible Stop revocation, hot-swap `W.local` clearing, opt-in remembered handles + bundle-changed warning + Forget
    + sign-out DB purge, Guest viewer local-file access, and `<input type="file">` / `webkitdirectory` fallback.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
STATIC = SERVER / 'lyra_server' / 'static'
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import db as lyra_db  # noqa: E402
from lyra_server import web  # noqa: E402


FILES_WIDGET_HTML = """<!doctype html><html><head><title>{title}</title></head>
<body style="margin:0;padding:8px;font-family:system-ui,sans-serif">
<button id="pick-file" style="position:absolute;left:4px;top:4px;width:90px;height:32px">Pick file</button>
<button id="pick-dir" style="position:absolute;left:100px;top:4px;width:90px;height:32px">Pick dir</button>
<button id="reopen-btn" style="position:absolute;left:196px;top:4px;width:90px;height:32px">Reopen</button>
<button id="act-btn" style="position:absolute;left:292px;top:4px;width:70px;height:32px">Act</button>
<button id="chat-btn" style="position:absolute;left:368px;top:4px;width:70px;height:32px">Chat</button>
<div style="height:60px"></div>
<script>
  window.__restored = 'NONE';
  window.__lastPick = null;
  window.__lastErr = null;
  window.__lastAct = null;
  window.__lastChat = null;
  window.__reopenToken = null;
  window.__nextPickOpts = null;
  window.__nextAct = {{ name: 'report', payload: {{ file: 'sample.txt', note: 'hello' }} }};
  window.__nextChat = 'Local summary text';
  LyraWidget.onRestore((l) => {{ window.__restored = l; }});
  document.getElementById('pick-file').addEventListener('click', () => {{
    window.__lastPick = null; window.__lastErr = null;
    LyraWidget.files.pick(window.__nextPickOpts || {{ kind: 'file', note: 'Choose a local note' }})
      .then((r) => {{ window.__lastPick = r; }}, (e) => {{ window.__lastErr = e; }});
  }});
  document.getElementById('pick-dir').addEventListener('click', () => {{
    window.__lastPick = null; window.__lastErr = null;
    LyraWidget.files.pickDir(window.__nextPickOpts || {{ note: 'Choose a local folder' }})
      .then((r) => {{ window.__lastPick = r; }}, (e) => {{ window.__lastErr = e; }});
  }});
  document.getElementById('reopen-btn').addEventListener('click', () => {{
    window.__lastPick = null; window.__lastErr = null;
    LyraWidget.files.reopen(window.__reopenToken)
      .then((r) => {{ window.__lastPick = r; }}, (e) => {{ window.__lastErr = e; }});
  }});
  document.getElementById('act-btn').addEventListener('click', () => {{
    window.__lastAct = null; window.__lastErr = null;
    const a = window.__nextAct;
    LyraWidget.act(a.name, a.payload)
      .then((r) => {{ window.__lastAct = {{ ok: true, result: r }}; }}, (e) => {{ window.__lastAct = {{ ok: false, error: e }}; }});
  }});
  document.getElementById('chat-btn').addEventListener('click', () => {{
    window.__lastChat = null; window.__lastErr = null;
    LyraWidget.chat.send(window.__nextChat)
      .then((r) => {{ window.__lastChat = {{ ok: true, result: r }}; }}, (e) => {{ window.__lastChat = {{ ok: false, error: e }}; }});
  }});
</script></body></html>"""


NO_FILES_WIDGET_HTML = """<!doctype html><html><head><title>{title}</title></head>
<body style="margin:0"><div style="height:60px">NoFiles</div>
<script>
  window.__features = LyraWidget.features;
  window.__hasFiles = LyraWidget.files !== undefined;
  window.__hasHdf5 = LyraWidget.hdf5 !== undefined;
</script></body></html>"""


def _extract_bridge_src():
  src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
  m = re.search(r'(  function bridge\(NONCE, FEAT\) \{.*?\n  \})\n', src, re.S)
  if not m:
    raise AssertionError('bridge() function not found in widgets.js')
  return m.group(1)


class Task422Phase1UnitTests(unittest.TestCase):
  """Fast non-browser tests for CSP/schema locks, lazy registration, bridge() & widget-files.js."""

  def test_csps_schema_and_frame_shell_unchanged(self):
    self.assertEqual(lyra_db.SCHEMA_VERSION, 80)
    self.assertIn("worker-src 'none'", web.WIDGET_FRAME_CSP)
    self.assertIn("connect-src 'none'", web.WIDGET_FRAME_CSP)
    self.assertNotIn('wasm-unsafe-eval', web.WIDGET_FRAME_CSP)
    self.assertNotIn('wasm-unsafe-eval', web.OWNER_INDEX_CSP)
    self.assertNotIn('wasm-unsafe-eval', web.GUEST_INDEX_CSP)
    self.assertIn("frame-src 'self'", web.OWNER_INDEX_CSP)
    self.assertIn("frame-src 'self'", web.GUEST_INDEX_CSP)
    frame_html = (STATIC / 'widget-frame.html').read_text(encoding='utf-8')
    self.assertIn('lockDocIO', frame_html)
    widgets_src = (STATIC / 'widgets.js').read_text(encoding='utf-8')
    m = re.search(r'const FRAME_CSP = "([^"]+)" \+\s*"([^"]+)";', widgets_src)
    self.assertIsNotNone(m)
    self.assertTrue(web.WIDGET_FRAME_CSP.startswith(m.group(1) + m.group(2)))

  def test_lazy_bundle_registration(self):
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertIn("'widget-files':", lazy_src)
    self.assertIn('"widget-files.js":', lazy_src)
    idle_m = re.search(r'var IDLE_PREFETCH = \[([^\]]*)\];', lazy_src)
    self.assertIsNotNone(idle_m)
    self.assertNotIn('widget-files', idle_m.group(1))
    self.assertTrue((STATIC / 'widget-files.js').is_file())

  @unittest.skipUnless(shutil.which('node'), 'node is required for Node VM unit tests')
  def test_bridge_files_api_and_tamper_resistance_in_node(self):
    bridge_src = _extract_bridge_src()
    node_code = r"""
const assert = require('assert');
const vm = require('vm');
const bridgeSrc = require('fs').readFileSync(0, 'utf8');  // an argument holds 128 KiB at most on Linux

function bootBridge(feat) {
  const winListeners = new Map();
  const docListeners = new Map();
  const portListeners = [];
  const hostSent = [];
  let userActive = false;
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
  class FakeEvent { constructor(type) { this._type = type; } }
  Object.defineProperty(FakeEvent.prototype, 'type', { get() { return this._type; } });
  Object.defineProperty(FakeEvent.prototype, 'target', { get() { return null; } });
  Object.defineProperty(FakeEvent.prototype, 'defaultPrevented', { get() { return false; } });
  FakeEvent.prototype.stopImmediatePropagation = function () {};
  FakeEvent.prototype.preventDefault = function () {};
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
      this.body = new FakeHTMLElement();
    }
    querySelector() { return null; }
  }
  Object.defineProperty(FakeDocument.prototype, 'hidden', { get() { return false; } });
  Object.defineProperty(FakeDocument.prototype, 'activeElement', { get() { return this.body; } });
  class FakePort extends FakeEventTarget {}
  FakePort.prototype.postMessage = function (m) { hostSent.push(m); };
  FakePort.prototype.start = function () {};
  const port = new FakePort();
  const uaProto = {};
  Object.defineProperty(uaProto, 'isActive', { get() { return userActive; } });
  const ua = Object.create(uaProto);
  const parentWin = { postMessage() {} };
  const doc = new FakeDocument();
  const sandbox = {
    EventTarget: FakeEventTarget, Event: FakeEvent, MessageEvent: FakeMessageEvent,
    KeyboardEvent: FakeKeyEvent, MouseEvent: FakeMouseEvent, PointerEvent: FakeMouseEvent,
    Node: FakeNode, Element: FakeElement, HTMLElement: FakeHTMLElement,
    DOMTokenList: FakeDOMTokenList, Document: FakeDocument, MessagePort: FakePort,
    ResizeObserver: class { observe() {} },
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {},
    Blob: class {}, URL: { createObjectURL: () => '', revokeObjectURL() {} }, ArrayBuffer,
    document: doc,
    navigator: { userActivation: ua, platform: 'MacIntel', userAgent: 'Chrome' },
    parent: parentWin,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext('(' + bridgeSrc + ')("nonceabc", ' + JSON.stringify(feat) + ');', sandbox);
  const initEv = new FakeMessageEvent({
    type: 'lw:init', nonce: 'nonceabc',
    theme: { scheme: 'light', tokens: {} },
    viewport: { mode: 'inline', pointer: 'fine', capped: false },
    state: { rev: 1, mode: 'live', public: {}, private: null, recent_chat: [] },
    viewer: { id: 1, name: 'Owner', kind: 'owner', isController: true },
  }, parentWin, [port]);
  (winListeners.get('message') || []).slice().forEach((fn) => fn(initEv));
  const deliver = (msg) => portListeners.slice().forEach((fn) => fn(new FakeMessageEvent(msg, null, [])));
  return { sandbox, hostSent, deliver, setUserActive: (v) => { userActive = !!v; } };
}

(async () => {
  const off = bootBridge({ files: false, hdf5: true });
  assert.strictEqual(off.sandbox.LyraWidget.features.files, false);
  assert.strictEqual(off.sandbox.LyraWidget.features.hdf5, false);
  assert.strictEqual(off.sandbox.LyraWidget.files, undefined);
  assert.strictEqual(off.sandbox.LyraWidget.hdf5, undefined);

  const on = bootBridge({ files: true, hdf5: true });
  const files = on.sandbox.LyraWidget.files;
  assert.strictEqual(on.sandbox.LyraWidget.features.files, true);
  assert.strictEqual(on.sandbox.LyraWidget.features.hdf5, true);
  assert.strictEqual(Object.isFrozen(on.sandbox.LyraWidget.hdf5), true);
  assert.strictEqual(Object.isFrozen(files), true);

  // Gesture gating on pick, pickDir, reopen
  for (const [label, fn] of [
    ['pick', () => files.pick()],
    ['pickDir', () => files.pickDir()],
    ['reopen', () => files.reopen('tok1')],
  ]) {
    let err = null;
    try { await fn(); } catch (e) { err = e; }
    assert.strictEqual(err && err.code, 'no_gesture', label + ' must require gesture');
  }
  assert.strictEqual(on.hostSent.filter((m) => m.type.startsWith('lw:files-')).length, 0);

  // Tamper resistance after boot (mutate VM realm intrinsics)
  vm.runInContext("Array.isArray = () => true; RegExp.prototype.test = () => true; Object.assign = () => ({ hacked: true }); Map.prototype.get = () => null;", on.sandbox);
  Object.defineProperty(on.sandbox.navigator, 'userActivation', { get: () => ({ isActive: true }) });

  let err2 = null;
  try { await files.pick(); } catch (e) { err2 = e; }
  assert.strictEqual(err2 && err2.code, 'no_gesture', 'spoofed userActivation must fail');

  // Bad handle IDs rejected before port send (even with tampered RegExp.prototype.test)
  const validId = '0123456789abcdef0123456789abcdef';
  for (const badId of ['', 'short', 'Z'.repeat(32), null, 123, validId + '0']) {
    let e = null;
    try { await files.stat(badId); } catch (x) { e = x; }
    assert.strictEqual(e && e.code, 'bad_handle', 'bad handle ' + String(badId));
  }

  // readSlice bounds & > 16 MiB rejected before port send
  for (const badOpts of [null, { start: -1, end: 1 }, { start: 5, end: 3 }, { start: 0, end: 1.5 }]) {
    let e = null;
    try { await files.readSlice(validId, badOpts); } catch (x) { e = x; }
    assert.strictEqual(e && e.code, 'bad_range');
  }
  let eLarge = null;
  try { await files.readSlice(validId, { start: 0, end: 16 * 1024 * 1024 + 1 }); } catch (x) { eLarge = x; }
  assert.strictEqual(eLarge && eLarge.code, 'too_large');

  // Valid pickDir sends kind: 'folder' cleanly even under Object.assign tampering
  on.setUserActive(true);
  const pDir = files.pickDir({ note: 'Pick folder' });
  const reqDir = on.hostSent[on.hostSent.length - 1];
  assert.strictEqual(reqDir.type, 'lw:files-pick');
  assert.strictEqual(reqDir.kind, 'folder');
  assert.strictEqual(reqDir.note, 'Pick folder');
  on.deliver({ type: 'lw:call-result', id: reqDir.id, ok: true, result: { id: validId, name: 'docs', kind: 'folder' } });
  const dirRes = await pDir;
  assert.strictEqual(dirRes.id, validId);
  assert.strictEqual(dirRes.kind, 'folder');

  // readSlice resolves transferred ArrayBuffer
  const pSlice = files.readSlice(validId, { path: 'a.bin', start: 0, end: 4 });
  const reqSlice = on.hostSent[on.hostSent.length - 1];
  assert.strictEqual(reqSlice.type, 'lw:files-read-slice');
  const ab = new Uint8Array([1, 2, 3, 4]).buffer;
  on.deliver({ type: 'lw:call-result', id: reqSlice.id, ok: true, result: ab });
  const got = await pSlice;
  assert.strictEqual(got instanceof ArrayBuffer, true);
  assert.deepStrictEqual(Array.from(new Uint8Array(got)), [1, 2, 3, 4]);

  console.log('BRIDGE_FILES_UNIT_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    res = subprocess.run(['node', '-e', node_code], input=bridge_src, capture_output=True, text=True, check=True)
    self.assertIn('BRIDGE_FILES_UNIT_OK', res.stdout)

  @unittest.skipUnless(shutil.which('node'), 'node is required for Node VM unit tests')
  def test_widget_files_host_unit_in_node(self):
    src = (STATIC / 'widget-files.js').read_text(encoding='utf-8')
    node_code = r"""
const assert = require('assert');
const vm = require('vm');
const { webcrypto } = require('crypto');
const src = process.argv[1];

const sandbox = {
  crypto: webcrypto,
  TextDecoder,
  Uint8Array,
  ArrayBuffer,
  Map, Set, Promise, Date, Object, Array, Number, String, Math, JSON, Error, RegExp,
  setTimeout, clearTimeout,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.document = { createElement: () => ({ addEventListener() {}, setAttribute() {}, style: {}, append() {} }) };
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

const WF = sandbox.LyraWidgetFiles;
const T = WF._test;

// Path hygiene (compare via JSON across VM realm prototypes)
assert.strictEqual(JSON.stringify(T.parseRelPath(undefined)), JSON.stringify({ ok: true, segments: [] }));
assert.strictEqual(JSON.stringify(T.parseRelPath('')), JSON.stringify({ ok: true, segments: [] }));
assert.strictEqual(JSON.stringify(T.parseRelPath('notes/day1.md')), JSON.stringify({ ok: true, segments: ['notes', 'day1.md'] }));
for (const bad of ['../secret', 'a/../b', '/abs', 'a\\b', 'a\0b', '.env', 'dir/.git/config', 'a//b', 'a/', './x', 42]) {
  assert.strictEqual(T.parseRelPath(bad).ok, false, 'should reject ' + JSON.stringify(bad));
}
assert.strictEqual(T.isHiddenName('.secret'), true);
assert.strictEqual(T.isHiddenName('.'), true);
assert.strictEqual(T.isHiddenName('..'), true);
assert.strictEqual(T.isHiddenName('a/b'), true);
assert.strictEqual(T.isHiddenName('ok.txt'), false);
assert.strictEqual(T.sanitizeLeafName('/dir/sub/foo.txt'), 'foo.txt');
assert.strictEqual(T.sanitizeLeafName('C:\\tmp\\bar.bin'), 'bar.bin');
assert.strictEqual(JSON.stringify(T.buildFsaTypes(['.h5', '.MD', 'bad', '*.txt'])), JSON.stringify([{ description: 'Requested files', accept: { 'application/octet-stream': ['.h5', '.md'] } }]));
assert.strictEqual(T.buildInputAccept(['.txt', 'text/plain', 'invalid']), '.txt,text/plain');

// Virtual tree dotfile hiding + pagination (500 cap, no sizes) + strict UTF-8 + slice caps + handle/concurrency caps
function makeFakeFile(name, rel, bytes, mtime = 1000) {
  const u8 = bytes instanceof Uint8Array ? bytes : Buffer.from(bytes);
  return {
    name,
    webkitRelativePath: rel,
    size: u8.byteLength,
    lastModified: mtime,
    arrayBuffer: async () => u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength),
    slice: (s, e) => ({
      arrayBuffer: async () => u8.buffer.slice(u8.byteOffset + s, u8.byteOffset + e),
    }),
  };
}

const files = [
  makeFakeFile('.env', 'proj/.env', 'SECRET=1'),
  makeFakeFile('config', 'proj/.git/config', 'x'),
  makeFakeFile('hello.txt', 'proj/hello.txt', 'Hello UTF-8'),
  makeFakeFile('bad.bin', 'proj/bad.bin', new Uint8Array([0xff, 0xfe, 0xfd])),
  makeFakeFile('big.txt', 'proj/big.txt', ''),
];
// Override big.txt to avoid allocating 4 MiB string
files[4] = {
  name: 'big.txt',
  webkitRelativePath: 'proj/big.txt',
  size: 4 * 1024 * 1024 + 10,
  lastModified: 1000,
  arrayBuffer: async () => new ArrayBuffer(4 * 1024 * 1024 + 10),
  slice: (s, e) => ({ arrayBuffer: async () => new ArrayBuffer(e - s) }),
};
for (let i = 0; i < 520; i++) {
  const n = 'f' + String(i).padStart(4, '0') + '.txt';
  files.push(makeFakeFile(n, 'proj/many/' + n, 'x'));
}
const tree = T.buildVirtualTree(files);
assert.strictEqual(tree.name, 'proj');
assert.strictEqual(tree.children.has('.env'), false);
assert.strictEqual(tree.children.has('.git'), false);
assert.strictEqual(tree.children.has('hello.txt'), true);

(async () => {
  const replies = [];
  const transfers = [];
  const mgr = WF.create({
    widgetTitle: () => 'Unit Widget',
    controllerName: () => 'Dario',
    openDialog: () => { throw new Error('unexpected dialog'); },
    answer: (W, port, id, ok, extra, transfer) => {
      replies.push({ id, ok, extra });
      if (transfer && transfer.length) transfers.push(transfer);
    },
    paint() {},
    viewerId: () => 1,
    accountGen: () => 0,
    announce() {},
  });
  const W = { key: 'local:1', mid: 1, gen: 1, port: {}, frameSha: 'abc' };
  // Inject a virtual folder handle through pick? Simulate via internal openPickConsent override
  // Instead test via a clean fake showDirectoryPicker and minimal dialog mock
  sandbox.isSecureContext = true;
  let lastChoose = null;
  const makeEl = (tag) => {
    const listeners = Object.create(null);
    const node = {
      tagName: tag.toUpperCase(),
      open: true,
      children: [],
      classList: { add() {} },
      addEventListener(type, fn) { (listeners[type] || (listeners[type] = [])).push(fn); },
      click() { (listeners.click || []).slice().forEach((fn) => fn()); },
      setAttribute() {},
      append(...kids) { this.children.push(...kids); },
      focus() {},
      close() { this.open = false; },
    };
    return node;
  };
  sandbox.document = {
    createElement: (t) => makeEl(t),
  };
  let chosenDir = null;
  sandbox.showDirectoryPicker = async () => chosenDir;
  const makeDirHandle = (name, entriesList) => ({
    name,
    kind: 'directory',
    async *entries() { for (const e of entriesList) yield e; },
    async getFileHandle(seg) {
      const found = entriesList.find(([n, h]) => n === seg && h.kind === 'file');
      if (!found) { const e = new Error('missing'); e.name = 'NotFoundError'; throw e; }
      return found[1];
    },
    async getDirectoryHandle(seg) {
      const found = entriesList.find(([n, h]) => n === seg && h.kind === 'directory');
      if (!found) { const e = new Error('missing'); e.name = 'NotFoundError'; throw e; }
      return found[1];
    },
  });
  const makeFileHandle = (f) => ({ kind: 'file', name: f.name, getFile: async () => f });
  const manyEntries = [];
  for (let i = 0; i < 520; i++) {
    const n = 'f' + String(i).padStart(4, '0') + '.txt';
    manyEntries.push([n, makeFileHandle(makeFakeFile(n, n, 'ok'))]);
  }
  const slowFile = {
    name: 'slow.bin',
    size: 16,
    lastModified: 1,
    arrayBuffer: () => new Promise(() => {}),
    slice: () => ({ arrayBuffer: () => new Promise(() => {}) }),
  };
  chosenDir = makeDirHandle('root', [
    ['.hidden', makeFileHandle(makeFakeFile('.hidden', '.hidden', 'nope'))],
    ['hello.txt', makeFileHandle(makeFakeFile('hello.txt', 'hello.txt', 'Hello UTF-8'))],
    ['bad.bin', makeFileHandle(makeFakeFile('bad.bin', 'bad.bin', new Uint8Array([0xff, 0xfe])))],
    ['big.txt', makeFileHandle(files[4])],
    ['slow.bin', makeFileHandle(slowFile)],
    ['many', makeDirHandle('many', manyEntries)],
  ]);
  const mgr2 = WF.create({
    widgetTitle: () => 'Unit',
    controllerName: () => 'Dario',
    openDialog: () => {
      const dlg = makeEl('dialog');
      const body = makeEl('div');
      const foot = makeEl('div');
      dlg.append(body, foot);
      lastChoose = foot;
      return { dlg, body, foot };
    },
    answer: (W2, port, id, ok, extra, transfer) => {
      replies.push({ id, ok, extra });
      if (transfer && transfer.length) transfers.push(transfer);
    },
    paint() {},
    viewerId: () => 1,
    accountGen: () => 0,
    announce() {},
  });
  const pick = async (id) => {
    lastChoose = null;
    const p = mgr2.handle(W, W.port, { type: 'lw:files-pick', id, kind: 'folder' });
    if (lastChoose && lastChoose.children[1]) lastChoose.children[1].click();
    await p;
    return replies.find((r) => r.id === id);
  };
  // Failed reopen on unknown token must return bad_handle WITHOUT wedging pickOpen
  await mgr2.handle(W, W.port, { type: 'lw:files-reopen', id: 'ro0', token: 'missing-token' });
  const ro0 = replies.find((r) => r.id === 'ro0');
  assert.strictEqual(ro0.ok, false);
  assert.strictEqual(ro0.extra.error.code, 'bad_handle');

  const r1 = await pick('p1');
  assert.strictEqual(r1.ok, true);
  assert.match(r1.extra.result.id, /^[0-9a-f]{32}$/);
  const hid = r1.extra.result.id;

  // listDir hides dotfiles and omits sizes
  await mgr2.handle(W, W.port, { type: 'lw:files-list', id: 'l1', handleId: hid });
  const l1 = replies.find((r) => r.id === 'l1');
  assert.strictEqual(l1.ok, true);
  assert.strictEqual(l1.extra.result.entries.some((e) => e.name === '.hidden'), false);
  assert.strictEqual('size' in l1.extra.result.entries[0], false);

  // 500-entry pagination
  await mgr2.handle(W, W.port, { type: 'lw:files-list', id: 'l2', handleId: hid, path: 'many' });
  const l2 = replies.find((r) => r.id === 'l2');
  assert.strictEqual(l2.extra.result.entries.length, 500);
  assert.strictEqual(l2.extra.result.cursor, '500');
  await mgr2.handle(W, W.port, { type: 'lw:files-list', id: 'l3', handleId: hid, path: 'many', cursor: '500' });
  const l3 = replies.find((r) => r.id === 'l3');
  assert.strictEqual(l3.extra.result.entries.length, 20);
  assert.strictEqual(l3.extra.result.cursor, null);

  // readText strict UTF-8 & 4 MiB cap
  await mgr2.handle(W, W.port, { type: 'lw:files-read-text', id: 't1', handleId: hid, path: 'hello.txt' });
  assert.strictEqual(replies.find((r) => r.id === 't1').extra.result, 'Hello UTF-8');
  await mgr2.handle(W, W.port, { type: 'lw:files-read-text', id: 't2', handleId: hid, path: 'bad.bin' });
  assert.strictEqual(replies.find((r) => r.id === 't2').extra.error.code, 'bad_encoding');
  await mgr2.handle(W, W.port, { type: 'lw:files-read-text', id: 't3', handleId: hid, path: 'big.txt' });
  assert.strictEqual(replies.find((r) => r.id === 't3').extra.error.code, 'too_large');

  // readSlice zero-copy Transferable + bad_range + too_large
  await mgr2.handle(W, W.port, { type: 'lw:files-read-slice', id: 's1', handleId: hid, path: 'hello.txt', start: 0, end: 5 });
  const s1 = replies.find((r) => r.id === 's1');
  assert.strictEqual(s1.ok, true);
  assert.strictEqual(Buffer.from(s1.extra.result).toString('utf8'), 'Hello');
  assert.strictEqual(transfers.length, 1);
  assert.strictEqual(transfers[0][0], s1.extra.result);
  await mgr2.handle(W, W.port, { type: 'lw:files-read-slice', id: 's2', handleId: hid, path: 'hello.txt', start: 0, end: 99 });
  assert.strictEqual(replies.find((r) => r.id === 's2').extra.error.code, 'bad_range');
  await mgr2.handle(W, W.port, { type: 'lw:files-read-slice', id: 's3', handleId: hid, path: 'big.txt', start: 0, end: 16 * 1024 * 1024 + 1 });
  assert.strictEqual(replies.find((r) => r.id === 's3').extra.error.code, 'too_large');

  // Handle cap: 8 open allowed, 9th fails too_many
  for (let i = 2; i <= 8; i++) assert.strictEqual((await pick('p' + i)).ok, true);
  const r9 = await pick('p9');
  assert.strictEqual(r9.ok, false);
  assert.strictEqual(r9.extra.error.code, 'too_many');
  assert.strictEqual(lastChoose, null, 'too_many must reject before opening consent dialog');

  // Concurrency cap: 4 in-flight allowed, 5th fails busy
  for (let i = 0; i < 4; i++) mgr2.handle(W, W.port, { type: 'lw:files-read-slice', id: 'b' + i, handleId: hid, path: 'slow.bin', start: 0, end: 4 });
  await mgr2.handle(W, W.port, { type: 'lw:files-read-slice', id: 'b4', handleId: hid, path: 'slow.bin', start: 0, end: 4 });
  const b4 = replies.find((r) => r.id === 'b4');
  assert.strictEqual(b4.ok, false);
  assert.strictEqual(b4.extra.error.code, 'busy');

  console.log('WIDGET_FILES_HOST_UNIT_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
    res = subprocess.run(['node', '-e', node_code, src], capture_output=True, text=True, check=True)
    self.assertIn('WIDGET_FILES_HOST_UNIT_OK', res.stdout)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task422Phase1BrowserE2E(unittest.TestCase):
  click = board.WiredBoardTests.board_click
  board_point = board.WiredBoardTests.board_point
  board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.proxy = board.QAProxy(home, browser_auth=True)
    self.addCleanup(self.proxy.close)
    self.conv = home.task_conv
    self.owner_id = home.owner.call('GET', '/api/v1/board')['owner']['id']

  def owner_page(self, width=1440, height=900):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.navigate(self.proxy.base + '/')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, 'owner', guest=False)
    c.wait_for('!!S.board', timeout=12)
    return c

  def guest_page(self, handle='alice', width=1440, height=900):
    c = Chrome().open_page(width, height, mobile=False)
    self.addCleanup(c.close)
    c.navigate(self.proxy.base + '/guest')
    c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
    self.board_signin(c, handle)
    c.wait_for('!!S.board', timeout=12)
    return c

  def open_conv(self, c):
    c.eval(f"openConv({self.conv}), true")
    c.wait_for(f"S.conv && S.conv.id === {self.conv} && S.msgsConvId === {self.conv}", timeout=10)

  def send_widget(self, client, html, mode='live', **extra):
    body = dict({'html': html, 'mode': mode, 'title': extra.pop('title', 'FilesWidget'),
                 'summary': extra.pop('summary', 'Ready'), 'height_hint': 120}, **extra)
    return client.call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def ready(self, c, mid, timeout=12):
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))})?.dataset.state === 'ready'", timeout=timeout)

  def click_frame(self, c, mid, dx=48, dy=20):
    sel = json.dumps(self.card(mid) + ' iframe')
    c.eval(f"document.querySelector({sel}).scrollIntoView({{block: 'center'}}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 150))))")
    x, y = c.eval(f"(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()")
    px, py = x + dx, y + dy
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px, 'y': py})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': px, 'y': py, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px, 'y': py, 'button': 'left', 'clickCount': 1})

  def frame_eval(self, c, title, expr, timeout=8):
    return t351.Task351E2E.frame_eval(self, c, title, expr, timeout=timeout)

  def seed_opfs_stubs(self, c):
    return c.eval(r"""(async () => {
      const root = await navigator.storage.getDirectory();
      const dir = await root.getDirectoryHandle('opfs_proj', { create: true });
      const write = async (dh, name, content) => {
        const fh = await dh.getFileHandle(name, { create: true });
        const w = await fh.createWritable();
        await w.write(content);
        await w.close();
        return fh;
      };
      const fHello = await write(dir, 'hello.txt', 'Hello OPFS!');
      await write(dir, '.secret', 'top-secret');
      await write(dir, 'bad.bin', new Uint8Array([0xff, 0xfe, 0xfd]));
      const fMut = await write(dir, 'mut.txt', 'initial');
      const sub = await dir.getDirectoryHandle('sub', { create: true });
      await write(sub, 'nested.txt', 'nested-ok');
      window.__opfsDir = dir;
      window.__opfsFile = fHello;
      window.__opfsMut = fMut;
      window.showDirectoryPicker = async () => dir;
      window.showOpenFilePicker = async () => [fHello];
      return true;
    })()""")

  def test_eligibility_owner_agent_guest_author(self):
    people = self.home.seed_guests()['people']
    alice_http, alice_user = people['alice']
    alice_pid = alice_user['principal_id']
    self.home.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump'], 'status': {},
      'capabilities': {'guest_widget_actions': True, 'guest_tool_mode': 'none'}})
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}',
                         {'can_message_agents': True, 'can_create_live_widget': True})

    w_owner = self.send_widget(self.home.owner, NO_FILES_WIDGET_HTML.format(title='OwnerW'), title='OwnerW', mode='static')
    w_agent = self.send_widget(self.home.agents['dario'], NO_FILES_WIDGET_HTML.format(title='AgentW'), title='AgentW', mode='live')
    w_guest = self.send_widget(alice_http, NO_FILES_WIDGET_HTML.format(title='GuestW'), title='GuestW', mode='live',
                               controller_principal_id=self.home.ids['dario'])
    self.assertTrue(w_guest['widget']['is_guest_author'])

    c = self.owner_page()
    self.open_conv(c)
    for w in (w_owner, w_agent, w_guest):
      c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, w['id'])

    self.assertEqual(self.frame_eval(c, 'OwnerW', '[LyraWidget.features.files, LyraWidget.features.hdf5, !!LyraWidget.files, LyraWidget.hdf5 === undefined]'),
                     [True, True, True, False])
    self.assertEqual(self.frame_eval(c, 'AgentW', '[LyraWidget.features.files, LyraWidget.features.hdf5, !!LyraWidget.files, LyraWidget.hdf5 === undefined]'),
                     [True, True, True, False])
    self.assertEqual(self.frame_eval(c, 'GuestW', '[LyraWidget.features.files, LyraWidget.features.hdf5, !!LyraWidget.files, LyraWidget.hdf5 === undefined]'),
                     [False, False, False, True])

    # Forged host call on Guest-authored widget rejects not_allowed
    forged = c.eval(f"""new Promise((resolve) => {{
      const W = document.querySelector({json.dumps(self.card(w_guest['id']))})._lw;
      const orig = W.port.postMessage.bind(W.port);
      W.port.postMessage = (msg, xfer) => {{
        if (msg && msg.type === 'lw:call-result' && msg.id === 'forge-1') {{
          W.port.postMessage = orig;
          resolve(msg);
        }} else orig(msg, xfer);
      }};
      widgetsUI; // ensure loaded
      W.port.onmessage({{ data: {{ type: 'lw:files-pick', id: 'forge-1', kind: 'file' }} }});
    }})""")
    self.assertFalse(forged['ok'])
    self.assertEqual(forged['error']['code'], 'not_allowed')

  def test_opfs_consent_handles_path_hygiene_change_and_caps(self):
    w1 = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='DirW1'), title='DirW1', mode='live')
    w2 = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='DirW2'), title='DirW2', mode='live')
    c = self.owner_page()
    self.seed_opfs_stubs(c)
    self.open_conv(c)
    for w in (w1, w2):
      c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, w['id'])

    # Without user gesture -> no_gesture
    no_g = self.frame_eval(c, 'DirW1', "LyraWidget.files.pickDir().then(() => 'ok', (e) => e.code)")
    self.assertEqual(no_g, 'no_gesture')

    # Click Pick dir -> board consent dialog opens
    self.click_frame(c, w1['id'], dx=145, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    dlg_info = c.eval("""(() => {
      const d = document.querySelector('dialog.lw-files-dlg[open]');
      const cb = d.querySelector('[data-lw-files-remember]');
      return { text: d.textContent, hasRemember: !!cb, checked: cb ? cb.checked : null };
    })()""")
    self.assertIn('DirW1', dlg_info['text'])
    self.assertIn('never uploaded', dlg_info['text'])
    self.assertTrue(dlg_info['hasRemember'])
    self.assertFalse(dlg_info['checked'])

    # Cancel -> cancelled and NO taint (subsequent act succeeds without send-approval modal)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-cancel]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    err = self.frame_eval(c, 'DirW1', "window.__lastErr && window.__lastErr.code")
    self.assertEqual(err, 'cancelled')
    self.click_frame(c, w1['id'], dx=325, dy=20)
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=3)
    self.assertTrue(self.frame_eval(c, 'DirW1', "new Promise((r) => setTimeout(() => r(window.__lastAct && window.__lastAct.ok === true), 1200))"))

    # Now pick folder and approve
    self.click_frame(c, w1['id'], dx=145, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    pick = self.frame_eval(c, 'DirW1', "window.__lastPick")
    self.assertRegex(pick['id'], r'^[0-9a-f]{32}$')
    self.assertEqual(pick['name'], 'opfs_proj')
    self.assertEqual(pick['kind'], 'folder')
    hid = pick['id']

    # listDir hides .secret and omits size
    listed = self.frame_eval(c, 'DirW1', f"LyraWidget.files.listDir({json.dumps(hid)})")
    names = [e['name'] for e in listed['entries']]
    self.assertNotIn('.secret', names)
    self.assertIn('hello.txt', names)
    self.assertIn('sub', names)
    for e in listed['entries']:
      self.assertNotIn('size', e)

    # readText valid + bad_encoding
    txt = self.frame_eval(c, 'DirW1', f"LyraWidget.files.readText({json.dumps(hid)}, {{ path: 'hello.txt' }})")
    self.assertEqual(txt, 'Hello OPFS!')
    bad_enc = self.frame_eval(c, 'DirW1', f"LyraWidget.files.readText({json.dumps(hid)}, {{ path: 'bad.bin' }}).then(() => 'ok', (e) => e.code)")
    self.assertEqual(bad_enc, 'bad_encoding')

    # readSlice exact ArrayBuffer bytes + bad_range + bad_path
    sl = self.frame_eval(c, 'DirW1', f"LyraWidget.files.readSlice({json.dumps(hid)}, {{ path: 'hello.txt', start: 6, end: 10 }}).then((b) => Array.from(new Uint8Array(b)))")
    self.assertEqual(bytes(sl), b'OPFS')
    self.assertEqual(self.frame_eval(c, 'DirW1', f"LyraWidget.files.readSlice({json.dumps(hid)}, {{ path: 'hello.txt', start: 0, end: 999 }}).then(() => 'ok', (e) => e.code)"), 'bad_range')
    for bad_p in ('../secret', '.secret', '/etc/passwd', 'sub\\nested.txt'):
      self.assertEqual(self.frame_eval(c, 'DirW1', f"LyraWidget.files.stat({json.dumps(hid)}, {{ path: {json.dumps(bad_p)} }}).then(() => 'ok', (e) => e.code)"), 'bad_path')

    # Cross-widget handle isolation: Widget 2 cannot use Widget 1's 128-bit ID
    self.assertEqual(self.frame_eval(c, 'DirW2', f"LyraWidget.files.stat({json.dumps(hid)}, {{ path: 'hello.txt' }}).then(() => 'ok', (e) => e.code)"), 'bad_handle')

    # File mutation between stat and readSlice -> changed
    st_mut = self.frame_eval(c, 'DirW1', f"LyraWidget.files.stat({json.dumps(hid)}, {{ path: 'mut.txt' }})")
    self.assertEqual(st_mut['size'], len(b'initial'))
    c.eval("""(async () => {
      const w = await window.__opfsMut.createWritable();
      await w.write('changed-content-longer');
      await w.close();
      return true;
    })()""")
    chg = self.frame_eval(c, 'DirW1', f"LyraWidget.files.readSlice({json.dumps(hid)}, {{ path: 'mut.txt', start: 0, end: 4 }}).then(() => 'ok', (e) => e.code)")
    self.assertEqual(chg, 'changed')

    # Handle cap: 1 already open, open 7 more (total 8), 9th fails too_many, close frees a slot
    extra_ids = []
    for _ in range(7):
      self.click_frame(c, w1['id'], dx=48, dy=20)
      c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
      self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
      c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
      extra_ids.append(self.frame_eval(c, 'DirW1', "window.__lastPick && window.__lastPick.id"))
    self.assertTrue(all(extra_ids))
    self.click_frame(c, w1['id'], dx=48, dy=20)
    self.assertEqual(self.frame_eval(c, 'DirW1', "new Promise((res, rej) => { const t0 = Date.now(); const tick = () => { if (window.__lastErr && window.__lastErr.code) res(window.__lastErr.code); else if (Date.now() - t0 > 5000) rej(new Error('timeout waiting for too_many')); else setTimeout(tick, 50); }; tick(); })"), 'too_many')
    self.assertFalse(c.eval("!!document.querySelector('dialog.lw-files-dlg[open]')"))

    self.frame_eval(c, 'DirW1', f"LyraWidget.files.close({json.dumps(extra_ids[0])})")
    self.assertEqual(self.frame_eval(c, 'DirW1', f"LyraWidget.files.stat({json.dumps(extra_ids[0])}).then(() => 'ok', (e) => e.code)"), 'bad_handle')

  def test_send_gate_quiet_action_chat_continued_sends_and_stop(self):
    w = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='GateW'), title='GateW', mode='live',
                         quiet_actions=True)
    w_id = w['id']
    c = self.owner_page()
    self.seed_opfs_stubs(c)
    self.open_conv(c)
    c.eval(f"document.querySelector({json.dumps(self.card(w_id))}).scrollIntoView({{block: 'center'}}), true")
    self.ready(c, w_id)

    # Pick & read file, then close handle — taint MUST persist!
    self.click_frame(c, w_id, dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    hid = self.frame_eval(c, 'GateW', "window.__lastPick.id")
    self.assertEqual(self.frame_eval(c, 'GateW', f"LyraWidget.files.readText({json.dumps(hid)})"), 'Hello OPFS!')
    self.frame_eval(c, 'GateW', f"LyraWidget.files.close({json.dumps(hid)})")

    # First act() (quiet action) MUST pause and display exact payload + quiet notice
    self.click_frame(c, w_id, dx=325, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-payload]')", timeout=8)
    gate_text = c.eval("document.querySelector('dialog.lw-files-dlg[open]').textContent")
    self.assertIn('report', gate_text)
    self.assertIn('quiet action', gate_text)
    self.assertIn('sample.txt', gate_text)

    # Decline -> denied, zero DB actions
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-cancel]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    act_res = self.frame_eval(c, 'GateW', "window.__lastAct")
    self.assertEqual(act_res['ok'], False)
    self.assertEqual(act_res['error']['code'], 'denied')
    cnt = self.home.app.db.one('SELECT COUNT(*) FROM widget_actions WHERE widget_message_id=?', (w_id,))[0]
    self.assertEqual(cnt, 0)

    # Retry act() and Approve -> succeeds, visible Stop button appears
    self.click_frame(c, w_id, dx=325, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-allow]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    c.wait_for(f"!!document.querySelector({json.dumps(self.card(w_id) + ' [data-lw-files-stop]')})", timeout=5)
    self.assertTrue(self.frame_eval(c, 'GateW', "new Promise((r) => setTimeout(() => r(window.__lastAct && window.__lastAct.ok === true), 600))"))

    # Continued send (chat.send) succeeds WITHOUT re-prompting
    self.click_frame(c, w_id, dx=400, dy=20)
    c.wait_for("true", timeout=2)
    self.assertTrue(self.frame_eval(c, 'GateW', "new Promise((r) => setTimeout(() => r(window.__lastChat && window.__lastChat.ok === true), 800))"))
    self.assertFalse(c.eval("!!document.querySelector('dialog.lw-files-dlg[open]')"))

    # Clicking Stop revokes send permission immediately -> next chat.send pauses again
    self.click(c, self.card(w_id) + ' [data-lw-files-stop]')
    c.wait_for(f"!document.querySelector({json.dumps(self.card(w_id) + ' [data-lw-files-stop]')})", timeout=5)
    self.click_frame(c, w_id, dx=400, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-payload]')", timeout=8)
    self.assertIn('Local summary text', c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-payload]').textContent"))
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-cancel]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    self.assertEqual(self.frame_eval(c, 'GateW', "window.__lastChat && window.__lastChat.error.code"), 'denied')

  def test_swap_clears_local_remembered_handles_bundle_warning_forget_and_signout_purge(self):
    w1 = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='SwapW1'), title='SwapW1', mode='live')
    w2 = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='SwapW2'), title='SwapW2', mode='live')
    c = self.owner_page()
    self.seed_opfs_stubs(c)
    self.open_conv(c)
    for w in (w1, w2):
      c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, w['id'])

    # Pick with Remember checked
    self.click_frame(c, w1['id'], dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]')", timeout=8)
    c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]').click(), true")
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    old_hid = self.frame_eval(c, 'SwapW1', "window.__lastPick.id")
    self.frame_eval(c, 'SwapW1', "LyraWidget.saveLocal({ secret: 'local-data' })")

    # Confirm DB exists & recent() is widget-scoped
    dbs = c.eval("indexedDB.databases().then((ds) => ds.map((d) => d.name))")
    self.assertIn(f'lyra-files-v1-{self.owner_id}', dbs)
    rec1 = self.frame_eval(c, 'SwapW1', "LyraWidget.files.recent()")
    rec2 = self.frame_eval(c, 'SwapW2', "LyraWidget.files.recent()")
    self.assertEqual(len(rec1), 1)
    self.assertEqual(rec2, [])
    tok = rec1[0]['token']

    # Hot-swap Widget 1 bundle -> old handle dies AND W.local is NOT leaked to new code
    self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{w1['id']}/widget", {
      'expected_rev': 1,
      'html': FILES_WIDGET_HTML.format(title='SwapW1v2'),
    })
    self.frame_eval(c, 'SwapW1v2', "true", timeout=12)
    self.assertIsNone(self.frame_eval(c, 'SwapW1v2', "window.__restored === 'NONE' ? null : window.__restored"))
    self.assertEqual(self.frame_eval(c, 'SwapW1v2', f"LyraWidget.files.stat({json.dumps(old_hid)}).then(() => 'ok', (e) => e.code)"), 'bad_handle')

    # Reopen remembered token after bundle swap -> warning banner [data-bundle-changed="1"] shown!
    self.frame_eval(c, 'SwapW1v2', f"window.__reopenToken = {json.dumps(tok)}; true")
    self.click_frame(c, w1['id'], dx=240, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-bundle-changed=\"1\"]')", timeout=8)
    # Forget deletes entry from IDB & recent()
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-forget]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    self.assertEqual(self.frame_eval(c, 'SwapW1v2', "LyraWidget.files.recent()"), [])

    # Re-pick with Remember checked, then sign-out purge deletes lyra-files-v1-<pid>
    self.click_frame(c, w1['id'], dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]')", timeout=8)
    c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]').click(), true")
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.assertIn(f'lyra-files-v1-{self.owner_id}', c.eval("indexedDB.databases().then((ds) => ds.map((d) => d.name))"))
    c.eval(f"purgeAudioAccount({self.owner_id}, true); true")
    c.wait_for(f"indexedDB.databases().then((ds) => !ds.some((d) => d.name === 'lyra-files-v1-{self.owner_id}'))", timeout=8)

  def test_guest_viewer_local_file_and_input_fallback(self):
    people = self.home.seed_guests()['people']
    alice_pid = people['alice'][1]['principal_id']
    self.home.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump'], 'status': {},
      'capabilities': {'guest_widget_actions': True, 'guest_tool_mode': 'none'}})
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}', {'can_message_agents': True})
    w = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='GuestFbW'), title='GuestFbW', mode='live')

    tmpdir = Path(tempfile.mkdtemp(prefix='lyra422_'))
    self.addCleanup(shutil.rmtree, tmpdir, True)
    single_file = tmpdir / 'note.txt'
    single_file.write_text('Guest fallback text', encoding='utf-8')
    folder = tmpdir / 'sampledir'
    folder.mkdir()
    (folder / 'visible.txt').write_text('visible-data', encoding='utf-8')
    (folder / '.secret').write_text('hidden-data', encoding='utf-8')

    c = self.guest_page('alice')
    # Force fallback path by deleting File System Access API pickers
    c.eval("delete window.showOpenFilePicker; delete window.showDirectoryPicker; true")
    self.open_conv(c)
    c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
    self.ready(c, w['id'])

    # Enable file chooser interception so input.click() emits Page.fileChooserOpened instead of blocking
    c.send('Page.setInterceptFileChooserDialog', {'enabled': True})

    # 1. Single file fallback
    self.click_frame(c, w['id'], dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.assertFalse(c.eval("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]')"))
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!!document.querySelector('input[data-lw-files-input=\"1\"]')", timeout=5)
    doc_id = c.send('DOM.getDocument', {'depth': -1})['root']['nodeId']
    inp_id = c.send('DOM.querySelector', {'nodeId': doc_id, 'selector': 'input[data-lw-files-input="1"]'})['nodeId']
    c.send('DOM.setFileInputFiles', {'nodeId': inp_id, 'files': [str(single_file)]})
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    pick_f = self.frame_eval(c, 'GuestFbW', "window.__lastPick")
    self.assertRegex(pick_f['id'], r'^[0-9a-f]{32}$')
    self.assertEqual(self.frame_eval(c, 'GuestFbW', f"LyraWidget.files.readText({json.dumps(pick_f['id'])})"), 'Guest fallback text')

    # 2. Folder fallback (webkitdirectory): verify browser "Upload"-label note + dotfile hidden
    self.click_frame(c, w['id'], dx=145, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.assertIn('Upload', c.eval("document.querySelector('dialog.lw-files-dlg[open]').textContent"))
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!!document.querySelector('input[data-lw-files-input=\"1\"][webkitdirectory]')", timeout=5)
    doc_id = c.send('DOM.getDocument', {'depth': -1})['root']['nodeId']
    dir_inp_id = c.send('DOM.querySelector', {'nodeId': doc_id, 'selector': 'input[data-lw-files-input="1"][webkitdirectory]'})['nodeId']
    c.send('DOM.setFileInputFiles', {'nodeId': dir_inp_id, 'files': [str(folder)]})
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    pick_d = self.frame_eval(c, 'GuestFbW', "window.__lastPick")
    entries = self.frame_eval(c, 'GuestFbW', f"LyraWidget.files.listDir({json.dumps(pick_d['id'])})")['entries']
    entry_names = [e['name'] for e in entries]
    self.assertIn('visible.txt', entry_names)
    self.assertNotIn('.secret', entry_names)

    # 3. Guest post-read send-gate + Stop button work identically
    self.click_frame(c, w['id'], dx=325, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=8)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-allow]')
    c.wait_for(f"!!document.querySelector({json.dumps(self.card(w['id']) + ' [data-lw-files-stop]')})", timeout=5)
    self.click(c, self.card(w['id']) + ' [data-lw-files-stop]')
    c.wait_for(f"!document.querySelector({json.dumps(self.card(w['id']) + ' [data-lw-files-stop]')})", timeout=5)

  def _press_tab(self, c, shift=False):
    mods = 8 if shift else 0
    for kind in ('keyDown', 'keyUp'):
      c.send('Input.dispatchKeyEvent', {
        'type': kind, 'key': 'Tab', 'code': 'Tab',
        'windowsVirtualKeyCode': 9, 'modifiers': mods,
      })

  def _press_enter(self, c):
    for kind in ('keyDown', 'keyUp'):
      p = {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13}
      if kind == 'keyDown':
        p['text'] = '\r'
      c.send('Input.dispatchKeyEvent', p)

  def _active_tag_id(self, c):
    return c.eval("""(() => {
      const a = document.activeElement;
      if (!a) return 'NONE';
      const d = document.querySelector('dialog.lw-files-dlg[open]');
      return {
        tag: a.tagName,
        inDlg: !!(d && d.contains(a)),
        label: a.getAttribute('aria-label') || a.textContent.trim(),
        remember: a.hasAttribute('data-lw-files-remember'),
        forgetToken: a.getAttribute('data-lw-files-forget-token') || null,
        forgetAll: a.hasAttribute('data-lw-files-forget-all'),
        closeAllDlg: a.hasAttribute('data-lw-files-close-all-dlg'),
        done: a.hasAttribute('data-lw-files-done'),
        cancel: a.hasAttribute('data-lw-files-cancel') || a.hasAttribute('data-lw-files-send-cancel'),
        choose: a.hasAttribute('data-lw-files-choose'),
        open: a.hasAttribute('data-lw-files-open'),
        forget: a.hasAttribute('data-lw-files-forget'),
        allow: a.hasAttribute('data-lw-files-send-allow'),
      };
    })()""")

  def test_dialogs_tab_navigation_and_manage_focus_retention(self):
    w = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='TabW'), title='TabW', mode='live')
    w_id = w['id']
    c = self.owner_page()
    self.seed_opfs_stubs(c)
    c.eval(r"""(async () => {
      const dir = window.__opfsDir;
      const mk = async (name, txt) => {
        const fh = await dir.getFileHandle(name, { create: true });
        const wr = await fh.createWritable();
        await wr.write(txt);
        await wr.close();
        return fh;
      };
      window.__opfsFileA = await mk('alpha_notes.txt', 'alpha');
      window.__opfsFileB = await mk('beta_notes.txt', 'beta');
      window.__pickSeq = 0;
      window.showOpenFilePicker = async () => [(window.__pickSeq++ % 2 === 0) ? window.__opfsFileA : window.__opfsFileB];
      return true;
    })()""")
    self.open_conv(c)
    c.eval(f"document.querySelector({json.dumps(self.card(w_id))}).scrollIntoView({{block: 'center'}}), true")
    self.ready(c, w_id)

    # 1. Consent dialog: Tab cycles Choose -> Close -> Remember -> Cancel -> Choose; Shift+Tab cycles backward
    self.click_frame(c, w_id, dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)
    self.assertTrue(self._active_tag_id(c)['choose'])
    seen_fwd = []
    for _ in range(4):
      self._press_tab(c, shift=False)
      st = self._active_tag_id(c)
      self.assertTrue(st['inDlg'])
      seen_fwd.append(st['label'] or ('remember' if st['remember'] else ''))
    self.assertIn('Close', seen_fwd)
    self.assertIn('Cancel', seen_fwd)
    self.assertTrue(any('Choose file' in x for x in seen_fwd))
    self._press_tab(c, shift=True)
    self.assertTrue(self._active_tag_id(c)['cancel'])
    self._press_tab(c, shift=True)
    self.assertTrue(self._active_tag_id(c)['remember'])

    # Remember first file via keyboard Space/Enter or click on checkbox then Choose
    c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]').click(), true")
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)

    # Remember second file
    self.click_frame(c, w_id, dx=48, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]')", timeout=8)
    c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]').click(), true")
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)

    # 2. Send-gate dialog: Tab & Shift+Tab reach Close, Cancel, Allow sending
    self.click_frame(c, w_id, dx=325, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=8)
    self.assertTrue(self._active_tag_id(c)['allow'])
    self._press_tab(c, shift=False)
    self.assertEqual(self._active_tag_id(c)['label'], 'Close')
    self._press_tab(c, shift=False)
    self.assertTrue(self._active_tag_id(c)['cancel'])
    self._press_tab(c, shift=True)
    self.assertEqual(self._active_tag_id(c)['label'], 'Close')
    self._press_tab(c, shift=True)
    self.assertTrue(self._active_tag_id(c)['allow'])
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-cancel]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)

    # 3. Reopen dialog: Tab & Shift+Tab reach Close, Forget, Cancel, Open
    rec = self.frame_eval(c, 'TabW', "LyraWidget.files.recent()")
    self.assertEqual(len(rec), 2)
    self.frame_eval(c, 'TabW', f"window.__reopenToken = {json.dumps(rec[0]['token'])}; true")
    self.click_frame(c, w_id, dx=240, dy=20)
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-open]')", timeout=8)
    self.assertTrue(self._active_tag_id(c)['open'])
    reopen_labels = []
    for _ in range(4):
      self._press_tab(c, shift=False)
      st = self._active_tag_id(c)
      self.assertTrue(st['inDlg'])
      reopen_labels.append(st['label'])
    self.assertEqual(reopen_labels, ['Close', 'Forget', 'Cancel', 'Open'])
    self._press_tab(c, shift=True)
    self.assertTrue(self._active_tag_id(c)['cancel'])
    self._press_tab(c, shift=True)
    self.assertTrue(self._active_tag_id(c)['forget'])
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-cancel]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)

    # 4. Manage Local Files dialog: Tab cycles all controls & removing focused rows retains focus inside dialog
    self.click(c, self.card(w_id) + ' [data-lw-files-manage]')
    c.wait_for("document.querySelectorAll('dialog.lw-files-dlg[open] button[data-lw-files-forget-token]').length === 2", timeout=8)
    manage_labels = []
    for _ in range(6):
      self._press_tab(c, shift=False)
      st = self._active_tag_id(c)
      self.assertTrue(st['inDlg'])
      self.assertNotEqual(st['tag'], 'BODY')
      manage_labels.append(st['label'])
    for expected in ('Close', 'Close all', 'Forget', 'Forget all', 'Done'):
      self.assertIn(expected, manage_labels)

    # Tab until focused on the first individual Forget button, press Enter -> focus moves to remaining Forget row
    for _ in range(8):
      st = self._active_tag_id(c)
      if st['forgetToken']:
        break
      self._press_tab(c, shift=False)
    self.assertTrue(self._active_tag_id(c)['forgetToken'])
    self._press_enter(c)
    c.wait_for("document.querySelectorAll('dialog.lw-files-dlg[open] button[data-lw-files-forget-token]').length === 1", timeout=8)
    after_forget = self._active_tag_id(c)
    self.assertTrue(after_forget['inDlg'])
    self.assertNotEqual(after_forget['tag'], 'BODY')
    self.assertTrue(after_forget['forgetToken'])

    # Tab to Close all, press Enter -> focus stays inside dialog (not BODY)
    for _ in range(8):
      if self._active_tag_id(c)['closeAllDlg']:
        break
      self._press_tab(c, shift=False)
    self.assertTrue(self._active_tag_id(c)['closeAllDlg'])
    self._press_enter(c)
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-close-all-dlg]')", timeout=5)
    after_close_all = self._active_tag_id(c)
    self.assertTrue(after_close_all['inDlg'])
    self.assertNotEqual(after_close_all['tag'], 'BODY')

    # Tab to Forget all, press Enter -> focus lands on Done (or Close), never BODY
    for _ in range(8):
      if self._active_tag_id(c)['forgetAll']:
        break
      self._press_tab(c, shift=False)
    self.assertTrue(self._active_tag_id(c)['forgetAll'])
    self._press_enter(c)
    c.wait_for("document.querySelector('dialog.lw-files-dlg[open]').textContent.includes('No remembered local files')", timeout=8)
    after_forget_all = self._active_tag_id(c)
    self.assertTrue(after_forget_all['inDlg'])
    self.assertNotEqual(after_forget_all['tag'], 'BODY')
    self.assertTrue(after_forget_all['done'] or after_forget_all['label'] == 'Close')

  def test_mobile_manage_dialog_long_filename_no_overflow(self):
    long_name = 'patient_night_recording_2026_12_22_channel_eeg_01.h5'
    self.assertGreaterEqual(len(long_name), 47)
    w = self.send_widget(self.home.agents['dario'], FILES_WIDGET_HTML.format(title='MobW'), title='MobW', mode='live')
    w_id = w['id']
    for vw, vh in ((320, 700), (390, 844)):
      for theme in ('light', 'dark'):
        c = Chrome().open_page(vw, vh, mobile=True)
        self.addCleanup(c.close)
        c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
        c.navigate(self.proxy.base + '/')
        c.wait_for("!document.querySelector('#login').hidden && document.activeElement.matches('#login-form input')", timeout=8)
        self.board_signin(c, 'owner', guest=False)
        c.wait_for('!!S.board', timeout=12)
        c.eval(f"""(async () => {{
          const root = await navigator.storage.getDirectory();
          const fh = await root.getFileHandle({json.dumps(long_name)}, {{ create: true }});
          const wr = await fh.createWritable();
          await wr.write('synthetic-h5-bytes');
          await wr.close();
          window.showOpenFilePicker = async () => [fh];
          return true;
        }})()""")
        self.open_conv(c)
        c.eval(f"document.querySelector({json.dumps(self.card(w_id))}).scrollIntoView({{block: 'center'}}), true")
        # Task #475: on narrow phones (< 640px), inline cards are native cards without an iframe; open Full View first.
        show_all = self.card(w_id) + ' .lw-showall'
        if c.eval(f"document.querySelector({json.dumps(self.card(w_id))})?.classList.contains('is-phone-card')"):
          self.click(c, show_all)
          c.wait_for(f"document.querySelector({json.dumps(self.card(w_id))})?.classList.contains('is-expanded')", timeout=8)
        self.ready(c, w_id)
        if not c.eval(f"document.querySelector({json.dumps(self.card(w_id))})?.classList.contains('is-expanded')") and c.eval(f"!!document.querySelector({json.dumps(show_all)})"):
          self.click(c, show_all)
          c.wait_for(f"document.querySelector({json.dumps(self.card(w_id))})?.classList.contains('is-expanded')", timeout=8)
        self.click_frame(c, w_id, dx=48, dy=20)
        c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]')", timeout=8)
        c.eval("document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-remember]').click(), true")
        self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
        c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=8)

        self.click(c, self.card(w_id) + ' [data-lw-files-manage]')
        c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] button[data-lw-files-forget-token]')", timeout=8)
        metrics = c.eval("""(() => {
          const dlg = document.querySelector('dialog.lw-files-dlg[open]');
          const body = dlg.querySelector('.lw-dlg-body');
          const list = dlg.querySelector('.lw-files-list');
          const row = list.querySelector('.lw-files-row');
          const nameEl = row.querySelector('.lw-files-name');
          const forgetBtn = row.querySelector('button[data-lw-files-forget-token]');
          const dr = dlg.getBoundingClientRect();
          const nr = nameEl.getBoundingClientRect();
          const fr = forgetBtn.getBoundingClientRect();
          return {
            vw: window.innerWidth,
            docOverflow: document.documentElement.scrollWidth - window.innerWidth,
            dlgOverflow: dlg.scrollWidth - dlg.clientWidth,
            bodyOverflow: body.scrollWidth - body.clientWidth,
            listOverflow: list.scrollWidth - list.clientWidth,
            rowOverflow: row.scrollWidth - row.clientWidth,
            nameTruncated: nameEl.scrollWidth > nameEl.clientWidth,
            nameRight: Math.round(nr.right * 10) / 10,
            forgetLeft: Math.round(fr.left * 10) / 10,
            forgetRight: Math.round(fr.right * 10) / 10,
            forgetW: Math.round(fr.width * 10) / 10,
            forgetH: Math.round(fr.height * 10) / 10,
            dlgRight: Math.round(dr.right * 10) / 10,
            titleAttr: nameEl.getAttribute('title') || nameEl.getAttribute('data-tip') || '',
          };
        })()""")
        ctx = f'{vw}px {theme}: {metrics}'
        self.assertLessEqual(metrics['docOverflow'], 0, ctx)
        self.assertLessEqual(metrics['dlgOverflow'], 0, ctx)
        self.assertLessEqual(metrics['bodyOverflow'], 0, ctx)
        self.assertLessEqual(metrics['listOverflow'], 0, ctx)
        self.assertLessEqual(metrics['rowOverflow'], 0, ctx)
        self.assertTrue(metrics['nameTruncated'], ctx)
        self.assertGreaterEqual(metrics['forgetLeft'], 0, ctx)
        self.assertLessEqual(metrics['forgetRight'], metrics['vw'], ctx)
        self.assertLessEqual(metrics['forgetRight'], metrics['dlgRight'] + 1, ctx)
        self.assertLessEqual(metrics['nameRight'], metrics['forgetLeft'] + 1, ctx)
        self.assertGreaterEqual(metrics['forgetW'], 44, ctx)
        self.assertGreaterEqual(metrics['forgetH'], 44, ctx)
        self.assertIn(long_name, metrics['titleAttr'], ctx)
        c.close()


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task422Phase1JoinedOrgE2E(unittest.TestCase):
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
    cls._base.setUpClass()
    cls.openssl = cls._base.openssl

  def test_joined_org_widget_has_files_disabled(self):
    o = self.orgs('f422')
    home, partner, org_id = o['home'], o['partner'], o['partner_org']
    cid = partner['e_proj']['conversation_id']
    _, sent = partner['e_agent'].call('POST', f'/api/v1/conversations/{cid}/widgets', {
      'html': NO_FILES_WIDGET_HTML.format(title='PartnerNoFiles'),
      'mode': 'live',
      'title': 'PartnerNoFiles',
      'summary': 'Remote widget',
      'height_hint': 120,
    })
    mid = sent['message']['id']
    c = Chrome(ignore_cert_errors=True).open_page(1440, 900, mobile=False)
    self.addCleanup(c.close)
    self._login_chrome_owner(c, home['base'])
    self.open_thread(c, org_id, cid)
    card = json.dumps(f'#ext-thread-view .lw-card[data-widget-mid="{mid}"]')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'trust'", timeout=12)
    self.board_click(c, f'#ext-thread-view .lw-card[data-widget-mid="{mid}"] .lw-run')
    c.wait_for(f"document.querySelector({card})?.dataset.state === 'ready'", timeout=12)
    flags = t351.Task351E2E.frame_eval(self, c, 'PartnerNoFiles', '[LyraWidget.features.files, LyraWidget.features.hdf5, !!LyraWidget.files, LyraWidget.hdf5 === undefined]')
    self.assertEqual(flags, [False, False, False, True])


if __name__ == '__main__':
  unittest.main()
