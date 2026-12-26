"""Task #507: Fix iOS Safari P2P Audio Blob Playback.

Verifies:
1. Base CSP, OWNER_INDEX_CSP, and GUEST_INDEX_CSP all serve `media-src 'self' blob:;`
   while anonymous/guest keep `img-src 'self';` (no `img-src blob:` or `worker-src`)
   and WIDGET_FRAME_CSP keeps `media-src 'none';` + WIDGET_HDF5_WORKER_CSP stays unchanged.
2. widget-p2p.js attaches `<audio>` hidden inside `.lw-audio-host` with `playsInline` /
   `playsinline` / `webkit-playsinline` (never detached across `renderStrip()` redraws).
3. `c.onAudioError` never wipes a freshly SHA-256 + MP4-verified IndexedDB entry:
   - Retries once automatically by binding a fresh `blob:` URL from IndexedDB `getVerified()`.
   - On repeated error (or transient ABORTED/NETWORK code 1/2), keeps the verified IDB cache
     intact and shows a concise diagnostic (`Playback failed (code N)`) with a `Retry` button
     that re-binds from IndexedDB without re-downloading.
   - On `securitypolicyviolation` (`media-src` on `blob:`, in either event order vs `error`),
     preserves the verified IDB cache, invokes `host.reloadForCsp()` (loop-guarded), and shows
     a `Reload` recovery state.
   - Pre-transfer metadata codec mismatches still render `UNSUPPORTED_FORMAT` with 0 Retry buttons.
"""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.request

TESTS = Path(__file__).resolve().parent
SERVER = TESTS.parent
for _p in (SERVER, TESTS, TESTS / 'js'):
  if str(_p) not in sys.path:
    sys.path.insert(0, str(_p))

from lyra_server import web  # noqa: E402
import qa_board as board  # noqa: E402
from cdp import CHROME_REQUIRED, Chrome, find_chrome  # noqa: E402

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
WIDGET_P2P_JS = SERVER / 'lyra_server' / 'static' / 'widget-p2p.js'


class Task507CspHeaderTests(unittest.TestCase):

  def test_csp_constants_allow_blob_media_and_keep_widget_frame_closed(self):
    self.assertIn("media-src 'self' blob:;", web.CSP)
    self.assertIn("media-src 'self' blob:;", web.OWNER_INDEX_CSP)
    self.assertIn("media-src 'self' blob:;", web.GUEST_INDEX_CSP)
    self.assertNotIn("img-src 'self' blob:", web.CSP)
    self.assertNotIn('worker-src', web.CSP)
    self.assertNotIn("img-src 'self' blob:", web.GUEST_INDEX_CSP)
    self.assertNotIn('worker-src', web.GUEST_INDEX_CSP)
    self.assertIn("img-src 'self' blob:;", web.OWNER_INDEX_CSP)
    self.assertIn("worker-src 'self';", web.OWNER_INDEX_CSP)
    self.assertIn("media-src 'none';", web.WIDGET_FRAME_CSP)
    self.assertNotIn("media-src 'self'", web.WIDGET_FRAME_CSP)
    self.assertIn("connect-src 'none'; worker-src 'none'", web.WIDGET_HDF5_WORKER_CSP)

  def test_live_index_and_widget_frame_csp_headers_across_roles(self):
    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    fx = home.seed_guests()
    guest_client, _ = fx['people']['alice']

    def fetch_headers(path, cookie=None):
      hdrs = {'Cookie': cookie} if cookie else {}
      req = urllib.request.Request(home.base + path, headers=hdrs)
      with NO_PROXY.open(req, timeout=10) as resp:
        self.assertEqual(resp.status, 200)
        return dict(resp.headers.items())

    # Anonymous / and /guest both receive media-src 'self' blob:; without owner img/worker expansion.
    for path in ('/', '/guest'):
      h_anon = fetch_headers(path)
      csp_anon = h_anon['Content-Security-Policy']
      self.assertIn("media-src 'self' blob:;", csp_anon)
      self.assertIn("img-src 'self';", csp_anon)
      self.assertNotIn("img-src 'self' blob:", csp_anon)
      self.assertNotIn('worker-src', csp_anon)
      self.assertIn('Cookie', h_anon.get('Vary', ''))

    # Guest / and Owner / receive media-src 'self' blob:; and distinct role ETags.
    h_anon_root = fetch_headers('/')
    h_guest = fetch_headers('/', cookie=guest_client.cookie)
    h_owner = fetch_headers('/', cookie=home.owner.cookie)
    self.assertIn("media-src 'self' blob:;", h_guest['Content-Security-Policy'])
    self.assertNotIn("img-src 'self' blob:", h_guest['Content-Security-Policy'])
    self.assertIn("media-src 'self' blob:;", h_owner['Content-Security-Policy'])
    self.assertIn("img-src 'self' blob:;", h_owner['Content-Security-Policy'])
    self.assertNotEqual(h_anon_root['ETag'], h_guest['ETag'])
    self.assertNotEqual(h_anon_root['ETag'], h_owner['ETag'])
    self.assertNotEqual(h_guest['ETag'], h_owner['ETag'])

    # widget-frame.html remains strictly locked down with media-src 'none';.
    h_frame = fetch_headers('/static/widget-frame.html')
    self.assertEqual(h_frame['Content-Security-Policy'], web.WIDGET_FRAME_CSP)
    self.assertIn("media-src 'none';", h_frame['Content-Security-Policy'])


