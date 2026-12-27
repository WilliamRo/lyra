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

  var EXT_EXPANDED_KEY = 'lyra.fed.expandedProjects.v1';
  var EXT_HIDE_OFFLINE_PREFIX = 'lyra.fed.hideOffline.v1:';
  var EXT_GROUP_VIEW = { groupMentionsOnly: true };
  var host = null;
  var inited = false;
  var sessions = new Map();       // orgId -> session state
  var savedOrgsOrder = [];        // ordered org ids
  var activeThread = null;        // { orgId, convId }
  var projectScope = 'mine';      // 'mine' | 'joined'
  var collapsedProjOrgs = new Set();
  var extExpandedProjects = loadExtExpandedProjects(); // Map<string(orgId), Set<number(projectId)>>
  var hideOfflineOrgs = false;
  var hideOfflineViewerId = null;
  var extTaskPages = new Map();   // "${orgId}:${projectId}" -> page
  var extGroupPages = new Map();  // orgId -> page
  var extDmPages = new Map();     // orgId -> page
  var lastSyncedConvSegSig = '';
  var activeJoinedProject = null; // { orgId, projectId }
  var joinedProjectView = 'list'; // 'list' | 'detail'
  var joinedProjectStatusFilter = 'all';
  var joinedTaskStatusFilter = 'all';
  var joinedTaskPage = null;      // { orgId, projectId, filter, page }
  var reqSeq = 0;
  var tabId = Math.random().toString(36).slice(2) + Date.now().toString(36);
  var channel = typeof root.BroadcastChannel === 'function' ? new root.BroadcastChannel(CHANNEL_NAME) : null;
  var idleTimer = null;
  var lastActivityAt = Date.now();
  var syncInFlight = null;
  var syncAbort = null;
  var syncSeq = 0;
  var authGen = 0;
  var signedOut = false;
  var sessionSeq = 0;
  var renderPending = false;
  var renderRafId = null;
  var expandedFormOrgId = null;
  var dismissedLockedOrgIds = new Set();
  var pendingFocusPassOrgId = null;
  var pendingFocusCardOrgId = null;
  var orgStateSubs = new Set();
  var initialSyncDone = false;
  var lastOrgStatesSig = '';
  var silentReconnectInflight = new Map();
  var inlineErrors = new Map();
  var inlineSignInPrefs = new Map();
  var inlineSignInDrafts = new Map();
  var inlineDraftVer = new Map();
  var pendingClearPass = new Map();
  var pendingJoinHandles = new Set();
  var joinFormOpen = false;
  var editMemoOrgId = null;
  var editMemoDraft = '';
  var avatarEditOrgId = null;
  var avatarEditNotice = { orgId: null, text: '', error: '' };
  var removeConfirmOrgId = null;
  var joinErrorText = '';
  var lightboxDlg = null;
  var threadMountGen = 0;
  var lightboxReqSeq = 0;
  var lightboxOrgId = null;

  function isSessionCurrent(session, expectedAuthGen, expectedWorkerGen) {
    return !signedOut
      && expectedAuthGen === authGen
      && !!session
      && !!session.org
      && sessions.get(session.org.id) === session
      && (expectedWorkerGen == null || session.workerGen === expectedWorkerGen);
  }

  function ensureIdleTimer() {
    if (!idleTimer && inited) idleTimer = root.setInterval(checkIdleSse, 10000);
  }

  function wipeContainerInputs(node) {
    if (!node) return;
    node.querySelectorAll('input, textarea').forEach(function (inp) {
      if (inp.type === 'checkbox' || inp.type === 'radio') inp.checked = false;
      else inp.value = '';
    });
  }

  var SVG_NS = 'http://www.w3.org/2000/svg';
  function pencilSvg() {
    var svg = root.document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '14');
    svg.setAttribute('height', '14');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = root.document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '1.8');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  // Per-(orgId, convId) isolated store
  var convMsgs = new Map();       // key -> { messages: [], hasMore: false, loading: false, pins: null, timeline: null, drawer: '', newCount: 0, atTail: true, lastMarkedReadId: 0 }
  var convDrafts = new Map();     // key -> string
  var convDraftVer = new Map();   // key -> monotonic edit counter
  var convReplyTo = new Map();    // key -> { id, senderName, excerpt }
  var convReplyVer = new Map();   // key -> monotonic reply target counter
  var convStaged = new Map();     // key -> files staged for that chat (Task #341), uploaded straight to the remote org
  var stagedSeq = 0;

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

  function loadExtExpandedProjects() {
    var out = new Map();
    try {
      var raw = root.localStorage && root.localStorage.getItem(EXT_EXPANDED_KEY);
      if (!raw) return out;
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object') return out;
      Object.keys(parsed).forEach(function (k) {
        if (Array.isArray(parsed[k])) {
          out.set(String(k), new Set(parsed[k].map(Number).filter(function (n) { return !isNaN(n); })));
        }
      });
    } catch (_e) {}
    return out;
  }

  function saveExtExpandedProjects() {
    try {
      if (!root.localStorage) return;
      var obj = {};
      extExpandedProjects.forEach(function (set, k) {
        if (set && set.size) obj[k] = Array.from(set);
      });
      root.localStorage.setItem(EXT_EXPANDED_KEY, JSON.stringify(obj));
    } catch (_e) {}
  }

  function isExtProjectExpanded(orgId, projectId) {
    var set = extExpandedProjects.get(String(orgId));
    return !!(set && set.has(projectId));
  }

  function setExtProjectExpanded(orgId, projectId, wantOpen, renderNow) {
    var key = String(orgId);
    var set = extExpandedProjects.get(key);
    var has = !!(set && set.has(projectId));
    var next = wantOpen == null ? !has : !!wantOpen;
    if (next === has) return false;
    if (!set) {
      set = new Set();
      extExpandedProjects.set(key, set);
    }
    if (next) set.add(projectId);
    else set.delete(projectId);
    saveExtExpandedProjects();
    if (renderNow !== false) renderChatsSidebar();
    return true;
  }

  function syncHideOfflinePref() {
    var vid = host && typeof host.getViewerId === 'function' ? host.getViewerId() : null;
    if (vid == null) return hideOfflineOrgs;
    var nextKey = String(vid);
    if (hideOfflineViewerId !== nextKey) {
      hideOfflineViewerId = nextKey;
      try {
        hideOfflineOrgs = !!(root.localStorage && root.localStorage.getItem(EXT_HIDE_OFFLINE_PREFIX + nextKey) === '1');
      } catch (_e) {
        hideOfflineOrgs = false;
      }
    }
    return hideOfflineOrgs;
  }

  function toggleHideOfflineOrgs() {
    syncHideOfflinePref();
    hideOfflineOrgs = !hideOfflineOrgs;
    if (hideOfflineViewerId != null) {
      try {
        if (root.localStorage) {
          var k = EXT_HIDE_OFFLINE_PREFIX + hideOfflineViewerId;
          if (hideOfflineOrgs) root.localStorage.setItem(k, '1');
          else root.localStorage.removeItem(k);
        }
      } catch (_e) {}
    }
    renderChatsSidebar();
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
        pinsError: '',
        pinsReqSeq: 0,
        timeline: null,
        timelineError: '',
        timelineReqSeq: 0,
        drawer: '',
        newCount: 0,
        atTail: true,
        lastMarkedReadId: 0,
        readInFlightId: 0,
        readAckedId: 0,
        readWatermarkBase: null,
        needsPostReadRefresh: false,
        jump: null,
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

  // --- Task #341: files for a joined-org chat go from this browser straight to that org, never through Home --------
  var EXT_UPLOAD_TYPES = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp',
    txt: 'text/plain', patch: 'text/x-patch' };
  var EXT_UPLOAD_ACCEPT = 'image/png,image/jpeg,image/webp,image/gif,.patch,.txt';

  function stagedFor(key) { return convStaged.get(key) || []; }

  function dropStaged(item) {
    item.removed = true;
    if (item.url) {
      try { root.URL.revokeObjectURL(item.url); } catch (_e) {}
      item.url = '';
    }
  }

  function clearStaged(prefix) {
    convStaged.forEach(function (list, k) {
      if (prefix != null && k.indexOf(prefix) !== 0) return;
      list.forEach(dropStaged);
      convStaged.delete(k);
    });
  }

  function mbText(bytes) {
    var B = root.LyraBoard;
    return B && typeof B.mbLabel === 'function' ? B.mbLabel(bytes) : Math.round(bytes / 1048576) + ' MB';
  }

  function loadAttachLimits(session) {
    var gen = session.workerGen;
    var myAuthGen = authGen;
    session.attachLimits = { gen: gen, pending: true, ok: false };
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/attachments/limits' }).then(function (res) {
      var d = res && res.ok ? res.data : null;
      var num = function (k) { var v = d && d[k]; return Number.isSafeInteger(v) && v > 0 ? v : 0; };
      var lim = { gen: gen, ok: false, at: Date.now(), maxImage: num('max_attachment_bytes'), maxFile: num('max_file_attachment_bytes'),
        perMessage: Math.min(num('max_attachments_per_message'), 8) };
      lim.ok = !!(lim.maxImage && lim.maxFile && lim.perMessage);
      return lim;
    }, function () {
      return { gen: gen, ok: false, at: Date.now() };
    }).then(function (lim) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      session.attachLimits = lim;
      if (activeThread && activeThread.orgId === session.org.id) paintExtComposer(convKey(activeThread.orgId, activeThread.convId));
    });
  }

  // An older remote has no upload route for joined chats: text still sends, the paperclip explains why it is off.
  function attachSupport(session) {
    var memo = session.org.memo_name;
    var caps = session.me && session.me.capabilities;
    if (!caps || caps.attachment_upload_v1 !== true) {
      return { ok: false, tip: memo + ' runs an older Lyra: text still sends, but files cannot be attached here yet' };
    }
    var lim = session.attachLimits;
    if (!lim || lim.gen !== session.workerGen || (!lim.ok && !lim.pending && Date.now() - lim.at > 30000)) {
      loadAttachLimits(session);
      lim = session.attachLimits;
    }
    if (lim.pending) return { ok: false, tip: 'Checking which files ' + memo + ' accepts' };
    if (!lim.ok) return { ok: false, tip: 'Attachments to ' + memo + ' are unavailable right now' };
    return { ok: true, limits: lim,
      tip: 'Attach images (up to ' + mbText(lim.maxImage) + ') or .patch, .txt files (up to ' + mbText(lim.maxFile) + ')' };
  }

  function extSendBlocked(key, text) {
    var items = stagedFor(key);
    return !!ensureConvState(key).inFlight || items.some(function (i) { return i.state !== 'ready'; })
      || !(String(text || '').trim() || items.length);
  }

  function stageExtFiles(session, convId, key, files) {
    var sup = attachSupport(session);
    var st = ensureConvState(key);
    if (!sup.ok || st.inFlight) return;
    var lim = sup.limits;
    var list = stagedFor(key).slice();
    var notes = [];
    files.forEach(function (f) {
      var name = String(f.name || '');
      var ext = name.indexOf('.') >= 0 ? name.slice(name.lastIndexOf('.') + 1).toLowerCase() : '';
      var mime = EXT_UPLOAD_TYPES[ext];
      if (!mime) { notes.push(name + ': only PNG, JPEG, GIF, WebP, .patch and .txt files can be sent to ' + session.org.memo_name); return; }
      var isFile = ext === 'txt' || ext === 'patch';
      var cap = isFile ? lim.maxFile : lim.maxImage;
      if (f.size > cap) { notes.push(name + ' is larger than ' + mbText(cap)); return; }
      if (list.length >= lim.perMessage) { notes.push('Up to ' + lim.perMessage + ' files per message'); return; }
      if (!isFile && EXT_UPLOAD_TYPES[String(f.type || '').split('/')[1]] === f.type) mime = f.type;
      // The destination travels with the file: retries go to this org, chat and session only (CR #2844).
      var item = { seq: ++stagedSeq, file: f, name: name, mime: mime, isFile: isFile, state: 'uploading', attachment: null,
        error: '', url: isFile ? '' : root.URL.createObjectURL(f), orgId: session.org.id, convId: convId, session: session,
        authGen: authGen, workerGen: session.workerGen };
      list.push(item);
      uploadStagedItem(session, convId, key, item);
    });
    convStaged.set(key, list);
    st.attachNote = Array.from(new Set(notes)).join(' · ');
    paintExtComposer(key);
  }

  function uploadStagedItem(session, convId, key, item) {
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var live = function () {
      return !item.removed && stagedFor(key).indexOf(item) >= 0 && isSessionCurrent(session, myAuthGen, gen);
    };
    item.state = 'uploading';
    item.error = '';
    item.file.arrayBuffer().then(function (buf) {
      if (!live()) return null;
      return workerCall(session, {
        type: 'request',
        method: 'POST',
        path: '/api/v1/attachments?conversation_id=' + Number(convId),
        rawBody: buf,
        contentType: item.mime,
        filename: item.name,
      }, [buf]);
    }).then(function (res) {
      if (!res || !live()) return;
      var att = res.ok && res.data && res.data.attachment;
      if (att && Number.isSafeInteger(att.id) && att.id > 0) {
        item.state = 'ready';
        item.attachment = att;
      } else {
        item.state = 'error';
        item.error = res.status === 409
          ? 'Too many unsent files are waiting on ' + session.org.memo_name + '. Send the files that are ready.'
            + ' Removing a file here does not free that space: it counts until the upload expires.'
          : ((res.data && res.data.message) || 'Upload failed.');
      }
      paintExtComposer(key);
    }).catch(function () {
      if (!live()) return;
      item.state = 'error';
      item.error = 'Upload failed.';
      paintExtComposer(key);
    });
  }

  // A Retry or Remove button acts only from the live strip it was painted into, for the thread, org, chat and session
  // its file was staged in. A detached button from another org's thread (same chat id) does nothing (CR #2844).
  function stagedControlLive(key, item, btn, mountGen) {
    var box = root.document.getElementById('ext-thread-view');
    var strip = box && box.dataset.threadKey === key ? box.querySelector('form.ext-composer .ext-staged') : null;
    return !!btn && btn.isConnected && !!strip && strip.contains(btn) && mountGen === threadMountGen
      && !!activeThread && activeThread.orgId === item.orgId && activeThread.convId === item.convId
      && convKey(item.orgId, item.convId) === key && sessions.get(item.orgId) === item.session
      && isSessionCurrent(item.session, item.authGen, item.workerGen) && box._session === item.session
      && !item.removed && stagedFor(key).indexOf(item) >= 0 && !ensureConvState(key).inFlight;
  }

  function removeStagedItem(key, item, btn, mountGen) {
    if (!stagedControlLive(key, item, btn, mountGen)) return;
    dropStaged(item);
    var rest = stagedFor(key).filter(function (i) { return i !== item; });
    if (rest.length) convStaged.set(key, rest);
    else convStaged.delete(key);
    ensureConvState(key).attachNote = '';
    paintExtComposer(key);
  }

  function retryStagedItem(key, item, btn, mountGen) {
    if (item.state !== 'error' || !stagedControlLive(key, item, btn, mountGen)) return;
    uploadStagedItem(item.session, item.convId, key, item);
    paintExtComposer(key);
  }

  function stagedChipNode(key, item, busy) {
    var mountGen = threadMountGen;
    var chip = el('div', { class: 'staged-image ext-staged-item is-' + item.state, 'data-upload': String(item.seq), title: item.name },
      item.url ? el('img', { src: item.url, alt: item.name }) : el('span', { class: 'staged-uploading ext-file-name', text: item.name }));
    if (item.state === 'uploading') chip.append(el('span', { class: 'ext-staged-status', text: 'Uploading...' }));
    if (item.state === 'error') {
      chip.append(el('button', { type: 'button', class: 'staged-retry', 'data-act': 'retry', 'aria-label': 'Retry ' + item.name,
        text: 'Retry', disabled: busy, onclick: function (ev) { retryStagedItem(key, item, ev.currentTarget, mountGen); } }));
    }
    chip.append(el('button', { type: 'button', class: 'remove', 'data-act': 'remove', 'aria-label': 'Remove ' + item.name,
      text: '\u00d7', disabled: busy, onclick: function (ev) { removeStagedItem(key, item, ev.currentTarget, mountGen); } }));
    return chip;
  }

  // Home's data-kb-fit compacts only below 260 px of height. The joined composer also folds its extras at 260 px or less
  // (a keyboard's --app-h, or a short window) so Send stays on screen (CR #2844).
  // Sized against the room the thread really has (CR #2850): the smaller of its own height and the viewport below its
  // top (a keyboard's --app-h when open). Fold at 330 px or less, hide the header below 190 px, and step up a level
  // whenever Send would still end below that room (a rotated phone, a tall reply, a failed file's controls).
  function syncExtTight() {
    var box = root.document.getElementById('ext-thread-view');
    if (!box || box.hidden) return;
    var html = root.document.documentElement;
    var appH = html.dataset.kb === '1' ? parseFloat(html.style.getPropertyValue('--app-h')) : NaN;
    var vpH = appH > 0 ? appH : (root.visualViewport && root.visualViewport.height) || root.innerHeight;
    var rect = box.getBoundingClientRect();
    var room = Math.min(box.clientHeight || vpH, vpH - Math.max(0, rect.top));
    var limit = Math.min(vpH, rect.bottom);
    var send = box.querySelector('form.ext-composer button[type="submit"]');
    var clipped = function () { return !!send && send.getBoundingClientRect().bottom > limit + 0.5; };
    box.classList.remove('is-tight', 'is-tiny');
    if (room <= 330 || clipped()) box.classList.add('is-tight');
    if (box.classList.contains('is-tight') && (room < 190 || clipped())) box.classList.add('is-tiny');
  }

  var tightWatch = false;
  function watchExtTight() {
    if (tightWatch) return;
    tightWatch = true;
    root.addEventListener('resize', syncExtTight);
    if (root.visualViewport) root.visualViewport.addEventListener('resize', syncExtTight);
    var box = root.document.getElementById('ext-thread-view');
    if (box && typeof root.ResizeObserver === 'function') new root.ResizeObserver(syncExtTight).observe(box);
    if (typeof root.MutationObserver === 'function') {
      new root.MutationObserver(syncExtTight).observe(root.document.documentElement,
        { attributes: true, attributeFilter: ['data-kb', 'data-kb-fit', 'style'] });
    }
  }

  // The paperclip, the staged files, the one-line summary above a short keyboard, and Send (Home's rules).
  function paintExtComposer(key) {
    var box = root.document.getElementById('ext-thread-view');
    var session = activeThread && sessions.get(activeThread.orgId);
    var form = box && box.dataset.threadKey === key ? box.querySelector('form.ext-composer') : null;
    if (!form || !session) return;
    var st = ensureConvState(key);
    var items = stagedFor(key);
    var busy = !!st.inFlight;
    watchExtTight();
    syncExtTight();
    var sup = attachSupport(session);
    var btn = form.querySelector('.ext-attach-btn');
    btn.setAttribute('aria-disabled', String(!sup.ok || busy));
    btn.setAttribute('aria-label', sup.ok ? 'Attach images or files' : sup.tip);
    form.querySelector('.ext-attach-tip').dataset.tip = sup.tip;
    var strip = form.querySelector('.ext-staged');
    var was = root.document.activeElement;
    var wasChip = strip.contains(was) ? was.closest('[data-upload]') : null;
    var wasAct = wasChip ? was.dataset.act : '';
    var wasIdx = wasChip ? Array.from(strip.children).indexOf(wasChip) : -1;
    strip.replaceChildren.apply(strip, items.map(function (i) { return stagedChipNode(key, i, busy); }));
    if (wasChip && !strip.contains(was)) {
      var same = strip.querySelector('[data-upload="' + wasChip.dataset.upload + '"] [data-act="' + wasAct + '"]')
        || strip.querySelector('[data-upload="' + wasChip.dataset.upload + '"] [data-act="remove"]');
      var next = same || (strip.children[Math.min(wasIdx, strip.children.length - 1)] || {}).lastElementChild
        || form.querySelector('textarea');
      if (next && typeof next.focus === 'function') next.focus({ preventScroll: true });
    }
    var errs = items.filter(function (i) { return i.state === 'error'; }).map(function (i) { return i.name + ': ' + i.error; });
    if (st.attachNote) errs.unshift(st.attachNote);
    var note = form.querySelector('.ext-upload-error');
    note.textContent = errs.join(' · ');
    note.hidden = !errs.length;
    var ta = form.querySelector('textarea');
    form.querySelector('button[type="submit"]').disabled = extSendBlocked(key, ta.value);
    var rTo = convReplyTo.get(key);
    var warn = form.querySelector('.ext-warn-banner');
    var fit = [rTo ? 'Replying to #' + rTo.id : '', items.length ? items.length + (items.length === 1 ? ' file' : ' files') : '',
      errs.length ? 'Upload problem' : '', warn && !warn.hidden ? 'Mention warning' : ''].filter(Boolean).join(' · ');
    var fitEl = form.querySelector('.ext-compose-fit');
    fitEl.textContent = fit;
    fitEl.hidden = !fit;
  }

  function paperclipSvg() {
    var svg = root.document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '19');
    svg.setAttribute('height', '19');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = root.document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M21.44 11.05l-9.19 9.19a6 6 0 01-8.49-8.49l9.19-9.19a4 4 0 015.66 5.66l-9.2 9.19a2 2 0 01-2.83-2.83l8.49-8.48');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '1.9');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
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
    if (signedOut || !session || !session.worker || session.status !== 'signed_in') return Promise.resolve(null);
    if (sessions.get(session.org.id) !== session) return Promise.resolve(null);
    if (typeof path !== 'string' || path.indexOf('/api/v1/') !== 0) return Promise.resolve(null);
    var key = String(session.org.id) + ':' + path;
    if (mediaCache.has(key)) {
      var hit = mediaCache.get(key);
      mediaTouch(key, hit);
      return Promise.resolve(hit.url);
    }
    if (mediaInflight.has(key)) return mediaInflight.get(key);
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var p = workerCall(session, {
      type: 'request',
      method: 'GET',
      path: path,
      binary: true,
      maxBytes: maxBytes || (8 * 1024 * 1024),
    }).then(function (res) {
      if (mediaInflight.get(key) === p) mediaInflight.delete(key);
      if (!res || !res.ok || !isSessionCurrent(session, myAuthGen, gen) || !ALLOWED_RASTER_MIMES.has(res.mime) || !(res.buffer instanceof ArrayBuffer)) {
        return null;
      }
      var url = root.URL.createObjectURL(new root.Blob([res.buffer], { type: res.mime }));
      mediaTouch(key, { url: url, orgId: session.org.id });
      return url;
    }).catch(function () {
      if (mediaInflight.get(key) === p) mediaInflight.delete(key);
      return null;
    });
    mediaInflight.set(key, p);
    return p;
  }

  function makeAvatarResolver(session) {
    return function (path) {
      if (typeof path !== 'string') return null;
      if (path.indexOf('/static/avatars/') === 0) return path;
      if (session && path.indexOf('/api/v1/avatars/') === 0) {
        return fetchWorkerMediaUrl(session, path, 2 * 1024 * 1024);
      }
      return null;
    };
  }

  // Task #356: a joined widget's avatar request: only this viewer, that chat's members and the senders it has loaded.
  function extWidgetPerson(session, convId, id) {
    var pick = function (p) { return { id: p.id, display_name: p.display_name, handle: p.handle, avatar: p.avatar }; };
    var me = session.me || {};
    var meId = me.principal_id != null ? me.principal_id : me.id;
    if (meId != null && Number(meId) === id) {
      return { id: id, display_name: me.name || me.display_name || me.handle, handle: me.handle, avatar: me.avatar };
    }
    var conv = findOrgConv(session, convId);
    var st = convMsgs.get(convKey(session.org.id, convId));
    var lists = [conv && Array.isArray(conv.members) ? conv.members : [],
      ((st && st.messages) || []).map(function (m) { return m && m.sender; })];
    var found = null;
    for (var i = 0; i < lists.length; i += 1) {
      for (var j = 0; j < lists[i].length; j += 1) {
        var p = lists[i][j];
        if (!p || Number(p.id) !== id) continue;
        if (p.avatar !== undefined) return pick(p);
        found = found || p;
      }
    }
    return found ? pick(found) : null;
  }

  function remoteAvatarEl(session, person, size, opts) {
    if (root.LyraAvatar && typeof root.LyraAvatar.el === 'function') {
      return root.LyraAvatar.el(person || {}, size || 'md', Object.assign({
        status: null,
        resolveImage: makeAvatarResolver(session),
      }, opts || {}));
    }
    var name = (person && (person.display_name || person.handle)) || '?';
    return el('span', { class: 'avatar avatar-' + (size || 'md'), text: String(name).slice(0, 1).toUpperCase(), 'aria-hidden': 'true' });
  }

  function remoteProjectAvatarEl(session, proj, size, opts) {
    var face = {
      id: 'project-' + (proj && proj.id),
      display_name: (proj && proj.name) || 'Project',
      avatar: (proj && proj.avatar) || null,
    };
    return remoteAvatarEl(session, face, size || 'sm', Object.assign({}, opts || {}, { shape: 'square' }));
  }

  function buildRemoteAvatar(session, person, sm) {
    return remoteAvatarEl(session, person, sm ? 'xs' : 'md');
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
    if (!token || signedOut) return Promise.resolve(false);
    var sealAuthGen = authGen;
    return openVaultDb().then(function (db) {
      if (!db) return false;
      if (signedOut || sealAuthGen !== authGen) { db.close(); return false; }
      return getOrCreateMasterKey(db).then(function (key) {
        if (!key || signedOut || sealAuthGen !== authGen) { db.close(); return false; }
        var iv = root.crypto.getRandomValues(new Uint8Array(12));
        var pt = new TextEncoder().encode(token);
        return root.crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv }, key, pt).then(function (ct) {
          if (signedOut || sealAuthGen !== authGen) { db.close(); return false; }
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
    session.hydrateGen = (session.hydrateGen || 0) + 1;
    session.meFlight = null;
    session.hydrateFlight = null;
    session.autoUnlockPromise = null;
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
    if (signedOut || !session || sessions.get(session.org.id) !== session) return Promise.resolve(null);
    if (session.worker && session.workerCall) return Promise.resolve(session);
    if (session.workerPromise) return session.workerPromise;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var workerUrl = '/api/v1/federation/worker.js?org_id=' + encodeURIComponent(session.org.id);
    session.workerPromise = spawnWorkerForOrigin(workerUrl, session.org.server_url, function (msg) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      handleWorkerEvent(session, msg);
    }).then(function (handle) {
      session.workerPromise = null;
      if (!isSessionCurrent(session, myAuthGen, gen)) {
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
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || (err && err.message === 'worker terminated')) {
        return null;
      }
      throw err;
    });
    return session.workerPromise;
  }

  function workerCall(session, payload, transfers) {
    var myAuthGen = authGen;
    var gen = session ? session.workerGen : 0;
    if (!isSessionCurrent(session, myAuthGen, gen)) return Promise.resolve({ ok: false, status: 0, data: null });
    return ensureOrgWorker(session).then(function (ready) {
      if (!ready || !isSessionCurrent(session, myAuthGen, gen)) return { ok: false, status: 0, data: null };
      return ready.workerCall(payload, transfers).then(function (res) {
        if (isSessionCurrent(session, myAuthGen, gen) && payload.type === 'request' && payload.auth !== false && !payload.probe && res && res.status === 401) {
          handleSessionInvalidated(session, 'revoked', 'Access revoked or session expired.');
        }
        return res;
      }, function (err) {
        if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || (err && err.message === 'worker terminated')) {
          return { ok: false, status: 0, data: null };
        }
        throw err;
      });
    });
  }

  function handleSessionInvalidated(session, nextStatus, notice) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return;
    if (session.status === nextStatus && !session.worker) return;
    terminateSessionWorker(session);
    revokeMediaForOrg(session.org.id);
    clearConvCacheForOrg(session.org.id);
    session.convReqSeq = 0;
    session.convAppliedSeq = 0;
    if (session.convReadFloors) session.convReadFloors.clear();
    session.status = nextStatus || 'revoked';
    session.me = null;
    session.convs = [];
    session.projects = [];
    session.expiresAt = null;
    session.persistent = false;
    deleteVaultToken(session.org.id);
    dropJoinedDetail(session.org.id);               // Task #353: its project detail read is void
    if (lightboxOrgId === session.org.id) closeLightbox(false);
    if (activeThread && activeThread.orgId === session.org.id) {
      dropRemoteThread();
    }
    broadcastInvalidate('session', session.org.id);
    scheduleRender();
    if (notice && host && host.toast) host.toast(notice, 'bad');
  }

  function handleWorkerEvent(session, msg) {
    if (signedOut || !msg || !msg.type || !session || sessions.get(session.org.id) !== session) return;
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
      debounceRefreshOrgData(session, true);
    } else if (kind === 'reaction' && data.attachments) {      // Task #465: a large file was taken out of a message
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === data.conversation_id) {
        refreshOpenThread(session, data.conversation_id, false);
      }
    } else if (kind === 'reaction' && data.message_id != null) {
      var rst = convMsgs.get(convKey(session.org.id, data.conversation_id));
      if (extMsg(session, data.conversation_id, data.message_id)) probeExtReactions(session, data.conversation_id, data.message_id);
      else if (rst && (rst.loading || rst.reading > 0)) {
        // A page or window read is out and may bring this message with its reactions as they were: re-read after.
        (rst.pendingRxIds || (rst.pendingRxIds = new Set())).add(Number(data.message_id));
      }
    } else if ((kind === 'widget' || kind === 'widget_action' || kind === 'widget_chat' || kind === 'widget_lease') && data.message_id != null) {
      // Task #351: revision-only events; the widget re-reads its own state (with only our private part) through this worker.
      // Task #356: widget_chat carries one silent line (already redacted for us by that org); it goes to the running frame only.
      // Task #401 Part 2: always forward to mounted/staged remote widgets even when another chat is open.
      if (host && typeof host.widgetEvent === 'function') host.widgetEvent(kind, data, 'org:' + session.org.id);
      if (kind === 'widget_action' && activeThread && activeThread.orgId === session.org.id && activeThread.convId === data.conversation_id) {
        refreshOpenThread(session, data.conversation_id, false);
      }
    } else if (kind === 'comment') {
      // Task #353 / #424: forward to open chat's comments controller AND staged/mounted remote widgets.
      var cui = activeThread && activeThread.orgId === session.org.id ? extCommentsUi(session, data.conversation_id) : null;
      if (cui) cui.onEvent('comment', data);
      if (extFloat && extFloat.ui !== cui && extFloat.session === session && extFloat.convId === Number(data.conversation_id)
        && extFloat.mid === Number(data.parent_message_id) && extFloatOpen(extFloat)) extFloat.ui.onEvent('comment', data);   // Task #455
      if (host && typeof host.widgetEvent === 'function') host.widgetEvent('comment', data, 'org:' + session.org.id);
      debounceRefreshOrgData(session, false);
    } else if (kind === 'reaction' || kind === 'pin') {
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === data.conversation_id) {
        refreshOpenThread(session, data.conversation_id, false);
        if (kind === 'pin') loadExtPins(session, data.conversation_id);   // Task #352: the pinned bar follows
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
      if (extComments?.session === session) extComments.ui.invalidate();
      debounceRefreshOrgData(session, true);
      if (activeThread && activeThread.orgId === session.org.id && data.conversation_id === activeThread.convId) {
        refreshOpenThread(session, activeThread.convId, kind === 'workspace');
      }
    }
  }

  function debounceRefreshOrgData(session, withProjects) {
    if (signedOut || !session || sessions.get(session.org.id) !== session || session.status !== 'signed_in') return;
    if (withProjects) session.wantProjectsRefresh = true;
    if (session.sseDebounce) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    session.sseDebounce = setTimeout(function () {
      session.sseDebounce = null;
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      var wantProj = !!session.wantProjectsRefresh;
      session.wantProjectsRefresh = false;
      refreshOrgConversations(session);
      if (wantProj) refreshOrgProjects(session);
    }, 180);
  }

  // --- Idle 90s SSE Disconnect & Cross-Tab Sync ---
  function markUserActivity() {
    if (signedOut) return;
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

  function hasStagedRemoteWidget(orgId) {
    if (!root.document || !root.document.querySelector) return false;
    return !!root.document.querySelector('#widget-stage .lw-card[data-lw-scope="org:' + String(orgId) + '"]');
  }

  function checkIdleSse() {
    if (signedOut) return;
    var idleLong = Date.now() - lastActivityAt >= IDLE_SSE_MS;
    var hidden = !!root.document.hidden;
    sessions.forEach(function (s) {
      if (!s.sseOpen || !s.worker || !s.workerNotify) return;
      var keepOpen = !hidden && (
        !idleLong
        || (activeThread && activeThread.orgId === s.org.id)
        || hasStagedRemoteWidget(s.org.id)
      );
      if (!keepOpen) {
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
  // A rejoin replaces the org's session object. Its staged files and their previews go (they belonged to the old
  // session), and sends or uploads still out on it can no longer settle, so their busy flags clear here. Drafts and
  // replies stay; nothing is resent, with or without files (CR #2844).
  function retireReplacedSession(orgId) {
    var prefix = String(orgId) + ':';
    dropJoinedDetail(orgId);                        // Task #353 R2: the replaced sign-in's project read is void
    // Task #356 R3: its widgets, run approvals and avatar copies go with the old sign-in.
    if (host && typeof host.dropWidgets === 'function') host.dropWidgets('org:' + orgId);
    clearStaged(prefix);
    convMsgs.forEach(function (st, k) {
      if (k.indexOf(prefix) !== 0 || !st.inFlight) return;
      st.inFlight = false;
      st.inFlightDraftVer = 0;
      st.inFlightReplyVer = 0;
      st.inFlightText = '';
      st.sendErrMsg = 'You joined again before this message was confirmed. Check the thread before sending it again.';
    });
  }

  function clearConvCacheForOrg(orgId) {
    var prefix = String(orgId) + ':';
    cancelExtSearchFor(prefix);
    dropJoinedDetail(orgId);                        // Task #353 R2: sign-out, removal, revocation read it afresh
    convMsgs.forEach(function (v, k) {
      if (k.indexOf(prefix) !== 0) return;
      if (v.pendingRxIds) v.pendingRxIds.clear();
      convMsgs.delete(k);
    });
    convDrafts.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convDrafts.delete(k); });
    convDraftVer.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convDraftVer.delete(k); });
    convReplyTo.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convReplyTo.delete(k); });
    convReplyVer.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) convReplyVer.delete(k); });
    clearStaged(prefix);
    dropExtRx(orgId);
    if (host && typeof host.dropWidgets === 'function') host.dropWidgets('org:' + orgId);
  }

  function findOrgConv(session, convId) {
    if (!session || !Array.isArray(session.convs)) return null;
    for (var i = 0; i < session.convs.length; i += 1) {
      if (session.convs[i].id === convId) return session.convs[i];
    }
    return null;
  }

  function fetchOrgMe(session, opts) {
    var allowConn = !!(opts && opts.allowConnecting);
    if (!session || signedOut || sessions.get(session.org && session.org.id) !== session) {
      return Promise.resolve({ ok: false, status: 0, data: null, stale: true });
    }
    if (session.status !== 'signed_in' && !(allowConn && session.status === 'connecting')) {
      return Promise.resolve({ ok: false, status: 0, data: null, stale: true });
    }
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var hGen = session.hydrateGen || 0;
    var sSeq = session.signInSeq || 0;
    var force = !!(opts && opts.force);
    var curFlight = session.meFlight;
    if (!force && curFlight && curFlight.authGen === myAuthGen && curFlight.workerGen === gen
        && curFlight.hydrateGen === hGen && curFlight.signInSeq === sSeq) {
      return curFlight.promise;
    }
    var entry = { authGen: myAuthGen, workerGen: gen, hydrateGen: hGen, signInSeq: sSeq, promise: null };
    entry.promise = workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/me', probe: true }).then(function (res) {
      if (session.meFlight === entry) session.meFlight = null;
      if (!isSessionCurrent(session, myAuthGen, gen) || (session.hydrateGen || 0) !== hGen || (session.signInSeq || 0) !== sSeq) {
        return { ok: false, status: 0, data: null, stale: true };
      }
      if (!res || !res.ok || !res.data) {
        if (res && res.status === 401) {
          handleSessionInvalidated(session, 'revoked', '');
        } else if (res && res.status === 403) {
          session.status = 'signed_out';
          scheduleRender();
        } else if (res && res.status === 0) {
          session.status = 'unreachable';
          session.errorMsg = 'Could not reach the remote server.';
          scheduleRender();
        }
        return { ok: false, status: res ? res.status : 0, data: res ? res.data : null, stale: false };
      }
      session.me = res.data;
      scheduleRender();
      return { ok: true, status: res.status || 200, data: res.data, stale: false };
    }).catch(function () {
      if (session.meFlight === entry) session.meFlight = null;
      if (!isSessionCurrent(session, myAuthGen, gen) || (session.hydrateGen || 0) !== hGen || (session.signInSeq || 0) !== sSeq) {
        return { ok: false, status: 0, data: null, stale: true };
      }
      return { ok: false, status: 0, data: null, stale: false };
    });
    session.meFlight = entry;
    return entry.promise;
  }

  function refreshOrgMe(session) {
    return fetchOrgMe(session).then(function (res) {
      return res && res.ok ? res.data : null;
    });
  }

  function applyReadWatermark(conv, cursor, prev, st) {
    if (!conv || !cursor) return;
    var lastId = Number(conv.last && conv.last.id) || 0;
    var serverCursor = Number(conv.last_read_message_id) || 0;
    var prevLastId = prev ? (Number(prev.last && prev.last.id) || 0) : 0;
    var prevConfirmed = prev ? (Number(prev._confirmedCursor) || 0) : 0;
    if (serverCursor < cursor && prev && prevConfirmed >= cursor && prevLastId >= lastId) {
      conv.unread_count = prev.unread_count;
      conv.unread_mention_count = prev.unread_mention_count;
      conv.first_unread_mention_id = prev.first_unread_mention_id;
      conv._confirmedCursor = prevConfirmed;
      if (prevLastId > lastId) conv.last = prev.last;
      cursor = Math.max(cursor, Number(prev.last_read_message_id) || 0);
    } else if (lastId <= cursor) {
      conv.unread_count = 0;
      conv.unread_quiet = false;
      conv.unread_mention_count = 0;
      conv.first_unread_mention_id = null;
    } else if (serverCursor < cursor) {
      var base = st && st.readWatermarkBase;
      var mentions = Number(conv.unread_mention_count) || 0;
      var firstMention = Number(conv.first_unread_mention_id) || 0;
      var lastMentionsMe = !!(conv.last && conv.last.mentions_me);
      if (base && base.floor === cursor && serverCursor === base.cursor) {
        conv.unread_count = Math.max(0, (Number(conv.unread_count) || 0) - base.unread);
        mentions = Math.max(0, mentions - base.mentions);
        conv.unread_mention_count = mentions;
        if (!mentions) {
          conv.first_unread_mention_id = null;
        } else if (!firstMention || firstMention <= cursor) {
          conv.first_unread_mention_id = lastMentionsMe ? lastId : null;
        }
      } else if (prev && (Number(prev.last_read_message_id) || 0) >= cursor && prevLastId >= lastId) {
        conv.unread_count = prev.unread_count;
        conv.unread_mention_count = prev.unread_mention_count;
        conv.first_unread_mention_id = prev.first_unread_mention_id;
        if (prevLastId > lastId) conv.last = prev.last;
      } else if (firstMention > 0 && firstMention <= cursor) {
        conv.unread_mention_count = lastMentionsMe ? 1 : 0;
        conv.first_unread_mention_id = lastMentionsMe ? lastId : null;
      }
      if (st && (st.readInFlightId || 0) > serverCursor) {
        st.needsPostReadRefresh = true;
      }
    }
    conv.last_read_message_id = Math.max(serverCursor, cursor);
  }

  function refreshOrgConversations(session) {
    if (!session || session.status !== 'signed_in' || signedOut) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var reqNum = (session.convReqSeq || 0) + 1;
    session.convReqSeq = reqNum;
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/conversations' }).then(function (res) {
      if (!res || !isSessionCurrent(session, myAuthGen, gen)) return;
      if (reqNum < (session.convAppliedSeq || 0)) return;
      if (res.ok && res.data && Array.isArray(res.data.conversations)) {
        session.convAppliedSeq = reqNum;
        if (!session.convReadFloors) session.convReadFloors = new Map();
        var prevById = new Map();
        if (Array.isArray(session.convs)) {
          session.convs.forEach(function (p) { if (p && p.id != null) prevById.set(p.id, p); });
        }
        var convs = res.data.conversations;
        convs.forEach(function (c) {
          var st = convMsgs.get(convKey(session.org.id, c.id));
          var prev = prevById.get(c.id) || null;
          var serverCursor = Number(c.last_read_message_id) || 0;
          var floor = Math.max(
            st ? (st.readInFlightId || 0) : 0,
            st ? (st.readAckedId || 0) : 0,
            session.convReadFloors.get(c.id) || 0
          );
          if (floor > serverCursor) {
            applyReadWatermark(c, floor, prev, st);
          } else {
            c._confirmedCursor = serverCursor;
            if (serverCursor > (session.convReadFloors.get(c.id) || 0)) {
              session.convReadFloors.set(c.id, serverCursor);
            }
            if (st && st.readWatermarkBase && serverCursor >= st.readWatermarkBase.floor) {
              st.readWatermarkBase = null;
            }
            if (st && st.needsPostReadRefresh && (st.readInFlightId || 0) <= serverCursor) {
              st.needsPostReadRefresh = false;
            }
          }
          if (st && serverCursor > (st.readAckedId || 0)) {
            st.readAckedId = serverCursor;
          }
        });
        session.convs = convs;
        // Task #356: members (and their faces) may have changed; frames hear only the ids they asked for.
        if (host && typeof host.widgetAvatars === 'function') host.widgetAvatars('org:' + session.org.id);
        scheduleRender();
      } else if (res.status === 0) {
        session.status = 'unreachable';
        scheduleRender();
      }
    }).catch(function () {});
  }

  function refreshOrgProjects(session) {
    if (!session || session.status !== 'signed_in' || signedOut) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/projects' }).then(function (res) {
      if (!res || !isSessionCurrent(session, myAuthGen, gen)) return;
      if (res.ok && res.data && Array.isArray(res.data.projects)) {
        session.projects = res.data.projects;
        scheduleRender();
      }
    }).catch(function () {});
  }

  function computeOrgStatesSig() {
    var parts = [signedOut ? '1' : '0', initialSyncDone ? '1' : '0'];
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (!s || !s.org) return;
      var caps = s.me && s.me.capabilities;
      var effStatus = (s.status === 'signed_in' && !s.me) ? 'connecting' : s.status;
      var wFlag = caps ? (caps.widget_v1 === true ? '1' : '0') : '-1';
      parts.push(String(id) + ':' + effStatus + ':' + (s.org.memo_name || '') + ':' + wFlag + ':' + (s.errorMsg || ''));
    });
    return parts.join('|');
  }

  function getOrgState(orgId) {
    var id = Number(orgId);
    if (signedOut) {
      return { ready: false, exists: false, status: 'signed_out', memoName: '', widgetSupported: null, canSilentReconnect: false, errorMsg: '' };
    }
    var s = id > 0 ? sessions.get(id) : null;
    if (!s || !s.org) {
      var readyMissing = initialSyncDone && !syncInFlight;
      return {
        ready: readyMissing,
        exists: false,
        status: readyMissing ? 'missing' : 'connecting',
        memoName: '',
        widgetSupported: null,
        canSilentReconnect: false,
        errorMsg: '',
      };
    }
    var caps = s.me && s.me.capabilities;
    var effStatus = (s.status === 'signed_in' && !s.me) ? 'connecting' : s.status;
    var canSilent = !s.org.token_locked && s.status !== 'locked' && s.status !== 'revoked' && s.status !== 'not_supported';
    return {
      ready: true,
      exists: true,
      status: effStatus,
      memoName: s.org.memo_name || hostDisplay(s.org.server_url),
      widgetSupported: caps ? (caps.widget_v1 === true) : null,
      canSilentReconnect: canSilent,
      errorMsg: s.errorMsg || '',
    };
  }

  function emitOrgState(orgId, statusOverride) {
    var oid = orgId != null ? Number(orgId) : null;
    var detail = {
      orgId: oid,
      status: statusOverride || (oid != null ? getOrgState(oid).status : null),
    };
    orgStateSubs.forEach(function (cb) {
      try { cb(detail); } catch (_e) { /* ignored */ }
    });
    if (typeof root.CustomEvent === 'function' && typeof root.dispatchEvent === 'function') {
      try { root.dispatchEvent(new root.CustomEvent('lyra:fed-org-state', { detail: detail })); } catch (_e) { /* ignored */ }
    }
  }

  function emitOrgStateIfChanged(changedOrgId) {
    var nextSig = computeOrgStatesSig();
    if (nextSig !== lastOrgStatesSig) {
      lastOrgStatesSig = nextSig;
      emitOrgState(changedOrgId);
    } else if (changedOrgId != null) {
      emitOrgState(changedOrgId);
    }
  }

  function subscribeOrgState(cb) {
    if (typeof cb !== 'function') return function () {};
    orgStateSubs.add(cb);
    return function () { orgStateSubs.delete(cb); };
  }

  function classifyReconnectFailure(session, fallbackReason, fallbackMsg) {
    if (!session || !session.org) {
      return { ok: false, reason: fallbackReason || 'missing_org', status: 'missing', message: fallbackMsg || 'This joined org is no longer saved.' };
    }
    var st = session.status;
    if (session.org.token_locked || st === 'locked') {
      return { ok: false, reason: 'locked', status: 'locked', message: session.errorMsg || 'Saved sign-in key mismatch on this Home server. Sign in again.' };
    }
    if (st === 'revoked') {
      return { ok: false, reason: 'revoked', status: 'revoked', message: session.errorMsg || 'Access to this joined org was revoked or your session expired.' };
    }
    if (st === 'not_supported') {
      return { ok: false, reason: 'not_supported', status: 'not_supported', message: session.errorMsg || 'This remote server does not support widgets.' };
    }
    if (st === 'unreachable') {
      return { ok: false, reason: fallbackReason || 'unreachable', status: 'unreachable', message: fallbackMsg || session.errorMsg || 'Could not reach the remote server.' };
    }
    return { ok: false, reason: fallbackReason || 'expired', status: st || 'signed_out', message: fallbackMsg || 'Sign in again in Joined orgs to reconnect.' };
  }

  function hydrateSignedInSession(session, openStream) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var sSeq = session.signInSeq || 0;
    var curH = session.hydrateFlight;
    if (curH && curH.authGen === myAuthGen && curH.workerGen === gen && curH.signInSeq === sSeq) {
      return curH.promise;
    }
    var hGen = (session.hydrateGen || 0) + 1;
    session.hydrateGen = hGen;
    session.status = 'signed_in';
    session.errorMsg = '';
    var flight = { authGen: myAuthGen, workerGen: gen, hydrateGen: hGen, signInSeq: sSeq, promise: null };
    flight.promise = Promise.all([
      fetchOrgMe(session),
      refreshOrgConversations(session),
      refreshOrgProjects(session),
    ]).then(function () {
      if (!isSessionCurrent(session, myAuthGen, gen) || (session.hydrateGen || 0) !== hGen || (session.signInSeq || 0) !== sSeq) return;
      if (openStream && session.status === 'signed_in' && session.workerNotify && !root.document.hidden) {
        session.sseOpen = true;
        session.workerNotify({ type: 'sse_open' });
      }
      if (session.status === 'signed_in') emitOrgStateIfChanged(session.org.id);
      scheduleRender();
    }).catch(function () {}).finally(function () {
      if (session.hydrateFlight === flight) session.hydrateFlight = null;
    });
    session.hydrateFlight = flight;
    return flight.promise;
  }

  function tryAutoUnlockSession(session) {
    if (!session || session.autoTried || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    session.autoTried = true;
    if (session.org.token_locked) {
      session.status = 'locked';
      session.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
      scheduleRender();
      return Promise.resolve();
    }
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var hasHomeSecret = (session.org.cred_kind === 'shell_token' && session.org.has_secret);
    if (hasHomeSecret) {
      session.status = 'connecting';
      session.errorMsg = '';
      scheduleRender();
    }
    function failAutoUnlock(err) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (err && err.code === 'federation_key_mismatch') {
        session.status = 'locked';
        session.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
      } else if (err && err.status === 0) {
        session.status = 'unreachable';
        session.errorMsg = 'Could not reach the remote server.';
      } else if (session.status === 'connecting') {
        session.status = 'signed_out';
      }
      scheduleRender();
    }
    var p = openVaultToken(session.org.id).then(function (vault) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (vault && vault.token) {
        session.status = 'connecting';
        session.errorMsg = '';
        session.expiresAt = vault.expiresAt || session.org.cred_expires_at || null;
        session.persistent = true;
        scheduleRender();
        return ensureOrgWorker(session).then(function () {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          return workerCall(session, { type: 'set_token', token: vault.token });
        }).then(function () {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          return hydrateSignedInSession(session, true);
        }).catch(failAutoUnlock);
      }
      if (hasHomeSecret) {
        return host.api('POST', '/api/v1/federation/saved-orgs/' + session.org.id + '/unlock', {}).then(function (uRes) {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          if (!uRes || !uRes.token) {
            session.status = 'signed_out';
            scheduleRender();
            return;
          }
          session.expiresAt = session.org.cred_expires_at || null;
          session.persistent = true;
          return ensureOrgWorker(session).then(function () {
            if (!isSessionCurrent(session, myAuthGen, gen)) return;
            return workerCall(session, { type: 'set_token', token: uRes.token });
          }).then(function () {
            if (!isSessionCurrent(session, myAuthGen, gen)) return;
            return hydrateSignedInSession(session, true);
          });
        }).catch(failAutoUnlock);
      }
      session.status = 'signed_out';
      scheduleRender();
    }).catch(failAutoUnlock).finally(function () {
      if (session.autoUnlockPromise === p) session.autoUnlockPromise = null;
    });
    session.autoUnlockPromise = p;
    return p;
  }

  // Task #401 Part 2: single-flight background reconnect bounded by timeoutMs (default 8s).
  // Never mutates expandedFormOrgId or pendingFocusPassOrgId.
  function silentReconnectOrg(orgId, opts) {
    var id = Number(orgId);
    if (!id || id <= 0) {
      return Promise.resolve({ ok: false, reason: 'missing_org', status: 'missing', message: 'This joined org is no longer saved.' });
    }
    if (signedOut) {
      return Promise.resolve({ ok: false, reason: 'cancelled', status: 'signed_out', message: 'Signed out.' });
    }
    var existingFlight = silentReconnectInflight.get(id);
    if (existingFlight) return existingFlight;

    var myAuthGen = authGen;
    var timeoutMs = (opts && typeof opts.timeoutMs === 'number' && opts.timeoutMs > 0) ? opts.timeoutMs : 8000;
    var timer = null;
    var timedOut = false;
    var ownerSession = null;
    var ownerSignInSeq = -1;

    function verifySignedIn(s) {
      if (signedOut || myAuthGen !== authGen || sessions.get(id) !== s) {
        return Promise.resolve({ ok: false, reason: 'cancelled', status: 'signed_out', message: 'Session changed.' });
      }
      if (ownerSignInSeq < 0) {
        ownerSession = s;
        ownerSignInSeq = s.signInSeq || 0;
      }
      var gen = s.workerGen;
      var readyP = (s.me && s.me.capabilities)
        ? Promise.resolve({ ok: true, data: s.me })
        : fetchOrgMe(s);
      return readyP.then(function (res) {
        if (timedOut || signedOut || !isSessionCurrent(s, myAuthGen, gen) || (s.signInSeq || 0) !== ownerSignInSeq) {
          return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
        }
        if (res && res.stale) {
          return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Session changed.' };
        }
        if (!res || !res.ok || !res.data) {
          if (res && res.status === 401) {
            return classifyReconnectFailure(s);
          }
          if (res && res.status === 403) {
            return classifyReconnectFailure(s, 'expired');
          }
          s.status = 'unreachable';
          s.errorMsg = 'Could not reach the remote server.';
          scheduleRender();
          return classifyReconnectFailure(s, 'unreachable');
        }
        if (s.status !== 'signed_in') {
          return { ok: false, reason: 'expired', status: s.status, message: 'Sign in again in Joined orgs to reconnect.' };
        }
        var caps = s.me && s.me.capabilities;
        if (caps && caps.widget_v1 !== true) {
          return { ok: false, reason: 'not_supported', status: 'not_supported', message: (s.org.memo_name || 'This org') + ' runs an older Lyra without widgets.' };
        }
        if (!root.document.hidden && !s.sseOpen && s.worker && s.workerNotify) {
          s.sseOpen = true;
          s.workerNotify({ type: 'sse_open' });
        }
        emitOrgStateIfChanged(id);
        return { ok: true, status: 'signed_in', orgName: s.org.memo_name || hostDisplay(s.org.server_url) };
      });
    }

    function waitForLatestSync(p) {
      return Promise.resolve(p).then(function () {
        if (timedOut || signedOut || myAuthGen !== authGen) return;
        if (syncInFlight) return waitForLatestSync(syncInFlight);
      });
    }

    var attempt = Promise.resolve().then(function () {
      var cur = sessions.get(id);
      var needsSync = !initialSyncDone || syncInFlight || !cur
        || (cur.status !== 'signed_in' && cur.status !== 'connecting'
            && !(cur.org && cur.org.cred_kind === 'shell_token' && cur.org.has_secret));
      if (needsSync) {
        return waitForLatestSync(syncSavedOrgsFromHome({ forceFresh: true }));
      }
      return null;
    }).then(function () {
      if (timedOut || signedOut || myAuthGen !== authGen) {
        return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
      }
      var s = sessions.get(id);
      if (!s || !s.org) {
        return { ok: false, reason: 'missing_org', status: 'missing', message: 'This joined org is no longer saved.' };
      }
      ownerSession = s;
      ownerSignInSeq = s.signInSeq || 0;
      if (s.status === 'signed_in') return verifySignedIn(s);
      if (s.org.token_locked || s.status === 'locked' || s.status === 'revoked' || s.status === 'not_supported') {
        return classifyReconnectFailure(s);
      }
      if (s.status === 'connecting' && s.autoUnlockPromise) {
        return s.autoUnlockPromise.then(function () {
          if (timedOut || signedOut || myAuthGen !== authGen || sessions.get(id) !== s || (s.signInSeq || 0) !== ownerSignInSeq) {
            return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
          }
          return s.status === 'signed_in' ? verifySignedIn(s) : classifyReconnectFailure(s);
        });
      }
      var hasHomeSecret = (s.org.cred_kind === 'shell_token' && s.org.has_secret);
      return openVaultToken(id).then(function (vault) {
        if (timedOut || signedOut || myAuthGen !== authGen || sessions.get(id) !== s || (s.signInSeq || 0) !== ownerSignInSeq) {
          return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
        }
        if ((vault && vault.token) || hasHomeSecret) {
          s.status = 'connecting';
          s.errorMsg = '';
          s.autoTried = false;
          scheduleRender();
          return tryAutoUnlockSession(s).then(function () {
            if (timedOut || signedOut || myAuthGen !== authGen || sessions.get(id) !== s || (s.signInSeq || 0) !== ownerSignInSeq) {
              return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
            }
            return s.status === 'signed_in' ? verifySignedIn(s) : classifyReconnectFailure(s);
          });
        }
        if (s.worker) {
          var gen = s.workerGen;
          s.status = 'connecting';
          s.errorMsg = '';
          scheduleRender();
          return fetchOrgMe(s, { allowConnecting: true }).then(function (res) {
            if (timedOut || signedOut || !isSessionCurrent(s, myAuthGen, gen) || (s.signInSeq || 0) !== ownerSignInSeq) {
              return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
            }
            if (res && res.ok && res.data) {
              return hydrateSignedInSession(s, true).then(function () {
                return verifySignedIn(s);
              });
            }
            if (res && res.status === 401) {
              return classifyReconnectFailure(s);
            }
            if (res && res.status === 403) {
              return classifyReconnectFailure(s, 'expired');
            }
            s.status = 'unreachable';
            s.errorMsg = 'Could not reach the remote server.';
            scheduleRender();
            return classifyReconnectFailure(s, 'unreachable');
          });
        }
        return classifyReconnectFailure(s, s.status === 'unreachable' ? 'unreachable' : 'expired');
      });
    }).catch(function () {
      if (timedOut || signedOut || myAuthGen !== authGen) {
        return { ok: false, reason: timedOut ? 'timeout' : 'cancelled', status: 'unreachable', message: 'Timed out connecting to the remote server.' };
      }
      var cur = sessions.get(id);
      if (cur && (!ownerSession || cur === ownerSession) && (ownerSignInSeq < 0 || (cur.signInSeq || 0) === ownerSignInSeq)
          && (cur.status === 'connecting' || (cur.status === 'signed_in' && !cur.me))) {
        cur.status = 'unreachable';
        cur.errorMsg = 'Could not reach the remote server.';
        scheduleRender();
      }
      return classifyReconnectFailure(cur, 'unreachable');
    });

    var timeoutPromise = new Promise(function (resolve) {
      timer = root.setTimeout(function () {
        timedOut = true;
        var cur = sessions.get(id);
        var sameAttempt = cur && myAuthGen === authGen && !signedOut
          && (!ownerSession || cur === ownerSession)
          && (ownerSignInSeq < 0 || (cur.signInSeq || 0) === ownerSignInSeq);
        if (sameAttempt && (cur.status === 'connecting' || (cur.status === 'signed_in' && !cur.me))) {
          terminateSessionWorker(cur);
          cur.status = 'unreachable';
          cur.errorMsg = 'Timed out connecting to the remote server.';
          scheduleRender();
        }
        resolve({ ok: false, reason: 'timeout', status: 'unreachable', message: 'Timed out connecting to the remote server.' });
      }, timeoutMs);
    });

    var race = Promise.race([attempt, timeoutPromise]).finally(function () {
      if (timer != null) { root.clearTimeout(timer); timer = null; }
      if (silentReconnectInflight.get(id) === race) silentReconnectInflight.delete(id);
    });
    silentReconnectInflight.set(id, race);
    return race;
  }

  function focusJoinedOrgCard(targetOrgId) {
    if (signedOut || !targetOrgId) return;
    var myAuthGen = authGen;
    root.requestAnimationFrame(function () {
      root.requestAnimationFrame(function () {
        if (myAuthGen !== authGen || signedOut) return;
        var box = root.document.getElementById('guest-joined-orgs');
        if (!box) return;
        var cardEl = box.querySelector('.fed-org-card[data-org-id="' + String(targetOrgId) + '"]');
        if (!cardEl) return;
        if (typeof cardEl.scrollIntoView === 'function') {
          try { cardEl.scrollIntoView({ block: 'nearest' }); } catch (_e) { /* ignored */ }
        }
        var target = cardEl.querySelector('.fed-retry-org-btn, .fed-signin-org-btn, .fed-pass-input, .fed-inline-submit');
        if (!target) {
          target = cardEl.querySelector('.fed-org-memo') || cardEl;
          if (target && !target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
        }
        if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
      });
    });
  }

  function openJoinedOrgs(orgId) {
    if (signedOut) return;
    var id = Number(orgId);
    pendingFocusCardOrgId = (id > 0) ? id : null;
    if (host && typeof host.setTab === 'function') host.setTab('guests', false);
    if (host && typeof host.setGuestsTab === 'function') host.setGuestsTab('orgs', { focus: false, openPanel: true });
    var box = root.document.getElementById('guest-joined-orgs');
    if (box && !box.hidden && pendingFocusCardOrgId != null && box.querySelector('.fed-org-card[data-org-id="' + String(pendingFocusCardOrgId) + '"]')) {
      focusJoinedOrgCard(pendingFocusCardOrgId);
    }
  }

  function retryConnectSavedOrg(session) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    session.status = 'connecting';
    session.errorMsg = '';
    inlineErrors.delete(session.org.id);
    scheduleRender();
    if (session.org.token_locked) {
      session.status = 'locked';
      session.errorMsg = 'Saved sign-in key mismatch on this Home server. Sign in again.';
      scheduleRender();
      return Promise.resolve();
    }
    return openVaultToken(session.org.id).then(function (vault) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if ((vault && vault.token) || (session.org.cred_kind === 'shell_token' && session.org.has_secret)) {
        session.autoTried = false;
        return tryAutoUnlockSession(session);
      }
      if (session.worker) {
        return fetchOrgMe(session, { allowConnecting: true }).then(function (res) {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          if (res && res.ok) return hydrateSignedInSession(session, true);
          if (res && res.status === 0) {
            if (!res.stale) {
              session.status = 'unreachable';
              session.errorMsg = 'Could not reach the remote server.';
              scheduleRender();
            }
            return;
          }
          session.status = 'signed_out';
          expandedFormOrgId = session.org.id;
          pendingFocusPassOrgId = session.org.id;
          scheduleRender();
        });
      }
      session.status = 'signed_out';
      expandedFormOrgId = session.org.id;
      pendingFocusPassOrgId = session.org.id;
      scheduleRender();
    }).catch(function () {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      session.status = 'unreachable';
      session.errorMsg = 'Could not reach the remote server.';
      scheduleRender();
    });
  }

  function syncSavedOrgsFromHome(opts) {
    if (signedOut || !host || !host.api) return Promise.resolve();
    var forceFresh = !!(opts && opts.forceFresh);
    if (syncInFlight && !forceFresh) return syncInFlight;
    if (forceFresh && syncAbort) {
      try { syncAbort.abort(); } catch (_e) {}
      syncAbort = null;
    }
    var myAuthGen = authGen;
    var mySyncSeq = ++syncSeq;
    var ac = typeof AbortController === 'function' ? new AbortController() : null;
    syncAbort = ac;
    var req = host.api('GET', '/api/v1/federation/saved-orgs', undefined, {}, ac ? { signal: ac.signal } : {}).then(function (res) {
      if (syncInFlight === req) { syncInFlight = null; syncAbort = null; }
      if (myAuthGen !== authGen || signedOut) return;
      if (mySyncSeq !== syncSeq) return (syncInFlight && syncInFlight !== req) ? syncInFlight : undefined;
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
            existing.cleanupError = '';
            existing.errorMsg = '';
          }
        } else {
          var st = org.token_locked ? 'locked' : 'signed_out';
          var created = {
            org: org,
            status: st,
            errorMsg: org.token_locked ? 'Saved sign-in key mismatch on this Home server. Sign in again.' : '',
            cleanupPending: false,
            cleanupError: '',
            cleanupBusy: false,
            sessionInstanceId: ++sessionSeq,
            signInSeq: 0,
            hydrateGen: 0,
            meFlight: null,
            hydrateFlight: null,
            convReqSeq: 0,
            convAppliedSeq: 0,
            convReadFloors: new Map(),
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
          if (s.convReadFloors) s.convReadFloors.clear();
          deleteVaultToken(id);
          if (lightboxOrgId === id) closeLightbox(false);
          if (activeThread && activeThread.orgId === id) dropRemoteThread();
          sessions.delete(id);
        }
      });
      savedOrgsOrder = nextIds;
      initialSyncDone = true;
      emitOrgStateIfChanged();
      scheduleRender();
    }).catch(function () {
      if (syncInFlight === req) { syncInFlight = null; syncAbort = null; }
      if (myAuthGen !== authGen || signedOut) return;
      if (mySyncSeq !== syncSeq) return (syncInFlight && syncInFlight !== req) ? syncInFlight : undefined;
      initialSyncDone = true;
      emitOrgStateIfChanged();
    });
    syncInFlight = req;
    return req;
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
    if (signedOut) return;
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
    var myAuthGen = authGen;
    spawnWorkerForOrigin(workerUrl, origin, null).then(function (h) {
      if (myAuthGen !== authGen || signedOut) {
        if (h && h.worker) { try { h.worker.terminate(); } catch (_e) {} }
        return null;
      }
      tempHandle = h;
      pendingJoinHandles.add(h);
      return h.call({
        type: 'login',
        username: username,
        password: password,
        remember: rememberBrowser || saveServer,
        returnToken: true,
      });
    }).then(function (loginRes) {
      if (tempHandle) {
        pendingJoinHandles.delete(tempHandle);
        try { tempHandle.worker.terminate(); } catch (_e) {}
        tempHandle = null;
      }
      if (!loginRes || myAuthGen !== authGen || signedOut) return;
      if (!loginRes.ok || !loginRes.data || !loginRes.data.token) {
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
        if (myAuthGen !== authGen || signedOut) return;
        var org = saveRes && saveRes.org;
        if (!org) throw new Error('Failed to save org metadata');
        var existing = sessions.get(org.id);
        if (existing) {
          terminateSessionWorker(existing);
          retireReplacedSession(org.id);
        }
        var session = {
          org: org,
          status: 'signed_in',
          errorMsg: '',
          cleanupPending: false,
          cleanupError: '',
          cleanupBusy: false,
          sessionInstanceId: ++sessionSeq,
          signInSeq: 0,
          hydrateGen: 0,
          meFlight: null,
          hydrateFlight: null,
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
        inlineSignInPrefs.delete(org.id);
        inlineSignInDrafts.delete(org.id);
        inlineDraftVer.delete(org.id);
        pendingClearPass.delete(org.id);
        if (!savedOrgsOrder.includes(org.id)) savedOrgsOrder.push(org.id);
        var pVault = rememberBrowser ? sealVaultToken(org.id, tok, d.expires_at) : deleteVaultToken(org.id);
        return Promise.all([
          pVault,
          ensureOrgWorker(session).then(function () {
            if (!isSessionCurrent(session, myAuthGen)) return;
            return workerCall(session, { type: 'set_token', token: tok });
          }),
        ]).then(function () {
          if (!isSessionCurrent(session, myAuthGen)) {
            terminateSessionWorker(session);
            return;
          }
          return hydrateSignedInSession(session, true);
        }).then(function () {
          if (!isSessionCurrent(session, myAuthGen)) return;
          broadcastInvalidate('orgs');
          if (host && host.toast) host.toast('Joined ' + org.memo_name + '.', 'ok');
          onDone(true);
        });
      });
    }).catch(function (err) {
      if (tempHandle) {
        pendingJoinHandles.delete(tempHandle);
        try { tempHandle.worker.terminate(); } catch (_e) {}
        tempHandle = null;
      }
      if (myAuthGen !== authGen || signedOut) return;
      joinErrorText = (err && err.message) || 'Failed to join remote org.';
      onDone(false);
    });
  }

  function signInSavedOrg(session, password, rememberBrowser, saveServer, onDone) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return;
    if (!password) {
      inlineErrors.set(session.org.id, 'Enter your password.');
      if (onDone) onDone('Enter your password.');
      scheduleRender();
      return;
    }
    var orgId = session.org.id;
    var prevStatus = session.status === 'locked' ? 'locked' : 'signed_out';
    var prevErrorMsg = prevStatus === 'locked' ? (session.errorMsg || '') : '';
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var submitSeq = (session.signInSeq = (session.signInSeq || 0) + 1);
    var submittedDraftVer = inlineDraftVer.get(orgId) || 0;
    inlineSignInPrefs.set(orgId, { remember: !!rememberBrowser, saveServer: !!saveServer });
    inlineErrors.delete(orgId);
    session.status = 'connecting';
    session.errorMsg = '';
    scheduleRender();
    function applyRetryableFailure(errMsg) {
      var draftChanged = (inlineDraftVer.get(orgId) || 0) !== submittedDraftVer;
      session.status = prevStatus;
      session.errorMsg = prevErrorMsg;
      if (!draftChanged) {
        inlineSignInDrafts.delete(orgId);
        pendingClearPass.set(orgId, { submittedValue: password, draftVer: submittedDraftVer });
      } else {
        pendingClearPass.delete(orgId);
      }
      inlineErrors.set(orgId, errMsg);
      expandedFormOrgId = orgId;
      dismissedLockedOrgIds.delete(orgId);
      pendingFocusPassOrgId = orgId;
      if (onDone) onDone(errMsg);
      scheduleRender();
    }
    ensureOrgWorker(session).then(function () {
      if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return null;
      return workerCall(session, {
        type: 'login',
        username: session.org.username,
        password: password,
        remember: rememberBrowser || saveServer,
        returnToken: true,
      });
    }).then(function (loginRes) {
      if (!loginRes || !isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
      if (!loginRes.ok || !loginRes.data || !loginRes.data.token) {
        var info = friendlyAuthError(loginRes ? loginRes.status : 0, loginRes ? loginRes.data : null);
        if (loginRes && loginRes.status === 401) {
          applyRetryableFailure(info.message);
        } else if (info.statusKind === 'not_supported' || info.statusKind === 'revoked' || info.statusKind === 'unreachable') {
          session.status = info.statusKind;
          session.errorMsg = info.message;
          inlineSignInDrafts.delete(orgId);
          inlineDraftVer.delete(orgId);
          pendingClearPass.delete(orgId);
          inlineErrors.delete(orgId);
          if (expandedFormOrgId === orgId) expandedFormOrgId = null;
          if (onDone) onDone(info.message);
          scheduleRender();
        } else {
          applyRetryableFailure(info.message);
        }
        return;
      }
      var d = loginRes.data;
      var patchPayload = saveServer ? {
        cred_kind: 'shell_token',
        token: d.token,
        cred_expires_at: d.expires_at,
      } : { cred_kind: 'none' };
      return host.api('PATCH', '/api/v1/federation/saved-orgs/' + orgId, patchPayload).then(function (pRes) {
        if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
        if (pRes && pRes.org) session.org = pRes.org;
        session.cleanupPending = false;
        session.cleanupError = '';
        session.cleanupBusy = false;
        session.errorMsg = '';
        inlineErrors.delete(orgId);
        inlineSignInPrefs.delete(orgId);
        inlineSignInDrafts.delete(orgId);
        inlineDraftVer.delete(orgId);
        pendingClearPass.delete(orgId);
        dismissedLockedOrgIds.delete(orgId);
        session.expiresAt = d.expires_at || null;
        session.persistent = !!(rememberBrowser || saveServer);
        session.me = Object.assign({}, d.user, { org_name: d.org_name, capabilities: d.capabilities });
        return (rememberBrowser ? sealVaultToken(orgId, d.token, d.expires_at) : deleteVaultToken(orgId)).then(function () {
          if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
          return hydrateSignedInSession(session, true);
        }).then(function () {
          if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
          expandedFormOrgId = null;
          broadcastInvalidate('orgs', orgId);
          if (host && host.toast) host.toast('Signed in to ' + session.org.memo_name + '.', 'ok');
          if (onDone) onDone('');
        });
      }, function (patchErr) {
        if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
        if (session.worker) workerCall(session, { type: 'clear_token' }).catch(function () {});
        var patchMsg = (patchErr && patchErr.message) || 'Failed to update saved sign-in preference.';
        applyRetryableFailure(patchMsg);
      });
    }).catch(function (err) {
      if (!isSessionCurrent(session, myAuthGen, gen) || session.signInSeq !== submitSeq) return;
      var msg = (err && err.message) || 'Sign-in failed.';
      applyRetryableFailure(msg);
    });
  }

  function clearHomeQuickSignIn(session) {
    var myAuthGen = authGen;
    return host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { cred_kind: 'none' }).then(function (r) {
      if (myAuthGen === authGen && !signedOut && sessions.get(session.org.id) === session) {
        if (r && r.org) session.org = r.org;
        session.cleanupPending = false;
      }
      return { ok: true };
    }, function (err) {
      if (myAuthGen === authGen && !signedOut && sessions.get(session.org.id) === session) {
        session.cleanupPending = true;
      }
      return { ok: false, message: (err && err.message) || 'Failed to clear saved quick sign-in on Home.' };
    });
  }

  function retryClearHomeQuickSignIn(session) {
    if (!session || !session.org || session.cleanupBusy || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    session.cleanupBusy = true;
    scheduleRender();
    return clearHomeQuickSignIn(session).then(function (res) {
      if (myAuthGen !== authGen || signedOut || sessions.get(session.org.id) !== session) return;
      session.cleanupBusy = false;
      if (res.ok) {
        session.cleanupError = '';
        session.errorMsg = '';
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Cleared saved quick sign-in for ' + session.org.memo_name + '.', 'ok');
      } else {
        session.cleanupError = 'Signed out locally, but failed to clear saved quick sign-in on Home: ' + res.message;
        session.errorMsg = session.cleanupError;
        scheduleRender();
        if (host && host.toast) host.toast('Failed to clear saved quick sign-in on Home.', 'bad');
      }
    });
  }

  function signOutSavedOrg(session) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var pLogout = session.worker
      ? workerCall(session, { type: 'logout' }).catch(function () {})
      : Promise.resolve();
    var needHomeClear = !!(session.org.cred_kind === 'shell_token' || session.org.token_locked || session.org.has_secret || session.cleanupPending);
    var pHome = needHomeClear ? clearHomeQuickSignIn(session) : Promise.resolve({ ok: true });
    return Promise.all([pLogout, pHome, deleteVaultToken(session.org.id)]).then(function (results) {
      var homeRes = results[1];
      terminateSessionWorker(session);
      if (myAuthGen !== authGen || signedOut || sessions.get(session.org.id) !== session) return;
      revokeMediaForOrg(session.org.id);
      clearConvCacheForOrg(session.org.id);
      session.convReqSeq = 0;
      session.convAppliedSeq = 0;
      if (session.convReadFloors) session.convReadFloors.clear();
      session.status = 'signed_out';
      session.me = null;
      session.convs = [];
      session.projects = [];
      session.expiresAt = null;
      session.persistent = false;
      inlineSignInPrefs.delete(session.org.id);
      inlineSignInDrafts.delete(session.org.id);
      inlineDraftVer.delete(session.org.id);
      pendingClearPass.delete(session.org.id);
      if (lightboxOrgId === session.org.id) closeLightbox(false);
      if (activeThread && activeThread.orgId === session.org.id) dropRemoteThread();
      if (homeRes && !homeRes.ok) {
        session.cleanupPending = true;
        session.cleanupError = 'Signed out locally, but failed to clear saved quick sign-in on Home: ' + homeRes.message;
        session.cleanupBusy = false;
        session.errorMsg = session.cleanupError;
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Signed out locally, but failed to clear saved quick sign-in on Home.', 'bad');
      } else {
        session.cleanupPending = false;
        session.cleanupError = '';
        session.cleanupBusy = false;
        session.errorMsg = '';
        broadcastInvalidate('orgs', session.org.id);
        scheduleRender();
        if (host && host.toast) host.toast('Signed out of ' + session.org.memo_name + '.');
      }
    }).catch(function () { terminateSessionWorker(session); });
  }

  function removeSavedOrg(session) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var orgId = session.org.id;
    var pLogout = session.worker
      ? workerCall(session, { type: 'logout' }).catch(function () {})
      : Promise.resolve();
    return pLogout.finally(function () {
      terminateSessionWorker(session);
      revokeMediaForOrg(orgId);
      clearConvCacheForOrg(orgId);
      if (session.convReadFloors) session.convReadFloors.clear();
      if (lightboxOrgId === orgId) closeLightbox(false);
      return deleteVaultToken(orgId);
    }).then(function () {
      if (myAuthGen !== authGen || signedOut) return null;
      return host.api('DELETE', '/api/v1/federation/saved-orgs/' + orgId);
    }).then(function (delRes) {
      if (delRes == null || myAuthGen !== authGen || signedOut) return;
      sessions.delete(orgId);
      inlineSignInPrefs.delete(orgId);
      inlineSignInDrafts.delete(orgId);
      inlineDraftVer.delete(orgId);
      pendingClearPass.delete(orgId);
      savedOrgsOrder = savedOrgsOrder.filter(function (id) { return id !== orgId; });
      if (extExpandedProjects.delete(String(orgId))) saveExtExpandedProjects();
      extTaskPages.forEach(function (_v, k) {
        if (k.indexOf(String(orgId) + ':') === 0) extTaskPages.delete(k);
      });
      if (activeJoinedProject && activeJoinedProject.orgId === orgId) {
        activeJoinedProject = null;
        joinedProjectView = 'list';
      }
      if (activeThread && activeThread.orgId === orgId) dropRemoteThread();
      removeConfirmOrgId = null;
      broadcastInvalidate('orgs', orgId);
      scheduleRender();
      if (host && host.toast) host.toast('Removed joined org.');
    }).catch(function (err) {
      if (myAuthGen !== authGen || signedOut) return;
      if (host && host.toast) host.toast((err && err.message) || 'Failed to remove org.', 'bad');
    });
  }

  function patchOrgMemo(session, nextMemo) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var clean = String(nextMemo || '').trim();
    if (!clean) return Promise.reject(new Error('Memo name cannot be empty.'));
    return host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { memo_name: clean }).then(function (res) {
      if (myAuthGen !== authGen || signedOut || sessions.get(session.org.id) !== session) return;
      if (res && res.org) session.org = res.org;
      editMemoOrgId = null;
      editMemoDraft = '';
      broadcastInvalidate('orgs', session.org.id);
      scheduleRender();
      if (host && host.toast) host.toast('Updated memo name.', 'ok');
    });
  }

  function toggleOrgSidebarCollapsed(session) {
    if (!session || !session.org || signedOut || sessions.get(session.org.id) !== session) return;
    var myAuthGen = authGen;
    var nextVal = !session.org.collapsed;
    session.org.collapsed = nextVal;
    scheduleRender();
    host.api('PATCH', '/api/v1/federation/saved-orgs/' + session.org.id, { collapsed: nextVal }).then(function (res) {
      if (myAuthGen !== authGen || signedOut || sessions.get(session.org.id) !== session) return;
      if (res && res.org) session.org = res.org;
      broadcastInvalidate('orgs', session.org.id);
    }).catch(function () {});
  }

  // --- Org Card Status Pill Logic ---
  function orgStatusInfo(session) {
    var st = session.status;
    if (st === 'signed_in') {
      if (session.persistent && session.expiresAt) {
        var nowSec = Math.floor(Date.now() / 1000);
        var rem = session.expiresAt - nowSec;
        if (rem > 0 && rem <= LAST_DAYS_WARN_SEC) {
          var days = Math.max(1, Math.ceil(rem / 86400));
          return { cls: 'warn', text: 'Expires in ' + days + (days === 1 ? ' day' : ' days') };
        }
      }
      return { cls: 'ok', text: 'Connected' };
    }
    if (st === 'connecting') return { cls: 'info', text: 'Connecting\u2026' };
    if (session.cleanupPending) return { cls: 'bad', text: 'Cleanup failed' };
    if (st === 'unreachable') return { cls: 'warn', text: 'Unreachable' };
    if (st === 'revoked') return { cls: 'bad', text: 'Access revoked' };
    if (st === 'not_supported') return { cls: 'bad', text: 'Not supported' };
    if (st === 'locked') return { cls: 'warn', text: 'Sign in again' };
    return { cls: '', text: 'Signed out' };
  }

  // --- Render: Joined Orgs Panel (#guest-joined-orgs) ---
  function buildJoinFormSection() {
    var sec = el('section', { class: 'admin-section fed-join-sec', id: 'fed-join-sec' },
      el('h2', { class: 'pane-title', text: 'Join another Lyra org' }),
      el('p', { class: 'lede muted', text: 'Connect directly from your browser as a guest on another Lyra server. External messages and files never pass through your Home server.' })
    );
    var urlIn = el('input', { type: 'url', name: 'server_url', placeholder: 'https://...', autocomplete: 'url', spellcheck: 'false' });
    var userIn = el('input', { type: 'text', name: 'username', placeholder: 'Guest username', autocomplete: 'username', spellcheck: 'false' });
    var passIn = el('input', { type: 'password', name: 'password', placeholder: 'Guest password', autocomplete: 'current-password' });
    var memoIn = el('input', { type: 'text', name: 'memo_name', placeholder: 'Optional nickname shown on Home', maxlength: '80' });
    var remChk = el('input', { type: 'checkbox', checked: true });
    var saveChk = el('input', { type: 'checkbox', checked: false });
    var errEl = el('p', { class: 'error', role: 'alert', hidden: !joinErrorText, text: joinErrorText });
    var submitBtn = el('button', { type: 'submit', class: 'primary solid ctl-face', text: 'Join org' });
    var cancelBtn = el('button', {
      type: 'button',
      class: 'quiet fed-join-cancel-btn ctl-face',
      text: 'Cancel',
      hidden: !savedOrgsOrder.length,
      onclick: function () {
        var clickAuthGen = authGen;
        joinFormOpen = false;
        joinErrorText = '';
        passIn.value = '';
        errEl.textContent = '';
        errEl.hidden = true;
        scheduleRender();
        root.requestAnimationFrame(function () {
          if (clickAuthGen !== authGen || signedOut) return;
          root.document.querySelector('#guest-joined-orgs .fed-toggle-join-btn')?.focus();
        });
      },
    });

    var form = el('form', { class: 'fed-join-form', id: 'fed-join-form', novalidate: true },
      el('div', { class: 'fed-form-grid' },
        el('label', null, el('span', { text: 'Remote server URL (HTTPS)' }), urlIn),
        el('label', null, el('span', { text: 'Guest username' }), userIn),
        el('label', null, el('span', { text: 'Guest password' }), passIn),
        el('label', null, el('span', { text: 'Memo name (optional)' }), memoIn)
      ),
      el('div', { class: 'fed-check-stack' },
        el('label', { class: 'check' }, remChk, el('span', { text: 'Stay signed in for 90 days' })),
        el('label', { class: 'check' }, saveChk, el('span', { text: 'Save quick sign-in on this server' }))
      ),
      el('p', { class: 'fed-hint', text: 'Stores an encrypted, revocable session token, never your password.' }),
      errEl,
      el('div', { class: 'fed-form-actions' }, submitBtn, cancelBtn)
    );

    form.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && savedOrgsOrder.length) {
        ev.preventDefault();
        cancelBtn.click();
      }
    });

    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var formAuthGen = authGen;
      submitBtn.disabled = true;
      joinNewOrg({
        serverUrl: urlIn.value,
        username: userIn.value,
        password: passIn.value,
        memo: memoIn.value,
        rememberBrowser: remChk.checked,
        saveServer: saveChk.checked,
      }, function (ok) {
        if (formAuthGen !== authGen || signedOut) return;
        submitBtn.disabled = false;
        passIn.value = '';
        if (ok) {
          urlIn.value = '';
          userIn.value = '';
          memoIn.value = '';
          joinErrorText = '';
          joinFormOpen = false;
          errEl.hidden = true;
          errEl.textContent = '';
        } else {
          errEl.textContent = joinErrorText;
          errEl.hidden = !joinErrorText;
          scheduleRender();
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
      var myAuthGen = authGen;
      var gen = session.workerGen;
      avatarEditNotice = { orgId: session.org.id, text: 'Saving...', error: '' };
      errEl.hidden = true;
      statusEl.textContent = avatarEditNotice.text;
      workerCall(session, {
        type: 'request',
        method: 'PATCH',
        path: '/api/v1/me/avatar',
        body: { icon: nextIcon, color: nextColor, image: null },
      }).then(function (res) {
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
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
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          statusEl.textContent = avatarEditNotice.text;
          if (host && host.toast) host.toast('Updated remote avatar on ' + session.org.memo_name + '.', 'ok');
        });
      }).catch(function () {
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
        var msg = 'Avatar update failed.';
        avatarEditNotice = { orgId: session.org.id, text: '', error: msg };
        errEl.textContent = msg;
        errEl.hidden = false;
        statusEl.textContent = '';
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
        class: 'fed-icon-btn ctl-face',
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
      var myAuthGen = authGen;
      var gen = session.workerGen;
      errEl.hidden = true;
      statusEl.textContent = 'Uploading...';
      f.arrayBuffer().then(function (buf) {
        if (!isSessionCurrent(session, myAuthGen, gen)) return null;
        return workerCall(session, {
          type: 'request',
          method: 'POST',
          path: '/api/v1/me/avatar',
          rawBody: buf,
          contentType: f.type || 'image/png',
        }, [buf]);
      }).then(function (res) {
        fileIn.value = '';
        if (!res || !isSessionCurrent(session, myAuthGen, gen)) return;
        if (!res.ok) {
          var upErr = (res && res.data && res.data.message) || 'Picture upload failed.';
          avatarEditNotice = { orgId: session.org.id, text: '', error: upErr };
          errEl.textContent = upErr;
          errEl.hidden = false;
          statusEl.textContent = '';
          return;
        }
        avatarEditNotice = { orgId: session.org.id, text: 'Picture saved.', error: '' };
        return refreshOrgMe(session).then(function () {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          statusEl.textContent = 'Picture saved.';
          if (host && host.toast) host.toast('Uploaded remote avatar picture.', 'ok');
        });
      }).catch(function () {
        fileIn.value = '';
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
        var upErr = 'Picture upload failed.';
        avatarEditNotice = { orgId: session.org.id, text: '', error: upErr };
        errEl.textContent = upErr;
        errEl.hidden = false;
        statusEl.textContent = '';
      });
    });

    var uploadBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Upload image', onclick: function () { fileIn.click(); } });
    var closeBtn = el('button', { type: 'button', class: 'quiet ctl-face', text: 'Done', onclick: function () { avatarEditOrgId = null; scheduleRender(); } });

    wrap.append(
      swatchesRow,
      iconsRow,
      el('div', { class: 'fed-form-actions' }, uploadBtn, closeBtn, statusEl),
      fileIn,
      errEl
    );
    return wrap;
  }

  function orgCardIsFormOpen(session) {
    var id = session.org.id;
    return (session.status === 'signed_out' && expandedFormOrgId === id)
      || (session.status === 'locked' && !dismissedLockedOrgIds.has(id));
  }

  function orgCardRenderKey(session) {
    var org = session.org;
    var chip = orgStatusInfo(session);
    return JSON.stringify([
      authGen, session.sessionInstanceId || 0,
      org.memo_name, org.server_url, org.username, org.cred_kind, org.token_locked,
      session.status, chip.cls, chip.text, session.errorMsg || '', session.cleanupError || '',
      inlineErrors.get(org.id) || '',
      !!session.cleanupPending, !!session.cleanupBusy,
      editMemoOrgId === org.id, avatarEditOrgId === org.id,
      avatarEditNotice.orgId === org.id ? avatarEditNotice : null,
      removeConfirmOrgId === org.id,
      orgCardIsFormOpen(session),
      session.me ? [session.me.id, session.me.org_name, session.me.avatar] : null,
    ]);
  }

  function buildOrgCard(session) {
    var org = session.org;
    var st = session.status;
    var chip = orgStatusInfo(session);
    var isFormOpen = orgCardIsFormOpen(session);
    var card = el('article', {
      class: 'fed-org-card',
      'data-org-id': String(org.id),
      'aria-busy': st === 'connecting' ? 'true' : null,
    });
    card.dataset.orgRenderState = orgCardRenderKey(session);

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
      var memoForm = el('form', { class: 'fed-org-inline-form fed-memo-form' },
        memoEditIn,
        el('div', { class: 'fed-form-actions' },
          el('button', { type: 'submit', class: 'primary ctl-face', text: 'Save' }),
          el('button', {
            type: 'button',
            class: 'quiet ctl-face',
            text: 'Cancel',
            onclick: function () { editMemoOrgId = null; editMemoDraft = ''; scheduleRender(); },
          })
        ),
        memoErr
      );
      memoForm.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var formAuthGen = authGen;
        patchOrgMemo(session, memoEditIn.value).catch(function (err) {
          if (formAuthGen !== authGen || signedOut) return;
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
      class: 'icon-btn fed-edit-memo-btn ctl-face is-icon',
      'aria-label': 'Rename ' + org.memo_name,
      'data-tip': 'Rename memo',
      onclick: function () { editMemoOrgId = org.id; editMemoDraft = org.memo_name; scheduleRender(); },
    }, pencilSvg());
    var pillClass = 'pill fed-org-status' + (chip.cls ? ' ' + chip.cls : '');
    var statusPill = el('span', { class: pillClass, text: chip.text });
    titleRow.append(el('span', { class: 'fed-org-memo', text: org.memo_name }), pencilBtn, statusPill);

    var remoteAv = st === 'signed_in' && session.me
      ? buildRemoteAvatar(session, { id: session.me.id, display_name: session.me.name || org.username, handle: org.username, avatar: session.me.avatar }, true)
      : null;

    var stateNote = null;
    if (st === 'locked') {
      stateNote = el('p', { class: 'fed-hint', text: 'Saved quick sign-in couldn\u2019t be unlocked on this server. Enter the password to restore it.' });
    } else if (st === 'unreachable') {
      stateNote = el('p', { class: 'fed-hint', text: session.errorMsg || 'Could not reach the remote server.' });
    } else if (st === 'revoked' || st === 'not_supported') {
      stateNote = el('p', { class: 'fed-hint fed-org-reason', text: session.errorMsg || (st === 'revoked' ? 'Access revoked on this remote server.' : 'Remote server does not support Joined orgs.') });
    }

    var mainCol = el('div', { class: 'fed-org-card-main' },
      titleRow,
      el('div', { class: 'fed-org-meta-row' },
        remoteAv,
        el('span', { class: 'fed-org-host', text: hostDisplay(org.server_url) + ' · as ' + org.username }),
        session.me && session.me.org_name && session.me.org_name !== org.memo_name
          ? el('span', { class: 'muted fed-org-host', text: '(' + session.me.org_name + ')' })
          : null
      ),
      stateNote,
      session.cleanupPending && (session.cleanupError || session.errorMsg)
        ? el('p', { class: 'error', role: 'alert', text: session.cleanupError || session.errorMsg })
        : null
    );

    card.append(el('div', { class: 'fed-org-card-top' }, badge, mainCol));

    if (st === 'signed_in' && avatarEditOrgId === org.id) {
      card.append(buildRemoteAvatarEditor(session));
    }

    if (isFormOpen) {
      var inlineErrMsg = inlineErrors.get(org.id) || '';
      var prefs = inlineSignInPrefs.get(org.id) || {
        remember: true,
        saveServer: org.cred_kind === 'shell_token',
      };
      var passIn = el('input', {
        type: 'password',
        class: 'fed-pass-input',
        placeholder: 'Password for ' + org.username,
        autocomplete: 'current-password',
        value: inlineSignInDrafts.get(org.id) || '',
      });
      passIn.addEventListener('input', function () {
        inlineDraftVer.set(org.id, (inlineDraftVer.get(org.id) || 0) + 1);
        inlineSignInDrafts.set(org.id, passIn.value);
      });
      var remChk = el('input', { type: 'checkbox', checked: prefs.remember });
      var saveChk = el('input', { type: 'checkbox', checked: prefs.saveServer });
      function syncInlinePrefs() {
        inlineSignInPrefs.set(org.id, { remember: remChk.checked, saveServer: saveChk.checked });
      }
      remChk.addEventListener('change', syncInlinePrefs);
      saveChk.addEventListener('change', syncInlinePrefs);
      var signErr = el('p', { class: 'error fed-inline-error', role: 'alert', hidden: !inlineErrMsg, text: inlineErrMsg });
      var signBtn = el('button', { type: 'submit', class: 'primary solid fed-inline-submit ctl-face', text: 'Sign in' });
      function cancelInlineSignIn() {
        var clickAuthGen = authGen;
        inlineErrors.delete(org.id);
        inlineSignInPrefs.delete(org.id);
        inlineSignInDrafts.delete(org.id);
        inlineDraftVer.delete(org.id);
        pendingClearPass.delete(org.id);
        passIn.value = '';
        if (st === 'locked') dismissedLockedOrgIds.add(org.id);
        if (expandedFormOrgId === org.id) expandedFormOrgId = null;
        scheduleRender();
        root.requestAnimationFrame(function () {
          if (clickAuthGen !== authGen || signedOut) return;
          var cardEl = root.document.querySelector('.fed-org-card[data-org-id="' + org.id + '"] .fed-signin-org-btn');
          if (cardEl) cardEl.focus({ preventScroll: true });
        });
      }
      var cancelSignBtn = el('button', {
        type: 'button',
        class: 'quiet fed-inline-cancel ctl-face',
        text: 'Cancel',
        onclick: cancelInlineSignIn,
      });
      var signForm = el('form', { class: 'fed-org-inline-form', novalidate: true },
        el('div', { class: 'fed-pass-field' }, passIn, signErr),
        el('div', { class: 'fed-check-stack' },
          el('label', { class: 'check' }, remChk, el('span', { text: 'Stay signed in for 90 days' })),
          el('label', { class: 'check' }, saveChk, el('span', { text: 'Save quick sign-in on this server' }))
        ),
        el('p', { class: 'fed-hint', text: 'Stores an encrypted, revocable session token, never your password.' }),
        el('div', { class: 'fed-form-actions' }, signBtn, cancelSignBtn)
      );
      signForm.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          cancelInlineSignIn();
        }
      });
      signForm.addEventListener('submit', function (ev) {
        ev.preventDefault();
        if (!passIn.value) {
          inlineErrors.set(org.id, 'Enter your password.');
          signErr.textContent = 'Enter your password.';
          signErr.hidden = false;
          passIn.focus({ preventScroll: true });
          return;
        }
        syncInlinePrefs();
        signInSavedOrg(session, passIn.value, remChk.checked, saveChk.checked);
      });
      card.append(signForm);
      if (pendingFocusPassOrgId === org.id) {
        pendingFocusPassOrgId = null;
        var focusAuthGen = authGen;
        root.requestAnimationFrame(function () {
          if (focusAuthGen === authGen && !signedOut && passIn.isConnected) {
            passIn.focus({ preventScroll: true });
          }
        });
      }
    }

    var foot = el('div', { class: 'fed-org-card-foot' });
    if (st === 'signed_in') {
      foot.append(
        el('button', {
          type: 'button',
          class: 'primary fed-open-chats-btn ctl-face',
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
          class: 'quiet fed-change-avatar-btn ctl-face',
          text: avatarEditOrgId === org.id ? 'Close avatar' : 'Change avatar',
          onclick: function () {
            avatarEditOrgId = avatarEditOrgId === org.id ? null : org.id;
            avatarEditNotice = { orgId: null, text: '', error: '' };
            scheduleRender();
          },
        }),
        el('button', {
          type: 'button',
          class: 'quiet fed-signout-org-btn ctl-face',
          text: 'Sign out',
          onclick: function () { signOutSavedOrg(session); },
        })
      );
    } else if (st === 'connecting') {
      // No action controls while connecting.
    } else if (st === 'unreachable') {
      foot.append(
        el('button', {
          type: 'button',
          class: 'ghost fed-retry-org-btn ctl-face',
          text: 'Retry',
          onclick: function () { retryConnectSavedOrg(session); },
        })
      );
    } else if (st === 'revoked' || st === 'not_supported') {
      // Only cleanup/remove sit in the footer.
    } else if (!isFormOpen) {
      foot.append(
        el('button', {
          type: 'button',
          class: 'primary fed-signin-org-btn ctl-face',
          text: 'Sign in',
          onclick: function () {
            expandedFormOrgId = org.id;
            dismissedLockedOrgIds.delete(org.id);
            pendingFocusPassOrgId = org.id;
            scheduleRender();
          },
        })
      );
    }
    if (st !== 'signed_in' && st !== 'connecting' && session.cleanupPending) {
      foot.append(
        el('button', {
          type: 'button',
          class: 'quiet fed-retry-cleanup-btn ctl-face',
          text: session.cleanupBusy ? 'Retrying...' : 'Retry cleanup',
          disabled: !!session.cleanupBusy,
          onclick: function () { retryClearHomeQuickSignIn(session); },
        })
      );
    }

    var removeZone = el('div', { class: 'fed-org-card-remove' });
    if (removeConfirmOrgId === org.id) {
      removeZone.append(
        el('button', { type: 'button', class: 'danger fed-remove-confirm-btn ctl-face', text: 'Confirm remove', onclick: function () { removeSavedOrg(session); } }),
        el('button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: function () { removeConfirmOrgId = null; scheduleRender(); } })
      );
    } else {
      removeZone.append(
        el('button', { type: 'button', class: 'quiet fed-remove-org-btn ctl-face', text: 'Remove', onclick: function () { removeConfirmOrgId = org.id; scheduleRender(); } })
      );
    }

    foot.append(removeZone);
    card.append(foot);
    return card;
  }

  function renderJoinedOrgs(container) {
    if (signedOut) return;
    var box = container || root.document.getElementById('guest-joined-orgs');
    if (!box) return;
    var stack = box.querySelector('.fed-stack');
    var joinSec = stack && stack.querySelector('.fed-join-sec');
    if (!stack || !joinSec) {
      var addBtn = el('button', {
        type: 'button',
        class: 'ghost fed-toggle-join-btn ctl-face',
        text: '+ Join an org',
        'aria-expanded': 'false',
        'aria-controls': 'fed-join-sec',
        onclick: function () {
          var clickAuthGen = authGen;
          joinFormOpen = !joinFormOpen;
          if (!joinFormOpen) {
            joinErrorText = '';
            var jPass = box.querySelector('#fed-join-form input[name="password"]');
            if (jPass) jPass.value = '';
          }
          renderJoinedOrgs(box);
          if (joinFormOpen) {
            root.requestAnimationFrame(function () {
              if (clickAuthGen !== authGen || signedOut) return;
              box.querySelector('#fed-join-form input[name="server_url"]')?.focus({ preventScroll: true });
            });
          }
        },
      });
      stack = el('div', { class: 'fed-stack' },
        el('section', { class: 'admin-section fed-orgs-sec' },
          el('div', { class: 'fed-orgs-head' },
            el('div', { class: 'fed-orgs-head-text' },
              el('h2', { class: 'pane-title', text: 'Joined orgs' }),
              el('p', { class: 'lede muted', text: 'Saved remote org memberships. Passwords are never saved; quick sign-in stores only a revocable encrypted session token.' })
            ),
            addBtn
          ),
          el('div', { class: 'fed-org-list' })
        ),
        buildJoinFormSection()
      );
      clearNode(box);
      box.append(stack);
      joinSec = stack.querySelector('.fed-join-sec');
    }
    var toggleBtn = stack.querySelector('.fed-toggle-join-btn');
    var joinCancelBtn = joinSec.querySelector('.fed-join-cancel-btn');
    var hasOrgs = savedOrgsOrder.length > 0;
    var showJoin = !hasOrgs || joinFormOpen || !!joinErrorText;
    if (toggleBtn) {
      toggleBtn.hidden = !hasOrgs;
      toggleBtn.setAttribute('aria-expanded', String(showJoin));
    }
    if (joinCancelBtn) joinCancelBtn.hidden = !hasOrgs;
    joinSec.hidden = !showJoin;

    var cards = stack.querySelector('.fed-orgs-sec .fed-org-list');
    if (!hasOrgs) {
      clearNode(cards);
      cards.append(el('p', { class: 'muted', text: 'No joined orgs yet. Use the form below to connect as a guest on another Lyra server.' }));
      return;
    }
    var existingByOrg = new Map();
    Array.from(cards.children).forEach(function (child) {
      var oid = child.getAttribute('data-org-id');
      if (oid) existingByOrg.set(oid, child);
    });
    var ae = root.document.activeElement;
    var orderedCards = [];
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (!s) return;
      var curNode = existingByOrg.get(String(id));
      var curKey = orgCardRenderKey(s);
      var keepNode = curNode && curNode.dataset.orgRenderState === curKey
        && (editMemoOrgId === id || orgCardIsFormOpen(s));
      if (keepNode) {
        var passEl = curNode.querySelector('.fed-pass-input');
        var clearRec = pendingClearPass.get(id);
        if (clearRec) {
          pendingClearPass.delete(id);
          if (passEl && (inlineDraftVer.get(id) || 0) === clearRec.draftVer && passEl.value === clearRec.submittedValue) {
            passEl.value = '';
            inlineSignInDrafts.delete(id);
          }
        }
        var inlineErrEl = curNode.querySelector('.fed-inline-error');
        if (inlineErrEl) {
          var curErrText = inlineErrors.get(id) || '';
          inlineErrEl.textContent = curErrText;
          inlineErrEl.hidden = !curErrText;
        }
        var curPrefs = inlineSignInPrefs.get(id);
        if (curPrefs) {
          var chks = curNode.querySelectorAll('.fed-check-stack input[type="checkbox"]');
          if (chks.length >= 2) {
            chks[0].checked = !!curPrefs.remember;
            chks[1].checked = !!curPrefs.saveServer;
          }
        }
        if (pendingFocusPassOrgId === id) {
          pendingFocusPassOrgId = null;
          if (passEl) {
            var focusAuthGen = authGen;
            root.requestAnimationFrame(function () {
              if (focusAuthGen === authGen && !signedOut && passEl.isConnected) {
                passEl.focus({ preventScroll: true });
              }
            });
          }
        }
      } else {
        pendingClearPass.delete(id);
      }
      if (!keepNode && ae && curNode && curNode.contains(ae) && ae.classList && ae.classList.contains('fed-pass-input')) {
        pendingFocusPassOrgId = id;
      }
      orderedCards.push(keepNode ? curNode : buildOrgCard(s));
    });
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
    if (pendingFocusCardOrgId != null) {
      var targetCardId = pendingFocusCardOrgId;
      pendingFocusCardOrgId = null;
      focusJoinedOrgCard(targetCardId);
    }
  }

  // --- Render: Chats Sidebar Extension (#ext-orgs-sidebar) & #tab-ext-unread ---
  function isGroupConv(c) {
    return root.LyraBoard && typeof root.LyraBoard.isGroup === 'function'
      ? root.LyraBoard.isGroup(c)
      : (!!c && (c.kind === 'project' || c.kind === 'task'));
  }

  function extConvUnread(c) {
    if (!c) return 0;
    var B = root.LyraBoard;
    if (B && typeof B.ownerUnread === 'function') return B.ownerUnread(c, EXT_GROUP_VIEW);
    return isGroupConv(c) ? (Number(c.unread_mention_count) || 0) : (Number(c.unread_count) || 0);
  }

  function extConvQuietUnread(c) {
    if (!c) return 0;
    if (extConvUnread(c) > 0) return 0;
    if (isGroupConv(c) && (Number(c.unread_count) || 0) > 0) return Number(c.unread_count) || 0;
    return c.unread_quiet ? 1 : 0;
  }

  function totalRemoteUnread() {
    var t = getConvTabUnread();
    return t.dm + t.group;
  }

  function otherRemoteUnread() {
    var total = 0;
    sessions.forEach(function (s) {
      if (!s || s.status !== 'signed_in' || !Array.isArray(s.convs)) return;
      var activeCid = orgActiveConvId(s.org.id);
      var parts = partitionOrgConvs(s, activeCid, orgTaskPagesFor(s.org.id));
      var seen = {};
      var add = function (c) {
        if (!c || seen[c.id]) return;
        seen[c.id] = true;
        if (activeCid != null && c.id === activeCid) return;
        total += extConvUnread(c);
      };
      parts.dmItems.forEach(add);
      parts.groupNodes.forEach(function (n) {
        (n.taskOnly ? [] : [n.conv]).concat(n.tasksAll || n.tasks || []).forEach(add);
      });
    });
    return total;
  }

  // Task #352: an org's totals count only the chats its sidebar lists (the partitioned tree: DMs, project chats and
  // every active task chat under them, collapsed or on another page), as the Home tabs do (convTabStats). Chats of
  // paused projects or finished tasks are reached from Projects and never light a dot no row explains.
  function orgTaskPagesFor(orgId) {
    var out = {};
    var prefix = String(orgId) + ':';
    extTaskPages.forEach(function (pg, k) {
      if (k.indexOf(prefix) === 0) out[Number(k.slice(prefix.length))] = pg;
    });
    return out;
  }

  function orgActiveConvId(orgId) {
    return (activeThread && activeThread.orgId === orgId) ? activeThread.convId : null;
  }

  function visibleOrgStats(s) {
    var st = { dm: 0, dmQuiet: 0, group: 0, groupQuiet: 0 };
    if (!s || s.status !== 'signed_in' || !Array.isArray(s.convs)) return st;
    var parts = partitionOrgConvs(s, orgActiveConvId(s.org.id), orgTaskPagesFor(s.org.id));
    var seen = {};
    parts.dmItems.forEach(function (c) {
      if (!c || seen[c.id]) return;
      seen[c.id] = true;
      var du = extConvUnread(c);
      st.dm += du;
      if (!du && c.unread_quiet) st.dmQuiet += 1;
    });
    parts.groupNodes.forEach(function (n) {
      (n.taskOnly ? [] : [n.conv]).concat(n.tasksAll || n.tasks || []).forEach(function (c) {
        if (!c || seen[c.id]) return;
        seen[c.id] = true;
        var u = extConvUnread(c);
        st.group += u;
        if (!u) st.groupQuiet += extConvQuietUnread(c);
      });
    });
    return st;
  }

  function getConvTabUnread() {
    var dm = 0;
    var dmQuiet = 0;
    var group = 0;
    var groupQuiet = 0;
    sessions.forEach(function (s) {
      var st = visibleOrgStats(s);
      dm += st.dm;
      dmQuiet += st.dmQuiet;
      group += st.group;
      groupQuiet += st.groupQuiet;
    });
    return { dm: dm, dmQuiet: dmQuiet, group: group, groupQuiet: groupQuiet };
  }

  function partitionOrgConvs(s, activeCid, orgTaskPages) {
    var B = root.LyraBoard;
    if (!B) return { dmItems: [], groupNodes: [] };
    var g = B.convGroups(s.convs || [], {
      projects: s.projects || [],
      view: EXT_GROUP_VIEW,
      activeId: activeCid,
      taskPages: orgTaskPages || {},
    });
    var dmItems = (g.pinnedAll || []).filter(function (c) { return !B.isGroup(c); }).concat(g.dmAll || [], g.teamAll || []);
    var pinnedGroups = (g.pinnedAll || []).filter(B.isGroup).map(function (c) {
      return (g.pinnedTasks && g.pinnedTasks[c.id]) || { conv: c, project: null, tasks: [], total: 0, unread: 0, at: 0 };
    });
    var groupNodes = pinnedGroups.concat(g.groupTree || []);
    return { dmItems: dmItems, groupNodes: groupNodes };
  }

  function convTitleForSession(conv) {
    if (conv.title) return conv.title;
    if (conv.kind === 'agent_guest' && Array.isArray(conv.members)) {
      var agent = conv.members.find(function (m) { return m.kind !== 'guest'; });
      if (agent) return (agent.display_name || agent.handle || 'Agent') + ' (DM · read only)';
    }
    return 'Conversation #' + conv.id;
  }

  function openJoinedProject(orgId, projectId, detailView) {
    projectScope = 'joined';
    collapsedProjOrgs.delete(orgId);
    if (projectId != null) {
      activeJoinedProject = { orgId: orgId, projectId: projectId };
      var s = sessions.get(orgId);
      var proj = s && Array.isArray(s.projects) ? s.projects.find(function (p) { return p.id === projectId; }) : null;
      if (proj && joinedProjectStatusFilter !== 'all' && proj.status !== joinedProjectStatusFilter) {
        joinedProjectStatusFilter = 'all';
      }
    }
    joinedProjectView = detailView === false ? 'list' : 'detail';
    if (host && host.setTab) host.setTab('projects');
    if (host && host.renderProjects) host.renderProjects();
  }

  function renderChatsSidebar() {
    syncHideOfflinePref();
    var box = root.document.getElementById('ext-orgs-sidebar');
    var tabDot = root.document.getElementById('tab-ext-unread');
    if (tabDot) {
      tabDot.hidden = totalRemoteUnread() <= 0;
    }
    if (host && host.syncBackUnread) host.syncBackUnread();
    var convTab = (host && typeof host.getConvTab === 'function') ? host.getConvTab() : 'dm';
    if (!box) return;
    if (!savedOrgsOrder.length) {
      box.hidden = true;
      clearNode(box);
      var zeroSig = '0:0:0:0';
      if (zeroSig !== lastSyncedConvSegSig) {
        lastSyncedConvSegSig = zeroSig;
        if (host && host.renderConvList) host.renderConvList();
      }
      return;
    }
    var ae = root.document.activeElement;
    var fMark = null;
    if (ae && box.contains(ae)) {
      var offBtn = ae.closest('.ext-offline-toggle');
      var tgl = ae.closest('.ext-org-group-toggle');
      var rowEl = ae.closest('.conv-row[data-ext-org][data-ext-conv]');
      var taskPagerBtn = ae.closest('.conv-kids .pager-btn');
      var orgPagerBtn = ae.closest('.ext-org-pager .pager-btn');
      var signBtn = ae.closest('.ext-org-signed-out button');
      if (offBtn) fMark = { kind: 'offlineToggle' };
      else if (tgl) fMark = { kind: 'toggle', ctrl: tgl.getAttribute('aria-controls') };
      else if (rowEl) fMark = { kind: 'row', org: rowEl.dataset.extOrg, conv: rowEl.dataset.extConv, expand: !!ae.closest('.conv-expand') };
      else if (taskPagerBtn) {
        var kidsEl = taskPagerBtn.closest('.conv-kids');
        if (kidsEl) fMark = { kind: 'taskPager', org: kidsEl.dataset.orgId, proj: kidsEl.dataset.taskProject, dir: taskPagerBtn.dataset.pagerDir || '' };
      } else if (orgPagerBtn) {
        var pagerWrap = orgPagerBtn.closest('.ext-org-pager');
        if (pagerWrap) fMark = { kind: 'orgPager', org: pagerWrap.dataset.extPagerOrg || '', dir: orgPagerBtn.dataset.pagerDir || '' };
      } else if (signBtn) {
        var grpEl = signBtn.closest('.ext-org-group');
        if (grpEl) fMark = { kind: 'signin', org: grpEl.dataset.orgId || '' };
      }
    }
    box.hidden = false;
    var B = root.LyraBoard;
    function buildSidebarOrgGroup(s) {
      var org = s.org;
      var vis = visibleOrgStats(s);              // only what this org's list shows (Task #352)
      var unread = convTab === 'group' ? vis.group : vis.dm;
      var quiet = vis.groupQuiet;
      var chip = orgStatusInfo(s);
      var chipCls = chip.cls === 'is-ok' ? 'ok' : chip.cls === 'is-warn' ? 'warn' : chip.cls === 'is-bad' ? 'bad' : (chip.cls || '');
      var bodyId = 'ext-org-body-' + String(org.id);
      var group = el('section', { class: 'ext-org-group conv-group', 'data-org-id': String(org.id) });
      var chev = host && typeof host.icon === 'function' ? host.icon('chevron', 12) : null;
      var headBadge = null;
      if (unread > 0) {
        if (convTab === 'group' && host && host.setMentionBadge) {
          headBadge = host.setMentionBadge(el('span', { class: 'count-badge mention-badge', role: 'img' }), unread);
        } else {
          headBadge = el('span', { class: 'count-badge tnum', text: unread > 99 ? '99+' : String(unread) });
        }
      } else if (convTab === 'group' && quiet > 0) {
        var quietLbl = quiet + (quiet === 1 ? ' new message' : ' new messages') + ', none mention you';
        headBadge = el('span', { class: 'quiet-unread-dot', role: 'img', 'data-tip': quietLbl, 'aria-label': quietLbl });
      }
      var toggle = el('button', {
        type: 'button',
        class: 'ext-org-group-toggle',
        'aria-expanded': String(!org.collapsed),
        'aria-controls': bodyId,
        onclick: function () { toggleOrgSidebarCollapsed(s); },
      },
        el('span', { class: 'conv-group-chev', 'aria-hidden': 'true' }, chev),
        el('span', { class: 'fed-org-dot', bgColor: orgColor(org.server_url), 'aria-hidden': 'true' }),
        el('span', { class: 'ext-org-group-name', text: org.memo_name }),
        s.status !== 'signed_in' ? el('span', { class: 'pill ' + chipCls, text: chip.text }) : null,
        headBadge
      );
      group.append(el('div', { class: 'ext-org-group-head' }, toggle));

      if (!org.collapsed) {
        if (s.status !== 'signed_in') {
          var row = el('div', { class: 'ext-org-signed-out' },
            el('span', { text: chip.text === 'Signed out' ? 'Signed out' : chip.text }),
            el('button', {
              type: 'button',
              class: 'quiet ctl-face',
              text: 'Sign in',
              onclick: function () {
                expandedFormOrgId = org.id;
                host.setTab('guests', false);
                host.setGuestsTab('orgs', { focus: false, openPanel: true });
              },
            })
          );
          group.append(el('div', { class: 'conv-group-body', id: bodyId }, row));
        } else {
          var body = el('div', { class: 'conv-group-body', id: bodyId, role: 'group', 'aria-label': org.memo_name });
          if (host && host.convRow && host.projectBranch && B) {
            var orgTaskPages = orgTaskPagesFor(org.id);
            var activeCid = orgActiveConvId(org.id);
            var parts = partitionOrgConvs(s, activeCid, orgTaskPages);
            var ctx = {
              orgId: org.id,
              viewerId: s.me && (s.me.principal_id != null ? s.me.principal_id : s.me.id),
              projects: s.projects || [],
              activeConvId: activeCid,
              isGuestMode: true,
              groupMentionsOnly: true,
              canPin: false,
              // Task #352: right-click, long-press and the menu keys open this org's row menu (openExtRowMenu).
              canContextMenu: true,
              onContextMenu: function (ev, c, node) { openExtRowMenu(ev, s, c, node); },
              canNewTab: false,
              isExpanded: function (projectId) { return isExtProjectExpanded(org.id, projectId); },
              onToggleProject: function (projectId, wantOpen) { setExtProjectExpanded(org.id, projectId, wantOpen, true); },
              onTaskPage: function (projectId, page, dir) {
                extTaskPages.set(String(org.id) + ':' + String(projectId), page);
                renderChatsSidebar();
                var kids = box.querySelector('[data-org-id="' + org.id + '"][data-task-project="' + projectId + '"]');
                var preferred = kids && kids.querySelectorAll('.pager-btn')[dir];
                var target = (preferred && !preferred.disabled) ? preferred : (kids && (kids.querySelector('.pager-btn:enabled') || kids.querySelector('.conv-main')));
                if (target) target.focus({ preventScroll: true });
              },
              onOpenConv: function (convId) { openRemoteConv(org.id, convId); },
              onOpenProject: function (project) { openJoinedProject(org.id, project && project.id, true); },
              resolveAvatar: function (person, size, opts) { return remoteAvatarEl(s, person, size, opts); },
              resolveProjectAvatar: function (proj, size, opts) { return remoteProjectAvatarEl(s, proj, size, opts); },
              resolveImage: makeAvatarResolver(s),
              unreadFor: extConvUnread,
              scopeRoot: function () { return root.document.querySelector('#ext-orgs-sidebar .ext-org-group[data-org-id="' + org.id + '"]'); },
            };
            var isGrpTab = convTab === 'group';
            var modeCfg = isGrpTab ? {
              items: parts.groupNodes, pageMap: extGroupPages, pageSize: B.GROUP_PAGE_SIZE || 10,
              emptyText: 'No project chats', pagerLabel: org.memo_name + ' project chat pages',
              appendItem: function (node) { host.projectBranch(node, ctx).forEach(function (n) { body.append(n); }); },
            } : {
              items: parts.dmItems, pageMap: extDmPages, pageSize: B.DM_PAGE_SIZE || 10,
              emptyText: 'No direct chats', pagerLabel: org.memo_name + ' direct chat pages',
              appendItem: function (c) { body.append(host.convRow(c, { ctx: ctx })); },
            };
            var paged = B.paginate(modeCfg.items, modeCfg.pageMap.get(org.id) || 1, modeCfg.pageSize);
            modeCfg.pageMap.set(org.id, paged.page);
            if (!modeCfg.items.length) {
              body.append(el('p', { class: 'conv-empty', text: modeCfg.emptyText }));
            } else {
              paged.items.forEach(modeCfg.appendItem);
              if (paged.pages > 1 && B.buildListPager) {
                body.append(el('div', { class: 'ext-org-pager', 'data-ext-pager-org': String(org.id) },
                  B.buildListPager(root.document, {
                    page: paged.page,
                    pages: paged.pages,
                    total: modeCfg.items.length,
                    pageSize: modeCfg.pageSize,
                    label: modeCfg.pagerLabel,
                    icon: host.icon,
                    compact: true,
                    onPage: function (pg) {
                      modeCfg.pageMap.set(org.id, pg);
                      renderChatsSidebar();
                    },
                  })
                ));
              }
            }
          }
          group.append(body);
        }
      }
      return group;
    }

    var onlineOrgs = [];
    var connectingOrgs = [];
    var offlineOrgs = [];
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (!s) return;
      if (s.status === 'signed_in') onlineOrgs.push(s);
      else if (s.status === 'connecting') connectingOrgs.push(s);
      else offlineOrgs.push(s);
    });
    var frag = root.document.createDocumentFragment();
    onlineOrgs.forEach(function (s) { frag.append(buildSidebarOrgGroup(s)); });
    connectingOrgs.forEach(function (s) { frag.append(buildSidebarOrgGroup(s)); });
    if (offlineOrgs.length) {
      var offlineList = el('div', {
        class: 'ext-offline-list',
        id: 'ext-offline-orgs',
        role: 'group',
        'aria-label': 'Offline orgs',
        hidden: hideOfflineOrgs,
      });
      offlineOrgs.forEach(function (s) { offlineList.append(buildSidebarOrgGroup(s)); });
      var offChev = host && typeof host.icon === 'function' ? host.icon('chevron', 12) : null;
      frag.append(el('div', { class: 'ext-offline-wrap' },
        el('button', {
          type: 'button',
          class: 'ext-offline-toggle',
          'aria-expanded': String(!hideOfflineOrgs),
          'aria-controls': 'ext-offline-orgs',
          onclick: toggleHideOfflineOrgs,
        },
          el('span', { class: 'conv-group-chev', 'aria-hidden': 'true' }, offChev),
          el('span', { class: 'ext-offline-label', text: 'Offline orgs (' + offlineOrgs.length + ')' }),
          el('span', { class: 'ext-offline-action', text: hideOfflineOrgs ? 'Show' : 'Hide' })
        ),
        offlineList
      ));
    }
    clearNode(box);
    box.append(frag);
    if (fMark && (!root.document.activeElement || root.document.activeElement === root.document.body)) {
      var esc = root.CSS && typeof root.CSS.escape === 'function' ? root.CSS.escape : String;
      var target = null;
      if (fMark.kind === 'offlineToggle') {
        target = box.querySelector('.ext-offline-toggle');
      } else if (fMark.kind === 'toggle' && fMark.ctrl) {
        target = box.querySelector('.ext-org-group-toggle[aria-controls="' + esc(fMark.ctrl) + '"]');
      } else if (fMark.kind === 'row') {
        var rowHit = box.querySelector('.conv-row[data-ext-org="' + esc(fMark.org) + '"][data-ext-conv="' + esc(fMark.conv) + '"]');
        if (rowHit) target = rowHit.querySelector(fMark.expand ? '.conv-expand' : '.conv-main') || rowHit.querySelector('.conv-main');
        else target = box.querySelector('.ext-org-group[data-org-id="' + esc(fMark.org) + '"] .ext-org-group-toggle');
      } else if (fMark.kind === 'taskPager' && B && B.restoreListPagerFocus) {
        var kidsHost = box.querySelector('.conv-kids[data-org-id="' + esc(fMark.org) + '"][data-task-project="' + esc(fMark.proj) + '"]');
        if (kidsHost) B.restoreListPagerFocus(kidsHost, fMark.dir, kidsHost.querySelector('.conv-main'));
      } else if (fMark.kind === 'orgPager' && B && B.restoreListPagerFocus) {
        var pgHost = box.querySelector('.ext-org-pager[data-ext-pager-org="' + esc(fMark.org) + '"]');
        var pgFallback = box.querySelector('.ext-org-group[data-org-id="' + esc(fMark.org) + '"] .conv-main, .ext-org-group[data-org-id="' + esc(fMark.org) + '"] .ext-org-group-toggle');
        if (pgHost) B.restoreListPagerFocus(pgHost, fMark.dir, pgFallback);
      } else if (fMark.kind === 'signin') {
        target = box.querySelector('.ext-org-group[data-org-id="' + esc(fMark.org) + '"] .ext-org-signed-out button');
      }
      if (target) target.focus({ preventScroll: true });
    }
    var tabStats = getConvTabUnread();
    var segSig = savedOrgsOrder.length + ':' + tabStats.dm + ':' + tabStats.group + ':' + tabStats.groupQuiet;
    if (segSig !== lastSyncedConvSegSig) {
      lastSyncedConvSegSig = segSig;
      if (host && host.renderConvList) host.renderConvList();
    }
  }

  // --- Unified Projects Panel State Provider (consumed by app.js renderProjects) ---
  function unreadForOrgConv(session, convId) {
    if (!session || convId == null) return 0;
    var c = findOrgConv(session, convId);
    return extConvUnread(c);
  }

  function findJoinedSelection(orgsWithProjects) {
    if (activeJoinedProject) {
      for (var i = 0; i < orgsWithProjects.length; i += 1) {
        var s = orgsWithProjects[i];
        if (s.org.id !== activeJoinedProject.orgId) continue;
        var hit = (s.projects || []).find(function (p) { return p.id === activeJoinedProject.projectId; });
        if (hit) return { session: s, project: hit };
      }
    }
    var firstS = orgsWithProjects[0];
    var firstP = firstS && Array.isArray(firstS.projects) ? firstS.projects[0] : null;
    if (firstS && firstP) {
      activeJoinedProject = { orgId: firstS.org.id, projectId: firstP.id };
      return { session: firstS, project: firstP };
    }
    activeJoinedProject = null;
    return null;
  }

  function makeJoinedCtx(s, sel) {
    var org = s.org;
    return {
      mode: 'joined',
      orgId: org.id,
      orgName: org.memo_name,
      orgBadge: function () {
        return el('span', { class: 'pill fed-proj-org-pill' },
          el('span', { class: 'fed-monogram is-xs', bgColor: orgColor(org.server_url), text: orgMonogram(org.memo_name, org.server_url), 'aria-hidden': 'true' }),
          el('span', { text: org.memo_name })
        );
      },
      convs: s.convs || [],
      isActive: function (p) { return !!(sel && sel.session.org.id === org.id && sel.project.id === p.id); },
      onSelectProject: function (p) {
        activeJoinedProject = { orgId: org.id, projectId: p.id };
        joinedProjectView = 'detail';
        if (host && host.renderProjects) host.renderProjects();
        if (host && host.renderTabs) host.renderTabs();
      },
      onBackToList: function () {
        joinedProjectView = 'list';
        if (host && host.renderTabs) host.renderTabs();
        if (host && host.renderProjects) host.renderProjects();
      },
      onOpenConv: function (convId) {
        openRemoteConv(org.id, convId, { activateChats: true });
      },
      onOpenHistory: function (_p, t) {
        if (!t || t.conversation_id == null) return;
        openRemoteConv(org.id, t.conversation_id, { openTimelineTaskId: t.id, activateChats: true });
      },
      renderDescription: function (text) {
        if (host && typeof host.renderMarkdown === 'function') {
          return host.renderMarkdown(text || '', { onJumpMessage: function (id) { jumpRemoteMessage(s, id); } });
        }
        return el('p', { class: 'md-p', text: String(text || '') });
      },
      resolveAvatar: function (person, size, opts) { return remoteAvatarEl(s, person, size, opts); },
      resolveProjectAvatar: function (proj, size, opts) { return remoteProjectAvatarEl(s, proj, size, opts); },
      unreadForConv: function (convId) { return unreadForOrgConv(s, convId); },
      taskStatusFilter: joinedTaskStatusFilter,
      onRetryDetail: function () { dropJoinedDetail(org.id); },   // Task #353: the next render reads it again
      onTaskStatusFilter: function (next) {
        joinedTaskStatusFilter = next || 'all';
        if (host && host.renderProjects) host.renderProjects();
      },
      taskPage: joinedTaskPage,
      onTaskPage: function (proj, filter, page) {
        joinedTaskPage = { orgId: org.id, projectId: proj.id, filter: filter, page: page };
        if (host && host.renderProjects) host.renderProjects();
      },
    };
  }

  // --- Task #353: a joined project's full detail (Home's projectDetailsFor, read from that org) ---------------
  // A shown project is read from its org (as Home reads its own), so its tasks' descriptions and live work are the
  // org's current ones, not the list's. One read at a time, keyed by org, project and task versions (a change reads
  // again); a read for another key, sign-in or org is ignored when it answers.
  var joinedDetail = null;        // { key, orgId, session, project, error }

  function joinedDetailTaskKey(t) {
    return [t.id, t.version, t.updated_at, t.current_work && t.current_work.id, t.history_count].join(':');
  }

  function joinedDetailFor(s, project) {
    if (!s || !project || !Array.isArray(project.tasks)) return null;
    var key = JSON.stringify([s.org.id, project.id, project.access, project.tasks.map(joinedDetailTaskKey)]);
    // The same sign-in only: a sign-out and sign-in (a new worker) reads again even when nothing changed.
    if (joinedDetail && joinedDetail.key === key && joinedDetail.session === s && joinedDetail.gen === s.workerGen) return joinedDetail;
    var detail = { key: key, orgId: s.org.id, session: s, gen: s.workerGen, project: null, error: '' };
    joinedDetail = detail;
    var myAuthGen = authGen;
    var gen = s.workerGen;
    var current = function () { return detail === joinedDetail && !signedOut && isSessionCurrent(s, myAuthGen, gen); };
    workerCall(s, { type: 'request', method: 'GET', path: '/api/v1/projects/' + project.id + '?passive=1' }).then(function (res) {
      if (!current()) return;
      if (!res || !res.ok || !res.data || !res.data.project) throw new Error('detail');
      detail.project = res.data.project;
    }).catch(function () {
      if (!current()) return;
      detail.error = 'Could not load task details.';
    }).then(function () {
      if (current() && host && host.renderProjects) host.renderProjects(true);
    });
    return detail;
  }

  function dropJoinedDetail(orgId) {
    if (joinedDetail && (orgId == null || joinedDetail.orgId === orgId)) joinedDetail = null;
  }

  function getProjectsState() {
    var orgsWithProjects = [];
    var hasUnread = false;
    savedOrgsOrder.forEach(function (id) {
      var s = sessions.get(id);
      if (s && s.status === 'signed_in' && Array.isArray(s.projects) && s.projects.length > 0) {
        orgsWithProjects.push(s);
        if (s.convs.some(function (c) { return isGroupConv(c) && extConvUnread(c) > 0; })) {
          hasUnread = true;
        }
      }
    });
    if (!orgsWithProjects.length) {
      projectScope = 'mine';
      activeJoinedProject = null;
      dropJoinedDetail(null);
      joinedProjectView = 'list';
      return {
        hasJoinedProjects: false,
        scope: 'mine',
        hasUnread: false,
        orgs: [],
        active: null,
        signature: 'none',
      };
    }
    var sel = findJoinedSelection(orgsWithProjects);
    var orgItems = orgsWithProjects.map(function (s) {
      var org = s.org;
      return {
        orgId: org.id,
        name: org.memo_name,
        color: orgColor(org.server_url),
        monogram: orgMonogram(org.memo_name, org.server_url),
        collapsed: collapsedProjOrgs.has(org.id),
        projects: s.projects || [],
        ctx: makeJoinedCtx(s, sel),
      };
    });
    var activeItem = null;
    if (sel) {
      var matchedOrg = orgItems.find(function (o) { return o.orgId === sel.session.org.id; });
      if (matchedOrg) {
        activeItem = { orgId: matchedOrg.orgId, project: sel.project, ctx: matchedOrg.ctx,
          // Read only while Projects is the tab on screen (as Home's projectDetailsFor).
          detail: projectScope === 'joined' && host && host.currentTab && host.currentTab() === 'projects'
            ? joinedDetailFor(sel.session, sel.project) : null };
      }
    }
    var detailSig = activeItem && activeItem.detail ? [activeItem.detail.key, !!activeItem.detail.project, activeItem.detail.error] : null;
    var sig = JSON.stringify([
      projectScope, hasUnread, joinedProjectStatusFilter, joinedTaskStatusFilter,
      joinedProjectView, activeJoinedProject, joinedTaskPage, detailSig,
      Array.from(collapsedProjOrgs),
      orgsWithProjects.map(function (s) {
        return [
          s.org.id, s.org.memo_name,
          s.projects || [],
          (s.convs || []).map(function (c) { return [c.id, extConvUnread(c), Number(c.unread_count) || 0, c.last && c.last.created_at]; }),
        ];
      }),
    ]);
    function setScope(scope, opts) {
      projectScope = scope === 'joined' ? 'joined' : 'mine';
      if (host && host.renderProjects) host.renderProjects();
      if (host && host.renderTabs) host.renderTabs();
      if (opts && opts.focus) {
        var btn = root.document.querySelector('#projects .proj-seg [data-projects-scope="' + projectScope + '"]');
        if (btn) btn.focus();
      }
    }
    return {
      hasJoinedProjects: true,
      scope: projectScope,
      hasUnread: hasUnread,
      projectScope: projectScope,
      projectView: joinedProjectView,
      viewMode: joinedProjectView === 'detail' && activeItem ? 'detail' : 'list',
      projectStatusFilter: joinedProjectStatusFilter,
      orgs: orgItems,
      active: activeItem,
      signature: sig,
      focusMark: function (ae) {
        if (!ae) return null;
        var orgToggle = ae.closest('.fed-proj-org-toggle');
        if (orgToggle) return { orgToggle: orgToggle.dataset.fedOrgToggle || '' };
        var scopeBtn = ae.closest('.proj-seg');
        return scopeBtn ? { scope: ae.dataset.projectsScope || '' } : null;
      },
      restoreFocus: function (rootEl, fmark) {
        if (!rootEl || !fmark) return;
        var sel = fmark.scope ? '.proj-seg [data-projects-scope="' + root.CSS.escape(fmark.scope) + '"]'
          : fmark.orgToggle ? '.fed-proj-org-toggle[data-fed-org-toggle="' + root.CSS.escape(fmark.orgToggle) + '"]' : null;
        var target = sel ? rootEl.querySelector(sel) : null;
        if (target) target.focus({ preventScroll: true });
      },
      setScope: setScope,
      setProjectStatusFilter: function (f) {
        joinedProjectStatusFilter = f || 'all';
        if (host && host.renderProjects) host.renderProjects();
      },
      toggleOrgCollapsed: function (orgId) {
        if (collapsedProjOrgs.has(orgId)) collapsedProjOrgs.delete(orgId);
        else collapsedProjOrgs.add(orgId);
        if (host && host.renderProjects) host.renderProjects();
      },
      buildScopeSeg: function () {
        var seg = el('div', { class: 'seg proj-seg ctl-seg', role: 'radiogroup', 'aria-label': 'Project source' },
          [['mine', 'My org'], ['joined', 'Joined orgs']].map(function (pair) {
            var id = pair[0];
            var on = id === projectScope;
            return el('button', {
              type: 'button',
              role: 'radio',
              class: 'seg-btn',
              'data-projects-scope': id,
              'aria-checked': String(on),
              tabindex: on ? '0' : '-1',
              onclick: function () { setScope(id); },
            },
              el('span', { class: 'seg-label', text: pair[1] }),
              id === 'joined' && hasUnread ? el('span', { class: 'tab-ext-dot', 'aria-hidden': 'true' }) : null
            );
          })
        );
        seg.addEventListener('keydown', function (ev) {
          if ((ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
          ev.preventDefault();
          ev.stopPropagation();
          setScope(projectScope === 'mine' ? 'joined' : 'mine', { focus: true });
        });
        return seg;
      },
      buildJoinedList: function (projectStates) {
        var frag = root.document.createDocumentFragment();
        var activeFilter = joinedProjectStatusFilter || 'all';
        var states = [['all', 'All']].concat(projectStates || []);
        frag.append(el('div', { class: 'filters', role: 'group', 'aria-label': 'Filter projects by status' },
          states.map(function (pair) {
            return el('button', {
              type: 'button',
              class: 'filter ctl-face',
              'aria-pressed': String(activeFilter === pair[0]),
              text: pair[1],
              onclick: function () {
                joinedProjectStatusFilter = pair[0] || 'all';
                if (host && host.renderProjects) host.renderProjects();
              },
            });
          })
        ));
        var shownCount = 0;
        orgItems.forEach(function (org) {
          var matching = org.projects.filter(function (proj) {
            return activeFilter === 'all' || (proj.status || 'active') === activeFilter;
          });
          if (!matching.length) return;
          shownCount += matching.length;
          var bodyId = 'fed-proj-org-' + String(org.orgId);
          var chev = host && typeof host.icon === 'function' ? host.icon('chevron', 12) : null;
          frag.append(el('section', { class: 'fed-proj-org', 'data-fed-proj-org': String(org.orgId) },
            el('button', {
              type: 'button',
              class: 'conv-group-toggle fed-proj-org-toggle',
              'data-fed-org-toggle': String(org.orgId),
              'aria-expanded': String(!org.collapsed),
              'aria-controls': bodyId,
              onclick: function () {
                if (collapsedProjOrgs.has(org.orgId)) collapsedProjOrgs.delete(org.orgId);
                else collapsedProjOrgs.add(org.orgId);
                if (host && host.renderProjects) host.renderProjects();
              },
            },
              el('span', { class: 'conv-group-chev', 'aria-hidden': 'true' }, chev),
              el('span', { class: 'fed-org-dot', bgColor: org.color, 'aria-hidden': 'true' }),
              el('span', { class: 'conv-group-title', text: org.name }),
              el('span', { class: 'conv-group-count tnum', text: String(matching.length) })
            ),
            el('div', { class: 'fed-proj-org-body', id: bodyId, hidden: org.collapsed },
              matching.map(function (proj) {
                return host && host.renderProjectCard ? host.renderProjectCard(proj, org.ctx) : null;
              })
            )
          ));
        });
        if (!shownCount) {
          frag.append(el('p', { class: 'list-empty', text: 'No projects with this status.' }));
        }
        return frag;
      },
    };
  }

  function syncProjectsScope() {
    if (host && host.renderProjects) host.renderProjects(true);
    if (host && host.renderTabs) host.renderTabs();
  }

  // --- Remote Thread Operations & Local Message Renderer Adapter ---
  function canDownloadRemoteFile(f) {
    if (!f || f.available === false) return false;
    var mime = String(f.mime_type || '').toLowerCase();
    if (mime === 'text/plain' || mime === 'text/x-patch') return true;
    if (mime === 'application/x-git-bundle') return false;
    var name = String(f.filename || '').toLowerCase();
    return name.endsWith('.txt') || name.endsWith('.patch');
  }

  function sha256Hex(buf) {
    if (!root.crypto || !root.crypto.subtle || typeof root.crypto.subtle.digest !== 'function') {
      return Promise.reject(new Error('WebCrypto SHA-256 unavailable'));
    }
    return root.crypto.subtle.digest('SHA-256', buf).then(function (digest) {
      var bytes = new Uint8Array(digest);
      var hex = '';
      for (var i = 0; i < bytes.length; i += 1) {
        hex += (bytes[i] < 16 ? '0' : '') + bytes[i].toString(16);
      }
      return hex;
    });
  }

  function downloadRemoteFile(session, f) {
    if (!session || session.status !== 'signed_in' || signedOut || !f || f.id == null) return;
    if (!canDownloadRemoteFile(f)) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    workerCall(session, {
      type: 'request',
      method: 'GET',
      path: '/api/v1/attachments/' + Number(f.id),
      rawDownload: true,
      maxBytes: 2 * 1024 * 1024,
    }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (!res || !res.ok || !(res.buffer instanceof ArrayBuffer)) {
        if (host && host.toast) host.toast('Could not download file.', 'bad');
        return;
      }
      var expected = f.sha256 != null ? String(f.sha256).trim().toLowerCase() : '';
      if (expected && !/^[0-9a-f]{64}$/.test(expected)) {
        if (host && host.toast) host.toast('Could not verify file integrity.', 'bad');
        return;
      }
      return sha256Hex(res.buffer).then(function (actualHex) {
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
        if (expected && actualHex !== expected) {
          if (host && host.toast) host.toast('Could not verify file integrity.', 'bad');
          return;
        }
        var mime = res.mime || String(f.mime_type || 'text/plain').toLowerCase();
        var safeName = String(f.filename || ('file-' + f.id)).replace(/[\x00-\x1f/\\]/g, '_').slice(0, 120) || 'download';
        var blobUrl = root.URL.createObjectURL(new root.Blob([res.buffer], { type: mime }));
        var a = el('a', { href: blobUrl, download: safeName, hidden: true });
        root.document.body.append(a);
        a.click();
        a.remove();
        root.setTimeout(function () {
          try { root.URL.revokeObjectURL(blobUrl); } catch (_e) {}
        }, 1000);
      }, function () {
        if (isSessionCurrent(session, myAuthGen, gen) && host && host.toast) {
          host.toast('Could not verify file integrity.', 'bad');
        }
      });
    }).catch(function () {
      if (isSessionCurrent(session, myAuthGen, gen) && host && host.toast) {
        host.toast('Could not download file.', 'bad');
      }
    });
  }

  function renderRemoteImage(session, att, convId) {
    if (!att || !att.mime_type || !ALLOWED_RASTER_MIMES.has(String(att.mime_type).toLowerCase())) return null;
    var openView = function () {
      var myAuthGen = authGen;
      var gen = session.workerGen;
      var originOrgId = session.org.id;
      var originConvId = convId;
      var originMountGen = threadMountGen;
      var myReq = ++lightboxReqSeq;
      fetchWorkerMediaUrl(session, '/api/v1/attachments/' + Number(att.id) + '?view=1', 10 * 1024 * 1024).then(function (fullUrl) {
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
        if (myReq !== lightboxReqSeq || originMountGen !== threadMountGen) return;
        if (!activeThread || activeThread.orgId !== originOrgId || activeThread.convId !== originConvId || !img.isConnected) return;
        if (fullUrl) openLightbox(att.filename || 'Image', fullUrl, originOrgId);
        else if (host && host.toast) host.toast('Could not load image.', 'bad');
      });
    };
    var img = el('img', {
      alt: att.filename || 'Image',
      width: '120',
      height: '72',
      tabindex: '0',
      role: 'button',
      'data-tip': 'Click to zoom',
      'data-ext-att-id': String(att.id),
      onclick: function (ev) { ev.stopPropagation(); openView(); },
      onkeydown: function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); ev.stopPropagation(); openView(); }
      },
    });
    fetchWorkerMediaUrl(session, '/api/v1/attachments/' + Number(att.id) + '?thumb=1', 4 * 1024 * 1024).then(function (blobUrl) {
      if (blobUrl && img.isConnected) img.src = blobUrl;
    });
    return img;
  }

  function jumpRemoteMessage(session, mid) {
    if (!session || session.status !== 'signed_in' || signedOut) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/messages/' + mid + '/location' }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (!res || !res.ok || !res.data || !res.data.conversation_id) {
        if (host && host.toast) host.toast('Message #' + mid + ' not accessible on ' + session.org.memo_name + '.');
        return;
      }
      openRemoteConv(session.org.id, res.data.conversation_id, { jumpMid: mid, activateChats: true });
    }).catch(function () {
      if (isSessionCurrent(session, myAuthGen, gen) && host && host.toast) {
        host.toast('Message #' + mid + ' not accessible on ' + session.org.memo_name + '.');
      }
    });
  }

  function closeLightbox(removeEl) {
    lightboxReqSeq += 1;
    lightboxOrgId = null;
    if (!lightboxDlg) return;
    if (lightboxDlg.open) {
      try { lightboxDlg.close(); } catch (_e) {}
    }
    clearNode(lightboxDlg);
    if (removeEl) {
      lightboxDlg.remove();
      lightboxDlg = null;
    }
  }

  function openLightbox(title, imgUrl, orgId) {
    if (!lightboxDlg) {
      lightboxDlg = el('dialog', { class: 'ext-lightbox' });
      lightboxDlg.addEventListener('close', function () {
        lightboxOrgId = null;
        clearNode(lightboxDlg);
      });
      root.document.body.append(lightboxDlg);
    }
    clearNode(lightboxDlg);
    lightboxOrgId = orgId != null ? orgId : null;
    lightboxDlg.append(
      el('div', { class: 'ext-lightbox-head' },
        el('strong', { text: title || 'Attachment' }),
        el('button', { type: 'button', class: 'quiet ctl-face', text: 'Close', onclick: function () { closeLightbox(false); } })
      ),
      el('img', { class: 'ext-lightbox-img', src: imgUrl, alt: title || 'Attachment' })
    );
    if (!lightboxDlg.open) lightboxDlg.showModal();
  }

  // --- Task #335: reactions and the message menu on joined-org messages ---------------------------------------
  // The rules (grouping, the viewer's own reaction, one write in flight per emoji, reads ordered by when they
  // started) are LyraBoard's, as at home; rendering is LyraReactions'. Writes go to the remote org through the
  // worker; a write's answer is never shown as such: once it settles, one re-read of that message (the same one a
  // "reaction" event triggers) is committed unless a newer read already landed. A refusal rolls the pill back.
  var extRx = new Map();          // 'org:conv:mid' -> Map(emoji -> { desired, sent, settled })
  var extOrd = new Map();         // org id -> { shown, inflight, probe } (message ids are per remote server)
  var extMenu = null;             // { el, back, backAct, more, orgId, convId, mid, ... }
  var extTaRo = null;             // watches the mounted message box (re-measured when it is shown or resized)
  var EXT_RX_KEEP_MS = 120000;

  function rxViewer(session) {
    var me = session.me || {};
    return { id: me.principal_id != null ? me.principal_id : me.id, display_name: me.display_name || 'You' };
  }

  // Only the thread on screen is painted or acted on: a late answer from another org (whose message ids can be
  // the same numbers) or another thread must never reach this one's rows.
  function isMountedThread(session, convId) {
    var box = root.document.getElementById('ext-thread-view');
    return !!(session && session.org && activeThread && activeThread.orgId === session.org.id
      && activeThread.convId === convId && session.status === 'signed_in' && sessions.get(session.org.id) === session
      && box && !box.hidden && box.dataset.threadKey === convKey(session.org.id, convId));
  }

  function rxOrd(orgId) {
    var o = extOrd.get(orgId);
    if (!o) { o = { shown: new Map(), inflight: new Map(), probe: new Map() }; extOrd.set(orgId, o); }
    return o;
  }

  // Forget one org's (or, with null, every org's) pending reactions, read order and open menu.
  function dropExtRx(orgId) {
    var prefix = orgId == null ? '' : String(orgId) + ':';
    extRx.forEach(function (_v, k) { if (k.indexOf(prefix) === 0) extRx.delete(k); });
    if (orgId == null) extOrd.clear(); else extOrd.delete(orgId);
    if (extMenu && (orgId == null || extMenu.orgId === orgId)) closeExtMenu(false);
  }

  // A messages read whose rows may install reactions; its start stays in inflight until just after the caller's
  // synchronous commit, so no ordering record it is compared against is pruned while it is out.
  function extRead(session, path) {
    var fl = rxOrd(session.org.id).inflight;
    var at = root.performance.now();
    fl.set(at, (fl.get(at) || 0) + 1);
    return workerCall(session, { type: 'request', method: 'GET', path: path })
      .catch(function () { return null; })
      .then(function (res) {
        setTimeout(function () { var n = (fl.get(at) || 1) - 1; if (n > 0) fl.set(at, n); else fl.delete(at); }, 0);
        return { res: res, at: at };
      });
  }

  // The rows a window, page or reconnect read installs: each keeps a newer shown list or becomes the record.
  function extFresh(session, rows, at) {
    var o = rxOrd(session.org.id);
    root.LyraBoard.pruneShown(o.shown, o.inflight, root.performance.now(), EXT_RX_KEEP_MS);
    return root.LyraBoard.reconcileReactions(rows, o.shown, at);
  }

  function dropSettled(session, convId, mid) {
    var k = session.org.id + ':' + convId + ':' + mid;
    var per = extRx.get(k);
    if (!per) return;
    per.forEach(function (w, emoji) { if (w.settled) per.delete(emoji); });
    if (!per.size) extRx.delete(k);
  }

  function extMsg(session, convId, mid) {
    var st = convMsgs.get(convKey(session.org.id, convId));
    var list = (st && st.messages) || [];
    for (var i = 0; i < list.length; i += 1) if (list[i] && Number(list[i].id) === Number(mid)) return list[i];
    return null;
  }

  function extShown(session, convId, m) {
    var per = extRx.get(session.org.id + ':' + convId + ':' + m.id);
    var wish = null;
    if (per && per.size) {
      wish = new Map();
      per.forEach(function (w, emoji) { wish.set(emoji, w.desired); });
    }
    return root.LyraBoard.overlayReactions(m.reactions, wish, rxViewer(session));
  }

  function extCanReact(session, conv, m) {
    var cur = findOrgConv(session, conv.id) || conv;
    return root.LyraBoard.canReact(cur, m) && !(m.sender && m.sender.kind === 'system');
  }

  function extRxRow(session, conv, m) {
    if (!root.LyraReactions) return null;
    return root.LyraReactions.row(extShown(session, conv.id, m), { viewerId: rxViewer(session).id,
      canReact: extCanReact(session, conv, m),
      onToggle: function (emoji) { toggleExtReaction(session, conv, m.id, emoji); } });
  }

  function extRow(mid) {
    return root.document.querySelector('#ext-thread-view .msg[data-ext-msg-id="' + Number(mid) + '"]');
  }

  // Task #451: Home's full picker, on this chat's own reactions. It acts only while this thread and sign-in are on screen.
  function openExtPicker(session, conv, m, anchor, at) {
    var myAuthGen = authGen, gen = session.workerGen, mid = m.id;
    root.LyraReactions.openPicker({ anchor: anchor, at: at, user: host.getViewerId(),
      composer: root.document.querySelector('#ext-thread-view .ext-composer'),
      row: function () { return extRow(mid); },
      live: function () { return isMountedThread(session, conv.id) && isSessionCurrent(session, myAuthGen, gen); },
      mine: function (e) {
        return root.LyraBoard.hasReacted(extShown(session, conv.id, extMsg(session, conv.id, mid) || m), rxViewer(session).id, e);
      },
      onPick: function (e) { toggleExtReaction(session, conv, mid, e); },
      back: function () { var row = extRow(mid); return (anchor && row && row.querySelector('.rx-add')) || row; } });
  }

  function extRxSig(session, conv, m) {
    return JSON.stringify([extShown(session, conv.id, m), extCanReact(session, conv, m)]);
  }

  // Redraw one message's pills in place (focus and scroll kept), in the mounted thread only.
  function paintExtReactions(session, convId, mid) {
    if (!isMountedThread(session, convId) || !root.LyraReactions) return;
    var conv = findOrgConv(session, convId);
    var node = extRow(mid);
    var m = extMsg(session, convId, mid);
    var bubble = node && node.querySelector(':scope > .bubble');
    if (!bubble || !m || !conv) return;
    var ext = extMessageAdapter(session, conv, convMsgs.get(convKey(session.org.id, convId)) || {});
    root.LyraReactions.paint(bubble, ext.rx(m));
    node.dataset.rxSig = extRxSig(session, conv, m);
    rebindExtMenu(session, convId, mid, node);
    syncExtMenuScroll();
  }

  // A repaint replaces the row's pills: when the control an open menu came from is gone, the menu returns the
  // keyboard to its replacement or the row.
  function rebindExtMenu(session, convId, mid, node) {
    var menu = extMenu;
    if (!menu || menu.orgId !== session.org.id || menu.convId !== convId || Number(menu.mid) !== Number(mid)) return;
    if (!menu.back || !menu.back.isConnected || !node.contains(menu.back)) {
      var b = null;
      if (menu.backAct) {
        node.querySelectorAll(menu.backAct.sel).forEach(function (x) {
          if (x.getAttribute(menu.backAct.attr) === menu.backAct.val) b = x;
        });
      }
      menu.back = b || node;
    }
  }

  function toggleExtReaction(session, conv, mid, emoji) {
    var LB = root.LyraBoard;
    if (!isMountedThread(session, conv.id)) return;
    var m = extMsg(session, conv.id, mid);
    if (!m || !extCanReact(session, conv, m)) return;
    var k = session.org.id + ':' + conv.id + ':' + mid;
    var per = extRx.get(k);
    if (!per) { per = new Map(); extRx.set(k, per); }
    var step = LB.rxWant(per.get(emoji), !LB.hasReacted(extShown(session, conv.id, m), rxViewer(session).id, emoji));
    step.entry.settled = false;
    per.set(emoji, step.entry);
    paintExtReactions(session, conv.id, mid);
    if (step.send !== null) runExtReaction(session, conv.id, mid, emoji, step.send);
  }

  // One PUT or DELETE in flight per (message, emoji); then the follow-up asked for meanwhile, or settle and re-read.
  // A refusal (an older remote server answers 403, 405 or fails CORS) drops the wish and says why.
  function runExtReaction(session, convId, mid, emoji, add) {
    var LB = root.LyraBoard;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var k = session.org.id + ':' + convId + ':' + mid;
    workerCall(session, { type: 'request', method: add ? 'PUT' : 'DELETE', path: LB.reactionPath(mid, emoji), body: {} })
      .catch(function () { return null; })
      .then(function (res) {
        if (!isSessionCurrent(session, myAuthGen, gen) || session.status !== 'signed_in') return;
        var per = extRx.get(k);
        var w = per && per.get(emoji);
        if (!w) return;
        var ok = !!(res && res.ok);
        var next = LB.rxDone(w);
        if (ok && next.send !== null) {
          next.entry.settled = false;
          per.set(emoji, next.entry);
          runExtReaction(session, convId, mid, emoji, next.send);
          return;
        }
        if (ok) {
          next.entry.settled = true;       // shown until the re-read below confirms it
          per.set(emoji, next.entry);
          probeExtReactions(session, convId, mid);
          return;
        }
        per.delete(emoji);
        if (!per.size) extRx.delete(k);
        paintExtReactions(session, convId, mid);
        if (host && host.toast) {
          var status = res && res.status;
          var said = res && res.data && res.data.message;
          host.toast(status && status !== 404 && status !== 405 && said ? said
            : 'Reactions are not available on ' + session.org.memo_name + ' yet.', 'bad');
        }
      });
  }

  // Reaction events that arrived while a read was out: re-read each message that is now loaded; forget the rest
  // once no read of this thread is out (or the sign-in is gone).
  function drainPendingRx(session, convId, st) {
    var ids = st && st.pendingRxIds;
    if (!ids || !ids.size) return;
    var on = sessions.get(session.org.id) === session && session.status === 'signed_in' && !signedOut;
    ids.forEach(function (mid) {
      if (on && extMsg(session, convId, mid)) { ids.delete(mid); probeExtReactions(session, convId, mid); }
      else if (!on || (!st.loading && !(st.reading > 0))) ids.delete(mid);
    });
  }

  // The thread's own changes (a repaint that clamps the scroll at the bottom, a scroll the code sets) are not the
  // user scrolling: the open menu takes the settled position so its scroll check only sees the user's.
  function syncExtMenuScroll() {
    var menu = extMenu;
    if (!menu || !menu.scroller || !menu.scroller.isConnected) return;
    menu.scrollTop = menu.scroller.scrollTop;
    menu.scrollLeft = menu.scroller.scrollLeft;
  }

  // Re-read exactly one message and commit its reactions unless a newer read of it already landed.
  function probeExtReactions(session, convId, mid) {
    mid = Number(mid);
    var o = rxOrd(session.org.id);
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var seq = (o.probe.get(mid) || 0) + 1;
    o.probe.set(mid, seq);
    // after=0 reads the newest message, so message #1 is read as the one before #2.
    var q = mid > 1 ? root.LyraBoard.reactionProbeQuery(mid) : 'before=2&limit=1';
    extRead(session, '/api/v1/conversations/' + convId + '/messages?' + q).then(function (r) {
      if (!isSessionCurrent(session, myAuthGen, gen) || session.status !== 'signed_in' || extOrd.get(session.org.id) !== o
          || o.probe.get(mid) !== seq) return;
      var res = r.res;
      var hit = res && res.ok && res.data && (res.data.messages || []).filter(function (x) { return x && Number(x.id) === mid; })[0];
      var m = extMsg(session, convId, mid);
      if (hit && !root.LyraBoard.staleRead(o.shown, mid, r.at)) {
        root.LyraBoard.pruneShown(o.shown, o.inflight, root.performance.now(), EXT_RX_KEEP_MS);
        o.shown.set(mid, { at: r.at, reactions: (hit.reactions || []).slice() });
        if (m) m.reactions = (hit.reactions || []).slice();
      }
      // Committed, stale (what is shown came from a newer read) or unconfirmed: settled wishes stop overlaying.
      dropSettled(session, convId, mid);
      paintExtReactions(session, convId, mid);
    });
  }

  function closeExtMenu(restoreFocus) {
    if (root.LyraReactions) root.LyraReactions.closePicker();   // a chat leaves the screen, or another menu opens
    var menu = extMenu;
    if (!menu) return;
    extMenu = null;
    menu.el.remove();
    root.removeEventListener('pointerdown', menu.onOutside, true);
    root.removeEventListener('resize', menu.onResize);
    if (menu.scroller) menu.scroller.removeEventListener('scroll', menu.onScroll);
    if (menu.ro) menu.ro.disconnect();
    if (restoreFocus && menu.back && menu.back.isConnected) menu.back.focus({ preventScroll: true });
  }

  function extCtxIcon(name, active) {
    var svg = host && host.icon ? host.icon(name, 15) : null;
    return el('span', { class: 'ctx-ico' + (active ? ' is-active' : ''), 'aria-hidden': 'true' }, svg);
  }

  // The local message menu's items, look and keys: the quick emoji, Reply, Copy text on touch, then Copy ID.
  // Star is home-only, so it is left out; a read-only chat keeps Copy ID.
  // selCtx (Task #353): the menu for text selected in this message, Home's: Copy, then Comment where it can.
  function openExtMenu(ev, session, conv, m, ext, selCtx) {
    ev.preventDefault();
    ev.stopPropagation();
    closeExtMenu(false);
    if (!isMountedThread(session, conv.id)) return;
    var LB = root.LyraBoard;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var cur = extMsg(session, conv.id, m.id) || m;
    var row = extRow(cur.id);
    var back = row && row.contains(root.document.activeElement) ? root.document.activeElement : row;
    var backAct = back && back !== row && back.hasAttribute('data-emoji')
      ? { sel: '.rx-pill[data-emoji]', attr: 'data-emoji', val: back.getAttribute('data-emoji') } : null;
    // Every item re-checks that it is still the open menu, its thread is on screen and its session the same sign-in
    // (a held reference to an item of a closed menu acts on nothing).
    function live() {
      var tv = root.document.getElementById('ext-thread-view');
      if (extMenu && extMenu.el === menu && menu.isConnected && tv && tv.getClientRects().length
          && isMountedThread(session, conv.id) && isSessionCurrent(session, myAuthGen, gen)) return true;
      if (extMenu && extMenu.el === menu) closeExtMenu(false);
      return false;
    }
    var menu = el('div', { class: 'ctx-menu msg-menu ext-msg-menu', role: 'menu', 'aria-label': 'Message actions' });
    var status = el('span', { class: 'sr-only', role: 'status', 'aria-live': 'polite' });
    function item(act, ico, label, onclick, extra) {
      var b = el('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': act, onclick: onclick }, ico, label, extra || null);
      menu.append(b);
      return b;
    }
    if (selCtx) {
      var cui = extCommentsUi(session, conv.id) || extCommentsFor(session, conv, convKey(session.org.id, conv.id));
      if (cui && cui.hidePill) cui.hidePill();
      item('copy-selection', extCtxIcon('copy'), el('span', { class: 'ctx-label', text: 'Copy' }),
        function () { if (live()) { closeExtMenu(false); if (host && host.copyText) host.copyText(selCtx.quoteText); } });
      if (cui && !conv.read_only && isGroupConv(conv)) {
        item('comment-selection', extCtxIcon('comment'), el('span', { class: 'ctx-label', text: 'Comment\u2026' }),
          function () { if (live()) { closeExtMenu(false); cui.openCreate(selCtx); } });
      }
    }
    if (!selCtx && extCanReact(session, conv, cur)) {
      menu.append(root.LyraReactions.strip({ reactions: extShown(session, conv.id, cur), viewerId: rxViewer(session).id,
        icon: host && host.icon ? host.icon('react', 17) : null,
        onPick: function (e) { if (live()) { closeExtMenu(true); toggleExtReaction(session, conv, cur.id, e); } },
        onMore: function () {
          if (!live()) return;
          var at = menu.getBoundingClientRect();
          closeExtMenu(false);
          openExtPicker(session, conv, cur, null, at);
        } }));
    }
    if (!selCtx && ext && ext.canReply && ext.canReply(cur)) {
      item('reply', extCtxIcon('reply'), el('span', { class: 'ctx-label', text: 'Reply' }),
        function () { if (live()) { closeExtMenu(false); ext.onReply(cur); } });
    }
    if (!selCtx && cur.body && root.matchMedia('(hover: none), (pointer: coarse)').matches) {
      item('copy-text', extCtxIcon('copy'), el('span', { class: 'ctx-label', text: 'Copy text' }),
        function () { if (live()) { closeExtMenu(true); if (host && host.copyText) host.copyText(cur.body); } });
    }
    // Task #352: Home's Pin item where this org lets the guest pin, and @mention for a person in this chat.
    var pinSt = ensureConvState(convKey(session.org.id, conv.id));
    if (!selCtx && cur.id && !cur.local && pinSt.canPin && !conv.read_only && Array.isArray(pinSt.pins)) {
      var isPinned = pinSt.pins.some(function (p) { return Number(p.message_id) === Number(cur.id); });
      var atCap = !isPinned && typeof pinSt.pinLimit === 'number' && pinSt.pins.length >= pinSt.pinLimit;
      var pinItem = item('pin', extCtxIcon('pin', isPinned), el('span', { class: 'ctx-label', text: isPinned ? 'Unpin message' : 'Pin message' }),
        function () { if (live() && !atCap) { closeExtMenu(true); setExtPinned(session, conv.id, cur.id, !isPinned); } });
      if (atCap) {
        pinItem.disabled = true;
        pinItem.setAttribute('aria-disabled', 'true');
        pinItem.setAttribute('data-tip', (root.LyraPins && root.LyraPins.CAP_TOOLTIP) || 'Too many messages are pinned here. Unpin one first.');
      }
    }
    var sender = cur.sender || {};
    var viewerPid = session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id);
    if (!selCtx && isGroupConv(conv) && !conv.read_only && sender.handle && sender.id !== viewerPid
        && (sender.kind === 'owner' || sender.kind === 'guest' || sender.kind === 'human')) {
      item('mention-person', extCtxIcon('at'), el('span', { class: 'ctx-label', text: '@mention ' + (sender.display_name || sender.handle) }),
        function () {
          if (!live()) return;
          closeExtMenu(false);
          var ta = root.document.querySelector('#ext-thread-view .ext-composer textarea');
          if (!ta) return;
          var v = ta.value;
          var add = (v && !/\s$/.test(v) ? ' ' : '') + '@' + sender.handle + ' ';
          ta.value = v + add;
          ta.focus();
          ta.setSelectionRange(ta.value.length, ta.value.length);
          ta.dispatchEvent(new root.Event('input', { bubbles: true }));
        });
    }
    var ref = selCtx ? null : LB.messageRef(cur);
    if (ref) {
      if (menu.firstChild) menu.append(el('div', { class: 'ctx-sep', role: 'separator' }));
      var label = el('span', { class: 'ctx-label', text: 'Copy ID' });
      var copyBtn = item('copy-id', extCtxIcon('hash'), label, function () {
        if (!live()) return;
        var done = function (ok) {
          if (!copyBtn.isConnected) return;
          if (root.document.activeElement !== copyBtn) copyBtn.focus({ preventScroll: true });
          label.textContent = ok ? 'Copied' : 'Copy failed';
          status.textContent = ok ? 'Copied ' + ref : 'Could not copy ' + ref;
          clearTimeout(copyBtn.copyTimer);
          copyBtn.copyTimer = setTimeout(function () { label.textContent = 'Copy ID'; status.textContent = ''; }, 1600);
        };
        Promise.resolve(host && host.copyText ? host.copyText(ref) : false).then(done, function () { done(false); });
      }, el('span', { class: 'ctx-id tnum', text: ref }));
      copyBtn.setAttribute('data-tip', 'Copy ' + ref);
    }
    if (!menu.firstChild) return;
    menu.append(status);
    root.document.body.append(menu);
    var anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : (row || ev.target);
    var r = anchor.getBoundingClientRect();
    var fromKeys = ev.type === 'keydown' || ev.type === 'click' || !ev.clientX;
    var x, y;
    if (ev.type === 'touch-selection') {
      var sr = selCtx && selCtx.range && typeof selCtx.range.getBoundingClientRect === 'function'
        ? selCtx.range.getBoundingClientRect() : null;
      var cx = ev.clientX || (sr && sr.width ? sr.left + sr.width / 2 : r.left + 24);
      x = cx - menu.offsetWidth / 2;
      var below = sr && sr.height ? sr.bottom + 8 : ev.clientY + 8;
      var above = sr && sr.height ? sr.top - menu.offsetHeight - 8 : ev.clientY - menu.offsetHeight - 8;
      y = (below + menu.offsetHeight <= root.innerHeight - 8 || above < 8) ? below : above;
    } else {
      x = fromKeys ? r.left + (ev.type === 'click' ? 0 : 24) : ev.clientX;
      y = fromKeys ? (ev.type === 'click' ? r.bottom + 4 : r.top + 24) : ev.clientY;
    }
    menu.style.left = Math.max(8, Math.min(x, root.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, root.innerHeight - menu.offsetHeight - 8)) + 'px';
    var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
    var box = root.document.getElementById('ext-thread-view');
    extMenu = {
      el: menu, back: back, backAct: backAct, scroller: scroller,
      orgId: session.org.id, convId: conv.id, mid: cur.id, selection: selCtx && selCtx.quoteText,
      onOutside: function (e) { if (!menu.contains(e.target)) closeExtMenu(false); },
      onResize: function () { closeExtMenu(false); },
      scrollTop: scroller ? scroller.scrollTop : 0, scrollLeft: scroller ? scroller.scrollLeft : 0,
      // The browser can deliver a scroll from before this menu opened, or from a repaint (synced above).
      onScroll: function () {
        var mm = extMenu;
        if (mm && (scroller.scrollTop !== mm.scrollTop || scroller.scrollLeft !== mm.scrollLeft)) closeExtMenu(false);
      },
      // The thread leaves the screen (another tab, the chat list on a phone): the menu goes with it.
      ro: typeof root.ResizeObserver === 'function' ? new root.ResizeObserver(function () {
        if (!box.isConnected || box.hidden || !box.getClientRects().length) closeExtMenu(false);
      }) : null,
    };
    root.addEventListener('pointerdown', extMenu.onOutside, true);
    root.addEventListener('resize', extMenu.onResize);
    if (scroller) scroller.addEventListener('scroll', extMenu.onScroll, { passive: true });
    if (extMenu.ro) extMenu.ro.observe(box);
    menu.addEventListener('keydown', function (e) {
      // The quick emoji are one stop for Up and Down, as on Home; Left and Right move inside them.
      var items = Array.from(menu.querySelectorAll('.rx-strip [tabindex="0"], [role="menuitem"]:not(:disabled, .rx-more)'));
      var i = items.indexOf(root.document.activeElement);
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeExtMenu(true); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
      } else if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault();
        items[e.key === 'Home' ? 0 : items.length - 1].focus();
      } else if (e.key === 'Tab') {
        e.preventDefault();
      }
    });
    menu.querySelector('[role^="menuitem"]').focus();
  }

  // Message rows: Enter, Space or the menu keys open the menu; arrows walk the rows and their controls; past the
  // last row ArrowDown returns to the message box (the board never moves focus on Tab).
  function extRowKey(ev, session, conv, m, ext) {
    var row = ev.currentTarget;
    var LB = root.LyraBoard;
    if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) {
      if (LB.messageRef(m)) openExtMenu(ev, session, conv, m, ext);
      return;
    }
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
    var controls = Array.from(row.querySelectorAll('button:not(:disabled), a[href]')).filter(function (c) {
      return c.getClientRects().length && !c.closest('.md-q');
    });
    if (ev.target !== row) {
      var ci = controls.indexOf(ev.target);
      if (ci < 0) return;
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
        ev.preventDefault();
        var to = ci + (ev.key === 'ArrowRight' ? 1 : -1);
        if (to < 0) row.focus(); else if (to < controls.length) controls[to].focus();
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        row.focus();
      }
      return;
    }
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      // Task #351: a widget action row opens its own list instead of a message menu.
      if (row.classList.contains('lw-audit')) { if (controls[0]) controls[0].click(); return; }
      if (LB.messageRef(m)) openExtMenu(ev, session, conv, m, ext);
      return;
    }
    if (ev.key === 'ArrowRight') {
      if (controls.length) { ev.preventDefault(); controls[0].focus(); }
      return;
    }
    if (ev.key !== 'ArrowUp' && ev.key !== 'ArrowDown') return;
    var list = row.closest('.ext-msg-list');
    var rows = list ? Array.from(list.querySelectorAll('.msg[data-ext-msg-id][tabindex]')) : [];
    var idx = rows.indexOf(row);
    ev.preventDefault();
    if (ev.key === 'ArrowUp' && idx > 0) rows[idx - 1].focus();
    else if (ev.key === 'ArrowDown') {
      if (idx < rows.length - 1) rows[idx + 1].focus();
      else {
        var ta = root.document.querySelector('#ext-thread-view .ext-composer textarea');
        if (ta) ta.focus();
      }
    }
  }

  // The joined-org message box grows like the local one: from one row up to its cap, then scrolls.
  function growExtTa(ta) {
    if (!ta || !ta.isConnected || ta.offsetParent === null || !root.LyraBoard || !root.LyraBoard.growTextarea) return;
    var vv = root.visualViewport;
    var ds = root.document.documentElement.dataset;
    var cap = ds.kbFit ? 40 : ds.kb === '1' && vv ? Math.min(120, vv.height * 0.28) : Math.min(220, root.innerHeight * 0.32);
    root.LyraBoard.growTextarea(ta, cap, 40);
  }

  // The box is re-measured, before it is painted, whenever the composer's width changes, including when it comes
  // back on screen after a resize made while another tab was showing. The row under the box is watched: the box's
  // own growth moves that row but never resizes it, so growing here cannot loop.
  function unwatchExtTa() {
    if (extTaRo) { extTaRo.disconnect(); extTaRo = null; }
  }

  function watchExtTa(ta) {
    unwatchExtTa();
    var row = ta && ta.form && ta.form.querySelector('.composer-row');
    if (!row || typeof root.ResizeObserver !== 'function') return;
    var lastW = -1;
    extTaRo = new root.ResizeObserver(function (entries) {
      var w = entries[entries.length - 1].contentRect.width;
      if (w === lastW) return;
      lastW = w;
      if (w > 0) growExtTa(ta);
    });
    extTaRo.observe(row);
  }

  // Task #351 / #401 Part 2: shared worker-bound widget env (credentials never leave the worker).
  function buildWidgetEnv(session, convId) {
    var caps = session.me && session.me.capabilities;
    var viewerId = session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id);
    var myAuthGen = authGen, myWorkerGen = session.workerGen;
    var cid = convId != null ? Number(convId) : null;
    var talk = extFloatTalk(session, cid);
    var env = {
      scope: 'org:' + session.org.id,
      orgId: session.org.id,
      remote: true,
      viewerId: viewerId,
      orgName: session.org.memo_name,
      supported: !!(caps && caps.widget_v1 === true),
      // Task #356: silent chat only where that org serves it; avatars only for people this chat already shows.
      v2: !!(caps && caps.widget_v2 === true),
      commentsV1: !!(caps && caps.comments_v1 === true),
      commentsWidget: !!(caps && caps.comments_widget_v1 === true),
      get canComment() {
        var c = cid != null ? findOrgConv(session, cid) : null;
        return !!(c && isGroupConv(c) && !c.read_only && extCommentsSupported(session));
      },
      getConvMeta: function () { return cid != null ? talk.convMeta() : null; },
      // The open chat's own controller, or (Task #455) one for this widget while another chat, or none, is open.
      getCommentsUI: function () { return cid != null ? extCommentsUi(session, cid) || talk.ui(env) : null; },
      convId: cid,
      connected: function () {
        return !signedOut && isSessionCurrent(session, myAuthGen, myWorkerGen) && session.status === 'signed_in';
      },
      jump: function (mid, targetConvId) {
        var dest = targetConvId != null ? Number(targetConvId) : cid;
        if (dest != null && dest > 0) openRemoteConv(session.org.id, dest, { jumpMid: mid, activateChats: true });
      },
      person: function (id) {
        if (!isSessionCurrent(session, myAuthGen, myWorkerGen)) return null;
        return extWidgetPerson(session, cid, id);
      },
      resolveImage: function (path) {
        if (!isSessionCurrent(session, myAuthGen, myWorkerGen)) return null;
        return makeAvatarResolver(session)(path);
      },
      api: function (method, path, body) {
        // Task #455: the comments of this widget's own message, read whether or not its chat is open.
        if (method === 'GET' && talk.isChatRead(path)) return talk.api(method, path);
        var chat = /^\/api\/v1\/messages\/\d{1,19}\/widget\/chat(?:\?(?:after_id=\d{1,19}(?:&limit=\d{1,3})?|limit=\d{1,3}))?$/.test(path);
        if (chat ? !(caps && caps.widget_v2 === true) :
          !/^\/api\/v1\/messages\/\d{1,19}\/widget(?:\/bundle\?sha256=[0-9a-f]{64}|\/actions(?:\/\d{1,19})?)?$/.test(path)) {
          return Promise.reject({ status: 0, data: { error: 'not_allowed', message: 'Not a widget request.' } });
        }
        if (!isSessionCurrent(session, myAuthGen, myWorkerGen)) {
          return Promise.reject({ status: 0, data: { error: 'session_changed', message: 'Sign in to ' + session.org.memo_name + ' again.' } });
        }
        var req = { type: 'request', method: method, path: path };
        if (body !== undefined) req.body = body;
        return workerCall(session, req).then(function (res) {
          if (res && res.ok) return res.data;
          throw { status: res ? res.status : 0, data: (res && res.data) || { error: 'remote_error', message: session.org.memo_name + ' did not answer.' } };
        });
      },
    };
    return env;
  }

  function getWidgetEnv(orgId, convId) {
    var id = Number(orgId);
    var session = id > 0 ? sessions.get(id) : null;
    if (signedOut || !session || session.status !== 'signed_in') return null;
    if (!session.sseOpen && session.worker && session.workerNotify && !root.document.hidden) {
      session.sseOpen = true;
      session.workerNotify({ type: 'sse_open' });
    }
    return buildWidgetEnv(session, convId);
  }

  function extMessageAdapter(session, conv, st) {
    var pins = Array.isArray(st.pins) ? st.pins : [];
    var pinMap = new Map();
    pins.forEach(function (pin) {
      var mid = pin && ((pin.message && pin.message.id) != null ? pin.message.id : pin.message_id);
      if (mid != null) pinMap.set(Number(mid), pin);
    });
    var knownHandles = new Set(remoteHandlesForConv(conv, st.messages || []).map(function (p) {
      return String(p.handle || '').toLowerCase();
    }).filter(Boolean));
    var viewerId = session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id);
    var adapter = {
      viewerId: viewerId,
      group: isGroupConv(conv),
      team: !!(root.LyraBoard && typeof root.LyraBoard.isTeam === 'function' && root.LyraBoard.isTeam(conv)),
      isMine: function (m) {
        return !!(m && m.sender && viewerId != null && Number(m.sender.id) === Number(viewerId));
      },
      resolveAvatar: function (person, size, opts) {
        return remoteAvatarEl(session, person, size || 'sm', opts);
      },
      pinInfo: function (mid) {
        return mid != null ? (pinMap.get(Number(mid)) || null) : null;
      },
      mentions: function (_m, handles) {
        return (handles || []).filter(function (h) { return knownHandles.has(String(h).toLowerCase()); });
      },
      onJumpMessage: function (mid) {
        jumpRemoteMessage(session, mid);
      },
      renderImage: function (att) {
        return renderRemoteImage(session, att, conv.id);
      },
      serverUrl: session.org.server_url,       // Task #465: where a large file can be opened
      canDownloadFile: canDownloadRemoteFile,
      onDownloadFile: function (f) {
        downloadRemoteFile(session, f);
      },
      // Task #353: the row's quoted comment stack, from this chat's controller (none for an older org).
      syncComments: function (node, m) {
        var ui = extCommentsUi(session, conv.id);
        if (ui) ui.syncMessageEl(node, m);
      },
      canReply: function (m) {
        return !!(m && m.id != null && !conv.read_only && m.sender && m.sender.kind !== 'system'
          && !(viewerId != null && Number(m.sender.id) === Number(viewerId)));
      },
      onReply: function (m) {
        var sender = m.sender || {};
        var key = convKey(session.org.id, conv.id);
        setConvReply(key, {
          id: m.id,
          senderName: sender.display_name || sender.handle || ('#' + m.id),
          excerpt: String(m.body || '').slice(0, 80),
        });
        renderOpenThread();
        // The chat's message box, never a comment's reply field above it (Task #353 R2).
        var ta = root.document.querySelector('#ext-thread-view .ext-composer textarea');
        if (ta) ta.focus();
      },
      jump: st.jump,
    };
    // Task #335: the local reaction row, React button (Task #451), message menu and row keys.
    adapter.rx = function (m) { return extRxRow(session, conv, m); };
    adapter.canReact = function (m) { return extCanReact(session, conv, m); };
    adapter.openPicker = function (m, anchor) { openExtPicker(session, conv, m, anchor); };
    adapter.menu = function (ev, m) {
      var sel = root.getSelection && root.getSelection();
      if (sel && !sel.isCollapsed) {
        // Task #353 (Home's rule): text selected inside this one message opens Copy and Comment; any other
        // selection keeps the browser's own menu.
        var selCtx = extSelectionFor(m.id);
        if (selCtx) openExtMenu(ev, session, conv, m, adapter, selCtx);
        return;
      }
      if (ev.target.closest && ev.target.closest('a, img, .md-att-ref')) return;
      if (root.LyraBoard.messageRef(m)) openExtMenu(ev, session, conv, m, adapter);
    };
    adapter.key = function (ev, m) { extRowKey(ev, session, conv, m, adapter); };
    if (extCompactRunsSupported(session)) {
      adapter.compactRun = {
        scope: 'org:' + session.org.id,
        convId: conv.id,
        api: extCompactRunApi(session),
        jumpToMessage: function (mid) { jumpExtMessage(session, conv.id, mid); },
      };
    }
    // Task #351: a joined org's widget reads and acts through that org's worker only (its credentials never leave it).
    adapter.widget = function () {
      return buildWidgetEnv(session, conv.id);
    };
    return adapter;
  }

  // Task #351: a widget row rebuilds only for what it shows (rebuilding reloads its frame). The summary the server
  // appends to the body, the live state and a hot-swapped bundle change inside the card; an action row follows its status.
  function extCompactRunsSupported(session) {
    var caps = session && session.me && session.me.capabilities;
    return !!(caps && caps.compact_runs_v1 === true);
  }

  function extCompactRunApi(session) {
    var myAuthGen = authGen;
    var myWorkerGen = session.workerGen;
    return function (method, path) {
      var okPath = method === 'GET' && /^\/api\/v1\/conversations\/\d{1,19}\/compact-runs\/\d{1,19}(?:\?(?:before=\d{1,19}(?:&limit=\d{1,3})?|limit=\d{1,3}))?$/.test(String(path || ''));
      if (!okPath || !extCompactRunsSupported(session)) {
        return Promise.reject({ status: 0, data: { error: 'not_allowed', message: 'Not a compact run request.' } });
      }
      if (!isSessionCurrent(session, myAuthGen, myWorkerGen)) {
        return Promise.reject({ status: 0, data: { error: 'session_changed', message: 'Sign in to ' + session.org.memo_name + ' again.' } });
      }
      return workerCall(session, { type: 'request', method: 'GET', path: path }).then(function (res) {
        if (res && res.ok) return res.data;
        var err = new Error((res && res.data && (res.data.message || res.data.error)) || 'Could not load updates.');
        err.status = res ? res.status : 0;
        err.data = (res && res.data) || null;
        throw err;
      });
    };
  }

  function widgetRowSig(m) {
    if (m.message_kind === 'widget' && m.widget) {
      var sum = m.widget.summary || '', body = m.body || '';
      return [sum && body.endsWith(sum) ? body.slice(0, -sum.length).trim() : body, m.widget.mode];
    }
    if (m.message_kind === 'widget_action' && m.widget_action) return [m.body, m.widget_action.status];
    if (m.message_kind === 'compact_run' && m.compact_run) {
      return ['compact_run', m.compact_run.first_id, m.compact_run.last_id, m.compact_run.count,
        !!m.compact_run.quiet, m.compact_run.unread_count, m.compact_run.title, m.compact_run.latest_summary];
    }
    return m.body;
  }

  function patchMessageListDom(listEl, session, conv, st) {
    var messages = (st && st.messages) || [];
    var ext = extMessageAdapter(session, conv, st || {});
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
      var sig = JSON.stringify([
        widgetRowSig(m), m.reply_to && m.reply_to.id, m.attachments || null,
        m.sender && [m.sender.display_name, m.sender.avatar], !!conv.read_only,
        ext.pinInfo(m.id) ? 1 : 0,
      ]);
      // Reactions change in place (Task #335), so a reaction never rebuilds the row or moves the keyboard.
      var rxSig = extRxSig(session, conv, m);
      if (!node || node.dataset.msgSig !== sig) {
        if (node && m.message_kind === 'compact_run' && host && typeof host.compactRunRow === 'function') {
          host.compactRunRow(m, node, ext);
        } else {
          node = host && typeof host.renderMessage === 'function'
            ? host.renderMessage(m, ext)
            : el('div', { class: 'msg', 'data-ext-msg-id': key, text: String(m.body || '') });
        }
        node.dataset.msgSig = sig;
        node.dataset.rxSig = rxSig;
      } else if (node.dataset.rxSig !== rxSig) {
        node.dataset.rxSig = rxSig;
        var bub = node.querySelector(':scope > .bubble');
        if (bub && root.LyraReactions) root.LyraReactions.paint(bub, ext.rx(m));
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
    var menuRow = extMenu && listEl.querySelector('.msg[data-ext-msg-id="' + Number(extMenu.mid) + '"]');
    if (menuRow) rebindExtMenu(session, conv.id, extMenu.mid, menuRow);
    syncExtMenuScroll();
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

  // At the tail: within 8 px of the bottom. Only there does a new message keep the thread pinned to the bottom.
  function atBottom(scroller) {
    return scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 8;
  }

  // Chats is on screen again: a message that came while it was hidden, with the thread at its tail, is shown once.
  function onChatsVisible() {
    var st = activeThread && convMsgs.get(convKey(activeThread.orgId, activeThread.convId));
    var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
    if (st && st.pendingSnapBottom && scroller && scroller.clientHeight > 0 && scroller.getClientRects().length) {
      st.pendingSnapBottom = false;
      scroller.scrollTop = scroller.scrollHeight;
      st.atTail = true;
    }
    maybeMarkActiveRemoteRead();
  }

  function maybeMarkActiveRemoteRead() {
    if (!activeThread) return;
    var session = sessions.get(activeThread.orgId);
    var conv = session ? findOrgConv(session, activeThread.convId) : null;
    var st = convMsgs.get(convKey(activeThread.orgId, activeThread.convId));
    var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
    if (!session || session.status !== 'signed_in' || !conv || !st || !st.messages.length || !scroller) return;
    // Marking read never moves the scroll (Task #336: a step up, a focus or a tab switch must not snap back).
    if (!isRemoteThreadVisiblyReadable(scroller) || st.hasNewer) return;
    if (atBottom(scroller)) st.atTail = true;
    var B = root.LyraBoard;
    var lastId = B && typeof B.msgEndId === 'function' ? B.msgEndId(st.messages[st.messages.length - 1]) : st.messages[st.messages.length - 1].id;
    if (st.newCount > 0) {
      st.newCount = 0;
      var pill = root.document.querySelector('#ext-thread-view .ext-new-pill');
      if (pill) pill.hidden = true;
    }
    if ((st.readInFlightId || 0) >= lastId) return;
    var serverCursor = Number(conv.last_read_message_id) || 0;
    var needRead = (st.lastMarkedReadId || 0) < lastId
      || (serverCursor < lastId && ((Number(conv.unread_count) || 0) > 0 || (Number(conv.unread_mention_count) || 0) > 0 || !!conv.unread_quiet));
    if (needRead) {
      st.lastMarkedReadId = lastId;
      markRemoteConvRead(session, conv.id, lastId);
    }
  }

  function loadOlderRemoteMessages(session, convId) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    if (!st || st.loading || !st.messages.length) return;
    st.loading = true;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var firstId = st.messages[0].id;
    var crParam = extCompactRunsSupported(session) ? '&compact_runs=1' : '';
    extRead(session, '/api/v1/conversations/' + convId + '/messages?limit=50&before=' + firstId + crParam).then(function (r) {
      var res = r.res;
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      st.loading = false;
      if (!res || !res.ok || !res.data) { drainPendingRx(session, convId, st); return; }
      var older = extFresh(session, res.data.messages || [], r.at);
      var hasMoreBefore = typeof res.data.has_more_before === 'boolean' ? res.data.has_more_before : !!res.data.has_more;
      st.hasMore = hasMoreBefore;
      var B = root.LyraBoard;
      if (B && typeof B.mergeMessages === 'function') {
        st.messages = B.mergeMessages(older, st.messages);
        st.snapRev = (st.snapRev || 0) + 1;
        refetchExtAmbiguousRuns(session, convId, st, myAuthGen, gen);
      } else {
        var seen = new Set(st.messages.map(function (m) { return m.id; }));
        var prepended = older.filter(function (m) { return !seen.has(m.id); });
        st.messages = prepended.concat(st.messages);
        st.snapRev = (st.snapRev || 0) + 1;
      }
      st.atTail = false;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        var prevScrollH = scroller ? scroller.scrollHeight : 0;
        renderOpenThread();
        var afterScroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        if (afterScroller && prevScrollH > 0) {
          afterScroller.scrollTop += Math.max(0, afterScroller.scrollHeight - prevScrollH);
        }
        syncExtMenuScroll();
      }
      drainPendingRx(session, convId, st);
    }).catch(function () {
      if (isSessionCurrent(session, myAuthGen, gen)) { st.loading = false; drainPendingRx(session, convId, st); }
    });
  }

  function loadTimelineDrawer(session, taskId, convId) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    var reqSeq = (st.timelineReqSeq || 0) + 1;
    st.timelineReqSeq = reqSeq;
    var hadErr = !!st.timelineError;
    st.timelineError = '';
    if (hadErr && activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
      renderOpenThread();
    }
    function setTimelineError() {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.timelineReqSeq !== reqSeq) return;
      st.timelineError = 'Could not load timeline.';
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    }
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/tasks/' + taskId + '/timeline' }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.timelineReqSeq !== reqSeq) return;
      if (!res || !res.ok || !res.data || !Array.isArray(res.data.entries)) {
        setTimelineError();
        return;
      }
      st.timelineError = '';
      st.timeline = res.data;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    }).catch(function () {
      setTimelineError();
    });
  }

  function markRemoteConvRead(session, convId, lastMsgId) {
    if (signedOut || !session || session.status !== 'signed_in' || !lastMsgId || sessions.get(session.org.id) !== session) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    st.readInFlightId = Math.max(st.readInFlightId || 0, lastMsgId);
    st.lastMarkedReadId = Math.max(st.lastMarkedReadId || 0, lastMsgId);
    var conv = findOrgConv(session, convId);
    if (conv) {
      var curCursor = Number(conv.last_read_message_id) || 0;
      var curUnread = Math.max(0, Number(conv.unread_count) || 0);
      var curMentions = Math.max(0, Number(conv.unread_mention_count) || 0);
      if (curCursor < lastMsgId) {
        if (st.readWatermarkBase && (Number(conv._confirmedCursor) || 0) < curCursor && st.readWatermarkBase.floor === curCursor) {
          st.readWatermarkBase = {
            cursor: st.readWatermarkBase.cursor,
            floor: lastMsgId,
            unread: st.readWatermarkBase.unread + curUnread,
            mentions: st.readWatermarkBase.mentions + curMentions,
          };
        } else if (!st.readWatermarkBase || curCursor > st.readWatermarkBase.cursor || lastMsgId > st.readWatermarkBase.floor) {
          st.readWatermarkBase = {
            cursor: curCursor,
            floor: lastMsgId,
            unread: curUnread,
            mentions: curMentions,
          };
        }
      }
      applyReadWatermark(conv, lastMsgId, null, st);
      renderChatsSidebar();
      syncProjectsScope();
    }
    workerCall(session, {
      type: 'request',
      method: 'POST',
      path: '/api/v1/conversations/' + convId + '/read',
      body: { last_read_message_id: lastMsgId },
    }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (res && res.ok) {
        st.readAckedId = Math.max(st.readAckedId || 0, lastMsgId);
        if (st.readInFlightId <= lastMsgId) st.readInFlightId = 0;
        if (!session.convReadFloors) session.convReadFloors = new Map();
        session.convReadFloors.set(convId, Math.max(session.convReadFloors.get(convId) || 0, lastMsgId));
        broadcastInvalidate('read', session.org.id, convId);
        var curConv = findOrgConv(session, convId);
        var curLastId = Number(curConv && curConv.last && curConv.last.id) || 0;
        if (st.needsPostReadRefresh || curLastId > lastMsgId) {
          st.needsPostReadRefresh = false;
          refreshOrgConversations(session);
        }
      } else {
        if (st.readInFlightId <= lastMsgId) st.readInFlightId = 0;
        if (st.lastMarkedReadId <= lastMsgId) st.lastMarkedReadId = st.readAckedId || 0;
        if (st.readWatermarkBase && st.readWatermarkBase.floor <= lastMsgId) st.readWatermarkBase = null;
        st.needsPostReadRefresh = false;
        refreshOrgConversations(session);
      }
    }).catch(function () {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (st.readInFlightId <= lastMsgId) st.readInFlightId = 0;
      if (st.lastMarkedReadId <= lastMsgId) st.lastMarkedReadId = st.readAckedId || 0;
      if (st.readWatermarkBase && st.readWatermarkBase.floor <= lastMsgId) st.readWatermarkBase = null;
      st.needsPostReadRefresh = false;
      refreshOrgConversations(session);
    }).finally(function () {
      if (st.readInFlightId <= lastMsgId) st.readInFlightId = 0;
    });
  }

  function refetchExtAmbiguousRuns(session, convId, st, myAuthGen, gen, onlyId) {
    if (!extCompactRunsSupported(session)) return;
    var targets = host && typeof host.ambiguousCompactRuns === 'function' ? host.ambiguousCompactRuns(st.messages) : [];
    if (!st.refetchingRuns || typeof st.refetchingRuns.get !== 'function') st.refetchingRuns = new Map();
    if (!st.refetchedRev || typeof st.refetchedRev.get !== 'function') st.refetchedRev = new Map();
    var active = new Set((targets || []).map(function (t) { return t.id; }));
    st.refetchedRev.forEach(function (_v, k) { if (!active.has(k)) st.refetchedRev.delete(k); });
    if (!targets || !targets.length) return;
    var curRev = st.snapRev || 0;
    targets.forEach(function (target) {
      if (onlyId != null && target.id !== onlyId) return;
      if (st.refetchingRuns.has(target.id) || st.refetchedRev.get(target.id) === curRev) return;
      var flight = Object.assign({}, target, { snapRev: curRev });
      st.refetchingRuns.set(target.id, flight);
      st.refetchedRev.set(target.id, curRev);
      extRead(session, '/api/v1/conversations/' + convId + '/messages?limit=1&around=' + target.id + '&compact_runs=1').then(function (r) {
        if (!isSessionCurrent(session, myAuthGen, gen) || !r || !r.res || !r.res.ok || !r.res.data) return;
        if ((st.snapRev || 0) !== flight.snapRev) return;
        var inc = extFresh(session, r.res.data.messages || [], r.at);
        var res = host && typeof host.reconcileCompactRefetch === 'function'
          ? host.reconcileCompactRefetch(st.messages, inc, flight)
          : null;
        if (!res || !res.applied) return;
        st.messages = res.messages;
        st.snapRev = (st.snapRev || 0) + 1;
        if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) renderOpenThread();
      }).catch(function () {}).finally(function () {
        if (st.refetchingRuns.get(target.id) === flight) st.refetchingRuns.delete(target.id);
        if (isSessionCurrent(session, myAuthGen, gen) && (st.snapRev || 0) !== flight.snapRev) {
          refetchExtAmbiguousRuns(session, convId, st, myAuthGen, gen, target.id);
        }
      });
    });
  }

  function refreshOpenThread(session, convId, markReadIfVisible, jumpMid, forceTail) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    var crParam = extCompactRunsSupported(session) ? '&compact_runs=1' : '';
    var path = '/api/v1/conversations/' + convId + '/messages?limit=50' + (jumpMid ? ('&around=' + jumpMid) : '') + crParam;
    st.reading = (st.reading || 0) + 1;
    return extRead(session, path).then(function (r) {
      st.reading = Math.max(0, (st.reading || 1) - 1);
      try { applyRead(r); } finally { drainPendingRx(session, convId, st); }
    }).catch(function () {});

    function applyRead(r) {
      var res = r.res;
      if (!isSessionCurrent(session, myAuthGen, gen) || !res || !res.ok || !res.data) return;
      // A window read that started before a newer read of a message keeps that message's newer reactions.
      var incoming = extFresh(session, res.data.messages || [], r.at);
      var B = root.LyraBoard;
      var endOf = function (m) { return B && typeof B.msgEndId === 'function' ? B.msgEndId(m) : (m ? m.id : 0); };
      var prevMax = st.messages.length ? endOf(st.messages[st.messages.length - 1]) : 0;
      var oldestExisting = st.messages.length ? st.messages[0].id : Infinity;
      var newestExisting = st.messages.length ? endOf(st.messages[st.messages.length - 1]) : -Infinity;
      var oldestIncoming = incoming.length ? incoming[0].id : Infinity;
      var newestIncoming = incoming.length ? endOf(incoming[incoming.length - 1]) : -Infinity;
      var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
      var canMeasure = !!(scroller && scroller.clientHeight > 0 && scroller.getClientRects().length);
      var wasAtBottom = canMeasure ? atBottom(scroller) : !!st.atTail;
      var apiHasMoreBefore = typeof res.data.has_more_before === 'boolean' ? res.data.has_more_before : !!res.data.has_more;
      var apiHasMoreAfter = typeof res.data.has_more_after === 'boolean' ? res.data.has_more_after : false;
      var overlaps = st.messages.length > 0 && incoming.length > 0
        && Math.max(oldestExisting, oldestIncoming) <= Math.min(newestExisting, newestIncoming);
      if ((jumpMid || st.hasNewer) && !overlaps && incoming.length > 0) {
        st.messages = incoming;
        st.snapRev = (st.snapRev || 0) + 1;
        if (st.refetchedRev && typeof st.refetchedRev.clear === 'function') st.refetchedRev.clear();
        st.hasMore = apiHasMoreBefore;
        st.hasNewer = apiHasMoreAfter;
      } else {
        if (B && typeof B.mergeMessages === 'function') {
          st.messages = B.mergeMessages(st.messages, incoming);
          st.snapRev = (st.snapRev || 0) + 1;
          refetchExtAmbiguousRuns(session, convId, st, myAuthGen, gen);
        } else {
          var byId = new Map();
          st.messages.forEach(function (m) { byId.set(m.id, m); });
          incoming.forEach(function (m) { byId.set(m.id, m); });
          st.messages = Array.from(byId.values()).sort(function (a, b) { return a.id - b.id; });
          st.snapRev = (st.snapRev || 0) + 1;
        }
        if (!(oldestExisting < oldestIncoming)) {
          st.hasMore = apiHasMoreBefore;
        }
        if (jumpMid) {
          if (!(newestExisting > newestIncoming)) st.hasNewer = apiHasMoreAfter;
        } else {
          st.hasNewer = false;
        }
      }
      if (forceTail) st.jump = null;
      if (!canMeasure && wasAtBottom && !jumpMid && st.messages.length && endOf(st.messages[st.messages.length - 1]) > prevMax) {
        st.pendingSnapBottom = true;            // hidden now: shown once when Chats is back on screen
      }
      if (jumpMid || forceTail || wasAtBottom) {
        st.newCount = 0;
      } else if (st.messages.length) {
        var addedNew = st.messages.filter(function (m) { return endOf(m) > prevMax; }).length;
        if (addedNew > 0) st.newCount += addedNew;
      }
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        var focusRunId = res.data.focus_compact_run_id;
        var focusRunMsgId = res.data.focus_message_id;
        renderOpenThread({ stickBottom: !!forceTail || (wasAtBottom && !jumpMid), jumpMid: focusRunId != null ? focusRunId : jumpMid });
        if (focusRunId != null && host && typeof host.ensureCompactRuns === 'function') {
          host.ensureCompactRuns().then(function (ui) {
            var runMsg = st.messages.filter(function (m) { return m && m.id === focusRunId && m.compact_run; })[0];
            var rEl = root.document.querySelector('#ext-thread-view .ext-msg-list [data-ext-msg-id="' + focusRunId + '"]');
            var convCur = findOrgConv(session, convId);
            if (ui && runMsg && rEl && convCur && isMountedThread(session, convId)) {
              ui.open(rEl, runMsg, { targetId: focusRunMsgId != null ? focusRunMsgId : jumpMid, ext: {
                scope: 'org:' + session.org.id, convId: convId, api: extCompactRunApi(session),
                jumpToMessage: function (mid) { jumpExtMessage(session, convId, mid); },
              } });
            }
          }, function () {});
        }
        var postScroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        if (markReadIfVisible && !jumpMid && !st.hasNewer && st.messages.length && isRemoteThreadVisiblyReadable(postScroller)) {
          var lastId = endOf(st.messages[st.messages.length - 1]);
          st.lastMarkedReadId = lastId;
          markRemoteConvRead(session, convId, lastId);
        }
      }
    }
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

  // --- Task #352: a joined org's thread with Home's parts ---------------------------------------------------------
  // The header, task strip, pinned bar, search and members come from Home's renderers (through host) for the guest
  // the viewer is on that org; actions the guest has no right to on that org are left out, never shown disabled.
  var extMembers = null;          // { key, dialog, trigger }
  var extPinPop = null;
  var extPinBackdrop = null;

  function extOrgLine(session, opts) {
    var org = session.org || {};
    var name = org.memo_name || '';
    var tip = 'Signed in to ' + (name || 'this org') + ' as ' + (org.username || 'a guest');
    if (opts && opts.group) {
      if (opts.compact) {
        return el('span', { class: 'ext-org-line is-group', 'data-tip': tip },
          el('span', { class: 'ext-org-name', text: name }));
      }
      return el('span', { class: 'ext-org-line is-group', 'data-tip': tip },
        el('span', { class: 'ext-thread-context' },
          el('span', { class: 'ext-org-name', text: name }),
          ' · as ' + (org.username || '')));
    }
    return el('span', { class: 'ext-org-line', 'data-tip': tip },
      el('span', { class: 'ext-thread-context' },
        el('span', { class: 'ext-org-name', text: name }),
        ' · as ' + (org.username || '')));
  }

  function extThreadGroup(session, conv) {
    var B = root.LyraBoard;
    return B && isGroupConv(conv) ? B.groupContext(conv, session.projects || []) : { project: null, task: null };
  }

  function extHeaderSig(session, conv, key) {
    var g = extThreadGroup(session, conv);
    var t = g.task;
    var st = ensureConvState(key);
    var members = (Array.isArray(conv.members) ? conv.members : []).map(function (p) {
      return p ? [p.id, p.display_name, p.handle, p.status, p.avatar_url || (p.avatar && p.avatar.image) || ''].join(':') : '';
    }).join('|');
    return JSON.stringify([conv.id, conv.kind, conv.title, conv.project_id, conv.read_only, members,
      g.project ? [g.project.id, g.project.name, g.project.pm && g.project.pm.id, g.project.pm_principal_id] : null,
      t ? [t.id, t.status, t.priority, t.kind, t.title, t.leader_id, (t.now || []).length] : null, g.leaderId,
      session.org.memo_name, session.org.username, session.org.server_url,
      !!(st.search && st.search.open), !!(extMembers && extMembers.key === key), host && host.isPhone && host.isPhone()]);
  }

  // Task #352 / #500: a joined org's chat header, built inside federation.js so Home's cold app.js skips it.
  function buildExtThreadHeader(c, ctx) {
    var B = root.LyraBoard;
    var projects = ctx.projects || [];
    var phone = !!(host && host.isPhone && host.isPhone());
    var back = h('button', { type: 'button', class: 'conv-back quiet ext-back-btn ctl-face is-icon', 'aria-label': 'Back to conversations',
      onclick: ctx.onBack }, host.icon('back', 18),
      h('span', { class: 'count-badge conv-back-badge', hidden: true, 'aria-hidden': 'true' }),
      h('span', { class: 'sr-only', text: 'Conversations' }));
    host.syncBackUnread(back);
    var search = h('button', { type: 'button', class: 'icon-btn conv-search-btn ext-search-btn ctl-face is-icon', 'aria-label': 'Search this chat',
      'data-tip': 'Search this chat (F)', 'aria-expanded': String(!!ctx.searchOpen), 'aria-controls': ctx.searchId,
      onclick: ctx.onSearch }, host.icon('search', 17));
    var sub = function (facts, orgOpts) {
      return h('span', { class: 'who-sub' }, ctx.orgLine(orgOpts), facts ? h('span', { class: 'ext-who-facts', text: ' · ' + facts }) : null);
    };
    var people = (Array.isArray(c.members) ? c.members : []).filter(function (p) { return p && typeof p === 'object'; });
    if (!B.isGroup(c)) {
      var others = people.filter(function (p) { return p.id !== ctx.viewerId; });
      var peer = c.kind === 'agent_guest' ? others.find(function (p) { return p.kind !== 'guest'; }) || others[0] : others[0];
      var facts0 = [peer && peer.handle ? '@' + peer.handle : null, c.read_only ? 'read only' : null].filter(Boolean).join(' · ');
      return [back, ctx.resolveAvatar(peer || {}, 'md', { status: null }),
        h('div', { class: 'conv-who' }, h('div', { class: 'who-name' }, h('span', { text: peer ? peer.display_name || peer.handle : convTitle(c, ctx) })),
          sub(facts0, { group: false })), search];
    }
    var g = B.groupContext(c, projects);
    var kind = c.kind;
    var task = g.task;
    var thread = !!(task && isThread(task));
    var roster = people.filter(function (p) { return p.status == null || p.status === 'admitted'; });
    var n = roster.length;
    var pm = roster.find(function (p) { return p.id === (g.leaderId != null ? g.leaderId : g.project && g.project.pm && g.project.pm.id); });
    var members = n + ' ' + (n === 1 ? 'member' : 'members');
    var project = c.project_id == null ? '' : 'Project #' + c.project_id;
    var facts = phone ? members + ' ›'
      : kind === 'project' ? [project, pm ? 'managed by ' + pm.display_name : 'no manager', members].filter(Boolean).join(', ') : '';
    var title = h('span', { class: 'who-name' }, h('span', { text: convTitle(c, ctx) }),
      h('span', { class: 'tag-group is-' + (thread ? 'thread' : kind), text: groupKindLabel(kind, task) }),
      thread && task.status === 'closed' ? h('span', { class: 'thread-closed-pill', text: 'Closed' })
        : task ? h('span', { class: 'pill ' + taskStatusCls(task.status), text: taskStatusLabel(task) }) : null);
    var face;
    if (kind === 'project') face = ctx.resolveProjectAvatar(g.project || convProject(c, projects), 'md');
    else if (task) {
      var where = g.project ? ' · Project #' + g.project.id + ' (' + g.project.name + ')' : project ? ' · ' + project : '';
      var tip = [(thread ? 'Thread' : 'Task') + ' #' + task.id + where,
        'Status: ' + taskStatusLabel(task) + ' · Priority: ' + stateLabel(PRIORITIES, task.priority != null ? task.priority : 1)].join('\n');
      face = h('span', { class: 'task-badge-static' + (thread ? ' is-thread' : ''), 'data-tip': tip, 'data-tip-full': '' },
        taskBadge(task, { size: 'lg' }));
    } else face = groupTile(kind);
    var names = roster.map(function (p) { return p.display_name || p.handle; }).join(', ');
    var trigger = function (cls) {
      var kids = Array.prototype.slice.call(arguments, 1);
      return h.apply(null, ['button', { type: 'button', class: cls, 'aria-label': 'Members and roles, ' + n + ': ' + names,
        'data-tip': 'Members and roles', 'data-conv-id': c.id, 'aria-haspopup': 'dialog', 'aria-expanded': String(!!ctx.membersOpen),
        onclick: function (ev) { ctx.onMembers(ev.currentTarget); } }].concat(kids));
    };
    var who = h('span', { class: 'conv-who' }, title, sub(facts, { group: true, compact: phone }));
    var stack = h('span', { class: 'avatar-stack' }, roster.slice(0, 4).map(function (p) {
      var f = ctx.resolveAvatar(p, 'sm', { label: p.display_name });
      f.dataset.tip = p.display_name || p.handle || '';
      return f;
    }));
    var pill = trigger('group-stack gs-btn', stack, h('span', { class: 'tnum', text: String(n) }), h('span', { 'aria-hidden': 'true', text: '›' }));
    return [back].concat(phone ? [trigger('gs-mobile', face, who)] : [face, who], [pill, search]);
  }

  function paintExtHeader(box, session, conv, key) {
    var head = box.querySelector('.ext-thread-head');
    if (!head || !host) return;
    var sig = extHeaderSig(session, conv, key);
    if (head.dataset.sig === sig) return;
    var ae = root.document.activeElement;
    var refocus = ae && head.contains(ae)
      ? ['.ext-search-btn', '.gs-btn', '.gs-mobile', '.ext-back-btn', '.conv-face-btn', '.task-badge-btn'].filter(function (s) { return ae.matches(s); })[0] : null;
    var nodes;
    try {
      nodes = buildExtThreadHeader(conv, {
        orgId: session.org.id,
        viewerId: session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id),
        projects: session.projects || [],
        resolveAvatar: function (person, size, opts) { return remoteAvatarEl(session, person, size, opts); },
        resolveProjectAvatar: function (proj, size, opts) { return remoteProjectAvatarEl(session, proj, size, opts); },
        orgLine: function (opts) { return extOrgLine(session, opts); },
        searchId: 'ext-thread-search',
        searchOpen: !!(ensureConvState(key).search && ensureConvState(key).search.open),
        membersOpen: !!(extMembers && extMembers.key === key),
        onBack: function () {
          closeRemoteThread();
          if (host && host.exitRemoteThread) host.exitRemoteThread();
        },
        onSearch: function () {
          var s = ensureConvState(key).search;
          if (s && s.open) closeExtSearch(true, true); else openExtSearch();
        },
        onMembers: function (trigger) { openExtMembers(session, conv.id, trigger); },
      });
    } catch (err) {
      if (root.console) root.console.error('Joined Org header could not be drawn', err);
      return;                                   // the last header stays; the thread and its composer are unaffected
    }
    head.dataset.sig = sig;
    head.className = 'conv-header ext-thread-head' + (isGroupConv(conv) ? ' is-group' : '');
    head.replaceChildren.apply(head, nodes.filter(Boolean));
    if (refocus) {
      var again = Array.from(head.querySelectorAll(refocus)).filter(function (n) { return n.getClientRects().length; })[0];
      if (again) again.focus({ preventScroll: true });
    }
  }

  // The task strip: Home's lines for this org's task; it opens the task's timeline (Home's strip opens its history).
  function paintExtStrip(box, session, conv, key) {
    var strip = box.querySelector('.ext-task-strip');
    if (!strip) return;
    var task = conv.task_id != null ? extThreadGroup(session, conv).task : null;
    if (!task || !host || typeof host.taskStrip !== 'function') { strip.hidden = true; return; }
    host.taskStrip(strip, task, { nameId: 'ext-task-strip-name', always: true });
    strip.setAttribute('aria-expanded', String(ensureConvState(key).drawer === 'timeline'));
  }

  // --- Pinned bar (Home's LyraPins, its own bar and popover) ---
  // One instance at a time, kept here (not only on its bar): a chat that goes away destroys it, which closes and
  // empties the popover and backdrop and removes every listener it added (Task #352 R2).
  var extPinsInst = null;
  var extPinsBar = null;

  function extPinLayer() {
    if (!extPinPop || !extPinPop.isConnected) {
      extPinBackdrop = el('div', { class: 'pinned-backdrop ext-pinned-backdrop', hidden: true });
      extPinPop = el('div', { class: 'pinned-popover ext-pinned-popover', role: 'dialog', 'aria-labelledby': 'ext-pinned-popover-title', hidden: true });
      root.document.body.append(extPinBackdrop, extPinPop);
    }
  }

  function destroyExtPins() {
    var inst = extPinsInst;
    extPinsInst = null;
    extPinsBar = null;
    if (inst) inst.destroy();
    if (extPinPop) { extPinPop.hidden = true; extPinPop.replaceChildren(); }
    if (extPinBackdrop) extPinBackdrop.hidden = true;
  }

  // Everything a joined chat lays over the board (its pins list, members drawer, menus) leaves with that chat:
  // on a switch, a failed build, closing the thread and signing out.
  function teardownExtOverlays() {
    destroyExtPins();
    closeExtMembers(false, true);
    closeExtMenu(false);
    dropExtComments();                              // Task #353: its comment sheet, pill and caches too
    if (activeThread && host && typeof host.resetCompactRuns === 'function') host.resetCompactRuns('org:' + activeThread.orgId);
    if (host && typeof host.leaveWidgets === 'function') host.leaveWidgets();   // Task #356: no card floats past its chat
  }

  // The chat on screen lets go of its search (timer, reads) and its overlays, always before its key leaves the view.
  function releaseExtThread(key) {
    var v = key ? convMsgs.get(key) : null;
    if (v) cancelExtSearch(v.search);
    teardownExtOverlays();
  }

  function extPinsUi(box, session, convId) {
    var bar = box.querySelector('.ext-pinned-bar');
    if (!bar || !root.LyraPins) return null;
    if (extPinsInst && extPinsBar === bar) return extPinsInst;
    destroyExtPins();
    extPinLayer();
    var B = root.LyraBoard;
    extPinsBar = bar;
    extPinsInst = root.LyraPins.create({
      bar: bar, popover: extPinPop, backdrop: extPinBackdrop, titleId: 'ext-pinned-popover-title', board: B,
      icon: function (name, size) { return host && host.icon ? host.icon(name, size) : null; },
      avatar: function (person, size) { return remoteAvatarEl(session, person, size, { status: null }); },
      shortTime: function (ts) { return host && host.shortTime ? host.shortTime(ts) : ''; },
      fullTime: function (ts) { return host && host.fullTime ? host.fullTime(ts) : ''; },
      isPhone: function () { return !!(host && host.isPhone && host.isPhone()); },
      onBeforeOpen: function () { closeExtMenu(false); },
      onJump: function (mid) { jumpExtMessage(session, convId, mid); },
      onUnpin: function (mid) { setExtPinned(session, convId, mid, false); },
      onBarArrow: function (dir) {
        var tv = root.document.getElementById('ext-thread-view');
        var target = dir < 0 ? (tv && (tv.querySelector('.ext-task-strip:not([hidden])') || tv.querySelector('.ext-search-btn')))
          : extFirstRowOrComposer(tv);
        if (target) { target.focus(); return true; }
        return false;
      },
      onEmptyFocus: function () {
        var ta = root.document.querySelector('#ext-thread-view .ext-composer textarea');
        if (ta) ta.focus();
      },
    });
    return extPinsInst;
  }

  function extFirstRowOrComposer(tv) {
    return tv && (tv.querySelector('.ext-msg-list .msg[data-ext-msg-id][tabindex]') || tv.querySelector('.ext-composer textarea'));
  }

  function closeExtPinsPopover() {
    if (extPinsInst && extPinsInst.isOpen()) extPinsInst.closePopover(false);
  }

  function paintExtPins(box, session, conv, key) {
    var bar = box.querySelector('.ext-pinned-bar');
    if (!bar) return;
    var st = ensureConvState(key);
    if (st.pinsError) {
      if (extPinsInst && extPinsBar === bar) extPinsInst.setPins([], {});
      bar.hidden = false;
      bar.classList.add('is-error');
      bar.replaceChildren(el('span', { class: 'muted ext-pins-error', role: 'alert', text: 'Pinned messages could not be loaded.' }),
        el('button', { type: 'button', class: 'quiet ext-pins-retry ctl-face', text: 'Retry', onclick: function () { loadExtPins(session, conv.id); } }));
      return;
    }
    if (bar.classList.contains('is-error')) { bar.classList.remove('is-error'); bar.replaceChildren(); bar.hidden = true; }
    if (!st.pins) return;
    var ui = extPinsUi(box, session, conv.id);
    if (!ui) {
      if (host && host.ensurePins) host.ensurePins().then(function () { if (isMountedThread(session, conv.id)) renderOpenThread(); }, function () {});
      return;
    }
    // A read-only chat offers no Unpin, whatever the org says about pinning (as on Home).
    ui.setPins(st.pins, { limit: st.pinLimit, canPin: !!st.canPin && !conv.read_only });
  }

  function loadExtPins(session, convId) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var st = ensureConvState(convKey(session.org.id, convId));
    var reqSeq = (st.pinsReqSeq || 0) + 1;
    st.pinsReqSeq = reqSeq;
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/conversations/' + convId + '/pins' }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.pinsReqSeq !== reqSeq) return;
      if (!res || !res.ok || !res.data || !Array.isArray(res.data.pins)) throw new Error('pins');
      st.pinsError = '';
      st.pins = res.data.pins;
      st.pinLimit = typeof res.data.limit === 'number' ? res.data.limit : null;
      st.canPin = res.data.can_pin === true;
    }).catch(function () {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.pinsReqSeq !== reqSeq) return;
      st.pinsError = 'Could not load pins.';
    }).then(function () {
      if (st.pinsReqSeq === reqSeq && isSessionCurrent(session, myAuthGen, gen) && isMountedThread(session, convId)) renderOpenThread();
    });
  }

  function setExtPinned(session, convId, mid, pin) {
    var conv = findOrgConv(session, convId);
    if (!conv || conv.read_only) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    workerCall(session, { type: 'request', method: pin ? 'PUT' : 'DELETE', path: '/api/v1/conversations/' + convId + '/pins/' + Number(mid), body: pin ? {} : undefined })
      .then(function (res) {
        if (!isSessionCurrent(session, myAuthGen, gen)) return;
        if (!res || !res.ok) {
          var msg = res && res.data && (res.data.message || res.data.error);
          if (host && host.toast) host.toast(msg ? String(msg) : (pin ? 'Could not pin the message.' : 'Could not unpin the message.'), 'bad');
        }
        loadExtPins(session, convId);
      }, function () {
        if (isSessionCurrent(session, myAuthGen, gen) && host && host.toast) host.toast(pin ? 'Could not pin the message.' : 'Could not unpin the message.', 'bad');
      });
  }

  function jumpExtMessage(session, convId, mid) {
    if (!isMountedThread(session, convId)) return;
    var st = convMsgs.get(convKey(session.org.id, convId));
    var B = root.LyraBoard;
    var hitRun = (st && B && typeof B.msgContainsId === 'function')
      ? (st.messages || []).filter(function (m) { return m && m.message_kind === 'compact_run' && B.msgContainsId(m, mid); })[0]
      : null;
    if (hitRun) {
      renderOpenThread({ jumpMid: hitRun.id });
      if (host && typeof host.ensureCompactRuns === 'function') {
        host.ensureCompactRuns().then(function (ui) {
          var rEl = root.document.querySelector('#ext-thread-view .ext-msg-list [data-ext-msg-id="' + hitRun.id + '"]');
          if (ui && rEl && isMountedThread(session, convId)) {
            ui.open(rEl, hitRun, { targetId: Number(mid), ext: {
              scope: 'org:' + session.org.id, convId: convId, api: extCompactRunApi(session),
              jumpToMessage: function (x) { jumpExtMessage(session, convId, x); },
            } });
          }
        }, function () {});
      }
      return;
    }
    if (extMsg(session, convId, mid)) renderOpenThread({ jumpMid: Number(mid) });
    else openRemoteConv(session.org.id, convId, { jumpMid: Number(mid) });
  }

  function extTime(ts) {
    return typeof ts === 'number' && isFinite(ts) && ts > 0 ? ts : null;
  }

  // --- In-chat search: Home's bar and result list, reading this org's message search ---
  // A search belongs to one chat of one sign-in and one input: its timer and reads are cancelled when the text
  // changes, the chat goes, the search closes or the session ends, and an answer counts only while all still hold.
  function extSearchState(key) {
    var st = ensureConvState(key);
    if (!st.search) st.search = { open: false, q: '', results: [], sel: 0, loading: false, error: '', shown: false, seq: 0, timer: 0, ctx: null };
    return st.search;
  }

  function cancelExtSearch(s) {
    if (!s) return;
    clearTimeout(s.timer);
    s.timer = 0;
    s.seq += 1;
    s.loading = false;
  }

  function cancelExtSearchFor(prefix) {
    convMsgs.forEach(function (v, k) { if (v.search && (prefix == null || k.indexOf(prefix) === 0)) cancelExtSearch(v.search); });
  }

  // The bound chat is still the one on screen, through the same sign-in, with this input in it.
  function extSearchLive(c) {
    var tv = root.document.getElementById('ext-thread-view');
    return !!(c && !signedOut && tv && tv.dataset.threadKey === c.key && c.input.isConnected && tv.contains(c.input)
      && isMountedThread(c.session, c.convId) && isSessionCurrent(c.session, c.authGen, c.gen));
  }

  function buildExtSearchBar(session, conv, key) {
    var input = el('input', { type: 'search', class: 'ext-ts-input', placeholder: 'Search this chat', autocomplete: 'off', spellcheck: 'false',
      role: 'combobox', 'aria-expanded': 'false', 'aria-autocomplete': 'list', 'aria-controls': 'ext-ts-results', 'aria-label': 'Search this chat' });
    var count = el('span', { class: 'ts-count tnum ext-ts-count', 'aria-live': 'polite' });
    var close = el('button', { type: 'button', class: 'icon-btn ts-close ctl-face is-icon', 'aria-label': 'Close search', 'data-tip': 'Close search (Esc)',
      onclick: function () { closeExtSearch(true, true); } }, host && host.icon ? host.icon('close', 15) : '×');
    var list = el('ul', { id: 'ext-ts-results', class: 'ts-results ext-ts-results', role: 'listbox', 'aria-label': 'Matching messages', hidden: true });
    var bar = el('div', { id: 'ext-thread-search', class: 'thread-search ext-thread-search', role: 'search', 'aria-label': 'Search this chat', hidden: true },
      el('div', { class: 'ts-bar' }, host && host.icon ? host.icon('search', 16) : null, input, count, close), list);
    var ctx = { key: key, session: session, convId: conv.id, input: input, authGen: authGen, gen: session.workerGen };
    var s = extSearchState(key);
    s.ctx = ctx;
    input.addEventListener('input', function () {
      var cur = extSearchState(key);
      // The earlier query's timer, read and matches end now: nothing of it can be shown or clicked any more.
      cancelExtSearch(cur);
      cur.q = ''; cur.results = []; cur.sel = 0; cur.error = '';
      cur.shown = true;
      cur.loading = !!input.value.trim();
      cur.timer = setTimeout(function () { cur.timer = 0; runExtSearch(ctx); }, 180);
      paintExtSearch(key);
    });
    input.addEventListener('focus', function () {
      var cur = extSearchState(key);
      if (input.value.trim() && !cur.shown) { cur.shown = true; paintExtSearch(key); }
    });
    input.addEventListener('keydown', function (ev) {
      var cur = extSearchState(key);
      var n = cur.results.length;
      if (ev.isComposing) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        if (cur.shown && n) { cur.shown = false; paintExtSearch(key); } else closeExtSearch(true, true);
      } else if ((ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && n) {
        ev.preventDefault();
        if (!cur.shown) cur.shown = true;
        else cur.sel = (cur.sel + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
        paintExtSearch(key);
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        // Enter on the same query walks the matches: the selected one opens, the next Enter takes the next.
        if (n && cur.q === input.value.trim()) {
          pickExtResult(ctx, cur.sel);
          cur.sel = (cur.sel + 1) % n;
        } else {
          cancelExtSearch(cur);
          cur.shown = true;
          runExtSearch(ctx);
        }
      }
    });
    return bar;
  }

  function runExtSearch(c) {
    var s = extSearchState(c.key);
    if (s.ctx !== c || !extSearchLive(c)) { cancelExtSearch(s); return; }
    var q = c.input.value.trim();
    var B = root.LyraBoard;
    var seq = ++s.seq;
    if (!B || !B.searchable(q)) {
      s.q = ''; s.results = []; s.sel = 0; s.loading = false; s.error = ''; s.shown = false;
      paintExtSearch(c.key);
      return;
    }
    var current = function () { return seq === s.seq && s.ctx === c && extSearchLive(c) && c.input.value.trim() === q; };
    // Whether the list shows stays with the viewer (typing, Enter, focusing the field), never with this delayed read:
    // a press outside during the wait keeps it closed.
    s.loading = true;
    paintExtSearch(c.key);
    workerCall(c.session, { type: 'request', method: 'GET', path: B.searchPath(q, { convId: c.convId, limit: 30 }) }).then(function (res) {
      if (!current()) return;
      if (!res || !res.ok || !res.data) throw new Error((res && res.data && res.data.message) || 'Search failed');
      s.q = q; s.results = Array.isArray(res.data.results) ? res.data.results : []; s.sel = 0; s.error = '';
    }).catch(function (e) {
      if (!current()) return;
      s.q = q; s.results = []; s.sel = 0; s.error = 'Search failed: ' + ((e && e.message) || 'network error');
    }).then(function () {
      if (!current()) return;
      s.loading = false;
      paintExtSearch(c.key);
    });
  }

  // seq and mid (an option's click): the option belongs to these very results, and to this message in them.
  function pickExtResult(c, i, seq, mid) {
    var s = extSearchState(c.key);
    var r = s.results[i];
    // Only a match of the query still in the box, in the chat it was read for.
    if (!r || s.ctx !== c || !extSearchLive(c) || s.loading || s.q !== c.input.value.trim()) return;
    if ((seq != null && seq !== s.seq) || (mid != null && r.id !== mid)) return;
    s.sel = i;
    s.shown = false;                           // the list closes so the message shows; typing opens it again
    paintExtSearch(c.key);
    jumpExtMessage(c.session, c.convId, r.id);
  }

  function paintExtSearch(key) {
    var tv = root.document.getElementById('ext-thread-view');
    var bar = tv && tv.dataset.threadKey === key ? tv.querySelector('.ext-thread-search') : null;
    if (!bar) return;
    var s = extSearchState(key);
    var input = bar.querySelector('.ext-ts-input');
    var count = bar.querySelector('.ext-ts-count');
    var list = bar.querySelector('.ext-ts-results');
    bar.hidden = !s.open;
    var typed = input.value.trim();
    var n = s.results.length;
    count.textContent = !s.open || !typed ? '' : s.loading ? 'Searching…' : s.error ? ''
      : (n === 0 ? 'No matches' : (s.sel + 1) + ' of ' + n + (n === 30 ? '+' : ''));
    var show = s.open && s.shown && !!typed && !s.loading;
    list.hidden = !show;
    input.setAttribute('aria-expanded', String(show));
    clearNode(list);
    if (!show) { input.removeAttribute('aria-activedescendant'); return; }
    if (s.error) { list.append(el('li', { class: 'ts-empty', role: 'presentation', text: s.error })); return; }
    if (!n) { list.append(el('li', { class: 'ts-empty', role: 'presentation', text: 'No messages match.' })); return; }
    s.sel = Math.max(0, Math.min(s.sel, n - 1));
    var c = s.ctx;
    var listSeq = s.seq;
    s.results.forEach(function (r, i) {
      var sender = r.sender || {};
      var ts = extTime(r.created_at);
      list.append(el('li', { id: 'ext-ts-opt-' + i, role: 'option', class: 'ts-item', 'aria-selected': String(i === s.sel), 'data-msg-id': r.id,
        onpointerdown: function (ev) { ev.preventDefault(); },
        // A kept reference to an option of an earlier list (detached, or of other results) picks nothing.
        onclick: function (ev) { if (c && ev.currentTarget.isConnected) pickExtResult(c, i, listSeq, r.id); },
        onmousemove: function () { if (s.sel !== i) { s.sel = i; paintExtSearch(key); } } },
      el('span', { class: 'ts-meta' }, el('strong', { text: sender.display_name || sender.handle || 'Unknown' }),
        ts ? el('time', { datetime: new Date(ts * 1000).toISOString(), text: host && host.shortTime ? host.shortTime(ts) : '' }) : null,
        el('span', { class: 'ts-id', text: '#' + r.id })),
      host && host.snippet ? host.snippet(r.snippet || r.excerpt || '', s.q) : el('span', { class: 'ts-snippet', text: r.snippet || r.excerpt || '' })));
    });
    input.setAttribute('aria-activedescendant', 'ext-ts-opt-' + s.sel);
    var act = list.querySelector('[aria-selected="true"]');
    if (act) act.scrollIntoView({ block: 'nearest' });
  }

  function openExtSearch() {
    if (!activeThread) return;
    var key = convKey(activeThread.orgId, activeThread.convId);
    var tv = root.document.getElementById('ext-thread-view');
    if (!tv || tv.dataset.threadKey !== key) return;
    closeExtPinsPopover();
    var s = extSearchState(key);
    s.open = true;
    s.shown = !!s.q;
    renderOpenThread();
    var input = tv.querySelector('.ext-ts-input');
    if (input) { input.focus(); input.select(); }
  }

  // forget (Esc, Close, leaving the chat) also clears the query and the matches; any timer or read still out ends.
  function closeExtSearch(restoreFocus, forget) {
    if (!activeThread) return;
    var key = convKey(activeThread.orgId, activeThread.convId);
    var s = extSearchState(key);
    cancelExtSearch(s);
    if (forget) {
      s.q = ''; s.results = []; s.sel = 0; s.error = '';
      var input = root.document.querySelector('#ext-thread-view .ext-ts-input');
      if (input) input.value = '';
    }
    s.open = false;
    s.shown = false;
    renderOpenThread();
    if (restoreFocus) {
      var b = root.document.querySelector('#ext-thread-view .ext-search-btn');
      if (b) b.focus({ preventScroll: true });
    }
  }

  // A press outside the search bar closes its match list (as on Home); focusing the field opens it again.
  function onExtOutsidePress(ev) {
    if (!activeThread) return;
    var s = convMsgs.get(convKey(activeThread.orgId, activeThread.convId));
    s = s && s.search;
    if (!s || !s.shown || (ev.target && ev.target.closest && ev.target.closest('.ext-thread-search'))) return;
    s.shown = false;
    paintExtSearch(convKey(activeThread.orgId, activeThread.convId));
  }

  // The task strip's arrows (as on Home): up to the header's last control, down to the pinned bar, else the first
  // message, else the message box.
  function onExtStripKey(ev) {
    if (ev.shiftKey || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
    var tv = root.document.getElementById('ext-thread-view');
    if (!tv) return;
    var target = null;
    if (ev.key === 'ArrowUp') target = tv.querySelector('.ext-thread-head .ext-search-btn');
    else if (ev.key === 'ArrowDown') {
      var pinBar = tv.querySelector('.ext-pinned-bar:not([hidden])');
      target = (pinBar && pinBar.querySelector('.pinned-bar-jump, .ext-pins-retry')) || extFirstRowOrComposer(tv);
    }
    if (!target) return;
    ev.preventDefault();
    target.focus();
  }

  // f or Ctrl/Cmd+F searches the open joined chat; m shows its members (Home's keys for its own chats).
  function onExtKeys(ev) {
    if (!activeThread || ev.defaultPrevented || ev.altKey || ev.isComposing) return;
    var tv = root.document.getElementById('ext-thread-view');
    if (!tv || tv.hidden || !tv.getClientRects().length) return;
    if (host && host.anyDialogOpen && host.anyDialogOpen()) return;
    var k = String(ev.key || '').toLowerCase();
    var mod = ev.ctrlKey || ev.metaKey;
    var typing = host && host.isTyping ? host.isTyping(ev.target) : /^(input|textarea|select)$/i.test(ev.target && ev.target.tagName);
    var inList = !!(ev.target && ev.target.closest && ev.target.closest('[role="menu"], [role="listbox"]'));
    if (k === 'f' && !ev.shiftKey && (mod || !typing)) {
      if (!mod && inList) return;
      ev.preventDefault();
      openExtSearch();
    } else if (k === 'm' && !mod && !ev.shiftKey && !typing && !inList) {
      var session = sessions.get(activeThread.orgId);
      var conv = session && findOrgConv(session, activeThread.convId);
      if (!conv || !isGroupConv(conv)) return;
      var trig = Array.from(tv.querySelectorAll('.gs-btn, .gs-mobile')).filter(function (n) { return n.getClientRects().length; })[0];
      ev.preventDefault();
      openExtMembers(session, conv.id, trig || null);
    }
  }

  // --- Task #353: quoted comment threads in a joined chat ------------------------------------------------------
  // Home's LyraComments, one controller per joined chat (thread ids are per org, so no cache crosses chats or orgs),
  // talking to that org through its worker. Only an org that says comments_v1 gets it: an older org shows none.
  var extComments = null;         // { key, session, convId, ui }

  function extCommentsSupported(session) {
    var caps = session && session.me && session.me.capabilities;
    return !!(caps && caps.comments_v1 === true);
  }

  function extViewer(session) {
    var me = session.me || {};
    return { id: me.principal_id != null ? me.principal_id : me.id, kind: 'guest', display_name: me.display_name,
      handle: me.username || me.handle, can_message_agents: !!me.can_message_agents };
  }

  // Home's api() contract for the controller: data on success, an Error with the server's message otherwise; an
  // answer for a sign-in that has since ended is never handed on.
  function extCommentsApi(session) {
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var aborted = function () {
      var e = new Error('This chat is closed.');
      e.name = 'AbortError';
      return e;
    };
    return function (method, path, body) {
      if (signedOut || !isSessionCurrent(session, myAuthGen, gen)) return Promise.reject(aborted());
      var req = { type: 'request', method: method, path: path };
      if (body !== undefined) req.body = body;
      return workerCall(session, req).then(function (res) {
        if (signedOut || !isSessionCurrent(session, myAuthGen, gen)) throw aborted();
        if (res && res.ok) return res.data;
        var data = (res && res.data) || {};
        var err = new Error(data.message || data.error || (session.org.memo_name + ' did not answer.'));
        err.status = res ? res.status : 0;
        err.data = data;
        throw err;
      });
    };
  }

  function extCommentsUi(session, convId) {
    var c = extComments;
    return c && c.session === session && c.convId === convId && sessions.get(session.org.id) === session ? c.ui : null;
  }

  function dropExtComments() {
    var c = extComments;
    extComments = null;
    if (c && c.ui) c.ui.resetConv();          // its sheet, pill, mention list, quote highlight and caches go
  }

  function extCommentsFor(session, conv, key) {
    if (!root.LyraComments || !extCommentsSupported(session)) return null;
    var have = extComments;
    if (have && have.key === key && have.session === session) return have.ui;
    dropExtComments();
    var convId = conv.id;
    var listEl = function () {
      var tv = root.document.getElementById('ext-thread-view');
      return tv && tv.dataset.threadKey === key ? tv.querySelector('.ext-msg-list') : null;
    };
    var api = extCommentsApi(session);
    var ui = root.LyraComments.create(Object.assign(extCommentDeps(session, convId, function () { return ui; }), {
      api: api, composer: () => listEl()?.parentElement?.querySelector('form'),
      threadReadable: function () { return isMountedThread(session, convId) && !root.document.hidden; },
      getConv: function () { return isMountedThread(session, convId) ? findOrgConv(session, convId) : null; },
      getMsg: function (mid) { return extMsg(session, convId, mid); },
      getMsgNode: function (mid) {
        var l = listEl();
        return l ? l.querySelector('.msg[data-ext-msg-id="' + Number(mid) + '"]') : null;
      },
      messagesBox: listEl,
      updateParentThread: function (parentMid, thread) {
        var pm = extMsg(session, convId, parentMid);
        if (pm) pm.comment_threads = root.LyraComments.patchThreadList(pm.comment_threads, thread);
      },
      markConvRead: function (cid, through) {
        if (!isMountedThread(session, cid)) return;
        api('POST', '/api/v1/conversations/' + cid + '/read', { last_read_message_id: through })
          .catch(function () {}).then(function () { debounceRefreshOrgData(session, false); });
      },
      scheduleRefresh: function (flags) {
        if (flags && flags.conv && isMountedThread(session, convId)) refreshOpenThread(session, convId, false);
        debounceRefreshOrgData(session, false);
      },
    }));
    extComments = { key: key, session: session, convId: convId, ui: ui };
    return ui;
  }

  // What every comment controller of a joined chat shares: that org's people, sign-in and names, never Home's.
  function extCommentDeps(session, convId, self) {
    var LB = root.LyraBoard;
    return {
      scope: 'org:' + session.org.id,
      passiveRead: function (path, passive) { return passive ? path + (path.indexOf('?') >= 0 ? '&' : '?') + 'passive=1' : path; },
      getConvMeta: function (cid) { return findOrgConv(session, cid); },
      getProjects: function () { return session.projects || []; },
      getViewer: function () { return extViewer(session); },
      isGuest: function () { return true; },
      // A guest writes comments only in project and task chats there (a DM with an agent is one-way).
      canWrite: function (c) { return isGroupConv(c); },
      guestNoAgents: function () { return !(session.me && session.me.can_message_agents); },
      isGroup: function (c) { return isGroupConv(c); },
      isPhoneViewport: function () { return !!(host && host.isPhone && host.isPhone()); },
      hasModalOpen: function () { return !!((host && host.anyDialogOpen && host.anyDialogOpen()) || (self() && self().isSheetOpen())); },
      formatTime: function (ts) { return host && host.shortTime ? host.shortTime(ts) : ''; },
      mentionQuery: function (val, pos) { return LB && LB.mentionQuery ? LB.mentionQuery(val, pos) : null; },
      mentionCandidates: function (q) {
        var cur = findOrgConv(session, convId);
        var st = convMsgs.get(convKey(session.org.id, convId));
        var needle = String(q || '').toLowerCase();
        return remoteHandlesForConv(cur, (st && st.messages) || []).filter(function (p) {
          return p && p.kind !== 'agent' && p.handle && (String(p.handle).toLowerCase().indexOf(needle) === 0
            || String(p.display_name || '').toLowerCase().indexOf(needle) !== -1);
        }).slice(0, 8);
      },
      renderMarkdown: function (text, cm, mentions) {
        return host && host.renderMarkdown
          ? host.renderMarkdown(text || '', { mentions: mentions, onJumpMessage: function (id) { jumpRemoteMessage(session, id); } })
          : el('p', { text: String(text || '') });
      },
      renderDeliveries: function () { return null; },       // a guest sees no delivery details
      growTextarea: function (ta, maxPx, minPx) { return LB && LB.growTextarea ? LB.growTextarea(ta, maxPx, minPx) : false; },
      resolveSender: function (sender) { return sender || null; },
      renderAvatar: function (sender) { return sender ? remoteAvatarEl(session, sender, 'xs', { status: null }) : null; },
      senderSignature: function (s) {
        return s ? [s.id, s.display_name || '', s.handle || '', s.kind || '', s.avatar_url || (s.avatar && s.avatar.image) || ''].join('|') : null;
      },
      toast: function (text, tone) { if (host && host.toast) host.toast(text, tone); },
    };
  }

  // --- Task #455: comments on a joined org's floating widget while its chat is not the open one ----------------
  // Home's controller cannot serve them: it would name people, mentions and links from Home. So the widget gets a
  // controller of its own that speaks to that org only, and only about that one chat. Only one comment window is
  // open at a time (comments.js), so following the last one used is enough.
  var extFloat = null;            // { session, convId, mid, ui, watch }

  function extFloatOpen(f) {
    return !!(root.document.querySelector('.comment-panel') || f.ui.isSheetOpen());
  }

  function extFloatCard(mid, env) {
    return Array.from(root.document.querySelectorAll('.lw-card[data-widget-mid="' + Number(mid) + '"]'))
      .find(function (n) { return n._lw && n._lw.env === env; });
  }

  // The window belongs to the widget: when its card goes (closed, signed out, removed), the window goes too.
  function followExtFloat(session, convId, mid, ui, env) {
    var f = { session: session, convId: convId, mid: Number(mid), ui: ui, watch: null };
    var card = extFloatCard(mid, env);
    if (extFloat && extFloat.watch) extFloat.watch.disconnect();
    extFloat = f;
    if (!card || typeof root.MutationObserver !== 'function') return;
    f.watch = new root.MutationObserver(function () {
      var gone = !card.isConnected || !card._lw;
      if (!gone && extFloatOpen(f)) return;
      f.watch.disconnect();
      if (extFloat === f) extFloat = null;
      if (gone) f.ui.resetConv();
    });
    f.watch.observe(root.document.body, { childList: true, subtree: true });
  }

  function extFloatTalk(session, convId) {
    var mids = new Set(), tids = new Set();       // the messages and threads that org has shown to be in this chat
    var seen = 0;                                 // the newest comment read here; the chat's own read mark does not move
    var ui = null, pillWatch = null;
    var send = extCommentsApi(session);
    var ours = function (t) { return !!t && t.id != null && Number(t.conversation_id) === convId; };
    var noteThread = function (t) { if (ours(t)) tids.add(Number(t.id)); };
    var refuse = function () {
      var e = new Error('This comment belongs to another chat.');
      e.status = 0;
      e.data = { error: 'not_allowed', message: e.message };
      return Promise.reject(e);
    };
    var chatRead = '/api/v1/conversations/' + convId + '/messages?around=';
    var isChatRead = function (path) {
      return convId != null && extCommentsSupported(session) && path.indexOf(chatRead) === 0
        && /^\d{1,19}&limit=1$/.test(path.slice(chatRead.length));
    };
    var readChat = function (path) {
      return send('GET', path).then(function (r) {
        ((r && r.messages) || []).forEach(function (m) {
          mids.add(Number(m.id));
          (m.comment_threads || []).forEach(noteThread);
        });
        return r;
      });
    };
    var api = function (method, path, body) {
      if (convId == null) return refuse();
      if (method === 'GET' && isChatRead(path)) return readChat(path);
      if (method === 'GET' && path === '/api/v1/conversations/' + convId + '/comment-mention-candidates') return send(method, path);
      var post = method === 'POST' && /^\/api\/v1\/messages\/(\d{1,19})\/comments$/.exec(path);
      if (post) {
        var mid = Number(post[1]);
        // A widget floated out of its chat has not been read here yet: ask that chat for the message first.
        return (mids.has(mid) ? Promise.resolve() : readChat(chatRead + mid + '&limit=1')).then(function () {
          return mids.has(mid) ? send(method, path, body) : refuse();
        }).then(function (r) { noteThread(r && r.thread); return r; });
      }
      var read = method === 'GET' && /^\/api\/v1\/comments\/\d{1,19}(?:\?passive=1)?$/.test(path);
      if (read) {
        return send(method, path).then(function (r) {
          if (!r || !ours(r.thread)) return refuse();
          noteThread(r.thread);
          return r;
        });
      }
      var write = (method === 'POST' && /^\/api\/v1\/comments\/(\d{1,19})\/messages$/.exec(path))
        || (method === 'PATCH' && /^\/api\/v1\/comment(?:s|-threads)\/(\d{1,19})$/.exec(path));
      return write && tids.has(Number(write[1])) ? send(method, path, body) : refuse();
    };
    // The card re-reads its own comments (its count, its unread dot, its highlights).
    var tellCard = function (mid) {
      if (host && typeof host.widgetEvent === 'function') {
        host.widgetEvent('comment', { conversation_id: convId, parent_message_id: mid }, 'org:' + session.org.id);
      }
    };
    return {
      isChatRead: isChatRead,
      api: api,
      convMeta: function () {
        var c = findOrgConv(session, convId);
        return c && seen > Number(c.last_read_message_id || 0) ? Object.assign({}, c, { last_read_message_id: seen }) : c;
      },
      ui: function (env) {
        if (ui || !root.LyraComments || !extCommentsSupported(session)) return ui;
        var known = new Map();                    // thread id -> what the card already shows of it
        var look = function (t) { return [t.latest_message_id, t.dismissed_at, t.highlight_color].join('|'); };
        var ctl = root.LyraComments.create(Object.assign(extCommentDeps(session, convId, function () { return ctl; }), {
          api: api,
          composer: function () { return root.document.querySelector('#ext-thread-view:not([hidden]) form.ext-composer'); },
          threadReadable: function () { return false; },
          getConv: function () { return signedOut ? null : findOrgConv(session, convId); },
          getMsg: function () { return null; },   // the window keeps the message the widget opened it with
          getMsgNode: function () { return null; },
          messagesBox: function () { return null; },
          markConvRead: null,
          onThreadOpened: function (t) {
            if (!ours(t) || !(Number(t.latest_message_id) > seen)) return;
            var c = findOrgConv(session, convId);
            seen = Number(t.latest_message_id);
            if (seen > Number((c && c.last_read_message_id) || 0)) tellCard(t.parent_message_id);
          },
          updateParentThread: function (mid, t) {
            if (known.get(t.id) === look(t)) return;
            known.set(t.id, look(t));
            tellCard(mid);
          },
          scheduleRefresh: function () { debounceRefreshOrgData(session, false); },
        }));
        var open = function (msg, go) {
          ((msg && msg.comment_threads) || []).forEach(function (t) { noteThread(t); known.set(t.id, look(t)); });
          go();
          if (msg && msg.id != null) followExtFloat(session, convId, msg.id, ctl, env);
        };
        ui = Object.assign({}, ctl, {
          openList: function (msg, threads, trigger, rect) { open(msg, function () { ctl.openList(msg, threads, trigger, rect); }); },
          openCreate: function (ctx) { open(ctx && ctx.parentMsg, function () { ctl.openCreate(ctx); }); },
          // Phone: the Comment button over a full-screen widget. It leaves with that view.
          showWidgetPill: function (ctx, overFullView) {
            ctl.showWidgetPill(ctx, overFullView);
            var pill = root.document.getElementById('comment-pill');
            var card = extFloatCard(ctx && ctx.messageId, env);
            if (pillWatch) pillWatch.disconnect();
            if (!pill || pill.hidden || !card) return;
            pill.onclick = function () { ctl.hidePill(); ui.openCreate(ctx); };
            pillWatch = new root.MutationObserver(function () {
              if (!pill.hidden && card.isConnected && card.classList.contains('is-expanded')) return;
              pillWatch.disconnect();
              ctl.hidePill();
            });
            pillWatch.observe(card, { attributes: true, attributeFilter: ['class'] });
            pillWatch.observe(root.document.body, { childList: true, subtree: true });
          },
        });
        return ui;
      },
    };
  }

  // Every row of the open chat takes its comment count (rows kept across renders are patched in place).
  function syncExtComments(box, session, conv, key) {
    var ui = extCommentsUi(session, conv.id);
    if (!ui) return;
    var list = box.querySelector('.ext-msg-list');
    var st = ensureConvState(key);
    if (!list) return;
    (st.messages || []).forEach(function (m) {
      if (!m || m.id == null || m.local) return;
      var node = list.querySelector('.msg[data-ext-msg-id="' + Number(m.id) + '"]');
      if (node) ui.syncMessageEl(node, m);
    });
    ui.syncVisibleThreads();
  }

  // Loads Home's comments code once for a chat whose org supports comments, then draws the counts. When the code
  // arrives later, the controller is mounted on the chat already on screen (same chat, same sign-in); the thread
  // is never drawn again for it, so nothing typed in its message box is touched (Task #353 R2, #3077).
  function ensureExtComments(box, session, conv, key) {
    if (!extCommentsSupported(session)) return;
    if (root.LyraComments) {
      if (extCommentsFor(session, conv, key)) syncExtComments(box, session, conv, key);
      return;
    }
    if (!host || !host.ensureComments) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    host.ensureComments().then(function () {
      var tv = root.document.getElementById('ext-thread-view');
      if (!root.LyraComments || signedOut || !isSessionCurrent(session, myAuthGen, gen) || !isMountedThread(session, conv.id)
          || !tv || tv.dataset.threadKey !== key) return;
      var cur = findOrgConv(session, conv.id);
      if (cur && extCommentsFor(session, cur, key)) syncExtComments(tv, session, cur, key);
    }, function () {});
  }

  // A selection inside one joined message (Home's quote rule): its "Comment…" item in that message's menu.
  function extSelectionFor(mid) {
    var LC = root.LyraComments;
    var list = root.document.querySelector('#ext-thread-view .ext-msg-list');
    var sel = root.getSelection && root.getSelection();
    return LC && list && sel ? LC.resolveSelectionContext(sel, list, mid) : null;
  }

  function onExtSelectionChange() {
    if (extMenu && extMenu.selection) {
      var sel = root.getSelection();
      var ctx = root.LyraComments && extSelectionFor(extMenu.mid);
      if (!sel || sel.isCollapsed || !sel.rangeCount ||
          (root.LyraComments && (!ctx || ctx.quoteText !== extMenu.selection))) closeExtMenu(false);
    }
    if (!activeThread || !extComments) return;
    var ui = extCommentsUi(sessions.get(activeThread.orgId), activeThread.convId);
    if (ui) ui.updateMobilePill();
  }

  function isExtCommentSheetOpen() {
    return !!(extComments && extComments.ui && extComments.ui.isSheetOpen && extComments.ui.isSheetOpen());
  }

  function hasExtHighlightAt(ev, mid) {
    if (!activeThread) return false;
    var ui = extCommentsUi(sessions.get(activeThread.orgId), activeThread.convId);
    return !!(ui && ui.hasHighlightAt && ui.hasHighlightAt(ev, mid));
  }

  function ensureActiveExtComments() {
    if (!activeThread || signedOut) return;
    var session = sessions.get(activeThread.orgId);
    if (!session) return;
    var conv = findOrgConv(session, activeThread.convId);
    var tv = root.document.getElementById('ext-thread-view');
    if (conv && tv && !tv.hidden) ensureExtComments(tv, session, conv, convKey(session.org.id, conv.id));
  }

  function openExtTouchSelectionMenu(tap) {
    if (!tap || !activeThread || signedOut) return Promise.resolve();
    var session = sessions.get(activeThread.orgId);
    if (!session) return Promise.resolve();
    var convId = activeThread.convId;
    var key = convKey(session.org.id, convId);
    if (tap.threadKey && tap.threadKey !== key) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var load = (extCommentsSupported(session) && !root.LyraComments && host && host.ensureComments)
      ? host.ensureComments().catch(function () {})
      : Promise.resolve();
    return load.then(function () {
      if (signedOut || !isSessionCurrent(session, myAuthGen, gen) || !isMountedThread(session, convId)) return;
      if (tap.isStale && tap.isStale()) return;
      if (isExtCommentSheetOpen()) return;
      var tv = root.document.getElementById('ext-thread-view');
      var list = tv && tv.dataset.threadKey === key ? tv.querySelector('.ext-msg-list') : null;
      if (!list || !tap.msgEl || !tap.msgEl.isConnected || !list.contains(tap.msgEl)) return;
      if (!tap.range || !tap.range.startContainer.isConnected || !tap.range.endContainer.isConnected) return;
      var conv = findOrgConv(session, convId);
      if (!conv) return;
      var sel = root.getSelection();
      if (!sel || sel.isCollapsed || !sel.rangeCount) return;
      var selCtx = extSelectionFor(tap.msgId);
      if (!selCtx) {
        if (root.LyraComments) return;
        var quoteText = String(tap.range.toString() || '').trim();
        if (!quoteText) return;
        selCtx = { messageId: tap.msgId, msgEl: tap.msgEl, anchorKind: 'body', quoteText: quoteText, range: tap.range };
      }
      var cur = extMsg(session, convId, selCtx.messageId) || { id: selCtx.messageId };
      var ev = {
        type: 'touch-selection',
        clientX: tap.x,
        clientY: tap.y,
        target: tap.msgEl,
        currentTarget: tap.msgEl,
        preventDefault: function () {},
        stopPropagation: function () {},
      };
      openExtMenu(ev, session, conv, cur, null, selCtx);
    });
  }

  // --- Members and roles: Home's drawer look, read-only (a guest changes no one's role on another org) ---
  function openExtMembers(session, convId, trigger) {
    closeExtPinsPopover();
    if (extMembers) closeExtMembers(false);
    var key = convKey(session.org.id, convId);
    var go = function () {
      var conv = findOrgConv(session, convId);
      if (!conv || !isMountedThread(session, convId) || (extMembers && extMembers.key === key)) return;
      var g = extThreadGroup(session, conv);
      var leadId = g.leaderId != null ? g.leaderId : (g.project && (g.project.pm ? g.project.pm.id : g.project.pm_principal_id));
      var task = !!g.task;
      var viewerId = session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id);
      var people = (Array.isArray(conv.members) ? conv.members : []).filter(function (p) { return p && (p.status == null || p.status === 'admitted'); });
      people.sort(function (a, b) { return (b.id === leadId) - (a.id === leadId); });
      var close = el('button', { type: 'button', class: 'icon-btn ext-members-close ctl-face is-icon', 'aria-label': 'Close members and roles', 'data-tip': 'Close', text: '×',
        onclick: function () { closeExtMembers(true); } });
      var rows = people.map(function (p) {
        var line = el('div', { class: 'member-line' }, el('strong', { class: 'member-name', text: p.display_name || p.handle || 'Member', 'data-tip': p.display_name || '' }));
        if (p.id === leadId) line.append(el('span', { class: 'pill info', text: task ? 'Leader' : 'PM' }));
        if (p.id === viewerId) line.append(el('span', { class: 'pill', text: 'You' }));
        return el('div', { class: 'drawer-row' + (p.id === leadId ? ' is-lead' : ''), 'data-member-id': String(p.id) },
          el('div', { class: 'drawer-row-top' }, remoteAvatarEl(session, p, host && host.isPhone && host.isPhone() ? 'sm' : 'md', { label: p.display_name }),
            el('div', { class: 'member-info' }, line, el('div', { class: 'member-secondary', text: p.handle ? '@' + p.handle : (p.kind === 'guest' ? 'Guest' : '') }))));
      });
      var dialog = el('dialog', { class: 'drawer-sheet ext-members-drawer', 'aria-labelledby': 'ext-members-heading' },
        el('header', { class: 'members-heading' },
          el('div', {}, el('h2', { id: 'ext-members-heading', class: 'pane-title', text: 'Members and roles' }),
            el('p', { text: convTitleForSession(conv) + ' · ' + session.org.memo_name })),
          close),
        el('div', { class: 'ext-members-body' }, rows.length ? rows : el('p', { class: 'muted', text: 'No members to show.' })));
      dialog.addEventListener('close', function () { if (extMembers && extMembers.dialog === dialog) closeExtMembers(true); });
      root.document.body.append(dialog);
      extMembers = { key: key, dialog: dialog, trigger: trigger };
      dialog.showModal();
      close.focus({ preventScroll: true });
      renderOpenThread();
    };
    var ready = host && host.ensureMembersLook ? host.ensureMembersLook() : Promise.resolve();
    Promise.resolve(ready).then(go, go);
  }

  // noRender: the chat is going (teardownExtOverlays), so nothing is drawn for it.
  function closeExtMembers(restoreFocus, noRender) {
    var m = extMembers;
    if (!m) return;
    extMembers = null;
    if (m.dialog.open) m.dialog.close();
    m.dialog.remove();
    if (noRender) return;
    if (activeThread) renderOpenThread();
    if (restoreFocus) {
      var tv = root.document.getElementById('ext-thread-view');
      var again = tv && Array.from(tv.querySelectorAll('.gs-btn, .gs-mobile')).filter(function (n) { return n.getClientRects().length; })[0];
      if (again) again.focus({ preventScroll: true });
    }
  }

  // --- Chat list rows: Home's row menu, with what a guest can do on that org ---
  function openExtRowMenu(ev, session, conv, node) {
    ev.preventDefault();
    ev.stopPropagation();
    closeExtMenu(false);
    var anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target;
    var menu = el('div', { class: 'ctx-menu ext-row-menu', role: 'menu', 'aria-label': convTitleForSession(conv) });
    var item = function (act, ico, label, fn) {
      menu.append(el('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': act,
        onclick: function () { closeExtMenu(false); fn(); } }, extCtxIcon(ico), el('span', { class: 'ctx-label', text: label })));
    };
    var g = extThreadGroup(session, conv);
    item('open', 'chat', 'Open chat', function () { openRemoteConv(session.org.id, conv.id); });
    if (isGroupConv(conv) && Array.isArray(conv.members) && conv.members.length) {
      item('members', 'people', 'Members and roles…', function () {
        openRemoteConv(session.org.id, conv.id);
        setTimeout(function () { openExtMembers(session, conv.id, null); }, 0);
      });
    }
    if (node && node.project && node.total) {
      var open = isExtProjectExpanded(session.org.id, node.project.id);
      item('expand', 'list', open ? 'Hide task chats' : 'Show task chats (' + node.total + ')', function () {
        setExtProjectExpanded(session.org.id, node.project.id, !open, true);
      });
    }
    if (g.project) item('project', 'project', 'Open in Projects', function () { openJoinedProject(session.org.id, g.project.id, true); });
    root.document.body.append(menu);
    var r = anchor.getBoundingClientRect();
    var fromKeys = ev.type === 'keydown' || !ev.clientX;
    var x = fromKeys ? r.left + 24 : ev.clientX;
    var y = fromKeys ? r.top + 24 : ev.clientY;
    menu.style.left = Math.max(8, Math.min(x, root.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, root.innerHeight - menu.offsetHeight - 8)) + 'px';
    var back = ev.currentTarget && ev.currentTarget.focus ? ev.currentTarget : null;
    extMenu = {
      el: menu, back: back, scroller: null, orgId: session.org.id,   // revoking the org closes it (dropExtRx)
      onOutside: function (e) { if (!menu.contains(e.target)) closeExtMenu(false); },
      onResize: function () { closeExtMenu(false); },
      ro: null,
    };
    root.addEventListener('pointerdown', extMenu.onOutside, true);
    root.addEventListener('resize', extMenu.onResize);
    menu.addEventListener('keydown', function (e) {
      var items = Array.from(menu.querySelectorAll('[role="menuitem"]:not(:disabled)'));
      var i = items.indexOf(root.document.activeElement);
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeExtMenu(true); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
      } else if (e.key === 'Home' || e.key === 'End') {
        e.preventDefault();
        items[e.key === 'Home' ? 0 : items.length - 1].focus();
      } else if (e.key === 'Tab') e.preventDefault();
    });
    menu.querySelector('[role="menuitem"]').focus();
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
    // A rejoin can leave a session without its org or a chat without its id for a moment: nothing is drawn from it.
    if (!session || session.status !== 'signed_in' || !session.org || !conv || conv.id == null) {
      dropRemoteThread();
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

    // Build skeleton once per active thread switch, and again when a rejoin replaced the org's session object, so no
    // handler stays closed over the old session (CR #2844). Task #352: the thread is recorded as shown only once the
    // whole view is built. A build that throws (partial data after a rejoin) commits nothing, so the next render
    // builds again instead of keeping an empty view without its message box.
    if (box.dataset.threadKey !== key || box._session !== session) {
      // The outgoing chat's search (timer, reads) and overlays end before anything of this one is built.
      releaseExtThread(box.dataset.threadKey);
      var shellNodes = null;
      try {
        var accent = el('div', { class: 'ext-thread-accent', bgColor: orgColor(session.org.server_url) });
        // Home's header (painted below on every render), task strip, pinned bar and search bar.
        var head = el('header', { class: 'conv-header ext-thread-head' + (isGroupConv(conv) ? ' is-group' : '') });
        var strip = el('button', { type: 'button', class: 'task-now task-strip ext-task-strip ext-tl-btn', 'data-tip-full': '',
          'aria-expanded': 'false', hidden: true, onkeydown: onExtStripKey,
          onclick: function () {
            var curSt = ensureConvState(key);
            curSt.drawer = curSt.drawer === 'timeline' ? '' : 'timeline';
            if (curSt.drawer === 'timeline' && conv.task_id != null) loadTimelineDrawer(session, conv.task_id, conv.id);
            renderOpenThread();
          } });
        var pinBar = el('div', { class: 'pinned-bar ext-pinned-bar', role: 'region', 'aria-label': 'Pinned messages', hidden: true });
        var searchBar = buildExtSearchBar(session, conv, key);

        var drawerEl = el('div', { class: 'ext-drawer', hidden: true });
        var olderBar = el('div', { class: 'ext-older-bar', hidden: true },
          el('button', {
            type: 'button',
            class: 'quiet ctl-face',
            text: 'Load older messages',
            onclick: function () { loadOlderRemoteMessages(session, conv.id); },
          })
        );
        var msgList = el('div', { class: 'ext-msg-list' });
        var newPill = el('button', {
          type: 'button',
          class: 'ext-new-pill ctl-face',
          hidden: true,
          onclick: function () {
            var curSt = ensureConvState(key);
            curSt.newCount = 0;
            if (curSt.hasNewer) {
              curSt.atTail = true;
              refreshOpenThread(session, conv.id, true, null, true);
              return;
            }
            newPill.hidden = true;
            scroller.scrollTop = scroller.scrollHeight;
            curSt.atTail = true;
            maybeMarkActiveRemoteRead();
          },
        });
        var scroller = el('div', { class: 'messages ext-thread-scroll' }, olderBar, msgList, newPill);
        scroller.addEventListener('scroll', function () {
          var curSt = ensureConvState(key);
          if (scroller.clientHeight > 0 && scroller.getClientRects().length) {
            curSt.atTail = atBottom(scroller);
            if (!curSt.atTail) curSt.pendingSnapBottom = false;   // the reader scrolled away: no snap later
          }
          if (!curSt.hasNewer && curSt.atTail) {
            if (curSt.newCount > 0) {
              curSt.newCount = 0;
              newPill.hidden = true;
            }
            maybeMarkActiveRemoteRead();
          }
        });

        var compSection = null;
        if (conv.read_only) {
          // Home's read-only note (who can write, or why not), for the guest the viewer is on that org (Task #352).
          var LBro = root.LyraBoard;
          var roNote = LBro && LBro.readOnlyNote ? LBro.readOnlyNote(conv, session.me && (session.me.principal_id != null ? session.me.principal_id : session.me.id)) : '';
          compSection = el('p', { class: 'read-only muted', text: (roNote || 'Read only.') + ' (' + session.org.memo_name + ')' });
        } else {
          // Task #335: the local composer's markup and classes (one row that grows, the route hint on the left, Send
          // on the right), with the joined-org classes kept for its own styling and tests.
          var replyBar = el('div', { class: 'reply-to ext-reply-bar', hidden: true });
          var listId = 'ext-mention-list';
          var mentionPop = el('ul', { id: listId, class: 'mention-pop ext-mention-pop', role: 'listbox',
            'aria-label': 'Mention someone on ' + session.org.memo_name, hidden: true });
          var mentionStatus = el('span', { class: 'sr-only', 'aria-live': 'polite' });
          var warnEl = el('div', { class: 'ext-warn-banner', hidden: true });
          var sendErr = el('p', {
            class: 'error',
            role: 'alert',
            hidden: !st.sendErrMsg,
            text: st.sendErrMsg || '',
          });
          var ta = el('textarea', {
            rows: '1',
            'aria-label': 'Message',
            'aria-keyshortcuts': 'Control+Enter Meta+Enter',
            placeholder: 'Message ' + session.org.memo_name + ' as ' + session.org.username + '...',
            value: convDrafts.get(key) || '',
          });
          var canWake = session.me && session.me.can_message_agents;
          var hintEl = el('span', {
            class: 'route-hint ext-route-hint',
            text: canWake
              ? 'Remote chat: your messages can wake remote agents here.'
              : 'Remote chat: your messages are saved without waking remote agents.',
          });
          var sendBtn = el('button', { type: 'submit', class: 'primary solid ctl-face', 'data-tip': 'Send (Ctrl+Enter)', text: 'Send',
            disabled: extSendBlocked(key, convDrafts.get(key) || '') });
          // Task #341: Home's paperclip, staged strip and short-keyboard summary line, for files sent straight to the org.
          var fileIn = el('input', { type: 'file', class: 'ext-files', accept: EXT_UPLOAD_ACCEPT, multiple: true, hidden: true });
          var attachBtn = el('button', { type: 'button', class: 'icon-btn attach-btn ext-attach-btn ctl-face is-icon', 'aria-label': 'Attach images or files' },
            paperclipSvg());
          var attachTip = el('span', { class: 'tip ext-attach-tip', 'data-tip': 'Attach images or files' }, attachBtn);
          var stagedStrip = el('div', { class: 'staged-strip image-strip ext-staged', 'aria-live': 'polite' });
          var fitChip = el('p', { class: 'compose-fit ext-compose-fit', hidden: true });
          var uploadErr = el('p', { class: 'error ext-upload-error', role: 'status', hidden: true });
          attachBtn.addEventListener('click', function () {
            if (attachBtn.getAttribute('aria-disabled') === 'true') return;
            fileIn.click();
          });
          fileIn.addEventListener('change', function () {
            var picked = Array.from(fileIn.files || []);
            fileIn.value = '';
            if (picked.length && sessions.get(session.org.id) === session) stageExtFiles(session, conv.id, key, picked);
          });
          // Send keeps the message box focused, so a phone keyboard stays open between messages (as on Home).
          sendBtn.addEventListener('pointerdown', function (ev) {
            if (root.document.activeElement === ta) ev.preventDefault();
          });
          var mention = { open: false, items: [], sel: 0, start: 0, end: 0 };
          var composing = false;
          var growFrame = 0;

          syncComposerWarnings(ta.value, findOrgConv(session, conv.id) || conv, st.messages, warnEl);

          function growSoon() {
            if (!growFrame) growFrame = root.requestAnimationFrame(function () { growFrame = 0; growExtTa(ta); });
          }

          function closeMention() {
            if (!mention.open && mentionPop.hidden) return;
            mention = { open: false, items: [], sel: 0, start: 0, end: 0 };
            paintMention();
          }

          function paintMention() {
            clearNode(mentionPop);
            mentionPop.hidden = !mention.open;
            if (!mention.open) {
              ta.removeAttribute('aria-activedescendant');
              ta.removeAttribute('aria-controls');
              mentionStatus.textContent = '';
              return;
            }
            mention.items.forEach(function (p, i) {
              mentionPop.append(el('li', {
                id: listId + '-' + i, role: 'option', class: 'mention-item', 'aria-selected': String(i === mention.sel),
                'data-handle': p.handle,
                onpointerdown: function (ev) { ev.preventDefault(); pickMention(i); },
                onmousemove: function () { if (mention.sel !== i) { mention.sel = i; paintMention(); } },
              },
              el('span', { class: 'mention-name', text: p.display_name || p.handle }),
              el('span', { class: 'mention-handle', text: '@' + p.handle })));
            });
            ta.setAttribute('aria-controls', listId);
            ta.setAttribute('aria-activedescendant', listId + '-' + mention.sel);
            var opt = mentionPop.children[mention.sel];
            if (opt && typeof opt.scrollIntoView === 'function') opt.scrollIntoView({ block: 'nearest' });
            var n = mention.items.length;
            mentionStatus.textContent = n + (n === 1 ? ' person' : ' people') + ' to mention, '
              + (mention.items[mention.sel].display_name || mention.items[mention.sel].handle) + ' selected';
          }

          // Remote-only @mention autocomplete, from the people on the remote org.
          function updateMention(remotePeople) {
            if (composing || ta.selectionStart !== ta.selectionEnd) { closeMention(); return; }
            var caret = ta.selectionStart || 0;
            var mHit = ta.value.slice(0, caret).match(/(?:^|[^A-Za-z0-9_.-])@([A-Za-z0-9_-]*)$/);
            var people = remotePeople || remoteHandlesForConv(findOrgConv(session, conv.id) || conv, ensureConvState(key).messages || []);
            if (!mHit || !people.length) { closeMention(); return; }
            var q = mHit[1].toLowerCase();
            var matches = people.filter(function (p) {
              return String(p.handle || '').toLowerCase().indexOf(q) === 0
                || String(p.display_name || '').toLowerCase().indexOf(q) !== -1;
            }).slice(0, 8);
            if (!matches.length) { closeMention(); return; }
            var prev = mention.open && mention.items[mention.sel] ? mention.items[mention.sel].handle : null;
            var keep = matches.findIndex(function (p) { return p.handle === prev; });
            mention = { open: true, items: matches, sel: Math.max(0, keep), start: caret - mHit[1].length, end: caret };
            paintMention();
          }

          function pickMention(i) {
            var p = mention.items[i];
            if (!p || composing) { closeMention(); return; }
            // The list may be a step behind the text: pick only what the text at the caret still asks for.
            var caret = ta.selectionStart || 0;
            var mHit = ta.value.slice(0, caret).match(/(?:^|[^A-Za-z0-9_.-])@([A-Za-z0-9_-]*)$/);
            if (!mHit) { closeMention(); return; }
            var startIdx = caret - mHit[1].length;
            ta.value = ta.value.slice(0, startIdx) + p.handle + ' ' + ta.value.slice(caret);
            var at = startIdx + p.handle.length + 1;
            ta.focus();
            ta.setSelectionRange(at, at);
            closeMention();
            syncComposerUi();
          }

          function syncComposerUi() {
            setConvDraft(key, ta.value, true);
            var curConv = findOrgConv(session, conv.id) || conv;
            var curSt = ensureConvState(key);
            var remotePeople = syncComposerWarnings(ta.value, curConv, curSt.messages, warnEl);
            updateMention(remotePeople);
            paintExtComposer(key);
            growSoon();
          }

          ta.addEventListener('input', syncComposerUi);
          ta.addEventListener('click', function () { updateMention(); });
          ta.addEventListener('keyup', function (ev) {
            if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(ev.key) >= 0) updateMention();
          });
          ta.addEventListener('compositionstart', function () { composing = true; closeMention(); });
          ta.addEventListener('compositionend', function () { composing = false; syncComposerUi(); });
          ta.addEventListener('blur', function () {
            composing = false;
            setTimeout(function () { if (root.document.activeElement !== ta) closeMention(); }, 120);
          });
          ta.closeMention = closeMention;
          ta.addEventListener('keydown', function (ev) {
            if (ev.isComposing || ev.keyCode === 229) return;
            if (mention.open && !mentionPop.hidden && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
              var n = mention.items.length;
              if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
                ev.preventDefault();
                mention.sel = (mention.sel + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
                paintMention();
                return;
              }
              if ((ev.key === 'Enter' || ev.key === 'Tab') && !ev.shiftKey) { ev.preventDefault(); pickMention(mention.sel); return; }
              if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeMention(); return; }
            }
            if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
              ev.preventDefault();
              closeMention();
              if (ensureConvState(key).inFlight) return;
              compSection.requestSubmit();
              return;
            }
            // ArrowUp at the very start of the box walks into the thread, to the newest message.
            if (ev.key === 'ArrowUp' && !ev.shiftKey && !ev.altKey && !ev.ctrlKey && !ev.metaKey
                && ta.selectionStart === 0 && ta.selectionEnd === 0) {
              var rows = msgList.querySelectorAll('.msg[data-ext-msg-id][tabindex]');
              if (rows.length) { ev.preventDefault(); rows[rows.length - 1].focus(); }
            }
          });

          compSection = el('form', { class: 'composer ext-composer' },
            replyBar,
            stagedStrip,
            fitChip,
            mentionPop,
            warnEl,
            ta,
            mentionStatus,
            fileIn,
            el('div', { class: 'composer-row' },
              el('div', { class: 'composer-left' }, attachTip, hintEl),
              el('div', { class: 'composer-right' }, sendBtn)),
            uploadErr,
            sendErr
          );
          compSection.addEventListener('submit', function (ev) {
            ev.preventDefault();
            closeMention();                  // Send by button or keys: the list never outlives the message
            var curSt = ensureConvState(key);
            var bodyText = ta.value;
            if (extSendBlocked(key, bodyText)) return;
            // The exact staged files go with this message, or the message does not go: never without them.
            var sentFiles = stagedFor(key).slice();
            if ((convDrafts.get(key) || '') !== bodyText) setConvDraft(key, bodyText, true);
            var sentDraftVer = convDraftVer.get(key) || 0;
            var sentReplyVer = convReplyVer.get(key) || 0;
            var rTo = convReplyTo.get(key);
            var reqBody = rTo ? { body: bodyText, reply_to: rTo.id } : { body: bodyText };
            if (sentFiles.length) reqBody.attachment_ids = sentFiles.map(function (i) { return i.attachment.id; });
            var myAuthGen = authGen;
            var gen = session.workerGen;
            curSt.inFlight = true;
            curSt.inFlightDraftVer = sentDraftVer;
            curSt.inFlightReplyVer = sentReplyVer;
            curSt.inFlightText = bodyText;
            curSt.sendErrMsg = '';
            curSt.attachNote = '';
            sendErr.hidden = true;
            paintExtComposer(key);
            workerCall(session, {
              type: 'request',
              method: 'POST',
              path: '/api/v1/conversations/' + conv.id + '/messages',
              body: reqBody,
            }).then(function (res) {
              if (!isSessionCurrent(session, myAuthGen, gen) || session.status !== 'signed_in') return;
              var doneSt = ensureConvState(key);
              doneSt.inFlight = false;
              doneSt.inFlightDraftVer = 0;
              doneSt.inFlightReplyVer = 0;
              doneSt.inFlightText = '';
              var mounted = findMountedComposer(key);
              if (!res || !res.ok) {
                var errText = (res && res.data && res.data.message) || 'Message failed to send.';
                doneSt.sendErrMsg = errText;
                if (mounted && mounted.sendErr) {
                  mounted.sendErr.textContent = errText;
                  mounted.sendErr.hidden = false;
                }
                paintExtComposer(key);
                return;
              }
              doneSt.sendErrMsg = '';
              if (sentFiles.length) {
                var unsent = stagedFor(key).filter(function (i) { return sentFiles.indexOf(i) < 0; });
                sentFiles.forEach(dropStaged);
                if (unsent.length) convStaged.set(key, unsent);
                else convStaged.delete(key);
              }
              if ((convDraftVer.get(key) || 0) === sentDraftVer && (convDrafts.get(key) || '') === bodyText) {
                setConvDraft(key, '', true);
                if (mounted) {
                  if (mounted.ta) {
                    mounted.ta.value = '';
                    growExtTa(mounted.ta);
                  }
                  if (mounted.warnEl) {
                    mounted.warnEl.hidden = true;
                    mounted.warnEl.textContent = '';
                  }
                  if (mounted.ta && mounted.ta.closeMention) mounted.ta.closeMention();
                }
              }
              if ((convReplyVer.get(key) || 0) === sentReplyVer) {
                setConvReply(key, null);
              }
              if (mounted && mounted.sendErr) mounted.sendErr.hidden = true;
              paintExtComposer(key);
              if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === conv.id) {
                renderOpenThread();
                refreshOpenThread(session, conv.id, true);
              }
            }).catch(function () {
              if (!isSessionCurrent(session, myAuthGen, gen) || session.status !== 'signed_in') return;
              var failSt = ensureConvState(key);
              failSt.inFlight = false;
              failSt.inFlightDraftVer = 0;
              failSt.inFlightReplyVer = 0;
              failSt.inFlightText = '';
              failSt.sendErrMsg = 'Message failed to send.';
              var mounted = findMountedComposer(key);
              if (mounted && mounted.sendErr) {
                mounted.sendErr.textContent = 'Message failed to send.';
                mounted.sendErr.hidden = false;
              }
              paintExtComposer(key);
            });
          });
        }

        shellNodes = [accent, head, strip, pinBar, searchBar, drawerEl, scroller, compSection];
      } catch (err) {
        if (root.console) root.console.error('Joined Org chat could not be drawn', err);
        releaseExtThread(box.dataset.threadKey);
        delete box.dataset.threadKey;
        box._session = null;
        clearNode(box);
        box.append(el('div', { class: 'ext-thread-error', role: 'alert' },
          el('p', { text: 'This chat could not be shown.' }),
          el('button', { type: 'button', class: 'quiet ctl-face', text: 'Try again', onclick: function () { renderOpenThread(); } })));
        return;
      }
      clearNode(box);
      box.dataset.threadKey = key;
      box._session = session;
      box.append.apply(box, shellNodes);
      watchExtTa(box.querySelector('.ext-composer textarea'));
      // A chat opens with search closed (as on Home); the search bar built above bound a fresh state.
      var fresh = st.search;
      st.search = null;
      if (fresh) cancelExtSearch(fresh);
      extSearchState(key).ctx = fresh && fresh.ctx;
      loadExtPins(session, conv.id);
    }

    // Update dynamic regions without rebuilding outer shell
    paintExtHeader(box, session, conv, key);
    paintExtStrip(box, session, conv, key);
    paintExtPins(box, session, conv, key);
    paintExtSearch(key);
    var taEl = box.querySelector('.ext-composer textarea');
    if (taEl) taEl.placeholder = 'Message ' + session.org.memo_name + ' as ' + session.org.username + '...';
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
      var drawerHadFocus = drawerNode.contains(root.document.activeElement);
      clearNode(drawerNode);
      if (st.drawer === 'timeline') {
        drawerNode.hidden = false;
        drawerNode.append(el('div', { class: 'ext-drawer-head' },
          el('span', { text: 'Execution timeline' }),
          el('button', { type: 'button', class: 'quiet ctl-face', text: 'Close', onclick: function () { st.drawer = ''; renderOpenThread(); } })
        ));
        var entries = (st.timeline && st.timeline.entries) || null;
        if (st.timelineError) {
          drawerNode.append(el('div', { class: 'fed-form-actions ext-drawer-error' },
            el('span', { class: 'muted', role: 'alert', text: st.timelineError }),
            el('button', {
              type: 'button',
              class: 'quiet ctl-face',
              text: 'Retry',
              onclick: function () { if (conv.task_id != null) loadTimelineDrawer(session, conv.task_id, conv.id); },
            })
          ));
        } else if (!entries) drawerNode.append(el('span', { class: 'muted', text: 'Loading timeline...' }));
        else if (!entries.length) drawerNode.append(el('span', { class: 'muted', text: 'No timeline entries.' }));
        else entries.forEach(function (ent) {
          drawerNode.append(el('div', { class: 'ext-tl-item' },
            el('strong', { text: (ent.stage || 'update') + (ent.verdict ? ' · ' + ent.verdict : '') }),
            el('span', { text: ent.summary || ent.note || '' })
          ));
        });
        if (drawerHadFocus) { var dc2 = drawerNode.querySelector('.ext-drawer-head button'); if (dc2) dc2.focus({ preventScroll: true }); }
      } else {
        drawerNode.hidden = true;
      }
    }

    var olderNode = box.querySelector('.ext-older-bar');
    if (olderNode) olderNode.hidden = !st.hasMore;

    var listNode = box.querySelector('.ext-msg-list');
    var scrollerNode = box.querySelector('.ext-thread-scroll');
    if (o.jumpMid) st.jump = { id: Number(o.jumpMid), at: Date.now(), cardIndex: null };
    // Task #353: the chat's comments controller exists before rows are drawn, so new rows get their counts.
    if (root.LyraComments && extCommentsSupported(session)) extCommentsFor(session, conv, key);
    if (listNode) patchMessageListDom(listNode, session, conv, st);
    if (listNode) ensureExtComments(box, session, conv, key);

    var pillNode = box.querySelector('.ext-new-pill');
    if (pillNode) {
      var showPill = st.newCount > 0 || !!st.hasNewer;
      pillNode.hidden = !showPill;
      if (showPill) {
        pillNode.textContent = st.newCount > 0 ? (st.newCount + ' new') : 'Jump to latest';
      }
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
            el('button', { type: 'button', class: 'quiet ctl-face', 'aria-label': 'Cancel reply', text: 'Cancel', onclick: function () {
              setConvReply(key, null);
              renderOpenThread();
              var box2 = root.document.querySelector('#ext-thread-view .ext-composer textarea');
              if (box2) box2.focus();
            } })
          );
        } else {
          replyEl.hidden = true;
        }
      }
    }
    paintExtComposer(key);

    if (scrollerNode) {
      if (o.jumpMid) {
        if (listNode) {
          Array.from(listNode.querySelectorAll('.is-jump-target')).forEach(function (n) {
            n.classList.remove('is-jump-target');
            n.style.removeProperty('--jump-delay');
          });
        }
        var targetRow = listNode ? listNode.querySelector('[data-ext-msg-id="' + o.jumpMid + '"]') : null;
        if (targetRow) {
          if (host && typeof host.applyJumpMark === 'function') {
            host.applyJumpMark(targetRow, { id: Number(o.jumpMid) }, st.jump);
          } else {
            targetRow.classList.add('is-jump-target');
          }
          targetRow.scrollIntoView({ block: 'center' });
          if (scrollerNode.clientHeight > 0 && scrollerNode.getClientRects().length) {
            st.atTail = atBottom(scrollerNode);
          }
        }
      } else {
        if (!st.jump && listNode) {
          Array.from(listNode.querySelectorAll('.is-jump-target')).forEach(function (n) {
            n.classList.remove('is-jump-target');
            n.style.removeProperty('--jump-delay');
          });
        }
        if (o.stickBottom) {
          scrollerNode.scrollTop = scrollerNode.scrollHeight;
          st.atTail = true;
        }
      }
    }
    syncExtMenuScroll();
  }

  function openRemoteConv(orgId, convId, opts) {
    var session = sessions.get(orgId);
    if (!session || session.status !== 'signed_in') return false;
    var openLoaded = function () {
      var jumpMid = opts && (opts.jumpMid != null ? opts.jumpMid : opts.focusMessageId);
      var tlTaskId = opts && opts.openTimelineTaskId;
      var box = root.document.getElementById('ext-thread-view');
      var key = convKey(orgId, convId);
      var alreadyActive = !!(activeThread && activeThread.orgId === orgId && activeThread.convId === convId && box && box.dataset.threadKey === key);
      if (!alreadyActive) {
        threadMountGen += 1;
        closeLightbox(false);
        closeExtMenu(false);
      }
      var targetConv = findOrgConv(session, convId);
      var B = root.LyraBoard;
      if (B && typeof B.projectOfTaskConv === 'function') {
        var parentProj = B.projectOfTaskConv(convId, session.projects || []);
        if (parentProj) {
          setExtProjectExpanded(orgId, parentProj.id, true, false);
          var g = B.convGroups(session.convs || [], {
            projects: session.projects || [],
            view: EXT_GROUP_VIEW,
            activeId: convId,
          });
          var node = g.groupTree && g.groupTree.find(function (n) { return n.project && n.project.id === parentProj.id; });
          var idx = node && node.tasksAll ? node.tasksAll.findIndex(function (t) { return t.id === convId; }) : -1;
          if (idx >= 0 && B.TASKS_SHOWN) {
            extTaskPages.set(String(orgId) + ':' + String(parentProj.id), Math.floor(idx / B.TASKS_SHOWN) + 1);
          }
        }
      }
      if (B && targetConv) {
        var parts = partitionOrgConvs(session, convId, {});
        if (isGroupConv(targetConv)) {
          var gIdx = parts.groupNodes.findIndex(function (n) {
            return (n.conv && n.conv.id === convId) || (n.tasksAll && n.tasksAll.some(function (t) { return t.id === convId; }));
          });
          if (gIdx >= 0) extGroupPages.set(orgId, Math.floor(gIdx / (B.GROUP_PAGE_SIZE || 10)) + 1);
        } else {
          var dIdx = parts.dmItems.findIndex(function (c) { return c.id === convId; });
          if (dIdx >= 0) extDmPages.set(orgId, Math.floor(dIdx / (B.DM_PAGE_SIZE || 10)) + 1);
        }
      }
      activeThread = { orgId: orgId, convId: convId };
      if (host && host.enterRemoteThread) host.enterRemoteThread();
      if (host && host.setConvTab && targetConv) {
        host.setConvTab(isGroupConv(targetConv) ? 'group' : 'dm');
      }
      if (opts && opts.activateChats && host && host.setTab) {
        host.setTab('chats', false);
      }
      var st = ensureConvState(key);
      if (tlTaskId != null) {
        st.drawer = 'timeline';
        loadTimelineDrawer(session, tlTaskId, convId);
      }
      if (box && !alreadyActive) {
        releaseExtThread(box.dataset.threadKey);    // the outgoing chat's search and overlays end before its key goes
        delete box.dataset.threadKey;
      }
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
      var myAuthGen = authGen;
      var gen = session.workerGen;
      refreshOrgConversations(session).then(function () {
        if (isSessionCurrent(session, myAuthGen, gen) && findOrgConv(session, convId)) openLoaded();
      }).catch(function () {});
      return true;
    }
    openLoaded();
    return true;
  }

  // Task #341: a swipe captures which thread it started on and closes only that one, through the Back path. Drafts,
  // the reply target and staged files stay; menus, the mention list and the open drawer go.
  function swipeThreadToken() {
    var box = root.document.getElementById('ext-thread-view');
    if (!activeThread || !box || box.hidden || !box.dataset.threadKey) return null;
    return { orgId: activeThread.orgId, convId: activeThread.convId, gen: threadMountGen, key: box.dataset.threadKey };
  }

  function sameThreadToken(a, b) {
    return !!a && !!b && a.orgId === b.orgId && a.convId === b.convId && a.gen === b.gen && a.key === b.key;
  }

  function swipeCloseThread(token) {
    if (!sameThreadToken(swipeThreadToken(), token)) return false;
    var ta = root.document.querySelector('#ext-thread-view .ext-composer textarea');
    if (ta) {
      if (ta.closeMention) ta.closeMention();
      if ((convDrafts.get(token.key) || '') !== ta.value) setConvDraft(token.key, ta.value, true);
    }
    ensureConvState(token.key).drawer = '';
    closeExtMenu(false);
    closeRemoteThread();
    if (host && host.exitRemoteThread) host.exitRemoteThread();
    return true;
  }

  function closeRemoteThread() {
    threadMountGen += 1;
    closeLightbox(false);
    closeExtMenu(false);
    unwatchExtTa();
    if (!activeThread) return;
    releaseExtThread(convKey(activeThread.orgId, activeThread.convId));   // its search, pins list, drawer and menus
    activeThread = null;
    var box = root.document.getElementById('ext-thread-view');
    var convView = box ? box.closest('.conv-view') : null;
    if (box) {
      box.hidden = true;
      delete box.dataset.threadKey;
      wipeContainerInputs(box);
      clearNode(box);
    }
    if (convView) convView.classList.remove('is-ext-thread');
    renderChatsSidebar();
  }

  function dropRemoteThread() {
    closeRemoteThread();
    if (host && host.exitRemoteThread) host.exitRemoteThread();
  }

  // --- Coordinated Render & Sign Out ---
  function renderAll() {
    renderRafId = null;
    renderPending = false;
    if (signedOut) return;
    var joinedBox = root.document.getElementById('guest-joined-orgs');
    if (joinedBox && !joinedBox.hidden) renderJoinedOrgs(joinedBox);
    renderChatsSidebar();
    syncProjectsScope();
    if (activeThread) renderOpenThread();
  }

  function scheduleRender() {
    emitOrgStateIfChanged();
    if (renderPending || signedOut) return;
    renderPending = true;
    renderRafId = root.requestAnimationFrame(renderAll);
  }

  function onBoardSync(hasSaved) {
    signedOut = false;
    ensureIdleTimer();
    syncHideOfflinePref();
    if (hasSaved === false && initialSyncDone && sessions.size === 0 && savedOrgsOrder.length === 0 && !syncInFlight) return;
    var forceFresh = (hasSaved === false) || (hasSaved === undefined) || initialSyncDone;
    syncSavedOrgsFromHome({ forceFresh: forceFresh });
  }

  function onSignOut() {
    authGen += 1;
    signedOut = true;
    hideOfflineOrgs = false;
    hideOfflineViewerId = null;
    syncSeq += 1;
    if (syncAbort) { try { syncAbort.abort(); } catch (_e) {} syncAbort = null; }
    syncInFlight = null;
    if (renderRafId != null && typeof root.cancelAnimationFrame === 'function') {
      root.cancelAnimationFrame(renderRafId);
    }
    renderRafId = null;
    renderPending = false;
    if (idleTimer) {
      clearInterval(idleTimer);
      idleTimer = null;
    }
    pendingJoinHandles.forEach(function (h) {
      if (h && h.pending) {
        h.pending.forEach(function (entry) { entry.reject(new Error('signed out')); });
        h.pending.clear();
      }
      if (h && h.worker) { try { h.worker.terminate(); } catch (_e) {} }
    });
    pendingJoinHandles.clear();
    sessions.forEach(function (s) {
      terminateSessionWorker(s);
      // Task #356 R3: Home sign-out drops every joined org's widgets, run approvals and avatar copies.
      if (host && typeof host.dropWidgets === 'function' && s && s.org) host.dropWidgets('org:' + s.org.id);
    });
    sessions.clear();
    savedOrgsOrder = [];
    activeThread = null;
    projectScope = 'mine';
    collapsedProjOrgs.clear();
    activeJoinedProject = null;
    dropJoinedDetail(null);
    joinedProjectView = 'list';
    joinedProjectStatusFilter = 'all';
    joinedTaskStatusFilter = 'all';
    joinedTaskPage = null;
    extTaskPages.clear();
    extGroupPages.clear();
    extDmPages.clear();
    lastSyncedConvSegSig = '';
    extExpandedProjects.clear();
    try { if (root.localStorage) root.localStorage.removeItem(EXT_EXPANDED_KEY); } catch (_e) {}
    expandedFormOrgId = null;
    dismissedLockedOrgIds.clear();
    pendingFocusPassOrgId = null;
    pendingFocusCardOrgId = null;
    initialSyncDone = false;
    lastOrgStatesSig = '';
    silentReconnectInflight.clear();
    emitOrgStateIfChanged();
    inlineErrors.clear();
    inlineSignInPrefs.clear();
    inlineSignInDrafts.clear();
    inlineDraftVer.clear();
    pendingClearPass.clear();
    joinFormOpen = false;
    joinErrorText = '';
    editMemoOrgId = null;
    editMemoDraft = '';
    avatarEditOrgId = null;
    avatarEditNotice = { orgId: null, text: '', error: '' };
    removeConfirmOrgId = null;
    cancelExtSearchFor(null);
    teardownExtOverlays();                          // nothing of a joined chat stays above the sign-in screen
    convMsgs.forEach(function (v) { if (v.pendingRxIds) v.pendingRxIds.clear(); });
    convMsgs.clear();
    dropExtRx(null);
    unwatchExtTa();
    convDrafts.clear();
    convDraftVer.clear();
    convReplyTo.clear();
    convReplyVer.clear();
    clearStaged(null);
    mediaInflight.clear();
    revokeMediaForOrg(null);
    wipeAllVaultTokens();
    threadMountGen += 1;
    closeLightbox(true);
    var joinedBox = root.document.getElementById('guest-joined-orgs');
    if (joinedBox) {
      wipeContainerInputs(joinedBox);
      clearNode(joinedBox);
    }
    var dot = root.document.getElementById('tab-ext-unread');
    if (dot) dot.hidden = true;
    if (host && host.syncBackUnread) host.syncBackUnread();
    var side = root.document.getElementById('ext-orgs-sidebar');
    if (side) { side.hidden = true; clearNode(side); }
    syncProjectsScope();
    var thr = root.document.getElementById('ext-thread-view');
    if (thr) {
      thr.hidden = true;
      delete thr.dataset.threadKey;
      wipeContainerInputs(thr);
      clearNode(thr);
      var cv = thr.closest('.conv-view');
      if (cv) cv.classList.remove('is-ext-thread');
    }
  }

  function init(hostApi) {
    host = hostApi;
    signedOut = false;
    ensureIdleTimer();
    if (inited) return;
    inited = true;
    root.addEventListener('resize', function () {
      growExtTa(root.document.querySelector('#ext-thread-view .ext-composer textarea'));
    });
    ['pointerdown', 'keydown', 'focus'].forEach(function (evName) {
      root.addEventListener(evName, markUserActivity, { passive: true });
    });
    root.document.addEventListener('keydown', onExtKeys);    // Task #352: f, Ctrl/Cmd+F and m in a joined chat
    root.document.addEventListener('pointerdown', onExtOutsidePress);
    // Home's header takes its phone form below 640px (members from the subtitle): repaint the open chat's header.
    var phoneMq = root.matchMedia ? root.matchMedia('(width < 640px)') : null;
    if (phoneMq && phoneMq.addEventListener) phoneMq.addEventListener('change', function () { if (activeThread) renderOpenThread(); });
    var extBox = root.document.getElementById('ext-orgs-sidebar');
    if (extBox) {
      extBox.addEventListener('keydown', function (ev) {
        if ((ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
        var pagerWrap = ev.target && ev.target.closest && ev.target.closest('.ext-org-pager');
        if (!pagerWrap) return;
        var bs = Array.from(pagerWrap.querySelectorAll('.pager-btn:not(:disabled)'));
        var idx = bs.indexOf(ev.target);
        if (bs.length > 1 && idx >= 0) {
          ev.preventDefault();
          bs[(idx + (ev.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length].focus();
        }
      });
    }
    root.document.addEventListener('visibilitychange', function () {
      if (signedOut) return;
      if (root.document.hidden) checkIdleSse();
      else {
        markUserActivity();
        maybeMarkActiveRemoteRead();
      }
    });
    root.addEventListener('focus', function () {
      if (!signedOut) maybeMarkActiveRemoteRead();
    });
    idleTimer = root.setInterval(checkIdleSse, 10000);
    if (channel) {
      channel.onmessage = function (ev) {
        if (signedOut) return;
        var msg = ev.data || {};
        if (!msg || msg.sender === tabId) return;
        if (msg.type === 'orgs') syncSavedOrgsFromHome({ forceFresh: true });
        else if (msg.type === 'read' && msg.orgId && sessions.has(msg.orgId)) {
          refreshOrgConversations(sessions.get(msg.orgId));
        } else if (msg.type === 'session' && msg.orgId) {
          syncSavedOrgsFromHome({ forceFresh: true });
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
    onChatsVisible: onChatsVisible,
    setProjectScope: function (scope) {
      projectScope = scope === 'joined' ? 'joined' : 'mine';
      syncProjectsScope();
    },
    renderJoinedOrgs: function (box) {
      signedOut = false;
      ensureIdleTimer();
      var myAuthGen = authGen;
      return syncSavedOrgsFromHome().then(function () {
        if (myAuthGen !== authGen || signedOut) return;
        renderJoinedOrgs(box);
      });
    },
    getProjectsState: getProjectsState,
    renderChatsSidebar: renderChatsSidebar,
    getConvTabUnread: getConvTabUnread,
    otherUnreadCount: otherRemoteUnread,
    hasSavedOrgs: function () { return savedOrgsOrder.length > 0; },
    syncProjectsScope: syncProjectsScope,
    openRemoteConv: openRemoteConv,
    getOrgState: getOrgState,
    subscribeOrgState: subscribeOrgState,
    getWidgetEnv: getWidgetEnv,
    silentReconnectOrg: silentReconnectOrg,
    openJoinedOrgs: openJoinedOrgs,
    closeRemoteThread: closeRemoteThread,
    swipeThreadToken: swipeThreadToken,
    sameThreadToken: sameThreadToken,
    swipeCloseThread: swipeCloseThread,
    hasActiveThread: function () { return !!activeThread; },
    hasSelectionMenu: function () { return !!(extMenu && extMenu.selection); },
    onSelectionChange: onExtSelectionChange,
    isCommentSheetOpen: isExtCommentSheetOpen,
    hasHighlightAt: hasExtHighlightAt,
    ensureActiveComments: ensureActiveExtComments,
    openTouchSelectionMenu: openExtTouchSelectionMenu,
  };
}(window));
