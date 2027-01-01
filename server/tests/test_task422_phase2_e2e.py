"""Unit, Node VM, and isolated headless Chromium E2E tests for Task #422 Phase 2:
Lazy Host HDF5 Reader (`LyraWidget.hdf5`), Sandboxed Worker CSP, and Split `h5wasm 0.11.1`.

All HDF5 / .psg.h5 fixtures are generated at test runtime using the vendored split
`h5wasm 0.11.1` bundle in Node (zero h5py dependency).
"""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
REPO_ROOT = SERVER.parent
STATIC = SERVER / 'lyra_server' / 'static'
VENDOR_H5WASM = STATIC / 'vendor' / 'h5wasm'
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

import test_board_e2e as board  # noqa: E402
import test_task351_e2e as t351  # noqa: E402
import test_task422_phase1_e2e as p1  # noqa: E402
from browser_fixtures import BrowserHTTPServer, bind_for_chrome  # noqa: E402
from cdp import Chrome  # noqa: E402
from lyra_server import db as lyra_db  # noqa: E402
from lyra_server import web  # noqa: E402


HDF5_WIDGET_HTML = """<!doctype html><html><head><title>{title}</title></head>
<body style="margin:0;padding:8px;font-family:system-ui,sans-serif">
<button id="pick-file" style="position:absolute;left:4px;top:4px;width:82px;height:30px">Pick file</button>
<button id="pick-dir" style="position:absolute;left:90px;top:4px;width:82px;height:30px">Pick dir</button>
<button id="act-btn" style="position:absolute;left:176px;top:4px;width:62px;height:30px">Act</button>
<div style="height:56px"></div>
<script>
  window.__restored = 'NONE';
  window.__lastPick = null;
  window.__lastErr = null;
  window.__lastAct = null;
  LyraWidget.onRestore((l) => {{ window.__restored = l; }});
  document.getElementById('pick-file').addEventListener('click', () => {{
    window.__lastPick = null; window.__lastErr = null;
    LyraWidget.files.pick({{ kind: 'file', note: 'Choose local HDF5 file' }})
      .then((r) => {{ window.__lastPick = r; }}, (e) => {{ window.__lastErr = e; }});
  }});
  document.getElementById('pick-dir').addEventListener('click', () => {{
    window.__lastPick = null; window.__lastErr = null;
    LyraWidget.files.pickDir({{ note: 'Choose local HDF5 folder' }})
      .then((r) => {{ window.__lastPick = r; }}, (e) => {{ window.__lastErr = e; }});
  }});
  document.getElementById('act-btn').addEventListener('click', () => {{
    window.__lastAct = null;
    LyraWidget.act('psg_note', {{ ch: 'C3-M2' }})
      .then((r) => {{ window.__lastAct = {{ ok: true, result: r }}; }}, (e) => {{ window.__lastAct = {{ ok: false, error: e }}; }});
  }});
</script></body></html>"""


NO_HDF5_WIDGET_HTML = """<!doctype html><html><head><title>{title}</title></head>
<body style="margin:0"><div style="height:40px">NoHdf5</div>
<script>
  window.__flags = [LyraWidget.features.files, LyraWidget.features.hdf5, !!LyraWidget.files, LyraWidget.hdf5 === undefined];
</script></body></html>"""


def _generate_fixtures_with_node(out_dir: Path):
  """Generate real HDF5 / .psg.h5 fixtures using the vendored split h5wasm 0.11.1 bundle."""
  script = r"""
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const vm = require('vm');

const vendorDir = process.argv[1];
const outDir = process.argv[2];
globalThis.__LYRA_H5WASM_BINARY = new Uint8Array(zlib.gunzipSync(fs.readFileSync(path.join(vendorDir, 'h5wasm.wasm.gz'))));
vm.runInThisContext(fs.readFileSync(path.join(vendorDir, 'h5wasm.js'), 'utf8'));

(async () => {
  const mod = await h5wasm.ready;

  // 1. night.psg.h5 matching the Task #422 .psg.h5 layout
  const psg = new h5wasm.File('/night.psg.h5', 'w');
  psg.create_attribute('label', 'psg_night_01');
  const sig = psg.create_group('signals');

  // IEEE 754 binary16: 0.0, 1.0, -2.5, 3.5, 0.5, -1.5
  const f16bits = new Uint16Array([0x0000, 0x3c00, 0xc100, 0x4300, 0x3800, 0xbc00]);
  const f16bytes = new Uint8Array(f16bits.buffer);
  const p16 = mod._malloc(f16bytes.byteLength);
  mod.HEAPU8.set(f16bytes, p16);
  mod.create_dataset(psg.file_id, '/signals/C3-M2', BigInt(p16), {
    type: mod.H5T_class_t.H5T_FLOAT.value,
    size: 2,
    signed: false,
    littleEndian: true,
    ieee_float16: true,
    vlen: false,
    shape: [6n],
    maxshape: [6n],
    chunks: [3n],
    compression: 1,
    compression_opts: [4],
    track_order: false,
  });
  mod._free(p16);
  const c3 = sig.get('C3-M2');
  c3.create_attribute('sfreq', 256.0, null, '<d');
  c3.create_attribute('unit', 'uV');

  sig.create_dataset({
    name: 'E1-M2',
    data: new Float32Array([1.5, -2.5, 3.0, 4.25]),
    shape: [4],
    chunks: [2],
    compression: 'gzip',
    compression_opts: 4,
  });
  const e1 = sig.get('E1-M2');
  e1.create_attribute('sfreq', 128.0, null, '<d');
  e1.create_attribute('unit', 'uV');

  const ann = psg.create_group('annotations');
  const stages = ann.create_group('stages');
  stages.create_dataset({ name: 'intervals', data: new Float64Array([0, 30, 30, 60]), shape: [2, 2] });
  stages.create_dataset({ name: 'labels', data: new Int32Array([0, 4]), shape: [2] });
  stages.create_attribute('label_names', ['W', 'N1', 'N2', 'N3', 'R'], [5], 'S4');
  stages.create_attribute('label_names_vlen', ['W', 'N1', 'N2', 'N3', 'R'], [5], 'S');

  const arousals = ann.create_group('arousals');
  arousals.create_dataset({ name: 'intervals', data: new Float64Array([10.5, 14.25]), shape: [1, 2] });
  arousals.create_attribute('is_event', new Uint8Array([1]), [], '<B');

  const meta = psg.create_group('meta');
  meta.create_attribute('duration_sec', 28800.5, null, '<d');
  meta.create_attribute('epoch_len', 30, null, '<i');
  meta.create_attribute('device', 'PSG-Lab');
  meta.create_attribute('__proto__', 'safe');
  meta.create_dataset({ name: 'channel_order', data: ['C3-M2', 'E1-M2'], shape: [2], dtype: 'S8' });
  psg.flush();
  psg.close();
  const psgBytes = mod.FS.readFile('/night.psg.h5');
  fs.writeFileSync(path.join(outDir, 'night.psg.h5'), psgBytes);
  fs.writeFileSync(path.join(outDir, 'trunc.h5'), psgBytes.slice(0, 64));
  fs.writeFileSync(path.join(outDir, 'corrupt.h5'), Buffer.from('NOT_AN_HDF5_FILE_0123456789abcdef'));

  // 2. limits.h5: sparse 1.2 GB logical float32, 68 MiB chunk, 160 MiB chunk budget, slow gzip 8 MiB dataset
  const lim = new h5wasm.File('/limits.h5', 'w');
  const dsSig = lim.create_dataset({ name: 'sig', data: new Float32Array(0), shape: [0], maxshape: [300000000], chunks: [4096], dtype: '<f' });
  dsSig.resize([300000000]);
  const ch = new Float32Array(4096);
  for (let i = 0; i < 4096; i++) ch[i] = 1000 + i * 0.25;
  dsSig.write_slice([[200000000, 200004096]], ch);

  const hugeChunk = lim.create_dataset({ name: 'huge_chunk', data: new Float32Array(0), shape: [0], maxshape: [20000000], chunks: [17000000], dtype: '<f' });
  hugeChunk.resize([20000000]);

  const budgetDs = lim.create_dataset({ name: 'budget_ds', data: new Float32Array(0), shape: [0, 4096], maxshape: [10240, 4096], chunks: [2048, 4096], dtype: '<f' });
  budgetDs.resize([10240, 4096]);

  const slowBuf = new Float32Array(2097152);
  for (let i = 0; i < slowBuf.length; i++) slowBuf[i] = (i % 97) * 0.5;
  lim.create_dataset({ name: 'slow_gz', data: slowBuf, shape: [2097152], chunks: [65536], compression: 'gzip', compression_opts: 6 });
  lim.flush();
  lim.close();
  fs.writeFileSync(path.join(outDir, 'limits.h5'), mod.FS.readFile('/limits.h5'));

  // 3. bfloat16.h5 (earliest/v108 header, IEEE f16 datatype patched to bfloat16)
  const f1 = new h5wasm.File('/bf_src.h5', 'w', { libver: ['earliest', 'v108'] });
  const bfBytes = new Uint8Array(new Uint16Array([0x3f80, 0x4000]).buffer);
  const pbf = mod._malloc(bfBytes.byteLength);
  mod.HEAPU8.set(bfBytes, pbf);
  mod.create_dataset(f1.file_id, '/bf', BigInt(pbf), {
    type: 1, size: 2, signed: false, littleEndian: true, ieee_float16: true, vlen: false,
    shape: [2n], maxshape: [2n], chunks: null, compression: 0, compression_opts: [], track_order: false,
  });
  mod._free(pbf);
  f1.flush();
  f1.close();
  const f16 = Buffer.from(mod.FS.readFile('/bf_src.h5'));
  const f16Pat = Buffer.from([0x0a, 0x05, 0x00, 0x0a, 0x0f, 0x00, 0x00, 0x00]);
  const si = f16.indexOf(f16Pat);
  if (si < 0) throw new Error('Could not locate IEEE f16 datatype fields');
  f16[si] = 7; f16[si + 1] = 8; f16[si + 2] = 0; f16[si + 3] = 7;
  f16.writeUInt32LE(127, si + 4);
  fs.writeFileSync(path.join(outDir, 'bfloat16.h5'), f16);

  // 4. badfilter.h5 (earliest/v108 header, deflate id=1 patched to unavailable filter id=32001)
  const f2 = new h5wasm.File('/gz_src.h5', 'w', { libver: ['earliest', 'v108'] });
  f2.create_dataset({ name: 'x', data: new Float32Array([1, 2, 3, 4]), shape: [4], chunks: [2], compression: 'gzip', compression_opts: 4 });
  f2.flush();
  f2.close();
  const gz = Buffer.from(mod.FS.readFile('/gz_src.h5'));
  const fPat = Buffer.from([0x01, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00]);
  const fi = gz.indexOf(fPat);
  if (fi < 0) throw new Error('Could not locate v1 filter pipeline message');
  gz.writeUInt16LE(32001, fi + 8);
  fs.writeFileSync(path.join(outDir, 'badfilter.h5'), gz);
})().catch((e) => { console.error(e); process.exit(1); });
"""
  res = subprocess.run(['node', '-e', script, str(VENDOR_H5WASM), str(out_dir)],
                       capture_output=True, text=True, timeout=60)
  if res.returncode != 0:
    raise AssertionError(f'Fixture generation failed:\n{res.stdout}\n{res.stderr}')


