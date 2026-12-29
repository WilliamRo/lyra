// A grant is for this tab, not the event-stream leader. Hints contain no page
// data. Only the bound tab can claim a command or post an allowlisted answer.
(function () {
  'use strict';
  const path = '/api/v1/screen', key = 'lyra.screen.tab', saved = 'lyra.screen.grant';
  const strip = h('section', { id: 'screen-strip', role: 'region', 'aria-label': 'Shared tab', 'aria-live': 'polite' });
  const now = () => Date.now();
  const owner = () => S.role === 'owner' && !!S.me && !$('main').hidden;
  const eligible = a => a?.status === 'admitted' && ['senator', 'consul'].includes(a.role);
  let lock, unlock, tab, epoch = 0, readSeq = 0, active, ask, lost, timer, change, lastConfirmed;
  let due = 0, idle = 0, prevent = 0, command, previous, pointed, pauseRead, painted, retryStop, starting;
  const presses = new Set(), modals = [];
  const top = () => modals.filter(d => d.isConnected && d.open).at(-1);
  const fresh = () => active && now() < due && now() - lastConfirmed < 20000 && owner();
  const full = () => active?.scope === 'full';
  let idleDue, lastActivity, ticker, refreshAgain, stopRetry, lastInteraction = 0;
  // Only the granting document holds this capability. An inherited tab id alone is insufficient.
  const live = sharedDrafts.live = window.LyraLiveComposer({
    session: () => full() && fresh() && now() < idleDue ? active : null,
    control, protect, note, resting: () => ({
      idle_ms: Math.max(0, now() - Math.max(lastInteraction, TY.at)), composing: !!TY.ime, pointer_down: !!presses.size,
    }),
  });
  const agentName = a => a.display_name || 'Agent';
  const face = a => avatar({ ...a, kind: 'agent' }, 'xs', { status: null });
  const btn = (text, action, cls) => h('button', { type: 'button', class: cls || '', 'data-screen': action },
    h('span', { text }));

  function identify() {
    if (!navigator.locks || !crypto.randomUUID) return Promise.resolve(false);
    if (lock) return lock;
    lock = new Promise(resolve => {
      function take(id) {
        navigator.locks.request('lyra-screen:' + id, { ifAvailable: true }, held => {
          if (!held) {
            // Duplicating a tab also copies its sessionStorage.
            sessionStorage.removeItem(saved);
            sessionStorage.removeItem(saved + '.stop');
            return take(crypto.randomUUID());
          }
          sessionStorage.setItem(key, id);
          tab = id;
          retryStop = sessionStorage.getItem(saved + '.stop');
          return new Promise(release => { unlock = release; resolve(true); });
        }).catch(() => resolve(false));
      }
      take(sessionStorage.getItem(key) || crypto.randomUUID());
    }).catch(() => false);
    return lock;
  }

  // The board's top bar can resize independently above Full Access. Float
  // bounds add the visual viewport offset themselves, so reserve only the inset.
  function layoutFloats() {
    const style = document.documentElement.style;
    if (strip.matches('#main > .full-strip')) {
      const bottom = strip.getBoundingClientRect().bottom - (window.visualViewport?.offsetTop || 0);
      style.setProperty('--screen-bottom', Math.ceil(bottom) + 'px');
    } else style.removeProperty('--screen-bottom');
    for (const shell of document.querySelectorAll('.float-shell')) shell.dispatchEvent(new Event('lyra:layout'));
  }
  const floatBounds = new ResizeObserver(layoutFloats);
  function moveStrip() {
    if (!painted) return;
    const root = top() || $('main');
    if (strip.parentNode === root && root.firstElementChild === strip) return;
    if (strip.hidePopover && strip.matches(':popover-open')) strip.hidePopover();
    if (root !== $('main') && strip.showPopover) strip.popover = 'manual';
    else strip.removeAttribute('popover');
    root.prepend(strip);
    if (strip.hasAttribute('popover')) strip.showPopover();
    // Observe anew even when moving between same-sized board and dialog strips.
    floatBounds.disconnect();
    floatBounds.observe(strip, { box: 'border-box' });
    if (full() && root === $('main')) floatBounds.observe(root.querySelector('.topbar'), { box: 'border-box' });
  }

  // Dialogs enter the browser top layer in opening order, not DOM order.
  // Route all board dialogs (including lazy ones) through the same helper.
  const nativeModal = HTMLDialogElement.prototype.showModal;
  function remember(dialog) {
    const i = modals.indexOf(dialog);
    if (i !== -1) modals.splice(i, 1);
    if (dialog.open && dialog.isConnected) modals.push(dialog);
    moveStrip();
    if (full()) protect();
  }
  document.querySelectorAll('dialog:modal').forEach(remember);
  HTMLDialogElement.prototype.showModal = function () {
    nativeModal.call(this);
    remember(this);
  };
  document.addEventListener('close', e => {
    if (e.target instanceof HTMLDialogElement) { remember(e.target); checkNavigation(); }
  }, true);
  const layers = new MutationObserver(() => {
    if (painted && (!strip.isConnected || strip.parentNode !== (top() || $('main')))) moveStrip();
    if (full()) protect();
    checkNavigation();
    // Project details and passive refreshes can replace a pointed row. Keep the original deadline.
    if (ring && !ring.isConnected && ring.matches('.task')) {
      const live = taskRow(ring.dataset.taskId);
      if (!live) return unpoint();
      ring = live;
      ring.classList.add('screen-point');
      positionPointer(ring, true);
    }
  });

  function isProtected() {
    return !!(document.hidden || !['chats', 'projects', 'agents'].includes(currentTab()) ||
        top() || document.querySelector('dialog[open], #lightbox:not([hidden]), .lw-card.is-expanded') ||
        document.activeElement?.closest('iframe, .md-q, #messages input, #messages textarea, .comment-panel') ||
        [...document.querySelectorAll('input[type=password]')].some(el => el.getClientRects().length) ||
        window.LyraFederation?.hasActiveThread?.() ||
        (threadVisible() && (['human_dm', 'agent_guest'].includes(S.conv.kind) || !$('thread-search').hidden)));
  }

  function protect() {
    if (!full() || active.paused) return false;
    if (isProtected()) {
      control('pause', { reason: document.hidden ? 'hidden' : 'private' });
      return false;
    }
    live.sync();
    return true;
  }

  function note(label) {
    ticker = { label, time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }) };
    paint();
  }

  function paintFull(person) {
    const minutes = Math.max(1, Math.ceil((due - now()) / 60000));
    const state = active.paused ? 'paused' : 'full';
    const stamp = [state, person.id, minutes, ticker?.label, ticker?.time].join('/');
    if (painted === stamp) return;
    const name = agentName(person), short = name.replace(/^Senator\s+/i, '') || name;
    const pair = (wide, narrow) => [h('span', { class: 'fa-wide', text: wide }), h('span', { class: 'fa-narrow', text: narrow })];
    const time = (minutes >= 60 ? Math.floor(minutes / 60) + 'h ' : '') + (minutes % 60) + 'm';
    const button = (op, label, ...kids) => h('button', { type: 'button', 'data-screen': op,
      class: 'fa-' + op, title: label, 'aria-label': label }, ...kids);
    const paused = active.paused, action = paused ? 'Resume' : 'Pause';
    const status = ticker?.label || 'Started';
    const focus = strip.contains(document.activeElement) && document.activeElement.dataset.screen;
    painted = stamp;
    strip.dataset.state = state;
    strip.className = 'full-strip';
    strip.replaceChildren(
      button('return', 'Back to conversations', icon('back', 18)),
      h('div', { class: 'fa-identity' },
        h('span', { class: 'fa-pencil' }, icon('edit', 15)),
        h('b', { text: paused ? 'Paused' : 'Full access' }),
        h('strong', { title: name }, pair('Senator ' + short, short))),
      h('div', { class: 'fa-bounds' }, h('b', {}, time, h('span', { class: 'fa-wide', text: ' left' })),
        ' · 5m idle', h('span', { class: 'fa-wide', text: ' limit' })),
      button('history', 'Access history · ' + status, icon('rotateCcw', 15),
        pair(status, status.replace(' your ', ' ')), h('time', { text: ticker?.time }), icon('chevron', 12)),
      button(paused ? 'resume' : 'pause', action, h('span', { class: 'fa-face' },
        h('i', { 'aria-hidden': 'true' }), h('span', { text: action }))),
      button('stop', 'Stop (Ctrl+Shift+.)', h('span', { class: 'fa-face' },
        h('i', { 'aria-hidden': 'true' }), 'Stop', h('kbd', { text: 'Ctrl+Shift+.' }))));
    moveStrip();
    if (focus) strip.querySelector('[data-screen="' + focus + '"]')?.focus({ preventScroll: true });
  }

  function paint() {
    clearTimeout(change);
    if (full()) {
      if (!painted) layers.observe(document.body, { childList: true, subtree: true, attributes: true,
        attributeFilter: ['hidden', 'open', 'data-chat-thread', 'data-tab'] });
      paintFull(active.agent);
      return;
    }
    strip.className = '';
    const state = lost ? 'lost' : active ? due - now() <= 120000 ? 'extend' : previous ? 'after' : 'on' :
      ask ? 'ask' : '';
    const person = (active || lost || ask)?.agent;
    const stamp = state && [state, person.id, Math.floor(due / 60000), previous?.label].join('/');
    if (painted === stamp) return;
    if (presses.size || (!painted && state && now() < idle + 1000)) {
      change = setTimeout(paint, Math.max(80, idle + 1000 - now()));
      return;
    }
    if (!state) {
      painted = '';
      layers.disconnect();
      strip.remove();
      floatBounds.disconnect();
      layoutFloats();
      return;
    }
    if (!painted) layers.observe(document.body, { childList: true, subtree: true });
    if (!painted || state === 'ask') prevent = now() + 600;
    painted = stamp;
    const name = agentName(agentById(person.id) || person), controls = [];
    let label, sub;
    if (ask && state === 'ask') {
      label = name + ' wants to show you something';
      sub = 'One tab only. Sees page IDs, never your typing. Only you can send.';
      controls.push(btn('Not now', 'decline'), btn('Allow for 30 min', 'allow', 'yes'));
    } else if (lost) {
      label = lost.reason;
      controls.push(btn('Start again', 'again', 'yes'), btn('Close', 'close'));
    } else {
      label = name + (previous ? ' opened ' + previous.label : ' is guiding this tab');
      if (state === 'extend') {
        label = name + ' · Ending soon';
        controls.push(btn('Keep going', 'extend', 'yes'));
      } else if (previous) controls.push(btn('Back', 'back'));
      else sub = 'until ' + new Date(due).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
      const stop = btn('Stop', 'stop', 'stop');
      stop.title = 'Stop (Ctrl+Shift+. on the board)';
      controls.push(stop);
    }
    strip.dataset.state = state;
    strip.replaceChildren(face(agentById(person.id) || person), h('div', { class: 'screen-label' }, h('strong', { text: label }),
      sub && h('span', { text: sub })), h('div', { class: 'screen-actions' }, controls));
    moveStrip();
  }

  function call(op, data, signal) {
    const status = op === 'status', stop = op === 'stop';
    return api(status ? 'GET' : stop ? 'DELETE' : 'POST',
      path + (status ? '?passive=1&tab_id=' + encodeURIComponent(tab) : stop ? '' : '/' + op),
      status ? undefined : { tab_id: tab, ...data },
      status && full() ? { 'X-Lyra-Screen-Session': active.id } : {}, { timeoutMs: 4500, signal });
  }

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
  function clearSession() {
    epoch++;
    command?.abort();
    command = null;
    active = ask = lost = pending = null;
    ticker = null;
    live.stop();
    forget();
    const calendar = document.querySelector('dialog.calendar[open] .cal-page[data-guided]');
    if (calendar && !calendar.querySelector('.cal-seg')?.offsetWidth) setSpan(calendar, 7);
    clearInterval(timer);
    sessionStorage.removeItem(saved);
  }
  function stopRemote(id) {
    retryStop = id;
    sessionStorage.setItem(saved + '.stop', id);
    function done() {
      if (id !== retryStop) return;
      retryStop = null;
      sessionStorage.removeItem(saved + '.stop');
    }
    call('stop', { session_id: id }).then(done, e => { if (e.status === 409) done(); });
  }
  function end(reason) {
    const session = active;
    clearSession();
    if (reason && session && session.scope !== 'full') lost = { agent: session.agent, reason };
    paint();
    if (session?.scope === 'full') {
      if (reason) toast(reason);
      stopFull(session.id, tab);
    } else if (session) stopRemote(session.id);
  }
  function stopFull(session_id, tab_id, reason) {
    const body = { session_id, tab_id, reason };
    stopRetry = body;
    fetch(path + '/stop', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => {
      if (stopRetry === body && (r.ok || r.status === 409)) stopRetry = null;
    }).catch(() => {});
  }
  function reset() {
    stopRetry = null;
    live.reset();
    $('access-drawer')?.close();
    if (!tab) return;
    clearSession();
    pauseRead = null;
    retryStop = null;
    sessionStorage.removeItem(saved + '.stop');
    presses.clear();
    paint();
  }

  function apply(data) {
    const old = active;
    if (old && old.id !== data.session?.id) clearSession();
    if (data.session) {
      if (data.session.id === retryStop || lost?.id === data.session.id) return;
      active = data.session;
      lost = null;
      lastConfirmed = now();
      if (full()) {
        sessionStorage.removeItem(saved);
        idleDue = now() + (active.idle_until - data.now) * 1000;
        if (old?.id !== active.id) lastActivity = now();
      } else sessionStorage.setItem(saved, JSON.stringify({ boot: data.boot, agent: active.agent }));
    } else if (!old && !lost) {
      const prior = sessionStorage.getItem(saved);
      if (prior) {
        sessionStorage.removeItem(saved);
        try {
          const priorGrant = JSON.parse(prior);
          if (priorGrant.boot !== data.boot) lost = { agent: priorGrant.agent, reason: 'Ended, Lyra restarted' };
        } catch (_) {}
      }
    }
    if (old && old.scope !== 'full' && !active && old.boot !== data.boot && old.boot)
      lost = { agent: old.agent, reason: 'Ended, Lyra restarted' };
    if (active) active.boot = data.boot;
    ask = data.ask;
    if (ask) lost = null;
    const next = active || ask;
    if (next) {
      const deadline = now() + Math.max(0, 1000 * (next.until - data.now));
      due = old && next.id === old.id && next.until === old.until ? Math.min(deadline, due) : deadline;
      clearInterval(timer);
      timer = setInterval(tick, 500);
    }
    if (full()) {
      if (!ticker) note('Started');
      live.sync();
      protect();
    }
    paint();
    if (active && !active.paused && data.command_id) execute(data.command_id, data.command_action);
  }
  function tick() {
    if (full() && (now() >= due || now() >= idleDue)) {
      clearSession();
      paint();
      check();
      return;
    }
    if (now() >= due) return end();
    if (full()) protect();
    if (active && now() - lastConfirmed >= 20000) return end('Ended, connection lost');
    if (active && now() - lastConfirmed >= 7500 && !checking && navigator.onLine) check();
    paint();
  }
  // Serialize writer controls. Closing a gate takes effect locally even while an
  // older request is in flight. Only the newest response can open one.
  let checking, controlling = 0, controls = Promise.resolve(), generation = 0;
  function control(op, fields = {}) {
    if (!full()) return;
    const session_id = active.id, ticket = ++generation;
    if (op === 'pause' || op === 'unshare') {
      active.armed_conversation_id = null;
      if (op === 'pause') active.paused = true;
      command?.abort();
      live.stop();
      paint();
    }
    controlling++;
    controls = controls.then(async () => {
      if (session_id !== active?.id) return;
      if (op === 'resume' && isProtected()) return; // View changed while waiting for a prior control.
      const data = await call(op, { session_id, ...fields });
      if (ticket === generation && session_id === active?.id) apply(data);
    }).catch(e => {
      if (session_id !== active?.id) return;
      if (op === 'share' && e.status === 403) {
        toast(e.message, 'bad');
        refreshAgain = true;
      } else end(e.status ? 'Session ended' : 'Ended, connection lost');
    }).finally(() => {
      controlling--;
      refresh();
    });
    return controls;
  }
  function check() {
    if (!owner() || !tab) return;
    if (starting || checking || controlling) { refreshAgain = true; return checking; }
    const seq = ++readSeq, stamp = epoch, ticket = generation;
    checking = call('status').then(data => {
      if (owner() && seq === readSeq && stamp === epoch && ticket === generation) apply(data);
    }).catch(() => {
      if (full() && stamp === epoch) end('Ended, connection lost');
    }).finally(() => {
      if (seq === readSeq) checking = null;
      refresh();
    });
    return checking;
  }
  function refresh() {
    if (refreshAgain && !starting && !checking && !controlling) {
      refreshAgain = false;
      check();
    }
  }
  async function act(op, data) {
    if (starting) return;
    starting = true;
    const stamp = epoch, writerTab = tab;
    try {
      if (checking) await checking;
      if (stamp !== epoch || !owner() || !tab || full()) return;
      ++epoch;
      const result = await call(op, data);
      if (stamp + 1 === epoch && owner() && tab) apply(result);
      else if (result.session?.scope === 'full') stopFull(result.session.id, writerTab, 'ownership_lost');
      else if (result.session) stopRemote(result.session.id);
    } catch (e) {
      if (stamp + 1 === epoch) toast(e.message, 'bad');
    } finally {
      starting = false;
      if (owner()) check();
    }
  }
  function manual(preferred) {
    return openPanel('screen-start', () => window.LyraScreenStart(
      (S.board?.agents || []).filter(eligible), preferred, agent_id => act('start', { agent_id }),
      id => accessPanel('access', id)));
  }
  function accessPanel(view, preferred = active?.agent.id || recipientAgent()?.id) {
    return openPanel('screen-start', current => window.LyraScreenStart.access(view, preferred, current,
      tab && (agent_id => act('start', { agent_id, mode: 'full' })), check, () => controls));
  }

  function trigger(a) {
    if (!owner() || !eligible(a) || !navigator.locks) return null;
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    const line = document.createElementNS(SVG_NS, 'path');
    line.setAttribute('d', 'M9 19H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M12 11l3.6 10 1.7-4 4-1.7Z');
    svg.append(line);
    return h('button', { type: 'button', class: 'icon-btn ctl-face is-icon screen-trigger',
      title: 'Share this tab', 'aria-label': 'Share this tab', onclick: () => event('manual') }, svg);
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
      (previous?.widget?.matches('.is-staged:not(.is-minimized)') && previous.widget);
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

  function busy({ action: op, target }) {
    const modal = top(), expanded = document.querySelector('.lw-card.is-expanded');
    const calendar = modal?.matches('dialog.calendar') && target.panel?.startsWith('calendar_');
    const work = modal?.id === 'work-drawer' && target.panel === 'work_drawer';
    if (expanded && (target.kind !== 'widget' || widgetCard(target.message_id) !== expanded)) return true;
    const thread = modal?.matches('.float-shell') && modal.querySelector('.comment-panel');
    if (modal && modal !== previous?.dialog && !calendar && !work &&
        !(thread && (previous?.comment || target.panel === 'comment_panel'))) return true;
    if (S.ts.open || document.querySelector('.comment-panel') && !commentThread()) return true;
    if (document.querySelector('.comment-panel') && !previous?.comment && target.panel !== 'comment_panel') return true;
    if (op === 'point' && document.activeElement?.id === 'compose-body' &&
        !(target.kind === 'message' && target.conversation_id === S.conv?.id && msgNode(target.message_id))) return true;
    if (now() < idle + 2500 || presses.size || S.sending || S.staged.length || TY.ime ||
        document.activeElement?.matches('iframe') ||
        document.querySelector('.cal-write') || window.LyraFederation?.hasActiveThread?.()) return true;
    if ([...document.querySelectorAll('dialog[open] input, dialog[open] textarea, .comment-panel textarea, #messages textarea, #messages input')]
      .some(el => el.getClientRects().length && !el.disabled &&
        (['checkbox', 'radio'].includes(el.type) ? el.checked : el.value.trim()))) return true;
    return !!document.querySelector('.md-q.is-active [aria-checked=true]') ||
      [...S.qcards.values()].some(q => q.state === 'active' && (q.busy || q.draft));
  }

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
    const prior = previous.before, live = active;
    closeShown();
    paint();
    if (prior.id !== S.conv?.id) {
      if (prior.id) {
        pauseRead = prior.id;
        await openConv(prior.id, { passive: true, screen: () => live === active });
        if (active !== live || S.conv?.id !== prior.id) return;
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
    if (n === 7 && !page.querySelector('.cal-seg')?.offsetWidth) delete page.dataset.guided;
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
        anchor = side?.querySelector(target.view === 'month' ? '.cal-mm' : '.cal-co .cal-ph');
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
    if (!current() || !anchor.isConnected) return;
    rememberView(shown);
    unpoint();
    if (point) {
      ring = anchor.matches('.msg') ? anchor.querySelector(':scope > .bubble') || anchor : anchor;
      ring.classList.add('screen-point');
      pointTimer = setTimeout(unpoint, 4000);
    }
    const agent = { ...active.agent, ...agentById(active.agent.id) };
    pointed = h('span', { class: 'screen-pointer', 'aria-hidden': 'true' }, face(agent));
    (shown.dialog || document.body).append(pointed);
    positionPointer(anchor, point);
    return true;
  }

  function positionPointer(anchor, point) {
    const box = anchor.getBoundingClientRect();
    // Sit on the outside edge of narrow Calendar blocks, clear of their time and title.
    const left = anchor.matches('.cal-b') ? box.right - 2 : point && anchor.matches('.msg') ? box.right - 16 : box.left + 6;
    pointed.style.left = Math.min(innerWidth - 38, Math.max(6, left)) + 'px';
    const y = point && anchor.matches('.cal-b') ? box.top - 31 : box.top + 5;
    pointed.style.top = Math.min(innerHeight - 40, Math.max(strip.getBoundingClientRect().bottom + 5, y)) + 'px';
  }

  async function execute(id, kind) {
    if (!fresh() || !id || (full() && !protect())) return;
    // The next hint can beat the previous acknowledgement's HTTP response.
    if (command) {
      if (command.id !== id) command.checkAfter = true;
      return;
    }
    const job = command = new AbortController(), { signal } = job, stamp = epoch;
    job.id = id;
    const data = { session_id: active.id, command_id: id };
    const start = now();
    let until = start + 5000, timeout;
    const current = () => !signal.aborted && stamp === epoch && fresh() && now() < until && !document.hidden;
    async function post(op, fields) {
      const result = await call(op, { ...data, ...fields }, signal);
      if (op === 'claim' && result.remaining_ms != null) {
        until = Math.min(until, start + result.remaining_ms);
        timeout = setTimeout(() => job.abort(), Math.max(0, until - now()));
      }
      return result;
    }
    function failed(error) {
      // Never retry a claim or ack. On transport loss fail closed immediately.
      if (full() && stamp === epoch && !signal.aborted && !error.status) end('Ended, connection lost');
    }
    if (full() && ['composer_read', 'composer_edit'].includes(kind)) {
      job.composer = true;
      return live.exchange(kind, current, post).catch(failed).finally(finish);
    }
    try {
      const cmd = await call('claim', { ...data, ...context() }, signal);
      until = Math.min(until, start + cmd.remaining_ms);
      timeout = setTimeout(() => job.abort(), Math.max(0, until - now()));
      let status = 'ok';
      if (document.hidden) status = 'asleep';
      else if (!current()) return;
      else if (cmd.action !== 'look') {
        if (!painted || busy(cmd)) status = 'busy';
        else {
          try {
            const ok = cmd.action === 'arrange' ? await arrange(cmd.target, current)
              : cmd.action === 'find' ? await find(cmd.target, current)
              : ['show', 'point'].includes(cmd.action) && await show(cmd.target, current, signal, cmd.action === 'point');
            if (!ok) status = 'unavailable';
          } catch (_) { status = 'unavailable'; }
        }
      }
      if (full() && !protect()) return;
      if (!signal.aborted && epoch === stamp && fresh() && now() < until) {
        if (document.hidden) status = 'asleep';
        await call('ack', { ...data, status, page: status === 'ok' ? page(cmd.action === 'look') : undefined }, signal);
      }
      if (full() && current() && status === 'ok') note(cmd.action === 'look' ? 'Viewed page' : 'Guided tab');
    } catch (e) {
      failed(e);
    } finally {
      finish();
    }
    function finish() {
      clearTimeout(timeout);
      if (command === job) {
        command = null;
        if (!previous) paint();  // A cancelled transition can leave the old Back button mounted.
        if (job.checkAfter && fresh()) check();
      }
    }
  }

  // Either the durable draft refresh or its private placement hint can arrive first.
  let pending;
  function offer() {
    const hint = pending;
    if (!hint) return;
    sharedDrafts.place((p, accepted, composer) => {
      if (p.id !== hint.draft_id || p.version !== hint.version) return false;
      pending = null;
      return fresh() && !full() && active.id === hint.session_id && active.agent.id === p.author_id &&
        S.conv?.id === hint.conversation_id && now() < hint.deadline && threadVisible() && !top() &&
        !document.hidden && !window.LyraFederation?.hasActiveThread?.() &&
        (composer === 'empty' || (composer === 'agent_draft' && accepted.id === p.id &&
          accepted.version === p.version - 1));
    });
  }

  async function event(type, raw) {
    if (!owner()) return;
    const generation = S.session;
    if (!await identify()) {
      if (type === 'history' && generation === S.session && owner()) return accessPanel('history');
      if (type === 'manual') toast('This browser cannot reserve a single tab.');
      return;
    }
    if (generation !== S.session || !owner()) return;
    const data = raw ? JSON.parse(raw) : {};
    if (type === 'screen_session') $('access-drawer')?.dispatchEvent(new Event('accesschange'));
    if (data.tab_id && data.tab_id !== tab) return;
    if (type === 'access' || type === 'history') return accessPanel(type);
    if (type === 'manual') return full() ? accessPanel('access') : manual(recipientAgent());
    if (type === 'screen_cmd') {
      // The SSE hint contains no action. Discover it only on the bound writer.
      if (!fresh() || full() || starting) return check();
      return execute(data.command_id);
    }
    if (type === 'connect') {
      if (retryStop) stopRemote(retryStop);
      if (S.conv?.kind === 'owner_agent') renderThreadHeader();
    }
    if (data.draft_id) {
      if (fresh() && !full() && painted && active.id === data.session_id && threadVisible() && !document.hidden && !top() &&
          S.conv?.id === data.conversation_id && !presses.size && !TY.ime) {
        pending = { ...data, deadline: now() + 5000 };
        offer();
        if (pending) sharedDrafts.refresh();
      }
    } else await check();
  }

  function action(e) {
    if (e.type === 'keydown' && e.ctrlKey && e.shiftKey && e.code === 'Period' && active) {
      e.preventDefault();
      e.stopImmediatePropagation();
      end();
      return;
    }
    if (full() && !active.paused && e.target.closest?.('.md-q, .comment-panel')) control('pause', { reason: 'private' });
    if (full() && e.isTrusted && !document.hidden && !active.paused && !controlling && now() - lastActivity >= 1000) {
      lastActivity = now();
      control('activity');
    }
    if (e.target.closest?.('#screen-strip')) return;
    lastInteraction = idle = now();
    pending = null;
    unpoint();
    if (e.target.closest?.('#messages, #composer, .conv-main')) pauseRead = null;
    if (previous) requestAnimationFrame(checkNavigation);
    if (command && !command.composer) command.abort();
  }
  strip.addEventListener('click', e => {
    e.stopPropagation();
    const op = e.target.closest('button')?.dataset.screen;
    if (!op || (!full() && now() < prevent)) return;
    if (op === 'stop') return end();
    if (full()) {
      if (op === 'history') return accessPanel('history');
      if (op === 'return') return goBackToList();
      if (op === 'resume' && isProtected()) {
        // The board's toast region is inert behind a modal.
        const dialog = top();
        let box = dialog?.querySelector(':scope > .toasts');
        if (dialog && !box) dialog.append(box = h('div', { class: 'toasts' }));
        return toast(dialog ? 'Close this dialog to resume Full Access.' :
          'Leave the private view to resume Full Access.', 'bad', null, box);
      }
      if (op === 'resume' || op === 'pause') return control(op);
      return;
    }
    if (op === 'close') return end();
    if (op === 'back') return back();
    if (op === 'again') return lost && act('start', { agent_id: lost.agent.id });
    if (op === 'extend') return active && act(op, { session_id: active.id });
    if (ask) act(op, { request_id: ask.id });
  });
  document.addEventListener('pointerdown', e => { presses.add(e.pointerId); action(e); }, true);
  for (const name of ['pointerup', 'pointercancel']) document.addEventListener(name, e => {
    presses.delete(e.pointerId);
    if (!presses.size) setTimeout(paint, 0);
  }, true);
  for (const name of ['keydown', 'wheel', 'touchmove', 'input']) document.addEventListener(name, action, true);
  document.addEventListener('scroll', () => {
    if (!command) {
      idle = now();
      if (!ring) unpoint();
    }
  }, true);
  document.addEventListener('visibilitychange', protect);
  document.addEventListener('focusin', protect);
  window.addEventListener('blur', () => presses.clear());
  window.addEventListener('offline', () => { if (full()) end('Ended, connection lost'); });
  window.addEventListener('online', () => {
    if (retryStop && owner()) stopRemote(retryStop);
    if (stopRetry && owner()) stopFull(stopRetry.session_id, stopRetry.tab_id, 'ownership_lost');
  });
  window.addEventListener('pagehide', () => {
    if (full()) {
      stopFull(active.id, tab, 'closed');
      clearSession();
      paint();
    }
    epoch++;
    command?.abort();
    clearInterval(timer);
    unlock?.();
    lock = unlock = tab = null;
  });
  window.addEventListener('pageshow', e => { if (e.persisted) event('connect'); });
  window.LyraScreen = { event, trigger, reset, offer, readingPaused: () => !!pauseRead && pauseRead === S.conv?.id };
})();
