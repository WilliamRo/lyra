// Where a shared tab is and how an agent opens something in it. Every kind of
// access uses this file. It never decides who may act, or when.
'use strict';
window.LyraScreenNav = function ({ owner, session, fresh, paint, floor, layered }) {
  let previous, pointed, pauseRead;
  const modals = [];
  const top = () => modals.filter(d => d.isConnected && d.open).at(-1);
  const face = a => avatar({ ...a, kind: 'agent' }, 'xs', { status: null });

  // Dialogs enter the browser top layer in opening order, not DOM order.
  // Route all board dialogs (including lazy ones) through the same helper.
  const nativeModal = HTMLDialogElement.prototype.showModal;
  function remember(dialog) {
    const i = modals.indexOf(dialog);
    if (i !== -1) modals.splice(i, 1);
    if (dialog.open && dialog.isConnected) modals.push(dialog);
    layered();
  }
  document.querySelectorAll('dialog:modal').forEach(remember);
  HTMLDialogElement.prototype.showModal = function () {
    nativeModal.call(this);
    remember(this);
  };
  document.addEventListener('close', e => {
    if (e.target instanceof HTMLDialogElement) { remember(e.target); checkNavigation(); }
  }, true);

  let ring, pointTimer;
  function unpoint() {
    clearTimeout(pointTimer);
    ring?.classList.remove('screen-point');
    ring = null;
    pointed?.remove();
    pointed = null;
  }
  function forget() {
    previous = null;
    unpoint();
  }
  function end() {
    forget();
    const calendar = document.querySelector('dialog.calendar[open] .cal-page[data-guided]');
    if (calendar && calendar.clientWidth >= 640) setSpan(calendar, 7);
  }
  // Project details and passive refreshes can replace a pointed row. Keep the original deadline.
  function follow() {
    if (!ring || ring.isConnected || !ring.matches('.task')) return;
    const live = taskRow(ring.dataset.taskId);
    if (!live) return unpoint();
    ring = live;
    ring.classList.add('screen-point');
    positionPointer(ring, true);
  }

  const privatePage = { at: 'private' };
  function commentThread() {
    const card = document.querySelector('.comment-panel .comment-card[data-thread-id]');
    const tid = Number(card?.dataset.threadId);
    const parent = tid && S.msgs?.find(m => m.comment_threads?.some(t => t.id === tid && !t.dismissed_at));
    return parent ? { at: 'comment_thread', comment_thread_id: tid, message_id: parent.id } : null;
  }
  function page(includeComposer) {
    if (!owner()) return privatePage;
    const modal = top();
    if (modal) {
      if (modal.matches('.float-shell') && modal.querySelector('.comment-panel') && threadVisible()) {
        return commentThread() || privatePage;
      }
      if (modal.matches('dialog.calendar')) return window.LyraCalendar.page() || privatePage;
      if (modal.id === 'task-history-dialog') return { at: 'task', task_id: TH.taskId };
      return privatePage;
    }
    if (document.querySelector('dialog[open], #lightbox:not([hidden])') ||
        [...document.querySelectorAll('input[type=password]')].some(el => el.getClientRects().length) ||
        window.LyraFederation?.hasActiveThread?.()) return privatePage;
    if (S.ts.open || document.querySelector('.comment-panel')) {
      return !S.ts.open && threadVisible() ? commentThread() || privatePage : privatePage;
    }
    const card = document.querySelector('.lw-card.is-expanded') ||
      (previous?.widget?.matches('.is-staged:not(.is-minimized):not(.is-min)') && previous.widget) ||
      document.querySelector('.lw-card.is-floating.is-top-card:not(.is-minimized):not(.is-min)') ||
      document.querySelector('.lw-card.is-floating:not(.is-minimized):not(.is-min)');
    if (card) return card.dataset.lwScope === 'local'
      ? { at: 'widget', message_id: Number(card.dataset.widgetMid) } : privatePage;
    if (currentTab() === 'projects' && fedProjectsState()?.scope === 'joined') return privatePage;
    if (currentTab() === 'projects') return S.view.projectView === 'detail'
      ? { at: 'project', project_id: S.view.activeProjectId } : { at: 'projects' };
    if (currentTab() === 'agents') return { at: 'agents' };
    if (!threadVisible() || !['owner_agent', 'agent_agent', 'project', 'task'].includes(S.conv.kind) ||
        S.msgsConvId !== S.conv.id || !$('thread-search').hidden) return privatePage;
    const viewport = $('messages').getBoundingClientRect(), ids = [];
    for (const row of $('messages').querySelectorAll('.msg[data-msg-id]')) {
      const rect = row.getBoundingClientRect();
      if (rect.height && rect.bottom > viewport.top && rect.top < viewport.bottom) ids.push(+row.dataset.msgId);
      if (ids.length === 20) break;
    }
    const result = { at: 'chat', conversation_id: S.conv.id, message_ids: ids };
    if (includeComposer) result.composer = sharedDrafts.composer();
    return result;
  }

  const widgetCard = mid => document.querySelector(
    '.lw-card.is-staged[data-lw-scope="local"][data-widget-mid="' + mid + '"]');

  function snapshot() {
    return { tab: currentTab(), id: S.conv?.id, mode: S.view.mobileChatView, scroll: $('messages').scrollTop,
      project: S.view.activeProjectId, view: S.view.projectView, y: $('projects').scrollTop,
      filter: S.view.taskStatusFilter, taskPage: S.view.taskPage };
  }
  function locationKey() {
    return [currentTab(), S.conv?.id, S.view.mobileChatView, S.view.activeProjectId, S.view.projectView].join('/');
  }
  function checkNavigation() {
    if (previous && (previous.where !== locationKey() || previous.dialog && !previous.dialog.open ||
        previous.widget && !previous.widget.matches('.is-staged') || previous.search && !S.ts.open ||
        previous.comment && !document.querySelector('.comment-panel'))) {
      forget();
      paint();
    }
  }
  function closeShown() {
    const p = previous;
    forget();
    if (p?.dialog?.open) {
      if (p.dialog.matches('.calendar')) window.LyraCalendar.reset();
      else p.dialog.close();
    }
    p?.close?.();
  }
  async function back() {
    checkNavigation();
    if (!previous || !fresh()) return;
    const prior = previous.before, live = session();
    closeShown();
    paint();
    if (prior.id !== S.conv?.id) {
      if (prior.id) {
        pauseRead = prior.id;
        await openConv(prior.id, { passive: true, screen: () => live === session() });
        if (session() !== live || S.conv?.id !== prior.id) return;
      } else {
        leaveConv();
        S.conv = null;
        S.view.selectedConvId = null;
        renderThread();
      }
    }
    S.view.mobileChatView = prior.mode;
    S.view.taskStatusFilter = prior.filter;
    S.view.taskPage = prior.taskPage;
    S.view.projectView = prior.view;
    S.view.activeProjectId = prior.project;
    setTab(prior.tab);
    $('messages').scrollTop = prior.scroll;
    $('projects').scrollTop = prior.y;
  }

  // The server authorizes these IDs on claim. The bound tab still checks
  // that the conversation did not change during either network or lazy I/O.
  function context() {
    if (currentTab() !== 'chats' || !S.conv?.id ||
        !['owner_agent', 'agent_agent', 'project', 'task'].includes(S.conv.kind) ||
        window.LyraFederation?.hasActiveThread?.()) return {};
    const ctx = { conversation_id: S.conv.id };
    if (!threadVisible() || S.msgsConvId !== S.conv.id) return ctx;
    const activeThread = commentThread();
    if (activeThread) ctx.comment_thread_id = activeThread.comment_thread_id;
    else {
      for (const msg of [...S.msgs].reverse()) {
        const t = msg.comment_threads?.find(x => !x.dismissed_at && x.anchor_kind !== 'question_card');
        if (t) { ctx.comment_thread_id = t.id; break; }
      }
    }
    return ctx;
  }

  function rememberView(shown) {
    previous = { ...shown, where: locationKey() };
    paint();
    return true;
  }

  async function comments(target, current, shown) {
    const ui = await ensureComments();
    if (!current() || !ui || target.conversation_id !== S.conv?.id) return false;
    pauseRead = S.conv.id;
    ui.openThreadById(target.message_id, target.comment_thread_id, { passive: true, markRead: false });
    shown.label = 'comments';
    shown.comment = true;
    shown.close = () => ui.hide();
    return true;
  }

  function setSpan(page, n) {
    window.LyraCalendar.span(n);
    if (n === 7 && page.clientWidth >= 640) delete page.dataset.guided;
  }

  async function arrange(target, current) {
    const { panel, state, conversation_id: cid } = target, open = state === 'open';
    const dialog = top(), before = previous?.before || snapshot();
    if (panel === 'calendar_span' || panel === 'calendar_sidebar') {
      if (!dialog?.matches('dialog.calendar')) return true;
      const cal = window.LyraCalendar;
      if (cal.page()?.at !== 'calendar') return false;
      if (panel === 'calendar_sidebar') cal.sidebar(open);
      else {
        const page = dialog.querySelector('.cal-page');
        if (page && (page.hasAttribute('data-guided') || page.querySelector('.cal-seg')?.offsetWidth) &&
            page.dataset.view !== state[0]) setSpan(page, Number(state[0]));
      }
      return true;
    }
    if (!cid || context().conversation_id !== cid) return true;
    if (panel === 'work_drawer' && dialog?.id === 'work-drawer') {
      if (!open) dialog.close();
      return true;
    }
    if (dialog && !(panel === 'comment_panel' && dialog.querySelector('.comment-panel'))) return true;
    if (panel === 'sidebar') {
      const mode = open ? 'list' : 'thread';
      if (mqWide.matches || S.view.mobileChatView === mode) return true;
      if (document.querySelector('.comment-panel')) return true;
      pauseRead = cid;
      S.view.mobileChatView = mode;
      renderTabs();
      return rememberView({ before, label: open ? 'the chat list' : 'the chat' });
    }
    if (!threadVisible()) return true;
    if (panel === 'work_drawer') {
      const agent = S.conv.kind === 'owner_agent' && recipientAgent();
      if (!open || !agent) return true;
      const ui = await ensureWorkInspector();
      if (!current() || !ui || cid !== S.conv?.id) return false;
      ui.open(agent.id);
      return $('work-drawer').open && rememberView({ before, label: 'work', dialog: $('work-drawer') });
    }
    if (panel !== 'comment_panel') return false;
    if (!open) {
      if (commentThread()) commentsUI.hide();
      return true;
    }
    if (!target.comment_thread_id || commentThread()) return true;
    const shown = { before };
    return await comments(target, current, shown) && rememberView(shown);
  }

  async function find(target, current) {
    const quick = target.surface === 'quick_switcher';
    if (!quick && (target.surface !== 'chat_search' || !threadVisible() ||
        target.conversation_id !== S.conv.id || top())) return false;
    const shown = { before: previous?.before || snapshot(), label: quick ? 'the quick switcher' : 'chat search' };
    await MOD.lazy.load(quick ? 'quick-switcher' : 'thread-search');
    if (!current()) return false;
    if (quick) {
      closeShown();
      $('qs-input').value = target.query;
      window.LyraQuickSwitcher.openQuick({ preserveInput: true, selectFirst: false });
      shown.dialog = $('qs-dialog');
      if (!shown.dialog.open) return false;
    } else {
      if (!threadVisible() || target.conversation_id !== S.conv.id) return false;
      closeShown();
      closeThreadSearch(false, true);
      S.ts.sel = -1;
      $('ts-input').value = target.query;
      openThreadSearch();
      window.LyraThreadSearch.onOpen(true);
      shown.search = true;
      shown.close = () => closeThreadSearch(false, true);
    }
    return rememberView(shown);
  }

  const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
  function taskRow(id) {
    if (currentTab() !== 'projects' || fedProjectsState()?.scope === 'joined') return null;
    return $('projects').querySelector('.task[data-task-id="' + Number(id) + '"]');
  }

  async function show(target, current, signal, point) {
    const { kind, conversation_id: cid, message_id: mid } = target;
    const before = previous?.before || snapshot(), shown = { before, label: kind === 'calendar' ? 'Calendar' : 'a ' + kind };
    const details = kind === 'task' && (point || target.view === 'details');
    let anchor;
    if (point && kind === 'message' && !top() && threadVisible() && S.conv.id === cid && msgNode(mid)) {
      closeShown();
      pauseRead = cid;
      anchor = msgNode(mid);
      shown.label = 'message #' + mid;
    } else if (kind === 'chat' || kind === 'message' || kind === 'comment_thread') {
      const query = withCompactRuns(mid ? B.aroundQuery(mid) : B.latestQuery());
      const at = performance.now();
      const r = await api('GET', passiveRead('/api/v1/conversations/' + cid + '/messages?' + query),
        undefined, {}, { signal, timeoutMs: 4500 });
      if (!current()) return;
      if (!S.convs.some(c => c.id === cid) && !await fetchConvById(cid, { passive: true })) return;
      if (!current()) return;
      closeShown();
      pauseRead = cid;
      S.view.mobileChatView = 'thread';
      cancelComposerFocus();
      setTab('chats');
      await openConv(cid, { screen: current, around: mid, initialRead: { at, r }, passive: true, propagate: true });
      if (!current() || S.msgsConvId !== cid) return;
      anchor = mid ? msgNode(mid) : $('conv-header');
      if (mid) shown.label = 'message #' + mid;
      if (kind === 'message') scrollToMessage(mid);          // a chat that was open at its end would stay there
      if (kind === 'comment_thread' && (!anchor || !await comments(target, current, shown))) return;
    } else if (kind === 'calendar') {
      await MOD.lazy.load('calendar');
      if (!current()) return;
      closeShown();
      const ready = openCalendar();
      const dialog = document.querySelector('dialog.calendar[open]');
      const cancel = () => { if (dialog?.open) window.LyraCalendar.reset(); };
      signal.addEventListener('abort', cancel, { once: true });
      await ready;
      if (!current() || !dialog?.open) { cancel(); return; }
      const cal = window.LyraCalendar;
      const span = { day: 1, '3day': 3, '7day': 7 }[target.view];
      if (span) setSpan(dialog.querySelector('.cal-page'), span);
      anchor = await cal.goto({ day: target.day, entry: target.entry_id, current });
      if (current() && anchor && ['month', 'coming_up'].includes(target.view)) {
        const side = cal.sidebar(true);
        anchor = side?.querySelector(seat(target));
        anchor?.scrollIntoView({ block: 'nearest', behavior: 'instant' });
      }
      signal.removeEventListener('abort', cancel);
      if (!current() || !anchor) { cancel(); return; }
      shown.dialog = dialog;
    } else if (kind === 'project') {
      await MOD.lazy.load('projects-ui');
      const p = findProjectById(target.project_id);
      if (!current() || !p) return;
      closeShown();
      openProjectTab(p);
      anchor = $('projects');
    } else if (kind === 'task') {
      await MOD.lazy.load('projects-ui');
      if (!current()) return;
      const found = findTaskWithProject(target.task_id);
      if (!found) return;
      closeShown();
      shown.label = 'task #' + target.task_id;
      if (details) {
        const { project, task } = found;
        revealTask(project.id, task.id, { focus: false });
        // Hydrating project details can replace the initial task row before the next frame.
        await nextFrame();
        if (!current()) return;
        anchor = taskRow(task.id);
      } else {
        await showTaskHistory(current, found.project, found.task);
        if (!current() || !$('task-history-dialog').open) return;
        shown.dialog = $('task-history-dialog');
        anchor = $('th-title');
      }
    } else if (kind === 'widget') {
      const ui = await ensureWidgets();
      if (!current()) return;
      const existing = widgetCard(mid);
      if (target.state === 'close') {
        if (existing) ui.closeRuntime(mid, { silent: true });
        checkNavigation();
        return true;
      }
      const same = existing && previous?.widget === existing;
      if (same) unpoint();
      else closeShown();
      const windowed = target.state === 'open';
      const res = await ui.openRuntime(mid, { convId: cid, expand: !windowed, windowed, skipAnim: true,
        focus: false, isCancelled: () => !current() });
      if (!current() || !res?.ok) return;
      anchor = widgetCard(mid);
      shown.widget = anchor;
      if (same) shown.close = previous?.close;
      else if (!res.reused) shown.close = () => ui.closeRuntime(res.key, { silent: true });
    }
    if (!current() || !anchor) return;
    if (point || target.view === 'details' || kind === 'comment_thread') {
      anchor.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
    }
    if (!details) await nextFrame();
    // The calendar can draw a part of itself anew in that frame, when its lines or the parts of a meeting need other room.
    if (kind === 'calendar' && !anchor.isConnected) anchor = shown.dialog.querySelector(seat(target)) || anchor;
    if (!current() || !anchor.isConnected) return;
    rememberView(shown);
    unpoint();
    if (point) {
      ring = anchor.matches('.msg') ? anchor.querySelector(':scope > .bubble') || anchor : anchor;
      ring.classList.add('screen-point');
    }
    pointTimer = setTimeout(unpoint, 4000);
    const { agent } = session();
    pointed = h('span', { class: 'screen-pointer', 'aria-hidden': 'true' }, face({ ...agent, ...agentById(agent.id) }));
    (shown.dialog || document.body).append(pointed);
    positionPointer(anchor, point);
    return true;
  }

  function textRight(el) {
    if (!el || !el.offsetWidth) return 0;
    const rg = document.createRange();
    rg.selectNodeContents(el);
    return rg.getBoundingClientRect().right;
  }
  const seat = t => t.view === 'month' ? '.cal-mm' : t.view === 'coming_up' ? '.cal-co .cal-ph' : `[data-id="${t.entry_id}"]`;
  function positionPointer(anchor, point) {
    const box = anchor.getBoundingClientRect(), topFloor = floor() + 5, PW = 29, PH = 29;
    // Sit on the outside edge of narrow Calendar blocks, clear of their time and title.
    let left = anchor.matches('.cal-b') ? box.right - 2 : point && anchor.matches('.msg') ? box.right - 16 : box.left + 6;
    let y = point && anchor.matches('.cal-b') ? box.top - 31 : box.top + 5;
    if (anchor.matches('.cal-head')) {
      const clearX = Math.max(textRight(anchor.querySelector('b')), textRight(anchor.querySelector('.dt'))) + 4;
      const erEl = anchor.querySelector('.er'), er = erEl?.offsetWidth ? erEl.getBoundingClientRect() : null;
      const rightX = box.right - PW - 2;
      if (!er && rightX >= clearX) { left = rightX; y = box.top + 5; }
      else if (er && er.left - PW - 3 >= clearX) { left = er.left - PW - 3; y = box.top + 5; }
      else if (er && er.top - PH - 2 >= topFloor && rightX >= clearX) { left = rightX; y = er.top - PH - 2; }
      else { left = box.left + 4; y = box.bottom + 2; }
    } else if (anchor.matches('.cal-ph, .cal-mm')) {
      const hdr = anchor.matches('.cal-mm') && anchor.previousElementSibling?.matches('.cal-ph') ? anchor.previousElementSibling : anchor;
      const hb = hdr.getBoundingClientRect(), titleEnd = textRight(hdr.querySelector('h2'));
      const btn = [...hdr.querySelectorAll('button')].find(b => b.offsetWidth)?.getBoundingClientRect();
      if (titleEnd && (!btn || titleEnd + 6 + PW <= btn.left - 4)) {
        left = titleEnd + 6;
        y = hb.top + Math.max(0, (hb.height - PH) / 2);
      } else if (hb.top - PH - 2 >= topFloor) {
        left = hb.right - PW - 2;
        y = hb.top - PH - 2;
      } else if (anchor.matches('.cal-mm') && box.bottom + PH + 2 <= innerHeight - 10) {
        left = box.left + 6;
        y = box.bottom + 2;
      } else if (anchor.matches('.cal-mm')) {
        left = box.right - PW - 2;
        y = Math.max(hb.bottom + 28, Math.min(innerHeight - 40, box.bottom - PH - 2));
      } else {
        left = Math.max(6, (btn ? btn.left : hb.right) - PW - 4);
        y = hb.top + Math.max(0, (hb.height - PH) / 2);
      }
    }
    pointed.style.left = Math.min(innerWidth - 38, Math.max(6, left)) + 'px';
    pointed.style.top = Math.min(innerHeight - 40, Math.max(topFloor, y)) + 'px';
  }

  return {
    top, face, page, context, commentThread, widgetCard, show, arrange, find, back,
    checkNavigation, unpoint, forget, end, follow,
    get previous() { return previous; },
    get pointing() { return !!ring; },
    get pauseRead() { return pauseRead; },
    set pauseRead(id) { pauseRead = id; },
  };
};
