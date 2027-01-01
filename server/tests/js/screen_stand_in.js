// Stands in for the server half of the screen contract (Task #561), so the page can be tested alone and be shown answers
// that a real server gives only by chance: late ones, overtaken ones, a restart. Loaded before the board's own scripts.
(() => {
  const real = window.fetch.bind(window), wait = ms => new Promise(done => setTimeout(done, ms));
  const id = () => crypto.randomUUID().replaceAll('-', '');
  const sim = window.sim = { boot: 'boot-1', skew: 0, seconds: 1800, session: null, ask: null, elsewhere: null, command: null,
    calls: [], late: {}, down: false, load: '', tab: '' };
  const now = () => Date.now() / 1000 + sim.skew;
  const hint = (type, data) => window.LyraScreen.event(type, JSON.stringify(data || {}));
  const copy = o => o && { ...o };
  const state = () => ({ boot: sim.boot, now: now(), duration_sec: sim.seconds, ask: copy(sim.ask) || undefined,
    session: copy(sim.session) || undefined, elsewhere: copy(sim.elsewhere) || undefined,
    ...(sim.command && !sim.command.claimed && { command_id: sim.command.id, command_action: sim.command.action }) });
  function grant(agent, seconds) {
    const at = now();
    if (sim.session) over({ status: 'unknown' });
    sim.seconds = seconds;
    sim.ask = sim.elsewhere = null;
    sim.session = { id: id(), scope: 'unified', grant_epoch: 1, agent, until: at + seconds, idle_until: at + Math.min(900, seconds),
      must_reobserve: true };
  }
  function over(result) {
    const command = sim.command;
    sim.command = null;
    command?.done({ ...result, pages: command.pages, ops: command.ops });
  }
  const answer = (data, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
  const bound = b => sim.session?.id === b.session_id && sim.session.grant_epoch === b.grant_epoch && sim.command?.id === b.command_id;

  const ops = {
    status(b) {
      if (sim.session && sim.load !== b.load_id && sim.load) { sim.session.grant_epoch++; sim.session.must_reobserve = true; over({ status: 'unknown' }); }
      sim.load = b.load_id;
      return state();
    },
    allow(b) {
      if (sim.ask?.id !== b.request_id || b.mode !== 'unified') return null;
      grant(sim.ask.agent, b.duration_sec);
      sim.load = b.load_id;
      return state();
    },
    start(b) { grant(sim.agent(b.agent_id), b.duration_sec); sim.load = b.load_id; return state(); },
    decline(b) { if (sim.ask?.id !== b.request_id) return null; sim.ask = null; return state(); },
    activity(b) {
      if (sim.session?.id !== b.session_id) return null;
      if (b.interrupt && sim.command?.action === 'run') {
        if (b.command_id !== sim.command.id) return null;
        sim.command.interrupted = true;
      }
      sim.session.idle_until = Math.min(sim.session.until, now() + 900);
      return state();
    },
    stop(b) {
      if (sim.session?.id === b.session_id) { sim.session = null; over({ status: 'unknown' }); }
      else if (sim.elsewhere?.session_id === b.session_id) sim.elsewhere = null;
      else return null;
      return { stopped: true };
    },
    claim(b) {
      const command = sim.command;
      if (!bound(b) || command.claimed) return null;
      command.claimed = b;
      if (b.status === 'blocked') { over({ status: 'blocked', reason: b.reason }); return { now: now(), next: false }; }
      return { now: now(), command_id: command.id, deadline: now() + (command.seconds || 60),
        ...(command.action === 'discover' ? { ops: command.ask } : /^composer/.test(command.action) ?
          { action: command.action, target: command.steps[0].args } : { steps: command.steps.slice(0, 1) }) };
    },
    // What the Owner has circled. A test can have it refused by naming the server's status in sim.refuse.
    capture(b) {
      if (sim.session?.id !== b.session_id || sim.session.grant_epoch !== b.grant_epoch) return null;
      return { now: now(), queued: true };
    },
    ack(b) {
      const command = sim.command;
      if (!bound(b) || !command.claimed) return null;
      if (b.ops) command.ops = b.ops;
      else if (b.status === 'ok') command.pages.push(b.page || b.composer);
      const halt = command.interrupted || b.interrupted, next = !halt && b.status === 'ok' && b.n < command.steps.length;
      if (!next) over({ status: halt ? 'interrupted' : b.status, reason: halt ? 'interrupted' : b.reason, n: b.n });
      return { now: now(), next, ...(next && { steps: [command.steps[b.n]] }), ...(/^composer/.test(command.action) && { acknowledged: b.status === 'ok' }),
        ...(command.action === 'composer_edit' && b.status === 'ok' && { live_edit_id: id() }) };
    },
  };
  window.fetch = async (url, options = {}) => {
    const [, op, query] = String(url).match(/^\/api\/v1\/screen(?:\/(\w+))?(?:\?(.*))?$/) || [];
    if (sim.history && ['history', 'access'].includes(op)) return answer(op === 'access'
      ? { senators: S.board.agents.map(({ id, display_name, handle }) => ({ id, display_name, handle })), active: sim.active || null }
      : { events: sim.history, next_before: null });
    if (!String(url).startsWith('/api/v1/screen') || ['undo', 'history', 'access'].includes(op)) return real(url, options);
    const name = op || 'status', body = op ? JSON.parse(options.body) : Object.fromEntries(new URLSearchParams(query));
    sim.calls.push({ op: name, ...body });
    if (sim.down) throw new TypeError('Failed to fetch');
    if (!/^[\w-]{16,96}$/.test(body.tab_id || '')) return answer({ error: 'invalid_tab', message: 'This tab needs a valid ID.' }, 422);
    sim.tab = body.tab_id;
    const late = sim.late[name], early = late?.early && ops[name](body);  // answered at once, delivered late
    if (late) await wait(late.ms);
    options.signal?.throwIfAborted();
    if (name === 'capture' && sim.refuse) return answer({ error: 'refused', message: 'No.' }, sim.refuse);
    const data = early || ops[name](body);
    return data ? answer(data) : answer({ error: 'stale', message: 'This is no longer the current state.' }, 409);
  };

  // What a test does in the agent's or the server's place.
  sim.agent = id => { const a = S.board.agents.find(x => x.id === id); return { id: a.id, display_name: a.display_name, avatar: a.avatar, role: a.role }; };
  sim.asks = (agent, reason) => { sim.ask = { id: id(), agent: sim.agent(agent), reason, until: now() + 900 }; return hint('screen_ask'); };
  sim.grants = async (agent, minutes = 30) => { grant(sim.agent(agent), 60 * minutes); await hint('screen_session'); return sim.session.id; };
  // A sequence and everything new is a run. The older single steps and the draft keep their own names.
  const single = /^(look|show|point|arrange|find|composer_read|composer_edit)$/;
  sim.runs = (steps, fields = {}) => new Promise(done => {
    sim.command = { id: id(), action: steps.length === 1 && single.test(steps[0][0]) ? steps[0][0] : 'run', pages: [], done,
      steps: steps.map(([op, args], i) => ({ n: i + 1, op, args: args || {} })), ...fields };
    hint('screen_cmd', { tab_id: sim.tab, command_id: sim.command.id });
    setTimeout(() => { if (sim.command?.done === done) over({ status: 'unknown' }); }, fields.patience || 7000);
  });
  sim.discover = (...ask) => sim.runs([], { action: 'discover', ask }).then(r => r.ops || r);
  sim.hint = hint;
})();
