// Lyra board.js: pure board rules shared by app.js and the tests (no rendering, no network).
//
//   LyraBoard.quotaBars(pool)            -> up to two remaining-quota bars: primary (weekly) and short (5 h / session)
//   LyraBoard.convGroups(convs, opts)    -> { pinned, dm, team, page, pages } for the conversation list
//   LyraBoard.ownerUnread(conv)          -> unread count that may alert the owner (0 for agent-to-agent)
//   LyraBoard.teamDmsWith(convs, agentId)-> agent-to-agent DMs involving one agent, newest first
//   LyraBoard.paginate(list, page, size) -> { items, page, pages }
//   LyraBoard.attachmentRef(image)       -> "[Attachment #12: plot.png]"
//   LyraBoard.insertAtSelection(textarea, text) inserts at the caret or over the selection
//   LyraBoard.bindMiddleClick(el, fn)    -> middle-click gesture without the browser's autoscroll
//   LyraBoard.growTextarea(el, maxPx)    -> auto-grow that never collapses a hidden textarea
//   LyraBoard.attachmentLimit(settings), mbLabel(bytes), ATTACHMENT_CAP (10 MB)
(function (root) {
  'use strict';

  var ATTACHMENT_CAP = 10485760;          // 10 MB, the board's hard cap for one image
  var TEAM_PAGE_SIZE = 5;
  var SHORT_RE = /(^|[^0-9])5\s*-?\s*h(?:ou)?r?s?\b|\bfive[\s-]*hours?\b|\bsession\b/i;
  var WEEK_RE = /week|7\s*-?\s*d(?:ay)?s?\b/i;

  function isShortWindow(name) { return SHORT_RE.test(String(name || '')); }

  function remainingOf(m) {
    if (!m) return null;
    if (typeof m.remaining_pct === 'number') return Math.max(0, Math.min(100, m.remaining_pct));
    if (typeof m.used_pct === 'number') return Math.max(0, Math.min(100, 100 - m.used_pct));
    return null;
  }

  // Remaining quota: under 10% critical, under 30% low, otherwise fine.
  function remClass(rem) { return rem == null ? '' : rem < 10 ? 'bad' : rem < 30 ? 'warn' : 'ok'; }

  function shortLabel(name, isShort) {
    if (isShort) return /session/i.test(name) ? 'Session' : '5h';
    if (WEEK_RE.test(name)) return 'Week';
    var first = String(name || 'Quota').trim().split(/\s+/)[0];
    return first.length > 7 ? first.slice(0, 6) + '…' : first;
  }

  // The pool card shows the primary (weekly, else first) window and, when present, the short window.
  function quotaBars(pool) {
    var metrics = ((pool && pool.usage && pool.usage.metrics) || []).map(function (m) {
      return { name: String(m.name || 'Quota'), remaining: remainingOf(m), resets_at: m.resets_at };
    }).filter(function (m) { return m.remaining != null; });
    var short = null, primary = null;
    metrics.forEach(function (m) { if (!short && isShortWindow(m.name)) short = m; });
    metrics.forEach(function (m) { if (!primary && m !== short && WEEK_RE.test(m.name)) primary = m; });
    metrics.forEach(function (m) { if (!primary && m !== short) primary = m; });
    return [primary, short].filter(Boolean).map(function (m) {
      var isShort = m === short;
      return { name: m.name, label: shortLabel(m.name, isShort), remaining: m.remaining, cls: remClass(m.remaining),
               short: isShort, resets_at: m.resets_at };
    });
  }

  function lastAt(c) { return (c && c.last && c.last.created_at) || 0; }

  function byActivity(a, b) { return lastAt(b) - lastAt(a) || b.id - a.id; }

  // Agent-to-agent chatter never alerts the owner: no badge, no bold, no title count, no notice.
  function ownerUnread(c) { return !c || c.kind === 'agent_agent' ? 0 : (c.unread_count || 0); }

  function paginate(list, page, size) {
    var n = list.length;
    var per = size || TEAM_PAGE_SIZE;
    var pages = Math.max(1, Math.ceil(n / per));
    var p = Math.max(1, Math.min(pages, Math.floor(Number(page) || 1)));
    return { items: list.slice((p - 1) * per, p * per), page: p, pages: pages };
  }

  // Pinned first; then Direct Message (owner DMs not hidden); then DM Between Agents, newest first, one page.
  function convGroups(convs, opts) {
    var o = opts || {};
    var hidden = (o.hiddenIds || []).map(String);
    var list = convs || [];
    var pinned = list.filter(function (c) { return c.pinned; });
    var dm = list.filter(function (c) {
      return !c.pinned && c.kind === 'owner_agent' && hidden.indexOf(String(c.id)) === -1;
    });
    var teamAll = list.filter(function (c) { return !c.pinned && c.kind === 'agent_agent'; }).slice().sort(byActivity);
    var paged = paginate(teamAll, o.page, o.pageSize || TEAM_PAGE_SIZE);
    return { pinned: pinned, dm: dm, team: paged.items, teamAll: teamAll, page: paged.page, pages: paged.pages };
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

  root.LyraBoard = {
    version: '1.0.0',
    ATTACHMENT_CAP: ATTACHMENT_CAP,
    TEAM_PAGE_SIZE: TEAM_PAGE_SIZE,
    isShortWindow: isShortWindow,
    remainingOf: remainingOf,
    remClass: remClass,
    quotaBars: quotaBars,
    ownerUnread: ownerUnread,
    paginate: paginate,
    convGroups: convGroups,
    teamDmsWith: teamDmsWith,
    attachmentRef: attachmentRef,
    insertAtSelection: insertAtSelection,
    bindMiddleClick: bindMiddleClick,
    growTextarea: growTextarea,
    attachmentLimit: attachmentLimit,
    mbLabel: mbLabel,
  };
})(typeof window !== 'undefined' ? window : globalThis);
