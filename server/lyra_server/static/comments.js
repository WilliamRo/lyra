// Lyra comments.js: quote-anchored inline comment follow-up threads (Task #172 / #418).
// Works in browser UI and exports pure helpers on window.LyraComments and module.exports.
(function (root) {
  'use strict';

  var MAX_QUOTE_CHARS = 500;
  var HIGHLIGHT_NAME = 'lyra-comment-quote';
  var PERSON_BAD_KINDS = Object.freeze({ agent_agent: true });
  var COMMENT_TA_MIN = 36;
  var COMMENT_TA_MAX = 180;
  var COMMENT_TA_VH_RATIO = 0.28;
  var NEAR_BOTTOM_PX = 48;
  var COLORS = ['amber', 'peach', 'rose', 'lilac', 'sky', 'mint'];
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var ICON_PATHS = {
    back: ['M19 12H5', 'M11 18l-6-6 6-6'],
    check: ['M5 13l4 4L19 7'],
    reopen: ['M3 12a9 9 0 1 0 3-6.7L3 8', 'M3 3v5h5'],
    jump: ['M7 17L17 7', 'M9 7h8v8'],
  };
  var IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test((navigator.platform || '') + ' ' + (navigator.userAgent || ''));
  var KEYCAP_TEXT = IS_MAC ? '\u2318\u21b5' : 'Ctrl\u21b5';

  function colorLabel(c) {
    var s = String(c || 'amber');
    return s[0].toUpperCase() + s.slice(1);
  }

  function svgIcon(name, size) {
    var paths = ICON_PATHS[name];
    if (!paths || !root.document || typeof root.document.createElementNS !== 'function') return null;
    var s = root.document.createElementNS(SVG_NS, 'svg');
    var px = String(size || 15);
    s.setAttribute('viewBox', '0 0 24 24');
    s.setAttribute('width', px);
    s.setAttribute('height', px);
    s.setAttribute('fill', 'none');
    s.setAttribute('stroke', 'currentColor');
    s.setAttribute('stroke-width', '2');
    s.setAttribute('stroke-linecap', 'round');
    s.setAttribute('stroke-linejoin', 'round');
    s.setAttribute('aria-hidden', 'true');
    for (var i = 0; i < paths.length; i++) {
      var p = root.document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', paths[i]);
      s.appendChild(p);
    }
    return s;
  }

  function commentTextareaCap(env) {
    var win = env || root;
    var vv = win && win.visualViewport;
    var rawH = (vv && Number(vv.height) > 0) ? Number(vv.height)
      : ((win && Number(win.innerHeight) > 0) ? Number(win.innerHeight) : 900);
    return Math.max(COMMENT_TA_MIN, Math.min(COMMENT_TA_MAX, Math.floor(rawH * COMMENT_TA_VH_RATIO)));
  }

  function textareaMinHeight(ta, win) {
    if (ta && win && typeof win.getComputedStyle === 'function') {
      var mh = parseFloat(win.getComputedStyle(ta).minHeight);
      if (Number.isFinite(mh) && mh > 0) return Math.min(COMMENT_TA_MIN, mh);
    }
    return COMMENT_TA_MIN;
  }

  function commentTextareaAvailableCap(ta, win, baseCap, minH) {
    var cap = baseCap;
    if (!ta || !win || typeof win.getComputedStyle !== 'function') return cap;
    var cs = function (node) { return node ? win.getComputedStyle(node) : null; };
    var num = function (v) { var n = parseFloat(v); return Number.isFinite(n) ? n : 0; };
    var taCs = cs(ta);
    var taMax = taCs ? parseFloat(taCs.maxHeight) : NaN;
    if (Number.isFinite(taMax) && taMax > 0) cap = Math.min(cap, Math.floor(taMax));
    var host = typeof ta.closest === 'function' ? ta.closest('.float-shell, .comment-sheet') : null;
    if (!host) return Math.max(minH, cap);
    var hostCs = cs(host);
    var maxH = hostCs ? num(hostCs.maxHeight) : 0;
    var clientH = host.clientHeight || 0;
    var ceiling = (host.classList && host.classList.contains('comment-sheet') && maxH > 0)
      ? maxH
      : (clientH > 0 ? ((maxH > 0 && maxH < clientH) ? maxH : clientH) : 0);
    if (!(ceiling > 0)) return Math.max(minH, cap);
    var hostPad = hostCs ? (num(hostCs.paddingTop) + num(hostCs.paddingBottom)) : 0;
    var headEl = host.querySelector(':scope > header, :scope > .comment-sheet-head');
    var headH = headEl ? headEl.offsetHeight : 0;
    var quoteEl = host.querySelector('.comment-quote');
    var quoteCs = cs(quoteEl);
    var quoteH = (quoteEl && quoteEl.offsetHeight)
      ? (quoteEl.offsetHeight + num(quoteCs.marginTop) + num(quoteCs.marginBottom))
      : 0;
    var compEl = typeof ta.closest === 'function' ? ta.closest('.comment-composer') : null;
    var compCs = cs(compEl);
    var compChrome = compEl
      ? (Math.min(num(compCs.marginTop), 8) + num(compCs.marginBottom)
        + num(compCs.borderTopWidth) + num(compCs.borderBottomWidth)
        + num(compCs.paddingTop) + num(compCs.paddingBottom))
      : 0;
    var barEl = compEl && compEl.querySelector('.comment-composer-bar');
    var barH = barEl ? barEl.offsetHeight : 0;
    var errEl = compEl && compEl.querySelector('.comment-form-error');
    var errH = (errEl && !errEl.hidden) ? errEl.offsetHeight : 0;
    var avail = ceiling - hostPad - headH - quoteH - compChrome - barH - errH - 2;
    var streamReserve = host.querySelector('.comment-messages')
      ? Math.min(48, Math.max(0, Math.floor((avail - minH) * 0.5)))
      : 0;
    var room = Math.floor(avail - streamReserve);
    return Math.max(minH, Math.min(cap, room));
  }

  function growCommentTextarea(ta, growFn, env) {
    if (!ta) return false;
    var win = env || root;
    var minH = textareaMinHeight(ta, win);
    var cap = commentTextareaAvailableCap(ta, win, commentTextareaCap(win), minH);
    var fn = typeof growFn === 'function' ? growFn : (win && win.LyraBoard && win.LyraBoard.growTextarea);
    if (typeof fn === 'function') return !!fn(ta, cap, minH);
    if (ta.offsetParent === null) return false;
    ta.style.height = 'auto';
    var next = Math.min(Math.max(ta.scrollHeight, minH), cap);
    ta.style.height = next + 'px';
    ta.style.overflowY = ta.scrollHeight > next ? 'auto' : 'hidden';
    return true;
  }

  function growCommentInputsIn(container, growFn, env) {
    if (!container || typeof container.querySelectorAll !== 'function') return;
    var inputs = container.querySelectorAll('.comment-reply-input, .comment-draft-input');
    for (var i = 0; i < inputs.length; i++) {
      growCommentTextarea(inputs[i], growFn, env);
    }
  }

  function clipQuoteText(text, maxLen) {
    var limit = Number(maxLen) > 0 ? Number(maxLen) : MAX_QUOTE_CHARS;
    var normalized = String(text == null ? '' : text).replace(/\r\n?/g, '\n').trim();
    if (!normalized) return '';
    if (normalized.length <= limit) return normalized;
    return normalized.slice(0, limit).trimEnd();
  }

  function elementOf(node) {
    if (!node) return null;
    return node.nodeType === 1 ? node : node.parentElement || null;
  }

  function extractCleanSelectionText(range) {
    if (!range) return '';
    if (typeof range.cloneContents === 'function') {
      try {
        var frag = range.cloneContents();
        if (frag && typeof frag.querySelectorAll === 'function') {
          var mathmls = frag.querySelectorAll('.katex-mathml, script, style');
          for (var i = 0; i < mathmls.length; i++) {
            if (typeof mathmls[i].remove === 'function') mathmls[i].remove();
            else if (mathmls[i].parentNode) mathmls[i].parentNode.removeChild(mathmls[i]);
          }
        }
        return clipQuoteText(frag && frag.textContent != null ? frag.textContent : '');
      } catch (_e) {
        // Fallback below when a minimal mock Range omits cloneContents.
      }
    }
    return clipQuoteText(typeof range.toString === 'function' ? range.toString() : '');
  }

  function resolveSelectionContext(selection, containerEl, expectedMsgId) {
    if (!selection || selection.isCollapsed || !containerEl) return null;
    if (typeof selection.rangeCount === 'number' && selection.rangeCount < 1) return null;
    var range = typeof selection.getRangeAt === 'function' ? selection.getRangeAt(0) : null;
    if (!range || range.collapsed) return null;
    var startEl = elementOf(range.startContainer);
    var endEl = elementOf(range.endContainer);
    if (!startEl || !endEl) return null;
    if (typeof containerEl.contains === 'function' && (!containerEl.contains(startEl) || !containerEl.contains(endEl))) {
      return null;
    }
    var startMsg = typeof startEl.closest === 'function' ? startEl.closest('.msg[data-msg-id]') : null;
    var endMsg = typeof endEl.closest === 'function' ? endEl.closest('.msg[data-msg-id]') : null;
    if (!startMsg || !endMsg || startMsg !== endMsg) return null;

    var msgId = Number(startMsg.dataset && startMsg.dataset.msgId);
    if (!Number.isFinite(msgId) || msgId <= 0) return null;
    if (expectedMsgId != null && Number(expectedMsgId) !== msgId) return null;

    if ((typeof startEl.closest === 'function' && startEl.closest('.comment-count, .msg-head, .msg-foot, .rx-row, input, textarea, select'))
        || (typeof endEl.closest === 'function' && endEl.closest('.comment-count, .msg-head, .msg-foot, .rx-row, input, textarea, select'))) {
      return null;
    }
    var startBody = typeof startEl.closest === 'function' ? startEl.closest('.msg-body, .md-q') : null;
    var endBody = typeof endEl.closest === 'function' ? endEl.closest('.msg-body, .md-q') : null;
    if (!startBody || !endBody) return null;

    var quoteText = extractCleanSelectionText(range);
    if (!quoteText) return null;
    var inQuestion = !!(
      (typeof startEl.closest === 'function' && startEl.closest('.md-q'))
      || (typeof endEl.closest === 'function' && endEl.closest('.md-q'))
    );
    return {
      messageId: msgId,
      msgEl: startMsg,
      anchorKind: inQuestion ? 'question_card' : 'body',
      quoteText: quoteText,
      range: range,
    };
  }

  function collectVisibleTextNodes(bodyEl) {
    var out = [];
    if (!bodyEl || !bodyEl.ownerDocument) return out;
    var doc = bodyEl.ownerDocument;
    var filter = {
      acceptNode: function (node) {
        var parent = node.parentElement;
        if (parent && typeof parent.closest === 'function' && parent.closest('.katex-mathml, script, style')) {
          return 2; // NodeFilter.FILTER_REJECT
        }
        return node.nodeValue ? 1 : 3;
      }
    };
    if (typeof doc.createTreeWalker === 'function') {
      var walker = doc.createTreeWalker(bodyEl, 4 /* NodeFilter.SHOW_TEXT */, filter);
      var cur;
      while ((cur = walker.nextNode())) {
        out.push(cur);
      }
      return out;
    }
    (function walk(node) {
      if (!node) return;
      if (node.nodeType === 3 && node.nodeValue) {
        var p = node.parentElement;
        if (!p || typeof p.closest !== 'function' || !p.closest('.katex-mathml, script, style')) {
          out.push(node);
        }
        return;
      }
      var children = node.childNodes || [];
      for (var i = 0; i < children.length; i++) walk(children[i]);
    })(bodyEl);
    return out;
  }

  function findQuoteRange(msgEl, quoteText, data) {
    if (!msgEl || !quoteText) return null;
    var bodyEl = typeof msgEl.querySelector === 'function' ? msgEl.querySelector('.msg-body') : null;
    if (!bodyEl) return null;
    var clean = String(quoteText).replace(/\r\n?/g, '\n').trim();
    if (clean.endsWith('\u2026')) clean = clean.slice(0, -1).trimEnd();
    if (!clean) return null;

    var nodes = collectVisibleTextNodes(bodyEl);
    if (!nodes.length) return null;
    var full = '';
    var spans = [];
    for (var i = 0; i < nodes.length; i++) {
      var val = nodes[i].nodeValue || '';
      spans.push({ node: nodes[i], start: full.length, end: full.length + val.length });
      full += val;
    }
    var idx = anchorIndex(full, clean, data);
    var matchLen = clean.length;
    if (idx === -1) {
      var normMap = [];
      var normFull = '';
      var inSpace = false;
      for (var j = 0; j < full.length; j++) {
        var ch = full[j];
        if (/\s/.test(ch)) {
          if (!inSpace && normFull.length > 0) {
            normMap.push(j);
            normFull += ' ';
          }
          inSpace = true;
        } else {
          inSpace = false;
          normMap.push(j);
          normFull += ch;
        }
      }
      var normNeedle = clean.replace(/\s+/g, ' ').trim();
      var nIdx = anchorIndex(normFull, normNeedle, data);
      if (nIdx === -1) return null;
      idx = normMap[nIdx];
      var lastNorm = nIdx + normNeedle.length - 1;
      var endRaw = (normMap[lastNorm] != null ? normMap[lastNorm] : full.length - 1) + 1;
      matchLen = Math.max(1, endRaw - idx);
    }
    var endOffsetTotal = idx + matchLen;
    var startSpan = null;
    var endSpan = null;
    for (var s = 0; s < spans.length; s++) {
      if (!startSpan && spans[s].end > idx) startSpan = spans[s];
      if (spans[s].start < endOffsetTotal && spans[s].end >= endOffsetTotal) {
        endSpan = spans[s];
        break;
      }
    }
    if (!startSpan || !endSpan || typeof bodyEl.ownerDocument.createRange !== 'function') return null;
    var range = bodyEl.ownerDocument.createRange();
    range.setStart(startSpan.node, Math.max(0, idx - startSpan.start));
    range.setEnd(endSpan.node, Math.max(0, endOffsetTotal - endSpan.start));
    range.from = idx; range.to = endOffsetTotal;
    return range;
  }

  function highlightQuote(msgEl, quoteText, env) {
    var win = env || root;
    var doc = (msgEl && msgEl.ownerDocument) || (win && win.document);
    clearQuoteHighlight(doc, win);
    if (!msgEl) return false;
    msgEl.classList.add('is-comment-quote-active');
    var range = findQuoteRange(msgEl, quoteText);
    var cssApi = win && win.CSS;
    var HighlightCtor = win && win.Highlight;
    if (range && cssApi && cssApi.highlights && typeof cssApi.highlights.set === 'function' && HighlightCtor) {
      try {
        cssApi.highlights.set(HIGHLIGHT_NAME, new HighlightCtor(range));
      } catch (_e) {
        // Class fallback above stays active if Highlight API rejects a detached/test Range.
      }
    }
    return !!range;
  }

  function clearQuoteHighlight(containerEl, env) {
    var win = env || root;
    var cssApi = win && win.CSS;
    if (cssApi && cssApi.highlights && typeof cssApi.highlights.delete === 'function') {
      try { cssApi.highlights.delete(HIGHLIGHT_NAME); } catch (_e) {}
    }
    var scope = containerEl && typeof containerEl.querySelectorAll === 'function'
      ? containerEl
      : (win && win.document);
    if (scope && typeof scope.querySelectorAll === 'function') {
      var active = scope.querySelectorAll('.msg.is-comment-quote-active');
      for (var i = 0; i < active.length; i++) {
        active[i].classList.remove('is-comment-quote-active');
      }
    }
  }

  function resolveCommentTarget(conv, parentMsg, thread, threadMsgs, projects, noAgent) {
    if (noAgent || !conv || conv.kind === 'human_dm' || PERSON_BAD_KINDS[conv.kind]) {
      return { showSelector: false, defaultTarget: null, options: [] };
    }
    var members = (conv.members || []).filter(function (m) {
      return m && m.kind === 'agent' && (m.status == null || m.status === 'admitted');
    });
    if (conv.kind === 'owner_agent') {
      var dmAgent = members[0] || null;
      return { showSelector: false, defaultTarget: dmAgent, options: dmAgent ? [dmAgent] : [] };
    }
    var byId = Object.create(null);
    var options = members.slice().sort(function (a, b) {
      return String(a.display_name || '').localeCompare(String(b.display_name || ''));
    });
    options.forEach(function (a) { byId[a.id] = a; });

    var chosen = null;
    if (Array.isArray(threadMsgs) && threadMsgs.length) {
      for (var i = threadMsgs.length - 1; i >= 0; i--) {
        var s = threadMsgs[i] && threadMsgs[i].sender;
        if (s && s.kind === 'agent' && byId[s.id]) {
          chosen = byId[s.id];
          break;
        }
      }
    }
    if (!chosen && thread && thread.default_target && byId[thread.default_target.id]) {
      chosen = byId[thread.default_target.id];
    }
    if (!chosen && parentMsg && parentMsg.sender && parentMsg.sender.kind === 'agent' && byId[parentMsg.sender.id]) {
      chosen = byId[parentMsg.sender.id];
    }
    if (!chosen && Array.isArray(projects)) {
      var leaderId = null;
      for (var p = 0; p < projects.length; p++) {
        var pr = projects[p];
        if (conv.kind === 'project' && pr.id === conv.project_id) {
          leaderId = pr.pm_principal_id;
          break;
        }
        if (conv.kind === 'task' && pr.tasks) {
          for (var t = 0; t < pr.tasks.length; t++) {
            if (pr.tasks[t].id === conv.task_id) {
              leaderId = pr.tasks[t].leader_principal_id || pr.pm_principal_id;
              break;
            }
          }
        }
      }
      if (leaderId && byId[leaderId]) chosen = byId[leaderId];
    }
    if (!chosen && options.length) chosen = options[0];
    return {
      showSelector: options.length > 0,
      defaultTarget: chosen,
      options: options,
    };
  }

  function isThreadUnread(thread, convLastRead, viewerId) {
    if (!thread || thread.dismissed_at != null || !thread.latest_message_id) return false;
    if (Number(thread.latest_message_id) <= Number(convLastRead || 0)) return false;
    if (viewerId != null && thread.latest_sender && Number(thread.latest_sender.id) === Number(viewerId)) {
      return false;
    }
    return true;
  }

  function patchThreadList(list, thread) {
    if (!thread || thread.id == null) return Array.isArray(list) ? list.slice() : [];
    var out = Array.isArray(list) ? list.slice() : [];
    var idx = -1;
    for (var i = 0; i < out.length; i++) {
      if (out[i] && out[i].id === thread.id) { idx = i; break; }
    }
    if (idx === -1) out.push(thread);
    else out[idx] = Object.assign({}, out[idx], thread);
    out.sort(function (a, b) { return (a.id || 0) - (b.id || 0); });
    return out;
  }

  function formatProgressText(m) {
    if (!m) return '';
    if (m.progress && m.progress.phase && m.progress.phase !== 'done') {
      return m.progress.phase === 'input_required' ? 'needs input' : m.progress.phase + '\u2026';
    }
    if (m.deliveries && m.deliveries.length) {
      if (m.deliveries.some(function (d) { return d.state === 'failed'; })) return 'delivery failed';
      if (m.deliveries.some(function (d) { return d.state === 'unconfirmed'; })) return 'unconfirmed';
      if (m.deliveries.some(function (d) { return d.state === 'waiting'; })) return 'queued\u2026';
    } else if (m.state && m.state !== 'delivered') {
      return m.state === 'waiting' ? 'queued\u2026' : m.state;
    }
    return '';
  }

  var COMMENT_DLV_CLS = {
    delivered: 'ok',
    waiting: 'info',
    unconfirmed: 'warn',
    failed: 'bad',
    cancelled: '',
  };

  function makeDlvPill(handle, stateLabel, cls, tip, stateVal) {
    return el('span', {
      class: 'dlv' + (cls ? ' is-' + cls : ''),
      role: 'listitem',
      'data-tip': tip || stateLabel,
      'data-state': stateVal || '',
      'data-handle': handle || '',
    },
    el('span', { class: 'dlv-dot', 'aria-hidden': 'true' }),
    handle ? el('span', { class: 'dlv-who', text: '@' + handle }) : null,
    el('span', { class: 'dlv-state', text: stateLabel }));
  }

  function renderDefaultDeliveryStatus(cm) {
    if (!cm) return null;
    var row = el('span', { class: 'dlv-row', role: 'list', 'aria-label': 'Delivery status' });
    var active = !!(cm.progress && cm.progress.phase && cm.progress.phase !== 'done');
    if (active) {
      var phase = cm.progress.phase === 'input_required' ? 'needs input' : cm.progress.phase;
      var pCls = cm.progress.phase === 'input_required' ? 'warn' : 'info';
      var pWho = (cm.recipient && cm.recipient.handle) || '';
      row.appendChild(makeDlvPill(pWho, phase, pCls, cm.progress.summary || phase, cm.progress.phase));
    }
    if (Array.isArray(cm.deliveries) && cm.deliveries.length) {
      if (cm.deliveries.some(function (d) { return d.state !== 'delivered'; })) {
        for (var i = 0; i < cm.deliveries.length; i++) {
          var d = cm.deliveries[i];
          var h = d.handle || String(d.recipient_id || '');
          var st = String(d.state || 'unknown');
          var lbl = st === 'failed' ? 'delivery failed' : st;
          var cls = Object.prototype.hasOwnProperty.call(COMMENT_DLV_CLS, st) ? COMMENT_DLV_CLS[st] : '';
          row.appendChild(makeDlvPill(h, lbl, cls, (d.display_name || h || 'agent') + ' ' + lbl, st));
        }
      }
    } else if (cm.state && cm.state !== 'delivered') {
      var rHandle = (cm.recipient && cm.recipient.handle) || '';
      var sCls = Object.prototype.hasOwnProperty.call(COMMENT_DLV_CLS, cm.state) ? COMMENT_DLV_CLS[cm.state] : '';
      var sTip = cm.state === 'failed' ? ('failed: ' + (cm.state_reason || 'delivery failed')) : cm.state;
      row.appendChild(makeDlvPill(rHandle, cm.state, sCls, sTip, cm.state));
    }
    if (!row.firstChild) return null;
    return el('div', { class: 'comment-msg-status' }, row);
  }

  function el(tag, attrs) {
    var node = document.createElement(tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k.indexOf('on') === 0 && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? '' : String(v));
      }
    }
    for (var c = 2; c < arguments.length; c++) {
      var child = arguments[c];
      if (child == null || child === false) continue;
      if (Array.isArray(child)) {
        for (var j = 0; j < child.length; j++) {
          if (child[j] != null && child[j] !== false) {
            node.appendChild(typeof child[j] === 'string' ? document.createTextNode(child[j]) : child[j]);
          }
        }
      } else {
        node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
      }
    }
    return node;
  }

  function commentSkel(label, attrs) {
    var node = el('div', Object.assign({ class: 'comment-load-status', role: 'status' }, attrs || {}));
    if (typeof root.skelBars === 'function') {
      var s = root.skelBars(label, 3);
      s.removeAttribute('role');
      node.appendChild(s);
    } else {
      node.className = 'comment-load-status muted';
      node.textContent = label;
    }
    return node;
  }

  // Task #449: a message id as a number. Ids read back from the page or a link are strings.
  function msgId(v) {
    const n = typeof v === 'number' || typeof v === 'string' ? Number(v) : NaN;
    return Number.isSafeInteger(n) && n > 0 ? n : null;
  }

  const notebooks = new Map();
  let currentWindow;
  let widgetBridge = null;
  const widgetStateSubs = new Set();
  function emitWidgetState(info) {
    widgetStateSubs.forEach(function (fn) {
      try { fn(info); } catch (_e) {}
    });
  }
  function widgetStatusText(parentMsg, thread, unanchoredFn) {
    if (!thread || thread.anchor_kind !== 'widget') {
      return unanchoredFn && unanchoredFn(thread) ? 'unanchored' : '';
    }
    var wst = widgetBridge && typeof widgetBridge.status === 'function' ? widgetBridge.status(parentMsg, thread) : null;
    var curSha = (wst && wst.frameSha) || (parentMsg && parentMsg.widget && parentMsg.widget.bundle_sha256) || null;
    var edited = !!(thread.parent_body_sha && curSha && thread.parent_body_sha !== curSha);
    var sec = thread.anchor_section ? ('in ' + thread.anchor_section) : '';
    if (wst && wst.state === 'shown') return sec;
    if (wst && wst.state === 'hidden') return sec ? ('Not in this view \u00b7 ' + sec) : 'Not in this view';
    if (wst && wst.state === 'missing') return edited ? 'The widget was edited' : (sec ? ('Not in this view \u00b7 ' + sec) : 'Not in this view');
    return edited ? 'The widget was edited' : sec;
  }
  function anchorIndex(full, quote, data = {}) {
    if (!quote) return -1;
    let best = -1, hits = [], nth = 0;
    const before = data.quote_prefix || '', after = data.quote_suffix || '';
    for (let i = full.indexOf(quote); i >= 0; i = full.indexOf(quote, i + 1)) {
      let l = 0, r = 0;
      while (l < before.length && before[before.length - 1 - l] === full[i - 1 - l]) l++;
      while (r < after.length && after[r] === full[i + quote.length + r]) r++;
      if (l + r > best) { best = l + r; hits = []; }
      if (l + r === best) hits.push({i, nth});
      nth++;
    }
    if (hits.length === 1) return hits[0].i;
    return hits.find(h => h.nth === data.quote_occurrence)?.i ?? -1;
  }

  function coordinates(ctx) {
    const body = ctx.msgEl?.querySelector('.msg-body');
    if (!body || !ctx.range?.cloneRange || !body.contains(ctx.range.startContainer)) return {};
    const prior = ctx.range.cloneRange();
    prior.selectNodeContents(body);
    prior.setEnd(ctx.range.startContainer, ctx.range.startOffset);
    const frag = prior.cloneContents();
    frag.querySelectorAll('.katex-mathml, script, style').forEach(e => e.remove());
    const full = collectVisibleTextNodes(body).map(n => n.nodeValue).join('');
    const quote = ctx.quoteText.replace(/\u2026$/, '').trimEnd();
    const at = full.indexOf(quote, frag.textContent.length);
    if (at < 0 || !quote) return {};
    let occurrence = 0;
    for (let i = full.indexOf(quote); i >= 0 && i < at; i = full.indexOf(quote, i + 1)) occurrence++;
    return {
      quote_prefix: Array.from(full.slice(0, at)).slice(-32).join(''),
      quote_suffix: Array.from(full.slice(at + quote.length)).slice(0, 32).join(''),
      quote_occurrence: occurrence,
    };
  }

  function syncCommentBadge(msgEl, msg, o) {
    if (!msgEl || !msg) return;
    const threads = msg.comment_threads || [];
    let badge = msgEl.querySelector('.comment-count');
    if (!threads.length) { badge?.remove(); return; }
    if (!badge) {
      badge = el('button', {class: 'comment-count quiet ctl-face', type: 'button',
        'data-parent-msg-id': msg.id, 'aria-haspopup': 'dialog'});
      (msgEl.querySelector('.msg-foot') || msgEl.querySelector('.bubble') || msgEl).appendChild(badge);
    }
    const unread = threads.some(t => isThreadUnread(t, o.convLastRead, o.viewerId));
    const closed = threads.filter(t => t.dismissed_at != null).length;
    const n = threads.length - closed;
    badge.textContent = n ? n + (n === 1 ? ' comment' : ' comments') : 'Dismissed (' + closed + ')';
    badge.setAttribute('aria-label', badge.textContent + (closed && n ? ', Dismissed (' + closed + ')' : '')
      + (unread ? ', unread' : ''));
    if (unread) badge.prepend(el('span', {class: 'comment-unread-dot'}));
    badge.onclick = () => o.openList(msg, threads, badge, null);
    return badge;
  }

  function syncOrderedChildren(parent, nodes) {
    var keep = new Set(nodes);
    var cur = Array.prototype.slice.call(parent.children);
    for (var i = 0; i < cur.length; i++) {
      if (!keep.has(cur[i])) cur[i].remove();
    }
    for (var j = 0; j < nodes.length; j++) {
      var at = parent.children[j];
      if (nodes[j] !== at) parent.insertBefore(nodes[j], at || null);
    }
  }

  function renderPersonLabel(sender, viewerId) {
    if (!sender) return 'Unknown';
    if (viewerId != null && Number(sender.id) === Number(viewerId)) return 'You';
    return sender.display_name || sender.handle || 'User';
  }

  function syncStreamScrollable(listEl) {
    if (!listEl || !listEl.classList) return;
    listEl.classList.toggle('is-scrollable', listEl.scrollHeight > listEl.clientHeight + 1);
  }

  function makeQuoteStrip(color, quoteText, statusText, onJump) {
    var full = quoteText || '';
    var suffix = typeof statusText === 'string' ? statusText : (statusText ? 'unanchored' : '');
    var textAttrs = { class: 'comment-quote-text', text: full + (suffix ? ' \u00b7 ' + suffix : '') };
    if (full.length > 64) {
      textAttrs['data-tip'] = full;
      textAttrs['data-tip-full'] = '';
    }
    var jumpBtn = onJump
      ? el('button', {
        type: 'button',
        class: 'comment-jump quiet ctl-face',
        'aria-label': 'Show in message',
        title: 'Show in message',
        onclick: onJump,
      }, svgIcon('jump', 13))
      : null;
    return el('div', { class: 'comment-quote', 'data-color': color || 'amber' },
      el('span', textAttrs),
      jumpBtn);
  }

  function syncQuoteStrip(quoteEl, color, quoteText, statusText, onJump) {
    if (!quoteEl) return;
    quoteEl.dataset.color = color || 'amber';
    var full = quoteText || '';
    var suffix = typeof statusText === 'string' ? statusText : (statusText ? 'unanchored' : '');
    var textEl = quoteEl.querySelector('.comment-quote-text');
    if (!textEl) {
      textEl = el('span', { class: 'comment-quote-text' });
      quoteEl.prepend(textEl);
    }
    textEl.textContent = full + (suffix ? ' \u00b7 ' + suffix : '');
    if (full.length > 64) {
      textEl.setAttribute('data-tip', full);
      textEl.setAttribute('data-tip-full', '');
    } else {
      textEl.removeAttribute('data-tip');
      textEl.removeAttribute('data-tip-full');
    }
    var jumpBtn = quoteEl.querySelector('.comment-jump');
    if (onJump) {
      if (!jumpBtn) {
        jumpBtn = el('button', {
          type: 'button',
          class: 'comment-jump quiet ctl-face',
          'aria-label': 'Show in message',
          title: 'Show in message',
        }, svgIcon('jump', 13));
        quoteEl.appendChild(jumpBtn);
      }
      jumpBtn.onclick = onJump;
    } else if (jumpBtn) {
      jumpBtn.remove();
    }
  }

  function reconcileThreadCard(existing, thread, parentMsg, msgEl, isDismissed, o) {
    var tid = thread.id;
    var unread = isThreadUnread(thread, o.convLastRead, o.viewerId);
    var focused = o.focusThreadId != null && Number(o.focusThreadId) === Number(tid);
    var card = existing || el('div', {
      class: 'comment-card',
      'data-thread-id': String(tid),
    });
    card.dataset.threadId = String(tid);
    card.className = 'comment-card is-expanded'
      + (isDismissed ? ' is-dismissed' : '')
      + (unread ? ' is-unread' : '')
      + (focused ? ' is-focused' : '');

    var quoteEl = card.querySelector(':scope > .comment-quote');
    var onJump = typeof o.onJumpQuote === 'function' ? function () { o.onJumpQuote(parentMsg, thread); } : null;
    var qStatus = o.quoteStatus != null ? o.quoteStatus : (o.isUnanchored ? 'unanchored' : '');
    if (!quoteEl) {
      quoteEl = makeQuoteStrip(thread.highlight_color || 'amber', thread.quote_text, qStatus, onJump);
      card.insertBefore(quoteEl, card.firstChild);
    } else {
      syncQuoteStrip(quoteEl, thread.highlight_color || 'amber', thread.quote_text, qStatus, onJump);
    }

    var bodyWrap = card.querySelector(':scope > .comment-body');
    if (!bodyWrap) {
      bodyWrap = el('div', { class: 'comment-body' });
      card.appendChild(bodyWrap);
    }

    var stateEntry = o.loaded && o.loaded.get ? o.loaded.get(tid) : null;
    var statusEl = bodyWrap.querySelector(':scope > .comment-load-status');
    var listEl = bodyWrap.querySelector(':scope > .comment-messages');

    if (!stateEntry || stateEntry.loading) {
      if (!statusEl || !statusEl.querySelector('.skel-bar')) {
        var fresh = commentSkel('Loading comments\u2026');
        if (statusEl) statusEl.replaceWith(fresh);
        else bodyWrap.insertBefore(fresh, bodyWrap.querySelector(':scope > .comment-reply-form'));
      }
      if (listEl) listEl.remove();
    } else if (stateEntry.error) {
      if (!statusEl) {
        statusEl = el('div', { class: 'comment-load-status bad', role: 'alert' });
        bodyWrap.insertBefore(statusEl, bodyWrap.querySelector(':scope > .comment-reply-form'));
      } else {
        statusEl.className = 'comment-load-status bad';
      }
      statusEl.textContent = stateEntry.error;
      if (listEl) listEl.remove();
    } else {
      if (statusEl) statusEl.remove();
      var hadList = !!listEl;
      if (!listEl) {
        listEl = el('div', { class: 'comment-messages' });
        listEl._stickBottom = true;
        bodyWrap.insertBefore(listEl, bodyWrap.querySelector(':scope > .comment-reply-form'));
        if (typeof o.bindStream === 'function') o.bindStream(listEl);
      }
      var prevScrollTop = listEl.scrollTop || 0;
      var prevScrollHeight = listEl.scrollHeight || 0;
      var wasNearBottom = !hadList || (listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight <= NEAR_BOTTOM_PX);
      var msgs = Array.isArray(stateEntry.messages) ? stateEntry.messages : [];
      var prevMsgEls = Object.create(null);
      var existingM = Array.prototype.slice.call(listEl.children);
      for (var x = 0; x < existingM.length; x++) {
        if (existingM[x].dataset && existingM[x].dataset.commentMsgId) {
          prevMsgEls[existingM[x].dataset.commentMsgId] = existingM[x];
        }
      }
      var mNodes = [];
      for (var mIdx = 0; mIdx < msgs.length; mIdx++) {
        mNodes.push(reconcileCommentMsg(prevMsgEls[String(msgs[mIdx].id)], msgs[mIdx], o));
      }
      syncOrderedChildren(listEl, mNodes);
      syncStreamScrollable(listEl);
      var forceBottom = !!(o.shouldScrollBottom && o.shouldScrollBottom(tid));
      var shouldStick = forceBottom || (wasNearBottom && listEl.scrollHeight !== prevScrollHeight);
      if (shouldStick) {
        listEl._stickBottom = true;
        listEl.scrollTop = listEl.scrollHeight;
        if (typeof root.requestAnimationFrame === 'function') {
          var targetList = listEl;
          root.requestAnimationFrame(function () {
            if (!targetList.isConnected) return;
            if (forceBottom || (targetList.scrollHeight - targetList.scrollTop - targetList.clientHeight <= NEAR_BOTTOM_PX + 120)) {
              targetList._stickBottom = true;
              targetList.scrollTop = targetList.scrollHeight;
            }
            syncStreamScrollable(targetList);
          });
        }
      } else {
        listEl.scrollTop = prevScrollTop;
        listEl._stickBottom = (listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight <= NEAR_BOTTOM_PX);
      }
    }

    var replyForm = bodyWrap.querySelector(':scope > .comment-reply-form');
    if (o.canReply) {
      var msgsForRoute = stateEntry && stateEntry.messages ? stateEntry.messages : [];
      var targetInfo = resolveCommentTarget(o.conv, parentMsg, thread, msgsForRoute, o.projects, !!o.guestNoAgents);
      if (!replyForm) {
        replyForm = buildReplyForm(tid, thread, targetInfo, o);
        bodyWrap.appendChild(replyForm);
      } else {
        syncReplyFormMeta(replyForm, tid, targetInfo, o);
      }
    } else if (replyForm) {
      replyForm.remove();
    }

    return card;
  }

  function defaultSenderSignature(sender) {
    if (!sender) return null;
    return [
      sender.id,
      sender.display_name || '',
      sender.handle || '',
      sender.kind || '',
      sender.role || '',
      sender.status || '',
      sender.avatar || null,
    ];
  }

  function reconcileCommentMsg(existing, cm, o) {
    var resolvedSender = o.resolveSender ? o.resolveSender(cm.sender) : cm.sender;
    var senderSig = o.senderSignature ? o.senderSignature(resolvedSender) : defaultSenderSignature(resolvedSender);
    var stateKey = JSON.stringify([cm.id, cm.body, cm.state, cm.state_reason || '', cm.progress, cm.deliveries, cm.reactions, senderSig, o.handles]);
    if (existing && existing.dataset.stateKey === stateKey) return existing;

    var node = existing || el('div', { class: 'comment-msg', 'data-comment-msg-id': String(cm.id) });
    node.dataset.stateKey = stateKey;
    node.textContent = '';

    var avNode = typeof o.renderAvatar === 'function' && resolvedSender ? o.renderAvatar(resolvedSender) : null;
    var who = renderPersonLabel(resolvedSender, o.viewerId);
    var head = el('div', { class: 'comment-msg-head' },
      avNode,
      el('strong', { text: who }),
      resolvedSender && resolvedSender.kind === 'guest' ? el('span', { class: 'pill', text: 'Guest' }) : null,
      el('span', { class: 'muted', text: o.formatTime ? o.formatTime(cm.created_at) : '' })
    );
    node.appendChild(head);

    var bodyEl = el('div', { class: 'comment-msg-body' });
    if (o.renderMarkdown) {
      bodyEl.appendChild(o.renderMarkdown(cm.body || '', cm, o.handles));
    } else {
      bodyEl.textContent = cm.body || '';
    }
    node.appendChild(bodyEl);

    if (!o.isGuest) {
      var statusNode = typeof o.renderDeliveries === 'function'
        ? o.renderDeliveries(cm)
        : renderDefaultDeliveryStatus(cm);
      if (statusNode) node.appendChild(statusNode);
    }
    return node;
  }

  function resolveTargetId(targetInfo, currentId) {
    if (!targetInfo || !targetInfo.showSelector) return null;
    var opts = targetInfo.options || [];
    if (currentId != null && opts.some(function (opt) { return Number(opt.id) === Number(currentId); })) {
      return Number(currentId);
    }
    return targetInfo.defaultTarget ? Number(targetInfo.defaultTarget.id) : null;
  }

  function syncReplyFormMeta(form, tid, targetInfo, o) {
    var draft = o.drafts && o.drafts.get(tid);
    var nextVal = resolveTargetId(targetInfo, draft && draft.targetId);
    if (!targetInfo.showSelector && draft && !o.fetching) draft.targetId = null;
    form.dataset.targetId = nextVal != null ? String(nextVal) : '';
    var replyTa = form.querySelector('.comment-reply-input');
    if (replyTa) {
      replyTa.placeholder = 'Reply\u2026';
      replyTa.setAttribute('aria-keyshortcuts', 'Control+Enter Meta+Enter');
    }
    if (typeof o.syncRecipient === 'function') {
      o.syncRecipient(form, targetInfo, nextVal, function (pickedId) {
        form.dataset.targetId = pickedId != null ? String(pickedId) : '';
        if (o.onDraftChange) o.onDraftChange(tid, { targetId: pickedId });
      });
    }
  }

  function syncDraftBoxMeta(box, pending, targetInfo, o) {
    box.dataset.guestNoAgents = o.guestNoAgents ? '1' : '0';
    if (targetInfo.showSelector) {
      pending.targetId = resolveTargetId(targetInfo, pending.targetPicked ? pending.targetId : null);
    } else if (!o.fetching) {
      pending.targetId = null;
    }
    box.dataset.targetId = pending.targetId != null ? String(pending.targetId) : '';
    var ta = box.querySelector('.comment-draft-input');
    if (ta) {
      ta.placeholder = 'Add comment\u2026';
      ta.setAttribute('aria-keyshortcuts', 'Control+Enter Meta+Enter');
    }
    if (typeof o.syncRecipient === 'function') {
      o.syncRecipient(box, targetInfo, pending.targetId, function (pickedId) {
        pending.targetId = pickedId != null ? Number(pickedId) : null;
        pending.targetPicked = pickedId != null;
        box.dataset.targetId = pending.targetId != null ? String(pending.targetId) : '';
      });
    }
  }

  // Let the textarea handle line breaks natively, including selection replacement and undo.
  function composerKey(ev, ta, mention, send, cancel) {
    if (ev.isComposing || ev.keyCode === 229) return;
    const sendCombo = ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey);
    if (sendCombo && ev.repeat) { ev.preventDefault(); return; }
    if (mention?.(ev, ta)) return;
    if (sendCombo) {
      ev.preventDefault();
      send();
    } else if (ev.key === 'Escape' && cancel) {
      ev.preventDefault();
      cancel();
    }
  }

  function buildComposerChrome(ta, errEl, sendBtn) {
    var liveEl = el('span', { class: 'sr-only comment-recipient-live', 'aria-live': 'polite' });
    var keycap = el('kbd', { class: 'comment-keycap', 'aria-hidden': 'true', text: KEYCAP_TEXT });
    var end = el('div', { class: 'comment-composer-end' }, keycap, sendBtn);
    var bar = el('div', { class: 'comment-composer-bar' }, end);
    return el('div', { class: 'comment-composer' }, ta, errEl, liveEl, bar);
  }

  function buildReplyForm(tid, thread, targetInfo, o) {
    var form = el('form', { class: 'comment-reply-form' });
    var draft = (o.drafts && o.drafts.get(tid)) || {};
    var ta = el('textarea', {
      class: 'comment-reply-input',
      rows: '1',
      placeholder: 'Reply\u2026',
      'aria-keyshortcuts': 'Control+Enter Meta+Enter',
      'aria-label': 'Reply to comment on ' + clipQuoteText(thread.quote_text, 40),
    });
    ta.value = draft.body || '';
    if (draft.caret) ta.setSelectionRange(...draft.caret);
    ta.onselectionchange = () => {
      const saved = o.drafts?.get(tid);
      if (saved && ta.isConnected) saved.caret = [ta.selectionStart, ta.selectionEnd];
    };

    var errEl = el('div', { class: 'comment-form-error', role: 'alert', hidden: true });
    var sendBtn = el('button', { type: 'submit', class: 'primary solid comment-send-btn ctl-face', text: 'Send' });

    ta.addEventListener('input', function () {
      if (o.onDraftChange) o.onDraftChange(tid, { body: ta.value });
      growCommentTextarea(ta, o.growTextarea, root);
      if (o.attachMention) o.attachMention(ta, form);
      var listEl = form.closest && form.closest('.comment-body')?.querySelector('.comment-messages');
      if (listEl) {
        syncStreamScrollable(listEl);
        if (listEl._stickBottom) listEl.scrollTop = listEl.scrollHeight;
      }
    });
    ta.addEventListener('keydown', ev => composerKey(ev, ta, o.handleMentionKey,
      () => o.onSubmitReply?.(tid, form, ta, sendBtn, errEl)));
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (o.onSubmitReply) o.onSubmitReply(tid, form, ta, sendBtn, errEl);
    });

    form.appendChild(buildComposerChrome(ta, errEl, sendBtn));
    syncReplyFormMeta(form, tid, targetInfo, o);
    return form;
  }

  function buildDraftBox(pending, o) {
    var box = el('form', {
      class: 'comment-draft-box',
      'data-quote-epoch': String(pending.epoch || 0),
      'data-guest-no-agents': o.guestNoAgents ? '1' : '0',
    });
    var quoteStrip = makeQuoteStrip(pending.highlight_color || 'amber', pending.quoteText, pending.anchorSection ? ('in ' + pending.anchorSection) : '', null);
    box.appendChild(quoteStrip);
    if (pending.hasPrivate) {
      box.appendChild(el('div', {
        class: 'comment-private-warn', role: 'note',
        text: 'This widget has content private to you \u2014 quoting it makes the selected text visible to everyone in this chat.',
      }));
    }

    var targetInfo = resolveCommentTarget(o.conv, o.parentMsgForPending, null, null, o.projects, !!o.guestNoAgents);
    var ta = el('textarea', {
      class: 'comment-draft-input',
      rows: '1',
      placeholder: 'Add comment\u2026',
      'aria-keyshortcuts': 'Control+Enter Meta+Enter',
      'aria-label': 'New comment on selection',
    });
    ta.value = pending.body || '';
    if (pending.caret) ta.setSelectionRange(...pending.caret);
    ta.onselectionchange = () => { pending.caret = [ta.selectionStart, ta.selectionEnd]; };
    var errEl = el('div', { class: 'comment-form-error', role: 'alert', hidden: !pending.error, text: pending.error || '' });
    var sendBtn = el('button', { type: 'submit', class: 'primary solid comment-send-btn ctl-face', text: 'Send' });

    ta.addEventListener('input', function () {
      pending.body = ta.value;
      growCommentTextarea(ta, o.growTextarea, root);
      if (o.attachMention) o.attachMention(ta, box);
    });
    ta.addEventListener('keydown', ev => composerKey(ev, ta, o.handleMentionKey,
      () => o.onSubmitCreate?.(ta, sendBtn, errEl), o.onCancelCreate));
    box.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (o.onSubmitCreate) o.onSubmitCreate(ta, sendBtn, errEl);
    });

    box.appendChild(buildComposerChrome(ta, errEl, sendBtn));
    syncDraftBoxMeta(box, pending, targetInfo, o);
    return box;
  }

  function create(deps) {
    var d = deps || {};
    var expanded = new Set();
    var dismissedOpen = new Set();
    var loaded = new Map();
    var drafts = new Map();
    var pending = null;
    var epoch = 0;
    var convEpoch = 0;
    var loadSeqs = new Map();
    var pendingLoadOpts = new Map();
    var focusThreadId = null;
    var mentionState = { open: false, ta: null, items: [], sel: 0, q: null, listEl: null, cleanup: null };
    var activePopover = null;
    var fromChooser = false;
    var chooserContext = null;
    var scrollBottomTid = null;
    var streamRO = null;
    var observedStreams = new WeakSet();
    var me = {};

    function messagesBox() {
      return typeof d.messagesBox === 'function' ? d.messagesBox() : (root.document && root.document.getElementById('messages'));
    }

    let panel, win, activeMid, activeTid, subset, hoverId, scope, candidates, candidateKey, fetching = false, fetchSeq = 0;
    const anchors = new Map();
    const bound = new WeakSet();
    const hasHighlights = root.CSS?.highlights && root.Highlight;
    let queued;

    // Task #449: a widget kept open from the Atrium can belong to a message far outside the loaded page. The window's
    // message then comes from the widget itself, from the copy the window last had, or from the server.
    let parent = null;                    // {mid, msg}: the open window's own copy
    let parentRead = null;                // {mid, failed}: reading it from the server

    function ownMsg(msg, mid) {
      const conv = d.getConv?.();
      return !!msg && msgId(msg.id) === mid
        && (msg.conversation_id == null || !conv || Number(msg.conversation_id) === Number(conv.id));
    }

    function here() { return {scope: d.scope || 'home', convId: d.getConv?.()?.id}; }

    function resolveParentMsg(v) {
      const mid = msgId(v);
      if (mid == null) return null;
      const msg = d.getMsg?.(mid) || widgetBridge?.getMsg?.(mid, here()) || (parent?.mid === mid ? parent.msg : null);
      return msg && msg.id !== mid ? {...msg, id: mid} : msg || null;
    }

    // A changed thread goes to every copy of its message: the page's, the open widget's and the window's.
    function noteThread(v, thread) {
      const mid = msgId(v);
      if (mid == null || !thread) return;
      d.updateParentThread?.(mid, thread);
      widgetBridge?.updateParentThread?.(mid, thread, here());
      if (parent?.mid === mid) {
        parent.msg = {...parent.msg, comment_threads: patchThreadList(parent.msg.comment_threads, thread)};
      }
    }

    function readParent(mid) {
      if (parentRead?.mid !== mid) {
        const job = parentRead = {mid, failed: false};
        const convId = d.getConv?.()?.id;
        const read = convId == null ? Promise.reject()
          : d.api('GET', '/api/v1/conversations/' + convId + '/messages?around=' + mid + '&limit=1');
        read.then(r => (r?.messages || []).find(m => ownMsg(m, mid)), () => null).then(hit => {
          if (parentRead !== job) return;                  // the window was closed, or shows something else by now
          if (hit) {
            parent = {mid, msg: hit};
            parentRead = null;
          } else {
            job.failed = true;
          }
          patchParentById(mid);
          syncMobileSheet();
        });
      }
      showParentRead();
    }

    // The window is never blank: it says that the message is loading, or that it could not be loaded.
    function showParentRead() {
      const state = parentRead?.failed ? 'failed' : 'loading';
      if (!panel || panel.firstChild?.dataset?.read === state) return;
      const hadFocus = panel.contains(root.document.activeElement);
      panel.classList.remove('is-chooser');
      syncHeader(pending ? 'create' : 'thread', null, null, syncOpts(null));
      panel.replaceChildren(state === 'loading'
        ? commentSkel('Loading message\u2026', { 'data-read': state })
        : el('div', {class: 'comment-load-status', role: 'alert', 'data-read': state}, el('div', {class: 'lazy-error'},
          el('span', {text: 'Could not load this message.'}),
          el('button', {class: 'ghost ctl-face comment-retry', type: 'button', text: 'Retry',
            onclick: () => { const mid = activeMid; parentRead = null; if (mid != null) readParent(mid); }}))));
      if (hadFocus) win.header.focus({preventScroll: true});
    }

    let painted = new Set(), hlBodies = new Set(), draftMark = null;
    const size = m => m.range.to - m.range.from;
    const innerFirst = (a, b) => size(a) - size(b) || b.id - a.id;        // shortest quote, then the newest

    // The open draft's quote, found again when its message was redrawn.
    function draftRange(mid) {
      if (pending?.parentMsgId !== mid) return null;
      const node = d.getMsgNode?.(mid);
      if (draftMark?.draft !== pending || draftMark.node !== node || !draftMark.range?.startContainer.isConnected) {
        draftMark = {draft: pending, node, range: findQuoteRange(node, pending.quoteText, pending.coords)};
      }
      return draftMark.range;
    }

    function marks(mid) {
      const out = [];
      for (const {thread: t, range} of anchors.get(mid) || []) {
        if (t.dismissed_at == null && range && !range.collapsed) {
          out.push({id: t.id, thread: t, range, color: t.highlight_color || 'amber', on: t.id === activeTid ? 'active' : ''});
        }
      }
      const range = draftRange(mid);
      if (range && !range.collapsed) out.push({id: Infinity, range, color: pending.highlight_color || 'amber', on: 'draft'});
      return out;
    }

    function notifyWidget(mid) {
      var id = mid != null ? mid : (activeMid != null ? activeMid : (pending ? pending.parentMsgId : null));
      emitWidgetState({
        scope: d.scope || 'home',
        mid: id,
        activeMid: activeMid,
        activeTid: activeTid,
        pending: pending ? {
          parentMsgId: pending.parentMsgId,
          anchorKind: pending.anchorKind,
          quoteText: pending.quoteText,
          coords: pending.coords,
          highlight_color: pending.highlight_color || 'amber',
        } : null,
      });
    }

    // Each stretch of text gets one fill, from the comment on top. The line names the comment underneath.
    function paint() {
      notifyWidget();
      if (!hasHighlights || queued) return;
      queued = root.requestAnimationFrame(() => {
        queued = null;
        const groups = new Map();
        const nextBodies = new Set();
        const put = (name, range, priority) => {
          if (!groups.has(name)) { const h = new root.Highlight(); h.priority = priority; groups.set(name, h); }
          groups.get(name).add(range);
        };
        for (const [mid, entries] of anchors) if (!entries[0]?.node.isConnected) anchors.delete(mid);
        for (const mid of new Set([...anchors.keys(), ...(pending ? [pending.parentMsgId] : [])])) {
          const list = marks(mid).sort((a, b) => !!b.on - !!a.on || innerFirst(a, b));
          const cuts = new Map();
          for (const {range: r} of list) {
            cuts.set(r.from, [r.startContainer, r.startOffset]);
            cuts.set(r.to, [r.endContainer, r.endOffset]);
          }
          const at = [...cuts.keys()].sort((a, b) => a - b);
          for (let i = 1; i < at.length; i++) {
            const [top, ...rest] = list.filter(m => m.range.from <= at[i - 1] && m.range.to >= at[i]);
            if (!top) continue;
            const seg = top.range.cloneRange();
            seg.setStart(...cuts.get(at[i - 1]));
            seg.setEnd(...cuts.get(at[i]));
            const startNode = seg.startContainer;
            const bodyEl = (startNode.nodeType === 1 ? startNode : startNode.parentElement)?.closest?.('.msg-body');
            if (bodyEl) nextBodies.add(bodyEl);
            const state = top.on || (top.id === hoverId ? 'hover' : rest.some(m => m.color === top.color) ? 'deep' : '');
            put('lyra-comment-' + top.color + (state && '-' + state), seg, 0);
            const under = !top.on && top.id !== hoverId && rest.find(m => m.color !== top.color);
            if (under) put('lyra-comment-' + under.color + '-under', seg, 1);
          }
        }
        for (const b of hlBodies) if (!nextBodies.has(b)) b.classList.remove('has-hl');
        for (const b of nextBodies) if (!hlBodies.has(b)) b.classList.add('has-hl');
        hlBodies = nextBodies;
        for (const name of painted) if (!groups.has(name)) root.CSS.highlights.delete(name);
        for (const [name, h] of groups) root.CSS.highlights.set(name, h);
        painted = new Set(groups.keys());
      });
    }

    // Comments under the pointer, innermost first: what the click opens is what the hover shows.
    function hits(ev, mid) {
      const doc = ev.target.ownerDocument, x = ev.clientX, y = ev.clientY;
      const pos = doc.caretPositionFromPoint?.(x, y) || doc.caretRangeFromPoint?.(x, y);
      if (!pos) return [];
      const node = pos.offsetNode || pos.startContainer, offset = pos.offset ?? pos.startOffset;
      return marks(mid).filter(m => m.thread && m.range.isPointInRange(node, offset)
        && Array.from(m.range.getClientRects()).some(r => x >= r.left && x < r.right && y >= r.top && y < r.bottom))
        .sort(innerFirst).map(m => m.thread);
    }

    function syncMessageEl(node, msg) {
      const mid = msgId(msg.id) ?? msg.id, threads = msg.comment_threads || [];
      const button = syncCommentBadge(node, msg, threads.length ? syncOpts(msg) : null);
      const removed = !threads.length && anchors.delete(mid);
      if (threads.length) anchors.set(mid, threads.map(t => ({node, thread: t, range: findQuoteRange(node, t.quote_text, t)})));
      if (button && hasHighlights && !bound.has(node)) {
        bound.add(node);
        node.addEventListener('click', ev => {
          if (ev.button || ev.ctrlKey || ev.metaKey || !ev.target.closest('.msg-body') ||
              root.getSelection()?.isCollapsed === false) return;
          const list = hits(ev, mid);
          if (!list.length) return;
          ev.preventDefault(); ev.stopPropagation();
          openList(resolveParentMsg(mid), list, node.querySelector('.comment-count'), {
            left: ev.clientX, right: ev.clientX, top: ev.clientY, bottom: ev.clientY
          });
        }, true);
        node.addEventListener('pointermove', ev => {
          const id = hits(ev, mid)[0]?.id;
          if (id !== hoverId) { hoverId = id; paint(); }
        });
        node.addEventListener('pointerleave', () => { hoverId = null; paint(); });
      }
      if (mid === activeMid) renderPanel(msg);
      if (threads.length || removed || pending?.parentMsgId === mid) paint();
      return button;
    }

    function notebook() {
      scope = JSON.stringify([d.scope || 'home', d.getViewer?.()?.id, d.getConv?.()?.id]);
      if (!notebooks.has(scope)) notebooks.set(scope, new Map());
      drafts = notebooks.get(scope);
    }

    function projectedConv() {
      const conv = d.getConv?.();
      if (!conv || !candidates) return conv;
      return {...conv, members: candidates.filter(a => a.relation === 'member').map(a => ({...a, kind: 'agent'}))};
    }

    function getCandidates(force) {
      const conv = d.getConv?.();
      if (!canWrite(conv)) return;
      const key = JSON.stringify([conv.id, conv.members, isGuestNoAgents()]);
      if (!force && key === candidateKey) return;
      candidateKey = key;
      const seq = ++fetchSeq;
      fetching = true;
      candidates = [];
      closeMention();
      d.api('GET', '/api/v1/conversations/' + conv.id + '/comment-mention-candidates').then(rows => {
        if (seq !== fetchSeq || d.getConv?.()?.id !== conv.id) return;
        fetching = false;
        candidates = Array.isArray(rows) ? rows : [];
        if (activeMid) patchParentById(activeMid);
        syncMobileSheet();
        refreshOpenMention();
      }).catch(() => {
        if (seq === fetchSeq) { candidateKey = null; fetching = false; }
      });
    }

    function people(q) {
      const needle = String(q || '').toLowerCase();
      const agents = (candidates || []).filter(a => a.handle.startsWith(needle)
        || a.display_name?.toLowerCase().includes(needle));
      return [...(d.mentionCandidates?.(q) || []), ...agents.filter(a => a.relation === 'member'),
        ...agents.filter(a => a.relation === 'observer')];
    }

    const explicit = text => root.LyraBoard?.extractMentions(text) || [];

    function closePopover(restoreFocus) {
      if (!activePopover) return;
      var p = activePopover;
      activePopover = null;
      try { p.cleanup(); } catch (_e) {}
      try {
        if (p.el && p.el.matches && p.el.matches(':popover-open') && typeof p.el.hidePopover === 'function') {
          p.el.hidePopover();
        }
      } catch (_e) {}
      if (p.el && p.el.parentNode) p.el.remove();
      if (p.trigger && p.trigger.setAttribute) p.trigger.setAttribute('aria-expanded', 'false');
      if (restoreFocus && p.trigger && p.trigger.isConnected && typeof p.trigger.focus === 'function') {
        p.trigger.focus({ preventScroll: true });
      }
    }

    function positionPopover(trigger, pop, preferAbove) {
      if (typeof pop.showPopover === 'function') {
        try { pop.showPopover(); } catch (_e) {}
      }
      var tr = trigger.getBoundingClientRect ? trigger.getBoundingClientRect() : { left: 8, top: 8, bottom: 36, right: 36 };
      var pr = pop.getBoundingClientRect ? pop.getBoundingClientRect() : { width: 156, height: 180 };
      var vw = root.innerWidth || (root.document && root.document.documentElement.clientWidth) || 1024;
      var vh = root.innerHeight || (root.document && root.document.documentElement.clientHeight) || 768;
      var pad = 8, gap = 4;
      var w = pr.width || 156;
      var h = pr.height || 180;
      var left = Math.max(pad, Math.min(tr.left, vw - w - pad));
      var top;
      if (preferAbove) {
        top = (tr.top - gap - h >= pad) ? (tr.top - gap - h) : (tr.bottom + gap);
      } else {
        top = (tr.bottom + gap + h <= vh - pad) ? (tr.bottom + gap) : (tr.top - gap - h);
      }
      top = Math.max(pad, Math.min(top, Math.max(pad, vh - h - pad)));
      pop.style.left = Math.round(left) + 'px';
      pop.style.top = Math.round(top) + 'px';
    }

    function mountPopover(container, trigger, pop, kind, preferAbove, opts) {
      closePopover(false);
      closeMention();
      container.appendChild(pop);
      trigger.setAttribute('aria-expanded', 'true');
      positionPopover(trigger, pop, preferAbove);

      var items = Array.from(pop.querySelectorAll(opts.itemSelector));
      var initial = Math.max(0, opts.initialIndex || 0);
      var moveFocus = function (idx) {
        if (!items.length) return;
        var next = (idx + items.length) % items.length;
        items[next].focus({ preventScroll: true });
        if (typeof items[next].scrollIntoView === 'function') {
          items[next].scrollIntoView({ block: 'nearest' });
        }
      };

      var onPointerDown = function (ev) {
        if (pop.contains(ev.target) || trigger.contains(ev.target)) return;
        closePopover(false);
      };
      var onScroll = function (ev) {
        if (pop.contains(ev.target)) return;
        closePopover(false);
      };
      var onResize = function () { closePopover(false); };
      var onKeyDown = function (ev) {
        if (ev.isComposing || ev.keyCode === 229) return;
        var cur = items.indexOf(root.document && root.document.activeElement);
        if (ev.key === 'Escape') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          closePopover(true);
        } else if (ev.key === 'Tab') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          closePopover(true);
        } else if (ev.key === 'ArrowDown') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          moveFocus(cur < 0 ? 0 : cur + 1);
        } else if (ev.key === 'ArrowUp') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          moveFocus(cur < 0 ? items.length - 1 : cur - 1);
        } else if (ev.key === 'Home') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          moveFocus(0);
        } else if (ev.key === 'End') {
          ev.preventDefault(); ev.stopImmediatePropagation();
          moveFocus(items.length - 1);
        } else if ((ev.key === 'Enter' || ev.key === ' ') && cur >= 0) {
          ev.preventDefault(); ev.stopImmediatePropagation();
          items[cur].click();
        }
      };
      var doc = root.document;
      if (doc) {
        doc.addEventListener('pointerdown', onPointerDown, true);
        doc.addEventListener('scroll', onScroll, true);
      }
      root.addEventListener('resize', onResize);
      root.addEventListener('keydown', onKeyDown, true);
      activePopover = {
        el: pop,
        trigger: trigger,
        kind: kind,
        container: container,
        cleanup: function () {
          if (doc) {
            doc.removeEventListener('pointerdown', onPointerDown, true);
            doc.removeEventListener('scroll', onScroll, true);
          }
          root.removeEventListener('resize', onResize);
          root.removeEventListener('keydown', onKeyDown, true);
        },
      };
      moveFocus(initial);
    }

    function applyColorSelection(obj, isThread, next, trigger) {
      var prev = obj.highlight_color || 'amber';
      obj.highlight_color = next;
      if (trigger) {
        trigger.dataset.color = next;
        trigger.setAttribute('aria-label', 'Highlight color: ' + colorLabel(next));
        var dot = trigger.querySelector('.comment-swatch-dot');
        if (dot) dot.dataset.color = next;
      }
      var quoteEl = isThread
        ? (panel && panel.querySelector('.comment-quote'))
        : (pending && pending.sheet
          ? (root.document && root.document.getElementById('comment-sheet-quote'))
          : (panel && panel.querySelector('.comment-quote')));
      if (quoteEl) quoteEl.dataset.color = next;
      paint();
      if (!isThread) return;
      var version = convEpoch;
      d.api('PATCH', '/api/v1/comment-threads/' + obj.id, { highlight_color: next }).then(function (r) {
        if (version !== convEpoch) return;
        if (r && r.thread && d.updateParentThread) d.updateParentThread(obj.parent_message_id, r.thread);
        patchParentById(obj.parent_message_id);
      }).catch(function (e) {
        if (version !== convEpoch) return;
        obj.highlight_color = prev;
        if (trigger && trigger.isConnected) {
          trigger.dataset.color = prev;
          trigger.setAttribute('aria-label', 'Highlight color: ' + colorLabel(prev));
          var dot2 = trigger.querySelector('.comment-swatch-dot');
          if (dot2) dot2.dataset.color = prev;
        }
        patchParentById(obj.parent_message_id);
        d.toast?.((e && e.message) || 'Color update failed.', 'bad');
      });
    }

    function openSwatchMenu(container, trigger, obj, isThread) {
      if (activePopover && activePopover.kind === 'swatch' && activePopover.trigger === trigger) {
        closePopover(true);
        return;
      }
      var current = obj.highlight_color || 'amber';
      var pop = el('div', {
        class: 'comment-swatch-menu',
        popover: 'manual',
        role: 'menu',
        'aria-label': 'Highlight color',
      }, COLORS.map(function (c) {
        var checked = c === current;
        return el('button', {
          type: 'button',
          class: 'comment-swatch-opt',
          role: 'menuitemradio',
          'data-color': c,
          'aria-checked': String(checked),
          onclick: function (ev) {
            ev.stopPropagation();
            closePopover(true);
            if (c !== (obj.highlight_color || 'amber')) {
              applyColorSelection(obj, isThread, c, trigger);
            }
          },
        },
        el('span', { class: 'comment-swatch-dot', 'data-color': c, 'aria-hidden': 'true' }),
        el('span', { class: 'comment-opt-label', text: colorLabel(c) }),
        el('span', { class: 'comment-opt-check', 'aria-hidden': 'true', text: checked ? '\u2713' : '' }));
      }));
      mountPopover(container, trigger, pop, 'swatch', false, {
        itemSelector: '[role="menuitemradio"]',
        initialIndex: Math.max(0, COLORS.indexOf(current)),
      });
    }

    function openRecipientMenu(container, trigger, targetInfo, selectedId, onPick) {
      if (activePopover && activePopover.kind === 'recipient' && activePopover.trigger === trigger) {
        closePopover(true);
        return;
      }
      var opts = (targetInfo && targetInfo.options) || [];
      if (!opts.length) return;
      var curIdx = opts.findIndex(function (opt) { return Number(opt.id) === Number(selectedId); });
      var pop = el('div', {
        class: 'comment-recipient-menu',
        popover: 'manual',
        role: 'listbox',
        'aria-label': 'Target agent',
      }, opts.map(function (opt) {
        var isSel = Number(opt.id) === Number(selectedId);
        var av = typeof d.renderAvatar === 'function' ? d.renderAvatar(opt) : null;
        return el('button', {
          type: 'button',
          class: 'comment-recipient-opt' + (isSel ? ' is-active' : ''),
          role: 'option',
          'data-target-id': String(opt.id),
          'aria-selected': String(isSel),
          onclick: function (ev) {
            ev.stopPropagation();
            closePopover(true);
            if (onPick) onPick(Number(opt.id));
            var ownerForm = trigger.closest && trigger.closest('form');
            if (ownerForm) syncRecipient(ownerForm, targetInfo, Number(opt.id), onPick);
          },
        },
        av,
        el('span', { class: 'comment-opt-label', text: opt.display_name || opt.handle }),
        opt.handle ? el('span', { class: 'comment-opt-handle', text: '@' + opt.handle }) : null,
        el('span', { class: 'comment-opt-check', 'aria-hidden': 'true', text: isSel ? '\u2713' : '' }));
      }));
      mountPopover(container, trigger, pop, 'recipient', true, {
        itemSelector: '[role="option"]',
        initialIndex: curIdx >= 0 ? curIdx : 0,
      });
    }

    function computeRecipientDisplay(form, targetInfo, selectedId) {
      var ta = form.querySelector('textarea');
      var names = explicit(ta ? ta.value : '');
      if (names.length) {
        var known = people('');
        var labels = names.map(function (h) {
          var hit = known.find(function (p) { return p.handle === h; });
          return '@' + (hit ? hit.handle : h);
        });
        var text = 'Notify ' + labels.join(', ');
        return {
          show: true,
          interactive: !!(targetInfo && targetInfo.showSelector),
          text: text,
          aria: 'Recipients: ' + text,
          avatar: null,
          targetId: selectedId,
          liveText: text,
        };
      }
      if (targetInfo && targetInfo.showSelector) {
        var opts = targetInfo.options || [];
        var chosen = opts.find(function (x) { return Number(x.id) === Number(selectedId); }) || targetInfo.defaultTarget || opts[0];
        if (!chosen) return { show: false, liveText: 'No agents' };
        var lbl = 'To ' + (chosen.display_name || chosen.handle || 'Agent');
        return {
          show: true,
          interactive: true,
          text: lbl,
          aria: 'Recipients: ' + lbl,
          avatar: chosen,
          targetId: Number(chosen.id),
          liveText: lbl,
        };
      }
      if (targetInfo && targetInfo.defaultTarget) {
        var dm = targetInfo.defaultTarget;
        var dmLbl = 'To ' + (dm.display_name || dm.handle || 'Agent');
        return {
          show: true,
          interactive: false,
          text: dmLbl,
          aria: 'Recipients: ' + dmLbl,
          avatar: dm,
          targetId: null,
          liveText: dmLbl,
        };
      }
      return { show: false, liveText: 'No agents' };
    }

    function syncRecipient(form, targetInfo, selectedId, onPick) {
      if (!form) return;
      var bar = form.querySelector('.comment-composer-bar');
      var liveEl = form.querySelector('.comment-recipient-live');
      var info = computeRecipientDisplay(form, targetInfo, selectedId);
      if (liveEl && liveEl.textContent !== info.liveText) liveEl.textContent = info.liveText;
      if (!bar) return;

      var existing = bar.querySelector('.comment-recipient');
      if (!info.show) {
        if (existing) {
          if (activePopover && activePopover.trigger === existing) closePopover(false);
          existing.remove();
        }
        return;
      }
      var wantTag = info.interactive ? 'BUTTON' : 'SPAN';
      var chip = existing;
      if (!chip || chip.tagName !== wantTag) {
        if (existing) {
          if (activePopover && activePopover.trigger === existing) closePopover(false);
          existing.remove();
        }
        chip = info.interactive
          ? el('button', {
            type: 'button',
            class: 'comment-recipient ctl-face',
            'aria-haspopup': 'listbox',
            'aria-expanded': 'false',
          })
          : el('span', { class: 'comment-recipient is-static' });
        bar.insertBefore(chip, bar.firstChild);
      }
      chip.setAttribute('aria-label', info.aria);
      chip.dataset.targetId = info.targetId != null ? String(info.targetId) : '';
      var avSig = info.avatar ? (info.avatar.id + ':' + (info.avatar.display_name || '')) : '';
      if (chip.dataset.renderSig !== info.text + '|' + avSig + '|' + (info.interactive ? '1' : '0')) {
        chip.dataset.renderSig = info.text + '|' + avSig + '|' + (info.interactive ? '1' : '0');
        chip.textContent = '';
        if (info.avatar && typeof d.renderAvatar === 'function') {
          var av = d.renderAvatar(info.avatar);
          if (av) chip.appendChild(av);
        }
        chip.appendChild(el('span', { class: 'comment-recipient-text', text: info.text }));
        if (info.interactive) {
          chip.appendChild(el('span', { class: 'comment-recipient-chev', 'aria-hidden': 'true', text: '\u25be' }));
        }
      }
      if (info.interactive) {
        chip.onclick = function () {
          var hostDialog = (form.closest && form.closest('dialog')) || (win && win.shell) || root.document.body;
          var curSel = chip.dataset.targetId ? Number(chip.dataset.targetId) : info.targetId;
          openRecipientMenu(hostDialog, chip, targetInfo, curSel, onPick);
        };
      }
    }

    function refreshFormRecipient(form) {
      if (!form) return;
      var conv = projectedConv();
      var projects = d.getProjects ? d.getProjects() : [];
      var noAgents = isGuestNoAgents();
      if (form.id === 'comment-sheet-form') {
        if (!pending) return;
        var pmSheet = resolveParentMsg(pending.parentMsgId);
        var tiSheet = resolveCommentTarget(conv, pmSheet, null, null, projects, noAgents);
        syncRecipient(form, tiSheet, pending.targetId, function (pickedId) {
          pending.targetId = pickedId;
          pending.targetPicked = pickedId != null;
        });
        return;
      }
      if (form.classList && form.classList.contains('comment-draft-box')) {
        if (!pending) return;
        var pmDraft = resolveParentMsg(pending.parentMsgId);
        var tiDraft = resolveCommentTarget(conv, pmDraft, null, null, projects, noAgents);
        syncRecipient(form, tiDraft, pending.targetId, function (pickedId) {
          pending.targetId = pickedId;
          pending.targetPicked = pickedId != null;
          form.dataset.targetId = pickedId != null ? String(pickedId) : '';
        });
        return;
      }
      if (activeTid != null) {
        var entry = loaded.get(activeTid);
        var pmReply = resolveParentMsg(activeMid);
        var th = (pmReply && (pmReply.comment_threads || []).find(function (t) { return t.id === activeTid; })) || (entry && entry.thread);
        var tiReply = resolveCommentTarget(conv, pmReply, th, (entry && entry.messages) || [], projects, noAgents);
        var saved = drafts.get(activeTid);
        var curId = resolveTargetId(tiReply, saved && saved.targetId);
        syncRecipient(form, tiReply, curId, function (pickedId) {
          form.dataset.targetId = pickedId != null ? String(pickedId) : '';
          var prev = drafts.get(activeTid) || {};
          drafts.set(activeTid, Object.assign({}, prev, { targetId: pickedId }));
        });
      }
    }

    function closeMention() {
      try { if (mentionState.cleanup) mentionState.cleanup(); } catch (_e) {}
      try {
        if (mentionState.listEl && mentionState.listEl.matches && mentionState.listEl.matches(':popover-open')
            && typeof mentionState.listEl.hidePopover === 'function') {
          mentionState.listEl.hidePopover();
        }
      } catch (_e) {}
      if (mentionState.listEl && mentionState.listEl.parentNode) {
        mentionState.listEl.remove();
      }
      if (mentionState.ta) {
        mentionState.ta.removeAttribute('aria-activedescendant');
        mentionState.ta.removeAttribute('aria-controls');
      }
      mentionState = { open: false, ta: null, items: [], sel: 0, q: null, listEl: null, cleanup: null };
    }

    function positionMentionList() {
      if (!mentionState.open || !mentionState.listEl || !mentionState.ta || !mentionState.ta.isConnected) return;
      var list = mentionState.listEl;
      var ta = mentionState.ta;
      if (typeof list.showPopover === 'function') {
        try {
          if (!list.matches || !list.matches(':popover-open')) list.showPopover();
        } catch (_e) {}
      }
      var anchorEl = (ta.closest && ta.closest('.comment-composer')) || ta;
      var ar = anchorEl.getBoundingClientRect ? anchorEl.getBoundingClientRect() : null;
      if (!ar || (!ar.width && !ar.height)) return;
      var vv = root.visualViewport;
      var vx = vv ? (vv.offsetLeft || 0) : 0;
      var vy = vv ? (vv.offsetTop || 0) : 0;
      var vw = (vv && vv.width) || root.innerWidth || (root.document && root.document.documentElement.clientWidth) || 1024;
      var vh = (vv && vv.height) || root.innerHeight || (root.document && root.document.documentElement.clientHeight) || 768;
      var pad = 6, gap = 4;
      var width = Math.min(Math.max(ar.width, 180), Math.max(120, vw - pad * 2));
      var left = Math.max(vx + pad, Math.min(ar.left, vx + vw - width - pad));
      var spaceAbove = Math.max(0, ar.top - (vy + pad) - gap);
      var spaceBelow = Math.max(0, (vy + vh - pad) - ar.bottom - gap);
      var placeAbove = spaceAbove >= 96 || spaceAbove >= spaceBelow;
      var availSpace = placeAbove ? spaceAbove : spaceBelow;
      var maxH = Math.max(44, Math.min(168, Math.floor(availSpace)));
      list.style.width = Math.round(width) + 'px';
      list.style.left = Math.round(left) + 'px';
      list.style.maxHeight = maxH + 'px';
      var measuredH = list.getBoundingClientRect ? list.getBoundingClientRect().height : 0;
      var h = Math.min(measuredH || maxH, maxH);
      var rawTop = placeAbove ? (ar.top - gap - h) : (ar.bottom + gap);
      var top = Math.max(vy + pad, Math.min(rawTop, Math.max(vy + pad, vy + vh - pad - h)));
      list.style.top = Math.round(top) + 'px';
    }

    function attachMention(ta, container) {
      refreshFormRecipient(container);
      var conv = d.getConv ? d.getConv() : null;
      if (!conv || ta.selectionStart !== ta.selectionEnd) {
        closeMention();
        return;
      }
      var q = d.mentionQuery ? d.mentionQuery(ta.value, ta.selectionStart) : null;
      var items = q ? people(q.query) : [];
      if (!q || !items.length) {
        closeMention();
        return;
      }
      if (activePopover) closePopover(false);
      var prevHandle = mentionState.open && mentionState.ta === ta && mentionState.items[mentionState.sel]
        ? mentionState.items[mentionState.sel].handle : null;
      if (!mentionState.listEl || mentionState.ta !== ta) {
        closeMention();
        var list = el('ul', {
          id: 'comment-mention-list',
          class: 'mention-list comment-mention-list',
          popover: 'manual',
          role: 'listbox',
          'aria-label': 'Mention member',
        });
        var comp = container.querySelector('.comment-composer');
        if (comp) container.insertBefore(list, comp);
        else container.appendChild(list);
        var doc = root.document;
        var onOutside = function (ev) {
          if (list.contains(ev.target) || ev.target === ta) return;
          closeMention();
        };
        if (doc) doc.addEventListener('pointerdown', onOutside, true);
        mentionState.listEl = list;
        mentionState.cleanup = function () {
          if (doc) doc.removeEventListener('pointerdown', onOutside, true);
        };
      }
      mentionState.open = true;
      mentionState.ta = ta;
      mentionState.items = items;
      mentionState.q = q;
      var idx = prevHandle ? items.findIndex(function (p) { return p.handle === prevHandle; }) : -1;
      mentionState.sel = idx >= 0 ? idx : 0;
      renderMentionList();
    }

    function refreshOpenMention() {
      var doc = root.document;
      if (mentionState.open && mentionState.ta && mentionState.ta.isConnected) {
        var ownerForm = (mentionState.listEl && mentionState.listEl.parentNode)
          || (mentionState.ta.closest && mentionState.ta.closest('form'));
        if (ownerForm) {
          attachMention(mentionState.ta, ownerForm);
          return;
        }
      }
      var active = doc && doc.activeElement;
      if (active && active.isConnected && typeof active.matches === 'function'
          && active.matches('.comment-draft-input, .comment-reply-input, #comment-sheet-body')) {
        var form = active.closest && active.closest('form');
        if (form) attachMention(active, form);
      } else if (mentionState.open) {
        closeMention();
      }
    }

    function pickMention(idx) {
      if (!mentionState.open || !mentionState.items[idx] || !mentionState.ta || !mentionState.q) return;
      var ta = mentionState.ta;
      var handle = mentionState.items[idx].handle;
      var before = ta.value.slice(0, mentionState.q.start);
      var after = ta.value.slice(mentionState.q.end);
      var insert = '@' + handle + ' ';
      ta.value = before + insert + after;
      var pos = before.length + insert.length;
      ta.setSelectionRange(pos, pos);
      closeMention();
      ta.dispatchEvent(new Event('input', { bubbles: true }));
      growCommentTextarea(ta, d.growTextarea, root);
      ta.focus();
    }

    function renderMentionList() {
      if (!mentionState.open || !mentionState.listEl) return;
      var list = mentionState.listEl;
      list.textContent = '';
      mentionState.items.forEach(function (p, i) {
        const observer = p.relation === 'observer';
        if (!i || observer !== (mentionState.items[i - 1].relation === 'observer')) {
          list.append(el('li', {class: 'comment-group muted', role: 'presentation',
            text: observer ? 'Observers \u00b7 Can view this chat \u00b7 replies here' : 'Members'}));
        }
        var opt = el('li', {
          id: 'comment-mention-opt-' + i,
          role: 'option',
          class: 'mention-item',
          'data-handle': p.handle,
          'aria-selected': String(i === mentionState.sel),
          onmousedown: ev => ev.preventDefault(),
          onclick: () => pickMention(i),
        }, el('span', { class: 'mention-name', text: p.display_name || p.handle }),
          el('span', { class: 'mention-handle', text: '@' + p.handle }));
        list.appendChild(opt);
      });
      mentionState.ta.setAttribute('aria-controls', 'comment-mention-list');
      mentionState.ta.setAttribute('aria-activedescendant', 'comment-mention-opt-' + mentionState.sel);
      positionMentionList();
      const item = list.querySelector('[aria-selected="true"]');
      if (!item) return;
      if (mentionState.sel === 0) {
        list.scrollTop = 0;
      } else if (list.scrollHeight > list.clientHeight) {
        const row = item.getBoundingClientRect(), top = list.getBoundingClientRect().top + list.clientTop;
        if (row.top < top) list.scrollTop += Math.floor(row.top - top);
        else if (row.bottom > top + list.clientHeight) list.scrollTop += Math.ceil(row.bottom - top - list.clientHeight);
      }
    }

    function handleMentionKey(ev, ta) {
      if (!mentionState.open || mentionState.ta !== ta) return false;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        var n = mentionState.items.length;
        mentionState.sel = (mentionState.sel + (ev.key === 'ArrowDown' ? 1 : n - 1)) % n;
        renderMentionList();
        return true;
      }
      if (ev.key === 'Enter' || ev.key === 'Tab') {
        ev.preventDefault();
        pickMention(mentionState.sel);
        return true;
      }
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeMention();
        return true;
      }
      return false;
    }

    function isGuestNoAgents() {
      if (d.guestNoAgents) return !!d.guestNoAgents();
      var curViewer = d.getViewer ? d.getViewer() : {};
      return !!(d.isGuest && d.isGuest() && !curViewer.can_message_agents);
    }

    function canWrite(conv) {
      return !!(conv && !conv.read_only && conv.kind !== 'agent_agent' && (!d.canWrite || d.canWrite(conv)));
    }

    function bindStream(listEl) {
      if (!listEl || observedStreams.has(listEl)) return;
      observedStreams.add(listEl);
      listEl.addEventListener('scroll', function () {
        listEl._stickBottom = (listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight <= NEAR_BOTTOM_PX);
        syncStreamScrollable(listEl);
        if (activePopover) closePopover(false);
      }, { passive: true });
      if (typeof root.ResizeObserver === 'function') {
        if (!streamRO) {
          streamRO = new root.ResizeObserver(function (entries) {
            for (var i = 0; i < entries.length; i++) syncStreamScrollable(entries[i].target);
          });
        }
        streamRO.observe(listEl);
      }
    }

    function syncStreamAfterLayout() {
      var listEl = panel && panel.querySelector('.comment-messages');
      if (!listEl) return;
      syncStreamScrollable(listEl);
      if (listEl._stickBottom) listEl.scrollTop = listEl.scrollHeight;
    }

    function jumpToMessageQuote(parentMsg, thread) {
      if (thread && thread.anchor_kind === 'widget' && widgetBridge && typeof widgetBridge.jump === 'function') {
        widgetBridge.jump(parentMsg, thread);
        return;
      }
      var node = parentMsg && d.getMsgNode ? d.getMsgNode(parentMsg.id) : null;
      if (!node) return;
      if (typeof node.scrollIntoView === 'function') {
        node.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
      hoverId = thread && thread.id;
      paint();
      node.classList.add('is-comment-quote-active');
      setTimeout(function () {
        if (hoverId === (thread && thread.id)) { hoverId = null; paint(); }
        node.classList.remove('is-comment-quote-active');
      }, 1400);
    }

    function syncOpts(parentMsg) {
      var conv = projectedConv();
      var convMeta = conv && d.getConvMeta ? d.getConvMeta(conv.id) : null;
      var viewer = d.getViewer ? d.getViewer() : {};
      var canChat = canWrite(conv);
      return {
        fetching,
        expanded: expanded,
        dismissedOpen: dismissedOpen,
        loaded: loaded,
        drafts: drafts,
        pending: pending,
        focusThreadId: focusThreadId,
        conv: conv,
        convLastRead: convMeta ? convMeta.last_read_message_id : 0,
        projects: d.getProjects ? d.getProjects() : [],
        parentMsgForPending: parentMsg,
        viewerId: viewer.id,
        isGuest: !!(d.isGuest && d.isGuest()),
        guestNoAgents: isGuestNoAgents(),
        canReply: canChat,
        canToggleDismiss: function (thread) {
          if (!canChat) return false;
          if (d.isGuest && d.isGuest()) {
            return !!(thread.created_by && Number(thread.created_by.id) === Number(viewer.id));
          }
          return true;
        },
        formatTime: d.formatTime,
        openList: openList,
        handles: people('').map(p => p.handle),
        renderMarkdown: d.renderMarkdown,
        renderDeliveries: d.renderDeliveries,
        growTextarea: d.growTextarea,
        resolveSender: d.resolveSender,
        renderAvatar: d.renderAvatar,
        senderSignature: d.senderSignature,
        onToggleThread: node => node?.scrollIntoView({block: 'nearest'}),
        onSetDismissed: function (tid, dismissed) { setDismissed(tid, dismissed); },
        onDraftChange: function (tid, patch) {
          var prev = drafts.get(tid) || {};
          drafts.set(tid, Object.assign({}, prev, patch));
        },
        onSubmitReply: function (tid, form, ta, sendBtn, errEl) { submitReply(tid, form, ta, sendBtn, errEl); },
        onCancelCreate: function () { cancelCreate(); },
        onSubmitCreate: function (ta, sendBtn, errEl) { submitCreate(ta, sendBtn, errEl); },
        attachMention: attachMention,
        handleMentionKey: handleMentionKey,
        syncRecipient: syncRecipient,
        bindStream: bindStream,
        onJumpQuote: jumpToMessageQuote,
        shouldScrollBottom: function (tid) {
          if (scrollBottomTid === tid) {
            scrollBottomTid = null;
            return true;
          }
          return false;
        },
      };
    }

    function ensureSwatchControl(parent, obj, isThread, editable, hostDialog) {
      var color = obj.highlight_color || 'amber';
      var existing = parent.querySelector('.comment-swatch, .comment-swatch-static');
      if (!editable) {
        if (existing && existing.classList.contains('comment-swatch-static')) {
          existing.dataset.color = color;
          var sDot = existing.querySelector('.comment-swatch-dot');
          if (sDot) sDot.dataset.color = color;
          return existing;
        }
        if (existing) existing.remove();
        var staticEl = el('span', { class: 'comment-swatch-static', 'data-color': color, 'aria-hidden': 'true' },
          el('span', { class: 'comment-swatch-dot', 'data-color': color }));
        return staticEl;
      }
      var btn = existing && existing.classList.contains('comment-swatch') ? existing : null;
      if (!btn) {
        if (existing) existing.remove();
        btn = el('button', {
          type: 'button',
          class: 'comment-head-btn comment-swatch ctl-face',
          'aria-haspopup': 'menu',
          'aria-expanded': 'false',
          'data-color': color,
          'aria-label': 'Highlight color: ' + colorLabel(color),
          title: 'Highlight color: ' + colorLabel(color),
        }, el('span', { class: 'comment-swatch-dot', 'data-color': color, 'aria-hidden': 'true' }));
      } else {
        btn.dataset.color = color;
        btn.setAttribute('aria-label', 'Highlight color: ' + colorLabel(color));
        btn.setAttribute('title', 'Highlight color: ' + colorLabel(color));
        var dot = btn.querySelector('.comment-swatch-dot');
        if (dot) dot.dataset.color = color;
      }
      btn.onclick = function (ev) {
        ev.stopPropagation();
        openSwatchMenu(hostDialog, btn, obj, isThread);
      };
      return btn;
    }

    function syncHeader(mode, msg, thread, o, chooserCount) {
      if (!win || !win.headerLeft || !win.headerActions) return;
      var left = win.headerLeft;
      var actions = win.headerActions;
      var closeBtn = win.closeBtn;
      var viewer = d.getViewer ? d.getViewer() : {};

      if (mode === 'create' && pending) {
        var swC = ensureSwatchControl(left, pending, false, true, win.shell);
        var titleC = el('span', { class: 'comment-head-title' }, el('strong', { text: 'New comment' }));
        syncOrderedChildren(left, [swC, titleC]);
        syncOrderedChildren(actions, [closeBtn]);
        win.shell.setAttribute('aria-label', 'New comment');
        return;
      }
      if (mode === 'chooser') {
        var nThreads = chooserCount || 0;
        var titleCh = el('span', { class: 'comment-head-title' },
          el('strong', { text: 'Comments' }),
          el('span', { class: 'comment-head-sep', 'aria-hidden': 'true', text: '\u00b7' }),
          el('span', { class: 'comment-head-count tnum', text: nThreads + (nThreads === 1 ? ' thread' : ' threads') }));
        syncOrderedChildren(left, [titleCh]);
        syncOrderedChildren(actions, [closeBtn]);
        win.shell.setAttribute('aria-label', 'Comments');
        return;
      }
      // Thread mode
      var leftNodes = [];
      if (fromChooser && msg) {
        var backBtn = left.querySelector('.comment-back') || el('button', {
          type: 'button',
          class: 'comment-head-btn comment-back ctl-face',
          'aria-label': 'Back to threads',
          title: 'Back',
        }, svgIcon('back', 15));
        backBtn.onclick = function () {
          closePopover(false);
          closeMention();
          var prevSubset = chooserContext && chooserContext.mid === msg.id ? chooserContext.subset : null;
          fromChooser = false;
          activeTid = null;
          subset = prevSubset;
          expanded.clear();
          renderPanel(msg);
          win.header.focus({ preventScroll: true });
        };
        leftNodes.push(backBtn);
      }
      if (thread) {
        var editable = canWrite(d.getConv()) && (viewer.kind === 'owner' || viewer.id === (thread.created_by && thread.created_by.id));
        leftNodes.push(ensureSwatchControl(left, thread, true, editable, win.shell));
        var count = Number(thread.message_count || 0);
        var titleT = left.querySelector('.comment-head-title');
        if (!titleT || !titleT.querySelector('.comment-head-count') || titleT.dataset.mode !== 'thread') {
          titleT = el('span', { class: 'comment-head-title', 'data-mode': 'thread' },
            el('strong', { text: 'Comments' }),
            el('span', { class: 'comment-head-sep', 'aria-hidden': 'true', text: '\u00b7' }),
            el('span', { class: 'comment-head-count tnum', text: String(count) }));
        } else {
          titleT.querySelector('.comment-head-count').textContent = String(count);
        }
        leftNodes.push(titleT);
        if (thread.dismissed_at != null) {
          leftNodes.push(left.querySelector('.comment-dismissed-pill') || el('span', { class: 'comment-dismissed-pill', text: 'Dismissed' }));
        }
      } else {
        leftNodes.push(el('span', { class: 'comment-head-title' }, el('strong', { text: 'Comments' })));
      }
      syncOrderedChildren(left, leftNodes);

      var actNodes = [];
      if (thread && o && o.canToggleDismiss && o.canToggleDismiss(thread)) {
        var isDismissed = thread.dismissed_at != null;
        var dBtn = actions.querySelector('.comment-dismiss');
        if (!dBtn) {
          dBtn = el('button', { type: 'button', class: 'comment-head-btn comment-dismiss ctl-face' });
        }
        var dState = isDismissed ? 'reopen' : 'dismiss';
        if (dBtn.dataset.state !== dState) {
          dBtn.dataset.state = dState;
          dBtn.textContent = '';
          dBtn.appendChild(svgIcon(isDismissed ? 'reopen' : 'check', 15));
        }
        dBtn.setAttribute('aria-label', isDismissed ? 'Reopen thread' : 'Dismiss thread');
        dBtn.setAttribute('title', isDismissed ? 'Reopen' : 'Dismiss');
        dBtn.onclick = function (ev) {
          ev.stopPropagation();
          closePopover(false);
          if (o.onSetDismissed) o.onSetDismissed(thread.id, !isDismissed);
        };
        actNodes.push(dBtn);
      }
      actNodes.push(closeBtn);
      syncOrderedChildren(actions, actNodes);
      win.shell.setAttribute('aria-label', 'Comments');
    }

    function patchParentById(parentMid) {
      if (parentMid == null || !d.getMsg || !d.getMsgNode) return;
      var mid = msgId(parentMid);
      if (mid == null) return;
      var msg = resolveParentMsg(mid);
      var node = d.getMsgNode(mid);
      if (msg && node) syncMessageEl(node, msg);
      else if (activeMid !== mid) return;
      else if (msg) renderPanel(msg);
      else if (activeTid && loaded.get(activeTid)?.thread) renderPanel({id: mid});      // the thread is enough
      else readParent(mid);
    }

    function maybeMarkCommentRead(thread) {
      if (!thread) return;
      if (d.onThreadOpened) { try { d.onThreadOpened(thread); } catch (_e) {} }
      if (!thread.latest_message_id || !d.markConvRead) return;
      if (d.threadReadable && !d.threadReadable()) return;
      var conv = d.getConv ? d.getConv() : null;
      if (!conv || conv.id !== thread.conversation_id) return;
      var meta = d.getConvMeta ? d.getConvMeta(conv.id) : null;
      var lastRead = meta ? Number(meta.last_read_message_id || 0) : 0;
      if (Number(thread.latest_message_id) > lastRead) {
        d.markConvRead(conv.id, Number(thread.latest_message_id));
      }
    }

    function ensureLoaded(tid, opts) {
      var o = opts || {};
      var cur = loaded.get(tid);
      var wasLoaded = !!(cur && !cur.loading && Array.isArray(cur.messages));
      var merged = pendingLoadOpts.get(tid) || { markRead: false, focusMsgId: null };
      if (o.markRead) merged.markRead = true;
      if (o.focusMsgId) merged.focusMsgId = o.focusMsgId;
      pendingLoadOpts.set(tid, merged);
      if (cur && cur.loading && !o.force) return;
      if (!cur || o.force) {
        loaded.set(tid, {
          thread: cur ? cur.thread : null,
          messages: cur ? cur.messages : [],
          loading: !cur,
          error: '',
        });
        if (cur && cur.thread) patchParentById(cur.thread.parent_message_id);
      }
      var seq = (loadSeqs.get(tid) || 0) + 1;
      loadSeqs.set(tid, seq);
      var myEpoch = convEpoch;
      var conv = d.getConv ? d.getConv() : null;
      var myConvId = conv ? conv.id : null;
      var path = '/api/v1/comments/' + tid;
      var url = o.passive && d.passiveRead ? d.passiveRead(path, true) : path;
      d.api('GET', url).then(function (r) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (loadSeqs.get(tid) !== seq) return;
        var settledOpts = pendingLoadOpts.get(tid) || {};
        pendingLoadOpts.delete(tid);
        if (!o.passive && (!wasLoaded || o.scrollBottom) && activeTid === tid) {
          scrollBottomTid = tid;
        }
        loaded.set(tid, { thread: r.thread, messages: r.messages || [], loading: false, error: '' });
        if (r.thread && d.updateParentThread) {
          noteThread(r.thread.parent_message_id, r.thread);
          if (settledOpts.markRead && expanded.has(tid)) maybeMarkCommentRead(r.thread);
          patchParentById(r.thread.parent_message_id);
        }
        if (settledOpts.focusMsgId) {
          var box0 = panel;
          var elMsg = box0 && box0.querySelector('.comment-msg[data-comment-msg-id="' + settledOpts.focusMsgId + '"]');
          if (elMsg && typeof elMsg.scrollIntoView === 'function') elMsg.scrollIntoView({ block: 'nearest' });
        }
      }).catch(function (e) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (loadSeqs.get(tid) !== seq) return;
        pendingLoadOpts.delete(tid);
        var prev = loaded.get(tid) || {};
        loaded.set(tid, Object.assign({}, prev, {
          loading: false,
          error: (e && e.message) || 'Could not load comment thread.',
        }));
        if (prev.thread) patchParentById(prev.thread.parent_message_id);
        else if (activeTid === tid) patchParentById(activeMid);
      });
    }

    function hideWindow() {
      closePopover(false);
      if (streamRO) {
        streamRO.disconnect();
        streamRO = null;
        observedStreams = new WeakSet();
      }
      win?.close(false);
      closeMention();
      closeMobileSheet();
      pending = null;
      draftMark = null;
      activeMid = activeTid = subset = null;
      parent = parentRead = null;
      fromChooser = false;
      chooserContext = null;
      scrollBottomTid = null;
      expanded.clear();
      if (currentWindow === hideWindow) currentWindow = null;
      paint();
    }

    function begin(mid, tid, ids, rect, trigger) {
      mid = msgId(mid) ?? mid;
      parentRead = null;
      if (currentWindow && currentWindow !== hideWindow) currentWindow();
      currentWindow = hideWindow;
      closePopover(false);
      closeMention();
      notebook();
      if (!win) {
        panel = el('div', {class: 'comment-panel'});
        win = root.LyraFloatShell.createFloat({
          title: 'Comments', body: panel, minW: 300, minH: 240, persistKey: 'lyra.comment.size',
          composer: d.composer,
          overWidget: (exp) => !!(exp && exp._lw && Number(exp._lw.mid) === Number(activeMid)),
          onMove: () => closePopover(false),
          onLayout: () => { growVisibleInputs(); if (mentionState.open) positionMentionList(); },
          stepOut: () => {
            if (activePopover) { closePopover(true); return true; }
            if (mentionState.open) { closeMention(); return true; }
            return false;
          },
          onClose: () => { panel = win = null; hideWindow(); },
        });
      }
      expanded.clear();
      if (tid) {
        expanded.add(tid);
        scrollBottomTid = tid;
      } else {
        scrollBottomTid = null;
      }
      activeMid = mid; activeTid = tid; subset = ids;
      panel.replaceChildren();
      const node = d.getMsgNode?.(mid);
      const anchorId = tid ?? (rect ? ids?.[0] : null);
      const anchor = anchors.get(mid)?.find(a => a.thread.id === anchorId)?.range;
      win.show(anchor?.getBoundingClientRect?.() || rect || node?.getBoundingClientRect(),
        trigger || node?.querySelector('.comment-count') || root.document.activeElement);
      getCandidates(true);
      patchParentById(mid);
      paint();
    }

    function choose(t, trigger, rect, fromList) {
      pending = null;
      draftMark = null;
      if (fromList) {
        fromChooser = true;
        chooserContext = { mid: msgId(t.parent_message_id), subset: subset };
      } else {
        fromChooser = false;
        chooserContext = null;
      }
      begin(t.parent_message_id, t.id, null, rect, trigger);
      ensureLoaded(t.id, { force: true, markRead: true, scrollBottom: true });
    }

    function openList(msg, threads, trigger, rect) {
      if (!msg) return;
      pending = null;
      draftMark = null;
      const mid = msgId(msg.id);
      if (ownMsg(msg, mid)) parent = {mid, msg};
      if ((rect || threads.length === 1) && threads[0] && !threads[0].dismissed_at) {
        subset = threads.map(t => t.id);
        choose({...threads[0], parent_message_id: msg.id}, trigger, rect, threads.length > 1);
      } else {
        fromChooser = false;
        chooserContext = { mid, subset: threads.map(t => t.id) };
        begin(msg.id, null, threads.map(t => t.id), rect, trigger);
      }
    }

    function renderPanel(msg) {
      if (!panel || !msg) return;
      if ('comment_threads' in msg) parent = {mid: msgId(msg.id), msg};
      parentRead = null;
      const o = syncOpts(msg);
      if (pending) {
        panel.classList.remove('is-chooser');
        syncHeader('create', msg, null, o);
        let box = panel.querySelector('.comment-draft-box');
        if (!box) {
          const waited = !!panel.firstChild && !activePopover && win.shell.contains(root.document.activeElement);
          box = buildDraftBox(pending, o);
          panel.replaceChildren(box);
          if (waited) box.querySelector('textarea').focus({preventScroll: true});
        }
        syncQuoteStrip(box.querySelector('.comment-quote'), pending.highlight_color || 'amber', pending.quoteText,
          pending.anchorSection ? ('in ' + pending.anchorSection) : '', null);
        var existingWarn = box.querySelector('.comment-private-warn');
        if (pending.hasPrivate && !existingWarn) {
          box.insertBefore(el('div', {
            class: 'comment-private-warn', role: 'note',
            text: 'This widget has content private to you \u2014 quoting it makes the selected text visible to everyone in this chat.',
          }), box.querySelector('.comment-composer'));
        } else if (!pending.hasPrivate && existingWarn) {
          existingWarn.remove();
        }
        syncDraftBoxMeta(box, pending, resolveCommentTarget(o.conv, msg, null, null, o.projects, o.guestNoAgents), o);
        return;
      }
      const threads = msg.comment_threads || [];
      const unanchored = t => !anchors.get(msg.id)?.find(a => a.thread.id === t.id)?.range;
      if (!activeTid) {
        panel.classList.add('is-chooser');
        const rows = threads.filter(t => !subset || subset.includes(t.id));
        const live = rows.filter(t => !t.dismissed_at), old = rows.filter(t => t.dismissed_at);
        syncHeader('chooser', msg, null, o, rows.length);
        const button = t => {
          const replies = Math.max(0, t.message_count - 1);
          const who = (t.created_by && (t.created_by.display_name || t.created_by.handle)) || 'Comment';
          const when = d.formatTime && t.updated_at ? ' \u00b7 ' + d.formatTime(t.updated_at) : '';
          const stText = widgetStatusText(msg, t, unanchored);
          return el('button', {
            class: 'comment-choice',
            type: 'button',
            onclick: () => choose({...t, parent_message_id: msg.id}, msgButton(msg), null, true),
          },
          el('span', { class: 'comment-choice-dot', 'data-color': t.highlight_color || 'amber', 'aria-hidden': 'true' }),
          el('span', { class: 'comment-choice-main' },
            el('span', { class: 'comment-choice-quote', text: clipQuoteText(t.quote_text, 80) }),
            el('span', { class: 'comment-choice-meta', text: who + ' \u00b7 ' + replies + (replies === 1 ? ' reply' : ' replies') + when + (stText ? ' \u00b7 ' + stText : '') })));
        };
        const reveal = panel.querySelector('details')?.open;
        panel.replaceChildren(...live.map(button));
        if (old.length) panel.append(el('details', {open: reveal},
          el('summary', {text: 'Dismissed (' + old.length + ')'}), old.map(button)));
        return;
      }
      panel.classList.remove('is-chooser');
      const thread = threads.find(t => t.id === activeTid) || loaded.get(activeTid)?.thread;
      if (!thread) {
        syncHeader('thread', msg, null, o);
        const errText = loaded.get(activeTid)?.error;
        panel.replaceChildren(errText
          ? el('div', { class: 'comment-load-status bad', role: 'alert', text: errText })
          : commentSkel('Loading comments\u2026'));
        return;
      }
      syncHeader('thread', msg, thread, o);
      o.canReply = o.canReply && !thread.dismissed_at;
      o.isUnanchored = unanchored(thread);
      o.quoteStatus = widgetStatusText(msg, thread, unanchored);
      const old = panel.querySelector('.comment-card');
      const card = reconcileThreadCard(old, thread, msg, d.getMsgNode(msg.id), !!thread.dismissed_at, o);
      if (!old) panel.replaceChildren(card);
      growVisibleInputs();
    }

    function msgButton(msg) { return d.getMsgNode(msg.id)?.querySelector('.comment-count'); }

    function openThreadById(mid, tid, opts) {
      if (tid == null) return;
      focusThreadId = tid;
      pending = null;
      draftMark = null;
      fromChooser = false;
      chooserContext = null;
      begin(mid, tid);
      ensureLoaded(tid, Object.assign({force: true, passive: false, markRead: true, scrollBottom: true}, opts || {}));
    }

    function openCreate(ctx) {
      const conv = d.getConv?.();
      if (!ctx || !canWrite(conv)) return;
      hidePill();
      notebook();
      const isWidget = ctx.anchorKind === 'widget';
      const coords = isWidget ? (ctx.coords || {}) : coordinates(ctx);
      const anchorSection = isWidget ? (ctx.anchorSection || null) : null;
      const mid = msgId(ctx.messageId);
      if (mid == null) return;
      const key = JSON.stringify([mid, ctx.anchorKind || 'body', ctx.quoteText, coords]);
      const draft = drafts.get(key) || {key, parentMsgId: mid, quoteText: ctx.quoteText,
        anchorKind: ctx.anchorKind || 'body', coords, anchorSection,
        parentBodySha: isWidget ? (ctx.parentBodySha || null) : null,
        hasPrivate: !!ctx.hasPrivate,
        highlight_color: 'amber', body: '', error: '',
        clientMsgId: 'c_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8)};
      if (isWidget) {
        draft.anchorSection = anchorSection;
        draft.parentBodySha = ctx.parentBodySha || draft.parentBodySha || null;
        draft.hasPrivate = !!ctx.hasPrivate;
      }
      draft.epoch = ++epoch;
      drafts.set(key, draft);
      if ((d.viewportWidth?.() ?? root.innerWidth) < 640) {
        currentWindow?.();
        currentWindow = hideWindow;
        activeMid = mid;
        if (ownMsg(ctx.parentMsg, mid)) parent = {mid, msg: ctx.parentMsg};
        pending = draft;
        pending.sheet = true;
        getCandidates(true);
        const msg = resolveParentMsg(mid);
        if (msg) parent = {mid, msg};
        openMobileSheet(draft, resolveCommentTarget(projectedConv(), msg, null, null,
          d.getProjects?.() || [], isGuestNoAgents()));
        paint();
      } else {
        pending = draft;
        pending.sheet = false;
        fromChooser = false;
        chooserContext = null;
        if (ownMsg(ctx.parentMsg, mid)) parent = {mid, msg: ctx.parentMsg};
        begin(mid, null, null, ctx.anchorRect || ctx.range?.getBoundingClientRect?.());
        const ta = panel.querySelector('textarea');
        if (ta) { ta.focus({preventScroll: true}); growVisibleInputs(); }
      }
    }

    async function cancelCreate() {
      const draft = pending;
      if (draft?.body?.trim() && (!await root.confirmDialog('discard-comment') || pending !== draft)) return;
      if (draft) drafts.delete(draft.key);
      hideWindow();
    }

    function submitCreate(ta, sendBtn, errEl) {
      if (!pending || pending.sending) return;
      var bodyText = (ta ? ta.value : pending.body || '').trim();
      if (!bodyText) {
        if (errEl) { errEl.textContent = 'Write a comment first.'; errEl.hidden = false; }
        if (ta) ta.focus();
        return;
      }
      pending.sending = true;
      if (sendBtn) sendBtn.disabled = true;
      if (errEl) errEl.hidden = true;
      var payload = {
        ...pending.coords, highlight_color: pending.highlight_color,
        quote_text: pending.quoteText,
        anchor_kind: pending.anchorKind,
        body: bodyText,
        client_msg_id: pending.clientMsgId,
      };
      if (pending.anchorKind === 'widget') {
        if (pending.anchorSection) payload.anchor_section = pending.anchorSection;
        if (pending.parentBodySha) payload.parent_body_sha = pending.parentBodySha;
      }
      if (!explicit(bodyText).length && pending.targetId != null) payload.target_principal_id = pending.targetId;
      var mid = pending.parentMsgId;
      var sentDrafts = drafts;
      var mine = pending;
      var myEpoch = convEpoch;
      var curConv = d.getConv ? d.getConv() : null;
      var myConvId = curConv ? curConv.id : null;
      d.api('POST', '/api/v1/messages/' + mid + '/comments', payload).then(function (r) {
        sentDrafts.delete(mine.key);
        mine.sending = false;
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (r && r.thread) {
          loaded.set(r.thread.id, {
            thread: r.thread,
            messages: r.message ? [r.message] : [],
            loading: false,
            error: '',
          });
        }
        if (pending === mine) {
          closePopover(false);
          closeMention();
          closeMobileSheet();
          pending = null;
          draftMark = null;
          fromChooser = false;
          chooserContext = null;
          if (r.thread) begin(mid, r.thread.id);
        }
        if (r && r.thread) noteThread(mid, r.thread);
        patchParentById(mid);
        if (d.scheduleRefresh) d.scheduleRefresh({ convs: true, board: true });
      }).catch(function (e) {
        mine.sending = false;
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (pending !== mine) return;
        if (sendBtn) sendBtn.disabled = false;
        if (errEl) {
          errEl.textContent = (e && e.message) || 'Could not post comment.';
          errEl.hidden = false;
        }
      });
    }

    function submitReply(tid, form, ta, sendBtn, errEl) {
      var bodyText = (ta ? ta.value : '').trim();
      if (!bodyText) {
        if (errEl) { errEl.textContent = 'Write a reply first.'; errEl.hidden = false; }
        if (ta) ta.focus();
        return;
      }
      if (sendBtn?.disabled) return;
      if (sendBtn) sendBtn.disabled = true;
      if (errEl) errEl.hidden = true;
      var targetIdRaw = form && form.dataset ? form.dataset.targetId : '';
      var payload = {
        body: bodyText,
        client_msg_id: 'cr_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
      };
      if (!explicit(bodyText).length && targetIdRaw) payload.target_principal_id = Number(targetIdRaw);
      var myEpoch = convEpoch;
      var curConv = d.getConv ? d.getConv() : null;
      var myConvId = curConv ? curConv.id : null;
      const sent = drafts, draftAtSend = sent.get(tid);
      d.api('POST', '/api/v1/comments/' + tid + '/messages', payload).then(function (r) {
        if (sent.get(tid) === draftAtSend) sent.delete(tid);
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (mentionState.ta === ta) closeMention();
        if (ta && ta.value.trim() === bodyText) {
          ta.value = '';
          growCommentTextarea(ta, d.growTextarea, root);
        }
        if (sendBtn) sendBtn.disabled = false;
        var prev = loaded.get(tid) || { messages: [] };
        var nextMsgs = (prev.messages || []).filter(function (m) { return !r.message || m.id !== r.message.id; });
        if (r.message) nextMsgs.push(r.message);
        nextMsgs.sort(function (a, b) { return a.id - b.id; });
        loaded.set(tid, { thread: r.thread, messages: nextMsgs, loading: false, error: '' });
        if (r.thread && d.updateParentThread) {
          noteThread(r.thread.parent_message_id, r.thread);
          dismissedOpen.delete(r.thread.parent_message_id);
          scrollBottomTid = tid;
          patchParentById(r.thread.parent_message_id);
        }
        if (d.scheduleRefresh) d.scheduleRefresh({ convs: true, board: true });
      }).catch(function (e) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (sendBtn) sendBtn.disabled = false;
        if (errEl) {
          errEl.textContent = (e && e.message) || 'Could not send reply.';
          errEl.hidden = false;
        }
      });
    }

    function setDismissed(tid, dismissed) {
      var myEpoch = convEpoch;
      var curConv = d.getConv ? d.getConv() : null;
      var myConvId = curConv ? curConv.id : null;
      d.api('PATCH', '/api/v1/comments/' + tid, { dismissed: !!dismissed }).then(function (r) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (!r || !r.thread) return;
        var prev = loaded.get(tid);
        if (prev) loaded.set(tid, Object.assign({}, prev, { thread: r.thread }));
        if (dismissed && activeTid === tid) win?.close();
        noteThread(r.thread.parent_message_id, r.thread);
        patchParentById(r.thread.parent_message_id);
        if (d.scheduleRefresh) d.scheduleRefresh({ convs: true, board: true });
      }).catch(function (e) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (d.toast) d.toast((e && e.message) || 'Could not update comment thread.', 'bad');
      });
    }

    function applyMobileSheetMeta(pend, targetInfo) {
      var sheet = root.document && root.document.getElementById('comment-sheet');
      if (!sheet) return;
      var form = sheet.querySelector('#comment-sheet-form');
      var ta = sheet.querySelector('#comment-sheet-body');
      var headLeft = sheet.querySelector('.float-head-left');
      if (headLeft) {
        var sw = ensureSwatchControl(headLeft, pend, false, true, sheet);
        if (!sw.parentNode) headLeft.insertBefore(sw, headLeft.firstChild);
      }
      if (targetInfo.showSelector) {
        pend.targetId = resolveTargetId(targetInfo, pend.targetPicked ? pend.targetId : null);
      } else if (!fetching) {
        pend.targetId = null;
      }
      if (ta) {
        ta.placeholder = 'Add comment\u2026';
        ta.setAttribute('aria-keyshortcuts', 'Control+Enter Meta+Enter');
      }
      if (form) {
        syncRecipient(form, targetInfo, pend.targetId, function (pickedId) {
          pend.targetId = pickedId;
          pend.targetPicked = pickedId != null;
        });
      }
    }

    function syncMobileSheet() {
      if (!pending || !pending.sheet || !isSheetOpen()) return;
      var parentMsg = resolveParentMsg(pending.parentMsgId);
      var targetInfo = resolveCommentTarget(projectedConv(), parentMsg, null, null, d.getProjects ? d.getProjects() : [], isGuestNoAgents());
      applyMobileSheetMeta(pending, targetInfo);
    }

    function sheetTab(ev) {
      if (ev.key !== 'Tab') return;
      const sheet = ev.target.closest?.('#comment-sheet[open]');
      if (!sheet || sheet._lcOwner !== me) return;
      if (activePopover) {
        ev.preventDefault(); ev.stopImmediatePropagation();
        closePopover(true);
        return;
      }
      root.LyraFloatShell.cycleTab(sheet, ev);
    }

    function openMobileSheet(pend, targetInfo) {
      var sheet = root.document && root.document.getElementById('comment-sheet');
      if (!sheet) return;
      var quoteEl = sheet.querySelector('#comment-sheet-quote');
      var ta = sheet.querySelector('#comment-sheet-body');
      var errEl = sheet.querySelector('#comment-sheet-error');
      var sendBtn = sheet.querySelector('#comment-sheet-send');
      var cancelBtn = sheet.querySelector('#comment-sheet-cancel');
      var form = sheet.querySelector('#comment-sheet-form');

      sheet._lcOwner = me;
      root.addEventListener('keydown', sheetTab, true);
      if (quoteEl) syncQuoteStrip(quoteEl, pend.highlight_color || 'amber', pend.quoteText,
        pend.anchorSection ? ('in ' + pend.anchorSection) : '', null);
      if (form) {
        var oldWarn = form.querySelector('.comment-private-warn');
        if (pend.hasPrivate && !oldWarn) {
          form.insertBefore(el('div', {
            class: 'comment-private-warn', role: 'note',
            text: 'This widget has content private to you \u2014 quoting it makes the selected text visible to everyone in this chat.',
          }), form.querySelector('.comment-composer'));
        } else if (!pend.hasPrivate && oldWarn) {
          oldWarn.remove();
        }
      }
      applyMobileSheetMeta(pend, targetInfo);
      if (errEl) { errEl.textContent = ''; errEl.hidden = true; }
      if (ta) {
        ta.value = pend.body || '';
        if (pend.caret) ta.setSelectionRange(...pend.caret);
        ta.onselectionchange = () => { pend.caret = [ta.selectionStart, ta.selectionEnd]; };
        ta.oninput = function () {
          pend.body = ta.value;
          growCommentTextarea(ta, d.growTextarea, root);
          if (form) attachMention(ta, form);
        };
        ta.onkeydown = ev => composerKey(ev, ta, handleMentionKey,
          () => submitCreate(ta, sendBtn, errEl));
      }
      if (sendBtn) sendBtn.disabled = false;
      if (cancelBtn) cancelBtn.onclick = function () { cancelCreate(); };
      if (form) {
        form.onsubmit = function (ev) {
          ev.preventDefault();
          submitCreate(ta, sendBtn, errEl);
        };
      }
      sheet.oncancel = function (ev) {
        ev.preventDefault();
        if (activePopover) closePopover(true);
        else if (mentionState.open) closeMention();
        else hideWindow();
      };
      sheet.onclick = function (ev) {
        if (ev.target === sheet) cancelCreate();
      };
      sheet.hidden = false;
      if (typeof sheet.showModal === 'function') {
        if (!sheet.open) sheet.showModal();
      }
      if (ta) {
        growCommentTextarea(ta, d.growTextarea, root);
        ta.focus();
      }
    }

    function closeMobileSheet() {
      var sheet = root.document && root.document.getElementById('comment-sheet');
      if (!sheet || (sheet._lcOwner && sheet._lcOwner !== me)) return;
      if (activePopover && sheet.contains(activePopover.el)) closePopover(false);
      root.removeEventListener('keydown', sheetTab, true);
      sheet._lcOwner = null;
      var sform = sheet.querySelector('#comment-sheet-form');
      var scancel = sheet.querySelector('#comment-sheet-cancel');
      var sbody = sheet.querySelector('#comment-sheet-body');
      var sw = sheet.querySelector('.comment-swatch, .comment-swatch-static');
      if (sw) sw.remove();
      if (sform) {
        sform.onsubmit = null;
        var chip = sform.querySelector('.comment-recipient');
        if (chip) chip.remove();
        var warn = sform.querySelector('.comment-private-warn');
        if (warn) warn.remove();
        var live = sform.querySelector('.comment-recipient-live');
        if (live) live.textContent = '';
      }
      if (scancel) scancel.onclick = null;
      if (sbody) { sbody.oninput = null; sbody.onkeydown = null; sbody.onselectionchange = null; }
      sheet.oncancel = null;
      sheet.onclick = null;
      var quoteEl = sheet.querySelector('#comment-sheet-quote');
      var ta = sheet.querySelector('#comment-sheet-body');
      var errEl = sheet.querySelector('#comment-sheet-error');
      if (quoteEl) {
        quoteEl.textContent = '';
        quoteEl.dataset.color = 'amber';
      }
      if (ta) {
        ta.value = '';
        if (ta.style) {
          ta.style.height = '';
          ta.style.overflowY = '';
        }
      }
      if (errEl) {
        errEl.textContent = '';
        errEl.hidden = true;
      }
      if (typeof sheet.close === 'function') {
        if (sheet.open) sheet.close();
      } else {
        sheet.hidden = true;
      }
    }

    function hidePill() {
      var pill = root.document && root.document.getElementById('comment-pill');
      if (!pill || (pill._lcOwner && pill._lcOwner !== me)) return;
      pill._lcOwner = null;
      pill.onclick = null;
      pill.onpointerdown = null;
      if (pill.matches && pill.matches(':popover-open') && typeof pill.hidePopover === 'function') {
        try { pill.hidePopover(); } catch (_e) {}
      }
      pill.removeAttribute('popover');
      delete pill.dataset.widgetPill;
      pill.hidden = true;
    }

    function showWidgetPill(ctx, overFullView) {
      var pill = root.document && root.document.getElementById('comment-pill');
      var conv = d.getConv ? d.getConv() : null;
      if (!pill || !ctx || !d.isPhoneViewport || !d.isPhoneViewport() || !conv || !canWrite(conv)) {
        hidePill();
        return;
      }
      pill._lcOwner = me;
      pill.dataset.widgetPill = '1';
      pill.hidden = false;
      if (overFullView && typeof pill.showPopover === 'function') {
        pill.setAttribute('popover', 'manual');
        if (!pill.matches(':popover-open')) {
          try { pill.showPopover(); } catch (_e) {}
        }
      }
      pill.onpointerdown = function (ev) { ev.preventDefault(); };
      pill.onclick = function () {
        hidePill();
        openCreate(ctx);
      };
    }

    function updateMobilePill() {
      var ae = root.document && root.document.activeElement;
      var s0 = ae && /^(TEXTAREA|INPUT)$/.test(ae.tagName) && root.getSelection && root.getSelection();
      var msgs = s0 && messagesBox();
      if (s0 && (s0.isCollapsed || !msgs || !msgs.contains(s0.anchorNode))) { hidePill(); return; }
      var pill = root.document && root.document.getElementById('comment-pill');
      if (!pill || !d.isPhoneViewport || !d.isPhoneViewport()) {
        hidePill();
        return;
      }
      // A live iframe selection has its own controller. A hidden pill can be reused by the chat.
      if (pill.dataset.widgetPill === '1' && !pill.hidden) return;
      delete pill.dataset.widgetPill;
      var msgMenu = root.document.getElementById('msg-menu');
      if ((msgMenu && !msgMenu.hidden) || root.document.querySelector('.ext-msg-menu:not([hidden])')) { hidePill(); return; }
      var conv = d.getConv ? d.getConv() : null;
      if (!conv || !canWrite(conv) || (d.hasModalOpen && d.hasModalOpen())) {
        hidePill();
        return;
      }
      var sel = root.getSelection && root.getSelection();
      var box = messagesBox();
      var ctx = box && box.getClientRects().length ? resolveSelectionContext(sel, box, null) : null;
      if (!ctx) {
        hidePill();
        return;
      }
      pill._lcOwner = me;
      pill.hidden = false;
      pill.onpointerdown = function (ev) { ev.preventDefault(); };
      pill.onclick = function () {
        var nowBox = messagesBox();
        if (!nowBox || !nowBox.getClientRects().length) { hidePill(); return; }
        openCreate(ctx);
      };
    }

    function onEvent(type, payload) {
      var conv = d.getConv ? d.getConv() : null;
      var inConv = !!(conv && payload && payload.conversation_id === conv.id);
      if (type === 'comment') {
        if (inConv && payload.parent_message_id != null && payload.thread_id != null) {
          if (payload.op === 'dismissed' || payload.op === 'reopened') {
            var pMsg = resolveParentMsg(payload.parent_message_id);
            var curT = pMsg && (pMsg.comment_threads || []).find(function (t) { return t.id === payload.thread_id; });
            if (curT) {
              curT.dismissed_at = payload.op === 'dismissed' ? (Date.now() / 1000) : null;
              if (payload.op === 'dismissed' && activeTid === payload.thread_id) win?.close();
              patchParentById(payload.parent_message_id);
            }
          }
          ensureLoaded(payload.thread_id, { force: true, passive: true, markRead: false });
        }
        if (d.scheduleRefresh) d.scheduleRefresh({ convs: true, board: true });
        return true;
      }
      if ((type === 'message_progress' || type === 'message_state') && payload && payload.comment_thread_id != null) {
        var tid = payload.comment_thread_id;
        var entry = loaded.get(tid);
        if (inConv && entry && Array.isArray(entry.messages)) {
          var targetId = payload.message_id != null ? payload.message_id : payload.id;
          var changed = false;
          var refetchGroup = false;
          for (var i = 0; i < entry.messages.length; i++) {
            var m = entry.messages[i];
            if (m && m.id === targetId) {
              if (type === 'message_progress') {
                entry.messages[i] = Object.assign({}, m, {
                  progress: { phase: payload.phase, summary: payload.summary, bullets: payload.bullets, updated_at: payload.updated_at }
                });
              } else {
                var nextDeliveries = m.deliveries;
                if (Array.isArray(m.deliveries) && m.deliveries.length) {
                  refetchGroup = true;
                  if (payload.state === 'delivered' || payload.state === 'cancelled' || payload.state === 'failed') {
                    nextDeliveries = m.deliveries.map(function (dl) {
                      return (dl.state === 'waiting' || dl.state === 'unconfirmed')
                        ? Object.assign({}, dl, { state: payload.state })
                        : dl;
                    });
                  }
                }
                entry.messages[i] = Object.assign({}, m, {
                  state: payload.state,
                  state_reason: payload.reason || null,
                  deliveries: nextDeliveries,
                });
              }
              changed = true;
              break;
            }
          }
          if (changed && payload.parent_message_id != null) patchParentById(payload.parent_message_id);
          if (refetchGroup) ensureLoaded(tid, { force: true, passive: true, markRead: false });
        }
        return true;
      }
      return false;
    }

    function resetConv(purge) {
      convEpoch += 1;
      ++fetchSeq;
      fetching = false;
      candidateKey = candidates = null;
      closePopover(false);
      hideWindow();
      anchors.clear();
      if (purge) notebooks.clear();
      closeMention();
      closeMobileSheet();
      hidePill();
      pending = null;
      draftMark = null;
      focusThreadId = null;
      fromChooser = false;
      chooserContext = null;
      scrollBottomTid = null;
      loadSeqs.clear();
      pendingLoadOpts.clear();
      expanded.clear();
      dismissedOpen.clear();
      loaded.clear();
      drafts = new Map();
      for (const b of hlBodies) b.classList.remove('has-hl');
      hlBodies.clear();
      if (hasHighlights) {
        for (const name of painted) root.CSS.highlights.delete(name);
        painted.clear();
      }
      clearQuoteHighlight(root.document, root);
      notifyWidget();
    }

    function isSheetOpen() {
      var sheet = root.document && root.document.getElementById('comment-sheet');
      return !!(sheet && (typeof sheet.showModal === 'function' ? sheet.open : !sheet.hidden));
    }

    function growVisibleInputs() {
      var doc = root.document;
      if (!doc) return;
      var box = panel;
      if (box) {
        growCommentInputsIn(box, d.growTextarea, root);
        syncStreamAfterLayout();
      }
      if (isSheetOpen()) {
        var sheetTa = doc.getElementById('comment-sheet-body');
        if (sheetTa) growCommentTextarea(sheetTa, d.growTextarea, root);
      }
      if (mentionState.open) positionMentionList();
    }

    function syncVisibleThreads() {
      if (win || pending) getCandidates(false);
      var seen = new Set();
      var box1 = messagesBox();
      if (box1 && typeof box1.querySelectorAll === 'function') {
        var stacks = box1.querySelectorAll('.comment-count[data-parent-msg-id]');
        for (var i = 0; i < stacks.length; i++) {
          var raw = Number(stacks[i].dataset && stacks[i].dataset.parentMsgId);
          if (Number.isFinite(raw) && raw > 0) seen.add(raw);
        }
      }
      loaded.forEach(function (entry) {
        if (entry && entry.thread && entry.thread.parent_message_id != null) {
          seen.add(entry.thread.parent_message_id);
        }
      });
      if (pending && !pending.sheet && pending.parentMsgId != null) seen.add(pending.parentMsgId);
      seen.forEach(function (pid) { patchParentById(pid); });
      syncMobileSheet();
      refreshOpenMention();
    }

    return {
      syncMessageEl: syncMessageEl,
      hide: hideWindow,
      invalidate: () => { if (win || pending) getCandidates(true); },
      openCreate: openCreate,
      cancelCreate: cancelCreate,
      openThreadById: openThreadById,
      reloadThread: function (tid) {
        if (tid != null) ensureLoaded(tid, { force: true, passive: true, markRead: false });
      },
      findAttachment: function (attId) {
        var targetId = Number(attId);
        var found = null;
        loaded.forEach(function (entry) {
          if (found || !entry || !Array.isArray(entry.messages)) return;
          for (var i = 0; i < entry.messages.length; i++) {
            var atts = entry.messages[i] && entry.messages[i].attachments;
            if (!Array.isArray(atts)) continue;
            for (var j = 0; j < atts.length; j++) {
              if (atts[j] && Number(atts[j].id) === targetId) { found = atts[j]; return; }
            }
          }
        });
        return found;
      },
      onEvent: onEvent,
      hasHighlightAt: function (ev, mid) { return hits(ev, mid).length > 0; },
      updateMobilePill: updateMobilePill,
      hidePill: hidePill,
      resetConv: resetConv,
      growVisibleInputs: growVisibleInputs,
      syncVisibleThreads: syncVisibleThreads,
      setFocusThreadId: function (tid) { focusThreadId = tid; },
      isMentionOpen: function () { return !!mentionState.open; },
      isSheetOpen: isSheetOpen,
      fork: function (overrides) { return create(Object.assign({}, d, overrides || {})); },
      setWidgetBridge: function (b) { widgetBridge = b || null; },
      onWidgetState: function (fn) { widgetStateSubs.add(fn); return function () { widgetStateSubs.delete(fn); }; },
      openList: openList,
      getConv: function () { return d.getConv ? d.getConv() : null; },
      getConvMeta: function (cid) { return d.getConvMeta ? d.getConvMeta(cid) : null; },
      canWriteConv: canWrite,
      showWidgetPill: showWidgetPill,
      refreshWidgetStatus: function (mid) {
        if (activeMid == null || activeMid !== msgId(mid)) return;
        var m = resolveParentMsg(mid);
        if (m) renderPanel(m);
        syncMobileSheet();
      },
      getWidgetHighlights: function (mid) {
        mid = msgId(mid);
        return {
          activeTid: activeMid === mid ? activeTid : null,
          pending: pending && pending.parentMsgId === mid && pending.anchorKind === 'widget' ? {
            quote_text: pending.quoteText,
            highlight_color: pending.highlight_color || 'amber',
            ...(pending.coords || {}),
          } : null,
        };
      },
    };
  }

  var api = {
    MAX_QUOTE_CHARS: MAX_QUOTE_CHARS,
    COMMENT_TA_MIN: COMMENT_TA_MIN,
    COMMENT_TA_MAX: COMMENT_TA_MAX,
    COMMENT_TA_VH_RATIO: COMMENT_TA_VH_RATIO,
    commentTextareaCap: commentTextareaCap,
    growCommentTextarea: growCommentTextarea,
    growCommentInputsIn: growCommentInputsIn,
    clipQuoteText: clipQuoteText,
    extractCleanSelectionText: extractCleanSelectionText,
    resolveSelectionContext: resolveSelectionContext,
    findQuoteRange: findQuoteRange,
    highlightQuote: highlightQuote,
    clearQuoteHighlight: clearQuoteHighlight,
    resolveCommentTarget: resolveCommentTarget,
    isThreadUnread: isThreadUnread,
    patchThreadList: patchThreadList,
    formatProgressText: formatProgressText,
    syncCommentBadge, reconcileThreadCard, anchorIndex,
    create: create,
  };

  root.LyraComments = api;
  // Fetched ahead, so that a question opens at once. In this file's own bundle it would hold comments back.
  root.LyraLazy?.load('alert-dialog').catch(() => {});
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
