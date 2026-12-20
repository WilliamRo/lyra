// Lyra comments.js: quote-anchored inline comment follow-up threads (Task #172).
// Works in browser UI and exports pure helpers on window.LyraComments and module.exports.
(function (root) {
  'use strict';

  var MAX_QUOTE_CHARS = 500;
  var HIGHLIGHT_NAME = 'lyra-comment-quote';
  var PERSON_BAD_KINDS = Object.freeze({ agent_agent: true });
  var COMMENT_TA_MIN = 36;
  var COMMENT_TA_MAX = 180;
  var COMMENT_TA_VH_RATIO = 0.28;

  function commentTextareaCap(env) {
    var win = env || root;
    var vv = win && win.visualViewport;
    var rawH = (vv && Number(vv.height) > 0) ? Number(vv.height)
      : ((win && Number(win.innerHeight) > 0) ? Number(win.innerHeight) : 900);
    return Math.max(COMMENT_TA_MIN, Math.min(COMMENT_TA_MAX, Math.floor(rawH * COMMENT_TA_VH_RATIO)));
  }

  function growCommentTextarea(ta, growFn, env) {
    if (!ta) return false;
    var win = env || root;
    var cap = commentTextareaCap(win);
    var fn = typeof growFn === 'function' ? growFn : (win && win.LyraBoard && win.LyraBoard.growTextarea);
    if (typeof fn === 'function') return !!fn(ta, cap, COMMENT_TA_MIN);
    if (ta.offsetParent === null) return false;
    ta.style.height = 'auto';
    var next = Math.min(Math.max(ta.scrollHeight, COMMENT_TA_MIN), cap);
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
    if (!range) return null;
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

    if ((typeof startEl.closest === 'function' && startEl.closest('.comment-stack, .msg-head, .msg-foot, .rx-row, .msg-tools, input, textarea, select'))
        || (typeof endEl.closest === 'function' && endEl.closest('.comment-stack, .msg-head, .msg-foot, .rx-row, .msg-tools, input, textarea, select'))) {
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
        if (parent && typeof parent.closest === 'function' && parent.closest('.katex-mathml, .comment-stack')) {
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
        if (!p || typeof p.closest !== 'function' || !p.closest('.katex-mathml, .comment-stack')) {
          out.push(node);
        }
        return;
      }
      var children = node.childNodes || [];
      for (var i = 0; i < children.length; i++) walk(children[i]);
    })(bodyEl);
    return out;
  }

  function findQuoteRange(msgEl, quoteText) {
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
    var idx = full.indexOf(clean);
    var matchLen = clean.length;
    if (idx === -1) {
      // Fallback: match ignoring collapsed whitespace differences.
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
      var nIdx = normFull.indexOf(normNeedle);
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

  // Reconciles the .comment-stack inside a .msg element in place without touching .bubble or open reply drafts.
  function syncCommentStack(msgEl, msg, opts) {
    if (!msgEl || !msg) return null;
    var o = opts || {};
    var threads = Array.isArray(msg.comment_threads) ? msg.comment_threads : [];
    var hasPending = !!(o.pending && !o.pending.sheet && Number(o.pending.parentMsgId) === Number(msg.id));
    var stack = msgEl.querySelector(':scope > .comment-stack');
    if (!threads.length && !hasPending) {
      if (stack) stack.remove();
      return null;
    }
    if (!stack) {
      stack = el('div', { class: 'comment-stack', 'data-parent-msg-id': String(msg.id) });
      msgEl.appendChild(stack);
    }

    var active = [];
    var dismissed = [];
    for (var i = 0; i < threads.length; i++) {
      if (threads[i].dismissed_at != null) dismissed.push(threads[i]);
      else active.push(threads[i]);
    }

    var existingCards = Object.create(null);
    var curChildren = Array.prototype.slice.call(stack.children);
    for (var k = 0; k < curChildren.length; k++) {
      var ch = curChildren[k];
      if (ch.dataset && ch.dataset.threadId) existingCards[ch.dataset.threadId] = ch;
    }

    var desiredNodes = [];
    for (var a = 0; a < active.length; a++) {
      desiredNodes.push(reconcileThreadCard(existingCards[String(active[a].id)], active[a], msg, msgEl, false, o));
    }

    if (dismissed.length) {
      var discOpen = !!(o.dismissedOpen && o.dismissedOpen.has(msg.id));
      var discWrap = stack.querySelector(':scope > .comment-dismissed-group') || el('div', { class: 'comment-dismissed-group' });
      var discBtn = discWrap.querySelector(':scope > .comment-dismissed-toggle');
      var discLabel = dismissed.length + ' dismissed';
      if (!discBtn) {
        discBtn = el('button', {
          type: 'button',
          class: 'comment-dismissed-toggle quiet ctl-face is-compact',
          'aria-expanded': String(discOpen),
        }, discLabel);
        discWrap.appendChild(discBtn);
      } else {
        discBtn.textContent = discLabel;
        discBtn.setAttribute('aria-expanded', String(discOpen));
      }
      discBtn.onclick = function () {
        var curOpen = !!(o.dismissedOpen && o.dismissedOpen.has(msg.id));
        if (o.onToggleDismissedGroup) o.onToggleDismissedGroup(msg.id, !curOpen);
      };
      var discList = discWrap.querySelector(':scope > .comment-dismissed-list');
      if (discOpen) {
        if (!discList) {
          discList = el('div', { class: 'comment-dismissed-list' });
          discWrap.appendChild(discList);
        }
        var dNodes = [];
        for (var d = 0; d < dismissed.length; d++) {
          dNodes.push(reconcileThreadCard(existingCards[String(dismissed[d].id)] || discList.querySelector('.comment-card[data-thread-id="' + dismissed[d].id + '"]'), dismissed[d], msg, msgEl, true, o));
        }
        syncOrderedChildren(discList, dNodes);
      } else if (discList) {
        discList.remove();
      }
      desiredNodes.push(discWrap);
    }

    if (hasPending) {
      var draftCard = stack.querySelector(':scope > .comment-draft-box');
      if (!draftCard || Number(draftCard.dataset.quoteEpoch || 0) !== Number(o.pending.epoch || 0)) {
        if (draftCard) draftCard.remove();
        draftCard = buildDraftBox(o.pending, o);
      } else {
        var draftTarget = resolveCommentTarget(o.conv, msg, null, null, o.projects, !!o.guestNoAgents);
        syncDraftBoxMeta(draftCard, o.pending, draftTarget, o);
      }
      desiredNodes.push(draftCard);
    }

    syncOrderedChildren(stack, desiredNodes);
    growCommentInputsIn(stack, o.growTextarea, root);
    return stack;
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

  function reconcileThreadCard(existing, thread, parentMsg, msgEl, isDismissed, o) {
    var tid = thread.id;
    var expanded = !!(o.expanded && o.expanded.has(tid));
    var unread = isThreadUnread(thread, o.convLastRead, o.viewerId);
    var focused = o.focusThreadId != null && Number(o.focusThreadId) === Number(tid);
    var card = existing || el('div', {
      class: 'comment-card',
      'data-thread-id': String(tid),
    });
    card.className = 'comment-card'
      + (expanded ? ' is-expanded' : '')
      + (isDismissed ? ' is-dismissed' : '')
      + (unread ? ' is-unread' : '')
      + (focused ? ' is-focused' : '');

    // Header bar (preserved or updated in place)
    var head = card.querySelector(':scope > .comment-card-head');
    if (!head) {
      head = el('div', { class: 'comment-card-head' });
      card.appendChild(head);
    }
    var toggle = head.querySelector(':scope > .comment-toggle');
    if (!toggle) {
      toggle = el('button', { type: 'button', class: 'comment-toggle' });
      head.appendChild(toggle);
    }
    toggle.setAttribute('aria-expanded', String(expanded));
    toggle.onmouseenter = function () { if (o.onQuoteHover) o.onQuoteHover(msgEl, thread.quote_text); };
    toggle.onmouseleave = function () { if (o.onQuoteLeave) o.onQuoteLeave(msgEl); };
    toggle.onfocus = function () { if (o.onQuoteHover) o.onQuoteHover(msgEl, thread.quote_text); };
    toggle.onblur = function () { if (o.onQuoteLeave) o.onQuoteLeave(msgEl); };
    toggle.onclick = function () { if (o.onToggleThread) o.onToggleThread(msgEl, parentMsg, tid); };

    var quoteFull = thread.quote_text || '';
    var quoteShort = clipQuoteText(quoteFull, 64);
    var count = Number(thread.message_count || 0);
    var countText = count === 1 ? '1 comment' : count + ' comments';
    var latestPreview = thread.latest_body ? clipQuoteText(thread.latest_body, 72) : '';
    var latestSender = thread.latest_sender && o.resolveSender ? o.resolveSender(thread.latest_sender) : thread.latest_sender;
    var latestWho = latestSender ? renderPersonLabel(latestSender, o.viewerId) + ': ' : '';
    toggle.textContent = '';
    if (unread) toggle.appendChild(el('span', { class: 'comment-unread-dot', 'aria-label': 'Unread comments' }));
    var quoteChipAttrs = { class: 'comment-quote-chip', text: expanded ? quoteFull : '"' + quoteShort + '"' };
    if (expanded && quoteFull.length > 64) {
      quoteChipAttrs['data-tip'] = quoteFull;
      quoteChipAttrs['data-tip-full'] = '';
    }
    toggle.appendChild(el('span', quoteChipAttrs));
    toggle.appendChild(el('span', { class: 'comment-count-pill tnum', text: String(count) }));
    if (!expanded && latestPreview) {
      toggle.appendChild(el('span', { class: 'comment-preview', text: latestWho + latestPreview }));
    }
    toggle.setAttribute('aria-label', 'Comment on "' + quoteShort + '", ' + countText + (unread ? ', unread' : ''));

    var canDismiss = o.canToggleDismiss ? !!o.canToggleDismiss(thread) : false;
    var actBtn = head.querySelector(':scope > .comment-dismiss-btn');
    if (canDismiss) {
      if (!actBtn) {
        actBtn = el('button', { type: 'button', class: 'comment-dismiss-btn quiet ctl-face is-compact' });
        head.appendChild(actBtn);
      }
      actBtn.textContent = isDismissed ? 'Reopen' : 'Dismiss';
      actBtn.onclick = function (ev) {
        ev.stopPropagation();
        if (o.onSetDismissed) o.onSetDismissed(tid, !isDismissed);
      };
    } else if (actBtn) {
      actBtn.remove();
    }

    var bodyWrap = card.querySelector(':scope > .comment-body');
    if (!expanded) {
      if (bodyWrap) bodyWrap.remove();
      return card;
    }

    if (!bodyWrap) {
      bodyWrap = el('div', { class: 'comment-body' });
      card.appendChild(bodyWrap);
    }

    var oldBanner = bodyWrap.querySelector(':scope > .comment-quote-banner');
    if (oldBanner) oldBanner.remove();

    // Loaded state / messages list
    var stateEntry = o.loaded && o.loaded.get ? o.loaded.get(tid) : null;
    var statusEl = bodyWrap.querySelector(':scope > .comment-load-status');
    var listEl = bodyWrap.querySelector(':scope > .comment-messages');

    if (!stateEntry || stateEntry.loading) {
      if (!statusEl) {
        statusEl = el('div', { class: 'comment-load-status muted', role: 'status', text: 'Loading comments\u2026' });
        bodyWrap.appendChild(statusEl);
      } else {
        statusEl.className = 'comment-load-status muted';
        statusEl.textContent = 'Loading comments\u2026';
      }
      if (listEl) listEl.remove();
    } else if (stateEntry.error) {
      if (!statusEl) {
        statusEl = el('div', { class: 'comment-load-status bad', role: 'alert' });
        bodyWrap.appendChild(statusEl);
      } else {
        statusEl.className = 'comment-load-status bad';
      }
      statusEl.textContent = stateEntry.error;
    } else {
      if (statusEl) statusEl.remove();
      if (!listEl) {
        listEl = el('div', { class: 'comment-messages' });
        bodyWrap.appendChild(listEl);
      }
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
    }

    // Reply box: KEEP EXISTING FORM/TEXTAREA INTACT IF ALREADY PRESENT!
    var replyForm = bodyWrap.querySelector(':scope > .comment-reply-form');
    if (o.canReply) {
      var msgsForRoute = stateEntry && stateEntry.messages ? stateEntry.messages : [];
      var targetInfo = resolveCommentTarget(o.conv, parentMsg, thread, msgsForRoute, o.projects, !!o.guestNoAgents);
      if (!replyForm) {
        replyForm = buildReplyForm(tid, thread, targetInfo, o);
        bodyWrap.appendChild(replyForm);
      } else {
        syncReplyFormMeta(replyForm, tid, targetInfo, o);
        var replyTa = replyForm.querySelector('.comment-reply-input');
        if (replyTa) {
          replyTa.placeholder = targetInfo.showSelector ? 'Reply (@ to mention, Ctrl+Enter to send)' : 'Reply (Ctrl+Enter to send)';
        }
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
    var stateKey = JSON.stringify([cm.id, cm.body, cm.state, cm.state_reason || '', cm.progress, cm.deliveries, cm.reactions, senderSig]);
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
      bodyEl.appendChild(o.renderMarkdown(cm.body || '', cm));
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

  function populateTargetSelect(selectEl, targetInfo, selectedId) {
    selectEl.textContent = '';
    var opts = targetInfo.options || [];
    for (var i = 0; i < opts.length; i++) {
      var opt = el('option', { value: String(opts[i].id), text: opts[i].display_name });
      if (selectedId != null && Number(selectedId) === Number(opts[i].id)) opt.selected = true;
      else if (selectedId == null && targetInfo.defaultTarget && Number(targetInfo.defaultTarget.id) === Number(opts[i].id)) opt.selected = true;
      selectEl.appendChild(opt);
    }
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
    var sel = form.querySelector('.comment-target-select');
    var targetWrap = form.querySelector('.comment-target-wrap');
    if (targetInfo.showSelector) {
      if (!targetWrap) {
        sel = el('select', { class: 'comment-target-select', 'aria-label': 'Target agent' });
        targetWrap = el('label', { class: 'comment-target-wrap' },
          el('span', { class: 'muted', text: 'To ' }),
          sel
        );
        form.insertBefore(targetWrap, form.firstChild);
      }
      var draft = o.drafts && o.drafts.get(tid);
      var nextVal = resolveTargetId(targetInfo, draft && draft.targetId);
      populateTargetSelect(sel, targetInfo, nextVal);
      sel.onchange = function () {
        if (o.onDraftChange) o.onDraftChange(tid, { targetId: Number(sel.value) || null });
      };
    } else {
      if (targetWrap) targetWrap.remove();
      var stale = o.drafts && o.drafts.get(tid);
      if (stale) stale.targetId = null;
    }
    var replyTa = form.querySelector('.comment-reply-input');
    if (replyTa) {
      replyTa.placeholder = targetInfo.showSelector ? 'Reply (@ to mention, Ctrl+Enter to send)' : 'Reply (Ctrl+Enter to send)';
    }
  }

  function syncDraftBoxMeta(box, pending, targetInfo, o) {
    box.dataset.guestNoAgents = o.guestNoAgents ? '1' : '0';
    var targetWrap = box.querySelector('.comment-target-wrap');
    var sel = box.querySelector('.comment-target-select');
    var ta = box.querySelector('.comment-draft-input');
    if (targetInfo.showSelector) {
      pending.targetId = resolveTargetId(targetInfo, pending.targetId);
      if (!targetWrap) {
        sel = el('select', { class: 'comment-target-select', 'aria-label': 'Target agent' });
        targetWrap = el('label', { class: 'comment-target-wrap' },
          el('span', { class: 'muted', text: 'To ' }),
          sel
        );
        box.insertBefore(targetWrap, ta || null);
      }
      populateTargetSelect(sel, targetInfo, pending.targetId);
      sel.onchange = function () { pending.targetId = Number(sel.value) || null; };
    } else {
      pending.targetId = null;
      if (targetWrap) targetWrap.remove();
    }
    if (ta) {
      ta.placeholder = targetInfo.showSelector ? 'Add comment (@ to mention, Ctrl+Enter to send)' : 'Add comment (Ctrl+Enter to send)';
    }
  }

  function buildReplyForm(tid, thread, targetInfo, o) {
    var draft = (o.drafts && o.drafts.get(tid)) || {};
    var form = el('form', { class: 'comment-reply-form' });
    syncReplyFormMeta(form, tid, targetInfo, o);

    var ta = el('textarea', {
      class: 'comment-reply-input',
      rows: '1',
      placeholder: targetInfo.showSelector ? 'Reply (@ to mention, Ctrl+Enter to send)' : 'Reply (Ctrl+Enter to send)',
      'aria-label': 'Reply to comment on ' + clipQuoteText(thread.quote_text, 40),
    });
    ta.value = draft.body || '';

    var errEl = el('div', { class: 'comment-form-error', role: 'alert', hidden: true });
    var sendBtn = el('button', { type: 'submit', class: 'primary comment-send-btn ctl-face', text: 'Send' });

    ta.addEventListener('input', function () {
      if (o.onDraftChange) o.onDraftChange(tid, { body: ta.value });
      growCommentTextarea(ta, o.growTextarea, root);
      if (o.attachMention) o.attachMention(ta, form);
    });
    ta.addEventListener('keydown', function (ev) {
      if (o.handleMentionKey && o.handleMentionKey(ev, ta)) return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
        ev.preventDefault();
        if (o.onSubmitReply) o.onSubmitReply(tid, form, ta, sendBtn, errEl);
      }
    });
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (o.onSubmitReply) o.onSubmitReply(tid, form, ta, sendBtn, errEl);
    });

    form.appendChild(ta);
    form.appendChild(el('div', { class: 'comment-reply-actions' }, errEl, sendBtn));
    return form;
  }

  function buildDraftBox(pending, o) {
    var box = el('form', {
      class: 'comment-draft-box',
      'data-quote-epoch': String(pending.epoch || 0),
      'data-guest-no-agents': o.guestNoAgents ? '1' : '0',
    });
    var quoteBanner = el('div', { class: 'comment-quote-banner', text: pending.quoteText });
    box.appendChild(quoteBanner);

    var targetInfo = resolveCommentTarget(o.conv, o.parentMsgForPending, null, null, o.projects, !!o.guestNoAgents);
    var ta = el('textarea', {
      class: 'comment-draft-input',
      rows: '1',
      placeholder: targetInfo.showSelector ? 'Add comment (@ to mention, Ctrl+Enter to send)' : 'Add comment (Ctrl+Enter to send)',
      'aria-label': 'New comment on selection',
    });
    ta.value = pending.body || '';
    var errEl = el('div', { class: 'comment-form-error', role: 'alert', hidden: !pending.error, text: pending.error || '' });
    var cancelBtn = el('button', {
      type: 'button',
      class: 'quiet ctl-face',
      text: 'Cancel',
      onclick: function () { if (o.onCancelCreate) o.onCancelCreate(); }
    });
    var sendBtn = el('button', { type: 'submit', class: 'primary comment-send-btn ctl-face', text: 'Comment' });

    ta.addEventListener('input', function () {
      pending.body = ta.value;
      growCommentTextarea(ta, o.growTextarea, root);
      if (o.attachMention) o.attachMention(ta, box);
    });
    ta.addEventListener('keydown', function (ev) {
      if (o.handleMentionKey && o.handleMentionKey(ev, ta)) return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
        ev.preventDefault();
        if (o.onSubmitCreate) o.onSubmitCreate(ta, sendBtn, errEl);
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        if (o.onCancelCreate) o.onCancelCreate();
      }
    });
    box.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (o.onSubmitCreate) o.onSubmitCreate(ta, sendBtn, errEl);
    });

    box.appendChild(ta);
    box.appendChild(el('div', { class: 'comment-reply-actions' }, errEl, cancelBtn, sendBtn));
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
    var mentionState = { open: false, ta: null, items: [], sel: 0, q: null, listEl: null };
    // The shared phone sheet and pill belong to the controller that opened them (Home's or a joined chat's): only
    // it closes or hides them, and closing drops every handler it set (Task #353 R2).
    var me = {};
    // The message list this controller serves: Home's #messages, or a joined org's thread list (Task #353).
    function messagesBox() {
      return typeof d.messagesBox === 'function' ? d.messagesBox() : (root.document && root.document.getElementById('messages'));
    }

    function closeMention() {
      if (mentionState.listEl && mentionState.listEl.parentNode) {
        mentionState.listEl.remove();
      }
      if (mentionState.ta) {
        mentionState.ta.removeAttribute('aria-activedescendant');
        mentionState.ta.removeAttribute('aria-controls');
      }
      mentionState = { open: false, ta: null, items: [], sel: 0, q: null, listEl: null };
    }

    function attachMention(ta, container) {
      var conv = d.getConv ? d.getConv() : null;
      if (!conv || !d.isGroup || !d.isGroup(conv) || ta.selectionStart !== ta.selectionEnd || !d.mentionCandidates) {
        closeMention();
        return;
      }
      var q = d.mentionQuery ? d.mentionQuery(ta.value, ta.selectionStart) : null;
      var items = q ? d.mentionCandidates(q.query) : [];
      if (!q || !items.length) {
        closeMention();
        return;
      }
      var prevHandle = mentionState.open && mentionState.ta === ta && mentionState.items[mentionState.sel]
        ? mentionState.items[mentionState.sel].handle : null;
      if (!mentionState.listEl || mentionState.ta !== ta) {
        closeMention();
        mentionState.listEl = el('ul', {
          id: 'comment-mention-list',
          class: 'mention-list comment-mention-list',
          role: 'listbox',
          'aria-label': 'Mention member',
        });
        container.appendChild(mentionState.listEl);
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
        var opt = el('li', {
          id: 'comment-mention-opt-' + i,
          role: 'option',
          class: 'mention-item',
          'data-handle': p.handle,
          'aria-selected': String(i === mentionState.sel),
          onpointerdown: function (ev) { ev.preventDefault(); pickMention(i); },
        }, el('span', { class: 'mention-name', text: p.display_name || p.handle }),
          el('span', { class: 'mention-handle', text: '@' + p.handle }));
        list.appendChild(opt);
      });
      mentionState.ta.setAttribute('aria-controls', 'comment-mention-list');
      mentionState.ta.setAttribute('aria-activedescendant', 'comment-mention-opt-' + mentionState.sel);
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

    // Whether comments can be written here: never read-only or agent-to-agent chats, and only where the host says
    // so (a joined org's one-way DM shows its threads without any way to write, Task #353 R2).
    function canWrite(conv) {
      return !!(conv && !conv.read_only && conv.kind !== 'agent_agent' && (!d.canWrite || d.canWrite(conv)));
    }

    function syncOpts(parentMsg) {
      var conv = d.getConv ? d.getConv() : null;
      var convMeta = conv && d.getConvMeta ? d.getConvMeta(conv.id) : null;
      var viewer = d.getViewer ? d.getViewer() : {};
      var canChat = canWrite(conv);
      return {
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
        renderMarkdown: d.renderMarkdown,
        renderDeliveries: d.renderDeliveries,
        growTextarea: d.growTextarea,
        resolveSender: d.resolveSender,
        renderAvatar: d.renderAvatar,
        senderSignature: d.senderSignature,
        onQuoteHover: function (msgEl, quoteText) { highlightQuote(msgEl, quoteText, root); },
        onQuoteLeave: function (msgEl) { clearQuoteHighlight(msgEl && msgEl.ownerDocument, root); },
        onToggleThread: function (msgEl, pMsg, tid) { toggleThread(msgEl, pMsg, tid); },
        onToggleDismissedGroup: function (parentMid, nextOpen) {
          if (nextOpen) dismissedOpen.add(parentMid);
          else dismissedOpen.delete(parentMid);
          patchParentById(parentMid);
        },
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
      };
    }

    function patchParentById(parentMid) {
      if (parentMid == null || !d.getMsg || !d.getMsgNode) return;
      var msg = d.getMsg(parentMid);
      var node = d.getMsgNode(parentMid);
      if (msg && node) syncCommentStack(node, msg, syncOpts(msg));
    }

    function maybeMarkCommentRead(thread) {
      if (!thread || !thread.latest_message_id || !d.markConvRead) return;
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
        loaded.set(tid, { thread: r.thread, messages: r.messages || [], loading: false, error: '' });
        if (r.thread && d.updateParentThread) {
          d.updateParentThread(r.thread.parent_message_id, r.thread);
          if (settledOpts.markRead && expanded.has(tid)) maybeMarkCommentRead(r.thread);
          patchParentById(r.thread.parent_message_id);
        }
        if (settledOpts.focusMsgId) {
          var box0 = messagesBox();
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
      });
    }

    function toggleThread(msgEl, parentMsg, tid) {
      if (expanded.has(tid)) {
        expanded.delete(tid);
        closeMention();
        syncCommentStack(msgEl, parentMsg, syncOpts(parentMsg));
        return;
      }
      expanded.add(tid);
      var threads = parentMsg.comment_threads || [];
      var found = threads.find(function (t) { return t.id === tid; });
      if (found && found.dismissed_at != null) dismissedOpen.add(parentMsg.id);
      syncCommentStack(msgEl, parentMsg, syncOpts(parentMsg));
      ensureLoaded(tid, { force: true, passive: false, markRead: true });
    }

    function openThreadById(parentMid, tid, opts) {
      if (tid == null) return;
      focusThreadId = tid;
      expanded.add(tid);
      var parentMsg = d.getMsg ? d.getMsg(parentMid) : null;
      if (parentMsg) {
        var found = (parentMsg.comment_threads || []).find(function (t) { return t.id === tid; });
        if (found && found.dismissed_at != null) dismissedOpen.add(parentMid);
        patchParentById(parentMid);
      }
      ensureLoaded(tid, Object.assign({ force: true, passive: false, markRead: true }, opts || {}));
    }

    function openCreate(ctx) {
      var conv = d.getConv ? d.getConv() : null;
      if (!ctx || !canWrite(conv)) return;
      hidePill();
      var prevParent = pending ? pending.parentMsgId : null;
      epoch += 1;
      var parentMsg = d.getMsg ? d.getMsg(ctx.messageId) : null;
      var targetInfo = resolveCommentTarget(conv, parentMsg, null, null, d.getProjects ? d.getProjects() : [], isGuestNoAgents());
      pending = {
        parentMsgId: ctx.messageId,
        quoteText: ctx.quoteText,
        anchorKind: ctx.anchorKind || 'body',
        targetId: targetInfo.showSelector && targetInfo.defaultTarget ? targetInfo.defaultTarget.id : null,
        body: '',
        error: '',
        sending: false,
        epoch: epoch,
        clientMsgId: 'c_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
      };
      if (prevParent != null && prevParent !== ctx.messageId) patchParentById(prevParent);

      if (d.isPhoneViewport && d.isPhoneViewport()) {
        pending.sheet = true;
        openMobileSheet(pending, targetInfo);
      } else {
        patchParentById(ctx.messageId);
        var node = d.getMsgNode ? d.getMsgNode(ctx.messageId) : null;
        if (node) {
          highlightQuote(node, pending.quoteText, root);
          var ta = node.querySelector('.comment-draft-input');
          if (ta) ta.focus();
        }
      }
    }

    function cancelCreate() {
      closeMention();
      closeMobileSheet();
      if (!pending) return;
      var mid = pending.parentMsgId;
      pending = null;
      clearQuoteHighlight(root.document, root);
      patchParentById(mid);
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
        quote_text: pending.quoteText,
        anchor_kind: pending.anchorKind,
        body: bodyText,
        client_msg_id: pending.clientMsgId,
      };
      if (pending.targetId != null) payload.target_principal_id = pending.targetId;
      var mid = pending.parentMsgId;
      var mine = pending;                         // this draft: a newer one started meanwhile is left alone
      var myEpoch = convEpoch;
      var curConv = d.getConv ? d.getConv() : null;
      var myConvId = curConv ? curConv.id : null;
      d.api('POST', '/api/v1/messages/' + mid + '/comments', payload).then(function (r) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        if (pending === mine) {
          closeMention();
          closeMobileSheet();
          pending = null;
          clearQuoteHighlight(root.document, root);
        }
        if (r && r.thread) {
          expanded.add(r.thread.id);
          loaded.set(r.thread.id, {
            thread: r.thread,
            messages: r.message ? [r.message] : [],
            loading: false,
            error: '',
          });
          if (d.updateParentThread) d.updateParentThread(mid, r.thread);
        }
        patchParentById(mid);
        if (d.scheduleRefresh) d.scheduleRefresh({ convs: true, board: true });
      }).catch(function (e) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        mine.sending = false;
        if (pending !== mine) return;             // cancelled or replaced: its error is nobody's now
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
      if (sendBtn) sendBtn.disabled = true;
      if (errEl) errEl.hidden = true;
      var sel = form ? form.querySelector('.comment-target-select') : null;
      var payload = {
        body: bodyText,
        client_msg_id: 'cr_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8),
      };
      if (sel && sel.value) payload.target_principal_id = Number(sel.value);
      var myEpoch = convEpoch;
      var curConv = d.getConv ? d.getConv() : null;
      var myConvId = curConv ? curConv.id : null;
      d.api('POST', '/api/v1/comments/' + tid + '/messages', payload).then(function (r) {
        var nowConv = d.getConv ? d.getConv() : null;
        if (convEpoch !== myEpoch || !nowConv || nowConv.id !== myConvId) return;
        closeMention();
        drafts.delete(tid);
        if (ta) {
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
          d.updateParentThread(r.thread.parent_message_id, r.thread);
          dismissedOpen.delete(r.thread.parent_message_id);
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
        if (dismissed) expanded.delete(tid);
        if (d.updateParentThread) d.updateParentThread(r.thread.parent_message_id, r.thread);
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
      var targetWrap = sheet.querySelector('#comment-sheet-target-wrap');
      var targetSel = sheet.querySelector('#comment-sheet-target');
      var ta = sheet.querySelector('#comment-sheet-body');
      if (targetWrap && targetSel) {
        targetWrap.hidden = !targetInfo.showSelector;
        if (targetInfo.showSelector) {
          pend.targetId = resolveTargetId(targetInfo, pend.targetId);
          populateTargetSelect(targetSel, targetInfo, pend.targetId);
          targetSel.onchange = function () { pend.targetId = Number(targetSel.value) || null; };
        } else {
          pend.targetId = null;
          targetSel.onchange = null;
          targetSel.replaceChildren();
        }
      }
      if (ta) {
        ta.placeholder = targetInfo.showSelector ? 'Add comment (@ to mention, Ctrl+Enter to send)' : 'Add comment (Ctrl+Enter to send)';
      }
    }

    function syncMobileSheet() {
      if (!pending || !pending.sheet || !isSheetOpen()) return;
      var conv = d.getConv ? d.getConv() : null;
      var parentMsg = d.getMsg ? d.getMsg(pending.parentMsgId) : null;
      var targetInfo = resolveCommentTarget(conv, parentMsg, null, null, d.getProjects ? d.getProjects() : [], isGuestNoAgents());
      applyMobileSheetMeta(pending, targetInfo);
    }

    // Mobile sheet & floating pill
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
      if (quoteEl) quoteEl.textContent = pend.quoteText;
      applyMobileSheetMeta(pend, targetInfo);
      if (errEl) { errEl.textContent = ''; errEl.hidden = true; }
      if (ta) {
        ta.value = pend.body || '';
        ta.oninput = function () {
          pend.body = ta.value;
          growCommentTextarea(ta, d.growTextarea, root);
          if (form) attachMention(ta, form);
        };
        ta.onkeydown = function (ev) {
          if (handleMentionKey(ev, ta)) return;
          if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
            ev.preventDefault();
            submitCreate(ta, sendBtn, errEl);
          }
        };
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
        cancelCreate();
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
      sheet._lcOwner = null;
      var sform = sheet.querySelector('#comment-sheet-form');
      var scancel = sheet.querySelector('#comment-sheet-cancel');
      var sbody = sheet.querySelector('#comment-sheet-body');
      if (sform) sform.onsubmit = null;
      if (scancel) scancel.onclick = null;
      if (sbody) { sbody.oninput = null; sbody.onkeydown = null; }
      sheet.oncancel = null;
      sheet.onclick = null;
      var quoteEl = sheet.querySelector('#comment-sheet-quote');
      var targetWrap = sheet.querySelector('#comment-sheet-target-wrap');
      var targetSel = sheet.querySelector('#comment-sheet-target');
      var ta = sheet.querySelector('#comment-sheet-body');
      var errEl = sheet.querySelector('#comment-sheet-error');
      if (quoteEl) quoteEl.textContent = '';
      if (targetWrap) targetWrap.hidden = true;
      if (targetSel) {
        targetSel.onchange = null;
        targetSel.replaceChildren();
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
      pill.hidden = true;
    }

    function updateMobilePill() {
      // Task #328: a caret moving in a text box is no selection in the thread; leave before any viewport read.
      var ae = root.document && root.document.activeElement;
      var s0 = ae && /^(TEXTAREA|INPUT)$/.test(ae.tagName) && root.getSelection && root.getSelection();
      var msgs = s0 && messagesBox();
      if (s0 && (s0.isCollapsed || !msgs || !msgs.contains(s0.anchorNode))) { hidePill(); return; }
      var pill = root.document && root.document.getElementById('comment-pill');
      if (!pill || !d.isPhoneViewport || !d.isPhoneViewport()) {
        hidePill();
        return;
      }
      var conv = d.getConv ? d.getConv() : null;
      if (!conv || !canWrite(conv) || (d.hasModalOpen && d.hasModalOpen())) {
        hidePill();
        return;
      }
      var sel = root.getSelection && root.getSelection();
      var box = messagesBox();
      // The list must be on screen: a selection left in a chat behind another tab offers nothing.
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
            var pMsg = d.getMsg ? d.getMsg(payload.parent_message_id) : null;
            var curT = pMsg && (pMsg.comment_threads || []).find(function (t) { return t.id === payload.thread_id; });
            if (curT) {
              curT.dismissed_at = payload.op === 'dismissed' ? (Date.now() / 1000) : null;
              if (payload.op === 'dismissed') expanded.delete(payload.thread_id);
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

    function resetConv() {
      convEpoch += 1;
      closeMention();
      closeMobileSheet();
      hidePill();
      pending = null;
      focusThreadId = null;
      loadSeqs.clear();
      pendingLoadOpts.clear();
      expanded.clear();
      dismissedOpen.clear();
      loaded.clear();
      drafts.clear();
      clearQuoteHighlight(root.document, root);
    }

    function isSheetOpen() {
      var sheet = root.document && root.document.getElementById('comment-sheet');
      return !!(sheet && (typeof sheet.showModal === 'function' ? sheet.open : !sheet.hidden));
    }

    function growVisibleInputs() {
      var doc = root.document;
      if (!doc) return;
      var box = messagesBox();
      if (box) growCommentInputsIn(box, d.growTextarea, root);
      if (isSheetOpen()) {
        var sheetTa = doc.getElementById('comment-sheet-body');
        if (sheetTa) growCommentTextarea(sheetTa, d.growTextarea, root);
      }
    }

    function syncVisibleThreads() {
      var seen = new Set();
      var doc = root.document;
      var box1 = messagesBox();
      if (box1 && typeof box1.querySelectorAll === 'function') {
        var stacks = box1.querySelectorAll('.comment-stack[data-parent-msg-id]');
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
      syncMessageEl: function (msgEl, m) { return syncCommentStack(msgEl, m, syncOpts(m)); },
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
      updateMobilePill: updateMobilePill,
      hidePill: hidePill,
      resetConv: resetConv,
      growVisibleInputs: growVisibleInputs,
      syncVisibleThreads: syncVisibleThreads,
      setFocusThreadId: function (tid) { focusThreadId = tid; },
      isMentionOpen: function () { return !!mentionState.open; },
      isSheetOpen: isSheetOpen,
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
    syncCommentStack: syncCommentStack,
    create: create,
  };

  root.LyraComments = api;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