NODE_VERIFY_SCRIPT = r"""
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const srcPath = process.argv[2];
const m4aB64 = process.argv[3];

// Load widget-p2p.js directly into globalThis.
eval(fs.readFileSync(srcPath, 'utf8'));
const P2P = globalThis.LyraWidgetP2P;
assert.ok(P2P && typeof P2P.create === 'function', 'LyraWidgetP2P missing');

function buildMp4() {
  return new Uint8Array(Buffer.from(m4aB64, 'base64'));
}

function createMockIDB() {
  const dbs = new Map();
  function mkReq(fn, onDone, onFail) {
    const r = { result: undefined, error: null, onsuccess: null, onerror: null };
    queueMicrotask(() => {
      try {
        r.result = fn();
        if (r.onsuccess) r.onsuccess({ target: r });
      } catch (e) {
        r.error = e;
        if (r.onerror) r.onerror({ target: r });
        if (onFail) onFail(e);
      } finally {
        if (onDone) onDone();
      }
    });
    return r;
  }
  return {
    getRawStore(name, store) { return dbs.get(name)?.stores.get(store)?.rows || new Map(); },
    open(name) {
      const req = { result: null, error: null, onupgradeneeded: null, onsuccess: null, onerror: null };
      queueMicrotask(() => {
        let entry = dbs.get(name);
        const created = !entry;
        if (!entry) {
          entry = { stores: new Map() };
          dbs.set(name, entry);
        }
        const db = {
          objectStoreNames: { contains: (s) => entry.stores.has(s) },
          onversionchange: null,
          createObjectStore(s, opts) {
            const st = { keyPath: opts.keyPath, rows: new Map(), indexes: new Map() };
            entry.stores.set(s, st);
            return { createIndex(idxName, kp) { st.indexes.set(idxName, kp); } };
          },
          transaction(names) {
            const tx = { oncomplete: null, onerror: null, onabort: null, error: null };
            let pending = 0;
            let failed = false;
            const maybeDone = () => {
              if (!failed && pending === 0) queueMicrotask(() => { if (!failed && tx.oncomplete) tx.oncomplete(); });
            };
            const abortWith = (e) => {
              if (failed) return;
              failed = true;
              tx.error = e;
              queueMicrotask(() => {
                if (tx.onerror) tx.onerror();
                if (tx.onabort) tx.onabort();
              });
            };
            tx.objectStore = (sn) => {
              const st = entry.stores.get(sn);
              const wrap = (fn) => {
                pending++;
                return mkReq(fn, () => { pending--; maybeDone(); }, abortWith);
              };
              return {
                get: (k) => wrap(() => st.rows.get(k)),
                getAll: () => wrap(() => Array.from(st.rows.values())),
                put: (v) => wrap(() => { st.rows.set(v[st.keyPath], v); return v[st.keyPath]; }),
                delete: (k) => wrap(() => { st.rows.delete(k); }),
                clear: () => wrap(() => { st.rows.clear(); }),
                index: (idxName) => {
                  const kp = st.indexes.get(idxName);
                  return {
                    getAll: (q) => wrap(() => Array.from(st.rows.values()).filter((row) => q === undefined || row[kp] === q)),
                    getAllKeys: (q) => wrap(() => Array.from(st.rows.values()).filter((row) => q === undefined || row[kp] === q).map((row) => row[st.keyPath])),
                  };
                },
              };
            };
            queueMicrotask(maybeDone);
            return tx;
          },
          close() {},
        };
        req.result = db;
        if (created && req.onupgradeneeded) req.onupgradeneeded({ target: req });
        if (req.onsuccess) req.onsuccess({ target: req });
      });
      return req;
    },
    deleteDatabase(name) { dbs.delete(name); return mkReq(() => undefined); },
  };
}

function mkDom() {
  const docListeners = new Map();
  const createdAudios = [];
  const mkEl = (tag) => {
    const attrs = {};
    const kids = [];
    const listeners = new Map();
    const node = {
      tagName: String(tag || 'DIV').toUpperCase(),
      isConnected: true, hidden: false, disabled: false, dataset: {}, style: {},
      classList: { _s: new Set(), add(...xs) { xs.forEach((x) => this._s.add(x)); }, remove(...xs) { xs.forEach((x) => this._s.delete(x)); }, contains(x) { return this._s.has(x); } },
      className: '', textContent: '', parentNode: null, paused: true, currentTime: 0, duration: 30, readyState: 2, preload: '', src: '',
      playsInline: false, error: null,
      children: kids,
      append(...xs) { xs.forEach((x) => { if (x) { x.parentNode = node; kids.push(x); } }); },
      replaceChildren(...xs) { kids.length = 0; this.append(...xs); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      removeAttribute(k) { delete attrs[k]; if (k === 'src') node.src = ''; },
      addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
      removeEventListener(t, fn) { if (!listeners.has(t)) return; listeners.set(t, listeners.get(t).filter((x) => x !== fn)); },
      dispatchEvent(ev) { [...(listeners.get(ev.type) || [])].forEach((fn) => fn(ev)); },
      click() { node.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} }); },
      contains(target) { return target === node || kids.some((k) => k && k.contains && k.contains(target)); },
      querySelectorAll(sel) {
        const out = [];
        const walk = (n) => {
          for (const k of (n.children || [])) {
            if (sel === '.lw-audio-btn' && String(k.className || '').split(/\s+/).includes('lw-audio-btn')) out.push(k);
            walk(k);
          }
        };
        walk(node);
        return out;
      },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
      canPlayType() { return 'probably'; },
      load() {},
      play() { node.paused = false; node.dispatchEvent({ type: 'play' }); return Promise.resolve(); },
      pause() { node.paused = true; },
    };
    if (tag === 'audio') createdAudios.push(node);
    return node;
  };
  const doc = {
    activeElement: null,
    body: mkEl('body'),
    createElement: mkEl,
    createElementNS: (_ns, t) => mkEl(t),
    getElementById: () => null,
    addEventListener(t, fn) { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
    removeEventListener(t, fn) { if (!docListeners.has(t)) return; docListeners.set(t, docListeners.get(t).filter((x) => x !== fn)); },
    dispatchEvent(ev) { [...(docListeners.get(ev.type) || [])].forEach((fn) => fn(ev)); },
    docListenerCount(t) { return (docListeners.get(t) || []).length; },
  };
  return { doc, mkEl, createdAudios };
}

(async () => {
  const { doc, mkEl, createdAudios } = mkDom();
  const idb = createMockIDB();
  const m4aBytes = buildMp4();
  const m4aSha = P2P.sha256Hex(m4aBytes);
  let urlSeq = 0;
  let sessionCount = 0;
  let cspReloadCalls = 0;
  const sessionStore = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (sessionStore.has(k) ? sessionStore.get(k) : null),
    setItem: (k, v) => sessionStore.set(k, String(v)),
    removeItem: (k) => sessionStore.delete(k),
  };
  globalThis.document = doc;
  globalThis.URL = { createObjectURL: () => 'blob:http://127.0.0.1:8080/b-' + (++urlSeq), revokeObjectURL: () => {} };
  globalThis.location = { origin: 'http://127.0.0.1:8080' };
  globalThis.indexedDB = idb;

  const directOfferSdp = 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=fingerprint:sha-256 ' + Array(32).fill('AA').join(':') + '\r\na=sctp-port:5000\r\na=candidate:1 1 udp 2122260223 192.0.2.10 50000 typ host\r\n';
  const directAnswerSdp = 'v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=fingerprint:sha-256 ' + Array(32).fill('BB').join(':') + '\r\na=sctp-port:5000\r\na=candidate:1 1 udp 2122260223 192.0.2.20 50001 typ host\r\n';

  class MockPC {
    constructor() { this.connectionState = 'new'; this.iceConnectionState = 'new'; this.iceGatheringState = 'complete'; }
    createDataChannel() {
      const dc = {
        readyState: 'connecting', bufferedAmount: 0, onopen: null, onmessage: null, onerror: null, onclose: null,
        send(raw) {
          const msg = JSON.parse(raw);
          if (msg.type === 'READY') {
            dc.onmessage({ data: JSON.stringify({ type: 'MANIFEST', v: 1, transfer_id: msg.transfer_id, asset_id: 1, sha256: m4aSha, size: m4aBytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2', chunk_size: m4aBytes.length, chunk_count: 1 }) });
          } else if (msg.type === 'ACCEPT') {
            dc.onmessage({ data: P2P.encodeDataFrame(0, 0, new Uint8Array(m4aBytes)) });
            dc.onmessage({ data: JSON.stringify({ type: 'END', v: 1, transfer_id: msg.transfer_id, sha256: m4aSha, size: m4aBytes.length, chunk_count: 1 }) });
          }
        },
        close() { dc.readyState = 'closed'; },
      };
      this._dc = dc;
      return dc;
    }
    async createOffer() { return { type: 'offer', sdp: directOfferSdp }; }
    async setLocalDescription(d) { this.localDescription = d; }
    async setRemoteDescription() {
      setTimeout(() => {
        if (this.connectionState === 'closed') return;
        this.iceConnectionState = 'connected';
        this.connectionState = 'connected';
        this._dc.readyState = 'open';
        this._dc.onopen && this._dc.onopen();
      }, 5);
    }
    async getStats() {
      return new Map([
        ['t1', { id: 't1', type: 'transport', selectedCandidatePairId: 'p1' }],
        ['p1', { id: 'p1', type: 'candidate-pair', localCandidateId: 'l1', remoteCandidateId: 'r1' }],
        ['l1', { id: 'l1', type: 'local-candidate', candidateType: 'host' }],
        ['r1', { id: 'r1', type: 'remote-candidate', candidateType: 'host' }],
      ]);
    }
    close() { this.connectionState = 'closed'; }
  }
  globalThis.RTCPeerConnection = MockPC;

  let assetMime = 'audio/mp4', assetCodec = 'mp4a.40.2';
  const ui = P2P.create({
    viewerId: () => 7, convId: () => 50, orgKey: () => 'http://127.0.0.1:8080',
    isGuest: () => false, accountGen: () => 1,
    reloadForCsp: () => { cspReloadCalls++; },
    api: async (_m, p) => {
      if (p.endsWith('/audio/assets')) {
        return {
          ice_servers: [{ urls: ['stun:stun.example.invalid:3478'] }], allow_guest_audio: false, can_transfer: true,
          assets: [{ id: 1, sha256: m4aSha, size: m4aBytes.length, mime: assetMime, codec: assetCodec, duration_ms: 1000, title: 'Track 507', source_online: true }],
        };
      }
      if (p.endsWith('/audio/sessions')) {
        sessionCount++;
        return { session_id: 'sid_507_' + sessionCount + '_0123456789abcdef', transfer_id: 'tid_507_' + sessionCount, mode: 'direct' };
      }
      if (p.includes('/signal?wait=')) return { status: 'answered', answer_sdp: directAnswerSdp };
      return { ok: true };
    },
  });

  const dbName = P2P.dbNameFor('http://127.0.0.1:8080', 7);

  // 1. Fresh transfer attaches <audio> inside audioHost with playsInline, preserves IDB on error, retries once from IDB,
  //    shows Retry + code 4 on second failure, and clicking Retry re-binds from IDB with 0 extra WebRTC sessions.
  const W1 = { key: 'local:501', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W1, 1);
  await ui.play(W1, 1);
  for (let i = 0; i < 60 && ui.getControllerState(W1.key)?.state !== P2P.STATES.CACHED; i++) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED);
  assert.strictEqual(sessionCount, 1);
  const a1 = W1.audioHost.children.find((n) => n.tagName === 'AUDIO');
  assert.ok(a1, 'W1.audioHost must contain mounted <audio>');
  assert.strictEqual(a1.playsInline, true, 'audio.playsInline must be true');
  assert.strictEqual(a1.getAttribute('playsinline'), '', 'playsinline attr required');
  assert.strictEqual(a1.getAttribute('webkit-playsinline'), '', 'webkit-playsinline attr required');
  assert.strictEqual(a1.hidden, true, 'audio element must stay hidden');
  assert.strictEqual(a1.parentNode, W1.audioHost, 'audio element must be mounted in W.audioHost');
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1);

  const url1 = a1.src;
  a1.error = { code: 4, message: 'MEDIA_ERR_SRC_NOT_SUPPORTED' };
  a1.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED, 'first error retries once from IDB');
  assert.notStrictEqual(a1.src, url1, 'retry must bind a fresh blob: URL');
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'IDB entry preserved after first error');

  // Second error after retry -> UNSUPPORTED_FORMAT with code 4 + Retry button, IDB STILL preserved, CSP listener detached.
  a1.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.UNSUPPORTED_FORMAT);
  assert.ok(String(ui.getControllerState(W1.key).error || '').includes('code 4'));
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'IDB entry preserved after second error');
  assert.strictEqual(doc.docListenerCount('securitypolicyviolation'), 0, 'exhausted code 4 error must detach CSP listener after 1 tick');
  const retryBtn = W1.audioHost.querySelector('.lw-audio-btn');
  assert.ok(retryBtn && retryBtn.textContent === 'Retry', 'Retry button must be rendered on post-transfer playback error');

  // Clicking Retry re-binds from IDB with ZERO new WebRTC sessions!
  const url2 = a1.src;
  retryBtn.click();
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(sessionCount, 1, 'Retry must reuse verified IDB cache without re-downloading');
  assert.strictEqual(ui.getControllerState(W1.key).state, P2P.STATES.CACHED);
  assert.ok(a1.src && a1.src !== url2);
  a1.error = null;
  a1.dispatchEvent({ type: 'loadedmetadata' });
  assert.strictEqual(doc.docListenerCount('securitypolicyviolation'), 0, 'loadedmetadata must detach CSP listener');

  // 2. Transient error (code 1 ABORTED / code 2 NETWORK) on fromCache track preserves IDB and offers Retry!
  const W2 = { key: 'local:501-cached', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W2, 1);
  assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.CACHED);
  const a2 = W2.audioHost.children.find((n) => n.tagName === 'AUDIO');
  assert.ok(a2 && a2.src, 'W2.audioHost must contain mounted <audio> with bound blob: src');
  const cachedUrl1 = a2.src;
  a2.error = { code: 2, message: 'MEDIA_ERR_NETWORK' };
  a2.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.CACHED, 'transient code 2 retries once from IDB');
  assert.notStrictEqual(a2.src, cachedUrl1);
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'transient error must not delete cached IDB entry');
  a2.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.UNSUPPORTED_FORMAT);
  assert.ok(String(ui.getControllerState(W2.key).error || '').includes('code 2'));
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1);
  assert.strictEqual(doc.docListenerCount('securitypolicyviolation'), 0, 'exhausted code 2 error must detach CSP listener immediately');
  assert.strictEqual(W2.audioHost.querySelector('.lw-audio-btn')?.textContent, 'Retry');

  // 3. CSP securitypolicyviolation BEFORE error -> preserves IDB, invokes reloadForCsp once, shows Reload button.
  sessionStore.clear();
  cspReloadCalls = 0;
  W2.audioHost.querySelector('.lw-audio-btn').click();
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W2.key).state, P2P.STATES.CACHED);
  doc.dispatchEvent({ type: 'securitypolicyviolation', effectiveDirective: 'media-src', blockedURI: a2.src, target: a2 });
  a2.error = { code: 4, message: 'blocked' };
  a2.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(cspReloadCalls, 1, 'CSP violation must call host.reloadForCsp()');
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'CSP violation must never delete IDB cache');
  assert.ok(String(ui.getControllerState(W2.key).error || '').includes('security policy'));
  assert.strictEqual(W2.audioHost.querySelector('.lw-audio-btn')?.textContent, 'Reload');

  // 4. CSP securitypolicyviolation arriving AFTER error on a cached track (loop guard suppresses second auto-reload, keeps IDB & Reload button).
  const W4 = { key: 'local:501-csp-after-err', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W4, 1);
  const a4 = W4.audioHost.children.find((n) => n.tagName === 'AUDIO');
  assert.ok(a4 && a4.src, 'W4 must bind cached blob: src');
  a4.error = { code: 4, message: 'blocked' };
  a4.dispatchEvent({ type: 'error' });
  doc.dispatchEvent({ type: 'securitypolicyviolation', violatedDirective: "media-src 'self'", blockedURI: 'blob', target: a4 });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(cspReloadCalls, 1, 'a tab reloads by itself only once');
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'late CSP violation must keep IDB cache intact');
  assert.strictEqual(W4.audioHost.querySelector('.lw-audio-btn')?.textContent, 'Reload');

  // 4b. One automatic reload per tab, none without working tab storage (throwing or non-persisting).
  const origSessionStorage = globalThis.sessionStorage;
  const reloadBeforeNoStorage = cspReloadCalls;
  // Throwing sessionStorage (e.g. strict private mode / QuotaExceededError) fails closed.
  globalThis.sessionStorage = {
    getItem() { throw new Error('SecurityError'); },
    setItem() { throw new Error('QuotaExceededError'); },
    removeItem() { throw new Error('SecurityError'); },
  };
  const W5 = { key: 'local:501-throwing-ss', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W5, 1);
  const a5 = W5.audioHost.children.find((n) => n.tagName === 'AUDIO');
  doc.dispatchEvent({ type: 'securitypolicyviolation', effectiveDirective: 'media-src', blockedURI: a5.src, target: a5 });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(cspReloadCalls, reloadBeforeNoStorage, 'throwing sessionStorage must fail closed (no auto-reload)');
  assert.strictEqual(idb.getRawStore(dbName, 'assets').size, 1, 'IDB preserved on throwing sessionStorage CSP block');
  assert.strictEqual(W5.audioHost.querySelector('.lw-audio-btn')?.textContent, 'Reload');
  // Non-persisting stub sessionStorage also fails closed.
  globalThis.sessionStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
  const W5a = { key: 'local:501-noop-ss', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W5a, 1);
  const a5a = W5a.audioHost.children.find((n) => n.tagName === 'AUDIO');
  doc.dispatchEvent({ type: 'securitypolicyviolation', effectiveDirective: 'media-src', blockedURI: a5a.src, target: a5a });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(cspReloadCalls, reloadBeforeNoStorage, 'non-persisting sessionStorage must fail closed');
  // Same tab much later (old timestamp '1'): still no second automatic reload.
  globalThis.sessionStorage = origSessionStorage;
  sessionStore.set('lyra.audio.cspReloadAt', '1');
  const W5b = { key: 'local:501-later-visit', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W5b, 1);
  const a5b = W5b.audioHost.children.find((n) => n.tagName === 'AUDIO');
  doc.dispatchEvent({ type: 'securitypolicyviolation', effectiveDirective: 'media-src', blockedURI: a5b.src, target: a5b });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(cspReloadCalls, reloadBeforeNoStorage, 'a tab with an existing reload note never reloads automatically again');
  assert.strictEqual(W5b.audioHost.querySelector('.lw-audio-btn')?.textContent, 'Reload');

  // 4c. Sibling <audio> CSP target filter: violation explicitly targeting sibling <audio> must not affect other controllers.
  const W6 = { key: 'local:501-sib-a', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  const W7 = { key: 'local:501-sib-b', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W6, 1);
  await ui.present(W7, 1);
  const a6 = W6.audioHost.children.find((n) => n.tagName === 'AUDIO');
  const a7 = W7.audioHost.children.find((n) => n.tagName === 'AUDIO');
  doc.dispatchEvent({ type: 'securitypolicyviolation', effectiveDirective: 'media-src', blockedURI: a7.src, target: a7 });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(ui.getControllerState(W7.key).state, P2P.STATES.UNSUPPORTED_FORMAT, 'targeted sibling must enter Reload state');
  assert.strictEqual(ui.getControllerState(W6.key).state, P2P.STATES.CACHED, 'unrelated sibling must stay CACHED');
  a6.dispatchEvent({ type: 'loadedmetadata' });

  // 4d. Async IDB playback-intent & single-audible fence in BOTH onAudioError and retryPlayback().
  //     (i) pause() during async IDB retry inside onAudioError binds CACHED without auto-playing.
  const W8 = { key: 'local:501-fence-err', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  const W9 = { key: 'local:501-fence-sib', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W8, 1);
  await ui.present(W9, 1);
  await ui.play(W8, 1);
  assert.strictEqual(ui.getControllerState(W8.key).playing, true);
  const a8 = W8.audioHost.children.find((n) => n.tagName === 'AUDIO');
  a8.error = { code: 2, message: 'MEDIA_ERR_NETWORK' };
  a8.dispatchEvent({ type: 'error' });
  ui.pause(W8, 1);
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8.key).state, P2P.STATES.CACHED, 'paused onAudioError retry must still bind CACHED');
  assert.strictEqual(ui.getControllerState(W8.key).playing, false, 'paused onAudioError retry must not auto-play');
  assert.strictEqual(a8.paused, true);

  //     (ii) Sibling play() during async IDB retry inside onAudioError binds CACHED without stealing audible focus.
  const W8b = { key: 'local:501-fence-err-2', mid: 501, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W8b, 1);
  await ui.play(W8b, 1);
  assert.strictEqual(ui.getAudibleKey(), W8b.key);
  const a8b = W8b.audioHost.children.find((n) => n.tagName === 'AUDIO');
  a8b.error = { code: 2, message: 'MEDIA_ERR_NETWORK' };
  a8b.dispatchEvent({ type: 'error' });
  await ui.play(W9, 1);
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8b.key).state, P2P.STATES.CACHED, 'superseded onAudioError retry binds CACHED');
  assert.strictEqual(ui.getControllerState(W8b.key).playing, false, 'superseded onAudioError retry must not auto-play');
  assert.strictEqual(ui.getControllerState(W9.key).playing, true, 'sibling W9 must remain playing');
  assert.strictEqual(ui.getAudibleKey(), W9.key, 'sibling W9 must keep single-audible ownership');

  //     (iii) pause() during async retryPlayback() (via Retry button) binds CACHED without auto-playing.
  ui.pause(W9, 1);
  a8.error = { code: 2, message: 'MEDIA_ERR_NETWORK' };
  a8.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  a8.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8.key).state, P2P.STATES.UNSUPPORTED_FORMAT);
  W8.audioHost.querySelector('.lw-audio-btn').click();
  ui.pause(W8, 1);
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8.key).state, P2P.STATES.CACHED, 'paused retryPlayback must bind CACHED');
  assert.strictEqual(ui.getControllerState(W8.key).playing, false, 'paused retryPlayback must not auto-play');

  //     (iv) Sibling play() during async retryPlayback() (via ui.play) binds CACHED without stealing audible focus.
  a8.error = { code: 2, message: 'MEDIA_ERR_NETWORK' };
  a8.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  a8.dispatchEvent({ type: 'error' });
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8.key).state, P2P.STATES.UNSUPPORTED_FORMAT);
  const retryPlayPromise = ui.play(W8, 1);
  await ui.play(W9, 1);
  await retryPlayPromise;
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(ui.getControllerState(W8.key).state, P2P.STATES.CACHED, 'superseded retryPlayback must bind CACHED');
  assert.strictEqual(ui.getControllerState(W8.key).playing, false, 'superseded retryPlayback must not auto-play');
  assert.strictEqual(ui.getControllerState(W9.key).playing, true, 'sibling W9 stays playing');
  assert.strictEqual(ui.getAudibleKey(), W9.key, 'sibling W9 keeps single-audible focus');

  // 5. True pre-transfer metadata format mismatch still has ZERO Retry buttons.
  assetMime = 'audio/ogg'; assetCodec = 'opus';
  const W3 = { key: 'local:503', mid: 503, convId: 50, staged: false, m: { conversation_id: 50 }, card: mkEl('div'), audioHost: mkEl('div') };
  await ui.present(W3, 1);
  assert.strictEqual(ui.getControllerState(W3.key).state, P2P.STATES.UNSUPPORTED_FORMAT);
  assert.strictEqual(W3.audioHost.querySelectorAll('.lw-audio-btn').length, 0, 'pre-transfer unsupported codec must not render Retry');

  ui.dropAccount();
  assert.strictEqual(doc.docListenerCount('securitypolicyviolation'), 0, 'dropAccount must remove all CSP listeners');
  console.log('NODE_TASK507_OK');
})().catch((err) => { console.error(err); process.exit(1); });
"""