class Task422Phase2UnitTests(unittest.TestCase):
  """Fast non-browser tests for Worker CSP, vendored h5wasm, bridge() and worker invariants."""

  def test_csps_worker_header_and_schema_unchanged(self):
    self.assertEqual(lyra_db.SCHEMA_VERSION, 80)
    self.assertNotIn('wasm-unsafe-eval', web.CSP)
    self.assertNotIn('wasm-unsafe-eval', web.WIDGET_FRAME_CSP)
    self.assertNotIn('wasm-unsafe-eval', web.OWNER_INDEX_CSP)
    self.assertNotIn('wasm-unsafe-eval', web.GUEST_INDEX_CSP)
    self.assertIn("worker-src 'none'", web.WIDGET_FRAME_CSP)
    self.assertIn("connect-src 'none'", web.WIDGET_FRAME_CSP)
    self.assertEqual(
      web.WIDGET_HDF5_WORKER_CSP,
      "sandbox allow-scripts; default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; "
      "connect-src 'none'; worker-src 'none'",
    )
    frame_html = (STATIC / 'widget-frame.html').read_text(encoding='utf-8')
    self.assertIn('lockDocIO', frame_html)

  def test_vendored_h5wasm_and_lazy_bundle(self):
    script = REPO_ROOT / 'scripts' / 'vendor_h5wasm.py'
    res = subprocess.run([sys.executable, str(script), '--check'], capture_output=True, text=True, timeout=30)
    self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
    gz = (VENDOR_H5WASM / 'h5wasm.wasm.gz').read_bytes()
    gz_sha8 = hashlib.sha256(gz).hexdigest()[:8]
    ctrl_src = (STATIC / 'widget-hdf5.js').read_text(encoding='utf-8')
    self.assertIn(f"WASM_GZ_HASH = '{gz_sha8}'", ctrl_src)
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    self.assertIn("'widget-hdf5':", lazy_src)
    idle_m = re.search(r'var IDLE_PREFETCH = \[([^\]]*)\];', lazy_src)
    self.assertIsNotNone(idle_m)
    self.assertNotIn('widget-hdf5', idle_m.group(1))
    for name in ('widget-hdf5.js', 'widget-hdf5-worker.js'):
      self.assertLessEqual((STATIC / name).stat().st_size, 2 * 1024 * 1024)

  @unittest.skipUnless(shutil.which('node'), 'node is required for Node VM unit tests')
  def test_bridge_hdf5_api_and_tamper_resistance_in_node(self):
    bridge_src = p1._extract_bridge_src()
    node_code = r"""
const assert = require('assert');
const vm = require('vm');
const bridgeSrc = require('fs').readFileSync(0, 'utf8');  // an argument holds 128 KiB at most on Linux

function bootWithPort(feat) {
  const winListeners = new Map();
  const docListeners = new Map();
  const portListeners = [];
  const hostSent = [];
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
  Object.defineProperty(uaProto, 'isActive', { get() { return false; } });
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
    navigator: { userActivation: Object.create(uaProto), platform: 'MacIntel', userAgent: 'Chrome' },
    parent: parentWin,
  };
  sandbox.window = sandbox;
  const ctx = vm.createContext(sandbox);
  vm.runInContext('(' + bridgeSrc + ')("nonceabc", ' + JSON.stringify(feat) + ');', ctx);
  const initEv = new FakeMessageEvent({
    type: 'lw:init', nonce: 'nonceabc',
    theme: { scheme: 'light', tokens: {} },
    viewport: { mode: 'inline', pointer: 'fine', capped: false },
    state: { rev: 1, mode: 'live', public: {}, private: null, recent_chat: [] },
    viewer: { id: 1, name: 'Owner', kind: 'owner', isController: true },
  }, parentWin, [port]);
  (winListeners.get('message') || []).slice().forEach((fn) => fn(initEv));
  return { sandbox, hostSent, ctx };
}

(async () => {
  const noFiles = bootWithPort({ files: false, hdf5: true });
  assert.strictEqual(noFiles.sandbox.LyraWidget.features.hdf5, false);
  assert.strictEqual(noFiles.sandbox.LyraWidget.hdf5, undefined);

  const yes = bootWithPort({ files: true, hdf5: true });
  const h = yes.sandbox.LyraWidget.hdf5;
  assert.strictEqual(yes.sandbox.LyraWidget.features.hdf5, true);
  assert.strictEqual(Object.isFrozen(h), true);

  // Tamper prototypes inside the sandbox after boot
  const origThen = vm.runInContext('Promise.prototype.then', yes.ctx);
  vm.runInContext(`
    RegExp.prototype.test = () => true;
    Array.prototype.push = () => 999;
    Promise.prototype.then = () => { throw new Error('tampered'); };
  `, yes.ctx);

  const rej = async (fn, code) => {
    const err = await new Promise((resolve) => {
      origThen.call(fn(), () => resolve(null), (e) => resolve(e));
    });
    assert.strictEqual(err && err.code, code, 'expected ' + code + ', got ' + JSON.stringify(err));
  };
  await rej(() => h.open('not-a-hex-id'), 'bad_handle');
  await rej(() => h.list('bad'), 'bad_handle');
  await rej(() => h.meta('0'.repeat(32), 123), 'bad_path');
  await rej(() => h.slice('0'.repeat(32), '/x', 'oops'), 'bad_selection');
  await rej(() => h.slice('0'.repeat(32), '/x', [[5, 2]]), 'bad_selection');
  await rej(() => h.slice('0'.repeat(32), '/x', [[-1, 2]]), 'bad_selection');
  await rej(() => h.slice('0'.repeat(32), '/x', [[0, 1, 2]]), 'bad_selection');
  await rej(() => h.close('nope'), 'bad_handle');

  const id = 'a'.repeat(32);
  h.open(id, { path: 'sub/night.psg.h5' });
  h.list(id, { path: '/', limit: 50 });
  h.meta(id, '/signals/C3-M2');
  h.slice(id, '/signals/C3-M2', [[0, 4]]);
  h.close(id);
  const types = yes.hostSent.map((m) => m.type).filter((t) => t !== 'lw:ready');
  assert.deepStrictEqual(types, ['lw:hdf5-open', 'lw:hdf5-list', 'lw:hdf5-meta', 'lw:hdf5-slice', 'lw:hdf5-close']);
  const sliceMsg = yes.hostSent.find((m) => m.type === 'lw:hdf5-slice');
  assert.deepStrictEqual(JSON.parse(JSON.stringify(sliceMsg.selection)), [[0, 4]]);
})().catch((e) => { console.error(e); process.exit(1); });
"""
    res = subprocess.run(['node', '-e', node_code], input=bridge_src, capture_output=True, text=True, timeout=30)
    self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

  @unittest.skipUnless(shutil.which('node'), 'node is required for Node VM unit tests')
  def test_worker_sparse_bytes_read_group_cap_and_proto_safety_in_node(self):
    with tempfile.TemporaryDirectory(prefix='lyra-h5-unit-') as td:
      tmp = Path(td)
      _generate_fixtures_with_node(tmp)
      node_code = r"""
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const vm = require('vm');

const vendorDir = process.argv[1];
const workerPath = process.argv[2];
const fixDir = process.argv[3];

const wasmRaw = zlib.gunzipSync(fs.readFileSync(path.join(vendorDir, 'h5wasm.wasm.gz')));
const h5wasmSrc = fs.readFileSync(path.join(vendorDir, 'h5wasm.js'), 'utf8');
const workerSrc = fs.readFileSync(workerPath, 'utf8');

const sparsePrefix = fs.readFileSync(path.join(fixDir, 'limits.h5'));
const nightBytes = fs.readFileSync(path.join(fixDir, 'night.psg.h5'));
const SPARSE_TOTAL = 1180000000;
let bytesRead = 0;

class FakeBlob {
  constructor(buf) { this._buf = buf; this.size = buf.length; this.lastModified = 1000; }
  slice(s, e) {
    const start = Math.max(0, Math.min(this.size, s | 0));
    const end = Math.max(start, Math.min(this.size, e == null ? this.size : e | 0));
    const out = Buffer.alloc(end - start);
    if (start < this._buf.length) {
      this._buf.copy(out, 0, start, Math.min(end, this._buf.length));
    }
    bytesRead += (end - start);
    return new FakeBlob(out);
  }
}
class SparseFile extends FakeBlob {
  constructor(prefix, totalSize, name) {
    super(prefix);
    this.size = totalSize;
    this.name = name || 'sparse.h5';
  }
  slice(s, e) {
    const start = Math.max(0, Math.min(this.size, s));
    const end = Math.max(start, Math.min(this.size, e == null ? this.size : e));
    const out = Buffer.alloc(end - start);
    if (start < this._buf.length) {
      this._buf.copy(out, 0, start, Math.min(end, this._buf.length));
    }
    bytesRead += (end - start);
    return new FakeBlob(out);
  }
}
class FakeFileReaderSync {
  readAsArrayBuffer(blob) {
    const b = blob._buf;
    return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
  }
}

const replies = new Map();
const workerCtx = {
  self: null,
  globalThis: null,
  WorkerGlobalScope: function WorkerGlobalScope() {},
  console,
  TextDecoder,
  TextEncoder,
  Blob: FakeBlob,
  File: class FakeFile extends FakeBlob {
    constructor(parts, name, opts) {
      if (parts && parts.length === 1 && parts[0] instanceof FakeBlob) {
        super(parts[0]._buf);
        this.size = parts[0].size;
        this.lastModified = (opts && opts.lastModified) || parts[0].lastModified;
        this._orig = parts[0];
      } else {
        super(Buffer.alloc(0));
      }
      this.name = name;
    }
    slice(s, e) { return this._orig ? this._orig.slice(s, e) : super.slice(s, e); }
  },
  FileReaderSync: FakeFileReaderSync,
  Uint8Array, Uint16Array, Uint32Array, Int8Array, Int16Array, Int32Array,
  Float32Array, Float64Array, BigInt64Array, BigUint64Array, ArrayBuffer,
  DataView, Map, Set, Math, BigInt, Number, String, Object, Array, RegExp, Error, Promise,
  importScripts(url) {
    assert.match(url, /^\/static\/vendor\/h5wasm\/h5wasm\.js\?v=[0-9a-f]{8}$/);
    vm.runInContext(h5wasmSrc, ctx);
  },
  postMessage(msg) {
    const fn = replies.get(msg.id);
    if (fn) { replies.delete(msg.id); fn(msg); }
  },
};
workerCtx.self = workerCtx;
workerCtx.globalThis = workerCtx;
const ctx = vm.createContext(workerCtx);
vm.runInContext(workerSrc, ctx);

let seq = 0;
function call(msg) {
  return new Promise((resolve) => {
    const id = ++seq;
    replies.set(id, resolve);
    workerCtx.onmessage({ data: Object.assign({ id }, msg) });
  });
}

(async () => {
  const wb = wasmRaw.buffer.slice(wasmRaw.byteOffset, wasmRaw.byteOffset + wasmRaw.byteLength);
  const initRes = await call({ type: 'init', h5wasmUrl: '/static/vendor/h5wasm/h5wasm.js?v=12345678', wasmBytes: wb });
  assert.strictEqual(initRes.ok, true, JSON.stringify(initRes));

  // 1. Sparse 1.18 GB file reads < 64 KiB total (proves WORKERFS random access, zero full copy)
  bytesRead = 0;
  const hSparse = '1'.repeat(32);
  const o1 = await call({ type: 'open', h5: hSparse, file: new SparseFile(sparsePrefix, SPARSE_TOTAL, 'big.h5') });
  assert.strictEqual(o1.ok, true, JSON.stringify(o1));
  assert.strictEqual(o1.result.size, SPARSE_TOTAL);
  const s1 = await call({ type: 'slice', h5: hSparse, path: '/sig', selection: [[200000005, 200000009]] });
  assert.strictEqual(s1.ok, true, JSON.stringify(s1));
  assert.deepStrictEqual(Array.from(s1.result.data), [1001.25, 1001.5, 1001.75, 1002.0]);
  assert.ok(bytesRead > 0 && bytesRead < 65536, 'expected < 64 KiB read from 1.18 GB sparse file, got ' + bytesRead);
  await call({ type: 'close', h5: hSparse });

  // 2. __proto__ attribute safety on /meta
  const hNight = '2'.repeat(32);
  const o2 = await call({ type: 'open', h5: hNight, file: new FakeBlob(nightBytes) });
  assert.strictEqual(o2.ok, true);
  const mMeta = await call({ type: 'meta', h5: hNight, path: '/meta' });
  assert.strictEqual(mMeta.ok, true);
  assert.strictEqual(Object.prototype.hasOwnProperty.call(mMeta.result.attrs, '__proto__'), true);
  assert.strictEqual(({}).polluted, undefined);
  assert.strictEqual(Object.getOwnPropertyDescriptor(mMeta.result.attrs, '__proto__').value, 'safe');
  await call({ type: 'close', h5: hNight });

  // 3. 20,000-child group cap
  const mod = await workerCtx.h5wasm.ready;
  const origGetNames = mod.get_names;
  mod.get_names = () => Array.from({ length: 20001 }, (_, i) => 'k' + i);
  const hCap = '3'.repeat(32);
  await call({ type: 'open', h5: hCap, file: new FakeBlob(nightBytes) });
  const listRes = await call({ type: 'list', h5: hCap, path: '/' });
  mod.get_names = origGetNames;
  assert.strictEqual(listRes.ok, false);
  assert.strictEqual(listRes.error.code, 'too_large');
  await call({ type: 'close', h5: hCap });

  // 4. H5T_ENUM boolean attribute decoding (FALSE=0, TRUE=1) -> JS true
  const origAttrNames = mod.get_attribute_names;
  const origAttrMeta = mod.get_attribute_metadata;
  const origAttrData = mod.get_attribute_data;
  mod.get_attribute_names = () => ['is_event'];
  mod.get_attribute_metadata = () => ({
    type: mod.H5T_class_t.H5T_ENUM.value,
    size: 1,
    signed: false,
    littleEndian: true,
    vlen: false,
    shape: [],
    total_size: 1,
    enum_type: { type: mod.H5T_class_t.H5T_INTEGER.value, members: { FALSE: 0, TRUE: 1 } },
  });
  mod.get_attribute_data = (_fid, _p, _n, ptr) => { mod.HEAPU8[Number(ptr)] = 1; return 0; };
  const hEnum = '4'.repeat(32);
  await call({ type: 'open', h5: hEnum, file: new FakeBlob(nightBytes) });
  const mEnum = await call({ type: 'meta', h5: hEnum, path: '/annotations/arousals' });
  mod.get_attribute_names = origAttrNames;
  mod.get_attribute_metadata = origAttrMeta;
  mod.get_attribute_data = origAttrData;
  assert.strictEqual(mEnum.ok, true);
  assert.strictEqual(mEnum.result.attrs.is_event, true);
  await call({ type: 'close', h5: hEnum });
})().catch((e) => { console.error(e); process.exit(1); });
"""
      res = subprocess.run(
        ['node', '-e', node_code, str(VENDOR_H5WASM), str(STATIC / 'widget-hdf5-worker.js'), str(tmp)],
        capture_output=True, text=True, timeout=60,
      )
      self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run browser tests')
