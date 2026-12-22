// Lazy host controller for sandboxed HDF5 Worker reads via split h5wasm 0.11.1 (Task #422 Phase 2).
(function (root) {
  'use strict';

  const WASM_GZ_HASH = '1a45063b';
  const WASM_GZ_URL = '/static/vendor/h5wasm/h5wasm.wasm.gz?v=' + WASM_GZ_HASH;
  const MAX_WORKERS_PAGE = 2;
  const MAX_OPEN_HANDLES = 8;
  const DEFAULT_CALL_TIMEOUT_MS = 10000;
  const HEX_ID_RE = /^[0-9a-f]{32}$/;

  let callTimeoutMs = DEFAULT_CALL_TIMEOUT_MS;
  let wasmCachePromise = null;
  const activeControllers = new Set();

  function mkErr(code, message) {
    return { code, message };
  }

  function normErr(err) {
    if (err && typeof err.code === 'string' && typeof err.message === 'string') {
      return { code: err.code, message: err.message };
    }
    return mkErr('read_failed', 'Could not read the local HDF5 file.');
  }

  function genHexId() {
    const a = new Uint8Array(16);
    root.crypto.getRandomValues(a);
    let out = '';
    for (let i = 0; i < a.length; i++) out += a[i].toString(16).padStart(2, '0');
    return out;
  }

  function loadWasmBytes() {
    if (wasmCachePromise) return wasmCachePromise;
    wasmCachePromise = (async () => {
      if (typeof root.DecompressionStream !== 'function' || typeof root.fetch !== 'function') {
        throw mkErr('unsupported', 'This browser cannot load the HDF5 reader.');
      }
      const res = await root.fetch(WASM_GZ_URL);
      if (!res || !res.ok || !res.body) {
        throw mkErr('read_failed', 'Could not download the HDF5 runtime.');
      }
      const stream = res.body.pipeThrough(new root.DecompressionStream('gzip'));
      const buf = await new root.Response(stream).arrayBuffer();
      const head = new Uint8Array(buf, 0, Math.min(8, buf.byteLength));
      if (head.length < 8
        || head[0] !== 0x00 || head[1] !== 0x61 || head[2] !== 0x73 || head[3] !== 0x6d
        || head[4] !== 0x01 || head[5] !== 0x00 || head[6] !== 0x00 || head[7] !== 0x00) {
        throw mkErr('bad_format', 'HDF5 runtime failed integrity check.');
      }
      return buf;
    })().catch((err) => {
      wasmCachePromise = null;
      throw normErr(err);
    });
    return wasmCachePromise;
  }

  function create(deps) {
    const d = deps || {};
    const sessions = new Map();

    const curAcctGen = () => (typeof d.accountGen === 'function' ? d.accountGen() : 0);
    const paint = (W) => { if (typeof d.paint === 'function') d.paint(W); };
    const answer = (W, port, id, ok, extra, transfer) => {
      if (typeof d.answer === 'function') d.answer(W, port, id, ok, extra, transfer);
    };
    const assetUrl = (rel) => (typeof d.assetUrl === 'function' ? d.assetUrl(rel) : ('/static/' + rel));
    const openFileCount = (W) => (typeof d.openFileCount === 'function' ? d.openFileCount(W) : 0);

    function isStale(W, port, gen, acct0) {
      return !W || W.port !== port || W.gen !== gen || curAcctGen() !== acct0;
    }

    function countWorkers() {
      let n = 0;
      for (const sess of sessions.values()) {
        if (sess.worker) n += 1;
      }
      return n;
    }

    function killWorker(sess, rejectErr) {
      if (!sess) return;
      const pending = sess.pending;
      sess.pending = null;
      sess.busy = false;
      sess.readyP = null;
      if (pending) {
        if (pending.timer) root.clearTimeout(pending.timer);
        if (rejectErr) pending.reject(rejectErr);
      }
      const w = sess.worker;
      sess.worker = null;
      if (w) {
        w.onmessage = null;
        w.onerror = null;
        w.onmessageerror = null;
        try { w.terminate(); } catch (_e) { /* already stopped */ }
      }
      sess.handles.clear();
      if (sess.W) paint(sess.W);
    }

    function getSession(W, port, createIfMissing) {
      if (!W || !W.key) return null;
      let sess = sessions.get(W.key);
      if (sess && (sess.gen !== W.gen || (port && sess.port !== port))) {
        killWorker(sess, mkErr('cancelled', 'Widget closed.'));
        sessions.delete(W.key);
        sess = null;
      }
      if (!sess && createIfMissing && port) {
        sess = {
          W,
          gen: W.gen,
          port,
          worker: null,
          readyP: null,
          handles: new Map(),
          busy: false,
          pending: null,
          seq: 0,
        };
        sessions.set(W.key, sess);
      }
      return sess;
    }

    function activeSession(W) {
      if (!W || !W.key) return null;
      const sess = sessions.get(W.key);
      if (!sess || sess.gen !== W.gen || sess.port !== W.port) return null;
      return sess;
    }

    function sendRpc(sess, msg, transfer) {
      return new Promise((resolve, reject) => {
        const w = sess.worker;
        if (!w) { reject(mkErr('bad_handle', 'HDF5 worker is closed.')); return; }
        const callId = ++sess.seq;
        const timer = root.setTimeout(() => {
          if (sess.pending && sess.pending.callId === callId) {
            killWorker(sess, mkErr('timeout', 'HDF5 operation timed out.'));
          }
        }, callTimeoutMs);
        sess.pending = { callId, timer, resolve, reject };
        const payload = Object.assign({ id: callId }, msg);
        try {
          if (transfer && transfer.length) w.postMessage(payload, transfer);
          else w.postMessage(payload);
        } catch (err) {
          if (sess.pending && sess.pending.callId === callId) {
            sess.pending = null;
            root.clearTimeout(timer);
          }
          reject(normErr(err));
        }
      });
    }

    function bindWorker(sess, w) {
      w.onmessage = (ev) => {
        if (sess.worker !== w) return;
        const data = ev && ev.data;
        if (!data || typeof data !== 'object') return;
        const pending = sess.pending;
        if (!pending || pending.callId !== data.id) return;
        sess.pending = null;
        root.clearTimeout(pending.timer);
        if (data.ok) pending.resolve(data.result);
        else pending.reject(normErr(data.error));
      };
      w.onerror = (ev) => {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        if (sess.worker !== w) return;
        killWorker(sess, mkErr('read_failed', 'HDF5 worker crashed.'));
      };
      w.onmessageerror = () => {
        if (sess.worker !== w) return;
        killWorker(sess, mkErr('bad_format', 'HDF5 worker returned an unreadable message.'));
      };
    }

    function ensureWorkerSlot(sess) {
      if (countWorkers() < MAX_WORKERS_PAGE) return;
      for (const other of sessions.values()) {
        if (other !== sess && other.worker && other.handles.size === 0 && !other.busy) {
          killWorker(other, null);
          return;
        }
      }
      if (countWorkers() >= MAX_WORKERS_PAGE) {
        throw mkErr('too_many', 'At most 2 HDF5 readers can be active at once.');
      }
    }

    async function ensureWorker(W, sess, port, gen, acct0) {
      if (sess.worker && sess.readyP) {
        await sess.readyP;
        return;
      }
      ensureWorkerSlot(sess);
      const wasmBuf = await loadWasmBytes();
      if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
        throw mkErr('cancelled', 'Widget closed.');
      }
      ensureWorkerSlot(sess);
      if (typeof root.Worker !== 'function') {
        throw mkErr('unsupported', 'Web Workers are unavailable in this browser.');
      }
      const workerUrl = assetUrl('widget-hdf5-worker.js');
      const h5wasmUrl = assetUrl('vendor/h5wasm/h5wasm.js');
      const w = new root.Worker(workerUrl);
      sess.worker = w;
      bindWorker(sess, w);
      const copy = wasmBuf.slice(0);
      sess.readyP = sendRpc(sess, { type: 'init', h5wasmUrl, wasmBytes: copy }, [copy]);
      try {
        await sess.readyP;
      } catch (err) {
        if (sess.worker === w) killWorker(sess, null);
        throw normErr(err);
      }
    }

    async function verifyUnchanged(sess, h5, rec) {
      let curSize, curMtime;
      if (rec.fsaFileHandle && typeof rec.fsaFileHandle.getFile === 'function') {
        let f;
        try { f = await rec.fsaFileHandle.getFile(); }
        catch (_e) {
          sess.handles.delete(h5);
          if (sess.worker) { try { sess.worker.postMessage({ id: 0, type: 'close', h5 }); } catch (_ce) { /* ignore */ } }
          paint(sess.W);
          throw mkErr('changed', 'The file changed on disk since it was opened.');
        }
        curSize = Number(f.size) || 0;
        curMtime = Number(f.lastModified) || 0;
      } else if (rec.file) {
        curSize = Number(rec.file.size) || 0;
        curMtime = Number(rec.file.lastModified) || 0;
      } else {
        return;
      }
      if (curSize !== rec.size || curMtime !== rec.mtime) {
        sess.handles.delete(h5);
        if (sess.worker) { try { sess.worker.postMessage({ id: 0, type: 'close', h5 }); } catch (_ce) { /* ignore */ } }
        paint(sess.W);
        throw mkErr('changed', 'The file changed on disk since it was opened.');
      }
    }

    async function handle(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const sess = getSession(W, port, true);
      if (!sess) return fail('not_ready', 'Widget frame is no longer active.');
      const gen = W.gen, acct0 = curAcctGen();

      if (m.type === 'lw:hdf5-open') {
        if (sess.busy) return fail('busy', 'An HDF5 operation is already running.');
        if (openFileCount(W) + sess.handles.size >= MAX_OPEN_HANDLES) {
          return fail('too_many', 'At most 8 local files or folders can be open at once.');
        }
        if (typeof d.resolveFileForHdf5 !== 'function') {
          return fail('read_failed', 'Local file bridge is unavailable.');
        }
        sess.busy = true;
        try {
          const resolved = await d.resolveFileForHdf5(W, port, m.handleId, m.path);
          if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) return;
          if (openFileCount(W) + sess.handles.size >= MAX_OPEN_HANDLES) {
            throw mkErr('too_many', 'At most 8 local files or folders can be open at once.');
          }
          await ensureWorker(W, sess, port, gen, acct0);
          if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) return;
          const h5 = genHexId();
          await sendRpc(sess, { type: 'open', h5, file: resolved.file });
          if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
            killWorker(sess, null);
            return;
          }
          sess.handles.set(h5, {
            h5,
            name: resolved.name,
            size: resolved.size,
            mtime: resolved.mtime,
            fsaFileHandle: resolved.fsaFileHandle || null,
            file: resolved.file,
          });
          paint(W);
          answer(W, port, m.id, true, { result: { h5, name: resolved.name, size: resolved.size } });
        } catch (err) {
          if (!isStale(W, port, gen, acct0)) {
            const e = normErr(err);
            fail(e.code, e.message);
          }
        } finally {
          if (sessions.get(W.key) === sess && !sess.pending) sess.busy = false;
        }
        return;
      }

      const h5 = typeof m.h5 === 'string' && HEX_ID_RE.test(m.h5) ? m.h5 : null;
      if (!h5 || !sess.handles.has(h5)) return fail('bad_handle', 'Unknown or closed HDF5 handle.');
      if (sess.busy) return fail('busy', 'An HDF5 operation is already running.');

      if (m.type === 'lw:hdf5-close') {
        sess.busy = true;
        sess.handles.delete(h5);
        try {
          if (sess.worker) await sendRpc(sess, { type: 'close', h5 });
        } catch (_e) { /* best-effort close */ }
        finally {
          if (sessions.get(W.key) === sess && !sess.pending) sess.busy = false;
        }
        if (!isStale(W, port, gen, acct0)) {
          paint(W);
          answer(W, port, m.id, true, { result: null });
        }
        return;
      }

      const rec = sess.handles.get(h5);
      sess.busy = true;
      try {
        await verifyUnchanged(sess, h5, rec);
        if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) return;
        if (typeof d.markLocalRead === 'function') d.markLocalRead(W, port);
        if (m.type === 'lw:hdf5-list') {
          const res = await sendRpc(sess, { type: 'list', h5, path: m.path, cursor: m.cursor, limit: m.limit });
          if (!isStale(W, port, gen, acct0)) answer(W, port, m.id, true, { result: res });
        } else if (m.type === 'lw:hdf5-meta') {
          const res = await sendRpc(sess, { type: 'meta', h5, path: m.path });
          if (!isStale(W, port, gen, acct0)) answer(W, port, m.id, true, { result: res });
        } else if (m.type === 'lw:hdf5-slice') {
          const res = await sendRpc(sess, { type: 'slice', h5, path: m.path, selection: m.selection });
          if (!isStale(W, port, gen, acct0)) {
            const transfer = res && res.data && ArrayBuffer.isView(res.data) && res.data.buffer instanceof ArrayBuffer
              ? [res.data.buffer]
              : undefined;
            answer(W, port, m.id, true, { result: res }, transfer);
          }
        } else {
          fail('not_allowed', 'Unsupported HDF5 operation.');
        }
      } catch (err) {
        if (!isStale(W, port, gen, acct0)) {
          const e = normErr(err);
          fail(e.code, e.message);
        }
      } finally {
        if (sessions.get(W.key) === sess && !sess.pending) sess.busy = false;
      }
    }

    function terminateWidget(W) {
      if (!W || !W.key) return;
      const sess = sessions.get(W.key);
      if (!sess) return;
      sessions.delete(W.key);
      killWorker(sess, mkErr('cancelled', 'HDF5 reader stopped.'));
    }

    function onFrameTeardown(W) {
      terminateWidget(W);
    }

    function onAuthPurge() {
      const list = Array.from(sessions.values());
      sessions.clear();
      for (let i = 0; i < list.length; i++) {
        killWorker(list[i], mkErr('cancelled', 'Signed out.'));
      }
    }

    function openCount(W) {
      const sess = activeSession(W);
      return sess ? sess.handles.size : 0;
    }

    const ctrl = {
      handle,
      terminateWidget,
      onFrameTeardown,
      onAuthPurge,
      openCount,
      workerCount: countWorkers,
    };
    activeControllers.add(ctrl);
    return ctrl;
  }

  root.LyraWidgetHdf5 = {
    create,
    WASM_GZ_HASH,
    _test: {
      setCallTimeoutMs(ms) { callTimeoutMs = Number(ms) > 0 ? Number(ms) : DEFAULT_CALL_TIMEOUT_MS; },
      getCallTimeoutMs() { return callTimeoutMs; },
      workerCount() {
        let total = 0;
        for (const c of activeControllers) total += c.workerCount();
        return total;
      },
      activeHandleCount(W) {
        let total = 0;
        for (const c of activeControllers) total += c.openCount(W);
        return total;
      },
    },
  };
})(typeof window !== 'undefined' ? window : globalThis);