class Task507FrontendUnitTests(unittest.TestCase):

  @unittest.skipUnless(shutil.which('node'), 'node is not on PATH')
  def test_widget_p2p_retry_csp_playsinline_and_cache_preservation(self):
    from test_task373_e2e import build_test_m4a

    node = shutil.which('node')
    m4a_bytes, _, _ = build_test_m4a(num_frames=8, pad_per_frame=64)
    m4a_b64 = base64.b64encode(m4a_bytes).decode('ascii')
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as tf:
      tf.write(NODE_VERIFY_SCRIPT)
      script_path = tf.name
    try:
      out = subprocess.run(
        [node, script_path, str(WIDGET_P2P_JS), m4a_b64],
        capture_output=True, text=True, timeout=30,
      )
      self.assertEqual(out.returncode, 0, f'stdout:\n{out.stdout}\nstderr:\n{out.stderr}')
      self.assertIn('NODE_TASK507_OK', out.stdout)
    finally:
      Path(script_path).unlink(missing_ok=True)


@unittest.skipUnless(os.environ.get('LYRA_BROWSER_TESTS') == '1', 'set LYRA_BROWSER_TESTS=1 to run Chrome tests')
class Task507AudioPlaybackE2E(unittest.TestCase):

  @classmethod
  def setUpClass(cls):
    if not find_chrome():
      raise RuntimeError(CHROME_REQUIRED)

  def test_real_chrome_audio_attached_playsinline_retry_and_csp_preservation(self):
    from test_task373_e2e import build_test_m4a

    home = board.SeededBoard()
    self.addCleanup(home.close)
    home.seed()
    fixture_bytes, fixture_sha, fixture_dur_ms = build_test_m4a(num_frames=48, pad_per_frame=256)

    c = Chrome().open_page(390, 844, mobile=True)
    self.addCleanup(c.close)
    name, _, value = home.owner.cookie.partition('=')
    c.send('Network.setCookie', {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'})
    c.send('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': 'dark'}]})
    c.navigate(home.base + '/')
    c.wait_for("!!S.board && $('live').classList.contains('on')", timeout=20)
    c.eval("ensureWidgetAudio().then(() => true)")
    c.wait_for("!!window.LyraWidgetP2P && typeof LyraWidgetP2P.create === 'function'", timeout=10)

    # Exercise real Chromium DOM + real IndexedDB + real Blob URL + real <audio> element.
    b64_fixture = base64.b64encode(fixture_bytes).decode('ascii')
    res = c.eval(f'''(async () => {{
      const P2P = window.LyraWidgetP2P;
      const rawBin = atob({json.dumps(b64_fixture)});
      const bytes = new Uint8Array(rawBin.length);
      for (let i = 0; i < rawBin.length; i++) bytes[i] = rawBin.charCodeAt(i);
      const sha = {json.dumps(fixture_sha)};
      const durMs = {int(fixture_dur_ms)};
      let reloadCalls = 0;
      sessionStorage.removeItem('lyra.audio.cspReloadAt');

      const card = document.createElement('div');
      card.className = 'lw-card is-expanded';
      const audioHost = document.createElement('div');
      audioHost.className = 'lw-audio-host';
      card.append(audioHost);
      document.body.append(card);

      const W = {{ key: 'local:50701', mid: 50701, convId: 1, staged: false, m: {{ conversation_id: 1 }}, card, audioHost }};
      const pid = S.me.principal_id;
      const store = P2P.createCacheStore({{ origin: location.origin, principalId: pid }});
      await store.commitVerified({{
        meta: {{ org: location.origin, principalId: pid, convId: 1, messageId: 50701, assetId: 1, sha256: sha, title: 'Phone Audio', mime: 'audio/mp4', codec: 'mp4a.40.2', durationMs: durMs }},
        bytes: bytes.buffer.slice(0),
        transferId: 't507-chrome-1',
      }});

      const ui = P2P.create({{
        viewerId: () => pid,
        convId: () => 1,
        orgKey: () => location.origin,
        isGuest: () => false,
        accountGen: () => 1,
        reloadForCsp: () => {{ reloadCalls++; }},
        api: async () => ({{
          ice_servers: [], allow_guest_audio: false, can_transfer: true,
          assets: [{{ id: 1, sha256: sha, size: bytes.length, mime: 'audio/mp4', codec: 'mp4a.40.2', duration_ms: durMs, title: 'Phone Audio', source_online: true }}],
        }}),
      }});

      await ui.present(W, 1);
      const audioEl = audioHost.querySelector('audio.lw-audio-el');
      const attached = !!audioEl && audioEl.isConnected && audioEl.parentNode === audioHost;
      const inlineOk = !!audioEl && audioEl.playsInline === true && audioEl.hasAttribute('playsinline') && audioEl.hasAttribute('webkit-playsinline') && audioEl.hidden === true;

      // Wait for real Chromium <audio> to decode metadata of the verified M4A blob.
      await new Promise((res2, rej2) => {{
        if (audioEl.readyState >= 1) return res2();
        const t = setTimeout(() => rej2(new Error('loadedmetadata timeout')), 6000);
        audioEl.addEventListener('loadedmetadata', () => {{ clearTimeout(t); res2(); }}, {{ once: true }});
        audioEl.addEventListener('error', () => {{ clearTimeout(t); rej2(new Error('audio decode error')); }}, {{ once: true }});
      }});
      const decodedReadyState = audioEl.readyState;

      // Simulate transient MEDIA_ERR_NETWORK (code 2) -> must NOT delete IDB, retries once with fresh blob URL.
      const firstSrc = audioEl.src;
      Object.defineProperty(audioEl, 'error', {{ value: {{ code: 2, message: 'network blip' }}, configurable: true }});
      audioEl.dispatchEvent(new Event('error'));
      await new Promise((r) => setTimeout(r, 150));
      const afterRetry1State = ui.getControllerState(W.key).state;
      const retrySrc = audioEl.src;
      const stillSameNode = audioHost.querySelector('audio.lw-audio-el') === audioEl;

      // Second transient error -> UNSUPPORTED_FORMAT with Retry button + code 2, IDB STILL intact.
      audioEl.dispatchEvent(new Event('error'));
      await new Promise((r) => setTimeout(r, 150));
      const afterRetry2 = ui.getControllerState(W.key);
      const retryBtn = audioHost.querySelector('.lw-audio-btn');
      const retryBtnText = retryBtn ? retryBtn.textContent : '';
      const idbAfterErr = (await store.listForWidget('50701')).length;

      // Clear mocked error and click Retry -> re-binds from IDB cleanly back to cached!
      delete audioEl.error;
      retryBtn.click();
      await new Promise((r) => setTimeout(r, 150));
      const afterManualRetry = ui.getControllerState(W.key).state;
      const recoveredSrc = audioEl.src;

      // Simulate CSP media-src securitypolicyviolation on a fresh bind before loadedmetadata settles.
      const card2 = document.createElement('div');
      card2.className = 'lw-card is-expanded';
      const audioHost2 = document.createElement('div');
      audioHost2.className = 'lw-audio-host';
      card2.append(audioHost2);
      document.body.append(card2);
      const W2 = {{ key: 'local:50702', mid: 50701, convId: 1, staged: false, m: {{ conversation_id: 1 }}, card: card2, audioHost: audioHost2 }};
      await ui.present(W2, 1);
      const audioEl2 = audioHost2.querySelector('audio.lw-audio-el');
      const cspEv = new Event('securitypolicyviolation');
      Object.defineProperty(cspEv, 'effectiveDirective', {{ value: 'media-src' }});
      Object.defineProperty(cspEv, 'blockedURI', {{ value: audioEl2.src || 'blob' }});
      document.dispatchEvent(cspEv);
      await new Promise((r) => setTimeout(r, 80));
      const afterCsp = ui.getControllerState(W2.key);
      const reloadBtnText = audioHost2.querySelector('.lw-audio-btn')?.textContent || '';
      const idbAfterCsp = (await store.listForWidget('50701')).length;

      ui.dropAccount();
      await store.deleteForWidget(50701);
      store.close();
      card.remove();
      card2.remove();
      return {{
        attached, inlineOk, decodedReadyState, firstSrc, retrySrc, stillSameNode,
        afterRetry1State, afterRetry2, retryBtnText, idbAfterErr,
        afterManualRetry, recoveredSrc, afterCsp, reloadBtnText, idbAfterCsp, reloadCalls,
      }};
    }})()''')

    self.assertTrue(res['attached'], res)
    self.assertTrue(res['inlineOk'], res)
    self.assertGreaterEqual(res['decodedReadyState'], 1, res)
    self.assertEqual(res['afterRetry1State'], 'cached', res)
    self.assertNotEqual(res['firstSrc'], res['retrySrc'], res)
    self.assertTrue(res['stillSameNode'], res)
    self.assertEqual(res['afterRetry2']['state'], 'unsupported_format', res)
    self.assertIn('code 2', res['afterRetry2']['error'], res)
    self.assertEqual(res['retryBtnText'], 'Retry', res)
    self.assertEqual(res['idbAfterErr'], 1, res)
    self.assertEqual(res['afterManualRetry'], 'cached', res)
    self.assertTrue(res['recoveredSrc'].startswith('blob:'), res)
    self.assertEqual(res['afterCsp']['state'], 'unsupported_format', res)
    self.assertIn('security policy', res['afterCsp']['error'], res)
    self.assertEqual(res['reloadBtnText'], 'Reload', res)
    self.assertEqual(res['idbAfterCsp'], 1, res)
    self.assertEqual(res['reloadCalls'], 1, res)
    self.assertEqual([p for p in c.console_problems() if '/static/avatars/' not in p], [])

  def test_blocked_blob_policy_reloads_the_board_only_once(self):
    """A widget shows its cached player on every load while blob: media stays blocked (an extension, a proxy)."""
    import test_task373_e2e as audio

    strict, loads = {'on': False}, []

    class Narrow(audio._AudioProxyHandler):
      def _relay(self, conn, u, path, body, headers, entry):
        if u.path == '/':
          loads.append(u.path)
        return super()._relay(conn, u, path, body, headers, entry)

      def send_header(self, name, value):
        if strict['on'] and name.lower() == 'content-security-policy':
          value = value.replace("media-src 'self' blob:;", "media-src 'self';")
        super().send_header(name, value)

    html = audio.AUDIO_WIDGET_HTML.replace(
      '</script>', "  setTimeout(() => document.getElementById('show').click(), 300);\n</script>")
    full = """(() => { const set = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) {
      if (this === window.sessionStorage && window.name === 'full') throw new DOMException('full', 'QuotaExceededError');
      return set.call(this, k, v); }; })()"""
    with mock.patch.object(audio, '_AudioProxyHandler', Narrow):
      t = audio.Task373E2E('test_ordinary_widget_loads_zero_p2p_and_keeps_more_menu')
      t.setUpClass()
      self.addCleanup(t.doCleanups)
      t.setUp()
      mid = t.send_widget(html)['id']
      t.broker.add_asset(mid, asset_id=1, title='Track', source_online=True)
      t.open_sender(mid)
      c = t.open_page(init_js=full)
      t.open_conv(c)
      t.wait_ready(c, mid)
      t.wait_audio_state(c, mid, 'uncached')
      c.eval(f'document.querySelector({json.dumps(t.card(mid) + " .lw-audio-primary")}).click(), true')
      t.wait_audio_state(c, mid, 'cached', timeout=20)
      strict['on'] = True
      blocked = f'document.querySelector({json.dumps(t.card(mid) + " .lw-audio")})?.dataset.audioState === "unsupported_format"'

      def reload(before, expected):
        loads.clear()
        origin = c.eval('performance.timeOrigin')
        c.eval(before + ', setTimeout(() => location.reload(), 0), true')
        c.wait_for(f'performance.timeOrigin > {origin}', timeout=15)
        c.wait_for(blocked, timeout=15)
        time.sleep(2)   # long enough for several more reloads
        self.assertEqual(len(loads), expected)
        self.assertTrue(c.eval(blocked))

      # The reload asked for here, and one automatic reload.
      reload('0', 2)
      # The same tab much later: no more automatic reloads.
      reload("sessionStorage.setItem('lyra.audio.cspReloadAt', '1')", 1)
      # A tab that cannot keep the note: none at all.
      reload("sessionStorage.removeItem('lyra.audio.cspReloadAt'), window.name = 'full'", 1)


if __name__ == '__main__':
  unittest.main()
