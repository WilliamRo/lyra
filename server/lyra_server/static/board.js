// Lyra board.js: pure board rules shared by app.js and the tests (no rendering, no network).
//
//   LyraBoard.quotaBars(pool)            -> remaining-quota bars per pool (or per named group when multi-group)
//   LyraBoard.convGroups(convs, opts)    -> { pinned, dm, group (project nodes), team, page, pages } for the list
//   LyraBoard.projectTree(convs, projects, opts) -> { nodes, pinned, elsewhere, suppressed }: project chats over task chats
//   LyraBoard.ownerUnread(conv)          -> unread count that may alert the owner (0 for agent-to-agent)
//   LyraBoard.teamDmsWith(convs, agentId)-> agent-to-agent DMs involving one agent, newest first
//   LyraBoard.paginate(list, page, size) -> { items, page, pages }
//   LyraBoard.attachmentRef(image)       -> "[Attachment #12: plot.png]"
//   LyraBoard.insertAtSelection(textarea, text) inserts at the caret or over the selection
//   LyraBoard.bindMiddleClick(el, fn)    -> middle-click gesture without the browser's autoscroll
//   LyraBoard.growTextarea(el, maxPx)    -> auto-grow that never collapses a hidden textarea
//   LyraBoard.attachmentLimit(settings), mbLabel(bytes), ATTACHMENT_CAP (10 MB)
//
// Wave 2 (schema v6):
//   LyraBoard.isGroup(conv)              -> project or task group chat
//   LyraBoard.groupContext(conv, projects) -> { project, task, leaderId } behind a group chat
//   LyraBoard.extractMentions(body)      -> lowercase @handles, same rule as the server
//   LyraBoard.mentionQuery(text, caret)  -> { start, end, query } while typing "@par", else null
//   LyraBoard.mentionCandidates(members, query, limit, opts) / applyMention(text, q, handle)
//   LyraBoard.agentLoad(agent) / compareAgentLoad(a, b) / sortByLoad(people, resolveAgent)
//   LyraBoard.groupRoute(body, members, leaderId) -> who a group message reaches
//   LyraBoard.deliveryBadges(deliveries) -> [{ handle, state, label, cls, title }]
//   LyraBoard.questionsAnswered(msg, msgs, ownerId) -> a later owner reply to that message exists
//   LyraBoard.filterServers(list, { text, status }), serverCounts(list), serverErrors(form)
//
// Stage 4F (windowed transcripts, message search, jumps, no Tab cycling):
//   LyraBoard.WINDOW                     -> { initial: 25, page: 30, around: 30, edge: 80, keep: 25, tail: 200 }
//   LyraBoard.windowFrom(response)       -> { hasBefore, hasAfter, oldestId, newestId, total }
//   LyraBoard.mergeMessages(a, b)        -> one ascending list by id; b's copy wins for the same id
//   LyraBoard.tailQuery(msgs) / windowQuery(msgs) -> the query that refreshes the live tail / an older window
//   LyraBoard.cacheEntry(msgs, win, view), lruGet(map, key), lruPut(map, key, value, size) -> transcript cache rules
//   LyraBoard.avatarFileProblem(file), refreshPeople(list, people) -> avatar upload guard, live name/avatar refresh
//   LyraBoard.modelCatalog / modelControl / pickEffort / modelSelection / modelStatus -> Stage 5D model selector
//   LyraBoard.earlierQuery(oldestId), laterQuery(newestId), aroundQuery(id), latestQuery()
//   LyraBoard.prependScrollTop(beforeTop, beforeHeight, afterHeight) -> keeps the reader's place
//   LyraBoard.atTop(box, edge) / atBottom(box, edge) -> scroll edges for lazy loading (80 px)
//   LyraBoard.jumpPlan(id, loadedIds, convId, knownConvId) -> 'scroll' | 'around' | 'open' | 'locate'
//   LyraBoard.searchPath(q, { convId, limit }) / searchable(q, min) / highlightParts(text, q)
//   LyraBoard.tabAction({ mentionOpen, inComposer, shift, typing, inMenu, dialogOpen, modifier, modeSwitch })
//     -> 'mention' (Tab picks the @handle), 'mode' (Task #258 R4: in the desktop composer with two or more
//     delivery modes, Tab / Shift+Tab cycles the mode), 'unread' (Tab opens the Unread quick list, Task #26:
//     plain Tab outside text fields, menus and dialogs) or 'block'; Tab never moves focus
//   LyraBoard.unreadQuickList(convs)     -> the chats for the Unread quick list (Task #26): ownerUnread > 0 (the
//     badge rule), those with unread mentions of the owner first, then the newest message first
//   LyraBoard.unreadRowLabel(title, unread, mentions) -> "Route audit, 3 unread, 1 mention of you"
//
// Stage 5E (message reactions):
//   LyraBoard.QUICK_EMOJI                -> the one quick reaction, a thumbs up
//   LyraBoard.reactionPills(reactions, viewerId) -> [{ emoji, count, mine, names, title, label }] in first-reacted order
//   LyraBoard.hasReacted(reactions, viewerId, emoji) / toggledReactions(reactions, viewer, emoji, add)
//   LyraBoard.overlayReactions(reactions, pending, viewer) -> what to show while a toggle is in flight
//   LyraBoard.rxWant(entry, desired) / rxDone(entry) -> one write in flight per (message, emoji), coalesced
//   LyraBoard.staleRead(shown, id, startedAt) / reconcileReactions(rows, shown, startedAt, opts) -> every read
//     of a message (single-message, tail, window, page, reconnect) is ordered by its start; older ones lose
//   LyraBoard.pruneShown(shown, inflight, now, keepMs) -> forget old records, never one an older read still needs
//   LyraBoard.rowStep(count, index, key) / controlStep(count, index, key) -> the thread's keyboard route
//
// Stage 5F (task timeline):
//   LyraBoard.historyKindLabel(kind)     -> "Milestone", "Status", ... (never a prototype key)
//   LyraBoard.timeline(entries)          -> [{ entry, current }] oldest first; the newest is current
//   LyraBoard.historyButton(count, title) -> { count, label } for a task card's History button
//   LyraBoard.currentWork(task)          -> { summary, at, kind } from task.current_work, or null
//   LyraBoard.entryPeople(entry)         -> { workers, poster, showPoster }: who did the work (older rows: the
//     poster) and whether "Posted by" is needed (not when the poster alone did it) (Task #21)
//   LyraBoard.peopleNames(people)        -> "Dario", "Dario and Kimi", "Dario, Kimi and Gem"
//   LyraBoard.activeWorker(task)         -> the person working on the task right now, or null
//   LyraBoard.handoffLine(entry)         -> "Handoff: Dev → QA" from the row's handoff data ("nobody" on an empty
//     side), or null when the row records none or its summary already says exactly that
//   LyraBoard.patchReactions(msgs, messageId, reactions) -> a new list with that message's reactions replaced
//   LyraBoard.canReact(conv, msg)        -> the viewer may add or remove reactions on this message
//   LyraBoard.messageRef(msg)            -> "#1033" for a message the server has stored, else null (Task #17)
//   LyraBoard.reactionPath(messageId, emoji) / reactionProbeQuery(messageId)
//
// Stage 5H / Task #175 / Task #184 (Senators and leadership charter):
//   LyraBoard.ROLE_TIERS                 -> ['senator']
//   LyraBoard.roleTag(role)              -> { cls, text } for the Consul (gold) or a Senator (neutral), else null
//   LyraBoard.tierLabel(role)            -> "Senator" ('' for anything else)
//   LyraBoard.textLength(s)              -> length in code points, as the server counts it
//   LyraBoard.senatorRoster(senators) / senatorCandidates(agents) -> the Senators block's lists
//   LyraBoard.readOnlyNote(conv)         -> why the composer is closed, or ''
(function (root) {
  'use strict';

  var ATTACHMENT_CAP = 10485760;          // 10 MB, the board's hard cap for one image
  var TEAM_PAGE_SIZE = 5;
  var GROUP_PAGE_SIZE = 10;
  var LIST_PAGE_SIZE = 10;
  var DM_PAGE_SIZE = 10;
  var GROUP_KINDS = ['project', 'task'];
  var MENTION_RE = /(^|[^A-Za-z0-9_.-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})/g;
  var SERVER_STATUSES = ['active', 'maintenance', 'offline', 'retired'];
  var SERVER_KINDS = ['server', 'pc', 'bastion', 'proxy'];
  var DELIVERY = {
    waiting: { label: 'waiting', cls: 'info' },
    unconfirmed: { label: 'unconfirmed', cls: 'warn' },
    delivered: { label: 'delivered', cls: 'ok' },
    failed: { label: 'failed', cls: 'bad' },
    cancelled: { label: 'cancelled', cls: '' },
  };
  var SHORT_RE = /(^|[^0-9])5\s*-?\s*h(?:ou)?r?s?\b|\bfive[\s-]*hours?\b|\bsession\b/i;
  var WEEK_RE = /week|7\s*-?\s*d(?:ay)?s?\b/i;

  function isShortWindow(name) { return SHORT_RE.test(String(name || '')); }

  function remainingOf(m) {
    if (!m) return null;
    if (typeof m.remaining_pct === 'number') return Math.max(0, Math.min(100, m.remaining_pct));
    if (typeof m.used_pct === 'number') return Math.max(0, Math.min(100, 100 - m.used_pct));
    return null;
  }

  function resetAt(v) {
    var n = v == null || v === '' ? 0 : isFinite(v) ? +v : Date.parse(v) / 1e3;
    return n > 0 ? n : null;
  }
  // Task #264 pace: window seconds (server's, else by name) and the % of it still to run (null: unknown or elapsed).
  function windowSec(m) {
    var n = m.name;
    return +m.win || (isShortWindow(n) ? 18e3 : /daily/i.test(n) ? 864e2 : WEEK_RE.test(n) ? 6048e2 : /month/i.test(n) ? 2592e3 : 0);
  }
  function paceOf(m, now) {
    var w = windowSec(m), left = resetAt(m.resets_at) - (now || Date.now() / 1e3);
    return w && left > 0 && left <= w * 1.05 ? Math.min(100, left / w * 100) : null;
  }
  // Under 10% left: critical. Low: 5 points behind the pace, or under 30% with no pace.
  function remClass(rem, pace) { return rem == null ? '' : rem < 10 ? 'bad' : rem < (pace == null ? 30 : pace - 5) ? 'warn' : 'ok'; }

  function shortLabel(name, isShort) {
    if (isShort) return /session/i.test(name) ? 'Session' : '5h';
    if (WEEK_RE.test(name)) return 'Week';
    var first = String(name || 'Quota').trim().split(/\s+/)[0];
    return first.length > 7 ? first.slice(0, 6) + '…' : first;
  }

  function pickWindowBars(metrics, group, stale) {
    var short = null, primary = null;
    metrics.forEach(function (m) { if (!short && isShortWindow(m.name)) short = m; });
    metrics.forEach(function (m) { if (!primary && m !== short && WEEK_RE.test(m.name)) primary = m; });
    metrics.forEach(function (m) { if (!primary && m !== short) primary = m; });
    return [primary, short].filter(Boolean).map(function (m) {
      var isShort = m === short, pace = stale ? null : paceOf(m);
      var bar = { name: m.name, label: shortLabel(m.name, isShort), remaining: m.remaining, cls: remClass(m.remaining, pace),
                  short: isShort, resets_at: m.resets_at, win: windowSec(m), pace: pace };
      if (group) bar.group = group;
      return bar;
    });
  }

  function isLocalPool(pool) { return Boolean(pool && pool.pool_kind === 'local'); }

  function providerPoolCountText(pools, activeCount, mcpCount) {
    var list = pools || [];
    var localCount = list.filter(isLocalPool).length;
    var cloudCount = list.length - localCount;
    var parts = [];
    if (cloudCount > 0 || (!localCount && !mcpCount)) {
      parts.push(cloudCount + ' account' + (cloudCount === 1 ? '' : 's'));
    }
    if (localCount > 0) {
      parts.push(localCount + ' local');
    }
    if (mcpCount) parts.push(mcpCount + ' MCP');
    return parts.join(' · ') + (mcpCount && !list.length && !activeCount ? ' · on-demand' : ', ' + activeCount + ' online');
  }

  // The pool card shows the primary (weekly, else first) window and, when present, the short window,
  // or one pair per named group when metrics span multiple model groups (e.g., Gemini + Claude/GPT).
  // Self-hosted local pools have unlimited inference and never show cloud quota bars.
  function quotaBars(pool) {
    if (isLocalPool(pool)) return [];
    var metrics = ((pool && pool.usage && pool.usage.metrics) || []).map(function (m) {
      return {
        name: String(m.name || 'Quota'),
        group: typeof m.group === 'string' ? m.group.trim() : '',
        remaining: remainingOf(m),
        resets_at: m.resets_at,
        win: m.win,
      };
    }).filter(function (m) { return m.remaining != null; });
    var order = [], byGroup = Object.create(null);
    metrics.forEach(function (m) {
      if (!m.group) return;
      if (!byGroup[m.group]) { byGroup[m.group] = []; order.push(m.group); }
      byGroup[m.group].push(m);
    });
    if (order.length < 2) return pickWindowBars(metrics, '', pool.stale);
    var out = [];
    order.slice(0, 4).forEach(function (g) {
      out = out.concat(pickWindowBars(byGroup[g], g, pool.stale));
    });
    return out;
  }

  // Single-model pools use the pool key. A multi-model report has one key per group.
  function quotaLevels(pool, keepGroups) {
    if (isLocalPool(pool)) return [];
    var metrics = pool && pool.usage && pool.usage.metrics || [];
    var groups = new Set(metrics.map(function (m) { return String(m.group || '').trim(); }).filter(Boolean));
    var levels = new Map();
    metrics.forEach(function (m) {
      var group = keepGroups || groups.size > 1 ? String(m.group || '').trim() : '';
      var rem = remainingOf(m);
      if (rem != null && (!levels.has(group) || rem < levels.get(group))) levels.set(group, rem);
    });
    return Array.from(levels, function (entry) { return { remaining: entry[1], group: entry[0] || null }; });
  }

  function quotaLowInfo(pool) {
    return quotaLevels(pool).reduce(function (low, next) {
      return !low || next.remaining < low.remaining ? next : low;
    }, null);
  }

  function lastAt(c) { return (c && c.last && c.last.created_at) || 0; }

  function byActivity(a, b) { return lastAt(b) - lastAt(a) || b.id - a.id; }

  // Agent-to-agent chatter never alerts the owner: no badge, no bold, no title count, no notice.
  function groupMentionsOnly(c, view) {
    if (!isGroup(c)) return false;
    var override = view && view.groupNotificationOverrides && view.groupNotificationOverrides[c.id];
    if (override === 'all' || override === 'mentions') return override === 'mentions';
    return !view || view.groupMentionsOnly !== false;
  }

  function agAudit(c) {
    return !!c && c.kind === 'agent_guest' && !!c.read_only && !c.read_only_reason;
  }
  function isTeam(c) { return !!c && (c.kind === 'agent_agent' || agAudit(c)); }

  function ownerUnread(c, view) {
    if (!c || isTeam(c)) return 0;
    return (groupMentionsOnly(c, view) ? c.unread_mention_count : c.unread_count) || 0;
  }

  function ownerOpenQuestions(c) { return !c || isTeam(c) ? 0 : (Number(c.open_questions) || 0); }

  function questionKey(q) { return 'q:' + q.message_id + ':' + q.card_index; }

  function questionTag(q) { return 'lyra-q-' + q.message_id + '-' + q.card_index; }

  function questionBadgeText(count) {
    var n = Number(count) || 0;
    return n > 0 ? (n === 1 ? '?' : '?' + (n > 99 ? '99+' : n)) : '';
  }

  function questionBadgeLabel(count) {
    var n = Number(count) || 0;
    return n === 1 ? '1 open question' : n + ' open questions';
  }

  function questionCountText(n) {
    var c = Math.max(1, Number(n) || 1);
    return c === 1 ? '1 question' : c + ' questions';
  }

  function questionAskerName(q) {
    return (q && q.asker && (q.asker.display_name || q.asker.handle)) || 'Agent';
  }

  function questionSubline(q) {
    var who = questionAskerName(q);
    var cnt = questionCountText(q && q.question_count);
    if (!q || q.conversation_kind === 'owner_agent' || !q.conversation_title) return who + ', direct message, ' + cnt;
    return who + ' in ' + q.conversation_title + ', ' + cnt;
  }

  function questionWaitText(ts, nowSec) {
    var s = Math.max(0, Math.round((nowSec || Date.now() / 1000) - ts));
    if (s < 60) return s + (s === 1 ? ' second' : ' seconds');
    if (s < 3600) { var m = Math.round(s / 60); return m + (m === 1 ? ' minute' : ' minutes'); }
    if (s < 86400) { var h = Math.round(s / 3600); return h + (h === 1 ? ' hour' : ' hours'); }
    var d = Math.round(s / 86400);
    return d + (d === 1 ? ' day' : ' days');
  }

  function questionRowLabel(q, nowSec) {
    var who = questionAskerName(q);
    var title = (q && (q.title || q.conversation_title)) || 'Questions';
    var cnt = questionCountText(q && q.question_count);
    var wait = q && q.created_at ? ', waiting ' + questionWaitText(q.created_at, nowSec) : '';
    return 'Question from ' + who + ': ' + title + ', ' + cnt + wait;
  }

  function questionNotifyContent(q) {
    var rawTitle = q && q.has_title !== false && typeof q.title === 'string' ? q.title.trim() : '';
    var tag = questionTag(q);
    if (rawTitle) return { title: 'Question for you: ' + rawTitle, body: questionSubline(q), tag: tag };
    var body = (q && q.conversation_title)
      || (q && q.asker && (q.asker.display_name || q.asker.handle) ? questionAskerName(q) + ', direct message' : 'Direct message');
    return { title: 'Question for you', body: body, tag: tag };
  }

  function nextNeedsKey(keys, currentKey, dir) {
    if (!Array.isArray(keys) || !keys.length) return null;
    var at = currentKey != null ? keys.indexOf(currentKey) : -1;
    if (at === -1) return currentKey == null && dir < 0 ? keys[keys.length - 1] : keys[0];
    return keys[(at + (dir < 0 ? -1 : 1) + keys.length) % keys.length];
  }

  function newQuestionItems(items, baseline) {
    if (!baseline || !Array.isArray(items)) return [];
    return items.filter(function (q) { return !baseline.has(questionKey(q)); });
  }

  function paginate(list, page, size) {
    var n = list.length;
    var per = size || TEAM_PAGE_SIZE;
    var pages = Math.max(1, Math.ceil(n / per));
    var p = Math.max(1, Math.min(pages, Math.floor(Number(page) || 1)));
    return { items: list.slice((p - 1) * per, p * per), page: p, pages: pages };
  }

  function pageForIndex(index, size) {
    var per = size || LIST_PAGE_SIZE;
    return index >= 0 ? Math.floor(index / per) + 1 : 1;
  }

  function pageRangeText(page, pageSize, total) {
    if (!total || total <= 0) return '';
    var per = pageSize || LIST_PAGE_SIZE;
    var p = Math.max(1, Math.floor(Number(page) || 1));
    var start = Math.min(total, (p - 1) * per + 1);
    var end = Math.min(total, p * per);
    return start + '\u2013' + end + ' of ' + total;
  }

  function pagerArrowSvg(doc, dir) {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = doc.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '14');
    svg.setAttribute('height', '14');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var p = doc.createElementNS(ns, 'path');
    p.setAttribute('d', dir === 'prev' ? 'M15 6l-6 6 6 6' : 'M9 6l6 6-6 6');
    p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor');
    p.setAttribute('stroke-width', '2');
    p.setAttribute('stroke-linecap', 'round');
    p.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(p);
    return svg;
  }

  function isFineDesktop(doc) {
    var w = (doc && doc.defaultView) || root;
    return !!(w && w.matchMedia && w.matchMedia('(hover: hover) and (pointer: fine)').matches);
  }

  function buildListPager(doc, opts) {
    var o = opts || {};
    var page = o.page || 1;
    var pages = o.pages || 1;
    var wrap = doc.createElement('div');
    wrap.className = 'list-pager' + (o.compact ? ' is-compact' : '');
    var range = doc.createElement('span');
    range.className = 'list-pager-range tnum';
    range.textContent = pageRangeText(page, o.pageSize || LIST_PAGE_SIZE, o.total);
    var nav = doc.createElement('span');
    nav.className = 'pager';
    nav.setAttribute('role', 'group');
    if (o.label) nav.setAttribute('aria-label', o.label);
    function mkBtn(dir, text, targetPage, disabled) {
      var btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'pager-btn';
      btn.setAttribute('data-pager-dir', dir);
      btn.setAttribute('aria-label', text);
      if (o.hoverKeys !== false && isFineDesktop(doc) && (dir === 'prev' || dir === 'next')) {
        btn.setAttribute('data-tip', dir === 'prev' ? 'Previous page (A)' : 'Next page (D)');
      }
      btn.disabled = !!disabled;
      if (o.keepFocus) {
        btn.addEventListener('pointerdown', function (ev) { ev.preventDefault(); });
      }
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (typeof o.onPage === 'function') o.onPage(targetPage, dir);
      });
      var glyph = typeof o.icon === 'function'
        ? o.icon(dir === 'prev' ? 'back' : 'chevron', 14)
        : pagerArrowSvg(doc, dir);
      if (glyph) btn.appendChild(glyph);
      return btn;
    }
    var pos = doc.createElement('span');
    pos.className = 'pager-pos tnum';
    pos.setAttribute('aria-live', 'polite');
    pos.textContent = page + '/' + pages;
    nav.appendChild(mkBtn('prev', 'Previous page', page - 1, page <= 1));
    nav.appendChild(pos);
    nav.appendChild(mkBtn('next', 'Next page', page + 1, page >= pages));
    wrap.appendChild(range);
    wrap.appendChild(nav);
    return wrap;
  }

  function restoreListPagerFocus(container, dir, fallback) {
    if (LyraBoard._hoverPaging) return;
    if (!container) {
      if (fallback && typeof fallback.focus === 'function') fallback.focus({ preventScroll: true });
      return;
    }
    var preferred = dir ? container.querySelector('.pager-btn[data-pager-dir="' + dir + '"]') : null;
    var target = (preferred && !preferred.disabled) ? preferred
      : (container.querySelector('.pager-btn:not(:disabled)') || fallback);
    if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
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

  // Keep the ends visible and the control count constant. Zero is a gap.
  function pagerSlots(page, pages) {
    if (pages <= 7) return Array.from({length: pages}, function (_, i) { return i + 1; });
    if (page <= 4) return [1, 2, 3, 4, 5, 0, pages];
    if (page >= pages - 3) return [1, 0, pages - 4, pages - 3, pages - 2, pages - 1, pages];
    return [1, 0, page - 1, page, page + 1, 0, pages];
  }

  function isGroup(c) { return !!c && GROUP_KINDS.indexOf(c.kind) !== -1; }
  function isHumanDm(c) { return !!c && c.kind === 'human_dm'; }
  function humanDmPeer(c, viewerId) {
    if (!c) return null;
    if (c.pendingTo) return c.pendingTo;
    var mem = c.members || [];
    for (var i = 0; i < mem.length; i++) {
      if (mem[i] && (viewerId == null || !sameId(mem[i].id, viewerId))) return mem[i];
    }
    return mem[0] || null;
  }

  // Pinned first; then Direct Message (owner DMs + human DMs not hidden); then project and task chats (a tree of
  // project nodes, busiest first, paged by project); then DM Between Agents, newest first, one page.
  // group / groupAll are the top-level rows; groupNodes / groupTree the same rows as tree nodes
  // { conv, project, tasks[], total, unread }, and pinnedTasks the nodes behind pinned project chats.
  function convGroups(convs, opts) {
    var o = opts || {};
    var hidden = (o.hiddenIds || []).map(String);
    var list = convs || [];
    var pinnedAll = list.filter(function (c) { return c.pinned; });
    var pinnedPaged = paginate(pinnedAll, o.pinnedPage, o.pinnedPageSize || LIST_PAGE_SIZE);
    var dmAll = list.filter(function (c) {
      return !c.pinned && (c.kind === 'owner_agent' || c.kind === 'human_dm' || (c.kind === 'agent_guest' && !agAudit(c))) && hidden.indexOf(String(c.id)) === -1;
    });
    var dmPaged = paginate(dmAll, o.dmPage, o.dmPageSize || DM_PAGE_SIZE);
    var tree = projectTree(list, o.projects, { hiddenIds: o.hiddenIds, activeId: o.activeId, view: o.view, taskPages: o.taskPages });
    var nodesPaged = paginate(tree.nodes, o.groupPage, o.groupPageSize || GROUP_PAGE_SIZE);
    var conv = function (n) { return n.conv; };
    var groupAll = tree.nodes.map(conv);
    var groupPaged = { items: nodesPaged.items.map(conv), page: nodesPaged.page, pages: nodesPaged.pages };
    var teamAll = list.filter(function (c) { return !c.pinned && isTeam(c); }).slice().sort(byActivity);
    var paged = paginate(teamAll, o.page, o.pageSize || TEAM_PAGE_SIZE);
    return { pinned: pinnedPaged.items, pinnedAll: pinnedAll, pinnedPage: pinnedPaged.page, pinnedPages: pinnedPaged.pages,
             dm: dmPaged.items, dmAll: dmAll, dmPage: dmPaged.page, dmPages: dmPaged.pages,
             group: groupPaged.items, groupAll: groupAll, groupPage: groupPaged.page,
             groupNodes: nodesPaged.items, groupTree: tree.nodes, pinnedTasks: tree.pinned, elsewhere: tree.elsewhere,
             suppressedIds: tree.suppressed,
             groupPages: groupPaged.pages, team: paged.items, teamAll: teamAll, page: paged.page, pages: paged.pages };
  }

  // --- Project & task chats as a two-level tree ---------------------------------------------------
  // Level 1: chats of active projects (hidden ones left out), busiest first, where a project's activity
  // is its own chat or its busiest active task chat. Level 2: pages of active task chats, with open
  // questions first and each set ordered by activity.
  // Chats of paused, completed or archived projects and of finished tasks leave the list (counted as
  // `elsewhere`; the Projects tab opens them). A group chat the project list does not place yet stays
  // a top-level row, so nothing disappears before the board has loaded.
  var ACTIVE_TASK = ['open', 'planning', 'in_progress', 'in_review', 'blocked'];
  var TASKS_SHOWN = 5;

  function isThread(t) { return !!(t && t.kind === 'thread'); }
  function isActiveTask(t) {
    return !!t && (isThread(t) ? t.status === 'open' : ACTIVE_TASK.indexOf(t.status) !== -1);
  }

  function preserveScroll(root, update) {
    const positions = [];
    for (let node = root; node; node = node.parentElement) {
      if (node.scrollTop || node.scrollLeft) positions.push([node, node.scrollTop, node.scrollLeft]);
    }
    try { return update(); } finally {
      positions.forEach(([node, top, left]) => {
        if (node.scrollTop !== top) node.scrollTop = top;
        if (node.scrollLeft !== left) node.scrollLeft = left;
      });
    }
  }

  function projectTree(convs, projects, opts) {
    var o = opts || {};
    var hidden = (o.hiddenIds || []).map(String);
    var isHidden = function (c) { return hidden.indexOf(String(c.id)) !== -1; };
    var activeId = o.activeId == null ? null : String(o.activeId);
    var max = o.tasksShown || TASKS_SHOWN;
    var group = (convs || []).filter(isGroup);
    var byId = {};
    group.forEach(function (c) { byId[String(c.id)] = c; });
    var placed = {};
    var nodes = [];
    var pinned = {};
    var elsewhere = 0;
    var suppressed = {};      // task chats hidden with their project: never a row, never reached by x or the switcher
    var closedThreads = {};   // closed Threads leave active Chats even when currently viewed
    var free = function (c) { return c && !c.pinned && !isHidden(c); };
    function taskPage(chats, projectId) {
      var ordered = chats.filter(c => ownerOpenQuestions(c)).concat(chats.filter(c => !ownerOpenQuestions(c)));
      var page = paginate(ordered, o.taskPages?.[projectId] || 1, max);
      return { tasks: page.items, tasksAll: ordered, total: chats.length, taskPage: page.page, taskPages: page.pages };
    }
    function listStandalone(c, project) {
      nodes.push({ conv: c, project: project, tasks: [], total: 0, unread: 0, at: lastAt(c) });
    }
    (projects || []).forEach(function (p) {
      var pc = p.conversation_id != null ? byId[String(p.conversation_id)] : null;
      if (pc) placed[pc.id] = true;
      var kids = (p.tasks || []).map(function (t) {
        var c = t.conversation_id != null ? byId[String(t.conversation_id)] : null;
        if (c) placed[c.id] = true;
        if (c && isThread(t) && t.status === 'closed') closedThreads[c.id] = true;
        return c ? { task: t, conv: c } : null;
      }).filter(Boolean);
      if (p.access === 'task' && !pc) {
        var granted = [];
        kids.forEach(function (k) {
          if (!free(k.conv)) return;
          if (!isThread(k.task) || k.task.status === 'open' || ownerOpenQuestions(k.conv)) granted.push(k.conv);
          else elsewhere++;
        });
        granted.sort(byActivity);
        if (granted.length) {
          var shared = taskPage(granted, p.id);
          nodes.push({ ...shared, project: p, conv: granted[0], taskOnly: true, at: lastAt(granted[0]) });
        }
        return;
      }
      var live = p.status === 'active';
      if (pc && isHidden(pc)) {                       // hiding a project hides its task chats with it
        kids.forEach(function (k) { if (!k.conv.pinned) suppressed[String(k.conv.id)] = true; });
        return;
      }
      if (!live || !pc) {
        // A paused or finished project, or one without a chat: its chats are reached from Projects
        // (a project without its own chat keeps its active task chats as top-level rows).
        if (!live && free(pc)) {
          if (ownerOpenQuestions(pc)) listStandalone(pc, p); else elsewhere++;
        }
        kids.forEach(function (k) {
          if (!free(k.conv)) return;
          if (ownerOpenQuestions(k.conv) || (live && isActiveTask(k.task))) {
            listStandalone(k.conv, p);
          } else elsewhere++;
        });
        return;
      }
      var active = [];
      kids.forEach(function (k) {
        if (!free(k.conv)) return;
        if (ownerOpenQuestions(k.conv) || isActiveTask(k.task)) active.push(k.conv); else elsewhere++;
      });
      active.sort(byActivity);
      var page = taskPage(active, p.id);
      var unread = active.reduce(function (n, c) { return n + ownerUnread(c, o.view); }, 0);
      var mentions = active.reduce(function (n, c) { return n + (c.unread_mention_count || 0); }, 0);
      var taskQuestions = active.reduce(function (n, c) { return n + ownerOpenQuestions(c); }, 0);
      // New messages in task chats that mention no one (Task #352: rolled up on a collapsed project like unread).
      var quiet = active.reduce(function (n, c) { return n + (ownerUnread(c, o.view) ? 0 : (c.unread_count || 0)); }, 0);
      var node = { ...page, conv: pc, project: p, unread: unread, mentions: mentions, taskQuestions: taskQuestions, quiet: quiet,
                   at: Math.max(lastAt(pc), active.length ? lastAt(active[0]) : 0) };
      if (pc.pinned) pinned[pc.id] = node; else nodes.push(node);
    });
    group.forEach(function (c) {
      if (placed[c.id] || !free(c)) return;
      nodes.push({ conv: c, project: null, tasks: [], total: 0, unread: 0, at: lastAt(c) });
    });
    // The open chat stays visible even when its project is paused or its task is done.
    var open = activeId != null ? byId[activeId] : null;
    var listed = function (id) {
      return nodes.some(function (n) { return String(n.conv.id) === id || (n.tasksAll || n.tasks).some(function (t) { return String(t.id) === id; }); })
        || Object.keys(pinned).some(function (k) { return pinned[k].tasksAll.some(function (t) { return String(t.id) === id; }); });
    };
    if (open && free(open) && !suppressed[activeId] && !listed(activeId) && !closedThreads[activeId]) {
      nodes.push({ conv: open, project: null, tasks: [], total: 0, unread: 0, at: lastAt(open), stray: true });
      elsewhere = Math.max(0, elsewhere - 1);
    }
    nodes.sort(function (a, b) { return b.at - a.at || b.conv.id - a.conv.id; });
    return { nodes: nodes, pinned: pinned, elsewhere: elsewhere, suppressed: Object.keys(suppressed) };
  }

  // The project behind a task chat (for expanding it and restoring it with its task).
  function projectOfTaskConv(convId, projects) {
    var out = null;
    (projects || []).some(function (p) {
      return (p.tasks || []).some(function (t) {
        if (t.conversation_id != null && String(t.conversation_id) === String(convId)) { out = p; return true; }
        return false;
      });
    });
    return out;
  }

  // The project and task behind a group chat, and who receives a message without an @mention:
  // the task leader (else the project manager) for task chats, the project manager for project chats.
  function groupContext(conv, projects) {
    var out = { project: null, task: null, leaderId: null };
    if (!isGroup(conv)) return out;
    (projects || []).some(function (p) {
      if (conv.kind === 'project' && (p.conversation_id === conv.id || (conv.project_id != null && p.id === conv.project_id))) {
        out.project = p;
        return true;
      }
      var t = (p.tasks || []).filter(function (x) {
        return x.conversation_id === conv.id || (conv.task_id != null && x.id === conv.task_id);
      })[0];
      if (conv.kind === 'task' && t) { out.project = p; out.task = t; return true; }
      return false;
    });
    if (out.task) {
      out.leaderId = out.task.leader_principal_id != null ? out.task.leader_principal_id
        : (out.task.leader ? out.task.leader.id : null);
    }
    if (out.leaderId == null && out.project) out.leaderId = out.project.pm_principal_id != null ? out.project.pm_principal_id : null;
    return out;
  }

  // --- @mentions -------------------------------------------------------------

  function extractMentions(body) {
    var seen = [];
    var s = String(body || '');
    if (s.indexOf('@') === -1) return seen;
    if (root.LyraMarkdown) s = root.LyraMarkdown.mentionProse(s);
    var m;
    MENTION_RE.lastIndex = 0;
    while ((m = MENTION_RE.exec(s)) !== null) {
      var handle = m[2].toLowerCase();
      if (seen.indexOf(handle) === -1) seen.push(handle);
    }
    return seen;
  }

  // While the caret sits right after "@" plus a partial handle: the range to replace and the query.
  function mentionQuery(text, caret) {
    var s = String(text || '');
    var end = typeof caret === 'number' ? caret : s.length;
    var before = s.slice(0, end);
    var m = /(^|[^A-Za-z0-9_.-])@([A-Za-z0-9_-]{0,32})$/.exec(before);
    if (!m) return null;
    var start = before.length - m[2].length - 1;
    var tail = /^[A-Za-z0-9_-]*/.exec(s.slice(end))[0];      // a caret inside a handle replaces all of it
    return { start: start, end: end + tail.length, query: m[2].toLowerCase() };
  }

  var MENTION_MAX = 50;
  var NEUTRAL_LOAD = { rank: 0, waiting: 0, activeTasks: 0 };

  function agentLoad(agent) {
    if (!agent || agent.kind === 'owner' || agent.kind === 'guest' || (agent.kind && agent.kind !== 'agent')) return null;
    var p = agent.presence || {};
    if (!agent.presence && typeof agent.online !== 'boolean' &&
        typeof agent.waiting !== 'number' && typeof agent.active_tasks !== 'number') return null;
    var online = typeof agent.online === 'boolean' ? agent.online : Boolean(p.online);
    var held = Boolean(agent.hold);
    var eff = agent.effective_status || p.effective_status || (online ? 'idle' : 'offline');
    var waiting = Number(agent.waiting) || 0;
    var activeTasks = Number(agent.active_tasks) || 0;
    var idle = online && !held && eff === 'idle';
    var rank = idle ? 0 : (online && !held ? 1 : 2);
    var status = held ? 'held' : (online ? eff : (eff === 'detached' ? 'detached' : 'offline'));
    return {
      online: online,
      held: held,
      status: status,
      waiting: waiting,
      activeTasks: activeTasks,
      hot: waiting >= 3 || activeTasks >= 3,
      rank: rank,
    };
  }

  function compareAgentLoad(a, b) {
    var la = agentLoad(a) || NEUTRAL_LOAD;
    var lb = agentLoad(b) || NEUTRAL_LOAD;
    return la.rank - lb.rank || la.waiting - lb.waiting || la.activeTasks - lb.activeTasks;
  }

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

  function mentionCandidates(members, query, limit, opts) {
    var q = String(query || '').toLowerCase();
    var byId = opts && typeof opts.agentById === 'function' ? opts.agentById : null;
    var selfId = opts && opts.selfId != null ? opts.selfId : null;
    var resolve = byId ? function (p) { return (p.kind && p.kind !== 'agent') ? p : (byId(p.id) || p); } : null;
    function scoreList(list) {
      var scored = [];
      (list || []).forEach(function (p, i) {
        if (!p || (selfId != null && sameId(p.id, selfId))) return;
        var handle = String(p.handle || '').toLowerCase();
        var name = String(p.display_name || '').toLowerCase();
        if (!handle) return;
        var score = !q ? 1 : handle.indexOf(q) === 0 ? 4 : name.indexOf(q) === 0 ? 3
          : name.split(/\s+/).some(function (w) { return w.indexOf(q) === 0; }) ? 2 : handle.indexOf(q) !== -1 ? 1 : 0;
        if (score) scored.push({ p: p, s: score, i: i });
      });
      return scored;
    }
    var agentScored = scoreList(members).sort(function (a, b) {
      var diff = b.s - a.s;
      if (diff) return diff;
      if (resolve) {
        var loadDiff = compareAgentLoad(resolve(a.p), resolve(b.p));
        if (loadDiff) return loadDiff;
      }
      return String(a.p.handle).localeCompare(String(b.p.handle)) || a.i - b.i;
    });
    var humanScored = scoreList(opts && opts.humans).sort(function (a, b) {
      var diff = b.s - a.s;
      if (diff) return diff;
      return byName(a.p, b.p) || a.i - b.i;
    });
    // Agents appear first sorted by load, followed by permitted human members with role pills.
    return agentScored.concat(humanScored).slice(0, limit || MENTION_MAX).map(function (x) { return x.p; });
  }

  // Replaces the typed "@par" with "@parsa " and puts the caret after the space.
  function applyMention(text, q, handle) {
    var s = String(text || '');
    var next = s.slice(q.end);
    var insert = '@' + handle + (/^\s/.test(next) ? '' : ' ');
    return { text: s.slice(0, q.start) + insert + next, caret: q.start + insert.length };
  }

  // Mirrors messaging._resolve_group_targets for an owner/guest message: mentioned admitted agent
  // members, mentioned visible human members, else the sender of the replied-to message, else the leader.
  // kind: 'mentions' | 'human_mentions' | 'leader' | 'none'.
  function groupRoute(body, members, leaderId, replyToHandle, humans) {
    var agents = (members || []).filter(function (m) {
      return m.kind === 'agent' && (m.status == null || m.status === 'admitted');
    });
    var byHandle = Object.create(null);
    agents.forEach(function (a) { if (a.handle) byHandle[String(a.handle).toLowerCase()] = a; });
    var humanByHandle = Object.create(null);
    (humans || []).forEach(function (h) {
      if (h && h.handle) humanByHandle[String(h.handle).toLowerCase()] = h;
    });
    var mentions = extractMentions(body);
    var targets = [];
    var humanTargets = [];
    var unknown = [];
    mentions.forEach(function (h) {
      var a = byHandle[h];
      if (a) {
        if (targets.indexOf(a) === -1) targets.push(a);
        return;
      }
      var hm = humanByHandle[h];
      if (hm) {
        if (humanTargets.indexOf(hm) === -1) humanTargets.push(hm);
        return;
      }
      if (unknown.indexOf(h) === -1) unknown.push(h);
    });
    var leader = agents.filter(function (a) { return a.id === leaderId; })[0] || null;
    if (mentions.length) {
      var kind = targets.length ? 'mentions' : (humanTargets.length ? 'human_mentions' : 'none');
      return { kind: kind, targets: targets, humanTargets: humanTargets, unknown: unknown, leader: leader };
    }
    if (replyToHandle) {
      var rt = byHandle[String(replyToHandle).toLowerCase()];
      if (rt) return { kind: 'mentions', targets: [rt], humanTargets: [], unknown: [], leader: leader, viaReply: true };
    }
    return { kind: leader ? 'leader' : 'none', targets: leader ? [leader] : [], humanTargets: [], unknown: [], leader: leader };
  }

  function deliveryBadges(deliveries) {
    return (deliveries || []).map(function (d) {
      var meta = DELIVERY[d.state] || { label: String(d.state || 'unknown'), cls: '' };
      var who = d.display_name || d.handle || 'agent';
      var why = d.state_reason ? ': ' + d.state_reason : '';
      return { handle: d.handle || String(d.recipient_id), state: d.state, label: meta.label, cls: meta.cls,
               title: who + ' ' + meta.label + why + (d.attempts > 1 ? ' (' + d.attempts + ' attempts)' : '') };
    });
  }

  // Server excerpts are raw Markdown: a question card's JSON or "**" would leak into one-line
  // previews (reply quotes, conversation rows, notifications). "Questions: <title>" stands in for a card.
  function plainExcerpt(text) {
    var s = String(text == null ? '' : text);
    s = s.replace(/```lyra-questions[\s\S]*?(?:```|$)/gi, function (block) {
      var m = /"title"\s*:\s*"((?:[^"\\]|\\.){1,80})"/.exec(block);
      return ' [Questions' + (m ? ': ' + m[1].replace(/\\(.)/g, '$1') : '') + '] ';
    });
    s = s.replace(/```(?:l(?:y(?:r(?:a(?:-(?:q(?:u(?:e(?:s(?:t(?:i(?:o(?:n)?)?)?)?)?)?)?)?)?)?)?)?)?(?:…|\.{3})?\s*$/i, '');
    s = s.replace(/\*\*|__|~~/g, '').replace(/^\s*#{1,6}\s+/gm, '').replace(/^\s*>\s?(\[![a-z]+\]\s*)?/gim, '')
      .replace(/^\s*(?:[-*+]|\d{1,3}[.)])\s+/gm, '');
    return s.replace(/\s+/g, ' ').trim();
  }

  // Cards without an audience are for the owner. Guest policies arrive normalized by the Markdown parser.
  function canAnswerQuestions(spec, person, ownerId) {
    if (!person) return false;
    if (person.kind === 'owner' || person.role === 'admin' || (ownerId != null && person.id === ownerId)) return true;
    if (person.kind !== 'guest' && person.role !== 'guest') return false;
    var policy = spec && spec.can_answer;
    if (policy === 'guests' || policy === 'all') return true;
    if (!Array.isArray(policy) || typeof person.handle !== 'string') return false;
    return policy.every(function (v) { return typeof v === 'string' && /^@?[a-z0-9][a-z0-9_-]{0,31}$/i.test(v); })
      && policy.some(function (v) { return v.replace(/^@/, '').toLowerCase() === person.handle.toLowerCase(); });
  }

  function firstQuestionReply(msg, msgs, ownerId, spec, readAnswers, cardIndex, legacyCutoff) {
    if (!msg || msg.id == null) return null;
    var first = null;
    var candidates = msgs || [];
    var known = msg.question_replies && msg.question_replies[cardIndex];
    if (known && known.state !== 'cancelled') candidates = [known];
    candidates.forEach(function (reply) {
      if (!reply || reply.state === 'cancelled' || !reply.reply_to || reply.reply_to.id !== msg.id || reply.id <= msg.id) return;
      if (cardIndex != null && reply.closed_card_indices && reply.closed_card_indices.indexOf(cardIndex) < 0) return;
      if (first && reply.id >= first.reply.id) return;
      if (!canAnswerQuestions(spec, reply.sender, ownerId)) return;
      var shown = spec && readAnswers(spec, reply.body, reply.id, legacyCutoff);
      if (!spec || shown) first = { reply: reply, shown: shown };
    });
    return first;
  }

  function questionsAnswered(msg, msgs, ownerId, spec, readAnswers) {
    return !!firstQuestionReply(msg, msgs, ownerId, spec, readAnswers);
  }

  // --- Stage 4F: windowed transcripts ---------------------------------------------
  //
  // A thread holds one contiguous window of its history. It opens on the newest 25 messages, grows
  // upward 30 at a time near the top, can be replaced by a window around one message (a jump), and
  // grows downward near the bottom until it reaches the live tail again.

  var WINDOW = { initial: 25, page: 30, around: 30, edge: 80, keep: 25, tail: 200 };

  function idOf(m) { return m && m.id != null ? m.id : null; }

  function windowFrom(r) {
    var o = r || {};
    var msgs = o.messages || [];
    var first = msgs.length ? idOf(msgs[0]) : null;
    var last = msgs.length ? idOf(msgs[msgs.length - 1]) : null;
    return {
      hasBefore: !!o.has_more_before, hasAfter: !!o.has_more_after,
      oldestId: o.oldest_id != null ? o.oldest_id : first,
      newestId: o.newest_id != null ? o.newest_id : last,
      total: typeof o.total_count === 'number' ? o.total_count : null,
    };
  }

  function mergeMessages(current, incoming) {
    var byId = {};
    var keys = [];
    [current || [], incoming || []].forEach(function (list) {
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

  function loadedIds(msgs) {
    return (msgs || []).map(idOf).filter(function (id) { return id != null; });
  }

  // At the live tail: re-read the last `keep` loaded messages (receipts, progress and deliveries
  // change there) plus everything newer, without touching older pages the reader loaded.
  function tailQuery(msgs, opts) {
    var o = opts || {};
    var keep = o.keep || WINDOW.keep;
    var ids = loadedIds(msgs);
    if (!ids.length) return latestQuery();
    var i = Math.max(0, ids.length - keep);
    var anchor = i > 0 ? ids[i - 1] : ids[0] - 1;
    return 'after=' + anchor + '&limit=' + (o.limit || WINDOW.tail);
  }

  // --- transcript cache: the live tails of recently open conversations (memory only) --------------
  // A warm open puts the reader back where they left: at the bottom of the newest 25, or, when they had
  // scrolled up, on the same message at the same offset (the loaded window around it is kept).
  var CACHE = { size: 8, keep: WINDOW.initial, margin: 10, max: 100 };

  // What a conversation leaves behind when it is closed. view: { anchorId, offset, atBottom } from the
  // thread (the top visible message and its offset from the top of the scroller).
  //   at the bottom of the live tail -> the newest 25, atBottom
  //   scrolled up -> from 10 before the anchor (at least the newest 25 when the anchor is among them),
  //                  up to 100 messages; an older window when the anchor is far from the tail
  // An older window without a usable anchor, and unsent entries, are never cached.
  function cacheEntry(msgs, win, view) {
    var w = win || {};
    var v = view || {};
    var list = (msgs || []).filter(function (m) { return m && m.id != null && !m.local; });
    if (!list.length) return null;
    var total = typeof w.total === 'number' ? w.total : null;
    var at = -1;
    if (v.anchorId != null) {
      for (var i = 0; i < list.length; i++) { if (String(list[i].id) === String(v.anchorId)) { at = i; break; } }
    }
    if (!w.hasAfter && (v.atBottom !== false || at === -1)) {
      var tail = list.slice(-CACHE.keep);
      return { msgs: tail, hasBefore: !!w.hasBefore || tail.length < list.length, hasAfter: false, total: total,
               atBottom: true, anchorId: null, offset: 0 };
    }
    if (at === -1) return null;
    var start = Math.max(0, at - CACHE.margin);
    if (!w.hasAfter) start = Math.min(start, Math.max(0, list.length - CACHE.keep));
    var end = Math.min(list.length, start + CACHE.max);
    return { msgs: list.slice(start, end), hasBefore: !!w.hasBefore || start > 0, hasAfter: !!w.hasAfter || end < list.length,
             total: total, atBottom: false, anchorId: list[at].id, offset: typeof v.offset === 'number' ? v.offset : 0 };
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

  // The latest name and avatar of each person (a Map id -> principal) copied into references that were
  // loaded earlier: message senders and recipients, member lists. Returns how many references changed.
  var PERSON_FIELDS = ['display_name', 'avatar', 'handle', 'role'];
  function refreshPerson(ref, people) {
    if (!ref || ref.id == null || !people || !people.has(ref.id)) return 0;
    var p = people.get(ref.id);
    var changed = 0;
    PERSON_FIELDS.forEach(function (k) {
      if (!(k in p)) return;
      if (JSON.stringify(ref[k] == null ? null : ref[k]) !== JSON.stringify(p[k] == null ? null : p[k])) {
        ref[k] = p[k];
        changed = 1;
      }
    });
    return changed;
  }

  function refreshPeople(list, people) {
    var n = 0;
    (list || []).forEach(function (item) {
      if (!item) return;
      if (item.sender || item.recipient) {                        // a message
        n += refreshPerson(item.sender, people) + refreshPerson(item.recipient, people);
      } else n += refreshPerson(item, people);                    // a member
    });
    return n;
  }

  // --- Stage 5D: per-agent model and effort, strictly from the connector's model_catalog ------------
  // Nothing here knows a model name: every choice comes from agent.presence.model_catalog, and a
  // missing or malformed catalog means no choices at all (never a fallback list).
  var MODEL_PENDING = ['queued', 'pending_turn_end', 'applying'];
  var MODEL_STATUS = {
    queued: { label: 'Queued', tone: 'info' },
    pending_turn_end: { label: 'Pending after current turn', tone: 'info' },
    applying: { label: 'Applying…', tone: 'info' },
    applied: { label: 'Confirmed', tone: 'ok' },
    failed: { label: 'Failed', tone: 'bad' },
    cancelled: { label: 'Cancelled', tone: '' },
  };

  function str(v) { return typeof v === 'string' && v.trim() ? v.trim() : null; }

  // The catalog as reported, cleaned: models need an id; efforts are unique non-empty strings.
  function modelCatalog(agent) {
    var c = agent && agent.presence && agent.presence.model_catalog;
    if (!c || typeof c !== 'object' || !Array.isArray(c.models)) return null;
    var seen = {};
    var models = c.models.map(function (m) {
      var id = m && str(m.id);
      if (!id || seen[id]) return null;
      seen[id] = true;
      var efforts = [];
      (Array.isArray(m.efforts) ? m.efforts : []).forEach(function (e) {
        var v = str(e);
        if (v && efforts.indexOf(v) === -1) efforts.push(v);
      });
      var def = str(m.default_effort);
      return { id: id, label: str(m.label) || id, efforts: efforts, default_effort: def && efforts.indexOf(def) !== -1 ? def : null,
               description: str(m.description) };
    }).filter(Boolean);
    return { hot_switch: c.hot_switch === true, source: str(c.source), updated_at: typeof c.updated_at === 'number' ? c.updated_at : null,
             models: models };
  }

  // Whether the controls can act, and the honest reason when they cannot.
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

  function findModel(cat, key) {
    if (!cat || key == null) return null;
    var k = String(key).toLowerCase();
    return cat.models.filter(function (m) { return m.id === key; })[0] || cat.models.filter(function (m) { return m.id.toLowerCase() === k; })[0]
      || cat.models.filter(function (m) { return m.label.toLowerCase() === k; })[0] || null;
  }


  // The effort to show for a model: the wanted one if the model supports it, else its default, else
  // its first non-Off effort (so a model-only switch never silently turns thinking off), else its
  // first; null when the model has no effort options.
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

  // Use the first catalog match from the draft, pending request, runtime report or applied request.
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

  // The agent's actual baseline model and effort, keeping an explicitly confirmed null effort
  // distinct from the suggested default shown in the Effort selector so Apply stays enabled.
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

  // True when the chosen model or effort differs from the agent's current baseline.
  function modelChanged(agent, draft) {
    var base = modelBaseline(agent);
    if (!base.model) return false;
    var sel = modelSelection(agent, draft);
    return sel.model !== base.model || sel.effort !== base.effort;
  }

  // The status line for a model change request (null when there is none).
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

  function modelPending(agent) {
    var c = agent && agent.model_config;
    return !!(c && MODEL_PENDING.indexOf(c.status) !== -1);
  }

  // The body for PUT /api/v1/admin/principals/<id>/model-config.
  // A model-only change omits effort (null) so the server and connector distinguish a model-only
  // fallback from an explicit effort request.
  function modelRequest(selection, options) {
    var modelOnly = !!(options && options.modelOnly);
    return {
      model: (selection && selection.model) || null,
      effort: modelOnly ? null : ((selection && selection.effort) || null),
      apply_when: 'turn_end',
    };
  }

  // --- Stage 5G: is the soft keyboard covering the page (iOS Safari)? ------------------------------
  // True only on a coarse-pointer device, at 1x zoom, when the visual viewport is well below the layout
  // height: iOS keeps the layout viewport at full height while the keyboard is open. Android Chrome
  // (resizes-content) shrinks both together, and pinch zoom shrinks the visual viewport at scale > 1.
  // With a field focused, a hardware keyboard (iPad, Bluetooth) shows only the 45 to 70 px shortcut bar:
  // a shortfall of 40 px or more counts then, too (review: Claude, Task #13).
  var KEYBOARD_RATIO = 0.85;
  var KEYBOARD_BAR = 40;
  function keyboardOpen(v) {
    var o = v || {};
    if (!o.coarse || !(o.vvHeight > 0) || !(o.innerHeight > 0)) return false;
    if (Math.abs((o.scale || 1) - 1) >= 0.01) return false;
    if (o.focused && o.innerHeight - o.vvHeight >= KEYBOARD_BAR) return true;
    return o.vvHeight < o.innerHeight * KEYBOARD_RATIO;
  }

  // The whole keyboard layout in one pure step (zoom, rotation; focused: a text field has focus, so a
  // hardware keyboard's shortcut bar counts). innerH is the live window height and baseH the current
  // layout height (documentElement.clientHeight); the larger of the two is the reference. Safari's
  // toolbar moves innerHeight and the visual viewport together, and Android resizes both, so neither
  // ever reads as a keyboard. vvH and vvTop are the visual viewport. Returns { kb, appH, appTop }.
  function viewportState(v) {
    var o = v || {};
    var base = Math.max(o.innerH || 0, o.baseH || 0);
    var kb = keyboardOpen({ coarse: !!o.touch, scale: o.scale, vvHeight: o.vvH, innerHeight: base, focused: !!o.focused });
    return kb ? { kb: true, appH: Math.round(o.vvH), appTop: Math.max(0, Math.round(o.vvTop || 0)) }
              : { kb: false, appH: null, appTop: null };
  }

  // How much of a chat fits above a short keyboard (a phone in landscape, QA on Task #13): 'full' keeps
  // the header; 'compact' (under 260 px) a one-line header and a one-line textarea; 'minimal' (under
  // 190 px) drops the chat header so the composer, and its Send, always fit.
  var KB_COMPACT = 260;
  var KB_MINIMAL = 190;
  function keyboardFit(appH) {
    if (!(appH > 0)) return 'full';
    return appH < KB_MINIMAL ? 'minimal' : appH < KB_COMPACT ? 'compact' : 'full';
  }

  // --- Stage 5H / Task #175 / Task #184: Senators and unified Senator Memory -----------------------
  var ROLE_TIERS = ['senator'];
  var ROLE_LABELS = { senator: 'Senator' };

  function isTier(role) { return typeof role === 'string' && Object.prototype.hasOwnProperty.call(ROLE_LABELS, role); }
  function tierLabel(role) { return isTier(role) ? ROLE_LABELS[role] : ''; }

  // The civic pill beside an agent's name. The Consul keeps its gold and shows only "Consul" (it also
  // holds Senator standing, which the Senators block says); a Senator gets the neutral pill.
  function roleTag(role) {
    if (role === 'consul') return { cls: 'consul', text: 'Consul' };
    if (role === 'senator') return { cls: 'senator', text: 'Senator' };
    return null;
  }

  // Code points, like Python's len(): an emoji counts once, not as two UTF-16 units.
  function textLength(s) { return Array.from(String(s == null ? '' : s)).length; }

  function byName(a, b) {
    var x = String(a.display_name || a.handle || '').toLowerCase();
    var y = String(b.display_name || b.handle || '').toLowerCase();
    return x < y ? -1 : x > y ? 1 : (a.id || 0) - (b.id || 0);
  }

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

  function readOnlyNote(conv, viewerId) {
    if (!conv) return '';
    if (isTeam(conv)) return (conv.kind === 'agent_guest' ? 'Agent-to-guest' : 'Agent-to-agent') + ' conversation: read-only for the owner.';
    if ((conv.kind === 'human_dm' || conv.kind === 'agent_guest') && conv.read_only) {
      var peer = conv.read_only_reason === 'guest_dm_one_way'
        ? (conv.members || []).find(function (m) { return m && m.kind === 'agent'; }) || humanDmPeer(conv, viewerId)
        : humanDmPeer(conv, viewerId);
      var name = (peer && (peer.display_name || peer.handle)) || 'this person';
      if (conv.read_only_reason === 'guest_dm_one_way') return 'Only ' + name + ' can write here.';
      if (conv.read_only_reason === 'no_shared_scope') return 'You no longer share a project with ' + name + '.';
      if (conv.read_only_reason === 'recipient_inactive') return name + "'s account is inactive. History is preserved.";
      return 'Read only: you can no longer message ' + name + '.';
    }
    if (conv.read_only) return 'Read only: you are not a member of this conversation.';
    return '';
  }

  // A Map used as an LRU: reading an entry makes it the newest; putting past the size drops the oldest.
  function lruGet(map, key) {
    if (!map || !map.has(key)) return null;
    var v = map.get(key);
    map.delete(key);
    map.set(key, v);
    return v;
  }

  function lruPut(map, key, value, size) {
    if (!map) return map;
    map.delete(key);
    if (value == null) return map;
    map.set(key, value);
    var max = size || CACHE.size;
    while (map.size > max) map.delete(map.keys().next().value);
    return map;
  }

  // Viewing an older window: refresh exactly the loaded ids (before = newest + 1).
  function windowQuery(msgs) {
    var ids = loadedIds(msgs);
    if (!ids.length) return latestQuery();
    return 'before=' + (ids[ids.length - 1] + 1) + '&limit=' + Math.min(500, ids.length);
  }

  function latestQuery() { return 'limit=' + WINDOW.initial; }
  function earlierQuery(oldestId) { return 'before=' + oldestId + '&limit=' + WINDOW.page; }
  function laterQuery(newestId) { return 'after=' + newestId + '&limit=' + WINDOW.page; }
  function aroundQuery(id) { return 'around=' + id + '&limit=' + WINDOW.around; }

  // After older messages are prepended, the same message stays under the reader.
  function prependScrollTop(beforeTop, beforeHeight, afterHeight) {
    return Math.max(0, beforeTop + (afterHeight - beforeHeight));
  }

  function atTop(box, edge) { return !!box && box.scrollTop <= (edge == null ? WINDOW.edge : edge); }
  function atBottom(box, edge) {
    return !!box && box.scrollHeight - box.scrollTop - box.clientHeight <= (edge == null ? WINDOW.edge : edge);
  }

  // How to reach a message: scroll to it when it is loaded, load a window around it in this
  // conversation, open the conversation it lives in, or ask the server where it is first.
  function jumpPlan(id, ids, convId, knownConvId) {
    if (knownConvId != null && convId != null && knownConvId !== convId) return 'open';
    if ((ids || []).indexOf(id) !== -1) return 'scroll';
    if (knownConvId != null) return convId != null && knownConvId === convId ? 'around' : 'open';
    return 'locate';
  }

  // --- Stage 4F: message search ---------------------------------------------------

  function searchable(q, min) { return String(q == null ? '' : q).trim().length >= (min || 1); }

  function searchPath(q, opts) {
    var o = opts || {};
    var text = String(q == null ? '' : q).trim().slice(0, 200);
    return '/api/v1/messages/search?q=' + encodeURIComponent(text)
      + (o.convId != null ? '&conversation_id=' + Number(o.convId) : '') + '&limit=' + (o.limit || 30);
  }

  // Snippet runs with case-insensitive matches marked. "#123" also matches the bare "123".
  function highlightParts(text, query) {
    var s = String(text == null ? '' : text);
    var q = String(query == null ? '' : query).trim();
    if (/^#\d+$/.test(q) && s.toLowerCase().indexOf(q.toLowerCase()) === -1) q = q.slice(1);
    if (!q) return s ? [{ text: s, hit: false }] : [];
    var low = s.toLowerCase();
    var ql = q.toLowerCase();
    var out = [];
    var at = 0;
    var i;
    while (out.length < 60 && (i = low.indexOf(ql, at)) !== -1) {
      if (i > at) out.push({ text: s.slice(at, i), hit: false });
      out.push({ text: s.slice(i, i + ql.length), hit: true });
      at = i + ql.length;
    }
    if (at < s.length) out.push({ text: s.slice(at), hit: false });
    return out;
  }

  // --- Stage 4F: keyboard -----------------------------------------------------------

  // Tab never moves focus on the board (owner rule). The one exception is the open @mention
  // list in the composer, where Tab picks the highlighted handle.
  function tabAction(opts) {
    var o = opts || {};
    if (o.mentionOpen && o.inComposer && !o.shift) return 'mention';
    if (o.inComposer && o.modeSwitch && !o.mentionOpen && !o.modifier) return 'mode';
    if (!o.shift && !o.typing && !o.inComposer && !o.inMenu && !o.dialogOpen && !o.modifier) return 'unread';
    return 'block';
  }

  // --- Unread quick list (Task #26) ----------------------------------------------

  function unreadQuickList(convs, view) {
    return (convs || []).filter(function (c) { return ownerUnread(c, view) > 0; }).sort(function (a, b) {
      var ma = (a.unread_mention_count || 0) > 0 ? 1 : 0;
      var mb = (b.unread_mention_count || 0) > 0 ? 1 : 0;
      return (mb - ma) || byActivity(a, b);           // mentions of the owner first, then the newest message
    });
  }

  function unreadRowLabel(title, unread, mentions, questions) {
    var s = title + ', ' + unread + ' unread';
    if (mentions) s += ', ' + mentions + ' mention' + (mentions === 1 ? '' : 's') + ' of you';
    if (questions) s += ', ' + questionBadgeLabel(questions);
    return s;
  }

  // --- reactions (Stage 5E) ------------------------------------------------------

  var QUICK_EMOJI = '👍';       // thumbs up

  function sameId(a, b) { return a != null && b != null && String(a) === String(b); }

  // One pill per emoji, in the order the emoji was first used; the viewer's own reaction marks the pill.
  // The server sends one row per (reactor, emoji): { emoji, by, by_name }.
  function reactionPills(reactions, viewerId) {
    var order = [];
    var by = new Map();                   // never a plain object: an "emoji" may be "__proto__" or "constructor"
    (reactions || []).forEach(function (r) {
      if (!r || !r.emoji) return;
      var p = by.get(r.emoji);
      if (!p) { p = { emoji: r.emoji, count: 0, mine: false, names: [], ids: new Map() }; by.set(r.emoji, p); order.push(p); }
      var key = String(r.by);
      if (p.ids.has(key)) return;         // one vote per person
      p.ids.set(key, true);
      p.count += 1;
      if (sameId(r.by, viewerId)) p.mine = true;
      p.names.push(sameId(r.by, viewerId) ? 'You' : (r.by_name || 'Someone'));
    });
    return order.map(function (p) {
      var who = p.names.join(', ');
      return { emoji: p.emoji, count: p.count, mine: p.mine, names: p.names.slice(),
        title: p.emoji + ' ' + who,
        label: p.emoji + ' ' + p.count + (p.count === 1 ? ' reaction' : ' reactions') + ', from ' + who +
          (p.mine ? '. Press to remove yours' : '. Press to add yours') };
    });
  }

  function hasReacted(reactions, viewerId, emoji) {
    return (reactions || []).some(function (r) { return r && r.emoji === emoji && sameId(r.by, viewerId); });
  }

  // The optimistic list after the viewer adds or removes one emoji; viewer is { id, display_name }.
  function toggledReactions(reactions, viewer, emoji, add) {
    var vid = viewer && viewer.id;
    var rest = (reactions || []).filter(function (r) { return !(r && r.emoji === emoji && sameId(r.by, vid)); });
    if (add) rest.push({ emoji: emoji, by: vid, by_name: (viewer && viewer.display_name) || 'You' });
    return rest;
  }

  // pending is a Map (or a plain object) of emoji -> true (adding) or false (removing) for toggles that
  // are not yet confirmed by an authoritative read.
  function overlayReactions(reactions, pending, viewer) {
    var out = (reactions || []).slice();
    if (!pending) return out;
    if (typeof pending.forEach === 'function' && typeof pending.get === 'function') {
      pending.forEach(function (want, e) { out = toggledReactions(out, viewer, e, !!want); });
    } else {
      Object.keys(pending).forEach(function (e) { out = toggledReactions(out, viewer, e, !!pending[e]); });
    }
    return out;
  }

  // Writes for one (message, emoji): at most one request in flight, coalesced to the latest wish.
  //   rxWant(entry, desired) -> { entry, send }: send is the boolean to PUT (true) or DELETE (false) now,
  //     or null when a request is already in flight (its follow-up is decided by rxDone)
  //   rxDone(entry)          -> { entry, send }: after the in-flight request settles (answered or failed),
  //     one follow-up when the wish changed meanwhile, else send null (the key is settled)
  function rxWant(entry, desired) {
    var e = entry ? { desired: entry.desired, sent: entry.sent } : { desired: desired, sent: null };
    e.desired = !!desired;
    if (e.sent === null) { e.sent = e.desired; return { entry: e, send: e.desired }; }
    return { entry: e, send: null };
  }

  function rxDone(entry) {
    var e = { desired: !!entry.desired, sent: entry.sent };
    if (e.sent !== null && e.desired !== e.sent) { e.sent = e.desired; return { entry: e, send: e.desired }; }
    e.sent = null;
    return { entry: e, send: null };
  }

  // Reads of one message are ordered by when they started, whichever kind they are (a single-message
  // re-read, or a tail, window, page or reconnect read). shown maps message id -> { at, reactions }: the
  // start and the list of the newest read already shown for it.
  //   staleRead(shown, id, startedAt) -> true when a newer read of that message already landed
  //   reconcileReactions(rows, shown, startedAt, opts) -> the rows a read installs: a row whose message was
  //     shown from a newer read keeps that list; every other row becomes the record (unless opts.record is
  //     false: a cached paint only takes newer records). Copy on write; rows the read did not install
  //     must never be passed (an older page must not roll back rows it did not return).
  function staleRead(shown, id, startedAt) {
    var seen = shown ? shown.get(id) : undefined;
    return !!seen && seen.at > startedAt;
  }

  function reconcileReactions(rows, shown, startedAt, opts) {
    var record = !(opts && opts.record === false);
    var out = rows;
    (rows || []).forEach(function (m, i) {
      if (!m || m.id == null) return;
      var seen = shown.get(m.id);
      if (seen && seen.at > startedAt) {
        if (out === rows) out = rows.slice();
        var copy = {};
        Object.keys(m).forEach(function (k) { copy[k] = m[k]; });
        copy.reactions = seen.reactions.slice();
        out[i] = copy;
      } else if (record) {
        shown.set(m.id, { at: startedAt, reactions: (m.reactions || []).slice() });
      }
    });
    return out;
  }

  // Records may be forgotten after keepMs, but never while a read that started before them is still
  // out (inflight: Map start -> count): that read is ordered against them when it lands.
  function pruneShown(shown, inflight, now, keepMs) {
    var oldest = Infinity;
    if (inflight) inflight.forEach(function (n, at) { if (n > 0 && at < oldest) oldest = at; });
    shown.forEach(function (rec, id) {
      if (now - rec.at > keepMs && rec.at < oldest) shown.delete(id);
    });
    return shown;
  }

  // Keyboard route through a thread (no Tab, section 8): rows of messages, and the controls inside one.
  //   rowStep(count, index, key)     -> a row index, 'composer' (Down past the last row, Escape) or null
  //   controlStep(count, index, key) -> a control index, 'row' (Left past the first, Escape) or null
  function rowStep(count, index, key) {
    if (!count) return key === 'Escape' ? 'composer' : null;
    if (key === 'ArrowUp') return Math.max(0, index - 1);
    if (key === 'ArrowDown') return index + 1 < count ? index + 1 : 'composer';
    if (key === 'Home') return 0;
    if (key === 'End') return count - 1;
    if (key === 'Escape') return 'composer';
    return null;
  }

  function controlStep(count, index, key) {
    if (key === 'Escape') return 'row';
    if (!count) return null;
    if (key === 'ArrowRight') return Math.min(count - 1, index + 1);
    if (key === 'ArrowLeft') return index > 0 ? index - 1 : 'row';
    if (key === 'Home') return 0;
    if (key === 'End') return count - 1;
    return null;
  }

  function patchReactions(msgs, messageId, reactions) {
    var hit = false;
    var out = (msgs || []).map(function (m) {
      if (!m || !sameId(m.id, messageId)) return m;
      hit = true;
      var copy = {};
      Object.keys(m).forEach(function (k) { copy[k] = m[k]; });
      copy.reactions = (reactions || []).slice();
      return copy;
    });
    return hit ? out : msgs;
  }

  // The owner reads agent-to-agent threads but is not a member, so the server refuses (403 read_only).
  function canReact(conv, msg) {
    return !!(conv && msg && !conv.read_only && conv.kind !== 'agent_agent' && msg.id != null && !msg.local);
  }

  // The id a message is referred to by ("#1033", the same form as #id chips in bodies). A message that is
  // still sending, failed to send or was never stored has no id to show.
  function messageRef(msg) {
    if (!msg || msg.local || msg.id == null) return null;
    var n = Number(msg.id);
    return Number.isInteger(n) && n > 0 ? '#' + n : null;
  }

  function reactionPath(messageId, emoji) {
    return '/api/v1/messages/' + encodeURIComponent(String(messageId)) + '/reactions/' + encodeURIComponent(emoji);
  }

  // Re-reads exactly one message (the SSE "reaction" event names it but carries no list).
  function reactionProbeQuery(messageId) { return 'after=' + (Number(messageId) - 1) + '&limit=1'; }

  // --- task timeline (Stage 5F) ------------------------------------------------------

  var HISTORY_KIND_LABELS = new Map([['created', 'Created'], ['status', 'Status'], ['blocked', 'Blocked'],
    ['assignees', 'Assignees'], ['handoff', 'Handoff'], ['milestone', 'Milestone'], ['note', 'Note']]);

  function historyKindLabel(kind) { return HISTORY_KIND_LABELS.get(kind) || 'Update'; }

  function byId(a, b) { return (Number(a.id) || 0) - (Number(b.id) || 0); }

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

  function currentWork(task) {
    var cw = task && task.current_work;
    if (!cw || typeof cw.summary !== 'string' || !cw.summary.trim()) return null;
    return { summary: cw.summary.trim(), at: cw.created_at || null, kind: cw.kind || null };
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

  // --- Senate servers ----------------------------------------------------------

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

  function teamDmsWith(convs, agentId) {
    return (convs || []).filter(function (c) {
      return c.kind === 'agent_agent' && (c.members || []).some(function (m) { return m.id === agentId; });
    }).slice().sort(byActivity);
  }

  function attachmentRef(image, fallbackName) {
    var name = String((image && image.filename) || fallbackName || 'image').replace(/[\[\]\r\n]+/g, ' ').trim();
    return '[Attachment #' + Number(image && image.id) + ': ' + name + ']';
  }

  // Inserts at the caret (or replaces the selection), then puts the caret after the inserted text.
  function insertAtSelection(el, text) {
    var v = el.value;
    var start = typeof el.selectionStart === 'number' ? el.selectionStart : v.length;
    var end = typeof el.selectionEnd === 'number' ? el.selectionEnd : start;
    el.value = v.slice(0, start) + text + v.slice(end);
    var caret = start + text.length;
    el.focus();
    el.setSelectionRange(caret, caret);
    return caret;
  }

  // Middle button: suppress the autoscroll cursor on press, act on auxclick.
  function bindMiddleClick(el, fn) {
    el.addEventListener('mousedown', function (ev) { if (ev.button === 1) ev.preventDefault(); });
    el.addEventListener('auxclick', function (ev) {
      if (ev.button !== 1) return;
      ev.preventDefault();
      fn(ev);
    });
    return el;
  }

  // A hidden textarea reports scrollHeight 0; measuring it would collapse a grown draft to one line.
  function growTextarea(el, maxPx, minPx) {
    if (!el || el.offsetParent === null) return false;
    var min = minPx || 40;
    el.style.height = 'auto';
    var next = Math.min(Math.max(el.scrollHeight, min), maxPx);
    el.style.height = next + 'px';
    el.style.overflowY = el.scrollHeight > next ? 'auto' : 'hidden';
    return true;
  }

  function attachmentLimit(settings) {
    var s = settings || {};
    var server = typeof s.max_attachment_bytes === 'number' && s.max_attachment_bytes > 0 ? s.max_attachment_bytes : ATTACHMENT_CAP;
    return Math.min(server, ATTACHMENT_CAP);
  }

  function mbLabel(bytes) {
    var mb = bytes / 1048576;
    return (mb >= 10 || Math.round(mb) === mb ? String(Math.round(mb)) : mb.toFixed(1)) + ' MB';
  }

  function shortTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    if (d.toDateString() === new Date().toDateString()) {
      return new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit' }).format(d);
    }
    return new Intl.DateTimeFormat([], { month: 'short', day: 'numeric' }).format(d);
  }

  function favoriteKey(kind, id) { return kind + ':' + id; }

  function favoriteRows(items, filter) {
    return items.filter(function (f) { return filter === 'all' || f.item_type === filter; })
      .sort(function (a, b) { return b.created_at - a.created_at || a.item_type.localeCompare(b.item_type) || a.item_id - b.item_id; });
  }

  var ROSTER_ORDER_MAX = 500;
  function sanitizeRosterOrder(raw) {
    var fn = root.LyraStore && root.LyraStore.sanitizeRosterOrder;
    return fn ? fn(raw) : { version: 1, agents: [], hosts: [], providers: [], pools: {} };
  }
  function hasCustomRosterOrder(o) {
    var pools = (o = o || {}).pools || {};
    return !!(o.agents?.length || o.hosts?.length || o.providers?.length
      || Object.values(pools).some(function (a) { return a && a.length; }));
  }
  function isSameRosterOrder(a, b) { return JSON.stringify(sanitizeRosterOrder(a)) === JSON.stringify(sanitizeRosterOrder(b)); }
  function cmpName(a, b) { return a.toLowerCase().localeCompare(b.toLowerCase()) || a.localeCompare(b); }
  function compareAgentFallback(a, b) {
    return cmpName(String(a && a.display_name || ''), String(b && b.display_name || '')) || (Number(a && a.id) - Number(b && b.id));
  }
  function compareHostFallback(a, b) {
    return cmpName(String(a && (a.display_name || a.host) || ''), String(b && (b.display_name || b.host) || ''))
      || String(a && a.host || '').localeCompare(String(b && b.host || ''));
  }
  function comparePoolFallback(a, b, indexMap) {
    var ai = indexMap && indexMap.has(a.id) ? indexMap.get(a.id) : Infinity;
    var bi = indexMap && indexMap.has(b.id) ? indexMap.get(b.id) : Infinity;
    return (ai - bi) || (Number(a && a.id) - Number(b && b.id));
  }
  function sortWithOrder(items, customKeys, keyFn, fallbackCmp) {
    var rank = new Map();
    (customKeys || []).forEach(function (k, i) { if (!rank.has(String(k))) rank.set(String(k), i); });
    return (items || []).map(function (item, idx) { return { item: item, idx: idx, key: String(keyFn(item)) }; })
      .sort(function (a, b) {
        var ra = rank.has(a.key) ? rank.get(a.key) : Infinity;
        var rb = rank.has(b.key) ? rank.get(b.key) : Infinity;
        return ra !== rb ? ra - rb : ((fallbackCmp && fallbackCmp(a.item, b.item)) || (a.idx - b.idx));
      }).map(function (e) { return e.item; });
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

  var LyraBoard = {
    shortTime: shortTime,
    favoriteKey: favoriteKey,
    favoriteRows: favoriteRows,
    version: '1.5.0',
    ATTACHMENT_CAP: ATTACHMENT_CAP,
    WINDOW: WINDOW,
    windowFrom: windowFrom,
    mergeMessages: mergeMessages,
    tailQuery: tailQuery,
    CACHE: CACHE,
    keyboardOpen: keyboardOpen,
    viewportState: viewportState,
    keyboardFit: keyboardFit,
    ROLE_TIERS: ROLE_TIERS,
    textLength: textLength,
    roleTag: roleTag,
    tierLabel: tierLabel,
    isAgentGuestAudit: agAudit,
    isTeam: isTeam,
    senatorRoster: senatorRoster,
    senatorCandidates: senatorCandidates,
    readOnlyNote: readOnlyNote,
    MODEL_PENDING: MODEL_PENDING,
    modelCatalog: modelCatalog,
    findModel: findModel,
    modelControl: modelControl,
    pickEffort: pickEffort,
    modelSelection: modelSelection,
    modelChanged: modelChanged,
    modelStatus: modelStatus,
    modelPending: modelPending,
    modelRequest: modelRequest,
    AVATAR_UPLOAD: AVATAR_UPLOAD,
    avatarFileProblem: avatarFileProblem,
    refreshPeople: refreshPeople,
    cacheEntry: cacheEntry,
    lruGet: lruGet,
    lruPut: lruPut,
    windowQuery: windowQuery,
    latestQuery: latestQuery,
    earlierQuery: earlierQuery,
    laterQuery: laterQuery,
    aroundQuery: aroundQuery,
    prependScrollTop: prependScrollTop,
    atTop: atTop,
    atBottom: atBottom,
    jumpPlan: jumpPlan,
    searchable: searchable,
    searchPath: searchPath,
    highlightParts: highlightParts,
    tabAction: tabAction,
    unreadQuickList: unreadQuickList,
    unreadRowLabel: unreadRowLabel,
    QUICK_EMOJI: QUICK_EMOJI,
    historyKindLabel: historyKindLabel,
    timeline: timeline,
    historyButton: historyButton,
    currentWork: currentWork,
    entryPeople: entryPeople,
    peopleNames: peopleNames,
    activeWorker: activeWorker,
    handoffLine: handoffLine,
    mergeHistoryPeople: mergeHistoryPeople,
    historyTextParts: historyTextParts,
    reactionPills: reactionPills,
    hasReacted: hasReacted,
    toggledReactions: toggledReactions,
    overlayReactions: overlayReactions,
    rxWant: rxWant,
    rxDone: rxDone,
    staleRead: staleRead,
    reconcileReactions: reconcileReactions,
    pruneShown: pruneShown,
    rowStep: rowStep,
    controlStep: controlStep,
    patchReactions: patchReactions,
    canReact: canReact,
    messageRef: messageRef,
    reactionPath: reactionPath,
    reactionProbeQuery: reactionProbeQuery,
    TEAM_PAGE_SIZE: TEAM_PAGE_SIZE,
    GROUP_PAGE_SIZE: GROUP_PAGE_SIZE,
    LIST_PAGE_SIZE: LIST_PAGE_SIZE,
    DM_PAGE_SIZE: DM_PAGE_SIZE,
    SERVER_STATUSES: SERVER_STATUSES.slice(),
    SERVER_KINDS: SERVER_KINDS.slice(),
    isGroup: isGroup,
    isHumanDm: isHumanDm,
    humanDmPeer: humanDmPeer,
    groupContext: groupContext,
    extractMentions: extractMentions,
    mentionQuery: mentionQuery,
    mentionCandidates: mentionCandidates,
    agentLoad: agentLoad,
    compareAgentLoad: compareAgentLoad,
    sortByLoad: sortByLoad,
    applyMention: applyMention,
    groupRoute: groupRoute,
    deliveryBadges: deliveryBadges,
    plainExcerpt: plainExcerpt,
    canAnswerQuestions: canAnswerQuestions,
    firstQuestionReply: firstQuestionReply,
    questionsAnswered: questionsAnswered,
    filterServers: filterServers,
    serverCounts: serverCounts,
    serverErrors: serverErrors,
    isLocalPool: isLocalPool,
    providerPoolCountText: providerPoolCountText,
    isShortWindow: isShortWindow,
    remainingOf: remainingOf,
    remClass: remClass,
    resetAt: resetAt,
    windowSec: windowSec,
    paceOf: paceOf,
    quotaBars: quotaBars,
    quotaLowInfo: quotaLowInfo,
    quotaLevels: quotaLevels,
    ownerUnread: ownerUnread,
    groupMentionsOnly: groupMentionsOnly,
    ownerOpenQuestions: ownerOpenQuestions,
    questionKey: questionKey,
    questionTag: questionTag,
    questionBadgeText: questionBadgeText,
    questionBadgeLabel: questionBadgeLabel,
    questionSubline: questionSubline,
    questionWaitText: questionWaitText,
    questionRowLabel: questionRowLabel,
    questionNotifyContent: questionNotifyContent,
    canManageHooks: (role) => ['admin', 'owner', 'consul'].includes(role),
    nextNeedsKey: nextNeedsKey,
    newQuestionItems: newQuestionItems,
    paginate: paginate,
    pageForIndex: pageForIndex,
    pageRangeText: pageRangeText,
    buildListPager: buildListPager,
    restoreListPagerFocus: restoreListPagerFocus,
    syncListPager: syncListPager,
    pagerSlots: pagerSlots,
    convGroups: convGroups,
    projectTree: projectTree,
    preserveScroll: preserveScroll,
    projectOfTaskConv: projectOfTaskConv,
    isThread: isThread,
    isActiveTask: isActiveTask,
    ACTIVE_TASK: ACTIVE_TASK,
    TASKS_SHOWN: TASKS_SHOWN,
    teamDmsWith: teamDmsWith,
    attachmentRef: attachmentRef,
    insertAtSelection: insertAtSelection,
    bindMiddleClick: bindMiddleClick,
    growTextarea: growTextarea,
    attachmentLimit: attachmentLimit,
    mbLabel: mbLabel,
    ROSTER_ORDER_MAX: ROSTER_ORDER_MAX,
    sanitizeRosterOrder: sanitizeRosterOrder,
    hasCustomRosterOrder: hasCustomRosterOrder,
    isSameRosterOrder: isSameRosterOrder,
    compareAgentFallback: compareAgentFallback,
    compareHostFallback: compareHostFallback,
    comparePoolFallback: comparePoolFallback,
    sortWithOrder: sortWithOrder,
    commitRosterMove: commitRosterMove,
    _hoverPaging: false,
  };
  root.LyraBoard = LyraBoard;
})(typeof window !== 'undefined' ? window : globalThis);
