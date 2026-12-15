// Lazy Browser-Direct Federation Shell (#310 Batch 2).
// All remote REST, SSE, avatar updates, and media fetches run inside per-org isolated Web Workers.
(function (root) {
  'use strict';

  var BADGE_COLORS = [
    '#1d4ed8', '#0f766e', '#9f1239', '#047857',
    '#6d28d9', '#b45309', '#334155', '#0e7490',
  ];
  var ALLOWED_RASTER_MIMES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);
  var MAX_MEDIA_ENTRIES = 64;
  var IDLE_SSE_MS = 90000;
  var DB_NAME = 'lyra-fed-v1';
  var LAST_DAYS_WARN_SEC = 7 * 86400;
  var CHANNEL_NAME = 'lyra-fed-sync';

  var host = null;
  var inited = false;
  var sessions = new Map();       // orgId -> session state
  var savedOrgsOrder = [];        // ordered org ids
  var activeThread = null;        // { orgId, convId }
  var projectScope = 'mine';      // 'mine' | 'joined'
  var collapsedProjOrgs = new Set();
  var reqSeq = 0;
  var tabId = Math.random().toString(36).slice(2) + Date.now().toString(36);
  var channel = typeof root.BroadcastChannel === 'function' ? new root.BroadcastChannel(CHANNEL_NAME) : null;
  var idleTimer = null;
  var lastActivityAt = Date.now();
  var syncInFlight = null;
  var renderPending = false;
  var expandedFormOrgId = null;
  var editMemoOrgId = null;
  var editMemoDraft = '';
  var avatarEditOrgId = null;
  var avatarEditNotice = { orgId: null, text: '', error: '' };
  var removeConfirmOrgId = null;
  var joinErrorText = '';
  var lightboxDlg = null;

  // Per-(orgId, convId) isolated store
  var convMsgs = new Map();       // key -> { messages: [], hasMore: false, loading: false, pins: null, timeline: null, drawer: '', newCount: 0, atTail: true, lastMarkedReadId: 0 }
  var convDrafts = new Map();     // key -> string
  var convDraftVer = new Map();   // key -> monotonic edit counter
  var convReplyTo = new Map();    // key -> { id, senderName, excerpt }
  var convReplyVer = new Map();   // key -> monotonic reply target counter

  // Validated raster Blob ObjectURL LRU cache
  var mediaCache = new Map();     // cacheKey -> { url, orgId }
  var mediaInflight = new Map();  // cacheKey -> Promise<string|null>

  function el(tag, attrs) {
    var node = root.document.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i += 1) {
        var k = keys[i];
        var v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'text') node.textContent = String(v);
        else if (k === 'class') node.className = String(v);
        else if (k === 'hidden') node.hidden = !!v;
        else if (k === 'disabled') node.disabled = !!v;
        else if (k === 'checked') node.checked = !!v;
        else if (k === 'value') node.value = String(v);
        else if (k === 'bgColor') node.style.backgroundColor = String(v);
        else if (k.indexOf('on') === 0 && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (var j = 2; j < arguments.length; j += 1) {
      var child = arguments[j];
      if (child == null || child === false) continue;
      if (Array.isArray(child)) {
        for (var c = 0; c < child.length; c += 1) {
          if (child[c] != null && child[c] !== false) node.append(child[c]);
        }
      } else {
        node.append(child);
      }
    }
    return node;
  }

  function clearNode(node) {
    if (node) node.replaceChildren();
    return node;
  }

  function convKey(orgId, convId) {
    return String(orgId) + ':' + String(convId);
  }

  function ensureConvState(key) {
    var st = convMsgs.get(key);
    if (!st) {
      st = {
        messages: [],
        hasMore: false,
        hasNewer: false,
        loading: false,
        pins: null,
        timeline: null,
        drawer: '',
        newCount: 0,
        atTail: true,
        lastMarkedReadId: 0,
        inFlight: false,
        inFlightDraftVer: 0,
        inFlightReplyVer: 0,
        inFlightText: '',
        sendErrMsg: '',
      };
      convMsgs.set(key, st);
    }
    return st;
  }

  function setConvDraft(key, text, bumpVer) {
    convDrafts.set(key, String(text || ''));
    if (bumpVer !== false) {
      convDraftVer.set(key, (convDraftVer.get(key) || 0) + 1);
    }
  }

  function setConvReply(key, val) {
    if (val) convReplyTo.set(key, val);
    else convReplyTo.delete(key);
    convReplyVer.set(key, (convReplyVer.get(key) || 0) + 1);
  }

  function hashStr(str) {
    var h = 2166136261;
    var s = String(str || '');
    for (var i = 0; i < s.length; i += 1) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619) >>> 0;
    }
    return h >>> 0;
  }

  function orgColor(serverUrl) {
    return BADGE_COLORS[hashStr(serverUrl) % BADGE_COLORS.length];
  }

  function orgMonogram(memoName, serverUrl) {
    var src = String(memoName || '').trim();
    if (!src && serverUrl) {
      try { src = new URL(serverUrl).hostname; } catch (_e) { src = ''; }
    }
    var words = src.split(/[\s._-]+/).filter(Boolean);
    if (words.length >= 2) {
      var a = words[0].replace(/[^A-Za-z0-9]/g, '').charAt(0);
      var b = words[1].replace(/[^A-Za-z0-9]/g, '').charAt(0);
      if (a && b) return (a + b).toUpperCase();
    }
    var clean = src.replace(/[^A-Za-z0-9]/g, '');
    if (clean.length >= 2) return clean.slice(0, 2).toUpperCase();
    if (clean.length === 1) return clean.toUpperCase();
    return 'OR';
  }

  function hostDisplay(serverUrl) {
    try { return new URL(serverUrl).host; } catch (_e) { return String(serverUrl || ''); }
  }

  function sanitizeColorCss(c) {
    if (typeof c !== 'string') return null;
    if (root.LyraAvatar && typeof root.LyraAvatar.color === 'function') {
      return root.LyraAvatar.color(c);
    }
    return /^#[0-9a-fA-F]{6}$/.test(c) ? c : null;
  }

  function formatRelativeTime(sec) {
    if (!sec) return '';
    try {
      var d = new Date(sec * 1000);
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (_e) {
      return '';
    }
  }

  // --- Media ObjectURL LRU Cache ---
  function mediaTouch(key, val) {
    if (mediaCache.has(key)) mediaCache.delete(key);
    mediaCache.set(key, val);
    while (mediaCache.size > MAX_MEDIA_ENTRIES) {
      var oldest = mediaCache.keys().next().value;
      var entry = mediaCache.get(oldest);
      mediaCache.delete(oldest);
      if (entry && entry.url) {
        try { root.URL.revokeObjectURL(entry.url); } catch (_e) {}
      }
    }
  }

  function revokeMediaForOrg(orgId) {
    mediaCache.forEach(function (val, key) {
      if (orgId == null || val.orgId === orgId) {
        mediaCache.delete(key);
        if (val.url) {
          try { root.URL.revokeObjectURL(val.url); } catch (_e) {}
        }
      }
    });
  }

  function fetchWorkerMediaUrl(session, path, maxBytes) {
    if (!session || !session.worker || session.status !== 'signed_in') return Promise.resolve(null);
    if (typeof path !== 'string' || path.indexOf('/api/v1/') !== 0) return Promise.resolve(null);
    var key = String(session.org.id) + ':' + path;
    if (mediaCache.has(key)) {
      var hit = mediaCache.get(key);
      mediaTouch(key, hit);
      return Promise.resolve(hit.url);
    }
    if (mediaInflight.has(key)) return mediaInflight.get(key);
    var gen = session.workerGen;
    var p = workerCall(session, {
      type: 'request',
      method: 'GET',
      path: path,
      binary: true,
      maxBytes: maxBytes || (8 * 1024 * 1024),
    }).then(function (res) {
      mediaInflight.delete(key);
      if (!res || !res.ok || session.workerGen !== gen || !ALLOWED_RASTER_MIMES.has(res.mime) || !(res.buffer instanceof ArrayBuffer)) {
        return null;
      }
      var url = root.URL.createObjectURL(new root.Blob([res.buffer], { type: res.mime }));
      mediaTouch(key, { url: url, orgId: session.org.id });
      return url;
    }).catch(function () {
      mediaInflight.delete(key);
      return null;
    });
    mediaInflight.set(key, p);
    return p;
  }

  function buildRemoteAvatar(session, person, sm) {
    var spec = root.LyraAvatar ? root.LyraAvatar.spec(person || {}) : { bg: orgColor(session && session.org.server_url), fg: '#ffffff', text: '?' };
    var wrap = el('span', { class: 'fed-remote-av' + (sm ? ' is-sm' : ''), bgColor: spec.bg });
    var txt = el('span', { text: spec.text });
    wrap.append(txt);
    var imgPath = spec.image;
    if (imgPath) {
      if (imgPath.indexOf('/static/avatars/') === 0) {
        var staticImg = el('img', { alt: '', src: imgPath });
        staticImg.addEventListener('error', function () { staticImg.remove(); });
        clearNode(wrap);
        wrap.append(staticImg);
      } else if (session && imgPath.indexOf('/api/v1/avatars/') === 0) {
        fetchWorkerMediaUrl(session, imgPath, 2 * 1024 * 1024).then(function (blobUrl) {
          if (!blobUrl || !wrap.isConnected) return;
          var bImg = el('img', { alt: '', src: blobUrl });
          bImg.addEventListener('error', function () { bImg.remove(); });
          clearNode(wrap);
          wrap.append(bImg);
        });
      }
    }
    return wrap;
  }

  // --- IndexedDB + Web Crypto AES-GCM Token Vault ---
  function openVaultDb() {
    if (!root.indexedDB || !root.crypto || !root.crypto.subtle) return Promise.resolve(null);
    return new Promise(function (resolve) {
      try {
        var req = root.indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = function () {
          var db = req.result;
          if (!db.objectStoreNames.contains('keys')) db.createObjectStore('keys');
          if (!db.objectStoreNames.contains('tokens')) db.createObjectStore('tokens');
        };
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { resolve(null); };
      } catch (_e) {
        resolve(null);
      }
    });
  }

  function idbGet(db, storeName, key) {
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction(storeName, 'readonly');
        var req = tx.objectStore(storeName).get(key);
        req.onsuccess = function () { resolve(req.result || null); };
        req.onerror = function () { resolve(null); };
      } catch (_e) { resolve(null); }
    });
  }

  function idbPut(db, storeName, key, val) {
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction(storeName, 'readwrite');
        tx.objectStore(storeName).put(val, key);
        tx.oncomplete = function () { resolve(true); };
        tx.onerror = function () { resolve(false); };
      } catch (_e) { resolve(false); }
    });
  }

  function idbDelete(db, storeName, key) {
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction(storeName, 'readwrite');
        tx.objectStore(storeName).delete(key);
        tx.oncomplete = function () { resolve(true); };
        tx.onerror = function () { resolve(false); };
      } catch (_e) { resolve(false); }
    });
  }

  function idbClear(db, storeName) {
    return new Promise(function (resolve) {
      try {
        var tx = db.transaction(storeName, 'readwrite');
        tx.objectStore(storeName).clear();
        tx.oncomplete = function () { resolve(true); };
        tx.onerror = function () { resolve(false); };
      } catch (_e) { resolve(false); }
    });
  }

  function getOrCreateMasterKey(db) {
    return idbGet(db, 'keys', 'master').then(function (existing) {
      if (existing) return existing;
      return root.crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']).then(function (k) {
        return idbPut(db, 'keys', 'master', k).then(function () { return k; });
      });
    }).catch(function () { return null; });
  }

  function sealVaultToken(orgId, token, expiresAt) {
    if (!token) return Promise.resolve(false);
    return openVaultDb().then(function (db) {
      if (!db) return false;
      return getOrCreateMasterKey(db).then(function (key) {
        if (!key) { db.close(); return false; }
        var iv = root.crypto.getRandomValues(new Uint8Array(12));
        var pt = new TextEncoder().encode(token);
        return root.crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv }, key, pt).then(function (ct) {
          return idbPut(db, 'tokens', String(orgId), {
            iv: Array.from(iv),
            ct: Array.from(new Uint8Array(ct)),
            expiresAt: expiresAt || null,
          }).finally(function () { db.close(); });
        });
      });
    }).catch(function () { return false; });
  }

  function openVaultToken(orgId) {
    return openVaultDb().then(function (db) {
      if (!db) return null;
      return Promise.all([idbGet(db, 'keys', 'master'), idbGet(db, 'tokens', String(orgId))]).then(function (pair) {
        var key = pair[0];
        var rec = pair[1];
        if (!key || !rec || !rec.iv || !rec.ct) {
          db.close();
          return null;
        }
        if (rec.expiresAt && rec.expiresAt * 1000 <= Date.now()) {
          return idbDelete(db, 'tokens', String(orgId)).then(function () {
            db.close();
            return null;
          });
        }
        return root.crypto.subtle.decrypt(
          { name: 'AES-GCM', iv: new Uint8Array(rec.iv) },
          key,
          new Uint8Array(rec.ct)
        ).then(function (buf) {
          db.close();
          return { token: new TextDecoder().decode(buf), expiresAt: rec.expiresAt || null };
        }).catch(function () {
          return idbDelete(db, 'tokens', String(orgId)).then(function () {
            db.close();
            return null;
          });
        });
      });
    }).catch(function () { return null; });
  }

  function deleteVaultToken(orgId) {
    return openVaultDb().then(function (db) {
      if (!db) return;
      return idbDelete(db, 'tokens', String(orgId)).finally(function () { db.close(); });
    }).catch(function () {});
  }

  function wipeAllVaultTokens() {
    return openVaultDb().then(function (db) {
      if (!db) return;
      return idbClear(db, 'tokens').finally(function () { db.close(); });
    }).catch(function () {});
  }

  // --- Worker Lifecycle & IPC ---
  function nextId() {
    reqSeq += 1;
    return reqSeq;
  }

  function terminateSessionWorker(session) {
    if (!session) return;
    session.workerGen += 1;
    if (session.sseDebounce) {
      clearTimeout(session.sseDebounce);
      session.sseDebounce = null;
    }
    session.sseOpen = false;
    if (session.pending) {
      session.pending.forEach(function (entry) {
        entry.reject(new Error('worker terminated'));
      });
      session.pending.clear();
    }
    if (session.worker) {
      try { session.worker.terminate(); } catch (_e) {}
      session.worker = null;
    }
  }

  function spawnWorkerForOrigin(workerUrl, orgOrigin, onEvent) {
    var w = new Worker(workerUrl);
    var pending = new Map();
    w.onmessage = function (ev) {
      var msg = ev.data || {};
      if (msg.id && pending.has(msg.id)) {
        var slot = pending.get(msg.id);
        pending.delete(msg.id);
        slot.resolve(msg);
        return;
      }
      if (onEvent) onEvent(msg);
    };
    w.onerror = function () {
      pending.forEach(function (slot) {
        slot.resolve({ ok: false, status: 0, data: { error: 'worker_error', message: 'Worker failure' } });
      });
      pending.clear();
    };
    var call = function (payload, transfers) {
      var id = nextId();
      var req = Object.assign({}, payload, { id: id });
      return new Promise(function (resolve, reject) {
        pending.set(id, { resolve: resolve, reject: reject });
        try {
          if (transfers && transfers.length) w.postMessage(req, transfers);
          else w.postMessage(req);
        } catch (err) {
          pending.delete(id);
          reject(err);
        }
      });
    };
    var notify = function (payload) {
      try { w.postMessage(payload); } catch (_e) {}
    };
    return call({ type: 'init', orgOrigin: orgOrigin }).then(function (initRes) {
      if (!initRes || !initRes.ok) throw new Error((initRes && initRes.data && initRes.data.message) || 'Worker init failed');
      return { worker: w, pending: pending, call: call, notify: notify };
    });
  }

  function ensureOrgWorker(session) {
    if (session.worker && session.workerCall) return Promise.resolve(session);
    if (session.workerPromise) return session.workerPromise;
    var gen = session.workerGen;
    var workerUrl = '/api/v1/federation/worker.js?org_id=' + encodeURIComponent(session.org.id);
    session.workerPromise = spawnWorkerForOrigin(workerUrl, session.org.server_url, function (msg) {
      if (session.workerGen !== gen) return;
      handleWorkerEvent(session, msg);
    }).then(function (handle) {
      session.workerPromise = null;
      if (session.workerGen !== gen) {
        try { handle.worker.terminate(); } catch (_e) {}
        return null;
      }
      session.worker = handle.worker;
      session.pending = handle.pending;
      session.workerCall = handle.call;
      session.workerNotify = handle.notify;
      return session;
    }).catch(function (err) {
      session.workerPromise = null;
      throw err;
    });
    return session.workerPromise;
  }

  function workerCall(session, payload, transfers) {
    var gen = session.workerGen;
    return ensureOrgWorker(session).then(function (ready) {
      if (!ready || session.workerGen !== gen) return { ok: false, status: 0, data: null };
      return ready.workerCall(payload, transfers).then(function (res) {
        if (session.workerGen === gen && payload.type === 'request' && payload.auth !== false && res && res.status === 401) {
          handleSessionInvalidated(session, 'revoked', 'Access revoked or session expired.');
        }
        return res;
      });
    });
  }

  function handleSessionInvalidated(session, nextStatus, notice) {
    if (!session || (session.status === nextStatus && !session.worker)) return;
    terminateSessionWorker(session);
    revokeMediaForOrg(session.org.id);
    clearConvCacheForOrg(session.org.id);
    session.status = nextStatus || 'revoked';
    session.me = null;
    session.convs = [];
    session.projects = [];
    session.expiresAt = null;
    session.persistent = false;
    deleteVaultToken(session.org.id);
    if (activeThread && activeThread.orgId === session.org.id) {
      closeRemoteThread();
    }
    broadcastInvalidate('session', session.org.id);
    scheduleRender();
    if (notice && host && host.toast) host.toast(notice, 'bad');
  }

  function handleWorkerEvent(session, msg) {
    if (!msg || !msg.type) return;
    if (msg.type === 'sse_signed_out') {
      handleSessionInvalidated(session, 'revoked', session.org.memo_name + ': access revoked or signed out.');
      return;
    }
    if (msg.type === 'sse_error' && msg.fatal) {
      var nextSt = msg.status === 403 ? 'not_supported' : 'revoked';
      handleSessionInvalidated(session, nextSt, session.org.memo_name + ': remote access ended.');
      return;
    }
    if (msg.type !== 'sse_event') return;
    var kind = msg.event;
    var data = msg.data || {};
    if (kind === 'message') {
      var cid = data.conversation_id;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === cid) {
        refreshOpenThread(session, cid, true);
      }
      debounceRefreshOrgData(session, false);
    } else if (kind === 'principal') {
      refreshOrgMe(session);
      debounceRefreshOrgData(session, false);
    } else if (kind === 'reaction' || kind === 'pin') {
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === data.conversation_id) {
        refreshOpenThread(session, data.conversation_id, false);
      }
    } else if (kind === 'task_history') {
      if (activeThread && activeThread.orgId === session.org.id) {
        var st = convMsgs.get(convKey(session.org.id, activeThread.convId));
        var conv = findOrgConv(session, activeThread.convId);
        if (st && st.drawer === 'timeline' && conv && conv.task_id === data.task_id) {
          loadTimelineDrawer(session, conv.task_id, activeThread.convId);
        }
      }
    } else if (kind === 'workspace' || kind === 'conversation' || kind === 'project') {
      if (kind === 'workspace') refreshOrgMe(session);
      debounceRefreshOrgData(session, true);
      if (activeThread && activeThread.orgId === session.org.id && data.conversation_id === activeThread.convId) {
        refreshOpenThread(session, activeThread.convId, kind === 'workspace');
      }
    }
  }

  function debounceRefreshOrgData(session, withProjects) {
    if (session.status !== 'signed_in') return;
    if (withProjects) session.wantProjectsRefresh = true;
    if (session.sseDebounce) return;
    session.sseDebounce = setTimeout(function () {
      session.sseDebounce = null;
      var wantProj = !!session.wantProjectsRefresh;
      session.wantProjectsRefresh = false;
      refreshOrgConversations(session);
      if (wantProj) refreshOrgProjects(session);
    }, 180);
  }

  // --- Idle 90s SSE Disconnect & Cross-Tab Sync ---
  function markUserActivity() {
    lastActivityAt = Date.now();
    if (!root.document.hidden) {
      sessions.forEach(function (s) {
        if (s.status === 'signed_in' && !s.sseOpen && s.worker && s.workerNotify) {
          s.sseOpen = true;
          s.workerNotify({ type: 'sse_open' });
          refreshOrgConversations(s);
        }
      });
    }
  }

  function checkIdleSse() {
    var shouldDisconnect = root.document.hidden || ((Date.now() - lastActivityAt >= IDLE_SSE_MS) && !activeThread);
    if (!shouldDisconnect) return;
    sessions.forEach(function (s) {
      if (s.sseOpen && s.worker && s.workerNotify) {
        s.sseOpen = false;
        s.workerNotify({ type: 'sse_close' });
      }
    });
  }

  function broadcastInvalidate(kind, orgId, convId) {
    if (!channel) return;
    try {
      channel.postMessage({ type: kind, orgId: orgId || null, convId: convId || null, sender: tabId });
    } catch (_e) {}
  }

  // --- Remote Data Fetching ---
  function clearConvCacheForOrg(orgId) {
    var prefix = String(orgId) + ':';
    convMsgs.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convMsgs.delete(k); });
    convDrafts.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convDrafts.delete(k); });
    convDraftVer.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convDraftVer.delete(k); });
    convReplyTo.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convReplyTo.delete(k); });
    convReplyVer.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convReplyVer.delete(k); });
  }

  function findOrgConv(session, convId) {
    if (!session || !Array.isArray(session.convs)) return null;
    for (var i = 0; i < session.convs.length; i += 1) {
      if (session.convs[i].id === convId) return session.convs[i];
    }
    return null;
  }

  function refreshOrgMe(session) {
    if (!session || session.status !== 'signed_in') return Promise.resolve(null);
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/me' }).then(function (res) {
      if (!res || !res.ok || !res.data) return null;
      session.me = res.data;
      scheduleRender();
      return session.me;
    });
  }

  function refreshOrgConversations(session) {
    if (!session || session.status !== 'signed_in') return Promise.resolve();
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/conversations' }).then(function (res) {
      if (!res) return;
      if (res.ok && res.data && Array.isArray(res.data.conversations)) {
        session.convs = res.data.conversations;
        scheduleRender();
      } else if (res.status === 0) {
        session.status = 'unreachable';
        scheduleRender();
      }
    });
  }

  function refreshOrgProjects(session) {
    if (!session || session.status !== 'signed_in') return Promise.resolve();
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/projects' }).then(function (res) {
      if (!res) return;
      if (res.ok && res.data && Array.isArray(res.data.projects)) {
        session.projects = res.data.projects;
        scheduleRender();
      }
    });
  }

  function hydrateSignedInSession(session, openStream) {
    session.status = 'signed_in';
    session.errorMsg = '';
    return Promise.all([
      refreshOrgMe(session),
      refreshOrgConversations(session),
      refreshOrgProjects(session),
    ]).then(function () {
      if (openStream && session.status === 'signed_in' && session.workerNotify && !root.document.hidden) {
        session.sseOpen = true;
        session.workerNotify({ type: 'sse_open' });
      }
      scheduleRender();
    });
  }

  function tryAutoUnlockSession(session) {
    if (!session || session.autoTried) return Promise.resolve();
    session.autoTried = true;
    if (session.org.token_locked) {
      session.status = 'locked';
      session.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
      scheduleRender();
      return Promise.resolve();
    }
    return openVaultToken(session.org.id).then(function (vault) {
      if (vault && vault.token) {
        session.expiresAt = vault.expiresAt || session.org.cred_expires_at || null;
        session.persistent = true;
        return ensureOrgWorker(session).then(function () {
          return workerCall(session, { type: 'set_token', token: vault.token });
        }).then(function () {
          return hydrateSignedInSession(session, true);
        }).then(function () {
          if (session.status === 'signed_in' && session.me) return;
        });
      }
      if (session.org.cred_kind === 'shell_token' && session.org.has_secret) {
        return host.api('POST', '/api/v1/federation/saved-orgs/' + session.org.id + '/unlock', {}).then(function (uRes) {
          if (!uRes || !uRes.token) return;
          session.expiresAt = session.org.cred_expires_at || null;
          session.persistent = true;
          return ensureOrgWorker(session).then(function () {
            return workerCall(session, { type: 'set_token', token: uRes.token });
          }).then(function () {
            return hydrateSignedInSession(session, true);
          });
        }).catch(function (err) {
          if (err && err.code === 'federation_key_mismatch') {
            session.status = 'locked';
            session.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
          } else {
            session.status = 'signed_out';
          }
          scheduleRender();
        });
      }
      session.status = 'signed_out';
      scheduleRender();
    });
  }

  function syncSavedOrgsFromHome() {
    if (!host || !host.api) return Promise.resolve();
    if (syncInFlight) return syncInFlight;
    syncInFlight = host.api('GET', '/api/v1/federation/saved-orgs').then(function (res) {
      syncInFlight = null;
      var orgs = (res && Array.isArray(res.orgs)) ? res.orgs : [];
      var nextIds = [];
      var present = new Set();
      orgs.forEach(function (org) {
        nextIds.push(org.id);
        present.add(org.id);
        var existing = sessions.get(org.id);
        if (existing) {
          existing.org = org;
          if (org.token_locked && existing.status !== 'signed_in') {
            existing.status = 'locked';
            existing.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
          } else if (existing.cleanupPending && org.cred_kind === 'none' && !org.token_locked && !org.has_secret) {
            existing.cleanupPending = false;
            existing.errorMsg = '';
          }
        } else {
          var st = org.token_locked ? 'locked' : 'signed_out';
          var created = {
            org: org,
            status: st,
            errorMsg: org.token_locked ? 'Saved sign-in key mismatch on this Home server. Sign in again.' : '',
            cleanupPending: false,
            cleanupBusy: false,
            workerGen: 0,
            worker: null,
            workerPromise: null,
            workerCall: null,
            workerNotify: null,
            pending: null,
            sseOpen: false,
            sseDebounce: null,
            wantProjectsRefresh: false,
            me: null,
            convs: [],
            projects: [],
            expiresAt: org.cred_expires_at || null,
            persistent: org.cred_kind === 'shell_token',
            autoTried: false,
          };
          sessions.set(org.id, created);
          tryAutoUnlockSession(created);
        }
      });
      sessions.forEach(function (s, id) {
        if (!present.has(id)) {
          terminateSessionWorker(s);
          revokeMediaForOrg(id);
          clearConvCacheForOrg(id);
          deleteVaultToken(id);
          if (activeThread && activeThread.orgId === id) closeRemoteThread();
          sessions.delete(id);
        }
      });
      savedOrgsOrder = nextIds;
      scheduleRender();
    }).catch(function () {
      syncInFlight = null;
    });
    return syncInFlight;
  }

  // --- Actions against Home & Remote Worker ---
  function friendlyAuthError(status, data) {
    var code = data && data.error ? data.error : '';
    if (status === 404 || status === 405) {
      return {
        statusKind: 'not_supported',
        message: 'Not supported: this server needs a newer Lyra release (Task #310) before Joined orgs can sign in.',
      };
    }
    if (status === 403 && code === 'origin_not_allowed') {
      return {
        statusKind: 'signed_out',
        message: 'Origin not allowed (403): ask the remote server owner to add this Home origin under Guests -> Trusted Lyra origins.',
      };
    }
    if (status === 401) {
      return { statusKind: 'signed_out', message: 'Wrong username or password (or guest account disabled).' };
    }
    if (status === 429) {
      return { statusKind: 'signed_out', message: (data && data.message) || 'Too many sign-in attempts. Try again later.' };
    }
    if (status === 0) {
      return {
        statusKind: 'unreachable',
        message: 'Could not reach the remote server. Check the HTTPS address, certificate trust, and Trusted Lyra origins.',
      };
    }
    return { statusKind: 'signed_out', message: (data && data.message) || ('Sign-in failed (HTTP ' + status + ').') };
  }

  function joinNewOrg(fields, onDone) {
    joinErrorText = '';
    var rawUrl = String(fields.serverUrl || '').trim();
    var username = String(fields.username || '').trim();
    var password = String(fields.password || '');
    var memo = String(fields.memo || '').trim();
    var rememberBrowser = !!fields.rememberBrowser;
    var saveServer = !!fields.saveServer;
    var u;
    try {
      u = new URL(rawUrl);
    } catch (_e) {
      joinErrorText = 'Enter a valid HTTPS server URL (for example https://...).';
      onDone(false);
      return;
    }
    if (u.protocol !== 'https:') {
      joinErrorText = 'Plain http:// is not allowed for joined orgs. Use an https:// server address.';
      onDone(false);
      return;
    }
    if (!username || !password) {
      joinErrorText = 'Enter your guest username and password.';
      onDone(false);
      return;
    }
    var origin = u.origin;
    var workerUrl = '/api/v1/federation/worker.js?origin=' + encodeURIComponent(origin);
    var tempHandle = null;
    spawnWorkerForOrigin(workerUrl, origin, null).then(function (h) {
      tempHandle = h;
      return h.call({
        type: 'login',
        username: username,
        password: password,
        remember: rememberBrowser || saveServer,
        returnToken: true,
      });
    }).then(function (loginRes) {
      if (tempHandle) {
        try { tempHandle.worker.terminate(); } catch (_e) {}
        tempHandle = null;
      }
      if (!loginRes || !loginRes.ok || !loginRes.data || !loginRes.data.token) {
        var info = friendlyAuthError(loginRes ? loginRes.status : 0, loginRes ? loginRes.data : null);
        joinErrorText = info.message;
        onDone(false);
        return;
      }
      var d = loginRes.data;
      var tok = d.token;
      var uname = (d.user && d.user.username) ? d.user.username : username.toLowerCase();
      var chosenMemo = memo || d.org_name || u.host;
      var homePayload = saveServer ? {
        memo_name: chosenMemo,
        server_url: origin,
        username: uname,
        cred_kind: 'shell_token',
        token: tok,
        cred_expires_at: d.expires_at,
      } : {
        memo_name: chosenMemo,
        server_url: origin,
        username: uname,
        cred_kind: 'none',
      };
      return host.api('POST', '/api/v1/federation/saved-orgs', homePayload).then(function (saveRes) {
        var org = saveRes && saveRes.org;
        if (!org) throw new Error('Failed to save org metadata');
        var existing = sessions.get(org.id);
        if (existing) terminateSessionWorker(existing);
        var session = {
          org: org,
          status: 'signed_in',
          errorMsg: '',
          cleanupPending: false,
          cleanupBusy: false,
          workerGen: existing ? existing.workerGen + 1 : 1,
          worker: null,
          workerPromise: null,
          workerCall: null,
          workerNotify: null,
          pending: null,
          sseOpen: false,
          sseDebounce: null,
          wantProjectsRefresh: false,
          me: Object.assign({}, d.user, { org_name: d.org_name, capabilities: d.capabilities }),
          convs: [],
          projects: [],
          expiresAt: d.expires_at || null,
          persistent: !!(rememberBrowser || saveServer),
          autoTried: true,
        };
        sessions.set(org.id, session);
        if (!savedOrgsOrder.includes(org.id)) savedOrgsOrder.push(org.id);
        var pVault = rememberBrowser ? sealVaultToken(org.id, tok, d.expires_at) : deleteVaultToken(org.id);
        return Promise.all([
          pVault,
          ensureOrgWorker(session).then(function () {
            return workerCall(session, { type: 'set_token', token: tok });
          }),
        ]).then(function () {
          return hydrateSignedInSession(session, true);
        }).then(function () {
          broadcastInvalidate('orgs');
          if (host.toast) host.toast('Joined ' + org.memo_name + '.', 'ok');
          onDone(true);
        });
      });
    }).catch(function (err) {
      if (tempHandle) {
        try { tempHandle.worker.terminate(); } catch (_e) {}
      }
      joinErrorText = (err && err.message) || 'Failed to join remote org.';
      onDone(false);
    });
  }

  function signInSavedOrg(session, password, rememberBrowser, saveServer, onDone) {
    if (!session || !password) {
      onDone('Enter your password.');
      return;
    }
    var gen = session.workerGen;
    ensureOrgWorker(session).then(function () {
      return workerCall(session, {
        type: 'login',
        username: session.org.username,
        password: password,
        remember: rememberBrowser || saveServer,
        returnToken: true,
      });
    }).then(function (loginRes) {
      if (session.workerGen !== gen) return;
      if (!loginRes || !loginRes.ok || !loginRes.data || !loginRes.data.token) {
        var info = friendlyAuthError(loginRes ? loginRes.status : 0, loginRes ? loginRes.data : null);
        session.status = info.statusKind;
        session.errorMsg = info.message;
        onDone(info.message);
        scheduleRender();
        return;
      }
      var d = loginRes.data;
      var patchPayload = saveServer ? {
        cred_kind: 'shell_token',
        token: d.token,
        cred_expires_at: d.expires_at,
      } : { cred_kind: 'none' };
      return host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, patchPayload).then(function (pRes) {
        if (session.workerGen !== gen) return;
        if (pRes && pRes.org) session.org = pRes.org;
        session.cleanupPending = false;
        session.cleanupBusy = false;
        session.errorMsg = '';
        session.expiresAt = d.expires_at || null;
        session.persistent = !!(rememberBrowser || saveServer);
        session.me = Object.assign({}, d.user, { org_name: d.org_name, capabilities: d.capabilities });
        return (rememberBrowser ? sealVaultToken(session.org.id, d.token, d.expires_at) : deleteVaultToken(session.org.id)).then(function () {
          return hydrateSignedInSession(session, true);
        }).then(function () {
          expandedFormOrgId = null;
          broadcastInvalidate('orgs', session.org.id);
          if (host.toast) host.toast('Signed in to ' + session.org.memo_name + '.', 'ok');
          onDone('');
        });
      }, function (patchErr) {
        if (session.workerGen !== gen) return;
        if (session.worker) workerCall(session, { type: 'clear_token' }).catch(function () {});
        var patchMsg = (patchErr && patchErr.message) || 'Failed to update saved sign-in preference.';
        session.errorMsg = patchMsg;
        onDone(patchMsg);
        scheduleRender();
      });
    }).catch(function (err) {
      onDone((err && err.message) || 'Sign-in failed.');
    });
  }

  function clearHomeQuickSignIn(session) {
    return host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { cred_kind: 'none' }).then(function (r) {
      if (r && r.org) session.org = r.org;
      session.cleanupPending = false;
      return { ok: true };
    }, function (err) {
      session.cleanupPending = true;
      return { ok: false, message: (err && err.message) || 'Failed to clear saved quick sign-in on Home.' };
    });
  }

  function retryClearHomeQuickSignIn(session) {
    if (!session || session.cleanupBusy) return Promise.resolve();
    session.cleanupBusy = true;
    scheduleRender();
    return clearHomeQuickSignIn(session).then(function (res) {
      session.cleanupBusy = false;
      if (res.ok) {
        session.errorMsg = '';
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Cleared saved quick sign-in for ' + session.org.memo_name + '.', 'ok');
      } else {
        session.errorMsg = 'Signed out locally, but failed to clear saved quick sign-in on Home: ' + res.message;
        scheduleRender();
        if (host && host.toast) host.toast('Failed to clear saved quick sign-in on Home.', 'bad');
      }
    });
  }

  function signOutSavedOrg(session) {
    if (!session) return Promise.resolve();
    var pLogout = session.worker
      ? workerCall(session, { type: 'logout' }).catch(function () {})
      : Promise.resolve();
    var needHomeClear = !!(session.org.cred_kind === 'shell_token' || session.org.token_locked || session.org.has_secret || session.cleanupPending);
    var pHome = needHomeClear ? clearHomeQuickSignIn(session) : Promise.resolve({ ok: true });
    return Promise.all([pLogout, pHome, deleteVaultToken(session.org.id)]).then(function (results) {
      var homeRes = results[1];
      terminateSessionWorker(session);
      revokeMediaForOrg(session.org.id);
      clearConvCacheForOrg(session.org.id);
      session.status = 'signed_out';
      session.me = null;
      session.convs = [];
      session.projects = [];
      session.expiresAt = null;
      session.persistent = false;
      if (activeThread && activeThread.orgId === session.org.id) closeRemoteThread();
      if (homeRes && !homeRes.ok) {
        session.cleanupPending = true;
        session.cleanupBusy = false;
        session.errorMsg = 'Signed out locally, but failed to clear saved quick sign-in on Home: ' + homeRes.message;
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Signed out locally, but failed to clear saved quick sign-in on Home.', 'bad');
      } else {
        session.cleanupPending = false;
        session.cleanupBusy = false;
        session.errorMsg = '';
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Signed out of ' + session.org.memo_name + '.');
      }
    });
  }

  function removeSavedOrg(session) {
    if (!session) return Promise.resolve();
    var orgId = session.org.id;
    var pLogout = session.worker
      ? workerCall(session, { type: 'logout' }).catch(function () {})
      : Promise.resolve();
    return pLogout.finally(function () {
      terminateSessionWorker(session);
      revokeMediaForOrg(orgId);
      clearConvCacheForOrg(orgId);
      return deleteVaultToken(orgId);
    }).then(function () {
      return host.api('DELETE', '/api/v1/federation/saved-orgs/' + orgId);
    }).then(function () {
      sessions.delete(orgId);
      savedOrgsOrder = savedOrgsOrder.filter(function (id) { return id !== orgId; });
      if (activeThread && activeThread.orgId === orgId) closeRemoteThread();
      removeConfirmOrgId = null;
      broadcastInvalidate('orgs', orgId);
      scheduleRender();
      if (host && host.toast) host.toast('Removed joined org.');
    }).catch(function (err) {
      if (host && host.toast) host.toast((err && err.message) || 'Failed to remove org.', 'bad');
    });
  }

  function patchOrgMemo(session, nextMemo) {
    var clean = String(nextMemo || '').trim();
    if (!clean) return Promise.reject(new Error('Memo name cannot be empty.'));
    return host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { memo_name: clean }).then(function (res) {
      if (res && res.org) session.org = res.org;
      editMemoOrgId = null;
      editMemoDraft = '';
      broadcastInvalidate('orgs', session.org.id);
      scheduleRender();
      if (host && host.toast) host.toast('Updated memo name.', 'ok');
    });
  }

  function toggleOrgSidebarCollapsed(session) {
    var nextVal = !session.org.collapsed;
    session.org.collapsed = nextVal;
    scheduleRender();
    host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { collapsed: nextVal }).then(function (res) {
      if (res && res.org) session.org = res.org;
      broadcastInvalidate('orgs', session.org.id);
    }).catch(function () {});
  }

  // --- Org Card Status Chip Logic ---
  function orgStatusInfo(session) {
    var st = session.status;
    if (st === 'signed_in') {
      if (session.persistent && session.expiresAt) {
        var nowSec = Math.floor(Date.now() / 1000);
        var rem = session.expiresAt - nowSec;
        if (rem > 0 && rem <= LAST_DAYS_WARN_SEC) {
          var days = Math.max(1, Math.ceil(rem / 86400));
          return { cls: 'is-warn', text: 'Expires in ' + days + (days === 1 ? ' day' : ' days') };
        }
      }
      return { cls: 'is-ok', text: 'Signed in' };
    }
    if (session.cleanupPending) return { cls: 'is-bad', text: 'Cleanup failed' };
    if (st === 'unreachable') return { cls: 'is-warn', text: 'Unreachable' };
    if (st === 'revoked') return { cls: 'is-bad', text: 'Access revoked' };
    if (st === 'not_supported') return { cls: 'is-bad', text: 'Not supported' };
    if (st === 'locked') return { cls: 'is-warn', text: 'Signed out' };
    return { cls: '', text: 'Signed out' };
  }

  // --- Render: Joined Orgs Panel (#guest-joined-orgs) ---
  function buildJoinFormSection() {
    var sec = el('section', { class: 'admin-section fed-join-sec' },
      el('h2', { class: 'pane-title', text: 'Join another Lyra org' }),
      el('p', { class: 'lede muted', text: 'Connect directly from your browser as a guest on another Lyra server. External messages and files never pass through your Home server.' })
    );
    var urlIn = el('input', { type: 'url', name: 'server_url', placeholder: 'https://...', autocomplete: 'url', spellcheck: 'false', required: true });
    var userIn = el('input', { type: 'text', name: 'username', placeholder: 'Guest username', autocomplete: 'username', spellcheck: 'false', required: true });
    var passIn = el('input', { type: 'password', name: 'password', placeholder: 'Guest password', autocomplete: 'current-password', required: true });
    var memoIn = el('input', { type: 'text', name: 'memo_name', placeholder: 'Optional nickname shown on Home', maxlength: '80' });
    var remChk = el('input', { type: 'checkbox', checked: true });
    var saveChk = el('input', { type: 'checkbox', checked: false });
    var errEl = el('p', { class: 'error', role: 'alert', hidden: !joinErrorText, text: joinErrorText });
    var submitBtn = el('button', { type: 'submit', class: 'primary solid', text: 'Join org' });

    var form = el('form', { class: 'fed-join-form', id: 'fed-join-form' },
      el('div', { class: 'fed-form-grid' },
        el('label', null, el('span', { text: 'Remote server URL (HTTPS)' }), urlIn),
        el('label', null, el('span', { text: 'Memo name' }), memoIn),
        el('label', null, el('span', { text: 'Guest username' }), userIn),
        el('label', null, el('span', { text: 'Guest password' }), passIn)
      ),
      el('div', { class: 'fed-checks' },
        el('label', null, remChk, el('span', { text: 'Remember me for 90 days' })),
        el('label', null, saveChk, el('span', { text: 'Save quick sign-in on this server (encrypted)' }))
      ),
      el('p', { class: 'fed-hint', text: 'Quick sign-in seals your revocable guest session token with Home encryption. Your password is never stored.' }),
      errEl,
      el('div', { class: 'fed-form-actions' }, submitBtn)
    );

    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      submitBtn.disabled = true;
      joinNewOrg({
        serverUrl: urlIn.value,
        username: userIn.value,
        password: passIn.value,
        memo: memoIn.value,
        rememberBrowser: remChk.checked,
        saveServer: saveChk.checked,
      }, function (ok) {
        submitBtn.disabled = false;
        passIn.value = '';
        if (ok) {
          urlIn.value = '';
          userIn.value = '';
          memoIn.value = '';
          errEl.hidden = true;
          errEl.textContent = '';
        } else {
          errEl.textContent = joinErrorText;
          errEl.hidden = !joinErrorText;
        }
      });
    });

    sec.append(form);
    return sec;
  }

  function buildRemoteAvatarEditor(session) {
    var wrap = el('div', { class: 'fed-avatar-editor' });
    var curAv = (session.me && session.me.avatar) || {};
    var curColor = (typeof curAv === 'object' && curAv && curAv.color) || 'cobalt';
    var curIcon = (typeof curAv === 'object' && curAv && curAv.icon) || 'spark';
    var sameOrgNotice = avatarEditNotice.orgId === session.org.id ? avatarEditNotice : { text: '', error: '' };
    var errEl = el('p', { class: 'error', role: 'alert', hidden: !sameOrgNotice.error, text: sameOrgNotice.error });
    var statusEl = el('span', { class: 'muted', text: sameOrgNotice.text });

    var palette = (root.LyraAvatar && root.LyraAvatar.PALETTE) || [
      { name: 'indigo', bg: '#3f37c9' },
      { name: 'teal', bg: '#0f6e66' },
      { name: 'crimson', bg: '#b4233c' },
      { name: 'emerald', bg: '#08704f' },
      { name: 'cobalt', bg: '#1d4fd8' },
      { name: 'plum', bg: '#7b2cbf' },
    ];
    var iconsMap = (root.LyraAvatar && root.LyraAvatar.ICONS) || { spark: '*', star: '*' };

    var swatchesRow = el('div', { class: 'fed-swatches' });
    var iconsRow = el('div', { class: 'fed-icons' });

    function applyPreset(nextIcon, nextColor) {
      avatarEditNotice = { orgId: session.org.id, text: 'Saving...', error: '' };
      errEl.hidden = true;
      statusEl.textContent = avatarEditNotice.text;
      workerCall(session, {
        type: 'request',
        method: 'PATCH',
        path: '/api/v1/me/avatar',
        body: { icon: nextIcon, color: nextColor, image: null },
      }).then(function (res) {
        if (!res || !res.ok) {
          var msg = (res && res.data && res.data.message) || 'Avatar update failed.';
          avatarEditNotice = { orgId: session.org.id, text: '', error: msg };
          errEl.textContent = msg;
          errEl.hidden = false;
          statusEl.textContent = '';
          return;
        }
        avatarEditNotice = { orgId: session.org.id, text: 'Saved on ' + session.org.memo_name + '.', error: '' };
        return refreshOrgMe(session).then(function () {
          statusEl.textContent = avatarEditNotice.text;
          if (host.toast) host.toast('Updated remote avatar on ' + session.org.memo_name + '.', 'ok');
        });
      });
    }

    palette.forEach(function (p) {
      var btn = el('button', {
        type: 'button',
        class: 'fed-swatch',
        bgColor: p.bg,
        'aria-label': 'Color ' + p.name,
        'aria-pressed': String(curColor === p.name || curColor === p.bg),
        onclick: function () {
          curColor = p.name;
          applyPreset(curIcon, curColor);
        },
      });
      swatchesRow.append(btn);
    });

    Object.keys(iconsMap).forEach(function (ik) {
      var btn = el('button', {
        type: 'button',
        class: 'fed-icon-btn',
        text: iconsMap[ik] || ik,
        'aria-label': 'Icon ' + ik,
        'aria-pressed': String(curIcon === ik),
        onclick: function () {
          curIcon = ik;
          applyPreset(curIcon, curColor);
        },
      });
      iconsRow.append(btn);
    });

    var fileIn = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true });
    fileIn.addEventListener('change', function () {
      var f = fileIn.files && fileIn.files[0];
      if (!f) return;
      errEl.hidden = true;
      statusEl.textContent = 'Uploading...';
      f.arrayBuffer().then(function (buf) {
        return workerCall(session, {
          type: 'request',
          method: 'POST',
          path: '/api/v1/me/avatar',
          rawBody: buf,
          contentType: f.type || 'image/png',
        }, [buf]);
      }).then(function (res) {
        fileIn.value = '';
        if (!res || !res.ok) {
          var upErr = (res && res.data && res.data.message) || 'Picture upload failed.';
          avatarEditNotice = { orgId: session.org.id, text: '', error: upErr };
          errEl.textContent = upErr;
          errEl.hidden = false;
          statusEl.textContent = '';
          return;
        }
        avatarEditNotice = { orgId: session.org.id, text: 'Picture saved.', error: '' };
        return refreshOrgMe(session).then(function () {
          statusEl.textContent = 'Picture saved.';
          if (host.toast) host.toast('Uploaded remote avatar picture.', 'ok');
        });
      });
    });

    var uploadBtn = el('button', { type: 'button', class: 'quiet', text: 'Upload image', onclick: function () { fileIn.click(); } });
    var closeBtn = el('button', { type: 'button', class: 'quiet', text: 'Done', onclick: function () { avatarEditOrgId = null; scheduleRender(); } });

    wrap.append(
      swatchesRow,
      iconsRow,
      el('div', { class: 'fed-form-actions' }, uploadBtn, closeBtn, statusEl),
      fileIn,
      errEl
    );
    return wrap;
  }

  function buildOrgCard(session) {
    var org = session.org;
    var chip = orgStatusInfo(session);
    var card = el('article', { class: 'fed-org-card', 'data-org-id': String(org.id) });

    var badge = el('span', {
      class: 'fed-monogram',
      bgColor: orgColor(org.server_url),
      text: orgMonogram(org.memo_name, org.server_url),
      'aria-hidden': 'true',
    });

    var titleRow = el('div', { class: 'fed-org-title-row' });
    if (editMemoOrgId === org.id) {
      var initialMemo = editMemoDraft !== '' ? editMemoDraft : org.memo_name;
      var memoEditIn = el('input', { type: 'text', value: initialMemo, maxlength: '80', 'aria-label': 'Memo name' });
      memoEditIn.addEventListener('input', function () {
        editMemoDraft = memoEditIn.value;
      });
      var memoErr = el('p', { class: 'error', role: 'alert', hidden: true });
      var memoForm = el('form', { class: 'fed-org-inline-form' },
        memoEditIn,
        el('button', { type: 'submit', class: 'primary', text: 'Save' }),
        el('button', {
          type: 'button',
          class: 'quiet',
          text: 'Cancel',
          onclick: function () { editMemoOrgId = null; editMemoDraft = ''; scheduleRender(); },
        }),
        memoErr
      );
      memoForm.addEventListener('submit', function (ev) {
        ev.preventDefault();
        patchOrgMemo(session, memoEditIn.value).catch(function (err) {
          memoErr.textContent = (err && err.message) || 'Save failed.';
          memoErr.hidden = false;
        });
      });
      titleRow.append(el('span', { class: 'fed-org-memo', text: org.memo_name }));
      var topWrap = el('div', { class: 'fed-org-card-top' },
        badge,
        el('div', { class: 'fed-org-card-main' },
          titleRow,
          el('div', { class: 'fed-org-host', text: hostDisplay(org.server_url) + ' · as ' + org.username })
        )
      );
      card.append(topWrap, memoForm);
      return card;
    }

    var pencilBtn = el('button', {
      type: 'button',
      class: 'quiet fed-edit-memo-btn',
      text: 'Edit memo',
      'aria-label': 'Edit memo name for ' + org.memo_name,
      onclick: function () { editMemoOrgId = org.id; editMemoDraft = org.memo_name; scheduleRender(); },
    });
    var statusChip = el('span', { class: 'fed-status-chip ' + chip.cls, text: chip.text });
    titleRow.append(el('span', { class: 'fed-org-memo', text: org.memo_name }), pencilBtn, statusChip);

    var remoteAv = session.status === 'signed_in' && session.me
      ? buildRemoteAvatar(session, { id: session.me.id, display_name: session.me.name || org.username, handle: org.username, avatar: session.me.avatar }, true)
      : null;

    var mainCol = el('div', { class: 'fed-org-card-main' },
      titleRow,
      el('div', { class: 'fed-org-meta-row' },
        remoteAv,
        el('span', { class: 'fed-org-host', text: hostDisplay(org.server_url) + ' · as ' + org.username }),
        session.me && session.me.org_name && session.me.org_name !== org.memo_name
          ? el('span', { class: 'muted', text: '(' + session.me.org_name + ')' })
          : null
      ),
      session.errorMsg ? el('p', { class: 'error', role: 'alert', text: session.errorMsg }) : null
    );

    var actions = el('div', { class: 'fed-org-card-actions' });
    if (session.status === 'signed_in') {
      actions.append(
        el('button', {
          type: 'button',
          class: 'primary fed-open-chats-btn',
          text: 'Open chats',
          onclick: function () {
            host.setTab('chats', true);
            if (session.convs && session.convs.length) {
              openRemoteConv(org.id, session.convs[0].id);
            }
          },
        }),
        el('button', {
          type: 'button',
          class: 'quiet fed-change-avatar-btn',
          text: avatarEditOrgId === org.id ? 'Close avatar' : 'Change avatar',
          onclick: function () {
            avatarEditOrgId = avatarEditOrgId === org.id ? null : org.id;
            avatarEditNotice = { orgId: null, text: '', error: '' };
            scheduleRender();
          },
        }),
        el('button', {
          type: 'button',
          class: 'quiet fed-signout-org-btn',
          text: 'Sign out',
          onclick: function () { signOutSavedOrg(session); },
        })
      );
    } else {
      actions.append(
        el('button', {
          type: 'button',
          class: 'primary fed-signin-org-btn',
          text: 'Sign in',
          onclick: function () {
            expandedFormOrgId = expandedFormOrgId === org.id ? null : org.id;
            scheduleRender();
          },
        })
      );
      if (session.cleanupPending) {
        actions.append(
          el('button', {
            type: 'button',
            class: 'quiet fed-retry-cleanup-btn',
            text: session.cleanupBusy ? 'Retrying...' : 'Retry cleanup',
            disabled: !!session.cleanupBusy,
            onclick: function () { retryClearHomeQuickSignIn(session); },
          })
        );
      }
    }

    if (removeConfirmOrgId === org.id) {
      actions.append(
        el('button', { type: 'button', class: 'danger fed-remove-confirm-btn', text: 'Confirm remove', onclick: function () { removeSavedOrg(session); } }),
        el('button', { type: 'button', class: 'quiet', text: 'Cancel', onclick: function () { removeConfirmOrgId = null; scheduleRender(); } })
      );
    } else {
      actions.append(
        el('button', { type: 'button', class: 'quiet fed-remove-org-btn', text: 'Remove', onclick: function () { removeConfirmOrgId = org.id; scheduleRender(); } })
      );
    }

    card.append(el('div', { class: 'fed-org-card-top' }, badge, mainCol), actions);

    if (session.status === 'signed_in' && avatarEditOrgId === org.id) {
      card.append(buildRemoteAvatarEditor(session));
    }

    if (session.status !== 'signed_in' && expandedFormOrgId === org.id) {
      var passIn = el('input', { type: 'password', placeholder: 'Password for ' + org.username, autocomplete: 'current-password', required: true });
      var remChk = el('input', { type: 'checkbox', checked: true });
      var saveChk = el('input', { type: 'checkbox', checked: org.cred_kind === 'shell_token' });
      var signErr = el('p', { class: 'error', role: 'alert', hidden: true });
      var signBtn = el('button', { type: 'submit', class: 'primary solid', text: 'Sign in' });
      var signForm = el('form', { class: 'fed-org-inline-form' },
        passIn,
        el('label', null, remChk, el('span', { text: 'Remember 90d' })),
        el('label', null, saveChk, el('span', { text: 'Save quick sign-in' })),
        signBtn,
        signErr
      );
      signForm.addEventListener('submit', function (ev) {
        ev.preventDefault();
        signBtn.disabled = true;
        signInSavedOrg(session, passIn.value, remChk.checked, saveChk.checked, function (errMsg) {
          signBtn.disabled = false;
          passIn.value = '';
          if (errMsg) {
            signErr.textContent = errMsg;
            signErr.hidden = false;
          }
        });
      });
      card.append(signForm);
    }

    return card;
  }

  function renderJoinedOrgs(container) {
    var box = container || root.document.getElementById('guest-joined-orgs');
    if (!box) return;
    var stack = box.querySelector('.fed-stack');
    var joinSec = stack && stack.querySelector('.fed-join-sec');
    if (!stack || !joinSec) {
      stack = el('div', { class: 'fed-stack' },
        el('section', { class: 'admin-section fed-orgs-sec' },
          el('h2', { class: 'pane-title', text: 'Joined orgs' }),
          el('p', { class: 'lede muted', text: 'Saved remote org memberships. Passwords are never saved; quick sign-in stores only a revocable encrypted guest session token.' }),
          el('div', { class: 'fed-org-list' })
        ),
        buildJoinFormSection()
      );
      clearNode(box);
      box.append(stack);
    }
    var cards = stack.querySelector('.fed-orgs-sec .fed-org-list');
    if (!savedOrgsOrder.length) {
      clearNode(cards);
      cards.append(el('p', { class: 'muted', text: 'No joined orgs yet. Use the form below to connect as a guest on another Lyra server.' }));
      return;
    }
    var existingByOrg = new Map();
    Array.from(cards.children).forEach(function (child) {
      var oid = child.getAttribute('data-org-id');
      if (oid) existingByOrg.set(oid, child);
    });
    var orderedCards = [];
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (!s) return;
      var curNode = existingByOrg.get(String(id));
      var keepMemoNode = curNode && editMemoOrgId === id && !!curNode.querySelector('input[aria-label="Memo name"]');
      var keepSignInNode = curNode && expandedFormOrgId === id && s.status !== 'signed_in' && !!curNode.querySelector('input[type="password"]');
      orderedCards.push((keepMemoNode || keepSignInNode) ? curNode : buildOrgCard(s));
    });
    var ae = root.document.activeElement;
    var anchorIdx = -1;
    var anchorNode = null;
    for (var ai = 0; ai < orderedCards.length; ai += 1) {
      if (orderedCards[ai].parentNode === cards && ae && orderedCards[ai].contains(ae)) {
        anchorIdx = ai;
        anchorNode = orderedCards[ai];
        break;
      }
    }
    if (anchorNode) {
      while (anchorNode.previousSibling) cards.removeChild(anchorNode.previousSibling);
      while (anchorNode.nextSibling) cards.removeChild(anchorNode.nextSibling);
      for (var bi = 0; bi < anchorIdx; bi += 1) {
        cards.insertBefore(orderedCards[bi], anchorNode);
      }
      for (var fi = anchorIdx + 1; fi < orderedCards.length; fi += 1) {
        cards.appendChild(orderedCards[fi]);
      }
    } else {
      clearNode(cards);
      orderedCards.forEach(function (node) { cards.appendChild(node); });
    }
  }

  // --- Render: Chats Sidebar Extension (#ext-orgs-sidebar) & #tab-ext-unread ---
  function totalRemoteUnread() {
    var total = 0;
    sessions.forEach(function (s) {
      if (s.status !== 'signed_in' || !Array.isArray(s.convs)) return;
      for (var i = 0; i < s.convs.length; i += 1) {
        total += Number(s.convs[i].unread_count) || 0;
      }
    });
    return total;
  }

  function convTitleForSession(conv) {
    if (conv.title) return conv.title;
    if (conv.kind === 'agent_guest' && Array.isArray(conv.members)) {
      var agent = conv.members.find(function (m) { return m.kind !== 'guest'; });
      if (agent) return (agent.display_name || agent.handle || 'Agent') + ' (DM · read only)';
    }
    return 'Conversation #' + conv.id;
  }

  function renderChatsSidebar() {
    var box = root.document.getElementById('ext-orgs-sidebar');
    var tabDot = root.document.getElementById('tab-ext-unread');
    if (tabDot) {
      tabDot.hidden = totalRemoteUnread() <= 0;
    }
    if (!box) return;
    if (!savedOrgsOrder.length) {
      box.hidden = true;
      clearNode(box);
      return;
    }
    box.hidden = false;
    var frag = root.document.createDocumentFragment();
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (!s) return;
      var org = s.org;
      var unread = 0;
      if (s.status === 'signed_in' && Array.isArray(s.convs)) {
        s.convs.forEach(function (c) { unread += Number(c.unread_count) || 0; });
      }
      var chip = orgStatusInfo(s);
      var group = el('section', { class: 'ext-org-group', 'data-org-id': String(org.id) });
      var toggle = el('button', {
        type: 'button',
        class: 'ext-org-group-toggle',
        'aria-expanded': String(!org.collapsed),
        onclick: function () { toggleOrgSidebarCollapsed(s); },
      },
        el('span', { class: 'fed-monogram is-sm', bgColor: orgColor(org.server_url), text: orgMonogram(org.memo_name, org.server_url), 'aria-hidden': 'true' }),
        el('span', { class: 'ext-org-group-name', text: org.memo_name }),
        s.status !== 'signed_in' ? el('span', { class: 'fed-status-chip ' + chip.cls, text: chip.text }) : null,
        unread > 0 ? el('span', { class: 'count-badge', text: String(unread) }) : null
      );
      group.append(el('div', { class: 'ext-org-group-head' }, toggle));

      if (!org.collapsed) {
        if (s.status !== 'signed_in') {
          var row = el('div', { class: 'ext-org-signed-out' },
            el('span', { text: chip.text === 'Signed out' ? 'Signed out' : chip.text }),
            el('button', {
              type: 'button',
              class: 'quiet',
              text: 'Sign in',
              onclick: function () {
                expandedFormOrgId = org.id;
                host.setTab('guests', false);
                host.setGuestsTab('orgs', { focus: false, openPanel: true });
              },
            })
          );
          group.append(row);
        } else {
          var list = el('div', { class: 'ext-org-chats' });
          if (!s.convs.length) {
            list.append(el('p', { class: 'muted fed-hint', text: 'No shared chats yet.' }));
          } else {
            s.convs.forEach(function (conv) {
              var isAct = !!(activeThread && activeThread.orgId === org.id && activeThread.convId === conv.id);
              var cUnread = Number(conv.unread_count) || 0;
              var sub = conv.kind === 'agent_guest'
                ? 'DM · read only'
                : (conv.last && conv.last.excerpt ? conv.last.excerpt : hostDisplay(org.server_url));
              var rowBtn = el('button', {
                type: 'button',
                class: 'ext-conv-row' + (isAct ? ' active' : ''),
                'data-ext-org': String(org.id),
                'data-ext-conv': String(conv.id),
                onclick: function () { openRemoteConv(org.id, conv.id); },
              },
                el('span', { class: 'ext-conv-row-main' },
                  el('span', { class: 'ext-conv-title', text: convTitleForSession(conv) }),
                  el('span', { class: 'ext-conv-sub', text: sub })
                ),
                cUnread > 0 ? el('span', { class: 'count-badge', text: String(cUnread) }) : null
              );
              list.append(rowBtn);
            });
          }
          group.append(list);
        }
      }
      frag.append(group);
    });
    clearNode(box);
    box.append(frag);
  }

  // --- Render: Projects Scope Switcher (#projects-scope-bar & #ext-projects) ---
  function syncProjectsScope() {
    var bar = root.document.getElementById('projects-scope-bar');
    var localEl = root.document.getElementById('projects');
    var extEl = root.document.getElementById('ext-projects');
    if (!bar || !localEl || !extEl) return;

    var orgsWithProjects = [];
    var joinedHasUnread = false;
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (s && s.status === 'signed_in' && Array.isArray(s.projects) && s.projects.length > 0) {
        orgsWithProjects.push(s);
        if (s.convs.some(function (c) { return (Number(c.unread_count) || 0) > 0; })) {
          joinedHasUnread = true;
        }
      }
    });

    if (!orgsWithProjects.length) {
      projectScope = 'mine';
      bar.hidden = true;
      extEl.hidden = true;
      localEl.hidden = false;
      clearNode(bar);
      clearNode(extEl);
      return;
    }

    bar.hidden = false;
    var seg = el('div', { class: 'seg projects-scope-seg', role: 'tablist', 'aria-label': 'Project source' },
      el('button', {
        type: 'button',
        role: 'tab',
        class: 'seg-btn',
        'data-projects-scope': 'mine',
        'aria-selected': String(projectScope === 'mine'),
        onclick: function () { projectScope = 'mine'; syncProjectsScope(); },
      }, el('span', { text: 'My org' })),
      el('button', {
        type: 'button',
        role: 'tab',
        class: 'seg-btn',
        'data-projects-scope': 'joined',
        'aria-selected': String(projectScope === 'joined'),
        onclick: function () { projectScope = 'joined'; syncProjectsScope(); },
      },
        el('span', { text: 'Joined orgs' }),
        joinedHasUnread ? el('span', { class: 'tab-ext-dot', 'aria-hidden': 'true' }) : null
      )
    );
    clearNode(bar);
    bar.append(seg);

    if (projectScope !== 'joined') {
      localEl.hidden = false;
      extEl.hidden = true;
      return;
    }

    localEl.hidden = true;
    extEl.hidden = false;
    var frag = root.document.createDocumentFragment();
    orgsWithProjects.forEach(function (s) {
      var collapsed = collapsedProjOrgs.has(s.org.id);
      var sec = el('section', { class: 'ext-proj-org', 'data-ext-proj-org': String(s.org.id) });
      var head = el('button', {
        type: 'button',
        class: 'ext-proj-org-head',
        'aria-expanded': String(!collapsed),
        onclick: function () {
          if (collapsed) collapsedProjOrgs.delete(s.org.id);
          else collapsedProjOrgs.add(s.org.id);
          syncProjectsScope();
        },
      },
        el('span', { class: 'fed-monogram is-sm', bgColor: orgColor(s.org.server_url), text: orgMonogram(s.org.memo_name, s.org.server_url), 'aria-hidden': 'true' }),
        el('span', { text: s.org.memo_name }),
        el('span', { class: 'muted', text: '· ' + hostDisplay(s.org.server_url) })
      );
      sec.append(head);
      if (!collapsed) {
        var body = el('div', { class: 'ext-proj-org-body' });
        s.projects.forEach(function (proj) {
          var counts = proj.task_counts || { total: (proj.tasks || []).length, done: 0 };
          var projHead = el('div', { class: 'ext-proj-card-head' },
            el('div', null,
              el('strong', { text: proj.name || ('Project #' + proj.id) }),
              proj.status ? el('span', { class: 'pill', text: ' ' + proj.status }) : null,
              el('span', { class: 'muted', text: ' · ' + (counts.done || 0) + '/' + (counts.total || 0) + ' tasks' })
            ),
            proj.conversation_id != null
              ? el('button', {
                  type: 'button',
                  class: 'primary',
                  text: 'Open chat',
                  onclick: function () {
                    host.setTab('chats', true);
                    openRemoteConv(s.org.id, proj.conversation_id);
                  },
                })
              : null
          );
          var card = el('div', { class: 'ext-proj-card' }, projHead);
          if (Array.isArray(proj.tasks) && proj.tasks.length) {
            var taskList = el('div', { class: 'ext-proj-tasks' });
            proj.tasks.forEach(function (t) {
              taskList.append(el('div', { class: 'ext-proj-task-row' },
                el('span', null,
                  el('strong', { text: '#' + t.id + ' ' }),
                  el('span', { text: t.title || ('Task #' + t.id) }),
                  t.status ? el('span', { class: 'muted', text: ' (' + t.status + ')' }) : null
                ),
                t.conversation_id != null
                  ? el('button', {
                      type: 'button',
                      class: 'quiet',
                      text: 'Open task chat',
                      onclick: function () {
                        host.setTab('chats', true);
                        openRemoteConv(s.org.id, t.conversation_id);
                      },
                    })
                  : null
              ));
            });
            card.append(taskList);
          }
          body.append(card);
        });
        sec.append(body);
      }
      frag.append(sec);
    });
    clearNode(extEl);
    extEl.append(frag);
  }

  function makeJumpRemoteHandler(session, targetId) {
    return function () { jumpRemoteMessage(session, targetId); };
  }

  // --- Restricted DOM-Only Markdown Renderer for Remote Messages ---
  function appendInlineRestricted(parent, text, session) {
    var src = String(text || '');
    var i = 0;
    while (i < src.length) {
      if (src[i] === '`') {
        var endTick = src.indexOf('`', i + 1);
        if (endTick > i + 1) {
          parent.append(el('code', { class: 'md-code', text: src.slice(i + 1, endTick) }));
          i = endTick + 1;
          continue;
        }
      }
      if (src.slice(i, i + 2) === '**') {
        var endBold = src.indexOf('**', i + 2);
        if (endBold > i + 2) {
          parent.append(el('strong', { text: src.slice(i + 2, endBold) }));
          i = endBold + 2;
          continue;
        }
      }
      var rest = src.slice(i);
      // Do not turn external markdown links or file:// links into clickable anchors.
      var mdLinkM = rest.match(/^\[([^\]\r\n]{1,120})\]\(([^)\r\n]+)\)/);
      if (mdLinkM) {
        parent.append(el('span', { class: 'muted', text: mdLinkM[1] + ' (link omitted)' }));
        i += mdLinkM[0].length;
        continue;
      }
      // Strip raw file:// URIs or other URLs to plain text
      var bareUrlM = rest.match(/^(?:file|https?):\/\/[^\s<>()]+/i);
      if (bareUrlM) {
        parent.append(el('span', { class: 'muted', text: '[link removed]' }));
        i += bareUrlM[0].length;
        continue;
      }
      // #123 message reference (avoid Task/Project/Conv #N)
      if (rest[0] === '#' && (i === 0 || !/[A-Za-z0-9_&#/]/.test(src[i - 1]))) {
        var refM = rest.match(/^#([1-9][0-9]{0,5})(?![0-9A-Za-z_])/);
        if (refM) {
          var prevWord = src.slice(Math.max(0, i - 16), i).toLowerCase();
          if (!/(?:task|tasks|project|projects|conv|conversation|chat)s?\s+$/.test(prevWord)) {
            var targetId = Number(refM[1]);
            parent.append(el('button', {
              type: 'button',
              class: 'md-msg-ref',
              text: '#' + targetId,
              onclick: makeJumpRemoteHandler(session, targetId),
            }));
            i += refM[0].length;
            continue;
          }
        }
      }
      var nextSpecial = src.slice(i + 1).search(/[`*#\[]|(?:file|https?):\/\//i);
      var chunkEnd = nextSpecial < 0 ? src.length : i + 1 + nextSpecial;
      parent.append(root.document.createTextNode(src.slice(i, chunkEnd)));
      i = chunkEnd;
    }
  }

  function renderReadOnlyQuestionCard(rawJson) {
    var parsed = null;
    var parsedTitle = '';
    try {
      parsed = JSON.parse(rawJson);
      if (parsed && !Array.isArray(parsed) && parsed.title) parsedTitle = String(parsed.title);
    } catch (_e) {
      parsed = null;
    }
    var box = el('div', { class: 'ext-qcard' }, el('strong', { text: 'Question card (read-only)' + (parsedTitle ? ': ' + parsedTitle : '') }));
    if (!parsed) {
      box.append(el('span', { class: 'muted', text: 'Unable to parse question card.' }));
      return box;
    }
    var qs = Array.isArray(parsed) ? parsed : (Array.isArray(parsed.questions) ? parsed.questions : []);
    qs.slice(0, 12).forEach(function (q, idx) {
      var item = el('div', { class: 'ext-qcard-item' });
      var qLabel = (q && (q.label || q.prompt || q.question || q.text)) || '';
      item.append(el('span', { text: String(idx + 1) + '. ' + String(qLabel) }));
      if (q && Array.isArray(q.options) && q.options.length) {
        item.append(el('span', { class: 'muted', text: 'Options: ' + q.options.map(function (o) { return typeof o === 'string' ? o : (o && o.label) || ''; }).filter(Boolean).join(' · ') }));
      }
      box.append(item);
    });
    return box;
  }

  function renderRestrictedMarkdown(bodyText, session) {
    var frag = root.document.createDocumentFragment();
    var lines = String(bodyText || '').replace(/\r\n?/g, '\n').split('\n');
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      var fenceM = line.match(/^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)/);
      if (fenceM) {
        var mark = fenceM[1][0];
        var len = fenceM[1].length;
        var lang = (fenceM[2] || '').toLowerCase();
        var codeLines = [];
        i += 1;
        while (i < lines.length) {
          if (new RegExp('^ {0,3}' + mark + '{' + len + ',}\\s*$').test(lines[i])) { i += 1; break; }
          codeLines.push(lines[i]);
          i += 1;
        }
        var codeStr = codeLines.join('\n');
        if (lang === 'lyra-questions') {
          frag.append(renderReadOnlyQuestionCard(codeStr));
        } else {
          frag.append(el('div', { class: 'md-code-wrap' },
            lang ? el('div', { class: 'md-code-head' }, el('span', { class: 'md-code-lang', text: lang })) : null,
            el('pre', { class: 'md-pre' }, el('code', { text: codeStr }))
          ));
        }
        continue;
      }
      var hM = line.match(/^ {0,3}(#{1,4})\s+(.*)$/);
      if (hM) {
        var lvl = hM[1].length;
        var hEl = el('h' + String(Math.min(6, lvl + 2)), { class: 'md-h md-h' + lvl });
        appendInlineRestricted(hEl, hM[2], session);
        frag.append(hEl);
        i += 1;
        continue;
      }
      if (/^ {0,3}>\s?/.test(line)) {
        var bq = el('blockquote', { class: 'md-quote' });
        var first = true;
        while (i < lines.length && /^ {0,3}>\s?/.test(lines[i])) {
          if (!first) bq.append(el('br'));
          appendInlineRestricted(bq, lines[i].replace(/^ {0,3}>\s?/, ''), session);
          first = false;
          i += 1;
        }
        frag.append(bq);
        continue;
      }
      if (/^\s*[-*+]\s+/.test(line)) {
        var ul = el('ul', { class: 'md-list' });
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          var li = el('li');
          appendInlineRestricted(li, lines[i].replace(/^\s*[-*+]\s+/, ''), session);
          ul.append(li);
          i += 1;
        }
        frag.append(ul);
        continue;
      }
      var p = el('p', { class: 'md-p' });
      var firstP = true;
      while (i < lines.length && lines[i].trim() && !/^ {0,3}(`{3,}|~{3,}|#{1,4}\s|>\s?)|^\s*[-*+]\s+/.test(lines[i])) {
        if (!firstP) p.append(el('br'));
        appendInlineRestricted(p, lines[i], session);
        firstP = false;
        i += 1;
      }
      frag.append(p);
    }
    return frag;
  }

  // --- Remote Thread Operations ---
  function jumpRemoteMessage(session, mid) {
    if (!session || session.status !== 'signed_in') return;
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/messages/' + mid + '/location' }).then(function (res) {
      if (!res || !res.ok || !res.data || !res.data.conversation_id) {
        if (host && host.toast) host.toast('Message #' + mid + ' not accessible on ' + session.org.memo_name + '.');
        return;
      }
      openRemoteConv(session.org.id, res.data.conversation_id, { jumpMid: mid });
    });
  }

  function openLightbox(title, imgUrl) {
    if (!lightboxDlg) {
      lightboxDlg = el('dialog', { class: 'ext-lightbox' });
      root.document.body.append(lightboxDlg);
    }
    clearNode(lightboxDlg);
    lightboxDlg.append(
      el('div', { class: 'ext-lightbox-head' },
        el('strong', { text: title || 'Attachment' }),
        el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { lightboxDlg.close(); } })
      ),
      el('img', { class: 'ext-lightbox-img', src: imgUrl, alt: title || 'Attachment' })
    );
    if (!lightboxDlg.open) lightboxDlg.showModal();
  }

  function buildMessageRow(session, conv, m) {
    var sender = m.sender || {};
    var isMine = !!(session.me && sender.id === session.me.id);
    var node = el('article', {
      class: 'ext-msg' + (isMine ? ' is-mine' : ''),
      'data-ext-msg-id': String(m.id),
    });

    var senderWrap = el('span', { class: 'ext-msg-sender' },
      buildRemoteAvatar(session, sender, true),
      el('span', { text: sender.display_name || sender.handle || 'User' })
    );
    var head = el('div', { class: 'ext-msg-head' },
      senderWrap,
      el('span', { class: 'muted', text: '#' + m.id + (m.created_at ? ' · ' + formatRelativeTime(m.created_at) : '') })
    );
    node.append(head);

    if (m.reply_to && m.reply_to.id) {
      node.append(el('div', { class: 'ext-reply-quote' },
        el('strong', { text: m.reply_to.sender_name || ('#' + m.reply_to.id) }),
        el('span', { text: m.reply_to.excerpt ? ': ' + m.reply_to.excerpt : '' })
      ));
    }

    var bodyEl = el('div', { class: 'ext-msg-body' });
    bodyEl.append(renderRestrictedMarkdown(m.body || '', session));
    node.append(bodyEl);

    if (Array.isArray(m.attachments) && m.attachments.length) {
      var attWrap = el('div', { class: 'ext-msg-atts' });
      m.attachments.forEach(function (att) {
        if (att.mime_type && ALLOWED_RASTER_MIMES.has(String(att.mime_type).toLowerCase())) {
          var thumbBtn = el('button', {
            type: 'button',
            class: 'ext-att-thumb',
            'aria-label': 'View image ' + (att.filename || ('attachment ' + att.id)),
            onclick: function () {
              fetchWorkerMediaUrl(session, '/api/v1/attachments/' + att.id + '?view=1', 10 * 1024 * 1024).then(function (fullUrl) {
                if (fullUrl) openLightbox(att.filename || 'Image', fullUrl);
                else if (host && host.toast) host.toast('Could not load image.', 'bad');
              });
            },
          });
          var img = el('img', { alt: att.filename || 'Attachment' });
          thumbBtn.append(img);
          fetchWorkerMediaUrl(session, '/api/v1/attachments/' + att.id + '?thumb=1', 4 * 1024 * 1024).then(function (blobUrl) {
            if (blobUrl && img.isConnected) img.src = blobUrl;
          });
          attWrap.append(thumbBtn);
        } else {
          attWrap.append(el('span', { class: 'ext-att-file', text: att.filename || ('File #' + att.id) }));
        }
      });
      node.append(attWrap);
    }

    if (!conv.read_only) {
      var foot = el('div', { class: 'ext-msg-foot' },
        el('span'),
        el('button', {
          type: 'button',
          class: 'quiet',
          text: 'Reply',
          onclick: function () {
            var key = convKey(session.org.id, conv.id);
            setConvReply(key, {
              id: m.id,
              senderName: sender.display_name || sender.handle || ('#' + m.id),
              excerpt: String(m.body || '').slice(0, 80),
            });
            renderOpenThread();
            var ta = root.document.querySelector('#ext-thread-view textarea');
            if (ta) ta.focus();
          },
        })
      );
      node.append(foot);
    }
    return node;
  }

  function patchMessageListDom(listEl, session, conv, messages) {
    var existingById = new Map();
    Array.from(listEl.children).forEach(function (child) {
      var idAttr = child.getAttribute('data-ext-msg-id');
      if (idAttr) existingById.set(idAttr, child);
    });
    var ordered = [];
    for (var i = 0; i < messages.length; i += 1) {
      var m = messages[i];
      var key = String(m.id);
      var node = existingById.get(key);
      if (!node || node.dataset.msgSig !== JSON.stringify([m.body, m.reply_to && m.reply_to.id, (m.attachments || []).length])) {
        node = buildMessageRow(session, conv, m);
        node.dataset.msgSig = JSON.stringify([m.body, m.reply_to && m.reply_to.id, (m.attachments || []).length]);
      }
      ordered.push(node);
    }
    // Reconcile DOM children incrementally without recreating existing nodes.
    var cur = listEl.firstChild;
    for (var j = 0; j < ordered.length; j += 1) {
      if (cur === ordered[j]) {
        cur = cur.nextSibling;
      } else {
        listEl.insertBefore(ordered[j], cur);
      }
    }
    while (cur) {
      var next = cur.nextSibling;
      listEl.removeChild(cur);
      cur = next;
    }
  }

  function isRemoteThreadVisiblyReadable(scroller) {
    if (!activeThread || !scroller || !scroller.isConnected) return false;
    var mainEl = root.document.getElementById('main');
    if (mainEl && mainEl.hidden) return false;
    if (root.document.visibilityState !== 'visible' || root.document.hidden) return false;
    if (typeof root.document.hasFocus === 'function' && !root.document.hasFocus()) return false;
    if (root.document.querySelector('dialog[open], #lightbox:not([hidden])')) return false;
    var pane = root.document.getElementById('pane-chats');
    if (!pane || !pane.classList.contains('active')) return false;
    var grid = pane.querySelector('.chats');
    if (grid && !root.matchMedia('(min-width: 1200px)').matches && grid.dataset.view !== 'thread') return false;
    var box = root.document.getElementById('ext-thread-view');
    if (!box || box.hidden) return false;
    if (scroller.clientWidth <= 0 || scroller.clientHeight <= 0 || !scroller.getClientRects().length) return false;
    return (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight) < 60;
  }

  function maybeMarkActiveRemoteRead() {
    if (!activeThread) return;
    var session = sessions.get(activeThread.orgId);
    var conv = session ? findOrgConv(session, activeThread.convId) : null;
    var st = convMsgs.get(convKey(activeThread.orgId, activeThread.convId));
    var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
    if (!session || session.status !== 'signed_in' || !conv || !st || !st.messages.length || !scroller) return;
    var mainEl = root.document.getElementById('main');
    var pane = root.document.getElementById('pane-chats');
    var grid = pane ? pane.querySelector('.chats') : null;
    if (st.atTail && mainEl && !mainEl.hidden && pane && pane.classList.contains('active')
        && (!grid || root.matchMedia('(min-width: 1200px)').matches || grid.dataset.view === 'thread')
        && scroller.clientHeight > 0 && scroller.getClientRects().length) {
      scroller.scrollTop = scroller.scrollHeight;
    }
    if (!isRemoteThreadVisiblyReadable(scroller)) return;
    st.atTail = true;
    var lastId = st.messages[st.messages.length - 1].id;
    var needRead = (Number(conv.unread_count) || 0) > 0 || st.newCount > 0 || (st.lastMarkedReadId || 0) < lastId;
    if (st.newCount > 0) {
      st.newCount = 0;
      var pill = root.document.querySelector('#ext-thread-view .ext-new-pill');
      if (pill) pill.hidden = true;
    }
    if (needRead) {
      st.lastMarkedReadId = lastId;
      markRemoteConvRead(session, conv.id, lastId);
    }
  }

  function loadOlderRemoteMessages(session, convId) {
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    if (!st || st.loading || !st.messages.length) return;
    st.loading = true;
    var firstId = st.messages[0].id;
    workerCall(session, {
      type: 'request',
      method: 'GET',
      path: '/api/v1/conversations/' + convId + '/messages?limit=50&before=' + firstId,
    }).then(function (res) {
      st.loading = false;
      if (!res || !res.ok || !res.data) return;
      var older = res.data.messages || [];
      var hasMoreBefore = typeof res.data.has_more_before === 'boolean' ? res.data.has_more_before : !!res.data.has_more;
      st.hasMore = hasMoreBefore;
      var seen = new Set(st.messages.map(function (m) { return m.id; }));
      var prepended = older.filter(function (m) { return !seen.has(m.id); });
      st.messages = prepended.concat(st.messages);
      st.atTail = false;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        var prevScrollH = scroller ? scroller.scrollHeight : 0;
        renderOpenThread();
        var afterScroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        if (afterScroller && prevScrollH > 0) {
          afterScroller.scrollTop += Math.max(0, afterScroller.scrollHeight - prevScrollH);
        }
      }
    }).catch(function () {
      st.loading = false;
    });
  }

  function loadPinsDrawer(session, convId) {
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/conversations/' + convId + '/pins' }).then(function (res) {
      if (!res || !res.ok || !res.data) return;
      st.pins = res.data.pins || [];
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    });
  }

  function loadTimelineDrawer(session, taskId, convId) {
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/tasks/' + taskId + '/timeline' }).then(function (res) {
      if (!res || !res.ok || !res.data) return;
      st.timeline = res.data;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    });
  }

  function markRemoteConvRead(session, convId, lastMsgId) {
    if (!session || session.status !== 'signed_in' || !lastMsgId) return;
    var conv = findOrgConv(session, convId);
    if (conv && Number(conv.unread_count) > 0) {
      conv.unread_count = 0;
      renderChatsSidebar();
    }
    workerCall(session, {
      type: 'request',
      method: 'POST',
      path: '/api/v1/conversations/' + convId + '/read',
      body: { last_read_message_id: lastMsgId },
    }).then(function () {
      broadcastInvalidate('read', session.org.id, convId);
    }).catch(function () {});
  }

  function refreshOpenThread(session, convId, markReadIfVisible, jumpMid) {
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    var path = '/api/v1/conversations/' + convId + '/messages?limit=50' + (jumpMid ? ('&around=' + jumpMid) : '');
    return workerCall(session, { type: 'request', method: 'GET', path: path }).then(function (res) {
      if (!res || !res.ok || !res.data) return;
      var incoming = res.data.messages || [];
      var prevMax = st.messages.length ? st.messages[st.messages.length - 1].id : 0;
      var oldestExisting = st.messages.length ? st.messages[0].id : Infinity;
      var newestExisting = st.messages.length ? st.messages[st.messages.length - 1].id : -Infinity;
      var oldestIncoming = incoming.length ? incoming[0].id : Infinity;
      var newestIncoming = incoming.length ? incoming[incoming.length - 1].id : -Infinity;
      var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
      var canMeasure = !!(scroller && scroller.clientHeight > 0 && scroller.getClientRects().length);
      var wasAtBottom = canMeasure
        ? (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 60)
        : !!st.atTail;
      var apiHasMoreBefore = typeof res.data.has_more_before === 'boolean' ? res.data.has_more_before : !!res.data.has_more;
      var apiHasMoreAfter = typeof res.data.has_more_after === 'boolean' ? res.data.has_more_after : false;
      var overlaps = st.messages.length > 0 && incoming.length > 0
        && Math.max(oldestExisting, oldestIncoming) <= Math.min(newestExisting, newestIncoming);
      if ((jumpMid || st.hasNewer) && !overlaps && incoming.length > 0) {
        st.messages = incoming;
        st.hasMore = apiHasMoreBefore;
        st.hasNewer = apiHasMoreAfter;
      } else {
        var byId = new Map();
        st.messages.forEach(function (m) { byId.set(m.id, m); });
        incoming.forEach(function (m) { byId.set(m.id, m); });
        st.messages = Array.from(byId.values()).sort(function (a, b) { return a.id - b.id; });
        if (!(oldestExisting < oldestIncoming)) {
          st.hasMore = apiHasMoreBefore;
        }
        if (jumpMid) {
          if (!(newestExisting > newestIncoming)) st.hasNewer = apiHasMoreAfter;
        } else {
          st.hasNewer = false;
        }
      }
      if (!wasAtBottom && st.messages.length) {
        var addedNew = st.messages.filter(function (m) { return m.id > prevMax; }).length;
        if (addedNew > 0) st.newCount += addedNew;
      } else {
        st.newCount = 0;
      }
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread({ stickBottom: wasAtBottom && !jumpMid, jumpMid: jumpMid });
        var postScroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        if (markReadIfVisible && !jumpMid && st.messages.length && isRemoteThreadVisiblyReadable(postScroller)) {
          var lastId = st.messages[st.messages.length - 1].id;
          st.lastMarkedReadId = lastId;
          markRemoteConvRead(session, convId, lastId);
        }
      }
    });
  }

  function remoteHandlesForConv(conv, messages) {
    var map = new Map();
    if (conv && Array.isArray(conv.members)) {
      conv.members.forEach(function (m) {
        if (m && m.handle) map.set(m.handle, m);
      });
    }
    if (conv && Array.isArray(conv.guests)) {
      conv.guests.forEach(function (g) {
        if (g && g.handle) map.set(g.handle, g);
      });
    }
    (messages || []).forEach(function (m) {
      var s = m && m.sender;
      if (s && s.handle && !map.has(s.handle)) map.set(s.handle, s);
    });
    return Array.from(map.values());
  }

  function computeCrossOrgWarnings(text, session, remotePeople) {
    var warnings = [];
    if (/(?:^|\s)(?:#\d{1,6}\b|tasks?\s+#\d{1,6}\b)/i.test(text)) {
      warnings.push('Numbers like #123 or Task #N resolve on ' + session.org.memo_name + ', not your Home org.');
    }
    var localHandles = new Set((host && host.getLocalHandles ? host.getLocalHandles() : []).map(function (h) { return h.toLowerCase(); }));
    var remoteSet = new Set(remotePeople.map(function (p) { return String(p.handle || '').toLowerCase(); }));
    var mRe = /(?:^|[^A-Za-z0-9_.-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})/g;
    var hitLocal = [];
    var m;
    while ((m = mRe.exec(text)) !== null) {
      var hLower = m[1].toLowerCase();
      if (localHandles.has(hLower) && !remoteSet.has(hLower)) hitLocal.push('@' + m[1]);
    }
    if (hitLocal.length) {
      warnings.push('Home handle(s) ' + hitLocal.join(', ') + ' are not on ' + session.org.memo_name + ' and will not be notified.');
    }
    return warnings;
  }

  function findMountedComposer(targetKey) {
    var curBox = root.document.getElementById('ext-thread-view');
    if (!curBox || curBox.dataset.threadKey !== targetKey) return null;
    return {
      ta: curBox.querySelector('.ext-composer textarea'),
      sendBtn: curBox.querySelector('.ext-composer button[type="submit"]'),
      warnEl: curBox.querySelector('.ext-composer .ext-warn-banner'),
      mentionPop: curBox.querySelector('.ext-composer .ext-mention-pop'),
      sendErr: curBox.querySelector('.ext-composer .error'),
    };
  }

  function renderOpenThread(opts) {
    var box = root.document.getElementById('ext-thread-view');
    var convView = box ? box.closest('.conv-view') : null;
    if (!box || !convView || !activeThread) {
      if (box) { box.hidden = true; clearNode(box); }
      if (convView) convView.classList.remove('is-ext-thread');
      return;
    }
    var session = sessions.get(activeThread.orgId);
    var conv = session ? findOrgConv(session, activeThread.convId) : null;
    if (!session || session.status !== 'signed_in' || !conv) {
      closeRemoteThread();
      return;
    }
    var key = convKey(session.org.id, conv.id);
    var st = ensureConvState(key);
    var o = opts || {};

    convView.classList.add('is-ext-thread');
    box.hidden = false;

    function syncComposerWarnings(textVal, curConv, curMessages, warnNode) {
      var remotePeople = remoteHandlesForConv(curConv || conv, curMessages || []);
      var warns = computeCrossOrgWarnings(textVal, session, remotePeople);
      if (warns.length) {
        warnNode.textContent = warns.join(' ');
        warnNode.hidden = false;
      } else {
        warnNode.hidden = true;
        warnNode.textContent = '';
      }
      return remotePeople;
    }

    // Build skeleton once per active thread switch
    if (box.dataset.threadKey !== key) {
      clearNode(box);
      box.dataset.threadKey = key;

      var accent = el('div', { class: 'ext-thread-accent', bgColor: orgColor(session.org.server_url) });
      var backBtn = el('button', {
        type: 'button',
        class: 'quiet ext-back-btn',
        text: 'Back',
        onclick: function () {
          closeRemoteThread();
          if (host && host.exitRemoteThread) host.exitRemoteThread();
        },
      });
      var head = el('header', { class: 'ext-thread-head' },
        el('div', { class: 'ext-thread-head-left' },
          backBtn,
          el('span', { class: 'fed-monogram is-sm', bgColor: orgColor(session.org.server_url), text: orgMonogram(session.org.memo_name, session.org.server_url) }),
          el('div', { class: 'ext-thread-titles' },
            el('div', { class: 'ext-thread-title', text: convTitleForSession(conv) }),
            el('div', { class: 'ext-thread-context', text: session.org.memo_name + ' · as ' + session.org.username })
          )
        ),
        el('div', { class: 'ext-thread-head-actions' },
          el('button', {
            type: 'button',
            class: 'quiet ext-pins-btn',
            text: 'Pins',
            onclick: function () {
              var curSt = ensureConvState(key);
              curSt.drawer = curSt.drawer === 'pins' ? '' : 'pins';
              if (curSt.drawer === 'pins') loadPinsDrawer(session, conv.id);
              renderOpenThread();
            },
          }),
          conv.task_id != null ? el('button', {
            type: 'button',
            class: 'quiet ext-tl-btn',
            text: 'Timeline',
            onclick: function () {
              var curSt = ensureConvState(key);
              curSt.drawer = curSt.drawer === 'timeline' ? '' : 'timeline';
              if (curSt.drawer === 'timeline') loadTimelineDrawer(session, conv.task_id, conv.id);
              renderOpenThread();
            },
          }) : null
        )
      );

      var drawerEl = el('div', { class: 'ext-drawer', hidden: true });
      var olderBar = el('div', { class: 'ext-older-bar', hidden: true },
        el('button', {
          type: 'button',
          class: 'quiet',
          text: 'Load older messages',
          onclick: function () { loadOlderRemoteMessages(session, conv.id); },
        })
      );
      var msgList = el('div', { class: 'ext-msg-list' });
      var newPill = el('button', {
        type: 'button',
        class: 'ext-new-pill',
        hidden: true,
        onclick: function () {
          var curSt = ensureConvState(key);
          curSt.newCount = 0;
          scroller.scrollTop = scroller.scrollHeight;
          curSt.atTail = true;
          newPill.hidden = true;
          if (curSt.messages.length && isRemoteThreadVisiblyReadable(scroller)) {
            var lastId = curSt.messages[curSt.messages.length - 1].id;
            curSt.lastMarkedReadId = lastId;
            markRemoteConvRead(session, conv.id, lastId);
          }
        },
      });
      var scroller = el('div', { class: 'ext-thread-scroll' }, olderBar, msgList, newPill);
      scroller.addEventListener('scroll', function () {
        var curSt = ensureConvState(key);
        if (scroller.clientHeight > 0 && scroller.getClientRects().length) {
          curSt.atTail = (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight) < 60;
        }
        if (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 40 && curSt.newCount > 0) {
          curSt.newCount = 0;
          newPill.hidden = true;
          if (curSt.messages.length && isRemoteThreadVisiblyReadable(scroller)) {
            var lastId = curSt.messages[curSt.messages.length - 1].id;
            curSt.lastMarkedReadId = lastId;
            markRemoteConvRead(session, conv.id, lastId);
          }
        }
      });

      var compSection = null;
      if (conv.read_only) {
        compSection = el('p', { class: 'read-only muted', text: 'Read-only conversation on ' + session.org.memo_name + '.' });
      } else {
        var replyBar = el('div', { class: 'ext-reply-bar', hidden: true });
        var mentionPop = el('ul', { class: 'ext-mention-pop', role: 'listbox', hidden: true });
        var warnEl = el('div', { class: 'ext-warn-banner', hidden: true });
        var sendErr = el('p', {
          class: 'error',
          role: 'alert',
          hidden: !st.sendErrMsg,
          text: st.sendErrMsg || '',
        });
        var ta = el('textarea', {
          rows: '2',
          placeholder: 'Message ' + session.org.memo_name + ' as ' + session.org.username + '...',
          value: convDrafts.get(key) || '',
        });
        var canWake = session.me && session.me.can_message_agents;
        var hintEl = el('span', {
          class: 'ext-route-hint',
          text: canWake
            ? 'Remote chat: your messages can wake remote agents here.'
            : 'Remote chat: your messages are saved without waking remote agents.',
        });
        var sendBtn = el('button', { type: 'submit', class: 'primary solid', text: 'Send', disabled: !!st.inFlight });

        syncComposerWarnings(ta.value, findOrgConv(session, conv.id) || conv, st.messages, warnEl);

        function syncComposerUi() {
          setConvDraft(key, ta.value, true);
          var curConv = findOrgConv(session, conv.id) || conv;
          var curSt = ensureConvState(key);
          var remotePeople = syncComposerWarnings(ta.value, curConv, curSt.messages, warnEl);
          // Remote-only @mention autocomplete
          var caret = ta.selectionStart || 0;
          var before = ta.value.slice(0, caret);
          var mHit = before.match(/(?:^|[^A-Za-z0-9_.-])@([A-Za-z0-9_-]*)$/);
          if (mHit && remotePeople.length) {
            var q = mHit[1].toLowerCase();
            var matches = remotePeople.filter(function (p) {
              return String(p.handle || '').toLowerCase().indexOf(q) === 0
                || String(p.display_name || '').toLowerCase().indexOf(q) !== -1;
            }).slice(0, 8);
            if (matches.length) {
              clearNode(mentionPop);
              matches.forEach(function (p) {
                mentionPop.append(el('li', null, el('button', {
                  type: 'button',
                  class: 'ext-mention-btn',
                  text: '@' + p.handle + (p.display_name ? ' (' + p.display_name + ')' : ''),
                  onclick: function () {
                    var startIdx = caret - mHit[1].length;
                    ta.value = ta.value.slice(0, startIdx) + p.handle + ' ' + ta.value.slice(caret);
                    ta.focus();
                    mentionPop.hidden = true;
                    syncComposerUi();
                  },
                })));
              });
              mentionPop.hidden = false;
              return;
            }
          }
          mentionPop.hidden = true;
        }

        ta.addEventListener('input', syncComposerUi);
        ta.addEventListener('keydown', function (ev) {
          if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
            ev.preventDefault();
            if (ensureConvState(key).inFlight) return;
            compSection.requestSubmit();
          } else if (ev.key === 'Escape' && !mentionPop.hidden) {
            mentionPop.hidden = true;
          }
        });

        compSection = el('form', { class: 'ext-composer' },
          replyBar,
          mentionPop,
          warnEl,
          ta,
          el('div', { class: 'ext-composer-foot' }, hintEl, sendBtn),
          sendErr
        );
        compSection.addEventListener('submit', function (ev) {
          ev.preventDefault();
          var curSt = ensureConvState(key);
          if (curSt.inFlight) return;
          var bodyText = ta.value;
          if (!bodyText.trim()) return;
          if ((convDrafts.get(key) || '') !== bodyText) setConvDraft(key, bodyText, true);
          var sentDraftVer = convDraftVer.get(key) || 0;
          var sentReplyVer = convReplyVer.get(key) || 0;
          var rTo = convReplyTo.get(key);
          var reqBody = rTo ? { body: bodyText, reply_to: rTo.id } : { body: bodyText };
          var gen = session.workerGen;
          curSt.inFlight = true;
          curSt.inFlightDraftVer = sentDraftVer;
          curSt.inFlightReplyVer = sentReplyVer;
          curSt.inFlightText = bodyText;
          curSt.sendErrMsg = '';
          sendErr.hidden = true;
          sendBtn.disabled = true;
          workerCall(session, {
            type: 'request',
            method: 'POST',
            path: '/api/v1/conversations/' + conv.id + '/messages',
            body: reqBody,
          }).then(function (res) {
            if (session.workerGen !== gen || session.status !== 'signed_in') return;
            var doneSt = ensureConvState(key);
            doneSt.inFlight = false;
            doneSt.inFlightDraftVer = 0;
            doneSt.inFlightReplyVer = 0;
            doneSt.inFlightText = '';
            var mounted = findMountedComposer(key);
            if (!res || !res.ok) {
              var errText = (res && res.data && res.data.message) || 'Message failed to send.';
              doneSt.sendErrMsg = errText;
              if (mounted) {
                if (mounted.sendBtn) mounted.sendBtn.disabled = false;
                if (mounted.sendErr) {
                  mounted.sendErr.textContent = errText;
                  mounted.sendErr.hidden = false;
                }
              }
              return;
            }
            doneSt.sendErrMsg = '';
            if ((convDraftVer.get(key) || 0) === sentDraftVer && (convDrafts.get(key) || '') === bodyText) {
              setConvDraft(key, '', true);
              if (mounted) {
                if (mounted.ta) mounted.ta.value = '';
                if (mounted.warnEl) {
                  mounted.warnEl.hidden = true;
                  mounted.warnEl.textContent = '';
                }
                if (mounted.mentionPop) mounted.mentionPop.hidden = true;
              }
            }
            if ((convReplyVer.get(key) || 0) === sentReplyVer) {
              setConvReply(key, null);
            }
            if (mounted) {
              if (mounted.sendBtn) mounted.sendBtn.disabled = false;
              if (mounted.sendErr) mounted.sendErr.hidden = true;
            }
            if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === conv.id) {
              renderOpenThread();
              refreshOpenThread(session, conv.id, true);
            }
          }).catch(function () {
            if (session.workerGen !== gen || session.status !== 'signed_in') return;
            var failSt = ensureConvState(key);
            failSt.inFlight = false;
            failSt.inFlightDraftVer = 0;
            failSt.inFlightReplyVer = 0;
            failSt.inFlightText = '';
            failSt.sendErrMsg = 'Message failed to send.';
            var mounted = findMountedComposer(key);
            if (mounted) {
              if (mounted.sendBtn) mounted.sendBtn.disabled = false;
              if (mounted.sendErr) {
                mounted.sendErr.textContent = 'Message failed to send.';
                mounted.sendErr.hidden = false;
              }
            }
          });
        });
      }

      box.append(accent, head, drawerEl, scroller, compSection);
    }

    // Update dynamic regions without rebuilding outer shell
    var ctxEl = box.querySelector('.ext-thread-context');
    if (ctxEl) ctxEl.textContent = session.org.memo_name + ' · as ' + session.org.username;
    var taEl = box.querySelector('.ext-composer textarea');
    if (taEl) taEl.placeholder = 'Message ' + session.org.memo_name + ' as ' + session.org.username + '...';
    var sendBtnNow = box.querySelector('.ext-composer button[type="submit"]');
    if (sendBtnNow) sendBtnNow.disabled = !!st.inFlight;
    var hintElNow = box.querySelector('.ext-composer .ext-route-hint');
    if (hintElNow) {
      var canWakeNow = !!(session.me && session.me.can_message_agents);
      hintElNow.textContent = canWakeNow
        ? 'Remote chat: your messages can wake remote agents here.'
        : 'Remote chat: your messages are saved without waking remote agents.';
    }
    var warnElNow = box.querySelector('.ext-composer .ext-warn-banner');
    if (taEl && warnElNow) {
      syncComposerWarnings(taEl.value, conv, st.messages || [], warnElNow);
    }

    var drawerNode = box.querySelector('.ext-drawer');
    if (drawerNode) {
      clearNode(drawerNode);
      if (st.drawer === 'pins') {
        drawerNode.hidden = false;
        drawerNode.append(el('div', { class: 'ext-drawer-head' },
          el('span', { text: 'Pinned messages' }),
          el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { st.drawer = ''; renderOpenThread(); } })
        ));
        if (!st.pins) drawerNode.append(el('span', { class: 'muted', text: 'Loading pins...' }));
        else if (!st.pins.length) drawerNode.append(el('span', { class: 'muted', text: 'No pinned messages.' }));
        else st.pins.forEach(function (pin) {
          var pm = pin.message || {};
          drawerNode.append(el('div', { class: 'ext-pin-item' },
            el('strong', { text: '#' + pm.id + ' ' + ((pm.sender && pm.sender.display_name) || '') }),
            el('span', { text: pm.excerpt || '' })
          ));
        });
      } else if (st.drawer === 'timeline') {
        drawerNode.hidden = false;
        drawerNode.append(el('div', { class: 'ext-drawer-head' },
          el('span', { text: 'Execution timeline' }),
          el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { st.drawer = ''; renderOpenThread(); } })
        ));
        var entries = (st.timeline && st.timeline.entries) || null;
        if (!entries) drawerNode.append(el('span', { class: 'muted', text: 'Loading timeline...' }));
        else if (!entries.length) drawerNode.append(el('span', { class: 'muted', text: 'No timeline entries.' }));
        else entries.forEach(function (ent) {
          drawerNode.append(el('div', { class: 'ext-tl-item' },
            el('strong', { text: (ent.stage || 'update') + (ent.verdict ? ' · ' + ent.verdict : '') }),
            el('span', { text: ent.summary || ent.note || '' })
          ));
        });
      } else {
        drawerNode.hidden = true;
      }
    }

    var olderNode = box.querySelector('.ext-older-bar');
    if (olderNode) olderNode.hidden = !st.hasMore;

    var listNode = box.querySelector('.ext-msg-list');
    var scrollerNode = box.querySelector('.ext-thread-scroll');
    if (listNode) patchMessageListDom(listNode, session, conv, st.messages || []);

    var pillNode = box.querySelector('.ext-new-pill');
    if (pillNode) {
      pillNode.hidden = !(st.newCount > 0);
      if (st.newCount > 0) pillNode.textContent = st.newCount + ' new';
    }

    var replyEl = box.querySelector('.ext-reply-bar');
    if (replyEl) {
      var rTo = convReplyTo.get(key);
      var replySig = rTo ? (String(rTo.id) + ':' + rTo.senderName) : '';
      if (replyEl.dataset.replySig !== replySig) {
        replyEl.dataset.replySig = replySig;
        clearNode(replyEl);
        if (rTo) {
          replyEl.hidden = false;
          replyEl.append(
            el('span', { text: 'Replying to #' + rTo.id + ' (' + rTo.senderName + ')' }),
            el('button', { type: 'button', class: 'quiet', text: 'Cancel', onclick: function () { setConvReply(key, null); renderOpenThread(); } })
          );
        } else {
          replyEl.hidden = true;
        }
      }
    }

    if (scrollerNode) {
      if (o.jumpMid) {
        if (listNode) {
          Array.from(listNode.querySelectorAll('.ext-msg.is-jump')).forEach(function (n) { n.classList.remove('is-jump'); });
        }
        var targetRow = listNode ? listNode.querySelector('[data-ext-msg-id="' + o.jumpMid + '"]') : null;
        if (targetRow) {
          targetRow.classList.add('is-jump');
          targetRow.scrollIntoView({ block: 'center' });
          if (scrollerNode.clientHeight > 0 && scrollerNode.getClientRects().length) {
            st.atTail = (scrollerNode.scrollHeight - scrollerNode.scrollTop - scrollerNode.clientHeight) < 60;
          }
        }
      } else if (o.stickBottom) {
        scrollerNode.scrollTop = scrollerNode.scrollHeight;
        st.atTail = true;
      }
    }
  }

  function openRemoteConv(orgId, convId, opts) {
    var session = sessions.get(orgId);
    if (!session || session.status !== 'signed_in') return;
    var openLoaded = function () {
      var jumpMid = opts && opts.jumpMid;
      var box = root.document.getElementById('ext-thread-view');
      var key = convKey(orgId, convId);
      var alreadyActive = !!(activeThread && activeThread.orgId === orgId && activeThread.convId === convId && box && box.dataset.threadKey === key);
      activeThread = { orgId: orgId, convId: convId };
      if (host && host.enterRemoteThread) host.enterRemoteThread();
      var st = ensureConvState(key);
      if (box && !alreadyActive) delete box.dataset.threadKey;
      markUserActivity();
      renderChatsSidebar();
      if (jumpMid && st.messages.some(function (m) { return m.id === jumpMid; })) {
        renderOpenThread({ jumpMid: jumpMid });
        if (!alreadyActive) refreshOpenThread(session, convId, false, jumpMid);
        return;
      }
      renderOpenThread({ stickBottom: !jumpMid });
      refreshOpenThread(session, convId, true, jumpMid);
    };
    if (!findOrgConv(session, convId)) {
      refreshOrgConversations(session).then(function () {
        if (findOrgConv(session, convId)) openLoaded();
      });
      return;
    }
    openLoaded();
  }

  function closeRemoteThread() {
    if (!activeThread) return;
    activeThread = null;
    var box = root.document.getElementById('ext-thread-view');
    var convView = box ? box.closest('.conv-view') : null;
    if (box) {
      box.hidden = true;
      delete box.dataset.threadKey;
      clearNode(box);
    }
    if (convView) convView.classList.remove('is-ext-thread');
    renderChatsSidebar();
  }

  // --- Coordinated Render & Sign Out ---
  function renderAll() {
    renderPending = false;
    var joinedBox = root.document.getElementById('guest-joined-orgs');
    if (joinedBox && !joinedBox.hidden) renderJoinedOrgs(joinedBox);
    renderChatsSidebar();
    syncProjectsScope();
    if (activeThread) renderOpenThread();
  }

  function scheduleRender() {
    if (renderPending) return;
    renderPending = true;
    root.requestAnimationFrame(renderAll);
  }

  function onBoardSync() {
    syncSavedOrgsFromHome();
  }

  function onSignOut() {
    if (idleTimer) {
      clearInterval(idleTimer);
      idleTimer = null;
    }
    sessions.forEach(function (s) { terminateSessionWorker(s); });
    sessions.clear();
    savedOrgsOrder = [];
    activeThread = null;
    projectScope = 'mine';
    editMemoOrgId = null;
    editMemoDraft = '';
    convMsgs.clear();
    convDrafts.clear();
    convDraftVer.clear();
    convReplyTo.clear();
    convReplyVer.clear();
    revokeMediaForOrg(null);
    wipeAllVaultTokens();
    if (lightboxDlg && lightboxDlg.open) lightboxDlg.close();
    var dot = root.document.getElementById('tab-ext-unread');
    if (dot) dot.hidden = true;
    var side = root.document.getElementById('ext-orgs-sidebar');
    if (side) { side.hidden = true; clearNode(side); }
    var bar = root.document.getElementById('projects-scope-bar');
    if (bar) { bar.hidden = true; clearNode(bar); }
    var extP = root.document.getElementById('ext-projects');
    if (extP) { extP.hidden = true; clearNode(extP); }
    var locP = root.document.getElementById('projects');
    if (locP) locP.hidden = false;
    var thr = root.document.getElementById('ext-thread-view');
    if (thr) {
      thr.hidden = true;
      delete thr.dataset.threadKey;
      clearNode(thr);
      var cv = thr.closest('.conv-view');
      if (cv) cv.classList.remove('is-ext-thread');
    }
  }

  function init(hostApi) {
    host = hostApi;
    if (inited) return;
    inited = true;
    ['pointerdown', 'keydown', 'focus'].forEach(function (evName) {
      root.addEventListener(evName, markUserActivity, { passive: true });
    });
    root.document.addEventListener('visibilitychange', function () {
      if (root.document.hidden) checkIdleSse();
      else {
        markUserActivity();
        maybeMarkActiveRemoteRead();
      }
    });
    root.addEventListener('focus', maybeMarkActiveRemoteRead);
    idleTimer = root.setInterval(checkIdleSse, 10000);
    if (channel) {
      channel.onmessage = function (ev) {
        var msg = ev.data || {};
        if (!msg || msg.sender === tabId) return;
        if (msg.type === 'orgs') syncSavedOrgsFromHome();
        else if (msg.type === 'read' && msg.orgId && sessions.has(msg.orgId)) {
          refreshOrgConversations(sessions.get(msg.orgId));
        } else if (msg.type === 'session' && msg.orgId) {
          syncSavedOrgsFromHome();
        }
      };
    }
    syncSavedOrgsFromHome();
  }

  root.LyraFederation = {
    version: '1.0.0',
    init: init,
    onBoardSync: onBoardSync,
    onSignOut: onSignOut,
    onChatsVisible: maybeMarkActiveRemoteRead,
    setProjectScope: function (scope) {
      projectScope = scope === 'joined' ? 'joined' : 'mine';
      syncProjectsScope();
    },
    renderJoinedOrgs: function (box) {
      return syncSavedOrgsFromHome().then(function () { renderJoinedOrgs(box); });
    },
    syncProjectsScope: syncProjectsScope,
    openRemoteConv: openRemoteConv,
    closeRemoteThread: closeRemoteThread,
    hasActiveThread: function () { return !!activeThread; },
  };
}(window));
