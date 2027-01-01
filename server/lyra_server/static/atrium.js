// Task #377 Stage 3: Atrium persistent top-bar widget launcher, folders, icon picker & arrange mode (lazy).
(function (root) {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HOLD_MS = 450;
  var DWELL_MS = 500;
  var LIVE_MS = 180;           // Task #440: tiles slide this long while a drag reorders them
  var MOVE_PX = 10;
  var FLIP_MS = 180;
  var TEXT_MAX = 40;
  var DESKTOP_CELL_W = 42;
  var PHONE_CELL_W = 44;
  var SEP_W = 8;
  var TABS_GAP = 8;                    // kept free between the last tab and the bar, besides the row's own gap
  var HOTKEY_STORAGE_KEY = 'lyra.atrium.hotkeys.v1';

  var PICKABLE_TONES = [
    'slate', 'ink', 'dusk', 'plum', 'rose', 'clay',
    'ochre', 'olive', 'sage', 'teal', 'harbour',
  ];
  var FALLBACK_TONE = 'graphite';
  var TONES = PICKABLE_TONES.concat([FALLBACK_TONE]);
  var TONE_SET = new Set(TONES);
  var TONE_LABELS = {
    slate: 'Slate', ink: 'Ink', dusk: 'Dusk', plum: 'Plum', rose: 'Rose', clay: 'Clay',
    ochre: 'Ochre', olive: 'Olive', sage: 'Sage', teal: 'Teal', harbour: 'Harbour', graphite: 'Graphite',
  };

  // 26 linear glyphs on a 24x24 grid (round caps & joins, path/shape primitives via createElementNS).
  var GLYPHS = {
    cards: [['rect', { x: 4, y: 5, width: 11, height: 15, rx: 2 }], ['path', { d: 'M9 3h9a2 2 0 0 1 2 2v12' }], ['path', { d: 'M9.5 10.5l1.5 2-1.5 2-1.5-2z' }]],
    dice: [['rect', { x: 4, y: 4, width: 16, height: 16, rx: 3 }], ['circle', { cx: 8.5, cy: 8.5, r: 1 }], ['circle', { cx: 15.5, cy: 8.5, r: 1 }], ['circle', { cx: 12, cy: 12, r: 1 }], ['circle', { cx: 8.5, cy: 15.5, r: 1 }], ['circle', { cx: 15.5, cy: 15.5, r: 1 }]],
    board: [['rect', { x: 4, y: 4, width: 16, height: 16, rx: 2 }], ['path', { d: 'M4 9.5h16M4 14.5h16M9.5 4v16M14.5 4v16' }]],
    trophy: [['path', { d: 'M8 4h8v5a4 4 0 0 1-8 0z' }], ['path', { d: 'M8 6H5a2 2 0 0 0 2 4h1M16 6h3a2 2 0 0 1-2 4h-1' }], ['path', { d: 'M12 13v4M8.5 20h7M10 17h4' }]],
    note: [['path', { d: 'M10 17V6l9-2v11' }], ['circle', { cx: 7.5, cy: 17.5, r: 2.5 }], ['circle', { cx: 16.5, cy: 15.5, r: 2.5 }]],
    radio: [['circle', { cx: 12, cy: 12, r: 2 }], ['path', { d: 'M8.5 15.5a5 5 0 0 1 0-7M15.5 8.5a5 5 0 0 1 0 7M5.5 18.5a9.2 9.2 0 0 1 0-13M18.5 5.5a9.2 9.2 0 0 1 0 13' }]],
    camera: [['path', { d: 'M4 8.5a2 2 0 0 1 2-2h2l1.5-2h5L16 6.5h2a2 2 0 0 1 2 2v8.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z' }], ['circle', { cx: 12, cy: 12.5, r: 3.5 }]],
    chart: [['path', { d: 'M4 20h16' }], ['path', { d: 'M7 20v-6M12 20V7M17 20v-10' }]],
    trend: [['path', { d: 'M4 17l5.5-5.5 4 3.5L20 7' }], ['path', { d: 'M15 7h5v5' }]],
    pulse: [['path', { d: 'M3 12h4l2.5-6 4 12 2.5-6H21' }]],
    poll: [['rect', { x: 4, y: 5, width: 10, height: 3.5, rx: 1 }], ['rect', { x: 4, y: 10.25, width: 16, height: 3.5, rx: 1 }], ['rect', { x: 4, y: 15.5, width: 7, height: 3.5, rx: 1 }]],
    checklist: [['path', { d: 'M4.5 7.5l1.5 1.5 3-3M11.5 7.5h8' }], ['path', { d: 'M4.5 12.5l1.5 1.5 3-3M11.5 12.5h8' }], ['path', { d: 'M4.5 17.5l1.5 1.5 3-3M11.5 17.5h8' }]],
    calendar: [['rect', { x: 4, y: 5.5, width: 16, height: 14.5, rx: 2 }], ['path', { d: 'M4 10h16M8.5 3.5v4M15.5 3.5v4' }]],
    timer: [['circle', { cx: 12, cy: 13, r: 7 }], ['path', { d: 'M12 9.5V13l2.5 2M9.5 3.5h5M12 3.5V6' }]],
    chat: [['path', { d: 'M5 5.5h14a1.5 1.5 0 0 1 1.5 1.5v8.5A1.5 1.5 0 0 1 19 17h-8l-4.5 3v-3H5a1.5 1.5 0 0 1-1.5-1.5V7A1.5 1.5 0 0 1 5 5.5z' }]],
    doc: [['path', { d: 'M6 4h8l4 4v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z' }], ['path', { d: 'M14 4v4h4M8.5 12.5h7M8.5 16h5' }]],
    book: [['path', { d: 'M4.5 6.5C6.5 5 9.5 5 12 6.5V19c-2.5-1.5-5.5-1.5-7.5 0z' }], ['path', { d: 'M19.5 6.5C17.5 5 14.5 5 12 6.5V19c2.5-1.5 5.5-1.5 7.5 0z' }]],
    map: [['path', { d: 'M4 6.5l5-2 6 2 5-2v13l-5 2-6-2-5 2z' }], ['path', { d: 'M9 4.5v13M15 6.5v13' }]],
    globe: [['circle', { cx: 12, cy: 12, r: 8 }], ['path', { d: 'M4 12h16M12 4a12 12 0 0 1 0 16M12 4a12 12 0 0 0 0 16' }]],
    flask: [['path', { d: 'M9.5 4h5M10.5 4v5.5L5.5 18a1.8 1.8 0 0 0 1.6 2.5h9.8a1.8 1.8 0 0 0 1.6-2.5l-5-8.5V4' }], ['path', { d: 'M8 15h8' }]],
    code: [['path', { d: 'M8.5 8l-4 4 4 4M15.5 8l4 4-4 4M13 6l-2 12' }]],
    term: [['rect', { x: 3.5, y: 5, width: 17, height: 14, rx: 2 }], ['path', { d: 'M7.5 10l2.5 2-2.5 2M12.5 14h4' }]],
    palette: [['path', { d: 'M12 4a8 8 0 1 0 0 16 1.8 1.8 0 0 0 1.6-2.6c-.4-.8.2-1.9 1.1-1.9H16a4 4 0 0 0 4-4C20 7.3 16.4 4 12 4z' }], ['circle', { cx: 8.5, cy: 10.5, r: 1 }], ['circle', { cx: 11.5, cy: 7.5, r: 1 }], ['circle', { cx: 15.5, cy: 9.5, r: 1 }]],
    traffic: [['path', { d: 'M8 19V5M4.5 8.5L8 5l3.5 3.5' }], ['path', { d: 'M16 5v14M12.5 15.5L16 19l3.5-3.5' }]],
    server: [['rect', { x: 4, y: 4.5, width: 16, height: 6.5, rx: 1.5 }], ['rect', { x: 4, y: 13, width: 16, height: 6.5, rx: 1.5 }], ['circle', { cx: 7.5, cy: 7.75, r: 0.75 }], ['circle', { cx: 7.5, cy: 16.25, r: 0.75 }], ['path', { d: 'M12 7.75h4.5M12 16.25h4.5' }]],
    spark: [['path', { d: 'M12 3.5l2 6 6 2.5-6 2-2 6.5-2.5-6.5-6-2 6-2.5z' }]],
  };
  var GLYPH_IDS = Object.keys(GLYPHS);
  var GLYPH_SET = new Set(GLYPH_IDS);

  var KEYWORD_RULES = [
    [['poker', "hold'em", 'card'], 'cards'],
    [['dice', 'roll'], 'dice'],
    [['chess', 'board', 'grid'], 'board'],
    [['score', 'leaderboard'], 'trophy'],
    [['music', 'audio', 'player', 'playlist', 'song'], 'note'],
    [['radio', 'stream', 'broadcast'], 'radio'],
    [['photo', 'image', 'gallery', 'camera'], 'camera'],
    [['chart', 'stats', 'bar'], 'chart'],
    [['trend', 'forecast', 'growth'], 'trend'],
    [['monitor', 'status', 'vitals', 'eeg'], 'pulse'],
    [['poll', 'vote', 'survey'], 'poll'],
    [['todo', 'checklist', 'tasks'], 'checklist'],
    [['calendar', 'schedule'], 'calendar'],
    [['timer', 'pomodoro', 'countdown', 'clock'], 'timer'],
    [['chat', 'thread'], 'chat'],
    [['report', 'doc', 'spec'], 'doc'],
    [['book', 'reading', 'paper'], 'book'],
    [['map', 'route', 'location'], 'map'],
    [['world', 'translate', 'globe'], 'globe'],
    [['lab', 'experiment'], 'flask'],
    [['code', 'diff', 'snippet'], 'code'],
    [['terminal', 'shell', 'log'], 'term'],
    [['draw', 'design', 'colour', 'palette'], 'palette'],
  ].map(function (pair) {
    return [
      pair[0].map(function (kw) {
        var esc = kw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        return new RegExp('(?:^|[^a-z0-9])' + esc + 's?(?=$|[^a-z0-9])');
      }),
      pair[1],
    ];
  });

  function utf8Bytes(str) {
    if (typeof TextEncoder === 'function') return new TextEncoder().encode(String(str));
    var out = [];
    var s = String(str);
    for (var i = 0; i < s.length; i++) {
      var code = s.charCodeAt(i);
      if (code < 0x80) out.push(code);
      else if (code < 0x800) out.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
      else if (code >= 0xd800 && code <= 0xdbff && i + 1 < s.length) {
        var next = s.charCodeAt(++i);
        var cp = 0x10000 + (((code & 0x3ff) << 10) | (next & 0x3ff));
        out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
      } else {
        out.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
      }
    }
    return out;
  }

  function fnv1a32(value) {
    var bytes = utf8Bytes(value);
    var h = 0x811c9dc5;
    for (var i = 0; i < bytes.length; i++) {
      h ^= bytes[i];
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h >>> 0;
  }

  function resolveAutoIcon(messageId, title) {
    var text = String(title || '').toLowerCase();
    var glyph = 'spark';
    for (var i = 0; i < KEYWORD_RULES.length; i++) {
      var rxs = KEYWORD_RULES[i][0];
      var hit = false;
      for (var j = 0; j < rxs.length; j++) {
        if (rxs[j].test(text)) { hit = true; break; }
      }
      if (hit) { glyph = KEYWORD_RULES[i][1]; break; }
    }
    var tone = PICKABLE_TONES[fnv1a32(messageId) % PICKABLE_TONES.length];
    return { glyph: glyph, tone: tone, ref: 'glyph:' + glyph + ':' + tone };
  }

  var SHA256_REF_RE = /^sha256:([0-9a-f]{64})$/;
  var ICON_UPLOAD_MIMES = { 'image/png': true, 'image/jpeg': true, 'image/webp': true };
  var ICON_EXT_MIMES = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp' };
  var DEFAULT_ICON_LIMITS = { max_upload_bytes: 1048576, max_icons: 128, max_out_bytes: 65536, min_dim: 32, max_dim: 4096 };
  var REMOTE_SPINNER_DELAY_MS = 150;
  var REMOTE_RECONNECT_TIMEOUT_MS = 8000;

  function remoteAutoIconSeed(orgId, remoteMid) {
    return 'org:' + String(orgId) + ':msg:' + String(remoteMid);
  }

  function isRemoteItemObj(x) {
    return !!(x && (x.remote === true || (x.saved_guest_org_id != null && x.remote_message_id != null)));
  }

  function runtimeKeyOfItem(it) {
    if (!it) return null;
    if (isRemoteItemObj(it)) return 'org:' + String(it.saved_guest_org_id) + ':' + String(it.remote_message_id);
    if (it.hidden || it.widget_message_id == null) return null;
    return 'local:' + String(it.widget_message_id);
  }

  function normalizeRtKey(idOrKey) {
    if (idOrKey == null) return null;
    if (typeof idOrKey === 'string' && (idOrKey.startsWith('local:') || idOrKey.startsWith('org:'))) return idOrKey;
    var n = Number(idOrKey);
    return Number.isFinite(n) && n > 0 ? ('local:' + String(n)) : null;
  }

  function cssEsc(s) {
    return (root.CSS && typeof root.CSS.escape === 'function')
      ? root.CSS.escape(String(s))
      : String(s).replace(/["\\]/g, '\\$&');
  }

  function parseIconRef(ref, messageId, title, fit) {
    if (typeof ref === 'string') {
      var sm = SHA256_REF_RE.exec(ref);
      if (sm) {
        return {
          kind: 'custom',
          sha256: sm[1],
          url: '/api/v1/atrium/icons/' + sm[1],
          fit: fit === 'contain' ? 'contain' : 'cover',
          ref: ref,
          fallback: resolveAutoIcon(messageId, title),
        };
      }
      var m = /^glyph:([a-z][a-z0-9-]{0,31}):([a-z][a-z0-9-]{0,15})$/.exec(ref);
      if (m && GLYPH_SET.has(m[1]) && TONE_SET.has(m[2])) {
        return { kind: 'glyph', glyph: m[1], tone: m[2], ref: ref };
      }
    }
    var fb = resolveAutoIcon(messageId, title);
    return { kind: 'glyph', glyph: fb.glyph, tone: fb.tone, ref: fb.ref };
  }

  function canMutateRole(role) {
    return role === 'owner' || role === 'consul' || role === 'senator' || role === 'guest';
  }

  function permissions(role, info) {
    var r = role || 'guest';
    var o = info || {};
    var isOwner = r === 'owner';
    var isConsul = r === 'consul';
    var isSenator = r === 'senator';
    var isGuest = r === 'guest';
    var allowed = canMutateRole(r);
    var isFolder = o.kind === 'folder';
    if (isGuest) {
      return {
        canPin: !isFolder,
        canEdit: !isFolder,
        canEditLabel: !isFolder,
        canEditIcon: !isFolder,
        canUploadIcons: false,
        canRemove: !isFolder,
        canMove: !isFolder,
        canCreateFolder: false,
        canDeleteFolder: false,
        canLock: false,
        canManageEmptyFolders: false,
        showLockBadge: false,
      };
    }
    var itemLocked = !!o.locked;
    var parentLocked = !!o.parentLocked;
    var isOwn = o.viewerId != null && o.pinnedBy != null && Number(o.pinnedBy) === Number(o.viewerId);
    var guestWritten = !!o.guestWritten;
    var hasLockedChild = !!o.hasLockedChild;
    var editableItem = isOwner || (!itemLocked && !parentLocked && (isConsul || (isSenator && isOwn)));
    var editableFolder = isOwner || (!itemLocked && isConsul);
    var canEditIcon = allowed && !isFolder && (isOwner || (!itemLocked && !parentLocked && !guestWritten && (isConsul || isSenator)));
    return {
      canPin: allowed && (!guestWritten || isOwner),
      canEdit: allowed && (isFolder ? editableFolder : editableItem),
      canEditLabel: allowed && (isFolder ? editableFolder : editableItem),
      canEditIcon: canEditIcon,
      canUploadIcons: allowed,
      canRemove: allowed && (isFolder ? (editableFolder && (isOwner || !hasLockedChild)) : editableItem),
      canMove: allowed && (isFolder ? editableFolder : editableItem),
      canCreateFolder: isOwner || isConsul,
      canDeleteFolder: isOwner || (isConsul && !itemLocked && !hasLockedChild),
      canLock: isOwner,
      canManageEmptyFolders: isOwner || isConsul,
      showLockBadge: !isFolder && (itemLocked || parentLocked || (isSenator && !isOwn)) || (isFolder && (itemLocked || isSenator)),
    };
  }

  // Middle 50% of tile width enters folder creation / drop zone; outer 25% each side reorders.
  function classifyDragZone(relX, width) {
    var w = Number(width) || 0;
    if (w <= 0) return 'before';
    var f = relX / w;
    if (f < 0.25) return 'before';
    if (f > 0.75) return 'after';
    return 'center';
  }

  var DRAWER_SHEET_ID = 'atrium-drawer-sheet';

  function isCompactAtriumWidth(vw) {
    return (Number(vw) || 1280) < 640;
  }

  // Only a fallback for when the row cannot be measured; a measured row decides by its real free space.
  function maxCellsForWidth(vw) {
    if (vw >= 1400) return 7;
    if (vw >= 1200) return 5;
    if (isCompactAtriumWidth(vw)) return 1;
    return 2;
  }

  function selectFolderPreviewItems(itemIds, getItem) {
    var ids = Array.isArray(itemIds) ? itemIds : [];
    var out = [];
    for (var i = 0; i < ids.length && out.length < 4; i++) {
      var it = getItem ? getItem(ids[i]) : null;
      if (it && !it.hidden) out.push(it);
    }
    return out;
  }

  function selectCompactPreviewEntries(entries, opts) {
    var list = Array.isArray(entries) ? entries : [];
    var o = opts || {};
    var getFolderEntries = typeof o.getFolderEntries === 'function' ? o.getFolderEntries : null;
    var getItem = typeof o.getItem === 'function' ? o.getItem : null;
    var isOwner = !!o.isOwner;
    var lim = Number(o.limit);
    var max = (o.limit == null || !Number.isFinite(lim)) ? 4 : Math.max(0, lim);
    var out = [];
    var seen = new Set();

    function pushItem(it) {
      if (out.length >= max || !it || it.hidden) return;
      if (it.kind === 'native') {
        if (isOwner) out.push({ kind: 'native', id: it.id, item: it });
        return;
      }
      var isRem = isRemoteItemObj(it);
      if (isRem && !isOwner) return;
      var k = runtimeKeyOfItem(it) || ((isRem ? 'remote_item:' : 'item:') + String(it.id));
      if (k && seen.has(k)) return;
      if (k) seen.add(k);
      out.push({ kind: isRem ? 'remote_item' : 'item', item: it });
    }

    function folderGetItem(ref) {
      if (!isOwner && ref && typeof ref === 'object' && (ref.kind === 'remote_item' || ref.kind === 'native')) return null;
      var it = getItem ? getItem(ref) : null;
      if (!it || it.hidden) return null;
      if (!isOwner && isRemoteItemObj(it)) return null;
      return it;
    }

    for (var i = 0; i < list.length && out.length < max; i++) {
      var e = list[i];
      if (!e) continue;
      if (e.kind === 'folder') {
        var fRefs = getFolderEntries ? getFolderEntries(e.folder) : [];
        var fItems = selectFolderPreviewItems(fRefs, folderGetItem);
        for (var j = 0; j < fItems.length && out.length < max; j++) {
          pushItem(fItems[j]);
        }
      } else if (e.kind === 'item' || e.kind === 'remote_item') {
        if (e.kind === 'remote_item' && !isOwner) continue;
        pushItem(e.item);
      } else if (e.kind === 'native' && isOwner) {
        out.push(e);
      } else if (e.kind === 'temp') {
        var rt = e.rt;
        if (!rt || (rt.remote && !isOwner)) continue;
        var tk = normalizeRtKey(rt.key)
          || (rt.remote ? ('org:' + String(rt.orgId) + ':' + String(rt.mid)) : (normalizeRtKey(rt.mid) || ('temp:' + String(rt.mid))));
        if (tk && seen.has(tk)) continue;
        if (tk) seen.add(tk);
        out.push({ kind: 'temp', rt: rt });
      }
    }
    return out;
  }

  function filterCreateFolderPeers(items, sourceItem, role, viewerId, getFolder) {
    if (!Array.isArray(items) || !sourceItem) return [];
    var srcRemote = isRemoteItemObj(sourceItem);
    if (srcRemote && role !== 'owner') return [];
    var out = [];
    for (var i = 0; i < items.length; i++) {
      var p = items[i];
      if (!p || p.folder_id != null) continue;
      var pRemote = isRemoteItemObj(p);
      if (pRemote && role !== 'owner') continue;
      if (pRemote === srcRemote && p.id === sourceItem.id) continue;
      var pf = (p.folder_id != null && typeof getFolder === 'function') ? getFolder(p.folder_id) : null;
      var pm = permissions(role, {
        kind: 'item',
        locked: p.locked,
        parentLocked: !!(pf && pf.locked),
        pinnedBy: p.pinned_by,
        guestWritten: !pRemote && !!(p.widget && p.widget.guest_written),
        viewerId: viewerId,
      });
      if (pm.canMove) out.push(p);
    }
    return out;
  }

  function computeStripLayout(curatedList, tempList, viewportW, availPx, forceOverflow, cellPx) {
    var curated = Array.isArray(curatedList) ? curatedList : [];
    var temps = Array.isArray(tempList) ? tempList : [];
    var vw = Number(viewportW) || 1280;
    var phone = vw < 960;
    var cellW = cellPx > 0 ? cellPx : phone ? PHONE_CELL_W : DESKTOP_CELL_W;
    var sepW = SEP_W;
    var measured = typeof availPx === 'number' && Number.isFinite(availPx);
    var cap = measured && !isCompactAtriumWidth(vw) ? Math.max(1, Math.floor(availPx / cellW)) : maxCellsForWidth(vw);
    var total = curated.length + temps.length;
    if (total === 0) {
      return { curated: [], temps: [], overflowCurated: [], overflowTemps: [], showOverflow: false, showSep: false, maxCells: cap, cellW: cellW, collapsedAll: false };
    }
    if (isCompactAtriumWidth(vw)) {
      return {
        curated: [],
        temps: [],
        overflowCurated: curated.slice(),
        overflowTemps: temps.slice(),
        showOverflow: true,
        showSep: false,
        maxCells: 1,
        cellW: cellW,
        collapsedAll: true,
      };
    }
    var fit = cap;
    if (!forceOverflow && fit >= total) {
      var needSep = curated.length > 0 && temps.length > 0;
      if (!needSep || !measured || (total * cellW + sepW <= availPx)) {
        return {
          curated: curated.slice(),
          temps: temps.slice(),
          overflowCurated: [],
          overflowTemps: [],
          showOverflow: false,
          showSep: needSep,
          maxCells: cap,
          cellW: cellW,
          collapsedAll: false,
        };
      }
      fit = Math.max(1, fit - 1);
    }
    if (fit <= 1) {
      return {
        curated: [],
        temps: [],
        overflowCurated: curated.slice(),
        overflowTemps: temps.slice(),
        showOverflow: true,
        showSep: false,
        maxCells: cap,
        cellW: cellW,
        collapsedAll: true,
      };
    }
    // Overflow consumes 1 cell. Under pressure keep the most recent temp widget first (temps[0]).
    var slots = fit - 1;
    var keepTemps = [];
    if (temps.length > 0 && slots > 0) {
      keepTemps.push(temps[0]);
      slots -= 1;
    }
    var keepCurated = [];
    while (keepCurated.length < curated.length && slots > 0) {
      keepCurated.push(curated[keepCurated.length]);
      slots -= 1;
    }
    // Every pinned app is shown: the room that is left goes to the next most recent temps.
    while (keepTemps.length < temps.length && slots > 0) {
      keepTemps.push(temps[keepTemps.length]);
      slots -= 1;
    }
    var showSep = (keepCurated.length > 0 || (curated.length > keepCurated.length) || !!forceOverflow) && keepTemps.length > 0;
    if (showSep && measured) {
      var used = (keepCurated.length + keepTemps.length + 1) * cellW + sepW;
      if (used > availPx) {
        if (keepTemps.length > 1) keepTemps.pop();
        else if (keepCurated.length > 0) keepCurated.pop();
        else {
          return {
            curated: [],
            temps: [],
            overflowCurated: curated.slice(),
            overflowTemps: temps.slice(),
            showOverflow: true,
            showSep: false,
            maxCells: cap,
            cellW: cellW,
            collapsedAll: true,
          };
        }
        showSep = (keepCurated.length > 0 || (curated.length > keepCurated.length) || !!forceOverflow) && keepTemps.length > 0;
      }
    }
    return {
      curated: keepCurated,
      temps: keepTemps,
      overflowCurated: curated.slice(keepCurated.length),
      overflowTemps: temps.slice(keepTemps.length),
      showOverflow: true,
      showSep: showSep,
      maxCells: cap,
      cellW: cellW,
      collapsedAll: false,
    };
  }

  function shouldApplyLayout(state, nextRev, seq, gen, sessGen) {
    if (!state) return false;
    if (gen !== state.gen || sessGen !== state.sessGen) return false;
    if (typeof seq === 'number' && seq < state.appliedSeq) return false;
    if (state.layout && typeof nextRev === 'number' && nextRev < state.rev) return false;
    return true;
  }

  function makeLockSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.5');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var rect = doc.createElementNS(SVG_NS, 'rect');
    rect.setAttribute('x', '5'); rect.setAttribute('y', '11'); rect.setAttribute('width', '14'); rect.setAttribute('height', '10'); rect.setAttribute('rx', '2');
    var sh = doc.createElementNS(SVG_NS, 'path');
    sh.setAttribute('d', 'M8 11V7a4 4 0 0 1 8 0v4');
    svg.appendChild(rect);
    svg.appendChild(sh);
    return svg;
  }

  function makeChevronLeftSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.4');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M15 18l-6-6 6-6');
    svg.appendChild(p);
    return svg;
  }

  function makeCloseSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.3');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', 'M18 6L6 18M6 6l12 12');
    svg.appendChild(p);
    return svg;
  }

  function makeChainSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.8');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'atrium-org-glyph');
    var p1 = doc.createElementNS(SVG_NS, 'path');
    p1.setAttribute('d', 'M10 13a5 5 0 0 0 7.07 0l2.12-2.12a5 5 0 0 0-7.07-7.07L10.8 5.1');
    var p2 = doc.createElementNS(SVG_NS, 'path');
    p2.setAttribute('d', 'M14 11a5 5 0 0 0-7.07 0L4.8 13.12a5 5 0 0 0 7.07 7.07L13.2 18.9');
    svg.appendChild(p1);
    svg.appendChild(p2);
    return svg;
  }

  function makeBrokenChainSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2.8');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'atrium-org-glyph');
    var p1 = doc.createElementNS(SVG_NS, 'path');
    p1.setAttribute('d', 'M9 17H7A5 5 0 0 1 7 7h2M15 7h2a5 5 0 1 1 0 10h-2');
    var p2 = doc.createElementNS(SVG_NS, 'path');
    p2.setAttribute('d', 'M4 4l16 16');
    svg.appendChild(p1);
    svg.appendChild(p2);
    return svg;
  }

  function makeSpinnerRingSvg(doc, size) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'atrium-org-ring');
    var track = doc.createElementNS(SVG_NS, 'circle');
    track.setAttribute('cx', '12');
    track.setAttribute('cy', '12');
    track.setAttribute('r', '8.5');
    track.setAttribute('stroke', 'currentColor');
    track.setAttribute('stroke-opacity', '0.3');
    track.setAttribute('stroke-width', '3.2');
    var arc = doc.createElementNS(SVG_NS, 'path');
    arc.setAttribute('d', 'M12 3.5a8.5 8.5 0 0 1 8.5 8.5');
    arc.setAttribute('stroke', 'currentColor');
    arc.setAttribute('stroke-width', '3.2');
    arc.setAttribute('stroke-linecap', 'round');
    svg.appendChild(track);
    svg.appendChild(arc);
    return svg;
  }

  function makeSvg(doc, glyphId, size, strokeWidth, className) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', String(strokeWidth));
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    if (className) svg.setAttribute('class', className);
    var prims = GLYPHS[glyphId] || GLYPHS.spark;
    for (var i = 0; i < prims.length; i++) {
      var node = doc.createElementNS(SVG_NS, prims[i][0]);
      var attrs = prims[i][1];
      var keys = Object.keys(attrs);
      for (var k = 0; k < keys.length; k++) node.setAttribute(keys[k], String(attrs[keys[k]]));
      svg.appendChild(node);
    }
    return svg;
  }

  function makeNode(doc, tag, attrs, kids) {
    var node = doc.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'text') node.textContent = String(v);
        else if (k === 'class') node.className = String(v);
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else if (v === true) node.setAttribute(k, '');
        else node.setAttribute(k, String(v));
      }
    }
    if (kids) {
      for (var j = 0; j < kids.length; j++) {
        var c = kids[j];
        if (c == null || c === false) continue;
        node.appendChild(typeof c === 'string' ? doc.createTextNode(c) : c);
      }
    }
    return node;
  }

  function makeClientOpId() {
    if (typeof root.crypto === 'object' && root.crypto && typeof root.crypto.randomUUID === 'function') {
      return 'at-' + root.crypto.randomUUID();
    }
    return 'at-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function errCode(err) {
    return (err && err.data && (err.data.error || err.data.code)) || (err && err.code) || '';
  }

  function errMessage(err, fallback) {
    return (err && err.data && err.data.message) || (err && err.message) || fallback;
  }

  function reducedMotion() {
    try {
      return !!(root.matchMedia && root.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (_e) {
      return false;
    }
  }

  function resolvePopoverNavIndex(key, curIdx, headCount, gridCount, emptyCount, inFirstGridRow) {
    var h = Math.max(0, headCount || 0);
    var g = Math.max(0, gridCount || 0);
    var e = Math.max(0, emptyCount || 0);
    var n = h + g + e;
    if (n <= 0) return -1;
    if (key !== 'ArrowDown' && key !== 'ArrowUp' && key !== 'ArrowLeft' && key !== 'ArrowRight' && key !== 'Home' && key !== 'End') {
      return -1;
    }
    if (key === 'Home') return 0;
    if (key === 'End') return n - 1;
    if (curIdx < 0 || curIdx >= n) {
      return (key === 'ArrowUp' || key === 'ArrowLeft') ? n - 1 : (g > 0 ? h : 0);
    }
    if (key === 'ArrowRight') return (curIdx + 1) % n;
    if (key === 'ArrowLeft') return (curIdx + n - 1) % n;
    if (key === 'ArrowDown') {
      return (curIdx < h && g > 0) ? h : (curIdx + 1) % n;
    }
    if (curIdx >= h && curIdx < h + g && h > 0 && inFirstGridRow) return 0;
    return (curIdx + n - 1) % n;
  }

  function computePopoverScrollTop(curTop, maxScroll, popTop, popBottom, elTop, elBottom, stickyBottom, inHeader, pad) {
    if (!(maxScroll > 1)) return curTop;
    var p = typeof pad === 'number' ? pad : 8;
    var topBound = popTop + p;
    if (!inHeader && typeof stickyBottom === 'number' && stickyBottom > topBound && stickyBottom < popBottom) {
      topBound = stickyBottom + p;
    }
    var botBound = popBottom - p;
    var nextTop = curTop;
    if (elTop < topBound) {
      nextTop = inHeader ? 0 : Math.floor(curTop - (topBound - elTop));
    } else if (elBottom > botBound) {
      nextTop = Math.ceil(curTop + (elBottom - botBound));
    }
    return Math.max(0, Math.min(maxScroll, nextTop));
  }

  function parseHotkeyRtKey(rk) {
    if (typeof rk !== 'string') return null;
    var lm = /^local:(\d+)$/.exec(rk);
    if (lm) {
      var lmid = Number(lm[1]);
      return Number.isSafeInteger(lmid) && lmid > 0 ? { kind: 'item', mid: lmid } : null;
    }
    var om = /^org:(\d+):(\d+)$/.exec(rk);
    if (om) {
      var oid = Number(om[1]);
      var omid = Number(om[2]);
      return (Number.isSafeInteger(oid) && oid > 0 && Number.isSafeInteger(omid) && omid > 0)
        ? { kind: 'remote_item', orgId: oid, mid: omid }
        : null;
    }
    return null;
  }

  function canonicalHotkeyTarget(t) {
    if (!t || typeof t !== 'object') return null;
    if (t.kind === 'item') {
      var m = Number(t.mid);
      return Number.isSafeInteger(m) && m > 0 ? { kind: 'item', mid: m } : null;
    }
    if (t.kind === 'remote_item') {
      var oid = Number(t.orgId), rm = Number(t.mid);
      return (Number.isSafeInteger(oid) && oid > 0 && Number.isSafeInteger(rm) && rm > 0)
        ? { kind: 'remote_item', orgId: oid, mid: rm }
        : null;
    }
    if (t.kind === 'temp' && typeof t.rtKey === 'string') {
      return parseHotkeyRtKey(t.rtKey);
    }
    return null;
  }

  function hotkeyTargetOfEntry(entry) {
    if (!entry || entry.kind === 'folder') return null;
    if (entry.kind === 'item') {
      var it = entry.item;
      if (!it || it.hidden) return null;
      var mid = Number(it.widget_message_id);
      return Number.isSafeInteger(mid) && mid > 0 ? { kind: 'item', mid: mid } : null;
    }
    if (entry.kind === 'remote_item') {
      var rit = entry.item;
      if (!rit) return null;
      var oid = Number(rit.saved_guest_org_id);
      var rmid = Number(rit.remote_message_id);
      return (Number.isSafeInteger(oid) && oid > 0 && Number.isSafeInteger(rmid) && rmid > 0)
        ? { kind: 'remote_item', orgId: oid, mid: rmid }
        : null;
    }
    if (entry.kind === 'temp') {
      var rt = entry.rt;
      if (!rt) return null;
      if (rt.remote) {
        var toid = Number(rt.orgId);
        var trmid = Number(rt.mid);
        if (Number.isSafeInteger(toid) && toid > 0 && Number.isSafeInteger(trmid) && trmid > 0) {
          return { kind: 'remote_item', orgId: toid, mid: trmid };
        }
        var parsedRem = parseHotkeyRtKey(rt.key);
        return (parsedRem && parsedRem.kind === 'remote_item') ? parsedRem : null;
      }
      var tmid = Number(rt.mid);
      if (Number.isSafeInteger(tmid) && tmid > 0) return { kind: 'item', mid: tmid };
      return parseHotkeyRtKey(rt.key);
    }
    return null;
  }

  function hotkeyTargetSig(t) {
    var c = canonicalHotkeyTarget(t);
    if (!c) return null;
    if (c.kind === 'item') return 'item:' + c.mid;
    if (c.kind === 'remote_item') return 'remote_item:' + c.orgId + ':' + c.mid;
    return null;
  }

  function normalizeHotkeyMap(raw) {
    var out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    var seen = new Set();
    for (var d = 1; d <= 9; d++) {
      var k = String(d);
      var c = canonicalHotkeyTarget(raw[k]);
      var sig = hotkeyTargetSig(c);
      if (!sig || seen.has(sig)) continue;
      seen.add(sig);
      out[k] = c;
    }
    return out;
  }

  function hotkeyStorageKeyFor(role, viewerId) {
    if (role === 'guest') {
      if (viewerId == null || viewerId === '') return null;
      return HOTKEY_STORAGE_KEY + ':guest:' + String(viewerId);
    }
    return HOTKEY_STORAGE_KEY;
  }

  function readHotkeysFromStorage(storage, storageKey) {
    try {
      var key = arguments.length >= 2 ? storageKey : HOTKEY_STORAGE_KEY;
      if (!key) return {};
      var st = storage || root.localStorage;
      if (!st || typeof st.getItem !== 'function') return {};
      var raw = st.getItem(key);
      if (!raw) return {};
      return normalizeHotkeyMap(JSON.parse(raw));
    } catch (_e) {
      return {};
    }
  }

  function writeHotkeysToStorage(map, storage, storageKey) {
    try {
      var key = arguments.length >= 3 ? storageKey : HOTKEY_STORAGE_KEY;
      if (!key) return false;
      var st = storage || root.localStorage;
      if (!st) return false;
      var norm = normalizeHotkeyMap(map);
      if (Object.keys(norm).length === 0) {
        if (typeof st.removeItem === 'function') st.removeItem(key);
        else if (typeof st.setItem === 'function') st.setItem(key, '{}');
      } else if (typeof st.setItem === 'function') {
        st.setItem(key, JSON.stringify(norm));
      }
      return true;
    } catch (_e) {
      return false;
    }
  }

  function bindHotkeyInMap(map, digit, entry) {
    var k = String(digit || '');
    var target = hotkeyTargetOfEntry(entry);
    var sig = hotkeyTargetSig(target);
    var next = normalizeHotkeyMap(map);
    if (!/^[1-9]$/.test(k) || !sig) return { map: next, prevDigit: null, overwritten: null, changed: false };
    var prevDigit = null;
    for (var d = 1; d <= 9; d++) {
      var dk = String(d);
      if (next[dk] && hotkeyTargetSig(next[dk]) === sig) {
        prevDigit = dk;
        delete next[dk];
      }
    }
    var overwritten = next[k] || null;
    next[k] = target;
    return { map: next, prevDigit: prevDigit, overwritten: overwritten, changed: prevDigit !== k || !!overwritten || true };
  }

  function unbindHotkeyInMap(map, entry) {
    var target = hotkeyTargetOfEntry(entry);
    var sig = hotkeyTargetSig(target);
    var next = normalizeHotkeyMap(map);
    if (!sig) return { map: next, prevDigit: null, changed: false };
    var prevDigit = null;
    for (var d = 1; d <= 9; d++) {
      var dk = String(d);
      if (next[dk] && hotkeyTargetSig(next[dk]) === sig) {
        prevDigit = dk;
        delete next[dk];
      }
    }
    return { map: next, prevDigit: prevDigit, changed: prevDigit !== null };
  }

  // Task #433: labels used by widgets of two or more chats, trimmed and case-folded. tiles: [{ label, convId }].
  function labelKey(label) { return String(label == null ? '' : label).trim().toLowerCase(); }
  function duplicateLabels(tiles) {
    var first = new Map(), dup = new Set();
    for (var i = 0; i < tiles.length; i++) {
      var k = labelKey(tiles[i].label), cid = Number(tiles[i].convId);
      if (!k || !cid) continue;
      if (!first.has(k)) first.set(k, cid);
      else if (first.get(k) !== cid) dup.add(k);
    }
    return dup;
  }

  // === Header lines (Task #461): what a widget may send, and how its time words read ===
  // A widget describes a short line as data and the board draws it. atrium_bar.py keeps the same rules for what is saved;
  // tests/js/fixtures/atrium_bar.json runs through both, so change them together.
  var LINE_MAX = { on: 4, bytes: 4096, frames: 12, rows: 8, pieces: 6, text: 80, widgets: 8, meters: 2, number: 1e15 };
  var LINE_TIME_MIN = 946684800000, LINE_TIME_MAX = 4102444800000;       // the years 2000 to 2099
  var LINE_TONES = ['plain', 'accent', 'ok', 'warn'];
  var LINE_WORDS = ['clock', 'day', 'at', 'in', 'count'];
  var LINE_FIELDS = ['lead', 'text', 'end'];
  var LINE_KINDS = ['left', 'used', 'done'];
  var LINE_SPACE_RE = /[\u0000-\u0020\u007f-\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/g;
  // Direction controls, zero-width fillers, tag characters and lone surrogates. ZWJ and ZWNJ stay: emoji and Persian need them.
  var LINE_DROP_RE = /[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b\u200e\u200f\u202a-\u202e\u2060-\u206f\u3164\ufeff\uffa0\ufff9-\ufffb\ud800-\udfff\u{e0000}-\u{e007f}]/gu;
  var LINE_VISIBLE_RE = /[^ \u200c\u200d\u2800\ufe00-\ufe0f\u{e0100}-\u{e01ef}]/u;
  var LINE_ZONE_RE = /^[A-Za-z][A-Za-z0-9_+-]*(?:\/[A-Za-z0-9_+-]+)*$/;
  var LINE_FIELD_RE = /^[A-Za-z0-9_.-]{1,80}$/;
  var LINE_FIELD_DEPTH = 4;
  var LINE_FORBIDDEN_KEYS = ['__proto__', 'constructor', 'prototype'];
  function lineBad(message, code) { throw { code: code || 'bad_line', message: message }; }

  function lineOnly(value, keys, where) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) lineBad(where + ': expected an object');
    Object.keys(value).forEach(function (k) { if (keys.indexOf(k) === -1) lineBad(where + ': unknown field'); });
  }

  function lineTime(value, where) {
    if (!Number.isInteger(value) || value < LINE_TIME_MIN || value >= LINE_TIME_MAX) {
      lineBad(where + ': a time is a whole number of milliseconds, from the year 2000 to 2099');
    }
    return value;
  }

  var lineFormats = new Map();
  function lineFormat(zone, shape) {
    // Without a zone the format keeps the computer's zone of that moment, and a laptop may travel.
    var key = (zone || new Date().getTimezoneOffset()) + '|' + JSON.stringify(shape);
    var f = lineFormats.get(key);
    if (!f) {
      if (lineFormats.size > 60) lineFormats.clear();
      f = new Intl.DateTimeFormat('en-GB', Object.assign(zone ? { timeZone: zone } : {}, shape));
      lineFormats.set(key, f);
    }
    return f;
  }

  function lineZone(value, where) {
    var ok = typeof value === 'string' && value.length <= 64 && LINE_ZONE_RE.test(value);
    if (ok) {
      try {
        // The browser takes a name in any case, the server only as it is written in the time zone database.
        var name = lineFormat(value, { hour: '2-digit' }).resolvedOptions().timeZone;
        ok = name === value || name.toLowerCase() !== value.toLowerCase();
      } catch (_e) { ok = false; }
    }
    return ok ? value : lineBad(where + ': unknown time zone');
  }

  function lineCleanText(text) {
    return text.replace(LINE_DROP_RE, '').replace(LINE_SPACE_RE, ' ').replace(/^ | $/g, '');
  }

  function lineWidgetPiece(value, where) {
    lineOnly(value, ['widget', 'field', 'max', 'fallback'], where);
    var wid = value.widget;
    if (!Number.isSafeInteger(wid) || wid <= 0) lineBad(where + ': expected a widget message number');
    var field = value.field;
    if (typeof field !== 'string' || !LINE_FIELD_RE.test(field)) lineBad(where + ': invalid widget field path');
    var parts = field.split('.');
    if (parts.length > LINE_FIELD_DEPTH || parts.some(function (seg) { return !seg || LINE_FORBIDDEN_KEYS.indexOf(seg) !== -1; })) {
      lineBad(where + ': invalid widget field path');
    }
    var out = { widget: wid, field: field };
    if (value.max != null) {
      if (!Number.isInteger(value.max) || value.max < 1 || value.max > LINE_MAX.text) {
        lineBad(where + ': max is 1 to ' + LINE_MAX.text);
      }
      out.max = value.max;
    }
    if (value.fallback != null) {
      if (typeof value.fallback !== 'string') lineBad(where + ': fallback must be text');
      var fb = lineCleanText(value.fallback);
      if (Array.from(fb).length > LINE_MAX.text) lineBad(where + ': fallback up to ' + LINE_MAX.text + ' characters');
      if (fb && LINE_VISIBLE_RE.test(fb)) out.fallback = fb;
    }
    return out;
  }

  // A number from 0 to top, or { widget, field } to read one from another widget's public state.
  function lineNumber(value, where, top) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      lineOnly(value, ['widget', 'field'], where);
      return lineWidgetPiece(value, where);
    }
    if (typeof value !== 'number' || !(value >= 0 && value <= top)) lineBad(where + ': expected a number from 0 to ' + top + ', or a widget and field');
    return value;
  }

  function lineIsMeter(p) { return !!p && typeof p === 'object' && Object.prototype.hasOwnProperty.call(p, 'meter'); }

  function lineIsIcon(p) { return !!p && typeof p === 'object' && Object.prototype.hasOwnProperty.call(p, 'icon'); }

  function lineIconPiece(value, where) {
    lineOnly(value, ['icon'], where);
    return { icon: lineIcon(value.icon, where) };
  }

  // A small bar that shows how much is left, used or done. It says what its number means, never which colour it has: a saved
  // line outlives its widget, and a saved green would still be green with nothing left.
  function lineMeterPiece(value, where) {
    lineOnly(value, ['meter', 'of', 'kind', 'mark', 'percent'], where);
    var out = { meter: lineNumber(value.meter, where + '.meter', LINE_MAX.number) };
    if (value.of != null) {
      out.of = lineNumber(value.of, where + '.of', LINE_MAX.number);
      if (out.of === 0) lineBad(where + '.of: more than 0');
    } else if (out.meter > 1) lineBad(where + '.meter: 0 to 1, or more together with of');      // 97 for 97% would quietly show as full
    if (value.kind != null) {
      if (LINE_KINDS.indexOf(value.kind) === -1) lineBad(where + '.kind: left, used or done');
      if (value.kind !== 'done') out.kind = value.kind;
    }
    if (value.mark != null) {
      var timed = typeof value.mark === 'object' && 'from' in value.mark;
      out.mark = timed ? lineProgress(value.mark, where + '.mark') : lineNumber(value.mark, where + '.mark', 1);
    }
    if (value.percent != null) {
      if (typeof value.percent !== 'boolean') lineBad(where + '.percent: true or false');
      if (!value.percent) out.percent = false;
    }
    return out;
  }

  function lineWord(value, where) {
    if (lineIsMeter(value)) return lineMeterPiece(value, where);
    if (lineIsIcon(value)) return lineIconPiece(value, where);
    if (value && typeof value === 'object' && !Array.isArray(value)
        && (Object.prototype.hasOwnProperty.call(value, 'widget') || Object.prototype.hasOwnProperty.call(value, 'field'))) {
      return lineWidgetPiece(value, where);
    }
    lineOnly(value, LINE_WORDS.concat('zone'), where);
    var names = Object.keys(value).filter(function (k) { return k !== 'zone'; });
    if (names.length !== 1) lineBad(where + ': a time word has one of clock, day, at, in or count');
    var name = names[0], arg = value[name], out = {};
    if (name === 'clock' || name === 'day') {
      if ((name === 'clock' ? ['hm', 'hms'] : ['short', 'long']).indexOf(arg) === -1) {
        lineBad(where + ': clock is hm or hms, day is short or long');
      }
      out[name] = arg;
      if (value.zone != null) out.zone = lineZone(value.zone, where);
      return out;
    }
    if ('zone' in value) lineBad(where + ': a zone goes with clock or day');
    out[name] = lineTime(arg, where);
    return out;
  }

  function lineVisible(pieces) { return pieces.some(function (p) { return typeof p !== 'string' || LINE_VISIBLE_RE.test(p); }); }

  // A text field as a list of strings and time words, or null when nothing of it can be seen.
  function lineText(value, where) {
    if (value == null) return null;
    var raw = Array.isArray(value) ? value : [value];
    if (raw.length > LINE_MAX.pieces) lineBad(where + ': up to ' + LINE_MAX.pieces + ' pieces');
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      if (typeof raw[i] !== 'string') out.push(lineWord(raw[i], where));
      else if (out.length && typeof out[out.length - 1] === 'string') out[out.length - 1] += raw[i];
      else out.push(raw[i]);
    }
    out = out.map(function (p) { return typeof p === 'string' ? p.replace(LINE_DROP_RE, '').replace(LINE_SPACE_RE, ' ') : p; });
    var last = out.length - 1;
    if (typeof out[0] === 'string') out[0] = out[0].replace(/^ /, '');
    if (typeof out[last] === 'string') out[last] = out[last].replace(/ $/, '');
    out = out.filter(function (p) { return p !== ''; });
    var size = out.reduce(function (n, p) { return n + (typeof p === 'string' ? Array.from(p).length : 0); }, 0);
    if (size > LINE_MAX.text) lineBad(where + ': up to ' + LINE_MAX.text + ' characters');
    return lineVisible(out) ? out : null;
  }

  function lineTexts(value, where, out) {
    var seen = false, meters = 0;
    LINE_FIELDS.forEach(function (k) {
      var pieces = lineText(value[k], where + '.' + k);
      if (pieces) { out[k] = pieces; seen = true; meters += pieces.filter(lineIsMeter).length; }
    });
    if (meters > LINE_MAX.meters) lineBad(where + ': up to ' + LINE_MAX.meters + ' meters');
    return { seen: seen, meters: meters };
  }

  function lineSub(value, where) {
    lineOnly(value, LINE_FIELDS, where);
    var out = {}, res = lineTexts(value, where, out);
    if (!res.seen) lineBad(where + ': nothing to show');
    return { out: out, meters: res.meters };
  }

  function lineIcon(value, where) {
    return typeof value === 'string' && GLYPH_IDS.indexOf(value) !== -1 ? value : lineBad(where + ': unknown icon');
  }

  function lineProgress(value, where) {
    if (value && typeof value === 'object') {
      lineOnly(value, ['from', 'to'], where);
      var span = { from: lineTime(value.from, where), to: lineTime(value.to, where) };
      return span.to > span.from ? span : lineBad(where + ': progress ends after it starts');
    }
    if (typeof value !== 'number' || !(value >= 0 && value <= 1)) lineBad(where + ': progress is 0 to 1, or from and to');
    return Math.floor(value * 1000 + 0.5) / 1000;
  }

  // The short or smallest form. A missing icon means the frame's own; null means none.
  function lineSmaller(value, where, frame, allowSub) {
    lineOnly(value, (allowSub ? ['icon'].concat(LINE_FIELDS, ['sub']) : ['icon'].concat(LINE_FIELDS)), where);
    var out = {};
    if ('icon' in value) out.icon = value.icon === null ? null : lineIcon(value.icon, where);
    var icon = 'icon' in out ? out.icon : frame.icon;
    var res = lineTexts(value, where, out);
    if (allowSub && value.sub != null) {
      if (!res.seen) lineBad(where + ': nothing to show');
      var sub = lineSub(value.sub, where + '.sub');
      if (res.meters + sub.meters > LINE_MAX.meters) lineBad(where + ': up to ' + LINE_MAX.meters + ' meters');
      out.sub = sub.out;
    }
    if (!res.seen && !('progress' in frame) && !icon) lineBad(where + ': nothing to show');
    return out;
  }

  function lineFrame(value, where) {
    lineOnly(value, ['from', 'icon', 'tone'].concat(LINE_FIELDS, ['sub', 'progress', 'short', 'min']), where);
    var out = {};
    if (value.from != null) out.from = lineTime(value.from, where + '.from');
    if (value.icon != null) out.icon = lineIcon(value.icon, where);
    if (value.tone != null) {
      if (LINE_TONES.indexOf(value.tone) === -1) lineBad(where + ': unknown tone');
      if (value.tone !== 'plain') out.tone = value.tone;
    }
    var res = lineTexts(value, where, out);
    if (!res.seen) lineBad(where + ': nothing to show');
    if (value.sub != null) {
      var sub = lineSub(value.sub, where + '.sub');
      if (res.meters + sub.meters > LINE_MAX.meters) lineBad(where + ': up to ' + LINE_MAX.meters + ' meters');
      out.sub = sub.out;
    }
    if (value.progress != null) out.progress = lineProgress(value.progress, where);
    ['short', 'min'].forEach(function (k) { if (value[k] != null) out[k] = lineSmaller(value[k], where + '.' + k, out, k === 'short'); });
    return out;
  }

  function lineRow(value, where) {
    lineOnly(value, LINE_FIELDS.concat('till', 'open'), where);
    var out = {};
    if (!lineTexts(value, where, out).seen) lineBad(where + ': nothing to show');
    if (value.till != null) out.till = lineTime(value.till, where + '.till');
    if (value.open != null) {
      lineOnly(value.open, ['message', 'task'], where + '.open');
      var hasMsg = Object.prototype.hasOwnProperty.call(value.open, 'message');
      var hasTask = Object.prototype.hasOwnProperty.call(value.open, 'task');
      if (hasMsg === hasTask) lineBad(where + '.open: expected a message or task number');
      var openKey = hasMsg ? 'message' : 'task';
      if (!Number.isSafeInteger(value.open[openKey]) || value.open[openKey] <= 0) {
        lineBad(where + '.open: expected a ' + openKey + ' number');
      }
      out.open = hasMsg ? { message: value.open.message } : { task: value.open.task };
    }
    return out;
  }

  function lineDocWidgetIds(doc) {
    var ids = new Set();
    var scan = function (obj) {
      if (!obj || typeof obj !== 'object') return;
      for (var k = 0; k < LINE_FIELDS.length; k++) {
        var pieces = obj[LINE_FIELDS[k]];
        if (!Array.isArray(pieces)) continue;
        for (var i = 0; i < pieces.length; i++) {
          var p = pieces[i];
          if (p && typeof p === 'object') {
            [p, p.meter, p.of, p.mark].forEach(function (q) { if (q && Number.isSafeInteger(q.widget) && q.widget > 0) ids.add(q.widget); });
          }
        }
      }
    };
    if (doc && Array.isArray(doc.frames)) {
      doc.frames.forEach(function (f) {
        scan(f);
        if (f && f.sub) scan(f.sub);
        if (f && f.short) { scan(f.short); if (f.short.sub) scan(f.short.sub); }
        if (f && f.min) scan(f.min);
      });
    }
    if (doc && Array.isArray(doc.rows)) doc.rows.forEach(scan);
    return ids;
  }

  // The line in its one stored form (defaults left out, fixed field order). Throws { code, message }.
  function checkLine(value) {
    lineOnly(value, ['v', 'frames', 'rows', 'runway'], 'line');
    if (value.v !== 1) lineBad('line: starts with v: 1');
    var frames = value.frames, rows = value.rows, runway = value.runway, least = runway == null ? 1 : 0;     // a figure needs no words
    if (frames == null && !least) frames = [];                               // and is stored with an empty list, which boards from before can read
    if (!Array.isArray(frames) || frames.length < least || frames.length > LINE_MAX.frames) lineBad('frames: 1 to ' + LINE_MAX.frames);
    if (rows != null && (!Array.isArray(rows) || rows.length > LINE_MAX.rows)) lineBad('rows: up to ' + LINE_MAX.rows);
    var out = { v: 1, frames: Array.from(frames, function (f, i) { return lineFrame(f, 'frames[' + i + ']'); }) };
    for (var i = 1; i < out.frames.length; i++) {
      if (!(out.frames[i].from > (out.frames[i - 1].from || 0))) lineBad('frames[' + i + '].from: frames are in time order');
    }
    if (rows && rows.length) out.rows = Array.from(rows, function (r, i) { return lineRow(r, 'rows[' + i + ']'); });
    if (lineDocWidgetIds(out).size > LINE_MAX.widgets) lineBad('line: at most ' + LINE_MAX.widgets + ' distinct widgets');
    if (utf8Bytes(JSON.stringify(out)).length > LINE_MAX.bytes) lineBad('A header line holds up to 4 KB.', 'too_large');
    // A figure that moves (Tasks #514 and #517): its rules come with what moves it, so whoever brings one has loaded that.
    if (runway != null) {
      out.runway = root.LyraRunway.check(runway, 'runway', { bad: lineBad, only: lineOnly, clean: lineCleanText,
        seen: function (text) { return LINE_VISIBLE_RE.test(text); }, bytes: utf8Bytes });
    }
    return out;
  }

  // The frame that counts at this moment: the last one whose time has come. None before the first one starts.
  function lineFrameAt(doc, now) {
    var found = null;
    for (var i = 0; i < doc.frames.length; i++) if (!(doc.frames[i].from > now)) found = doc.frames[i];
    return found;
  }

  function lineTwo(n) { return n < 10 ? '0' + n : String(n); }

  // The value behind { widget, field }, or undefined when there is none to read.
  function lineWidgetValue(p, lookup) {
    var cur = typeof lookup === 'function' ? lookup(p.widget)
      : (lookup && typeof lookup === 'object' && Object.prototype.hasOwnProperty.call(lookup, p.widget) ? lookup[p.widget] : null);
    var parts = typeof p.field === 'string' ? p.field.split('.') : [];
    if (!parts.length || parts.length > LINE_FIELD_DEPTH) return undefined;
    for (var i = 0; i < parts.length; i++) {
      var seg = parts[i];
      if (!seg || LINE_FORBIDDEN_KEYS.indexOf(seg) !== -1) return undefined;
      if (!cur || typeof cur !== 'object' || Array.isArray(cur)) return undefined;
      if (!Object.prototype.hasOwnProperty.call(cur, seg)) return undefined;
      cur = cur[seg];
    }
    return cur;
  }

  function lineWidgetText(p, lookup) {
    var fb = typeof p.fallback === 'string' ? p.fallback : '', cur = lineWidgetValue(p, lookup), raw;
    if (typeof cur === 'string') raw = cur;
    else if (typeof cur === 'number' && Number.isFinite(cur)) raw = String(cur);
    else if (typeof cur === 'boolean') raw = cur ? 'true' : 'false';
    else return fb;
    var clean = lineCleanText(raw);
    if (!clean || !LINE_VISIBLE_RE.test(clean)) return fb;
    var cap = Number.isInteger(p.max) && p.max >= 1 && p.max <= LINE_MAX.text ? p.max : LINE_MAX.text;
    var chars = Array.from(clean);
    return chars.length > cap ? chars.slice(0, cap).join('') : clean;
  }

  // What a meter shows now, or null while its number is not known: how full it is, where its mark stands (null for none) and
  // its colour. The colours are those of the quota bars on the Agents page (remClass in board.js): red under 10% left, amber
  // more than 5 points behind the mark or, without a mark, under 30%, else green. Progress ('done') has no alarm.
  function lineMeter(p, now, lookup) {
    var num = function (v) {
      var n = v && typeof v === 'object' ? lineWidgetValue(v, lookup) : v;
      return typeof n === 'number' && Number.isFinite(n) ? n : null;
    };
    var kind = p.kind || 'done', value = num(p.meter), whole = p.of == null ? 1 : num(p.of), mark = null;
    if (value === null || !(whole > 0)) return null;
    var part = Math.min(1, Math.max(0, value / whole));
    if (p.mark && p.mark.from) {
      mark = (now - p.mark.from) / (p.mark.to - p.mark.from);
      if (kind === 'left') mark = 1 - mark;
    } else if (p.mark != null) mark = num(p.mark);
    if (mark !== null && !(mark >= 0 && mark <= 1)) mark = null;                 // the cycle is over, or this is not a share
    var points = function (share) { return Math.round(1e8 * (kind === 'used' ? 1 - share : share)) / 1e6; };    // 0.28 is 28, not 28.000000000000004
    var left = points(part), pace = mark === null ? null : points(mark);
    return { part: part, mark: mark, pct: Math.round(100 * part), kind: kind,
      tone: kind === 'done' ? 'accent' : left < 10 ? 'bad' : left < (pace === null ? 30 : pace - 5) ? 'warn' : 'ok' };
  }

  function lineMeterSay(p, now, calm, lookup) {
    var v = lineMeter(p, now, lookup);
    if (!v) return calm ? 'not known' : '\u2013';
    if (!calm) return v.pct + '%';
    return v.pct + '% ' + v.kind + (v.mark === null || v.kind === 'done' ? ''
      : ', ' + Math.round(100 * (v.kind === 'left' ? v.mark : 1 - v.mark)) + '% of the time to go');
  }

  // One piece of text at this moment. calm leaves the seconds out: that is what a screen reader hears.
  function linePiece(p, now, calm, lookup) {
    if (typeof p === 'string') return p;
    if (p.widget) return lineWidgetText(p, lookup);
    if (lineIsMeter(p)) return lineMeterSay(p, now, calm, lookup);
    if (lineIsIcon(p)) return '';
    if (p.clock) {
      return lineFormat(p.zone, Object.assign({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' },
        p.clock === 'hms' && !calm ? { second: '2-digit' } : {})).format(now);
    }
    if (p.day) {
      return lineFormat(p.zone, p.day === 'long' ? { weekday: 'long', day: 'numeric', month: 'long' }
        : { weekday: 'short', day: 'numeric', month: 'short' }).format(now).replace(',', '');
    }
    if (p.at) {
      var midnight = function (t) { return new Date(t).setHours(0, 0, 0, 0); };
      var days = Math.round((midnight(p.at) - midnight(now)) / 864e5);
      var hm = lineFormat('', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(p.at);
      if (days === 0) return hm;
      if (days > 0 && days < 7) return lineFormat('', { weekday: 'short' }).format(p.at) + ' ' + hm;
      return lineFormat('', { day: 'numeric', month: 'short' }).format(p.at);
    }
    if (p.count && !calm) {
      var s = Math.abs(Math.round(p.count / 1000) - Math.floor(now / 1000)), h = Math.floor(s / 3600);
      return (h ? h + ':' + lineTwo(Math.floor(s / 60) % 60) : Math.floor(s / 60)) + ':' + lineTwo(s % 60);
    }
    var m = Math.floor((p.in || p.count) / 6e4) - Math.floor(now / 6e4), a = Math.abs(m);
    if (!a) return 'now';
    var say = a < 120 ? a + ' min' : a < 2880 ? Math.floor(a / 60) + ' h' : Math.floor(a / 1440) + ' days';
    return m > 0 ? 'in ' + say : say + ' ago';
  }

  function lineHasMeter(pieces) { return !!pieces && pieces.some(lineIsMeter); }

  function lineHasIcon(pieces) { return !!pieces && pieces.some(lineIsIcon); }

  function lineSay(pieces, now, calm, lookup) {
    var say = (pieces || []).map(function (p) {
      var words = linePiece(p, now, calm, lookup);
      return lineIsMeter(p) ? ' ' + words + (calm ? ', ' : ' ') : words;
    }).join('');
    return lineHasMeter(pieces) || lineHasIcon(pieces) ? say.replace(/ +/g, ' ').replace(/^ |[ ,]+$/g, '') : say;
  }

  // A field without its meters, or undefined when nothing of it can be seen.
  function lineWords(pieces) {
    var rest = (pieces || []).map(function (p) { return lineIsMeter(p) ? ' ' : p; });
    return lineVisible(rest) ? rest : undefined;
  }

  // What a frame shows in full, short and smallest form. Without a short form of its own the main words and the meter stay;
  // two meters also keep the words before them, or nobody could tell them apart, and give up their numbers instead. In the
  // smallest form a meter is a thin line under the icon or the main words: it takes no room, so it never pushes them out.
  // A stacked frame (with sub) keeps its compact sub row in full and short, and collapses to single-line in min.
  function lineForms(frame) {
    var form = function (g) {
      var out = { icon: 'icon' in g ? g.icon : frame.icon || null, lead: g.lead, text: g.text, end: g.end };
      if (g.sub) out.sub = g.sub;
      return out;
    };
    var metersIn = function (g) {
      return LINE_FIELDS.reduce(function (all, k) { return all.concat((g && g[k] || []).filter(lineIsMeter)); }, []);
    };
    var metersOf = function (g) { return metersIn(g).concat(g && g.sub ? metersIn(g.sub) : []); };
    var shrinkRow = function (row, pair, dropOthers) {
      var out = {}, main = ['text', 'lead', 'end'].find(function (k) { return lineWords(row[k]); });
      LINE_FIELDS.forEach(function (k) {
        var kept = (row[k] || []).filter(function (p, i, all) {
          return !dropOthers || k === main || lineIsMeter(p) || (pair && lineIsMeter(all[i + 1]));
        });
        if (pair) kept = kept.map(function (p) { return lineIsMeter(p) ? Object.assign({}, p, { percent: false }) : p; });
        if (kept.length) out[dropOthers && k === main && !row.text ? 'text' : k] = kept;
      });
      return out;
    };
    var ring = 'progress' in frame, pair = metersOf(frame).length > 1;
    var brief = shrinkRow(frame, pair, true);
    if (frame.sub) brief.sub = shrinkRow(frame.sub, pair, false);
    var short = form(frame.short || brief), least = frame.min ? form(frame.min) : short, under = metersOf(least);
    var main = ['text', 'lead', 'end'].find(function (k) { return lineWords(frame[k]); });
    var thin = frame.min ? least
      : frame.icon || ring ? form({})
      : frame.short ? { icon: short.icon, lead: short.lead, text: short.text, end: short.end }
      : form({ text: frame[main] });
    if (under.length) {
      thin = { icon: thin.icon, lead: lineWords(thin.lead), text: lineWords(thin.text), end: lineWords(thin.end), under: under };
      if (!ring && !thin.icon && !thin.lead && !thin.text && !thin.end) {
        thin = least.sub ? { icon: least.icon, lead: least.lead, text: least.text, end: least.end } : least;
      }
    }
    return [form(frame), short, thin];
  }

  var CALENDAR_WEEKDAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
  function calendarDate(now) {
    var d = new Date(now), y = d.getFullYear(), m = d.getMonth(), day = d.getDate();
    return {
      key: y + '-' + (m + 1) + '-' + day,
      weekday: CALENDAR_WEEKDAYS[d.getDay()],
      day: String(day),
      midnight: new Date(y, m, day + 1).getTime(),  // a local day need not last 24 hours
    };
  }

  function create(host) {
    var doc = host.document || root.document;
    var rev = -1;
    var layout = null;          // { rev, order, folders, items }
    var customIcons = null;     // Array of custom icon views once fetched
    var iconsRev = -1;
    var iconLimits = Object.assign({}, DEFAULT_ICON_LIMITS);
    var iconsInflight = null;
    var iconsFetchSeq = 0;
    var iconsAppliedSeq = 0;
    var activePickerHooks = null;
    var runtimes = new Map();   // runtime key ('local:<mid>' | 'org:<orgId>:<mid>') -> runtimeSnapshot
    var remoteUnavailable = new Map(); // '<orgId>:<remoteMid>' -> { reason, message, orgId }
    var activeRemoteLaunch = null;     // { seq, gen, sessGen, remoteItemId, orgId, convId, mid, mode, reconnecting, wasReconnect, cancelled }
    var remoteLaunchSeq = 0;
    var orgConnectSpin = new Map();    // orgId -> { spinning: boolean, timer: number }
    var modalScrimEl = null;
    var modalInertSaved = [];
    var modalFocusBound = false;
    var fedMod = null;
    var fedBootRequested = false;
    var fetchSeq = 0;
    var appliedSeq = 0;
    var inflight = null;
    var refetchQueued = false;
    var barEl = null;
    var liveEl = null;
    var scrimEl = null;
    var dropLineEl = null;
    var ro = null, rowMo = null, rowRaf = 0;
    var shownPlan = '';                  // the arrangement the bar was last drawn with
    var unread99 = { size: '', px: 0 };  // the width of a two-digit unread badge at this font size
    var attachedWidgets = null;
    var unsubRuntimes = null;
    var arranging = false;
    var kbGrab = null;          // { kind, id, folderId, targetIdx }
    var liveHold = 0;           // Task #440: a live drag, or its drop waiting on the server, keeps the DOM still
    var liveRenderWanted = false;
    var rovingKey = null;
    var popStack = [];          // [{ kind, el, anchor, returnFocus, data }]
    var popKeyBound = false;
    var activeDrag = null;
    var activeHold = null;
    var clickSuppress = null;
    var activeFlip = null;
    var resizeRaf = 0;
    var lastPhone = isPhone();
    var lastCompact = isCompactAtrium();
    var hoveredTileEl = null;

    function curRole() {
      var fn = typeof host.role === 'function' ? host.role : host.viewerRole;
      var r = typeof fn === 'function' ? (fn() || 'owner') : 'owner';
      return r === 'admin' ? 'owner' : r;
    }
    function curViewerId() { var v = typeof host.viewer === 'function' ? host.viewer() : null; return v && v.id != null ? v.id : null; }
    function isPhone() { return typeof host.isPhone === 'function' ? !!host.isPhone() : (root.innerWidth || 1280) < 960; }
    function isCompactAtrium() { return isCompactAtriumWidth(root.innerWidth || 1280); }
    function curGen() {
      var fn = typeof host.gen === 'function' ? host.gen : host.sess;
      return typeof fn === 'function' ? fn() : 0;
    }
    function curSessionGen() {
      var fn = typeof host.sess === 'function' ? host.sess : host.sessionGen;
      return typeof fn === 'function' ? fn() : 0;
    }
    function curScale() {
      var fn = typeof host.vp === 'function' ? host.vp : host.viewportState;
      var st = typeof fn === 'function' ? fn() : null;
      return st && st.scale > 0.05 ? st.scale : 1;
    }
    function stageHost() {
      return (typeof host.stageRoot === 'function' && host.stageRoot()) || doc.getElementById('main') || doc.body;
    }
    function notifyLive(msg) {
      if (!liveEl) return;
      liveEl.textContent = '';
      if (msg) liveEl.textContent = String(msg);
    }

    function isOwnerRole() { return curRole() === 'owner'; }
    function remoteItemsList() {
      if (!layout || !isOwnerRole() || !Array.isArray(layout.remote_items)) return [];
      return layout.remote_items;
    }
    function remoteItemById(id) {
      var list = remoteItemsList();
      var num = Number(id);
      for (var i = 0; i < list.length; i++) if (list[i].id === num) return list[i];
      return null;
    }
    function remoteItemByRef(orgId, _convId, mid) {
      if (!isOwnerRole()) return null;
      var list = remoteItemsList();
      var oid = Number(orgId);
      var rmid = Number(mid);
      for (var i = 0; i < list.length; i++) {
        if (Number(list[i].saved_guest_org_id) === oid && Number(list[i].remote_message_id) === rmid) return list[i];
      }
      return null;
    }
    function itemByKindAndId(kind, id) {
      if (kind === 'native') {
        var cal = calendarSetting();
        return cal && cal.pinned && id === cal.id
          ? { kind: 'native', id: cal.id, label: 'Calendar', folder_id: cal.folder_id }
          : null;
      }
      return kind === 'remote_item' ? remoteItemById(id) : itemById(id);
    }
    function itemByEntryRef(ref) {
      if (ref && typeof ref === 'object') return itemByKindAndId(ref.kind, ref.id);
      return itemById(ref);
    }
    function folderEntriesOf(folder) {
      if (!folder) return [];
      if (isOwnerRole() && Array.isArray(folder.entries)) return folder.entries.slice();
      var ids = folder.item_ids || [];
      var out = [];
      for (var i = 0; i < ids.length; i++) out.push({ kind: 'item', id: ids[i] });
      return out;
    }
    function folderHasEntry(folder, kind, id) {
      var entries = folderEntriesOf(folder);
      for (var i = 0; i < entries.length; i++) {
        if (entries[i].kind === kind && entries[i].id === id) return true;
      }
      return false;
    }
    function allEditableItemsForPeers() {
      var list = (layout && Array.isArray(layout.items)) ? layout.items.slice() : [];
      if (isOwnerRole()) list = list.concat(remoteItemsList());
      return list;
    }
    function itemById(id) {
      if (!layout) return null;
      for (var i = 0; i < layout.items.length; i++) if (layout.items[i].id === id) return layout.items[i];
      return null;
    }
    function itemByMid(mid) {
      if (!layout) return null;
      var num = Number(mid);
      for (var i = 0; i < layout.items.length; i++) {
        if (!layout.items[i].hidden && Number(layout.items[i].widget_message_id) === num) return layout.items[i];
      }
      return null;
    }
    function itemKey(item) {
      if (!item) return null;
      if (isRemoteItemObj(item)) {
        if (item.saved_guest_org_id == null || item.remote_message_id == null) return null;
        return 'org:' + Number(item.saved_guest_org_id) + ':' + Number(item.remote_message_id);
      }
      if (item.hidden || item.widget_message_id == null) return null;
      return 'local:' + Number(item.widget_message_id);
    }
    function iconFor(arg) {
      if (!layout || arg == null) return null;
      var want = null;
      if (typeof arg === 'string') {
        if (arg.startsWith('local:') || arg.startsWith('org:')) want = arg;
        else if (/^\d+$/.test(arg)) want = 'local:' + Number(arg);
      } else if (typeof arg === 'number' && Number.isFinite(arg)) {
        want = 'local:' + Number(arg);
      } else if (typeof arg === 'object') {
        if (arg.orgId != null && arg.mid != null) want = 'org:' + Number(arg.orgId) + ':' + Number(arg.mid);
        else if (arg.mid != null) want = 'local:' + Number(arg.mid);
      }
      if (!want) return null;
      var matched = null;
      if (want.startsWith('org:')) {
        var rlist = remoteItemsList();
        for (var ri = 0; ri < rlist.length; ri++) {
          if (itemKey(rlist[ri]) === want) { matched = rlist[ri]; break; }
        }
      } else {
        var list = Array.isArray(layout.items) ? layout.items : [];
        for (var i = 0; i < list.length; i++) {
          if (itemKey(list[i]) === want) { matched = list[i]; break; }
        }
      }
      if (!matched) return null;
      var parsed = itemIcon(matched);
      return Object.assign({ icon_ref: matched.icon_ref || null, icon_fit: parsed.fit || matched.icon_fit || null }, parsed);
    }
    function emitLayout() {
      if (!root || typeof root.dispatchEvent !== 'function') return;
      try {
        if (typeof root.CustomEvent === 'function') root.dispatchEvent(new root.CustomEvent('lyra:atrium-layout', { detail: { rev: rev } }));
        else if (typeof root.Event === 'function') root.dispatchEvent(new root.Event('lyra:atrium-layout'));
      } catch (_e) { /* ignored */ }
    }
    function folderById(id) {
      if (!layout) return null;
      for (var i = 0; i < layout.folders.length; i++) if (layout.folders[i].id === id) return layout.folders[i];
      return null;
    }
    function isPinned(arg) {
      if (arg && typeof arg === 'object') return !!remoteItemByRef(arg.orgId, arg.convId, arg.mid);
      if (typeof arg === 'string' && arg.startsWith('org:')) {
        var parts = arg.split(':');
        return !!remoteItemByRef(parts[1], null, parts[2]);
      }
      if (typeof arg === 'string' && arg.startsWith('local:')) {
        return !!itemByMid(arg.slice(6));
      }
      return !!itemByMid(arg);
    }
    function itemLabel(item) {
      if (!item) return 'Restricted widget';
      if (isRemoteItemObj(item)) {
        return item.label || item.effective_label || item.cached_title || ('Widget #' + item.remote_message_id);
      }
      if (item.hidden) return 'Restricted widget';
      return item.label || item.effective_label || (item.widget && (item.widget.display_name || item.widget.custom_name || item.widget.title)) || ('Widget #' + item.widget_message_id);
    }
    function remoteOrgDisplayName(item) {
      if (!item) return 'Joined org';
      var fed = fedMod;
      var st = (fed && typeof fed.getOrgState === 'function') ? fed.getOrgState(item.saved_guest_org_id) : null;
      return (st && st.memoName) || item.org_name || ('Org #' + item.saved_guest_org_id);
    }
    function hasAnyRemoteRuntime() {
      var found = false;
      runtimes.forEach(function (rt) { if (rt && rt.remote) found = true; });
      return found;
    }
    function clearOrgConnectSpin(orgId) {
      var oid = Number(orgId);
      var entry = orgConnectSpin.get(oid);
      if (!entry) return;
      if (entry.timer) { root.clearTimeout(entry.timer); entry.timer = 0; }
      orgConnectSpin.delete(oid);
    }
    function isOrgActivelyConnecting(orgId) {
      var oid = Number(orgId);
      if (activeRemoteLaunch && activeRemoteLaunch.reconnecting && !activeRemoteLaunch.cancelled && activeRemoteLaunch.orgId === oid) {
        return true;
      }
      var fed = fedMod;
      var st = (fed && typeof fed.getOrgState === 'function') ? fed.getOrgState(oid) : null;
      return !!(st && st.ready && st.status === 'connecting');
    }
    function pruneOrgConnectSpin() {
      Array.from(orgConnectSpin.keys()).forEach(function (oid) {
        if (!isOrgActivelyConnecting(oid)) clearOrgConnectSpin(oid);
      });
    }
    function ensureOrgConnectSpin(orgId) {
      var oid = Number(orgId);
      var existing = orgConnectSpin.get(oid);
      if (existing) return !!existing.spinning;
      var entry = { spinning: false, timer: 0 };
      entry.timer = root.setTimeout(function () {
        entry.timer = 0;
        if (orgConnectSpin.get(oid) === entry && isOrgActivelyConnecting(oid)) {
          entry.spinning = true;
          render();
        } else {
          clearOrgConnectSpin(oid);
        }
      }, REMOTE_SPINNER_DELAY_MS);
      orgConnectSpin.set(oid, entry);
      return false;
    }
    function isRemoteLaunchValid(tok) {
      if (!tok || activeRemoteLaunch !== tok || tok.cancelled || !isOwnerRole()) return false;
      if (tok.gen !== curGen() || tok.sessGen !== curSessionGen()) return false;
      var live = remoteItemById(tok.remoteItemId);
      return !!live && Number(live.saved_guest_org_id) === tok.orgId
        && Number(live.remote_conv_id) === tok.convId && Number(live.remote_message_id) === tok.mid;
    }
    function remoteVisualState(item) {
      var orgId = Number(item.saved_guest_org_id);
      var orgName = remoteOrgDisplayName(item);
      if (isOrgActivelyConnecting(orgId)) {
        return { state: 'reconnecting', spinning: ensureOrgConnectSpin(orgId), dimmed: true, busy: true, orgName: orgName, label: 'Reconnecting' };
      }
      var fed = fedMod;
      var st = (fed && typeof fed.getOrgState === 'function') ? fed.getOrgState(orgId) : null;
      var uKey = String(orgId) + ':' + String(item.remote_message_id);
      var unavail = remoteUnavailable.get(uKey) || null;
      if (st && st.status === 'signed_in') {
        if (st.widgetSupported === false) {
          return { state: 'unavailable', spinning: false, dimmed: true, busy: false, orgName: orgName, label: 'Widget unavailable' };
        }
        if (unavail) {
          return { state: 'unavailable', spinning: false, dimmed: true, busy: false, orgName: orgName, label: unavail.reason === 'ended' ? 'Ended' : 'Widget unavailable' };
        }
        return { state: 'connected', spinning: false, dimmed: false, busy: false, orgName: orgName, label: 'Connected' };
      }
      return { state: 'disconnected', spinning: false, dimmed: true, busy: false, orgName: orgName, label: 'Disconnected' };
    }
    function customIconBySha(sha) {
      if (!customIcons || !sha) return null;
      for (var i = 0; i < customIcons.length; i++) {
        if (customIcons[i] && customIcons[i].sha256 === sha) return customIcons[i];
      }
      return null;
    }
    function itemIcon(item) {
      if (item && item.kind === 'native') return { kind: 'native', id: item.id };
      if (!item) return { kind: 'glyph', glyph: 'spark', tone: FALLBACK_TONE, ref: 'glyph:spark:graphite' };
      var isRem = isRemoteItemObj(item);
      var seed = isRem ? remoteAutoIconSeed(item.saved_guest_org_id, item.remote_message_id) : (item.widget_message_id || item.id);
      var title = isRem ? (item.cached_title || item.effective_label || '') : (item.hidden ? '' : (item.widget && item.widget.title) || item.effective_label || '');
      var fit = item.icon_fit || null;
      if (!fit && typeof item.icon_ref === 'string') {
        var sm = SHA256_REF_RE.exec(item.icon_ref);
        var cached = sm ? customIconBySha(sm[1]) : null;
        if (cached) fit = cached.fit;
      }
      return parseIconRef(item.icon_ref, seed, title, fit);
    }
    function resolveUploadMime(file) {
      if (!file) return '';
      var t = String(file.type || '').split(';')[0].trim().toLowerCase();
      if (t && ICON_UPLOAD_MIMES[t]) return t;
      if (t) return '';
      var name = String(file.name || '').toLowerCase();
      var dot = name.lastIndexOf('.');
      if (dot === -1) return '';
      return ICON_EXT_MIMES[name.slice(dot + 1)] || '';
    }
    function formatMb(bytes) {
      var n = Number(bytes) || DEFAULT_ICON_LIMITS.max_upload_bytes;
      return Math.max(1, Math.round(n / (1024 * 1024))) + ' MB';
    }
    function formatIconUploadError(err) {
      var code = errCode(err);
      var status = err && err.status;
      if (status === 413 || code === 'icon_too_large') {
        return 'That image is too large. Use PNG, JPEG or WebP up to ' + formatMb(iconLimits.max_upload_bytes) + '.';
      }
      if (status === 415 || code === 'unsupported_media_type') {
        return 'Use a PNG, JPEG or WebP image.';
      }
      if (code === 'icon_animated') return "Animated images aren't supported.";
      if (code === 'icon_dimensions') return errMessage(err, 'Use an image between 32 \u00d7 32 px and 4096 \u00d7 4096 px.');
      if (code === 'icon_too_complex') return 'That image is too detailed. Try a simpler one.';
      if (status === 409 || code === 'icon_library_full') return errMessage(err, 'The icon library is full. Delete an icon first.');
      if (status === 429 || code === 'rate_limited') {
        var wait = Number((err && err.data && err.data.retry_after) || 60);
        var mins = Math.max(1, Math.ceil(wait / 60));
        return 'Too many uploads. Try again in ' + mins + ' min.';
      }
      if (status === 503 || code === 'image_processing_unavailable') {
        return 'Icon uploads are unavailable on this server.';
      }
      return errMessage(err, 'Could not upload that icon.');
    }
    function rtStateOf(idOrKey) {
      var rk = normalizeRtKey(idOrKey);
      var rt = rk ? runtimes.get(rk) : null;
      if (!rt) return null;
      if (rt.audioPlaying) return 'playing';
      if (rt.minimized) return 'minimized';
      if (rt.visible || rt.staged) return 'visible';
      return null;
    }
    function rtNeedsYou(idOrKey) {
      var rk = normalizeRtKey(idOrKey);
      var rt = rk ? runtimes.get(rk) : null;
      return !!(rt && rt.needsYou);
    }
    function folderActivity(folder) {
      var entries = folderEntriesOf(folder);
      var best = null;
      var rank = { visible: 1, minimized: 2, playing: 3 };
      for (var i = 0; i < entries.length; i++) {
        var it = itemByEntryRef(entries[i]);
        if (!it || it.hidden) continue;
        var st = rtStateOf(runtimeKeyOfItem(it));
        if (st && (!best || rank[st] > rank[best])) best = st;
      }
      return best;
    }
    function folderNeedsYou(folder) {
      var entries = folderEntriesOf(folder);
      for (var i = 0; i < entries.length; i++) {
        var it = itemByEntryRef(entries[i]);
        if (!it || it.hidden || (!isRemoteItemObj(it) && it.widget && it.widget.ended)) continue;
        if (rtNeedsYou(runtimeKeyOfItem(it))) return true;
      }
      return false;
    }
    function folderHasLockedChild(folder) {
      var entries = folderEntriesOf(folder);
      for (var i = 0; i < entries.length; i++) {
        var it = itemByEntryRef(entries[i]);
        if (it && it.locked) return true;
      }
      return false;
    }
    function calendarSetting() {
      return isOwnerRole() && layout && (layout.native_items || []).find(function (item) {
        return item.kind === 'native' && item.id === 'calendar';
      });
    }

    // One clock for the native faces, independent of the event feed and widget glyphs.
    var dateTimer = 0, dateKey = '', nextMidnight = 0;
    function stopCalendarDate() {
      if (dateTimer) root.clearTimeout(dateTimer);
      dateTimer = 0;
    }

    function refreshCalendarDate() {
      var pref = calendarSetting();
      if (doc.hidden || !pref || !(pref.pinned || pref.header)) {
        stopCalendarDate();
        return;
      }
      var now = Date.now(), date = calendarDate(now);
      if (date.key !== dateKey) {
        dateKey = date.key;
        doc.querySelectorAll('.atrium-calendar-date').forEach(function (tile) {
          lineWrite(tile.querySelector('.atrium-calendar-weekday'), date.weekday);
          lineWrite(tile.querySelector('.atrium-calendar-day'), date.day);
        });
        doc.querySelectorAll('.atrium-calendar-mini, .atrium-calendar-preview').forEach(function (mini) {
          mini.setAttribute('data-day', date.day);
        });
      }
      // A time zone change can move midnight even when the date stays the same.
      if (dateTimer && date.midnight === nextMidnight) return;
      stopCalendarDate();
      nextMidnight = date.midnight;
      dateTimer = root.setTimeout(function syncCalendarDate() {
        dateTimer = 0;
        refreshCalendarDate();
      }, nextMidnight - now);
    }

    function buildNativeTile(entry, size) {
      if (entry.id !== 'calendar') return buildAppTile(itemIcon(entry.item), size);
      var date = calendarDate(Date.now());
      return makeNode(doc, 'span', {
        class: 'atrium-tile atrium-calendar-date' + (size === 54 ? ' is-lg' : ''), 'aria-hidden': 'true',
      }, [
        makeNode(doc, 'span', { class: 'atrium-calendar-weekday', text: date.weekday }),
        makeNode(doc, 'span', { class: 'atrium-calendar-day', text: date.day }),
      ]);
    }

    function visibleCuratedEntries() {
      if (!layout) return [];
      var out = [];
      var calendar = itemByKindAndId('native', 'calendar');
      var placed = false;
      for (var i = 0; i < layout.order.length; i++) {
        var ref = layout.order[i];
        if (ref.kind === 'folder') {
          var f = folderById(ref.id);
          if (f && f.item_count > 0) out.push({ kind: 'folder', id: f.id, folder: f });
        } else {
          var it = itemByEntryRef(ref);
          if (it) out.push({ kind: ref.kind, id: it.id, item: it });
          if (ref.kind === 'native' && it) placed = true;
        }
      }
      // A cached layout from before native ordering may only have the preference.
      if (calendar && !placed && !layout.folders.some(function (f) { return folderHasEntry(f, 'native', calendar.id); })) {
        out.push({ kind: 'native', id: calendar.id, item: calendar });
      }
      return out;
    }
    function visibleRootIndexOfFolder(folderId) {
      var list = visibleCuratedEntries();
      for (var i = 0; i < list.length; i++) {
        if (list[i].kind === 'folder' && list[i].id === folderId) return i;
      }
      return -1;
    }
    function emptyFoldersList() {
      if (!layout) return [];
      return layout.folders.filter(function (f) { return !f.item_count; });
    }
    function tempRuntimeEntries() {
      var list = [];
      runtimes.forEach(function (rt) {
        if (rt.remote) {
          if (!isOwnerRole()) return;
          var ost = (fedMod && typeof fedMod.getOrgState === 'function') ? fedMod.getOrgState(rt.orgId) : null;
          if (ost && ost.ready && ost.exists === false) return;
          if (!isPinned({ orgId: rt.orgId, convId: rt.convId, mid: rt.mid })) list.push(rt);
          return;
        }
        if (!isPinned(rt.mid)) list.push(rt);
      });
      // Most recently minimized/focused first: far left in the bar, and the one kept when space is short.
      list.sort(function (a, b) {
        if (!!a.minimized !== !!b.minimized) return a.minimized ? -1 : 1;
        return (b.lastFocusedAt || 0) - (a.lastFocusedAt || 0);
      });
      return list.map(function (rt) { return { kind: 'temp', id: rt.key || ('local:' + rt.mid), rt: rt }; });
    }

    function attachWidgets(w) {
      if (!w || w === attachedWidgets) return;
      if (unsubRuntimes) { try { unsubRuntimes(); } catch (_e) { /* ignored */ } unsubRuntimes = null; }
      attachedWidgets = w;
      if (typeof w.subscribeRuntimes === 'function') unsubRuntimes = w.subscribeRuntimes(onRuntimes);
      if (typeof w.setLauncherHooks === 'function') {
        w.setLauncherHooks({
          focusItem: focusItemControl,
          focusOverflow: focusOverflowControl,
          onMinimize: handleMinimizeAnim,
          onRestore: handleRestoreAnim,
        });
      }
    }

    function ensureWidgetsReady() {
      var w = typeof host.getWidgets === 'function' ? host.getWidgets() : null;
      if (w) { attachWidgets(w); return Promise.resolve(w); }
      if (typeof host.ensureWidgets !== 'function') return Promise.resolve(null);
      return host.ensureWidgets().then(function (loaded) {
        if (loaded) attachWidgets(loaded);
        return loaded;
      });
    }

    // Task #447: pointing at an app, a folder or More usually comes before opening one, so fetch the widget code and the
    // empty shell then. Only versioned files, once: nothing about any widget is asked for, and never in data saver mode.
    var warmed = false;
    function warmWidgets() {
      if (warmed) return;
      warmed = true;
      var lazy = root.LyraLazy;
      if (lazy && typeof lazy.isSaveData === 'function' && lazy.isSaveData()) return;
      ensureWidgetsReady().then(function (w) {
        if (w && typeof w.warmShell === 'function') w.warmShell();
      }).catch(function () { warmed = false; });
    }
    function bindWarm(btn) {
      btn.addEventListener('pointerenter', warmWidgets);
      btn.addEventListener('focusin', warmWidgets);
    }

    function ensureFederationReady() {
      if (fedMod) return Promise.resolve(fedMod);
      if (typeof host.ensureFederation !== 'function') return Promise.resolve(null);
      return host.ensureFederation().then(function (mod) {
        if (mod) fedMod = mod;
        return fedMod || null;
      }).catch(function () { return null; });
    }

    function getDotClass(state) {
      if (!state) return null;
      return 'atrium-dot is-' + state;
    }

    function makeCustomTileArt(iconInfo, size, mini) {
      var art = makeNode(doc, 'span', { class: 'atrium-art is-loading', 'aria-hidden': 'true' });
      var img = makeNode(doc, 'img', {
        class: mini ? 'atrium-mini-img' : 'atrium-custom-img',
        alt: '',
        decoding: 'async',
        draggable: 'false',
      });
      img.addEventListener('load', function () {
        art.classList.remove('is-loading');
      });
      img.addEventListener('error', function () {
        var hostTile = art.parentNode;
        var fb = iconInfo.fallback || resolveAutoIcon(0, '');
        if (!hostTile) return;
        hostTile.classList.remove('is-custom');
        hostTile.removeAttribute('data-fit');
        hostTile.setAttribute('data-tone', fb.tone);
        if (mini) {
          if (size >= 40) art.replaceWith(makeSvg(doc, fb.glyph, 12, 2.4, 'atrium-glyph'));
          else art.remove();
        } else {
          var lg = size >= 40;
          if (hostTile.classList.contains('is-remote')) {
            art.replaceWith(makeNode(doc, 'span', {
              class: 'atrium-art is-enamel',
              'data-tone': fb.tone,
              'aria-hidden': 'true',
            }, [makeSvg(doc, fb.glyph, lg ? 31 : 20, lg ? 2.1 : 2.2, 'atrium-glyph')]));
          } else {
            art.replaceWith(makeSvg(doc, fb.glyph, lg ? 31 : 20, lg ? 2.1 : 2.2, 'atrium-glyph'));
          }
        }
      }, { once: true });
      img.setAttribute('src', iconInfo.url);
      if (img.complete && img.naturalWidth > 0) art.classList.remove('is-loading');
      art.appendChild(img);
      return art;
    }

    function buildAppTile(iconInfo, size, opts) {
      var o = opts || {};
      var lg = size >= 40;
      var isCustom = iconInfo && iconInfo.kind === 'custom' && typeof iconInfo.url === 'string';
      var isRem = !!o.remote;
      var cls = 'atrium-tile' + (lg ? ' is-lg' : '') + (isCustom ? ' is-custom' : '')
        + (isRem ? ' is-remote' : '') + (isRem && o.orgDimmed ? ' is-dimmed' : '') + (o.ended ? ' is-ended' : '');
      var attrs = { class: cls };
      var kids;
      if (isCustom) {
        attrs['data-fit'] = iconInfo.fit === 'contain' ? 'contain' : 'cover';
        kids = [makeCustomTileArt(iconInfo, size, false)];
      } else if (isRem) {
        attrs['data-tone'] = iconInfo.tone;
        kids = [makeNode(doc, 'span', {
          class: 'atrium-art is-enamel',
          'data-tone': iconInfo.tone,
          'aria-hidden': 'true',
        }, [makeSvg(doc, iconInfo.glyph, lg ? 31 : 20, lg ? 2.1 : 2.2, 'atrium-glyph')])];
      } else {
        attrs['data-tone'] = iconInfo.tone;
        kids = [makeSvg(doc, iconInfo.glyph, lg ? 31 : 20, lg ? 2.1 : 2.2, 'atrium-glyph')];
      }
      if (o.needs && !o.ended) {
        kids.push(makeNode(doc, 'span', {
          class: 'atrium-needs-pip',
          'aria-hidden': 'true',
        }));
      }
      if (o.guest) {
        kids.push(makeNode(doc, 'span', {
          class: 'atrium-guest-pip',
          text: lg ? 'Guest' : 'G',
          'aria-hidden': 'true',
        }));
      }
      if (o.ended) {
        kids.push(makeNode(doc, 'span', {
          class: 'atrium-ended-pip' + (o.guest ? ' is-top' : ''),
          text: lg ? 'Ended' : '!',
          'aria-hidden': 'true',
        }));
      }
      if (isRem) {
        var oState = o.orgState || 'disconnected';
        var pipSize = lg ? 10 : 7;
        var pipGlyph = o.orgSpinning
          ? makeSpinnerRingSvg(doc, pipSize)
          : (oState === 'connected' ? makeChainSvg(doc, pipSize) : makeBrokenChainSvg(doc, pipSize));
        kids.push(makeNode(doc, 'span', {
          class: 'atrium-org-pip is-' + oState + (o.orgSpinning ? ' is-spinning' : ''),
          'data-org-state': oState,
          'aria-hidden': 'true',
        }, [pipGlyph]));
      }
      return makeNode(doc, 'span', attrs, kids);
    }

    function buildMiniCell(ic, size, dimmed) {
      var lg = size >= 40;
      if (ic && ic.kind === 'native' && ic.id === 'calendar') {
        return makeNode(doc, 'span', {
          class: 'atrium-mini atrium-calendar-preview', 'aria-hidden': 'true', 'data-day': calendarDate(Date.now()).day,
        });
      }
      if (ic && ic.kind === 'custom' && typeof ic.url === 'string') {
        return makeNode(doc, 'span', {
          class: 'atrium-mini is-custom' + (dimmed ? ' is-dimmed' : ''),
          'data-fit': ic.fit === 'contain' ? 'contain' : 'cover',
          'aria-hidden': 'true',
        }, [makeCustomTileArt(ic, size, true)]);
      }
      return makeNode(doc, 'span', {
        class: 'atrium-mini' + (dimmed ? ' is-dimmed' : ''),
        'data-tone': ic.tone,
        'aria-hidden': 'true',
      }, lg ? [makeSvg(doc, ic.glyph, 12, 2.4, 'atrium-glyph')] : null);
    }

    function buildFolderTile(folder, size, opts) {
      var o = opts || {};
      var lg = size >= 40;
      var visible = selectFolderPreviewItems(folderEntriesOf(folder), itemByEntryRef);
      var kids = [];
      for (var i = 0; i < 4; i++) {
        if (i < visible.length) {
          var vItem = visible[i];
          var ic = itemIcon(vItem);
          var miniDim = isRemoteItemObj(vItem) && remoteVisualState(vItem).dimmed;
          kids.push(buildMiniCell(ic, size, miniDim));
        } else {
          kids.push(makeNode(doc, 'span', { class: 'atrium-mini is-ghost', 'aria-hidden': 'true' }));
        }
      }
      if (o.needs) {
        kids.push(makeNode(doc, 'span', { class: 'atrium-needs-pip', 'aria-hidden': 'true' }));
      }
      return makeNode(doc, 'span', { class: 'atrium-tile is-folder' + (lg ? ' is-lg' : '') }, kids);
    }

    function entryKey(entry) {
      if (entry.kind === 'native') return 'n:' + entry.id;
      if (entry.kind === 'folder') return 'f:' + entry.id;
      if (entry.kind === 'remote_item') return 'r:' + entry.id;
      if (entry.kind === 'temp') return 't:' + entry.id;
      return 'i:' + entry.id;
    }

    // Task #433: copies of one widget often share a name, so tiles that do also name their chat. The names come from the
    // viewer's own chat list; a chat that is not in it is never named.
    var chatNames = null, chatNamesAt = 0, chatNamesBusy = false;
    function loadChatNames() {
      if (chatNamesBusy || typeof host.api !== 'function') return;
      if (chatNamesAt && Date.now() - chatNamesAt < 30000) return;
      var gen = curSessionGen(), vid = curViewerId();
      chatNamesBusy = true;
      host.api('GET', '/api/v1/conversations').then(function (r) {
        if (gen !== curSessionGen() || vid !== curViewerId()) return;
        chatNames = new Map(((r && r.conversations) || []).map(function (c) {
          var who = (c.members || []).filter(function (m) { return m.id !== vid; }).map(function (m) { return m.display_name || m.handle; });
          return [Number(c.id), c.title || (c.kind === 'task' ? 'Task chat' : c.kind === 'project' ? 'Project chat' : who.join(' and '))];
        }));
        chatNamesAt = Date.now();
        scheduleRender();
      }, function () { chatNamesAt = Date.now(); }).then(function () {
        chatNamesBusy = false;
        if (!chatNames) scheduleRender();
      });
    }
    function chatSuffix(label, convId) {
      if (convId == null) return '';
      var tiles = ((layout && layout.items) || []).filter(function (it) { return !it.hidden; })
        .map(function (it) { return { label: itemLabel(it), convId: it.conversation_id }; });
      tempRuntimeEntries().forEach(function (e) { if (!e.rt.remote) tiles.push({ label: e.rt.title || ('Widget #' + e.rt.mid), convId: e.rt.convId }); });
      if (!duplicateLabels(tiles).has(labelKey(label))) return '';
      var name = chatNames && chatNames.get(Number(convId));
      if (!name || Date.now() - chatNamesAt > 300000) loadChatNames();
      return name ? ' \u00b7 ' + name : '';
    }
    // Task #455: a phone shows no tooltip, so in its sheet tiles that share a name also say where they come from: the chat, or
    // the joined org. When that is shared too, or this viewer's list has no such chat, the widget's number tells them apart.
    function tileOf(entry) {
      var rt = entry.kind === 'temp' ? entry.rt : null, it = rt ? null : entry.item;
      if (!rt && (!it || it.hidden)) return null;
      var far = rt ? !!rt.remote : isRemoteItemObj(it);
      return {
        key: entryKey(entry),
        label: labelKey(rt ? (rt.title || ('Widget #' + rt.mid)) : itemLabel(it)),
        mid: rt ? rt.mid : far ? it.remote_message_id : it.widget_message_id,
        from: (far ? (rt ? rt.orgName : remoteOrgDisplayName(it)) : (chatNames && chatNames.get(Number(rt ? rt.convId : it.conversation_id)))) || '',
        far: far,
      };
    }
    function sourceLine(entry) {
      if (entry.kind === 'native') return '';
      var me = isCompactAtrium() ? tileOf(entry) : null;
      if (!me || !me.label) return '';
      var twins = ((layout && layout.items) || []).map(function (it) { return { kind: 'item', id: it.id, item: it }; })
        .concat(remoteItemsList().map(function (it) { return { kind: 'remote_item', id: it.id, item: it }; }), tempRuntimeEntries())
        .map(tileOf).filter(function (t) { return t && t.label === me.label && t.key !== me.key; });
      if (!twins.length) return '';
      if (!me.far && (!me.from || Date.now() - chatNamesAt > 300000)) loadChatNames();
      if (!me.far && !chatNames && chatNamesBusy) return '\u00a0';     // the names are on their way: keep the line, not a number
      var from = labelKey(me.from);
      return from && !twins.some(function (t) { return labelKey(t.from) === from; }) ? me.from : '#' + me.mid;
    }
    function entryChatSuffix(entry) {
      if (isCompactAtrium()) {
        var src = sourceLine(entry).trim();
        return src ? ' \u00b7 ' + src : '';
      }
      if (entry.kind === 'temp') return entry.rt.remote ? '' : chatSuffix(entry.rt.title || ('Widget #' + entry.rt.mid), entry.rt.convId);
      return entry.kind === 'item' && !entry.item.hidden ? chatSuffix(itemLabel(entry.item), entry.item.conversation_id) : '';
    }

    // A joined org's tile always names its org, so only the number can be missing.
    function numberSuffix(entry) {
      var src = entryChatSuffix(entry);
      return /^ \u00b7 #\d+$/.test(src) ? src : '';
    }

    function entryTitle(entry) {
      if (entry.kind === 'folder') {
        var f = entry.folder;
        return f.item_count >= 5 ? (f.name + ' \u00b7 ' + f.item_count + ' apps') : f.name;
      }
      if (entry.kind === 'temp') {
        var base = entry.rt.title || ('Widget #' + entry.rt.mid);
        return base + (entry.rt.remote && entry.rt.orgName ? ' \u00b7 ' + entry.rt.orgName + numberSuffix(entry) : entryChatSuffix(entry));
      }
      if (entry.kind === 'remote_item') {
        var rit = entry.item;
        var rLbl = itemLabel(rit);
        var rVis = remoteVisualState(rit);
        return rLbl + ' \u00b7 ' + rVis.orgName + numberSuffix(entry) + ' \u00b7 ' + rVis.label;
      }
      var it = entry.item;
      var lbl = itemLabel(it);
      var tags = [];
      if (it.widget && it.widget.guest_written) tags.push('Guest');
      if (it.widget && it.widget.ended) tags.push('Ended');
      return (tags.length ? (lbl + ' (' + tags.join(', ') + ')') : lbl) + entryChatSuffix(entry);
    }

    function entryPerms(entry) {
      var role = curRole();
      if (entry.kind === 'native') {
        var owner = role === 'owner';
        return { canMove: owner, canRemove: owner, canCreateFolder: owner, canEdit: false,
          canLock: false, showLockBadge: false };
      }
      var vid = curViewerId();
      if (entry.kind === 'temp') {
        return {
          canPin: entry.rt.remote ? role === 'owner' : (canMutateRole(role) && (!entry.rt.isGuestAuthor || role === 'owner' || role === 'guest')),
          canEdit: false,
          canEditLabel: false,
          canEditIcon: false,
          canUploadIcons: role === 'owner' || role === 'consul' || role === 'senator',
          canRemove: false,
          canMove: false,
          canCreateFolder: role === 'owner' || role === 'consul',
          canDeleteFolder: false,
          canLock: false,
          showLockBadge: false,
        };
      }
      if (entry.kind === 'folder') {
        return permissions(role, {
          kind: 'folder',
          locked: entry.folder.locked,
          hasLockedChild: folderHasLockedChild(entry.folder),
          viewerId: vid,
        });
      }
      if (entry.kind === 'remote_item') {
        var isOwn = role === 'owner';
        return {
          canPin: isOwn,
          canEdit: isOwn,
          canEditLabel: isOwn,
          canEditIcon: isOwn,
          canUploadIcons: isOwn,
          canRemove: isOwn,
          canMove: isOwn,
          canCreateFolder: isOwn,
          canDeleteFolder: false,
          canLock: isOwn,
          canManageEmptyFolders: isOwn,
          showLockBadge: false,
        };
      }
      var it = entry.item;
      var pf = it.folder_id != null ? folderById(it.folder_id) : null;
      return permissions(role, {
        kind: 'item',
        locked: it.locked,
        parentLocked: !!(pf && pf.locked),
        pinnedBy: it.pinned_by,
        guestWritten: !!(it.widget && it.widget.guest_written),
        viewerId: vid,
      });
    }

    function focusItemControl(midOrKey) {
      if (!barEl || !barEl.isConnected) return false;
      var rk = normalizeRtKey(midOrKey);
      if (rk) {
        var byRt = barEl.querySelector('[data-at-rtkey="' + cssEsc(rk) + '"]');
        if (byRt && byRt.getClientRects().length) { byRt.focus({ preventScroll: true }); return true; }
        if (rk.startsWith('org:')) {
          var rp = rk.split(':');
          var rit = remoteItemByRef(rp[1], null, rp[2]);
          if (rit && rit.folder_id != null) {
            var rfBtn = barEl.querySelector('[data-at-folder="' + rit.folder_id + '"]');
            if (rfBtn && rfBtn.getClientRects().length) { rfBtn.focus({ preventScroll: true }); return true; }
          }
          return false;
        }
      }
      var num = Number(rk ? rk.slice(6) : midOrKey);
      var btn = barEl.querySelector('[data-at-mid="' + num + '"]');
      if (btn && btn.getClientRects().length) { btn.focus({ preventScroll: true }); return true; }
      var it = itemByMid(num);
      if (it && it.folder_id != null) {
        var fBtn = barEl.querySelector('[data-at-folder="' + it.folder_id + '"]');
        if (fBtn && fBtn.getClientRects().length) { fBtn.focus({ preventScroll: true }); return true; }
      }
      return false;
    }
    function focusOverflowControl() {
      if (!barEl || !barEl.isConnected) return false;
      var btn = barEl.querySelector('.atrium-cell[data-at-overflow="1"]');
      if (btn && btn.getClientRects().length) { btn.focus({ preventScroll: true }); return true; }
      return false;
    }
    function findFlipTarget(midOrKey) {
      if (!barEl || !barEl.isConnected) return null;
      var rk = normalizeRtKey(midOrKey);
      if (rk) {
        var byRt = barEl.querySelector('[data-at-rtkey="' + cssEsc(rk) + '"]');
        if (byRt && byRt.getClientRects().length) return byRt;
        if (rk.startsWith('org:')) {
          var rp = rk.split(':');
          var rit = remoteItemByRef(rp[1], null, rp[2]);
          if (rit && rit.folder_id != null) {
            var rfBtn = barEl.querySelector('[data-at-folder="' + rit.folder_id + '"]');
            if (rfBtn && rfBtn.getClientRects().length) return rfBtn;
          }
          var ovR = barEl.querySelector('.atrium-cell[data-at-overflow="1"]');
          if (ovR && ovR.getClientRects().length) return ovR;
          return null;
        }
      }
      var num = Number(rk ? rk.slice(6) : midOrKey);
      var direct = barEl.querySelector('[data-at-mid="' + num + '"]');
      if (direct && direct.getClientRects().length) return direct;
      var it = itemByMid(num);
      if (it && it.folder_id != null) {
        var fBtn = barEl.querySelector('[data-at-folder="' + it.folder_id + '"]');
        if (fBtn && fBtn.getClientRects().length) return fBtn;
      }
      var ov = barEl.querySelector('.atrium-cell[data-at-overflow="1"]');
      if (ov && ov.getClientRects().length) return ov;
      return null;
    }

    function clearFlip() {
      if (activeFlip) {
        if (activeFlip.timer) root.clearTimeout(activeFlip.timer);
        if (activeFlip.el) activeFlip.el.remove();
        activeFlip = null;
      }
    }
    function canAnimateFlip() {
      if (reducedMotion()) return false;
      if (doc.documentElement && doc.documentElement.dataset && doc.documentElement.dataset.kb === '1') return false;
      var tb = typeof host.topbar === 'function' ? host.topbar() : doc.querySelector('.topbar');
      if (!tb || !tb.isConnected || !tb.getClientRects().length) return false;
      return true;
    }
    function runFlip(midOrKey, fromRect, toRect, snap, shrinking) {
      clearFlip();
      if (!canAnimateFlip() || !fromRect || !toRect) return;
      if (!(fromRect.width > 0 && fromRect.height > 0 && toRect.width > 0 && toRect.height > 0)) return;
      var rk = normalizeRtKey(midOrKey);
      var isRemRt = !!(rk && rk.startsWith('org:'));
      var it = null;
      if (isRemRt) {
        var rp = rk.split(':');
        it = remoteItemByRef(rp[1], null, rp[2]);
      } else {
        it = itemByMid(rk ? rk.slice(6) : midOrKey);
      }
      var ic = it ? itemIcon(it) : resolveAutoIcon(isRemRt ? remoteAutoIconSeed(rk.split(':')[1], rk.split(':')[2]) : midOrKey, snap && snap.title);
      var title = it ? itemLabel(it) : ((snap && snap.title) || ('Widget #' + midOrKey));
      var proxy = makeNode(doc, 'div', { class: 'atrium-flip-proxy', 'data-at-flip': String(rk || midOrKey), 'aria-hidden': 'true' }, [
        buildAppTile(ic, 34, { guest: !!(snap && snap.isGuestAuthor), remote: isRemRt, orgState: 'connected' }),
        makeNode(doc, 'span', { class: 'atrium-flip-title', text: title }),
      ]);
      var w = Math.max(88, Math.min(280, Math.round(shrinking ? fromRect.width : toRect.width)));
      var h = Math.max(40, Math.min(80, Math.round(shrinking ? fromRect.height : toRect.height)));
      proxy.style.left = Math.round(fromRect.left) + 'px';
      proxy.style.top = Math.round(fromRect.top) + 'px';
      proxy.style.width = w + 'px';
      proxy.style.height = h + 'px';
      proxy.style.opacity = shrinking ? '0.96' : '0.45';
      proxy.style.transform = 'translate3d(0px,0px,0px) scale(1,1)';
      doc.body.appendChild(proxy);
      void proxy.offsetWidth;
      var dx = Math.round(toRect.left - fromRect.left);
      var dy = Math.round(toRect.top - fromRect.top);
      var sx = Math.max(0.2, Math.min(4, toRect.width / w));
      var sy = Math.max(0.2, Math.min(4, toRect.height / h));
      proxy.style.transform = 'translate3d(' + dx + 'px,' + dy + 'px,0px) scale(' + sx.toFixed(3) + ',' + sy.toFixed(3) + ')';
      proxy.style.opacity = shrinking ? '0.3' : '0.96';
      var done = function () { clearFlip(); };
      proxy.addEventListener('transitionend', done, { once: true });
      activeFlip = { el: proxy, timer: root.setTimeout(done, FLIP_MS + 90) };
    }
    function handleMinimizeAnim(mid, fromRect, snap) {
      clearFlip();
      var target = findFlipTarget(mid);
      if (!target) return;
      runFlip(mid, fromRect, target.getBoundingClientRect(), snap, true);
    }
    function handleRestoreAnim(mid, toRect, snap) {
      clearFlip();
      var source = findFlipTarget(mid);
      if (!source) return;
      runFlip(mid, source.getBoundingClientRect(), toRect, snap, false);
    }

    function extractFocusKey(el) {
      if (!el || !el.getAttribute) return null;
      if (el.getAttribute('data-at-native')) return 'native:' + el.getAttribute('data-at-native');
      var fid = el.getAttribute('data-at-folder');
      if (fid) return 'folder:' + fid;
      var riid = el.getAttribute('data-at-remote-item');
      if (riid) return 'remote_item:' + riid;
      var iid = el.getAttribute('data-at-item');
      if (iid) return 'item:' + iid;
      var rtkey = el.getAttribute('data-at-rtkey');
      if (el.getAttribute('data-at-temp') === '1' && rtkey) return 'temp:' + rtkey;
      var mid = el.getAttribute('data-at-mid');
      if (el.getAttribute('data-at-temp') === '1' && mid) return 'temp:' + mid;
      if (el.getAttribute('data-at-overflow') === '1') return 'more';
      if (el.getAttribute('data-at-fopts')) return 'folder-opts:' + el.getAttribute('data-at-fopts');
      if (el.getAttribute('data-at-empty-btn')) return 'empty-folder:' + el.getAttribute('data-at-empty-btn');
      if (el.getAttribute('data-at-empty-del')) return 'empty-del:' + el.getAttribute('data-at-empty-del');
      if (el.getAttribute('data-at-pop-act')) return 'pop-act:' + el.getAttribute('data-at-pop-act');
      if (mid) return 'mid:' + mid;
      return null;
    }

    function queryFocusByKey(key) {
      if (!key) return null;
      var i = key.indexOf(':');
      var kind = i === -1 ? key : key.slice(0, i);
      var id = i === -1 ? '' : key.slice(i + 1);
      var sel = null;
      if (kind === 'folder') sel = '[data-at-folder="' + cssEsc(id) + '"]';
      else if (kind === 'native') sel = '[data-at-native="' + cssEsc(id) + '"]';
      else if (kind === 'remote_item') sel = '[data-at-remote-item="' + cssEsc(id) + '"]';
      else if (kind === 'item') sel = '[data-at-item="' + cssEsc(id) + '"]';
      else if (kind === 'temp') sel = (id.startsWith('org:') || id.startsWith('local:'))
        ? ('[data-at-temp="1"][data-at-rtkey="' + cssEsc(id) + '"]')
        : ('[data-at-temp="1"][data-at-mid="' + cssEsc(id) + '"]');
      else if (kind === 'mid') sel = '[data-at-mid="' + cssEsc(id) + '"]';
      else if (kind === 'more') sel = '[data-at-overflow="1"]';
      else if (kind === 'folder-opts') sel = '[data-at-fopts="' + cssEsc(id) + '"]';
      else if (kind === 'empty-folder') sel = '[data-at-empty-btn="' + cssEsc(id) + '"]';
      else if (kind === 'empty-del') sel = '[data-at-empty-del="' + cssEsc(id) + '"]';
      else if (kind === 'pop-act') sel = '[data-at-pop-act="' + cssEsc(id) + '"]';
      if (!sel) return null;
      for (var p = popStack.length - 1; p >= 0; p--) {
        var popEl = popStack[p].el;
        if (popEl && popEl.isConnected) {
          var inPop = popEl.querySelector(sel);
          if (inPop && inPop.getClientRects().length) return inPop;
        }
      }
      if (barEl && barEl.isConnected) {
        var inBar = barEl.querySelector(sel);
        if (inBar && inBar.getClientRects().length) return inBar;
      }
      if (kind === 'item' || kind === 'remote_item' || kind === 'native') {
        var it = itemByKindAndId(kind, kind === 'native' ? id : Number(id));
        if (it && it.folder_id != null && barEl && barEl.isConnected) {
          var fb = barEl.querySelector('[data-at-folder="' + it.folder_id + '"]');
          if (fb && fb.getClientRects().length) return fb;
        }
        if (barEl && barEl.isConnected) {
          var ov = barEl.querySelector('[data-at-overflow="1"]');
          if (ov && ov.getClientRects().length) return ov;
        }
      } else if (kind === 'folder' || kind === 'temp' || kind === 'mid') {
        if (barEl && barEl.isConnected) {
          var ov2 = barEl.querySelector('[data-at-overflow="1"]');
          if (ov2 && ov2.getClientRects().length) return ov2;
        }
      }
      return null;
    }

    function resolveFocusTarget(spec) {
      var s = spec || {};
      var byKey = queryFocusByKey(s.key);
      if (byKey) return byKey;
      if (s.el && s.el.isConnected && s.el.getClientRects && s.el.getClientRects().length && typeof s.el.focus === 'function') {
        return s.el;
      }
      if (popStack.length) {
        var topPop = popStack[popStack.length - 1].el;
        // A live repaint keeps focus that rests on the popover itself; it must not slide onto a header button.
        if (topPop && !s.key && !s.el && doc.activeElement === topPop) return topPop;
        var pb = topPop && topPop.isConnected && topPop.querySelector('button:not([data-at-fopts]):not([disabled]):not([hidden])');
        if (pb) return pb;
      }
      if (barEl && barEl.isConnected) {
        var activeCell = rovingKey && barEl.querySelector('[data-at-key="' + rovingKey + '"]');
        if (activeCell && activeCell.getClientRects().length) return activeCell;
        var firstCell = barEl.querySelector('.atrium-cell');
        if (firstCell && firstCell.getClientRects().length) return firstCell;
      }
      var qs = typeof host.anchorBefore === 'function' ? host.anchorBefore() : doc.getElementById('qs-open');
      if (qs && qs.isConnected && !qs.hidden && typeof qs.focus === 'function') return qs;
      var tb = typeof host.topbar === 'function' ? host.topbar() : doc.querySelector('.topbar');
      return (tb && tb.querySelector('button:not([hidden]):not([disabled])')) || null;
    }

    function focusResolved(spec) {
      var t = resolveFocusTarget(spec);
      if (t && typeof t.focus === 'function') t.focus({ preventScroll: true });
    }

    function syncExpandedAttrs() {
      if (!barEl || !barEl.isConnected) return;
      var ovPop = popStack.find(function (p) { return p.kind === 'overflow'; });
      var openOv = !!ovPop;
      var ovId = ovPop && ovPop.el && ovPop.el.id ? ovPop.el.id : '';
      barEl.querySelectorAll('[data-at-overflow="1"]').forEach(function (b) {
        b.setAttribute('aria-expanded', openOv ? 'true' : 'false');
        if (ovId) b.setAttribute('aria-controls', ovId);
        else b.removeAttribute('aria-controls');
      });
      barEl.querySelectorAll('[data-at-folder]').forEach(function (b) {
        var fid = Number(b.getAttribute('data-at-folder'));
        var openF = popStack.some(function (p) { return p.kind === 'folder' && p.data.folderId === fid; });
        b.setAttribute('aria-expanded', openF ? 'true' : 'false');
      });
    }

    function syncSheetScrollLock() {
      var lock = isCompactAtrium() && popStack.concat(lineCard || []).some(function (p) { return p.el && p.el.classList && p.el.classList.contains('is-sheet'); });
      if (doc.documentElement && doc.documentElement.classList) {
        doc.documentElement.classList.toggle('atrium-sheet-open', lock);
      }
    }

    function restoreFocusOutsideBar(barOnly) {
      var active = doc.activeElement;
      var inside = (barEl && barEl.contains(active))
        || (!barOnly && popStack.some(function (p) { return p.el && p.el.contains(active); }));
      if (!inside) return;
      var qs = typeof host.anchorBefore === 'function' ? host.anchorBefore() : doc.getElementById('qs-open');
      if (qs && qs.isConnected && !qs.hidden && typeof qs.focus === 'function') {
        qs.focus({ preventScroll: true });
        return;
      }
      var tb = typeof host.topbar === 'function' ? host.topbar() : doc.querySelector('.topbar');
      var fallback = tb && tb.querySelector('button:not([hidden]):not([disabled])');
      if (fallback && typeof fallback.focus === 'function') fallback.focus({ preventScroll: true });
    }

    function removeBarDom(closeAll) {
      clearClickSuppression();
      cancelDrag(false);
      cancelHold();
      var keepPin = closeAll === false && popStack.some(function (p) {
        return p.kind === 'picker' && p.data && p.data.mode === 'pin';
      });
      restoreFocusOutsideBar(keepPin);
      if (!keepPin) closePopovers(false);
      unwatchRow();
      if (barEl) { barEl.remove(); barEl = null; }
      if (liveEl) { liveEl.remove(); liveEl = null; }
      dropLineEl = null;
      arranging = false;
      doc.removeEventListener('pointerdown', onArrangeOutsideDown, true);
      root.removeEventListener('blur', onArrangeBlur);
      kbGrab = null;
      rovingKey = null;
    }

    function ensureBarDom() {
      var qs = typeof host.anchorBefore === 'function' ? host.anchorBefore() : doc.getElementById('qs-open');
      if (!qs || !qs.parentNode) return false;
      if (!barEl || !barEl.isConnected) {
        barEl = makeNode(doc, 'div', {
          id: 'atrium-bar',
          class: 'atrium-bar',
          role: 'toolbar',
          'aria-label': 'Atrium widgets',
        });
        barEl.addEventListener('scroll', cancelHold, { passive: true });
        qs.parentNode.insertBefore(barEl, qs);
        watchRow(typeof host.topbar === 'function' ? host.topbar() : qs.parentNode);
      }
      if (!liveEl || !liveEl.isConnected) {
        liveEl = makeNode(doc, 'div', {
          id: 'atrium-live',
          class: 'sr-only',
          role: 'status',
          'aria-live': 'polite',
        });
        stageHost().appendChild(liveEl);
      }
      return true;
    }

    // Task #444: the bar may use all the room between the last tab and Search, so everything that takes or gives room is
    // watched: the row, its controls, and the tabs, whose unread badges come and go. The tab strip stretches to fill the
    // row, so a control that is added later changes its size and needs no watching of its own.
    function watchRow(tb) {
      unwatchRow();
      var nav = tb && tb.querySelector('.tabs');
      if (tb && typeof root.ResizeObserver === 'function') {
        ro = new root.ResizeObserver(scheduleRowCheck);
        [tb].concat(Array.from(tb.children), nav ? Array.from(nav.children) : []).forEach(function (n) {
          if (n !== barEl && n !== lineBox && n !== lineProbe && !(runFig && n === runFig.box)) ro.observe(n);
        });
      }
      if (nav && typeof root.MutationObserver === 'function') {
        rowMo = new root.MutationObserver(scheduleRowCheck);
        rowMo.observe(nav, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['hidden', 'class', 'style'] });
      }
    }

    function unwatchRow() {
      if (ro) { ro.disconnect(); ro = null; }
      if (rowMo) { rowMo.disconnect(); rowMo = null; }
      if (rowRaf) { (root.cancelAnimationFrame || root.clearTimeout)(rowRaf); rowRaf = 0; }
    }

    // Badges change often: draw the bar again only when it would show other tiles, and never under a finger. A redraw
    // replaces the tiles, so one in the middle of a press would lose its click.
    function scheduleRowCheck() {
      if (rowRaf) return;
      rowRaf = (root.requestAnimationFrame || function (fn) { return root.setTimeout(fn, 16); })(function () {
        rowRaf = 0;
        lineSync();
        if (!barEl || !barEl.isConnected || planKey(currentPlan()) === shownPlan) return;
        if (barEl.querySelector('.atrium-cell:active')) scheduleRowCheck();
        else render();
      });
    }

    // The width atrium.css gives a tile here: 44px for touch and tablets, 42px otherwise.
    function cellPx() {
      return root.matchMedia && root.matchMedia('(max-width: 959px), (pointer: coarse)').matches ? PHONE_CELL_W : DESKTOP_CELL_W;
    }

    function planStrip(curated, temps, forceOverflow) {
      return computeStripLayout(curated, temps, root.innerWidth || 1280, measureAvailablePx(), forceOverflow, cellPx());
    }

    function currentPlan() {
      var manage = arranging && emptyFoldersList().length > 0 && (curRole() === 'owner' || curRole() === 'consul');
      return planStrip(visibleCuratedEntries(), tempRuntimeEntries(), manage);
    }

    function planKey(plan) {
      return [plan.cellW, plan.curated.length, plan.temps.length, plan.showOverflow].join('/');      // the divider follows from these
    }

    function measureAvailablePx() {
      var room = rowRoom();
      return room === undefined ? room : Math.max(cellPx(), room);
    }

    // The room for the bar in layout pixels: the row minus its padding, gaps, other controls, and the tabs as drawn.
    function rowRoom() {
      var tb = typeof host.topbar === 'function' ? host.topbar() : ((barEl || lineBox) && (barEl || lineBox).parentNode);
      if (!tb || !tb.getBoundingClientRect) return undefined;
      var tRect = tb.getBoundingClientRect();
      if (!(tRect.width > 0)) return undefined;
      var zoom = tb.offsetWidth > 0 ? tRect.width / tb.offsetWidth : 1;      // rects grow with a zoomed board, tiles do not
      var css = function (n) { return root.getComputedStyle ? root.getComputedStyle(n) : null; };
      var px = function (v) { return parseFloat(v) || 0; };
      var tbCs = css(tb);
      var gap = tbCs ? px(tbCs.columnGap || tbCs.gap) : 8;
      var used = TABS_GAP + (tbCs ? px(tbCs.paddingLeft) + px(tbCs.paddingRight) : 26);
      var phone = isPhone();
      for (var i = 0; i < tb.children.length; i++) {
        var ch = tb.children[i];
        if (ch.hidden) continue;
        var cs = css(ch);
        if (ch === barEl) { used += cs ? px(cs.marginLeft) : 0; continue; }
        if (cs && (cs.display === 'none' || cs.position === 'absolute' || cs.position === 'fixed')) continue;
        var isTabs = !!(ch.classList && ch.classList.contains('tabs'));
        if (isTabs && phone) continue;                                      // a row of their own
        var r = ch.getBoundingClientRect();
        if (!isTabs && !(r.width > 0)) continue;
        if (phone && r.top > tRect.top + 48) continue;
        used += (isTabs ? tabsSpan(ch, r, zoom) : ch.id === 'qs-open' && !phone ? SEARCH_ROOM : r.width / zoom) + gap + (cs ? px(cs.marginLeft) + px(cs.marginRight) : 0);
      }
      return Math.floor(tRect.width / zoom - used);
    }

    // The tab strip stretches to fill the row, so measure up to the right edge of its last visible tab instead.
    function tabsSpan(nav, navRect, zoom) {
      var right = navRect.left;
      nav.querySelectorAll('.tab').forEach(function (t) {
        var r = t.getBoundingClientRect();
        if (r.width > 0) right = Math.max(right, r.right);
      });
      return (right - navRect.left) / zoom + (nav.scrollLeft || 0) + unreadSpare(nav, zoom);
    }

    // Safari can call the width of something new "auto". Once offsetWidth is read, it has laid it out and knows.
    function newWidth(n) {
      var w = n.offsetWidth;
      return root.getComputedStyle ? parseFloat(root.getComputedStyle(n).width) || 0 : w;
    }

    // Room kept for an everyday unread count, so reading a message or getting one never moves the icons: what the badge
    // still lacks to two digits. A longer count takes its own room.
    function unreadSpare(nav, zoom) {
      var badge = nav.querySelector('#tab-unread'), tab = badge && badge.closest('.tab');
      if (!tab || !root.getComputedStyle || !(tab.getBoundingClientRect().width > 0)) return 0;
      var size = root.getComputedStyle(badge).fontSize;
      if (unread99.size !== size) {
        var probe = badge.cloneNode(false);                                 // measured outside the tabs, which are watched
        probe.removeAttribute('id');
        probe.hidden = false;
        probe.textContent = '99';
        probe.style.position = 'absolute';
        probe.style.visibility = 'hidden';
        nav.parentNode.appendChild(probe);
        unread99 = { size: size, px: newWidth(probe) };
        probe.remove();
      }
      if (badge.hidden) return unread99.px + (parseFloat(root.getComputedStyle(tab).columnGap) || 0);
      return Math.max(0, unread99.px - badge.getBoundingClientRect().width / zoom);
    }

    function scheduleRender() {
      if (resizeRaf) return;
      resizeRaf = (root.requestAnimationFrame || function (fn) { return root.setTimeout(fn, 16); })(function () {
        resizeRaf = 0;
        render();
      });
    }

    function clearDropIndicator() {
      if (dropLineEl && dropLineEl.parentNode) dropLineEl.remove();
      if (barEl) barEl.querySelectorAll('.is-drop-folder').forEach(function (n) { n.classList.remove('is-drop-folder'); });
      doc.querySelectorAll('.atrium-grid-cell.is-drop-folder').forEach(function (n) { n.classList.remove('is-drop-folder'); });
    }

    function showDropLine(targetEl, after) {
      clearDropIndicator();
      if (!targetEl) return;
      if (!dropLineEl) dropLineEl = makeNode(doc, 'div', { class: 'atrium-drop-line', 'aria-hidden': 'true' });
      if (barEl && barEl.contains(targetEl)) {
        var br = barEl.getBoundingClientRect();
        var tr = targetEl.getBoundingClientRect();
        var scale = curScale();
        var left = ((after ? tr.right : tr.left) - br.left) / scale - 1;
        dropLineEl.style.left = Math.round(left) + 'px';
        barEl.appendChild(dropLineEl);
        return;
      }
      var itemWrap = targetEl.closest && targetEl.closest('.atrium-grid-item');
      if (itemWrap) {
        dropLineEl.style.left = after ? 'calc(100% + 2px)' : '-4px';
        itemWrap.appendChild(dropLineEl);
      }
    }

    function setArranging(on, announceText) {
      var next = !!on;
      if (arranging === next) return;
      arranging = next;
      doc[next ? 'addEventListener' : 'removeEventListener']('pointerdown', onArrangeOutsideDown, true);
      root[next ? 'addEventListener' : 'removeEventListener']('blur', onArrangeBlur);
      if (!next) {
        cancelDrag(false);
        kbGrab = null;
        clearDropIndicator();
      }
      render();
      if (announceText) notifyLive(announceText);
      else notifyLive(next ? 'Arrange mode on. Drag icons or press Space to move.' : 'Arrange mode off.');
    }

    function holdRender() { liveHold += 1; }
    function releaseRender() {
      if (liveHold > 0) liveHold -= 1;
      if (!liveHold && liveRenderWanted) { liveRenderWanted = false; render(); }
    }

    // Task #440: there is no Done button. A click or tap outside the Atrium ends arranging once that click has landed,
    // so nothing shifts under it; Esc and the menus' Done arranging still work.
    function onArrangeOutsideDown(ev) {
      if (!arranging || activeDrag) return;
      var t = ev.target;
      if (t && t.closest && t.closest('#atrium-bar, .atrium-bar, .atrium-pop, dialog.lw-chooser-dlg')) return;
      if (t && t === scrimEl) return;                         // its own click ends arranging: a redraw before it may lose it on iOS
      var pidOut = ev.pointerId;
      var fallback = 0;
      var end = function (ue) {
        if (ue && ue.pointerId !== pidOut) return;
        doc.removeEventListener('pointerup', end, true);
        doc.removeEventListener('pointercancel', end, true);
        root.clearTimeout(fallback);
        root.setTimeout(function () { if (arranging && !activeDrag) setArranging(false); }, 0);
      };
      doc.addEventListener('pointerup', end, true);
      doc.addEventListener('pointercancel', end, true);
      fallback = root.setTimeout(function () { end(null); }, 1500);
    }
    // Task #457: inside the More popover, the phone sheet and a folder popover, a tap on blank space ends arranging too,
    // and the popover stays open for the next tap. The browser's own click decides: a scroll never makes one, and
    // everything is redrawn only after it, so no icon can slide under the finger and open. The listeners sit on the
    // popover itself because iOS sends no click for plain elements when only the document listens.
    var ARRANGE_BUSY = 'button, a, input, select, textarea, [role="button"], .atrium-grid-cell, .atrium-rm, .atrium-empty-row';
    function isBlankPress(ev) {
      var t = ev.target;
      var cell = t.closest('.atrium-grid-cell');
      if (!cell || t.closest('.atrium-rm')) return !t.closest(ARRANGE_BUSY);
      // Touch browsers aim a near miss at the closest icon; the gap between two icons is still blank space.
      var r = cell.getBoundingClientRect();
      return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
    }
    function watchBlankTap(pop) {
      var press = null;
      pop.addEventListener('pointerdown', function (ev) {
        press = arranging && !activeDrag && ev.isPrimary !== false && ev.button === 0 && isBlankPress(ev)
          ? { id: ev.pointerId, x: ev.clientX, y: ev.clientY } : null;
      }, true);
      pop.addEventListener('pointermove', function (ev) {
        if (press && ev.pointerId === press.id && Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > MOVE_PX) press = null;
      }, true);
      pop.addEventListener('pointercancel', function () { press = null; }, true);
      pop.addEventListener('click', function (ev) {
        if (!press || ev.detail === 0) return;                  // detail 0: a key pressed on a button
        press = null;
        if (ev.target.closest(ARRANGE_BUSY)) { ev.preventDefault(); ev.stopPropagation(); }
        root.setTimeout(function () {
          var top = popStack[popStack.length - 1];
          if (!arranging || activeDrag || !top) return;
          if (top.el === pop) setArranging(false);
          else if (top.kind === 'menu') closeTopPopover(true);   // an icon's menu is open above: one tap, one layer
        }, 0);
      }, true);
    }

    // A click into a widget's frame never reaches this document; the window blurs onto the frame instead.
    function onArrangeBlur() {
      root.setTimeout(function () {
        var a = doc.activeElement;
        if (arranging && !activeDrag && a && a.tagName === 'IFRAME') setArranging(false);
      }, 0);
    }

    function render() {
      if (liveHold) { liveRenderWanted = true; return; }
      pruneOrgConnectSpin();
      var curated = visibleCuratedEntries();
      var temps = tempRuntimeEntries();
      var empties = emptyFoldersList();
      if (curated.length === 0 && temps.length === 0) {
        removeBarDom(false);
        lineSync();
        return;
      }
      if (!ensureBarDom()) return;
      var showEmptyManage = arranging && empties.length > 0 && (curRole() === 'owner' || curRole() === 'consul');
      var focusedEl = doc.activeElement;
      var barFocusSpec = null;
      if (barEl.contains(focusedEl)) {
        barFocusSpec = { key: extractFocusKey(focusedEl), el: null };
      }

      barEl.classList.toggle('is-arranging', arranging);
      var plan = planStrip(curated, temps, showEmptyManage);
      shownPlan = planKey(plan);
      var kids = [];
      var renderedKeys = [];

      function appendEntry(entry) {
        var key = entryKey(entry);
        renderedKeys.push(key);
        var cell = buildTopCell(entry, key);
        kids.push(cell);
      }

      // Keep empty-folder-only More on the left so pinned/temp icons keep 0px shift.
      var emptyManageOnLeft = !!(
        plan.showOverflow && !plan.collapsedAll && showEmptyManage
        && plan.overflowCurated.length === 0 && plan.overflowTemps.length === 0
      );
      if (emptyManageOnLeft) {
        renderedKeys.push('overflow');
        kids.push(buildOverflowCell(plan, empties));
      }
      // Task #430: temps | More, pinned. Pinned apps stay anchored beside Search while temps grow to the left.
      var sep = plan.showSep ? makeNode(doc, 'span', { class: 'atrium-sep', 'aria-hidden': 'true' }) : null;
      var sepAfterManage = emptyManageOnLeft && !plan.curated.length;    // nothing pinned to divide from on the right
      if (sep && sepAfterManage) kids.push(sep);
      for (var j = 0; j < plan.temps.length; j++) appendEntry(plan.temps[j]);
      if (sep && !sepAfterManage) kids.push(sep);
      if (plan.showOverflow && !emptyManageOnLeft) {
        renderedKeys.push('overflow');
        kids.push(buildOverflowCell(plan, empties));
      }
      for (var i = 0; i < plan.curated.length; i++) appendEntry(plan.curated[i]);

      if (!rovingKey || renderedKeys.indexOf(rovingKey) === -1) rovingKey = renderedKeys[0] || null;
      barEl.replaceChildren.apply(barEl, kids);
      syncRovingTabindex();
      syncExpandedAttrs();

      if (barFocusSpec) focusResolved(barFocusSpec);
      lineSync();

      // Refresh open folder or overflow popover in place when layout updates (preserving scrollTop).
      for (var p = 0; p < popStack.length; p++) {
        var entryPop = popStack[p];
        var hadPopFocus = !!(entryPop.el && entryPop.el.contains(doc.activeElement));
        var popFocusKey = hadPopFocus ? extractFocusKey(doc.activeElement) : null;
        var savedPopScroll = entryPop.el ? (entryPop.el.scrollTop || 0) : 0;
        if (entryPop.kind === 'folder') {
          var f = folderById(entryPop.data.folderId);
          if (!f || !f.item_count) { closePopovers(true); break; }
          populateFolderPopover(entryPop.el, f);
          entryPop.el.classList.toggle('is-arranging', arranging);
          entryPop.el.classList.toggle('is-cols-3', f.item_count >= 5);
          var maxFSc = Math.max(0, (entryPop.el.scrollHeight || 0) - (entryPop.el.clientHeight || 0));
          entryPop.el.scrollTop = Math.min(savedPopScroll, maxFSc);
          if (hadPopFocus) focusResolved({ key: popFocusKey, el: null });
        } else if (entryPop.kind === 'overflow') {
          if (!isCompactAtrium() && !plan.showOverflow && !(arranging && empties.length)) {
            var anyPopFocus = hadPopFocus || popStack.some(function (q, qi) { return qi > p && q.el && q.el.contains(doc.activeElement); });
            closePopovers(anyPopFocus);
            break;
          }
          var ovDone = false;
          if (entryPop.data && entryPop.data.folderId != null) {
            var df = folderById(entryPop.data.folderId);
            if (!df || !df.item_count) {
              var hadChildFocus = false;
              while (popStack.length > p + 1) {
                var dep = popStack.pop();
                if (dep.el && dep.el.contains(doc.activeElement)) hadChildFocus = true;
                if (dep.kind === 'picker') activePickerHooks = null;
                if (dep.data) dep.data.lockedMinH = 0;
                if (dep.el) {
                  dep.el.style.minHeight = '';
                  dep.el.remove();
                }
              }
              syncPopoverKeyListener();
              syncSheetScrollLock();
              syncExpandedAttrs();
              var savedTop = entryPop.data.rootScrollTop || 0;
              var priorIdx = typeof entryPop.data.backIndex === 'number' ? entryPop.data.backIndex : -1;
              entryPop.data.folderId = null;
              entryPop.data.backFocusKey = null;
              entryPop.data.backIndex = -1;
              entryPop.data.lockedMinH = 0;
              entryPop.el.classList.remove('is-folder');
              entryPop.el.style.minHeight = '';
              populateOverflowPopover(entryPop.el, plan, empties, null);
              entryPop.el.classList.toggle('is-arranging', arranging);
              var maxSc = Math.max(0, (entryPop.el.scrollHeight || 0) - (entryPop.el.clientHeight || 0));
              entryPop.el.scrollTop = Math.min(Math.max(0, savedTop), maxSc);
              if (hadPopFocus || hadChildFocus || (doc.activeElement === doc.body && popStack[popStack.length - 1] === entryPop)) {
                focusDrawerFallback(entryPop.el, null, priorIdx);
              }
              notifyLive('Folder closed.');
              ovDone = true;
            } else {
              populateCompactFolderView(entryPop.el, df, entryPop, null);
              var maxDfSc = Math.max(0, (entryPop.el.scrollHeight || 0) - (entryPop.el.clientHeight || 0));
              entryPop.el.scrollTop = Math.min(savedPopScroll, maxDfSc);
              if (hadPopFocus) focusResolved({ key: popFocusKey, el: null });
            }
          } else {
            populateOverflowPopover(entryPop.el, plan, empties, null);
            entryPop.el.classList.toggle('is-arranging', arranging);
            var maxOvSc = Math.max(0, (entryPop.el.scrollHeight || 0) - (entryPop.el.clientHeight || 0));
            entryPop.el.scrollTop = Math.min(savedPopScroll, maxOvSc);
            if (hadPopFocus) focusResolved({ key: popFocusKey, el: null });
          }
          var liveOv = barEl && barEl.querySelector('[data-at-overflow="1"]');
          if (liveOv) entryPop.anchor = liveOv;
          if (!isPhone() && entryPop.el && entryPop.anchor && entryPop.anchor.isConnected) {
            positionPopover(entryPop.el, entryPop.anchor);
          }
          if (ovDone) break;
        }
      }
    }

    function syncRovingTabindex() {
      if (!barEl) return;
      var btns = barEl.querySelectorAll('.atrium-cell');
      var found = false;
      for (var i = 0; i < btns.length; i++) {
        var isActive = btns[i].getAttribute('data-at-key') === rovingKey;
        if (isActive) found = true;
        btns[i].setAttribute('tabindex', isActive ? '0' : '-1');
      }
      if (!found && btns.length) {
        rovingKey = btns[0].getAttribute('data-at-key');
        btns[0].setAttribute('tabindex', '0');
      }
    }

    function buildTopCell(entry, key) {
      var perms = entryPerms(entry);
      var title = entryTitle(entry);
      var art;
      var dotState = null;
      var attrs = {
        type: 'button',
        class: 'atrium-cell' + (perms.canMove && entry.kind !== 'temp' ? ' is-editable' : ''),
        'data-at-key': key,
        'data-tip': title,
        'aria-label': title,
        tabindex: rovingKey === key ? '0' : '-1',
      };
      if (entry.kind === 'folder') {
        art = buildFolderTile(entry.folder, 34, { needs: folderNeedsYou(entry.folder) });
        dotState = folderActivity(entry.folder);
        attrs['data-at-folder'] = String(entry.id);
        attrs['aria-haspopup'] = 'dialog';
        attrs['aria-expanded'] = popStack.some(function (p) { return p.kind === 'folder' && p.data.folderId === entry.id; }) ? 'true' : 'false';
      } else if (entry.kind === 'native') {
        art = buildNativeTile(entry, 34);
        attrs['data-at-native'] = entry.id;
        attrs['aria-haspopup'] = 'dialog';
      } else if (entry.kind === 'temp') {
        var trk = entry.rt.key || ('local:' + entry.rt.mid);
        art = buildAppTile(resolveAutoIcon(entry.rt.remote ? remoteAutoIconSeed(entry.rt.orgId, entry.rt.mid) : entry.rt.mid, entry.rt.title), 34, {
          guest: !!entry.rt.isGuestAuthor,
          needs: !!entry.rt.needsYou,
          remote: !!entry.rt.remote,
          orgState: 'connected',
        });
        dotState = rtStateOf(trk);
        attrs['data-at-rtkey'] = trk;
        if (!entry.rt.remote) attrs['data-at-mid'] = String(entry.rt.mid);
        else attrs['data-at-remote'] = '1';
        attrs['data-at-temp'] = '1';
      } else if (entry.kind === 'remote_item') {
        var rit = entry.item;
        var rVis = remoteVisualState(rit);
        var rKey = runtimeKeyOfItem(rit);
        art = buildAppTile(itemIcon(rit), 34, {
          remote: true,
          orgState: rVis.state,
          orgSpinning: rVis.spinning,
          orgDimmed: rVis.dimmed,
          needs: rVis.state === 'connected' && rtNeedsYou(rKey),
        });
        dotState = rtStateOf(rKey);
        attrs['data-at-remote-item'] = String(rit.id);
        attrs['data-at-remote'] = '1';
        attrs['data-at-org'] = String(rit.saved_guest_org_id);
        attrs['data-at-rtkey'] = rKey;
        attrs['data-org-state'] = rVis.state;
        if (rVis.busy) attrs['aria-busy'] = 'true';
      } else {
        var it = entry.item;
        var itEnded = !!(it.widget && it.widget.ended);
        var lKey = runtimeKeyOfItem(it);
        art = buildAppTile(itemIcon(it), 34, {
          guest: !!(it.widget && it.widget.guest_written),
          ended: itEnded,
          needs: !it.hidden && !itEnded && rtNeedsYou(lKey),
        });
        dotState = !it.hidden ? rtStateOf(lKey) : null;
        attrs['data-at-item'] = String(it.id);
        if (!it.hidden) {
          attrs['data-at-mid'] = String(it.widget_message_id);
          attrs['data-at-rtkey'] = lKey;
        }
      }
      if (kbGrab && kbGrab.kind === entry.kind && kbGrab.id === entry.id) attrs.class += ' is-kb-grabbed';
      var dotCls = getDotClass(dotState);
      var kids = [art];
      if (dotCls) kids.push(makeNode(doc, 'span', { class: dotCls, 'aria-hidden': 'true' }));
      if (arranging) {
        if (entry.kind !== 'temp') {
          if (perms.canRemove) {
            kids.push(makeNode(doc, 'span', {
              class: 'atrium-rm',
              role: 'button',
              tabindex: '-1',
              'aria-label': entry.kind === 'folder' ? ('Delete folder ' + entry.folder.name) : ('Remove ' + itemLabel(entry.item)),
              text: '\u2212',
              onclick: function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                removeEntry(entry, btn);
              },
            }));
          } else if (perms.showLockBadge) {
            kids.push(makeNode(doc, 'span', { class: 'atrium-lock', 'aria-hidden': 'true' }, [makeLockSvg(doc, 8)]));
          }
        }
      }
      var btn = makeNode(doc, 'button', attrs, kids);
      bindTileInteractions(btn, entry, 'bar');
      return btn;
    }

    function buildOverflowCell(plan, empties) {
      var rank = { visible: 1, minimized: 2, playing: 3 };
      var seenState = new Map();
      var seenNeeds = new Map();
      var checkList = plan.overflowCurated.concat(plan.overflowTemps);
      function noteRtKey(rtKey, ended, rtNeeds) {
        var rk = normalizeRtKey(rtKey);
        if (!rk) return;
        var st = rtStateOf(rk);
        if (st && (!seenState.has(rk) || rank[st] > rank[seenState.get(rk)])) seenState.set(rk, st);
        if (!ended && (rtNeeds || rtNeedsYou(rk))) seenNeeds.set(rk, true);
      }
      for (var i = 0; i < checkList.length; i++) {
        var e = checkList[i];
        if (e.kind === 'folder') {
          var fents = folderEntriesOf(e.folder);
          for (var j = 0; j < fents.length; j++) {
            var fit = itemByEntryRef(fents[j]);
            if (!fit || fit.hidden) continue;
            noteRtKey(runtimeKeyOfItem(fit), !isRemoteItemObj(fit) && !!(fit.widget && fit.widget.ended), false);
          }
        } else if (e.kind === 'temp') {
          noteRtKey(e.rt.key || ('local:' + e.rt.mid), false, !!e.rt.needsYou);
        } else if (e.kind === 'remote_item') {
          noteRtKey(runtimeKeyOfItem(e.item), false, false);
        } else if (!e.item.hidden) {
          noteRtKey(runtimeKeyOfItem(e.item), !!(e.item.widget && e.item.widget.ended), false);
        }
      }
      var anyActivity = null;
      var runningCount = 0;
      seenState.forEach(function (st) {
        runningCount += 1;
        if (!anyActivity || rank[st] > rank[anyActivity]) anyActivity = st;
      });
      var needsCount = seenNeeds.size;
      var anyNeeds = needsCount > 0;
      var compact = isCompactAtrium();
      var label;
      if (compact) {
        var parts = ['Atrium'];
        if (runningCount > 0) parts.push(runningCount + ' running');
        if (needsCount > 0) parts.push(needsCount + ' needs you');
        label = parts.join(', ');
      } else {
        label = plan.collapsedAll ? 'Atrium widgets' : 'More Atrium widgets';
      }
      if (empties.length && arranging && (curRole() === 'owner' || curRole() === 'consul')) {
        label += ' (' + empties.length + ' empty folder' + (empties.length === 1 ? '' : 's') + ')';
      }
      var tileClass = 'atrium-tile is-overflow';
      var tileKids;
      var glyph;
      if (compact) {
        var previewItems = selectCompactPreviewEntries(checkList, {
          getFolderEntries: folderEntriesOf,
          getItem: itemByEntryRef,
          isOwner: isOwnerRole(),
          limit: 4,
        });
        if (previewItems.length > 0) {
          tileClass = 'atrium-tile is-overflow is-folder is-preview';
          tileKids = [];
          for (var pi = 0; pi < 4; pi++) {
            if (pi < previewItems.length) {
              var pe = previewItems[pi];
              if (pe.kind === 'temp') {
                var tPic = resolveAutoIcon(pe.rt.remote ? remoteAutoIconSeed(pe.rt.orgId, pe.rt.mid) : pe.rt.mid, pe.rt.title);
                tileKids.push(buildMiniCell(tPic, 34, false));
              } else {
                var pPic = itemIcon(pe.item);
                var pDim = pe.kind === 'remote_item' && remoteVisualState(pe.item).dimmed;
                tileKids.push(buildMiniCell(pPic, 34, pDim));
              }
            } else {
              tileKids.push(makeNode(doc, 'span', { class: 'atrium-mini is-ghost', 'aria-hidden': 'true' }));
            }
          }
        } else {
          glyph = doc.createElementNS(SVG_NS, 'svg');
          glyph.setAttribute('viewBox', '0 0 24 24');
          glyph.setAttribute('width', '18');
          glyph.setAttribute('height', '18');
          glyph.setAttribute('aria-hidden', 'true');
          glyph.setAttribute('focusable', 'false');
          glyph.setAttribute('class', 'atrium-glyph is-drawer');
          [[3, 3, 'is-tl'], [13, 3, 'is-tr'], [3, 13, 'is-bl'], [13, 13, 'is-br']].forEach(function (sq) {
            var rc = doc.createElementNS(SVG_NS, 'rect');
            rc.setAttribute('x', String(sq[0]));
            rc.setAttribute('y', String(sq[1]));
            rc.setAttribute('width', '8');
            rc.setAttribute('height', '8');
            rc.setAttribute('rx', '2.2');
            rc.setAttribute('class', 'atrium-drawer-sq ' + sq[2]);
            glyph.appendChild(rc);
          });
          tileKids = [glyph];
        }
      } else if (plan.collapsedAll) {
        glyph = doc.createElementNS(SVG_NS, 'svg');
        glyph.setAttribute('viewBox', '0 0 24 24');
        glyph.setAttribute('width', '18');
        glyph.setAttribute('height', '18');
        glyph.setAttribute('fill', 'none');
        glyph.setAttribute('stroke', 'currentColor');
        glyph.setAttribute('stroke-width', '2');
        glyph.setAttribute('stroke-linejoin', 'round');
        glyph.setAttribute('aria-hidden', 'true');
        glyph.setAttribute('focusable', 'false');
        glyph.setAttribute('class', 'atrium-glyph');
        [[4, 4], [14, 4], [4, 14], [14, 14]].forEach(function (xy) {
          var rc = doc.createElementNS(SVG_NS, 'rect');
          rc.setAttribute('x', String(xy[0]));
          rc.setAttribute('y', String(xy[1]));
          rc.setAttribute('width', '6');
          rc.setAttribute('height', '6');
          rc.setAttribute('rx', '1.5');
          glyph.appendChild(rc);
        });
        tileKids = [glyph];
      } else {
        glyph = makeNode(doc, 'span', { 'aria-hidden': 'true', text: '\u2026' });
        tileKids = [glyph];
      }
      if (anyNeeds) tileKids.push(makeNode(doc, 'span', { class: 'atrium-needs-pip', 'aria-hidden': 'true' }));
      var dots = makeNode(doc, 'span', { class: tileClass }, tileKids);
      var kids = [dots];
      var dotCls = getDotClass(anyActivity);
      if (dotCls) kids.push(makeNode(doc, 'span', { class: dotCls, 'aria-hidden': 'true' }));
      var openOvPop = popStack.find(function (p) { return p.kind === 'overflow'; });
      var ovAttrs = {
        type: 'button',
        class: 'atrium-cell',
        'data-at-key': 'overflow',
        'data-at-overflow': '1',
        'data-tip': label,
        'aria-label': label,
        'aria-haspopup': 'dialog',
        'aria-expanded': openOvPop ? 'true' : 'false',
        tabindex: rovingKey === 'overflow' ? '0' : '-1',
        onclick: function (ev) {
          ev.stopPropagation();
          toggleOverflowPopover(btn, ev.detail === 0);
        },
        onkeydown: function (ev) { handleBarKey(ev, btn, null); },
        oncontextmenu: function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          openOverflowContextMenu(btn);
        },
      };
      if (openOvPop && openOvPop.el && openOvPop.el.id) ovAttrs['aria-controls'] = openOvPop.el.id;
      var btn = makeNode(doc, 'button', ovAttrs, kids);
      bindWarm(btn);
      return btn;
    }

    function clearClickSuppression() {
      if (!clickSuppress) return;
      if (clickSuppress.timer) root.clearTimeout(clickSuppress.timer);
      doc.removeEventListener('click', clickSuppress.onClick, true);
      doc.removeEventListener('pointerdown', clickSuppress.onDown, true);
      doc.removeEventListener('pointerup', clickSuppress.onUp, true);
      doc.removeEventListener('pointercancel', clickSuppress.onCancel, true);
      clickSuppress = null;
    }

    function armClickSuppression(sourceBtn, sourceKey, pointerStillDown, pid) {
      clearClickSuppression();
      var s = { timer: 0, onClick: null, onDown: null, onUp: null, onCancel: null };
      function isSourceTarget(target) {
        if (!target) return false;
        if (sourceBtn && sourceBtn.isConnected && (sourceBtn === target || (sourceBtn.contains && sourceBtn.contains(target)))) return true;
        if (sourceKey && target.closest) {
          var match = target.closest('[data-at-key="' + sourceKey + '"]');
          if (match) return true;
        }
        return false;
      }
      function armExpiry() {
        if (s.timer) root.clearTimeout(s.timer);
        s.timer = root.setTimeout(clearClickSuppression, 80);
      }
      s.onClick = function (ce) {
        if (isSourceTarget(ce.target)) {
          ce.preventDefault();
          ce.stopPropagation();
        }
        clearClickSuppression();
      };
      s.onDown = function () {
        clearClickSuppression();
      };
      s.onUp = function (ue) {
        if (pid == null || ue.pointerId === pid) armExpiry();
      };
      s.onCancel = function (ce) {
        if (pid == null || ce.pointerId === pid) clearClickSuppression();
      };
      clickSuppress = s;
      doc.addEventListener('click', s.onClick, true);
      if (pointerStillDown) {
        doc.addEventListener('pointerup', s.onUp, true);
        doc.addEventListener('pointercancel', s.onCancel, true);
      } else {
        armExpiry();
      }
      root.setTimeout(function () {
        if (clickSuppress === s) doc.addEventListener('pointerdown', s.onDown, true);
      }, 0);
    }

    function removeEntry(entry, btn) {
      if (entry.kind === 'folder') return confirmDeleteFolder(entry.folder, btn);
      if (entry.kind === 'native') {
        var cal = calendarSetting();
        if (cal && cal.pinned) applyOps([{ op: 'native', id: cal.id, pinned: false, header: cal.header, mobile: cal.mobile }]);
        return;
      }
      unpinItem(entry.item.id, entry.kind === 'remote_item');
    }

    function bindTileInteractions(btn, entry, surface) {
      if (entry.kind !== 'native') bindWarm(btn);
      btn.addEventListener('pointerenter', function (ev) {
        if (ev && ev.pointerType === 'touch') return;
        hoveredTileEl = btn;
      });
      btn.addEventListener('pointerleave', function () {
        if (hoveredTileEl === btn) hoveredTileEl = null;
      });
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (arranging) {
          if (entry.kind === 'folder') {
            if (surface === 'overflow' && isCompactAtrium()) enterDrawerFolder(entry.folder.id, btn);
            else openFolderPopover(entry.folder.id, btn, ev.detail === 0);
          } else {
            openEntryMenu(entry, btn, true);
          }
          return;
        }
        if (entry.kind === 'folder') {
          if (surface === 'overflow' && isCompactAtrium()) enterDrawerFolder(entry.folder.id, btn);
          else toggleFolderPopover(entry.folder.id, btn, ev.detail === 0);
        } else {
          activateEntry(entry, btn);
        }
      });

      btn.addEventListener('contextmenu', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        openEntryMenu(entry, btn, false);
      });

      btn.addEventListener('keydown', function (ev) {
        if (handleArrangeKey(ev, btn, entry, surface)) return;
        if (surface === 'bar') handleBarKey(ev, btn, entry);
        else handleGridKey(ev, btn, entry);
      });

      btn.addEventListener('pointerdown', function (ev) {
        if (ev.button !== 0 && ev.pointerType === 'mouse') return;
        if (ev.target && ev.target.closest && ev.target.closest('.atrium-rm')) return;
        if (arranging) {
          if (entry.kind !== 'temp' && entryPerms(entry).canMove) {
            beginDragCandidate(ev, btn, entry, surface);
          }
          return;
        }
        startHold(ev, btn, entry);
      });
    }

    function startHold(ev, btn, entry) {
      cancelHold();
      var startX = ev.clientX;
      var startY = ev.clientY;
      var pid = ev.pointerId;
      var timer = root.setTimeout(function () {
        cancelHold();
        armClickSuppression(btn, entryKey(entry), true, pid);
        if (canMutateRole(curRole())) {
          setArranging(true);
          notifyLive('Arrange mode enabled.');
        } else {
          openEntryMenu(entry, btn, true);
        }
      }, HOLD_MS);
      var onMove = function (me) {
        if (me.pointerId !== pid) return;
        if (Math.hypot(me.clientX - startX, me.clientY - startY) > MOVE_PX) cancelHold();
      };
      var onDownExtra = function (de) {
        if (de.pointerId !== pid) cancelHold();
      };
      var onEnd = function () { cancelHold(); };
      activeHold = { timer: timer, pid: pid, onMove: onMove, onDownExtra: onDownExtra, onEnd: onEnd };
      doc.addEventListener('pointermove', onMove, true);
      doc.addEventListener('pointerdown', onDownExtra, true);
      doc.addEventListener('pointerup', onEnd, true);
      doc.addEventListener('pointercancel', onEnd, true);
      root.addEventListener('blur', onEnd);
    }

    function cancelHold() {
      if (!activeHold) return;
      root.clearTimeout(activeHold.timer);
      doc.removeEventListener('pointermove', activeHold.onMove, true);
      doc.removeEventListener('pointerdown', activeHold.onDownExtra, true);
      doc.removeEventListener('pointerup', activeHold.onEnd, true);
      doc.removeEventListener('pointercancel', activeHold.onEnd, true);
      root.removeEventListener('blur', activeHold.onEnd);
      activeHold = null;
    }

    // Task #440: a drag inside the tile's own container (the bar, or one popover grid) reorders live. A ghost follows
    // the pointer; the tile's own DOM slot is drawn as the gap; siblings slide between the slots measured when the drag
    // began, so the row never reflows under the pointer. Folder merge (middle half, DWELL_MS), dragging a folder child
    // onto the bar and drops into another container keep their earlier rules and drop line.
    function beginDragCandidate(ev, btn, entry, surface) {
      cancelDrag(false);
      if (liveHold) return;                  // the last drop still waits for the server and its picture stays put
      var pid = ev.pointerId;
      var startX = ev.clientX;
      var startY = ev.clientY;
      var moved = false;
      var captured = false;
      var finished = false;
      var dwellTimer = 0;
      var dwellTarget = null;
      var dropSpec = null;
      var live = null;

      function clearDwell() {
        if (dwellTimer) { root.clearTimeout(dwellTimer); dwellTimer = 0; }
        dwellTarget = null;
      }

      function hitTileAt(x, y) {
        if (!doc.elementFromPoint) return null;
        var el = doc.elementFromPoint(x, y);
        if (!el || !el.closest) return null;
        var cell = el.closest('.atrium-cell[data-at-key], .atrium-grid-cell[data-at-key]');
        if (!cell) return null;
        if (cell.getAttribute('data-at-key') === entryKey(entry)) return null;
        if (cell.getAttribute('data-at-overflow') === '1' || cell.getAttribute('data-at-temp') === '1') return null;
        return cell;
      }

      function readTargetRef(cell) {
        var nativeId = cell.getAttribute('data-at-native');
        if (nativeId) {
          var app = itemByKindAndId('native', nativeId);
          return app ? { kind: 'native', id: nativeId, item: app } : null;
        }
        var fid = cell.getAttribute('data-at-folder');
        if (fid) return { kind: 'folder', id: Number(fid), folder: folderById(Number(fid)) };
        var riid = cell.getAttribute('data-at-remote-item');
        if (riid) return { kind: 'remote_item', id: Number(riid), item: remoteItemById(Number(riid)) };
        var iid = cell.getAttribute('data-at-item');
        if (iid) return { kind: 'item', id: Number(iid), item: itemById(Number(iid)) };
        return null;
      }

      function unitOf(cell) {
        return surface === 'bar' ? cell : ((cell.closest && cell.closest('.atrium-grid-item')) || cell);
      }
      function nearBox(el, x, y, pad) {
        var r = el.getBoundingClientRect();
        return x >= r.left - pad && x <= r.right + pad && y >= r.top - pad && y <= r.bottom + pad;
      }
      function startLive() {
        var box = surface === 'bar' ? barEl : (btn.closest ? btn.closest('.atrium-grid') : null);
        if (!box || !box.contains(btn)) return null;
        var cells = Array.prototype.filter.call(
          box.querySelectorAll(surface === 'bar' ? '.atrium-cell[data-at-key]' : '.atrium-grid-cell[data-at-key]'),
          function (c) { return c.getAttribute('data-at-temp') !== '1' && c.getAttribute('data-at-overflow') !== '1'; }
        );
        var from = cells.indexOf(btn);
        if (from === -1) return null;
        var units = cells.map(unitOf);
        var slots = units.map(function (u) {
          var r = u.getBoundingClientRect();
          return { x: r.left, y: r.top, w: r.width, h: r.height };
        });
        var inFolderGrid = !!(box.closest && box.closest('.atrium-pop.is-folder'));
        var fp = inFolderGrid
          ? popStack.filter(function (p) { return p.kind === 'folder' || (p.kind === 'overflow' && p.data && p.data.folderId != null); }).slice(-1)[0]
          : null;
        var lv = {
          box: box, cells: cells, units: units, slots: slots, from: from, to: from,
          refs: cells.map(function (c) { return c === btn ? { kind: entry.kind, id: entry.id } : readTargetRef(c); }),
          tf: units.map(function () { return ''; }),
          movedAt: units.map(function () { return 0; }),
          destFolderId: fp ? fp.data.folderId : null,
          offX: startX - slots[from].x,
          offY: startY - slots[from].y,
          scale: curScale(),
          ghost: null,
          inner: null,
        };
        // The ghost is a copy of the tile with no ids, tab stops or data-at-* hooks, so no lookup ever finds it.
        var unit = units[from];
        var clone = unit.cloneNode(true);
        [clone].concat(Array.prototype.slice.call(clone.querySelectorAll('*'))).forEach(function (n) {
          for (var a = n.attributes.length - 1; a >= 0; a--) {
            var name = n.attributes[a].name;
            if (name === 'id' || name === 'tabindex' || name.indexOf('data-at-') === 0) n.removeAttribute(name);
          }
        });
        clone.classList.remove('is-dragging', 'is-drop-folder', 'is-kb-grabbed');
        var inner = makeNode(doc, 'div', { class: 'atrium-drag-ghost-inner' }, [clone]);
        inner.style.width = unit.offsetWidth + 'px';
        inner.style.height = unit.offsetHeight + 'px';
        inner.style.transformOrigin = (lv.offX / lv.scale) + 'px ' + (lv.offY / lv.scale) + 'px';
        var ghost = makeNode(doc, 'div', { class: 'atrium-drag-ghost', 'aria-hidden': 'true' }, [inner]);
        ghost.inert = true;
        (doc.body || doc.documentElement).appendChild(ghost);
        lv.ghost = ghost;
        lv.inner = inner;
        placeGhost(lv, startX, startY);
        units.forEach(function (u) { u.classList.add('is-live-shift'); });
        unit.classList.add('is-live-source');
        holdRender();
        (root.requestAnimationFrame || function (fn) { return root.setTimeout(fn, 16); })(function () {
          if (lv.ghost) inner.classList.add('is-lifted');
        });
        return lv;
      }
      function placeGhost(lv, x, y) {
        lv.ghost.style.transform = 'translate3d(' + Math.round(x - lv.offX) + 'px, ' + Math.round(y - lv.offY) + 'px, 0) scale(' + lv.scale + ')';
      }
      function applyLive(lv) {
        var order = [];
        for (var i = 0; i < lv.cells.length; i++) if (i !== lv.from) order.push(i);
        order.splice(lv.to, 0, lv.from);
        var now = Date.now();
        for (var pos = 0; pos < order.length; pos++) {
          var k = order[pos];
          var dx = (lv.slots[pos].x - lv.slots[k].x) / lv.scale;
          var dy = (lv.slots[pos].y - lv.slots[k].y) / lv.scale;
          var t = (dx || dy) ? 'translate3d(' + dx + 'px, ' + dy + 'px, 0)' : '';
          if (lv.tf[k] !== t) {
            lv.tf[k] = t;
            lv.units[k].style.transform = t;
            lv.movedAt[k] = now;
          }
        }
      }
      function setLiveTo(to) {
        if (!live || to === live.to) return;
        live.to = to;
        applyLive(live);
      }
      function liveSpec() {
        if (!live || live.to === live.from) return null;     // released here, nothing moves
        var rest = [];
        for (var i = 0; i < live.cells.length; i++) if (i !== live.from) rest.push(i);
        var after = live.to >= rest.length;
        var ref = live.refs[after ? rest[rest.length - 1] : rest[live.to]];
        return ref ? { action: 'reorder', destFolderId: live.destFolderId, ref: ref, after: after, live: true } : null;
      }
      function endLive(lv, spec, animate, foldEl) {
        live = null;
        var motion = !!animate && !reducedMotion();
        var keep = !!(spec && spec.live);              // a reorder in this container: the preview is the result
        var toFolder = !!(spec && (spec.action === 'into_folder' || spec.action === 'create_folder'));
        if (!keep) { lv.to = lv.from; applyLive(lv); }
        var clearUnits = function () {
          lv.units.forEach(function (u) { u.classList.remove('is-live-shift', 'is-live-source'); u.style.transform = ''; });
        };
        // The drop is sent once the ghost has landed, so the new revision and the repainted bar arrive together.
        // Until the answer, the DOM keeps this picture; a refusal slides the tiles home before the repaint.
        var commit = function () {
          if (!spec) return;
          holdRender();
          var pending = commitDrop(entry, spec, btn);
          if (!pending || typeof pending.then !== 'function') { clearUnits(); releaseRender(); return; }
          var settled = false;
          var settle = function (res) {
            if (settled) return;
            settled = true;
            liveRenderWanted = true;                   // repaint from whatever layout the server now holds
            if (!res && keep && motion && lv.units[lv.from].isConnected) {
              lv.units.forEach(function (u) { u.style.transform = ''; });
              root.setTimeout(function () { clearUnits(); releaseRender(); }, LIVE_MS + 20);
              return;
            }
            releaseRender();
          };
          pending.then(settle, function () { settle(null); });
          root.setTimeout(function () { settle(null); }, 8000);
        };
        var settleGhost = function () {
          if (lv.ghost) { lv.ghost.remove(); lv.ghost = null; }
          lv.units[lv.from].classList.remove('is-live-source');
          if (!keep) clearUnits();
          commit();
          releaseRender();                             // the drag's own hold
        };
        if (motion && lv.ghost) {
          var g = lv.ghost;
          var home = lv.slots[lv.from];
          g.classList.add('is-settling');
          lv.inner.classList.remove('is-lifted');
          if (toFolder && foldEl && foldEl.isConnected) {
            var fr = foldEl.getBoundingClientRect();
            g.style.opacity = '0';
            g.style.transform = 'translate3d(' + Math.round(fr.left + fr.width / 2 - home.w / 4) + 'px, '
              + Math.round(fr.top + fr.height / 2 - home.h / 4) + 'px, 0) scale(' + (lv.scale / 2) + ')';
          } else {
            var dest = keep ? lv.slots[lv.to] : home;
            g.style.transform = 'translate3d(' + Math.round(dest.x) + 'px, ' + Math.round(dest.y) + 'px, 0) scale(' + lv.scale + ')';
          }
          root.setTimeout(settleGhost, LIVE_MS + 20);
        } else {
          settleGhost();
        }
      }

      function onMove(me) {
        if (me.pointerId !== pid) return;
        if (!moved) {
          if (Math.hypot(me.clientX - startX, me.clientY - startY) < 6) return;
          moved = true;
          btn.classList.add('is-dragging');
          try {
            if (btn.setPointerCapture) {
              btn.setPointerCapture(pid);
              captured = true;
            }
          } catch (_e) { /* ignored */ }
          live = startLive();
        }
        var px = me.clientX;
        var py = me.clientY;
        if (live) {
          placeGhost(live, px, py);
          // The bar is one short row: a pointer drifting a little above or below it still aims along the bar.
          if (surface === 'bar' && nearBox(barEl, px, py, 28)) {
            var bb = barEl.getBoundingClientRect();
            py = Math.min(Math.max(py, bb.top + 2), bb.bottom - 2);
          }
          var under = doc.elementFromPoint ? doc.elementFromPoint(px, py) : null;
          if (under && live.units[live.from].contains(under)) {    // over its own gap: the preview stands
            clearDwell();
            clearDropIndicator();
            dropSpec = liveSpec();
            return;
          }
        }
        var target = hitTileAt(px, py);
        if (!target) {
          clearDwell();
          // Dragging a folder child outside onto #atrium-bar moves it back to top level.
          if (surface === 'folder' && barEl) {
            var br = barEl.getBoundingClientRect();
            if (px >= br.left && px <= br.right && py >= br.top && py <= br.bottom) {
              if (live) setLiveTo(live.from);
              dropSpec = { action: 'to_top' };
              var curatedCells = barEl.querySelectorAll('.atrium-cell:not([data-at-temp="1"]):not([data-at-overflow="1"])');
              var dropAnchor = curatedCells.length ? curatedCells[curatedCells.length - 1]
                : (barEl.querySelector('.atrium-cell[data-at-overflow="1"]') || barEl.querySelector('.atrium-cell'));
              showDropLine(dropAnchor || barEl, true);
              return;
            }
          }
          // A gap between tiles of its own container keeps the preview; leaving the container puts everything back.
          if (live && nearBox(live.box, px, py, 12)) {
            clearDropIndicator();
            dropSpec = liveSpec();
            return;
          }
          if (live) setLiveTo(live.from);
          dropSpec = null;
          clearDropIndicator();
          return;
        }
        var tRef = readTargetRef(target);
        if (!tRef) {
          clearDwell();
          if (live) setLiveTo(live.from);
          dropSpec = null;
          clearDropIndicator();
          return;
        }
        var ti = live ? live.cells.indexOf(target) : -1;
        // A tile that is still sliding is not a target yet, so a resting pointer never makes the row oscillate.
        if (ti !== -1 && Date.now() - live.movedAt[ti] < LIVE_MS + 20) return;
        var rect = target.getBoundingClientRect();
        var zone = classifyDragZone(px - rect.left, rect.width);
        var inFolderGrid = !!target.closest('.atrium-pop.is-folder');
        if (entry.kind === 'folder' && inFolderGrid) {
          clearDwell();
          clearDropIndicator();
          if (live) setLiveTo(live.from);
          dropSpec = null;
          return;
        }
        var allowFolderDrop = entry.item && !inFolderGrid && (
          (tRef.kind === 'folder' && (curRole() === 'owner' || !tRef.folder.locked)) ||
          (tRef.item && tRef.item.folder_id == null && entryPerms(entry).canCreateFolder && entryPerms(tRef).canMove)
        );
        if (zone === 'center' && allowFolderDrop) {
          if (dwellTarget !== target) {
            clearDwell();
            clearDropIndicator();
            dropSpec = ti !== -1 ? liveSpec() : null;  // until the dwell lands, a release keeps what is shown
            dwellTarget = target;
            dwellTimer = root.setTimeout(function () {
              dwellTimer = 0;
              if (!activeDrag || dwellTarget !== target) return;
              target.classList.add('is-drop-folder');
              dropSpec = tRef.kind === 'folder'
                ? { action: 'into_folder', folderId: tRef.id }
                : { action: 'create_folder', otherKind: tRef.kind, otherItemId: tRef.id };
            }, DWELL_MS);
          }
          return;
        }
        clearDwell();
        if (ti !== -1) {
          // Same container: the outer quarters (or halves, where no folder can form) open the gap before or after it.
          var before = allowFolderDrop ? zone === 'before' : (px - rect.left) < rect.width / 2;
          var tv = ti < live.from ? ti : ti - 1;
          setLiveTo(before ? tv : tv + 1);
          clearDropIndicator();
          dropSpec = liveSpec();
          return;
        }
        if (live) setLiveTo(live.from);
        var beforeTarget = zone === 'after' ? null : tRef;
        var activeFolderPop = inFolderGrid
          ? popStack.filter(function (p) { return p.kind === 'folder' || (p.kind === 'overflow' && p.data && p.data.folderId != null); }).slice(-1)[0]
          : null;
        dropSpec = {
          action: 'reorder',
          destFolderId: activeFolderPop ? activeFolderPop.data.folderId : null,
          ref: tRef,
          after: zone === 'after',
          beforeTarget: beforeTarget,
        };
        showDropLine(target, zone === 'after');
      }

      function onDragKeyDown(ke) {
        if (ke.key !== 'Escape') return;
        ke.preventDefault();
        ke.stopPropagation();
        if (typeof ke.stopImmediatePropagation === 'function') ke.stopImmediatePropagation();
        cancelDrag(true);
      }

      function finish(commit, pointerStillDown, animate) {
        if (finished) return;
        finished = true;
        doc.removeEventListener('pointermove', onMove, true);
        doc.removeEventListener('pointerup', onUp, true);
        doc.removeEventListener('pointercancel', onCancel, true);
        btn.removeEventListener('lostpointercapture', onCancel);
        root.removeEventListener('blur', onCancel);
        root.removeEventListener('keydown', onDragKeyDown, true);
        var foldEl = dwellTarget;
        clearDwell();
        clearDropIndicator();
        btn.classList.remove('is-dragging');
        if (btn.releasePointerCapture) {
          try {
            if (captured || (btn.hasPointerCapture && btn.hasPointerCapture(pid))) {
              btn.releasePointerCapture(pid);
            }
          } catch (_e) { /* ignored */ }
        }
        activeDrag = null;
        if (moved) armClickSuppression(btn, entryKey(entry), !!pointerStillDown, pid);
        var spec = commit && moved ? dropSpec : null;
        if (live) { endLive(live, spec, animate !== false, foldEl); return; }
        if (spec) commitDrop(entry, spec, btn);
      }

      function onUp(ue) { if (ue.pointerId === pid) finish(true, false, true); }
      function onCancel() { finish(false, false, true); }

      activeDrag = { cancel: function (stillDown, animate) { finish(false, stillDown !== false, !!animate); } };
      doc.addEventListener('pointermove', onMove, true);
      doc.addEventListener('pointerup', onUp, true);
      doc.addEventListener('pointercancel', onCancel, true);
      btn.addEventListener('lostpointercapture', onCancel);
      root.addEventListener('blur', onCancel);
      root.addEventListener('keydown', onDragKeyDown, true);
    }

    function cancelDrag(announceCancel) {
      if (!activeDrag) return;
      activeDrag.cancel(true, !!announceCancel);    // Esc slides the tiles home; other cancels clear at once
      if (announceCancel) notifyLive('Move canceled.');
    }

    function computeBeforeRef(containerEntries, draggedKey, targetRef, after) {
      var list = containerEntries.filter(function (e) { return !(e.kind === draggedKey.kind && e.id === draggedKey.id); });
      var idx = -1;
      for (var i = 0; i < list.length; i++) {
        if (list[i].kind === targetRef.kind && list[i].id === targetRef.id) { idx = i; break; }
      }
      if (idx === -1) return null;
      var ins = after ? idx + 1 : idx;
      if (ins >= list.length) return null;
      return { kind: list[ins].kind, id: list[ins].id };
    }

    function commitDrop(entry, spec, anchorBtn) {
      if (!layout) return null;
      if (spec.action === 'to_top') {
        return applyOps([{ op: 'move', target: { kind: entry.kind, id: entry.id }, folder_id: null, before: null }]);
      }
      if (spec.action === 'into_folder') {
        return applyOps([{ op: 'move', target: { kind: entry.kind, id: entry.id }, folder_id: spec.folderId, before: null }]);
      }
      if (spec.action === 'create_folder') {
        var tempId = 'new-folder-1';
        var otherKind = spec.otherKind || 'item';
        var other = itemByKindAndId(otherKind, spec.otherItemId);
        if (!other) return null;
        return applyOps([
          { op: 'folder_create', name: 'New folder', before: { kind: otherKind, id: other.id }, temp_id: tempId },
          { op: 'move', target: { kind: otherKind, id: other.id }, folder_id: tempId, before: null },
          { op: 'move', target: { kind: entry.kind, id: entry.id }, folder_id: tempId, before: null },
        ], {
          onSuccess: function (res) {
            var created = null;
            for (var i = 0; i < res.folders.length; i++) {
              var f = res.folders[i];
              if (folderHasEntry(f, otherKind, other.id) && folderHasEntry(f, entry.kind, entry.id)) { created = f; break; }
            }
            if (created) {
              var fKey = 'folder:' + created.id;
              openRenameDialog(created, queryFocusByKey(fKey) || anchorBtn, fKey);
            }
          },
        });
      }
      if (spec.action === 'reorder') {
        var destFid = spec.destFolderId;
        var entries = destFid == null
          ? layout.order.slice()
          : folderEntriesOf(folderById(destFid));
        var beforeRef = computeBeforeRef(entries, { kind: entry.kind, id: entry.id }, spec.ref, spec.after);
        return applyOps([{ op: 'move', target: { kind: entry.kind, id: entry.id }, folder_id: destFid, before: beforeRef }]);
      }
      return null;
    }

    function handleBarKey(ev, btn, entry) {
      if (ev.isComposing) return;
      var k = ev.key;
      if ((ev.shiftKey && k === 'F10') || k === 'ContextMenu') {
        ev.preventDefault();
        if (entry) openEntryMenu(entry, btn, true);
        else openOverflowContextMenu(btn);
        return;
      }
      if (k === 'ArrowLeft' || k === 'ArrowRight' || k === 'Home' || k === 'End') {
        ev.preventDefault();
        moveInRow(btn, k);
        return;
      }
    }

    function handleArrangeKey(ev, btn, entry, surface) {
      if (!arranging || ev.isComposing || ev.keyCode === 229 || ev.ctrlKey || ev.metaKey || ev.altKey) return false;
      var key = ev.key;
      var grabbed = kbGrab && kbGrab.kind === entry.kind && kbGrab.id === entry.id;
      if (grabbed && /^Arrow(Left|Right|Up|Down)$/.test(key)) {
        ev.preventDefault();
        var grid = btn.closest('.atrium-grid');
        var width = grid ? root.getComputedStyle(grid).gridTemplateColumns.split(' ').length : 1;
        stepKbGrab(key === 'ArrowLeft' ? -1 : key === 'ArrowRight' ? 1 : key === 'ArrowUp' ? -width : width);
        return true;
      }
      // Preserve Enter to open ordinary folders and the existing menu shortcuts.
      if (key !== ' ' && !(key === 'Enter' && (grabbed || entry.kind === 'native'))) return false;
      if (entry.kind === 'temp' || !entryPerms(entry).canMove) return false;
      ev.preventDefault();
      if (ev.repeat) return true;
      if (grabbed) {
        commitKbGrab();
      } else {
        var fid = surface === 'folder' ? entry.item.folder_id : null;
        var idx = grabEntries(fid).findIndex(function (e) { return e.kind === entry.kind && e.id === entry.id; });
        if (idx < 0) return true;
        kbGrab = { kind: entry.kind, id: entry.id, folderId: fid, targetIdx: idx };
        render();
        notifyLive('Grabbed ' + entryTitle(entry) + '. Use arrows to move, Enter to drop, Escape to cancel.');
      }
      return true;
    }

    function grabEntries(fid) {
      return fid == null ? visibleCuratedEntries() : folderEntriesOf(folderById(fid));
    }

    function handleGridKey(ev, btn, entry) {
      if (ev.isComposing) return;
      if ((ev.shiftKey && ev.key === 'F10') || ev.key === 'ContextMenu') {
        ev.preventDefault();
        openEntryMenu(entry, btn, true);
      }
    }

    function topEntryIndex(kind, id) {
      var list = visibleCuratedEntries();
      for (var i = 0; i < list.length; i++) if (list[i].kind === kind && list[i].id === id) return i;
      return 0;
    }

    function stepKbGrab(delta) {
      if (!kbGrab || !layout) return;
      var list = grabEntries(kbGrab.folderId);
      var cur = kbGrab.targetIdx;
      var next = Math.max(0, Math.min(list.length - 1, cur + delta));
      if (next === cur) return;
      kbGrab.targetIdx = next;
      notifyLive('Position ' + (next + 1) + ' of ' + list.length + '. Press Enter to save or Escape to cancel.');
    }

    function commitKbGrab() {
      var g = kbGrab;
      kbGrab = null;
      if (!g || !layout) { render(); return; }
      var list = grabEntries(g.folderId);
      var filtered = list.filter(function (e) { return !(e.kind === g.kind && e.id === g.id); });
      var beforeRef = g.targetIdx < filtered.length ? { kind: filtered[g.targetIdx].kind, id: filtered[g.targetIdx].id } : null;
      applyOps([{ op: 'move', target: { kind: g.kind, id: g.id }, folder_id: g.folderId, before: beforeRef }], {
        onSuccess: function () { notifyLive('Order updated.'); },
      });
      render();
    }

    function cancelRemoteLaunch(shouldRender) {
      remoteLaunchSeq += 1;
      if (!activeRemoteLaunch) return;
      var cur = activeRemoteLaunch;
      cur.cancelled = true;
      cur.reconnecting = false;
      activeRemoteLaunch = null;
      pruneOrgConnectSpin();
      if (shouldRender !== false) render();
    }

    function onModalScrimBlock(ev) {
      ev.preventDefault();
      ev.stopPropagation();
    }
    function onModalFocusIn(ev) {
      var top = popStack.length ? popStack[popStack.length - 1] : null;
      if (!top || top.kind !== 'fallback' || !top.el || !top.el.isConnected) return;
      if (top.el.contains(ev.target)) return;
      var list = popoverFocusables(top.el);
      if (list.length) list[0].focus({ preventScroll: true });
      else if (typeof top.el.focus === 'function') top.el.focus({ preventScroll: true });
    }
    function restoreModalInert() {
      for (var i = 0; i < modalInertSaved.length; i++) {
        var rec = modalInertSaved[i];
        if (!rec || !rec.el) continue;
        rec.el.inert = rec.inert;
        if (rec.ariaHidden == null) rec.el.removeAttribute('aria-hidden');
        else rec.el.setAttribute('aria-hidden', rec.ariaHidden);
      }
      modalInertSaved = [];
    }
    function saveAndInert(el, seen) {
      if (!el || seen.has(el)) return;
      seen.add(el);
      modalInertSaved.push({
        el: el,
        inert: !!el.inert,
        ariaHidden: el.getAttribute ? el.getAttribute('aria-hidden') : null,
      });
      el.inert = true;
      if (el.setAttribute) el.setAttribute('aria-hidden', 'true');
    }
    function syncModalFallbackIsolation() {
      restoreModalInert();
      var top = popStack.length ? popStack[popStack.length - 1] : null;
      var topFallback = (top && top.kind === 'fallback' && top.el && top.el.isConnected) ? top : null;
      if (!topFallback) {
        if (modalScrimEl) { modalScrimEl.remove(); modalScrimEl = null; }
        if (modalFocusBound) {
          doc.removeEventListener('focusin', onModalFocusIn, true);
          modalFocusBound = false;
        }
        return;
      }
      if (!modalScrimEl) {
        modalScrimEl = makeNode(doc, 'div', {
          class: 'atrium-modal-scrim',
          'aria-hidden': 'true',
        });
        ['pointerdown', 'mousedown', 'touchstart', 'click'].forEach(function (evName) {
          modalScrimEl.addEventListener(evName, onModalScrimBlock, true);
          modalScrimEl.addEventListener(evName, onModalScrimBlock, false);
        });
      }
      var hostEl = topFallback.el.parentNode || stageHost();
      if (hostEl && (modalScrimEl.parentNode !== hostEl || modalScrimEl.nextSibling !== topFallback.el)) {
        hostEl.insertBefore(modalScrimEl, topFallback.el);
      }
      var seen = new Set();
      for (var i = 0; i < popStack.length - 1; i++) {
        if (popStack[i] && popStack[i].el) saveAndInert(popStack[i].el, seen);
      }
      if (scrimEl) saveAndInert(scrimEl, seen);
      if (barEl) saveAndInert(barEl, seen);
      if (hostEl && hostEl.children) {
        for (var c = 0; c < hostEl.children.length; c++) {
          var ch = hostEl.children[c];
          if (ch === topFallback.el || ch === modalScrimEl || ch === liveEl) continue;
          if (ch.contains && (ch.contains(topFallback.el) || (liveEl && ch.contains(liveEl)))) continue;
          saveAndInert(ch, seen);
        }
      }
      if (!modalFocusBound) {
        doc.addEventListener('focusin', onModalFocusIn, true);
        modalFocusBound = true;
      }
    }

    function remoteFallbackCopy(reason, orgName, errInfo) {
      var oName = orgName || 'this joined org';
      if (reason === 'missing' || reason === 'no_widget' || reason === 'no_message' || reason === 'widget_bundle_unavailable') {
        return {
          title: 'Widget unavailable',
          desc: 'This widget could not be found or you no longer have access to it in ' + oName + '. Its Atrium pin was kept.',
          canJump: false,
        };
      }
      if (reason === 'ended') {
        return {
          title: 'Widget ended',
          desc: 'This live widget has ended in ' + oName + '.',
          canJump: true,
        };
      }
      if (reason === 'locked') {
        return {
          title: 'Sign-in locked',
          desc: 'Saved quick sign-in for ' + oName + " couldn\u2019t be unlocked on this server. Open Joined orgs to sign in again.",
          canJump: false,
        };
      }
      if (reason === 'expired' || reason === 'unauthorized') {
        return {
          title: 'Sign-in expired',
          desc: 'Your session for ' + oName + ' has signed out or expired. Open Joined orgs to sign in again.',
          canJump: false,
        };
      }
      if (reason === 'revoked') {
        return {
          title: 'Access revoked',
          desc: 'Your access to ' + oName + ' was revoked or ended. Open Joined orgs to check your connection.',
          canJump: false,
        };
      }
      if (reason === 'not_supported') {
        return {
          title: 'Widgets unsupported',
          desc: oName + ' runs an older Lyra release without widgets.',
          canJump: false,
        };
      }
      if (reason === 'missing_org') {
        return {
          title: 'Joined org removed',
          desc: 'This joined org is no longer saved. Open Joined orgs to manage your connections.',
          canJump: false,
        };
      }
      return {
        title: "Couldn\u2019t reach " + oName,
        desc: (errInfo && errInfo.message) || ("The remote server didn\u2019t respond in time. Check your connection in Joined orgs."),
        canJump: false,
      };
    }

    function openRemoteFallbackDialog(it, errInfo, anchor, focusKey) {
      if (!it || !isOwnerRole()) return;
      var orgId = Number(it.saved_guest_org_id);
      var orgName = remoteOrgDisplayName(it);
      var reason = (errInfo && errInfo.reason) || 'unreachable';
      var copy = remoteFallbackCopy(reason, orgName, errInfo);
      var titleId = 'atrium-fallback-title';
      var descId = 'atrium-fallback-desc';
      var openBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'primary ctl-face',
        'data-at-pop-act': 'rf-open-orgs',
        text: 'Open Joined Orgs',
        onclick: function (ev) {
          ev.stopPropagation();
          closePopovers(false);
          ensureFederationReady().then(function (fed) {
            if (fed && typeof fed.openJoinedOrgs === 'function') fed.openJoinedOrgs(orgId);
          });
        },
      });
      var jumpBtn = copy.canJump ? makeNode(doc, 'button', {
        type: 'button',
        class: 'quiet ctl-face',
        'data-at-pop-act': 'rf-jump',
        text: 'Go to original',
        onclick: function (ev) {
          ev.stopPropagation();
          closePopovers(false);
          ensureFederationReady().then(function (fed) {
            if (fed && typeof fed.openRemoteConv === 'function') {
              fed.openRemoteConv(orgId, it.remote_conv_id, { focusMessageId: it.remote_message_id, activateChats: true });
            }
          });
        },
      }) : null;
      var cancelBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'quiet ctl-face',
        'data-at-pop-act': 'rf-cancel',
        text: 'Cancel',
        onclick: function (ev) {
          ev.stopPropagation();
          closeTopPopover(true);
        },
      });
      var form = makeNode(doc, 'div', { class: 'atrium-picker-form' }, [
        makeNode(doc, 'div', { id: titleId, class: 'atrium-pop-title', text: copy.title }),
        makeNode(doc, 'div', { class: 'atrium-picker-body' }, [
          makeNode(doc, 'p', { id: descId, class: 'atrium-confirm-desc', text: copy.desc }),
        ]),
        makeNode(doc, 'div', { class: 'atrium-picker-foot' }, [
          jumpBtn,
          makeNode(doc, 'span', { class: 'atrium-spacer' }),
          cancelBtn,
          openBtn,
        ]),
      ]);
      var pop = makeNode(doc, 'div', {
        class: 'atrium-pop is-picker is-remote-fallback',
        role: 'alertdialog',
        'aria-modal': 'true',
        'aria-labelledby': titleId,
        'aria-describedby': descId,
      }, [form]);
      pushPopover('fallback', pop, anchor, { remoteItemId: it.id, orgId: orgId }, ['menu', 'picker', 'rename', 'confirm', 'fallback'], focusKey || ('remote_item:' + it.id));
      openBtn.focus({ preventScroll: true });
    }

    function launchConnectedRemoteItem(it, anchorBtn, mode, launchToken) {
      if (!isOwnerRole()) return;
      var fed = fedMod;
      var orgId = Number(it.saved_guest_org_id);
      var convId = Number(it.remote_conv_id);
      var rmid = Number(it.remote_message_id);
      var rtKey = runtimeKeyOfItem(it);
      var isStale = function () {
        return !isRemoteLaunchValid(launchToken);
      };
      if (isStale()) return;
      var clearTok = function () {
        if (launchToken && activeRemoteLaunch === launchToken) {
          activeRemoteLaunch = null;
          pruneOrgConnectSpin();
        }
      };
      if (!fed || typeof fed.getWidgetEnv !== 'function') {
        clearTok();
        render();
        openRemoteFallbackDialog(it, { reason: 'unreachable' }, queryFocusByKey('remote_item:' + it.id) || anchorBtn, 'remote_item:' + it.id);
        return;
      }
      if (mode === 'jump') {
        clearTok();
        closePopovers(false);
        if (typeof fed.openRemoteConv === 'function') {
          fed.openRemoteConv(orgId, convId, { focusMessageId: rmid, activateChats: true });
        }
        return;
      }
      var env = fed.getWidgetEnv(orgId, convId);
      if (!env) {
        clearTok();
        render();
        openRemoteFallbackDialog(it, { reason: 'expired' }, queryFocusByKey('remote_item:' + it.id) || anchorBtn, 'remote_item:' + it.id);
        return;
      }
      if (env.supported === false) {
        clearTok();
        render();
        openRemoteFallbackDialog(it, { reason: 'not_supported' }, queryFocusByKey('remote_item:' + it.id) || anchorBtn, 'remote_item:' + it.id);
        return;
      }
      ensureWidgetsReady().then(function (w) {
        if (!w || isStale()) {
          clearTok();
          render();
          return;
        }
        w.openRuntime(rtKey, {
          remote: true,
          orgId: orgId,
          convId: convId,
          env: env,
          title: itemLabel(it),
          triggerEl: anchorBtn,
          focus: true,
          isCancelled: isStale,
          onChooserFreed: function () {
            if (remoteLaunchSeq !== launchToken.seq || curGen() !== launchToken.gen || curSessionGen() !== launchToken.sessGen || !isOwnerRole()) return;
            var freshIt = remoteItemById(it.id);
            if (!freshIt || Number(freshIt.saved_guest_org_id) !== orgId || Number(freshIt.remote_conv_id) !== convId || Number(freshIt.remote_message_id) !== rmid) return;
            activateRemoteItem(freshIt, queryFocusByKey('remote_item:' + freshIt.id) || anchorBtn, mode);
          },
          onChooserCancel: function () {
            if (remoteLaunchSeq === launchToken.seq) remoteLaunchSeq += 1;
          },
        }).then(function (res) {
          if (isStale()) {
            if (res && res.ok && !res.reused && !res.promoted && res.key && typeof w.closeRuntime === 'function') {
              w.closeRuntime(res.key, { silent: true });
            }
            return;
          }
          var wasReconn = !!(launchToken && launchToken.wasReconnect);
          var liveIt = remoteItemById(it.id) || it;
          clearTok();
          if (res && res.ok) {
            remoteUnavailable.delete(String(orgId) + ':' + String(rmid));
            closePopovers(false);
            render();
            if (res.key && typeof w.focusRuntime === 'function') {
              w.focusRuntime(res.key, { focus: true });
            }
            if (wasReconn) notifyLive(itemLabel(liveIt) + ' opened.');
            return;
          }
          if (res && (res.chooser || res.reason === 'launching' || res.reason === 'cancelled')) {
            render();
            return;
          }
          var reason = (res && res.reason) || 'error';
          if (reason === 'revoked' || reason === 'ended') {
            remoteUnavailable.set(String(orgId) + ':' + String(rmid), {
              reason: reason === 'ended' ? 'ended' : 'missing',
              orgId: orgId,
            });
            render();
            openRemoteFallbackDialog(liveIt, { reason: reason === 'ended' ? 'ended' : 'missing' }, queryFocusByKey('remote_item:' + liveIt.id) || anchorBtn, 'remote_item:' + liveIt.id);
            notifyLive(reason === 'ended' ? (itemLabel(liveIt) + ' has ended.') : (itemLabel(liveIt) + ' is unavailable.'));
            return;
          }
          render();
          openRemoteFallbackDialog(liveIt, { reason: reason === 'unauthorized' ? 'expired' : 'unreachable' }, queryFocusByKey('remote_item:' + liveIt.id) || anchorBtn, 'remote_item:' + liveIt.id);
        }).catch(function () {
          clearTok();
          render();
        });
      }).catch(function () {
        clearTok();
        render();
      });
    }

    function activateRemoteItem(it, anchorBtn, mode) {
      if (!it || !isOwnerRole()) return;
      var effMode = mode === 'jump' ? 'jump' : 'launch';
      if (activeRemoteLaunch && isRemoteLaunchValid(activeRemoteLaunch) && activeRemoteLaunch.remoteItemId === it.id && activeRemoteLaunch.mode === effMode) {
        return; // idempotent repeated tap on the same remote widget
      }
      cancelRemoteLaunch(false);
      var vis = remoteVisualState(it);
      var fed = fedMod;
      var seq = ++remoteLaunchSeq;
      var tok = {
        seq: seq,
        gen: curGen(),
        sessGen: curSessionGen(),
        remoteItemId: it.id,
        orgId: Number(it.saved_guest_org_id),
        convId: Number(it.remote_conv_id),
        mid: Number(it.remote_message_id),
        mode: effMode,
        reconnecting: false,
        wasReconnect: false,
        cancelled: false,
      };
      activeRemoteLaunch = tok;
      if (vis.state === 'connected' && fed && typeof fed.getWidgetEnv === 'function') {
        launchConnectedRemoteItem(it, anchorBtn, effMode, tok);
        return;
      }
      tok.reconnecting = true;
      tok.wasReconnect = true;
      ensureOrgConnectSpin(tok.orgId);
      render();
      notifyLive('Reconnecting to ' + vis.orgName + '\u2026');
      ensureFederationReady().then(function (f) {
        if (!isRemoteLaunchValid(tok)) return;
        if (!f || typeof f.silentReconnectOrg !== 'function') {
          var missIt = remoteItemById(tok.remoteItemId) || it;
          tok.reconnecting = false;
          activeRemoteLaunch = null;
          pruneOrgConnectSpin();
          render();
          openRemoteFallbackDialog(missIt, { reason: 'unreachable' }, queryFocusByKey('remote_item:' + missIt.id) || anchorBtn, 'remote_item:' + missIt.id);
          return;
        }
        return f.silentReconnectOrg(tok.orgId, { timeoutMs: REMOTE_RECONNECT_TIMEOUT_MS }).then(function (res) {
          if (!isRemoteLaunchValid(tok)) return;
          var liveIt = remoteItemById(tok.remoteItemId);
          if (!res || !res.ok) {
            tok.reconnecting = false;
            activeRemoteLaunch = null;
            pruneOrgConnectSpin();
            render();
            openRemoteFallbackDialog(liveIt, res || { reason: 'unreachable' }, queryFocusByKey('remote_item:' + liveIt.id) || anchorBtn, 'remote_item:' + liveIt.id);
            notifyLive('Could not reconnect to ' + vis.orgName + '.');
            return;
          }
          tok.reconnecting = false;
          pruneOrgConnectSpin();
          remoteUnavailable.delete(String(tok.orgId) + ':' + String(tok.mid));
          launchConnectedRemoteItem(liveIt, queryFocusByKey('remote_item:' + liveIt.id) || anchorBtn, effMode, tok);
        });
      }).catch(function () {
        if (isRemoteLaunchValid(tok)) {
          tok.reconnecting = false;
          activeRemoteLaunch = null;
          pruneOrgConnectSpin();
          render();
          var liveIt = remoteItemById(tok.remoteItemId);
          if (liveIt) openRemoteFallbackDialog(liveIt, { reason: 'unreachable' }, queryFocusByKey('remote_item:' + liveIt.id) || anchorBtn, 'remote_item:' + liveIt.id);
        }
      });
    }

    function activateEntry(entry, anchorBtn) {
      if (entry.kind === 'native') {
        closePopovers(false);
        if (isOwnerRole()) host.openCalendar();
        return;
      }
      if (entry.kind === 'remote_item') {
        activateRemoteItem(entry.item, anchorBtn, 'launch');
        return;
      }
      cancelRemoteLaunch(false);
      if (entry.kind === 'temp') {
        closePopovers(false);
        if (entry.rt.remote) {
          if (!isOwnerRole()) return;
          ensureWidgetsReady().then(function (w) {
            if (!w) return;
            if (entry.rt.minimized) w.restoreRuntime(entry.rt.key, { focus: true });
            else w.focusRuntime(entry.rt.key, { focus: true });
          }).catch(function () {});
          return;
        }
        ensureWidgetsReady().then(function (w) {
          if (w) w.openRuntime(entry.rt.mid, { convId: entry.rt.convId, title: entry.rt.title, triggerEl: anchorBtn, focus: true });
        }).catch(function () {});
        return;
      }
      var it = entry.item;
      if (!it || it.hidden) {
        host.toast && host.toast('This widget is in a chat you cannot access.', 'bad');
        return;
      }
      if (it.widget && it.widget.ended) {
        closePopovers(false);
        if (typeof host.jump === 'function') host.jump(it.widget_message_id, it.conversation_id);
        return;
      }
      closePopovers(false);
      ensureWidgetsReady().then(function (w) {
        if (!w) return;
        w.openRuntime(it.widget_message_id, {
          convId: it.conversation_id,
          title: itemLabel(it),
          triggerEl: anchorBtn,
          focus: true,
        });
      }).catch(function () {});
    }

    function isFocusableVisible(el) {
      if (!el || el.disabled || el.hidden) return false;
      if (el.closest && el.closest('[hidden]')) return false;
      if (typeof el.getClientRects === 'function' && el.getClientRects().length === 0) return false;
      return true;
    }

    function popoverFocusables(pop) {
      if (!pop || !pop.querySelectorAll) return [];
      var sel = 'button:not([disabled]):not([tabindex="-1"]), input:not([disabled]):not([tabindex="-1"]), select:not([disabled]):not([tabindex="-1"]), textarea:not([disabled]):not([tabindex="-1"]), a[href]:not([tabindex="-1"]), [tabindex]:not([tabindex="-1"])';
      return Array.prototype.slice.call(pop.querySelectorAll(sel)).filter(isFocusableVisible);
    }

    function focusPopoverControl(pop, el) {
      if (!el || typeof el.focus !== 'function') return;
      el.focus({ preventScroll: true });
      if (!pop || typeof pop.getBoundingClientRect !== 'function' || typeof el.getBoundingClientRect !== 'function') return;
      var maxScroll = (pop.scrollHeight || 0) - (pop.clientHeight || 0);
      if (maxScroll <= 1) return;
      var pr = pop.getBoundingClientRect();
      var er = el.getBoundingClientRect();
      if (!(pr.height > 0 && er.height > 0)) return;
      var head = pop.querySelector ? pop.querySelector('.atrium-pop-head') : null;
      var inHeader = !!(head && (head === el || (head.contains && head.contains(el))));
      var stickyBottom = null;
      if (head && !inHeader && root.getComputedStyle) {
        var hPos = root.getComputedStyle(head).position;
        if (hPos === 'sticky' || hPos === 'fixed') stickyBottom = head.getBoundingClientRect().bottom;
      }
      var curTop = pop.scrollTop || 0;
      var nextTop = computePopoverScrollTop(curTop, maxScroll, pr.top, pr.bottom, er.top, er.bottom, stickyBottom, inHeader, 8);
      if (nextTop !== curTop) pop.scrollTop = nextTop;
    }

    function onPopoverKeyDown(ev) {
      if (!popStack.length) { syncPopoverKeyListener(); return; }
      if (!ev || ev.isComposing || ev.keyCode === 229 || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      var top = popStack[popStack.length - 1];
      var pop = top && top.el;
      if (!pop || !pop.isConnected) return;
      if (doc.querySelector && doc.querySelector('dialog.lw-chooser-dlg[open]')) return;
      var key = ev.key;
      if (key === 'Tab') {
        ev.preventDefault();
        ev.stopPropagation();
        var list = popoverFocusables(pop);
        if (!list.length) {
          if (typeof pop.focus === 'function') pop.focus({ preventScroll: true });
          return;
        }
        var cur = list.indexOf(doc.activeElement);
        var next = cur === -1
          ? (ev.shiftKey ? list.length - 1 : 0)
          : (cur + (ev.shiftKey ? list.length - 1 : 1)) % list.length;
        focusPopoverControl(pop, list[next]);
        return;
      }
      if (top.kind !== 'overflow' && top.kind !== 'folder') return;
      if (ev.shiftKey) return;
      var active = doc.activeElement;
      if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable)) return;
      if (key !== 'ArrowDown' && key !== 'ArrowUp' && key !== 'ArrowLeft' && key !== 'ArrowRight' && key !== 'Home' && key !== 'End') return;
      if (kbGrab && active && active.classList.contains('is-kb-grabbed')) return;
      var headBtns = Array.prototype.slice.call(pop.querySelectorAll('.atrium-pop-head button')).filter(isFocusableVisible);
      var gridBtns = Array.prototype.slice.call(pop.querySelectorAll('.atrium-grid-cell')).filter(isFocusableVisible);
      var emptyBtns = Array.prototype.slice.call(pop.querySelectorAll('.atrium-empty-list button')).filter(isFocusableVisible);
      var all = headBtns.concat(gridBtns, emptyBtns);
      if (!all.length) return;
      var curIdx = all.indexOf(active);
      var gIdx = gridBtns.indexOf(active);
      var inFirstRow = gIdx === 0;
      if (gIdx > 0 && typeof active.getBoundingClientRect === 'function' && typeof gridBtns[0].getBoundingClientRect === 'function') {
        var r0 = gridBtns[0].getBoundingClientRect();
        var rc = active.getBoundingClientRect();
        inFirstRow = r0.height > 0 && rc.height > 0 && Math.abs(rc.top - r0.top) <= 4;
      }
      var targetIdx = resolvePopoverNavIndex(key, curIdx, headBtns.length, gridBtns.length, emptyBtns.length, inFirstRow);
      if (targetIdx >= 0 && all[targetIdx]) {
        ev.preventDefault();
        ev.stopPropagation();
        focusPopoverControl(pop, all[targetIdx]);
      }
    }

    function syncPopoverKeyListener() {
      if (popStack.length > 0 && !popKeyBound) {
        if (root && typeof root.addEventListener === 'function') {
          root.addEventListener('keydown', onPopoverKeyDown, true);
          popKeyBound = true;
        }
      } else if (popStack.length === 0 && popKeyBound) {
        if (root && typeof root.removeEventListener === 'function') {
          root.removeEventListener('keydown', onPopoverKeyDown, true);
        }
        popKeyBound = false;
      }
    }

    function closeTopPopover(restoreFocus) {
      if (!popStack.length) return false;
      var top = popStack.pop();
      if (top.kind === 'picker') activePickerHooks = null;
      if (top.kind === 'overflow' || top.kind === 'folder') cancelRemoteLaunch(false);
      if (top.data) top.data.lockedMinH = 0;
      if (top.el) {
        top.el.style.minHeight = '';
        top.el.remove();
      }
      syncScrim();
      if (popStack.length === 0) doc.removeEventListener('pointerdown', onOutsidePointer, true);
      syncPopoverKeyListener();
      syncModalFallbackIsolation();
      syncSheetScrollLock();
      if (top.kind === 'folder' || top.kind === 'overflow') render();
      else syncExpandedAttrs();
      if (restoreFocus) focusResolved(top.returnFocusSpec);
      return true;
    }

    function closePopovers(restoreFocus) {
      var retSpec = popStack.length ? popStack[0].returnFocusSpec : null;
      // On phones and small tablets the bar is one button with no icons, so arrange mode would go on unseen once the
      // sheet is closed. The wait lets a resize or a dialog put the sheet back first.
      if (arranging && popStack.some(function (p) { return p.kind === 'overflow' || p.kind === 'folder'; })) {
        root.setTimeout(function () {
          var icons = barEl && barEl.querySelector('.atrium-cell:not([data-at-overflow])');
          if (arranging && !activeDrag && !popStack.length && !icons) setArranging(false);
        }, 0);
      }
      activePickerHooks = null;
      cancelRemoteLaunch(false);
      while (popStack.length) {
        var p = popStack.pop();
        if (p.data) p.data.lockedMinH = 0;
        if (p.el) {
          p.el.style.minHeight = '';
          p.el.remove();
        }
      }
      syncScrim();
      doc.removeEventListener('pointerdown', onOutsidePointer, true);
      syncPopoverKeyListener();
      syncModalFallbackIsolation();
      syncSheetScrollLock();
      syncExpandedAttrs();
      if (restoreFocus && retSpec) focusResolved(retSpec);
    }

    function onOutsidePointer(ev) {
      if (!popStack.length) return;
      var t = ev.target;
      var top = popStack[popStack.length - 1];
      if (top && top.kind === 'fallback') {
        if (!top.el || !top.el.contains(t)) {
          ev.preventDefault();
          ev.stopPropagation();
        }
        return;
      }
      if (t && t.closest && (t.closest('.atrium-pop') || t.closest('.atrium-bar') || t.closest('dialog.lw-chooser-dlg'))) return;
      // The scrim closes on its own click. Removing it here would let a tap go on to whatever lies below it.
      if (t && t === scrimEl) return;
      closePopovers(false);
    }

    function syncScrim() {
      var first = popStack[0] || lineCard;
      var need = !!first && isSheetPopover();
      if (need) {
        var hostEl = stageHost();
        var firstPop = first.el;
        if (!scrimEl) {
          scrimEl = makeNode(doc, 'div', {
            class: 'atrium-scrim',
            'aria-hidden': 'true',
            onclick: function () {
              if (lineCard) { lineClose(true); return; }
              closePopovers(true);
              setArranging(false);
            },
          });
        }
        if (firstPop && firstPop.parentNode === hostEl) {
          if (scrimEl.parentNode !== hostEl || scrimEl.nextSibling !== firstPop) {
            hostEl.insertBefore(scrimEl, firstPop);
          }
        } else if (scrimEl.parentNode !== hostEl) {
          hostEl.appendChild(scrimEl);
        }
      } else if (scrimEl) {
        scrimEl.remove();
        scrimEl = null;
      }
    }

    function isSheetPopover() {
      return isPhone() || !!(root.matchMedia && root.matchMedia('(pointer: coarse) and (max-height: 500px)').matches);
    }

    function visualBounds() {
      var vv = root.visualViewport;
      if (vv && Math.abs((vv.scale || 1) - 1) < 0.01) {
        var top = Math.max(0, Math.round(vv.offsetTop || 0));
        var left = Math.max(0, Math.round(vv.offsetLeft || 0));
        var w = Math.round(vv.width || root.innerWidth || 1280);
        var h = Math.round(vv.height || root.innerHeight || 800);
        return { left: left, top: top, width: w, height: h, right: left + w, bottom: top + h };
      }
      var rw = root.innerWidth || 1280;
      var rh = root.innerHeight || 800;
      return { left: 0, top: 0, width: rw, height: rh, right: rw, bottom: rh };
    }

    function positionPopover(pop, anchor, alignEnd) {
      if (isSheetPopover()) {
        pop.classList.add('is-sheet');
        pop.style.left = '';
        pop.style.top = '';
        pop.style.maxHeight = '';
        return;
      }
      pop.classList.remove('is-sheet');
      var vb = visualBounds();
      var kbOpen = !!(doc.documentElement && doc.documentElement.dataset && doc.documentElement.dataset.kb === '1');
      pop.style.maxHeight = kbOpen ? Math.max(120, vb.height - 16) + 'px' : '';
      var r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : null;
      var collapsed = !r || (r.width === 0 && r.height === 0);
      if (!collapsed) {
        var vpFn = typeof host.vp === 'function' ? host.vp : host.viewportState;
        var vp = (typeof vpFn === 'function' ? vpFn() : null) || { scale: 1, tx: 0, ty: 0 };
        if (vp.scale > 1) {
          r = {
            left: (r.left - (vp.tx || 0)) / vp.scale,
            right: (r.right - (vp.tx || 0)) / vp.scale,
            top: (r.top - (vp.ty || 0)) / vp.scale,
            bottom: (r.bottom - (vp.ty || 0)) / vp.scale,
          };
        }
      }
      var pw = pop.offsetWidth || 216;
      var ph = pop.offsetHeight || 200;
      var left, top;
      if (collapsed) {
        left = typeof pop._atLastLeft === 'number' ? pop._atLastLeft : Math.round(vb.left + (vb.width - pw) / 2);
        top = typeof pop._atLastTop === 'number' ? pop._atLastTop : vb.top + 8;
      } else {
        left = Math.round(alignEnd === 'middle' ? (r.left + r.right - pw) / 2 : alignEnd ? r.right - pw : r.left);
        top = Math.round(r.bottom + 6);
        if (top + ph > vb.bottom - 8 && r.top - vb.top > ph + 14) top = Math.round(r.top - ph - 6);
      }
      left = Math.max(vb.left + 8, Math.min(vb.right - pw - 8, left));
      top = Math.max(vb.top + 8, Math.min(Math.max(vb.top + 8, vb.bottom - ph - 8), top));
      pop._atLastLeft = left;
      pop._atLastTop = top;
      pop.style.left = left + 'px';
      pop.style.top = top + 'px';
    }

    function pushPopover(kind, el, anchor, data, replaceKinds, focusKey) {
      if (replaceKinds && replaceKinds.length) {
        for (var i = popStack.length - 1; i >= 0; i--) {
          if (replaceKinds.indexOf(popStack[i].kind) !== -1) {
            var old = popStack.splice(i, 1)[0];
            if (old.el) old.el.remove();
          }
        }
      }
      var effAnchor = (anchor && anchor.isConnected) ? anchor : (queryFocusByKey(focusKey) || anchor);
      lineClose(false);
      if (kind === 'overflow' || kind === 'folder') watchBlankTap(el);
      stageHost().appendChild(el);
      positionPopover(el, effAnchor);
      var retEl = effAnchor || doc.activeElement;
      popStack.push({
        kind: kind,
        el: el,
        anchor: effAnchor,
        returnFocus: retEl,
        returnFocusSpec: { key: focusKey || extractFocusKey(retEl), el: retEl },
        data: data || {},
      });
      syncScrim();
      syncPopoverKeyListener();
      syncModalFallbackIsolation();
      syncSheetScrollLock();
      syncExpandedAttrs();
      doc.removeEventListener('pointerdown', onOutsidePointer, true);
      root.setTimeout(function () {
        if (popStack.length) doc.addEventListener('pointerdown', onOutsidePointer, true);
      }, 0);
    }

    function toggleFolderPopover(folderId, anchor, viaKeyboard) {
      var open = popStack.find(function (p) { return p.kind === 'folder' && p.data.folderId === folderId; });
      if (open) { closePopovers(true); return; }
      openFolderPopover(folderId, anchor, viaKeyboard);
    }

    // Focus never starts on Folder options (Task #428): hovering an app and pressing a digit would ring it and
    // aim Enter/Space at it. A keyboard open starts on the first app; a pointer open rests on the popover.
    function openFolderPopover(folderId, anchor, viaKeyboard) {
      var folder = folderById(folderId);
      if (!folder) return;
      var pop = makeNode(doc, 'div', {
        class: 'atrium-pop is-folder' + (folder.item_count >= 5 ? ' is-cols-3' : '') + (arranging ? ' is-arranging' : ''),
        role: 'dialog',
        'aria-label': folder.name,
        tabindex: '-1',
      });
      populateFolderPopover(pop, folder);
      pushPopover('folder', pop, anchor, { folderId: folderId }, ['folder', 'overflow', 'menu', 'picker', 'rename', 'confirm'], 'folder:' + folderId);
      var firstApp = viaKeyboard === true ? pop.querySelector('.atrium-grid-cell') : null;
      (firstApp || pop).focus({ preventScroll: true });
    }

    function populateFolderPopover(pop, folder) {
      var perms = permissions(curRole(), { kind: 'folder', locked: folder.locked, hasLockedChild: folderHasLockedChild(folder) });
      var moreBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'atrium-pop-btn ctl-face is-icon',
        'data-at-fopts': String(folder.id),
        'aria-label': 'Folder options',
        text: '\u22ef',
        onclick: function (ev) {
          ev.stopPropagation();
          openEntryMenu({ kind: 'folder', id: folder.id, folder: folder }, moreBtn, false);
        },
      });
      var head = makeNode(doc, 'div', { class: 'atrium-pop-head' }, [
        makeNode(doc, 'h3', { class: 'atrium-pop-title', text: folder.name + (folder.locked ? ' (locked)' : '') }),
        makeNode(doc, 'div', { class: 'atrium-pop-head-acts' }, [
          perms.canEdit ? moreBtn : null,
          isPhone() ? makeNode(doc, 'button', { type: 'button', class: 'atrium-pop-btn ctl-face', 'data-at-pop-act': 'f-close:' + folder.id, text: 'Close', onclick: function () { closePopovers(true); } }) : null,
        ]),
      ]);
      var gridKids = [];
      var entries = folderEntriesOf(folder);
      for (var i = 0; i < entries.length; i++) {
        var ref = entries[i];
        var it = itemByEntryRef(ref);
        if (!it) continue;
        gridKids.push(buildGridCell({ kind: ref.kind, id: it.id, item: it }, 'folder'));
      }
      pop.replaceChildren(head, makeNode(doc, 'div', { class: 'atrium-grid' }, gridKids));
    }

    function buildGridCell(entry, surface) {
      var perms = entryPerms(entry);
      var lbl = entry.kind === 'temp'
        ? (entry.rt.title || ('Widget #' + entry.rt.mid))
        : entry.kind === 'folder'
          ? entry.folder.name
          : itemLabel(entry.item);
      var rVis = entry.kind === 'remote_item' ? remoteVisualState(entry.item) : null;
      var rKey = entry.kind === 'remote_item' ? runtimeKeyOfItem(entry.item) : null;
      var art = entry.kind === 'native' ? buildNativeTile(entry, 54)
        : entry.kind === 'folder' ? buildFolderTile(entry.folder, 54, { needs: folderNeedsYou(entry.folder) })
        : entry.kind === 'temp'
          ? buildAppTile(resolveAutoIcon(entry.rt.remote ? remoteAutoIconSeed(entry.rt.orgId, entry.rt.mid) : entry.rt.mid, entry.rt.title), 54, {
              guest: !!entry.rt.isGuestAuthor,
              needs: !!entry.rt.needsYou,
              remote: !!entry.rt.remote,
              orgState: 'connected',
            })
          : entry.kind === 'remote_item'
            ? buildAppTile(itemIcon(entry.item), 54, {
                remote: true,
                orgState: rVis.state,
                orgSpinning: rVis.spinning,
                orgDimmed: rVis.dimmed,
                needs: rVis.state === 'connected' && rtNeedsYou(rKey),
              })
            : buildAppTile(itemIcon(entry.item), 54, {
                guest: !!(entry.item.widget && entry.item.widget.guest_written),
                ended: !!(entry.item.widget && entry.item.widget.ended),
                needs: !entry.item.hidden && !(entry.item.widget && entry.item.widget.ended) && rtNeedsYou(runtimeKeyOfItem(entry.item)),
              });
      var dotState = entry.kind === 'folder'
        ? folderActivity(entry.folder)
        : entry.kind === 'temp'
          ? rtStateOf(entry.rt.key || ('local:' + entry.rt.mid))
          : entry.kind === 'remote_item'
            ? rtStateOf(rKey)
            : (!entry.item.hidden ? rtStateOf(runtimeKeyOfItem(entry.item)) : null);
      var dotCls = getDotClass(dotState);
      var btnKids = [art, makeNode(doc, 'span', { class: 'atrium-grid-label', text: lbl })];
      var srcLine = sourceLine(entry);
      if (srcLine) btnKids.push(makeNode(doc, 'span', { class: 'atrium-grid-source', text: srcLine }));
      if (dotCls) btnKids.push(makeNode(doc, 'span', { class: dotCls, 'aria-hidden': 'true' }));
      if (arranging && entry.kind !== 'temp') {
        if (perms.canRemove) {
          btnKids.push(makeNode(doc, 'span', {
            class: 'atrium-rm',
            role: 'button',
            tabindex: '-1',
            'aria-label': entry.kind === 'folder' ? ('Delete folder ' + entry.folder.name) : ('Remove ' + lbl + (entry.kind === 'item' ? entryChatSuffix(entry) : '')),
            text: '\u2212',
            onclick: function (ev) {
              ev.preventDefault();
              ev.stopPropagation();
              removeEntry(entry, btn);
            },
          }));
        } else if (perms.showLockBadge) {
          btnKids.push(makeNode(doc, 'span', { class: 'atrium-lock', 'aria-hidden': 'true' }, [makeLockSvg(doc, 10)]));
        }
      }
      var attrs = {
        type: 'button',
        class: 'atrium-grid-cell' + (perms.canMove && entry.kind !== 'temp' ? ' is-editable' : ''),
        'data-at-key': entryKey(entry),
        'aria-label': entryTitle(entry),
      };
      if (kbGrab && kbGrab.kind === entry.kind && kbGrab.id === entry.id) attrs.class += ' is-kb-grabbed';
      if (entryChatSuffix(entry)) attrs['data-tip'] = attrs['aria-label'];
      if (entry.kind === 'folder') attrs['data-at-folder'] = String(entry.id);
      else if (entry.kind === 'native') {
        attrs['data-at-native'] = entry.id;
        attrs['aria-haspopup'] = 'dialog';
      }
      else if (entry.kind === 'temp') {
        var trk = entry.rt.key || ('local:' + entry.rt.mid);
        attrs['data-at-rtkey'] = trk;
        attrs['data-at-temp'] = '1';
        if (!entry.rt.remote) attrs['data-at-mid'] = String(entry.rt.mid);
        else attrs['data-at-remote'] = '1';
      } else if (entry.kind === 'remote_item') {
        attrs['data-at-remote-item'] = String(entry.id);
        attrs['data-at-remote'] = '1';
        attrs['data-at-org'] = String(entry.item.saved_guest_org_id);
        attrs['data-at-rtkey'] = rKey;
        attrs['data-org-state'] = rVis.state;
        if (rVis.busy) attrs['aria-busy'] = 'true';
      } else {
        attrs['data-at-item'] = String(entry.id);
        if (!entry.item.hidden) {
          attrs['data-at-mid'] = String(entry.item.widget_message_id);
          attrs['data-at-rtkey'] = runtimeKeyOfItem(entry.item);
        }
      }
      var btn = makeNode(doc, 'button', attrs, btnKids);
      bindTileInteractions(btn, entry, surface);
      return makeNode(doc, 'div', { class: 'atrium-grid-item' }, [btn]);
    }

    function lockSheetHeight(pop, data) {
      if (!pop || !data || typeof pop.getBoundingClientRect !== 'function') return;
      var curH = Math.round(pop.getBoundingClientRect().height || 0);
      var maxH = Math.floor((root.innerHeight || 800) * 0.72);
      var nextH = Math.min(curH, maxH);
      if (nextH > 0) {
        data.lockedMinH = nextH;
        pop.style.minHeight = nextH + 'px';
      }
    }

    function focusDrawerFallback(pop, preferredKey, preferredIndex) {
      if (preferredKey) {
        var byKey = queryFocusByKey(preferredKey);
        if (byKey && pop.contains(byKey)) {
          byKey.focus({ preventScroll: true });
          var pr = pop.getBoundingClientRect ? pop.getBoundingClientRect() : null;
          var er = byKey.getBoundingClientRect ? byKey.getBoundingClientRect() : null;
          var fullyVisible = !!(pr && er && pr.height > 0 && er.height > 0 && er.top >= pr.top - 0.5 && er.bottom <= pr.bottom + 0.5);
          if (!fullyVisible) focusPopoverControl(pop, byKey);
          return;
        }
      }
      var cells = Array.prototype.slice.call(pop.querySelectorAll('.atrium-grid-cell:not([disabled]):not([hidden])'));
      if (cells.length > 0) {
        var idx = (typeof preferredIndex === 'number' && preferredIndex >= 0) ? Math.min(preferredIndex, cells.length - 1) : 0;
        focusPopoverControl(pop, cells[idx]);
        return;
      }
      var closeBtn = pop.querySelector('[data-at-pop-act="ov-close"]:not([disabled]):not([hidden])');
      if (closeBtn) { focusPopoverControl(pop, closeBtn); return; }
      focusPopoverControl(pop, pop.querySelector('button:not([data-at-fopts]):not([disabled]):not([hidden])') || pop);
    }

    function populateCompactFolderView(pop, folder, entryPop, animDir) {
      var perms = permissions(curRole(), { kind: 'folder', locked: folder.locked, hasLockedChild: folderHasLockedChild(folder) });
      var backBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'atrium-pop-btn ctl-face atrium-back-btn',
        'data-at-pop-act': 'f-back:' + folder.id,
        'aria-label': 'Back to Atrium',
        onclick: function (ev) {
          ev.stopPropagation();
          exitDrawerFolder(true);
        },
      }, [
        makeChevronLeftSvg(doc, 16),
        makeNode(doc, 'span', { class: 'atrium-back-label', text: 'Atrium' }),
      ]);
      var moreBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'atrium-pop-btn ctl-face is-icon',
        'data-at-fopts': String(folder.id),
        'aria-label': 'Folder options',
        text: '\u22ef',
        onclick: function (ev) {
          ev.stopPropagation();
          openEntryMenu({ kind: 'folder', id: folder.id, folder: folder }, moreBtn, false);
        },
      });
      var closeBtn = makeNode(doc, 'button', {
        type: 'button',
        class: 'atrium-pop-btn ctl-face is-icon atrium-close-btn',
        'data-at-pop-act': 'f-close:' + folder.id,
        'aria-label': 'Close Atrium',
        onclick: function () { closePopovers(true); },
      }, [makeCloseSvg(doc, 16)]);
      var titleText = folder.name + (folder.locked ? ' (locked)' : '');
      var titleWrap = makeNode(doc, 'div', { class: 'atrium-pop-title-wrap is-center' }, [
        makeNode(doc, 'h3', { class: 'atrium-pop-title is-drill-title', text: titleText }),
        arranging ? makeNode(doc, 'span', { class: 'atrium-arranging-cue', text: 'Arranging' }) : null,
      ]);
      var head = makeNode(doc, 'div', { class: 'atrium-pop-head is-drill' }, [
        backBtn,
        titleWrap,
        makeNode(doc, 'div', { class: 'atrium-pop-head-acts' }, [
          perms.canEdit ? moreBtn : null,
          closeBtn,
        ]),
      ]);
      var gridKids = [];
      var fEntries = folderEntriesOf(folder);
      for (var i = 0; i < fEntries.length; i++) {
        var fRef = fEntries[i];
        var it = itemByEntryRef(fRef);
        if (!it) continue;
        gridKids.push(buildGridCell({ kind: fRef.kind, id: it.id, item: it }, 'folder'));
      }
      pop.classList.add('is-folder');
      pop.classList.remove('is-cols-3');
      pop.classList.toggle('is-arranging', arranging);
      pop.setAttribute('aria-label', titleText + (arranging ? ' (arranging)' : ''));
      var viewCls = 'atrium-sheet-view' + (animDir === 'in' ? ' is-slide-in' : '');
      pop.replaceChildren(makeNode(doc, 'div', { class: viewCls }, [head, makeNode(doc, 'div', { class: 'atrium-grid' }, gridKids)]));
    }

    function enterDrawerFolder(folderId, anchorBtn) {
      var entryPop = popStack.find(function (p) { return p.kind === 'overflow'; });
      var folder = folderById(folderId);
      if (!entryPop || !folder) return;
      var data = entryPop.data || (entryPop.data = {});
      data.rootScrollTop = entryPop.el.scrollTop || 0;
      data.backFocusKey = extractFocusKey(anchorBtn) || ('folder:' + folderId);
      var rootCells = Array.prototype.slice.call(entryPop.el.querySelectorAll('.atrium-grid-cell'));
      var originIdx = anchorBtn ? rootCells.indexOf(anchorBtn) : -1;
      if (originIdx === -1) {
        var originEl = entryPop.el.querySelector('[data-at-folder="' + folderId + '"]');
        if (originEl) originIdx = rootCells.indexOf(originEl);
      }
      data.backIndex = originIdx;
      lockSheetHeight(entryPop.el, data);
      data.folderId = folderId;
      populateCompactFolderView(entryPop.el, folder, entryPop, reducedMotion() ? null : 'in');
      entryPop.el.scrollTop = 0;
      var firstItem = entryPop.el.querySelector('.atrium-grid-cell:not([disabled]):not([hidden])')
        || entryPop.el.querySelector('[data-at-pop-act="f-back:' + folderId + '"]');
      if (firstItem && typeof firstItem.focus === 'function') firstItem.focus({ preventScroll: true });
      notifyLive(folder.name + (arranging ? ', arranging' : ''));
    }

    function exitDrawerFolder(restoreFocus) {
      var entryPop = popStack.find(function (p) { return p.kind === 'overflow'; });
      if (!entryPop || !entryPop.data || entryPop.data.folderId == null) return false;
      cancelRemoteLaunch(false);
      var data = entryPop.data;
      var backKey = data.backFocusKey;
      var priorIdx = typeof data.backIndex === 'number' ? data.backIndex : -1;
      var savedTop = data.rootScrollTop || 0;
      data.folderId = null;
      data.backFocusKey = null;
      data.backIndex = -1;
      data.lockedMinH = 0;
      entryPop.el.classList.remove('is-folder');
      entryPop.el.style.minHeight = '';
      var curated = visibleCuratedEntries();
      var temps = tempRuntimeEntries();
      var empties = emptyFoldersList();
      var showEmptyManage = arranging && empties.length > 0 && (curRole() === 'owner' || curRole() === 'consul');
      var plan = planStrip(curated, temps, showEmptyManage);
      populateOverflowPopover(entryPop.el, plan, empties, reducedMotion() ? null : 'back');
      entryPop.el.classList.toggle('is-arranging', arranging);
      var maxScroll = Math.max(0, (entryPop.el.scrollHeight || 0) - (entryPop.el.clientHeight || 0));
      entryPop.el.scrollTop = Math.min(Math.max(0, savedTop), maxScroll);
      if (restoreFocus) focusDrawerFallback(entryPop.el, backKey, priorIdx);
      return true;
    }

    function toggleOverflowPopover(anchor, viaKeyboard) {
      var open = popStack.find(function (p) { return p.kind === 'overflow'; });
      if (open) { closePopovers(true); return; }
      var curated = visibleCuratedEntries();
      var temps = tempRuntimeEntries();
      var empties = emptyFoldersList();
      var showEmptyManage = arranging && empties.length > 0 && (curRole() === 'owner' || curRole() === 'consul');
      var plan = planStrip(curated, temps, showEmptyManage);
      var compact = isCompactAtrium();
      var pop = makeNode(doc, 'div', {
        id: compact ? DRAWER_SHEET_ID : null,
        class: 'atrium-pop is-overflow' + (arranging ? ' is-arranging' : ''),
        role: 'dialog',
        'aria-label': compact ? (arranging ? 'Atrium (arranging)' : 'Atrium') : 'More Atrium widgets',
        tabindex: '-1',
      });
      populateOverflowPopover(pop, plan, empties, null);
      pushPopover(
        'overflow',
        pop,
        anchor,
        { folderId: null, rootScrollTop: 0, backFocusKey: null, backIndex: -1, lockedMinH: 0 },
        ['folder', 'overflow', 'menu', 'picker', 'rename', 'confirm'],
        'more'
      );
      var firstApp = viaKeyboard === true ? pop.querySelector('.atrium-grid-cell') : null;
      (firstApp || pop).focus({ preventScroll: true });
    }

    function populateOverflowPopover(pop, plan, empties, animDir) {
      var popRev = layout && typeof layout.rev === 'number' ? layout.rev : Math.max(0, rev);
      var compact = isCompactAtrium();
      var titleNode = compact
        ? makeNode(doc, 'div', { class: 'atrium-pop-title-wrap' }, [
            makeNode(doc, 'h3', { class: 'atrium-pop-title', text: 'Atrium' }),
          ])
        : makeNode(doc, 'h3', { class: 'atrium-pop-title', text: 'Atrium' });
      var closeBtn = compact
        ? makeNode(doc, 'button', {
            type: 'button',
            class: 'atrium-pop-btn ctl-face is-icon atrium-close-btn',
            'data-at-pop-act': 'ov-close',
            'aria-label': 'Close Atrium',
            onclick: function () { closePopovers(true); },
          }, [makeCloseSvg(doc, 16)])
        : (isPhone() ? makeNode(doc, 'button', {
            type: 'button',
            class: 'atrium-pop-btn ctl-face',
            'data-at-pop-act': 'ov-close',
            text: 'Close',
            onclick: function () { closePopovers(true); },
          }) : null);
      var head = makeNode(doc, 'div', { class: 'atrium-pop-head' }, [
        titleNode,
        makeNode(doc, 'div', { class: 'atrium-pop-head-acts' }, [closeBtn]),
      ]);
      var viewKids = [];
      if (plan.overflowCurated.length) {
        viewKids.push(makeNode(doc, 'div', { class: 'atrium-grid' }, plan.overflowCurated.map(function (e) { return buildGridCell(e, 'overflow'); })));
      }
      if (plan.overflowTemps.length) {
        viewKids.push(makeNode(doc, 'div', { class: 'atrium-sec-head', text: 'Running' }));
        viewKids.push(makeNode(doc, 'div', { class: 'atrium-grid' }, plan.overflowTemps.map(function (e) { return buildGridCell(e, 'overflow'); })));
      }
      if (arranging && (curRole() === 'owner' || curRole() === 'consul') && empties.length) {
        viewKids.push(makeNode(doc, 'div', { class: 'atrium-sec-head', text: 'Empty folders' }));
        var rows = empties.map(function (f) {
          var fp = permissions(curRole(), { kind: 'folder', locked: f.locked, hasLockedChild: false });
          return makeNode(doc, 'div', { class: 'atrium-empty-row', 'data-at-empty-folder': String(f.id) }, [
            makeNode(doc, 'span', { class: 'atrium-empty-name', text: f.name + (f.locked ? ' (locked)' : '') }),
            fp.canEdit ? makeNode(doc, 'button', { type: 'button', class: 'atrium-pop-btn ctl-face', 'data-at-empty-btn': String(f.id), text: 'Rename', onclick: function (ev) { openRenameDialog(f.id, ev.currentTarget, 'empty-folder:' + f.id); } }) : null,
            fp.canDeleteFolder ? makeNode(doc, 'button', { type: 'button', class: 'atrium-pop-btn ctl-face', 'data-at-empty-del': String(f.id), text: 'Delete', onclick: function () { deleteFolder(f.id, 'move_to_top', popRev); } }) : null,
          ]);
        });
        viewKids.push(makeNode(doc, 'div', { class: 'atrium-empty-list' }, rows));
      }
      if (compact) {
        pop.setAttribute('aria-label', arranging ? 'Atrium (arranging)' : 'Atrium');
        var viewCls = 'atrium-sheet-view' + (animDir === 'back' ? ' is-slide-back' : animDir === 'in' ? ' is-slide-in' : '');
        pop.replaceChildren(makeNode(doc, 'div', { class: viewCls }, [head].concat(viewKids)));
      } else {
        pop.setAttribute('aria-label', 'More Atrium widgets');
        pop.replaceChildren.apply(pop, [head].concat(viewKids));
      }
    }

    function openOverflowContextMenu(anchor) {
      var items = [];
      if (canMutateRole(curRole())) {
        var targetArrange = !arranging;
        items.push({ label: targetArrange ? 'Arrange' : 'Done arranging', run: function () { setArranging(targetArrange); } });
      }
      if (!items.length) return;
      openActionMenu('Atrium', items, anchor, false, 'more');
    }

    function copyWidgetRef(mid) {
      var n = Number(mid);
      if (!Number.isSafeInteger(n) || n <= 0) return Promise.resolve(false);
      var ref = '#' + n;
      var p;
      try {
        if (typeof host.copyText === 'function') {
          p = Promise.resolve(host.copyText(ref)).then(function (ok) { return !!ok; });
        } else if (root.navigator && root.navigator.clipboard && typeof root.navigator.clipboard.writeText === 'function') {
          p = Promise.resolve(root.navigator.clipboard.writeText(ref)).then(function () { return true; });
        } else {
          p = Promise.resolve(false);
        }
      } catch (_e) {
        p = Promise.resolve(false);
      }
      return p.catch(function () { return false; }).then(function (ok) {
        if (ok) {
          if (typeof host.toast === 'function') host.toast('Copied ' + ref, 'ok');
          notifyLive('Copied ' + ref);
        } else {
          if (typeof host.toast === 'function') host.toast('Could not copy reference', 'bad');
          notifyLive('Could not copy reference');
        }
        return ok;
      });
    }

    function curHotkeyKey() {
      return hotkeyStorageKeyFor(curRole(), curViewerId());
    }

    function hotkeyDigitForEntry(entry) {
      var target = hotkeyTargetOfEntry(entry);
      var sig = hotkeyTargetSig(target);
      if (!sig) return null;
      var map = readHotkeysFromStorage(null, curHotkeyKey());
      for (var d = 1; d <= 9; d++) {
        var dk = String(d);
        if (map[dk] && hotkeyTargetSig(map[dk]) === sig) return dk;
      }
      return null;
    }

    function bindHotkey(digit, entry) {
      var hkey = curHotkeyKey();
      var res = bindHotkeyInMap(readHotkeysFromStorage(null, hkey), digit, entry);
      if (!res.changed) return false;
      if (!writeHotkeysToStorage(res.map, null, hkey)) {
        if (typeof host.toast === 'function') host.toast('Could not save shortcut', 'bad');
        notifyLive('Could not save shortcut');
        return false;
      }
      var msg = 'Shortcut ' + digit + ' set for ' + entryTitle(entry);
      if (typeof host.toast === 'function') host.toast(msg, 'ok');
      notifyLive(msg);
      return true;
    }

    function unbindHotkey(entry) {
      var hkey = curHotkeyKey();
      var res = unbindHotkeyInMap(readHotkeysFromStorage(null, hkey), entry);
      if (!res.prevDigit) return false;
      if (!writeHotkeysToStorage(res.map, null, hkey)) {
        if (typeof host.toast === 'function') host.toast('Could not save shortcut', 'bad');
        notifyLive('Could not save shortcut');
        return false;
      }
      var msg = 'Shortcut ' + res.prevDigit + ' cleared for ' + entryTitle(entry);
      if (typeof host.toast === 'function') host.toast(msg, 'ok');
      notifyLive(msg);
      return true;
    }

    function entryFromTileEl(btn) {
      if (!btn || !btn.getAttribute) return null;
      if (btn.getAttribute('data-at-folder') != null || btn.getAttribute('data-at-overflow') === '1') return null;
      if (btn.getAttribute('data-at-temp') === '1') {
        var rk = normalizeRtKey(btn.getAttribute('data-at-rtkey'));
        var rt = rk ? runtimes.get(rk) : null;
        return rt ? { kind: 'temp', id: rk, rt: rt } : null;
      }
      var riid = btn.getAttribute('data-at-remote-item');
      if (riid != null) {
        if (!isOwnerRole()) return null;
        var rit = remoteItemById(Number(riid));
        return rit ? { kind: 'remote_item', id: rit.id, item: rit } : null;
      }
      var iid = btn.getAttribute('data-at-item');
      if (iid != null) {
        var it = itemById(Number(iid));
        return (it && !it.hidden) ? { kind: 'item', id: it.id, item: it } : null;
      }
      return null;
    }

    function hoveredAppEntry(hoverPt) {
      var hit = null;
      if (hoverPt != null) {
        if (!hoverPt.ok || typeof doc.elementFromPoint !== 'function') return null;
        hit = doc.elementFromPoint(hoverPt.x, hoverPt.y);
      } else if (hoveredTileEl && hoveredTileEl.isConnected) {
        hit = hoveredTileEl;
      }
      if (!hit || !hit.closest) return null;
      if (hit.closest('.atrium-rm')) return null;
      var btn = hit.closest('[data-at-item], [data-at-remote-item], [data-at-temp="1"]');
      if (!btn) return null;
      if (barEl && barEl.contains(btn)) return entryFromTileEl(btn);
      if (btn.closest('.atrium-pop.is-folder, .atrium-pop.is-overflow')) return entryFromTileEl(btn);
      return null;
    }

    function resolveHotkeyEntry(desc) {
      var c = canonicalHotkeyTarget(desc);
      if (!c) return null;
      if (c.kind === 'item') {
        var it = itemByMid(c.mid);
        if (it) return it.hidden ? null : { kind: 'item', id: it.id, item: it };
        if (layout && Array.isArray(layout.items)) {
          for (var i = 0; i < layout.items.length; i++) {
            if (layout.items[i].hidden && Number(layout.items[i].widget_message_id) === c.mid) return null;
          }
        }
        var lk = 'local:' + c.mid;
        var lrt = runtimes.get(lk);
        return (lrt && !lrt.remote) ? { kind: 'temp', id: lk, rt: lrt } : null;
      }
      if (c.kind === 'remote_item') {
        if (!isOwnerRole()) return null;
        var rit = remoteItemByRef(c.orgId, null, c.mid);
        if (rit) return { kind: 'remote_item', id: rit.id, item: rit };
        var rk = 'org:' + c.orgId + ':' + c.mid;
        var rrt = runtimes.get(rk);
        return (rrt && rrt.remote) ? { kind: 'temp', id: rk, rt: rrt } : null;
      }
      return null;
    }

    function hasBlockingHotkeyOverlay(ev) {
      if (doc.querySelector && doc.querySelector('dialog[open]')) return true;
      var t = ev && ev.target;
      var ae = doc.activeElement;
      var menuSel = '[role="menu"],[role="listbox"],[role="combobox"]';
      if ((t && t.closest && t.closest(menuSel)) || (ae && ae.closest && ae.closest(menuSel))) return true;
      if (popStack.some(function (p) { return p.kind !== 'folder' && p.kind !== 'overflow'; })) return true;
      if (doc.querySelectorAll) {
        var ovs = doc.querySelectorAll('.ctx-menu:not([hidden]),[role="menu"]:not([hidden]),[role="listbox"]:not([hidden]),[role="combobox"][aria-expanded="true"],#project-guests-popover:not([hidden]),#lightbox:not([hidden])');
        for (var i = 0; i < ovs.length; i++) {
          if (ovs[i].getClientRects && ovs[i].getClientRects().length) return true;
        }
      }
      return false;
    }

    function triggerHotkeyDigit(digit, ev) {
      var w = typeof host.getWidgets === 'function' ? host.getWidgets() : null;
      if (w && typeof w.capturesKey === 'function' && w.capturesKey(digit)) return false;
      var map = readHotkeysFromStorage(null, curHotkeyKey());
      var desc = map[digit];
      var entry = resolveHotkeyEntry(desc);
      if (!entry) return false;
      if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
      var rtKey = entry.kind === 'temp'
        ? (entry.rt.key || ('local:' + entry.rt.mid))
        : runtimeKeyOfItem(entry.item);
      var rt = (w && typeof w.getRuntime === 'function' ? w.getRuntime(rtKey) : null) || runtimes.get(rtKey);
      if (!rt || rt.minimized || !rt.visible) {
        if (rt && rt.minimized && w && typeof w.restoreRuntime === 'function') {
          closePopovers(false);
          w.restoreRuntime(rtKey, { focus: true });
        } else {
          activateEntry(entry, queryFocusByKey(entryKey(entry)) || null);
        }
      } else if (w && typeof w.isRuntimeTopmost === 'function' && !w.isRuntimeTopmost(rtKey)) {
        closePopovers(false);
        w.focusRuntime(rtKey, { focus: true, preserveFrame: true });
      } else if (w && typeof w.isRuntimeTopmost === 'function' && w.isRuntimeTopmost(rtKey)) {
        closePopovers(false);
        w.minimizeRuntime(rtKey);
      } else {
        activateEntry(entry, queryFocusByKey(entryKey(entry)) || null);
      }
      return true;
    }

    // Setting or clearing a shortcut on a hovered app leaves no popover header button focused.
    function leavePopoverHeader() {
      var act = doc.activeElement;
      if (!act || !act.closest || !act.closest('.atrium-pop-head')) return;
      var pop = act.closest('.atrium-pop');
      if (pop) pop.focus({ preventScroll: true });
    }

    function handleHotkey(digit, hoverPt, ev) {
      if (isPhone() || typeof digit !== 'string' || !/^[0-9]$/.test(digit)) return false;
      if (hasBlockingHotkeyOverlay(ev)) return false;
      var hovered = hoveredAppEntry(hoverPt);
      if (hovered) {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        if (digit === '0') unbindHotkey(hovered);
        else bindHotkey(digit, hovered);
        leavePopoverHeader();
        return true;
      }
      if (digit === '0') return false;
      return triggerHotkeyDigit(digit, ev);
    }

    function handleKey(ev, hoverPt) {
      return handleHotkey(ev && ev.key, hoverPt, ev);
    }

    function handleIframeHotkey(digit, hoverPt) {
      return handleHotkey(digit, hoverPt, null);
    }

    function openEntryMenu(entry, anchor, isSheet) {
      if (entry.kind === 'native') return calendarOptions(anchor);
      var role = curRole();
      var perms = entryPerms(entry);
      var rows = [];
      var targetArrange = !arranging;
      if (entry.kind === 'temp') {
        var trk = entry.rt.key || ('local:' + entry.rt.mid);
        rows.push({ label: 'Open / Restore', run: function () { activateEntry(entry, anchor); } });
        if (entry.rt.visible && !entry.rt.minimized) {
          rows.push({ label: 'Minimize', run: function () { var w = host.getWidgets(); if (w) w.minimizeRuntime(trk); } });
        }
        if (perms.canPin && !entry.rt.remote) {
          rows.push({ label: 'Keep in Atrium', run: function () { openPicker({ mode: 'pin', mid: entry.rt.mid, title: entry.rt.title, isGuestAuthor: !!entry.rt.isGuestAuthor, anchor: anchor }); } });
        } else if (perms.canPin && entry.rt.remote && entry.rt.orgId && entry.rt.convId) {
          rows.push({ label: 'Keep in Atrium', run: function () { openPicker({ mode: 'pin', remote: true, orgId: entry.rt.orgId, orgName: entry.rt.orgName || '', convId: entry.rt.convId, mid: entry.rt.mid, title: entry.rt.title, anchor: anchor }); } });
        }
        if (!entry.rt.remote && entry.rt.convId && typeof host.jump === 'function') {
          rows.push({ label: 'Go to original', run: function () { closePopovers(false); host.jump(entry.rt.mid, entry.rt.convId); } });
        }
        if (!entry.rt.remote && entry.rt.mid != null && Number.isSafeInteger(Number(entry.rt.mid)) && Number(entry.rt.mid) > 0) {
          rows.push({ label: 'Copy reference', run: function () { copyWidgetRef(entry.rt.mid); } });
        }
        if (canMutateRole(role)) rows.push({ sep: true }, { label: targetArrange ? 'Arrange' : 'Done arranging', run: function () { setArranging(targetArrange); } });
        rows.push({ sep: true }, { label: 'Close widget', danger: true, run: function () { var w = host.getWidgets(); if (w) w.closeRuntime(trk); } });
        openActionMenu(entryTitle(entry), rows, anchor, isSheet, 'temp:' + trk, hotkeyDigitForEntry(entry));
        return;
      }

      if (entry.kind === 'folder') {
        var f = entry.folder;
        var fFocusKey = (anchor && anchor.getAttribute && anchor.getAttribute('data-at-fopts'))
          ? ('folder-opts:' + f.id)
          : ('folder:' + f.id);
        if (perms.canEdit) rows.push({ label: 'Rename folder\u2026', run: function () { openRenameDialog(f.id, anchor, fFocusKey); } });
        if (perms.canMove) {
          var fList = visibleCuratedEntries();
          var fIdx = topEntryIndex('folder', f.id);
          if (fIdx > 0) rows.push({ label: 'Move earlier', run: function () { moveTopByDelta('folder', f.id, -1); } });
          if (fIdx < fList.length - 1) rows.push({ label: 'Move later', run: function () { moveTopByDelta('folder', f.id, 1); } });
        }
        if (perms.canLock) {
          var targetFolderLocked = !f.locked;
          rows.push({
            label: targetFolderLocked ? 'Lock folder' : 'Unlock folder',
            run: function () {
              var lf = folderById(f.id);
              if (!lf || !!lf.locked === targetFolderLocked) return;
              setLocked('folder', lf.id, targetFolderLocked);
            },
          });
        }
        if (canMutateRole(role)) rows.push({ label: targetArrange ? 'Arrange' : 'Done arranging', run: function () { setArranging(targetArrange); } });
        if (perms.canDeleteFolder) rows.push({ sep: true }, { label: 'Delete folder', danger: true, run: function () { confirmDeleteFolder(f.id, anchor, fFocusKey); } });
        openActionMenu(f.name, rows, anchor, isSheet, fFocusKey);
        return;
      }

      if (entry.kind === 'remote_item') {
        var rit = entry.item;
        var rVis = remoteVisualState(rit);
        var rKey = runtimeKeyOfItem(rit);
        var rRt = runtimes.get(rKey) || null;
        if (rVis.state === 'connected') {
          rows.push({ label: rRt ? (rRt.minimized ? 'Restore' : 'Focus') : 'Open', run: function () { activateRemoteItem(rit, anchor, 'launch'); } });
          if (rRt && rRt.visible && !rRt.minimized) {
            rows.push({ label: 'Minimize', run: function () { var w = host.getWidgets(); if (w) w.minimizeRuntime(rKey); } });
          }
        } else {
          rows.push({ label: 'Reconnect & open', run: function () { activateRemoteItem(rit, anchor, 'launch'); } });
        }
        rows.push({ label: 'Go to original', run: function () { activateRemoteItem(rit, anchor, 'jump'); } });
        if (rVis.state !== 'connected') {
          rows.push({ label: 'Open Joined Orgs', run: function () {
            closePopovers(false);
            ensureFederationReady().then(function (fed) {
              if (fed && typeof fed.openJoinedOrgs === 'function') fed.openJoinedOrgs(rit.saved_guest_org_id);
            });
          } });
        }
        if (perms.canEditLabel || perms.canEditIcon) {
          rows.push({ sep: true }, {
            label: 'Change icon & label\u2026',
            run: function () { openPicker({ mode: 'edit', remote: true, itemId: rit.id, anchor: anchor }); },
          });
        }
        if (perms.canMove) {
          if (rit.folder_id == null) {
            var rtList = visibleCuratedEntries();
            var rtIdx = topEntryIndex('remote_item', rit.id);
            if (rtIdx > 0) rows.push({ label: 'Move earlier', run: function () { moveTopByDelta('remote_item', rit.id, -1); } });
            if (rtIdx < rtList.length - 1) rows.push({ label: 'Move later', run: function () { moveTopByDelta('remote_item', rit.id, 1); } });
            if (layout && layout.folders.length) {
              rows.push({ label: 'Move to folder\u2026', run: function () { openMoveToFolderMenu(rit.id, anchor, 'remote_item'); } });
            }
            if (perms.canCreateFolder) {
              rows.push({ label: 'Put in new folder', run: function () { createFolderForSingleItem('remote_item', rit.id, anchor); } });
              var rPeers = filterCreateFolderPeers(allEditableItemsForPeers(), rit, role, curViewerId(), folderById);
              if (rPeers.length) {
                rows.push({ label: 'Create folder with\u2026', run: function () { openCreateFolderWithMenu(rit.id, anchor, 'remote_item'); } });
              }
            }
          } else {
            var rpf = folderById(rit.folder_id);
            var rEntries = folderEntriesOf(rpf);
            var rpIdx = rEntries.findIndex(function (e) { return e.kind === 'remote_item' && e.id === rit.id; });
            if (rpIdx > 0) rows.push({ label: 'Move earlier', run: function () { moveInFolderByDelta(rit.id, rit.folder_id, -1, 'remote_item'); } });
            if (rpIdx !== -1 && rpIdx < rEntries.length - 1) rows.push({ label: 'Move later', run: function () { moveInFolderByDelta(rit.id, rit.folder_id, 1, 'remote_item'); } });
            rows.push({ label: 'Move out of folder', run: function () { applyOps([{ op: 'move', target: { kind: 'remote_item', id: rit.id }, folder_id: null, before: null }]); } });
          }
        }
        if (perms.canLock) {
          var targetRemLocked = !rit.locked;
          rows.push({
            label: targetRemLocked ? 'Lock item' : 'Unlock item',
            run: function () {
              var lr = remoteItemById(rit.id);
              if (!lr || !!lr.locked === targetRemLocked) return;
              setLocked('remote_item', lr.id, targetRemLocked);
            },
          });
        }
        if (canMutateRole(role)) rows.push({ label: targetArrange ? 'Arrange' : 'Done arranging', run: function () { setArranging(targetArrange); } });
        if (perms.canRemove) rows.push({ sep: true }, { label: 'Remove from Atrium', danger: true, run: function () { unpinItem(rit.id, true); } });
        if (rRt) rows.push({ label: 'Close widget', danger: true, run: function () { var w = host.getWidgets(); if (w) w.closeRuntime(rKey); } });
        openActionMenu(itemLabel(rit) + ' \u00b7 ' + rVis.orgName + numberSuffix(entry), rows, anchor, isSheet, 'remote_item:' + rit.id, hotkeyDigitForEntry(entry));
        return;
      }

      var it = entry.item;
      var rt = !it.hidden ? runtimes.get(runtimeKeyOfItem(it)) : null;
      if (!it.hidden) {
        if (it.widget && it.widget.ended) {
          rows.push({ label: 'Go to original', run: function () { closePopovers(false); host.jump(it.widget_message_id, it.conversation_id); } });
        } else {
          rows.push({ label: rt ? (rt.minimized ? 'Restore' : 'Focus') : 'Open', run: function () { activateEntry(entry, anchor); } });
          if (rt && rt.visible && !rt.minimized) {
            rows.push({ label: 'Minimize', run: function () { var w = host.getWidgets(); if (w) w.minimizeRuntime(it.widget_message_id); } });
          }
          if (typeof host.jump === 'function') {
            rows.push({ label: 'Go to original', run: function () { closePopovers(false); host.jump(it.widget_message_id, it.conversation_id); } });
          }
        }
        if (it.widget_message_id != null && Number.isSafeInteger(Number(it.widget_message_id)) && Number(it.widget_message_id) > 0) {
          rows.push({ label: 'Open as Web App', run: function () { window.open('/app/widget/' + it.widget_message_id + '#install', '_blank', 'noopener'); } });
          rows.push({ label: 'Copy reference', run: function () { copyWidgetRef(it.widget_message_id); } });
        }
      }
      if (!it.hidden && (perms.canEditLabel || perms.canEditIcon)) {
        rows.push({ sep: true }, {
          label: perms.canEditLabel ? 'Change icon & label\u2026' : 'Change icon\u2026',
          run: function () { openPicker({ mode: 'edit', itemId: it.id, anchor: anchor }); },
        });
      }
      if (perms.canMove) {
        if (it.folder_id == null) {
          var tList = visibleCuratedEntries();
          var tIdx = topEntryIndex('item', it.id);
          if (tIdx > 0) rows.push({ label: 'Move earlier', run: function () { moveTopByDelta('item', it.id, -1); } });
          if (tIdx < tList.length - 1) rows.push({ label: 'Move later', run: function () { moveTopByDelta('item', it.id, 1); } });
          if (layout && layout.folders.length) {
            var unlockedFolders = layout.folders.filter(function (fd) { return role === 'owner' || !fd.locked; });
            if (unlockedFolders.length) {
              rows.push({ label: 'Move to folder\u2026', run: function () { openMoveToFolderMenu(it.id, anchor); } });
            }
          }
          if (perms.canCreateFolder) {
            rows.push({ label: 'Put in new folder', run: function () { createFolderForSingleItem('item', it.id, anchor); } });
            var peers = filterCreateFolderPeers(allEditableItemsForPeers(), it, role, curViewerId(), folderById);
            if (peers.length) {
              rows.push({ label: 'Create folder with\u2026', run: function () { openCreateFolderWithMenu(it.id, anchor, 'item'); } });
            }
          }
        } else {
          var pf = folderById(it.folder_id);
          var fEntries = folderEntriesOf(pf);
          var pIdx = fEntries.findIndex(function (e) { return e.kind === 'item' && e.id === it.id; });
          if (pIdx > 0) rows.push({ label: 'Move earlier', run: function () { moveInFolderByDelta(it.id, it.folder_id, -1, 'item'); } });
          if (pIdx !== -1 && pIdx < fEntries.length - 1) rows.push({ label: 'Move later', run: function () { moveInFolderByDelta(it.id, it.folder_id, 1, 'item'); } });
          rows.push({ label: 'Move out of folder', run: function () { applyOps([{ op: 'move', target: { kind: 'item', id: it.id }, folder_id: null, before: null }]); } });
        }
      }
      if (perms.canLock) {
        var targetItemLocked = !it.locked;
        rows.push({
          label: targetItemLocked ? 'Lock item' : 'Unlock item',
          run: function () {
            var li = itemById(it.id);
            if (!li || !!li.locked === targetItemLocked) return;
            setLocked('item', li.id, targetItemLocked);
          },
        });
      }
      if (canMutateRole(role)) rows.push({ label: targetArrange ? 'Arrange' : 'Done arranging', run: function () { setArranging(targetArrange); } });
      if (perms.canRemove) rows.push({ sep: true }, { label: 'Remove from Atrium', danger: true, run: function () { unpinItem(it.id); } });
      if (rt) rows.push({ label: 'Close widget', danger: true, run: function () { var w = host.getWidgets(); if (w) w.closeRuntime(it.widget_message_id); } });
      openActionMenu(itemLabel(it) + entryChatSuffix(entry), rows, anchor, isSheet, 'item:' + it.id, !it.hidden ? hotkeyDigitForEntry(entry) : null);
    }

    function openActionMenu(heading, rows, anchor, _isSheet, focusKey, badgeKey) {
      var kids = [];
      if (heading) {
        var titleKids = [makeNode(doc, 'span', { class: 'atrium-menu-title-text', text: heading })];
        if (badgeKey && /^[1-9]$/.test(String(badgeKey))) {
          titleKids.push(makeNode(doc, 'kbd', { class: 'atrium-menu-key', 'aria-label': 'Shortcut ' + badgeKey, text: String(badgeKey) }));
        }
        kids.push(makeNode(doc, 'div', { class: 'atrium-menu-title' }, titleKids));
      }
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        if (r.sep) { kids.push(makeNode(doc, 'div', { class: 'atrium-menu-sep', role: 'separator' })); continue; }
        (function (row) {
          kids.push(makeNode(doc, 'button', {
            type: 'button',
            role: 'menuitem',
            class: 'atrium-menu-item' + (row.danger ? ' is-danger' : ''),
            text: row.label,
            onclick: function (ev) {
              ev.stopPropagation();
              closeTopPopover(true);
              row.run();
            },
          }));
        })(r);
      }
      var menu = makeNode(doc, 'div', { class: 'atrium-pop is-menu', role: 'menu', 'aria-label': heading || 'Atrium actions' }, kids);
      menu.addEventListener('keydown', function (ev) {
        var btns = Array.prototype.slice.call(menu.querySelectorAll('button'));
        var idx = btns.indexOf(doc.activeElement);
        if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
          ev.preventDefault();
          var next = (idx + (ev.key === 'ArrowDown' ? 1 : btns.length - 1)) % btns.length;
          btns[next].focus({ preventScroll: true });
        }
      });
      pushPopover('menu', menu, anchor, {}, ['menu', 'picker', 'rename', 'confirm'], focusKey);
      var first = menu.querySelector('button');
      if (first) first.focus({ preventScroll: true });
    }

    function openMoveToFolderMenu(itemOrId, anchor, kindOpt) {
      var kind = kindOpt === 'remote_item' ? 'remote_item' : 'item';
      var itemId = (itemOrId && typeof itemOrId === 'object') ? itemOrId.id : Number(itemOrId);
      var item = itemByKindAndId(kind, itemId);
      if (!item || !entryPerms({ kind: kind, id: item.id, item: item }).canMove) {
        host.toast && host.toast('This item can no longer be moved.', 'warn');
        return;
      }
      var role = curRole();
      var folders = (layout && Array.isArray(layout.folders) ? layout.folders : []).filter(function (fd) { return role === 'owner' || !fd.locked; });
      if (!folders.length) return;
      var rows = folders.map(function (fd) {
        return {
          label: fd.name + ' (' + fd.item_count + ')',
          run: function () { applyOps([{ op: 'move', target: { kind: kind, id: item.id }, folder_id: fd.id, before: null }]); },
        };
      });
      openActionMenu('Move to folder', rows, anchor, false, kind + ':' + item.id);
    }

    function createFolderForSingleItem(kindOpt, itemOrId, anchor) {
      var kind = kindOpt === 'remote_item' ? 'remote_item' : 'item';
      var itemId = (itemOrId && typeof itemOrId === 'object') ? itemOrId.id : Number(itemOrId);
      var item = itemByKindAndId(kind, itemId);
      var perms = item ? entryPerms({ kind: kind, id: item.id, item: item }) : null;
      if (!item || item.folder_id != null || !perms || !perms.canCreateFolder || !perms.canMove) {
        host.toast && host.toast('Folder creation is no longer available for this item.', 'warn');
        return;
      }
      var tempId = 'new-folder-1';
      applyOps([
        { op: 'folder_create', name: 'New folder', before: { kind: kind, id: item.id }, temp_id: tempId },
        { op: 'move', target: { kind: kind, id: item.id }, folder_id: tempId, before: null },
      ], {
        onSuccess: function (res) {
          var fd = res && Array.isArray(res.folders)
            ? res.folders.find(function (x) { return folderHasEntry(x, kind, item.id); })
            : null;
          if (fd) {
            var fKey = 'folder:' + fd.id;
            openRenameDialog(fd.id, queryFocusByKey(fKey) || anchor, fKey);
          }
        },
      });
    }

    function openCreateFolderWithMenu(itemOrId, anchor, kindOpt) {
      var kind = kindOpt === 'remote_item' ? 'remote_item' : 'item';
      var itemId = (itemOrId && typeof itemOrId === 'object') ? itemOrId.id : Number(itemOrId);
      var item = itemByKindAndId(kind, itemId);
      var role = curRole();
      if (!item || item.folder_id != null || !entryPerms({ kind: kind, id: item.id, item: item }).canCreateFolder || !entryPerms({ kind: kind, id: item.id, item: item }).canMove) {
        host.toast && host.toast('Folder creation is no longer available for this item.', 'warn');
        return;
      }
      var peers = filterCreateFolderPeers(allEditableItemsForPeers(), item, role, curViewerId(), folderById);
      if (!peers.length) return;
      var rows = peers.map(function (peer) {
        var peerKind = isRemoteItemObj(peer) ? 'remote_item' : 'item';
        var peerLbl = peerKind === 'remote_item' ? (itemLabel(peer) + ' \u00b7 ' + remoteOrgDisplayName(peer)) : itemLabel(peer);
        return {
          label: peerLbl,
          run: function () {
            var tempId = 'new-folder-1';
            applyOps([
              { op: 'folder_create', name: 'New folder', before: { kind: kind, id: item.id }, temp_id: tempId },
              { op: 'move', target: { kind: kind, id: item.id }, folder_id: tempId, before: null },
              { op: 'move', target: { kind: peerKind, id: peer.id }, folder_id: tempId, before: null },
            ], {
              onSuccess: function (res) {
                var fd = res.folders.find(function (x) { return folderHasEntry(x, kind, item.id) && folderHasEntry(x, peerKind, peer.id); });
                if (fd) {
                  var fKey = 'folder:' + fd.id;
                  openRenameDialog(fd.id, queryFocusByKey(fKey) || anchor, fKey);
                }
              },
            });
          },
        };
      });
      openActionMenu('Create folder with', rows, anchor, false, kind + ':' + item.id);
    }

    function moveTopByDelta(kind, id, delta) {
      var list = visibleCuratedEntries();
      var idx = topEntryIndex(kind, id);
      var target = idx + delta;
      if (idx === -1 || target < 0 || target >= list.length) return;
      var filtered = list.filter(function (e) { return !(e.kind === kind && e.id === id); });
      var beforeRef = target < filtered.length ? { kind: filtered[target].kind, id: filtered[target].id } : null;
      applyOps([{ op: 'move', target: { kind: kind, id: id }, folder_id: null, before: beforeRef }]);
    }

    function moveInFolderByDelta(itemId, folderOrId, delta, kindOpt) {
      var kind = kindOpt === 'remote_item' ? 'remote_item' : 'item';
      var folderId = (folderOrId && typeof folderOrId === 'object') ? folderOrId.id : Number(folderOrId);
      var folder = folderById(folderId);
      if (!folder) return;
      var entries = folderEntriesOf(folder);
      var idx = entries.findIndex(function (e) { return e.kind === kind && e.id === itemId; });
      var target = idx + delta;
      if (idx === -1 || target < 0 || target >= entries.length) return;
      var filtered = entries.filter(function (e) { return !(e.kind === kind && e.id === itemId); });
      var beforeRef = target < filtered.length ? { kind: filtered[target].kind, id: filtered[target].id } : null;
      applyOps([{ op: 'move', target: { kind: kind, id: itemId }, folder_id: folder.id, before: beforeRef }]);
    }

    function describeFolderContents(folder) {
      var entries = folderEntriesOf(folder);
      var names = [];
      var hiddenCount = 0;
      for (var i = 0; i < entries.length; i++) {
        var it = itemByEntryRef(entries[i]);
        if (!it) continue;
        if (it.hidden) hiddenCount += 1;
        else names.push(itemLabel(it));
      }
      var count = Number(folder.item_count || entries.length || 0);
      var parts = names.slice();
      if (hiddenCount > 0) parts.push(hiddenCount + ' restricted');
      var head = count + ' app' + (count === 1 ? '' : 's');
      return parts.length ? (head + ': ' + parts.join(', ')) : head;
    }

    function confirmDeleteFolder(folderOrId, anchor, focusKey) {
      var folderId = (folderOrId && typeof folderOrId === 'object') ? folderOrId.id : Number(folderOrId);
      var openedRev = layout && typeof layout.rev === 'number' ? layout.rev : Math.max(0, rev);
      var liveFolder = folderById(folderId);
      if (!liveFolder) {
        host.toast && host.toast('This folder was already deleted elsewhere.', 'warn');
        return;
      }
      var fp = permissions(curRole(), { kind: 'folder', locked: liveFolder.locked, hasLockedChild: folderHasLockedChild(liveFolder) });
      if (!fp.canDeleteFolder) {
        host.toast && host.toast('This folder can no longer be deleted.', 'warn');
        return;
      }
      if (!liveFolder.item_count) { deleteFolder(liveFolder.id, 'move_to_top', openedRev); return; }
      var curFolder = liveFolder;
      var busy = false;
      var titleEl = makeNode(doc, 'div', { class: 'atrium-pop-title' });
      var descEl = makeNode(doc, 'p', { class: 'atrium-confirm-desc' });
      var warnEl = makeNode(doc, 'p', { class: 'atrium-picker-warn', hidden: true });
      var errEl = makeNode(doc, 'p', { class: 'atrium-picker-err', hidden: true });
      var moveBtn = makeNode(doc, 'button', { type: 'button', class: 'atrium-menu-item', text: 'Move apps to top bar & delete' });
      var unpinBtn = makeNode(doc, 'button', { type: 'button', class: 'atrium-menu-item is-danger', text: 'Unpin apps & delete folder' });

      function paintConfirm() {
        titleEl.textContent = 'Delete "' + curFolder.name + '"';
        descEl.textContent = describeFolderContents(curFolder);
      }
      function setDisabled(dis) {
        moveBtn.disabled = dis;
        unpinBtn.disabled = dis;
      }
      function runDelete(mode) {
        if (busy) return;
        busy = true;
        errEl.hidden = true;
        warnEl.hidden = true;
        setDisabled(true);
        applyOps([{ op: 'folder_delete', folder_id: curFolder.id, items: mode }], {
          expectedRev: openedRev,
          onSuccess: function () {
            busy = false;
            closeTopPopover(true);
            notifyLive('Folder deleted.');
          },
          onStaleRev: function (freshLayout) {
            busy = false;
            var updated = null;
            if (freshLayout && Array.isArray(freshLayout.folders)) {
              for (var i = 0; i < freshLayout.folders.length; i++) {
                if (freshLayout.folders[i].id === curFolder.id) { updated = freshLayout.folders[i]; break; }
              }
            }
            if (!updated) {
              errEl.textContent = 'This folder was already deleted elsewhere.';
              errEl.hidden = false;
              setDisabled(true);
              return;
            }
            curFolder = updated;
            openedRev = freshLayout.rev;
            paintConfirm();
            var fp = permissions(curRole(), { kind: 'folder', locked: updated.locked, hasLockedChild: folderHasLockedChild(updated) });
            if (!fp.canDeleteFolder) {
              errEl.textContent = 'This folder can no longer be deleted (locked elsewhere).';
              errEl.hidden = false;
              setDisabled(true);
              return;
            }
            setDisabled(false);
            warnEl.textContent = 'Folder contents changed elsewhere (now ' + describeFolderContents(updated) + '). Review the updated list and choose again to confirm.';
            warnEl.hidden = false;
          },
          onError: function (msg) {
            busy = false;
            setDisabled(false);
            errEl.textContent = msg;
            errEl.hidden = false;
          },
        });
      }
      moveBtn.addEventListener('click', function (ev) { ev.stopPropagation(); runDelete('move_to_top'); });
      unpinBtn.addEventListener('click', function (ev) { ev.stopPropagation(); runDelete('unpin'); });

      paintConfirm();
      var form = makeNode(doc, 'div', { class: 'atrium-picker-form' }, [
        titleEl,
        makeNode(doc, 'div', { class: 'atrium-picker-body' }, [
          descEl,
          warnEl,
          errEl,
          makeNode(doc, 'div', { class: 'atrium-confirm-acts' }, [moveBtn, unpinBtn]),
        ]),
        makeNode(doc, 'div', { class: 'atrium-picker-foot' }, [
          makeNode(doc, 'span', { class: 'atrium-spacer' }),
          makeNode(doc, 'button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: function () { closeTopPopover(true); } }),
        ]),
      ]);
      var pop = makeNode(doc, 'div', { class: 'atrium-pop is-picker', role: 'dialog', 'aria-label': 'Delete folder' }, [form]);
      pushPopover('confirm', pop, anchor, { folderId: liveFolder.id }, ['menu', 'picker', 'rename', 'confirm'], focusKey || ('folder:' + liveFolder.id));
      moveBtn.focus({ preventScroll: true });
    }
    function deleteFolder(folderId, mode, expectedRev) {
      applyOps([{ op: 'folder_delete', folder_id: folderId, items: mode }], {
        expectedRev: expectedRev,
        onSuccess: function () { notifyLive('Folder deleted.'); },
      });
    }
    function unpinItem(itemId, isRemote) {
      if (isRemote && activeRemoteLaunch && activeRemoteLaunch.remoteItemId === Number(itemId)) {
        cancelRemoteLaunch(false);
      }
      var op = isRemote
        ? { op: 'remote_unpin', remote_item_id: Number(itemId) }
        : { op: 'unpin', item_id: Number(itemId) };
      applyOps([op], {
        onSuccess: function () { notifyLive('Removed from Atrium.'); },
      });
    }
    function setLocked(kind, id, locked) {
      applyOps([{ op: 'lock', target: { kind: kind, id: id }, locked: !!locked }]);
    }

    function openRenameDialog(folderOrId, anchor, focusKey) {
      var folderId = (folderOrId && typeof folderOrId === 'object') ? folderOrId.id : Number(folderOrId);
      var openedRev = layout && typeof layout.rev === 'number' ? layout.rev : Math.max(0, rev);
      var liveFolder = folderById(folderId);
      if (!liveFolder) {
        host.toast && host.toast('This folder was deleted elsewhere.', 'warn');
        return;
      }
      var fp = permissions(curRole(), { kind: 'folder', locked: liveFolder.locked, hasLockedChild: folderHasLockedChild(liveFolder) });
      if (!fp.canEdit) {
        host.toast && host.toast('This folder can no longer be edited.', 'warn');
        return;
      }
      var curFolder = liveFolder;
      var busy = false;
      var input = makeNode(doc, 'input', {
        type: 'text',
        class: 'atrium-picker-input',
        maxlength: String(TEXT_MAX),
        value: liveFolder.name,
        'aria-label': 'Folder name',
      });
      var warnEl = makeNode(doc, 'p', { class: 'atrium-picker-warn', hidden: true });
      var errEl = makeNode(doc, 'p', { class: 'atrium-picker-err', hidden: true });
      var saveBtn = makeNode(doc, 'button', { type: 'submit', class: 'primary ctl-face', text: 'Save' });
      var form = makeNode(doc, 'form', {
        class: 'atrium-picker-form',
        onsubmit: function (ev) {
          ev.preventDefault();
          if (busy) return;
          var val = input.value.trim();
          if (!val || val.length > TEXT_MAX) {
            errEl.textContent = 'Enter 1 to 40 characters.';
            errEl.hidden = false;
            return;
          }
          errEl.hidden = true;
          warnEl.hidden = true;
          busy = true;
          saveBtn.disabled = true;
          applyOps([{ op: 'folder_rename', folder_id: curFolder.id, name: val }], {
            expectedRev: openedRev,
            onSuccess: function () {
              busy = false;
              saveBtn.disabled = false;
              closeTopPopover(true);
            },
            onStaleRev: function (freshLayout) {
              busy = false;
              var updated = null;
              if (freshLayout && Array.isArray(freshLayout.folders)) {
                for (var i = 0; i < freshLayout.folders.length; i++) {
                  if (freshLayout.folders[i].id === curFolder.id) { updated = freshLayout.folders[i]; break; }
                }
              }
              if (!updated) {
                errEl.textContent = 'This folder was deleted elsewhere.';
                errEl.hidden = false;
                saveBtn.disabled = true;
                return;
              }
              curFolder = updated;
              openedRev = freshLayout.rev;
              saveBtn.disabled = false;
              warnEl.textContent = 'Atrium changed elsewhere (folder is now "' + updated.name + '"). Your draft is preserved — click Save again to apply.';
              warnEl.hidden = false;
            },
            onError: function (msg) {
              busy = false;
              saveBtn.disabled = false;
              errEl.textContent = msg;
              errEl.hidden = false;
            },
          });
        },
      }, [
        makeNode(doc, 'div', { class: 'atrium-pop-title', text: 'Rename folder' }),
        makeNode(doc, 'div', { class: 'atrium-picker-body' }, [
          input,
          warnEl,
          errEl,
        ]),
        makeNode(doc, 'div', { class: 'atrium-picker-foot' }, [
          makeNode(doc, 'span', { class: 'atrium-spacer' }),
          makeNode(doc, 'button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: function () { closeTopPopover(true); } }),
          saveBtn,
        ]),
      ]);
      var pop = makeNode(doc, 'div', { class: 'atrium-pop is-picker', role: 'dialog', 'aria-label': 'Rename folder' }, [form]);
      pushPopover('rename', pop, anchor, { folderId: liveFolder.id }, ['menu', 'picker', 'rename', 'confirm'], focusKey || ('folder:' + liveFolder.id));
      input.focus({ preventScroll: true });
      input.select();
    }

    // Shared ~320px in-place icon (Built-in + Custom library) + tone + label picker.
    function openPicker(opts) {
      var mode = opts.mode === 'edit' ? 'edit' : 'pin';
      var isRemPicker = !!opts.remote;
      if (isRemPicker && !isOwnerRole()) {
        host.toast && host.toast('Only the Owner may manage remote Atrium pins.', 'warn');
        return;
      }
      var openedRev = layout && typeof layout.rev === 'number' ? layout.rev : Math.max(0, rev);
      var item = null;
      var editPerms = null;
      if (mode === 'edit') {
        var itemId = opts.itemId != null ? Number(opts.itemId) : (opts.item ? opts.item.id : null);
        item = itemId != null ? (isRemPicker ? remoteItemById(itemId) : itemById(itemId)) : null;
        if (!item || (!isRemPicker && item.hidden)) {
          host.toast && host.toast('This item is no longer available.', 'warn');
          return;
        }
        editPerms = entryPerms({ kind: isRemPicker ? 'remote_item' : 'item', id: item.id, item: item });
        if (!editPerms.canEditLabel && !editPerms.canEditIcon) {
          host.toast && host.toast('This item can no longer be edited.', 'warn');
          return;
        }
      }
      var remOrgId = isRemPicker ? Number(mode === 'edit' ? item.saved_guest_org_id : opts.orgId) : null;
      var remConvId = isRemPicker ? Number(mode === 'edit' ? item.remote_conv_id : opts.convId) : null;
      var remOrgName = isRemPicker ? (mode === 'edit' ? remoteOrgDisplayName(item) : String(opts.orgName || ('Org #' + remOrgId))) : '';
      var canEditLabel = mode === 'pin' ? true : !!(editPerms && editPerms.canEditLabel);
      var canEditIcon = mode === 'pin' ? true : !!(editPerms && editPerms.canEditIcon);
      var mid = mode === 'edit' ? (isRemPicker ? item.remote_message_id : item.widget_message_id) : Number(opts.mid);
      var origTitle = mode === 'edit'
        ? (isRemPicker ? (item.cached_title || item.effective_label || '') : ((item.widget && item.widget.title) || item.effective_label || ''))
        : String(opts.title || '');
      var isGuestWidget = !isRemPicker && (mode === 'edit' ? !!(item.widget && item.widget.guest_written) : !!opts.isGuestAuthor);
      var suggested = resolveAutoIcon(isRemPicker ? remoteAutoIconSeed(remOrgId, mid) : mid, origTitle);
      var current = mode === 'edit' ? itemIcon(item) : { kind: 'glyph', glyph: suggested.glyph, tone: suggested.tone, ref: suggested.ref };
      var canUseCustomIcons = curRole() !== 'guest';
      var isCurrentCustom = canUseCustomIcons && current && current.kind === 'custom';
      var pickerGen = curGen();
      var pickerSessGen = curSessionGen();
      var alive = true;
      var lockedBySse = false;

      var draft = {
        label: mode === 'edit' ? (item.label || origTitle) : origTitle.slice(0, TEXT_MAX),
        kind: isCurrentCustom ? 'custom' : 'glyph',
        glyph: (!isCurrentCustom && GLYPH_SET.has(current.glyph)) ? current.glyph : suggested.glyph,
        tone: (!isCurrentCustom && PICKABLE_TONES.indexOf(current.tone) !== -1) ? current.tone : suggested.tone,
        customSha: isCurrentCustom ? current.sha256 : null,
        customFit: isCurrentCustom ? (current.fit === 'contain' ? 'contain' : 'cover') : 'cover',
        folderId: mode === 'edit' ? (item.folder_id == null ? '' : String(item.folder_id)) : '',
        tab: isCurrentCustom ? 'custom' : 'builtin',
      };

      var preview28Wrap = makeNode(doc, 'span');
      var preview48Wrap = makeNode(doc, 'span');
      var previewName = makeNode(doc, 'span', { class: 'atrium-preview-name' });
      var countEl = makeNode(doc, 'span', { class: 'tnum' });
      var input = null;
      var labelReadonlyEl = null;
      if (canEditLabel) {
        input = makeNode(doc, 'input', {
          type: 'text',
          class: 'atrium-picker-input',
          maxlength: String(TEXT_MAX),
          value: draft.label,
          'aria-label': 'Label',
        });
      } else {
        labelReadonlyEl = makeNode(doc, 'div', { class: 'atrium-picker-readonly', text: draft.label || origTitle || ('Widget #' + mid) });
      }
      var folderSelect = null;
      if (mode === 'pin' && curRole() !== 'guest' && layout && layout.folders.length) {
        var optsEls = [makeNode(doc, 'option', { value: '', text: 'Top bar' })];
        for (var fi = 0; fi < layout.folders.length; fi++) {
          var fd = layout.folders[fi];
          if (curRole() !== 'owner' && fd.locked) continue;
          optsEls.push(makeNode(doc, 'option', { value: String(fd.id), text: fd.name + (fd.item_count ? '' : ' (empty)') }));
        }
        folderSelect = makeNode(doc, 'select', { class: 'atrium-picker-select', 'aria-label': 'Folder', onchange: function () { draft.folderId = folderSelect.value; } }, optsEls);
      }

      var errEl = makeNode(doc, 'p', { class: 'atrium-picker-err', hidden: true });
      var warnEl = makeNode(doc, 'p', { class: 'atrium-picker-warn', hidden: true });
      var liveNote = makeNode(doc, 'span', { class: 'sr-only', 'aria-live': 'polite' });
      var glyphBtns = [];
      var swatchBtns = [];
      var customCellBtns = [];
      var uploadState = null; // null | { status: 'uploading'|'done'|'error', fileName, file, errorMsg }
      var renamingId = null;
      var renameBusy = false;
      var renameErrMsg = '';
      var uploadProgressTimer = null;

      var tabBuiltin = makeNode(doc, 'button', {
        type: 'button',
        role: 'tab',
        class: 'seg-btn',
        id: 'atrium-tab-builtin',
        'aria-controls': 'atrium-panel-builtin',
        'aria-selected': draft.tab === 'builtin' ? 'true' : 'false',
        tabindex: draft.tab === 'builtin' ? '0' : '-1',
        text: 'Built-in',
        onclick: function () { setTab('builtin', false); },
      });
      var customTabCount = makeNode(doc, 'span', { class: 'atrium-tab-count' });
      var tabCustom = makeNode(doc, 'button', {
        type: 'button',
        role: 'tab',
        class: 'seg-btn',
        id: 'atrium-tab-custom',
        'aria-controls': 'atrium-panel-custom',
        'aria-selected': draft.tab === 'custom' ? 'true' : 'false',
        tabindex: draft.tab === 'custom' ? '0' : '-1',
        onclick: function () { setTab('custom', false); },
      }, ['Custom', customTabCount]);
      var tabBar = makeNode(doc, 'div', {
        class: 'seg ctl-seg atrium-picker-tabs',
        role: 'tablist',
        'aria-label': 'Icon source',
      }, [tabBuiltin, tabCustom]);
      tabBar.addEventListener('keydown', function (ev) {
        if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
          ev.preventDefault();
          var next = doc.activeElement === tabBuiltin ? 'custom' : 'builtin';
          setTab(next, true);
        }
      });

      function currentDraftIcon() {
        if (draft.kind === 'custom' && draft.customSha) {
          return {
            kind: 'custom',
            sha256: draft.customSha,
            url: '/api/v1/atrium/icons/' + draft.customSha,
            fit: draft.customFit === 'contain' ? 'contain' : 'cover',
            ref: 'sha256:' + draft.customSha,
            fallback: suggested,
          };
        }
        return { kind: 'glyph', glyph: draft.glyph, tone: draft.tone, ref: 'glyph:' + draft.glyph + ':' + draft.tone };
      }

      function selectedCustomIcon() {
        if (draft.kind !== 'custom' || !draft.customSha) return null;
        return customIconBySha(draft.customSha);
      }

      function setPickerLive(msg) {
        liveNote.textContent = '';
        if (msg) liveNote.textContent = String(msg);
      }

      function setTab(next, focusTab) {
        draft.tab = next === 'custom' ? 'custom' : 'builtin';
        builtinPanel.hidden = draft.tab !== 'builtin';
        customPanel.hidden = draft.tab !== 'custom';
        tabBuiltin.setAttribute('aria-selected', draft.tab === 'builtin' ? 'true' : 'false');
        tabBuiltin.setAttribute('tabindex', draft.tab === 'builtin' ? '0' : '-1');
        tabCustom.setAttribute('aria-selected', draft.tab === 'custom' ? 'true' : 'false');
        tabCustom.setAttribute('tabindex', draft.tab === 'custom' ? '0' : '-1');
        if (focusTab) (draft.tab === 'custom' ? tabCustom : tabBuiltin).focus({ preventScroll: true });
        if (draft.tab === 'custom' && customIcons === null) {
          fetchIcons().then(function () { if (alive) paintCustomPanel(); });
        }
      }

      function paintPicker() {
        var ic = currentDraftIcon();
        preview28Wrap.replaceChildren(buildAppTile(ic, 34, { guest: isGuestWidget, remote: isRemPicker, orgState: 'connected' }));
        preview48Wrap.replaceChildren(buildAppTile(ic, 54, { guest: isGuestWidget, remote: isRemPicker, orgState: 'connected' }));
        previewName.textContent = (draft.label.trim() || origTitle || ('Widget #' + mid));
        if (canEditLabel) countEl.textContent = Array.from(draft.label).length + '/' + TEXT_MAX;
        customTabCount.textContent = customIcons && customIcons.length ? (' ' + customIcons.length) : '';
        for (var g = 0; g < glyphBtns.length; g++) {
          var gSel = draft.kind === 'glyph' && glyphBtns[g].getAttribute('data-glyph') === draft.glyph;
          glyphBtns[g].setAttribute('aria-pressed', gSel ? 'true' : 'false');
        }
        for (var s = 0; s < swatchBtns.length; s++) {
          var tSel = draft.kind === 'glyph' && swatchBtns[s].getAttribute('data-tone') === draft.tone;
          swatchBtns[s].setAttribute('aria-pressed', tSel ? 'true' : 'false');
          swatchBtns[s].textContent = tSel ? '\u2713' : '';
        }
        for (var ci = 0; ci < customCellBtns.length; ci++) {
          var sha = customCellBtns[ci].getAttribute('data-sha');
          customCellBtns[ci].setAttribute('aria-pressed', (draft.kind === 'custom' && sha === draft.customSha) ? 'true' : 'false');
        }
      }

      if (input) {
        input.addEventListener('input', function () {
          draft.label = input.value;
          paintPicker();
        });
      }

      var glyphGrid = makeNode(doc, 'div', { class: 'atrium-glyph-grid', role: 'group', 'aria-label': 'Glyph' }, GLYPH_IDS.map(function (gid) {
        var b = makeNode(doc, 'button', {
          type: 'button',
          class: 'atrium-glyph-btn ctl-face is-icon',
          'data-glyph': gid,
          'aria-label': gid,
          'aria-pressed': (draft.kind === 'glyph' && gid === draft.glyph) ? 'true' : 'false',
          onclick: function () { draft.kind = 'glyph'; draft.glyph = gid; paintPicker(); paintCustomStrip(); },
        }, [makeSvg(doc, gid, 18, 2)]);
        glyphBtns.push(b);
        return b;
      }));

      var swatchGrid = makeNode(doc, 'div', { class: 'atrium-swatch-grid', role: 'group', 'aria-label': 'Color tone' }, PICKABLE_TONES.map(function (tone) {
        var b = makeNode(doc, 'button', {
          type: 'button',
          class: 'atrium-swatch-btn',
          'data-tone': tone,
          'aria-label': TONE_LABELS[tone],
          'data-tip': TONE_LABELS[tone],
          'aria-pressed': (draft.kind === 'glyph' && tone === draft.tone) ? 'true' : 'false',
          onclick: function () { draft.kind = 'glyph'; draft.tone = tone; paintPicker(); paintCustomStrip(); },
        });
        swatchBtns.push(b);
        return b;
      }));

      var builtinPanel = makeNode(doc, 'div', {
        id: 'atrium-panel-builtin',
        role: 'tabpanel',
        'aria-labelledby': 'atrium-tab-builtin',
        class: 'atrium-tab-panel',
        hidden: draft.tab !== 'builtin',
      }, [
        makeNode(doc, 'div', null, [makeNode(doc, 'div', { class: 'atrium-picker-label', text: 'Glyph' }), glyphGrid]),
        makeNode(doc, 'div', null, [makeNode(doc, 'div', { class: 'atrium-picker-label', text: 'Tone' }), swatchGrid]),
      ]);

      var fileInput = makeNode(doc, 'input', {
        type: 'file',
        accept: 'image/png,image/jpeg,image/webp',
        class: 'sr-only',
        tabindex: '-1',
        'aria-hidden': 'true',
      });
      var customGrid = makeNode(doc, 'div', {
        class: 'atrium-custom-grid',
        role: 'group',
        'aria-label': 'Custom icons',
      });
      customGrid.addEventListener('keydown', function (ev) {
        var cells = Array.prototype.slice.call(customGrid.querySelectorAll('button:not([disabled])'));
        var idx = cells.indexOf(doc.activeElement);
        if (idx === -1 || !cells.length) return;
        var nextIdx = -1;
        if (ev.key === 'ArrowRight') nextIdx = (idx + 1) % cells.length;
        else if (ev.key === 'ArrowLeft') nextIdx = (idx + cells.length - 1) % cells.length;
        else if (ev.key === 'ArrowDown') nextIdx = Math.min(cells.length - 1, idx + 5);
        else if (ev.key === 'ArrowUp') nextIdx = Math.max(0, idx - 5);
        if (nextIdx !== -1 && cells[nextIdx]) {
          ev.preventDefault();
          ev.stopPropagation();
          cells[nextIdx].focus({ preventScroll: true });
        }
      });
      var customStrip = makeNode(doc, 'div', { class: 'atrium-custom-strip', hidden: true });

      function showErrWithRetry(msg, file) {
        errEl.replaceChildren(msg);
        if (file) {
          errEl.appendChild(doc.createTextNode(' '));
          errEl.appendChild(makeNode(doc, 'button', {
            type: 'button',
            class: 'quiet atrium-err-retry',
            text: 'Retry',
            onclick: function () { startIconUpload(file); },
          }));
        }
        errEl.hidden = false;
      }

      function clearErr() {
        errEl.textContent = '';
        errEl.hidden = true;
      }

      function startIconUpload(file) {
        if (!file || (uploadState && uploadState.status === 'uploading')) return;
        var mime = resolveUploadMime(file);
        if (!mime) {
          uploadState = { status: 'error', fileName: file.name || 'image', file: null, errorMsg: 'Use a PNG, JPEG or WebP image.' };
          showErrWithRetry(uploadState.errorMsg, null);
          setPickerLive(uploadState.errorMsg);
          paintCustomPanel();
          return;
        }
        if (file.size > iconLimits.max_upload_bytes) {
          var tooBig = 'That image is too large. Use PNG, JPEG or WebP up to ' + formatMb(iconLimits.max_upload_bytes) + '.';
          uploadState = { status: 'error', fileName: file.name || 'image', file: null, errorMsg: tooBig };
          showErrWithRetry(tooBig, null);
          setPickerLive(tooBig);
          paintCustomPanel();
          return;
        }
        if (uploadProgressTimer) { root.clearTimeout(uploadProgressTimer); uploadProgressTimer = null; }
        clearErr();
        warnEl.hidden = true;
        uploadState = { status: 'uploading', fileName: file.name || 'icon', file: file, errorMsg: '' };
        setPickerLive('Uploading ' + uploadState.fileName + '\u2026');
        paintCustomPanel();
        var hdrs = { 'Content-Type': mime };
        if (file.name) hdrs['X-Filename'] = encodeURIComponent(file.name);
        host.api('POST', '/api/v1/atrium/icons', file, hdrs).then(function (data) {
          if (!alive || pickerGen !== curGen() || pickerSessGen !== curSessionGen()) return;
          var icon = data && data.icon;
          if (typeof data.icons_rev === 'number' && data.icons_rev > iconsRev) iconsRev = data.icons_rev;
          if (!Array.isArray(customIcons)) customIcons = [];
          if (icon) {
            var foundIdx = -1;
            for (var i = 0; i < customIcons.length; i++) {
              if (customIcons[i].id === icon.id || customIcons[i].sha256 === icon.sha256) { foundIdx = i; break; }
            }
            if (foundIdx === -1) customIcons.unshift(icon);
            else customIcons[foundIdx] = icon;
          }
          uploadState = { status: 'done', fileName: file.name || 'icon', file: null, errorMsg: '' };
          setPickerLive(data && data.deduplicated ? 'Icon already in library and selected.' : 'Icon added.');
          paintCustomPanel();
          uploadProgressTimer = root.setTimeout(function () {
            uploadProgressTimer = null;
            if (!alive) return;
            uploadState = null;
            if (icon) {
              draft.kind = 'custom';
              draft.customSha = icon.sha256;
              draft.customFit = icon.fit === 'contain' ? 'contain' : 'cover';
            }
            paintPicker();
            paintCustomPanel();
            if (icon) {
              var chosen = customGrid.querySelector('[data-sha="' + icon.sha256 + '"]');
              if (chosen && typeof chosen.focus === 'function') chosen.focus({ preventScroll: true });
            }
          }, reducedMotion() ? 0 : 150);
        }, function (err) {
          if (!alive || pickerGen !== curGen() || pickerSessGen !== curSessionGen()) return;
          var msg = formatIconUploadError(err);
          uploadState = { status: 'error', fileName: file.name || 'icon', file: file, errorMsg: msg };
          showErrWithRetry(msg, err && err.status === 413 ? null : file);
          setPickerLive(msg);
          paintCustomPanel();
        });
      }

      fileInput.addEventListener('change', function () {
        var f = fileInput.files && fileInput.files[0];
        fileInput.value = '';
        if (f) startIconUpload(f);
      });

      function openDeleteIconConfirm(icon, anchorBtn) {
        var deleting = false;
        var dErr = makeNode(doc, 'p', { class: 'atrium-picker-err', hidden: true });
        var confirmBtn = makeNode(doc, 'button', { type: 'button', class: 'atrium-menu-item is-danger', text: 'Delete icon' });
        var usage = Number(icon.usage_count || 0);
        var copy = usage > 0
          ? ('Used by ' + usage + ' Atrium ' + (usage === 1 ? 'app. It switches back to its built-in icon.' : 'apps. They switch back to their built-in icons.') + " This can't be undone.")
          : "Remove this custom icon from the shared library. This can't be undone.";
        var fbPreview = makeNode(doc, 'div', { class: 'atrium-del-preview' }, [
          buildAppTile({ kind: 'custom', sha256: icon.sha256, url: icon.url, fit: icon.fit, ref: icon.icon_ref, fallback: suggested }, 34, {}),
          makeNode(doc, 'span', { class: 'atrium-del-arrow', 'aria-hidden': 'true', text: '\u2192' }),
          buildAppTile(suggested, 34, {}),
        ]);
        confirmBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          if (deleting) return;
          deleting = true;
          confirmBtn.disabled = true;
          dErr.hidden = true;
          var q = usage > 0 ? '?force=1' : '';
          host.api('DELETE', '/api/v1/atrium/icons/' + icon.id + q).then(function (res) {
            if (pickerGen !== curGen() || pickerSessGen !== curSessionGen()) return;
            if (res && typeof res.icons_rev === 'number' && res.icons_rev > iconsRev) iconsRev = res.icons_rev;
            if (Array.isArray(customIcons)) {
              customIcons = customIcons.filter(function (x) { return x.id !== icon.id; });
            }
            if (usage > 0) fetchLayout();
            closeTopPopover(true);
            if (!alive) return;
            if (draft.kind === 'custom' && draft.customSha === icon.sha256) {
              draft.kind = 'glyph';
              draft.customSha = null;
              draft.glyph = suggested.glyph;
              draft.tone = suggested.tone;
            }
            if (renamingId === icon.id) renamingId = null;
            paintPicker();
            paintCustomPanel();
            setPickerLive('Icon deleted.');
            var uploadBtn = customGrid.querySelector('.atrium-upload-cell');
            if (uploadBtn && typeof uploadBtn.focus === 'function') uploadBtn.focus({ preventScroll: true });
          }, function (err) {
            deleting = false;
            confirmBtn.disabled = false;
            dErr.textContent = errMessage(err, 'Could not delete icon.');
            dErr.hidden = false;
          });
        });
        var box = makeNode(doc, 'div', { class: 'atrium-picker-form' }, [
          makeNode(doc, 'div', { class: 'atrium-pop-title', text: 'Delete "' + icon.name + '"' }),
          makeNode(doc, 'div', { class: 'atrium-picker-body' }, [
            usage > 0 ? fbPreview : null,
            makeNode(doc, 'p', { class: 'atrium-confirm-desc', text: copy }),
            dErr,
            makeNode(doc, 'div', { class: 'atrium-confirm-acts' }, [confirmBtn]),
          ]),
          makeNode(doc, 'div', { class: 'atrium-picker-foot' }, [
            makeNode(doc, 'span', { class: 'atrium-spacer' }),
            makeNode(doc, 'button', { type: 'button', class: 'quiet', text: 'Cancel', onclick: function () { closeTopPopover(true); } }),
          ]),
        ]);
        var dPop = makeNode(doc, 'div', { class: 'atrium-pop is-picker', role: 'dialog', 'aria-label': 'Delete custom icon' }, [box]);
        pushPopover('confirm', dPop, anchorBtn, { iconId: icon.id }, ['confirm'], 'icon-del:' + icon.id);
        confirmBtn.focus({ preventScroll: true });
      }

      function paintCustomStrip() {
        var sel = selectedCustomIcon();
        if (!sel || draft.tab !== 'custom') {
          customStrip.replaceChildren();
          customStrip.hidden = true;
          return;
        }
        customStrip.hidden = false;
        if (renamingId === sel.id) {
          var rInput = makeNode(doc, 'input', {
            type: 'text',
            class: 'atrium-picker-input',
            maxlength: String(TEXT_MAX),
            value: sel.name,
            'aria-label': 'Icon name',
          });
          var rErr = makeNode(doc, 'p', { class: 'atrium-picker-err', hidden: !renameErrMsg, text: renameErrMsg });
          var rSave = makeNode(doc, 'button', { type: 'button', class: 'primary atrium-strip-btn ctl-face', text: 'Save', disabled: renameBusy });
          var doRename = function () {
            if (renameBusy) return;
            var nm = rInput.value.trim();
            if (!nm || Array.from(nm).length > TEXT_MAX) {
              renameErrMsg = 'Enter 1 to 40 characters.';
              rErr.textContent = renameErrMsg;
              rErr.hidden = false;
              return;
            }
            renameBusy = true;
            renameErrMsg = '';
            rSave.disabled = true;
            host.api('PATCH', '/api/v1/atrium/icons/' + sel.id, { name: nm }).then(function (data) {
              renameBusy = false;
              if (!alive || pickerGen !== curGen() || pickerSessGen !== curSessionGen()) return;
              if (data && typeof data.icons_rev === 'number' && data.icons_rev > iconsRev) iconsRev = data.icons_rev;
              if (data && data.icon && Array.isArray(customIcons)) {
                for (var i = 0; i < customIcons.length; i++) {
                  if (customIcons[i].id === data.icon.id) customIcons[i] = data.icon;
                }
              }
              renamingId = null;
              paintCustomPanel();
              setPickerLive('Icon renamed.');
            }, function (err) {
              renameBusy = false;
              rSave.disabled = false;
              renameErrMsg = errMessage(err, 'Could not rename icon.');
              rErr.textContent = renameErrMsg;
              rErr.hidden = false;
            });
          };
          rSave.addEventListener('click', doRename);
          rInput.addEventListener('keydown', function (ev) {
            if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); doRename(); }
            if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); renamingId = null; renameErrMsg = ''; paintCustomStrip(); }
          });
          customStrip.replaceChildren(
            makeNode(doc, 'div', { class: 'atrium-strip-rename' }, [
              rInput,
              makeNode(doc, 'div', { class: 'atrium-strip-acts' }, [
                makeNode(doc, 'button', {
                  type: 'button',
                  class: 'quiet atrium-strip-btn ctl-face',
                  text: 'Cancel',
                  onclick: function () { renamingId = null; renameErrMsg = ''; paintCustomStrip(); },
                }),
                rSave,
              ]),
              rErr,
            ])
          );
          rInput.focus({ preventScroll: true });
          rInput.select();
          return;
        }
        var viewerId = curViewerId();
        var byWho = (viewerId != null && Number(sel.uploaded_by) === Number(viewerId))
          ? 'By you'
          : (sel.uploaded_by_handle ? ('By @' + sel.uploaded_by_handle) : 'Shared');
        var usedTxt = sel.usage_count > 0 ? (' \u00b7 in ' + sel.usage_count + ' ' + (sel.usage_count === 1 ? 'app' : 'apps')) : '';
        var acts = null;
        if (sel.can_manage) {
          acts = makeNode(doc, 'div', { class: 'atrium-strip-acts' }, [
            makeNode(doc, 'button', {
              type: 'button',
              class: 'quiet atrium-strip-btn ctl-face',
              text: 'Rename',
              onclick: function () { renamingId = sel.id; renameErrMsg = ''; paintCustomStrip(); },
            }),
            makeNode(doc, 'button', {
              type: 'button',
              class: 'quiet atrium-strip-btn is-danger ctl-face',
              'data-at-pop-act': 'icon-del:' + sel.id,
              text: 'Delete',
              onclick: function (ev) { openDeleteIconConfirm(sel, ev.currentTarget); },
            }),
          ]);
        }
        customStrip.replaceChildren(
          makeNode(doc, 'div', { class: 'atrium-strip-row' }, [
            makeNode(doc, 'div', { class: 'atrium-strip-meta' }, [
              makeNode(doc, 'span', { class: 'atrium-strip-name', text: sel.name }),
              makeNode(doc, 'span', { class: 'atrium-strip-sub', text: byWho + usedTxt }),
            ]),
            acts,
          ])
        );
      }

      function paintCustomPanel() {
        customCellBtns = [];
        var kids = [];
        var uploadBtn = makeNode(doc, 'button', {
          type: 'button',
          class: 'atrium-custom-cell atrium-upload-cell',
          'aria-label': 'Upload custom icon',
          disabled: !!(uploadState && uploadState.status === 'uploading'),
          onclick: function () { fileInput.click(); },
        }, [
          makeNode(doc, 'span', { class: 'atrium-upload-ico', 'aria-hidden': 'true', text: '\u2191' }),
          makeNode(doc, 'span', { class: 'atrium-upload-lbl', text: 'Upload' }),
        ]);
        kids.push(uploadBtn);
        if (uploadState) {
          var progCls = 'atrium-upload-prog' + (uploadState.status === 'done' ? ' is-done' : (uploadState.status === 'error' ? ' is-error' : ''));
          var pCellCls = 'atrium-custom-cell atrium-upload-slot' + (uploadState.status === 'error' ? ' is-error' : '');
          kids.push(makeNode(doc, 'div', { class: pCellCls, 'aria-hidden': 'true' }, [
            makeNode(doc, 'span', { class: 'atrium-tile is-custom is-slot-tile' }, [
              uploadState.status === 'error'
                ? makeNode(doc, 'span', { class: 'atrium-slot-bang', text: '!' })
                : makeNode(doc, 'span', { class: 'atrium-art is-loading' }),
            ]),
            makeNode(doc, 'span', { class: progCls }),
          ]));
        }
        var list = Array.isArray(customIcons) ? customIcons : [];
        if (list.length === 0 && !uploadState) {
          kids.push(makeNode(doc, 'div', {
            class: 'atrium-custom-empty',
            text: customIcons === null ? 'Loading\u2026' : 'No custom icons yet',
          }));
        }
        for (var i = 0; i < list.length; i++) {
          (function (ic) {
            var isSel = draft.kind === 'custom' && draft.customSha === ic.sha256;
            var cellKids = [
              buildAppTile({
                kind: 'custom',
                sha256: ic.sha256,
                url: ic.url,
                fit: ic.fit,
                ref: ic.icon_ref,
                fallback: suggested,
              }, 36, {}),
            ];
            if (ic.usage_count > 0) {
              cellKids.push(makeNode(doc, 'span', { class: 'atrium-usage-badge tnum', text: String(ic.usage_count), 'aria-hidden': 'true' }));
            }
            var btn = makeNode(doc, 'button', {
              type: 'button',
              class: 'atrium-custom-cell',
              'data-sha': ic.sha256,
              'aria-label': ic.name + (ic.usage_count > 0 ? (', in ' + ic.usage_count + ' ' + (ic.usage_count === 1 ? 'app' : 'apps')) : ''),
              'aria-pressed': isSel ? 'true' : 'false',
              onclick: function () {
                draft.kind = 'custom';
                draft.customSha = ic.sha256;
                draft.customFit = ic.fit === 'contain' ? 'contain' : 'cover';
                paintPicker();
                paintCustomStrip();
              },
            }, cellKids);
            customCellBtns.push(btn);
            kids.push(btn);
          })(list[i]);
        }
        customGrid.replaceChildren.apply(customGrid, kids);
        customTabCount.textContent = list.length ? (' ' + list.length) : '';
        paintCustomStrip();
      }

      var customPanel = makeNode(doc, 'div', {
        id: 'atrium-panel-custom',
        role: 'tabpanel',
        'aria-labelledby': 'atrium-tab-custom',
        class: 'atrium-tab-panel',
        hidden: draft.tab !== 'custom',
      }, [
        makeNode(doc, 'div', { class: 'atrium-custom-head' }, [
          makeNode(doc, 'span', { text: 'Shared library' }),
          makeNode(doc, 'span', { class: 'atrium-custom-types', text: 'PNG \u00b7 JPEG \u00b7 WebP' }),
        ]),
        fileInput,
        customGrid,
        customStrip,
      ]);
      customPanel.addEventListener('dragover', function (ev) {
        if (!ev.dataTransfer || !ev.dataTransfer.types || Array.prototype.indexOf.call(ev.dataTransfer.types, 'Files') === -1) return;
        ev.preventDefault();
        customPanel.classList.add('is-dragover');
      });
      customPanel.addEventListener('dragleave', function (ev) {
        if (!customPanel.contains(ev.relatedTarget)) customPanel.classList.remove('is-dragover');
      });
      customPanel.addEventListener('drop', function (ev) {
        ev.preventDefault();
        customPanel.classList.remove('is-dragover');
        var f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        if (f) startIconUpload(f);
      });

      var busy = false;
      var saveBtn = makeNode(doc, 'button', { type: 'submit', class: 'primary ctl-face', text: mode === 'pin' ? 'Pin' : 'Save' });
      var form = makeNode(doc, 'form', {
        class: 'atrium-picker-form',
        onsubmit: function (ev) {
          ev.preventDefault();
          if (busy || lockedBySse) return;
          var cleanedLabel = canEditLabel ? draft.label.trim() : (item.label || origTitle);
          if (canEditLabel && (!cleanedLabel || Array.from(cleanedLabel).length > TEXT_MAX)) {
            errEl.textContent = 'Label must be 1 to 40 characters.';
            errEl.hidden = false;
            return;
          }
          clearErr();
          warnEl.hidden = true;
          busy = true;
          saveBtn.disabled = true;
          var iconRef = (draft.kind === 'custom' && draft.customSha)
            ? ('sha256:' + draft.customSha)
            : ('glyph:' + draft.glyph + ':' + draft.tone);
          var ops;
          if (mode === 'pin') {
            var fid = draft.folderId ? Number(draft.folderId) : null;
            if (isRemPicker) {
              var cleanCached = origTitle.trim().slice(0, 80);
              ops = [{
                op: 'remote_pin',
                saved_guest_org_id: remOrgId,
                remote_conv_id: remConvId,
                remote_message_id: mid,
                cached_title: cleanCached || null,
                label: cleanedLabel,
                icon_ref: iconRef,
                folder_id: fid,
                before: null,
              }];
            } else {
              ops = [{ op: 'pin', widget_message_id: mid, label: cleanedLabel, icon_ref: iconRef, folder_id: fid, before: null }];
            }
          } else {
            ops = [];
            if (isRemPicker) {
              if (canEditLabel && cleanedLabel !== (item.label || origTitle)) ops.push({ op: 'remote_set_label', remote_item_id: item.id, label: cleanedLabel });
              if (canEditIcon && iconRef !== item.icon_ref) ops.push({ op: 'remote_set_icon', remote_item_id: item.id, icon_ref: iconRef });
            } else {
              if (canEditLabel && cleanedLabel !== (item.label || origTitle)) ops.push({ op: 'set_label', item_id: item.id, label: cleanedLabel });
              if (canEditIcon && iconRef !== item.icon_ref) ops.push({ op: 'set_icon', item_id: item.id, icon_ref: iconRef });
            }
          }
          var handleStale = function (freshLayout) {
            busy = false;
            if (mode === 'edit') {
              var updated = null;
              var pool = freshLayout && (isRemPicker ? freshLayout.remote_items : freshLayout.items);
              if (Array.isArray(pool)) {
                for (var i = 0; i < pool.length; i++) {
                  if (pool[i].id === item.id) { updated = pool[i]; break; }
                }
              }
              if (!updated) {
                errEl.textContent = 'This item was removed elsewhere.';
                errEl.hidden = false;
                saveBtn.disabled = true;
                return;
              }
              item = updated;
              var np = entryPerms({ kind: isRemPicker ? 'remote_item' : 'item', id: item.id, item: item });
              if (!np.canEditIcon && !np.canEditLabel) {
                lockedBySse = true;
                saveBtn.disabled = true;
                warnEl.textContent = 'Locked by the Owner';
                warnEl.hidden = false;
                return;
              }
            }
            if (freshLayout && typeof freshLayout.rev === 'number') openedRev = freshLayout.rev;
            saveBtn.disabled = false;
            warnEl.textContent = 'Atrium changed elsewhere. Your draft is preserved \u2014 review and click ' + (mode === 'pin' ? 'Pin' : 'Save') + ' again to apply.';
            warnEl.hidden = false;
            paintPicker();
          };
          var doSave = function () {
            if (layout && rev > openedRev) {
              handleStale(layout);
              return;
            }
            if (mode === 'edit' && !ops.length) {
              busy = false;
              saveBtn.disabled = false;
              closeTopPopover(true);
              return;
            }
            applyOps(ops, {
              expectedRev: openedRev,
              onSuccess: function () {
                busy = false;
                saveBtn.disabled = false;
                closeTopPopover(true);
                notifyLive(mode === 'pin' ? 'Pinned to Atrium.' : 'Atrium icon updated.');
              },
              onStaleRev: handleStale,
              onError: function (msg) {
                busy = false;
                saveBtn.disabled = lockedBySse;
                errEl.textContent = msg;
                errEl.hidden = false;
              },
            });
          };
          if (layout === null) {
            fetchLayout().then(function () {
              if (layout && typeof layout.rev === 'number') openedRev = layout.rev;
              doSave();
            });
          } else {
            doSave();
          }
        },
      }, [
        makeNode(doc, 'div', { class: 'atrium-pop-title', text: mode === 'pin' ? 'Pin to Atrium' : 'Customize icon' }),
        makeNode(doc, 'div', { class: 'atrium-picker-body' }, [
          makeNode(doc, 'div', { class: 'atrium-picker-preview' }, [
            preview48Wrap,
            preview28Wrap,
            makeNode(doc, 'div', { class: 'atrium-preview-meta' }, [
              previewName,
              (isGuestWidget || (isRemPicker && remOrgName)) ? makeNode(doc, 'span', { class: 'atrium-pill-row' }, [
                isGuestWidget ? makeNode(doc, 'span', { class: 'atrium-badge-pill is-guest', text: 'Guest' }) : null,
                isRemPicker && remOrgName ? makeNode(doc, 'span', { class: 'atrium-badge-pill is-org', text: remOrgName }) : null,
              ]) : null,
            ]),
          ]),
          makeNode(doc, 'div', null, [
            makeNode(doc, 'div', { class: 'atrium-field-head' }, [
              makeNode(doc, 'span', { text: 'Label' }),
              canEditLabel ? countEl : makeNode(doc, 'span', { class: 'atrium-readonly-hint', text: 'Only the pinner or Owner can rename' }),
            ]),
            canEditLabel ? input : labelReadonlyEl,
          ]),
          folderSelect ? makeNode(doc, 'div', null, [
            makeNode(doc, 'div', { class: 'atrium-picker-label', text: 'Place in' }),
            folderSelect,
          ]) : null,
          canUseCustomIcons ? tabBar : null,
          builtinPanel,
          canUseCustomIcons ? customPanel : null,
          warnEl,
          errEl,
          liveNote,
        ]),
        makeNode(doc, 'div', { class: 'atrium-picker-foot' }, [
          makeNode(doc, 'button', {
            type: 'button',
            class: 'quiet ctl-face',
            text: 'Reset',
            onclick: function () {
              if (canEditLabel) {
                draft.label = origTitle.slice(0, TEXT_MAX);
                if (input) input.value = draft.label;
              }
              draft.kind = 'glyph';
              draft.glyph = suggested.glyph;
              draft.tone = suggested.tone;
              draft.customSha = null;
              warnEl.hidden = true;
              clearErr();
              setTab('builtin', false);
              paintPicker();
              paintCustomStrip();
            },
          }),
          makeNode(doc, 'span', { class: 'atrium-spacer' }),
          makeNode(doc, 'button', { type: 'button', class: 'quiet ctl-face', text: 'Cancel', onclick: function () { closeTopPopover(true); } }),
          saveBtn,
        ]),
      ]);

      activePickerHooks = {
        onLayoutRefresh: function () {
          if (!alive || mode !== 'edit') return;
          var freshItem = isRemPicker ? remoteItemById(item.id) : itemById(item.id);
          if (!freshItem) {
            lockedBySse = true;
            saveBtn.disabled = true;
            warnEl.textContent = 'This item was removed elsewhere.';
            warnEl.hidden = false;
            return;
          }
          var np = entryPerms({ kind: isRemPicker ? 'remote_item' : 'item', id: freshItem.id, item: freshItem });
          if (!np.canEditIcon && !np.canEditLabel) {
            lockedBySse = true;
            saveBtn.disabled = true;
            warnEl.textContent = 'Locked by the Owner';
            warnEl.hidden = false;
          }
        },
        onIconsRefresh: function () {
          if (!alive) return;
          if (draft.kind === 'custom' && draft.customSha && Array.isArray(customIcons) && !customIconBySha(draft.customSha)) {
            draft.kind = 'glyph';
            draft.customSha = null;
            draft.glyph = suggested.glyph;
            draft.tone = suggested.tone;
            warnEl.textContent = 'This icon was deleted';
            warnEl.hidden = false;
          }
          paintPicker();
          paintCustomPanel();
        },
      };

      if (canUseCustomIcons) paintCustomPanel();
      paintPicker();
      var pop = makeNode(doc, 'div', { class: 'atrium-pop is-picker', role: 'dialog', 'aria-label': mode === 'pin' ? 'Pin to Atrium' : 'Customize Atrium icon' }, [form]);
      var pickerFocusKey = isRemPicker
        ? (mode === 'edit' ? ('remote_item:' + item.id) : ('remote_pin:' + remOrgId + ':' + mid))
        : (mode === 'edit' ? ('item:' + item.id) : ('mid:' + mid));
      pushPopover('picker', pop, opts.anchor, { mode: mode, mid: mid, remote: isRemPicker }, ['menu', 'picker', 'rename', 'confirm', 'fallback'], pickerFocusKey);
      var origRemove = pop.remove.bind(pop);
      pop.remove = function () {
        alive = false;
        if (uploadProgressTimer) { root.clearTimeout(uploadProgressTimer); uploadProgressTimer = null; }
        origRemove();
      };
      if (canUseCustomIcons && draft.tab === 'custom') {
        fetchIcons().then(function () { if (alive) paintCustomPanel(); });
      }
      if (input) {
        input.focus({ preventScroll: true });
        input.select();
      } else {
        var initFocusEl = canUseCustomIcons ? (draft.tab === 'custom' ? tabCustom : tabBuiltin) : glyphBtns[0];
        if (initFocusEl) initFocusEl.focus({ preventScroll: true });
      }
    }

    // === Header lines (Task #461) ===
    // Widgets the Owner has turned on, drawn over the empty part of the header. The line is not part of the row's layout, so
    // it never takes an app's place. What it says comes from the server, or from an open widget in this tab.
    var LINE_ROOMY = 170;                                  // with less room than this, Search becomes an icon
    // Search and the strip beside the tabs count as one, however wide Search is (Task #561). The strip stays free for the
    // agent capsule and for a figure. As an icon Search leaves its width to the lines.
    var SEARCH_ROOM = 180;
    var lineKeep = [], lineSpared = 0;                     // what the forms of a capsule need there, from the last tab on, and what the lines gave up for it
    var LINE_SAVE_MS = 5000, LINE_SAVE_MAX_MS = 300000, LINE_GAP = 9;
    var bar = { rev: -1, items: [] };
    var barWanted = -1, barFetching = false, barAgain = false;
    var barCode = new Map();                               // mid -> the code last seen: other code may have another author
    var lineLast = new Map();                              // mid -> the latest line of an open widget { doc, json, at, taint, fresh, gone }
    var lineSaves = new Map();                             // mid -> { want, busy, out, mixed, at, fails, timer }
    var lineBox = null, lineProbe = null, lineCard = null, lineTimer = 0, lineHeld = 0;
    var lineBtns = new Map();                              // mid -> { btn, sig, spans }
    var lineFree = -1, lineRoom = -1, lineShape = '', lineTight = { key: '', on: false }, lineSeq = 0;
    var lineFonts = false, lineAlone = false;
    // Task #526: a window of 1024 px or more shows every widget of the bar, a narrower one those the Owner wants there as
    // well. For the others nothing is fetched, timed or drawn in it.
    var lineMedia = root.matchMedia ? root.matchMedia('(min-width: 1024px)') : null;
    var lineIds = '';                                      // the widgets that are drawn
    var lineAway = false, lineMissed = false;              // the header is not on show (on a phone a chat fills the screen); it missed news
    var lineAsks = new Map();                              // mid -> { want, again }: a "Show on mobile" on its way to the server, and whether it was pressed again since
    // Task #514: at most one figure, that of the first widget that has one, in the strip between the tabs and the lines.
    var RUN = { roam: 120, still: 60, gap: 12, near: 8 };  // px of the strip to walk in and to sit in; px kept free beside it, and in a short row
    var run = { mid: 0, state: 'hidden', left: 0, width: 0 }, runFig = null, runCell = null, runLoading = null;
    // Task #517: a figure is large and hardly ever changes. A line only says which one it is, by its fingerprint: runway is
    // { sha, mode, label } in every line of this file, and the figures themselves are in runPacks.
    var runPacks = new Map();                              // sha -> { sha, data }
    var runPack = null, runShown = '', runAsked = null;    // the one in the header, how it was given to it, and the request for the next one
    var runTell = new Map();                               // mid -> { over, tell, sig }: open widgets that want to know how it stands
    var runCalls = null, runTyped = -Infinity, runFoot = 0;
    var runCalm = root.matchMedia ? root.matchMedia('(prefers-reduced-motion: reduce)') : null;
    // Task #505: live public state cache for { widget, field } pieces in the Owner's header bar.
    // Keyed by `${targetMid}:${barMid}` so each header-bar widget fetches with `?by=<barMid>` under its own dual-principal ACL.
    var lineWatchData = new Map();     // key -> { ok: boolean, pub: object | null }
    var lineWatchInflight = new Map(); // key -> Promise
    var lineWatchRefetch = new Set();  // key -> re-fetch queued while inflight
    var lineWatchRefs = new Map();     // key -> { targetMid: number, barMid: number }
    var lineWatchGen = 0;

    function lineWatchKey(targetMid, barMid) {
      return targetMid + ':' + barMid;
    }

    function lineLookupFor(barMid) {
      return function (targetMid) {
        var entry = lineWatchData.get(lineWatchKey(targetMid, barMid));
        return entry && entry.ok ? entry.pub : null;
      };
    }

    function collectLineWidgetRefs() {
      var refs = new Map();
      lineItems().forEach(function (it) {
        var barMid = Number(it && it.message_id);
        var docObj = lineDoc(it);
        if (!docObj || !Number.isSafeInteger(barMid) || barMid <= 0) return;
        lineDocWidgetIds(docObj).forEach(function (targetMid) {
          refs.set(lineWatchKey(targetMid, barMid), { targetMid: targetMid, barMid: barMid });
        });
      });
      return refs;
    }

    function fetchLineWidget(targetMid, barMid) {
      var k = lineWatchKey(targetMid, barMid);
      if (!isOwnerRole() || !lineHere(barItem(barMid)) || !lineWatchRefs.has(k)) return;
      if (lineAway) { lineMissed = true; return; }
      if (lineWatchInflight.has(k)) { lineWatchRefetch.add(k); return; }
      var gen = curGen(), sessGen = curSessionGen(), wGen = lineWatchGen;
      var p = host.api('GET', '/api/v1/messages/' + targetMid + '/widget/public?by=' + barMid).then(function (res) {
        if (gen !== curGen() || sessGen !== curSessionGen() || wGen !== lineWatchGen || !lineWatchRefs.has(k)) return;
        var pub = res && typeof res === 'object' && res.public && typeof res.public === 'object' ? res.public : {};
        lineWatchData.set(k, { ok: true, pub: pub });
        if (lineBox) lineTick();                             // in place while only digits change, so a meter glides
        else lineSync(true);
      }, function () {
        if (gen !== curGen() || sessGen !== curSessionGen() || wGen !== lineWatchGen || !lineWatchRefs.has(k)) return;
        lineWatchData.set(k, { ok: false, pub: null });
        if (lineBox) lineTick();
        else lineSync(true);
      }).finally(function () {
        if (lineWatchInflight.get(k) === p) lineWatchInflight.delete(k);
        if (lineWatchRefetch.delete(k) && gen === curGen() && sessGen === curSessionGen()
            && wGen === lineWatchGen && lineWatchRefs.has(k)) {
          fetchLineWidget(targetMid, barMid);
        }
      });
      lineWatchInflight.set(k, p);
    }

    function syncLineWidgetRefs(forceAll) {
      var next = collectLineWidgetRefs();
      lineWatchRefs.forEach(function (_ref, k) {
        if (!next.has(k)) {
          lineWatchData.delete(k);
          lineWatchRefetch.delete(k);
        }
      });
      lineWatchRefs = next;
      next.forEach(function (ref, k) {
        if (forceAll || (!lineWatchData.has(k) && !lineWatchInflight.has(k))) {
          fetchLineWidget(ref.targetMid, ref.barMid);
        }
      });
    }

    function refreshLineWidgets() {
      if (!isOwnerRole() || !lineWatchRefs.size) return;
      lineWatchRefs.forEach(function (ref) { fetchLineWidget(ref.targetMid, ref.barMid); });
    }

    function lineWide() { return !!(lineMedia && lineMedia.matches); }
    function lineHere(it) { return !!it && (it.mobile === true || lineWide()); }
    // Calendar preferences live in the Owner's layout. The next event is kept
    // only in memory, separate from all widget documents and their caches.
    var calendarDialog = null, calendarEvent = null, calendarRead = null, calendarDue = 0;

    function calendarOptions(anchor) {
      if (!isOwnerRole() || calendarDialog || (anchor && !anchor.isConnected)) return;
      if (!layout) {
        var session = curSessionGen();
        return fetchLayout().then(function () {
          if (session !== curSessionGen()) return;
          if (layout) calendarOptions(anchor);
          else host.toast('Could not load Calendar shortcuts.', 'bad');
        });
      }
      closePopovers(false);
      lineClose(false);
      if (arranging) setArranging(false);
      var dialog = makeNode(doc, 'dialog', { class: 'sheet atrium-calendar-options', 'aria-label': 'Calendar shortcuts' });
      var panel = makeNode(doc, 'div', { class: 'sheet-form' }, [makeNode(doc, 'h2', { text: 'Calendar shortcuts' })]);
      var saving = false, toggles = {};
      var paint = function () {
        var pref = calendarSetting() || {};
        Object.keys(toggles).forEach(function (k) {
          toggles[k].setAttribute('aria-checked', String(!!pref[k]));
          toggles[k].disabled = k === 'mobile' && !pref.header;
        });
      };
      function toggle(k, label) {
        toggles[k] = makeNode(doc, 'button', {
          type: 'button', class: 'quiet ctl-face', role: 'switch', 'data-calendar-setting': k,
          onclick: function () {
            if (saving || !isOwnerRole()) return;
            var cal = calendarSetting() || {};
            var change = { op: 'native', id: 'calendar', pinned: !!cal.pinned, header: !!cal.header, mobile: !!cal.mobile };
            change[k] = !change[k];
            if (k === 'header') change.mobile = change.header && !lineWide();
            saving = true;
            dialog.setAttribute('aria-busy', 'true');
            applyOps([change]).finally(function () {
              saving = false;
              dialog.removeAttribute('aria-busy');
              paint();
            });
          },
        }, [label, makeNode(doc, 'span', { class: 'notify-switch', 'aria-hidden': 'true' })]);
        panel.appendChild(toggles[k]);
      }
      toggle('pinned', 'Pin to Atrium');
      toggle('header', 'Show in header bar');
      toggle('mobile', 'Show on mobile');
      panel.appendChild(makeNode(doc, 'button', { type: 'button', class: 'quiet ctl-face atrium-webapp', text: 'Open as Web App',
        onclick: function () { window.open('/app/calendar#install', '_blank', 'noopener'); } }));
      var close = makeNode(doc, 'button', { type: 'button', class: 'quiet ctl-face', text: 'Close', onclick: function () { dialog.close(); } });
      panel.appendChild(makeNode(doc, 'div', { class: 'sheet-actions' }, [close]));
      dialog.appendChild(panel);
      dialog.addEventListener('keydown', function (ev) {
        if (ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
        if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(ev.key)) return;
        ev.preventDefault();
        var buttons = Array.from(dialog.querySelectorAll('button:enabled')), idx = buttons.indexOf(doc.activeElement);
        buttons[ev.key === 'Home' ? 0 : ev.key === 'End' ? buttons.length - 1 :
          (idx + buttons.length + (ev.key === 'ArrowDown' ? 1 : -1)) % buttons.length].focus();
      });
      dialog.addEventListener('close', function () {
        dialog.remove();
        if (!calendarDialog || calendarDialog.el !== dialog) return;
        calendarDialog = null;
        if (anchor && anchor.isConnected) anchor.focus();
      });
      calendarDialog = { el: dialog, paint: paint };
      paint();
      doc.body.appendChild(dialog);
      dialog.showModal();
    }

    function calendarHeader() {
      var pref = calendarSetting();
      return pref && pref.header && lineHere(pref);
    }
    function clearCalendarLine() {
      calendarRead = calendarEvent = null;
      calendarDue = 0;
    }
    function syncCalendarLine(force) {
      if (!calendarHeader()) { clearCalendarLine(); return; }
      if (force) calendarDue = 0;
      if (calendarRead) { if (force) calendarRead.again = true; return; }
      if (doc.hidden || lineAway || Date.now() < calendarDue) return;
      var session = curSessionGen(), read = calendarRead = {};
      function finish(event, failed) {
        if (calendarRead !== read) return;        // disabled or signed out
        calendarRead = null;
        if (session !== curSessionGen() || !calendarHeader()) { clearCalendarLine(); return; }
        if (read.again) { syncCalendarLine(true); return; }
        var at = event && event.start_at * 1000;
        calendarEvent = at ? { at: at, title: event.title } : null;
        // No polling when empty. Refresh at the event boundary or on an invalidation.
        calendarDue = failed ? Date.now() + 15000 : at ? Math.max(Date.now() + 5000, at + 1) : Infinity;
        lineSync(true);
      }
      host.api('GET', '/api/v1/calendar?next=1&passive=1').then(function (data) { finish(data.next_event); }, function () { finish(null, true); });
    }

    function calendarFrame() {
      if (!calendarEvent) return lineWide() ? { icon: 'calendar', text: ['Calendar'] } : { icon: 'calendar' };
      var at = calendarEvent.at, when = [{ at: at }];        // with the day, unless it is today: a bare time would look like the clock
      if (!lineWide()) return { icon: 'calendar', text: when, min: { icon: null, text: when } };
      return { icon: 'calendar', lead: when, text: [calendarEvent.title], end: ['· ', { in: at }],
        short: { text: when, end: [{ in: at }] }, min: { icon: null, text: when } };
    }

    function lineItems() {
      var items = isOwnerRole() ? bar.items.filter(lineHere) : [];
      if (calendarHeader()) items.unshift({ message_id: 'calendar', title: 'Calendar', doc: { frames: [calendarFrame()] } });
      return items;
    }
    function lineTopbar() { return typeof host.topbar === 'function' ? host.topbar() : doc.querySelector && doc.querySelector('.topbar'); }
    function lineClock() { return root.performance && root.performance.now ? root.performance.now() : Date.now(); }

    function barItem(mid) {
      return bar.items.find(function (it) { return it.message_id === Number(mid); }) || null;
    }

    function lineDoc(it) {
      var last = lineLast.get(it.message_id);
      return last && last.fresh ? last.doc : it.doc;
    }

    function applyBar(next) {
      if (!isOwnerRole() || !next || typeof next.rev !== 'number' || !Array.isArray(next.items)) return;
      if (next.rev < bar.rev) { lineSync(true); return; }                    // nothing new, but a line of this tab may have ended with it
      var prevRev = bar.rev;
      bar = next;
      bar.items.forEach(function (it) { if (it.doc) { delete it.doc.runway; if (it.runway) it.doc.runway = it.runway; } });
      lineLast.forEach(function (last, mid) { if (!barItem(mid)) last.fresh = false; });
      runPacks.forEach(function (pack, sha) {
        var named = function (line) { return !!line && !!line.runway && line.runway.sha === sha; }, used = pack === runPack;
        bar.items.forEach(function (it) { used = used || named(it.doc); });
        lineLast.forEach(function (last) { used = used || named(last.doc); });
        if (!used) runPacks.delete(sha);
      });
      lineSync(true, prevRev >= 0 && next.rev > prevRev);
    }

    // Only the lines have changed: the apps stay as they are, unless the answer says otherwise.
    function fetchBar() {
      if (barFetching) { barAgain = true; return; }
      barFetching = true;
      var gen = curGen(), sessGen = curSessionGen(), seq = ++fetchSeq;
      host.api('GET', '/api/v1/atrium').then(function (data) {
        if (gen !== curGen() || sessGen !== curSessionGen() || !data) return;
        if (!layout || data.rev > rev) applyLayout(data, seq, gen, sessGen);
        applyBar(data.bar);
      }, function () { /* the next event or reconnect asks again */ }).finally(function () {
        barFetching = false;
        if (barAgain) { barAgain = false; fetchBar(); }
      });
    }

    function barBusy() {
      var busy = lineAsks.size > 0;
      lineSaves.forEach(function (s) { busy = busy || s.busy; });
      return busy;
    }

    // Another tab or device changed a line. An answer that is on its way to this tab often brings the news already.
    function barNews(n) {
      if (typeof n === 'number' && n > barWanted) barWanted = n;
      if (isOwnerRole() && barWanted > bar.rev && !barBusy()) fetchBar();
    }

    // --- 1. Lines from open widgets, and saving them ---

    // widgets.js passes on what a widget sent. info.gone: that run has ended.
    function lineFromWidget(info) {
      if (!info || !isOwnerRole()) return;
      var mid = Number(info.mid), last = lineLast.get(mid);
      if (info.gone) {
        runTell.delete(mid);
        if (!last) return;
        last.gone = true;
        if (!last.fresh || last.taint) lineLast.delete(mid);
        syncLineWidgetRefs();
        lineSync(true);
        return;
      }
      var given = null, sess = curSessionGen(), offline = { code: 'offline', message: 'Lyra is offline.' };
      try { given = JSON.parse(info.json); } catch (_e) { /* refused below */ }
      // What comes after a line with a figure waits as well, so that the last one sent stays the last.
      (given && given.runway != null || runLoading ? runLib() : Promise.resolve()).then(function () { return bar.rev < 0 ? fetchLayout() : null; }).then(function () {
        if (sess !== curSessionGen() || info.over()) return;
        var line = null;
        try {
          if (info.json != null) line = runSplit(checkLine(given));
        } catch (e) {
          info.reply(false, { code: e.code || 'bad_line', message: e.message || 'This line cannot be shown.' });
          return;
        }
        if (bar.rev < 0) { info.reply(false, offline); return; }
        var it = barItem(mid), held = it && lineDoc(it), figure = !!(line && line.runway), was = held && held.runway;
        // What the Owner has chosen, a mode or a name, stays as long as the widget says nothing about it.
        if (figure && was) {
          line = runWith(line, { mode: given.runway.mode == null ? was.mode : line.runway.mode, label: given.runway.label == null ? was.label : line.runway.label });
        }
        if (figure && info.tell) runTell.set(mid, { over: info.over, tell: info.tell, sig: '' });
        else runTell.delete(mid);
        var json = line && JSON.stringify(line), same = !!it && json === (held && JSON.stringify(held));
        var prev = lineLast.get(mid), fresh = !!(prev && prev.fresh);
        lineLast.set(mid, { doc: line, json: json, at: Date.now(), taint: !!info.taint, gone: false, fresh: !!it && (!same || fresh) });
        if (it) {
          // The same line again only moves "Updated ...", which the server does once an hour. Nobody reads that of a figure alone.
          if (!info.taint && (!same || fresh || (line && line.frames.length > 0 && Date.now() / 1000 - it.updated_at >= 3600))) lineSave(mid);
          syncLineWidgetRefs();
          if (!same) lineSync(true);
        }
        runReport();
        info.reply(true, figure ? { on: !!it, runway: runState(mid) } : { on: !!it });
      }, function () { info.reply(false, offline); });
    }

    // The first change is saved at once, then one every 5 s at most: the latest one wins.
    function lineSave(mid) {
      var s = lineSaves.get(mid);
      if (!s) lineSaves.set(mid, s = { want: false, busy: false, out: 0, mixed: false, at: -Infinity, fails: 0, timer: 0 });
      s.want = true;
      linePump(mid, s);
    }

    function linePump(mid, s) {
      if (!s.want || s.busy || s.timer) return;
      var wait = s.at + Math.min(LINE_SAVE_MAX_MS, LINE_SAVE_MS * Math.pow(2, s.fails)) - lineClock();
      if (wait <= 0) { lineSend(mid, s, false); return; }
      s.timer = root.setTimeout(function () { s.timer = 0; linePump(mid, s); }, wait);
    }

    function lineSend(mid, s, leaving) {
      var last = lineLast.get(mid), path = '/api/v1/atrium/bar/' + mid;
      s.want = false;
      if (!last || last.taint || !barItem(mid)) return;
      if (s.timer) { root.clearTimeout(s.timer); s.timer = 0; }
      s.busy = true;
      s.out += 1;
      s.mixed = s.mixed || s.out > 1;                                             // two on their way: the older may arrive last
      s.at = lineClock();
      // The server has most figures already. Named by its fingerprint, one is also small enough to go out while the page closes.
      var here = barItem(mid).runway, mine = last.doc && last.doc.runway, whole = !!mine && (s.whole || !here || here.sha !== mine.sha);
      var gen = curGen(), sessGen = curSessionGen(), body = { doc: whole ? runWhole(last.doc) : last.doc };
      // A page that is closing cancels its requests, except the ones marked keepalive.
      var sent = !leaving || typeof root.fetch !== 'function' ? host.api('PUT', path, body)
        : root.fetch(path, { method: 'PUT', credentials: 'same-origin', keepalive: true,
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(function (res) {
          return res.json().then(function (data) {
            if (res.ok) return data;
            throw { status: res.status, data: data };
          });
        });
      sent.then(function (data) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return;
        s.out -= 1;
        s.busy = s.out > 0;
        s.fails = 0;
        s.whole = false;
        var now = lineLast.get(mid), kept = last.json, it;                        // null is an empty line, undefined: not known yet
        if (s.mixed) {                                                            // only the last answer says which one the server kept
          applyBar(data && data.bar);
          it = barItem(mid);
          kept = s.busy || !it ? undefined : it.doc && JSON.stringify(it.doc);
          s.mixed = s.busy;
          s.want = s.want || !s.busy && !!it && !!now && now.json !== kept;
        }
        if (now && now.json === kept && !now.taint && !s.want) {                   // a lost answer may still hide an older save
          now.fresh = false;
          if (now.gone) lineLast.delete(mid);
        }
        applyBar(data && data.bar);
        linePump(mid, s);
        barNews();
      }, function (err) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return;
        s.out -= 1;
        s.busy = s.out > 0;
        s.mixed = s.mixed && s.busy;
        var status = err && err.status;
        if (status === 401) return;
        if (status === 409 && errCode(err) === 'runway_unknown') {                // another figure is there by now: all of this one
          var held = lineLast.get(mid), named = held && held.doc && held.doc.runway;
          if (named && !runPacks.has(named.sha)) {                                // which never got here, so there is nothing to send
            s.want = false;
            lineLast.delete(mid);
            fetchBar();
            return;
          }
          s.whole = s.want = true;
          s.at = -Infinity;
          linePump(mid, s);
          return;
        }
        if (status === 409 || status === 403 || status === 404) {                 // turned off somewhere else
          s.want = false;
          fetchBar();
          return;
        }
        if (status === 413 || status === 422) return;                            // it stays in this tab only
        s.want = true;
        s.fails += 1;
        linePump(mid, s);
      });
    }

    // Leaving the page, or locking a phone: what still waits goes out now, and so does a save that may be cut off.
    function lineFlush() {
      lineSaves.forEach(function (s, mid) { if (s.want || s.busy) lineSend(mid, s, true); });
    }

    function lineRetry() {
      lineSaves.forEach(function (s, mid) {
        if (s.timer) { root.clearTimeout(s.timer); s.timer = 0; }
        s.fails = 0;
        linePump(mid, s);
      });
    }

    // Turned on in a narrow window it is wanted there, or nothing would be seen of it.
    function lineSwitch(mid, on) {
      var last = lineLast.get(mid), gen = curGen(), sessGen = curSessionGen();
      var body = Object.assign(on && last && !last.taint ? { doc: runWhole(last.doc) } : {}, on && !lineWide() && { mobile: true });
      host.api(on ? 'POST' : 'DELETE', '/api/v1/atrium/bar/' + mid, on ? body : undefined).then(function (data) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return;
        var cur = lineLast.get(mid);
        if (cur) cur.fresh = on && (cur.taint || cur !== last);
        applyBar(data && data.bar);
        if (!on || !barItem(mid)) return;
        if (cur && cur.fresh && !cur.taint) lineSave(mid);
        lineFound(mid);
      }, function (err) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return;
        var full = errCode(err) === 'bar_full';
        host.toast && host.toast(full ? 'Up to ' + LINE_MAX.on + ' widgets can be in the header bar. Remove one first.'
          : errMessage(err, 'Could not update the header bar.'), full ? 'warn' : 'bad');
        if (!full) fetchBar();
      });
    }

    // It has just been turned on for this window. When there is nothing to be seen of it, say why.
    function lineFound(mid) {
      var place = lineBtns.get(mid), it = barItem(mid), line = it && lineDoc(it);
      if (!it || !host.toast || (!lineAway && ((place && place.btn.isConnected) || (run.mid === mid && run.state !== 'hidden')))) return;
      host.toast(!line ? 'It is on. It shows as soon as the widget has something to say.'
        : lineAway ? 'It is on. The header shows it when you leave this chat.'
          : line.runway && run.mid !== mid && run.mid ? 'It is on, but another widget already uses the free part of the header.'
            : 'It is on, but the header has no room for it right now.');
    }

    function lineMobile(mid) {
      var ask = lineAsks.get(mid), it = barItem(mid);
      return ask ? ask.want : !!it && it.mobile === true;
    }

    // "Show on mobile", from the card or from the widget's menu. Only the Owner has it: a line has no field for it, and saving
    // one leaves it alone. The switch turns at once. Whoever presses it again meanwhile gets what they pressed last.
    function lineSetMobile(mid, on, fromMenu) {
      var ask = lineAsks.get(mid), again = !!ask;
      if (!ask) lineAsks.set(mid, ask = {});
      Object.assign(ask, { want: on, menu: !!fromMenu, again: again });
      if (!again) lineAskMobile(mid, ask);
      if (lineCard) linePaintMobile();
    }

    function lineAskMobile(mid, ask) {
      var on = ask.want, gen = curGen(), sessGen = curSessionGen(), left = function () { return gen !== curGen() || sessGen !== curSessionGen() || lineAsks.get(mid) !== ask; };
      ask.again = false;
      host.api('PATCH', '/api/v1/atrium/bar/' + mid, { mobile: on }).then(function (data) {
        if (left()) return;
        if (ask.again) { lineAskMobile(mid, ask); return; }
        lineAsks.delete(mid);
        applyBar(data && data.bar);
        barNews();
        if (on && !lineWide()) lineFound(mid);                               // at a desk the switch itself has said it, unless it was the menu
        else if (barItem(mid) && (ask.menu || !lineWide()) && host.toast) {
          host.toast(on ? 'It shows on mobile as well.' : 'It no longer shows on mobile.' + (ask.menu ? '' : ' The widget\u2019s own menu brings it back.'));
        }
      }, function (err) {
        if (left()) return;
        lineAsks.delete(mid);
        if (lineCard) linePaintMobile();
        host.toast && host.toast(errCode(err) === 'bar_off' ? 'This widget is no longer in the header bar.' : errMessage(err, 'Could not update the header bar.'), 'bad');
        fetchBar();
      });
    }

    // --- 2. Room ---

    // The first row of the header in layout px: where its free part begins and ends, how high it lies, and whether the tabs have
    // a row of their own below it (up to 960 px). In front of the free part are the name and, if they are in this row, the tabs.
    // These fill the row, so that whatever comes after them stands at its other end.
    function lineFirstRow(tb) {
      var box = tb.getBoundingClientRect(), zoom = box.width / tb.offsetWidth, search = doc.getElementById('qs-open');
      var next = barEl && barEl.isConnected ? barEl : search, at = next.getBoundingClientRect(), mid = search.getBoundingClientRect();
      var row = { start: 0, tab: 0, end: (at.left - box.left) / zoom, top: (mid.top - box.top) / zoom, height: mid.height / zoom, two: false }, past = false;
      for (var n = tb.firstElementChild; n && n !== next; n = n.nextElementSibling) {
        if (n === lineBox || (runFig && n === runFig.box)) continue;
        var r = n.getBoundingClientRect(), tabs = n.classList.contains('tabs');
        if (!(r.width > 0)) continue;
        if (r.top >= at.bottom || r.bottom <= at.top) row.two = row.two || tabs;
        else if (past) row.start += r.width / zoom + TABS_GAP;
        else {
          row.start = Math.max(row.start, (r.left - box.left) / zoom + (tabs ? tabsSpan(n, r, zoom) : r.width / zoom));
          if (tabs) row.tab = row.start - unreadSpare(n, zoom);
          past = tabs;
        }
      }
      return row;
    }

    // The search box gives way only to the window, the pinned apps and the list of widgets, never to text or badges, so
    // nothing moves while time passes or messages arrive. Open widgets and an agent's capsule do not count either. Without
    // lines it is enough that the capsule has room.
    function lineTightNow(tb) {
      if (root.innerWidth < 960 || !(tb.offsetWidth > 0)) return false;
      var curated = visibleCuratedEntries();
      var nav = tb.querySelector('.tabs');
      var tabs = nav ? Array.from(nav.querySelectorAll('.tab')).filter(function (t) { return t.getClientRects().length; }) : [];
      lineFonts = lineFonts || !doc.fonts || doc.fonts.status === 'loaded';       // later fonts are not the header's
      var lines = lineItems().filter(function (it) { var line = lineDoc(it); return !(line && line.runway && !line.frames.length); });      // not for a figure alone
      var key = [root.innerWidth, curated.length, lines.map(function (it) { return it.message_id; }).join(), tabs.length, lineFonts].join('/');
      if (key === lineTight.key) return lineTight.on;
      if (!lines.length && !curated.length) { lineTight = { key: key, on: false }; return false; }
      var zoom = tb.offsetWidth > 0 ? tb.getBoundingClientRect().width / tb.offsetWidth : 1;
      var room = rowRoom() || 0;
      tabs.forEach(function (t) {
        var gap = parseFloat(root.getComputedStyle(t).columnGap) || 0;
        Array.from(t.children).forEach(function (b) {
          var w = b.getClientRects().length && /^tab-/.test(b.id) ? b.getBoundingClientRect().width / zoom : 0;
          if (w) room += b.id === 'tab-unread' ? Math.max(0, w - unread99.px) : w + gap;
        });
      });
      var plan = computeStripLayout(curated, [], root.innerWidth, Math.max(cellPx(), room), false, cellPx());
      var cells = plan.curated.length + (plan.showOverflow ? 1 : 0);
      lineTight = { key: key, on: room - (cells ? cells * cellPx() + 8 : 0) < (lines.length ? LINE_ROOMY : LINE_ROOMY - 45) };
      return lineTight.on;
    }

    function lineSearchIcon(tb, on) {
      if (tb.classList.contains('is-line-tight') === on) return;
      tb.classList.toggle('is-line-tight', on);
      var qs = doc.getElementById('qs-open'), kbd = doc.getElementById('qs-kbd');
      if (!qs) return;
      if (on) qs.setAttribute('data-tip', 'Search' + (kbd && kbd.textContent ? ' (' + kbd.textContent.replace(/\s+/g, ' ') + ')' : ''));
      else qs.removeAttribute('data-tip');
    }

    function removeLine() {
      runDrop();
      lineClose(false);
      root.clearTimeout(lineTimer);
      lineTimer = 0;
      var tb = lineTopbar();
      if (tb && tb.classList) lineSearchIcon(tb, lineTightNow(tb));
      if (!lineBox) return;
      var held = lineBox.contains(doc.activeElement);
      lineBox.remove();
      lineProbe.remove();
      lineBox = lineProbe = null;
      if (held) lineFocusAway();
      lineBtns.clear();
      lineFree = -1;
      lineShape = '';
      if (!barEl) unwatchRow();
    }

    // Called after every change that can give or take room, or change what is on. redraw: the lines themselves changed.
    // again: so may what they read from other widgets.
    function lineSync(redraw, again) {
      var shown = lineItems(), ids = shown.map(function (it) { return it.message_id; }).join(), tb = ids ? lineTopbar() : null, back = lineAway;
      lineAway = !!tb && !(tb.offsetWidth > 0);
      syncCalendarLine();
      if (!lineAway && lineMissed) { lineMissed = false; again = true; }
      syncLineWidgetRefs(!!again);
      if (!tb) { removeLine(); return; }
      if (lineAway) { lineRest(tb); return; }
      if (!lineBox || !lineBox.isConnected) {
        lineBox = makeNode(doc, 'div', { id: 'atrium-line', class: 'atrium-line', role: 'group', 'aria-label': 'Header bar' });
        lineProbe = makeNode(doc, 'div', { class: 'atrium-line is-probe', 'aria-hidden': 'true' });
        tb.insertBefore(lineBox, barEl && barEl.parentNode === tb ? barEl : doc.getElementById('qs-open'));
        tb.appendChild(lineProbe);
        lineFree = -1;
      }
      if (!ro && !rowMo) watchRow(tb);
      var tight = lineTightNow(tb);
      lineSearchIcon(tb, tight);
      var row = lineFirstRow(tb), free = Math.round(row.end - row.start) - (row.two ? 2 : 3) * TABS_GAP;      // tabs beside it get one more
      if (!tight && root.innerWidth >= 640) free -= Math.max(0, SEARCH_ROOM - doc.getElementById('qs-open').offsetWidth);
      var room = lineKeep.length && !row.two ? Math.round(row.end - row.tab) - TABS_GAP : Infinity;
      lineBox.style.right = Math.round(tb.clientWidth - row.end + TABS_GAP) + 'px';
      lineBox.style.top = row.top + row.height / 2 - 20 + 'px';
      if (redraw || back || free !== lineFree || room !== lineRoom || ids !== lineIds || lineAlone !== !barEl) {
        lineFree = free;
        lineRoom = room;
        lineIds = ids;
        lineDraw();
      }
      else {
        runSync();
        linePlaceCard();
      }
    }

    // A chat that fills a phone hides the header, and so does the keyboard there. Meanwhile nothing runs, and afterwards
    // everything is where it was.
    function lineRest(tb) {
      lineClose(false);
      root.clearTimeout(lineTimer);
      lineTimer = 0;
      runSync();
      if (!ro && !rowMo) watchRow(tb);
    }

    // --- 3. Drawing ---

    // What every widget would show now, in its three sizes.
    function lineViews(now) {
      var out = [];
      lineItems().forEach(function (it) {
        var line = lineDoc(it), frame = line && lineFrameAt(line, now);
        if (!frame) return;
        out.push({ it: it, line: line, frame: frame, forms: lineForms(frame) });
      });
      return out;
    }

    function lineRows(line, now) { return (line.rows || []).filter(function (r) { return !(r.till <= now); }); }

    // A red number is bold, so it is wider with the same digits.
    function lineAlarm(pieces, now, lookup) {
      return (pieces || []).filter(function (p) { return lineIsMeter(p) && (lineMeter(p, now, lookup) || {}).tone === 'bad'; }).map(function () { return '!'; }).join('');
    }

    // The same as long as only digits change: then the widths stay, and new text is written in place.
    function lineRowShape(row, now, lookup) {
      if (!row) return null;
      return LINE_FIELDS.map(function (k) {
        var icons = (row[k] || []).filter(lineIsIcon).map(function (p) { return p.icon; }).join(',');
        return lineSay(row[k], now, false, lookup) + lineAlarm(row[k], now, lookup) + (icons ? '<' + icons + '>' : '');
      });
    }

    function lineShapeOf(views, now) {
      return JSON.stringify(views.map(function (v) {
        var lookup = lineLookupFor(v.it.message_id);
        return [v.it.message_id, v.it.title, v.line.frames.indexOf(v.frame), !lineRows(v.line, now).length, v.frame.tone, v.frame.icon, typeof v.frame.progress, v.forms.map(function (f) {
          return [f.icon, lineRowShape(f, now, lookup), lineRowShape(f.sub, now, lookup)];
        })];
      })).replace(/\d/g, '0');
    }

    function lineFill(ring, now) {
      var p = ring.lineProgress;
      var part = typeof p === 'number' ? p : Math.min(1, Math.max(0, (now - p.from) / (p.to - p.from)));
      ring.style.setProperty('--p', part.toFixed(3));
    }

    // look: '', 'is-small' or 'is-tiny' (the thin line of the smallest form).
    function lineMeterNode(look) {
      var part = function (name, kids) { return makeNode(doc, 'span', { class: 'atrium-meter' + name }, kids); };
      var node = part(look ? ' ' + look : '', [part('-bar', [part('-track', [part('-fill')]), part('-mark')])]);
      node.setAttribute('role', 'img');
      if (look !== 'is-tiny') node.appendChild(part('-num'));
      return node;
    }

    function lineMeterPaint(node, p, now, lookup) {
      var v = lineMeter(p, now, lookup), marked = !!v && v.mark !== null;
      var put = function (k, to) { if (node.style.getPropertyValue(k) !== to) node.style.setProperty(k, to); };
      node.setAttribute('data-tone', v ? v.tone : 'none');
      node.setAttribute('aria-label', lineMeterSay(p, now, true, lookup));
      put('--p', v && v.pct ? v.part.toFixed(3) : '0');                 // shown as 0%: no sliver
      if (marked) put('--m', v.mark.toFixed(3));
      node.classList.toggle('has-mark', marked);
      // Without its number a meter still says when there is none to show, or it would look like 0%.
      if (node.children[1]) lineWrite(node.children[1], v && p.percent === false ? '' : lineMeterSay(p, now, false, lookup));
    }

    function lineIconNode(glyphId) {
      return makeNode(doc, 'span', { class: 'atrium-line-glyph', 'aria-hidden': 'true' }, [makeSvg(doc, glyphId, 13, 1.9)]);
    }

    // Get a field's span ready: one node for each run of words, each inline icon and each meter, so each can change in place.
    // Without a meter or inline icon the span itself holds the words. Nodes are kept as long as the field is built the same way.
    function lineRuns(span, pieces, look) {
      var runs = [], hasMeter = lineHasMeter(pieces), hasIcon = lineHasIcon(pieces), rich = hasMeter || hasIcon;
      (pieces || []).forEach(function (p) {
        var last = runs[runs.length - 1];
        if (lineIsMeter(p)) runs.push({ pieces: [p], meter: p });
        else if (lineIsIcon(p)) runs.push({ pieces: [p], icon: p.icon });
        else if (last && !last.meter && !last.icon) last.pieces.push(p);
        else runs.push({ pieces: [p] });
      });
      if (rich) runs = runs.filter(function (r) { return r.meter || r.icon || lineVisible(r.pieces); });
      var built = !rich ? '' : runs.map(function (r) { return r.meter ? 'meter' : r.icon ? 'icon:' + r.icon : 'words'; }).join();
      if ((span.lineBuilt || '') !== built) {
        span.lineBuilt = built;
        span.classList.toggle('has-meter', hasMeter);
        span.classList.toggle('has-rich', rich);
        span.replaceChildren.apply(span, rich ? runs.map(function (r) {
          return r.meter ? lineMeterNode(look) : r.icon ? lineIconNode(r.icon) : makeNode(doc, 'span');
        }) : []);
      }
      if (!rich) return [{ el: span, pieces: pieces || [] }];
      runs.forEach(function (r, i) { r.el = span.children[i]; });
      return runs;
    }

    function linePaint(run, now, lookup) {
      if (run.meter) lineMeterPaint(run.el, run.meter, now, lookup);
      else if (!run.icon) lineWrite(run.el, lineSay(run.pieces, now, false, lookup));
    }

    // Fill a button with one size of a line. The button itself stays, so a press or the focus is never lost.
    function lineFace(btn, view, size, now) {
      var form = view.forms[size], kids = [], spans = [], ring = null, leadNode = null;
      if ('progress' in view.frame) {
        ring = makeNode(doc, 'span', { class: 'atrium-line-ring' });
        ring.lineProgress = view.frame.progress;
        lineFill(ring, now);
        leadNode = ring;
      } else if (form.icon && view.it.message_id === 'calendar') {
        // Keep the decorative date out of the line's text and accessible label.
        var day = calendarDate(now).day;
        leadNode = btn.querySelector('.atrium-line-ico') || makeNode(doc, 'span', {
          class: 'atrium-line-ico', 'aria-hidden': 'true',
        }, [makeNode(doc, 'span', { class: 'atrium-calendar-mini', 'data-day': day })]);
        var mini = leadNode.querySelector('.atrium-calendar-mini');
        if (mini && mini.getAttribute('data-day') !== day) mini.setAttribute('data-day', day);
      } else if (form.icon) {
        leadNode = makeNode(doc, 'span', { class: 'atrium-line-ico' }, [makeSvg(doc, form.icon, 15, 1.8)]);
      }
      var buildFields = function (fieldsObj, isSub) {
        var rowKids = [];
        LINE_FIELDS.forEach(function (k) {
          if (!fieldsObj[k]) return;
          var span = makeNode(doc, 'span', { class: 'is-' + k });
          lineRuns(span, fieldsObj[k], size ? 'is-small' : '').forEach(function (run) {
            run.main = !isSub && k === 'text';
            run.timed = !!run.meter || !!run.icon || run.pieces.some(function (p) { return typeof p !== 'string' && !p.widget; });
            if (run.timed && !run.meter && !run.icon) run.el.classList.add('is-time');
            spans.push(run);
          });
          rowKids.push(span);
        });
        return rowKids;
      };
      if (form.sub) {
        var topRow = makeNode(doc, 'span', { class: 'atrium-line-top' }, buildFields(form, false));
        var subRow = makeNode(doc, 'span', { class: 'atrium-line-sub' }, buildFields(form.sub, true));
        btn.classList.add('is-stacked');
        btn.classList.toggle('has-ico', !!leadNode);
        if (leadNode) kids.push(leadNode, makeNode(doc, 'span', { class: 'atrium-line-stack' }, [topRow, subRow]));
        else kids.push(topRow, subRow);
      } else {
        btn.classList.remove('is-stacked', 'has-ico');
        if (leadNode) kids.push(leadNode);
        kids = kids.concat(buildFields(form, false));
      }
      (form.under || []).forEach(function (p, i, all) {
        var node = lineMeterNode('is-tiny');
        if (all.length > 1) node.classList.add(i ? 'is-second' : 'is-first');
        spans.push({ el: node, pieces: [p], meter: p, timed: true });
        kids.push(node);
      });
      var lookup = lineLookupFor(view.it.message_id);
      spans.forEach(function (run) { linePaint(run, now, lookup); });
      btn.replaceChildren.apply(btn, kids);
      btn.setAttribute('data-tone', view.frame.tone || 'plain');
      return { spans: spans, ring: ring };
    }

    // How wide a size is, and which of its texts may be cut short. A text with a time in it never is.
    function lineMeasure(view, size, now) {
      var btn = makeNode(doc, 'span', { class: 'atrium-line-item' });
      lineProbe.replaceChildren(btn);
      var spans = lineFace(btn, view, size, now).spans;
      var wide = function (n) { return Math.ceil(newWidth(n)); };
      var flex = -1, natural = 0;
      spans.forEach(function (s, i) {
        if (s.timed || (flex >= 0 && spans[flex].main && !s.main)) return;
        var w = wide(s.el);
        if (w > natural || (s.main && !(flex >= 0 && spans[flex].main))) { flex = i; natural = w; }
      });
      var all = wide(btn), want = Math.min(natural, 260), least = Math.min(want, size ? 72 : 110), min = all - natural + least;
      if (btn.classList.contains('is-stacked') && flex >= 0 && least < natural) {
        spans[flex].el.style.maxWidth = least + 'px';
        min = wide(btn);
        spans[flex].el.style.maxWidth = '';
      }
      return { flex: flex, natural: natural, want: want, least: least, min: min };
    }

    function lineDraw() {
      if (!lineBox || lineAway) return;
      // Taking a button away in the middle of a press would lose its click.
      if (lineBox.querySelector('.atrium-line-item:active')) {
        if (!lineHeld) lineHeld = root.setTimeout(function () { lineHeld = 0; lineDraw(); }, 150);
        return;
      }
      var now = Date.now(), views = lineViews(now), i;
      lineShape = lineShapeOf(views, now);
      var sizes = views.map(function (v) { return [0, 1, 2].map(function (s) { return lineMeasure(v, s, now); }); });
      lineProbe.replaceChildren();
      // Richest first. The last widget gives way first, and the one that cannot fit even at its smallest is left out.
      var fit = function (free, was, pin) {                                  // no line gets longer than it was, and the first may have to stay
        var tier = [], left = -1;
        for (var n = was ? was.tier.length : views.length; n > 0 && left < 0; n--) {
          for (var step = 0; step <= 2 * n && left < 0; step++) {
            tier = views.slice(0, n).map(function (_v, at) { return Math.max(was ? was.tier[at] : 0, pin && !at ? 0 : Math.floor((step + at) / n)); });
            left = free - LINE_GAP * (n - 1) - tier.reduce(function (sum, s, at) { return sum + sizes[at][s].min; }, 0);
          }
        }
        return left < 0 ? { tier: [], left: left } : { tier: tier, left: was ? Math.min(left, was.left) : left };
      };
      var wide = function (p) {
        var rest = p.left;
        return p.tier.reduce(function (sum, s, at) {
          var m = sizes[at][s], more = Math.min(m.want - m.least, rest);
          rest -= more;
          return sum + m.min + more;
        }, LINE_GAP * (p.tier.length - 1));
      };
      // For an agent's capsule those after the first get shorter, so that it can be longer. If that leaves no room for its
      // smallest form, all give way in the same order as above, but not the only one, and none whose card is open.
      var plan = fit(lineFree), less = plan;
      var gives = function (keep, pin) { less = fit(Math.min(lineFree, lineRoom - keep), plan, pin); return less.tier.length === plan.tier.length; };
      if (lineKeep.length && !lineKeep.some(function (keep) { return gives(keep, true); })) gives(lineKeep[lineKeep.length - 1]);
      var stays = less.tier.length > 0 && !views.slice(less.tier.length, plan.tier.length).some(function (v) { return lineCard && lineCard.mid === v.it.message_id; });
      lineSpared = stays ? wide(plan) - wide(less) : 0;
      if (stays) plan = less;
      var tier = plan.tier, left = plan.left;
      var had = lineBtns, next = new Map(), order = [];
      for (i = 0; i < tier.length; i++) {
        var v = views[i], mid = v.it.message_id, m = sizes[i][tier[i]], full = lineSayAll(v.frame, now, false, mid);
        var cell = had.get(mid) || lineButton(mid);
        var more = Math.min(m.want - m.least, left);
        left -= more;
        cell.view = v;
        Object.assign(cell, lineFace(cell.btn, v, tier[i], now));
        if (m.flex >= 0) cell.spans[m.flex].el.style.maxWidth = m.least + more + 'px';
        cell.btn.setAttribute('aria-label', v.it.title + ': ' + lineSayAll(v.frame, now, true, mid));
        cell.cut = tier[i] > 0 || m.natural > m.least + more;
        if (cell.cut) cell.btn.setAttribute('data-tip', full);
        else cell.btn.removeAttribute('data-tip');
        if (!lineRows(v.line, now).length) ['aria-haspopup', 'aria-expanded'].forEach(function (a) { cell.btn.removeAttribute(a); });
        else if (!cell.btn.hasAttribute('aria-haspopup')) {
          cell.btn.setAttribute('aria-haspopup', 'dialog');
          cell.btn.setAttribute('aria-expanded', 'false');
        }
        next.set(mid, cell);
        order.unshift(cell.btn);                           // the first widget sits beside the apps
      }
      var held = Array.from(lineBox.children).find(function (b) { return b === doc.activeElement; });
      lineBtns = next;
      if (order.length !== lineBox.children.length || order.some(function (b, at) { return b !== lineBox.children[at]; })) {
        lineBox.replaceChildren.apply(lineBox, order);
        if (held) { if (held.isConnected) held.focus({ preventScroll: true }); else lineFocusAway(); }
      }
      lineAlone = !barEl;
      order.forEach(function (b, at) { b.setAttribute('tabindex', lineAlone && at === order.length - 1 ? '0' : '-1'); });
      runSync();
      if (lineCard) linePaintCard(now);
      lineArm(now);
    }

    function lineSayRow(row, now, calm, lookup) {
      if (!row) return '';
      return LINE_FIELDS.reduce(function (out, k, at) {
        var say = lineSay(row[k], now, calm, lookup), near = lineHasMeter(row[k]) || lineHasMeter(row[LINE_FIELDS[at - 1]]);
        return !say ? out : !out ? say : out + (calm && near ? ', ' : ' ') + say;
      }, '');
    }

    function lineSayAll(frame, now, calm, barMid) {
      var lookup = lineLookupFor(barMid);
      var top = lineSayRow(frame, now, calm, lookup), sub = lineSayRow(frame.sub, now, calm, lookup);
      return !sub ? top : !top ? sub : top + (calm ? ', ' : ' \u00b7 ') + sub;
    }

    function lineButton(mid) {
      var btn = makeNode(doc, 'button', {
        type: 'button', class: 'atrium-line-item', 'data-at-line': mid,
        oncontextmenu: mid === 'calendar' && function (ev) { ev.preventDefault(); calendarOptions(btn); },
        onclick: function () {
          if (mid !== 'calendar') { linePress(mid); return; }
          closePopovers(false);
          lineClose(false);
          if (isOwnerRole()) host.openCalendar();
        },
        onkeydown: function (ev) {
          if (ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
          if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(ev.key) === -1) return;
          ev.preventDefault();
          moveInRow(btn, ev.key);
        },
      });
      return { btn: btn, spans: [], ring: null, view: null, cut: false };
    }

    // Left and Right run through the lines and the apps as one row.
    function moveInRow(btn, k) {
      var btns = [runFig && runFig.box, lineBox, barEl].reduce(function (all, box) {
        return all.concat(box && !box.hidden ? Array.from(box.querySelectorAll('.atrium-figure, .atrium-line-item, .atrium-cell')) : []);
      }, []);
      var idx = btns.indexOf(btn);
      if (idx === -1) return;
      var next = btns[k === 'Home' ? 0 : k === 'End' ? btns.length - 1 : (idx + (k === 'ArrowRight' ? 1 : btns.length - 1)) % btns.length];
      if (next.hasAttribute('data-at-key')) { rovingKey = next.getAttribute('data-at-key'); syncRovingTabindex(); }
      next.focus({ preventScroll: true });
    }

    function lineFocusAway() {
      var to = (lineBox && lineBox.querySelector('.atrium-line-item')) || (barEl && barEl.querySelector('.atrium-cell[tabindex="0"]'))
        || doc.getElementById('qs-open');
      if (to) to.focus({ preventScroll: true });
    }

    // --- 4. Time ---

    // One timer for everything: every second only while seconds are on show, never in a hidden tab. It looks at least every
    // 5 s, so it also notices a computer that slept or a clock that was set.
    function lineArm(now) {
      root.clearTimeout(lineTimer);
      lineTimer = 0;
      var shown = lineItems();
      if (!lineBox || lineAway || doc.hidden || !(lineCard || shown.some(function (it) { var line = lineDoc(it); return !!line && line.frames.length > 0; }))) return;
      var quick = false, wait = 5000;
      var look = function (pieces) { quick = quick || pieces.some(function (p) { return p.clock === 'hms' || p.count; }); };
      lineBtns.forEach(function (c) {
        c.spans.forEach(function (s) { look(s.pieces); });
        var p = c.view.frame.progress;
        if (p && typeof p === 'object' && p.to - p.from < 6e5 && p.to > now) quick = true;
      });
      if (lineCard) lineCard.texts.forEach(function (s) { look(s.pieces); });
      wait = Math.min(wait, quick ? 1000 - now % 1000 : 60000 - now % 60000);
      shown.forEach(function (it) {
        var line = lineDoc(it);
        if (!line) return;
        line.frames.forEach(function (f) { if (f.from > now) wait = Math.min(wait, f.from - now); });
        (line.rows || []).forEach(function (r) { if (r.till > now) wait = Math.min(wait, r.till - now); });
      });
      lineTimer = root.setTimeout(lineTick, wait + 4);
    }

    function lineTick() {
      refreshCalendarDate();   // focus and pageshow also reach here with only a pinned tile
      if (!lineBox || lineAway) return;
      var now = Date.now();
      syncCalendarLine();
      if (lineShapeOf(lineViews(now), now) !== lineShape) { lineDraw(); return; }
      lineBtns.forEach(function (c) {
        var barMid = c.view.it.message_id, lookup = lineLookupFor(barMid);
        c.spans.forEach(function (s) { linePaint(s, now, lookup); });
        if (c.ring) lineFill(c.ring, now);
        var label = c.view.it.title + ': ' + lineSayAll(c.view.frame, now, true, barMid);
        if (c.btn.getAttribute('aria-label') !== label) c.btn.setAttribute('aria-label', label);
        var full = c.cut && lineSayAll(c.view.frame, now, false, barMid);
        if (full && c.btn.getAttribute('data-tip') !== full) c.btn.setAttribute('data-tip', full);
      });
      if (lineCard) linePaintCard(now);
      lineArm(now);
    }

    function lineWrite(node, text) { if (node.textContent !== text) node.textContent = text; }

    // --- 5. The opened card ---

    // figure: pressed on the figure, not on words. Its card always opens: that is where it can be stopped or taken away.
    function linePress(mid, figure) {
      if (lineCard && lineCard.mid === mid && lineCard.figure === !!figure) { lineClose(true); return; }
      var it = barItem(mid), line = it && lineDoc(it), now = Date.now();
      if (!line) return;
      if (!figure && !lineRows(line, now).length) { lineOpenWidget(it); return; }
      closePopovers(false);
      lineClose(false);
      var acts = makeNode(doc, 'div', { class: 'atrium-line-acts' });
      var rows = makeNode(doc, 'div', { class: 'atrium-line-rows' });
      var ico = makeNode(doc, 'span', { class: 'atrium-line-ico' });
      var title = makeNode(doc, 'h3');
      var note = makeNode(doc, 'span', figure ? { class: 'atrium-line-now', role: 'status' } : null);
      var open = makeNode(doc, 'button', { type: 'button', class: 'atrium-line-open', text: 'Open', onclick: function () { lineOpenWidget(barItem(mid)); } });
      var small = makeNode(doc, 'button', { type: 'button', role: 'switch', class: 'atrium-line-mobile', onclick: function () { lineSetMobile(mid, !lineMobile(mid)); } }, [
        makeNode(doc, 'span', { text: 'Show on mobile' }), makeNode(doc, 'span', { class: 'notify-switch', 'aria-hidden': 'true' }),
      ]);
      var off = makeNode(doc, 'button', { type: 'button', class: 'atrium-line-off', text: 'Remove from header bar', onclick: function () {
        lineClose(true);
        lineSwitch(mid, false);
      } });
      var shut = makeNode(doc, 'button', { type: 'button', class: 'atrium-line-shut', 'aria-label': 'Close', onclick: function () { lineClose(true); } }, [makeCloseSvg(doc, 16)]);      // on a sheet
      // Words: what they are about, their rows, and how old they are. A figure: what it can do, drawn with its own poses.
      var el = makeNode(doc, 'div', { id: 'atrium-line-card', class: 'atrium-pop is-line' + (figure ? ' is-figure' : ''), role: 'dialog', tabindex: '-1' }, figure ? [
        makeNode(doc, 'div', { class: 'atrium-line-head' }, [title, note, shut]),
        acts,
        rows,
        makeNode(doc, 'div', { class: 'atrium-line-foot' }, [small, open, off]),
      ] : [
        makeNode(doc, 'div', { class: 'atrium-line-head' }, [ico, title, open, shut]),
        rows,
        makeNode(doc, 'div', { class: 'atrium-line-foot' }, [note, small, off]),
      ]);
      lineCard = { mid: mid, figure: !!figure, el: el, rows: rows, acts: acts, ico: ico, title: title, note: note, small: small, icon: null, texts: [], held: 0 };
      stageHost().appendChild(el);
      linePaintCard(now);
      syncScrim();
      syncSheetScrollLock();
      runHold();
      lineCardEvents('addEventListener');
      (acts.firstChild || open).focus({ preventScroll: true });
      lineArm(now);
    }

    function lineCardEvents(how) {
      doc[how]('pointerdown', lineOutside, true);
      doc[how]('focusin', lineOutside, true);
      root[how]('keydown', lineCardKey, true);
      root[how]('blur', lineBlur);
    }

    // What the card hangs from: the words of a line, or the figure, as long as that is still the one of the same widget.
    function lineCardCell() {
      return lineCard && lineCard.figure ? (run.mid === lineCard.mid ? runCell : null) : lineCard && lineBtns.get(lineCard.mid);
    }

    function lineClose(restoreFocus) {
      if (!lineCard) return;
      var card = lineCard, cell = lineCardCell(), hung = card.figure ? runCell : cell;       // all figures share one button
      var inside = card.el.contains(doc.activeElement);
      lineCard = null;
      root.clearTimeout(card.held);
      lineCardEvents('removeEventListener');
      card.el.remove();
      syncScrim();
      syncSheetScrollLock();
      if (hung) {
        hung.btn.setAttribute('aria-expanded', 'false');
        hung.btn.removeAttribute('aria-controls');
      }
      if (restoreFocus || inside) {
        if (cell && cell.btn.isConnected) cell.btn.focus({ preventScroll: true });
        else lineFocusAway();
      }
      if (lineKeep.length) lineDraw(); else runHold();                       // its line may have to give way now
    }

    function lineOutside(ev) {
      var t = ev.target;
      if (!lineCard || !t || lineCard.el.contains(t) || (lineBox && lineBox.contains(t)) || (runFig && runFig.box.contains(t))) return;
      if (t === scrimEl) return;                                             // its own click closes the sheet, so the tap goes no further
      if (ev.type === 'focusin' && t === doc.body) return;
      lineClose(false);
    }

    // A click into a widget goes to its frame: all the board hears is that the window lost the focus.
    function lineBlur() {
      root.setTimeout(function () {
        if (lineCard && doc.activeElement && doc.activeElement.tagName === 'IFRAME') lineClose(false);
      }, 0);
    }

    // Arrow keys move, Enter and Space press, Escape goes through the board like every other popover. Tab stays put, and
    // anything with Ctrl or Cmd is for the board or the browser.
    function lineCardKey(ev) {
      if (!lineCard || ev.isComposing || ev.keyCode === 229 || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (doc.querySelector('dialog[open]')) return;
      var k = ev.key;
      var flat = lineCard.figure && (k === 'ArrowLeft' || k === 'ArrowRight');                // buttons beside each other
      if (!flat && ['Tab', 'ArrowDown', 'ArrowUp', 'Home', 'End'].indexOf(k) === -1) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (k === 'Tab') return;
      var btns = Array.from(lineCard.el.querySelectorAll('button')).filter(function (b) { return b.getClientRects().length; }), idx = btns.indexOf(doc.activeElement), down = k === 'ArrowDown' || k === 'ArrowRight';
      var next = k === 'Home' ? 0 : k === 'End' ? btns.length - 1 : lineCard.figure && !flat ? lineCardRow(btns, idx, down)
        : down ? (idx + 1) % btns.length : (idx <= 0 ? btns.length : idx) - 1;
      btns[next].focus({ preventScroll: true });
      btns[next].scrollIntoView({ block: 'nearest' });
    }

    // The button above or below this one: of the next row there is, the one that is closest to it.
    function lineCardRow(btns, idx, down) {
      var at = btns.map(function (b) { return b.getBoundingClientRect(); }), me = at[idx];
      if (!me) return 0;
      var tops = Array.from(new Set(at.map(function (r) { return Math.round(r.top); }))).sort(function (a, b) { return a - b; });
      var top = tops[(tops.indexOf(Math.round(me.top)) + (down ? 1 : tops.length - 1)) % tops.length], best = 0, far = Infinity;
      at.forEach(function (r, i) {
        var d = Math.abs(r.left + r.width / 2 - me.left - me.width / 2);
        if (Math.round(r.top) === top && d < far) { best = i; far = d; }
      });
      return best;
    }

    function linePaintMobile() { lineCard.small.setAttribute('aria-checked', String(lineMobile(lineCard.mid))); }

    // Rows are kept and only their text changes, so neither the focus nor a press gets lost.
    function linePaintCard(now) {
      var card = lineCard, cell = lineCardCell();
      if (!cell) { lineClose(false); return; }
      if (card.el.querySelector('button:active')) {
        root.clearTimeout(card.held);
        card.held = root.setTimeout(function () { if (lineCard === card) linePaintCard(Date.now()); }, 150);
        return;
      }
      var view = cell.view, texts = [], frame = view.frame || {};
      var icon = frame.icon || 'spark';
      var title = card.figure ? runName(view.it, view.line) : view.it.title;
      if (card.icon !== icon) { card.icon = icon; card.ico.replaceChildren(makeSvg(doc, icon, 17, 1.8)); }
      lineWrite(card.title, title);
      card.el.setAttribute('aria-label', title);
      cell.btn.setAttribute('aria-expanded', 'true');
      cell.btn.setAttribute('aria-controls', card.el.id);
      linePaintMobile();
      var list = lineRows(view.line, now);
      var leads = list.some(function (r) { return r.lead; });
      list.forEach(function (r, i) {
        var tag = r.open ? 'BUTTON' : 'DIV', row = card.rows.children[i];
        if (!row || row.tagName !== tag) {
          var fresh = makeNode(doc, tag.toLowerCase(), r.open ? { type: 'button', class: 'atrium-line-row', onclick: function () { lineOpenTarget(fresh.lineTarget); } }
            : { class: 'atrium-line-row' }, LINE_FIELDS.map(function (k) { return makeNode(doc, 'span', { class: 'is-' + k }); }));
          var focused = row && row === doc.activeElement;
          if (row) row.replaceWith(fresh); else card.rows.appendChild(fresh);
          if (focused) lineCardFocus(i);
          row = fresh;
        }
        row.lineTarget = r.open || null;
        var rowLookup = lineLookupFor(view.it.message_id);
        LINE_FIELDS.forEach(function (k, at) {
          var span = row.children[at], text = lineSay(r[k], now, false, rowLookup);
          span.hidden = !text && !lineHasIcon(r[k]) && k !== 'text' && !(k === 'lead' && leads);
          lineRuns(span, r[k], '').forEach(function (run) { linePaint(run, now, rowLookup); });
          if (text || (r[k] && r[k].some(function (p) { return typeof p !== 'string'; }))) texts.push({ el: span, pieces: r[k] });
        });
        row.classList.toggle('is-pair', row.querySelectorAll('.atrium-meter').length > 1);
      });
      while (card.rows.children.length > list.length) {
        var gone = card.rows.lastElementChild, lost = gone === doc.activeElement;
        gone.remove();
        if (lost) lineCardFocus(card.rows.children.length - 1);
      }
      card.rows.hidden = !list.length;
      if (card.figure) runPaintActs(card, view.line.runway);
      // How old a line is matters only once it may be out of date, and never for a clock.
      var last = lineLast.get(card.mid), at = last && last.fresh ? last.at : view.it.updated_at * 1000;
      var hasLive = function (row) {
        return !!row && LINE_FIELDS.some(function (k) {
          return (row[k] || []).some(function (p) {
            return p.clock || p.day || p.widget || (p.meter && p.meter.widget) || (p.of && p.of.widget) || (p.mark && (p.mark.widget || p.mark.from));
          });
        });
      };
      var ticks = hasLive(frame) || hasLive(frame.sub);
      lineWrite(card.note, card.figure ? runNow() : !ticks && now - at > 864e5 ? 'Updated ' + linePiece({ in: at }, now) : '');
      card.texts = texts;
      linePlaceCard();
    }

    function lineCardFocus(i) {
      var btns = lineCard.el.querySelectorAll('button'), row = lineCard.rows.children[i];
      (row && row.tagName === 'BUTTON' ? row : btns[0]).focus({ preventScroll: true });
    }

    // Under the end of the words, or under the middle of the figure. That one may walk away from its card, which stays.
    function linePlaceCard() {
      var cell = lineCardCell(), card = lineCard;
      if (!cell || !cell.btn.isConnected) return;
      if (card.figure) {
        if (card.wide !== root.innerWidth) { card.wide = root.innerWidth; card.spot = cell.btn.getBoundingClientRect(); }
        positionPopover(card.el, { getBoundingClientRect: function () { return card.spot; } }, 'middle');
      } else positionPopover(card.el, cell.btn, true);
      syncSheetScrollLock();
    }

    function lineOpenWidget(it) {
      if (!it) return;
      var cell = lineCard && lineCard.mid === it.message_id ? lineCardCell() : lineBtns.get(it.message_id);
      lineClose(false);
      ensureWidgetsReady().then(function (w) {
        if (w) w.openRuntime(it.message_id, { convId: it.conversation_id, title: it.title, triggerEl: cell && cell.btn, focus: true });
      }).catch(function () {});
    }

    // A row's link: a task (viewer-ACL + anti-oracle via host.task), or a widget/message.
    // The widget that wrote the row hears nothing about it.
    function lineOpenTarget(target) {
      if (!target || typeof target !== 'object') return;
      if (target.task > 0) {
        lineSeq += 1;
        lineClose(false);
        if (typeof host.task === 'function') host.task(target.task, 'Task #' + target.task + ' is not available.');
        return;
      }
      if (target.message > 0) lineOpenMessage(target.message);
    }

    function lineOpenMessage(id) {
      var seq = ++lineSeq, sess = curSessionGen();
      var over = function () { return seq !== lineSeq || sess !== curSessionGen(); };
      if (!(id > 0)) return;
      lineClose(false);
      ensureWidgetsReady().then(function (w) {
        return w && w.openRuntime(id, { probe: true, isCancelled: over, onChooserFreed: function () { lineOpenMessage(id); } });
      }).catch(function () { return null; }).then(function (r) {
        if (over() || (r && (r.ok || r.chooser || r.reason === 'launching' || r.reason === 'cancelled'))) return;
        if (typeof host.jump === 'function') return host.jump(id);
      }).catch(function () {});
    }

    // --- 6. The figure (Task #514): atrium-runway.js moves it, this part gives it its room and listens for it ---

    // Its strip lies over the header between the last tab and the first line, app or the search box. Words come first: the
    // lines have taken their room when this is measured. Nothing in the header ever moves for a figure.
    function runSync() {
      var tb = lineBox && lineTopbar(), it = null, left = 0, width = 0, row = null;
      if (tb) it = lineItems().find(function (i) { var l = lineDoc(i); return !!(l && l.runway); }) || null;
      if (!it) { runDrop(); return; }
      var line = lineDoc(it), pack = runPacks.get(line.runway.sha) || null;
      if (pack) runAsked = null;
      else {
        if (!lineAway) runFetch(it.message_id, line.runway.sha);
        pack = run.mid === it.message_id ? runPack : null;                   // the one from before stays until the new one is here
      }
      if (pack && !lineAway) {                                               // a header that is not on show has no room
        var box = tb.getBoundingClientRect(), zoom = box.width / tb.offsetWidth, words = lineBox.firstElementChild;
        row = lineFirstRow(tb);
        var gap = row.two ? RUN.near : RUN.gap, end = words ? (words.getBoundingClientRect().left - box.left) / zoom - lineSpared : row.end;
        left = Math.ceil(row.start) + gap;
        width = Math.max(0, Math.floor(end) - gap - left);
      }
      // Resize can place the card before the strip settles. Measure again when the strip changes, not when the figure walks.
      if (lineCard && lineCard.figure && (run.left !== left || run.width !== width)) lineCard.wide = 0;
      run = { mid: it.message_id, left: left, width: width, state: !pack || width < Math.max(RUN.still, pack.data.size[0]) ? 'hidden' : width < RUN.roam ? 'still' : 'roam' };
      runPack = pack;
      runReport();
      if (run.state === 'hidden') { runHide(); return; }
      if (!runFig) runMake(tb);
      runCell.view = { it: it, line: line, frame: null };
      runFig.box.hidden = false;
      runFig.box.setAttribute('data-state', run.state);
      runFig.btn.setAttribute('tabindex', barEl || lineBox.firstElementChild ? '-1' : '0');
      var shown = JSON.stringify([pack.sha, line.runway.mode, runName(it, line)]);
      if (runShown !== shown) {
        runShown = shown;
        runFig.show(Object.assign({}, pack.data, { sha: pack.sha, mode: line.runway.mode }), runName(it, line));
      }
      // Above a row of tabs it stands level with the icons beside it, not on the tabs.
      runFig.box.classList.toggle('is-row', row.two);
      runFig.box.style.top = row.two ? row.top + 'px' : '';
      runFig.box.style.height = row.two ? row.height + 'px' : '';
      runFig.place(left, width, run.state === 'roam');
      runFig.pause(!!doc.hidden);
      runFoot = box.bottom + 40 * zoom;
      runHold();
      runNotice();
    }

    function runName(it, line) { return line.runway.label || it.title; }

    // The rules for figures, and what moves them.
    function runLib() {
      if (root.LyraRunway) return Promise.resolve();
      if (!root.LyraLazy) return Promise.reject(new Error('no loader'));
      if (!runLoading) {
        runLoading = root.LyraLazy.load('atrium-runway');
        runLoading.then(function () { runLoading = null; }, function () { runLoading = null; });
      }
      return runLoading;
    }

    // A figure the server has. The browser keeps it for good, as its address has the fingerprint in it. When it does not arrive
    // it is asked for again half a minute later, or as soon as Lyra is back. While the header lacks its figure there is always
    // one request, or the wait after it: whoever ends runAsked calls runSync, which begins the next one if one is needed.
    function runFetch(mid, sha) {
      if (runAsked && runAsked.mid === mid && runAsked.sha === sha) return;  // both count: two widgets may have the same figure
      var ask = runAsked = { mid: mid, sha: sha }, gen = curGen(), sessGen = curSessionGen();
      var left = function () { return gen !== curGen() || sessGen !== curSessionGen(); };
      Promise.all([host.api('GET', '/api/v1/atrium/bar/' + mid + '/runway?v=' + sha), runLib()]).then(function (got) {
        if (left()) return;
        var pack = { sha: root.LyraRunway.sha256(utf8Bytes(JSON.stringify(got[0]))), data: got[0] };
        runPacks.set(pack.sha, pack);
        runSync();
        if (pack.sha !== sha) return Promise.reject({ status: 404 });        // there is another one by now, and a line that names it
      }).catch(function (err) {
        if (left() || runAsked !== ask) return;
        if (err && err.status === 404) fetchBar();                           // it has been taken off, or replaced
        root.setTimeout(function () { if (!left() && runAsked === ask) { runAsked = null; runSync(); } }, 30000);
      });
    }

    function runMake(tb) {
      runFig = root.LyraRunway.create({
        document: doc, now: lineClock, random: Math.random, hour: function () { return new Date().getHours(); },
        frame: function (fn) { return root.requestAnimationFrame(fn); }, unframe: function (id) { root.cancelAnimationFrame(id); },
        later: function (fn, ms) { return root.setTimeout(fn, ms); }, unlater: function (id) { root.clearTimeout(id); },
        calm: function () { return !!(runCalm && runCalm.matches); }, typing: function () { return lineClock() - runTyped < 15000; },
        told: function () { Promise.resolve().then(function () { if (lineCard && lineCard.figure) linePaintCard(Date.now()); }); },
      });
      runCell = { btn: runFig.btn, view: null };
      runFig.btn.setAttribute('aria-haspopup', 'dialog');
      runFig.btn.setAttribute('aria-expanded', 'false');
      var finger = false;
      runFig.btn.addEventListener('pointerdown', function (ev) { finger = ev.pointerType !== 'mouse'; });
      runFig.btn.addEventListener('click', function (ev) {
        linePress(run.mid, true);
        if (finger && ev.detail > 0 && lineCard) runFig.touch(runAt(ev));
      });
      runFig.btn.addEventListener('keydown', function (ev) {
        if (ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey || ['ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(ev.key) === -1) return;
        ev.preventDefault();
        moveInRow(runFig.btn, ev.key);
      });
      runFig.btn.addEventListener('focus', runHold);
      runFig.btn.addEventListener('blur', runHold);
      tb.insertBefore(runFig.box, lineBox);
      runCalls = null;
      runEvents('addEventListener');
    }

    function runEvents(how) {
      doc[how]('pointermove', runPointer, { passive: true });
      doc.documentElement[how]('pointerleave', runPointer);
      doc[how]('input', runType, true);
      if (runCalm && runCalm[how]) runCalm[how]('change', runRefresh);
    }

    function runRefresh() { if (runFig) runFig.refresh(); }
    function runType() { runTyped = lineClock(); }

    function runHide() {
      if (!runFig) return;
      if (lineCard && lineCard.figure) lineClose(false);
      var held = runFig.btn === doc.activeElement;
      runFig.box.hidden = true;
      runFig.pause(true);
      runCalls = null;
      if (held) lineFocusAway();
    }

    function runDrop() {
      runHide();
      run = { mid: 0, state: 'hidden', left: 0, width: 0 };
      runPack = runAsked = null;
      runShown = '';
      if (runFig) {
        runEvents('removeEventListener');
        runFig.destroy();
        runFig = runCell = null;
      }
      runReport();
    }

    // It stays where it is while its card is open, the keyboard is on it, or the apps are being arranged.
    function runHold() {
      if (runFig) runFig.hold(arranging || !!(lineCard && lineCard.figure) || (runFig.btn === doc.activeElement && runFig.btn.matches(':focus-visible')));
    }

    // Only the header and a little below it count. Everywhere else the pointer costs one comparison. Only a mouse is ever near:
    // a finger is on it or gone, and nothing says when it has left.
    function runPointer(ev) {
      if (run.state === 'hidden') return;
      runFig.point(ev.type !== 'pointermove' || ev.pointerType !== 'mouse' || ev.clientY > runFoot ? null : runAt(ev));
    }

    // Where in its strip that was.
    function runAt(ev) {
      var box = runFig.box.getBoundingClientRect();
      return (ev.clientX - box.left) * runFig.box.offsetWidth / (box.width || 1);
    }

    // The badges on the Chats tab count what waits for the reader: messages that mention them and questions to them. The figure
    // notices when there are more of them, and nothing else that arrives.
    function runNotice() {
      var calls = ['tab-mentions', 'tab-questions'].map(function (id) {
        var badge = doc.getElementById(id);
        return badge && !badge.hidden ? parseInt(badge.textContent.replace(/\D/g, ''), 10) || 1 : 0;
      });
      var more = !!runCalls && calls.some(function (n, i) { return n > runCalls[i]; });
      runCalls = calls;
      if (more) runFig.notice();
    }

    // How it stands in this window, for the widget: it may say why there is nothing to see.
    function runState(mid) {
      var it = barItem(mid), line = it && lineDoc(it), mine = run.mid === mid;
      return { on: !!it, mobile: !!it && it.mobile === true, state: mine ? run.state : 'hidden', width: run.width, taken: lineHere(it) && !mine && run.mid > 0,
        mode: (line && line.runway && line.runway.mode) || 'auto', label: (line && line.runway && line.runway.label) || '' };
    }

    function runReport() {
      runTell.forEach(function (w, mid) {
        if (w.over()) { runTell.delete(mid); return; }
        var state = runState(mid), sig = JSON.stringify(state);
        if (sig === w.sig) return;
        w.sig = sig;
        w.tell(state);
      });
    }

    // A checked line with its figure put aside: from here on the line only names it.
    function runSplit(line) {
      if (!line.runway) return line;
      var data = Object.assign({}, line.runway), head = { mode: data.mode, label: data.label };
      delete data.mode;
      delete data.label;
      head.sha = root.LyraRunway.sha256(utf8Bytes(JSON.stringify(data)));
      runPacks.set(head.sha, { sha: head.sha, data: data });
      return runWith(Object.assign({}, line, { runway: head }), {});
    }

    // The same line with another mode or name, in the one form in which lines are compared. A figure that cannot sleep does not.
    function runWith(line, change) {
      var head = Object.assign({}, line.runway, change), pack = runPacks.get(head.sha), out = { sha: head.sha };
      if (head.mode && head.mode !== 'auto' && (head.mode !== 'sleep' || (pack && (pack.data.clips || {}).sleep))) out.mode = head.mode;
      if (head.label) out.label = head.label;
      return Object.assign({}, line, { runway: out });
    }

    // A line with all of its figure, as the server takes one it does not know yet.
    function runWhole(line) {
      var head = line && line.runway, pack = head && runPacks.get(head.sha);
      return pack ? Object.assign({}, line, { runway: Object.assign({}, pack.data, head.mode && { mode: head.mode }, head.label && { label: head.label }) }) : line;
    }

    // The Owner's choice is part of the line, so it is saved like one and holds on every device.
    function runSetMode(mid, mode) {
      var it = barItem(mid), last = lineLast.get(mid), line = it && lineDoc(it), next = line && line.runway && runWith(line, { mode: mode });
      if (!next || !runPacks.has(next.runway.sha)) return;                   // the next figure is on its way: nobody knows yet what it can do
      lineLast.set(mid, { doc: next, json: JSON.stringify(next), at: Date.now(), taint: !!(last && last.fresh && last.taint), gone: !last || last.gone, fresh: true });
      lineSave(mid);
      lineSync(true);
    }

    // What it is doing, in a word or two.
    function runNow() {
      var now = runFig.state();
      return now.text || (now.is === 'asleep' ? 'Asleep' : run.state === 'still' && (runPack.data.clips || {}).walk ? 'No room to walk'
        : now.is === 'up' ? 'Walking' : 'Resting');
    }

    // Its buttons, with what they do drawn on them. The card stays open: whoever has pressed one may want to see the next.
    function runPaintActs(card, head) {
      var mid = card.mid, fig = runPack.data, calm = !!(runCalm && runCalm.matches);
      var list = (fig.actions || []).filter(function (a) { return a.mode || ((a.go || !calm) && runFig.can(a)); });
      var sig = JSON.stringify([runPack.sha, list, head.mode]);
      card.acts.hidden = !list.length;
      if (card.sig === sig) return;
      card.sig = sig;
      var at = Array.from(card.acts.children).indexOf(doc.activeElement);
      card.el.style.setProperty('--acts', String(list.length));
      card.acts.replaceChildren.apply(card.acts, list.map(function (a) {
        var on = !!a.mode && head.mode === a.mode;
        return makeNode(doc, 'button', { type: 'button', class: 'atrium-line-act', onclick: function () {
          if (a.mode) runSetMode(mid, on ? 'auto' : a.mode);
          else if (runFig) runFig.act(a);
        } }, [root.LyraRunway.picture(doc, fig, a, on), makeNode(doc, 'span', { text: on ? a.off : a.text })]);
      }));
      if (at !== -1) (card.acts.children[Math.min(at, list.length - 1)] || card.el.querySelector('button')).focus({ preventScroll: true });
    }

    function lineReset() {
      lineWatchGen += 1;
      runTell.clear();
      runPacks.clear();
      runAsked = null;
      lineWatchData.clear();
      lineWatchInflight.clear();
      lineWatchRefetch.clear();
      lineWatchRefs.clear();
      lineSaves.forEach(function (s) { root.clearTimeout(s.timer); });
      lineSaves.clear();
      lineLast.clear();
      barCode.clear();
      bar = { rev: -1, items: [] };
      barWanted = -1;
      barFetching = barAgain = false;
      lineSeq += 1;
      lineTight = { key: '', on: false };
      lineAsks.clear();
      lineAway = lineMissed = false;
      removeLine();
    }

    function lineWake() {
      if (runFig) runFig.pause(doc.hidden || run.state === 'hidden');
      if (doc.hidden) { stopCalendarDate(); lineFlush(); root.clearTimeout(lineTimer); lineTimer = 0; }
      else { refreshLineWidgets(); lineTick(); }
    }

    function applyLayout(data, seq, gen, sessGen) {
      if (!data || typeof data.rev !== 'number') return false;
      var st = { gen: curGen(), sessGen: curSessionGen(), appliedSeq: appliedSeq, layout: layout, rev: rev };
      if (!shouldApplyLayout(st, data.rev, seq, gen, sessGen)) return false;
      if (typeof seq === 'number' && seq > appliedSeq) appliedSeq = seq;
      var prevRemoteOrgs = new Set();
      if (layout && Array.isArray(layout.remote_items)) {
        for (var pi = 0; pi < layout.remote_items.length; pi++) {
          if (layout.remote_items[pi] && layout.remote_items[pi].saved_guest_org_id != null) {
            prevRemoteOrgs.add(Number(layout.remote_items[pi].saved_guest_org_id));
          }
        }
      }
      runtimes.forEach(function (rt) {
        if (rt && rt.remote && rt.orgId != null) prevRemoteOrgs.add(Number(rt.orgId));
      });
      layout = data;
      rev = data.rev;
      refreshCalendarDate();
      if (calendarDialog) calendarDialog.paint();
      if (activeRemoteLaunch && !isRemoteLaunchValid(activeRemoteLaunch)) {
        cancelRemoteLaunch(false);
      }
      var nextRemoteOrgs = new Set();
      var nextRem = remoteItemsList();
      for (var ni = 0; ni < nextRem.length; ni++) {
        if (nextRem[ni] && nextRem[ni].saved_guest_org_id != null) {
          nextRemoteOrgs.add(Number(nextRem[ni].saved_guest_org_id));
        }
      }
      var lostOrg = false;
      prevRemoteOrgs.forEach(function (oid) { if (!nextRemoteOrgs.has(oid)) lostOrg = true; });
      if (isOwnerRole() && lostOrg) {
        if (fedMod && typeof fedMod.onBoardSync === 'function') {
          fedMod.onBoardSync();
        } else if (hasAnyRemoteRuntime() && typeof host.ensureFederation === 'function') {
          ensureFederationReady().then(function (f) {
            if (f && typeof f.onBoardSync === 'function') f.onBoardSync();
          });
        }
      }
      if (isOwnerRole() && remoteItemsList().length > 0 && !fedMod && !fedBootRequested && typeof host.ensureFederation === 'function') {
        fedBootRequested = true;
        ensureFederationReady().then(function () { if (isOwnerRole() && remoteItemsList().length > 0) render(); });
      }
      render();
      if (activePickerHooks && typeof activePickerHooks.onLayoutRefresh === 'function') {
        activePickerHooks.onLayoutRefresh();
      }
      emitLayout();
      return true;
    }

    function fetchIcons() {
      if (curRole() === 'guest') return Promise.resolve(null);
      var seq = ++iconsFetchSeq;
      var gen = curGen();
      var sessGen = curSessionGen();
      iconsInflight = host.api('GET', '/api/v1/atrium/icons').then(function (data) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return customIcons;
        if (seq < iconsAppliedSeq) return customIcons;
        if (data && Array.isArray(data.icons)) {
          iconsAppliedSeq = seq;
          customIcons = data.icons;
          if (typeof data.icons_rev === 'number') iconsRev = data.icons_rev;
          if (data.limits && typeof data.limits === 'object') iconLimits = Object.assign({}, DEFAULT_ICON_LIMITS, data.limits);
          if (activePickerHooks && typeof activePickerHooks.onIconsRefresh === 'function') {
            activePickerHooks.onIconsRefresh();
          }
        }
        return customIcons;
      }, function () {
        return customIcons;
      }).finally(function () {
        if (seq === iconsFetchSeq) iconsInflight = null;
      });
      return iconsInflight;
    }

    function fetchLayout() {
      if (inflight) { refetchQueued = true; return inflight; }
      var seq = ++fetchSeq;
      var gen = curGen();
      var sessGen = curSessionGen();
      inflight = host.api('GET', '/api/v1/atrium').then(function (data) {
        applyLayout(data, seq, gen, sessGen);
        if (isOwnerRole() && data && gen === curGen() && sessGen === curSessionGen()) applyBar(data.bar);
        return layout;
      }, function () {
        return layout;
      }).finally(function () {
        inflight = null;
        if (refetchQueued) { refetchQueued = false; fetchLayout(); }
      });
      return inflight;
    }

    function applyOps(ops, opts) {
      var o = opts || {};
      var gen = curGen();
      var sessGen = curSessionGen();
      if (typeof o.expectedRev === 'number' && layout && rev > o.expectedRev) {
        if (typeof o.onStaleRev === 'function') o.onStaleRev(layout);
        else host.toast && host.toast('Atrium updated elsewhere. Refreshed.', 'warn');
        return Promise.resolve(null);
      }
      var expected = typeof o.expectedRev === 'number' ? Math.max(0, o.expectedRev) : Math.max(0, rev);
      return host.api('POST', '/api/v1/atrium/ops', {
        expected_rev: expected,
        client_op_id: o.clientOpId || makeClientOpId(),
        ops: ops,
      }).then(function (data) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return null;
        applyLayout(data, ++fetchSeq, gen, sessGen);
        if (typeof o.onSuccess === 'function') o.onSuccess(data);
        return data;
      }, function (err) {
        if (gen !== curGen() || sessGen !== curSessionGen()) return null;
        var code = errCode(err);
        if ((err && err.status === 409) && code === 'stale_rev') {
          return fetchLayout().then(function (fresh) {
            if (typeof o.onStaleRev === 'function') o.onStaleRev(fresh || layout);
            else host.toast && host.toast('Atrium updated elsewhere. Refreshed.', 'warn');
            return null;
          });
        }
        var msg = errMessage(err, 'Could not update Atrium.');
        if (typeof o.onError === 'function') o.onError(msg, code);
        else host.toast && host.toast(msg, 'bad');
        return null;
      });
    }

    function onRuntimes(list) {
      var w = typeof host.getWidgets === 'function' ? host.getWidgets() : null;
      if (w) attachWidgets(w);
      runtimes.clear();
      if (Array.isArray(list)) {
        for (var i = 0; i < list.length; i++) {
          var rt = list[i];
          if (!rt || rt.mid == null) continue;
          if (rt.remote && !isOwnerRole()) continue;
          var rk = rt.key || (rt.remote && rt.orgId != null ? ('org:' + rt.orgId + ':' + rt.mid) : ('local:' + Number(rt.mid)));
          runtimes.set(rk, rt);
        }
      }
      render();
    }

    function onBoard(boardRev, boardCount) {
      var w = typeof host.getWidgets === 'function' ? host.getWidgets() : null;
      if (w) attachWidgets(w);
      var bRev = typeof boardRev === 'number' ? boardRev : 0;
      var bCount = typeof boardCount === 'number' ? boardCount : 0;
      var localCuratedCount = layout ? (layout.items.length + remoteItemsList().length + (calendarSetting() ? 1 : 0)) : 0;
      var barCount = isOwnerRole() ? bar.items.length : 0;
      if (bCount > 0 || (layout && (bRev > rev || localCuratedCount > 0 || barCount > 0))) {
        if (!layout || bRev > rev || bCount !== (localCuratedCount + barCount)) fetchLayout();
      } else {
        render();
      }
    }

    function onEvent(d) {
      var needLayout = !d || typeof d.rev !== 'number' || !layout || d.rev > rev;
      var needIcons = curRole() !== 'guest' && d && typeof d.icons_rev === 'number' && d.icons_rev > iconsRev;
      if (needIcons) {
        if (activePickerHooks) fetchIcons();
        else customIcons = null;
      }
      if (needLayout) fetchLayout();
      else if (isOwnerRole() && d && typeof d.bar_rev === 'number') barNews(d.bar_rev);
    }

    function onWidgetEvent(d) {
      if (!d) return;
      var mid = Number(d.message_id);
      if (isOwnerRole() && mid > 0 && !d.record_op && typeof d.quick_listed !== 'boolean') {
        lineWatchRefs.forEach(function (ref) {
          if (ref.targetMid === mid || ref.barMid === mid) fetchLineWidget(ref.targetMid, ref.barMid);
        });
      }
      if (!layout) return;
      // A widget may lose its place in the header, get it back, or come under a Guest's code: the server decides again.
      if (isOwnerRole() && (d.reopened || barItem(mid))) {
        var code = d.bundle_sha256 || barCode.get(mid);
        if (d.ended || d.reopened || d.renamed || d.is_guest_author || code !== barCode.get(mid)) fetchBar();
        barCode.set(mid, code);
      }
      if (d.renamed) {
        var hasItem = layout.items.some(function (it) { return !it.hidden && Number(it.widget_message_id) === mid; });
        if (hasItem) fetchLayout();
        if (!d.ended && !d.reopened) return;
      }
      if (d.reopened) {
        var reopenedAny = false;
        for (var r = 0; r < layout.items.length; r++) {
          var rit = layout.items[r];
          if (!rit.hidden && Number(rit.widget_message_id) === mid && rit.widget && rit.widget.ended) {
            rit.widget.ended = false;
            reopenedAny = true;
          }
        }
        if (reopenedAny) render();
        fetchLayout();
        return;
      }
      if (!d.ended) return;
      var changed = false;
      for (var i = 0; i < layout.items.length; i++) {
        var it = layout.items[i];
        if (!it.hidden && Number(it.widget_message_id) === mid && it.widget && !it.widget.ended) {
          it.widget.ended = true;
          changed = true;
        }
      }
      if (changed) render();
      fetchLayout();
    }

    function onReconnect() {
      if (!layout) return;
      if (runAsked) { runAsked = null; runSync(); }                          // what was on its way may never arrive
      fetchLayout();
      if (isOwnerRole()) { lineRetry(); refreshLineWidgets(); }
    }

    function fromWidget(action, info) {
      if (!info) return;
      if (action === 'line') { if (isOwnerRole()) lineSwitch(Number(info.mid), !!info.on); return; }
      if (action === 'mobile') { if (isOwnerRole()) lineSetMobile(Number(info.mid), !!info.on, true); return; }
      if (info.remote && !isOwnerRole()) return;
      var run = function () {
        if (action === 'pin') {
          if (info.remote) {
            openPicker({
              mode: 'pin',
              remote: true,
              orgId: info.orgId,
              orgName: info.orgName || '',
              convId: info.convId,
              mid: info.mid,
              title: info.title,
              anchor: info.anchor,
            });
          } else {
            openPicker({ mode: 'pin', mid: info.mid, title: info.title, isGuestAuthor: !!info.isGuestAuthor, anchor: info.anchor });
          }
        } else if (action === 'unpin') {
          if (info.remote) {
            var rit = remoteItemByRef(info.orgId, info.convId, info.mid);
            if (rit) unpinItem(rit.id, true);
          } else {
            var it = itemByMid(info.mid);
            if (it) unpinItem(it.id, false);
          }
        }
      };
      if (!layout) fetchLayout().then(run);
      else run();
    }

    function handleEscape() {
      // 5-layer Escape: (1) drag / kbGrab / pending reconnect -> (2) picker / menu / rename / confirm / fallback -> (3) compact folder back -> (4) folder / overflow (arrange mode goes too when the bar shows no icons) -> (5) arrange mode.
      if (doc.querySelector && doc.querySelector('dialog.lw-chooser-dlg[open]')) return false;
      if (activeDrag) { cancelDrag(true); return true; }
      if (kbGrab) { kbGrab = null; render(); notifyLive('Move canceled.'); return true; }
      if (activeRemoteLaunch) {
        if (!isRemoteLaunchValid(activeRemoteLaunch)) {
          cancelRemoteLaunch(false);
        } else {
          var wasReconn = !!activeRemoteLaunch.wasReconnect;
          cancelRemoteLaunch(true);
          notifyLive(wasReconn ? 'Reconnect canceled.' : 'Launch canceled.');
          return true;
        }
      }
      if (lineCard) { lineClose(true); return true; }
      if (popStack.length) {
        var top = popStack[popStack.length - 1];
        if (top.kind === 'picker' || top.kind === 'menu' || top.kind === 'rename' || top.kind === 'confirm' || top.kind === 'fallback') {
          closeTopPopover(true);
          return true;
        }
        if (top.kind === 'overflow' && top.data && top.data.folderId != null) {
          exitDrawerFolder(true);
          return true;
        }
        closePopovers(true);
        return true;
      }
      if (arranging) { setArranging(false); return true; }
      return false;
    }

    function isOverlayOpen() {
      return popStack.length > 0 || !!activeDrag || !!kbGrab || !!lineCard;
    }

    function reset() {
      stopCalendarDate();
      dateKey = '';
      clearCalendarLine();
      if (calendarDialog) { calendarDialog.el.close(); calendarDialog = null; }
      cancelRemoteLaunch(false);
      orgConnectSpin.forEach(function (entry) {
        if (entry && entry.timer) root.clearTimeout(entry.timer);
      });
      orgConnectSpin.clear();
      remoteUnavailable.clear();
      restoreModalInert();
      if (modalScrimEl) { modalScrimEl.remove(); modalScrimEl = null; }
      if (modalFocusBound) {
        doc.removeEventListener('focusin', onModalFocusIn, true);
        modalFocusBound = false;
      }
      fedMod = null;
      fedBootRequested = false;
      fetchSeq += 1;
      appliedSeq = fetchSeq;
      inflight = null;
      refetchQueued = false;
      iconsFetchSeq += 1;
      iconsAppliedSeq = iconsFetchSeq;
      iconsInflight = null;
      customIcons = null;
      iconsRev = -1;
      iconLimits = Object.assign({}, DEFAULT_ICON_LIMITS);
      activePickerHooks = null;
      rev = -1;
      layout = null;
      chatNames = null;
      chatNamesAt = 0;
      runtimes.clear();
      clearFlip();
      if (unsubRuntimes) { try { unsubRuntimes(); } catch (_e) { /* ignored */ } unsubRuntimes = null; }
      attachedWidgets = null;
      removeBarDom();
      lineReset();
      syncPopoverKeyListener();
      emitLayout();
    }

    function onWindowResize() {
      var phone = isPhone();
      var compact = isCompactAtrium();
      var crossedPhone = phone !== lastPhone;
      var crossedCompact = compact !== lastCompact;
      if (crossedPhone || crossedCompact) {
        var activeBefore = doc.activeElement;
        var hadOverlayFocus = popStack.some(function (p) { return p.el && p.el.contains(activeBefore); });
        var hadBarFocus = !!(barEl && barEl.contains(activeBefore));
        lastPhone = phone;
        lastCompact = compact;
        cancelDrag(false);
        if (crossedCompact && compact) {
          var legFolder = popStack.find(function (p) { return p.kind === 'folder'; });
          if (legFolder) {
            var legFid = legFolder.data && legFolder.data.folderId;
            var legValid = legFid != null && folderById(legFid) && folderById(legFid).item_count > 0;
            closePopovers(false);
            var upPop = makeNode(doc, 'div', {
              id: DRAWER_SHEET_ID,
              class: 'atrium-pop is-overflow' + (arranging ? ' is-arranging' : ''),
              role: 'dialog',
              'aria-label': arranging ? 'Atrium (arranging)' : 'Atrium',
              tabindex: '-1',
            });
            pushPopover(
              'overflow',
              upPop,
              barEl && barEl.querySelector('[data-at-overflow="1"]'),
              {
                folderId: legValid ? legFid : null,
                rootScrollTop: 0,
                backFocusKey: legValid ? ('folder:' + legFid) : null,
                backIndex: legValid ? visibleRootIndexOfFolder(legFid) : -1,
                lockedMinH: 0,
              },
              ['folder', 'overflow', 'menu', 'picker', 'rename', 'confirm'],
              'more'
            );
          } else {
            for (var cIdx = 0; cIdx < popStack.length; cIdx++) {
              if (popStack[cIdx].kind === 'overflow') {
                while (popStack.length > cIdx + 1) {
                  var cChild = popStack.pop();
                  if (cChild.kind === 'picker') activePickerHooks = null;
                  if (cChild.data) cChild.data.lockedMinH = 0;
                  if (cChild.el) {
                    cChild.el.style.minHeight = '';
                    cChild.el.remove();
                  }
                }
                break;
              }
            }
          }
        }
        if (crossedCompact && !compact) {
          for (var j = 0; j < popStack.length; j++) {
            var op = popStack[j];
            if (op.kind === 'overflow') {
              while (popStack.length > j + 1) {
                var child = popStack.pop();
                if (child.kind === 'picker') activePickerHooks = null;
                if (child.data) child.data.lockedMinH = 0;
                if (child.el) {
                  child.el.style.minHeight = '';
                  child.el.remove();
                }
              }
              if (op.data) {
                op.data.folderId = null;
                op.data.backFocusKey = null;
                op.data.backIndex = -1;
                op.data.lockedMinH = 0;
              }
              if (op.el) {
                op.el.classList.remove('is-folder');
                op.el.style.minHeight = '';
                op.el.removeAttribute('id');
                op.el.setAttribute('aria-label', 'More Atrium widgets');
              }
              break;
            }
          }
        }
        for (var i = 0; i < popStack.length; i++) {
          var p = popStack[i];
          if (p.data) p.data.lockedMinH = 0;
          if (p.el) p.el.style.minHeight = '';
          if (p.kind === 'overflow' && p.el) {
            if (compact) p.el.id = DRAWER_SHEET_ID;
            else p.el.removeAttribute('id');
          }
          positionPopover(p.el, p.anchor);
        }
        linePlaceCard();
        syncScrim();
        syncPopoverKeyListener();
        syncModalFallbackIsolation();
        syncExpandedAttrs();
        syncSheetScrollLock();
        if (barEl) render();
        if (hadOverlayFocus || hadBarFocus) {
          var curAct = doc.activeElement;
          var topSurv = popStack.length ? popStack[popStack.length - 1] : null;
          var lostFocus = !curAct || curAct === doc.body || curAct === doc.documentElement || !curAct.isConnected
            || (topSurv && topSurv.el && !topSurv.el.contains(curAct));
          if (lostFocus) {
            if (topSurv && topSurv.el) focusDrawerFallback(topSurv.el, null, -1);
            else focusResolved({ key: 'more', el: null });
          }
        }
        return;
      }
      for (var k = 0; k < popStack.length; k++) {
        var pk = popStack[k];
        if (pk.data && pk.data.lockedMinH) {
          pk.data.lockedMinH = 0;
          if (pk.el) pk.el.style.minHeight = '';
        }
        if (pk.el) positionPopover(pk.el, pk.anchor);
      }
      linePlaceCard();
      syncScrim();
      syncSheetScrollLock();
      if (barEl) scheduleRender();
    }
    function onKeyboardChange() {
      for (var k = 0; k < popStack.length; k++) {
        var pk = popStack[k];
        if (pk.el) positionPopover(pk.el, pk.anchor);
      }
      linePlaceCard();
      syncScrim();
      syncSheetScrollLock();
    }
    function onFedOrgState(ev) {
      var det = ev && ev.detail;
      if (det && det.orgId != null) {
        var oid = Number(det.orgId);
        if (det.status === 'signed_in') {
          var prefix = String(oid) + ':';
          remoteUnavailable.forEach(function (_v, k) {
            if (k.startsWith(prefix)) remoteUnavailable.delete(k);
          });
        } else if (fedMod && typeof fedMod.getOrgState === 'function') {
          var ost = fedMod.getOrgState(oid);
          if (ost && ost.ready && ost.exists === false && activeRemoteLaunch && activeRemoteLaunch.orgId === oid) {
            cancelRemoteLaunch(false);
          }
        }
      }
      pruneOrgConnectSpin();
      if (isOwnerRole() && (remoteItemsList().length > 0 || hasAnyRemoteRuntime())) render();
    }
    if (root && typeof root.addEventListener === 'function') {
      root.addEventListener('resize', onWindowResize);
      root.addEventListener('lyra:kb', onKeyboardChange);
      root.addEventListener('lyra:fed-org-state', onFedOrgState);
      root.addEventListener('pagehide', lineFlush);
      root.addEventListener('pageshow', lineTick);
      root.addEventListener('focus', lineTick);
      doc.addEventListener('visibilitychange', lineWake);
      // With no line and no app on show nothing watches the row, so a window that grows again has to say so.
      if (lineMedia && lineMedia.addEventListener) lineMedia.addEventListener('change', scheduleRowCheck);
    }

    var initW = typeof host.getWidgets === 'function' ? host.getWidgets() : null;
    if (initW) attachWidgets(initW);

    function dispatch(k, a, b) {
      if (k === 'board') return onBoard(a, b);
      if (k === 'atrium') return onEvent(a);
      if (k === 'widget') return onWidgetEvent(a);
      if (k === 'sync') return onReconnect();
      if (k === 'calendar-options') return calendarOptions(a);
      if (k === 'calendar') return syncCalendarLine(true);
      if (k === 'rt') return onRuntimes(a);
      if (k === 'act') return fromWidget(a, b);
      if (k === 'line') return lineFromWidget(a);
      if (k === 'pin') return a && a.line ? !!barItem(a.line) : a && a.mobile ? lineMobile(Number(a.mobile)) : isPinned(a);
      if (k === 'iconFor') return iconFor(a);
      if (k === 'keep') { if (String(a) !== String(lineKeep)) { lineKeep = a; lineSync(true); } return undefined; }
      if (k === 'open') return isOverlayOpen();
      if (k === 'esc') return handleEscape();
      if (k === 'close') { lineClose(a); return closePopovers(a); }
      if (k === 'reset') return reset();
      if (k === 'key') return handleKey(a, b);
      if (k === 'hotkey') return handleIframeHotkey(a, b);
      return undefined;
    }

    return {
      on: dispatch,
      onBoard: onBoard,
      onEvent: onEvent,
      onWidgetEvent: onWidgetEvent,
      onReconnect: onReconnect,
      onRuntimes: onRuntimes,
      fromWidget: fromWidget,
      isPinned: isPinned,
      iconFor: iconFor,
      isOverlayOpen: isOverlayOpen,
      handleEscape: handleEscape,
      closePopovers: closePopovers,
      reset: reset,
      getState: function () { return { rev: rev, layout: layout, arranging: arranging, popCount: popStack.length }; },
      openArrange: function (on) { setArranging(on !== false); },
      openFolder: openFolderPopover,
      openPicker: openPicker,
      fetchLayout: fetchLayout,
      fetchIcons: fetchIcons,
      destroy: function () {
        reset();
        if (root && typeof root.removeEventListener === 'function') {
          root.removeEventListener('resize', onWindowResize);
          root.removeEventListener('lyra:kb', onKeyboardChange);
          root.removeEventListener('lyra:fed-org-state', onFedOrgState);
          root.removeEventListener('pagehide', lineFlush);
          root.removeEventListener('pageshow', lineTick);
          root.removeEventListener('focus', lineTick);
          doc.removeEventListener('visibilitychange', lineWake);
          if (lineMedia && lineMedia.removeEventListener) lineMedia.removeEventListener('change', scheduleRowCheck);
        }
      },
    };
  }

  root.LyraAtrium = {
    TONES: TONES,
    PICKABLE_TONES: PICKABLE_TONES,
    FALLBACK_TONE: FALLBACK_TONE,
    TONE_LABELS: TONE_LABELS,
    GLYPHS: GLYPHS,
    GLYPH_IDS: GLYPH_IDS,
    fnv1a32: fnv1a32,
    remoteAutoIconSeed: remoteAutoIconSeed,
    resolveAutoIcon: resolveAutoIcon,
    parseIconRef: parseIconRef,
    permissions: permissions,
    classifyDragZone: classifyDragZone,
    isCompactAtriumWidth: isCompactAtriumWidth,
    computeStripLayout: computeStripLayout,
    selectFolderPreviewItems: selectFolderPreviewItems,
    selectCompactPreviewEntries: selectCompactPreviewEntries,
    filterCreateFolderPeers: filterCreateFolderPeers,
    shouldApplyLayout: shouldApplyLayout,
    duplicateLabels: duplicateLabels,
    resolvePopoverNavIndex: resolvePopoverNavIndex,
    computePopoverScrollTop: computePopoverScrollTop,
    HOTKEY_STORAGE_KEY: HOTKEY_STORAGE_KEY,
    hotkeyStorageKeyFor: hotkeyStorageKeyFor,
    hotkeyTargetOfEntry: hotkeyTargetOfEntry,
    hotkeyTargetSig: hotkeyTargetSig,
    normalizeHotkeyMap: normalizeHotkeyMap,
    readHotkeysFromStorage: readHotkeysFromStorage,
    writeHotkeysToStorage: writeHotkeysToStorage,
    bindHotkeyInMap: bindHotkeyInMap,
    unbindHotkeyInMap: unbindHotkeyInMap,
    line: { check: checkLine, at: lineFrameAt, say: lineSay, forms: lineForms, meter: lineMeter },
    calendarDate: calendarDate,
    create: create,
  };
})(typeof window !== 'undefined' ? window : globalThis);
