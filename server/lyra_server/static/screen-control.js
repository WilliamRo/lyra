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

  function moveStrip() {
    if (!painted) return;
    const root = top() || $('main');
    if (strip.parentNode === root && root.firstElementChild === strip) return;
    if (strip.hidePopover && strip.matches(':popover-open')) strip.hidePopover();
    if (root !== $('main') && strip.showPopover) strip.popover = 'manual';
    else strip.removeAttribute('popover');
    root.prepend(strip);
    if (strip.hasAttribute('popover')) strip.showPopover();
  }

  // Dialogs enter the browser top layer in opening order, not DOM order.
  // Route all board dialogs (including lazy ones) through the same helper.
  const nativeModal = HTMLDialogElement.prototype.showModal;
  function remember(dialog) {
    const i = modals.indexOf(dialog);
    if (i !== -1) modals.splice(i, 1);
    if (dialog.open && dialog.isConnected) modals.push(dialog);
    moveStrip();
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
    checkNavigation();
  });

  function paint() {
    clearTimeout(change);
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
      status ? undefined : { tab_id: tab, ...data }, {}, { timeoutMs: 4500, signal });
  }

  function forget() {
    previous = null;
    pointed?.remove();
    pointed = null;
  }
  function clearSession() {
    epoch++;
    command?.abort();
    command = null;
    active = ask = lost = pending = null;
    forget();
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
    if (reason && session) lost = { agent: session.agent, reason };
    paint();
    if (session) stopRemote(session.id);
  }
  function reset() {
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
      sessionStorage.setItem(saved, JSON.stringify({ boot: data.boot, agent: active.agent }));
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
    if (old && !active && old.boot !== data.boot && old.boot) lost = { agent: old.agent, reason: 'Ended, Lyra restarted' };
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
    paint();
    if (active && data.command_id) execute(data.command_id);
  }
  function tick() {
    if (now() >= due) return end();
    if (active && now() - lastConfirmed >= 20000) return end('Ended, connection lost');
    if (active && now() - lastConfirmed >= 7500 && !checking && navigator.onLine) check();
    paint();
  }
  let checking;
  function check() {
    if (!owner() || !tab || starting) return;
    const seq = ++readSeq, stamp = epoch;
    checking = call('status').then(data => {
      if (owner() && seq === readSeq && stamp === epoch) apply(data);
    }).catch(() => {}).finally(() => { if (seq === readSeq) checking = null; });
    return checking;
  }
  async function act(op, data) {
    if (starting) return;
    starting = true;
    const stamp = ++epoch;
    try {
      const result = await call(op, data);
      if (stamp === epoch && owner()) apply(result);
      else if (result.session) stopRemote(result.session.id);
    } catch (e) {
      if (stamp === epoch) toast(e.message, 'bad');
    } finally {
      starting = false;
      if (owner() && stamp === epoch) check();
    }
  }
  function manual(preferred) {
    return openPanel('screen-start', () => window.LyraScreenStart(
      (S.board?.agents || []).filter(eligible), preferred, agent_id => act('start', { agent_id })));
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
  function page() {
    if (!owner()) return privatePage;
    const modal = top();
    if (modal) {
      if (modal.matches('dialog.calendar')) return window.LyraCalendar.page() || privatePage;
      if (modal.id === 'task-history-dialog') return { at: 'task', task_id: TH.taskId };
      return privatePage;
    }
    if (document.querySelector('dialog[open], #lightbox:not([hidden])') ||
        [...document.querySelectorAll('input[type=password]')].some(el => el.getClientRects().length) ||
        window.LyraFederation?.hasActiveThread?.()) return privatePage;
    const card = document.querySelector('.lw-card.is-expanded');
    if (card) return card.dataset.lwScope === 'local'
      ? { at: 'widget', message_id: Number(card.dataset.widgetMid) } : privatePage;
    if (currentTab() === 'projects') return S.view.projectView === 'detail'
      ? { at: 'project', project_id: S.view.activeProjectId } : { at: 'projects' };
    if (currentTab() === 'agents') return { at: 'agents' };
    if (!threadVisible() || ['human_dm', 'agent_guest'].includes(S.conv.kind) ||
        S.msgsConvId !== S.conv.id || !$('thread-search').hidden) return privatePage;
    const viewport = $('messages').getBoundingClientRect(), ids = [];
    for (const row of $('messages').querySelectorAll('.msg[data-msg-id]')) {
      const rect = row.getBoundingClientRect();
      if (rect.height && rect.bottom > viewport.top && rect.top < viewport.bottom) ids.push(+row.dataset.msgId);
      if (ids.length === 20) break;
    }
    return { at: 'chat', conversation_id: S.conv.id, message_ids: ids, composer: sharedDrafts.composer() };
  }

  function busy() {
    if (now() < idle + 2500 || presses.size || S.sending || S.staged.length || TY.ime ||
        document.activeElement?.matches('iframe') || (top() && top() !== previous?.dialog) ||
        document.querySelector('.cal-write, .lw-card.is-expanded') || window.LyraFederation?.hasActiveThread?.()) return true;
    if ([...document.querySelectorAll('dialog[open] input, dialog[open] textarea, #messages textarea, #messages input')]
      .some(el => el.getClientRects().length && !el.disabled &&
        (['checkbox', 'radio'].includes(el.type) ? el.checked : el.value.trim()))) return true;
    return !!document.querySelector('.md-q.is-active [aria-checked=true]') ||
      [...S.qcards.values()].some(q => q.state === 'active' && (q.busy || q.draft));
  }

  function snapshot() {
    return { tab: currentTab(), id: S.conv?.id, mode: S.view.mobileChatView, scroll: $('messages').scrollTop,
      project: S.view.activeProjectId, view: S.view.projectView, y: $('projects').scrollTop };
  }
  function locationKey() {
    return [currentTab(), S.conv?.id, S.view.mobileChatView, S.view.activeProjectId, S.view.projectView].join('/');
  }
  function checkNavigation() {
    if (previous && (previous.where !== locationKey() || previous.dialog && !previous.dialog.open ||
        previous.widget && !previous.widget.matches('.is-expanded'))) {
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
    if (p?.widget && p.close) p.close();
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
    S.view.projectView = prior.view;
    S.view.activeProjectId = prior.project;
    setTab(prior.tab);
    $('messages').scrollTop = prior.scroll;
    $('projects').scrollTop = prior.y;
  }

  async function show(target, current, signal) {
    const { kind, conversation_id: cid, message_id: mid } = target;
    const before = previous?.before || snapshot(), shown = { before, label: kind === 'calendar' ? 'Calendar' : 'a ' + kind };
    let anchor;
    if (kind === 'chat' || kind === 'message') {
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
      anchor = await window.LyraCalendar.goto({ day: target.day, entry: target.entry_id, current });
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
      await showTaskHistory(current, found.project, found.task);
      if (!current() || !$('task-history-dialog').open) return;
      shown.dialog = $('task-history-dialog');
      shown.label = 'task #' + target.task_id;
      anchor = $('th-title');
    } else if (kind === 'widget') {
      const ui = await ensureWidgets();
      if (!current()) return;
      closeShown();
      const res = await ui.openRuntime(mid, { convId: cid, expand: true, focus: false, isCancelled: () => !current() });
      if (!current() || !res?.ok) return;
      anchor = document.querySelector('.lw-card.is-expanded[data-lw-scope="local"][data-widget-mid="' + mid + '"]');
      shown.widget = anchor;
      if (!res.reused) shown.close = () => ui.closeRuntime(res.key);
    }
    if (!current() || !anchor) return;
    await new Promise(resolve => requestAnimationFrame(resolve));
    if (!current() || !anchor.isConnected) return;
    previous = { ...shown, where: locationKey() };
    paint();
    const box = anchor.getBoundingClientRect();
    pointed = h('span', { class: 'screen-pointer', 'aria-hidden': 'true' }, face(active.agent));
    (shown.dialog || document.body).append(pointed);
    // Sit on the outside edge of narrow Calendar blocks, clear of their time and title.
    const left = anchor.matches('.cal-b') ? box.right - 2 : box.left + 6;
    pointed.style.left = Math.min(innerWidth - 38, Math.max(6, left)) + 'px';
    pointed.style.top = Math.min(innerHeight - 40, Math.max(strip.getBoundingClientRect().bottom + 5, box.top + 5)) + 'px';
    return true;
  }

  async function execute(id) {
    if (!fresh() || !id) return;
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
    try {
      const cmd = await call('claim', data, signal);
      until = Math.min(until, start + cmd.remaining_ms);
      timeout = setTimeout(() => job.abort(), Math.max(0, until - now()));
      let status = 'ok';
      if (document.hidden) status = 'asleep';
      else if (!current()) return;
      else if (cmd.action === 'show') {
        if (!painted || busy()) status = 'busy';
        else {
          try {
            if (!await show(cmd.target, current, signal)) status = 'unavailable';
          } catch (_) { status = 'unavailable'; }
        }
      }
      if (!signal.aborted && epoch === stamp && fresh() && now() < until) {
        if (document.hidden) status = 'asleep';
        await call('ack', { ...data, status, page: status === 'ok' ? page() : undefined }, signal);
      }
    } catch (_) {
      // A missed claim or acknowledgement is never retried.
    } finally {
      clearTimeout(timeout);
      if (command === job) {
        command = null;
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
      return fresh() && active.id === hint.session_id && active.agent.id === p.author_id &&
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
      if (type === 'manual') toast('This browser cannot reserve a single tab.');
      return;
    }
    if (generation !== S.session || !owner()) return;
    const data = raw ? JSON.parse(raw) : {};
    if (data.tab_id && data.tab_id !== tab) return;
    if (type === 'manual') return manual(recipientAgent());
    if (type === 'screen_cmd') {
      if (!fresh()) return check();
      return execute(data.command_id);
    }
    if (type === 'connect') {
      if (retryStop) stopRemote(retryStop);
      if (S.conv?.kind === 'owner_agent') renderThreadHeader();
    }
    if (data.draft_id) {
      if (fresh() && painted && active.id === data.session_id && threadVisible() && !document.hidden && !top() &&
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
    if (e.target.closest?.('#screen-strip')) return;
    idle = now();
    pending = null;
    pointed?.remove();
    pointed = null;
    if (e.target.closest?.('#messages, #composer, .conv-main')) pauseRead = null;
    if (previous) requestAnimationFrame(checkNavigation);
    if (command) command.abort();
  }
  strip.addEventListener('click', e => {
    e.stopPropagation();
    const op = e.target.closest('button')?.dataset.screen;
    if (!op || now() < prevent) return;
    if (op === 'stop') return end();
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
      pointed?.remove();
      pointed = null;
    }
  }, true);
  window.addEventListener('online', () => { if (retryStop && owner()) stopRemote(retryStop); });
  window.addEventListener('pagehide', () => {
    epoch++;
    command?.abort();
    clearInterval(timer);
    unlock?.();
    lock = unlock = tab = null;
  });
  window.addEventListener('pageshow', e => { if (e.persisted) event('connect'); });
  window.LyraScreen = { event, trigger, reset, offer, readingPaused: () => !!pauseRead && pauseRead === S.conv?.id };
})();
