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
  var authGen = 0;
  var signedOut = false;
  var sessionSeq = 0;
  var renderPending = false;
  var renderRafId = null;
  var expandedFormOrgId = null;
  var dismissedLockedOrgIds = new Set();
  var pendingFocusPassOrgId = null;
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
    if (lightboxOrgId === session.org.id) closeLightbox(false);
    if (activeThread && activeThread.orgId === session.org.id) {
      closeRemoteThread();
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
    } else if (kind === 'reaction' && data.message_id != null) {
      var rst = convMsgs.get(convKey(session.org.id, data.conversation_id));
      if (extMsg(session, data.conversation_id, data.message_id)) probeExtReactions(session, data.conversation_id, data.message_id);
      else if (rst && (rst.loading || rst.reading > 0)) {
        // A page or window read is out and may bring this message with its reactions as they were: re-read after.
        (rst.pendingRxIds || (rst.pendingRxIds = new Set())).add(Number(data.message_id));
      }
    } else if ((kind === 'widget' || kind === 'widget_action') && data.message_id != null) {
      // Task #351: revision-only events; the widget re-reads its own state (with only our private part) through this worker.
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === data.conversation_id) {
        if (host && typeof host.widgetEvent === 'function') host.widgetEvent(kind, data, 'org:' + session.org.id);
        if (kind === 'widget_action') refreshOpenThread(session, data.conversation_id, false);
      }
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

  function checkIdleSse() {
    if (signedOut) return;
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
  // A rejoin replaces the org's session object. Its staged files and their previews go (they belonged to the old
  // session), and sends or uploads still out on it can no longer settle, so their busy flags clear here. Drafts and
  // replies stay; nothing is resent, with or without files (CR #2844).
  function retireReplacedSession(orgId) {
    var prefix = String(orgId) + ':';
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

  function refreshOrgMe(session) {
    if (!session || session.status !== 'signed_in' || signedOut) return Promise.resolve(null);
    var myAuthGen = authGen;
    var gen = session.workerGen;
    return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/me' }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen)) return null;
      if (!res || !res.ok || !res.data) {
        if (res && res.status === 0) {
          session.status = 'unreachable';
          session.errorMsg = 'Could not reach the remote server.';
          scheduleRender();
        }
        return null;
      }
      session.me = res.data;
      scheduleRender();
      return session.me;
    }).catch(function () { return null; });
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

  function hydrateSignedInSession(session, openStream) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    session.status = 'signed_in';
    session.errorMsg = '';
    return Promise.all([
      refreshOrgMe(session),
      refreshOrgConversations(session),
      refreshOrgProjects(session),
    ]).then(function () {
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      if (openStream && session.status === 'signed_in' && session.workerNotify && !root.document.hidden) {
        session.sseOpen = true;
        session.workerNotify({ type: 'sse_open' });
      }
      scheduleRender();
    }).catch(function () {});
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
    return openVaultToken(session.org.id).then(function (vault) {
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
    }).catch(failAutoUnlock);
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
        return workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/me', probe: true }).then(function (res) {
          if (!isSessionCurrent(session, myAuthGen, gen)) return;
          if (res && res.ok) return hydrateSignedInSession(session, true);
          if (res && res.status === 0) {
            session.status = 'unreachable';
            session.errorMsg = 'Could not reach the remote server.';
            scheduleRender();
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

  function syncSavedOrgsFromHome() {
    if (signedOut || !host || !host.api) return Promise.resolve();
    if (syncInFlight) return syncInFlight;
    var myAuthGen = authGen;
    var req = host.api('GET', '/api/v1/federation/saved-orgs').then(function (res) {
      if (syncInFlight === req) syncInFlight = null;
      if (myAuthGen !== authGen || signedOut) return;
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
          if (activeThread && activeThread.orgId === id) closeRemoteThread();
          sessions.delete(id);
        }
      });
      savedOrgsOrder = nextIds;
      scheduleRender();
    }).catch(function () {
      if (syncInFlight === req) syncInFlight = null;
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
      if (activeThread && activeThread.orgId === session.org.id) closeRemoteThread();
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
      if (activeThread && activeThread.orgId === orgId) closeRemoteThread();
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
    var submitBtn = el('button', { type: 'submit', class: 'primary solid', text: 'Join org' });
    var cancelBtn = el('button', {
      type: 'button',
      class: 'quiet fed-join-cancel-btn',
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
          el('button', { type: 'submit', class: 'primary', text: 'Save' }),
          el('button', {
            type: 'button',
            class: 'quiet',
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
      class: 'icon-btn fed-edit-memo-btn',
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
      var signBtn = el('button', { type: 'submit', class: 'primary solid fed-inline-submit', text: 'Sign in' });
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
        class: 'quiet fed-inline-cancel',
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
    } else if (st === 'connecting') {
      // No action controls while connecting.
    } else if (st === 'unreachable') {
      foot.append(
        el('button', {
          type: 'button',
          class: 'ghost fed-retry-org-btn',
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
          class: 'primary fed-signin-org-btn',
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
          class: 'quiet fed-retry-cleanup-btn',
          text: session.cleanupBusy ? 'Retrying...' : 'Retry cleanup',
          disabled: !!session.cleanupBusy,
          onclick: function () { retryClearHomeQuickSignIn(session); },
        })
      );
    }

    var removeZone = el('div', { class: 'fed-org-card-remove' });
    if (removeConfirmOrgId === org.id) {
      removeZone.append(
        el('button', { type: 'button', class: 'danger fed-remove-confirm-btn', text: 'Confirm remove', onclick: function () { removeSavedOrg(session); } }),
        el('button', { type: 'button', class: 'quiet', text: 'Cancel', onclick: function () { removeConfirmOrgId = null; scheduleRender(); } })
      );
    } else {
      removeZone.append(
        el('button', { type: 'button', class: 'quiet fed-remove-org-btn', text: 'Remove', onclick: function () { removeConfirmOrgId = org.id; scheduleRender(); } })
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
        class: 'ghost fed-toggle-join-btn',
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
    if (!c || !isGroupConv(c)) return 0;
    return extConvUnread(c) > 0 ? 0 : (Number(c.unread_count) || 0);
  }

  function totalRemoteUnread() {
    var total = 0;
    sessions.forEach(function (s) {
      if (s.status !== 'signed_in' || !Array.isArray(s.convs)) return;
      for (var i = 0; i < s.convs.length; i += 1) {
        total += extConvUnread(s.convs[i]);
      }
    });
    return total;
  }

  function getConvTabUnread() {
    var dm = 0;
    var group = 0;
    var groupQuiet = 0;
    sessions.forEach(function (s) {
      if (s.status !== 'signed_in' || !Array.isArray(s.convs)) return;
      for (var i = 0; i < s.convs.length; i += 1) {
        var c = s.convs[i];
        var u = extConvUnread(c);
        if (isGroupConv(c)) {
          group += u;
          if (!u) groupQuiet += extConvQuietUnread(c);
        } else {
          dm += u;
        }
      }
    });
    return { dm: dm, group: group, groupQuiet: groupQuiet };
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
      var unread = 0;
      var quiet = 0;
      if (s.status === 'signed_in' && Array.isArray(s.convs)) {
        s.convs.forEach(function (c) {
          if (convTab === 'group' ? isGroupConv(c) : !isGroupConv(c)) {
            unread += extConvUnread(c);
            quiet += extConvQuietUnread(c);
          }
        });
      }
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
              class: 'quiet',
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
            var orgTaskPages = {};
            var prefix = String(org.id) + ':';
            extTaskPages.forEach(function (pg, k) {
              if (k.indexOf(prefix) === 0) orgTaskPages[Number(k.slice(prefix.length))] = pg;
            });
            var activeCid = (activeThread && activeThread.orgId === org.id) ? activeThread.convId : null;
            var parts = partitionOrgConvs(s, activeCid, orgTaskPages);
            var ctx = {
              orgId: org.id,
              viewerId: s.me && (s.me.principal_id != null ? s.me.principal_id : s.me.id),
              projects: s.projects || [],
              activeConvId: activeCid,
              isGuestMode: true,
              groupMentionsOnly: true,
              canPin: false,
              canContextMenu: false,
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
        activeItem = { orgId: matchedOrg.orgId, project: sel.project, ctx: matchedOrg.ctx };
      }
    }
    var sig = JSON.stringify([
      projectScope, hasUnread, joinedProjectStatusFilter, joinedTaskStatusFilter,
      joinedProjectView, activeJoinedProject, joinedTaskPage,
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
        var seg = el('div', { class: 'seg proj-seg', role: 'radiogroup', 'aria-label': 'Project source' },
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
              class: 'filter',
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
        el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { closeLightbox(false); } })
      ),
      el('img', { class: 'ext-lightbox-img', src: imgUrl, alt: title || 'Attachment' })
    );
    if (!lightboxDlg.open) lightboxDlg.showModal();
  }

  // --- Task #335: reactions, quick actions and the message menu on joined-org messages ------------------------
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

  function extRxTools(session, conv, m, ext) {
    var LB = root.LyraBoard;
    if (!root.LyraReactions || (m.sender && m.sender.kind === 'system')) return null;
    var q = LB.QUICK_EMOJI;
    return root.LyraReactions.tools({ canReact: extCanReact(session, conv, m), menu: !!LB.messageRef(m), emoji: q,
      mine: LB.hasReacted(extShown(session, conv.id, m), rxViewer(session).id, q),
      onQuick: function () { toggleExtReaction(session, conv, m.id, q); },
      onMore: function (ev) { openExtMenu(ev, session, conv, m, ext); },
      moreIcon: host && host.icon ? host.icon('more', 16) : null });
  }

  function extRxSig(session, conv, m) {
    return JSON.stringify([extShown(session, conv.id, m), extCanReact(session, conv, m)]);
  }

  // Redraw one message's pills and actions in place (focus and scroll kept), in the mounted thread only.
  function paintExtReactions(session, convId, mid) {
    if (!isMountedThread(session, convId) || !root.LyraReactions) return;
    var conv = findOrgConv(session, convId);
    var node = root.document.querySelector('#ext-thread-view .msg[data-ext-msg-id="' + Number(mid) + '"]');
    var m = extMsg(session, convId, mid);
    var bubble = node && node.querySelector(':scope > .bubble');
    if (!bubble || !m || !conv) return;
    var ext = extMessageAdapter(session, conv, convMsgs.get(convKey(session.org.id, convId)) || {});
    root.LyraReactions.paint(bubble, ext.rx(m), ext.tools(m));
    node.dataset.rxSig = extRxSig(session, conv, m);
    rebindExtMenu(session, convId, mid, node);
    syncExtMenuScroll();
  }

  // A repaint replaces the row's actions: an open menu for that message follows the new "..." button (still
  // expanded) and, when the control it came from is gone, returns the keyboard to its replacement or the row.
  function rebindExtMenu(session, convId, mid, node) {
    var menu = extMenu;
    if (!menu || menu.orgId !== session.org.id || menu.convId !== convId || Number(menu.mid) !== Number(mid)) return;
    menu.more = node.querySelector('.msg-tools .msg-more');
    if (menu.more) menu.more.setAttribute('aria-expanded', 'true');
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
    var menu = extMenu;
    if (!menu) return;
    extMenu = null;
    menu.el.remove();
    root.removeEventListener('pointerdown', menu.onOutside, true);
    root.removeEventListener('resize', menu.onResize);
    if (menu.scroller) menu.scroller.removeEventListener('scroll', menu.onScroll);
    if (menu.ro) menu.ro.disconnect();
    if (menu.more) menu.more.setAttribute('aria-expanded', 'false');
    if (restoreFocus && menu.back && menu.back.isConnected) menu.back.focus({ preventScroll: true });
  }

  function extCtxIcon(name, active) {
    var svg = host && host.icon ? host.icon(name, 15) : null;
    return el('span', { class: 'ctx-ico' + (active ? ' is-active' : ''), 'aria-hidden': 'true' }, svg);
  }

  // The local message menu's items, look and keys: React (or remove), Reply, then Copy ID. Star and Pin are
  // home-only, so they are left out; a read-only chat keeps Copy ID.
  function openExtMenu(ev, session, conv, m, ext) {
    ev.preventDefault();
    ev.stopPropagation();
    closeExtMenu(false);
    if (!isMountedThread(session, conv.id)) return;
    var LB = root.LyraBoard;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var cur = extMsg(session, conv.id, m.id) || m;
    var row = root.document.querySelector('#ext-thread-view .msg[data-ext-msg-id="' + Number(cur.id) + '"]');
    var back = row && row.contains(root.document.activeElement) ? root.document.activeElement : row;
    var backAct = null;
    if (back && back !== row) {
      if (back.closest('.msg-tools') && back.hasAttribute('data-act')) backAct = { sel: '.msg-tools [data-act]', attr: 'data-act', val: back.getAttribute('data-act') };
      else if (back.hasAttribute('data-emoji')) backAct = { sel: '.rx-pill[data-emoji]', attr: 'data-emoji', val: back.getAttribute('data-emoji') };
    }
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
    if (extCanReact(session, conv, cur)) {
      var q = LB.QUICK_EMOJI;
      var mine = LB.hasReacted(extShown(session, conv.id, cur), rxViewer(session).id, q);
      item('react', extCtxIcon('react', mine), el('span', { class: 'ctx-label', text: mine ? 'Remove your ' + q : 'React with ' + q }),
        function () { if (live()) { closeExtMenu(true); toggleExtReaction(session, conv, cur.id, q); } });
    }
    if (ext && ext.canReply && ext.canReply(cur)) {
      item('reply', extCtxIcon('reply'), el('span', { class: 'ctx-label', text: 'Reply' }),
        function () { if (live()) { closeExtMenu(false); ext.onReply(cur); } });
    }
    var ref = LB.messageRef(cur);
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
    var more = row ? row.querySelector('.msg-more') : null;
    if (more) more.setAttribute('aria-expanded', 'true');
    var anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : (row || ev.target);
    var r = anchor.getBoundingClientRect();
    var fromKeys = ev.type === 'keydown' || ev.type === 'click' || !ev.clientX;
    var x = fromKeys ? (ev.type === 'click' ? r.right - menu.offsetWidth : r.left + 24) : ev.clientX;
    var y = fromKeys ? (ev.type === 'click' ? r.bottom + 4 : r.top + 24) : ev.clientY;
    menu.style.left = Math.max(8, Math.min(x, root.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(8, Math.min(y, root.innerHeight - menu.offsetHeight - 8)) + 'px';
    var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
    var box = root.document.getElementById('ext-thread-view');
    extMenu = {
      el: menu, back: back, backAct: backAct, more: more, scroller: scroller,
      orgId: session.org.id, convId: conv.id, mid: cur.id,
      onOutside: function (e) { if (!menu.contains(e.target) && !(e.target.closest && e.target.closest('.msg-more'))) closeExtMenu(false); },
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
      var items = Array.from(menu.querySelectorAll('[role="menuitem"]:not(:disabled)'));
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
    menu.querySelector('[role="menuitem"]').focus();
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
      canDownloadFile: canDownloadRemoteFile,
      onDownloadFile: function (f) {
        downloadRemoteFile(session, f);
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
        var ta = root.document.querySelector('#ext-thread-view textarea');
        if (ta) ta.focus();
      },
      jump: st.jump,
    };
    // Task #335: the local reaction row, hover actions, message menu and row keys.
    adapter.rx = function (m) { return extRxRow(session, conv, m); };
    adapter.tools = function (m) { return extRxTools(session, conv, m, adapter); };
    adapter.menu = function (ev, m) {
      var sel = root.getSelection && root.getSelection();
      if ((sel && !sel.isCollapsed) || (ev.target.closest && ev.target.closest('a, img, .md-att-ref'))) return;
      if (root.LyraBoard.messageRef(m)) openExtMenu(ev, session, conv, m, adapter);
    };
    adapter.key = function (ev, m) { extRowKey(ev, session, conv, m, adapter); };
    // Task #351: a joined org's widget reads and acts through that org's worker only (its credentials never leave it).
    adapter.widget = function () {
      var caps = session.me && session.me.capabilities;
      var myAuthGen = authGen, myWorkerGen = session.workerGen;
      return {
        scope: 'org:' + session.org.id,
        remote: true,
        viewerId: viewerId,
        orgName: session.org.memo_name,
        supported: !!(caps && caps.widget_v1 === true),
        api: function (method, path, body) {
          if (!/^\/api\/v1\/messages\/\d{1,19}\/widget(?:\/bundle\?sha256=[0-9a-f]{64}|\/actions(?:\/\d{1,19})?)?$/.test(path)) {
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
    };
    return adapter;
  }

  // Task #351: a widget row rebuilds only for what it shows (rebuilding reloads its frame). The summary the server
  // appends to the body, the live state and a hot-swapped bundle change inside the card; an action row follows its status.
  function widgetRowSig(m) {
    if (m.message_kind === 'widget' && m.widget) {
      var sum = m.widget.summary || '', body = m.body || '';
      return [sum && body.endsWith(sum) ? body.slice(0, -sum.length).trim() : body, m.widget.mode];
    }
    if (m.message_kind === 'widget_action' && m.widget_action) return [m.body, m.widget_action.status];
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
        node = host && typeof host.renderMessage === 'function'
          ? host.renderMessage(m, ext)
          : el('div', { class: 'msg', 'data-ext-msg-id': key, text: String(m.body || '') });
        node.dataset.msgSig = sig;
        node.dataset.rxSig = rxSig;
      } else if (node.dataset.rxSig !== rxSig) {
        node.dataset.rxSig = rxSig;
        var bub = node.querySelector(':scope > .bubble');
        if (bub && root.LyraReactions) root.LyraReactions.paint(bub, ext.rx(m), ext.tools(m));
      }
      if (st && st.tapped === key) node.classList.add('is-tools');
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
    var lastId = st.messages[st.messages.length - 1].id;
    if (st.newCount > 0) {
      st.newCount = 0;
      var pill = root.document.querySelector('#ext-thread-view .ext-new-pill');
      if (pill) pill.hidden = true;
    }
    if ((st.readInFlightId || 0) >= lastId) return;
    var serverCursor = Number(conv.last_read_message_id) || 0;
    var needRead = (st.lastMarkedReadId || 0) < lastId
      || (serverCursor < lastId && ((Number(conv.unread_count) || 0) > 0 || (Number(conv.unread_mention_count) || 0) > 0));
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
    extRead(session, '/api/v1/conversations/' + convId + '/messages?limit=50&before=' + firstId).then(function (r) {
      var res = r.res;
      if (!isSessionCurrent(session, myAuthGen, gen)) return;
      st.loading = false;
      if (!res || !res.ok || !res.data) { drainPendingRx(session, convId, st); return; }
      var older = extFresh(session, res.data.messages || [], r.at);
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
        syncExtMenuScroll();
      }
      drainPendingRx(session, convId, st);
    }).catch(function () {
      if (isSessionCurrent(session, myAuthGen, gen)) { st.loading = false; drainPendingRx(session, convId, st); }
    });
  }

  function loadPinsDrawer(session, convId) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return;
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    var reqSeq = (st.pinsReqSeq || 0) + 1;
    st.pinsReqSeq = reqSeq;
    var hadErr = !!st.pinsError;
    st.pinsError = '';
    if (hadErr && activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
      renderOpenThread();
    }
    function setPinsError() {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.pinsReqSeq !== reqSeq) return;
      st.pinsError = 'Could not load pins.';
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    }
    workerCall(session, { type: 'request', method: 'GET', path: '/api/v1/conversations/' + convId + '/pins' }).then(function (res) {
      if (!isSessionCurrent(session, myAuthGen, gen) || signedOut || st.pinsReqSeq !== reqSeq) return;
      if (!res || !res.ok || !res.data || !Array.isArray(res.data.pins)) {
        setPinsError();
        return;
      }
      st.pinsError = '';
      st.pins = res.data.pins;
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread();
      }
    }).catch(function () {
      setPinsError();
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

  function refreshOpenThread(session, convId, markReadIfVisible, jumpMid, forceTail) {
    if (signedOut || !session || sessions.get(session.org.id) !== session) return Promise.resolve();
    var myAuthGen = authGen;
    var gen = session.workerGen;
    var key = convKey(session.org.id, convId);
    var st = ensureConvState(key);
    var path = '/api/v1/conversations/' + convId + '/messages?limit=50' + (jumpMid ? ('&around=' + jumpMid) : '');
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
      var prevMax = st.messages.length ? st.messages[st.messages.length - 1].id : 0;
      var oldestExisting = st.messages.length ? st.messages[0].id : Infinity;
      var newestExisting = st.messages.length ? st.messages[st.messages.length - 1].id : -Infinity;
      var oldestIncoming = incoming.length ? incoming[0].id : Infinity;
      var newestIncoming = incoming.length ? incoming[incoming.length - 1].id : -Infinity;
      var scroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
      var canMeasure = !!(scroller && scroller.clientHeight > 0 && scroller.getClientRects().length);
      var wasAtBottom = canMeasure ? atBottom(scroller) : !!st.atTail;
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
      if (forceTail) st.jump = null;
      if (!canMeasure && wasAtBottom && !jumpMid && st.messages.length && st.messages[st.messages.length - 1].id > prevMax) {
        st.pendingSnapBottom = true;            // hidden now: shown once when Chats is back on screen
      }
      if (jumpMid || forceTail || wasAtBottom) {
        st.newCount = 0;
      } else if (st.messages.length) {
        var addedNew = st.messages.filter(function (m) { return m.id > prevMax; }).length;
        if (addedNew > 0) st.newCount += addedNew;
      }
      if (activeThread && activeThread.orgId === session.org.id && activeThread.convId === convId) {
        renderOpenThread({ stickBottom: !!forceTail || (wasAtBottom && !jumpMid), jumpMid: jumpMid });
        var postScroller = root.document.querySelector('#ext-thread-view .ext-thread-scroll');
        if (markReadIfVisible && !jumpMid && !st.hasNewer && st.messages.length && isRemoteThreadVisiblyReadable(postScroller)) {
          var lastId = st.messages[st.messages.length - 1].id;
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

    // Build skeleton once per active thread switch, and again when a rejoin replaced the org's session object, so no
    // handler stays closed over the old session (CR #2844).
    if (box.dataset.threadKey !== key || box._session !== session) {
      closeExtMenu(false);
      clearNode(box);
      box.dataset.threadKey = key;
      box._session = session;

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
      // Touch screens have no hover: a tap on a bubble (not a link, button or field) shows its actions (Task #335).
      msgList.addEventListener('click', function (ev) {
        // A control that re-painted its own row (a reaction) is detached by now: that tap changes nothing here.
        if (!root.matchMedia('(hover: none), (pointer: coarse)').matches || !ev.target.isConnected) return;
        var node = ev.target.closest('.msg[data-ext-msg-id]');
        var interactive = ev.target.closest('a, button, input, textarea, select, summary, img, [role="button"]');
        Array.from(msgList.querySelectorAll('.msg.is-tools')).forEach(function (open) { if (open !== node) open.classList.remove('is-tools'); });
        var tapSt = ensureConvState(key);
        tapSt.tapped = node && node.classList.contains('is-tools') ? node.dataset.extMsgId : null;
        if (!node || interactive || !node.querySelector('.msg-tools')) return;
        var sel = root.getSelection && root.getSelection();
        if (sel && !sel.isCollapsed) return;
        tapSt.tapped = node.classList.toggle('is-tools') ? node.dataset.extMsgId : null;
      });
      var newPill = el('button', {
        type: 'button',
        class: 'ext-new-pill',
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
        compSection = el('p', { class: 'read-only muted', text: 'Read-only conversation on ' + session.org.memo_name + '.' });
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
        var sendBtn = el('button', { type: 'submit', class: 'primary solid', 'data-tip': 'Send (Ctrl+Enter)', text: 'Send',
          disabled: extSendBlocked(key, convDrafts.get(key) || '') });
        // Task #341: Home's paperclip, staged strip and short-keyboard summary line, for files sent straight to the org.
        var fileIn = el('input', { type: 'file', class: 'ext-files', accept: EXT_UPLOAD_ACCEPT, multiple: true, hidden: true });
        var attachBtn = el('button', { type: 'button', class: 'icon-btn attach-btn ext-attach-btn', 'aria-label': 'Attach images or files' },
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

      box.append(accent, head, drawerEl, scroller, compSection);
      watchExtTa(box.querySelector('.ext-composer textarea'));
    }

    // Update dynamic regions without rebuilding outer shell
    var ctxEl = box.querySelector('.ext-thread-context');
    if (ctxEl) ctxEl.textContent = session.org.memo_name + ' · as ' + session.org.username;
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
      if (st.drawer === 'pins') {
        drawerNode.hidden = false;
        drawerNode.append(el('div', { class: 'ext-drawer-head' },
          el('span', { text: 'Pinned messages' }),
          el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { st.drawer = ''; renderOpenThread(); } })
        ));
        if (st.pinsError) {
          drawerNode.append(el('div', { class: 'fed-form-actions ext-drawer-error' },
            el('span', { class: 'muted', role: 'alert', text: st.pinsError }),
            el('button', {
              type: 'button',
              class: 'quiet',
              text: 'Retry',
              onclick: function () { loadPinsDrawer(session, conv.id); },
            })
          ));
        } else if (!st.pins) drawerNode.append(el('span', { class: 'muted', text: 'Loading pins...' }));
        else if (!st.pins.length) drawerNode.append(el('span', { class: 'muted', text: 'No pinned messages.' }));
        else st.pins.forEach(function (pin) {
          var pm = pin.message || {};
          drawerNode.append(el('div', { class: 'ext-pin-item' },
            el('strong', { text: '#' + pm.id + ' ' + ((pm.sender && pm.sender.display_name) || '') }),
            el('span', { text: pm.excerpt || '' })
          ));
        });
        if (drawerHadFocus) { var dc1 = drawerNode.querySelector('.ext-drawer-head button'); if (dc1) dc1.focus({ preventScroll: true }); }
      } else if (st.drawer === 'timeline') {
        drawerNode.hidden = false;
        drawerNode.append(el('div', { class: 'ext-drawer-head' },
          el('span', { text: 'Execution timeline' }),
          el('button', { type: 'button', class: 'quiet', text: 'Close', onclick: function () { st.drawer = ''; renderOpenThread(); } })
        ));
        var entries = (st.timeline && st.timeline.entries) || null;
        if (st.timelineError) {
          drawerNode.append(el('div', { class: 'fed-form-actions ext-drawer-error' },
            el('span', { class: 'muted', role: 'alert', text: st.timelineError }),
            el('button', {
              type: 'button',
              class: 'quiet',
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
    if (listNode) patchMessageListDom(listNode, session, conv, st);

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
            el('button', { type: 'button', class: 'quiet', 'aria-label': 'Cancel reply', text: 'Cancel', onclick: function () {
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
    if (!session || session.status !== 'signed_in') return;
    var openLoaded = function () {
      var jumpMid = opts && opts.jumpMid;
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
      var myAuthGen = authGen;
      var gen = session.workerGen;
      refreshOrgConversations(session).then(function () {
        if (isSessionCurrent(session, myAuthGen, gen) && findOrgConv(session, convId)) openLoaded();
      }).catch(function () {});
      return;
    }
    openLoaded();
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
    if (renderPending || signedOut) return;
    renderPending = true;
    renderRafId = root.requestAnimationFrame(renderAll);
  }

  function onBoardSync() {
    signedOut = false;
    ensureIdleTimer();
    syncHideOfflinePref();
    syncSavedOrgsFromHome();
  }

  function onSignOut() {
    authGen += 1;
    signedOut = true;
    hideOfflineOrgs = false;
    hideOfflineViewerId = null;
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
    sessions.forEach(function (s) { terminateSessionWorker(s); });
    sessions.clear();
    savedOrgsOrder = [];
    activeThread = null;
    projectScope = 'mine';
    collapsedProjOrgs.clear();
    activeJoinedProject = null;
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
    hasSavedOrgs: function () { return savedOrgsOrder.length > 0; },
    syncProjectsScope: syncProjectsScope,
    openRemoteConv: openRemoteConv,
    closeRemoteThread: closeRemoteThread,
    swipeThreadToken: swipeThreadToken,
    sameThreadToken: sameThreadToken,
    swipeCloseThread: swipeCloseThread,
    hasActiveThread: function () { return !!activeThread; },
  };
}(window));
