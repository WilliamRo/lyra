// Lazy host bridge for read-only browser-local file and folder access (Task #422 Phase 1).
(function (root) {
  'use strict';

  const MAX_OPEN_HANDLES = 8;
  const MAX_CONCURRENT_CALLS = 4;
  const READ_SLICE_MAX = 16 * 1024 * 1024;
  const READ_TEXT_MAX = 4 * 1024 * 1024;
  const LIST_DIR_MAX = 500;
  const REMEMBER_MAX_WIDGET = 5;
  const REMEMBER_MAX_USER = 20;
  const REMEMBER_TTL_MS = 30 * 24 * 60 * 60 * 1000;
  const IDB_PREFIX = 'lyra-files-v1-';
  const IDB_STORE = 'handles';
  const IDB_VERSION = 1;
  const FILE_ID_RE = /^[0-9a-f]{32}$/;
  const CURSOR_RE = /^\d+$/;
  const EXT_RE = /^\.[A-Za-z0-9][A-Za-z0-9.+-]{0,15}$/;
  const MIME_RE = /^[A-Za-z0-9][A-Za-z0-9.+-]{0,31}\/[A-Za-z0-9][A-Za-z0-9.+-]{0,63}$/;
  const CTRL_RE = /[\x00-\x1f\x7f]/;
  const BAD_NAME_RE = /[\/\\\x00-\x1f\x7f]/;

  const openDbs = new Map();
  const dbPurgeSeq = new Map();

  function mkErr(code, message) {
    return { code, message };
  }

  function genHexId() {
    const a = new Uint8Array(16);
    root.crypto.getRandomValues(a);
    let out = '';
    for (let i = 0; i < a.length; i++) out += a[i].toString(16).padStart(2, '0');
    return out;
  }

  function el(tag, attrs, ...kids) {
    const n = root.document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = v;
        else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else n.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (const kid of kids.flat()) {
      if (kid != null && kid !== false) n.append(kid);
    }
    return n;
  }

  const TABBABLE_SEL = 'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex]:not([tabindex="-1"])';

  function isVisibleStop(n) {
    if (!n || !n.isConnected || n.hidden) return false;
    if (typeof n.closest === 'function' && n.closest('[hidden], [inert]')) return false;
    if (typeof n.getClientRects === 'function' && !n.getClientRects().length) return false;
    return true;
  }

  function bindDialogTabTrap(dlg) {
    if (!dlg || typeof root.addEventListener !== 'function') return;
    const onTab = (ev) => {
      if (!dlg.open || !dlg.isConnected) {
        root.removeEventListener('keydown', onTab, true);
        return;
      }
      if (ev.key !== 'Tab' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || ev.keyCode === 229) return;
      const doc = root.document;
      if (!doc) return;
      if (typeof doc.querySelectorAll === 'function') {
        const openDlgs = Array.from(doc.querySelectorAll('dialog[open]')).filter(isVisibleStop);
        if (openDlgs.length && openDlgs[openDlgs.length - 1] !== dlg) return;
      }
      const stops = Array.from(dlg.querySelectorAll(TABBABLE_SEL)).filter(isVisibleStop);
      if (!stops.length) return;
      ev.preventDefault();
      ev.stopPropagation();
      const cur = stops.indexOf(doc.activeElement);
      const next = cur < 0
        ? (ev.shiftKey ? stops.length - 1 : 0)
        : (cur + (ev.shiftKey ? -1 : 1) + stops.length) % stops.length;
      if (typeof stops[next].focus === 'function') stops[next].focus({ preventScroll: true });
    };
    root.addEventListener('keydown', onTab, true);
    dlg.addEventListener('close', () => root.removeEventListener('keydown', onTab, true), { once: true });
  }

  function sanitizeLeafName(raw) {
    if (typeof raw !== 'string') return 'file';
    let s = raw.replace(/\x00/g, '').replace(/[\x01-\x1f\x7f]/g, '');
    const idxSlash = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
    if (idxSlash >= 0) s = s.slice(idxSlash + 1);
    s = s.trim();
    if (!s || s === '.' || s === '..') return 'file';
    return s.slice(0, 255);
  }

  function isHiddenName(name) {
    if (typeof name !== 'string' || !name) return true;
    if (name === '.' || name === '..' || name.startsWith('.')) return true;
    return BAD_NAME_RE.test(name);
  }

  function parseRelPath(rawPath) {
    if (rawPath === undefined || rawPath === null || rawPath === '') {
      return { ok: true, segments: [] };
    }
    if (typeof rawPath !== 'string' || rawPath.length > 2048) return { ok: false };
    if (rawPath.includes('\0') || rawPath.includes('\\') || rawPath.startsWith('/') || rawPath.endsWith('/')) {
      return { ok: false };
    }
    const parts = rawPath.split('/');
    if (parts.length > 64) return { ok: false };
    for (let i = 0; i < parts.length; i++) {
      const seg = parts[i];
      if (!seg || seg === '.' || seg === '..' || seg.startsWith('.') || CTRL_RE.test(seg)) {
        return { ok: false };
      }
    }
    return { ok: true, segments: parts };
  }

  function canFsaFile() {
    return typeof root.showOpenFilePicker === 'function' && root.isSecureContext !== false;
  }

  function canFsaDir() {
    return typeof root.showDirectoryPicker === 'function' && root.isSecureContext !== false;
  }

  function normalizeAcceptList(accept) {
    if (!accept) return [];
    const arr = Array.isArray(accept) ? accept : (typeof accept === 'string' ? accept.split(',') : []);
    const out = [];
    for (let i = 0; i < arr.length && out.length < 16; i++) {
      if (typeof arr[i] !== 'string') continue;
      const t = arr[i].trim();
      if (t) out.push(t.slice(0, 64));
    }
    return out;
  }

  function buildFsaTypes(accept) {
    const items = normalizeAcceptList(accept);
    const exts = [];
    const seen = new Set();
    for (let i = 0; i < items.length; i++) {
      const t = items[i].toLowerCase();
      if (EXT_RE.test(t) && !seen.has(t)) {
        seen.add(t);
        exts.push(t);
      }
    }
    if (!exts.length) return null;
    return [{ description: 'Requested files', accept: { 'application/octet-stream': exts } }];
  }

  function buildInputAccept(accept) {
    const items = normalizeAcceptList(accept);
    const out = [];
    for (let i = 0; i < items.length; i++) {
      const t = items[i];
      if (EXT_RE.test(t) || MIME_RE.test(t)) out.push(t);
    }
    return out.length ? out.join(',') : '';
  }

  function buildVirtualTree(fileList) {
    const files = Array.from(fileList || []);
    let rootName = 'folder';
    if (files.length) {
      const firstRel = typeof files[0].webkitRelativePath === 'string' ? files[0].webkitRelativePath : '';
      const slash = firstRel.indexOf('/');
      if (slash > 0) rootName = sanitizeLeafName(firstRel.slice(0, slash));
    }
    const tree = { kind: 'folder', name: rootName, children: new Map() };
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      if (!f) continue;
      const rawRel = typeof f.webkitRelativePath === 'string' ? f.webkitRelativePath : '';
      const normRel = rawRel.replace(/\\/g, '/');
      let relParts;
      if (normRel && normRel.includes('/')) {
        const allParts = normRel.split('/');
        if (allParts.length < 2) continue;
        relParts = allParts.slice(1);
      } else {
        relParts = [sanitizeLeafName(f.name)];
      }
      if (!relParts.length || relParts.length > 64) continue;
      let skip = false;
      for (let j = 0; j < relParts.length; j++) {
        if (isHiddenName(relParts[j])) { skip = true; break; }
      }
      if (skip) continue;
      let node = tree;
      for (let j = 0; j < relParts.length - 1; j++) {
        const seg = relParts[j];
        let next = node.children.get(seg);
        if (!next) {
          next = { kind: 'folder', name: seg, children: new Map() };
          node.children.set(seg, next);
        } else if (next.kind !== 'folder') {
          skip = true;
          break;
        }
        node = next;
      }
      if (skip) continue;
      const leaf = relParts[relParts.length - 1];
      node.children.set(leaf, {
        kind: 'file',
        name: leaf,
        file: f,
        snapshot: { size: Number(f.size) || 0, mtime: Number(f.lastModified) || 0 },
      });
    }
    return tree;
  }

  function closeOpenDb(pidKey) {
    const db = openDbs.get(pidKey);
    if (db) {
      openDbs.delete(pidKey);
      try { db.close(); } catch (_e) { /* already closed */ }
    }
  }

  function deleteUserDb(pid) {
    if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return;
    const p = String(pid);
    dbPurgeSeq.set(p, (dbPurgeSeq.get(p) || 0) + 1);
    closeOpenDb(p);
    try { root.indexedDB.deleteDatabase(IDB_PREFIX + p); } catch (_e) { /* ignore */ }
  }

  function openIdb(pid) {
    if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return Promise.resolve(null);
    const p = String(pid);
    const existing = openDbs.get(p);
    if (existing) return Promise.resolve(existing);
    const purgeAtStart = dbPurgeSeq.get(p) || 0;
    return new Promise((resolve, reject) => {
      let req;
      try { req = root.indexedDB.open(IDB_PREFIX + p, IDB_VERSION); }
      catch (e) { reject(e); return; }
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(IDB_STORE)) {
          const store = db.createObjectStore(IDB_STORE, { keyPath: 'token' });
          store.createIndex('by_widget', 'widgetId', { unique: false });
          store.createIndex('by_used', 'usedAt', { unique: false });
        }
      };
      req.onsuccess = () => {
        const db = req.result;
        if ((dbPurgeSeq.get(p) || 0) !== purgeAtStart) {
          try { db.close(); } catch (_e) { /* ignore */ }
          try { root.indexedDB.deleteDatabase(IDB_PREFIX + p); } catch (_e) { /* ignore */ }
          resolve(null);
          return;
        }
        db.onversionchange = () => { closeOpenDb(p); };
        db.onclose = () => { if (openDbs.get(p) === db) openDbs.delete(p); };
        openDbs.set(p, db);
        resolve(db);
      };
      req.onerror = () => reject(req.error || new Error('IndexedDB open failed'));
    });
  }

  function idbReq(req) {
    return new Promise((resolve, reject) => {
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error('IndexedDB request failed'));
    });
  }

  function idbTxDone(tx) {
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
      tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
    });
  }

  async function purgeWidgetRemembered(mid, pid) {
    const wid = Number(mid);
    if (!Number.isSafeInteger(wid) || wid <= 0 || pid == null || pid === '') return;
    if (typeof root.indexedDB === 'undefined') return;
    try {
      const db = await openIdb(pid);
      if (!db) return;
      const tx = db.transaction(IDB_STORE, 'readwrite');
      const store = tx.objectStore(IDB_STORE);
      const idx = store.index('by_widget');
      const keys = await idbReq(idx.getAllKeys(wid));
      for (let i = 0; i < (keys || []).length; i++) store.delete(keys[i]);
      await idbTxDone(tx);
    } catch (_e) { /* best-effort cleanup */ }
  }

  function mapPickerError(err) {
    const name = err && err.name;
    if (name === 'AbortError') return mkErr('cancelled', 'Selection cancelled.');
    if (name === 'NotAllowedError' || name === 'SecurityError') return mkErr('denied', 'File access was denied.');
    if (name === 'NotFoundError') return mkErr('not_found', 'The file or folder could not be found.');
    if (name === 'NotReadableError' || name === 'InvalidStateError') return mkErr('changed', 'The file changed since it was opened.');
    if (err && typeof err.code === 'string' && typeof err.message === 'string') return err;
    return mkErr('read_failed', 'Could not open the selected file or folder.');
  }

  function pickViaInput(kind, accept) {
    return new Promise((resolve, reject) => {
      const doc = root.document;
      if (!doc || !doc.body) { reject(mkErr('unsupported', 'File picker is unavailable.')); return; }
      const input = doc.createElement('input');
      input.type = 'file';
      input.tabIndex = -1;
      input.setAttribute('aria-hidden', 'true');
      input.setAttribute('data-lw-files-input', '1');
      input.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:1px;height:1px;opacity:0;pointer-events:none;';
      if (kind === 'folder') {
        input.multiple = true;
        input.webkitdirectory = true;
        input.setAttribute('webkitdirectory', '');
      } else {
        const acc = buildInputAccept(accept);
        if (acc) input.accept = acc;
      }
      let done = false;
      let focusTimer = 0;
      const cleanup = () => {
        if (focusTimer) { root.clearTimeout(focusTimer); focusTimer = 0; }
        input.removeEventListener('change', onChange);
        input.removeEventListener('cancel', onCancel);
        if (root.removeEventListener) root.removeEventListener('focus', onWinFocus, true);
        if (input.parentNode) input.parentNode.removeChild(input);
      };
      const finishOk = (val) => { if (done) return; done = true; cleanup(); resolve(val); };
      const finishErr = (err) => { if (done) return; done = true; cleanup(); reject(err); };
      const onChange = () => {
        const files = input.files;
        if (!files || !files.length) { finishErr(mkErr('cancelled', 'Selection cancelled.')); return; }
        if (kind === 'folder') {
          finishOk({ mode: 'virtual', kind: 'folder', tree: buildVirtualTree(files) });
        } else {
          const f = files[0];
          finishOk({ mode: 'file', kind: 'file', name: sanitizeLeafName(f.name), file: f });
        }
      };
      const onCancel = () => finishErr(mkErr('cancelled', 'Selection cancelled.'));
      const onWinFocus = () => {
        if (focusTimer || done) return;
        focusTimer = root.setTimeout(() => {
          focusTimer = 0;
          if (done) return;
          if (input.files && input.files.length) onChange();
          else finishErr(mkErr('cancelled', 'Selection cancelled.'));
        }, 400);
      };
      input.addEventListener('change', onChange);
      input.addEventListener('cancel', onCancel);
      if (root.addEventListener) root.addEventListener('focus', onWinFocus, true);
      doc.body.appendChild(input);
      try {
        input.click();
      } catch (e) {
        finishErr(mapPickerError(e));
      }
    });
  }

  function create(deps) {
    const d = deps || {};
    const sessions = new Map();
    const textDecoder = new TextDecoder('utf-8', { fatal: true });

    const curPid = () => (typeof d.viewerId === 'function' ? d.viewerId() : null);
    const curAcctGen = () => (typeof d.accountGen === 'function' ? d.accountGen() : 0);
    const titleOf = (W) => (typeof d.widgetTitle === 'function' ? d.widgetTitle(W) : '') || 'Widget';
    const ctrlOf = (W) => (typeof d.controllerName === 'function' ? d.controllerName(W) : '') || 'the controller';
    const paint = (W) => { if (typeof d.paint === 'function') d.paint(W); };
    const announce = (msg) => { if (typeof d.announce === 'function') d.announce(msg); };
    const answer = (W, port, id, ok, extra, transfer) => {
      if (typeof d.answer === 'function') d.answer(W, port, id, ok, extra, transfer);
    };

    function getSession(W, port, createIfMissing) {
      if (!W || !W.key) return null;
      let sess = sessions.get(W.key);
      if (sess && (sess.gen !== W.gen || (port && sess.port !== port))) {
        closeSessionDialogs(W);
        sess.handles.clear();
        sessions.delete(W.key);
        sess = null;
      }
      if (!sess && createIfMissing && port) {
        sess = {
          gen: W.gen,
          port,
          handles: new Map(),
          inflight: 0,
          pickOpen: false,
          localRead: false,
          sendApproved: false,
          sendStopped: false,
          sendPending: false,
          hasRemembered: false,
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

    function closeDialogKind(W, kind) {
      const entry = W && W.dialogs && W.dialogs[kind];
      if (entry && entry.dlg && entry.dlg.open) {
        try { entry.dlg.close(); } catch (_e) { /* ignore */ }
      }
    }

    function closeSessionDialogs(W) {
      closeDialogKind(W, 'files-consent');
      closeDialogKind(W, 'files-send');
      closeDialogKind(W, 'files-manage');
    }

    function isStale(W, port, gen, acct0) {
      return !W || W.port !== port || W.gen !== gen || curAcctGen() !== acct0;
    }

    async function saveRemembered(pid, acct0, mid, bundleSha, kind, name, handle) {
      if (pid == null || pid === '' || !handle || typeof root.indexedDB === 'undefined') return null;
      const p = String(pid);
      const db = await openIdb(p);
      if (!db || curAcctGen() !== acct0) return null;
      const now = Date.now();
      let dupToken = null;
      try {
        const roTx = db.transaction(IDB_STORE, 'readonly');
        const existing = (await idbReq(roTx.objectStore(IDB_STORE).index('by_widget').getAll(mid))) || [];
        await idbTxDone(roTx);
        for (let i = 0; i < existing.length; i++) {
          const rec = existing[i];
          if (!rec || now - (rec.usedAt || 0) > REMEMBER_TTL_MS) continue;
          if (rec.kind !== kind) continue;
          let same = false;
          if (rec.handle && typeof handle.isSameEntry === 'function') {
            try { same = !!(await handle.isSameEntry(rec.handle)); }
            catch (_e) { same = rec.name === name; }
          } else {
            same = rec.name === name;
          }
          if (same) { dupToken = rec.token; break; }
        }
      } catch (_e) { /* fall through to normal insert */ }
      if (curAcctGen() !== acct0) return null;
      const token = dupToken || genHexId();
      const tx = db.transaction(IDB_STORE, 'readwrite');
      const store = tx.objectStore(IDB_STORE);
      const all = (await idbReq(store.getAll())) || [];
      const live = [];
      let prevCreatedAt = now;
      for (let i = 0; i < all.length; i++) {
        const rec = all[i];
        if (!rec || now - (rec.usedAt || 0) > REMEMBER_TTL_MS) {
          if (rec && rec.token) store.delete(rec.token);
        } else if (dupToken && rec.token === dupToken) {
          prevCreatedAt = rec.createdAt || now;
        } else {
          live.push(rec);
        }
      }
      if (!dupToken) {
        const forWidget = live.filter((r) => r.widgetId === mid).sort((a, b) => (a.usedAt || 0) - (b.usedAt || 0));
        while (forWidget.length >= REMEMBER_MAX_WIDGET) {
          const drop = forWidget.shift();
          store.delete(drop.token);
          const idx = live.indexOf(drop);
          if (idx >= 0) live.splice(idx, 1);
        }
        live.sort((a, b) => (a.usedAt || 0) - (b.usedAt || 0));
        while (live.length >= REMEMBER_MAX_USER) {
          const drop = live.shift();
          store.delete(drop.token);
        }
      }
      if (curAcctGen() !== acct0) {
        try { tx.abort(); } catch (_e) { /* ignore */ }
        return null;
      }
      store.put({
        token,
        widgetId: mid,
        bundleSha: bundleSha || '',
        name,
        kind,
        handle,
        usedAt: now,
        createdAt: prevCreatedAt,
      });
      await idbTxDone(tx);
      return curAcctGen() === acct0 ? token : null;
    }

    async function listRemembered(pid, mid) {
      if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return [];
      const db = await openIdb(pid);
      if (!db) return [];
      const now = Date.now();
      const tx = db.transaction(IDB_STORE, 'readwrite');
      const store = tx.objectStore(IDB_STORE);
      const rows = (await idbReq(store.index('by_widget').getAll(mid))) || [];
      const out = [];
      for (let i = 0; i < rows.length; i++) {
        const r = rows[i];
        if (!r || now - (r.usedAt || 0) > REMEMBER_TTL_MS) {
          if (r && r.token) store.delete(r.token);
        } else {
          out.push({ token: r.token, name: r.name, kind: r.kind, usedAt: r.usedAt });
        }
      }
      await idbTxDone(tx);
      out.sort((a, b) => b.usedAt - a.usedAt);
      return out;
    }

    async function getRemembered(pid, mid, token) {
      if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return { status: 'missing' };
      const db = await openIdb(pid);
      if (!db) return { status: 'missing' };
      const tx = db.transaction(IDB_STORE, 'readwrite');
      const store = tx.objectStore(IDB_STORE);
      const rec = await idbReq(store.get(token));
      if (!rec || rec.widgetId !== mid) {
        await idbTxDone(tx);
        return { status: 'missing' };
      }
      if (Date.now() - (rec.usedAt || 0) > REMEMBER_TTL_MS) {
        store.delete(token);
        await idbTxDone(tx);
        return { status: 'expired' };
      }
      await idbTxDone(tx);
      return { status: 'ok', rec };
    }

    async function deleteRemembered(pid, token) {
      if (pid == null || pid === '' || !token || typeof root.indexedDB === 'undefined') return;
      try {
        const db = await openIdb(pid);
        if (!db) return;
        const tx = db.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).delete(token);
        await idbTxDone(tx);
      } catch (_e) { /* best-effort */ }
    }

    async function touchRemembered(pid, acct0, token, bundleSha) {
      if (pid == null || pid === '' || typeof root.indexedDB === 'undefined') return;
      try {
        const db = await openIdb(pid);
        if (!db || curAcctGen() !== acct0) return;
        const tx = db.transaction(IDB_STORE, 'readwrite');
        const store = tx.objectStore(IDB_STORE);
        const rec = await idbReq(store.get(token));
        if (!rec || curAcctGen() !== acct0) {
          try { tx.abort(); } catch (_e) { /* ignore */ }
          return;
        }
        rec.usedAt = Date.now();
        if (bundleSha) rec.bundleSha = bundleSha;
        store.put(rec);
        await idbTxDone(tx);
      } catch (_e) { /* best-effort */ }
    }

    async function registerHandle(W, sess, entry) {
      const extraOpen = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
      if (sess.handles.size + extraOpen >= MAX_OPEN_HANDLES) throw mkErr('too_many', 'At most 8 local files or folders can be open at once.');
      const id = genHexId();
      sess.handles.set(id, entry);
      sess.localRead = true;
      return id;
    }

    async function resolveTarget(rec, segments) {
      if (rec.mode === 'file') {
        if (segments.length) throw mkErr('wrong_kind', 'Path traversal is not allowed on a file handle.');
        return { kind: 'file', name: rec.name, file: rec.file, relKey: '' };
      }
      if (rec.mode === 'virtual') {
        let node = rec.tree;
        for (let i = 0; i < segments.length; i++) {
          if (!node || node.kind !== 'folder') throw mkErr('wrong_kind', 'Path component is not a folder.');
          node = node.children.get(segments[i]);
          if (!node) throw mkErr('not_found', 'File or folder not found.');
        }
        if (node.kind === 'folder') return { kind: 'folder', name: node.name, vnode: node };
        return { kind: 'file', name: node.name, file: node.file, relKey: segments.join('/'), snapshot: node.snapshot };
      }
      if (rec.mode === 'fsa-file') {
        if (segments.length) throw mkErr('wrong_kind', 'Path traversal is not allowed on a file handle.');
        let f;
        try { f = await rec.handle.getFile(); }
        catch (e) { throw mapPickerError(e); }
        return { kind: 'file', name: rec.name, file: f, relKey: '', snapshot: rec.snapshot, fsaFileHandle: rec.handle };
      }
      let h = rec.handle;
      if (!segments.length) return { kind: 'folder', name: rec.name, dhandle: h };
      for (let i = 0; i < segments.length; i++) {
        const seg = segments[i];
        const isLast = i === segments.length - 1;
        try {
          if (!isLast) {
            h = await h.getDirectoryHandle(seg);
          } else {
            try {
              const fh = await h.getFileHandle(seg);
              const f = await fh.getFile();
              return { kind: 'file', name: sanitizeLeafName(seg), file: f, relKey: segments.join('/'), fsaFileHandle: fh };
            } catch (fe) {
              if (fe && (fe.name === 'TypeMismatchError' || fe.name === 'NotFoundError')) {
                try {
                  const dh = await h.getDirectoryHandle(seg);
                  return { kind: 'folder', name: sanitizeLeafName(seg), dhandle: dh };
                } catch (de) {
                  if (fe.name === 'TypeMismatchError') throw mkErr('wrong_kind', 'Entry is not a readable file or folder.');
                  throw mapPickerError(de);
                }
              }
              throw mapPickerError(fe);
            }
          }
        } catch (e) {
          throw mapPickerError(e);
        }
      }
      throw mkErr('not_found', 'File or folder not found.');
    }

    function checkAndRecordSnapshot(rec, target) {
      if (target.kind !== 'file' || !target.file) return;
      const curSize = Number(target.file.size) || 0;
      const curMtime = Number(target.file.lastModified) || 0;
      let snap = target.snapshot || null;
      if (!snap && rec.fileSnapshots) snap = rec.fileSnapshots.get(target.relKey) || null;
      if (snap) {
        if (curSize !== snap.size || curMtime !== snap.mtime) {
          throw mkErr('changed', 'The file changed on disk since it was opened.');
        }
      } else if (rec.fileSnapshots) {
        rec.fileSnapshots.set(target.relKey, { size: curSize, mtime: curMtime });
      }
    }

    function openPickConsent(W, sess, port, gen, acct0, kind, note, accept) {
      const fsaOk = kind === 'folder' ? canFsaDir() : canFsaFile();
      const pid = curPid();
      const showRemember = fsaOk && pid != null && pid !== '';
      const wTitle = titleOf(W);
      const entry = d.openDialog(W, kind === 'folder' ? 'Open local folder' : 'Open local file', wTitle, 'files-consent');
      const dlg = entry.dlg;
      dlg.classList.add('lw-files-dlg');
      bindDialogTabTrap(dlg);

      entry.body.append(
        el('p', { class: 'lw-files-msg' },
          el('b', { text: wTitle }),
          ` wants read-only access to a local ${kind} on your device.`),
        el('p', { class: 'lw-files-msg' }, 'Files stay on your device and are never uploaded to Lyra.'),
      );
      if (!fsaOk && kind === 'folder') {
        entry.body.append(el('p', {
          class: 'lw-files-note',
          text: 'Your browser may label its folder dialog "Upload", but files stay in your browser and are never uploaded.',
        }));
      }
      if (note) {
        entry.body.append(el('div', { class: 'lw-files-note-box' },
          el('span', { class: 'lw-files-note-label', text: 'Widget note: ' }),
          el('span', { text: note })));
      }
      let rememberCb = null;
      if (showRemember) {
        rememberCb = el('input', { type: 'checkbox', 'data-lw-files-remember': '1' });
        entry.body.append(el('label', { class: 'lw-files-check' },
          rememberCb, el('span', { text: 'Remember for this widget (30 days)' })));
      }

      return new Promise((resolve, reject) => {
        let settled = false;
        let picking = false;
        const finish = (ok, val) => {
          if (settled) return;
          settled = true;
          sess.pickOpen = false;
          if (dlg.open) { try { dlg.close(); } catch (_e) { /* ignore */ } }
          if (ok) resolve(val); else reject(val);
        };
        const cancelBtn = el('button', {
          type: 'button',
          class: 'lw-act ctl-face',
          'data-lw-files-cancel': '1',
          onclick: () => finish(false, mkErr('cancelled', 'Selection cancelled.')),
        }, 'Cancel');
        const chooseBtn = el('button', {
          type: 'button',
          class: 'lw-act btn-primary ctl-face',
          'data-lw-files-choose': '1',
          onclick: () => {
            if (picking || settled) return;
            picking = true;
            chooseBtn.disabled = true;
            const wantRemember = !!(rememberCb && rememberCb.checked);
            let pickerP;
            try {
              if (fsaOk) {
                if (kind === 'folder') {
                  pickerP = root.showDirectoryPicker({ mode: 'read' }).then((dh) => ({ mode: 'fsa-dir', kind: 'folder', handle: dh }));
                } else {
                  const types = buildFsaTypes(accept);
                  const opts = types ? { multiple: false, types, excludeAcceptAllOption: false } : { multiple: false };
                  pickerP = root.showOpenFilePicker(opts).then((arr) => {
                    if (!arr || !arr.length) throw mkErr('cancelled', 'Selection cancelled.');
                    return { mode: 'fsa-file', kind: 'file', handle: arr[0] };
                  });
                }
              } else {
                pickerP = pickViaInput(kind, accept);
              }
            } catch (e) {
              finish(false, mapPickerError(e));
              return;
            }
            pickerP.then(async (picked) => {
              if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
                finish(false, mkErr('cancelled', 'Widget closed.'));
                return;
              }
              const extraOpen = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
              if (sess.handles.size + extraOpen >= MAX_OPEN_HANDLES) {
                finish(false, mkErr('too_many', 'At most 8 local files or folders can be open at once.'));
                return;
              }
              let rec, info;
              if (picked.mode === 'fsa-file') {
                const file = await picked.handle.getFile();
                const name = sanitizeLeafName(picked.handle.name || file.name);
                const snap = { size: Number(file.size) || 0, mtime: Number(file.lastModified) || 0 };
                rec = { mode: 'fsa-file', kind: 'file', name, handle: picked.handle, snapshot: snap };
                info = { name, kind: 'file', size: snap.size, mtime: snap.mtime };
              } else if (picked.mode === 'fsa-dir') {
                const name = sanitizeLeafName(picked.handle.name || 'folder');
                rec = { mode: 'fsa-dir', kind: 'folder', name, handle: picked.handle, fileSnapshots: new Map() };
                info = { name, kind: 'folder' };
              } else if (picked.mode === 'file') {
                const snap = { size: Number(picked.file.size) || 0, mtime: Number(picked.file.lastModified) || 0 };
                rec = { mode: 'file', kind: 'file', name: picked.name, file: picked.file, snapshot: snap };
                info = { name: picked.name, kind: 'file', size: snap.size, mtime: snap.mtime };
              } else {
                const name = sanitizeLeafName(picked.tree.name || 'folder');
                rec = { mode: 'virtual', kind: 'folder', name, tree: picked.tree, fileSnapshots: new Map() };
                info = { name, kind: 'folder' };
              }
              if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
                finish(false, mkErr('cancelled', 'Widget closed.'));
                return;
              }
              const id = await registerHandle(W, sess, rec);
              if (wantRemember && (picked.mode === 'fsa-file' || picked.mode === 'fsa-dir')) {
                const saved = await saveRemembered(pid, acct0, W.mid, W.frameSha || W.sha || '', rec.kind, rec.name, picked.handle)
                  .catch(() => null);
                if (saved) sess.hasRemembered = true;
              }
              paint(W);
              finish(true, Object.assign({ id }, info));
            }, (err) => finish(false, mapPickerError(err)))
              .catch((err) => finish(false, mapPickerError(err)));
          },
        }, kind === 'folder' ? 'Choose folder…' : 'Choose file…');
        entry.foot.append(cancelBtn, chooseBtn);
        dlg.addEventListener('close', () => {
          if (!settled) finish(false, mkErr('cancelled', 'Selection cancelled.'));
        }, { once: true });
        chooseBtn.focus({ preventScroll: true });
      });
    }

    async function handleReopen(W, sess, port, gen, acct0, token) {
      if (!canFsaFile() && !canFsaDir()) throw mkErr('unsupported', 'Reopening remembered files is unavailable in this browser.');
      const pid = curPid();
      if (pid == null || pid === '') throw mkErr('not_allowed', 'Sign in to reopen remembered files.');
      const looked = await getRemembered(pid, W.mid, token);
      if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) throw mkErr('cancelled', 'Widget closed.');
      if (looked.status === 'expired') throw mkErr('expired', 'This remembered item has expired.');
      if (looked.status !== 'ok') throw mkErr('bad_handle', 'Remembered file was not found.');
      const rec = looked.rec;
      const h = rec.handle;
      if (!h) {
        await deleteRemembered(pid, token);
        throw mkErr('bad_handle', 'Remembered file handle is invalid.');
      }
      let alreadyGranted = false;
      if (typeof h.queryPermission === 'function') {
        try { alreadyGranted = (await h.queryPermission({ mode: 'read' })) === 'granted'; }
        catch (_e) { alreadyGranted = false; }
      }
      if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) throw mkErr('cancelled', 'Widget closed.');
      const curSha = W.frameSha || W.sha || '';
      const bundleChanged = !!(rec.bundleSha && curSha && rec.bundleSha !== curSha);
      const wTitle = titleOf(W);
      const entry = d.openDialog(W, rec.kind === 'folder' ? 'Reopen local folder' : 'Reopen local file', wTitle, 'files-consent');
      const dlg = entry.dlg;
      dlg.classList.add('lw-files-dlg');
      bindDialogTabTrap(dlg);

      entry.body.append(
        el('p', { class: 'lw-files-msg' },
          'Allow ', el('b', { text: wTitle }), ' read-only access to ', el('b', { text: rec.name }), '?'),
        el('p', { class: 'lw-files-msg' }, 'Files stay on your device and are never uploaded to Lyra.'),
      );
      if (bundleChanged) {
        entry.body.append(el('p', {
          class: 'lw-files-warn',
          'data-bundle-changed': '1',
          text: 'This widget\'s code changed since you last opened this item. Review before allowing access again.',
        }));
      }

      return new Promise((resolve, reject) => {
        let settled = false;
        let opening = false;
        const finish = (ok, val) => {
          if (settled) return;
          settled = true;
          sess.pickOpen = false;
          if (dlg.open) { try { dlg.close(); } catch (_e) { /* ignore */ } }
          if (ok) resolve(val); else reject(val);
        };
        const forgetBtn = el('button', {
          type: 'button',
          class: 'lw-act lw-rename-clear ctl-face',
          'data-lw-files-forget': '1',
          onclick: () => {
            if (opening || settled) return;
            opening = true;
            deleteRemembered(pid, token).then(() => finish(false, mkErr('cancelled', 'Remembered item forgotten.')),
              () => finish(false, mkErr('cancelled', 'Remembered item forgotten.')));
          },
        }, 'Forget');
        const cancelBtn = el('button', {
          type: 'button',
          class: 'lw-act ctl-face',
          'data-lw-files-cancel': '1',
          onclick: () => finish(false, mkErr('cancelled', 'Reopen cancelled.')),
        }, 'Cancel');
        const openBtn = el('button', {
          type: 'button',
          class: 'lw-act btn-primary ctl-face',
          'data-lw-files-open': '1',
          onclick: () => {
            if (opening || settled) return;
            opening = true;
            openBtn.disabled = true;
            let permP;
            if (alreadyGranted || typeof h.requestPermission !== 'function') {
              permP = Promise.resolve('granted');
            } else {
              try { permP = h.requestPermission({ mode: 'read' }); }
              catch (e) { finish(false, mapPickerError(e)); return; }
            }
            permP.then(async (state) => {
              if (state !== 'granted') {
                await deleteRemembered(pid, token);
                finish(false, mkErr('denied', 'File access was denied.'));
                return;
              }
              if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
                finish(false, mkErr('cancelled', 'Widget closed.'));
                return;
              }
              const extraOpen = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
              if (sess.handles.size + extraOpen >= MAX_OPEN_HANDLES) {
                finish(false, mkErr('too_many', 'At most 8 local files or folders can be open at once.'));
                return;
              }
              let nextRec, info;
              try {
                if (rec.kind === 'file') {
                  const file = await h.getFile();
                  const snap = { size: Number(file.size) || 0, mtime: Number(file.lastModified) || 0 };
                  nextRec = { mode: 'fsa-file', kind: 'file', name: sanitizeLeafName(rec.name || file.name), handle: h, snapshot: snap };
                  info = { name: nextRec.name, kind: 'file', size: snap.size, mtime: snap.mtime };
                } else {
                  if (typeof h.values === 'function') {
                    const it = h.values();
                    await it.next();
                  }
                  nextRec = { mode: 'fsa-dir', kind: 'folder', name: sanitizeLeafName(rec.name || 'folder'), handle: h, fileSnapshots: new Map() };
                  info = { name: nextRec.name, kind: 'folder' };
                }
              } catch (e) {
                if (e && e.name === 'NotFoundError') await deleteRemembered(pid, token);
                else if (e && (e.name === 'NotAllowedError' || e.name === 'SecurityError')) await deleteRemembered(pid, token);
                finish(false, mapPickerError(e));
                return;
              }
              if (isStale(W, port, gen, acct0) || sessions.get(W.key) !== sess) {
                finish(false, mkErr('cancelled', 'Widget closed.'));
                return;
              }
              const id = await registerHandle(W, sess, nextRec);
              sess.hasRemembered = true;
              await touchRemembered(pid, acct0, token, curSha);
              paint(W);
              finish(true, Object.assign({ id }, info));
            }, (err) => finish(false, mapPickerError(err)))
              .catch((err) => finish(false, mapPickerError(err)));
          },
        }, 'Open');
        entry.foot.append(forgetBtn, cancelBtn, openBtn);
        dlg.addEventListener('close', () => {
          if (!settled) finish(false, mkErr('cancelled', 'Reopen cancelled.'));
        }, { once: true });
        openBtn.focus({ preventScroll: true });
      });
    }

    async function doListDir(rec, m) {
      const parsed = parseRelPath(m.path);
      if (!parsed.ok) throw mkErr('bad_path', 'Invalid relative path.');
      let limit = LIST_DIR_MAX;
      if (m.limit !== undefined && m.limit !== null) {
        if (!Number.isSafeInteger(m.limit) || m.limit < 1) throw mkErr('bad_path', 'Invalid page limit.');
        limit = Math.min(LIST_DIR_MAX, m.limit);
      }
      let offset = 0;
      if (m.cursor !== undefined && m.cursor !== null && m.cursor !== '') {
        if (typeof m.cursor !== 'string' || !CURSOR_RE.test(m.cursor)) throw mkErr('bad_path', 'Invalid cursor.');
        offset = Number(m.cursor);
        if (!Number.isSafeInteger(offset) || offset < 0) throw mkErr('bad_path', 'Invalid cursor.');
      }
      const target = await resolveTarget(rec, parsed.segments);
      if (target.kind !== 'folder') throw mkErr('wrong_kind', 'Path is not a folder.');
      const items = [];
      if (target.vnode) {
        for (const [name, child] of target.vnode.children.entries()) {
          if (isHiddenName(name)) continue;
          items.push({ name, kind: child.kind === 'folder' ? 'folder' : 'file' });
        }
      } else {
        try {
          for await (const [name, entry] of target.dhandle.entries()) {
            if (isHiddenName(name)) continue;
            items.push({ name, kind: entry.kind === 'directory' ? 'folder' : 'file' });
          }
        } catch (e) {
          throw mapPickerError(e);
        }
      }
      items.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
      const page = items.slice(offset, offset + limit);
      const cursor = offset + limit < items.length ? String(offset + limit) : null;
      return { entries: page, cursor };
    }

    async function doStat(rec, m) {
      const parsed = parseRelPath(m.path);
      if (!parsed.ok) throw mkErr('bad_path', 'Invalid relative path.');
      const target = await resolveTarget(rec, parsed.segments);
      if (target.kind === 'folder') return { name: target.name, kind: 'folder', size: null, mtime: null };
      checkAndRecordSnapshot(rec, target);
      return {
        name: target.name,
        kind: 'file',
        size: Number(target.file.size) || 0,
        mtime: Number(target.file.lastModified) || 0,
      };
    }

    async function doReadText(rec, m) {
      const parsed = parseRelPath(m.path);
      if (!parsed.ok) throw mkErr('bad_path', 'Invalid relative path.');
      const target = await resolveTarget(rec, parsed.segments);
      if (target.kind !== 'file') throw mkErr('wrong_kind', 'Path is not a file.');
      checkAndRecordSnapshot(rec, target);
      if ((Number(target.file.size) || 0) > READ_TEXT_MAX) {
        throw mkErr('too_large', 'File exceeds the 4 MiB text limit.');
      }
      let buf;
      try { buf = await target.file.arrayBuffer(); }
      catch (e) { throw mapPickerError(e); }
      if (buf.byteLength > READ_TEXT_MAX) {
        throw mkErr('too_large', 'File exceeds the 4 MiB text limit.');
      }
      try { return textDecoder.decode(buf); }
      catch (_e) { throw mkErr('bad_encoding', 'File is not valid UTF-8 text.'); }
    }

    async function doReadSlice(rec, m) {
      const parsed = parseRelPath(m.path);
      if (!parsed.ok) throw mkErr('bad_path', 'Invalid relative path.');
      const start = m.start, end = m.end;
      if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end < start) {
        throw mkErr('bad_range', 'Invalid byte range.');
      }
      if (end - start > READ_SLICE_MAX) {
        throw mkErr('too_large', 'Slice exceeds the 16 MiB limit.');
      }
      const target = await resolveTarget(rec, parsed.segments);
      if (target.kind !== 'file') throw mkErr('wrong_kind', 'Path is not a file.');
      checkAndRecordSnapshot(rec, target);
      const size = Number(target.file.size) || 0;
      if (start > size || end > size) {
        throw mkErr('bad_range', 'Byte range is outside the file.');
      }
      if (start === end) return new ArrayBuffer(0);
      try { return await target.file.slice(start, end).arrayBuffer(); }
      catch (e) { throw mapPickerError(e); }
    }

    async function handle(W, port, m) {
      const fail = (code, message) => answer(W, port, m.id, false, { error: { code, message } });
      const sess = getSession(W, port, true);
      if (!sess) return fail('not_ready', 'Widget frame is no longer active.');
      const gen = W.gen, acct0 = curAcctGen();

      if (m.type === 'lw:files-pick') {
        if (sess.pickOpen) return fail('busy', 'A file dialog is already open.');
        const kind = m.kind === 'folder' ? 'folder' : 'file';
        const extraOpen = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
        if (sess.handles.size + extraOpen >= MAX_OPEN_HANDLES) return fail('too_many', 'At most 8 local files or folders can be open at once.');
        sess.pickOpen = true;
        try {
          const note = typeof m.note === 'string' ? m.note.trim().slice(0, 200) : '';
          const res = await openPickConsent(W, sess, port, gen, acct0, kind, note, m.accept);
          if (!isStale(W, port, gen, acct0)) answer(W, port, m.id, true, { result: res });
        } catch (err) {
          if (!isStale(W, port, gen, acct0)) {
            const e = mapPickerError(err);
            fail(e.code, e.message);
          }
        } finally {
          sess.pickOpen = false;
        }
        return;
      }

      if (m.type === 'lw:files-recent') {
        try {
          const list = await listRemembered(curPid(), W.mid);
          if (isStale(W, port, gen, acct0)) return;
          if (list.length) { sess.hasRemembered = true; paint(W); }
          answer(W, port, m.id, true, { result: list });
        } catch (_e) {
          if (!isStale(W, port, gen, acct0)) answer(W, port, m.id, true, { result: [] });
        }
        return;
      }

      if (m.type === 'lw:files-reopen') {
        if (sess.pickOpen) return fail('busy', 'A file dialog is already open.');
        const extraOpen = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
        if (sess.handles.size + extraOpen >= MAX_OPEN_HANDLES) return fail('too_many', 'At most 8 local files or folders can be open at once.');
        const token = typeof m.token === 'string' ? m.token : '';
        if (!token || token.length > 128) return fail('bad_handle', 'Invalid remembered file token.');
        sess.pickOpen = true;
        try {
          const res = await handleReopen(W, sess, port, gen, acct0, token);
          if (!isStale(W, port, gen, acct0)) answer(W, port, m.id, true, { result: res });
        } catch (err) {
          if (!isStale(W, port, gen, acct0)) {
            const e = mapPickerError(err);
            fail(e.code, e.message);
          }
        } finally {
          sess.pickOpen = false;
        }
        return;
      }

      const hid = typeof m.handleId === 'string' && FILE_ID_RE.test(m.handleId) ? m.handleId : null;
      if (!hid || !sess.handles.has(hid)) return fail('bad_handle', 'Unknown or closed file handle.');
      const rec = sess.handles.get(hid);

      if (m.type === 'lw:files-close') {
        sess.handles.delete(hid);
        paint(W);
        answer(W, port, m.id, true, { result: null });
        return;
      }

      if (sess.inflight >= MAX_CONCURRENT_CALLS) return fail('busy', 'Too many local file operations at once.');
      sess.inflight += 1;
      try {
        if (m.type === 'lw:files-list') {
          const res = await doListDir(rec, m);
          sess.localRead = true;
          if (!isStale(W, port, gen, acct0)) { paint(W); answer(W, port, m.id, true, { result: res }); }
        } else if (m.type === 'lw:files-stat') {
          const res = await doStat(rec, m);
          sess.localRead = true;
          if (!isStale(W, port, gen, acct0)) { paint(W); answer(W, port, m.id, true, { result: res }); }
        } else if (m.type === 'lw:files-read-text') {
          const res = await doReadText(rec, m);
          sess.localRead = true;
          if (!isStale(W, port, gen, acct0)) { paint(W); answer(W, port, m.id, true, { result: res }); }
        } else if (m.type === 'lw:files-read-slice') {
          const buf = await doReadSlice(rec, m);
          sess.localRead = true;
          if (!isStale(W, port, gen, acct0)) { paint(W); answer(W, port, m.id, true, { result: buf }, [buf]); }
        } else {
          fail('not_allowed', 'Unsupported file operation.');
        }
      } catch (err) {
        if (!isStale(W, port, gen, acct0)) {
          const e = mapPickerError(err);
          fail(e.code, e.message);
        }
      } finally {
        sess.inflight = Math.max(0, sess.inflight - 1);
      }
    }

    function needsSendApproval(W) {
      const sess = activeSession(W);
      return !!(sess && sess.localRead && !sess.sendApproved);
    }

    function requestSendApproval(W, info) {
      const sess = activeSession(W);
      if (!sess) return Promise.resolve(false);
      if (sess.sendApproved) return Promise.resolve(true);
      const wTitle = titleOf(W);
      const who = ctrlOf(W);
      const entry = d.openDialog(W, 'Allow widget to send data?', wTitle, 'files-send');
      const dlg = entry.dlg;
      dlg.classList.add('lw-files-dlg');
      bindDialogTabTrap(dlg);

      let desc;
      let payloadText;
      if (info && info.kind === 'chat') {
        desc = el('p', { class: 'lw-files-msg' },
          el('b', { text: wTitle }), ' has read local files and wants to send this widget chat message:');
        payloadText = String(info.body || '');
      } else if (info && info.kind === 'record') {
        const b = Object.assign({}, info.payload);
        delete b.client_id;
        delete b.bundle_sha256;
        desc = el('p', { class: 'lw-files-msg' },
          el('b', { text: wTitle }), ' has read local files and wants to save this where everyone in this chat can see it:');
        payloadText = JSON.stringify({ [info.op]: b }, null, 2);
      } else {
        const quietNote = info && info.quiet ? ' (quiet action — not shown in chat)' : '';
        desc = el('p', { class: 'lw-files-msg' },
          el('b', { text: wTitle }), ` has read local files and wants to send action `,
          el('b', { text: String((info && info.action) || '') }), ` to ${who}${quietNote}:`);
        try { payloadText = JSON.stringify(info && info.payload != null ? info.payload : {}, null, 2); }
        catch (_e) { payloadText = String(info && info.payload); }
      }
      entry.body.append(
        desc,
        el('pre', { class: 'lw-files-payload', 'data-lw-files-payload': '1', text: payloadText }),
        el('p', { class: 'lw-files-msg lw-files-muted', text: 'If you allow this, the widget can keep sending while it stays open. Use Stop on the widget at any time to block further sends.' }),
      );

      sess.sendPending = true;
      return new Promise((resolve) => {
        let settled = false;
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          sess.sendPending = false;
          if (dlg.open) { try { dlg.close(); } catch (_e) { /* ignore */ } }
          resolve(ok);
        };
        const cancelBtn = el('button', {
          type: 'button',
          class: 'lw-act ctl-face',
          'data-lw-files-send-cancel': '1',
          onclick: () => finish(false),
        }, 'Cancel');
        const allowBtn = el('button', {
          type: 'button',
          class: 'lw-act btn-primary ctl-face',
          'data-lw-files-send-allow': '1',
          onclick: () => {
            if (activeSession(W) !== sess) { finish(false); return; }
            sess.sendApproved = true;
            sess.sendStopped = false;
            paint(W);
            finish(true);
          },
        }, 'Allow sending');
        entry.foot.append(cancelBtn, allowBtn);
        dlg.addEventListener('close', () => {
          if (!settled) finish(false);
        }, { once: true });
        allowBtn.focus({ preventScroll: true });
      });
    }

    function stopSending(W) {
      const sess = activeSession(W);
      if (!sess) return;
      sess.sendApproved = false;
      sess.sendStopped = true;
      if (typeof d.onStop === 'function') d.onStop(W);
      paint(W);
      announce('Widget sending stopped');
    }

    function revokeOpenHandles(W) {
      const sess = sessions.get(W && W.key);
      if (!sess) return;
      closeDialogKind(W, 'files-consent');
      sess.handles.clear();
      sess.sendApproved = false;
      if (typeof d.onRevoke === 'function') d.onRevoke(W);
      paint(W);
    }

    function getBarState(W) {
      const sess = activeSession(W);
      const h5Count = typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0;
      const openCount = (sess ? sess.handles.size : 0) + h5Count;
      if (!sess || (!sess.localRead && openCount === 0 && !sess.hasRemembered)) return null;
      return {
        openCount,
        localRead: !!sess.localRead,
        sendApproved: !!sess.sendApproved,
        sendStopped: !!sess.sendStopped,
        hasRemembered: !!sess.hasRemembered,
      };
    }

    async function resolveFileForHdf5(W, port, handleId, rawPath) {
      const sess = activeSession(W);
      if (!sess || sess.port !== port) throw mkErr('bad_handle', 'Unknown or closed file handle.');
      const hid = typeof handleId === 'string' && FILE_ID_RE.test(handleId) ? handleId : null;
      if (!hid || !sess.handles.has(hid)) throw mkErr('bad_handle', 'Unknown or closed file handle.');
      const parsed = parseRelPath(rawPath);
      if (!parsed.ok) throw mkErr('bad_path', 'Invalid relative path.');
      const rec = sess.handles.get(hid);
      const target = await resolveTarget(rec, parsed.segments);
      if (target.kind !== 'file') throw mkErr('wrong_kind', 'Path is not a file.');
      checkAndRecordSnapshot(rec, target);
      sess.localRead = true;
      paint(W);
      return {
        file: target.file,
        name: target.name,
        size: Number(target.file.size) || 0,
        mtime: Number(target.file.lastModified) || 0,
        fsaFileHandle: target.fsaFileHandle || null,
      };
    }

    function markLocalRead(W, port) {
      const sess = activeSession(W);
      if (!sess || (port && sess.port !== port)) return;
      if (!sess.localRead) {
        sess.localRead = true;
        paint(W);
      }
    }

    function openCount(W) {
      const sess = activeSession(W);
      return sess ? sess.handles.size : 0;
    }

    function hasActivity(W) {
      return !!getBarState(W);
    }

    function openManageDialog(W) {
      const sess = activeSession(W);
      const pid = curPid();
      const wTitle = titleOf(W);
      const doc = root.document;
      const entry = d.openDialog(W, 'Local files', wTitle, 'files-manage');
      const dlg = entry.dlg;
      dlg.classList.add('lw-files-dlg');
      bindDialogTabTrap(dlg);

      const openSection = el('div', { class: 'lw-files-sec' });
      const remSection = el('div', { class: 'lw-files-sec' },
        el('h3', { class: 'lw-files-h', text: 'Remembered for this widget' }),
        el('p', { class: 'lw-dlg-empty', text: 'Loading…' }));
      const doneBtn = el('button', {
        type: 'button',
        class: 'lw-act ctl-face',
        'data-lw-files-done': '1',
        onclick: () => dlg.close(),
      }, 'Done');

      const focusFallback = () => {
        if (!dlg.open || !dlg.isConnected) return;
        const firstForget = remSection.querySelector('button[data-lw-files-forget-token]:not(:disabled)');
        const closeAllBtn = openSection.querySelector('button[data-lw-files-close-all-dlg]:not(:disabled)');
        const target = [firstForget, closeAllBtn, doneBtn, entry.close].find(isVisibleStop);
        if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
      };

      const renderOpen = (restoreFocus) => {
        const hadFocus = !!(restoreFocus || (doc && openSection.contains(doc.activeElement)));
        const n = (sess ? sess.handles.size : 0) + (typeof d.hdf5OpenCount === 'function' ? d.hdf5OpenCount(W) : 0);
        const row = el('div', { class: 'lw-files-row' },
          el('span', { text: n ? `${n} open file/folder handle${n === 1 ? '' : 's'} in this view` : 'No open handles in this view' }),
          n ? el('button', {
            type: 'button',
            class: 'lw-act ctl-face',
            'data-lw-files-close-all-dlg': '1',
            onclick: () => {
              const focusHere = !!(doc && openSection.contains(doc.activeElement));
              if (sess) sess.handles.clear();
              if (typeof d.onRevoke === 'function') d.onRevoke(W);
              paint(W);
              renderOpen(focusHere);
            },
          }, 'Close all') : null);
        openSection.replaceChildren(el('h3', { class: 'lw-files-h', text: 'Current view' }), row);
        if (hadFocus && dlg.open && doc && (!doc.activeElement || doc.activeElement === doc.body || !dlg.contains(doc.activeElement))) {
          focusFallback();
        }
      };
      renderOpen(false);

      entry.body.append(openSection, remSection);
      entry.foot.append(doneBtn);
      doneBtn.focus({ preventScroll: true });

      const renderRem = async (focusPlan) => {
        const items = await listRemembered(pid, W.mid).catch(() => []);
        if (!dlg.open) return;
        if (sess) { sess.hasRemembered = items.length > 0; paint(W); }
        const nodes = [el('h3', { class: 'lw-files-h', text: 'Remembered for this widget' })];
        if (!items.length) {
          nodes.push(el('p', { class: 'lw-dlg-empty', text: 'No remembered local files or folders.' }));
        } else {
          const ul = el('ul', { class: 'lw-files-list' });
          for (let i = 0; i < items.length; i++) {
            const it = items[i];
            const rowIdx = i;
            const fullLabel = `${it.name} (${it.kind})`;
            const btn = el('button', {
              type: 'button',
              class: 'lw-act lw-files-forget ctl-face',
              'data-lw-files-forget-token': it.token,
              onclick: async () => {
                const hadFocus = !!(doc && (doc.activeElement === btn || remSection.contains(doc.activeElement)));
                btn.disabled = true;
                await deleteRemembered(pid, it.token);
                renderRem(hadFocus ? { kind: 'row', index: rowIdx } : null);
              },
            }, 'Forget');
            ul.append(el('li', { class: 'lw-files-row' },
              el('span', { class: 'lw-files-name', title: fullLabel, text: fullLabel }),
              btn));
          }
          nodes.push(ul);
          const allBtn = el('button', {
            type: 'button',
            class: 'lw-act lw-files-forget ctl-face',
            'data-lw-files-forget-all': '1',
            onclick: async () => {
              const hadFocus = !!(doc && (doc.activeElement === allBtn || remSection.contains(doc.activeElement)));
              allBtn.disabled = true;
              await purgeWidgetRemembered(W.mid, pid);
              renderRem(hadFocus ? { kind: 'all' } : null);
            },
          }, 'Forget all');
          nodes.push(allBtn);
        }
        remSection.replaceChildren(...nodes);
        if (focusPlan && focusPlan.kind === 'row') {
          const newBtns = Array.from(remSection.querySelectorAll('button[data-lw-files-forget-token]:not(:disabled)')).filter(isVisibleStop);
          if (newBtns.length) newBtns[Math.min(focusPlan.index, newBtns.length - 1)].focus({ preventScroll: true });
          else focusFallback();
        } else if (focusPlan && focusPlan.kind === 'all') {
          focusFallback();
        } else if (dlg.open && doc && (!doc.activeElement || doc.activeElement === doc.body || !dlg.contains(doc.activeElement))) {
          focusFallback();
        }
      };
      renderRem(null);
    }

    function onFrameTeardown(W) {
      if (!W || !W.key) return { hadLocalRead: false };
      closeSessionDialogs(W);
      const sess = sessions.get(W.key);
      if (!sess) return { hadLocalRead: false };
      const hadLocalRead = !!sess.localRead;
      sess.handles.clear();
      sessions.delete(W.key);
      return { hadLocalRead };
    }

    function onAuthPurge(pid) {
      for (const [, sess] of sessions.entries()) {
        sess.handles.clear();
        sess.sendApproved = false;
        sess.localRead = false;
        sess.hasRemembered = false;
      }
      sessions.clear();
      if (pid != null && pid !== '') deleteUserDb(pid);
    }

    return {
      handle,
      needsSendApproval,
      requestSendApproval,
      stopSending,
      revokeOpenHandles,
      getBarState,
      hasActivity,
      openManageDialog,
      onFrameTeardown,
      onAuthPurge,
      purgeWidgetRemembered,
      resolveFileForHdf5,
      markLocalRead,
      openCount,
    };
  }

  root.LyraWidgetFiles = {
    create,
    purgeWidgetRemembered,
    deleteUserDb,
    _test: {
      parseRelPath,
      isHiddenName,
      sanitizeLeafName,
      buildFsaTypes,
      buildInputAccept,
      buildVirtualTree,
    },
  };
})(typeof window !== 'undefined' ? window : globalThis);
