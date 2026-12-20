// Lazy inline tray controller for Task #397 Option A compact small-message runs.
(function (root) {
  'use strict';

  var PAGE_LIMIT = 50;
  var MAX_TARGET_PAGES = 5;
  var TOP_SCROLL_EPS = 16;
  var MAX_SSE_TRACK = 200;

  function trackSseId(run, field, ovField, maxField, val) {
    var list = Array.isArray(run[field]) ? run[field].slice() : [];
    var n = Number(val);
    if (val != null && Number.isFinite(n) && list.indexOf(n) === -1) {
      list.push(n);
      list.sort(function (a, b) { return a - b; });
    }
    if (list.length > MAX_SSE_TRACK) {
      var ev = list.length - MAX_SSE_TRACK;
      run[ovField] = (Number(run[ovField]) || 0) + ev;
      run[maxField] = Math.max(Number(run[maxField]) || 0, Number(list[ev - 1]) || 0);
      list = list.slice(ev);
    }
    run[field] = list;
  }

  function applyTracked(run, tracked, field, ovField, maxField) {
    if (tracked && tracked.ids && tracked.ids.length) run[field] = tracked.ids;
    else delete run[field];
    if (tracked && tracked.overflow > 0) {
      run[ovField] = tracked.overflow;
      run[maxField] = tracked.evictedMax;
    } else {
      delete run[ovField];
      delete run[maxField];
    }
  }

  function countIdsInRange(list, isObj, lo, hi, seen) {
    var n = 0;
    if (!Array.isArray(list)) return 0;
    for (var i = 0; i < list.length; i += 1) {
      var raw = isObj ? (list[i] && list[i].id) : list[i];
      var id = raw != null ? Number(raw) : NaN;
      if (id >= lo && id <= hi && !seen[id]) { seen[id] = true; n += 1; }
    }
    return n;
  }

  function measureOverlap(ra, rb) {
    var a1 = Number(ra.first_id);
    var a2 = Number(ra.last_id);
    var b1 = Number(rb.first_id);
    var b2 = Number(rb.last_id);
    var ovStart = Math.max(a1, b1);
    var ovEnd = Math.min(a2, b2);
    if (ovStart > ovEnd) return { count: 0, exact: true };
    var ca = Number(ra.count) || 0;
    var cb = Number(rb.count) || 0;
    var span = Math.max(1, ovEnd - ovStart + 1);
    var maxPossible = Math.max(1, Math.min(ca || span, cb || span, span));
    if ((ca > 0 && ca === a2 - a1 + 1) || (cb > 0 && cb === b2 - b1 + 1)) {
      return { count: maxPossible, exact: true };
    }
    if (ovStart === ovEnd) {
      return { count: 1, exact: true };
    }
    var aItems = Array.isArray(ra.latest_items) ? ra.latest_items : [];
    var bItems = Array.isArray(rb.latest_items) ? rb.latest_items : [];
    if (ca > 0 && aItems.length >= ca) {
      return { count: Math.max(1, Math.min(maxPossible, countIdsInRange(aItems, true, ovStart, ovEnd, {}))), exact: true };
    }
    if (cb > 0 && bItems.length >= cb) {
      return { count: Math.max(1, Math.min(maxPossible, countIdsInRange(bItems, true, ovStart, ovEnd, {}))), exact: true };
    }
    if (Array.isArray(ra._sseIds) && ra._sseBaseLastId != null
        && Number(ra._sseBaseLastId) < ovStart && !(Number(ra._sseOverflow) > 0)) {
      return { count: Math.max(1, Math.min(maxPossible, countIdsInRange(ra._sseIds, false, ovStart, ovEnd, {}))), exact: true };
    }
    var seen = {};
    var known = 0;
    if (!seen[ovStart]) { seen[ovStart] = true; known += 1; }
    if (!seen[ovEnd]) { seen[ovEnd] = true; known += 1; }
    known += countIdsInRange(aItems, true, ovStart, ovEnd, seen);
    known += countIdsInRange(bItems, true, ovStart, ovEnd, seen);
    known += countIdsInRange(ra._sseIds, false, ovStart, ovEnd, seen);
    known += countIdsInRange(rb._sseIds, false, ovStart, ovEnd, seen);
    return { count: Math.min(maxPossible, Math.max(Math.min(2, maxPossible), known)), exact: false };
  }

  function hasSplitBetween(incValid, startExcl, endIncl, ignoreId) {
    for (var k = 0; k < incValid.length; k += 1) {
      var m = incValid[k];
      if (ignoreId != null && Number(m.id) === Number(ignoreId)) continue;
      var s = Number(m.id);
      var e = msgEndId(m);
      if (s > startExcl && s <= endIncl) return true;
      if (e > startExcl && s <= endIncl && e !== startExcl) return true;
    }
    return false;
  }

  function el(tag, attrs) {
    var node = root.document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v == null || v === false) return;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'hidden') node.hidden = !!v;
        else if (k.indexOf('on') === 0 && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      });
    }
    for (var i = 2; i < arguments.length; i += 1) {
      var child = arguments[i];
      if (child == null || child === false) continue;
      if (Array.isArray(child)) {
        for (var j = 0; j < child.length; j += 1) {
          if (child[j] != null && child[j] !== false) node.append(child[j]);
        }
      } else {
        node.append(child);
      }
    }
    return node;
  }

  function clearEl(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function formatRelTime(ts, nowSec) {
    if (!ts) return '';
    var cur = nowSec != null ? nowSec : Math.floor(Date.now() / 1000);
    var s = Math.max(0, Math.round(cur - Number(ts)));
    if (s < 45) return 'now';
    if (s < 3600) return Math.max(1, Math.round(s / 60)) + 'm';
    if (s < 86400) return Math.max(1, Math.round(s / 3600)) + 'h';
    return Math.max(1, Math.round(s / 86400)) + 'd';
  }

  function formatClockParts(ts) {
    if (!ts) return { hm: '', sec: '' };
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return { hm: '', sec: '' };
    return { hm: pad2(d.getHours()) + ':' + pad2(d.getMinutes()), sec: ':' + pad2(d.getSeconds()) };
  }

  function flatSummary(text) {
    var s = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    return s.length > 160 ? s.slice(0, 157) + '...' : s;
  }

  function countLabel(run) {
    var n = Number(run && run.count) || 0;
    if (run && run.kind === 'widget_action') return n === 1 ? '1 widget action' : n + ' widget actions';
    return n === 1 ? '1 update' : n + ' updates';
  }

  function chipLabel(msg, run) {
    var t = run && run.title ? String(run.title).trim() : '';
    if (t) return t;
    var s = msg && msg.sender;
    return (s && (s.display_name || s.handle)) ? String(s.display_name || s.handle) : '';
  }

  function itemActor(item, fallbackSender) {
    var s = (item && item.widget_action && item.widget_action.actor) || (item && item.sender) || fallbackSender;
    return (s && (s.display_name || s.handle)) ? String(s.display_name || s.handle) : 'Someone';
  }

  function itemText(item) {
    if (item && item.compact && item.compact.summary) return String(item.compact.summary);
    if (item && item.summary) return String(item.summary);
    return flatSummary(item && item.body);
  }

  function itemBadStatus(item) {
    if (!item) return '';
    if (item.widget_action && (item.widget_action.status === 'rejected' || item.widget_action.status === 'failed')) {
      return String(item.widget_action.status);
    }
    if (item.state === 'failed' || item.state === 'cancelled') return String(item.state);
    if (item.compact && (item.compact.kind === 'rejected' || item.compact.kind === 'failed')) {
      return String(item.compact.kind);
    }
    return '';
  }

  function idOf(m) {
    return m && m.id != null ? m.id : null;
  }

  function msgEndId(m) {
    if (m && m.compact_run && m.compact_run.last_id != null) return Number(m.compact_run.last_id) || 0;
    return m && m.id != null ? Number(m.id) || 0 : 0;
  }

  function isCompactRun(m) {
    return !!(m && m.message_kind === 'compact_run' && m.compact_run);
  }

  function senderIdOf(m) {
    return m && m.sender && m.sender.id != null ? m.sender.id : null;
  }

  function cloneRunMsg(m) {
    var r = m.compact_run;
    var next = Object.assign({}, m, {
      compact_run: Object.assign({}, r, {
        latest_items: Array.isArray(r.latest_items) ? r.latest_items.slice() : [],
      }),
    });
    if (Array.isArray(r._sseIds)) next.compact_run._sseIds = r._sseIds.slice();
    if (Array.isArray(r._sseUnreadIds)) next.compact_run._sseUnreadIds = r._sseUnreadIds.slice();
    return next;
  }

  function mergeTrackedIds(ra, rb, field, ovField, maxField) {
    var hasA = Array.isArray(ra[field]);
    var hasB = Array.isArray(rb[field]);
    var ov = (Number(ra[ovField]) || 0) + (Number(rb[ovField]) || 0);
    var evMax = Math.max(Number(ra[maxField]) || 0, Number(rb[maxField]) || 0);
    if (!hasA && !hasB && !ov) return null;
    var seen = {};
    var out = [];
    (hasA ? ra[field] : []).concat(hasB ? rb[field] : []).forEach(function (x) {
      var n = Number(x);
      if (Number.isFinite(n) && !seen[n]) { seen[n] = true; out.push(n); }
    });
    out.sort(function (x, y) { return x - y; });
    if (out.length > MAX_SSE_TRACK) {
      var ev = out.length - MAX_SSE_TRACK;
      ov += ev;
      evMax = Math.max(evMax, out[ev - 1]);
      out = out.slice(ev);
    }
    return { ids: out.length ? out : null, overflow: ov, evictedMax: evMax };
  }

  function clearSseMeta(run) {
    delete run._sseIds;
    delete run._sseUnreadIds;
    delete run._sseOverflow;
    delete run._sseEvictedMax;
    delete run._sseUnreadOverflow;
    delete run._sseUnreadEvictedMax;
    delete run._sseBaseLastId;
    delete run._needsAuthoritative;
  }

  function mergeOverlappingRuns(earlier, later, laterIsIncoming) {
    var ra = earlier.compact_run;
    var rb = later.compact_run;
    var ov = measureOverlap(ra, rb);
    var ca = Number(ra.count) || 0;
    var cb = Number(rb.count) || 0;
    var ua = Number(ra.unread_count) || 0;
    var ub = Number(rb.unread_count) || 0;
    var totalCount = Math.max(1, ca + cb - ov.count);
    var totalUnread;
    if (ub < cb) {
      totalUnread = Math.min(ub, Math.max(0, cb - ov.count) + ua);
    } else if (!laterIsIncoming && ua < ov.count) {
      totalUnread = Math.min(ub, Math.max(0, cb - ov.count) + ua);
    } else {
      totalUnread = Math.max(0, ua - ov.count) + ub;
    }
    totalUnread = Math.max(0, Math.min(totalCount, totalUnread));
    var hasNonQuiet = !!(ra.has_non_quiet || rb.has_non_quiet);
    var seen = {};
    var items = [];
    (Array.isArray(rb.latest_items) ? rb.latest_items : []).concat(
      Array.isArray(ra.latest_items) ? ra.latest_items : []
    ).forEach(function (it) {
      if (!it || it.id == null || seen[it.id]) return;
      seen[it.id] = true;
      items.push(it);
    });
    items.sort(function (x, y) { return Number(y.id) - Number(x.id); });
    items = items.slice(0, 3);
    var liveAt = Math.max(ra._liveAt || 0, rb._liveAt || 0);
    var sseTracked = mergeTrackedIds(ra, rb, '_sseIds', '_sseOverflow', '_sseEvictedMax');
    var unreadTracked = mergeTrackedIds(ra, rb, '_sseUnreadIds', '_sseUnreadOverflow', '_sseUnreadEvictedMax');
    var baseLast = null;
    if (ra._sseBaseLastId != null && rb._sseBaseLastId != null) baseLast = Math.min(Number(ra._sseBaseLastId), Number(rb._sseBaseLastId));
    else if (ra._sseBaseLastId != null) baseLast = Number(ra._sseBaseLastId);
    else if (rb._sseBaseLastId != null) baseLast = Number(rb._sseBaseLastId);
    var mergedRun = Object.assign({}, ra, rb, {
      run_id: ra.first_id,
      first_id: ra.first_id,
      last_id: rb.last_id,
      count: totalCount,
      has_non_quiet: hasNonQuiet,
      quiet: !hasNonQuiet,
      unread_count: totalUnread,
      first_created_at: ra.first_created_at != null ? ra.first_created_at : earlier.created_at,
      last_created_at: rb.last_created_at != null ? rb.last_created_at : later.created_at,
      kind: rb.kind || ra.kind || null,
      title: rb.title || ra.title || null,
      widget_message_id: rb.widget_message_id != null ? rb.widget_message_id : ra.widget_message_id,
      latest_widget_rev: rb.latest_widget_rev != null ? rb.latest_widget_rev : ra.latest_widget_rev,
      latest_summary: rb.latest_summary || ra.latest_summary || '',
      latest_items: items,
    });
    if (liveAt) mergedRun._liveAt = liveAt; else delete mergedRun._liveAt;
    applyTracked(mergedRun, sseTracked, '_sseIds', '_sseOverflow', '_sseEvictedMax');
    applyTracked(mergedRun, unreadTracked, '_sseUnreadIds', '_sseUnreadOverflow', '_sseUnreadEvictedMax');
    if (baseLast != null) mergedRun._sseBaseLastId = baseLast; else delete mergedRun._sseBaseLastId;
    if (!ov.exact || ra._needsAuthoritative || rb._needsAuthoritative) mergedRun._needsAuthoritative = true;
    else delete mergedRun._needsAuthoritative;
    return Object.assign({}, earlier, later, {
      id: ra.first_id,
      created_at: Math.max(Number(earlier.created_at) || 0, Number(later.created_at) || 0),
      sender: later.sender || earlier.sender || null,
      compact_run: mergedRun,
    });
  }

  function mergeRunPair(a, b) {
    var ra = a.compact_run;
    var rb = b.compact_run;
    var hasNonQuiet = !!(ra.has_non_quiet || rb.has_non_quiet);
    var seen = {};
    var items = [];
    (Array.isArray(rb.latest_items) ? rb.latest_items : []).concat(
      Array.isArray(ra.latest_items) ? ra.latest_items : []
    ).forEach(function (it) {
      if (!it || it.id == null || seen[it.id]) return;
      seen[it.id] = true;
      items.push(it);
    });
    items.sort(function (x, y) { return Number(y.id) - Number(x.id); });
    items = items.slice(0, 3);
    var liveAt = Math.max(ra._liveAt || 0, rb._liveAt || 0);
    var sseTracked = mergeTrackedIds(ra, rb, '_sseIds', '_sseOverflow', '_sseEvictedMax');
    var unreadTracked = mergeTrackedIds(ra, rb, '_sseUnreadIds', '_sseUnreadOverflow', '_sseUnreadEvictedMax');
    var baseLast = null;
    if (ra._sseBaseLastId != null && rb._sseBaseLastId != null) baseLast = Math.min(Number(ra._sseBaseLastId), Number(rb._sseBaseLastId));
    else if (ra._sseBaseLastId != null) baseLast = Number(ra._sseBaseLastId);
    else if (rb._sseBaseLastId != null) baseLast = Number(rb._sseBaseLastId);
    var mergedRun = Object.assign({}, ra, rb, {
      run_id: ra.first_id,
      first_id: ra.first_id,
      last_id: rb.last_id,
      count: (Number(ra.count) || 0) + (Number(rb.count) || 0),
      has_non_quiet: hasNonQuiet,
      quiet: !hasNonQuiet,
      unread_count: (Number(ra.unread_count) || 0) + (Number(rb.unread_count) || 0),
      first_created_at: ra.first_created_at != null ? ra.first_created_at : a.created_at,
      last_created_at: rb.last_created_at != null ? rb.last_created_at : b.created_at,
      kind: rb.kind || ra.kind || null,
      title: rb.title || ra.title || null,
      widget_message_id: rb.widget_message_id != null ? rb.widget_message_id : ra.widget_message_id,
      latest_widget_rev: rb.latest_widget_rev != null ? rb.latest_widget_rev : ra.latest_widget_rev,
      latest_summary: rb.latest_summary || ra.latest_summary || '',
      latest_items: items,
    });
    if (liveAt) mergedRun._liveAt = liveAt; else delete mergedRun._liveAt;
    applyTracked(mergedRun, sseTracked, '_sseIds', '_sseOverflow', '_sseEvictedMax');
    applyTracked(mergedRun, unreadTracked, '_sseUnreadIds', '_sseUnreadOverflow', '_sseUnreadEvictedMax');
    if (baseLast != null) mergedRun._sseBaseLastId = baseLast; else delete mergedRun._sseBaseLastId;
    if (ra._needsAuthoritative || rb._needsAuthoritative) mergedRun._needsAuthoritative = true;
    else delete mergedRun._needsAuthoritative;
    return Object.assign({}, a, b, {
      id: ra.first_id,
      created_at: Math.max(Number(a.created_at) || 0, Number(b.created_at) || 0),
      sender: b.sender || a.sender || null,
      compact_run: mergedRun,
    });
  }

  function mergeAdjacentRuns(list) {
    var out = [];
    for (var i = 0; i < (list || []).length; i += 1) {
      var cur = list[i];
      var prev = out.length ? out[out.length - 1] : null;
      if (prev && isCompactRun(prev) && isCompactRun(cur)
          && prev.compact_run.key === cur.compact_run.key
          && senderIdOf(prev) === senderIdOf(cur)
          && Number(prev.compact_run.last_id) < Number(cur.compact_run.first_id)) {
        out[out.length - 1] = mergeRunPair(prev, cur);
      } else {
        out.push(cur);
      }
    }
    return out;
  }

  function mergeMessages(current, incoming) {
    var curList = current || [];
    var incList = incoming || [];
    var hasRuns = false;
    var i;
    for (i = 0; i < curList.length; i += 1) { if (isCompactRun(curList[i])) { hasRuns = true; break; } }
    if (!hasRuns) {
      for (i = 0; i < incList.length; i += 1) { if (isCompactRun(incList[i])) { hasRuns = true; break; } }
    }
    if (!hasRuns) {
      var byId = {};
      var keys = [];
      [curList, incList].forEach(function (list) {
        list.forEach(function (m) {
          var id = idOf(m);
          if (id == null) return;
          if (!Object.prototype.hasOwnProperty.call(byId, id)) keys.push(id);
          byId[id] = m;
        });
      });
      keys.sort(function (a, b) { return a - b; });
      return keys.map(function (id) { return byId[id]; });
    }
    var incValid = incList.filter(function (m) { return idOf(m) != null; });
    var incById = {};
    var incMin = Infinity;
    var incMax = -Infinity;
    for (i = 0; i < incValid.length; i += 1) {
      var im = incValid[i];
      incById[im.id] = im;
      var iStart = Number(im.id);
      var iEnd = msgEndId(im);
      if (iStart < incMin) incMin = iStart;
      if (iEnd > incMax) incMax = iEnd;
    }
    var dropIncIds = {};
    var replacedInc = {};
    var keptCur = [];
    for (i = 0; i < curList.length; i += 1) {
      var c = curList[i];
      var cId = idOf(c);
      if (cId == null) continue;
      var cStart = Number(cId);
      var cEnd = msgEndId(c);
      var exact = Object.prototype.hasOwnProperty.call(incById, cId) ? incById[cId] : null;
      if (exact) {
        if (isCompactRun(c) && isCompactRun(exact)) {
          var cr = c.compact_run;
          var er = exact.compact_run;
          var sameRun = cr.key === er.key && senderIdOf(c) === senderIdOf(exact);
          var eEnd = Number(er.last_id);
          var extraSse = sameRun && cEnd > eEnd && !hasSplitBetween(incValid, eEnd, cEnd)
            ? (Array.isArray(cr._sseIds) ? cr._sseIds.filter(function (x) { return Number(x) > eEnd; }) : [])
            : [];
          var extraUnread = sameRun && cEnd > eEnd && !hasSplitBetween(incValid, eEnd, cEnd)
            ? (Array.isArray(cr._sseUnreadIds) ? cr._sseUnreadIds.filter(function (x) { return Number(x) > eEnd; }) : [])
            : [];
          var ov = Number(cr._sseOverflow) || 0;
          var evMax = Number(cr._sseEvictedMax) || 0;
          var uOv = Number(cr._sseUnreadOverflow) || 0;
          var uEvMax = Number(cr._sseUnreadEvictedMax) || 0;
          var baseLast = cr._sseBaseLastId != null ? Number(cr._sseBaseLastId) : null;
          var bothContig = (Number(cr.count) || 0) === cEnd - Number(cr.first_id) + 1
            && (Number(er.count) || 0) === eEnd - Number(er.first_id) + 1;
          var extraOv = 0;
          var extraUOv = 0;
          var ambigMid = false;
          if (sameRun && cEnd > eEnd && !hasSplitBetween(incValid, eEnd, cEnd)) {
            if (ov > 0 && eEnd < evMax) {
              if (baseLast != null && eEnd <= baseLast) extraOv = ov;
              else if (bothContig) extraOv = Math.max(0, evMax - eEnd);
              else { extraOv = Math.max(0, (Number(cr.count) || 0) - (Number(er.count) || 0) - extraSse.length); ambigMid = true; }
            }
            if (uOv > 0 && eEnd < uEvMax) {
              if (baseLast != null && eEnd <= baseLast) extraUOv = uOv;
              else if (bothContig) extraUOv = Math.max(0, uEvMax - eEnd);
              else { extraUOv = Math.max(0, (Number(cr.unread_count) || 0) - (Number(er.unread_count) || 0) - extraUnread.length); ambigMid = true; }
            }
          }
          if (extraSse.length > 0 || extraOv > 0) {
            var extCopy = cloneRunMsg(exact);
            var seenIt = {};
            var mergedItems = [];
            (Array.isArray(cr.latest_items) ? cr.latest_items : []).concat(
              Array.isArray(er.latest_items) ? er.latest_items : []
            ).forEach(function (it) {
              if (!it || it.id == null || seenIt[it.id]) return;
              seenIt[it.id] = true;
              mergedItems.push(it);
            });
            mergedItems.sort(function (x, y) { return Number(y.id) - Number(x.id); });
            extCopy.compact_run.last_id = cEnd;
            extCopy.compact_run.count = Math.max(
              (Number(er.count) || 0) + extraSse.length + extraOv,
              (baseLast != null && eEnd < baseLast) ? (Number(cr.count) || 0) : 0
            );
            extCopy.compact_run.unread_count = Math.min(
              extCopy.compact_run.count,
              (Number(er.unread_count) || 0) + extraUnread.length + extraUOv
            );
            extCopy.compact_run.has_non_quiet = !!(er.has_non_quiet || cr.has_non_quiet);
            extCopy.compact_run.quiet = !extCopy.compact_run.has_non_quiet;
            extCopy.compact_run.last_created_at = Math.max(Number(er.last_created_at) || 0, Number(cr.last_created_at) || 0) || cr.last_created_at || er.last_created_at;
            extCopy.created_at = Math.max(Number(exact.created_at) || 0, Number(c.created_at) || 0) || c.created_at || exact.created_at;
            extCopy.compact_run.latest_items = mergedItems.slice(0, 3);
            if (cr.latest_summary) extCopy.compact_run.latest_summary = cr.latest_summary;
            if (cr.kind) extCopy.compact_run.kind = cr.kind;
            if (cr.title) extCopy.compact_run.title = cr.title;
            if (cr.widget_message_id != null) extCopy.compact_run.widget_message_id = cr.widget_message_id;
            if (cr.latest_widget_rev != null) extCopy.compact_run.latest_widget_rev = cr.latest_widget_rev;
            if (cr._liveAt) extCopy.compact_run._liveAt = Math.max(er._liveAt || 0, cr._liveAt);
            if (extraSse.length) extCopy.compact_run._sseIds = extraSse.slice(-MAX_SSE_TRACK);
            else delete extCopy.compact_run._sseIds;
            if (extraUnread.length) extCopy.compact_run._sseUnreadIds = extraUnread.slice(-MAX_SSE_TRACK);
            else delete extCopy.compact_run._sseUnreadIds;
            if (extraOv > 0) {
              extCopy.compact_run._sseOverflow = extraOv;
              extCopy.compact_run._sseEvictedMax = evMax;
              extCopy.compact_run._sseBaseLastId = (baseLast != null && eEnd <= baseLast) ? baseLast : eEnd;
            } else {
              delete extCopy.compact_run._sseOverflow;
              delete extCopy.compact_run._sseEvictedMax;
              extCopy.compact_run._sseBaseLastId = eEnd;
            }
            if (extraUOv > 0) {
              extCopy.compact_run._sseUnreadOverflow = extraUOv;
              extCopy.compact_run._sseUnreadEvictedMax = uEvMax;
            } else {
              delete extCopy.compact_run._sseUnreadOverflow;
              delete extCopy.compact_run._sseUnreadEvictedMax;
            }
            if (ambigMid) extCopy.compact_run._needsAuthoritative = true;
            else delete extCopy.compact_run._needsAuthoritative;
            replacedInc[exact.id] = extCopy;
          } else if (sameRun && cEnd > eEnd && !hasSplitBetween(incValid, eEnd, cEnd) && !cr._needsAuthoritative) {
            replacedInc[exact.id] = cloneRunMsg(c);
          } else {
            var pruned = cloneRunMsg(exact);
            if (cr._liveAt && !er._liveAt) pruned.compact_run._liveAt = cr._liveAt;
            clearSseMeta(pruned.compact_run);
            replacedInc[exact.id] = pruned;
          }
        }
        continue;
      }
      var covered = false;
      var clamped = null;
      for (var j = 0; j < incValid.length; j += 1) {
        var inc = incValid[j];
        var jStart = Number(inc.id);
        var jEnd = msgEndId(inc);
        if (jStart <= cStart && jEnd >= cEnd) { covered = true; break; }
        if (isCompactRun(c) && isCompactRun(inc)
            && c.compact_run.key === inc.compact_run.key
            && senderIdOf(c) === senderIdOf(inc)) {
          if (cStart < jStart && jStart <= cEnd) {
            if (jEnd <= cEnd) {
              if (!hasSplitBetween(incValid, cStart, cEnd, inc.id)) dropIncIds[inc.id] = true;
            } else if (!hasSplitBetween(incValid, cStart, jEnd, inc.id)) {
              clamped = mergeOverlappingRuns(clamped || c, inc, true);
              dropIncIds[inc.id] = true;
              cEnd = jEnd;
            }
          } else if (jStart < cStart && cStart <= jEnd && jEnd < cEnd
                     && !hasSplitBetween(incValid, jStart, cEnd, inc.id)) {
            clamped = mergeOverlappingRuns(inc, clamped || c, false);
            dropIncIds[inc.id] = true;
            cStart = jStart;
          }
        }
      }
      if (covered) continue;
      if (isCompactRun(c) && !clamped && incValid.length && incMin <= cStart && incMax >= cEnd) continue;
      keptCur.push(clamped || c);
    }
    var keptInc = incValid.filter(function (m) { return !dropIncIds[m.id]; }).map(function (m) {
      return Object.prototype.hasOwnProperty.call(replacedInc, m.id) ? replacedInc[m.id] : m;
    });
    var combined = keptCur.concat(keptInc);
    combined.sort(function (a, b) { return Number(a.id) - Number(b.id); });
    return mergeAdjacentRuns(combined);
  }

  function create(deps) {
    var d = deps || {};
    var entries = new Map();
    var dotTimers = new Map();

    function scopeOf(ext) {
      return (ext && ext.scope) ? String(ext.scope) : 'local';
    }

    function keyOf(scope, runFirstId) {
      return scope + ':' + String(runFirstId);
    }

    function trayDomId(scope, runFirstId) {
      return 'compact-tray-' + scope.replace(/[^a-zA-Z0-9_-]/g, '-') + '-' + String(runFirstId);
    }

    function isConnectedRow(entry) {
      return !!(entry && entry.row && entry.row.isConnected);
    }

    function abortEntry(entry) {
      if (entry && entry.abort) {
        try { entry.abort.abort(); } catch (_e) {}
        entry.abort = null;
      }
    }

    function close(key, opts) {
      var entry = entries.get(key);
      if (!entry) return;
      entries.delete(key);
      entry.reqGen += 1;
      abortEntry(entry);
      if (entry.tray && entry.tray.parentNode) entry.tray.remove();
      if (entry.btn) {
        entry.btn.setAttribute('aria-expanded', 'false');
        entry.btn.removeAttribute('aria-controls');
      }
      if (opts && opts.restoreFocus && entry.btn && entry.btn.isConnected) {
        entry.btn.focus({ preventScroll: true });
      }
    }

    function clearDotTimers() {
      if (typeof clearTimeout === 'function') dotTimers.forEach(function (t) { clearTimeout(t); });
      dotTimers.clear();
    }

    function resetConv(scope) {
      var prefix = scope ? String(scope) + ':' : '';
      Array.from(entries.keys()).forEach(function (k) {
        if (!prefix || k.indexOf(prefix) === 0) close(k, null);
      });
      if (!scope || scope === 'local') clearDotTimers();
    }

    function pillSig(run) {
      var isLive = !!(run._liveAt && Date.now() - run._liveAt < 10000);
      return JSON.stringify([run.first_id, run.last_id, run.count, !!run.quiet, run.unread_count, run.title, run.latest_summary, isLive]);
    }

    function syncPill(btn, m, run) {
      var isLive = !!(run._liveAt && Date.now() - run._liveAt < 10000);
      var dotCls = isLive ? 'is-live' : (run.unread_count > 0 ? (run.quiet ? 'is-quiet' : 'is-unread') : '');
      var cntTxt = countLabel(run);
      var chipTxt = chipLabel(m, run);
      var latestTxt = (run.latest_items && run.latest_items.length
        ? run.latest_items.slice(0, 3).map(function (x) { return x && x.summary; }).filter(Boolean).join(' \u00b7 ')
        : (run.latest_summary || ''));
      var ts = run.last_created_at || m.created_at;
      var nowSec = typeof d.getNow === 'function' ? d.getNow() : null;
      var slots = btn._crSlots;
      if (!slots) {
        clearEl(btn);
        slots = {
          dot: el('span', { class: 'lw-audit-dot', 'aria-hidden': 'true', hidden: true }),
          count: el('b'),
          chip: el('span', { class: 'lw-audit-chip', hidden: true }),
          latest: el('span', { class: 'lw-audit-latest', hidden: true }),
          time: el('time', { class: 'lw-audit-time tnum', hidden: true }),
          chev: el('span', { class: 'lw-audit-chev', 'aria-hidden': 'true' }, typeof d.icon === 'function' ? d.icon('chevron', 12) : null),
        };
        btn.append(slots.dot);
        if (typeof d.icon === 'function') btn.append(d.icon('list', 13));
        btn.append(slots.count, slots.chip, slots.latest, slots.time, slots.chev);
        btn._crSlots = slots;
      }
      slots.dot.className = dotCls ? 'lw-audit-dot ' + dotCls : 'lw-audit-dot';
      slots.dot.hidden = !dotCls;
      slots.count.textContent = cntTxt;
      slots.chip.textContent = chipTxt;
      slots.chip.hidden = !chipTxt;
      slots.latest.textContent = latestTxt ? '\u00b7 ' + latestTxt : '';
      slots.latest.hidden = !latestTxt;
      if (ts) {
        slots.time.setAttribute('datetime', new Date(Number(ts) * 1000).toISOString());
        slots.time.textContent = formatRelTime(ts, nowSec);
        slots.time.hidden = false;
      } else {
        slots.time.removeAttribute('datetime');
        slots.time.textContent = '';
        slots.time.hidden = true;
      }
    }

    function renderPill(m, previous, ext) {
      var run = m.compact_run;
      var rowRef = { m: m, ext: ext || null };
      var sig = pillSig(run);
      if (previous && previous.classList.contains('is-compact-run')) {
        previous._crRef = rowRef;
        previous.dataset.compactEnd = String(run.last_id);
        if (previous.dataset.lwAudit !== sig) {
          previous.dataset.lwAudit = sig;
          var existingBtn = previous.querySelector('.lw-audit-btn');
          if (existingBtn) syncPill(existingBtn, m, run);
        }
        var openKey = keyOf(scopeOf(ext && ext.compactRun), run.first_id);
        var openEntry = entries.get(openKey);
        if (openEntry && !openEntry.loading && !run._needsAuthoritative) {
          openEntry.msg = m;
          openEntry.run = run;
          openEntry.totalCount = Math.max(Number(run.count) || 0, openEntry.items.length + openEntry.pendingNew.length);
          syncHeader(openEntry);
          syncFooter(openEntry);
        }
        return previous;
      }
      var btn = el('button', {
        type: 'button',
        class: 'lw-audit-btn ctl-face',
        'aria-expanded': 'false',
        onclick: function () {
          var cur = row._crRef;
          if (cur) toggle(row, cur.m, cur.ext && cur.ext.compactRun ? { ext: cur.ext.compactRun } : null);
        },
      });
      syncPill(btn, m, run);
      var row = el('div', {
        class: 'msg lw-audit is-compact-run',
        'data-msg-id': String(run.first_id),
        'data-ext-msg-id': ext ? String(run.first_id) : null,
        'data-compact-run': String(run.run_id),
        'data-compact-key': run.key,
        'data-compact-end': String(run.last_id),
        'data-lw-audit': sig,
        tabindex: '-1',
        onkeydown: function (ev) {
          var cur = row._crRef;
          if (cur && cur.ext && typeof cur.ext.key === 'function') cur.ext.key(ev, cur.m);
          else if (typeof d.auditKey === 'function') d.auditKey(ev);
        },
      }, btn);
      row._crRef = rowRef;
      return row;
    }

    function upgradePlaceholders() {
      if (!root.document) return;
      var nodes = root.document.querySelectorAll('.msg.is-compact-run[data-lw-audit="stub"]');
      for (var i = 0; i < nodes.length; i += 1) {
        var node = nodes[i];
        if (node._crRef && node._crRef.m && node._crRef.m.compact_run) {
          renderPill(node._crRef.m, node, node._crRef.ext);
        }
      }
    }

    function findLocalRow(box, firstId) {
      if (!box) return null;
      return box.querySelector('.msg.is-compact-run[data-msg-id="' + String(firstId).replace(/[^0-9-]/g, '') + '"]');
    }

    function foldEvent(ev, msgs) {
      if (!Array.isArray(msgs) || !msgs.length) return false;
      var tail = msgs[msgs.length - 1];
      if (!isCompactRun(tail)) return false;
      var cm = ev && ev.compact;
      var run = tail.compact_run;
      if (!cm || !cm.coalescable || run.key !== cm.key || senderIdOf(tail) !== ev.sender_id) return false;
      if (ev.id == null || Number(ev.id) <= msgEndId(tail)) return false;
      var box = typeof d.getMessagesBox === 'function' ? d.getMessagesBox() : null;
      var wasNear = !!(box && typeof d.nearBottom === 'function' && d.nearBottom(box));
      var ts = typeof d.getNow === 'function' ? d.getNow() : Math.floor(Date.now() / 1000);
      if (run._sseBaseLastId == null) run._sseBaseLastId = Number(run.last_id) || 0;
      run.last_id = ev.id;
      run.count = (Number(run.count) || 0) + 1;
      run.last_created_at = tail.created_at = ts;
      run._liveAt = Date.now();
      trackSseId(run, '_sseIds', '_sseOverflow', '_sseEvictedMax', ev.id);
      if (!cm.quiet) { run.has_non_quiet = true; run.quiet = false; }
      var viewerId = typeof d.getViewerId === 'function' ? d.getViewerId() : null;
      if (ev.sender_id !== viewerId) {
        run.unread_count = (Number(run.unread_count) || 0) + 1;
        trackSseId(run, '_sseUnreadIds', '_sseUnreadOverflow', '_sseUnreadEvictedMax', ev.id);
      }
      if (cm.kind) run.kind = cm.kind;
      if (cm.title) run.title = cm.title;
      if (cm.widget_message_id != null) run.widget_message_id = cm.widget_message_id;
      if (cm.widget_rev != null) run.latest_widget_rev = cm.widget_rev;
      if (cm.summary) run.latest_summary = cm.summary;
      var item = {
        id: ev.id,
        sender: tail.sender,
        summary: cm.summary || '',
        kind: cm.kind || null,
        quiet: !!cm.quiet,
        widget_rev: cm.widget_rev != null ? cm.widget_rev : null,
        created_at: ts,
      };
      run.latest_items = [item].concat(Array.isArray(run.latest_items) ? run.latest_items : []).slice(0, 3);
      var node = findLocalRow(box, run.first_id);
      if (node) renderPill(tail, node, null);
      onRunAppend(tail, ev, 'local');
      if (wasNear && box) box.scrollTop = box.scrollHeight;
      if (typeof setTimeout === 'function') {
        var timerKey = String(run.first_id);
        if (dotTimers.has(timerKey) && typeof clearTimeout === 'function') clearTimeout(dotTimers.get(timerKey));
        dotTimers.set(timerKey, setTimeout(function () {
          dotTimers.delete(timerKey);
          var curBox = typeof d.getMessagesBox === 'function' ? d.getMessagesBox() : null;
          var curNode = findLocalRow(curBox, run.first_id);
          if (curNode && curNode._crRef) renderPill(curNode._crRef.m, curNode, curNode._crRef.ext);
        }, 10500));
      }
      return true;
    }

    function markRead(through, msgs) {
      if (!Array.isArray(msgs)) return;
      var box = typeof d.getMessagesBox === 'function' ? d.getMessagesBox() : null;
      for (var i = 0; i < msgs.length; i += 1) {
        var m = msgs[i];
        if (!isCompactRun(m)) continue;
        var r = m.compact_run;
        if (Array.isArray(r._sseUnreadIds)) {
          var remain = r._sseUnreadIds.filter(function (x) { return Number(x) > through; });
          if (remain.length) r._sseUnreadIds = remain;
          else delete r._sseUnreadIds;
        }
        if (r._sseUnreadEvictedMax != null && through >= Number(r._sseUnreadEvictedMax)) {
          delete r._sseUnreadOverflow;
          delete r._sseUnreadEvictedMax;
        }
        if (msgEndId(m) <= through) {
          var hadUnread = (Number(r.unread_count) || 0) > 0;
          r.unread_count = 0;
          delete r._sseUnreadIds;
          delete r._sseUnreadOverflow;
          delete r._sseUnreadEvictedMax;
          if (hadUnread) {
            var node = findLocalRow(box, r.first_id);
            if (node) renderPill(m, node, null);
          }
        }
      }
    }

    function buildRow(item, index, fallbackSender, isNew) {
      var actor = itemActor(item, fallbackSender);
      var text = itemText(item);
      var fullText = String((item && (item.compact && item.compact.summary || item.body)) || text);
      var clk = formatClockParts(item && item.created_at);
      var bad = itemBadStatus(item);
      var isLatest = index === 0;
      var pills = [];
      var wrev = item && item.compact && item.compact.widget_rev;
      if (wrev != null) pills.push(el('span', { class: 'lw-tray-pill is-rev', text: 'rev ' + wrev }));
      var kind = item && ((item.compact && item.compact.kind) || item.kind);
      if (kind && !bad) pills.push(el('span', { class: 'lw-tray-pill is-kind', text: kind }));
      if (isLatest) pills.push(el('span', { class: 'lw-tray-pill is-latest', text: 'latest' }));
      if (item && item.compact && item.compact.quiet) pills.push(el('span', { class: 'lw-tray-pill is-quiet', text: 'quiet' }));
      if (bad) pills.push(el('span', { class: 'lw-tray-pill is-bad', text: bad }));

      var ariaParts = [actor + ': ' + text];
      if (isLatest) ariaParts.push('latest');
      if (bad) ariaParts.push(bad);
      if (item && item.compact && item.compact.quiet) ariaParts.push('quiet');
      if (wrev != null) ariaParts.push('rev ' + wrev);

      var timeEl = el('time', {
        class: 'lw-tray-time tnum',
        datetime: item && item.created_at ? new Date(Number(item.created_at) * 1000).toISOString() : null,
        title: d.fullTime ? d.fullTime(item && item.created_at) : null,
      }, clk.hm, el('span', { class: 'lw-tray-sec', text: clk.sec }));

      var rowCls = 'lw-tray-row' + (isNew ? ' is-new' : '');
      return el('div', {
        class: rowCls,
        role: 'listitem',
        'data-item-id': item && item.id != null ? String(item.id) : '',
        tabindex: '-1',
        'aria-label': ariaParts.join(', '),
      },
      timeEl,
      el('span', { class: 'lw-tray-actor', text: actor }),
      el('span', { class: 'lw-tray-text', text: text, title: fullText !== text || text.length > 48 ? fullText : null }),
      pills.length ? el('span', { class: 'lw-tray-pills', 'aria-hidden': 'true' }, pills) : null);
    }

    function onOpenWidget(entry, triggerBtn) {
      var wmid = entry.run && entry.run.widget_message_id;
      if (wmid == null) return;
      if (entry.ext) {
        if (typeof entry.ext.openWidget === 'function') entry.ext.openWidget(wmid, triggerBtn);
        else if (typeof entry.ext.jumpToMessage === 'function') entry.ext.jumpToMessage(wmid);
        return;
      }
      if (typeof d.floatWidgetById === 'function') {
        Promise.resolve(d.floatWidgetById(wmid, { convId: entry.convId, triggerEl: triggerBtn, focus: true }))
          .then(function (res) {
            if (!res || (!res.ok && !res.chooser && res.reason !== 'launching' && res.reason !== 'cancelled' && res.reason !== 'revoked')) {
              if (typeof d.jumpToMessage === 'function') d.jumpToMessage(wmid, { convId: entry.convId });
            }
          }, function () {
            if (typeof d.jumpToMessage === 'function') d.jumpToMessage(wmid, { convId: entry.convId });
          });
      } else if (typeof d.jumpToMessage === 'function') {
        d.jumpToMessage(wmid, { convId: entry.convId });
      }
    }

    function syncNewChip(entry) {
      var chip = entry.newChip;
      if (!chip) return;
      var n = entry.pendingNew.length;
      chip.hidden = n <= 0;
      if (n > 0) chip.textContent = n + ' new \u2191';
    }

    function trayAriaLabel(entry, totalOverride) {
      var total = totalOverride != null
        ? totalOverride
        : Math.max(Number(entry.totalCount) || 0, Number(entry.run && entry.run.count) || 0, entry.items.length);
      var pseudo = Object.assign({}, entry.run, { count: total });
      var chip = chipLabel(entry.msg, entry.run);
      return countLabel(pseudo) + (chip ? ' from ' + chip : '');
    }

    function syncHeader(entry) {
      var total = Math.max(Number(entry.totalCount) || 0, Number(entry.run && entry.run.count) || 0, entry.items.length);
      if (entry.tray) entry.tray.setAttribute('aria-label', trayAriaLabel(entry, total));
      if (!entry.countEl) return;
      var pseudo = Object.assign({}, entry.run, { count: total });
      entry.countEl.textContent = countLabel(pseudo);
      syncNewChip(entry);
    }

    function syncFooter(entry) {
      if (!entry.footEl) return;
      var total = Math.max(Number(entry.totalCount) || 0, Number(entry.run && entry.run.count) || 0, entry.items.length);
      if (!entry.footStatusEl || entry.footStatusEl.parentNode !== entry.footEl) {
        clearEl(entry.footEl);
        entry.footStatusEl = el('span', { class: 'lw-tray-status tnum' });
        entry.footEl.append(entry.footStatusEl);
        entry.moreBtn = null;
      }
      if (entry.hasMore) {
        entry.footStatusEl.className = 'lw-tray-status tnum';
        entry.footStatusEl.textContent = 'Showing ' + entry.items.length + ' of ' + total;
        if (!entry.moreBtn || entry.moreBtn.parentNode !== entry.footEl) {
          entry.moreBtn = el('button', {
            type: 'button',
            class: 'lw-tray-more quiet ctl-face',
            onclick: function () { fetchPage(entry, true); },
          });
          entry.footEl.append(entry.moreBtn);
        }
        var hadMoreFocus = !!(root.document && root.document.activeElement === entry.moreBtn);
        if (hadMoreFocus && entry.loadingMore) {
          entry.restoreFocusAfterMore = true;
          if (entry.tray && typeof entry.tray.focus === 'function') entry.tray.focus({ preventScroll: true });
        }
        entry.moreBtn.disabled = !!entry.loadingMore;
        entry.moreBtn.textContent = entry.loadingMore ? 'Loading\u2026' : 'Load older';
      } else {
        var hadBtnFocus = !!(root.document && entry.moreBtn && root.document.activeElement === entry.moreBtn);
        if (entry.moreBtn && entry.moreBtn.parentNode) entry.moreBtn.remove();
        entry.moreBtn = null;
        entry.footStatusEl.className = 'lw-tray-status';
        entry.footStatusEl.textContent = 'Start of run';
        if (hadBtnFocus && !entry.restoreFocusAfterMore && entry.tray && typeof entry.tray.focus === 'function') {
          entry.tray.focus({ preventScroll: true });
        }
      }
    }

    function buildHeader(entry) {
      var chipText = chipLabel(entry.msg, entry.run);
      var countEl = el('b', { class: 'lw-tray-count', text: countLabel(entry.run) });
      var newChip = el('button', {
        type: 'button',
        class: 'lw-tray-new ctl-face',
        hidden: true,
        onclick: function () { flushPendingNew(entry); },
      });
      var openBtn = entry.run && entry.run.widget_message_id != null
        ? el('button', {
            type: 'button',
            class: 'lw-tray-open',
            text: 'Open table \u2197',
            onclick: function () { onOpenWidget(entry, openBtn); },
          })
        : null;
      entry.countEl = countEl;
      entry.newChip = newChip;
      return el('div', { class: 'lw-tray-head' },
        el('div', { class: 'lw-tray-head-left' },
          countEl,
          chipText ? el('span', { class: 'lw-audit-chip', text: chipText }) : null),
        el('div', { class: 'lw-tray-actions' }, newChip, openBtn));
    }

    function flushPendingNew(entry) {
      var hadFocus = !!(root.document && entry.newChip && root.document.activeElement === entry.newChip);
      if (!entry.pendingNew.length) {
        entry.tray.scrollTop = 0;
        if (hadFocus) {
          var topRow = entry.listEl && entry.listEl.firstElementChild;
          if (topRow && typeof topRow.focus === 'function') topRow.focus({ preventScroll: true });
          else entry.tray.focus({ preventScroll: true });
        }
        return;
      }
      var added = entry.pendingNew.slice().sort(function (a, b) { return Number(b.id) - Number(a.id); });
      entry.pendingNew = [];
      entry.pendingNewIds.clear();
      var fresh = added.filter(function (x) { return x && x.id != null && !entry.itemIds.has(x.id); });
      for (var i = 0; i < fresh.length; i += 1) entry.itemIds.add(fresh[i].id);
      entry.items = fresh.concat(entry.items);
      renderListAndFooter(entry, fresh.map(function (x) { return x.id; }));
      syncHeader(entry);
      entry.tray.scrollTop = 0;
      if (hadFocus) {
        var firstRow = entry.listEl && entry.listEl.firstElementChild;
        if (firstRow && typeof firstRow.focus === 'function') firstRow.focus({ preventScroll: true });
        else entry.tray.focus({ preventScroll: true });
      }
    }

    function renderLoading(entry) {
      entry.tray.setAttribute('aria-busy', 'true');
      clearEl(entry.tray);
      entry.tray.append(buildHeader(entry));
      var skels = el('div', { class: 'lw-tray-skel-wrap', 'aria-hidden': 'true' });
      for (var i = 0; i < 3; i += 1) {
        skels.append(el('div', { class: 'lw-tray-skel' },
          el('span', { class: 'lw-skel-bar is-time' }),
          el('span', { class: 'lw-skel-bar is-actor' }),
          el('span', { class: 'lw-skel-bar is-text' }),
          el('span', { class: 'lw-skel-bar is-pill' })));
      }
      entry.tray.append(skels);
    }

    function renderListAndFooter(entry, highlightNewIds) {
      var newSet = highlightNewIds && highlightNewIds.length ? new Set(highlightNewIds) : null;
      if (!entry.listEl) {
        entry.listEl = el('div', { class: 'lw-tray-list', role: 'list' });
      }
      clearEl(entry.listEl);
      for (var i = 0; i < entry.items.length; i += 1) {
        var it = entry.items[i];
        entry.listEl.append(buildRow(it, i, entry.msg && entry.msg.sender, !!(newSet && newSet.has(it.id))));
      }
      if (!entry.footEl) entry.footEl = el('div', { class: 'lw-tray-foot' });
      syncFooter(entry);
      if (!entry.listEl.parentNode) {
        entry.tray.removeAttribute('aria-busy');
        clearEl(entry.tray);
        entry.tray.append(buildHeader(entry), entry.listEl, entry.footEl);
      }
      syncHeader(entry);
    }

    function renderEmpty(entry) {
      entry.tray.removeAttribute('aria-busy');
      entry.listEl = null;
      entry.footEl = null;
      entry.footStatusEl = null;
      entry.moreBtn = null;
      clearEl(entry.tray);
      entry.tray.append(
        buildHeader(entry),
        el('div', { class: 'lw-tray-empty', text: 'These updates are no longer available.' })
      );
    }

    function renderError(entry) {
      entry.tray.removeAttribute('aria-busy');
      entry.listEl = null;
      entry.footEl = null;
      entry.footStatusEl = null;
      entry.moreBtn = null;
      clearEl(entry.tray);
      entry.tray.append(
        buildHeader(entry),
        el('div', { class: 'lw-tray-error', role: 'alert' },
          el('span', { text: "Couldn't load updates." }),
          el('button', {
            type: 'button',
            class: 'lw-tray-retry',
            text: 'Retry',
            onclick: function () {
              entry.error = '';
              entry.items = [];
              entry.itemIds.clear();
              entry.pendingNew = [];
              entry.pendingNewIds.clear();
              entry.inflightNew = [];
              entry.inflightNewIds.clear();
              entry.nextBefore = null;
              entry.hasMore = false;
              renderLoading(entry);
              fetchPage(entry, false);
            },
          }))
      );
    }

    function revealTarget(entry, hit) {
      if (!hit || !hit.isConnected || !entry.tray || !entry.tray.isConnected) return;
      var head = entry.tray.querySelector('.lw-tray-head');
      var headH = head ? head.getBoundingClientRect().height : 0;
      var trayRect = entry.tray.getBoundingClientRect();
      var hitRect = hit.getBoundingClientRect();
      var relTop = hitRect.top - trayRect.top + entry.tray.scrollTop;
      var availH = Math.max(hitRect.height, entry.tray.clientHeight - headH);
      entry.tray.scrollTop = Math.max(0, relTop - headH - Math.max(0, (availH - hitRect.height) / 2));
      var outer = entry.row && entry.row.closest ? entry.row.closest('#messages, .ext-thread-scroll') : null;
      if (outer) {
        var outRect = outer.getBoundingClientRect();
        var postHit = hit.getBoundingClientRect();
        if (postHit.bottom > outRect.bottom - 12) {
          if (typeof d.noteOwnScroll === 'function') d.noteOwnScroll();
          outer.scrollTop += (postHit.bottom - (outRect.bottom - 12));
        } else if (postHit.top < outRect.top + 12) {
          if (typeof d.noteOwnScroll === 'function') d.noteOwnScroll();
          outer.scrollTop -= ((outRect.top + 12) - postHit.top);
        }
      }
      hit.focus({ preventScroll: true });
    }

    function focusTargetItem(entry, targetId, pagesTried) {
      if (targetId == null || !entry.listEl || !isConnectedRow(entry)) return;
      var sel = '.lw-tray-row[data-item-id="' + String(Number(targetId)) + '"]';
      var hit = entry.listEl.querySelector(sel);
      if (hit) {
        Array.from(entry.listEl.querySelectorAll('.is-jump-target')).forEach(function (n) {
          n.classList.remove('is-jump-target');
        });
        hit.classList.add('is-jump-target');
        revealTarget(entry, hit);
        if (typeof root.requestAnimationFrame === 'function') {
          root.requestAnimationFrame(function () {
            if (hit.isConnected && entry.tray && entry.tray.isConnected) revealTarget(entry, hit);
          });
        }
        entry.targetId = null;
        return;
      }
      if (entry.hasMore && pagesTried < MAX_TARGET_PAGES) {
        fetchPage(entry, true, pagesTried + 1);
      } else {
        entry.targetId = null;
      }
    }

    function doFetch(entry, path, signal) {
      if (entry.ext && typeof entry.ext.api === 'function') {
        return entry.ext.api('GET', path, undefined, { signal: signal });
      }
      return d.api('GET', path, undefined, { signal: signal });
    }

    function restoreFocusPostMore(entry, firstAddedNode) {
      if (!entry.restoreFocusAfterMore) return;
      entry.restoreFocusAfterMore = false;
      if (!isConnectedRow(entry)) return;
      if (firstAddedNode && firstAddedNode.isConnected && typeof firstAddedNode.focus === 'function') {
        var tray = entry.tray;
        if (tray && tray.isConnected) {
          var head = tray.querySelector('.lw-tray-head');
          var headBottom = head ? head.getBoundingClientRect().bottom : tray.getBoundingClientRect().top;
          var tr = tray.getBoundingClientRect();
          var nr = firstAddedNode.getBoundingClientRect();
          if (nr.bottom > tr.bottom + 1) tray.scrollTop += (nr.bottom - tr.bottom) + 8;
          else if (nr.top < headBottom - 1) tray.scrollTop -= (headBottom - nr.top) + 8;
        }
        firstAddedNode.focus({ preventScroll: true });
        return;
      }
      if (entry.hasMore && entry.moreBtn && entry.moreBtn.isConnected && !entry.moreBtn.disabled) {
        entry.moreBtn.focus({ preventScroll: true });
        return;
      }
      if (entry.tray && typeof entry.tray.focus === 'function') {
        entry.tray.focus({ preventScroll: true });
      }
    }

    function fetchPage(entry, older, targetPagesTried) {
      if (entry.loading || entry.loadingMore) return;
      if (older && (!entry.hasMore || entry.nextBefore == null)) return;
      if (entry.convId == null || !entry.run || entry.run.run_id == null) {
        renderEmpty(entry);
        return;
      }
      var myGen = ++entry.reqGen;
      abortEntry(entry);
      var ac = typeof AbortController === 'function' ? new AbortController() : null;
      entry.abort = ac;
      if (older) {
        entry.loadingMore = true;
        syncFooter(entry);
      } else {
        entry.loading = true;
      }
      var q = older
        ? ('before=' + encodeURIComponent(String(entry.nextBefore)) + '&limit=' + PAGE_LIMIT)
        : ('limit=' + PAGE_LIMIT);
      var path = '/api/v1/conversations/' + encodeURIComponent(String(entry.convId)) +
        '/compact-runs/' + encodeURIComponent(String(entry.run.run_id)) + '?' + q;
      var savedScroll = entry.tray.scrollTop;

      Promise.resolve(doFetch(entry, path, ac ? ac.signal : undefined)).then(function (res) {
        if (entry.reqGen !== myGen || entries.get(entry.key) !== entry || !isConnectedRow(entry)) return;
        entry.abort = null;
        entry.loading = false;
        entry.loadingMore = false;
        var items = (res && Array.isArray(res.items)) ? res.items : [];
        entry.hasMore = !!(res && res.has_more);
        entry.nextBefore = res && res.next_before != null ? res.next_before : null;
        if (!older) {
          var serverIds = new Set(items.map(function (x) { return x && x.id; }));
          var extraNew = entry.inflightNew.filter(function (x) { return x && x.id != null && !serverIds.has(x.id); });
          extraNew.sort(function (a, b) { return Number(b.id) - Number(a.id); });
          entry.inflightNew = [];
          entry.inflightNewIds.clear();
          var merged = extraNew.concat(items);
          var baseTotal = (res && typeof res.total_count === 'number') ? res.total_count + extraNew.length : 0;
          entry.totalCount = Math.max(baseTotal, Number(entry.run && entry.run.count) || 0, merged.length);
          if (!merged.length) {
            renderEmpty(entry);
            return;
          }
          entry.items = merged;
          entry.itemIds = new Set(merged.map(function (x) { return x && x.id; }));
          renderListAndFooter(entry, extraNew.map(function (x) { return x.id; }));
        } else {
          if (res && typeof res.total_count === 'number') {
            entry.totalCount = Math.max(res.total_count, Number(entry.run && entry.run.count) || 0, entry.items.length);
          }
          var add = items.filter(function (x) { return x && x.id != null && !entry.itemIds.has(x.id); });
          var firstAddedNode = null;
          entry.items = entry.items.concat(add);
          for (var i = 0; i < add.length; i += 1) {
            entry.itemIds.add(add[i].id);
            var rowNode = buildRow(add[i], entry.items.length - add.length + i, entry.msg && entry.msg.sender, false);
            if (i === 0) firstAddedNode = rowNode;
            entry.listEl.append(rowNode);
          }
          syncHeader(entry);
          syncFooter(entry);
          entry.tray.scrollTop = savedScroll;
          restoreFocusPostMore(entry, firstAddedNode);
        }
        if (entry.targetId != null) {
          focusTargetItem(entry, entry.targetId, targetPagesTried || 0);
        }
      }, function (err) {
        if (entry.reqGen !== myGen || entries.get(entry.key) !== entry || !isConnectedRow(entry)) return;
        entry.abort = null;
        entry.loading = false;
        entry.loadingMore = false;
        if (err && err.name === 'AbortError') return;
        if (err && err.status === 404 && !older) {
          renderEmpty(entry);
          return;
        }
        if (older) {
          syncFooter(entry);
          restoreFocusPostMore(entry, null);
        } else {
          entry.error = 'failed';
          renderError(entry);
        }
      });
    }

    function onTrayKey(ev, entry) {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        close(entry.key, { restoreFocus: true });
        return;
      }
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
        var btns = Array.from(entry.tray.querySelectorAll('button:not(:disabled)')).filter(function (b) { return !b.hidden; });
        var idx = btns.indexOf(ev.target);
        if (idx !== -1 && btns.length > 1) {
          ev.preventDefault();
          var next = ev.key === 'ArrowRight' ? (idx + 1) % btns.length : (idx - 1 + btns.length) % btns.length;
          btns[next].focus();
        }
      }
    }

    function open(row, msg, opts) {
      if (!row || !msg || !msg.compact_run) return null;
      var o = opts || {};
      var ext = o.ext || null;
      var scope = scopeOf(ext);
      var run = msg.compact_run;
      var key = keyOf(scope, run.first_id);
      var existing = entries.get(key);
      var btn = row.querySelector('.lw-audit-btn');
      if (existing && existing.row === row && existing.tray && existing.tray.parentNode === row) {
        existing.msg = msg;
        existing.run = run;
        existing.totalCount = Math.max(Number(existing.totalCount) || 0, Number(run.count) || 0);
        syncHeader(existing);
        if (o.targetId != null) {
          existing.targetId = Number(o.targetId);
          if (!existing.loading && existing.listEl) focusTargetItem(existing, existing.targetId, 0);
        }
        return existing;
      }
      if (existing) close(key, null);
      var tid = trayDomId(scope, run.first_id);
      var convId = (ext && ext.convId != null) ? ext.convId : (msg.conversation_id != null ? msg.conversation_id : (d.getConvId ? d.getConvId() : null));
      var tray = el('div', {
        id: tid,
        class: 'lw-audit-tray',
        role: 'region',
        tabindex: '-1',
        'aria-label': countLabel(run) + (chipLabel(msg, run) ? ' from ' + chipLabel(msg, run) : ''),
        onkeydown: function (ev) { onTrayKey(ev, entry); },
      });
      var entry = {
        key: key,
        scope: scope,
        row: row,
        btn: btn,
        tray: tray,
        msg: msg,
        run: run,
        convId: convId,
        ext: ext,
        items: [],
        itemIds: new Set(),
        totalCount: Number(run.count) || 0,
        hasMore: false,
        nextBefore: null,
        loading: false,
        loadingMore: false,
        restoreFocusAfterMore: false,
        error: '',
        pendingNew: [],
        pendingNewIds: new Set(),
        inflightNew: [],
        inflightNewIds: new Set(),
        abort: null,
        reqGen: 0,
        targetId: o.targetId != null ? Number(o.targetId) : null,
        listEl: null,
        footEl: null,
        footStatusEl: null,
        moreBtn: null,
        countEl: null,
        newChip: null,
      };
      entries.set(key, entry);
      if (btn) {
        btn.setAttribute('aria-expanded', 'true');
        btn.setAttribute('aria-controls', tid);
      }
      renderLoading(entry);
      row.append(tray);
      fetchPage(entry, false, 0);
      return entry;
    }

    function toggle(row, msg, opts) {
      if (!row || !msg || !msg.compact_run) return;
      var ext = (opts && opts.ext) || null;
      var key = keyOf(scopeOf(ext), msg.compact_run.first_id);
      if (entries.has(key)) close(key, null);
      else open(row, msg, opts);
    }

    function onRunAppend(msg, sseEvent, scope) {
      if (!msg || !msg.compact_run) return;
      var key = keyOf(scope || 'local', msg.compact_run.first_id);
      var entry = entries.get(key);
      if (!entry || !isConnectedRow(entry)) return;
      entry.msg = msg;
      entry.run = msg.compact_run;
      entry.totalCount = Math.max(Number(entry.totalCount) || 0, Number(msg.compact_run.count) || 0);
      var cm = (sseEvent && sseEvent.compact) || {};
      var item = {
        id: sseEvent && sseEvent.id,
        sender: msg.sender,
        body: cm.summary || '',
        compact: cm,
        created_at: msg.compact_run.last_created_at || msg.created_at,
      };
      if (entry.loading && !entry.listEl) {
        if (item.id != null && !entry.inflightNewIds.has(item.id)) {
          entry.inflightNewIds.add(item.id);
          entry.inflightNew.push(item);
        }
        syncHeader(entry);
        return;
      }
      if (!entry.listEl || entry.error) {
        syncHeader(entry);
        return;
      }
      if (item.id != null && entry.itemIds.has(item.id)) {
        syncHeader(entry);
        return;
      }
      if (entry.tray.scrollTop <= TOP_SCROLL_EPS) {
        if (item.id != null) entry.itemIds.add(item.id);
        entry.items.unshift(item);
        var prevFirst = entry.listEl.firstElementChild;
        if (prevFirst) {
          var prevLatest = prevFirst.querySelector('.lw-tray-pill.is-latest');
          if (prevLatest) prevLatest.remove();
          var prevAria = prevFirst.getAttribute('aria-label') || '';
          if (prevAria.indexOf(', latest') !== -1) prevFirst.setAttribute('aria-label', prevAria.replace(', latest', ''));
        }
        entry.listEl.insertBefore(buildRow(item, 0, msg.sender, true), prevFirst);
        syncHeader(entry);
        syncFooter(entry);
      } else {
        if (item.id != null && !entry.pendingNewIds.has(item.id)) {
          entry.pendingNewIds.add(item.id);
          entry.pendingNew.push(item);
        }
        syncHeader(entry);
        syncFooter(entry);
      }
    }

    return {
      open: open,
      close: close,
      toggle: toggle,
      resetConv: resetConv,
      onRunAppend: onRunAppend,
      renderPill: renderPill,
      upgradePlaceholders: upgradePlaceholders,
      foldEvent: foldEvent,
      markRead: markRead,
      isOpen: function (scope, firstId) { return entries.has(keyOf(scope || 'local', firstId)); },
    };
  }

  function ambiguousRunIds(msgs) {
    var out = [];
    for (var i = 0; i < (msgs || []).length; i += 1) {
      var m = msgs[i];
      if (isCompactRun(m) && m.compact_run._needsAuthoritative) out.push(m.compact_run.first_id);
    }
    return out;
  }

  function ambiguousRunTargets(msgs) {
    var out = [];
    for (var i = 0; i < (msgs || []).length; i += 1) {
      var m = msgs[i];
      if (isCompactRun(m) && m.compact_run._needsAuthoritative) {
        var r = m.compact_run;
        out.push({
          id: Number(r.first_id),
          key: r.key,
          senderId: senderIdOf(m),
          lastId: Number(r.last_id) || 0,
          count: Number(r.count) || 0,
        });
      }
    }
    return out;
  }

  function reconcileRefetch(currentMsgs, incomingMsgs, target) {
    var msgs = Array.isArray(currentMsgs) ? currentMsgs : [];
    if (!target || target.id == null) return { applied: false, superseded: false, messages: msgs };
    var runId = Number(target.id);
    var cur = null;
    for (var i = 0; i < msgs.length; i += 1) {
      var m = msgs[i];
      if (isCompactRun(m) && Number(m.compact_run.first_id) === runId) { cur = m; break; }
    }
    if (!cur) return { applied: false, superseded: true, messages: msgs };
    var cr = cur.compact_run;
    if (cr.key !== target.key || senderIdOf(cur) !== target.senderId || !cr._needsAuthoritative) {
      return { applied: false, superseded: true, messages: msgs };
    }
    var incList = Array.isArray(incomingMsgs) ? incomingMsgs : [];
    var incRun = null;
    for (var j = 0; j < incList.length; j += 1) {
      var im = incList[j];
      if (isCompactRun(im) && Number(im.compact_run.first_id) === runId
          && im.compact_run.key === target.key && senderIdOf(im) === target.senderId) {
        incRun = im;
        break;
      }
    }
    if (!incRun) return { applied: false, superseded: false, messages: msgs };
    var curEnd = Number(cr.last_id) || 0;
    var incEnd = Number(incRun.compact_run.last_id) || 0;
    var tgtEnd = Number(target.lastId) || 0;
    if (incEnd < tgtEnd) return { applied: false, superseded: true, messages: msgs };
    if (incEnd < curEnd) {
      var hasSseAhead = Array.isArray(cr._sseIds) && cr._sseIds.some(function (x) { return Number(x) > incEnd; });
      var hasOvAhead = (Number(cr._sseOverflow) || 0) > 0 && incEnd < (Number(cr._sseEvictedMax) || 0);
      if (!hasSseAhead && !hasOvAhead) {
        return { applied: false, superseded: true, messages: msgs };
      }
    }
    return { applied: true, superseded: false, messages: mergeMessages(msgs, [incRun]) };
  }

  root.LyraCompactRuns = {
    create: create,
    formatRelTime: formatRelTime,
    mergeMessages: mergeMessages,
    mergeAdjacentRuns: mergeAdjacentRuns,
    ambiguousRunIds: ambiguousRunIds,
    ambiguousRunTargets: ambiguousRunTargets,
    reconcileRefetch: reconcileRefetch,
  };
})(typeof window !== 'undefined' ? window : globalThis);
