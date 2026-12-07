// Lyra recent-views.js: bounded MRU stack of recently exited pages for Quick Jump.
// Zero dependencies; storage can be injected for tests (mirrors store.js).
(function (root) {
  'use strict';

  var TYPES = { conv: true, agent: true, human: true, roster: true, project: true, task: true, section: true };
  var SECTIONS = { chats: true, projects: true, senate: true, guests: true, agents: true, servers: true };
  var DEFAULT_MAX = 20;
  var DEFAULT_JUMPLIST_MAX = 50;
  var DEFAULT_CHAT_TABS_MAX = 8;
  var CHAT_TAB_TYPES = { conv: true, agent: true, human: true };

  function memoryStorage() {
    var data = new Map();
    return {
      getItem: function (k) { return data.has(k) ? data.get(k) : null; },
      setItem: function (k, v) { data.set(String(k), String(v)); },
      removeItem: function (k) { data.delete(k); },
    };
  }

  function defaultStorage() {
    try {
      var s = root.localStorage;
      var probe = '__lyra_recent_probe__';
      s.setItem(probe, '1');
      s.removeItem(probe);
      return s;
    } catch (_e) {
      return memoryStorage();
    }
  }

  function normalize(entry) {
    if (!entry || typeof entry !== 'object') return null;
    var type = entry.type;
    if (!TYPES[type]) return null;
    if (type === 'section') {
      var sid = typeof entry.id === 'string' ? entry.id : '';
      return SECTIONS[sid] ? { type: 'section', id: sid } : null;
    }
    var id = Number(entry.id);
    if (!Number.isSafeInteger(id) || id <= 0) return null;
    return { type: type, id: id };
  }

  function viewKey(entry) {
    var n = normalize(entry);
    return n ? n.type + ':' + n.id : null;
  }

  // Exiting a parent list into one of its items (Chats list -> a chat, Projects list -> a project)
  // is a drill-in hop, not a separate destination to surface ahead of the previously visited item.
  function shouldRecordExit(from, to) {
    var a = normalize(from);
    var b = normalize(to);
    if (!a) return false;
    var ak = a.type + ':' + a.id;
    var bk = b ? b.type + ':' + b.id : null;
    if (ak === bk) return false;
    if (a.type === 'section' && a.id === 'chats' && b && (b.type === 'conv' || b.type === 'agent' || b.type === 'human')) return false;
    if (a.type === 'section' && a.id === 'projects' && b && b.type === 'project') return false;
    if (a.type === 'section' && a.id === 'agents' && b && b.type === 'roster') return false;
    return true;
  }

  function sanitizeList(raw, maxItems, keep) {
    if (!Array.isArray(raw)) return [];
    var out = [];
    var seen = new Set();
    for (var i = 0; i < raw.length && out.length < maxItems; i++) {
      var n = normalize(raw[i]);
      if (!n) continue;
      var k = n.type + ':' + n.id;
      if (seen.has(k)) continue;
      if (keep && !keep(n)) continue;
      seen.add(k);
      out.push(n);
    }
    return out;
  }

  function create(storage, opts) {
    var s = storage || defaultStorage();
    var o = opts || {};
    var ns = o.namespace ? String(o.namespace) + '.' : '';
    var key = 'lyra.ui.v2.' + ns + 'recent';
    var maxItems = Math.max(1, Math.min(50, Number(o.maxItems) || DEFAULT_MAX));
    var last = null;

    function read() {
      try {
        var raw = s.getItem(key);
        return raw == null ? [] : sanitizeList(JSON.parse(raw), maxItems);
      } catch (_e) {
        return [];
      }
    }

    function write(list) {
      try {
        s.setItem(key, JSON.stringify(list));
        return true;
      } catch (_e) {
        return false;
      }
    }

    function recordExit(from, to) {
      var a = normalize(from);
      var b = normalize(to);
      if (!shouldRecordExit(a, b)) return read();
      var ak = a.type + ':' + a.id;
      var bk = b ? b.type + ':' + b.id : null;
      var cur = read().filter(function (x) {
        var xk = x.type + ':' + x.id;
        return xk !== ak && xk !== bk;
      });
      cur.unshift(a);
      if (cur.length > maxItems) cur.length = maxItems;
      write(cur);
      return cur;
    }

    function list(options) {
      var opts2 = options || {};
      var excludeKey = opts2.excludeKey || null;
      var keep = opts2.keep || null;
      var raw = read();
      var cleaned = keep ? sanitizeList(raw, maxItems, keep) : raw;
      if (keep && cleaned.length !== raw.length) write(cleaned);
      if (!excludeKey) return cleaned;
      return cleaned.filter(function (x) { return (x.type + ':' + x.id) !== excludeKey; });
    }

    function prune(keep) {
      var raw = read();
      var cleaned = sanitizeList(raw, maxItems, keep);
      if (cleaned.length !== raw.length) write(cleaned);
      return cleaned;
    }

    function seed(view) {
      last = normalize(view);
      return last;
    }

    function transition(nextView) {
      var next = normalize(nextView);
      if (last && next) recordExit(last, next);
      last = next;
      return last;
    }

    function clear() {
      last = null;
      try { s.removeItem(key); } catch (_e) { /* ignore */ }
    }

    return {
      key: key,
      load: read,
      list: list,
      recordExit: recordExit,
      prune: prune,
      seed: seed,
      transition: transition,
      current: function () { return last; },
      clear: clear,
    };
  }

  // Undo/redo-style page-level jumplist for desktop Vim navigation (Ctrl+O back / Ctrl+I forward).
  function createJumplist(opts) {
    var o = opts || {};
    var maxItems = Math.max(1, Math.min(200, Number(o.maxItems) || DEFAULT_JUMPLIST_MAX));
    var entries = [];
    var index = -1;

    function clone(entry) {
      return entry ? { type: entry.type, id: entry.id } : null;
    }

    function dedupAdjacent() {
      var i = 0;
      while (i + 1 < entries.length) {
        if (viewKey(entries[i]) === viewKey(entries[i + 1])) {
          entries.splice(i + 1, 1);
          if (index > i) index -= 1;
        } else {
          i += 1;
        }
      }
      if (index >= entries.length) index = entries.length - 1;
    }

    function seed(view) {
      var n = normalize(view);
      entries = n ? [n] : [];
      index = n ? 0 : -1;
      return clone(n);
    }

    function push(view) {
      var n = normalize(view);
      if (!n) return clone(entries[index] || null);
      if (index < 0 || !entries.length) {
        entries = [n];
        index = 0;
        return clone(n);
      }
      var cur = entries[index];
      var nk = viewKey(n);
      if (viewKey(cur) === nk) return clone(cur);
      // Normal navigation discards any forward tail.
      if (index < entries.length - 1) entries = entries.slice(0, index + 1);
      // Skip drill-in parent-list hops (e.g. Chats list -> a chat) by replacing the parent list entry.
      if (!shouldRecordExit(cur, n)) {
        entries[index] = n;
        dedupAdjacent();
        return clone(entries[index] || null);
      }
      entries.push(n);
      index = entries.length - 1;
      if (entries.length > maxItems) {
        var drop = entries.length - maxItems;
        entries.splice(0, drop);
        index = Math.max(0, index - drop);
      }
      return clone(entries[index]);
    }

    function step(dir, isValid) {
      if ((dir !== -1 && dir !== 1) || index < 0 || !entries.length) return null;
      var curKey = viewKey(entries[index]);
      var i = index + dir;
      while (i >= 0 && i < entries.length) {
        var cand = entries[i];
        if (isValid && !isValid(clone(cand))) {
          entries.splice(i, 1);
          if (i < index) {
            index -= 1;
            i -= 1;
          }
          // For forward (dir === 1), splice shifted the next element into index i.
          continue;
        }
        if (viewKey(cand) === curKey) {
          entries.splice(i, 1);
          if (i < index) {
            index -= 1;
            i -= 1;
          }
          continue;
        }
        index = i;
        dedupAdjacent();
        return clone(entries[index]);
      }
      dedupAdjacent();
      return null;
    }

    function back(isValid) { return step(-1, isValid); }
    function forward(isValid) { return step(1, isValid); }

    function replace(fromView, toView) {
      var a = normalize(fromView);
      var b = normalize(toView);
      if (!a || !b) return false;
      var ak = viewKey(a);
      var changed = false;
      for (var i = 0; i < entries.length; i++) {
        if (viewKey(entries[i]) === ak) {
          entries[i] = clone(b);
          changed = true;
        }
      }
      if (changed) dedupAdjacent();
      return changed;
    }

    function canStep(dir, isValid) {
      if ((dir !== -1 && dir !== 1) || index < 0 || !entries.length) return false;
      if (!isValid) return dir < 0 ? index > 0 : index < entries.length - 1;
      var curKey = viewKey(entries[index]);
      for (var i = index + dir; i >= 0 && i < entries.length; i += dir) {
        var cand = entries[i];
        if (viewKey(cand) !== curKey && isValid(clone(cand))) return true;
      }
      return false;
    }

    function clear() {
      entries = [];
      index = -1;
    }

    return {
      seed: seed,
      push: push,
      back: back,
      forward: forward,
      replace: replace,
      clear: clear,
      current: function () { return clone(entries[index] || null); },
      index: function () { return index; },
      size: function () { return entries.length; },
      entries: function () { return entries.map(clone); },
      canBack: function (isValid) { return canStep(-1, isValid); },
      canForward: function (isValid) { return canStep(1, isValid); },
    };
  }

  // Bounded, spatially stable desktop chat tab store (persisted per-principal, IDs only).
  function normalizeChatTab(entry) {
    var n = normalize(entry);
    if (!n || !CHAT_TAB_TYPES[n.type]) return null;
    return n;
  }

  function createChatTabs(storage, opts) {
    var s = storage || defaultStorage();
    var o = opts || {};
    var ns = o.namespace ? String(o.namespace) + '.' : '';
    var key = 'lyra.ui.v2.' + ns + 'chatTabs';
    var maxTabs = Math.max(1, Math.min(20, Number(o.maxTabs) || DEFAULT_CHAT_TABS_MAX));
    var tabs = [];
    var seq = 0;

    function cloneTab(t) {
      return t ? { type: t.type, id: t.id, touched: t.touched } : null;
    }

    function parseKey(keyOrEntry) {
      if (typeof keyOrEntry === 'string') {
        var idx = keyOrEntry.indexOf(':');
        if (idx <= 0) return null;
        return viewKey(normalizeChatTab({ type: keyOrEntry.slice(0, idx), id: Number(keyOrEntry.slice(idx + 1)) }));
      }
      var n = normalizeChatTab(keyOrEntry);
      return n ? viewKey(n) : null;
    }

    function sanitize(raw) {
      if (!Array.isArray(raw)) return [];
      var out = [];
      var seen = new Map();
      var maxSeq = 0;
      for (var i = 0; i < raw.length; i++) {
        var row = raw[i];
        var n = normalizeChatTab(row);
        if (!n) continue;
        var k = viewKey(n);
        var t = row && Number.isSafeInteger(Number(row.touched)) && Number(row.touched) > 0 ? Number(row.touched) : (i + 1);
        if (t > maxSeq) maxSeq = t;
        if (seen.has(k)) {
          var prev = seen.get(k);
          if (t > prev.touched) prev.touched = t;
          continue;
        }
        if (out.length >= maxTabs) continue;
        var item = { type: n.type, id: n.id, touched: t };
        seen.set(k, item);
        out.push(item);
      }
      seq = Math.max(seq, maxSeq, out.length);
      return out;
    }

    function write() {
      try {
        s.setItem(key, JSON.stringify(tabs));
        return true;
      } catch (_e) {
        return false;
      }
    }

    function reload() {
      try {
        var raw = s.getItem(key);
        if (raw == null) {
          tabs = [];
          return list();
        }
        var parsed = JSON.parse(raw);
        var cleaned = sanitize(parsed);
        var dirty = !Array.isArray(parsed) || JSON.stringify(parsed) !== JSON.stringify(cleaned);
        tabs = cleaned;
        if (dirty) write();
        return list();
      } catch (_e) {
        tabs = [];
        try { s.removeItem(key); } catch (_e2) { /* ignore */ }
        return list();
      }
    }

    function list() {
      return tabs.map(cloneTab);
    }

    function keys() {
      return tabs.map(function (t) { return t.type + ':' + t.id; });
    }

    function indexOf(keyOrEntry) {
      var k = parseKey(keyOrEntry);
      if (!k) return -1;
      for (var i = 0; i < tabs.length; i++) {
        if ((tabs[i].type + ':' + tabs[i].id) === k) return i;
      }
      return -1;
    }

    function has(keyOrEntry) {
      return indexOf(keyOrEntry) !== -1;
    }

    function open(entry, openOpts) {
      var n = normalizeChatTab(entry);
      if (!n) return null;
      var k = viewKey(n);
      var existing = indexOf(k);
      seq += 1;
      if (existing !== -1) {
        tabs[existing].touched = seq;
        write();
        return list();
      }
      var activeKey = openOpts && openOpts.activeKey ? parseKey(openOpts.activeKey) : null;
      var afterKey = openOpts && openOpts.afterKey ? parseKey(openOpts.afterKey) : null;
      if (tabs.length >= maxTabs) {
        var victim = -1;
        for (var i = 0; i < tabs.length; i++) {
          var tk = tabs[i].type + ':' + tabs[i].id;
          if ((activeKey && tk === activeKey) || (afterKey && tk === afterKey)) continue;
          if (victim === -1 || tabs[i].touched < tabs[victim].touched) victim = i;
        }
        if (victim === -1) victim = 0;
        tabs.splice(victim, 1);
      }
      var afterIdx = afterKey ? indexOf(afterKey) : -1;
      var item = { type: n.type, id: n.id, touched: seq };
      if (afterIdx !== -1) tabs.splice(afterIdx + 1, 0, item);
      else tabs.push(item);
      write();
      return list();
    }

    function activateOrReplace(entry, replaceOpts) {
      var n = normalizeChatTab(entry);
      if (!n) return null;
      var k = viewKey(n);
      var existing = indexOf(k);
      seq += 1;
      if (existing !== -1) {
        tabs[existing].touched = seq;
        write();
        return list();
      }
      if (!tabs.length) {
        tabs.push({ type: n.type, id: n.id, touched: seq });
        write();
        return list();
      }
      var slot = replaceOpts && replaceOpts.activeKey ? indexOf(replaceOpts.activeKey) : -1;
      if (slot === -1) {
        slot = 0;
        for (var i = 1; i < tabs.length; i++) {
          if (tabs[i].touched > tabs[slot].touched) slot = i;
        }
      }
      tabs[slot] = { type: n.type, id: n.id, touched: seq };
      write();
      return list();
    }

    function move(keyOrEntry, toIndex) {
      var fromIdx = indexOf(keyOrEntry);
      if (fromIdx === -1) return false;
      var raw = Number(toIndex);
      if (!Number.isFinite(raw)) return false;
      var target = Math.max(0, Math.min(tabs.length - 1, Math.trunc(raw)));
      if (target === fromIdx) return false;
      var item = tabs.splice(fromIdx, 1)[0];
      tabs.splice(target, 0, item);
      write();
      return true;
    }

    function close(keyOrEntry, closeOpts) {
      var idx = indexOf(keyOrEntry);
      if (idx === -1) return { removed: false, index: -1, next: null, tabs: list() };
      tabs.splice(idx, 1);
      write();
      var next = null;
      if (tabs.length) {
        var prior = closeOpts && closeOpts.priorKey ? indexOf(closeOpts.priorKey) : -1;
        if (prior !== -1) next = cloneTab(tabs[prior]);
        else if (idx < tabs.length) next = cloneTab(tabs[idx]);
        else next = cloneTab(tabs[tabs.length - 1]);
      }
      return { removed: true, index: idx, next: next, tabs: list() };
    }

    function closeOthers(keyOrEntry) {
      var idx = indexOf(keyOrEntry);
      if (idx === -1) return list();
      tabs = [tabs[idx]];
      write();
      return list();
    }

    function replace(fromEntry, toEntry) {
      var fromN = normalizeChatTab(fromEntry);
      var toN = normalizeChatTab(toEntry);
      if (!fromN || !toN) return false;
      var fromIdx = indexOf(fromN);
      if (fromIdx === -1) return false;
      var toIdx = indexOf(toN);
      seq += 1;
      if (toIdx !== -1 && toIdx !== fromIdx) {
        tabs[toIdx].touched = Math.max(tabs[toIdx].touched, tabs[fromIdx].touched, seq);
        tabs.splice(fromIdx, 1);
      } else {
        tabs[fromIdx] = { type: toN.type, id: toN.id, touched: Math.max(tabs[fromIdx].touched, seq) };
      }
      write();
      return true;
    }

    function promoteAgent(agentId, convId) {
      return replace({ type: 'agent', id: agentId }, { type: 'conv', id: convId });
    }

    function promoteHuman(humanId, convId) {
      return replace({ type: 'human', id: humanId }, { type: 'conv', id: convId });
    }

    function prune(isValid) {
      if (typeof isValid !== 'function') return list();
      var kept = tabs.filter(function (t) { return !!isValid(cloneTab(t)); });
      if (kept.length !== tabs.length) {
        tabs = kept;
        write();
      }
      return list();
    }

    function clear() {
      tabs = [];
      seq = 0;
      try { s.removeItem(key); } catch (_e) { /* ignore */ }
    }

    reload();

    return {
      key: key,
      list: list,
      keys: keys,
      indexOf: indexOf,
      has: has,
      open: open,
      activateOrReplace: activateOrReplace,
      move: move,
      close: close,
      closeOthers: closeOthers,
      replace: replace,
      promoteAgent: promoteAgent,
      promoteHuman: promoteHuman,
      prune: prune,
      reload: reload,
      clear: clear,
      size: function () { return tabs.length; },
    };
  }

  var api = {
    DEFAULT_MAX: DEFAULT_MAX,
    DEFAULT_JUMPLIST_MAX: DEFAULT_JUMPLIST_MAX,
    DEFAULT_CHAT_TABS_MAX: DEFAULT_CHAT_TABS_MAX,
    normalize: normalize,
    viewKey: viewKey,
    shouldRecordExit: shouldRecordExit,
    create: create,
    createJumplist: createJumplist,
    createChatTabs: createChatTabs,
    memoryStorage: memoryStorage,
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LyraRecentViews = api;
})(typeof window !== 'undefined' ? window : globalThis);
