// Lyra lifecycle.js v3: compact delivery receipts under the owner's messages, and the live
// agent-side bubble (thinking, working, input required) shown at the bottom of a thread.
(function (root) {
  'use strict';

  var PHASES = ['thinking', 'working', 'input_required'];
  var BULLET_STATES = ['done', 'active', 'pending'];
  var MAX_VISIBLE = 6;
  var FRESH = ['working', 'needs_input'];     // presence states backed by live activity telemetry
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var MODE_KEY = 'lyra.liveProgressMode';
  var memMode = 'detail';
  var COARSE_TEXT_RE = /^(?:Ran a command|Read a file|Edited a file|Deleted a file|Moved a file|Used a tool|Searched files|Searched the web|Fetched a page|Plan|Thinking|Permission denied)(?: \(failed\))?(?: \u00d7[1-9][0-9]{0,5})?$/;
  var COUNT_SUFFIX_RE = / \u00d7([1-9][0-9]{0,5})$/;
  var FAILED_SUFFIX_RE = / \(failed\)$/;
  var IMAGE_RE = /\.(?:png|jpe?g|gif|webp|svg|bmp|heic|avif|tiff?)$/i;
  // Some providers title a step with its kind alone ("File ...", "Read …"). It names nothing (Task #257).
  var PLACEHOLDER_RE = /^(?:file|read|image|view|edit|write|tool)(?:\s*(?:\.{3}|\u2026|<outside workspace>))?$/i;
  var WM = typeof WeakMap === 'function' ? WeakMap : null;
  var LIVE_STATE = WM && new WM(), FULL_META = WM && new WM(), POP_BOOT = WM && new WM();

  function clipTxt(s, n) { return s.length > n ? s.slice(0, n - 1).replace(/\s+$/, '') + '\u2026' : s; }
  function cleanFull(raw, inline) {
    if (typeof raw !== 'string') return '';
    var s = clipTxt(raw.replace(/\r\n?/g, '\n').replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g, ''), 2000);
    return s.trim() && s !== inline ? s : '';
  }
  function cleanSummary(raw) {
    if (typeof raw !== 'string') return '';
    var s = raw.replace(/[\r\n\t]+/g, ' ').replace(/[\x00-\x1f\x7f-\x9f]/g, '').replace(/\s+/g, ' ').trim();
    return s ? clipTxt(s, 240) : '';
  }

  function normalizeMode(mode) {
    return mode === 'summary' ? 'summary' : 'detail';
  }

  function getProgressMode() {
    try {
      var ls = root.localStorage;
      if (ls && typeof ls.getItem === 'function') {
        var stored = ls.getItem(MODE_KEY);
        if (stored === 'summary' || stored === 'detail') memMode = stored;
        return stored === 'summary' ? 'summary' : 'detail';
      }
    } catch (_) {}
    return memMode;
  }

  function setProgressMode(mode) {
    var next = normalizeMode(mode);
    memMode = next;
    try {
      var ls = root.localStorage;
      if (ls && typeof ls.setItem === 'function') ls.setItem(MODE_KEY, next);
    } catch (_) {}
    return next;
  }

  function cleanProgress(p) {
    if (!p || typeof p !== 'object' || PHASES.indexOf(p.phase) === -1) return null;
    var bullets = Array.isArray(p.bullets) ? p.bullets.slice(0, 50) : [];
    return {
      phase: p.phase,
      summary: typeof p.summary === 'string' ? p.summary.slice(0, 240) : '',
      bullets: bullets.filter(function (b) { return b && typeof b.text === 'string' && b.text.trim(); })
        .map(function (b) {
          var st = b.status || b.state;                    // the server sends `state`
          var text = b.text.slice(0, 200);
          var bullet = { text: text, status: BULLET_STATES.indexOf(st) !== -1 ? st : 'pending' };
          if (typeof b.tag === 'string' && /^[A-Za-z0-9._+-]{1,32}$/.test(b.tag)) bullet.tag = b.tag;
          var sm = cleanSummary(b.summary);
          if (sm) bullet.summary = sm;
          var ft = cleanFull(b.full_text, text);
          if (ft) bullet.full_text = ft;
          return bullet;
        }),
      updated_at: typeof p.updated_at === 'number' ? p.updated_at : null,
      stale: p.stale === true,
    };
  }

  function replied(msg, msgs) {
    if (!msg || msg.id == null || !Array.isArray(msgs)) return false;
    var to = msg.recipient && msg.recipient.id;
    var from = msg.sender && msg.sender.id;
    if (to != null && to !== from && Array.isArray(msg.reactions)) {
      for (var r = 0; r < msg.reactions.length; r++) {
        if (msg.reactions[r] && msg.reactions[r].by === to) return true;
      }
    }
    for (var i = 0; i < msgs.length; i++) {
      var m = msgs[i];
      if (!m || m.id === msg.id) continue;
      if (m.reply_to && m.reply_to.id === msg.id) return true;
      var replyTarget = m.reply_to && typeof m.reply_to.id === 'number' ? m.reply_to.id : null;
      if (replyTarget !== null && replyTarget < msg.id) continue;
      if (to != null && m.sender && m.sender.id === to && m.id > msg.id &&
          m.conversation_id === msg.conversation_id) return true;
    }
    return false;
  }

  function minutes(sec) {
    var m = Math.max(1, Math.round(sec / 60));
    return m < 60 ? m + ' min' : Math.round(m / 60) + ' h';
  }

  function clock(sec) {
    var s = Math.max(0, Math.floor(sec || 0));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var r = s % 60;
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    return h ? h + ':' + pad(m) + ':' + pad(r) : m + ':' + pad(r);
  }

  function receipt(msg, ctx) {
    var m = msg || {};
    var c = ctx || {};
    if (m.local === 'sending') return { kind: 'sending', checks: 0, label: 'Sending…', tone: 'muted', actions: [] };
    if (m.local === 'send_failed') {
      return { kind: 'send_failed', checks: 0, label: 'Not sent: ' + (m.local_error || 'network error'), tone: 'bad',
               actions: ['retrySend', 'discard'] };
    }
    switch (m.state) {
      case 'waiting': {
        if (c.isMcp) return { kind: 'server', checks: 1, label: 'Unread', tone: 'muted', actions: ['cancel'] };
        var q = typeof m.queue_position === 'number' && m.queue_position > 1 ? m.queue_position : null;
        return { kind: 'server', checks: 1, label: 'Server' + (q ? ', #' + q + ' in queue' : ''), tone: 'muted',
                 actions: ['cancel'] };
      }
      case 'unconfirmed':
        return { kind: 'unconfirmed', checks: 1, label: 'Delivery unconfirmed', tone: 'warn', actions: ['retry', 'details'] };
      case 'failed':
        return { kind: 'failed', checks: 0, label: 'Failed: ' + (m.state_reason || 'delivery failed'), tone: 'bad',
                 actions: ['details'] };
      case 'cancelled':
        return { kind: 'cancelled', checks: 0, label: 'Cancelled', tone: 'muted', actions: ['details'] };
      case 'delivered':
        return { kind: c.replied ? 'replied' : 'read', checks: 2, label: c.isMcp ? 'Read' : 'Agent read', tone: 'ok', actions: ['details'] };
      default:
        return { kind: 'server', checks: 1, label: 'Server', tone: 'muted', actions: [] };
    }
  }

  function node(doc, tag, cls, text, attrs) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    if (attrs) for (var k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }

  function checks(doc, count) {
    var svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'rc-checks');
    svg.setAttribute('viewBox', count === 2 ? '0 0 22 14' : '0 0 16 14');
    svg.setAttribute('width', count === 2 ? '18' : '13');
    svg.setAttribute('height', '12');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var paths = count === 2 ? ['M1.5 7.5l3.5 3.5 7.5-8', 'M9 11l7.5-8', 'M7.6 9.6l1.4 1.4'] : ['M2 7.5l3.5 3.5 8-8.5'];
    paths.forEach(function (d) {
      var p = doc.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', d);
      p.setAttribute('fill', 'none');
      p.setAttribute('stroke', 'currentColor');
      p.setAttribute('stroke-width', '1.8');
      p.setAttribute('stroke-linecap', 'round');
      p.setAttribute('stroke-linejoin', 'round');
      svg.appendChild(p);
    });
    return svg;
  }

  function button(doc, cls, text, fn, msg) {
    var b = node(doc, 'button', cls, text);
    b.type = 'button';
    b.addEventListener('click', function (ev) { ev.stopPropagation(); fn(msg, b); });
    return b;
  }

  var ACTIONS = {
    cancel: ['onCancel', 'Cancel', 'rc-btn ctl-face is-compact'],
    retry: ['onRetryDelivery', 'Retry', 'rc-btn ctl-face is-compact'],
    retrySend: ['onRetrySend', 'Retry', 'rc-btn ctl-face is-compact'],
    discard: ['onDiscard', 'Discard', 'rc-btn rc-quiet ctl-face is-compact'],
    details: ['onDetails', 'Details', 'rc-btn rc-quiet ctl-face is-compact'],
  };

  function updateReceipt(el, msg, ctx, handlers) {
    var doc = el.ownerDocument;
    var h = handlers || {};
    var info = receipt(msg, ctx);
    while (el.firstChild) el.removeChild(el.firstChild);
    el.className = 'receipt is-' + info.kind + ' tone-' + info.tone;
    el.setAttribute('data-kind', info.kind);
    var status = node(doc, 'span', 'rc-status');      // historical receipts are not live regions
    if (info.kind === 'sending') status.appendChild(node(doc, 'span', 'rc-spinner'));
    else if (info.checks) status.appendChild(checks(doc, info.checks));
    status.appendChild(node(doc, 'span', 'rc-label', info.label));
    el.appendChild(status);
    info.actions.forEach(function (a) {
      var spec = ACTIONS[a];
      if (spec && h[spec[0]]) el.appendChild(button(doc, spec[2], spec[1], h[spec[0]], msg));
    });
    return info;
  }

  function renderReceipt(msg, ctx, handlers) {
    var doc = (ctx && ctx.document) || root.document;
    var el = doc.createElement('div');
    updateReceipt(el, msg, ctx, handlers);
    return el;
  }

  function live(msg, ctx) {
    var m = msg || {};
    var c = ctx || {};
    if (m.local || m.state !== 'delivered' || c.replied) return null;
    var prog = cleanProgress(m.progress);
    if (!prog) return null;
    if (c.agentStatus === 'idle' && prog.phase !== 'input_required') return null;
    var now = typeof c.now === 'number' ? c.now : Date.now() / 1000;
    var since = typeof m.delivered_at === 'number' ? m.delivered_at : (prog.updated_at || now);
    var stalled = c.agentStatus === 'stalled';
    var fresh = FRESH.indexOf(c.agentStatus) !== -1;
    var stale = stalled || c.agentStatus === 'stale' || (prog.stale && !fresh);
    var staleSec = typeof c.staleSec === 'number' && c.staleSec > 0 ? c.staleSec : 120;
    var label;
    if (prog.phase === 'input_required') label = 'Needs your input' + (prog.summary ? ': ' + prog.summary : '');
    else if (prog.phase === 'working') label = prog.summary || 'Working';
    else label = prog.summary || 'Thinking';
    if (stale && prog.phase !== 'input_required') {
      var quiet = prog.updated_at != null ? ' for ' + minutes(now - prog.updated_at) : '';
      label = (stalled ? 'Stalled, no activity' : 'No update') + quiet + ': ' + label;
    }
    return { phase: prog.phase, label: label, stale: stale, stalled: stalled, bullets: prog.bullets,
             since: since, elapsed: Math.max(0, now - since), updatedAt: prog.updated_at, staleSec: staleSec,
             note: !stale && prog.phase !== 'input_required' ? quietNote(prog.updated_at, now, staleSec) : '' };
  }

  function quietNote(updatedAt, now, staleSec) {
    if (typeof updatedAt !== 'number' || !isFinite(updatedAt)) return '';
    var limit = typeof staleSec === 'number' && staleSec > 0 ? staleSec : 120;
    var t = typeof now === 'number' ? now : Date.now() / 1000;
    return t - updatedAt > limit ? 'Last update ' + minutes(t - updatedAt) + ' ago' : '';
  }

  function visibleWindow(bullets, maxVisible) {
    var cap = typeof maxVisible === 'number' && maxVisible > 0 ? Math.floor(maxVisible) : MAX_VISIBLE;
    if (bullets.length <= cap) return { start: 0, end: bullets.length };
    var active = bullets.findIndex(function (b) { return b.status === 'active'; });
    if (active === -1) active = bullets.findIndex(function (b) { return b.status === 'pending'; });
    if (active === -1) active = bullets.length - 1;
    var start = Math.max(0, Math.min(active - 2, bullets.length - cap));
    return { start: start, end: start + cap };
  }

  function hasRichBullets(bullets) {
    if (!Array.isArray(bullets) || !bullets.length) return false;
    for (var i = 0; i < bullets.length; i++) {
      var b = bullets[i];
      if (!b) continue;
      if (b.tag || b.summary || b.full_text || !COARSE_TEXT_RE.test(b.text)) return true;
    }
    return false;
  }

  function basenameFromPath(raw, takeLast) {
    var parts = String(raw || '').split(/\s*\u2192\s*/).map(function (s) { return s.trim(); }).filter(Boolean);
    if (!parts.length) return '';
    var seg = takeLast ? parts[parts.length - 1] : parts[0];
    if (!seg || /^(?:Read|Edited|Deleted|Moved) a file$/i.test(seg) ||
        seg.charAt(0) === '<' || seg === '\u2026' || seg.indexOf('://') !== -1) return '';
    var base;
    if (seg.indexOf('/') !== -1 || seg.indexOf('\\') !== -1) {
      var trimmed = seg.replace(/[/\\]+$/, '');
      var idx = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
      base = idx >= 0 ? trimmed.slice(idx + 1) : trimmed;
    } else {
      if (/\s/.test(seg)) return '';
      base = seg;
    }
    if (!base || base === '.' || base === '..' || base === '\u2026') return '';
    return base.length > 64 ? base.slice(0, 63) + '\u2026' : base;
  }

  function placeholder(s) { return PLACEHOLDER_RE.test(String(s || '').trim()); }

  // The file a read step touched: its own text, or the first line of the full path only the Owner receives.
  function readName(core, b) {
    var name = basenameFromPath(core, false);
    if (!name && b && typeof b.full_text === 'string') name = basenameFromPath(b.full_text.split('\n', 1)[0].trim(), false);
    return name;
  }

  function summarizeBullet(b) {
    var raw = String((b && b.text) || '').trim();
    var core = raw;
    var count = 1;
    var failed = false;
    for (var pass = 0; pass < 2; pass++) {
      var cm = COUNT_SUFFIX_RE.exec(core);
      if (cm) { count = Number(cm[1]) || 1; core = core.slice(0, cm.index).trim(); }
      if (FAILED_SUFFIX_RE.test(core)) { failed = true; core = core.slice(0, -9).trim(); }
    }
    var sm = b && cleanSummary(b.summary);
    if (sm && placeholder(sm)) sm = '';
    var tag = b && b.tag;
    var text;
    if (/^Permission denied\b/i.test(core)) {
      text = 'Permission denied';
    } else if (sm) {
      text = sm;
    } else if (tag === 'read') {
      var rb = readName(core, b);
      text = !rb ? 'Read a file' : !IMAGE_RE.test(rb) ? 'Read ' + rb :
        ((b.status === 'active' ? 'Inspecting image ' : 'Inspected image ') + rb);
    } else if (tag === 'edit') {
      var eb = basenameFromPath(core, false);
      text = eb ? 'Edited ' + eb : 'Edited a file';
    } else if (tag === 'delete') {
      var db = basenameFromPath(core, false);
      text = db ? 'Deleted ' + db : 'Deleted a file';
    } else if (tag === 'move') {
      var mb = basenameFromPath(core, true);
      text = mb ? 'Moved ' + mb : 'Moved a file';
    } else if (tag === 'search') {
      var tail = /\s\u2014\s/.test(core) ? core.split(/\s\u2014\s/).pop() : '';
      var isLocal = /^Searched files\b/i.test(core) ||
        (tail && /[/\\]/.test(tail)) ||
        (!/^https?:\/\//i.test(core) && /(?:^|\s)(?:\/|~\/|[A-Za-z]:\\)/.test(core));
      text = isLocal ? 'Searched files' : 'Searched the web';
    } else if (tag === 'fetch') {
      text = 'Fetched a page';
    } else if (tag === 'think') {
      text = 'Thinking';
    } else if (tag === 'plan') {
      text = 'Plan';
    } else if (tag === 'execute') {
      text = 'Ran a command';
    } else if (tag) {
      text = 'Ran ' + tag;
    } else if (COARSE_TEXT_RE.test(core)) {
      text = core;
    } else if (placeholder(core)) {
      text = 'Read a file';
    } else if (core.indexOf(' \u2014 ') !== -1) {
      text = core.split(' \u2014 ')[0].trim() || core;
    } else {
      var oneLine = core.replace(/\s+/g, ' ').trim();
      text = oneLine ? (oneLine.length > 48 ? oneLine.slice(0, 47) + '\u2026' : oneLine) : 'Used a tool';
    }
    var res = { text: text, status: (b && b.status) || 'pending', failed: failed, count: count };
    var ft = b && cleanFull(b.full_text, core);
    if (ft) res.full_text = ft;
    return res;
  }

  function summarizeBullets(bullets) {
    if (!Array.isArray(bullets) || !bullets.length) return [];
    var collapsed = [];
    for (var i = 0; i < bullets.length; i++) {
      var cur = summarizeBullet(bullets[i]);
      var prev = collapsed.length ? collapsed[collapsed.length - 1] : null;
      if (prev && prev.text === cur.text && prev.status === cur.status && prev.failed === cur.failed) {
        prev.count += cur.count;
        if (cur.full_text) prev.full_text = cur.full_text;
      } else {
        collapsed.push(cur);
      }
    }
    return collapsed.map(function (row) {
      var suffix = (row.failed ? ' (failed)' : '') + (row.count > 1 ? ' \u00d7' + row.count : '');
      var out = { text: row.text + suffix, status: row.status };
      if (row.full_text) out.full_text = row.full_text;
      return out;
    });
  }

  // Summary rows (Task #257): consecutive steps with one label share a row, whatever their status or outcome.
  // A row counts the runs it covers (a step reading ×3 is three runs) and keeps every step for the popover.
  function groupBullets(bullets) {
    if (!Array.isArray(bullets) || !bullets.length) return [];
    var groups = [];
    for (var i = 0; i < bullets.length; i++) {
      var b = bullets[i], one = summarizeBullet(b);
      var key = summarizeBullet(Object.assign({}, b, { status: 'done' })).text;
      var g = groups[groups.length - 1];
      if (!g || g.key !== key) groups.push(g = { key: key, b: b, steps: [] });
      g.steps.push({ ft: one.full_text || '', txt: String(b.text || ''), tag: b.tag || '', st: one.status,
                     n: one.count, failed: one.failed });
    }
    return groups.map(function (g) {
      var runs = 0, failed = 0, active = -1;
      g.steps.forEach(function (s, k) {
        runs += s.n;
        if (s.failed) failed += s.n;
        if (s.st === 'active' && active < 0) active = k;
      });
      var status = active >= 0 ? 'active' : g.steps[g.steps.length - 1].st;
      return { text: summarizeBullet(Object.assign({}, g.b, { status: status })).text, key: g.key, status: status,
               runs: runs, failed: failed, steps: g.steps, sel: active >= 0 ? active : g.steps.length - 1 };
    });
  }

  function chipText(g) {
    var many = g.runs > 1 ? g.runs + ' steps' : '';
    if (!g.failed) return many ? [many, ''] : null;
    return [many ? many + ' \u00b7 ' : '', many ? g.failed + ' failed' : 'failed'];
  }

  function groupRow(doc, g, scope, idx) {
    var single = g.steps.length === 1 ? g.steps[0] : null;
    var li = node(doc, 'li', 'work-bullet is-' + g.status + (single && single.failed ? ' is-failed' : ''));
    var mark = node(doc, 'span', 'work-mark');
    mark.setAttribute('aria-hidden', 'true');
    li.appendChild(mark);
    // The balloon shows the whole label only while the 2-line clamp hides part of it.
    li.appendChild(node(doc, 'span', 'work-text', g.text, { 'data-tip': g.text, 'data-tip-clip': '', 'data-tip-full': '' }));
    var chip = chipText(g);
    if (chip) {
      var c = node(doc, 'span', 'work-steps', chip[0]);
      if (chip[1]) c.appendChild(node(doc, 'span', 'is-bad', chip[1]));
      li.appendChild(c);
    }
    var pick = g.steps[g.sel].ft ? g.sel : -1;
    for (var k = g.steps.length - 1; pick < 0 && k >= 0; k--) if (g.steps[k].ft) pick = k;
    if (pick >= 0) {
      var many = g.steps.length > 1;
      // Match on the status-free label: an image read turns "Inspecting" into "Inspected" as it finishes.
      attachFullText(li, g.steps[pick].ft, scope, null, {
        idx: idx, tag: g.steps[pick].tag, txt: g.text, sm: g.key, mode: 's', title: g.text,
        steps: many ? g.steps : null, sel: many ? g.sel : null,
      });
    }
    li.appendChild(node(doc, 'span', 'lc-sr', g.status === 'done' ? ' (done)' : g.status === 'active' ? ' (in progress)' : ' (pending)'));
    return li;
  }

  // Detail rows that share an intent sit under it once, with the same 2-line clamp and clipped-only balloon.
  function sharedIntent(bullets, i) {
    var sm = cleanSummary(bullets[i] && bullets[i].summary);
    if (!sm || placeholder(sm)) return '';
    var near = [bullets[i - 1], bullets[i + 1]];
    for (var n = 0; n < near.length; n++) if (near[n] && cleanSummary(near[n].summary) === sm) return sm;
    return '';
  }

  function detailRow(doc, b, scope, idx) {
    var core = String(b.text || '').replace(/(?:\s+\u00d7\d+|\s+\(failed\))+$/, '');
    var failed = /\(failed\)(?:\s+\u00d7\d+)?$/.test(b.text || '');
    var text = placeholder(core) ? summarizeBullet(b).text + (failed ? ' (failed)' : '') : b.text;
    var li = node(doc, 'li', 'work-bullet is-' + b.status + (failed ? ' is-failed' : ''));
    var mark = node(doc, 'span', 'work-mark');
    mark.setAttribute('aria-hidden', 'true');
    li.appendChild(mark);
    if (b.tag) {
      li.appendChild(node(doc, 'span', 'work-tag', b.tag));
      li.appendChild(node(doc, 'span', 'lc-sr', ', '));
    }
    li.appendChild(node(doc, 'span', 'work-text', text));
    if (b.full_text) {
      var intent = cleanSummary(b.summary);
      attachFullText(li, b.full_text, scope, null, { idx: idx, tag: b.tag || '', txt: b.text, sm: b.summary || '', mode: 'd',
                                                    title: intent && !placeholder(intent) ? intent : '' });
    }
    li.appendChild(node(doc, 'span', 'lc-sr', b.status === 'done' ? ' (done)' : b.status === 'active' ? ' (in progress)' : ' (pending)'));
    return li;
  }

  function popReady(doc) {
    var st = doc && POP_BOOT ? POP_BOOT.get(doc) : null;
    return !!(root.LyraWorkPop && (st ? st.d : !(doc && doc.querySelector && doc.querySelector('link[data-lyra-lazy-pending][href*="work-pop"]'))));
  }

  function bootWorkPop(doc) {
    var wp = root.LyraWorkPop;
    if (popReady(doc)) return wp.ensure && wp.ensure(doc);
    var ld = root.LyraLazy && root.LyraLazy.load ? root.LyraLazy : null;
    if (!ld || !doc || !POP_BOOT || !doc.addEventListener) return;
    var st = POP_BOOT.get(doc);
    function loadPop() {
      if (st.l || st.d) return;
      st.l = true;
      Promise.resolve(ld.load('work-pop')).then(function () {
        st.l = false;
        var w = root.LyraWorkPop;
        if (!w) return;
        st.d = true;
        w.ensure(doc);
        var p = st.p; st.p = null;
        if (p && p.r && p.r.isConnected && (!p.r.getClientRects || p.r.getClientRects().length)) w.open(p.r);
      }, function () { st.l = false; });
    }
    if (!st) {
      st = { p: null, l: false, d: false, e: 0 };
      POP_BOOT.set(doc, st);
      var on = function (t, f, c) { doc.addEventListener(t, f, c); };
      var stop = function (e) { e.preventDefault(); e.stopPropagation(); };
      var hit = function (t) {
        var r = t && t.closest ? t.closest('.has-full') : null;
        return r && r.ownerDocument === doc && FULL_META && FULL_META.get(r) ? r : null;
      };
      var kick = function (r) {
        if (st.d) return;
        var m = FULL_META.get(r), sc = m.scope || r.parentElement;
        st.p = st.p && st.p.r === r ? null : { r: r, sc: sc, t: captureFullTarget(sc, r) };
        loadPop();
      };
      on('click', function (e) {
        var r = hit(e.target);
        if (r && !((e.metaKey || e.ctrlKey || e.shiftKey) && e.target.closest('a'))) kick(r);
      });
      on('keydown', function (e) {
        if (st.d) return;
        if (e.key === 'Escape') {
          if (st.p) { stop(e); st.e = Date.now(); st.p = null; return; }
          st.e = 0;
        }
        var r = hit(e.target);
        if (r && (e.key === 'Enter' || e.key === ' ')) { stop(e); kick(r); }
      }, true);
      on('cancel', function (e) {
        if (e.target && e.target.tagName === 'DIALOG' && ((!st.d && st.p) || Date.now() - st.e < 120)) {
          stop(e); st.p = null;
        }
      }, true);
      on('pointerdown', function (e) { if (!st.d && st.p && !hit(e.target)) st.p = null; }, true);
    }
    loadPop();
  }

  function attachFullText(li, fullText, scopeEl, key, x) {
    var doc = li && li.ownerDocument, ft = cleanFull(fullText, '');
    if (!doc || !ft) return;
    bootWorkPop(doc);
    li.classList.add('has-full');
    li.tabIndex = 0;
    li.setAttribute('aria-haspopup', 'dialog');
    li.setAttribute('aria-expanded', 'false');
    li.appendChild(node(doc, 'span', 'work-full-hint', 'Full', { 'aria-hidden': 'true', 'data-tip': 'Show full command' }));
    if (FULL_META) {
      x = x || {};
      FULL_META.set(li, {
        ft: ft, scope: scopeEl || li.parentElement, key: key || ft,
        idx: typeof x.idx === 'number' ? x.idx : null,
        tag: x.tag ? String(x.tag) : '', txt: x.txt ? String(x.txt) : '',
        sm: x.sm ? String(x.sm) : '', mode: x.mode ? String(x.mode) : '', title: x.title ? String(x.title) : '',
        steps: Array.isArray(x.steps) && x.steps.length > 1 ? x.steps : null, sel: typeof x.sel === 'number' ? x.sel : null,
      });
    }
  }

  function captureFullTarget(sc, row) {
    var wp = root.LyraWorkPop;
    return wp && wp.captureTarget ? wp.captureTarget(sc, row) : (row && FULL_META ? FULL_META.get(row) || null : null);
  }

  function matchFullRow(sc, t) {
    var wp = root.LyraWorkPop;
    if (wp && wp.matchRow) return wp.matchRow(sc, t);
    if (!sc || !t || !FULL_META || !sc.querySelectorAll) return null;
    var rows = sc.querySelectorAll('.has-full'), uniq = null, n = 0;
    for (var i = 0; i < rows.length; i++) {
      var m = FULL_META.get(rows[i]);
      if (!m || m.ft !== t.ft || (t.sm && m.sm && t.sm !== m.sm)) continue;
      if (t.idx == null || m.idx === t.idx) return rows[i];
      uniq = n++ ? null : rows[i];
    }
    return uniq;
  }

  function restoreFullFocus(sc, t) {
    var r = matchFullRow(sc, t), wp = root.LyraWorkPop;
    if (!r || !r.isConnected) return;
    var doc = r.ownerDocument;
    if (popReady(doc) && wp && wp.focusAnchor) return wp.focusAnchor(r);
    r.focus({ preventScroll: true });
  }

  function syncPopovers(sc, opts) {
    var doc = sc && sc.ownerDocument, wp = root.LyraWorkPop;
    if (popReady(doc) && wp && wp.sync) return wp.sync(sc, opts);
    var st = doc && POP_BOOT ? POP_BOOT.get(doc) : null;
    if (!st || !st.p) return;
    if (st.p.sc !== sc && !(opts?.forceClose && sc?.contains?.(st.p.sc))) return;
    if (opts?.hidden || opts?.forceClose) { st.p = null; return; }
    var nx = matchFullRow(sc, st.p.t);
    if (nx && nx.isConnected) { st.p.r = nx; st.p.t = captureFullTarget(sc, nx); } else st.p = null;
  }

  function toggleLiveMode(doc) {
    var next = setProgressMode(getProgressMode() === 'summary' ? 'detail' : 'summary');
    if (doc && typeof doc.querySelectorAll === 'function' && LIVE_STATE) {
      var nodes = doc.querySelectorAll('.live-status[data-live-mode]');
      for (var i = 0; i < nodes.length; i++) {
        var st = LIVE_STATE.get(nodes[i]);
        if (st) updateLive(nodes[i], st.msg, Object.assign({}, st.ctx, { mode: next }));
      }
    }
    return next;
  }

  function updateLive(el, msg, ctx) {
    var doc = el.ownerDocument;
    var keepWi = !!(el.classList && el.classList.contains('wi-live-card'));
    var wasToggleFocused = !!(doc.activeElement && el.contains(doc.activeElement) &&
      doc.activeElement.classList && doc.activeElement.classList.contains('live-mode-toggle'));
    var activeRow = (!wasToggleFocused && doc.activeElement && el.contains(doc.activeElement) && doc.activeElement.closest)
      ? doc.activeElement.closest('.has-full') : null;
    var focusedMeta = activeRow ? captureFullTarget(el, activeRow) : null;
    var info = live(msg, ctx);
    while (el.firstChild) el.removeChild(el.firstChild);
    if (!info) {
      if (LIVE_STATE) LIVE_STATE.set(el, { msg: msg, ctx: ctx || {} });
      el.hidden = true;
      el.removeAttribute('data-live-mode');
      syncPopovers(el, { hidden: true });
      return null;
    }
    var toggleable = info.phase !== 'thinking' && hasRichBullets(info.bullets);
    var mode = toggleable
      ? ((ctx && (ctx.mode === 'summary' || ctx.mode === 'detail')) ? ctx.mode : getProgressMode())
      : 'detail';
    var liveState = { msg: msg, ctx: ctx || {} };
    if (LIVE_STATE) LIVE_STATE.set(el, liveState);
    el.hidden = false;
    el.className = 'live-status is-' + info.phase + (info.stale ? ' is-stale' : '') + (info.stalled ? ' is-stalled' : '') +
      (toggleable && mode === 'summary' ? ' is-summary' : '') + (keepWi ? ' wi-live-card' : '');
    el.setAttribute('data-phase', info.phase);
    if (toggleable) el.setAttribute('data-live-mode', mode);
    else el.removeAttribute('data-live-mode');
    var head = node(doc, 'div', 'live-head');
    if (!info.stale && info.phase !== 'input_required') {
      var dots = node(doc, 'span', 'thinking-dots');
      dots.setAttribute('aria-hidden', 'true');
      for (var d = 0; d < 3; d++) dots.appendChild(doc.createElement('span'));
      head.appendChild(dots);
    }
    var label = node(doc, 'span', 'live-label', info.label);
    label.setAttribute('role', 'status');
    head.appendChild(label);
    if (toggleable) {
      var toggle = node(doc, 'button', 'live-mode-toggle', mode === 'detail' ? 'Summary' : 'Details');
      toggle.type = 'button';
      toggle.setAttribute('aria-expanded', mode === 'detail' ? 'true' : 'false');
      toggle.setAttribute('aria-label', mode === 'detail' ? 'Show summary progress' : 'Show detailed progress');
      toggle.setAttribute('data-tip', mode === 'detail' ? 'Show compact summary' : 'Show full details');
      toggle.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        toggleLiveMode(doc);
      });
      head.appendChild(toggle);
    }
    var timer = node(doc, 'span', 'live-timer', clock(info.elapsed));
    timer.setAttribute('data-since', String(info.since));
    timer.setAttribute('data-tip', 'Time since the agent picked this up');
    head.appendChild(timer);
    el.appendChild(head);
    if (!info.stale && info.phase !== 'input_required' && typeof info.updatedAt === 'number') {
      var note = node(doc, 'div', 'live-note', info.note);
      note.setAttribute('data-updated', String(info.updatedAt));
      note.setAttribute('data-stale-sec', String(info.staleSec));
      note.hidden = !info.note;
      el.appendChild(note);
    }
    var syncOpts = { hidden: false };
    if (info.bullets.length && info.phase !== 'thinking') {
      var isSummary = !!(toggleable && mode === 'summary');
      var shown = isSummary ? groupBullets(info.bullets) : info.bullets;
      var card = node(doc, 'div', 'work-card');
      var win = visibleWindow(shown, ctx && ctx.maxBullets);
      liveState.rows = { shown: shown, summary: isSummary, win: win };
      syncOpts = { hidden: false, shown: shown, summary: isSummary, win: win };
      var steps = function (rows) { return rows.reduce(function (n, r) { return n + (isSummary ? r.runs : 1); }, 0); };
      if (win.start > 0) card.appendChild(node(doc, 'div', 'work-more', steps(shown.slice(0, win.start)) + ' earlier steps done'));
      var ul = node(doc, 'ul', 'work-bullets'), sub = null, subIntent = '';
      for (var bi = win.start; bi < win.end; bi++) {
        if (isSummary) { ul.appendChild(groupRow(doc, shown[bi], el, bi)); continue; }
        var intent = sharedIntent(shown, bi);
        if (!intent) { sub = null; subIntent = ''; ul.appendChild(detailRow(doc, shown[bi], el, bi)); continue; }
        if (!sub || intent !== subIntent) {
          var group = node(doc, 'li', 'work-group');
          group.appendChild(node(doc, 'div', 'work-intent', intent, { 'data-tip': intent, 'data-tip-clip': '', 'data-tip-full': '' }));
          sub = node(doc, 'ul', 'work-sub');
          group.appendChild(sub);
          ul.appendChild(group);
          subIntent = intent;
        }
        sub.appendChild(detailRow(doc, shown[bi], el, bi));
      }
      card.appendChild(ul);
      if (win.end < shown.length) card.appendChild(node(doc, 'div', 'work-more', '+' + steps(shown.slice(win.end)) + ' more'));
      el.appendChild(card);
    }
    syncPopovers(el, syncOpts);
    if (wasToggleFocused) {
      var rebuiltBtn = el.querySelector('.live-mode-toggle');
      if (rebuiltBtn && typeof rebuiltBtn.focus === 'function') rebuiltBtn.focus({ preventScroll: true });
    } else if (focusedMeta) {
      restoreFullFocus(el, focusedMeta);
    }
    return info;
  }

  function renderLive(msg, ctx) {
    var doc = (ctx && ctx.document) || root.document;
    var el = doc.createElement('div');
    updateLive(el, msg, ctx);
    return el;
  }

  root.LyraLifecycle = {
    version: '3.4.0',
    receipt: receipt,
    renderReceipt: renderReceipt,
    updateReceipt: updateReceipt,
    live: live,
    renderLive: renderLive,
    updateLive: updateLive,
    getProgressMode: getProgressMode,
    setProgressMode: setProgressMode,
    toggleLiveMode: toggleLiveMode,
    hasRichBullets: hasRichBullets,
    summarizeBullet: summarizeBullet,
    summarizeBullets: summarizeBullets,
    groupBullets: groupBullets,
    replied: replied,
    cleanProgress: cleanProgress,
    getFullMeta: function (el) { return FULL_META && el ? FULL_META.get(el) || null : null; },
    getScopeRows: function (el) { var st = LIVE_STATE && el ? LIVE_STATE.get(el) : null; return (st && st.rows) || null; },
    attachFullText: attachFullText,
    captureFullTarget: captureFullTarget,
    matchFullRow: matchFullRow,
    restoreFullFocus: restoreFullFocus,
    syncPopovers: syncPopovers,
    clock: clock,
    quietNote: quietNote,
  };
})(typeof window !== 'undefined' ? window : globalThis);