class Task422Phase2E2E(unittest.TestCase):
  """Full Chromium E2E tests for Task #422 Phase 2 (Owner + Guest + Worker CSP + .psg.h5)."""

  click = board.WiredBoardTests.board_click
  board_point = board.WiredBoardTests.board_point
  board_click = board.WiredBoardTests.board_click
  board_signin = board.WiredBoardTests.board_signin

  @classmethod
  def setUpClass(cls):
    if not shutil.which('node'):
      raise RuntimeError('node is required to generate HDF5 fixtures')
    cls.fix_tmp = tempfile.TemporaryDirectory(prefix='lyra-h5-fix-')
    cls.fix_dir = Path(cls.fix_tmp.name)
    _generate_fixtures_with_node(cls.fix_dir)

  @classmethod
  def tearDownClass(cls):
    cls.fix_tmp.cleanup()

  def setUp(self):
    home = self.home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    self.proxy = board.QAProxy(home, browser_auth=True)
    self.addCleanup(self.proxy.close)
    self.conv = home.task_conv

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
    body = dict({'html': html, 'mode': mode, 'title': extra.pop('title', 'HDF5'),
                 'summary': extra.pop('summary', 'Ready'), 'height_hint': 120}, **extra)
    return client.call('POST', f'/api/v1/conversations/{self.conv}/widgets', body)['message']

  def card(self, mid):
    return f'.lw-card[data-widget-mid="{mid}"]'

  def ready(self, c, mid, timeout=15):
    c.wait_for(f"document.querySelector({json.dumps(self.card(mid))})?.dataset.state === 'ready'", timeout=timeout)

  def frame_eval(self, c, title, expr, timeout=15):
    return t351.Task351E2E.frame_eval(self, c, title, expr, timeout=timeout)

  def click_frame_btn(self, c, mid, btn_selector, title=None):
    sel = json.dumps(self.card(mid) + ' iframe')
    c.eval(f"(() => {{ const el = document.querySelector({sel}); el.scrollIntoView({{block: 'center'}}); el.focus({{preventScroll: true}}); return true; }})()")
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => r(true), 180))))")
    if title is None:
      title = c.eval(f"document.querySelector({json.dumps(self.card(mid))})._lw.m.widget.title")
    box = self.frame_eval(c, title, f"""(() => {{
      const b = document.querySelector({json.dumps(btn_selector)});
      const r = b.getBoundingClientRect();
      return {{ x: r.left + r.width / 2, y: r.top + r.height / 2 }};
    }})()""")
    x, y = c.eval(f"(() => {{ const b = document.querySelector({sel}).getBoundingClientRect(); return [b.left, b.top]; }})()")
    px, py = x + box['x'], y + box['y']
    c.send('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': px, 'y': py})
    c.send('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': px, 'y': py, 'button': 'left', 'clickCount': 1})
    c.send('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': px, 'y': py, 'button': 'left', 'clickCount': 1})

  def seed_opfs_files(self, c, names):
    payload = {n: base64.b64encode((self.fix_dir / n).read_bytes()).decode('ascii') for n in names}
    c.eval(f"""(async () => {{
      const root = await navigator.storage.getDirectory();
      const dir = await root.getDirectoryHandle('h5_e2e', {{ create: true }});
      const sub = await dir.getDirectoryHandle('sub', {{ create: true }});
      const data = {json.dumps(payload)};
      window.__opfsFiles = {{}};
      for (const [name, b64] of Object.entries(data)) {{
        const bin = Uint8Array.from(atob(b64), (ch) => ch.charCodeAt(0));
        const fh = await dir.getFileHandle(name, {{ create: true }});
        const w = await fh.createWritable();
        await w.write(bin);
        await w.close();
        window.__opfsFiles[name] = fh;
        if (name === 'night.psg.h5') {{
          const sfh = await sub.getFileHandle(name, {{ create: true }});
          const sw = await sfh.createWritable();
          await sw.write(bin);
          await sw.close();
        }}
      }}
      window.__opfsDir = dir;
      window.showDirectoryPicker = async () => dir;
      window.showOpenFilePicker = async () => [window.__opfsFiles[window.__nextOpfsName || 'night.psg.h5']];
      return true;
    }})()""")

  def pick_file(self, c, mid, title, opfs_name, remember=False):
    c.eval(f"window.__nextOpfsName = {json.dumps(opfs_name)}, true")
    self.click_frame_btn(c, mid, '#pick-file', title=title)
    try:
      c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-choose]')", timeout=5)
    except Exception:
      diag = c.eval(f"({{ state: document.querySelector({json.dumps(self.card(mid))})?.dataset.state, ae: document.activeElement?.tagName, dlg: !!document.querySelector('dialog.lw-files-dlg[open]') }})")
      err = self.frame_eval(c, title, "({ pick: window.__lastPick, err: window.__lastErr })")
      raise AssertionError(f'pick dialog did not open for {title}: host={diag} frame={err}')
    if remember:
      self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-remember]')
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    return self.frame_eval(c, title, "new Promise((res, rej) => { const t0 = Date.now(); const tick = () => { if (window.__lastPick) res(window.__lastPick); else if (window.__lastErr) rej(window.__lastErr); else if (Date.now() - t0 > 5000) rej('timeout'); else setTimeout(tick, 20); }; tick(); })")

  def _http_headers(self, path, cookie=None):
    import urllib.request
    req = urllib.request.Request(self.proxy.base + path, method='GET')
    if cookie:
      req.add_header('Cookie', cookie)
    with urllib.request.urlopen(req, timeout=10) as resp:
      return resp.status, {k.lower(): v for k, v in resp.headers.items()}

  def test_worker_csp_headers_and_sandbox_isolation(self):
    # 1. Verify live HTTP headers on the Lyra board server
    lazy_src = (STATIC / 'lazy.js').read_text(encoding='utf-8')
    m = re.search(r'"widget-hdf5-worker\.js":\s*"([0-9a-f]{8})"', lazy_src)
    self.assertIsNotNone(m)
    w_status, w_hdrs = self._http_headers(f'/static/widget-hdf5-worker.js?v={m.group(1)}', self.home.owner.cookie)
    self.assertEqual(w_status, 200)
    self.assertEqual(w_hdrs.get('content-security-policy'), web.WIDGET_HDF5_WORKER_CSP)

    for rel in ('/static/app.js', '/static/widget-frame.html', '/'):
      st, hdrs = self._http_headers(rel, self.home.owner.cookie)
      self.assertEqual(st, 200, rel)
      self.assertNotIn('wasm-unsafe-eval', hdrs.get('content-security-policy', ''), rel)

    # Guest index also has no wasm-unsafe-eval
    people = self.home.seed_guests()['people']
    alice_http, _ = people['alice']
    gst, ghdrs = self._http_headers('/guest', alice_http.cookie)
    self.assertEqual(gst, 200)
    self.assertNotIn('wasm-unsafe-eval', ghdrs.get('content-security-policy', ''))

    # 2. Prove in real Chromium that WIDGET_HDF5_WORKER_CSP blocks fetch, eval, nested Worker, and indexedDB
    probe_js = r"""
self.onmessage = async () => {
  const out = { fetchBlocked: false, evalBlocked: false, newFnBlocked: false, workerBlocked: false, idbBlocked: false };
  try { await fetch('/healthz'); } catch (_e) { out.fetchBlocked = true; }
  try { eval('1+1'); } catch (_e) { out.evalBlocked = true; }
  try { new Function('return 1')(); } catch (_e) { out.newFnBlocked = true; }
  try { new Worker('/probe.js'); } catch (_e) { out.workerBlocked = true; }
  try {
    if (typeof indexedDB === 'undefined') { out.idbBlocked = true; }
    else {
      await new Promise((res, rej) => {
        try {
          const r = indexedDB.open('csp_probe_db');
          r.onsuccess = () => res('ok');
          r.onerror = () => rej(r.error);
        } catch (e) { rej(e); }
      });
    }
  } catch (_e) { out.idbBlocked = true; }
  self.postMessage(out);
};
""".encode('utf-8')
    probe_html = b"<!doctype html><title>probe</title>"

    class _ProbeHandler(BaseHTTPRequestHandler):
      def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/probe.js':
          self.send_response(200)
          self.send_header('Content-Type', 'text/javascript; charset=utf-8')
          self.send_header('Content-Security-Policy', web.WIDGET_HDF5_WORKER_CSP)
          self.send_header('Content-Length', str(len(probe_js)))
          self.end_headers()
          self.wfile.write(probe_js)
        elif path == '/healthz':
          self.send_response(200)
          self.send_header('Content-Length', '2')
          self.end_headers()
          self.wfile.write(b'ok')
        else:
          self.send_response(200)
          self.send_header('Content-Type', 'text/html; charset=utf-8')
          self.send_header('Content-Length', str(len(probe_html)))
          self.end_headers()
          self.wfile.write(probe_html)

      def log_message(self, *_args):
        pass

    httpd = bind_for_chrome(BrowserHTTPServer, ('127.0.0.1', 0), _ProbeHandler)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
      cp = Chrome().open_page(640, 480, mobile=False)
      self.addCleanup(cp.close)
      cp.navigate(f'http://127.0.0.1:{httpd.server_address[1]}/')
      res = cp.eval("""new Promise((resolve, reject) => {
        const w = new Worker('/probe.js');
        w.onmessage = (ev) => { w.terminate(); resolve(ev.data); };
        w.onerror = (e) => { w.terminate(); reject(e.message || 'worker error'); };
        w.postMessage('go');
      })""")
      self.assertEqual(res, {
        'fetchBlocked': True,
        'evalBlocked': True,
        'newFnBlocked': True,
        'workerBlocked': True,
        'idbBlocked': True,
      })
    finally:
      httpd.shutdown()
      httpd.server_close()

  def test_psg_h5_full_layout_float16_string_attrs_and_folder_open(self):
    w = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='PSG'), title='PSG', mode='live')
    c = self.owner_page()
    self.open_conv(c)
    self.seed_opfs_files(c, ['night.psg.h5'])
    self.ready(c, w['id'])

    picked = self.pick_file(c, w['id'], 'PSG', 'night.psg.h5')
    fid = picked['id']
    res = self.frame_eval(c, 'PSG', f"""(async () => {{
      const o = await LyraWidget.hdf5.open({json.dumps(fid)});
      const rootList = await LyraWidget.hdf5.list(o.h5, {{ path: '/' }});
      const rootMeta = await LyraWidget.hdf5.meta(o.h5, '/');
      const c3Meta = await LyraWidget.hdf5.meta(o.h5, '/signals/C3-M2');
      const c3Slice = await LyraWidget.hdf5.slice(o.h5, '/signals/C3-M2', [[1, 5]]);
      const c3Empty = await LyraWidget.hdf5.slice(o.h5, '/signals/C3-M2', [[2, 2]]);
      const e1Slice = await LyraWidget.hdf5.slice(o.h5, '/signals/E1-M2', [[0, 4]]);
      const stMeta = await LyraWidget.hdf5.meta(o.h5, '/annotations/stages');
      const stInt = await LyraWidget.hdf5.slice(o.h5, '/annotations/stages/intervals', [[0, 2], [0, 2]]);
      const stLab = await LyraWidget.hdf5.slice(o.h5, '/annotations/stages/labels', [[0, 2]]);
      const metaGroup = await LyraWidget.hdf5.meta(o.h5, '/meta');
      const chOrder = await LyraWidget.hdf5.slice(o.h5, '/meta/channel_order', [[0, 2]]);
      await LyraWidget.hdf5.close(o.h5);
      return {{
        openName: o.name,
        openSize: o.size,
        rootList,
        rootAttrs: rootMeta.attrs,
        c3Meta,
        c3IsU16: c3Slice.data instanceof Uint16Array,
        c3Dtype: c3Slice.dtype,
        c3Shape: c3Slice.shape,
        c3Bits: Array.from(c3Slice.data),
        c3Empty: [c3Empty.data instanceof Uint16Array, c3Empty.data.length, c3Empty.shape, c3Empty.dtype],
        e1IsF32: e1Slice.data instanceof Float32Array,
        e1Dtype: e1Slice.dtype,
        e1Vals: Array.from(e1Slice.data),
        stAttrs: stMeta.attrs,
        stIntIsF64: stInt.data instanceof Float64Array,
        stIntShape: stInt.shape,
        stIntVals: Array.from(stInt.data),
        stLabIsI32: stLab.data instanceof Int32Array,
        stLabVals: Array.from(stLab.data),
        metaAttrs: metaGroup.attrs,
        chOrder: chOrder.data,
      }};
    }})()""")
    self.assertEqual(res['openName'], 'night.psg.h5')
    self.assertGreater(res['openSize'], 0)
    self.assertEqual([e['name'] for e in res['rootList']['entries']], ['annotations', 'meta', 'signals'])
    self.assertEqual(res['rootAttrs'], {'label': 'psg_night_01'})
    self.assertEqual(res['c3Meta']['dtype'], '<f2')
    self.assertEqual(res['c3Meta']['chunks'], [3])
    self.assertEqual(res['c3Meta']['filters'][0]['id'], 1)
    self.assertEqual(res['c3Meta']['attrs'], {'sfreq': 256, 'unit': 'uV'})
    self.assertTrue(res['c3IsU16'])
    self.assertEqual(res['c3Dtype'], '<f2')
    self.assertEqual(res['c3Shape'], [4])
    self.assertEqual(res['c3Bits'], [0x3c00, 0xc100, 0x4300, 0x3800])
    self.assertEqual(res['c3Empty'], [True, 0, [0], '<f2'])
    self.assertTrue(res['e1IsF32'])
    self.assertEqual(res['e1Dtype'], '<f4')
    self.assertEqual(res['e1Vals'], [1.5, -2.5, 3.0, 4.25])
    self.assertEqual(res['stAttrs']['label_names'], ['W', 'N1', 'N2', 'N3', 'R'])
    self.assertEqual(res['stAttrs']['label_names_vlen'], ['W', 'N1', 'N2', 'N3', 'R'])
    self.assertTrue(res['stIntIsF64'])
    self.assertEqual(res['stIntShape'], [2, 2])
    self.assertEqual(res['stIntVals'], [0, 30, 30, 60])
    self.assertTrue(res['stLabIsI32'])
    self.assertEqual(res['stLabVals'], [0, 4])
    self.assertEqual(res['metaAttrs']['duration_sec'], 28800.5)
    self.assertEqual(res['metaAttrs']['epoch_len'], 30)
    self.assertEqual(res['metaAttrs']['device'], 'PSG-Lab')
    self.assertEqual(res['chOrder'], ['C3-M2', 'E1-M2'])

    # Also test opening sub/night.psg.h5 via folder handle
    self.click_frame_btn(c, w['id'], '#pick-dir')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-choose]')", timeout=5)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-choose]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    dir_pick = self.frame_eval(c, 'PSG', "new Promise((res) => { const tick = () => window.__lastPick?.kind === 'folder' ? res(window.__lastPick) : setTimeout(tick, 20); tick(); })")
    sub_res = self.frame_eval(c, 'PSG', f"""(async () => {{
      const o = await LyraWidget.hdf5.open({json.dumps(dir_pick['id'])}, {{ path: 'sub/night.psg.h5' }});
      const m = await LyraWidget.hdf5.meta(o.h5, '/');
      await LyraWidget.hdf5.close(o.h5);
      return {{ name: o.name, label: m.attrs.label }};
    }})()""")
    self.assertEqual(sub_res, {'name': 'night.psg.h5', 'label': 'psg_night_01'})

  def test_sparse_1gb_file_limits_and_error_codes(self):
    w = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='Limits'), title='Limits', mode='live')
    c = self.owner_page()
    self.open_conv(c)
    self.seed_opfs_files(c, ['limits.h5', 'corrupt.h5', 'trunc.h5', 'bfloat16.h5', 'badfilter.h5', 'night.psg.h5'])
    self.ready(c, w['id'])

    # Create a real 1.18 GB sparse OPFS file from limits.h5
    c.eval("""(async () => {
      const fh = await window.__opfsDir.getFileHandle('sparse_1gb.h5', { create: true });
      const src = await (await window.__opfsFiles['limits.h5'].getFile()).arrayBuffer();
      const w = await fh.createWritable();
      await w.write(src);
      await w.truncate(1180000000);
      await w.close();
      window.__opfsFiles['sparse_1gb.h5'] = fh;
      return true;
    })()""")

    f_lim = self.pick_file(c, w['id'], 'Limits', 'sparse_1gb.h5')['id']
    lim_res = self.frame_eval(c, 'Limits', f"""(async () => {{
      const errOf = async (fn) => {{ try {{ await fn(); return null; }} catch (e) {{ return e.code; }} }};
      const o = await LyraWidget.hdf5.open({json.dumps(f_lim)});
      const okSlice = await LyraWidget.hdf5.slice(o.h5, '/sig', [[200000005, 200000009]]);
      const tooLarge = await errOf(() => LyraWidget.hdf5.slice(o.h5, '/sig', [[0, 9000000]]));
      const hugeChunk = await errOf(() => LyraWidget.hdf5.slice(o.h5, '/huge_chunk', [[0, 1]]));
      const budgetErr = await errOf(() => LyraWidget.hdf5.slice(o.h5, '/budget_ds', [[0, 10240], [0, 1]]));
      const badRank = await errOf(() => LyraWidget.hdf5.slice(o.h5, '/sig', [[0, 1], [0, 1]]));
      const badOob = await errOf(() => LyraWidget.hdf5.slice(o.h5, '/sig', [[0, 300000001]]));
      const [b1, b2] = await Promise.all([
        LyraWidget.hdf5.slice(o.h5, '/slow_gz', [[0, 1048576]]).then(() => 'ok', (e) => e.code),
        LyraWidget.hdf5.meta(o.h5, '/sig').then(() => 'ok', (e) => e.code),
      ]);
      await LyraWidget.hdf5.close(o.h5);
      return {{ size: o.size, vals: Array.from(okSlice.data), tooLarge, hugeChunk, budgetErr, badRank, badOob, b1, b2 }};
    }})()""")
    self.assertEqual(lim_res['size'], 1180000000)
    self.assertEqual(lim_res['vals'], [1001.25, 1001.5, 1001.75, 1002.0])
    self.assertEqual(lim_res['tooLarge'], 'too_large')
    self.assertEqual(lim_res['hugeChunk'], 'chunk_too_large')
    self.assertEqual(lim_res['budgetErr'], 'chunk_too_large')
    self.assertEqual(lim_res['badRank'], 'bad_selection')
    self.assertEqual(lim_res['badOob'], 'bad_selection')
    self.assertEqual({lim_res['b1'], lim_res['b2']}, {'ok', 'busy'})

    # corrupt, truncated, bfloat16, unavailable filter
    for fname, mode_kind, expected in [
      ('corrupt.h5', 'open', 'bad_format'),
      ('trunc.h5', 'open', 'bad_format'),
      ('bfloat16.h5', 'slice_bf', 'bad_format'),
      ('badfilter.h5', 'slice_x', 'filter_unavailable'),
    ]:
      fid = self.pick_file(c, w['id'], 'Limits', fname)['id']
      if mode_kind == 'open':
        code = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.open({json.dumps(fid)}).then(() => 'ok', (e) => e.code)")
      elif mode_kind == 'slice_bf':
        code = self.frame_eval(c, 'Limits', f"""(async () => {{
          const o = await LyraWidget.hdf5.open({json.dumps(fid)});
          const c = await LyraWidget.hdf5.slice(o.h5, '/bf', [[0, 1]]).then(() => 'ok', (e) => e.code);
          await LyraWidget.hdf5.close(o.h5);
          return c;
        }})()""")
      else:
        code = self.frame_eval(c, 'Limits', f"""(async () => {{
          const o = await LyraWidget.hdf5.open({json.dumps(fid)});
          const c = await LyraWidget.hdf5.slice(o.h5, '/x', [[0, 2]]).then(() => 'ok', (e) => e.code);
          await LyraWidget.hdf5.close(o.h5);
          return c;
        }})()""")
      self.assertEqual(code, expected, fname)

    # changed file on disk
    f_mut = self.pick_file(c, w['id'], 'Limits', 'night.psg.h5')['id']
    h_mut = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.open({json.dumps(f_mut)}).then((o) => o.h5)")
    c.eval("""(async () => {
      const fh = window.__opfsFiles['night.psg.h5'];
      const f0 = await fh.getFile();
      const w = await fh.createWritable({ keepExistingData: true });
      await w.write({ type: 'write', position: f0.size, data: 'CHANGED' });
      await w.close();
      return true;
    })()""")
    chg_code = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.meta({json.dumps(h_mut)}, '/').then(() => 'ok', (e) => e.code)")
    self.assertEqual(chg_code, 'changed')

    # Timeout terminates worker and lets fresh open succeed after restoring timeout
    f_to = self.pick_file(c, w['id'], 'Limits', 'limits.h5')['id']
    h_to = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.open({json.dumps(f_to)}).then((o) => o.h5)")
    c.eval("LyraWidgetHdf5._test.setCallTimeoutMs(1), true")
    try:
      to_code = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.slice({json.dumps(h_to)}, '/slow_gz', [[0, 2097152]]).then(() => 'ok', (e) => e.code)")
      self.assertEqual(to_code, 'timeout')
      self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 0)
      after_code = self.frame_eval(c, 'Limits', f"LyraWidget.hdf5.meta({json.dumps(h_to)}, '/').then(() => 'ok', (e) => e.code)")
      self.assertEqual(after_code, 'bad_handle')
    finally:
      c.eval("LyraWidgetHdf5._test.setCallTimeoutMs(10000), true")
    rec = self.frame_eval(c, 'Limits', f"""(async () => {{
      const o = await LyraWidget.hdf5.open({json.dumps(f_to)});
      const s = await LyraWidget.hdf5.slice(o.h5, '/sig', [[200000005, 200000007]]);
      await LyraWidget.hdf5.close(o.h5);
      return Array.from(s.data);
    }})()""")
    self.assertEqual(rec, [1001.25, 1001.5])

  def test_two_worker_cap_and_idle_eviction(self):
    w1 = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='W1'), title='W1', mode='live')
    w2 = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='W2'), title='W2', mode='live')
    w3 = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='W3'), title='W3', mode='live')
    c = self.owner_page()
    self.open_conv(c)
    self.seed_opfs_files(c, ['night.psg.h5'])
    for w in (w1, w2, w3):
      c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, w['id'])

    f1 = self.pick_file(c, w1['id'], 'W1', 'night.psg.h5')['id']
    h1 = self.frame_eval(c, 'W1', f"LyraWidget.hdf5.open({json.dumps(f1)}).then((o) => o.h5)")
    c.eval(f"document.querySelector({json.dumps(self.card(w2['id']))}).scrollIntoView({{block: 'center'}}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => setTimeout(() => r(true), 150)))")
    f2 = self.pick_file(c, w2['id'], 'W2', 'night.psg.h5')['id']
    h2 = self.frame_eval(c, 'W2', f"LyraWidget.hdf5.open({json.dumps(f2)}).then((o) => o.h5)")
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 2)

    iso = self.frame_eval(c, 'W2', f"LyraWidget.hdf5.meta({json.dumps(h1)}, '/').then(() => 'ok', (e) => e.code)")
    self.assertEqual(iso, 'bad_handle')

    c.eval(f"document.querySelector({json.dumps(self.card(w3['id']))}).scrollIntoView({{block: 'center'}}), true")
    c.eval("new Promise((r) => requestAnimationFrame(() => setTimeout(() => r(true), 150)))")
    f3 = self.pick_file(c, w3['id'], 'W3', 'night.psg.h5')['id']
    cap_err = self.frame_eval(c, 'W3', f"LyraWidget.hdf5.open({json.dumps(f3)}).then(() => 'ok', (e) => e.code)")
    self.assertEqual(cap_err, 'too_many')

    self.frame_eval(c, 'W1', f"LyraWidget.hdf5.close({json.dumps(h1)})")
    h3 = self.frame_eval(c, 'W3', f"LyraWidget.hdf5.open({json.dumps(f3)}).then((o) => o.h5)")
    self.assertTrue(re.fullmatch(r'[0-9a-f]{32}', h3))
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 2)
    self.frame_eval(c, 'W2', f"LyraWidget.hdf5.close({json.dumps(h2)})")
    self.frame_eval(c, 'W3', f"LyraWidget.hdf5.close({json.dumps(h3)})")

  def test_send_gate_stop_teardown_focus_retention_and_lifecycle(self):
    w = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='Gate'), title='Gate', mode='live')
    c = self.owner_page()
    self.open_conv(c)
    self.seed_opfs_files(c, ['night.psg.h5'])
    self.ready(c, w['id'])

    fid = self.pick_file(c, w['id'], 'Gate', 'night.psg.h5')['id']
    h5 = self.frame_eval(c, 'Gate', f"""(async () => {{
      const o = await LyraWidget.hdf5.open({json.dumps(fid)});
      await LyraWidget.hdf5.meta(o.h5, '/');
      LyraWidget.saveLocal({{ secret: 'local-hdf5' }});
      return o.h5;
    }})()""")
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 1)

    self.click_frame_btn(c, w['id'], '#act-btn')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=5)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-allow]')
    c.wait_for("!document.querySelector('dialog.lw-files-dlg[open]')", timeout=5)
    c.wait_for(f"!!document.querySelector({json.dumps(self.card(w['id']) + ' [data-lw-files-stop]')})", timeout=5)
    c.eval("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")

    # Focus Stop and activate via Enter -> terminates worker, drops handle, retains focus inside card
    stop_sel = self.card(w['id']) + ' [data-lw-files-stop]'
    c.eval(f"document.querySelector({json.dumps(stop_sel)}).focus(), true")
    self.assertTrue(c.eval(f"!!document.activeElement && document.activeElement.matches({json.dumps(stop_sel)})"))
    c.send('Input.dispatchKeyEvent', {'type': 'rawKeyDown', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    c.send('Input.dispatchKeyEvent', {'type': 'char', 'text': '\r', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    c.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
    c.wait_for(f"!document.querySelector({json.dumps(stop_sel)})", timeout=5)
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 0)
    focus_ok = c.eval(f"""(() => {{
      const card = document.querySelector({json.dumps(self.card(w['id']))});
      const ae = document.activeElement;
      return {{ notBody: ae !== document.body, insideCard: !!card && card.contains(ae), tag: ae ? ae.tagName : '' }};
    }})()""")
    self.assertTrue(focus_ok['notBody'], focus_ok)
    self.assertTrue(focus_ok['insideCard'], focus_ok)
    after_stop = self.frame_eval(c, 'Gate', f"LyraWidget.hdf5.meta({json.dumps(h5)}, '/').then(() => 'ok', (e) => e.code)")
    self.assertEqual(after_stop, 'bad_handle')

    # Hot-swap clears W.local and terminates worker
    self.frame_eval(c, 'Gate', f"LyraWidget.hdf5.open({json.dumps(fid)})")
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 1)
    self.home.agents['dario'].call('PATCH', f"/api/v1/messages/{w['id']}/widget", {
      'expected_rev': 1,
      'html': HDF5_WIDGET_HTML.format(title='GateV2'),
    })
    c.wait_for("LyraWidgetHdf5._test.workerCount() === 0", timeout=10)
    self.frame_eval(c, 'GateV2', "true", timeout=12)
    self.assertEqual(self.frame_eval(c, 'GateV2', 'window.__restored'), 'NONE')

    # Guest-author flip revokes worker immediately via real onEvent path
    fid2 = self.pick_file(c, w['id'], 'GateV2', 'night.psg.h5')['id']
    self.frame_eval(c, 'GateV2', f"LyraWidget.hdf5.open({json.dumps(fid2)})")
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 1)
    c.eval(f"widgetsUI.onEvent('widget', {{ message_id: {w['id']}, is_guest_author: true, author_principal_id: 99, rev: 999 }}), true")
    c.wait_for("LyraWidgetHdf5._test.workerCount() === 0", timeout=5)

    # Restore owner author and confirm onAuthPurge also terminates worker
    c.eval(f"widgetsUI.onEvent('widget', {{ message_id: {w['id']}, is_guest_author: false, author_principal_id: 1, rev: 1000 }}), true")
    fid3 = self.pick_file(c, w['id'], 'GateV2', 'night.psg.h5')['id']
    self.frame_eval(c, 'GateV2', f"LyraWidget.hdf5.open({json.dumps(fid3)})")
    self.assertEqual(c.eval("LyraWidgetHdf5._test.workerCount()"), 1)
    c.eval("widgetsUI.onAuthPurge(null), true")
    c.wait_for("LyraWidgetHdf5._test.workerCount() === 0", timeout=5)

  def test_guest_viewer_local_hdf5_read(self):
    people = self.home.seed_guests()['people']
    alice_http, alice_user = people['alice']
    alice_pid = alice_user['principal_id']
    self.home.agents['dario'].call('POST', '/api/v1/checkin', {
      'instance_id': 'qa-dario', 'modes': ['queue', 'jump'], 'status': {},
      'capabilities': {'guest_widget_actions': True, 'guest_tool_mode': 'none'}})
    self.home.owner.call('PATCH', f'/api/v1/admin/guests/{alice_pid}',
                         {'can_message_agents': True, 'can_create_live_widget': True})

    w_owner = self.send_widget(self.home.agents['dario'], HDF5_WIDGET_HTML.format(title='OwnerPSG'), title='OwnerPSG', mode='live')
    w_guest = self.send_widget(alice_http, NO_HDF5_WIDGET_HTML.format(title='GuestOwn'), title='GuestOwn', mode='live',
                               controller_principal_id=self.home.ids['dario'])

    c = self.guest_page('alice')
    self.open_conv(c)
    self.seed_opfs_files(c, ['night.psg.h5'])
    for w in (w_owner, w_guest):
      c.eval(f"document.querySelector({json.dumps(self.card(w['id']))}).scrollIntoView({{block: 'center'}}), true")
      self.ready(c, w['id'])

    self.assertEqual(self.frame_eval(c, 'GuestOwn', 'window.__flags'), [False, False, False, True])

    fid = self.pick_file(c, w_owner['id'], 'OwnerPSG', 'night.psg.h5')['id']
    gres = self.frame_eval(c, 'OwnerPSG', f"""(async () => {{
      const o = await LyraWidget.hdf5.open({json.dumps(fid)});
      const s = await LyraWidget.hdf5.slice(o.h5, '/signals/C3-M2', [[1, 3]]);
      const m = await LyraWidget.hdf5.meta(o.h5, '/annotations/stages');
      return {{ bits: Array.from(s.data), dtype: s.dtype, labelNames: m.attrs.label_names, isU16: s.data instanceof Uint16Array }};
    }})()""")
    self.assertEqual(gres, {'bits': [0x3c00, 0xc100], 'dtype': '<f2', 'labelNames': ['W', 'N1', 'N2', 'N3', 'R'], 'isU16': True})

    self.click_frame_btn(c, w_owner['id'], '#act-btn')
    c.wait_for("!!document.querySelector('dialog.lw-files-dlg[open] [data-lw-files-send-allow]')", timeout=5)
    self.click(c, 'dialog.lw-files-dlg[open] [data-lw-files-send-allow]')
    c.wait_for(f"!!document.querySelector({json.dumps(self.card(w_owner['id']) + ' [data-lw-files-stop]')})", timeout=5)
    self.click(c, self.card(w_owner['id']) + ' [data-lw-files-stop]')
    c.wait_for("LyraWidgetHdf5._test.workerCount() === 0", timeout=5)


if __name__ == '__main__':
  unittest.main()
