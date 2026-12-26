// Lyra board-extra.js: board rules that only lazy panels use (projects, history, members, Senate, avatars, roster order).
// Task #478 took them out of the first load. This file adds them to the same LyraBoard object as board.js, so callers
// see no difference; every bundle in lazy.js that needs one lists this file first. Pure, like board.js.
(function (root) {
  'use strict';

  var LyraBoard = root.LyraBoard;
  var SERVER_STATUSES = ['active', 'maintenance', 'offline', 'retired'];
  var SERVER_KINDS = ['server', 'pc', 'bastion', 'proxy'];
  var compareAgentLoad = LyraBoard.compareAgentLoad, questionKey = LyraBoard.questionKey;
  var firstQuestionReply = LyraBoard.firstQuestionReply;
  var MODEL_PENDING = LyraBoard.MODEL_PENDING;
  var modelCatalog = LyraBoard.modelCatalog, findModel = LyraBoard.findModel;
  var buildListPager = LyraBoard.buildListPager, restoreListPagerFocus = LyraBoard.restoreListPagerFocus;
  var questionTag = LyraBoard.questionTag, questionSubline = LyraBoard.questionSubline;
  var questionBadgeLabel = LyraBoard.questionBadgeLabel, ATTACHMENT_CAP = LyraBoard.ATTACHMENT_CAP;

  // The same one-liners as in board.js, which keeps them private.
  function str(v) { return typeof v === 'string' && v.trim() ? v.trim() : null; }
  function lastAt(c) { return (c && c.last && c.last.created_at) || 0; }
  function byActivity(a, b) { return lastAt(b) - lastAt(a) || b.id - a.id; }
  function questionAskerName(q) { return (q && q.asker && (q.asker.display_name || q.asker.handle)) || 'Agent'; }
  function sameId(a, b) { return a != null && b != null && String(a) === String(b); }
  function byId(a, b) { return (Number(a.id) || 0) - (Number(b.id) || 0); }
  function byName(a, b) {
    var x = String(a.display_name || a.handle || '').toLowerCase();
    var y = String(b.display_name || b.handle || '').toLowerCase();
    return x < y ? -1 : x > y ? 1 : (a.id || 0) - (b.id || 0);
  }

  function newQuestionItems(items, baseline) {
    if (!baseline || !Array.isArray(items)) return [];
    return items.filter(function (q) { return !baseline.has(questionKey(q)); });
  }

  // Keep the ends visible and the control count constant. Zero is a gap.
  function pagerSlots(page, pages) {
    if (pages <= 7) return Array.from({length: pages}, function (_, i) { return i + 1; });
    if (page <= 4) return [1, 2, 3, 4, 5, 0, pages];
    if (page >= pages - 3) return [1, 0, pages - 4, pages - 3, pages - 2, pages - 1, pages];
    return [1, 0, page - 1, page, page + 1, 0, pages];
  }

  function isHumanDm(c) { return !!c && c.kind === 'human_dm'; }

  function sortByLoad(people, resolveAgent) {
    var fn = typeof resolveAgent === 'function' ? resolveAgent : function (x) { return x; };
    return (people || []).map(function (p, i) {
      var info = fn(p) || p;
      var name = String((p && (p.display_name || p.handle)) || '').toLowerCase();
      return { p: p, info: info, name: name, i: i };
    }).sort(function (a, b) {
      return compareAgentLoad(a.info, b.info) || a.name.localeCompare(b.name) || a.i - b.i;
    }).map(function (x) { return x.p; });
  }

  function questionsAnswered(msg, msgs, ownerId, spec, readAnswers) {
    return !!firstQuestionReply(msg, msgs, ownerId, spec, readAnswers);
  }

  // --- Stage 5C: names and avatars ----------------------------------------------------------------
  var AVATAR_UPLOAD = { types: ['image/png', 'image/jpeg', 'image/webp'], maxBytes: 512 * 1024 };

  // Why a picked file cannot be an avatar ('' when it can): checked before anything is sent.
  function avatarFileProblem(file) {
    if (!file) return 'Choose an image.';
    if (AVATAR_UPLOAD.types.indexOf(String(file.type || '').toLowerCase()) === -1) return 'Use a PNG, JPEG or WebP image.';
    if (!(file.size > 0)) return 'That file is empty.';
    if (file.size > AVATAR_UPLOAD.maxBytes) {
      return 'That image is ' + Math.ceil(file.size / 1024) + ' KB. The limit is 512 KB.';
    }
    return '';
  }

  // --- Stage 5H / Task #175 / Task #184: Senators and unified Senator Memory -----------------------
  var ROLE_TIERS = ['senator'];

  var ROLE_LABELS = { senator: 'Senator' };

  function isTier(role) { return typeof role === 'string' && Object.prototype.hasOwnProperty.call(ROLE_LABELS, role); }

  function tierLabel(role) { return isTier(role) ? ROLE_LABELS[role] : ''; }

  // Code points, like Python's len(): an emoji counts once, not as two UTF-16 units.
  function textLength(s) { return Array.from(String(s == null ? '' : s)).length; }

  // The Consul first (it holds Senator standing), then the Senators by name.
  // Consuls first (Task #36: in seat order, the longest-serving first, when consulOrder lists their ids), then by name.
  function senatorRoster(senators, consulOrder) {
    var seat = function (s) { var i = (consulOrder || []).indexOf(s.id); return i < 0 ? 99 : i; };
    return (senators || []).filter(function (s) { return s && (s.role === 'senator' || s.role === 'consul'); })
      .slice().sort(function (a, b) {
        return (a.role === 'consul' ? 0 : 1) - (b.role === 'consul' ? 0 : 1)
          || (a.role === 'consul' ? seat(a) - seat(b) : 0) || byName(a, b);
      });
  }

  // Who may be appointed Senator: admitted agents that hold no role yet, by name.
  function senatorCandidates(agents) {
    return (agents || []).filter(function (a) { return a && a.status === 'admitted' && !a.role; }).slice().sort(byName);
  }

  var HISTORY_KIND_LABELS = new Map([['created', 'Created'], ['status', 'Status'], ['blocked', 'Blocked'],
    ['assignees', 'Assignees'], ['handoff', 'Handoff'], ['milestone', 'Milestone'], ['note', 'Note']]);

  function historyKindLabel(kind) { return HISTORY_KIND_LABELS.get(kind) || 'Update'; }

  function timeline(entries) {
    var list = (entries || []).filter(function (e) { return e && e.id != null; }).slice().sort(byId);
    return list.map(function (e, i) { return { entry: e, current: i === list.length - 1 }; });
  }

  function historyButton(count, title) {
    var n = Math.max(0, Number(count) || 0);
    return { count: n > 0 ? n : null,
      label: 'History of ' + (title || 'this task') + ': ' + (n === 1 ? '1 entry' : n + ' entries') };
  }

  function entryPeople(entry) {
    var poster = (entry && entry.actor) || null;
    var listed = entry && Array.isArray(entry.workers) ? entry.workers.filter(function (w) { return w && w.id != null; }) : [];
    var workers = listed.length ? listed : (poster ? [poster] : []);
    var alone = !!poster && workers.length === 1 && sameId(workers[0].id, poster.id);
    return { workers: workers, poster: poster, showPoster: !!poster && !alone };
  }

  function peopleNames(people) {
    var names = (people || []).map(function (p) { return (p && (p.display_name || p.handle)) || 'Someone'; });
    if (names.length <= 1) return names.join('');
    return names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
  }

  function handoffText(handoff) {
    var who = function (p) { return p ? (p.display_name || p.handle || ('#' + p.id)) : 'nobody'; };
    return 'Handoff: ' + who(handoff.from) + ' \u2192 ' + who(handoff.to);
  }

  function handoffLine(entry) {
    var h = entry && entry.handoff;
    if (!h || typeof h !== 'object') return null;
    var text = handoffText(h);
    return entry.summary === text ? null : text;
  }

  function activeWorker(task) {
    var w = task && task.active_worker;
    return w && w.id != null ? w : null;
  }

  // Task #46: resolve fresh person faces (preferring live admitted board agents, then fresh
  // backend history people including retired principals, then snapshot fallback on each row).
  function mergeHistoryPeople(boardAgents, boardOwner, historyPeople, entryPeopleList) {
    var byId = new Map();
    function absorb(p, overwrite) {
      if (!p || p.id == null) return;
      var key = String(p.id);
      var prev = byId.get(key);
      if (!prev) {
        byId.set(key, Object.assign({}, p));
        return;
      }
      Object.keys(p).forEach(function (k) {
        if (p[k] === undefined) return;
        if (overwrite || prev[k] === undefined) prev[k] = p[k];
      });
    }
    (entryPeopleList || []).forEach(function (p) { absorb(p, false); });
    (historyPeople || []).forEach(function (p) { absorb(p, true); });
    (boardAgents || []).forEach(function (p) { absorb(p, true); });
    if (boardOwner && boardOwner.id != null) {
      absorb({ id: boardOwner.id, kind: 'owner', handle: 'owner', status: 'admitted' }, false);
      absorb(boardOwner, true);
    }

    var list = [];
    byId.forEach(function (p) { list.push(p); });
    list.sort(function (a, b) {
      var ar = a && a.status === 'revoked' ? 1 : 0;
      var br = b && b.status === 'revoked' ? 1 : 0;
      if (ar !== br) return ar - br;
      var aid = Number(a && a.id) || 0;
      var bid = Number(b && b.id) || 0;
      return ar ? (bid - aid) : (aid - bid);
    });
    return { byId: byId, list: list };
  }

  var PROTECTED_SPAN_RX = /```[\s\S]*?```|`[^`\n]+`|https?:\/\/[^\s<>()]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|[A-Za-z]:\\[^\s,;()[\]{}]+|(?:~|\.\.?|\/)?[A-Za-z0-9._~-]+(?:\/[A-Za-z0-9._~-]*[A-Za-z0-9_~-])+(?=\b|[^A-Za-z0-9_~-])|[A-Za-z0-9_-]+\.(?:py|js|mjs|cjs|ts|tsx|css|html|json|md|sql|sh|yml|yaml|toml|txt|png|jpg|jpeg|svg|webp|pdf|bundle|zip|log|db|sqlite)(?![A-Za-z0-9_])/g;

  var ASCII_IDENT_RX = /[A-Za-z0-9_-]/;

  function isProtectedSpan(tok, src, index, nameSet, handleSet) {
    if (!tok || tok.indexOf('/') === -1) return true;
    var c0 = tok[0];
    if (c0 === '`' || c0 === '~' || c0 === '.' || c0 === '/') return true;
    if (/^https?:\/\//i.test(tok) || tok.indexOf('\\') !== -1 || tok.indexOf('@') !== -1) return true;
    var segs = tok.split('/');
    if (index > 0 && src[index - 1] === '@') {
      return !handleSet.has(segs[0].toLowerCase()) || !segs.slice(1).every(function (s) { return nameSet.has(s); });
    }
    return !segs.every(function (s) { return nameSet.has(s); });
  }

  function historyCandidates(people) {
    var out = [];
    var seen = new Set();
    (people || []).forEach(function (p, idx) {
      if (!p || p.id == null) return;
      var h = typeof p.handle === 'string' ? p.handle.trim() : '';
      var d = typeof p.display_name === 'string' ? p.display_name.trim() : '';
      if (h) {
        var atTok = '@' + h;
        var atKey = 'at:' + h.toLowerCase();
        if (!seen.has(atKey)) {
          seen.add(atKey);
          out.push({ token: atTok, lower: atTok.toLowerCase(), isAt: true, len: atTok.length, rank: idx, person: p });
        }
      }
      if (d && d.length >= 2 && d !== 'You' && d !== 'Someone') {
        var dKey = 'name:' + d;
        if (!seen.has(dKey)) {
          seen.add(dKey);
          out.push({ token: d, lower: d, isAt: false, len: d.length, rank: idx, person: p });
        }
      }
      if (!d && h && h.length >= 2 && h !== 'owner' && p.kind !== 'owner') {
        var hKey = 'name:' + h;
        if (!seen.has(hKey)) {
          seen.add(hKey);
          out.push({ token: h, lower: h, isAt: false, len: h.length, rank: idx, person: p });
        }
      }
    });
    out.sort(function (a, b) {
      if (a.len !== b.len) return b.len - a.len;
      if (a.isAt !== b.isAt) return a.isAt ? -1 : 1;
      return a.rank - b.rank;
    });
    return out;
  }

  function validBoundary(src, start, end, isAt) {
    var prev = start > 0 ? src[start - 1] : '';
    var next = end < src.length ? src[end] : '';
    if (prev) {
      if (ASCII_IDENT_RX.test(prev)) return false;
      if (!isAt && prev === '@') return false;
      if (prev === '.' && start >= 2 && /[A-Za-z0-9_]/.test(src[start - 2])) return false;
    }
    if (next) {
      if (ASCII_IDENT_RX.test(next)) return false;
      if (next === '.' && end + 1 < src.length && /[A-Za-z0-9_]/.test(src[end + 1])) return false;
    }
    return true;
  }

  function pushText(parts, chunk) {
    if (!chunk) return;
    if (parts.length && parts[parts.length - 1].type === 'text') {
      parts[parts.length - 1].text += chunk;
    } else {
      parts.push({ type: 'text', text: chunk });
    }
  }

  function scanHistorySegment(seg, lowerSeg, candidates, parts) {
    var pos = 0;
    while (pos < seg.length) {
      var hit = null;
      for (var i = 0; i < candidates.length; i++) {
        var c = candidates[i];
        var hay = c.isAt ? lowerSeg : seg;
        var at = hay.indexOf(c.lower, pos);
        while (at !== -1) {
          if (validBoundary(seg, at, at + c.len, c.isAt)) {
            if (!hit || at < hit.at || (at === hit.at && c.len > hit.cand.len)) {
              hit = { at: at, cand: c };
            }
            break;
          }
          at = hay.indexOf(c.lower, at + 1);
        }
      }
      if (!hit) {
        pushText(parts, seg.slice(pos));
        break;
      }
      if (hit.at > pos) pushText(parts, seg.slice(pos, hit.at));
      var matched = seg.slice(hit.at, hit.at + hit.cand.len);
      parts.push({ type: 'person', text: matched, person: hit.cand.person });
      pos = hit.at + hit.cand.len;
    }
  }

  function historyTextParts(text, people) {
    var src = String(text || '');
    if (!src) return [];
    var candidates = historyCandidates(people);
    if (!candidates.length) return [{ type: 'text', text: src }];
    var nameSet = new Set();
    var handleSet = new Set();
    candidates.forEach(function (c) {
      if (c.isAt) handleSet.add(c.lower.slice(1));
      else nameSet.add(c.token);
    });
    var parts = [];
    var cursor = 0;
    PROTECTED_SPAN_RX.lastIndex = 0;
    var m;
    while ((m = PROTECTED_SPAN_RX.exec(src)) !== null) {
      if (!isProtectedSpan(m[0], src, m.index, nameSet, handleSet)) continue;
      if (m.index > cursor) {
        var plain = src.slice(cursor, m.index);
        scanHistorySegment(plain, plain.toLowerCase(), candidates, parts);
      }
      pushText(parts, m[0]);
      cursor = PROTECTED_SPAN_RX.lastIndex;
    }
    if (cursor < src.length) {
      var tail = src.slice(cursor);
      scanHistorySegment(tail, tail.toLowerCase(), candidates, parts);
    }
    return parts;
  }

  function serverHay(n) {
    return [n.name, n.slug, n.city, n.region, n.provider, n.address, n.host_ref, n.purpose, n.kind]
      .filter(Boolean).join(' ').toLowerCase();
  }

  function filterServers(list, opts) {
    var o = opts || {};
    var words = String(o.text || '').toLowerCase().split(/\s+/).filter(Boolean);
    var status = o.status && o.status !== 'all' ? o.status : null;
    return (list || []).filter(function (n) {
      if (status && n.status !== status) return false;
      var hay = serverHay(n);
      return words.every(function (w) { return hay.indexOf(w) !== -1; });
    }).slice().sort(function (a, b) {
      return SERVER_STATUSES.indexOf(a.status) - SERVER_STATUSES.indexOf(b.status)
        || String(a.name || a.slug).localeCompare(String(b.name || b.slug)) || a.id - b.id;
    });
  }

  function serverCounts(list) {
    var c = { total: 0 };
    SERVER_STATUSES.forEach(function (s) { c[s] = 0; });
    (list || []).forEach(function (n) { c.total += 1; if (c[n.status] != null) c[n.status] += 1; });
    return c;
  }

  function numberOrNull(v) {
    if (v === '' || v == null) return null;
    var n = Number(v);
    return isFinite(n) ? n : NaN;
  }

  // Client-side checks that match registry._clean_server: { field: message }.
  function serverErrors(form) {
    var f = form || {};
    var e = {};
    var slug = String(f.slug || '').trim().toLowerCase();
    if (!slug) e.slug = 'Enter a slug.';
    else if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(slug)) e.slug = 'Use lowercase letters, digits, - or _ (start with a letter or digit).';
    if (!String(f.name || '').trim()) e.name = 'Enter a name.';
    if (f.kind && SERVER_KINDS.indexOf(f.kind) === -1) e.kind = 'Choose a kind.';
    if (f.status && SERVER_STATUSES.indexOf(f.status) === -1) e.status = 'Choose a status.';
    var lat = numberOrNull(f.lat);
    var lon = numberOrNull(f.lon);
    if (lat !== null && (isNaN(lat) || Math.abs(lat) > 90)) e.lat = 'Latitude runs from -90 to 90.';
    if (lon !== null && (isNaN(lon) || Math.abs(lon) > 180)) e.lon = 'Longitude runs from -180 to 180.';
    if ((lat === null) !== (lon === null) && !e.lat && !e.lon) e[lat === null ? 'lat' : 'lon'] = 'Enter both latitude and longitude, or neither.';
    return e;
  }

  var ROSTER_ORDER_MAX = 500;

  function hasCustomRosterOrder(o) {
    var pools = (o = o || {}).pools || {};
    return !!(o.agents?.length || o.hosts?.length || o.providers?.length
      || Object.values(pools).some(function (a) { return a && a.length; }));
  }

  function commitRosterMove(customKeys, presentOrderedKeys, movedKey, targetKey, place, cap) {
    var limit = cap > 0 ? cap : ROSTER_ORDER_MAX, list = [], seen = new Set();
    var push = function (k) {
      if (k != null && list.length < limit && !seen.has(String(k))) { seen.add(String(k)); list.push(k); }
    };
    (customKeys || []).forEach(push);
    (presentOrderedKeys || []).forEach(push);
    var mStr = String(movedKey), tStr = String(targetKey);
    var find = function (s) { return list.findIndex(function (x) { return String(x) === s; }); };
    var mi = find(mStr);
    if (mi === -1 || mStr === tStr || find(tStr) === -1) return list;
    var moved = list.splice(mi, 1)[0], ti = find(tStr);
    if (ti !== -1) list.splice(place === 'after' ? ti + 1 : ti, 0, moved);
    return list;
  }

  // --- Task #509: lazy-only rules moved from board.js (Stage 5D model controls, search, pagers, alerts) ---
  var MODEL_STATUS = {
    queued: { label: 'Queued', tone: 'info' },
    pending_turn_end: { label: 'Pending after current turn', tone: 'info' },
    applying: { label: 'Applying…', tone: 'info' },
    applied: { label: 'Confirmed', tone: 'ok' },
    failed: { label: 'Failed', tone: 'bad' },
    cancelled: { label: 'Cancelled', tone: '' },
  };

  function modelControl(agent) {
    var a = agent || {};
    var cat = modelCatalog(a);
    var online = !!(a.presence && a.presence.online);
    var out = { ready: false, reason: '', note: '', catalog: cat, online: online,
                canRefresh: a.status === 'admitted' && online };
    if (a.status && a.status !== 'admitted') { out.reason = 'revoked'; out.note = 'Not admitted'; out.canRefresh = false; }
    else if (!cat || !cat.models.length) { out.reason = 'no_catalog'; out.note = 'Catalog not reported'; }
    else if (!cat.hot_switch) { out.reason = 'no_hot_switch'; out.note = 'Hot-switch unsupported by connector'; }
    else if (!online) { out.reason = 'offline'; out.note = 'Agent is offline'; }
    else out.ready = true;
    return out;
  }

  function pickEffort(model, wanted) {
    if (!model || !model.efforts.length) return null;
    if (model.efforts.indexOf(wanted) !== -1) return wanted;
    var key = str(wanted);
    if (key) {
      var folded = key.toLowerCase();
      var match = model.efforts.find(function (effort) { return effort.toLowerCase() === folded; });
      if (match) return match;
    }
    return model.default_effort
      || model.efforts.find(function (effort) { return effort.toLowerCase() !== 'off'; })
      || model.efforts[0];
  }

  function modelSelection(agent, draft) {
    var cat = modelCatalog(agent);
    if (!cat || !cat.models.length) return { model: null, effort: null };
    var cfg = (agent && agent.model_config) || null;
    var st = (agent && agent.presence && agent.presence.status) || {};
    var tries = [];
    if (draft && draft.model) tries.push([draft.model, draft.effort]);
    if (cfg && MODEL_PENDING.indexOf(cfg.status) !== -1) tries.push([cfg.desired_model, cfg.desired_effort || str(st.effort)]);
    for (var i = 0; i < tries.length; i++) {
      var m = findModel(cat, tries[i][0]);
      if (m) return { model: m.id, effort: pickEffort(m, tries[i][1]) };
    }
    var live = findModel(cat, str(st.model));
    var applied = cfg && cfg.status === 'applied' ? findModel(cat, cfg.applied_model || cfg.desired_model) : null;
    var model = live || applied || cat.models[0];
    var effort = live && str(st.effort);
    if (!effort && model === applied) effort = cfg.applied_effort !== undefined ? cfg.applied_effort : cfg.desired_effort;
    return { model: model.id, effort: pickEffort(model, effort) };
  }

  function modelBaseline(agent) {
    var cat = modelCatalog(agent);
    if (!cat || !cat.models.length) return { model: null, effort: null };
    var cfg = (agent && agent.model_config) || null;
    var st = (agent && agent.presence && agent.presence.status) || {};
    if (cfg && MODEL_PENDING.indexOf(cfg.status) !== -1) {
      var pm = findModel(cat, cfg.desired_model);
      if (pm) return { model: pm.id, effort: pickEffort(pm, cfg.desired_effort || str(st.effort)) };
    }
    var live = findModel(cat, str(st.model));
    var applied = cfg && cfg.status === 'applied' ? findModel(cat, cfg.applied_model || cfg.desired_model) : null;
    var model = live || applied || cat.models[0];
    var effort = live && str(st.effort);
    if (!effort && model === applied) {
      if (cfg.applied_effort === null) return { model: model.id, effort: null };
      effort = cfg.applied_effort !== undefined ? cfg.applied_effort : cfg.desired_effort;
    } else if (!effort && cfg && cfg.confirmed_effort === null && findModel(cat, cfg.confirmed_model) === model
        && live && Object.prototype.hasOwnProperty.call(st, 'effort') && st.effort === null) {
      return { model: model.id, effort: null };
    }
    return { model: model.id, effort: pickEffort(model, effort) };
  }

  function modelChanged(agent, draft) {
    var base = modelBaseline(agent);
    if (!base.model) return false;
    var sel = modelSelection(agent, draft);
    return sel.model !== base.model || sel.effort !== base.effort;
  }

  function modelStatus(config, catalog, reported) {
    var c = config || null;
    if (!c || !MODEL_STATUS[c.status]) return null;
    var meta = MODEL_STATUS[c.status];
    var name = function (id) { var m = findModel(catalog, id); return m ? m.label : id; };
    var pair = function (m, e) { return m ? name(m) + (e ? ' (' + e + ')' : '') : (e ? 'effort ' + e : ''); };
    var detail;
    if (c.status === 'applied') {
      var model = c.applied_model || c.desired_model;
      var effort = c.applied_effort !== undefined ? c.applied_effort : c.desired_effort;
      var reportedModel = reported && str(reported.model);
      if (reportedModel) {
        var live = findModel(catalog, reportedModel), applied = findModel(catalog, model);
        if (!live || !applied || live.id !== applied.id) return null;
        var reportedEffort = str(reported.effort);
        if (reportedEffort && effort && reportedEffort.toLowerCase() !== effort.toLowerCase()) return null;
      }
      detail = pair(model, effort);
    } else {
      detail = c.status === 'failed' ? (str(c.error) || 'The connector could not switch.') : pair(c.desired_model, c.desired_effort);
    }
    return { status: c.status, label: meta.label, tone: meta.tone, detail: detail,
             pending: MODEL_PENDING.indexOf(c.status) !== -1,
             cancellable: c.status === 'queued' || c.status === 'pending_turn_end' };
  }

  function modelRequest(selection, options) {
    var modelOnly = !!(options && options.modelOnly);
    return {
      model: (selection && selection.model) || null,
      effort: modelOnly ? null : ((selection && selection.effort) || null),
      apply_when: 'turn_end',
    };
  }

  function searchable(q, min) { return String(q == null ? '' : q).trim().length >= (min || 1); }

  function searchPath(q, opts) {
    var o = opts || {};
    var text = String(q == null ? '' : q).trim().slice(0, 200);
    return '/api/v1/messages/search?q=' + encodeURIComponent(text)
      + (o.convId != null ? '&conversation_id=' + Number(o.convId) : '') + '&limit=' + (o.limit || 30);
  }

  function unreadRowLabel(title, unread, mentions, questions) {
    var s = title + ', ' + unread + ' unread';
    if (mentions) s += ', ' + mentions + ' mention' + (mentions === 1 ? '' : 's') + ' of you';
    if (questions) s += ', ' + questionBadgeLabel(questions);
    return s;
  }

  function teamDmsWith(convs, agentId) {
    return (convs || []).filter(function (c) {
      return c.kind === 'agent_agent' && (c.members || []).some(function (m) { return m.id === agentId; });
    }).slice().sort(byActivity);
  }

  function attachmentLimit(settings) {
    var s = settings || {};
    var server = typeof s.max_attachment_bytes === 'number' && s.max_attachment_bytes > 0 ? s.max_attachment_bytes : ATTACHMENT_CAP;
    return Math.min(server, ATTACHMENT_CAP);
  }

  function questionNotifyContent(q) {
    var rawTitle = q && q.has_title !== false && typeof q.title === 'string' ? q.title.trim() : '';
    var tag = questionTag(q);
    if (rawTitle) return { title: 'Question for you: ' + rawTitle, body: questionSubline(q), tag: tag };
    var body = (q && q.conversation_title)
      || (q && q.asker && (q.asker.display_name || q.asker.handle) ? questionAskerName(q) + ', direct message' : 'Direct message');
    return { title: 'Question for you', body: body, tag: tag };
  }

  function syncListPager(host, doc, opts) {
    if (!host) return;
    var o = opts || {};
    var ae = doc && doc.activeElement;
    var hadDir = ae && host.contains(ae) ? ae.getAttribute('data-pager-dir') : null;
    if (o.pages > 1) {
      host.replaceChildren(buildListPager(doc, o));
      host.hidden = false;
      if (hadDir) restoreListPagerFocus(host, hadDir, o.fallback);
    } else {
      host.hidden = true;
      host.replaceChildren();
      if (hadDir && o.fallback && typeof o.fallback.focus === 'function') {
        o.fallback.focus({ preventScroll: true });
      }
    }
  }

  Object.assign(LyraBoard, {
    SERVER_STATUSES: SERVER_STATUSES.slice(),
    SERVER_KINDS: SERVER_KINDS.slice(),
    modelControl: modelControl,
    pickEffort: pickEffort,
    modelSelection: modelSelection,
    modelChanged: modelChanged,
    modelStatus: modelStatus,
    modelRequest: modelRequest,
    searchable: searchable,
    searchPath: searchPath,
    unreadRowLabel: unreadRowLabel,
    teamDmsWith: teamDmsWith,
    attachmentLimit: attachmentLimit,
    questionNotifyContent: questionNotifyContent,
    syncListPager: syncListPager,
    ROLE_TIERS: ROLE_TIERS,
    textLength: textLength,
    tierLabel: tierLabel,
    senatorRoster: senatorRoster,
    senatorCandidates: senatorCandidates,
    AVATAR_UPLOAD: AVATAR_UPLOAD,
    avatarFileProblem: avatarFileProblem,
    historyKindLabel: historyKindLabel,
    timeline: timeline,
    historyButton: historyButton,
    entryPeople: entryPeople,
    peopleNames: peopleNames,
    activeWorker: activeWorker,
    handoffLine: handoffLine,
    mergeHistoryPeople: mergeHistoryPeople,
    historyTextParts: historyTextParts,
    isHumanDm: isHumanDm,
    sortByLoad: sortByLoad,
    questionsAnswered: questionsAnswered,
    filterServers: filterServers,
    serverCounts: serverCounts,
    serverErrors: serverErrors,
    newQuestionItems: newQuestionItems,
    pagerSlots: pagerSlots,
    ROSTER_ORDER_MAX: ROSTER_ORDER_MAX,
    hasCustomRosterOrder: hasCustomRosterOrder,
    commitRosterMove: commitRosterMove,
  });
})(typeof window !== 'undefined' ? window : globalThis);
