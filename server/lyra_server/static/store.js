// Lyra store.js: fault-tolerant localStorage for board view state and composer drafts.
// UI_SPEC_AND_QA section 3. Zero dependencies; storage can be injected for tests.
//
//   var s = LyraStore.create();                 // window.localStorage, or memory if blocked
//   s.view.load({ desktop, convIds, agentIds }) // sanitized view state
//   s.view.save(state)
//   s.drafts.key({ convId }) / key({ agentId }) // "lyra.ui.v2.draft.conv:4" / ".pending:7"
//   s.drafts.save(key, { text, replyToId, mode, attachments }) // deletes the entry when empty
//   s.drafts.load(key) / clear(key) / migrate(pendingKey, convKey)
(function (root) {
  'use strict';

  var VIEW_KEY = 'lyra.ui.v2.state';
  var DRAFT_PREFIX = 'lyra.ui.v2.draft.';
  var TABS = ['chats', 'projects', 'senate', 'guests', 'agents'];
  var LEGACY_TABS = { board: 'chats', usage: 'chats', admin: 'senate', 'admin-senate': 'senate' };
  var GROUPS = ['machine', 'provider'];
  var THEMES = ['dark', 'light'];
  // Pinned, Direct Message, Project & task chats, DM Between Agents
  var CONV_GROUPS = ['pinned', 'dm', 'group', 'team'];
  var CONV_TABS = ['dm', 'group'];
  var DEFAULT_COLLAPSED = ['team'];
  var SENATE_TABS = ['governance', 'servers'];
  var PROJECT_FILTERS = ['all', 'active', 'paused', 'completed', 'archived'];
  var TASK_FILTERS = ['all', 'open', 'planning', 'in_progress', 'in_review', 'blocked', 'done', 'cancelled'];
  var CONV_LIST = { min: 240, max: 440, initial: 290 };
  var PROJ_LIST = { min: 240, max: 440, initial: 300 };
  var SIDEBAR = { min: 280, max: 560, initial: 360 };
  var MAX_DRAFT = 20000;
  var MAX_IDS = 200;
  var MAX_ATTACHMENTS = 8;
  var MAX_ROSTER_ORDER = 500;
  var MAX_ROSTER_PROVIDERS = 100;
  var CTRL_RE = /[\x00-\x1f\x7f]/;

  function memoryStorage() {
    var data = new Map();
    return {
      getItem: function (k) { return data.has(k) ? data.get(k) : null; },
      setItem: function (k, v) { data.set(String(k), String(v)); },
      removeItem: function (k) { data.delete(k); },
      key: function (i) { return Array.from(data.keys())[i] || null; },
      get length() { return data.size; },
    };
  }

  function defaultStorage() {
    try {
      var s = root.localStorage;           // Safari private mode can throw on access
      var probe = '__lyra_probe__';
      s.setItem(probe, '1');
      s.removeItem(probe);
      return s;
    } catch (_e) {
      return memoryStorage();
    }
  }

  function safeStore(storage) {
    return {
      get: function (k, fallback) {
        try {
          var raw = storage.getItem(k);
          return raw == null ? fallback : JSON.parse(raw);
        } catch (_e) { return fallback; }
      },
      set: function (k, v) {
        try { storage.setItem(k, JSON.stringify(v)); return true; }
        catch (_e) { return false; }      // QuotaExceededError, SecurityError
      },
      remove: function (k) {
        try { storage.removeItem(k); return true; } catch (_e) { return false; }
      },
      keys: function (prefix) {
        var out = [];
        try {
          for (var i = 0; i < storage.length; i++) {
            var k = storage.key(i);
            if (k && (!prefix || k.indexOf(prefix) === 0)) out.push(k);
          }
        } catch (_e) { /* ignore */ }
        return out;
      },
    };
  }

  function idList(v, keep) {
    if (!Array.isArray(v)) return [];
    var out = [];
    for (var i = 0; i < v.length && out.length < MAX_IDS; i++) {
      var id = v[i];
      if (typeof id !== 'number' && typeof id !== 'string') continue;
      if (keep && !keep(id)) continue;
      if (out.indexOf(id) === -1) out.push(id);
    }
    return out;
  }

  function has(list) {
    if (!list) return null;
    var set = new Set(list.map(String));
    return function (id) { return set.has(String(id)); };
  }

  function rosterList(v, clean) {
    if (!Array.isArray(v)) return [];
    var out = [], seen = new Set();
    for (var i = 0; i < v.length && out.length < MAX_ROSTER_ORDER; i++) {
      var x = clean(v[i]);
      if (x != null && !seen.has(x)) { seen.add(x); out.push(x); }
    }
    return out;
  }

  function cleanRosterInt(id) {
    return typeof id === 'number' && Number.isSafeInteger(id) && id > 0 ? id : null;
  }

  function cleanRosterStr(v, maxLen, lower, forbidden) {
    if (typeof v !== 'string') return null;
    var s = lower ? v.trim().toLowerCase() : v.trim();
    return s && s.length <= maxLen && s !== forbidden && !CTRL_RE.test(s) ? s : null;
  }

  function sanitizeRosterOrder(raw) {
    var r = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
    var out = {
      version: 1,
      agents: rosterList(r.agents, cleanRosterInt),
      hosts: rosterList(r.hosts, function (x) { return cleanRosterStr(x, 128, false, '__unknown__'); }),
      providers: rosterList(r.providers, function (x) { return cleanRosterStr(x, 64, true, null); }),
      pools: {},
    };
    if (r.pools && typeof r.pools === 'object' && !Array.isArray(r.pools)) {
      var keys = Object.keys(r.pools), pCount = 0;
      for (var i = 0; i < keys.length && pCount < MAX_ROSTER_PROVIDERS; i++) {
        var pk = cleanRosterStr(keys[i], 64, true, null);
        if (!pk || pk === '__proto__' || pk === 'constructor' || pk === 'prototype' || Object.prototype.hasOwnProperty.call(out.pools, pk)) continue;
        var vals = rosterList(r.pools[keys[i]], cleanRosterInt);
        if (vals.length) { pCount++; out.pools[pk] = vals; }
      }
    }
    return out;
  }

  function defaults() {
    return {
      activeTab: 'chats', selectedConvId: null, pendingAgentId: null, pendingHumanId: null, agentGroupMode: 'machine',
      expandedAgentIds: [], expandedMachineIds: [], expandedProviderIds: [], expandedPoolIds: [],
      activeProjectId: null, projectStatusFilter: 'all', taskStatusFilter: 'all', taskPage: null, mobileChatView: 'list',
      projectView: 'list', theme: null, sidebarCollapsed: false, sidebarWidth: SIDEBAR.initial,
      convListWidth: CONV_LIST.initial, projectListWidth: PROJ_LIST.initial, revokedExpanded: false,
      notify: false, quotaAlertDismissed: [], quotaAlertReportTimes: {}, mutedAgentIds: [], groupMentionsOnly: true, groupNotificationOverrides: {},
      collapsedConvGroups: DEFAULT_COLLAPSED.slice(), hiddenConvIds: [],
      expandedProjectIds: [], convTab: 'dm', senateTab: 'governance',
      rosterOrder: sanitizeRosterOrder(null),
    };
  }

  function clampWidth(w, bounds) {
    bounds = bounds || SIDEBAR;
    var n = Math.round(Number(w));
    if (!isFinite(n)) return bounds.initial;
    return Math.max(bounds.min, Math.min(bounds.max, n));
  }

  // Restore rules from spec section 3.1. ctx lists what the current snapshot knows about;
  // unknown expanded IDs are kept only when no snapshot list is supplied (soft retention).
  function sanitizeView(raw, ctx) {
    var c = ctx || {};
    var r = raw && typeof raw === 'object' ? raw : {};
    var out = defaults();
    var tab = LEGACY_TABS[r.activeTab] || r.activeTab;
    if (TABS.indexOf(tab) !== -1) out.activeTab = tab;
    if (out.activeTab === 'agents' && c.desktop) out.activeTab = 'chats';
    if (GROUPS.indexOf(r.agentGroupMode) !== -1) out.agentGroupMode = r.agentGroupMode;
    out.expandedAgentIds = idList(r.expandedAgentIds, has(c.agentIds));
    out.expandedMachineIds = idList(r.expandedMachineIds, has(c.machineIds));
    out.expandedProviderIds = idList(r.expandedProviderIds, has(c.providerIds));
    out.expandedPoolIds = idList(r.expandedPoolIds, has(c.poolIds));
    var convOk = has(c.convIds);
    if (r.selectedConvId != null && (!convOk || convOk(r.selectedConvId))) out.selectedConvId = r.selectedConvId;
    var agentOk = has(c.agentIds);
    if (out.selectedConvId == null && r.pendingAgentId != null && (!agentOk || agentOk(r.pendingAgentId))) {
      out.pendingAgentId = r.pendingAgentId;
    }
    var humanOk = has(c.humanIds);
    if (out.selectedConvId == null && out.pendingAgentId == null && r.pendingHumanId != null &&
        Number.isSafeInteger(r.pendingHumanId) && r.pendingHumanId > 0 && (!humanOk || humanOk(r.pendingHumanId))) {
      out.pendingHumanId = r.pendingHumanId;
    }
    var projOk = has(c.projectIds);
    if (r.activeProjectId != null && (!projOk || projOk(r.activeProjectId))) out.activeProjectId = r.activeProjectId;
    if (PROJECT_FILTERS.indexOf(r.projectStatusFilter) !== -1) out.projectStatusFilter = r.projectStatusFilter;
    if (TASK_FILTERS.indexOf(r.taskStatusFilter) !== -1) out.taskStatusFilter = r.taskStatusFilter;
    var pg = r.taskPage;
    if (pg && Number.isSafeInteger(pg.project) && pg.project > 0 && pg.project === out.activeProjectId && pg.filter === out.taskStatusFilter
        && Number.isSafeInteger(pg.page) && pg.page > 0) {
      out.taskPage = {project: pg.project, filter: pg.filter, page: pg.page};
    }
    if (r.projectView === 'detail' && out.activeProjectId != null) out.projectView = 'detail';
    if (r.mobileChatView === 'thread' && (out.selectedConvId != null || out.pendingAgentId != null || out.pendingHumanId != null)) {
      out.mobileChatView = 'thread';
    }
    if (THEMES.indexOf(r.theme) !== -1) out.theme = r.theme;      // null follows the system
    out.sidebarCollapsed = r.sidebarCollapsed === true;
    out.revokedExpanded = r.revokedExpanded === true;
    if (r.convListWidth != null) out.convListWidth = clampWidth(r.convListWidth, CONV_LIST);
    if (r.projectListWidth != null) out.projectListWidth = clampWidth(r.projectListWidth, PROJ_LIST);
    if (r.sidebarWidth != null) out.sidebarWidth = clampWidth(r.sidebarWidth);
    out.notify = r.notify === true;
    out.groupMentionsOnly = r.groupMentionsOnly !== false;
    if (Array.isArray(r.quotaAlertDismissed)) {
      out.quotaAlertDismissed = Array.from(new Set(r.quotaAlertDismissed.filter(function (key) {
        return typeof key === 'string' && /^[1-9][0-9]*:/.test(key);
      })));
    }
    if (r.quotaAlertReportTimes && typeof r.quotaAlertReportTimes === 'object') {
      out.quotaAlertDismissed.forEach(function (key) {
        var time = r.quotaAlertReportTimes[key];
        if (Number.isFinite(time) && time > 0) out.quotaAlertReportTimes[key] = time;
      });
    }
    var overrides = r.groupNotificationOverrides;
    if (overrides && typeof overrides === 'object' && !Array.isArray(overrides)) {
      Object.keys(overrides).forEach(function (id) {
        if (/^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id)) && (c.hasArchivedConvs || !convOk || convOk(id)) && ['mentions', 'all'].includes(overrides[id])) {
          out.groupNotificationOverrides[id] = overrides[id];
        }
      });
    }
    out.mutedAgentIds = idList(r.mutedAgentIds, has(c.agentIds));
    // Collapsed conversation groups: an explicit list (even empty) wins; absent means the default.
    if (Array.isArray(r.collapsedConvGroups)) {
      out.collapsedConvGroups = r.collapsedConvGroups.filter(function (g, i, a) {
        return CONV_GROUPS.indexOf(g) !== -1 && a.indexOf(g) === i;
      });
    }
    out.hiddenConvIds = idList(r.hiddenConvIds, has(c.convIds));
    out.expandedProjectIds = idList(r.expandedProjectIds, has(c.projectIds));   // projects showing their task chats
    if (CONV_TABS.indexOf(r.convTab) !== -1) out.convTab = r.convTab;
    if (SENATE_TABS.indexOf(r.senateTab) !== -1) out.senateTab = r.senateTab;
    out.rosterOrder = sanitizeRosterOrder(r.rosterOrder);
    return out;
  }

  // Uploaded images staged in the composer survive a reload; only safe metadata is kept.
  function sanitizeAttachments(list) {
    if (!Array.isArray(list)) return [];
    var out = [];
    for (var i = 0; i < list.length && out.length < MAX_ATTACHMENTS; i++) {
      var a = list[i];
      if (!a || !Number.isInteger(a.id) || a.id <= 0) continue;
      if (out.some(function (x) { return x.id === a.id; })) continue;
      const file = /^((video|audio)\/[a-z0-9.+-]+|application\/(pdf|octet-stream|x-git-bundle)|text\/(plain|x-patch))$/.test(a.mime_type);
      out.push({
        id: a.id,
        ...(file ? { kind: 'file', sha256: /^[a-f0-9]{64}$/.test(a.sha256) ? a.sha256 : null } : {}),
        filename: typeof a.filename === 'string' ? a.filename.slice(0, 200) : 'image',
        mime_type: typeof a.mime_type === 'string' && (file || /^image\/[a-z0-9.+-]+$/.test(a.mime_type)) ? a.mime_type : null,
        size_bytes: Number.isInteger(a.size_bytes) && a.size_bytes >= 0 ? a.size_bytes : null,
      });
    }
    return out;
  }

  function sanitizeDraft(d) {
    if (!d || typeof d !== 'object' || typeof d.text !== 'string') return null;
    const before = d.proposal?.before, span = before?.span;
    return {
      text: d.text.slice(0, MAX_DRAFT),
      ...(d.text && d.proposal && Number.isSafeInteger(d.proposal.id) && Number.isSafeInteger(d.proposal.version)
        && typeof d.proposal.name === 'string' ? { proposal: {
          id: d.proposal.id, version: d.proposal.version, name: d.proposal.name, appended: d.proposal.appended === true,
          before: typeof before?.text === 'string' ? {
            text: before.text.slice(0, MAX_DRAFT),
            start: Number.isSafeInteger(before.start) ? before.start : 0,
            end: Number.isSafeInteger(before.end) ? before.end : 0,
            direction: ['forward', 'backward'].includes(before.direction) ? before.direction : 'none',
            ...(typeof span?.text === 'string' && span.text.length <= MAX_DRAFT && Number.isSafeInteger(span.start)
              ? { span: { text: span.text, start: span.start,
                separator: Number.isSafeInteger(span.separator) ? span.separator : -1 } } : {}),
          } : null,
        } } : {}),
      replyToId: Number.isInteger(d.replyToId) ? d.replyToId : null,
      mode: d.mode === 'jump' ? 'jump' : 'queue',
      attachments: sanitizeAttachments(d.attachments),
      updatedAt: typeof d.updatedAt === 'number' ? d.updatedAt : 0,
    };
  }

  function create(storage, options) {
    var o = options || {};
    var s = safeStore(storage || defaultStorage());
    var ns = o.namespace ? ':' + o.namespace : '';
    var viewKey = VIEW_KEY + ns;
    var now = o.now || function () { return Math.floor(Date.now() / 1000); };

    var view = {
      key: viewKey,
      load: function (ctx) { return sanitizeView(s.get(viewKey, null), ctx); },
      save: function (state) { return s.set(viewKey, sanitizeView(state, null)); },
      patch: function (changes, ctx) {
        var next = sanitizeView(Object.assign(sanitizeView(s.get(viewKey, null), ctx), changes || {}), null);
        s.set(viewKey, next);
        return next;
      },
    };

    var drafts = {
      key: function (ref) {
        var r = ref || {};
        if (r.convId != null) return DRAFT_PREFIX + 'conv:' + r.convId + ns;
        if (r.humanId != null) return DRAFT_PREFIX + 'dm:human:' + r.humanId + ns;
        if (r.agentId != null) return DRAFT_PREFIX + 'pending:' + r.agentId + ns;
        return null;
      },
      load: function (key) {
        if (!key) return null;
        return sanitizeDraft(s.get(key, null));
      },
      save: function (key, draft) {
        if (!key) return false;
        var d = sanitizeDraft(Object.assign({ text: '' }, draft || {}));
        if (!d || (d.text === '' && d.replyToId == null && !d.attachments.length)) { s.remove(key); return true; }
        d.updatedAt = now();
        return s.set(key, d);
      },
      clear: function (key) { return key ? s.remove(key) : false; },
      // After the first message to an agent creates a conversation, both keys are cleared.
      migrate: function (pendingKey, convKey) {
        s.remove(pendingKey);
        s.remove(convKey);
      },
      list: function () { return s.keys(DRAFT_PREFIX); },
    };

    return { safe: s, view: view, drafts: drafts };
  }

  root.LyraStore = {
    version: '3.2.0',
    VIEW_KEY: VIEW_KEY,
    CONV_LIST: Object.assign({}, CONV_LIST),
    PROJ_LIST: Object.assign({}, PROJ_LIST),
    SIDEBAR: Object.assign({}, SIDEBAR),
    CONV_GROUPS: CONV_GROUPS.slice(),
    SENATE_TABS: SENATE_TABS.slice(),
    clampWidth: clampWidth,
    DRAFT_PREFIX: DRAFT_PREFIX,
    create: create,
    memoryStorage: memoryStorage,
    sanitizeRosterOrder: sanitizeRosterOrder,
    sanitizeView: sanitizeView,
    sanitizeDraft: sanitizeDraft,
  };
})(typeof window !== 'undefined' ? window : globalThis);
