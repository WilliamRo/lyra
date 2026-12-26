// Same-origin lazy assets, Save-Data-aware prefetch and X-Lyra-Build checks.
(function (root) {
  'use strict';

  var SAFE_REL_RE = /^[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:\/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$/;

  /* LYRA_ASSET_VERSIONS_START */
  var VERSIONS = {
    "agent-details.css": "72434125",
    "agent-details.js": "79d8c1b6",
    "agent-memory.css": "77fedcaa",
    "agent-memory.js": "268cc770",
    "agent-menu.js": "f8aaed63",
    "alert-dialog.js": "dcfc7da9",
    "app.css": "634868f0",
    "app.js": "63e863f2",
    "atrium.css": "d039e5b1",
    "atrium.js": "a4596c07",
    "attachments.css": "9bc84b56",
    "attachments.js": "32ac1beb",
    "avatar-editor.css": "99322f61",
    "avatar-editor.js": "eec6b7fe",
    "avatar.css": "dc1b801d",
    "avatar.js": "90051284",
    "board-extra.js": "62212d0b",
    "board.js": "773a004b",
    "brand.js": "0d5aad1f",
    "chat-menus.js": "6f4e8e2e",
    "chat-swipe.css": "e4d32cdb",
    "chat-swipe.js": "617f176b",
    "chat-tabs-drag.js": "885abe7f",
    "comments.css": "cc538746",
    "comments.js": "6f803ca4",
    "compact-runs.css": "a67be6d6",
    "compact-runs.js": "a7a1b48d",
    "connect-prompt.js": "e7f5d4d7",
    "dm-notice.css": "56ef4937",
    "dm-notice.js": "84cff3a9",
    "editor-shell.js": "3bb73596",
    "favicon.svg": "8fdc0856",
    "favorites.css": "cdc71db9",
    "favorites.js": "a56e5c17",
    "federation.css": "bad86e65",
    "federation.js": "b023e180",
    "float-shell.css": "6b968a11",
    "float-shell.js": "5b2ff44d",
    "guest-admin.js": "27beba35",
    "guest-token.js": "b0558eac",
    "guest.css": "cfeeb606",
    "hash-chips.js": "9f9f22ed",
    "hooks-admin.css": "4c55e2c0",
    "hooks-admin.js": "2c9696f9",
    "imgpop.css": "4a10a64c",
    "imgpop.js": "f78b29dc",
    "lifecycle.css": "9e511fdd",
    "lifecycle.js": "452c6988",
    "longpress.js": "e36b67c0",
    "markdown.css": "ec7bbcdd",
    "markdown.js": "1df8ae51",
    "members.css": "4ef3f639",
    "members.js": "429ac23e",
    "memory-citations.js": "1d7ceb65",
    "memory-notebook.js": "03ec737c",
    "message-details.css": "fbe3ace6",
    "message-details.js": "355b6cbe",
    "notifications.js": "45d98449",
    "pins.css": "a360cc39",
    "pins.js": "011c3f21",
    "projects-ui.css": "8d888afd",
    "projects-ui.js": "a45fcbd9",
    "quick-choices.css": "028eb126",
    "quick-choices.js": "c9907fe9",
    "quick-refs.js": "af556bc4",
    "quick-switcher.css": "573b16fe",
    "quick-switcher.js": "d44abcb0",
    "reaction-picker.css": "e7874ccd",
    "reaction-picker.js": "2a233820",
    "reactions.css": "45e891cc",
    "reactions.js": "605a66ed",
    "recent-views.js": "447f96e6",
    "ref-tips.js": "83e4e7c1",
    "roster-reorder.js": "5362b6ab",
    "scroll-spy.js": "1151f4cb",
    "select.js": "9e5ccc42",
    "senate-panel.js": "ecaf72f1",
    "senate.css": "63dd2a3d",
    "senate.js": "e5191a9c",
    "signin-prompt.css": "806f5e07",
    "signin-prompt.js": "c950802c",
    "skills.css": "bf0d6ab8",
    "skills.js": "beca2b15",
    "spend.css": "24fc665b",
    "spend.js": "0d9413a6",
    "sse-share.js": "f9602925",
    "store.js": "1e2785a7",
    "task-gantt.css": "a7d5b129",
    "task-gantt.js": "4e1a6a11",
    "task-history.js": "8ff9cee3",
    "task-load.js": "17758bc1",
    "task-timeline.css": "92954deb",
    "task-timeline.js": "0c0bfbbc",
    "task-watchdog.css": "5a07900f",
    "task-watchdog.js": "9e888e12",
    "thread-search.css": "adc7d5a4",
    "thread-search.js": "6ca1135e",
    "tooltip.js": "db0a8405",
    "touch-selection.js": "4de3d48c",
    "vendor/h5wasm/h5wasm.js": "e47ea4b0",
    "vendor/katex/katex.min.css": "717bc9ae",
    "vendor/katex/katex.min.js": "e6bfe5de",
    "viewport-zoom.css": "be3f0829",
    "viewport-zoom.js": "0a9140c6",
    "wakeups-modal.css": "9d80d905",
    "wakeups-modal.js": "70522cde",
    "widget-editor.js": "84864bac",
    "widget-files.js": "d5dc9863",
    "widget-hdf5-worker.js": "8d57f9b9",
    "widget-hdf5.js": "e1383114",
    "widget-p2p.js": "bc857f7f",
    "widgets.css": "02e23c68",
    "widgets.js": "3017c586",
    "work-inspector.css": "4670a4c9",
    "work-inspector.js": "492d1d37",
    "work-pop.css": "87a1bf4d",
    "work-pop.js": "1143fc0f",
    "worldmap.js": "50f87631"
  };
  /* LYRA_ASSET_VERSIONS_END */

  // needs: shared files (board-extra.js, select.js, editor-shell.js), loaded once. The bundle's own js downloads side by
  // side with them but runs only when all of them have run, so it never starts without one (Task #478).
  // The scripts of a bundle with needs, which may be [], run as soon as their own order allows. All other scripts run in the
  // order in which they were added to the page, so one that is stuck holds back the ones after it.
  var BUNDLES = {
    'chat-menus': {
      css: [],
      needs: [],
      js: ['chat-menus.js'],
      check: function () { return !!root.LyraChatMenus; },
    },
    'message-details': {
      css: ['message-details.css'],
      needs: [],
      js: ['message-details.js'],
      check: function () { return !!root.LyraMessageDetails && loadedCss['message-details.css']; },
    },
    'agent-details': {
      css: ['agent-details.css'],
      needs: ['select.js'],
      js: ['agent-details.js'],
      check: function () { return !!root.LyraAgentDetails && loadedCss['agent-details.css']; },
    },
    'editor-shell': {
      css: [],
      needs: ['select.js'],
      js: ['editor-shell.js'],
      check: function () { return typeof root.openEditor === 'function'; },
    },
    'attachments': {
      css: ['attachments.css'],
      js: ['attachments.js'],
      check: function () { return !!root.LyraFiles; },
    },
    'alert-dialog': {
      css: ['float-shell.css'],
      js: ['alert-dialog.js'],
      check: function () { return !!root.LyraAlertDialog && loadedCss['float-shell.css']; },
    },
    'projects-ui': {
      css: ['projects-ui.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js'],
      js: ['projects-ui.js'],
      check: function () { return typeof root.paintProjects === 'function' && loadedCss['projects-ui.css']; },
    },
    'avatar-editor': {
      css: ['avatar-editor.css'],
      needs: ['board-extra.js', 'select.js'],
      js: ['avatar-editor.js'],
      check: function () { return typeof root.startAvatarDialog === 'function'; },
    },
    'quick-switcher': {
      css: ['quick-switcher.css'],
      js: ['quick-switcher.js'],
      check: function () { return !!root.LyraQuickSwitcher; },
    },
    'signin-prompt': {
      css: ['signin-prompt.css'],
      needs: [],
      js: ['signin-prompt.js'],
      check: function () { return typeof root.showLoginState === 'function' && loadedCss['signin-prompt.css']; },
    },
    'katex': {
      css: ['vendor/katex/katex.min.css'],
      js: ['vendor/katex/katex.min.js'],
      check: function () { return typeof root.katex !== 'undefined'; },
    },
    'hooks-admin': {
      css: ['hooks-admin.css'],
      needs: ['select.js'],
      js: ['hooks-admin.js'],
      check: function () { return !!root.LyraHooksAdmin; },
    },
    'wakeups-modal': {
      css: ['wakeups-modal.css'],
      needs: [],
      js: ['wakeups-modal.js'],
      check: function () { return !!root.LyraWakeupsModal && loadedCss['wakeups-modal.css']; },
    },
    'guest-admin': {
      css: ['guest.css'],
      needs: ['select.js'],
      js: ['scroll-spy.js', 'guest-admin.js'],
      check: function () { return !!root.LyraGuestAdmin; },
    },
    'guest-token': {
      css: ['guest.css'],
      js: ['guest-token.js'],
      check: function () { return !!root.LyraGuestToken; },
    },
    'federation': {
      css: ['federation.css', 'thread-search.css'],
      js: ['federation.js'],
      check: function () { return !!root.LyraFederation && loadedCss['federation.css'] && loadedCss['thread-search.css']; },
    },
    'worldmap': {
      css: [],
      js: ['worldmap.js'],
      check: function () { return !!root.LyraWorldMap; },
    },
    'connect-prompt': {
      css: [],
      js: ['connect-prompt.js'],
      check: function () { return !!root.LyraConnectPrompt; },
    },
    'work-inspector': {
      css: ['work-inspector.css'],
      js: ['work-inspector.js'],
      check: function () { return !!root.LyraWorkInspector; },
    },
    'agent-menu': {
      css: [],
      js: ['agent-menu.js'],
      check: function () { return !!root.LyraAgentMenu; },
    },
    'agent-memory': {
      css: ['agent-memory.css'],
      js: ['agent-memory.js'],
      check: function () { return !!root.LyraAgentMemory; },
    },
    'task-timeline': {
      css: ['task-timeline.css'],
      needs: ['board-extra.js'],
      js: ['task-timeline.js', 'task-history.js'],
      check: function () { return !!root.LyraTaskTimeline && typeof root.renderTaskHistory === 'function'; },
    },
    'task-gantt': {
      css: ['task-gantt.css'],
      js: ['task-gantt.js'],
      check: function () { return !!root.LyraTaskGantt; },
    },
    'memory-notebook': {
      css: ['skills.css'],
      js: ['skills.js', 'memory-notebook.js'],
      check: function () { return !!root.LyraMemoryNotebook && !!root.LyraSkills; },
    },
    'task-load': {
      css: ['members.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js'],
      js: ['task-load.js', 'members.js'],
      check: function () { return typeof root.mountTaskAssignment === 'function' && typeof root.initMemberDrawer === 'function'; },
    },
    'task-watchdog': {
      css: ['task-watchdog.css'],
      needs: ['select.js'],
      js: ['task-watchdog.js'],
      check: function () { return !!root.LyraTaskWatchdog; },
    },
    'members': {
      css: ['members.css'],
      needs: ['board-extra.js', 'select.js', 'editor-shell.js'],
      js: ['task-load.js', 'members.js'],
      check: function () { return typeof root.initMemberDrawer === 'function' && typeof root.mountTaskAssignment === 'function'; },
    },
    'imgpop': {
      css: ['imgpop.css'],
      js: ['imgpop.js'],
      check: function () { return !!root.LyraImgPop; },
    },
    'comments': {
      css: ['float-shell.css', 'comments.css'],
      js: ['float-shell.js', 'comments.js'],
      check: function () { return !!root.LyraComments; },
    },
    'widgets': {
      css: ['widgets.css'],
      needs: ['select.js'],
      js: ['widgets.js'],
      check: function () { return !!root.LyraWidgets; },
    },
    'widget-files': {
      css: [],
      js: ['widget-files.js'],
      check: function () { return !!root.LyraWidgetFiles; },
    },
    'widget-hdf5': {
      css: [],
      js: ['widget-hdf5.js'],
      check: function () { return !!root.LyraWidgetHdf5; },
    },
    'widget-p2p': {
      css: [],
      js: ['widget-p2p.js'],
      check: function () { return !!root.LyraWidgetP2P; },
    },
    'memory-citations': {
      css: [],
      js: ['memory-citations.js'],
      check: function () { return typeof root.refreshMemoryCitations === 'function'; },
    },
    'pins': {
      css: ['pins.css'],
      js: ['pins.js'],
      check: function () { return !!root.LyraPins && loadedCss['pins.css']; },
    },
    'sse-share': {
      css: [],
      js: ['sse-share.js'],
      check: function () { return !!root.LyraSseShare; },
    },
    'quick-refs': {
      css: ['quick-switcher.css'],
      js: ['quick-refs.js'],
      check: function () { return !!root.LyraQuickRefs; },
    },
    'longpress': {
      css: [],
      js: ['longpress.js'],
      check: function () { return !!root.LyraLongPress; },
    },
    'chat-swipe': {
      css: ['chat-swipe.css'],
      js: ['chat-swipe.js'],
      check: function () { return !!root.LyraChatSwipe; },
    },
    'senate': {
      css: ['senate.css', 'spend.css'],
      needs: ['board-extra.js', 'select.js'],
      js: ['scroll-spy.js', 'senate-panel.js', 'senate.js', 'spend.js'],
      check: function () { return !!root.LyraSenate; },
    },
    'roster-reorder': {
      css: [],
      needs: ['board-extra.js'],
      js: ['roster-reorder.js'],
      check: function () { return !!root.LyraRosterReorder; },
    },
    'viewport-zoom': {
      css: ['viewport-zoom.css'],
      js: ['viewport-zoom.js'],
      check: function () { return !!root.LyraViewportZoom; },
    },
    'work-pop': {
      css: ['work-pop.css'],
      js: ['work-pop.js'],
      check: function () { return !!root.LyraWorkPop; },
    },
    'atrium': {
      css: ['atrium.css'],
      js: ['atrium.js'],
      check: function () { return !!root.LyraAtrium; },
    },
    'widget-editor': {
      css: [],
      needs: ['select.js'],
      js: ['widget-editor.js'],
      check: function () { return !!root.LyraWidgetEditor; },
    },
    'reaction-picker': {
      css: ['reaction-picker.css'],
      js: ['reaction-picker.js'],
      check: function () { return !!root.LyraReactionPicker; },
    },
    'compact-runs': {
      css: ['compact-runs.css'],
      js: ['compact-runs.js'],
      check: function () { return !!root.LyraCompactRuns; },
    },
    'quick-choices': {
      css: ['quick-choices.css'],
      js: ['quick-choices.js'],
      check: function () { return !!root.LyraQuickChoices; },
    },
    'touch-selection': {
      css: [],
      needs: [],
      js: ['touch-selection.js'],
      check: function () { return !!root.LyraTouchSelection; },
    },
    'ref-tips': {
      css: [],
      needs: [],
      js: ['ref-tips.js'],
      check: function () { return !!root.LyraRefTips; },
    },
    'notifications': {
      css: [],
      needs: [],
      js: ['notifications.js'],
      check: function () { return !!root.LyraNotifications; },
    },
    'thread-search': {
      css: ['thread-search.css'],
      needs: [],
      js: ['thread-search.js'],
      check: function () { return !!root.LyraThreadSearch && loadedCss['thread-search.css']; },
    },
    'chat-tabs-drag': {
      css: [],
      needs: [],
      js: ['chat-tabs-drag.js'],
      check: function () { return !!root.LyraChatTabsDrag; },
    },
    'dm-notice': {
      css: ['dm-notice.css'],
      needs: [],
      js: ['dm-notice.js'],
      check: function () { return !!root.LyraDmNotice && loadedCss['dm-notice.css']; },
    },
    'favorites': {
      css: ['favorites.css'],
      needs: [],
      js: ['favorites.js'],
      check: function () { return typeof root.LyraFavorites === 'function' && loadedCss['favorites.css']; },
    },
  };

  var IDLE_PREFETCH = ['chat-menus', 'members', 'imgpop', 'comments', 'memory-citations', 'pins', 'roster-reorder', 'viewport-zoom', 'work-pop', 'quick-switcher', 'message-details', 'agent-details', 'thread-search', 'ref-tips', 'notifications', 'chat-tabs-drag', 'dm-notice'];

  var CSS_ORDER = [
    'vendor/katex/katex.min.css',
    'markdown.css',
    'imgpop.css',
    'avatar.css',
    'lifecycle.css',
    'work-pop.css',
    'reactions.css',
    'app.css', 'signin-prompt.css', 'thread-search.css', 'agent-details.css', 'projects-ui.css', 'pins.css', 'dm-notice.css',
    'message-details.css', 'attachments.css',
    'favorites.css',
    'avatar-editor.css',
    'quick-switcher.css',
    'chat-swipe.css',
    'guest.css',
    'federation.css',
    'members.css',
    'task-watchdog.css',
    'work-inspector.css',
    'agent-memory.css',
    'skills.css',
    'hooks-admin.css',
    'wakeups-modal.css',
    'float-shell.css', 'comments.css',
    'widgets.css',
    'compact-runs.css',
    'atrium.css',
    'task-timeline.css',
    'task-gantt.css',
    'senate.css',
    'spend.css',
    'viewport-zoom.css',
    'reaction-picker.css',
    'quick-choices.css',
  ];

  var inflightCss = {};
  var inflightJs = {};
  var loadedCss = {};
  var loadedJs = {};
  var bootBuild = null;
  var serverBuild = null;
  var skewed = false;
  var skewListeners = [];
  var headProbe = null;
  var myLazyVersion = null;

  function detectSelfVersion() {
    try {
      var cs = root.document && root.document.currentScript;
      var src = cs && cs.getAttribute ? cs.getAttribute('src') : '';
      var m = src && src.match(/[?&]v=([0-9a-f]{8})(?:&|$)/);
      if (m) myLazyVersion = m[1];
    } catch (_e) { /* ignore */ }
  }
  detectSelfVersion();

  function makeError(code, message) {
    var err = new Error(message);
    err.code = code;
    return err;
  }

  function isSafeRel(rel) {
    if (typeof rel !== 'string' || !SAFE_REL_RE.test(rel)) return false;
    var parts = rel.split('/');
    for (var i = 0; i < parts.length; i++) {
      if (parts[i] === '.' || parts[i] === '..') return false;
    }
    return true;
  }

  function assetUrl(rel, versions) {
    if (!isSafeRel(rel)) {
      throw makeError('invalid_asset', 'Unsafe static asset path: ' + String(rel));
    }
    var map = versions || VERSIONS;
    var v = map && Object.prototype.hasOwnProperty.call(map, rel) ? map[rel] : null;
    return '/static/' + rel + (v ? '?v=' + v : '');
  }

  function stripQuery(url) {
    if (typeof url !== 'string') return '';
    var q = url.indexOf('?');
    return q === -1 ? url : url.slice(0, q);
  }

  function isSaveData(nav) {
    var n = nav || (typeof root.navigator !== 'undefined' ? root.navigator : null);
    return !!(n && n.connection && n.connection.saveData === true);
  }

  function revealSkewBanner() {
    try {
      var doc = root.document;
      if (!doc) return;
      var b = doc.getElementById('build-skew-banner');
      if (b) b.hidden = false;
      var main = doc.getElementById('main');
      if (main && main.hidden && b) {
        var login = doc.getElementById('login');
        if (login && !login.hidden && b.parentNode !== login) login.insertBefore(b, login.firstChild);
      }
    } catch (_e) { /* ignore */ }
  }

  function notifySkew() {
    revealSkewBanner();
    var info = { bootBuild: bootBuild, serverBuild: serverBuild };
    for (var i = 0; i < skewListeners.length; i++) {
      try { skewListeners[i](info); } catch (_e) { /* ignore listener errors */ }
    }
  }

  function observeBuild(value) {
    if (typeof value !== 'string') return skewed;
    var clean = value.trim();
    if (!clean) return skewed;
    if (bootBuild === null) {
      bootBuild = clean;
      serverBuild = clean;
      return false;
    }
    if (clean !== bootBuild) {
      serverBuild = clean;
      var first = !skewed;
      skewed = true;
      if (first) notifySkew();
    }
    return skewed;
  }

  function onSkew(fn) {
    if (typeof fn !== 'function') return function () {};
    skewListeners.push(fn);
    if (skewed) {
      try { fn({ bootBuild: bootBuild, serverBuild: serverBuild }); } catch (_e) { /* ignore */ }
    }
    return function () {
      var idx = skewListeners.indexOf(fn);
      if (idx >= 0) skewListeners.splice(idx, 1);
    };
  }

  function findExistingLink(doc, basePath) {
    var links = doc.querySelectorAll('link[rel="stylesheet"]');
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute('href') || '';
      if (stripQuery(href) === basePath || stripQuery(href).endsWith(basePath)) return links[i];
    }
    return null;
  }

  function findExistingScript(doc, basePath) {
    var scripts = doc.querySelectorAll('script[src]');
    for (var i = 0; i < scripts.length; i++) {
      var src = scripts[i].getAttribute('src') || '';
      if (stripQuery(src) === basePath || stripQuery(src).endsWith(basePath)) return scripts[i];
    }
    return null;
  }

  function checkBuildViaHead(opts) {
    if (skewed) {
      notifySkew();
      return Promise.resolve('version_skew');
    }
    var customFetch = opts && typeof opts.fetch === 'function' ? opts.fetch : null;
    if (!customFetch && headProbe) return headProbe;
    var fetcher = customFetch || (typeof root.fetch === 'function' ? function (u, o) { return root.fetch(u, o); } : null);
    if (!fetcher) return Promise.resolve('load_failed');
    var p = fetcher('/', { method: 'HEAD', cache: 'no-store', credentials: 'same-origin' }).then(function (res) {
      if (!customFetch) headProbe = null;
      if (!res || !res.headers || typeof res.headers.get !== 'function') return 'load_failed';
      var b = res.headers.get('X-Lyra-Build');
      if (b && bootBuild !== null) {
        if (observeBuild(b)) return 'version_skew';
        return 'load_failed';
      }
      var lv = res.headers.get('X-Lyra-Lazy-Version');
      if (lv && myLazyVersion && lv.trim() !== myLazyVersion) {
        serverBuild = (b && b.trim()) || lv.trim();
        skewed = true;
        notifySkew();
        return 'version_skew';
      }
      if (b && bootBuild === null) observeBuild(b);
      return 'load_failed';
    }, function () {
      if (!customFetch) headProbe = null;
      return 'load_failed';
    });
    if (!customFetch) headProbe = p;
    return p;
  }

  function isStaticResourceTarget(el) {
    if (!el || !el.tagName) return false;
    var tag = el.tagName.toUpperCase();
    var raw = '';
    if (tag === 'SCRIPT') raw = el.getAttribute ? (el.getAttribute('src') || '') : '';
    else if (tag === 'LINK' && String(el.rel || '').toLowerCase() === 'stylesheet') {
      raw = el.getAttribute ? (el.getAttribute('href') || '') : '';
    } else return false;
    return raw.indexOf('/static/') === 0;
  }

  if (typeof root.document !== 'undefined' && root.document && typeof root.document.addEventListener === 'function') {
    root.document.addEventListener('error', function (ev) {
      var target = ev && ev.target;
      if (!isStaticResourceTarget(target)) return;
      if (target.dataset && target.dataset.lyraLazyManaged === '1') return;
      checkBuildViaHead();
    }, true);
  }

  function relFromHref(href) {
    var clean = stripQuery(href || '');
    var idx = clean.indexOf('/static/');
    return idx >= 0 ? clean.slice(idx + 8) : '';
  }

  function insertStyleLink(d, rel, link) {
    var slot = CSS_ORDER.indexOf(rel);
    if (slot >= 0 && typeof d.head.insertBefore === 'function' && typeof d.head.querySelectorAll === 'function') {
      var links = d.head.querySelectorAll('link[rel="stylesheet"]');
      for (var i = 0; i < links.length; i++) {
        var other = CSS_ORDER.indexOf(relFromHref(links[i].getAttribute ? links[i].getAttribute('href') : links[i].href));
        if (other > slot && links[i].parentNode === d.head) {
          d.head.insertBefore(link, links[i]);
          return;
        }
      }
    }
    d.head.appendChild(link);
  }

  function loadStyle(rel, doc, opts) {
    var d = doc || root.document;
    var url = assetUrl(rel);
    if (loadedCss[rel]) return Promise.resolve(url);
    if (inflightCss[rel]) return inflightCss[rel];
    if (!d || !d.head) return Promise.reject(makeError('no_document', 'Document unavailable'));
    var existingLink = findExistingLink(d, '/static/' + rel);
    if (existingLink && (!existingLink.dataset || existingLink.dataset.lyraLazyPending !== '1')) {
      loadedCss[rel] = true;
      return Promise.resolve(url);
    }
    inflightCss[rel] = new Promise(function (resolve, reject) {
      var link = d.createElement('link');
      link.rel = 'stylesheet';
      link.href = url;
      link.dataset.lyraLazyManaged = '1';
      link.dataset.lyraLazyPending = '1';
      link.addEventListener('load', function () {
        delete link.dataset.lyraLazyPending;
        loadedCss[rel] = true;
        delete inflightCss[rel];
        resolve(url);
      }, { once: true });
      link.addEventListener('error', function () {
        delete inflightCss[rel];
        if (link.parentNode) link.parentNode.removeChild(link);
        checkBuildViaHead(opts).then(function (kind) {
          if (kind === 'version_skew') reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
          else reject(makeError('load_failed', 'Failed to load stylesheet: ' + rel));
        });
      }, { once: true });
      insertStyleLink(d, rel, link);
    });
    return inflightCss[rel];
  }

  function loadScript(rel, doc, opts, free) {
    var d = doc || root.document;
    var url = assetUrl(rel);
    if (loadedJs[rel]) return Promise.resolve(url);
    if (inflightJs[rel]) return inflightJs[rel];
    if (!d || !d.head) return Promise.reject(makeError('no_document', 'Document unavailable'));
    var existing = findExistingScript(d, '/static/' + rel);
    if (existing && existing.dataset && existing.dataset.lyraLazyLoaded === '1') {
      loadedJs[rel] = true;
      return Promise.resolve(url);
    }
    inflightJs[rel] = new Promise(function (resolve, reject) {
      var script = d.createElement('script');
      script.src = url;
      script.async = !!free;
      script.dataset.lyraLazyManaged = '1';
      script.addEventListener('load', function () {
        script.dataset.lyraLazyLoaded = '1';
        loadedJs[rel] = true;
        delete inflightJs[rel];
        resolve(url);
      }, { once: true });
      script.addEventListener('error', function () {
        delete inflightJs[rel];
        if (script.parentNode) script.parentNode.removeChild(script);
        checkBuildViaHead(opts).then(function (kind) {
          if (kind === 'version_skew') reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
          else reject(makeError('load_failed', 'Failed to load script: ' + rel));
        });
      }, { once: true });
      d.head.appendChild(script);
    });
    return inflightJs[rel];
  }

  function preloadScript(rel, doc) {
    if (!doc || !doc.head || loadedJs[rel] || inflightJs[rel]) return;
    var link = doc.createElement('link');
    link.rel = 'preload';
    link.as = 'script';
    link.href = assetUrl(rel);
    doc.head.appendChild(link);
  }

  function load(name, opts) {
    var bundle = BUNDLES[name];
    if (!bundle) return Promise.reject(makeError('unknown_bundle', 'Unknown lazy bundle: ' + String(name)));
    var doc = opts && opts.document ? opts.document : root.document;
    var alreadyReady = !(opts && opts.force) && typeof bundle.check === 'function' && bundle.check();
    var allCssReady = bundle.css.every(function (rel) {
      if (inflightCss[rel]) return false;
      if (loadedCss[rel]) return true;
      var el = doc && findExistingLink(doc, '/static/' + rel);
      return !!(el && (!el.dataset || el.dataset.lyraLazyPending !== '1'));
    });
    if (alreadyReady && allCssReady) return Promise.resolve(name);
    if (skewed) {
      notifySkew();
      return Promise.reject(makeError('version_skew', 'Lyra was updated. Reload to continue.'));
    }
    var tasks = [];
    for (var i = 0; i < bundle.css.length; i++) {
      tasks.push(loadStyle(bundle.css[i], doc, opts));
    }
    if (!alreadyReady && bundle.js.length) {
      var free = !!bundle.needs;
      var needs = (bundle.needs || []).filter(function (rel) { return !loadedJs[rel]; });
      if (needs.length) bundle.js.forEach(function (rel) { preloadScript(rel, doc); });
      var jsChain = needs.length
        ? Promise.all(needs.map(function (rel) { return loadScript(rel, doc, opts, free); }))
        : loadScript(bundle.js[0], doc, opts, free);
      for (var j = needs.length ? 0 : 1; j < bundle.js.length; j++) {
        (function (rel) {
          jsChain = jsChain.then(function () { return loadScript(rel, doc, opts, free); });
        })(bundle.js[j]);
      }
      tasks.push(jsChain);
    }
    return Promise.all(tasks).then(function () { return name; });
  }

  function isLoaded(name) {
    var bundle = BUNDLES[name];
    if (!bundle) return false;
    return typeof bundle.check === 'function' && !!bundle.check();
  }

  function prefetchIdle(names, opts) {
    var list = Array.isArray(names) ? names.slice() : IDLE_PREFETCH.slice();
    if (!list.length || skewed || isSaveData(opts && opts.navigator)) return false;
    var run = function () {
      if (skewed || isSaveData(opts && opts.navigator)) return;
      var chain = Promise.resolve();
      list.forEach(function (name) {
        chain = chain.then(function () {
          if (skewed) return;
          return load(name, opts).catch(function () { /* silent background prefetch */ });
        });
      });
    };
    if (typeof root.requestIdleCallback === 'function') {
      root.requestIdleCallback(run, { timeout: 2500 });
    } else if (typeof root.setTimeout === 'function') {
      root.setTimeout(run, 1200);
    } else {
      run();
    }
    return true;
  }

  function resetState() {
    inflightCss = {};
    inflightJs = {};
    loadedCss = {};
    loadedJs = {};
    bootBuild = null;
    serverBuild = null;
    skewed = false;
    skewListeners = [];
    headProbe = null;
  }

  root.LyraLazy = {
    VERSIONS: Object.assign({}, VERSIONS),
    BUNDLES: Object.keys(BUNDLES),
    CSS_ORDER: CSS_ORDER.slice(),
    IDLE_PREFETCH: IDLE_PREFETCH.slice(),
    isSafeRel: isSafeRel,
    assetUrl: assetUrl,
    isSaveData: isSaveData,
    observeBuild: observeBuild,
    onSkew: onSkew,
    isSkewed: function () { return skewed; },
    getBuild: function () { return { bootBuild: bootBuild, serverBuild: serverBuild }; },
    isLoaded: isLoaded,
    load: load,
    loadCss: function (rel, opts) { return loadStyle(rel, opts && opts.document ? opts.document : root.document, opts); },
    prefetchIdle: prefetchIdle,
    _resetForTest: resetState,
  };
})(typeof window !== 'undefined' ? window : globalThis);
