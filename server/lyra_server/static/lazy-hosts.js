// Task #509: host configuration factories for lazy drawers and widgets (loaded via lazy.js `needs`).
(function (root) {
  'use strict';

  function widgetPerson(id, convId) {
    if (!Number.isSafeInteger(id)) return null;
    var pick = function (p) { return { id: p.id, display_name: p.display_name, handle: p.handle, avatar: p.avatar }; };
    var me = viewer();
    if (me.id === id) return pick(me);
    var conv = convById(convId);
    var seen = [conv && conv.members, conv && conv.guests, S.msgsConvId === convId ? (S.msgs || []).map(function (m) { return m && m.sender; }) : null];
    var hit = function (lists) {
      var found = null;
      for (var i = 0; i < lists.length; i++) {
        var list = lists[i] || [];
        for (var j = 0; j < list.length; j++) {
          var p = list[j];
          if (!p || p.id !== id) continue;
          if (p.avatar !== undefined) return p;
          found = found || p;
        }
      }
      return found;
    };
    var inChat = hit(seen);
    if (!inChat) return null;
    var fresh = hit([S.board && S.board.agents, S.board && S.board.guest_faces, S.board && S.board.owner ? [S.board.owner] : null, S.people]);
    return pick(fresh && fresh.avatar !== undefined ? fresh : inChat);
  }

  function createComments(mod) {
    return mod.create({
      api: function () { return api.apply(null, arguments); },
      passiveRead: function (path, passive) { return passiveRead(path, passive); },
      threadReadable: function () { return threadReadable(); },
      getConv: function () { return S.conv; },
      getConvMeta: function (cid) { return (S.convs || []).find(function (c) { return c.id === cid; }) || null; },
      getProjects: function () { return (S.board && S.board.projects) || []; },
      getViewer: function () { return viewer(); },
      getMsg: function (mid) { return currentMsg(mid); },
      getMsgNode: function (mid) { return msgNode(mid); },
      isGuest: function () { return isGuest(); },
      guestNoAgents: function () { return guestNoAgents(); },
      isGroup: function (c) { return B.isGroup(c); },
      isPhoneViewport: function () { return isPhoneViewport(); },
      hasModalOpen: function () { return anyDialogOpen() || !!(commentsUI && commentsUI.isSheetOpen()); },
      formatTime: function (ts) { return shortTime(ts); },
      mentionQuery: function (val, pos) { return B.mentionQuery(val, pos); },
      mentionCandidates: function (q) { return B.mentionCandidates([], q, Infinity, { humans: groupHumans(S.conv) }); },
      renderMarkdown: function (text, cm, mentions) {
        return renderBody(text, Object.assign({
          mentions: mentions,
          onJumpMessage: function (id, ev) { return handleMessageRefClick(id, ev); },
          onOpenAttachment: openAttachmentCitation,
          attachmentInfo: resolveAttachmentMeta,
        }, chipCtx()));
      },
      renderDeliveries: function (cm) { return renderCommentDeliveries(cm); },
      growTextarea: function (el, maxPx, minPx) { return B.growTextarea(el, maxPx, minPx); },
      resolveSender: function (sender) { return resolveCommentSender(sender); },
      renderAvatar: function (sender) { return sender ? avatar(sender, 'xs', { status: null }) : null; },
      senderSignature: function (sender) { return commentSenderSignature(sender); },
      updateParentThread: function (parentMid, thread) {
        var pm = currentMsg(parentMid);
        if (pm && MOD.comments) pm.comment_threads = MOD.comments.patchThreadList(pm.comment_threads, thread);
      },
      markConvRead: function (cid, through) {
        var c = (S.convs || []).find(function (x) { return x.id === cid; });
        if (c && through > (c.last_read_message_id || 0)) {
          applyReadCursor(c, through);
          c.unread_comment_count = 0;
          c.unread_comment_mention_count = 0;
          c.first_unread_comment_thread_id = null;
          c.first_unread_comment_parent_id = null;
          renderConvList();
          renderTitle();
          api('POST', '/api/v1/conversations/' + cid + '/read', { last_read_message_id: through })
            .finally(function () { schedule({ convs: true, activity: !isGuest() }); });
        }
      },
      scheduleRefresh: function (flags) {
        return invalidate({
          convs: !!(flags && flags.convs),
          activity: !isGuest() && !!(flags && (flags.activity || flags.board)),
          conv: !!(flags && flags.conv),
        });
      },
      toast: function () { return toast.apply(null, arguments); },
    });
  }

  function createWidgets(mod) {
    return mod.create({
      api: function (method, path, body, signal) { return api(method, path, body, {}, { signal: signal }); },
      copyText: function (t) { return copyText(t); },
      toast: function (t) { return toast(t); },
      isPhone: function () { return isPhoneViewport(); },
      connected: function () { return !!S.conn.up; },
      messagesBox: function () { return $('messages'); },
      person: widgetPerson,
      viewerId: function () { var v = viewer(); return v && v.id != null ? v.id : null; },
      convId: function () { return S.conv && S.conv.id != null ? S.conv.id : null; },
      pins: function (k, cid, a, b) {
        if (k === 'can') return canPinInConv(cid);
        if (k === 'ro') {
          var cv = convById(cid);
          return !!(cv && cv.read_only) || (cv && cv.project_id != null && !!(S.board && S.board.projects && S.board.projects.some(function (p) { return p.id === cv.project_id && p.status === 'archived'; })));
        }
        if (k === 'get') return S.pinsCache.get(cid);
        if (k === 'put') return a && applyConvPins(cid, a.pins, a.limit, a.can_pin);
        return cid != null && setMessagePinned(cid, a, b);
      },
      onWidgetMetaChange: function (cid, mid, p) {
        var m = S.msgsConvId === cid && S.msgs.find(function (x) { return x.id === mid; });
        if (m && m.widget && p) Object.assign(m.widget, p);
        refreshWidgetRefs(cid);
        if (!(p && p.fromEvent) && atriumUI) atriumUI.on('widget', { message_id: mid, conversation_id: cid, renamed: true });
      },
      inWindow: function (mid) { return S.msgsConvId !== (S.conv && S.conv.id) || S.msgs.some(function (m) { return m.id === mid; }); },
      jump: function (mid, convId, miss) { return jumpToMessage(mid, { convId: convId, miss: miss }); },
      task: openTaskChatById,
      composer: function () { return document.querySelector('#ext-thread-view:not([hidden]) .ext-composer') || $('composer'); },
      zoomEligible: function () { return mqViewportZoom.matches; },
      canViewportZoom: function () { return mqViewportZoom.matches && !zoomBlocked(); },
      agentMay: function () { return S.role === 'owner' && !!(S.board && S.board.settings && S.board.settings.screen_live); },
      agentWatch: function () { return !!(window.LyraScreen && window.LyraScreen.watching && window.LyraScreen.watching()); },
      agentInput: function (via, card) { if (window.LyraScreen && window.LyraScreen.widgetInput) window.LyraScreen.widgetInput(via, card); },
      agentChalk: function (via, info) { if (window.LyraScreen && window.LyraScreen.widgetChalk) window.LyraScreen.widgetChalk(via, info); },
      viewportScale: viewportScale,
      viewportState: function () { return viewportZoomUI ? viewportZoomUI.getState() : { scale: 1, tx: 0, ty: 0 }; },
      beginExternalPan: function (onEnd) { return !!(viewportZoomUI && viewportZoomUI.beginExternalPan(onEnd)); },
      moveExternalPan: function (dx, dy) { return !!(viewportZoomUI && viewportZoomUI.moveExternalPan(dx, dy)); },
      endExternalPan: function (cancel) { return !!(viewportZoomUI && viewportZoomUI.endExternalPan(cancel)); },
      setZoomArm: function (on, opts) { if (viewportZoomUI) viewportZoomUI.setZoomArm(!!on, opts); else setColdZoomArm(!!on, opts); },
      resetViewportZoom: function () { if (viewportZoomUI && viewportZoomUI.isZoomed()) viewportZoomUI.reset({ announce: true }); },
      loadAudio: function () { return ensureWidgetAudio(); },
      isGuest: function () { return isGuest(); },
      isOwner: function () { return S.role === 'owner'; },
      loadImgPop: function () { return ensureImgPop(); },
      accountGen: function () { return audioAccountGen; },
      sessionGen: function () { return widgetSession; },
      stageRoot: function () { return $('main'); },
      orgKey: function () { return location.origin; },
      hasAudioHint: function (mid) { var v = viewer(); return hasAudioWidgetHint(v && v.id, mid); },
      atrium: function (k, a, b) {
        if (k === 'can') return a ? S.role === 'owner' : true;
        if (k === 'pin') return !!(atriumUI && atriumUI.on(k, a));
        if (k === 'icon') return (atriumUI && atriumUI.on('iconFor', a)) || null;
        if (k === 'hotkey') return !!(mqFineDesktop.matches && !isPhoneViewport() && atriumUI && atriumUI.on('hotkey', a, hoverPt));
        return callAtrium(k === 'rt' ? a.length : 1, k, a, b);
      },
      comments: function () { return ensureComments(); },
      assetUrl: function (rel) { return MOD.lazy ? MOD.lazy.assetUrl(rel) : '/static/' + rel; },
    });
  }

  function createPins(mod) {
    return mod.create({
      bar: $('pinned-bar'),
      popover: $('pinned-popover'),
      backdrop: $('pinned-backdrop'),
      board: B,
      icon: function (name, size) { return icon(name, size); },
      avatar: function (person, size) { return avatar(person, size, { status: null }); },
      shortTime: function (ts) { return shortTime(ts); },
      fullTime: function (ts) { return fullTime(ts); },
      plainExcerpt: function (t) { return B.plainExcerpt(t); },
      buildListPager: function (doc, o) { return B.buildListPager(doc, o); },
      paginate: function (list, page, per) { return B.paginate(list, page, per); },
      pager: function (p, pages, label, go) { return pager(p, pages, label, go); },
      isPhone: function () { return window.matchMedia('(max-width: 640px)').matches; },
      onBeforeOpen: function () { closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false); },
      onJump: function (mid) { if (S.conv && S.conv.id != null) jumpToMessage(mid, { convId: S.conv.id }); },
      onFloat: floatWidgetById,
      onUnpin: function (mid) { if (S.conv && S.conv.id != null) setMessagePinned(S.conv.id, mid, false); },
      onBarArrow: function (dir) {
        if (dir < 0) {
          var target = $('task-strip').getClientRects().length ? $('task-strip') : visHdrBtn();
          if (target) { target.focus(); return true; }
          return false;
        }
        var first = threadRows()[0];
        if (first) focusRow(first); else focusComposer();
        return true;
      },
      onEmptyFocus: function () {
        var first = threadRows()[0];
        if (first) focusRow(first); else focusComposer();
      },
    });
  }

  function createFavorites(factory) {
    return factory({
      loadCss: function () { return MOD.lazy && MOD.lazy.loadCss && MOD.lazy.loadCss('favorites.css'); },
      conversationTitle: function (item) {
        var c = S.convs.find(function (row) { return row.id === item.conversation_id; });
        return c ? convTitle(c) : item.conversation_title;
      },
      synced: function (rows) {
        if (S.board) S.board.favorites = rows.map(function (f) { return { item_type: f.item_type, item_id: f.item_id, created_at: f.created_at }; });
      },
      changed: function (type, id, entry) {
        if (!S.board) return;
        var rows = (S.board.favorites || []).filter(function (f) { return f.item_type !== type || f.item_id !== id; });
        if (entry) rows.push({ item_type: type, item_id: id, created_at: entry.created_at });
        S.board.favorites = B.favoriteRows(rows, 'all');
      },
      visible: function (f) {
        if (!isGuest()) return true;
        var projects = (S.board && S.board.projects) || [];
        if (f.item_type === 'project') return projects.some(function (p) { return p.id === f.item_id && p.conversation_id; });
        var cid = f.item.conversation_id;
        return S.convs.some(function (c) { return c.id === cid; }) ||
          projects.some(function (p) { return p.conversation_id === cid || p.tasks.some(function (t) { return t.conversation_id === cid; }); });
      },
      api: function (method, path, data) { return api(method, passiveRead('/api/v1' + path, method === 'GET'), data); },
      error: function (message) { return toast(message, 'bad'); },
      tile: function (type, item) {
        if (type === 'project') return projectAvatar(Object.assign({}, item, { name: item.title }), 'sm');
        return type === 'message' ? avatar(item.sender, 'sm') : null;
      },
      openQuestions: function (f) {
        if (f.item_type === 'project') return S.questions.filter(function (q) { return q.project_id === f.item_id; }).length;
        if (f.item_type === 'task') return S.questions.filter(function (q) { return q.task_id === f.item_id; }).length;
        if (f.item_type === 'message') return S.questions.filter(function (q) { return q.message_id === f.item_id; }).length;
        return 0;
      },
      jump: async function (f) {
        if (f.item_type === 'message') await jumpToMessage(f.item_id, { convId: f.item.conversation_id });
        else if (f.item_type === 'task') jumpToTaskId(f.item_id);
        else {
          var project = projectById(f.item_id);
          if (!project) throw new Error('Project unavailable.');
          S.view.projectStatusFilter = 'all';
          openProjectTab(project);
        }
      },
    });
  }

  function drawerCloseFallback(ctl, aid, trigger) {
    if (trigger && trigger.matches && trigger.matches('[aria-controls="' + ctl + '"]')) {
      var btn = $('conv-header').querySelector('[aria-controls="' + ctl + '"][data-agent-id="' + CSS.escape(String(aid)) + '"]');
      if (btn && btn.getClientRects().length) { btn.focus({ preventScroll: true }); return; }
    }
    var row = Array.from(document.querySelectorAll('.agent-main')).find(function (b) {
      var host = b.closest('[data-agent-id]');
      return host && host.dataset.agentId === String(aid);
    });
    if (row && row.getClientRects().length) row.focus({ preventScroll: true });
  }

  function attachDrawerResize(mod) {
    return mod.attach([$('org-memory-dialog'), $('members-drawer'), $('work-drawer'), $('agent-memory-dialog')], { getScale: viewportScale });
  }

  function createWorkInspector(mod) {
    return mod.create({
      dialog: $('work-drawer'),
      api: function (method, path, body, opts) { return api(method, path, body, {}, opts || {}); },
      getAgent: function (id) { return agentById(id); },
      isGuest: function () { return isGuest(); },
      isHidden: function () { return $('main').hidden; },
      anyDialogOpen: function () { return anyDialogOpen(); },
      renderAvatar: function (a) {
        var existing = agentById(a.id);
        var exP = existing && existing.presence ? existing.presence : {};
        var wrapped = Object.assign({}, a, {
          status: a.status || (existing && existing.status) || 'admitted',
          presence: {
            online: a.online,
            effective_status: a.effective_status,
            connector: a.connector != null ? a.connector : (a.is_mcp ? 'mcp' : exP.connector),
            last_activity_at: a.last_activity_at != null ? a.last_activity_at : exP.last_activity_at,
          },
        });
        return avatar(wrapped, 'sm', { status: presenceDot(wrapped) });
      },
      renderStatusPill: function (a) {
        var existing = agentById(a.id);
        var exP = existing && existing.presence ? existing.presence : {};
        return statusPill(Object.assign({}, a, {
          status: a.status || (existing && existing.status) || 'admitted',
          presence: {
            online: a.online,
            effective_status: a.effective_status,
            connector: a.connector != null ? a.connector : (a.is_mcp ? 'mcp' : exP.connector),
            last_activity_at: a.last_activity_at != null ? a.last_activity_at : exP.last_activity_at,
          },
        }));
      },
      jumpToMessage: function (mid, opts) { return jumpToMessage(mid, opts); },
      staleSec: function () { return (S.board && S.board.settings && S.board.settings.progress_stale_sec) || 120; },
      onStateChange: function () { return syncWorkDrawerTriggers(); },
      onPendingCleared: function () { invalidate({ activity: true }); },
      onCloseFocusFallback: function (aid, trigger) { return drawerCloseFallback('work-drawer', aid, trigger); },
    });
  }

  function createAgentMemory(mod, getNbAdapters) {
    return mod.create({
      dialog: $('agent-memory-dialog'),
      api: function (method, path, body, opts) { return api(method, path, body, {}, opts || {}); },
      getAgent: function (id) { return agentById(id); },
      isGuest: function () { return isGuest(); },
      isHidden: function () { return $('main').hidden; },
      anyDialogOpen: function () { return anyDialogOpen(); },
      nbAdapters: function () { return getNbAdapters(); },
      renderAvatar: function (a) { return avatar(a, 'sm', { status: presenceDot(a) }); },
      renderRoleTag: function (role) { return roleBadge(role); },
      agoNode: function (ts, prefix) { return agoNode(ts, prefix); },
      fullTime: function (ts) { return fullTime(ts); },
      toast: toast,
      jumpToTask: function (tid) { return jumpToTaskId(tid); },
      jumpToMessage: function (mid, opts) { return jumpToMessage(mid, opts); },
      renderRefs: function (text, before) {
        return MOD.md ? MOD.md.renderInline(text, Object.assign({}, chipCtx(before), {
          onJumpMessage: function (id) { before(); jumpToMessage(id); },
        })) : null;
      },
      onStateChange: function () { return syncAgentMemoryTriggers(); },
      onCloseFocusFallback: function (aid, trigger) { return drawerCloseFallback('agent-memory-dialog', aid, trigger); },
    });
  }

  function createFedHost(hooks) {
    return Object.assign({
      api: api, toast: toast, copyText: copyText, setTab: setTab, renderTabs: renderTabs, setGuestsTab: setGuestsTab, syncBackUnread: syncBackUnread,
      getConvTab: activeConvTab, setConvTab: setConvTab, renderConvList: renderConvList,
      icon: icon, convRow: convRow, projectBranch: projectBranch, renderProjects: renderProjects,
      setMentionBadge: setMentionBadge, applyJumpMark: applyJumpMark,
      getViewerId: function () { return S.me && S.me.principal_id != null ? S.me.principal_id : null; },
      getLocalHandles: function () { return ((S.board && S.board.agents) || []).map(function (a) { return a.handle; }).filter(Boolean); },
      renderMarkdown: function (text, opts) { return renderBody(text, Object.assign({ external: true }, opts || {})); },
      renderMessage: function (m, ext) { return messageNode(m, { ext: ext }); },
      ensureCompactRuns: function () { return ensureCompactRuns(); },
      resetCompactRuns: function (scope) { return compactRunsUI && compactRunsUI.resetConv && compactRunsUI.resetConv(scope); },
      compactRunRow: function (m, prev, ext) { return compactRunRow(m, prev, ext); },
      currentTab: function () { return currentTab(); },
      taskStrip: function (el, task, opts) { return renderTaskStrip(task, Object.assign({ el: el }, opts || {})); },
      snippet: function (text, query) { return snippetNode(B.plainExcerpt(text || ''), query, 'ts-snippet'); },
      shortTime: function (ts) { return shortTime(ts); },
      fullTime: function (ts) { return fullTime(ts); },
      isPhone: function () { return mqPhone.matches; },
      ensureMembersLook: function () { return MOD.lazy ? MOD.lazy.load('members') : Promise.resolve(); },
      avatar: function (p, size, o) { return avatar(p, size, o); },
      anyDialogOpen: function () { return anyDialogOpen(); },
      isTyping: function (t) { return isTyping(t); },
      widgetEvent: function (type, d, scope) { return widgetsUI && widgetsUI.onEvent(type, d, scope); },
      dropWidgets: function (scope) { return widgetsUI && widgetsUI.dropScope(scope); },
      leaveWidgets: function () { return widgetsUI && widgetsUI.leave(); },
      widgetAvatars: function (scope) { return widgetsUI && widgetsUI.avatarsChanged && widgetsUI.avatarsChanged(scope); },
      enterRemoteThread: function () {
        if (S.conv) {
          leaveConv(true);
          S.conv = S.view.selectedConvId = S.view.pendingAgentId = S.view.pendingHumanId = null;
          renderConvList();
        }
        S.view.mobileChatView = 'thread'; saveView(); renderTabs();
      },
      exitRemoteThread: function () {
        if (S.view.mobileChatView === 'thread' && !S.conv) {
          S.view.mobileChatView = 'list'; saveView(); renderTabs();
        }
      },
    }, hooks || {});
  }

  function wakeLabel(ctrl) {
    var k = (ctrl && ctrl.wake_kind) || 'none';
    return WAKE_KINDS[k] || k;
  }

  function consumerNode(a) {
    var p = (a && a.presence) || {};
    var on = !!p.consumer_active;
    return h('span', { class: 'consumer ' + (on ? 'is-on' : 'is-off'),
      'data-tip': on ? "A connector is taking this agent's messages" : "No connector is taking this agent's messages right now" },
      h('span', { class: 'consumer-dot', 'aria-hidden': 'true' }), h('span', { text: on ? 'active' : 'inactive' }),
      !on && p.last_claim_at ? h('span', { class: 'consumer-sub muted' }, agoNode(p.last_claim_at, 'last claim ')) : null);
  }

  function wakeNode(ctrl) {
    var c = ctrl || {};
    return h('span', { class: 'wake-info' }, h('span', { class: 'wake-kind', text: wakeLabel(c) }),
      c.wake_target ? h('code', { class: 'wake-target', 'data-tip': c.wake_target, text: c.wake_target }) : null);
  }

  function wakeButton(a, cls) {
    var ctrl = a.control || {};
    var b = h('button', { type: 'button', class: (cls || 'ghost') + ' wake-btn ctl-face', 'data-wake': a.id,
      'data-tip': ctrl.wake_kind && ctrl.wake_kind !== 'none' ? 'Wake ' + a.display_name + ' through ' + wakeLabel(ctrl)
        : "Signal " + a.display_name + "'s waiting connector (no wake method registered)",
      onclick: function () { wakeAgent(a, b); } }, icon('wake', 14), h('span', { text: 'Wake' }));
    return b;
  }

  async function wakeAgent(a, btn) {
    var label = btn ? btn.querySelector('span') : null;
    var hadFocus = !!btn && document.activeElement === btn;
    var controlRow = btn && btn.closest ? btn.closest('#senate-control .control-row') : null;
    var controlRowId = (controlRow && controlRow.dataset && controlRow.dataset.agentId) || null;
    if (btn) { btn.disabled = true; if (label) label.textContent = 'Waking…'; }
    try {
      var r = await api('POST', '/api/v1/consul/agents/' + a.id + '/wake', { reason: 'woken by the owner from the board' });
      var via = r.control && r.control.wake_kind && r.control.wake_kind !== 'none' ? ' through ' + wakeLabel(r.control) : '';
      toast('Wake signal sent to ' + a.display_name + via + '.', 'ok');
      schedule({ board: true });
    } catch (e) {
      if (e.name !== 'AbortError') toast('Could not wake ' + a.display_name + ': ' + e.message, 'bad');
    } finally {
      if (btn) {
        btn.disabled = false;
        if (label) label.textContent = 'Wake';
        if (hadFocus && (!document.activeElement || document.activeElement === document.body)) {
          if (btn.isConnected) btn.focus({ preventScroll: true });
          else if (controlRowId) {
            var sc = $('senate-control');
            var nextBtn = sc && sc.querySelector('.control-row[data-agent-id="' + CSS.escape(controlRowId) + '"] .wake-btn');
            if (nextBtn) nextBtn.focus({ preventScroll: true });
          }
        }
      }
    }
  }

  function orderedPools(pools) {
    return (pools || []).slice().sort(function (a, b) {
      return poolProviderRank(a.provider) - poolProviderRank(b.provider)
        || String(a.provider || '').localeCompare(String(b.provider || ''))
        || String(a.label || '').localeCompare(String(b.label || ''))
        || (a.created_at || 0) - (b.created_at || 0)
        || a.id - b.id;
    });
  }

  function possessive(name) {
    return name + (/s$/i.test(name) ? "'" : "'s");
  }

  function poolMeterRows(pool, opts) {
    var withPoolName = (opts && opts.withPoolName) || '';
    var metrics = (pool && pool.usage && pool.usage.metrics) || [];
    var byGroup = new Map();
    for (var i = 0; i < metrics.length; i++) {
      var metric = metrics[i];
      var group = String(metric.group || '').trim();
      if (!byGroup.has(group)) byGroup.set(group, []);
      byGroup.get(group).push(metric);
    }
    var grouped = Array.from(byGroup.keys()).filter(Boolean).length > 1;
    var ordered = grouped ? Array.from(byGroup.values()).flat() : metrics;
    var rows = [];
    for (var j = 0; j < ordered.length; j++) {
      var m = ordered[j];
      var remain = typeof m.remaining_pct === 'number' ? m.remaining_pct : typeof m.used_pct === 'number' ? 100 - m.used_pct : null;
      if (remain == null) continue;
      var left = Math.round(remain) + '% left';
      var grp = String(m.group || '').trim();
      var label = grouped && grp && !m.name.startsWith(grp) ? grp + ', ' + m.name : m.name;
      var displayLabel = label.replace(/(\d)-(?=hour\b)/gi, '$1\u2011');
      var pace = pool.stale ? null : B.paceOf(m);
      var ariaLabel = (withPoolName
        ? withPoolName + ', ' + label + ': ' + quotaText(left, m.resets_at) + (remain < 10 ? ', low' : '')
        : (remain < 10 ? quotaText(label + ': ' + left, m.resets_at) + ', low' : label + ' ' + left)) + paceText(pace);
      var row = meter(displayLabel, remain, quotaText(left, m.resets_at) + paceText(pace),
        { cls: B.remClass(remain, pace), ariaLabel: ariaLabel, valAttrs: resetAttrs(left, m.resets_at), stacked: true });
      paceTick(row, pace, remain, B.windowSec(m));
      row.classList.toggle('is-low', remain < 10);
      row.classList.toggle('is-zero', Math.round(remain) === 0);
      if (Math.round(remain) === 0) row.querySelector('.fill').style.width = '0%';
      rows.push(row);
    }
    return rows;
  }

  function localSpeedNode(info) {
    if (!info) return null;
    var spd = localSpeedText(info);
    var src = info.tps_source;
    if (spd) {
      if (src === 'measured' || src === 'configured') {
        return [h('span', { class: 'tnum', text: spd }), h('span', { class: 'local-meta-tag', text: src })];
      }
      return h('span', { class: 'tnum', text: spd });
    }
    if (src === 'unavailable' || info.runtime_status === 'ready') {
      return h('span', { class: 'muted', text: 'Unavailable' });
    }
    return null;
  }

  function localSlotsText(info) {
    if (!info || typeof info.slots_total !== 'number') return null;
    if (typeof info.slots_busy === 'number') return info.slots_busy + ' / ' + info.slots_total + ' active';
    return info.slots_total + ' total · occupancy unknown';
  }

  function localVramBar(info) {
    var pctVal = localVramPct(info);
    var vramText = localVramText(info);
    if (!info || (!info.gpu && !vramText)) return null;
    var label = info.gpu || 'VRAM';
    var fill = pctVal != null ? h('span', { class: 'fill local' }) : null;
    if (fill) fill.style.width = pct(pctVal) + '%';
    var aria = [label, vramText, pctVal != null ? Math.round(pctVal) + '% used' : null].filter(Boolean).join(', ');
    return h('div', { class: 'local-vram' },
      h('div', { class: 'local-vram-head' },
        h('span', { class: 'local-vram-gpu clip', text: label }),
        vramText ? h('span', { class: 'local-vram-val tnum', text: vramText }) : null),
      fill ? h('div', { class: 'track', role: 'img', 'aria-label': aria }, fill) : null);
  }

  async function revoke(a) {
    if (!await confirmDialog('revoke', a)) return;
    try { await api('POST', '/api/v1/admin/principals/' + a.id + '/revoke', {}); schedule({ board: true, convs: true }); }
    catch (e) { alertDialog('revoke', e, a); }
  }

  async function readmit(a) {
    try {
      var r = await api('POST', '/api/v1/admin/invites', { target_principal_id: a.id });
      setSenateTab('governance');
      await ensureSenate();
      showReadmitInvite(r, a);
      schedule({ board: true });
    } catch (e) { alertDialog('readmit', e, a); }
  }

  async function setHold(a, hold) {
    try {
      if (hold) await api('POST', '/api/v1/admin/principals/' + a.id + '/hold', { reason: 'paused by the owner' });
      else await api('DELETE', '/api/v1/admin/principals/' + a.id + '/hold');
      schedule({ board: true });
    } catch (e) { alertDialog('hold', e, a); }
  }

  function boardConsuls() {
    if (Array.isArray(S.board.consuls)) return S.board.consuls;
    return S.board.consul ? [S.board.consul] : [];
  }

  async function loadServers() {
    if (isGuest()) return;
    var sv = S.servers;
    var seq = ++sv.seq;
    sv.loading = true;
    try {
      var r = await api('GET', '/api/v1/servers');
      if (seq !== sv.seq) return;
      sv.list = r.servers || [];
      sv.loaded = true;
      sv.forbidden = false;
      sv.error = '';
      if (sv.selectedId != null && !sv.list.some(function (n) { return n.id === sv.selectedId; })) sv.selectedId = null;
    } catch (e) {
      if (seq !== sv.seq) return;
      if (e.status === 403) { sv.forbidden = true; sv.loaded = true; sv.list = []; sv.error = ''; }
      else if (e.status !== 401 && e.name !== 'AbortError') {
        sv.loaded = true;
        sv.error = 'Could not load the servers: ' + e.message;
      }
    }
    if (seq === sv.seq) sv.loading = false;
    if (S.board && S.view) renderSenateTabs(true);
    var qsDlg = $('qs-dialog');
    if (qsDlg && qsDlg.open) { S.qs.all = quickItems(); renderQuick(); }
  }

  function ensureAgentPageVisible(agentId) {
    if (!S.board) return;
    var agents = S.board.agents || [];
    var target = agentById(agentId);
    if (!target) return;
    var admitted = agents.filter(function (a) { return a.status === 'admitted'; });
    if (target.status !== 'admitted') {
      var revoked = stableAgents(agents.filter(function (a) { return a.status !== 'admitted'; }), true);
      var idx = revoked.findIndex(function (a) { return a.id === target.id; });
      if (idx >= 0) S.agentPages.revoked = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
      return;
    }
    var byProvider = S.view.agentGroupMode === 'provider';
    var provKey = agentProviderKey(target);
    var items;
    if (byProvider) {
      if (S.view.expandedProviderIds && S.view.expandedProviderIds.includes(provKey)) {
        S.view.expandedProviderIds = S.view.expandedProviderIds.filter(function (k) { return k !== provKey; });
      }
      items = providerRosterItems(provKey, (S.board.pools || []).filter(function (p) { return providerKey(p.provider) === provKey; }),
        admitted.filter(function (a) { return !a.pool && agentProviderKey(a) === provKey; }), admitted);
    } else {
      items = machineRosterItems(admitted);
    }
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      var ai = item.agents.findIndex(function (a) { return a.id === agentId; });
      if (ai >= 0) {
        var page = B.pageForIndex(i, B.LIST_PAGE_SIZE);
        if (byProvider) S.agentPages.pools[provKey] = page;
        else S.agentPages.hosts = page;
        S.agentPages.groups[item.scope] = B.pageForIndex(ai, B.LIST_PAGE_SIZE);
        break;
      }
    }
  }

  function isLocalPool(pool) { return Boolean(pool && pool.pool_kind === 'local'); }

  function formatCompactRate(n) {
    if (typeof n !== 'number' || !Number.isFinite(n)) return null;
    if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return n >= 100 ? n.toFixed(1).replace(/\.0$/, '') : n.toFixed(1);
  }

  function formatContextTokens(n) {
    if (typeof n !== 'number' || !Number.isFinite(n) || n <= 0) return null;
    if (n >= 1048576) {
      var m = n / 1048576;
      return (Number.isInteger(m) ? m : m.toFixed(1).replace(/\.0$/, '')) + 'M ctx';
    }
    if (n >= 1024) return Math.round(n / 1024) + 'K ctx';
    return Math.round(n) + ' ctx';
  }

  function localModelText(info) {
    if (!info) return null;
    return [info.model, info.quant].filter(Boolean).join(' · ') || null;
  }

  function localSpeedText(info) {
    if (!info) return null;
    var parts = [];
    if (typeof info.decode_tps === 'number' && Number.isFinite(info.decode_tps) && info.decode_tps > 0) {
      parts.push(info.decode_tps.toFixed(1) + ' tok/s');
    }
    if (typeof info.prefill_tps === 'number' && Number.isFinite(info.prefill_tps) && info.prefill_tps > 0) {
      parts.push(formatCompactRate(info.prefill_tps) + ' prefill');
    }
    return parts.join(' · ') || null;
  }

  function localVramText(info) {
    if (!info) return null;
    var used = typeof info.vram_used_gb === 'number' && Number.isFinite(info.vram_used_gb) ? info.vram_used_gb : null;
    var total = typeof info.vram_total_gb === 'number' && Number.isFinite(info.vram_total_gb) && info.vram_total_gb > 0
      ? info.vram_total_gb : null;
    if (used != null && total != null) return used.toFixed(1) + ' / ' + total.toFixed(1) + ' GiB';
    if (total != null) return total.toFixed(1) + ' GiB VRAM';
    if (used != null) return used.toFixed(1) + ' GiB used';
    return null;
  }

  function localVramPct(info) {
    if (!info) return null;
    if (typeof info.vram_used_gb !== 'number' || typeof info.vram_total_gb !== 'number' || info.vram_total_gb <= 0) return null;
    return Math.max(0, Math.min(100, (info.vram_used_gb / info.vram_total_gb) * 100));
  }

  function localHardwareText(info) {
    if (!info) return null;
    return [info.gpu, localVramText(info)].filter(Boolean).join(' · ') || null;
  }

  function localRailSummary(info) {
    if (!info) return null;
    var parts = [];
    if (typeof info.decode_tps === 'number' && info.decode_tps > 0) parts.push(info.decode_tps.toFixed(1) + ' tok/s');
    var vram = localVramText(info);
    if (vram) parts.push(vram);
    else if (info.gpu) parts.push(info.gpu);
    var ctx = formatContextTokens(info.context_tokens);
    if (ctx) parts.push(ctx);
    if (!parts.length) {
      var model = localModelText(info);
      if (model) parts.push(model);
    }
    return parts.join(' · ') || null;
  }

  function providerRosterItems(key, pools, unpooled, admitted) {
    var items = stablePools(key, pools).map(function (pool) {
      return { pool: pool, scope: 'pool:' + pool.id,
        agents: stableAgents(admitted.filter(function (a) { return a.pool && a.pool.id === pool.id; })) };
    });
    var clients = new Map(), plain = [];
    var sortedUnpooled = stableAgents(unpooled);
    for (var i = 0; i < sortedUnpooled.length; i++) {
      var agent = sortedUnpooled[i];
      if (!onDemand(agent.presence)) { plain.push(agent); continue; }
      var name = mcpLabel(agent.presence);
      if (!clients.has(name)) clients.set(name, []);
      clients.get(name).push(agent);
    }
    clients.forEach(function (agents, name) {
      items.push({ name: name, agents: agents, scope: 'mcp:' + key + ':' + name, sub: 'Remote MCP · On-demand' });
    });
    if (plain.length) items.push({ name: 'Not in a pool', sub: 'No subscription account detected', scope: 'unpooled:' + key, agents: plain });
    return items;
  }

  function wireResizer(r, opts, earlyDrag) {
    var current = opts.current, set = opts.set, initial = opts.initial;
    if (!r._lyraResizerWired) {
      r._lyraResizerWired = true;
      var startX = 0, startW = 0;
      var move = function (ev) { set(startW + (ev.clientX - startX) / viewportScale(), false); };
      var up = function (ev) {
        try { r.releasePointerCapture(ev.pointerId); } catch (_e) { /* ignore */ }
        r.classList.remove('is-dragging');
        document.body.classList.remove('is-resizing');
        r.removeEventListener('pointermove', move);
        r.removeEventListener('pointerup', up);
        r.removeEventListener('pointercancel', up);
        if (current() !== startW) set(current(), true);
      };
      var begin = function (pointerId, clientX, initW) {
        startX = clientX;
        startW = initW;
        try { r.setPointerCapture(pointerId); } catch (_e) { /* ignore */ }
        r.classList.add('is-dragging');
        document.body.classList.add('is-resizing');
        r.addEventListener('pointermove', move);
        r.addEventListener('pointerup', up);
        r.addEventListener('pointercancel', up);
      };
      r._lyraResizerBegin = begin;
      r.addEventListener('pointerdown', function (ev) {
        if (ev.button !== 0) return;
        ev.preventDefault();
        begin(ev.pointerId, ev.clientX, current());
      });
      r.addEventListener('dblclick', function () { set(initial, true); });
      r.addEventListener('keydown', function (ev) {
        var step = ev.shiftKey ? 48 : 16;
        var keys = { ArrowLeft: -step, ArrowRight: step };
        if (keys[ev.key]) { ev.preventDefault(); set(current() + keys[ev.key], true); }
        else if (ev.key === 'Home') { ev.preventDefault(); set(Number(r.getAttribute('aria-valuemin')), true); }
        else if (ev.key === 'End') { ev.preventDefault(); set(Number(r.getAttribute('aria-valuemax')), true); }
      });
    }
    if (earlyDrag) {
      if (earlyDrag.released) {
        var next = earlyDrag.startW + (earlyDrag.lastX - earlyDrag.startX) / viewportScale();
        if (next !== earlyDrag.startW) set(next, true);
      } else if (!earlyDrag.cancelled) {
        r._lyraResizerBegin(earlyDrag.pointerId, earlyDrag.startX, earlyDrag.startW);
        if (earlyDrag.lastX !== earlyDrag.startX) set(earlyDrag.startW + (earlyDrag.lastX - earlyDrag.startX) / viewportScale(), false);
      }
    }
  }

  root.LyraLazyHosts = {
    widgetPerson: widgetPerson,
    createComments: createComments,
    createWidgets: createWidgets,
    createPins: createPins,
    createFavorites: createFavorites,
    attachDrawerResize: attachDrawerResize,
    createWorkInspector: createWorkInspector,
    createAgentMemory: createAgentMemory,
    drawerCloseFallback: drawerCloseFallback,
    createFedHost: createFedHost,
    wakeLabel: wakeLabel,
    consumerNode: consumerNode,
    wakeNode: wakeNode,
    wakeButton: wakeButton,
    wakeAgent: wakeAgent,
    orderedPools: orderedPools,
    possessive: possessive,
    poolMeterRows: poolMeterRows,
    isLocalPool: isLocalPool,
    formatCompactRate: formatCompactRate,
    formatContextTokens: formatContextTokens,
    localModelText: localModelText,
    localSpeedText: localSpeedText,
    localVramText: localVramText,
    localVramPct: localVramPct,
    localHardwareText: localHardwareText,
    localRailSummary: localRailSummary,
    localSpeedNode: localSpeedNode,
    localSlotsText: localSlotsText,
    localVramBar: localVramBar,
    providerRosterItems: providerRosterItems,
    wireResizer: wireResizer,
    revoke: revoke,
    readmit: readmit,
    setHold: setHold,
    boardConsuls: boardConsuls,
    loadServers: loadServers,
    ensureAgentPageVisible: ensureAgentPageVisible,
  };
})(window);
