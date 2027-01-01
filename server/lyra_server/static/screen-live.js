// One grant for one tab (Task #561): the agent may look at it, open things in it and help with the draft. Stop, the
// clock or 15 idle minutes end it. Nothing pauses it: a step that has to wait is answered with a reason.
// The server holds the grant. A hint says only that something changed, and only the bound tab can claim a run.
// The board loads this file or the old mode (screen-control.js), as the server's switch says. The first one stays.
(function () {
  'use strict';
  const path = '/api/v1/screen', key = 'lyra.screen.tab', loadId = () => crypto.randomUUID?.();
  const REST = 2500, WIDGET_REST = 5000, STEP = 5000, REPORT = 20000;
  const SHARED = ['owner_agent', 'agent_agent', 'project', 'task'], CHALK = ['draw', 'clear_mark', 'clear_all'];
  const INTERACT = ['window', 'key', 'question_draft'];
  // Views an agent may leave for the Owner. Any other dialog is the Owner's own business.
  const PLAIN = 'dialog.calendar, #task-history-dialog, #qs-dialog, #work-drawer, #imgpop-dialog, .float-shell';
  const now = () => Date.now();
  const owner = () => S.role === 'owner' && !!S.me && !$('main').hidden;
  const eligible = a => a?.status === 'admitted' && ['senator', 'consul'].includes(a.role);

  let tab, holding, release, load = loadId();
  let lease = null, ask = null, elsewhere = null, minutes = 30, boot, heard = 0, skew = 0, checked = 0, interactionVersion = 0;
  let touched = 0, moved = 0, framed = 0, reported = 0, composing = false, answered = null;
  let job = null, note = '', stopping = null, asking = null, again = false, timer = 0, place = null, ink = null, inking = null, interacting = null;
  const presses = new Set(), typed = new Set();

  const clock = () => now() / 1000 + skew;
  const ends = () => Math.min(lease.until, lease.idle_until);
  const live = () => !!lease && clock() < ends() && owner();
  const same = ({ session_id, grant_epoch }) => lease?.id === session_id && lease.grant_epoch === grant_epoch;
  const ui = window.LyraScreenCapsule({ allow, decline, stop, draw, clear, top: () => nav.top(),
    agents: () => (S.board?.agents || []).filter(eligible) });
  const composer = sharedDrafts.live = window.LyraLiveComposer({
    session: () => live() ? lease : null, protect: () => !closed(), note: say,
    resting: () => ({ idle_ms: Math.max(0, now() - touched), composing: composing || !!TY.ime, pointer_down: !!presses.size }),
  });
  const nav = window.LyraScreenNav({
    owner, paint, fresh: live, session: () => lease, layered: () => { composer.sync(); paint(); },
    floor: () => document.querySelector('#main > .topbar').getBoundingClientRect().bottom,
  });

  // The list of what is on the page, and the chalk. Both are loaded with the first grant and not before.
  const board = () => inking ||= MOD.lazy.load('screen-draw').then(() => {
    const scene = window.LyraScreenScene({ nav, shielded: isProtected });
    const chalk = window.LyraScreenChalk({ scene, changed: paint, face: nav.face, home: () => nav.top() || document.body,
      agent: () => ({ ...lease?.agent, ...agentById(lease?.agent.id) }) });
    return ink = { scene, chalk };
  }).catch(e => { inking = null; throw e; });
  const interact = () => interacting ||= Promise.all([board(), MOD.lazy.load('screen-interact')]).then(([all]) => (
    all.interact ||= window.LyraScreenInteract({
      ...all, nav, ui, closed, agent: () => ({ ...lease?.agent, ...agentById(lease?.agent.id) }),
    })
  )).catch(e => { interacting = null; throw e; });
  // The Owner's own chalk comes with the first press on Draw.
  async function draw() {
    input('press');
    try {
      const all = await board();
      await MOD.lazy.load('screen-pen');
      if (!live()) return;
      all.pen ||= window.LyraScreenPen({ ...all, nav, closed, changed: paint, agent: () => ({ ...lease?.agent, ...agentById(lease?.agent.id) }),
        send: data => api('POST', path + '/capture', { tab_id: tab, session_id: lease.id, grant_epoch: lease.grant_epoch, owner_draw: true, ...data }, {}, { timeoutMs: 25000 })
          .catch(e => { if (e.status === 409) refresh(); throw e; }) });             // the grant is another one now
      all.pen.on ? all.pen.stop() : all.pen.start();
    } catch (_) { toast('Drawing could not be loaded. Try again.', 'bad'); }
  }
  function clear() {
    input('press');
    ink?.chalk.clear();
  }
  // A picture of the window, as a look asks for it. The bound page paints it and sends it with its answer, or says why there
  // is none. Once the picture is on its way, nothing else may answer this step.
  async function shoot({ n, args }, page, ids, run) {
    const more = () => ({ ...ids, tab_id: tab, n, ...nav.context() }), send = (op, data, ms) => api('POST', path + '/' + op, { ...more(), ...data }, {}, { timeoutMs: ms, signal: run.abort.signal });
    const current = () => job === run && live() && !run.interrupted && !document.hidden && now() < run.until - 1500;
    let got;
    try {
      const all = await board();
      await MOD.lazy.load('screen-view');
      all.view ||= window.LyraScreenView(all);
      got = await all.view.take({ page, include_chalk: args.include_chalk, current,
        ask: async (page, keys) => { const told = await send('visible', { page, ids: keys }, 4500); return told.private ? null : told.ids; } });
    } catch (e) {
      if (e.status === 409) throw e;                         // the grant or the step is over
      got = { page, image_error: e.status === 429 ? 'stale' : 'unavailable' };
    }
    if (!got.image_b64 || !current()) return { state: { page: got.page, image_error: got.image_error || 'unavailable' } };
    return { answer: await send('picture', { status: 'ok', ...got }, 9000) };
  }

  const watching = () => !!(lease || elsewhere);
  function say(label) { note = label; paint(); }
  // The capsule shows the time of the grant, and what is left of the idle minutes once that is little.
  const left = () => Math.max(0, (lease.idle_until - clock() < 300 ? ends() : lease.until) - clock());
  function paint() {
    ui.paint({ ask, lease: live() ? lease : null, elsewhere, note, minutes, left: lease ? left() : 0, pen: !!ink?.pen?.on, chalk: ink?.chalk.marks.size || 0, interactionVersion });
  }

  // ---- This document's tab id. A duplicated tab copies sessionStorage, so it takes a new id and gets no grant. ----
  function identify() {
    if (holding) return holding;
    if (!navigator.locks || !load) return Promise.resolve(false);
    holding = new Promise(resolve => {
      // After a reload the old document may still be letting go of the lock.
      const id = sessionStorage.getItem(key);
      const reloaded = id && performance.getEntriesByType('navigation')[0]?.type === 'reload';
      function take(id, signal) {
        navigator.locks.request('lyra-screen:' + id, signal ? { signal } : { ifAvailable: true }, held => {
          if (!held) return take(crypto.randomUUID());
          sessionStorage.setItem(key, tab = id);
          return new Promise(done => { release = done; resolve(true); });
        }).catch(() => signal ? take(crypto.randomUUID()) : resolve(false));
      }
      take(id || crypto.randomUUID(), reloaded && AbortSignal.timeout?.(1500));
    }).catch(() => false);
    return holding;
  }

  // ---- What the server knows ----
  const call = (op, data, signal) => api('POST', path + '/' + op, { tab_id: tab, ...data }, {}, { timeoutMs: 4500, signal });
  async function hear(request) {
    const session = S.session, data = await request;
    if (session === S.session) apply(data);
  }
  function apply(data) {
    if (data.boot === boot && data.now < heard) return;  // Answers can overtake each other.
    boot = data.boot;
    heard = data.now;
    skew = data.now - now() / 1000;
    minutes = data.duration_sec / 60 || 30;
    if (typeof data.interaction_version === 'number') interactionVersion = data.interaction_version === 1 ? 1 : 0;
    const before = lease, other = elsewhere, held = data.session?.scope === 'unified' ? data.session : null;
    // A grant that is being stopped is over here, whatever the server still says.
    const over = id => !!id && id === stopping;
    if (stopping && !over(held?.id) && !over(data.elsewhere?.session_id)) forgetStop();
    lease = over(held?.id) ? null : held;
    elsewhere = !over(data.elsewhere?.session_id) && data.elsewhere || null;
    ask = data.ask || null;
    if (job && !same(job)) drop();
    if (place && !same(place)) place = null;
    if (before && lease?.id !== before.id) ended();
    if (!before !== !lease || !other !== !elsewhere) watch();
    clearInterval(timer);
    timer = lease || ask || elsewhere || stopping ? setInterval(tick, 1000) : 0;
    composer.sync();
    paint();
    if (live()) board().catch(() => {});
    if (live() && data.command_id) execute(data.command_id, data.command_action);
  }
  // One question at a time. A hint that comes meanwhile asks once more.
  function refresh() {
    if (!owner() || !tab) return;
    if (asking) { again = true; return asking; }
    checked = now();
    asking = hear(api('GET', passiveRead(path + '?tab_id=' + tab + '&load_id=' + load), undefined, {}, { timeoutMs: 4500 }))
      .catch(() => { place = null; }).finally(() => {
        asking = null;
        if (again) { again = false; refresh(); }
        else offer();
      });
    return asking;
  }
  function tick() {
    if (lease && !live()) { lease = null; drop(); ended(); watch(); refresh(); }
    if (ask && clock() >= ask.until) { ask = null; refresh(); }
    if (elsewhere && clock() >= elsewhere.until) { elsewhere = null; watch(); refresh(); }
    if (stopping && now() - checked > 5000) tellStop();
    else if (lease && !document.hidden && now() - checked > REPORT) refresh();
    paint();
  }
  function ended() {
    note = '';
    composer.stop();
    nav.end();
    ink?.pen?.drop();
    ink?.chalk.clear();
  }
  // Views change under a pointed row or a shown page. The pointer follows, or goes.
  const views = new MutationObserver(() => {
    nav.follow();
    nav.checkNavigation();
    composer.sync();
    ui.place();
    ink?.chalk.stir();
  });
  // Only while an agent may act do widgets report input. In another tab of the Owner's they pass on Ctrl+Shift+. too.
  function watch() {
    if (lease) views.observe(document.documentElement, { childList: true, subtree: true, attributes: true,
      attributeFilter: ['hidden', 'open', 'data-chat-thread', 'data-tab'] });
    else views.disconnect();
    widgetsUI?.watchInput(watching());
  }

  // What the Owner decides in the capsule.
  async function decide(op, data) {
    try { await hear(call(op, data)); } catch (e) { toast(e.message, 'bad'); refresh(); }
  }
  function allow({ request, agent, minutes, interaction_version }) {
    // An old page sends no mode and gets less. The kind of page is for the agent's plans.
    // interaction_version is sent only after the updated consent copy was shown and the server advertised it. The same copy
    // speaks of pictures.
    const grant = { mode: 'unified', duration_sec: 60 * minutes, load_id: load, tab_kind: kind(), pictures: true,
      ...(interaction_version === 1 && interactionVersion === 1 ? { interaction_version: 1 } : {}) };
    return request ? decide('allow', { request_id: request, ...grant }) : decide('start', { agent_id: agent, ...grant });
  }
  function kind() {
    const finger = matchMedia('(pointer: coarse)').matches;
    return innerWidth < 640 || (finger && innerHeight < 500) ? 'phone' : finger ? 'tablet'
      : matchMedia('(display-mode: standalone)').matches ? 'pwa' : 'desktop';
  }
  function decline(request_id) { return decide('decline', { request_id }); }

  // Stop holds here at once. The server hears it as soon as it can be reached, from any of the Owner's tabs.
  function stop() {
    const id = lease?.id || elsewhere?.session_id;
    if (!id) return;
    sessionStorage.setItem(key + '.stop', stopping = id);
    lease = elsewhere = null;
    drop();
    ended();
    watch();
    paint();
    tellStop();
  }
  function tellStop() {
    checked = now();
    timer ||= setInterval(tick, 1000);
    const id = stopping, heard = () => { if (stopping === id) forgetStop(); refresh(); };
    call('stop', { session_id: id, reason: 'owner' }).then(heard, e => { if (e.status === 409) heard(); });
  }
  function forgetStop() {
    stopping = null;
    sessionStorage.removeItem(key + '.stop');
  }
  function reset() {
    clearInterval(timer);
    timer = 0;
    lease = ask = elsewhere = place = null;
    if (stopping) forgetStop();
    drop();
    ended();
    composer.reset();
    watch();
    typed.clear();
    presses.clear();
    nav.pauseRead = null;
    paint();
  }

  // ---- The one gate: discover and every step ask the same question ----
  // The decision card the Owner's last press or key went to. Focus alone won't do: Safari gives none to a pressed button.
  const answering = () => !!(document.activeElement?.closest('.md-q.is-active') || (answered &&
    msgNode(answered.id)?.querySelector('.md-q.is-active[data-q-index="' + answered.index + '"]')));
  // Views no agent may see into, draw on or lead away from. The grant goes on meanwhile.
  function isProtected() {
    const at = currentTab();
    return answering() || !['chats', 'projects', 'agents'].includes(at) || (threadVisible() && !SHARED.includes(S.conv.kind)) ||
      !!window.LyraFederation?.hasActiveThread?.() || (at === 'projects' && fedProjectsState()?.scope === 'joined') ||
      (!!nav.top()?.matches('dialog.calendar') && window.LyraCalendar?.page()?.at === 'private') ||
      [...document.querySelectorAll('input[type=password]')].some(el => el.getClientRects().length);
  }
  function closed() {
    if (document.hidden) return 'hidden';
    if (isProtected()) return 'protected';
    const dialog = nav.top() || document.querySelector('dialog[open]');
    return dialog && !dialog.matches(PLAIN) ? 'owner_dialog' : '';
  }
  // Text or a choice the Owner has begun here and would lose from view. What an agent filled in does not count.
  function writing() {
    const here = document.activeElement;
    for (const el of typed) if (!el.isConnected) typed.delete(el);
    return S.sending || S.staged.length > 0 || !!document.querySelector('.cal-write') ||
      [...S.qcards.values()].some(q => q.state === 'active' && (q.busy || q.draft)) ||
      [...typed].some(el => el.getClientRects().length && !el.disabled &&
        (['checkbox', 'radio'].includes(el.type) ? el.checked : el.value?.trim()) &&
        (el === here || el.closest('dialog[open], .comment-panel, #messages')));
  }
  // What the Owner typed in a widget lives in its frame. Opening a chat takes along all frames in the open one.
  const holdsText = el => !!el && !!widgetsUI?.holdsText(el);
  const takes = target => ['chat', 'message', 'comment_thread'].includes(target?.kind) ? $('messages')
    : target?.state === 'close' ? nav.widgetCard(target.message_id) : null;
  // Pointing at a message in the open chat moves nothing. Without a target: could any be pointed at like that?
  const stays = (op, target) => op === 'point' && !nav.top() && threadVisible() && (!target ||
    (target.kind === 'message' && target.conversation_id === S.conv.id && !!msgNode(target.message_id)));
  // Scrolling delays the start of a run and never stops one. A press or a key does both.
  function gate(op, target, run) {
    const shut = closed();
    if (shut || op === 'look') return shut;
    const draft = op === 'composer_read' || op === 'composer_edit', chalk = CHALK.includes(op), view = op === 'widget_nav', act = INTERACT.includes(op);
    const qdraft = op === 'question_draft', wkey = op === 'key' && target?.target === 'widget';
    if (!draft && !chalk && !view && !act && !['show', 'go', 'point', 'arrange', 'find'].includes(op)) return 'unsupported';
    if (chalk && op !== 'draw') return '';
    if (ink?.pen?.on) return 'owner_active';
    const card = (view || wkey) && ink?.scene.card();
    if (view && !card) return 'view_not_found';
    if (view || wkey ? holdsText(card) : !draft && !chalk && op !== 'window' && !stays(op, target) && (writing() || ink?.pen?.busy || holdsText(takes(target)))) return 'owner_writing';
    if (chalk && nav.page().at === 'private') return 'unavailable';
    const liveMenuKey = op === 'key' && target?.target === 'board' && (target?.key === 'Escape' || target?.key === 'W')
      && !document.querySelector('.ctx-menu:not([hidden]):not(.lw-live-menu)');
    if (presses.size || composing || TY.ime || now() < framed + WIDGET_REST || touched > (run ? run.at : now() - REST) ||
        (!run && moved > now() - REST) || (!liveMenuKey && document.querySelector('.ctx-menu:not([hidden])'))) return 'owner_active';
    if (draft ? !composer.ready() : qdraft ? (!threadVisible() || !S.conv || S.conv.read_only)
        : target?.surface === 'chat_search' && (!threadVisible() || target.conversation_id !== S.conv.id)) {
      return 'chat_not_open';
    }
    return '';
  }

  // ---- Runs ----
  function drop() {
    job?.step?.abort();
    job?.abort.abort();
    job = null;
  }
  // The Owner's own open view is left the way the Owner would leave it.
  function leave(target) {
    const shown = nav.previous, card = document.querySelector('.lw-card.is-expanded');
    for (let dialog = nav.top(); dialog && dialog !== shown?.dialog; dialog = nav.top()) {
      if (dialog.matches('dialog.calendar')) window.LyraCalendar.reset();
      else if (dialog.matches('.float-shell')) commentsUI?.hide();
      else dialog.close();
      if (dialog === nav.top()) return false;
    }
    if (!shown?.comment && document.querySelector('.comment-panel')) commentsUI?.hide();
    if (!shown?.search && S.ts.open) closeThreadSearch(false, true);
    if (card && !(target.kind === 'widget' && card === nav.widgetCard(target.message_id))) {
      if (!(shown?.widget === card && shown.close)) widgetsUI?.leaveFullView();
    }
    return true;
  }
  // For five seconds after a press of the Owner's a widget may act for them. No agent opens anything in it before that.
  async function quiet(run) {
    while (job === run && !run.interrupted && now() < Math.min(run.until, Math.max(touched, framed) + WIDGET_REST)) await pause(100);
  }
  const pause = ms => new Promise(done => setTimeout(done, ms));
  async function present(op, args, current) {
    const { scene, chalk } = await board();
    if (!current()) return 'unavailable';
    if (op === 'widget_nav') return scene.open(args.widget, current);
    if (op === 'draw') return args.frame && !scene.same(args.frame) ? 'stale' : chalk.draw(args, current);
    // What the Owner has circled and not sent yet is not the agent's to remove.
    if (op === 'clear_mark') chalk.clear(m => m.by === 'agent' && (m.id === args.mark_id || m.groupId === args.mark_id));
    else chalk.clear(m => m.by === 'agent' || m.sent);
    return '';
  }
  async function perform({ op, args }, run, first) {
    const wait = gate(op, args, first ? null : run), shown = nav.previous, here = op === 'widget_nav' || CHALK.includes(op), act = INTERACT.includes(op);
    if (wait || op === 'look') return { reason: wait };
    if (op === 'widget_nav' || (op === 'key' && args?.target === 'widget')) await quiet(run);
    if (!here && !act && holdsText(shown?.widget)) keep(shown.widget);
    const step = run.step = new AbortController(), until = Math.min(run.until, now() + STEP), started = now();
    const current = () => job === run && !step.signal.aborted && now() < until && live() && !document.hidden;
    const timeout = setTimeout(() => step.abort(), Math.max(0, until - now()));
    const taken = !here && !act && !stays(op, args) && widgetsUI && takes(args);
    try {
      if (act) {
        const mod = await interact();
        if (!current()) return { reason: 'unavailable' };
        const res = op === 'window' ? await mod.window(args, current)
          : op === 'key' ? await mod.key(args, current)
          : mod.questionDraft(args, current);
        if (!res?.reason || !step.signal.aborted) {
          return res?.ok ? { reason: '', result: res.result } : { reason: res?.reason || 'unavailable' };
        }
      }
      if (here) {
        const reason = await present(op, args, current);
        if (!reason || !step.signal.aborted) return { reason };
      }
      if (taken && !await widgetsUI.mayLeave(taken)) return { reason: 'owner_writing' };
      const on = !here && !act && (!taken || (current() && touched <= started));
      if (on && op !== 'arrange' && !stays(op, args) && !leave(args)) return { reason: 'owner_dialog' };
      if (on && (op === 'arrange' ? await nav.arrange(args, current) : op === 'find' ? await nav.find(args, current)
        : await nav.show(args, current, step.signal, op === 'point'))) {
        // A run goes on inside the widget, so its frame has to be running first.
        while (run.kind === 'run' && nav.page().at === 'widget' && !ink?.scene.binding() && current()) await pause(50);
        return { reason: '' };
      }
    } catch (e) {
      if (!step.signal.aborted && !e.status) return { reason: 'unavailable' };
    } finally {
      clearTimeout(timeout);
    }
    return { reason: document.hidden ? 'hidden' : touched > started ? 'owner_active' : 'view_not_found' };
  }
  // A press or a key ends a run at once, wherever it is. The server hears it before the step's own answer.
  function interrupt() {
    if (job?.kind !== 'run' || !job.at || job.interrupted) return;
    job.interrupted = true;
    const { session_id, grant_epoch, command_id } = job;
    call('activity', { session_id, grant_epoch, command_id, interrupt: true }).catch(() => {});
  }
  async function execute(id, kind) {
    if (!live()) return;
    if (job) {  // The next hint can beat the answer to this run's last step. That answer may still matter.
      job.next ||= job.id !== id;
      return;
    }
    const ids = { session_id: lease.id, grant_epoch: lease.grant_epoch, command_id: id };
    const run = job = { ...ids, id, kind, abort: new AbortController() }, { signal } = run.abort, many = kind === 'run';
    const mine = () => job === run && live();
    try {
      if (kind === 'composer_read' || kind === 'composer_edit') {
        await composer.exchange(kind, mine, exchange(kind, ids, signal));
        return;
      }
      const scene = many || kind === 'look' ? await board().then(x => x.scene, () => null) : null;
      const page = async composer => scene ? { page: await scene.page(composer) } : { page: nav.page(composer) };
      const claim = await call('claim', { ...ids, step_ack: true, ...(many && await page()), ...nav.context() }, signal);
      if (!mine()) return;
      run.at = now();
      run.until = run.at + Math.max(0, 1000 * (claim.deadline - claim.now));
      if (kind === 'discover') {
        const ops = Object.fromEntries(claim.ops.map(op => [op, gate(op) || null]));
        await call('ack', { ...ids, n: 0, status: 'ok', ops }, signal);
        return;
      }
      // One instruction at a time: the answer to each brings the next. Nothing of a run is known here before its turn.
      for (let answer = claim, first = true; answer.steps?.length; first = false) {
        const [step] = answer.steps;
        const outcome = run.interrupted ? { reason: 'interrupted' } : await perform(step, run, first);
        let reason = outcome.reason, state = reason ? {} : await page(step.op === 'look'), sent = null;
        if (state.page && step.op === 'look' && step.args?.format) ({ state = {}, answer: sent = null } = await shoot(step, state.page, ids, run));
        if (run.interrupted && !sent) reason = 'interrupted';
        if (!mine() || (now() >= run.until && !sent)) return;
        answer = sent || await call('ack', { ...ids, n: step.n, ...(run.interrupted && { interrupted: true }), ...(reason ? { status: 'blocked', reason }
          : { status: 'ok', ...state, ...(outcome.result && { result: outcome.result }), ...(many && nav.context()) }) }, signal);
        if (!mine()) return;
        if (reason) return run.interrupted && say('You took over');
        say(sent ? 'Took a picture' : step.op === 'look' ? 'Viewed page' : step.op === 'draw' ? 'Drew on the page'
          : step.op === 'window' ? 'Arranged window' : step.op === 'key' ? 'Used shortcut'
          : step.op === 'question_draft' ? (step.args?.verb === 'read' ? 'Viewed card' : 'Drafted card answers') : 'Guided tab');
      }
    } catch (_) {
      // Never claim or answer twice: the server ends a run it hears nothing more about. Ask how things stand.
      run.next = true;
    } finally {
      if (job === run) {
        job = null;
        if (run.next) refresh();
      }
    }
  }
  // Reading and editing the draft keep their own exchange. Only the names of its reasons differ here.
  function exchange(kind, ids, signal) {
    return (op, { status, ...fields }) => {
      const reason = fields.at === 'private' ? gate(kind) || 'chat_not_open' :
        { typing: 'owner_active', changed: 'target_changed' }[status];
      return call(op, { ...ids, ...(op === 'ack' && { n: 1 }), ...fields, status: reason ? 'blocked' : 'ok', reason }, signal);
    };
  }

  // ---- A shared draft goes into an empty composer. The draft and its hint can arrive in either order. ----
  // Not while the page asks how the grant stands: after a restart the agent has to look again, and an old hint is void.
  function offer() {
    const hint = place;
    if (!hint || asking) return;
    sharedDrafts.place((p, accepted, box) => {
      if (p.id !== hint.draft_id || p.version !== hint.version) return false;
      place = null;
      return live() && same(hint) && lease.agent.id === p.author_id && now() < hint.deadline &&
        S.conv?.id === hint.conversation_id && threadVisible() && !nav.top() && !closed() &&
        (box === 'empty' || (box === 'agent_draft' && accepted.id === p.id && accepted.version === p.version - 1));
    });
  }

  // ---- The Owner's own input ----
  function report() {
    if (!lease || now() - reported < REPORT) return;
    reported = now();
    hear(call('activity', { session_id: lease.id })).catch(() => { reported = 0; });
  }
  function input(via) {
    if (via === 'move') moved = now();
    else {
      touched = now();
      place = null;
      interrupt();
      job?.step?.abort();
      nav.unpoint();
    }
    report();
  }
  // A widget the agent has opened stays open once the Owner has pressed or typed in it.
  function keep(card) {
    const shown = nav.previous;
    if (card && shown?.widget === card) shown.close = null;
  }
  function widgetInput(via, card) {
    if (via === 'stop') return stop();
    if (!lease) return;
    if (via === 'key') framed = now();
    if (via !== 'move') keep(card);
    input(via);
  }
  function widgetChalk(via, info) {
    if (!lease) return;
    if (via === 'undo') ink?.chalk.undo();
    else ink?.chalk.pointer(via, info);
  }
  function heed(e) {
    if (!e.isTrusted || !owner()) return;
    if (e.type === 'keydown' && e.ctrlKey && e.shiftKey && e.code === 'Period' && (lease || elsewhere)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return stop();
    }
    if (e.type === 'input') typed.add(e.target);
    if (e.target.closest?.('.screen-capsule')) return report();
    if (e.target.closest?.('#messages, #composer, .conv-main')) nav.pauseRead = null;
    if (nav.previous) requestAnimationFrame(nav.checkNavigation);
    // A finger that goes down may only be about to scroll: it counts as a press once it is lifted.
    const scrolls = ['wheel', 'touchmove'].includes(e.type) || (e.type === 'pointerdown' && e.pointerType === 'touch');
    if (!scrolls) {
      const decision = e.target.closest?.('.md-q'), id = decision?.closest('.msg')?.dataset.msgId;
      answered = id ? { id, index: decision.dataset.qIndex } : null;
      keep(e.target.closest?.('.lw-card'));  // Its bar. Presses on a frame that has just moved can come here as well.
    }
    input(scrolls ? 'move' : 'press');
  }
  document.addEventListener('pointerdown', e => { presses.add(e.pointerId); heed(e); }, true);
  document.addEventListener('pointerup', e => { if (presses.delete(e.pointerId) && e.pointerType === 'touch') heed(e); }, true);
  document.addEventListener('pointercancel', e => presses.delete(e.pointerId), true);
  // Not "change": a field reports that as well when the agent leads away from it.
  for (const name of ['keydown', 'input']) document.addEventListener(name, heed, true);
  for (const name of ['wheel', 'touchmove']) document.addEventListener(name, heed, { capture: true, passive: true });
  document.addEventListener('compositionstart', () => { composing = true; }, true);
  for (const name of ['compositionend', 'focusout']) document.addEventListener(name, () => { composing = false; }, true);
  window.addEventListener('blur', () => presses.clear());

  document.addEventListener('visibilitychange', () => { if (lease) refresh(); });
  window.addEventListener('online', () => { if (stopping) tellStop(); });
  window.addEventListener('pagehide', () => {
    drop();
    release?.();
    holding = release = tab = null;
    load = loadId();  // Should the browser bring this page back, it counts as loaded anew.
  });
  window.addEventListener('pageshow', e => { if (e.persisted) event('connect'); });

  async function event(type, raw) {
    if (!owner()) return;
    const session = S.session;
    if (type === 'history') return openPanel('screen-start', current => window.LyraScreenStart.access('history', null, current,
      null, refresh, () => asking));
    const known = await identify();
    if (session !== S.session || !owner()) return;
    if (!known) {
      if (type === 'manual' || type === 'access') toast('This browser cannot reserve a single tab.');
      return;
    }
    if (type === 'manual' || type === 'access') return ui.choose(recipientAgent());
    const data = raw ? JSON.parse(raw) : {};
    if (type === 'screen_session') $('access-drawer')?.dispatchEvent(new Event('accesschange'));
    if (data.tab_id && data.tab_id !== tab) return;
    if (type === 'connect') {
      stopping ||= sessionStorage.getItem(key + '.stop');
      if (stopping) tellStop();
      if (S.conv?.kind === 'owner_agent') renderThreadHeader();
    }
    if (data.draft_id) {
      if (!live() || !same(data) || touched > now() - REST || composing || TY.ime) return;
      place = { ...data, deadline: now() + 5000 };
      offer();
      if (place) sharedDrafts.refresh();
      return;
    }
    await refresh();
  }
  function trigger(a) {
    return owner() && eligible(a) && navigator.locks ? ui.trigger(() => ui.choose(a)) : null;
  }
  window.LyraScreen = { event, trigger, reset, offer, stop, widgetInput, widgetChalk, watching, place: () => ui.place(),
    readingPaused: () => !!nav.pauseRead && nav.pauseRead === S.conv?.id };
})();
