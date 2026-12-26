// Task #509: lazy thread navigation, #id jumps, keyboard thread routing and global hotkeys.
(function (root) {
  'use strict';

  var PAGER_SCOPE = '.conv-kids,.conv-group,.pool-tile,.pool-loose,.provider-section,.member-picker,.nb-root,.skill-root,.am-diary,.wi-section,#members-body,.invites-closed,#invites,.admin-section,.servers-list-col,.proj-list,.proj-detail,#thread-search,#unread-menu,#pinned-popover,#needs,#guest-needs,#roster-groups,.rail-group,.drawer-section-box,.ga-panel,dialog[open]';

  function markJump(id, cardIndex) {
    $('messages').querySelectorAll('.is-jump-target').forEach(function (el) {
      el.classList.remove('is-jump-target');
      el.style.removeProperty('--jump-delay');
    });
    S.jump.id = Number(id);
    S.jump.cardIndex = cardIndex != null ? Number(cardIndex) : null;
    S.jump.at = Date.now();
  }

  // Centre a loaded message in the thread (top-aligned when it is taller than the view).
  function scrollToTarget(el, opts) {
    var box = $('messages');
    if (!el) return false;
    var smooth = !!(opts && opts.smooth) && !reducedMotion();
    var offset = el.getBoundingClientRect().top - box.getBoundingClientRect().top;
    var top = box.scrollTop + offset - Math.max(12, (box.clientHeight - el.offsetHeight) / 2);
    S.win.quietUntil = Date.now() + (smooth ? 900 : 250);
    box.scrollTo({ top: Math.max(0, top), behavior: smooth ? 'smooth' : 'auto' });
    return true;
  }

  function scrollToMessage(id, opts) {
    return scrollToTarget(msgNode(id), opts);
  }

  function focusQuestionCard(msgId, cardIndex, opts) {
    var node = msgNode(msgId);
    if (!node) return;
    var card = cardIndex != null
      ? node.querySelector('.md-q[data-q-index="' + CSS.escape(String(cardIndex)) + '"]')
      : null;
    if (card) {
      scrollToTarget(card, opts);
      card.focus({ preventScroll: true });
      return;
    }
    scrollToTarget(node, opts);
    node.focus({ preventScroll: true });
  }

  async function jumpToQuestion(q, reservedSeq) {
    if (!q) return;
    if (reservedSeq != null && reservedSeq !== S.jump.seq) return;
    var key = B.questionKey(q);
    S.needsKey = key;
    S.currentQuestionKey = key;
    if (!isGuest()) renderNeeds();
    showThread();
    await jumpToMessage(q.message_id, { convId: q.conversation_id, cardIndex: q.card_index }, reservedSeq);
  }

  async function jumpToMessage(targetId, opts, reservedSeq) {
    var id = Number(targetId);
    if (!Number.isInteger(id) || id <= 0) return;
    var o = opts || {};
    var seq;
    if (reservedSeq != null) {
      if (reservedSeq !== S.jump.seq) return;
      seq = reservedSeq;
    } else {
      closeRefChoiceMenu(false);
      seq = ++S.jump.seq;
    }
    var miss = function (text) { toast(o.miss || text, 'bad'); };
    var here = function () { return (S.conv && S.conv.id != null && S.msgsConvId === S.conv.id ? S.conv.id : null); };
    var ids = function () { return (here() != null ? S.msgs.map(function (m) { return m.id; }) : []); };
    var known = o.convId != null ? Number(o.convId) : null;
    var plan = B.jumpPlan(id, ids(), here(), known);
    if (plan === 'locate') {
      try {
        known = (await api('GET', '/api/v1/messages/' + id + '/location')).conversation_id;
      } catch (e) {
        if (seq === S.jump.seq && e.name !== 'AbortError') {
          miss(e.status === 403 ? 'Message #' + id + ' is in a conversation you are not part of.'
            : e.status === 404 ? 'Message #' + id + ' does not exist.' : 'Could not find message #' + id + '.');
        }
        return;
      }
      if (seq !== S.jump.seq) return;
      plan = B.jumpPlan(id, ids(), here(), known);
    }
    if (plan !== 'open' && !threadVisible()) {
      showThread();
      if (!mqWide.matches) $('conv-back').focus({ preventScroll: true });
    }
    var curConv = here();
    var hitRun = (curConv != null && (known === curConv || plan === 'scroll')) ? findRunForMsgId(id, curConv) : null;
    if (hitRun) {
      markJump(hitRun.id, o.cardIndex);
      var rnode = msgNode(hitRun.id);
      if (rnode) applyJumpMark(rnode, { id: hitRun.id });
      scrollToMessage(hitRun.id, { smooth: false });
      ensureCompactRuns().then(function (ui) {
        if (ui && here() === (S.conv && S.conv.id)) ui.open(msgNode(hitRun.id), hitRun, { targetId: id });
      }).catch(function () {});
      return;
    }
    if (plan === 'scroll') {
      markJump(id, o.cardIndex);
      var node = msgNode(id);
      if (node) applyJumpMark(node, { id: id });
      if (o.cardIndex != null) focusQuestionCard(id, o.cardIndex, { smooth: true });
      else scrollToMessage(id, { smooth: true });
    } else if (plan === 'around') {
      await loadWindow(B.aroundQuery(id), { jumpTo: id, cardIndex: o.cardIndex });
      if (o.cardIndex != null && seq === S.jump.seq) focusQuestionCard(id, o.cardIndex);
    } else if (known != null) {
      var hasConv = S.convs.some(function (c) { return c.id === known; });
      if (!hasConv) {
        try { hasConv = !!(await fetchConvById(known)); } catch (e) { if (e.name === 'AbortError') return; hasConv = false; }
        if (seq !== S.jump.seq) return;
      }
      if (hasConv) {
        await openConv(known, { user: true, around: id, cardIndex: o.cardIndex });
        if (o.cardIndex != null && seq === S.jump.seq) focusQuestionCard(id, o.cardIndex);
      } else {
        miss('Message #' + id + ' is in a conversation that is not on your list.');
      }
    } else {
      miss('Message #' + id + ' is in a conversation that is not on your list.');
    }
  }

  async function handleMessageRefClick(targetId, ev) {
    var id = Number(targetId);
    if (!Number.isInteger(id) || id <= 0) return;
    var anchor = ev && ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : null;
    if (anchor && refChoice.suppressAnchor === anchor) {
      refChoice.suppressAnchor = null;
      return;
    }
    refChoice.suppressAnchor = null;
    closeRefChoiceMenu(false);
    var currentConvId = S.conv && S.conv.id != null ? S.conv.id : null;

    if (currentConvId != null && S.msgsConvId === currentConvId && S.msgs.some(function (m) { return m.id === id; })) {
      jumpToMessage(id);
      return;
    }
    var foundTask = findTaskWithProject(id);
    if (!foundTask) {
      jumpToMessage(id);
      return;
    }
    var seq = ++S.jump.seq;
    var navigation = S.navigation;
    var hostRow = anchor && anchor.closest ? anchor.closest('.msg[data-msg-id]') : null;
    var hostMsgId = hostRow ? hostRow.dataset.msgId : null;
    var chipIdx = hostRow && anchor
      ? Array.from(hostRow.querySelectorAll('.md-msg-ref[data-msg-id="' + id + '"]')).indexOf(anchor)
      : -1;
    var box = $('messages');
    var r = anchor && anchor.isConnected ? anchor.getBoundingClientRect() : null;
    var br = r && box && box.contains(anchor) ? box.getBoundingClientRect() : null;
    var wasVisibleAtClick = !!(r && (r.width || r.height)
      && (!br || (r.bottom > br.top && r.top < br.bottom && r.right > br.left && r.left < br.right))
      && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth);
    var meta = { hostMsgId: hostMsgId, chipIdx: chipIdx, wasVisibleAtClick: wasVisibleAtClick,
      scrollTop: box ? box.scrollTop : 0, scrollLeft: box ? box.scrollLeft : 0 };
    dispatchMessageRefDisambig(id, anchor, seq, navigation, currentConvId, meta);
  }

  function enterThread(ev) {
    var rows = threadRows();
    var newest = rows[rows.length - 1];
    if (newest) { if (ev && ev.preventDefault) ev.preventDefault(); focusRow(newest); }
    else if (!$('pinned-bar').hidden && $('pinned-bar').querySelector('.pinned-bar-jump')) {
      if (ev && ev.preventDefault) ev.preventDefault();
      $('pinned-bar').querySelector('.pinned-bar-jump').focus();
    } else if ($('task-strip').getClientRects().length) {
      if (ev && ev.preventDefault) ev.preventDefault();
      $('task-strip').focus();
    } else {
      var hb = visHdrBtn();
      if (hb) { if (ev && ev.preventDefault) ev.preventDefault(); hb.focus(); }
    }
  }

  function onMsgKey(ev, m) {
    var row = ev.currentTarget;
    if (!row || !row.isConnected) return;
    if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) { onMsgContextMenu(ev, m); return; }
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
    if (ev.target === row) {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        if (B.messageRef(m)) openMsgMenu(ev, m);
        return;
      }
      if (ev.key === 'ArrowRight') {
        var c = rowControls(row);
        if (c.length) { ev.preventDefault(); c[0].focus(); }
        return;
      }
      var rows = threadRows();
      if (ev.key === 'ArrowUp' && row === rows[0]) {
        var pinJump = !$('pinned-bar').hidden ? $('pinned-bar').querySelector('.pinned-bar-jump') : null;
        var above = pinJump || ($('task-strip').getClientRects().length ? $('task-strip') : visHdrBtn());
        if (above) { ev.preventDefault(); above.focus(); return; }
      }
      var to = B.rowStep(rows.length, rows.indexOf(row), ev.key);
      if (to === null) return;
      ev.preventDefault();
      if (to === 'composer') focusComposer(); else focusRow(rows[to]);
      return;
    }
    var ctl = ev.target && ev.target.closest ? ev.target.closest('button, a[href]') : null;
    if (!ctl || ctl.closest('.md-q')) return;
    var ctrls = rowControls(row);
    var idxTo = B.controlStep(ctrls.length, ctrls.indexOf(ctl), ev.key);
    if (idxTo === null) return;
    ev.preventDefault();
    if (idxTo === 'row') focusRow(row); else ctrls[idxTo].focus();
  }

  function rowFocusMark(box) {
    var ae = document.activeElement;
    var row = ae && box.contains(ae) ? ae.closest('.msg[data-msg-id]') : null;
    if (!row || !row.dataset.msgId || ae.closest('.md-q')) return null;
    if (ae === row) return { mid: row.dataset.msgId };
    return { mid: row.dataset.msgId, hashKey: ae.dataset.hashKey, emoji: ae.dataset.emoji || null, act: ae.dataset.act || null,
      cls: ae.className, label: ae.textContent, index: rowControls(row).indexOf(ae) };
  }

  function rowFocusRestore(box, mark) {
    if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
    var row = box.querySelector('.msg[data-msg-id="' + CSS.escape(mark.mid) + '"]');
    if (!row) return;
    var el = null;
    if (mark.hashKey) el = row.querySelector('.md-hash[data-hash-key="' + CSS.escape(mark.hashKey) + '"]');
    else if (mark.emoji) el = row.querySelector('.rx-pill[data-emoji="' + CSS.escape(mark.emoji) + '"]');
    else if (mark.act) el = row.querySelector('.msg-foot [data-act="' + CSS.escape(mark.act) + '"]');
    else if (mark.cls !== undefined) {
      var c = rowControls(row);
      el = c.find(function (x) { return x.className === mark.cls && x.textContent === mark.label; })
        || (mark.index >= 0 && c[mark.index] && c[mark.index].className === mark.cls ? c[mark.index] : null);
    }
    (el || row).focus({ preventScroll: true });
  }

  function stepConversation(dir) {
    var flat = orderedConvs().flat;
    if (!flat.length) return;
    var at = S.conv && S.conv.id != null ? flat.findIndex(function (c) { return c.id === S.conv.id; }) : -1;
    var next = flat[Math.max(0, Math.min(flat.length - 1, at === -1 ? 0 : at + dir))];
    if (next) openConv(next.id, { user: true });
  }

  function stepNeeds(dir) {
    var items = isGuest()
      ? mentionNeeds().map(function (c) { return { key: 'm:' + c.id, kind: 'mention', c: c }; })
      : (S.questions || []).map(function (q) { return { key: B.questionKey(q), kind: 'question', q: q }; })
          .concat(((S.board && S.board.comment_needs) || []).map(function (c) { return { key: 'c:' + c.thread_id, kind: 'comment', c: c }; }))
          .concat(policyWaits())
          .concat(S.needs.map(function (n) { return { key: 'a:' + n.agent.id, kind: 'agent', n: n }; }));
    var nextKey = B.nextNeedsKey(items.map(function (x) { return x.key; }), S.needsKey, dir);
    if (!nextKey) return;
    var next = items.find(function (x) { return x.key === nextKey; });
    if (!next) return;
    var idx = items.findIndex(function (x) { return x.key === nextKey; });
    if (idx >= 0) {
      if (!isGuest()) {
        var qLen = (S.questions || []).length;
        if (next.kind === 'question' && idx >= 3 && !S.questionsExpanded) S.questionsExpanded = true;
        var hiddenCount = !S.questionsExpanded && qLen > 3 ? qLen - 3 : 0;
        var rowIdx = next.kind === 'question' ? idx : idx - hiddenCount;
        S.needsPage = B.pageForIndex(Math.max(0, rowIdx), B.LIST_PAGE_SIZE);
      } else {
        S.needsPage = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
      }
    }
    S.needsKey = next.key;
    if (next.kind === 'mention') {
      renderNeeds();
      openConv(next.c.id, { user: true });
      return;
    }
    if (next.kind === 'wait') { openPolicyWait(next); return; }
    if (next.kind === 'comment') {
      renderNeeds();
      openConv(next.c.conversation_id, { user: true, around: next.c.message_id,
        commentThreadId: next.c.thread_id, commentMessageId: next.c.message_id });
      return;
    }
    if (next.kind === 'question') {
      jumpToQuestion(next.q);
      return;
    }
    S.currentQuestionKey = null;
    renderNeeds();
    openWith(next.n.agent);
  }

  function nextUnread() {
    var flat = orderedConvs().all;
    var at = S.conv && S.conv.id != null ? flat.findIndex(function (c) { return c.id === S.conv.id; }) : -1;
    for (var i = 1; i <= flat.length; i++) {
      var c = flat[(at + i + flat.length) % flat.length];
      if (B.ownerUnread(c, S.view)) { openConv(c.id, { user: true }); return; }
    }
  }

  function hoveredPagerAt(x, y) {
    if (Array.from(document.querySelectorAll('.ctx-menu:not(#unread-menu):not([hidden]),[role="listbox"]:not([hidden]),#lightbox:not([hidden])'))
        .some(function (e) { return e.getClientRects().length; })) return null;
    var scope = Array.from(document.querySelectorAll('dialog[open]')).filter(function (d) { return d.getClientRects().length; }).pop()
      || [$('unread-menu'), $('pinned-popover')].find(function (e) { return e && !e.hidden && e.getClientRects().length; });
    if (scope) {
      var r = scope.getBoundingClientRect();
      if (x < r.left || x > r.right || y < r.top || y > r.bottom) return null;
    }
    var rootEl = scope || document.body;
    var top = (document.elementsFromPoint(x, y) || []).find(function (e) { return e instanceof Element && rootEl.contains(e); });
    if (!top) return null;
    var dir = top.closest('.pager,.task-pager');
    if (dir && rootEl.contains(dir) && dir.getClientRects().length) return { pager: dir, host: dir.closest(PAGER_SCOPE) || rootEl };
    for (var n = top; n && rootEl.contains(n); n = n.parentElement) {
      if (n.matches && n.matches(PAGER_SCOPE)) {
        var list = Array.from(n.querySelectorAll('.pager,.task-pager')).filter(function (p) {
          if (!p.getClientRects().length) return false;
          for (var c = p.parentElement; c && c !== n; c = c.parentElement) {
            if (c.matches && c.matches(PAGER_SCOPE) && !c.contains(top)) return false;
          }
          return true;
        });
        if (list.length) {
          var dy = function (p) { return Math.abs(p.getBoundingClientRect().top - y); };
          return { pager: list.reduce(function (a, b) { return (dy(a) <= dy(b) ? a : b); }), host: n };
        }
      }
      if (n === rootEl) break;
    }
    return null;
  }

  function onGlobalKey(ev, pt) {
    if ($('main').hidden) return;
    var key = ev.key;
    var hp = pt || hoverPt;
    if ((key === 'a' || key === 'd') && !ev.defaultPrevented && !ev.ctrlKey && !ev.metaKey && !ev.altKey
        && !ev.shiftKey && !ev.repeat && !ev.isComposing && ev.keyCode !== 229
        && mqFineDesktop.matches && !isPhoneViewport() && hp.ok
        && !isTyping(ev.target) && !isTyping(document.activeElement)) {
      var hit = hoveredPagerAt(hp.x, hp.y);
      var btn = hit && hit.pager.querySelector('[data-pager-dir="' + (key === 'a' ? 'prev' : 'next') + '"]');
      if (btn && !btn.disabled) {
        if (ev.preventDefault) ev.preventDefault();
        var prev = document.activeElement;
        var inHost = !!(prev && prev !== document.body && hit.host.contains(prev));
        B._hoverPaging = true;
        try { btn.click(); } finally { B._hoverPaging = false; }
        if (inHost && !prev.isConnected) {
          var fb = hit.host.querySelector('.pager-btn:not(:disabled),.task-pager-step:not(:disabled),button:not(:disabled)');
          if (fb) fb.focus({ preventScroll: true });
        } else if (prev && prev.isConnected && document.activeElement !== prev) prev.focus({ preventScroll: true });
        else if ((!prev || prev === document.body) && document.activeElement !== document.body && document.activeElement) document.activeElement.blur();
      }
      return;
    }
    if (ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey && !ev.isComposing
        && (key.toLowerCase() === 'o' || key.toLowerCase() === 'i')) {
      if (!S.board || $('main').hidden || isTyping(ev.target) || hasFloatingOverlayOpen() || isPhoneViewport()) return;
      if (ev.preventDefault) ev.preventDefault();
      stepJumplist(key.toLowerCase() === 'o' ? -1 : 1);
      return;
    }
    if (anyDialogOpen()) return;
    if (ev.altKey && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && (key === 'ArrowUp' || key === 'ArrowDown')) {
      if (ev.preventDefault) ev.preventDefault();
      stepConversation(key === 'ArrowUp' ? -1 : 1);
      return;
    }
    if (isTyping(ev.target) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    var inMenuOrList = !!(ev.target && ev.target.closest && ev.target.closest('[role="menu"], [role="listbox"], [role="combobox"]'));
    if ((key === 'j' || key === 'k') && currentTab() === 'chats' && !inMenuOrList) {
      if (ev.preventDefault) ev.preventDefault();
      stepConversation(key === 'j' ? 1 : -1);
    } else if (key.toLowerCase() === 'm' && currentTab() === 'chats' && S.conv && B.isGroup(S.conv)) {
      if (ev.preventDefault) ev.preventDefault();
      var mb = Array.from($('conv-header').querySelectorAll('[aria-controls="members-drawer"]')).find(function (b) { return b.getClientRects().length; });
      lazyOpenMembers(S.conv.id, mb);
    } else if (key === 'i' && !ev.shiftKey && !ev.isComposing && !isPhoneViewport() && currentTab() === 'chats'
        && !hasFloatingOverlayOpen() && !inMenuOrList) {
      if (!$('composer').hidden && !$('compose-body').disabled && !$('compose-body').readOnly && $('compose-body').getClientRects().length) {
        if (ev.preventDefault) ev.preventDefault();
        $('compose-body').focus();
      }
    } else if (key === '/') {
      if (!$('composer').hidden) { if (ev.preventDefault) ev.preventDefault(); setTab('chats'); $('compose-body').focus(); }
    } else if (key === '?') {
      if (ev.preventDefault) ev.preventDefault();
      $('help-dialog').showModal();
    } else if (key === 'n' || key === 'N') {
      if (ev.preventDefault) ev.preventDefault();
      stepNeeds(key === 'N' ? -1 : 1);
    } else if (key.toLowerCase() === 'x') {
      if (ev.preventDefault) ev.preventDefault();
      nextUnread();
    } else if (key.toLowerCase() === 'h') {
      if (ev.preventDefault) ev.preventDefault();
      toggleSidebar();
    } else if (S.conv && S.conv.id != null && (key === 'f' || key === 'F' || ((key === 'w' || key === 'W') && !ev.shiftKey && !ev.isComposing && (!$('ext-thread-view') || $('ext-thread-view').hidden) && !inMenuOrList))) {
      if (ev.preventDefault) ev.preventDefault();
      showThread();
      if (key === 'f' || key === 'F') openThreadSearch();
      else {
        var anchor = visHdrBtn('.conv-widgets-btn, .conv-face-btn, .task-badge-btn, .conv-overflow-btn') || { x: 24, y: 96 };
        openLiveWidgets(anchor, S.conv.id, { triggerEl: document.activeElement });
      }
    }
  }

  function openRosterAgent(agentId) {
    if (isGuest()) return;
    var a = agentById(agentId);
    if (!a || a.status !== 'admitted') return;
    if (!S.view.expandedAgentIds.includes(a.id)) S.view.expandedAgentIds.push(a.id);
    var provKey = agentProviderKey(a);
    if (S.view.expandedProviderIds && S.view.expandedProviderIds.includes(provKey)) {
      S.view.expandedProviderIds = S.view.expandedProviderIds.filter(function (k) { return k !== provKey; });
    }
    ensureAgentPageVisible(a.id);
    S.focusedAgentId = a.id;
    if (!mqDesktop.matches) S.view.activeTab = 'agents';
    else if (S.view.sidebarCollapsed) { S.view.sidebarCollapsed = false; applySidebar(); }
    saveView();
    renderTabs();
    renderAgents();
    trackRecentView();
    requestAnimationFrame(function () {
      var row = Array.from(document.querySelectorAll('.agent[data-agent-id="' + a.id + '"] .agent-main'))
        .find(function (el) { return el.getClientRects().length; });
      if (row) { row.scrollIntoView({ block: 'center' }); row.focus({ preventScroll: true }); }
    });
  }

  function openSectionFromQuick(section) {
    if (section === 'senate' || section === 'servers') { openSenateSubtab('governance'); return; }
    if (section === 'chats') {
      if (isPhoneViewport() && widgetsUI) widgetsUI.leave();
      S.view.activeTab = 'chats';
      S.view.mobileChatView = 'list';
      saveView();
      renderTabs();
      trackRecentView();
      maybeMarkRead();
      return;
    }
    if (section === 'projects') {
      if (widgetsUI) widgetsUI.leave();
      S.view.activeTab = 'projects';
      S.view.projectView = 'list';
      saveView();
      renderTabs();
      renderProjects(false, true);
      trackRecentView();
      return;
    }
    setTab(section);
  }

  function stepJumplist(dir) {
    if (!jumplist || !S.board || $('main').hidden) return false;
    var v = jumplistValidator();
    var target = dir < 0 ? jumplist.back(v.isValid) : jumplist.forward(v.isValid);
    if (!target) { renderChatTabs(); return false; }
    var item = resolveRecentItem(target, v.byKey);
    if (!item || typeof item.run !== 'function') { renderChatTabs(); return false; }
    cancelComposerFocus();
    jumplistRestoring = true;
    try {
      item.run();
    } finally {
      jumplistRestoring = false;
      renderChatTabs();
    }
    return true;
  }

  async function openConvInNewTab(id, opts) {
    var entry = { type: 'conv', id: id };
    var bg = !!(opts && opts.background);
    if (!S.convs.some(function (c) { return c.id === id; }) && S.convArchive.archived_count > 0) {
      try { await fetchConvById(id); } catch (e) { if (e.name === 'AbortError') return; }
    }
    if (chatTabs && isValidChatTab(entry)) {
      var anchorKey = ensureActiveChatTabSeeded();
      chatTabs.open(entry, anchorKey ? { activeKey: anchorKey, afterKey: anchorKey } : undefined);
    }
    if (bg) renderChatTabs();
    else openConv(id, { user: true });
  }

  function openAgentInNewTab(a) {
    if (!a || isGuest()) return;
    var dm = convWithAgent(a.id);
    var entry = dm ? { type: 'conv', id: dm.id } : { type: 'agent', id: a.id };
    if (chatTabs && isValidChatTab(entry)) {
      var anchorKey = ensureActiveChatTabSeeded();
      chatTabs.open(entry, anchorKey ? { activeKey: anchorKey, afterKey: anchorKey } : undefined);
    }
    openWith(a);
  }

  function nearestPriorOpenTabKey(excludeKey) {
    if (!jumplist || !chatTabs || !MOD.recent) return null;
    var list = jumplist.entries();
    var curIdx = jumplist.index();
    for (var i = curIdx - 1; i >= 0; i--) {
      var e = list[i];
      if (!e || (e.type !== 'conv' && e.type !== 'agent' && e.type !== 'human')) continue;
      var k = MOD.recent.viewKey(e);
      if (k && k !== excludeKey && chatTabs.has(k) && isValidChatTab(e)) return k;
    }
    return null;
  }

  function openChatTabEntry(entry, opts) {
    if (!entry) return;
    if (entry.type === 'conv') {
      openConv(entry.id, { user: true });
    } else if (entry.type === 'agent') {
      var a = agentById(entry.id);
      if (a) openWith(a, opts || undefined);
    } else if (entry.type === 'human') {
      var p = (S.people || []).find(function (x) { return x.id === entry.id; });
      if (p) openWithHuman(p, opts || undefined);
    }
  }

  function closeChatTab(key, focusNeighbor) {
    if (!chatTabs || !MOD.recent) return;
    var cur = activeChatView();
    var curKey = cur ? MOD.recent.viewKey(cur) : null;
    var wasSingle = chatTabs.size() <= 1;
    if (wasSingle && key === curKey) return;
    var priorKey = key === curKey ? nearestPriorOpenTabKey(key) : null;
    var res = chatTabs.close(key, priorKey ? { priorKey: priorKey } : undefined);
    if (!res.removed) return;
    if (key === curKey && res.next) {
      activeChatTabKey = MOD.recent.viewKey(res.next);
      openChatTabEntry(res.next, { focusComposer: false });
    } else {
      renderChatTabs();
    }
    if (focusNeighbor) {
      var targetKey = res.next ? MOD.recent.viewKey(res.next) : null;
      var list = $('chat-tabs-list');
      var btn = (targetKey && list.querySelector('.chat-tab[data-tab-key="' + CSS.escape(targetKey) + '"] .chat-tab-open'))
        || list.querySelector('.chat-tab-open');
      if (btn) btn.focus({ preventScroll: true });
    }
  }

  root.LyraThreadNav = {
    markJump: markJump,
    scrollToTarget: scrollToTarget,
    scrollToMessage: scrollToMessage,
    focusQuestionCard: focusQuestionCard,
    jumpToQuestion: jumpToQuestion,
    jumpToMessage: jumpToMessage,
    handleMessageRefClick: handleMessageRefClick,
    enterThread: enterThread,
    onMsgKey: onMsgKey,
    rowFocusMark: rowFocusMark,
    rowFocusRestore: rowFocusRestore,
    stepConversation: stepConversation,
    stepNeeds: stepNeeds,
    nextUnread: nextUnread,
    hoveredPagerAt: hoveredPagerAt,
    onGlobalKey: onGlobalKey,
    openRosterAgent: openRosterAgent,
    openSectionFromQuick: openSectionFromQuick,
    stepJumplist: stepJumplist,
    openConvInNewTab: openConvInNewTab,
    openAgentInNewTab: openAgentInNewTab,
    openChatTabEntry: openChatTabEntry,
    closeChatTab: closeChatTab,
  };
})(window);
