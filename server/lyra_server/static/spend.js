// Lyra spend.js (Task #264 Batch D): the Owner's API Spend Sheet and the Senate "Connectors" and "API spend"
// sections. Loaded with senate.js in the lazy "senate" bundle, so the cold board only carries the server-formatted
// labels (pool.spend, pool.month, agent.spend, agent.legatus). Classic script: it shares app.js globals
// ($, h, S, api, toast, prov, ...). Guests never reach it: the board gives them no label to click and no Senate.
// Task #281 Batch B: every amount in its pool's own currency (no conversion), pool currency switches, rate cards,
// signed adjustments; unknown token counts read "\u2014".
'use strict';

(function (root) {
  const PERIODS = [['today', 'Today'], ['7d', '7 days'], ['30d', '30 days'], ['month', 'Month'], ['task', 'Task']];
  const SOURCES = [['native', 'runtime cost'], ['override', 'rate card'], ['catalog', 'bundled catalog']];
  const TTL = 60000;                                   // Senate sections refetch at most once a minute
  const SP = { dlg: null, shell: null, q: null, period: 'today', task: '', seq: 0, trigger: null };
  const SEN = {
    conn: null, connAt: 0, spend: null, spendAt: 0, busy: false, seq: 0,
    connPage: 1, connAttention: false, expandedHosts: new Set(), spendPage: 1,
    expandedSpendPools: new Set(),
  };

  // Task #281: an amount is integer nano-units of one currency, and every label names that currency. Amounts come
  // as the server's own text (amount_text, cap_text, ...); fmt() only fills the gaps it leaves (source splits and
  // empty periods) and mirrors billing_money.money(): USD rounds half-up, every other currency half-even.
  const PREFIX = { USD: 'US$', CNY: 'CN\u00a5', JPY: 'JP\u00a5' };     // other codes read "KWD 1.234"
  const CUR = {};                                     // code -> {name, minor_units}, from GET /billing/prices
  const TOKENS = ['input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens', 'thinking_tokens'];
  const KNOWN = { USD: 2, CNY: 2, JPY: 0 };            // the PREFIX currencies, if GET /billing/prices fails
  const units = (code) => (CUR[code] ? CUR[code].minor_units : KNOWN[code] ?? 2);
  const zero = (code) => (CUR[code] || code in KNOWN ? fmt(0, code) : '\u2014');
  const known = (code) => (CUR[code] ? CUR[code].minor_units : KNOWN[code] ?? null);
  // An editor shows the stored amount exactly, so saving it unchanged never rounds it (Bojack #17014).
  function exact(nanos, code) {
    const v = BigInt(Math.abs(Math.round(nanos))), n = known(code);
    let frac = (v % 1000000000n).toString().padStart(9, '0').replace(/0+$/, '');
    if (n != null) frac = frac.padEnd(n, '0');
    return (nanos < 0 ? '-' : '') + (v / 1000000000n).toString() + (frac ? '.' + frac : '');
  }
  function fmt(nanos, code) {
    if (nanos == null) return '\u2014';
    const n = units(code), pre = PREFIX[code] || code + ' ', step = 10n ** BigInt(9 - n), half = step / 2n;
    const v = BigInt(Math.abs(Math.round(nanos))), r = v % step;
    if (v > 0n && v < step) return (nanos < 0 ? '> -' : '< ') + pre + (n ? '0.' + '1'.padStart(n, '0') : '1');
    let q = v / step;
    if (r > half || (r === half && (code === 'USD' || q % 2n === 1n))) q += 1n;
    const s = q.toString().padStart(n + 1, '0');
    return (nanos < 0 ? '-' : '') + pre + s.slice(0, s.length - n).replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (n ? '.' + s.slice(-n) : '');
  }
  // Unknown counts are null and read "\u2014"; a measured zero reads 0.
  const tok = (n) => n == null ? '\u2014' : (n = Number(n), n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : n >= 1e3 ? Math.round(n / 1e3) + 'K' : String(n));
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const groups = (t) => Object.values((t && t.totals_by_currency) || {});
  // One line per currency, never summed or converted. A set with no priced row says why.
  function amounts(t, code) {
    const priced = groups(t).filter((g) => g.priced_rows).map((g) => '~' + g.amount_text);
    if (priced.length) return priced;
    if (t.unpriced_turns) return ['unpriced'];
    if (t.rows && t.tokens == null) return ['\u2014'];   // only turns that reported no usage
    return [zero(code || 'USD')];
  }
  // Token buckets add up across currencies; a bucket nobody measured stays unknown.
  function buckets(t) {
    const gs = groups(t), out = {};
    for (const k of TOKENS) {
      const known = gs.map((g) => g[k]).filter((v) => v != null);
      out[k] = known.length ? known.reduce((a, b) => a + b, 0) : gs.length ? null : 0;
    }
    const prompt = (out.input_tokens || 0) + (out.cache_read_tokens || 0) + (out.cache_write_tokens || 0);
    out.cached_pct = gs.length === 1 ? gs[0].cached_pct : prompt && out.cache_read_tokens != null ? Math.round(100 * out.cache_read_tokens / prompt) : null;
    return out;
  }
  function warnings(t) {
    return [t.unpriced_turns ? plural(t.unpriced_turns, 'unpriced turn') + (t.unpriced_tokens ? ` (${tok(t.unpriced_tokens)} tok)` : '') : null,
      t.missing_turns ? plural(t.missing_turns, 'turn') + ' without usage' : null].filter(Boolean);
  }
  // The pool currency at a time, from GET /billing/pools/{id} history (implicit USD first).
  const currencyAt = (detail, ts) => detail ? detail.history.filter((e) => e.effective_from <= ts).pop().currency : 'USD';
  const signed = (text, nanos) => (nanos > 0 ? '+' : '') + text;
  const when = (ts) => new Date(ts * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
  const day = (ts) => new Date(ts * 1000).toISOString().slice(0, 10);
  const utc = (date, end) => date ? Date.parse(date + (end ? 'T23:59:59Z' : 'T00:00:00Z')) / 1000 : null;
  const apiPools = () => (S.board?.pools || []).filter((p) => p.pool_kind === 'api');
  const poolById = (id) => apiPools().find((p) => p.id === id) || null;
  const agentById = (id) => (S.board?.agents || []).find((a) => a.id === id) || null;
  const qs = (o) => Object.entries(o).filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => k + '=' + encodeURIComponent(v)).join('&');
  const errText = (err) => (err && err.message) || 'Something went wrong';
  const field = (label, input) => h('label', { class: 'sp-field' }, h('span', { text: label }), input);
  const num = (name, attrs) => h('input', Object.assign({ name, type: 'number', inputmode: 'decimal', min: '0', step: 'any' }, attrs || {}));
  const learn = (prices) => { Object.assign(CUR, (prices && prices.currencies) || {}); return prices; };
  // Common currencies first; the rest of ISO 4217 below. Server limits suit everyday denominations (Claude #16905).
  const COMMON = ['USD', 'CNY', 'EUR', 'GBP', 'JPY', 'HKD', 'SGD', 'MYR', 'AUD', 'CAD', 'CHF'];
  const currencySelect = (name, value, label) => {
    const opt = (k) => h('option', { value: k, selected: k === value, text: `${k} \u00b7 ${CUR[k].name}` });
    const common = COMMON.filter((k) => CUR[k]);
    return h('select', { name, required: true, 'aria-label': label },
      h('optgroup', { label: 'Common' }, ...common.map(opt)),
      h('optgroup', { label: 'All ISO 4217 currencies' }, ...Object.keys(CUR).sort().filter((k) => !common.includes(k)).map(opt)));
  };
  // Several currencies stack, one per line.
  const lines = (list, attrs) => h('b', Object.assign({ class: 'tnum' + (list.length > 1 ? ' sp-multi' : '') }, attrs || {}),
    ...list.map((x) => h('span', { text: x })));

  // A saved change moves the board's labels (spend, cap bar) and the Senate rows too.
  function changed(message) {
    toast(message);
    load();
    SEN.connAt = SEN.spendAt = 0;
    loadBoard().then((ok) => { if (ok) { renderAgents(); renderSenate(); } }, () => {});
  }

  function tile(label, value, sub, warn) {
    return h('div', { class: 'sp-tile' }, h('span', { class: 'muted', text: label }), lines([].concat(value)),
      sub ? h('small', { class: warn ? 'warn-text' : 'muted', text: sub }) : null);
  }

  function section(title, ...kids) {
    return h('section', { class: 'sp-sec' }, h('h3', {}, title), ...kids);
  }

  // A row's warning gets its own line so a narrow phone never cuts it off.
  function rows(list, focus) {
    const box = h('div', { class: 'sp-rows' });
    for (const r of list) {
      box.append(h('div', { class: 'sp-row' + (r.focus ? ' is-focus' : '') },
        h('span', { class: 'sp-who' }, h('b', { text: r.name }), r.sub ? h('span', { class: 'muted', text: ' ' + r.sub }) : null,
          r.warn ? h('small', { class: 'sp-warn warn-text', text: r.warn }) : null),
        h('span', { class: 'tnum sp-money' }, ...r.money.map((x) => h('span', { text: x }))),
        h('span', { class: 'tnum muted', text: r.tokens == null ? '\u2014' : tok(r.tokens) + ' tok' })));
    }
    if (!list.length) box.append(h('p', { class: 'muted sp-empty', text: focus || 'No usage in this period.' }));
    return box;
  }

  // --- the sheet -------------------------------------------------------------------------------------------------

  function ensureDialog() {
    if (SP.dlg) return SP.dlg;
    SP.shell = h('div', { class: 'sp-shell' });
    SP.dlg = h('dialog', { id: 'spend-dialog', class: 'spend-sheet', 'aria-labelledby': 'spend-title' }, SP.shell);
    SP.dlg.addEventListener('click', (ev) => { if (ev.target === SP.dlg) SP.dlg.close(); });
    // Focus goes back to the trigger, or to its re-rendered twin (same data-focus key) after a board refresh.
    SP.dlg.addEventListener('close', () => {
      SP.seq++;
      const t = SP.trigger, key = t && t.dataset.focus;
      SP.trigger = null;
      const el = t && t.isConnected ? t : key ? document.querySelector(`[data-focus="${CSS.escape(key)}"]`) : null;
      if (el) el.focus();
    });
    document.body.append(SP.dlg);
    if (typeof ensureDrawerResize === 'function') ensureDrawerResize(SP.dlg);
    return SP.dlg;
  }

  function open(q, trigger) {
    if (isGuest()) return;
    SP.q = { pool: q && q.pool || null, agent: q && q.agent || null };
    SP.trigger = trigger || null;
    if (SP.period === 'task' && !SP.task) SP.period = 'today';
    const dlg = ensureDialog();
    if (typeof ensureDrawerResize === 'function') ensureDrawerResize(dlg);
    if (!dlg.open) dlg.showModal();
    load();
  }

  async function load() {
    const seq = ++SP.seq;
    const { pool: poolId, agent: agentId } = SP.q;
    const pool = poolById(poolId), agent = agentById(agentId);
    paint({ loading: true, pool, agent });
    if (SP.period === 'task' && !SP.task) { paint({ pool, agent, needTask: true }); return; }
    const query = qs({ period: SP.period, pool: poolId, principal: poolId ? null : agentId, task: SP.period === 'task' ? SP.task : null });
    try {
      const [usage, prices, recons, settings, detail] = await Promise.all([
        api('GET', '/api/v1/billing/usage?' + query),
        api('GET', '/api/v1/billing/prices').then(learn, (err) => (err && err.name === 'AbortError' ? Promise.reject(err) : null)),
        poolId ? api('GET', '/api/v1/billing/reconciliations?' + qs({ pool: poolId })) : Promise.resolve({ reconciliations: [] }),
        api('GET', '/api/v1/billing/settings'),
        poolId ? api('GET', '/api/v1/billing/pools/' + poolId) : Promise.resolve(null),
      ]);
      if (seq !== SP.seq) return;
      paint({ pool, agent, usage, prices, recons: recons.reconciliations, settings, detail });
    } catch (err) {
      if (seq !== SP.seq || err.name === 'AbortError') return;
      paint({ pool, agent, error: errText(err) });
    }
  }

  function head(pool, agent, detail) {
    const name = pool ? (pool.name || pool.label) : agent ? agent.display_name : 'API spend';
    const seats = pool ? (S.board.agents || []).filter((a) => a.pool && a.pool.id === pool.id).length : 0;
    const code = detail ? detail.currency : pool && pool.currency;
    const sub = pool ? `API key · ${plural(seats, 'seat')}` + (code ? ' · ' + code : '') : agent && agent.spend ? agent.spend.text : 'Not in an API pool';
    return h('header', { class: 'sp-head' },
      pool ? prov(pool.provider, 20) : null,
      h('div', { class: 'sp-head-text' }, h('h2', { id: 'spend-title', class: 'pane-title', text: name }),
        h('span', { class: 'muted', text: sub })),
      h('button', { type: 'button', class: 'icon-btn ctl-face is-icon sp-close', 'aria-label': 'Close spend details', text: '×',
        onclick: () => SP.dlg.close() }));
  }

  function tabs() {
    const bar = h('div', { class: 'sp-periods ctl-seg', role: 'tablist', 'aria-label': 'Period' });
    for (const [k, label] of PERIODS) {
      const on = SP.period === k;
      bar.append(h('button', { type: 'button', role: 'tab', class: 'sp-tab' + (on ? ' is-active' : ''), 'data-period': k,
        'aria-selected': String(on), tabindex: on ? '0' : '-1', text: label,
        onclick: () => { SP.period = k; load(); } }));
    }
    // Arrow keys move between the period tabs (Tab never does: Owner rule).
    bar.addEventListener('keydown', (ev) => {
      const keys = { ArrowRight: 1, ArrowLeft: -1 };
      if (!(ev.key in keys)) return;
      ev.preventDefault();
      const i = PERIODS.findIndex(([k]) => k === SP.period);
      SP.period = PERIODS[(i + keys[ev.key] + PERIODS.length) % PERIODS.length][0];
      load();
    });
    return bar;
  }

  function taskForm() {
    const input = num('task', { min: '1', step: '1', value: SP.task, placeholder: 'Task number', 'aria-label': 'Task number' });
    return h('form', { class: 'sp-task', onsubmit: (ev) => { ev.preventDefault(); SP.task = input.value.trim(); load(); } },
      input, h('button', { type: 'submit', class: 'ghost ctl-face', text: 'Show' }));
  }

  function paint(st) {
    const dlg = SP.dlg, shell = SP.shell || dlg;
    if (!dlg) return;
    const focusPeriod = dlg.contains(document.activeElement) && document.activeElement.classList.contains('sp-tab');
    clear(shell);
    shell.append(head(st.pool, st.agent, st.detail), tabs());
    const body = h('div', { class: 'sp-body' });
    shell.append(body);
    if (SP.period === 'task') body.append(taskForm());
    if (st.loading) body.append(typeof root.skelBars === 'function' ? root.skelBars('Loading spend\u2026', 4, 1) : h('p', { class: 'muted', text: 'Loading spend…' }));
    else if (st.needTask) body.append(h('p', { class: 'muted', text: 'Enter a task number to see what its turns cost.' }));
    else if (st.error) body.append(h('p', { class: 'error', role: 'alert', text: st.error }));
    else body.append(...content(st));
    if (focusPeriod) dlg.querySelector('.sp-tab.is-active')?.focus();
    else if (!dlg.contains(document.activeElement)) dlg.querySelector('.sp-close').focus();
  }

  function content(st) {
    const { usage, pool, agent, detail } = st;
    const code = detail ? detail.currency : (pool && pool.currency) || 'USD';
    const pv = pool ? usage.pools.find((p) => p.pool_id === pool.id) : null;
    const recon = pv && pv.reconciliation;
    const b = buckets(usage), warn = warnings(usage), mixed = groups(usage).length > 1;
    const out = [];
    out.push(h('div', { class: 'sp-tiles' },
      tile('Spend', amounts(usage, code), warn.length ? warn.join(' · ') : usage.rows ? 'API Est.' : null, warn.length > 0),
      tile('Tokens', tok(usage.tokens)), tile('Cached input', b.cached_pct == null ? '\u2014' : b.cached_pct + '%')));
    const span = { today: `Since midnight, ${usage.timezone}`, month: 'This month, UTC', task: 'Every turn on this task' }[SP.period];
    out.push(h('p', { class: 'muted sp-note', text: (span || 'A rolling window to now') + '. Estimates carry ~.' +
      (mixed ? ' Each currency is kept apart; nothing is converted.' : '') }));
    const missing = (x) => [x.missing_turns ? `usage missing (${plural(x.missing_turns, 'turn')})` : null,
      x.unpriced_turns ? `${plural(x.unpriced_turns, 'unpriced turn')} (${tok(x.unpriced_tokens)} tok) not in the amount` : null]
      .filter(Boolean).join(' · ') || null;
    const order = (a, b2) => (b2.tokens ?? -1) - (a.tokens ?? -1);
    out.push(section('Seats', rows(usage.seats.map((s) => ({ name: s.display_name || 'Removed seat', money: amounts(s, code),
      tokens: s.tokens, warn: missing(s), focus: agent && s.principal_id === agent.id })).sort(order),
      agent && !pool ? 'No usage reported by this seat in this period. ' +
        'Seats on a Legatus before live-20261212-264-4, and ACP seats, do not report usage.' : null)));
    out.push(section('Models', rows(usage.models.map((m) => ({ name: m.model, sub: m.provider, money: amounts(m, code),
      tokens: m.tokens, warn: missing(m) })).sort(order))));
    const kv = h('dl', { class: 'kv sp-kv' });
    const add = (k, v) => kv.append(h('dt', { text: k }), h('dd', { class: 'tnum', text: v }));
    add('Uncached input', tok(b.input_tokens)); add('Cache reads', tok(b.cache_read_tokens));
    add('Cache writes', tok(b.cache_write_tokens)); add('Output', tok(b.output_tokens)); add('Thinking', tok(b.thinking_tokens));
    const who = usage.seats.filter((s) => s.missing_turns).map((s) => s.display_name || 'Removed seat');
    out.push(section('Tokens', kv, usage.missing_turns ? h('p', { class: 'sp-note warn-text',
      text: `${plural(usage.missing_turns, 'finished turn')} reported no usage` + (who.length ? ` (${who.join(', ')})` : '') +
        '. Their tokens are unknown; nothing was estimated.' }) : null));
    if (pool && detail) out.push(currencySection(pool, detail));
    out.push(pricing(st, code));
    if (pool) {
      out.push(capSection(pool, (detail && detail.month) || (pv && pv.month) || pool.month || null, code));
      if (detail) out.push(adjustSection(pool, detail));
      out.push(reconSection(pool, recon, st.recons, detail));
    }
    out.push(tzSection(st.settings));
    return out;
  }

  // --- the pool currency (effective-dated: now or a future UTC time, never backdated) ----------------------------

  function currencySection(pool, detail) {
    const now = Date.now() / 1000, hist = detail.history;
    const active = hist.filter((e) => e.effective_from <= now).pop(), next = hist.find((e) => e.effective_from > now);
    const info = CUR[detail.currency];
    const kids = [h('p', {}, h('b', { text: detail.currency }), (info ? ` · ${info.name}, ${plural(info.minor_units, 'decimal')}` : '') +
      (active && active.effective_from ? ` · since ${day(active.effective_from)}` : ' · since the pool was created'))];
    if (next) kids.push(h('p', { class: 'sp-note warn-text', text: `Switches to ${next.currency} at ${when(next.effective_from)}.` }));
    kids.push(h('p', { class: 'muted sp-note', text: 'Rows keep the currency they were priced in. A switch starts a new period; ' +
      'earlier rows, caps and bills stay in their own currency.' }));
    if (hist.length > 1) {
      const list = h('ul', { class: 'sp-trail' });
      for (const e of hist.slice().reverse()) {
        list.append(h('li', { class: 'muted', text: `${e.currency} from ${e.effective_from ? when(e.effective_from) : 'the start'}` +
          (e.reason ? ' · ' + e.reason : '') }));
      }
      kids.push(h('details', { class: 'sp-more' }, h('summary', { text: `Currency history (${hist.length})` }), list));
    }
    const err = h('p', { class: 'error', role: 'alert' });
    const confirm = h('p', { class: 'sp-note warn-text sp-confirm', role: 'status', hidden: true });
    const submit = h('button', { type: 'submit', class: 'ctl-face', text: 'Review switch' });
    const reset = () => { confirm.hidden = true; submit.textContent = 'Review switch'; };
    const f = h('form', { class: 'sp-form', hidden: true },
      field('New currency', currencySelect('currency', '', 'New currency')),
      field('Starts (UTC, empty for now)', h('input', { name: 'from', type: 'datetime-local' })),
      field('Reason', h('input', { name: 'reason', maxlength: '200' })),
      h('p', { class: 'muted sp-note', text: 'Usage already recorded keeps its currency. The current cap stops at the switch; ' +
        'set a new cap in the new currency.' }),
      confirm,
      h('div', { class: 'sp-actions' }, submit,
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; reset(); } })),
      err);
    f.elements.currency.prepend(h('option', { value: '', selected: true, text: 'Choose a currency' }));
    f.addEventListener('input', reset);
    f.addEventListener('change', reset);
    f.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const body = { currency: f.elements.currency.value }, from = f.elements.from.value, reason = f.elements.reason.value.trim();
      if (from) body.effective_from = Date.parse(from + 'Z') / 1000;
      if (reason) body.reason = reason;
      err.textContent = '';
      if (confirm.hidden) {
        const outgoing = currencyAt(detail, body.effective_from ?? Date.now() / 1000);
        confirm.textContent = `Switch ${pool.name || pool.label} from ${outgoing} to ${body.currency} ` +
          (from ? `at ${when(body.effective_from)}` : 'now') + '? A scheduled switch cannot be cancelled before it takes effect; ' +
          'only a later switch back undoes it.';
        confirm.hidden = false;
        submit.textContent = 'Confirm switch';
        return;
      }
      try {
        await api('POST', `/api/v1/billing/pools/${pool.id}/currency`, body);
        changed(from ? `${body.currency} scheduled for ${when(body.effective_from)}` : `Pool currency is now ${body.currency}`);
      } catch (e) { err.textContent = errText(e); }
    });
    const toggle = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Change currency…',
      onclick: () => { f.hidden = false; toggle.hidden = true; f.elements.currency.focus(); } });
    kids.push(Object.keys(CUR).length ? h('div', {}, h('div', { class: 'sp-actions' }, toggle), f)
      : h('p', { class: 'muted sp-note', text: 'The currency list could not be loaded; reopen the sheet to change the currency.' }));
    return section('Pool currency', ...kids);
  }

  // --- price provenance and rate cards ------------------------------------------------------------------------------

  function pricing(st, code) {
    if (!st.prices) return section('Pricing', h('p', { class: 'error', role: 'alert', text: 'Prices could not be loaded. Amounts above are unaffected; reopen the sheet to manage rate cards.' }));
    const parts = groups(st.usage).flatMap((g) => SOURCES.filter(([k]) => g.sources_nanos[k])
      .map(([k, label]) => `${fmt(g.sources_nanos[k], g.currency)} ${label}`));
    const lines = [h('p', { class: 'muted', text: (parts.length ? parts.join(' · ') : 'Nothing priced yet') +
      (st.usage.unpriced_tokens ? ` · ${tok(st.usage.unpriced_tokens)} tok unpriced` : '') + `. USD catalog as of ${st.usage.catalog_as_of}.` })];
    const provider = st.pool ? st.pool.provider : null;
    // Cards for this provider: global ones and this pool's own. Legacy USD overrides keep their own revoke route.
    const cards = [...st.prices.rate_cards.map((r) => ({ ...r, route: 'rates' })), ...st.prices.overrides.map((o) => ({ ...o, route: 'prices' }))]
      .filter((r) => (!provider || r.provider === provider) && (!r.pool_id || !st.pool || r.pool_id === st.pool.id));
    const list = h('div', { class: 'sp-rows sp-overrides' });
    for (const r of cards) {
      const p = r.per_mtok, extra = [['cache_read', 'cache read'], ['cache_write', 'cache write'], ['thinking', 'thinking']]
        .filter(([k]) => p[k] != null).map(([k, label]) => ` · ${label} ${p[k]}`).join('');
      list.append(h('div', { class: 'sp-row' },
        h('span', { class: 'sp-who' }, h('b', { text: r.model }), h('span', { class: 'muted',
          text: (r.pool_id ? 'This pool' : 'All pools') + ` from ${day(r.effective_from)} · ${r.currency} per MTok: in ${p.input} · out ${p.output}` +
            extra + (r.note ? ' · ' + r.note : '') })),
        r.revoked_at ? h('span', { class: 'pill', text: 'Revoked' })
          : h('button', { type: 'button', class: 'ghost', text: 'Revoke', 'aria-label': `Revoke the ${r.model} ${r.currency} rate`,
            onclick: (ev) => revoke(r, ev.currentTarget) })));
    }
    if (cards.length) lines.push(list);
    const unpriced = st.usage.models.find((m) => m.unpriced_turns);
    lines.push(rateForm(st.pool, provider || (unpriced && unpriced.provider) || '', unpriced ? unpriced.model : '', code));
    return section('Pricing', ...lines);
  }

  async function revoke(r, btn) {
    btn.disabled = true;
    try {
      await api('POST', `/api/v1/billing/${r.route}/${r.id}/revoke`);
      changed(`Revoked the ${r.model} ${r.currency} rate`);
    } catch (err) { btn.disabled = false; toast(errText(err), 'bad'); }
  }

  // Rates are major units of the chosen currency per million tokens, up to nine decimals.
  function rateForm(pool, provider, model, code) {
    const err = h('p', { class: 'error', role: 'alert' });
    const RATES = [['input', 'Input'], ['output', 'Output'], ['cache_read', 'Cache read'], ['cache_write', 'Cache write'], ['thinking', 'Thinking']];
    const f = h('form', { class: 'sp-form', hidden: true },
      field('Provider', h('input', { name: 'provider', required: true, value: provider, autocomplete: 'off', spellcheck: 'false' })),
      field('Model', h('input', { name: 'model', required: true, value: model, autocomplete: 'off', spellcheck: 'false' })),
      field('Currency', currencySelect('currency', code, 'Rate currency')),
      field('Effective from (UTC)', h('input', { name: 'from', type: 'date', value: day(Date.now() / 1000) })),
      ...RATES.map(([k, label]) => field(label + ' per MTok', num(k, { required: k === 'input' || k === 'output' }))),
      field('Note', h('input', { name: 'note', maxlength: '200' })),
      pool ? h('label', { class: 'sp-check' }, h('input', { name: 'pool_only', type: 'checkbox', checked: true }), ' Only for this pool') : null,
      h('label', { class: 'sp-check' }, h('input', { name: 'reprice', type: 'checkbox', checked: true }),
        ' Also price rows still unpriced from that date'),
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', class: 'ctl-face', text: 'Save rate' }),
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
      err);
    f.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const v = (k) => f.elements[k].value.trim();
      const body = { currency: v('currency'), provider: v('provider').toLowerCase(), model: v('model'),
        effective_from: utc(v('from')), reprice_unpriced: f.elements.reprice.checked };
      for (const [k] of RATES) if (v(k)) body[k + '_mtok'] = v(k);
      if (pool && f.elements.pool_only.checked) body.pool_id = pool.id;
      if (v('note')) body.note = v('note');
      err.textContent = '';
      try {
        const out = await api('POST', '/api/v1/billing/prices', body);
        changed(`Saved the ${out.rate_card.model} ${out.rate_card.currency} rate` +
          (out.repriced ? `, priced ${plural(out.repriced, 'earlier row')}` : ''));
      } catch (e) { err.textContent = errText(e); }
    });
    const toggle = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Add rate card…',
      onclick: () => { f.hidden = false; toggle.hidden = true; f.elements.model.focus(); } });
    return h('div', {}, h('div', { class: 'sp-actions' }, toggle), f);
  }

  // --- the monthly cap (a soft warning in the pool currency, reset on the 1st, UTC) --------------------------------

  function capSection(pool, m, code) {
    const kids = [];
    code = (m && m.currency) || code;
    const extra = m ? warnings(m).map((w) => ' · +' + w).join('') : '';
    if (m && m.cap_nanos) {
      const used = Number(m.used_pct) || 0, cls = m.over_cap ? 'bad' : m.warning ? 'warn' : 'ok';
      const fill = h('span', { class: 'fill ' + cls });
      fill.style.width = Math.max(0, Math.min(100, used)) + '%';
      kids.push(h('div', { class: 'sp-cap' }, h('span', { class: 'tnum', text: `${m.amount_text} of ${m.cap_text} this month (${Math.round(used)}%)` + extra }),
        h('span', { class: 'track', role: 'img', 'aria-label': `${Math.round(used)}% of the monthly cap` }, fill)),
      h('p', { class: (m.over_cap ? 'error' : 'muted') + ' sp-note', text: (m.over_cap ? 'Over the cap. ' : m.warning ? 'Near the cap. ' : '') +
        `A soft warning only: nothing is held. Resets ${day(m.resets_at)} 00:00 UTC.` }));
    } else {
      kids.push(h('p', { class: 'muted', text: `No monthly cap in ${code}. This month so far: ${m ? m.amount_text + extra : '\u2014'} (UTC).` }));
    }
    // Earlier intervals of this month, before a currency switch, stay apart with their own (inactive) cap.
    for (const p of ((m && m.previous) || []).filter((x) => x.spend_nanos || x.cap_nanos || x.unpriced_turns || x.missing_turns)) {
      kids.push(h('p', { class: 'muted sp-note', text: `Before ${when(p.end)}: ${p.amount_text} in ${p.currency}` +
        (p.cap_nanos ? `, against a ${p.cap_text} cap that stopped at the switch` : '') + '.' },
        warnings(p).length ? h('span', { class: 'warn-text', text: ` Not counted: ${warnings(p).join(', ')}.` }) : null));
    }
    const n = known(code), step = n == null ? 'any' : n ? '0.' + '1'.padStart(n, '0') : '1';
    const input = num('cap', { value: m && m.cap_nanos ? exact(m.cap_nanos, code) : '', step,
      placeholder: 'Amount in ' + code, 'aria-label': 'Monthly cap in ' + code });
    const err = h('p', { class: 'error', role: 'alert' });
    const save = async (value) => {
      err.textContent = '';
      try {
        await api('PATCH', `/api/v1/billing/pools/${pool.id}`, { currency: code, monthly_cap: value });
        changed(value === null ? 'Monthly cap cleared' : 'Monthly cap saved');
      } catch (e) { err.textContent = errText(e); }
    };
    kids.push(h('form', { class: 'sp-task', onsubmit: (ev) => { ev.preventDefault(); save(input.value.trim() || null); } },
      input, h('button', { type: 'submit', class: 'ghost', text: 'Save cap' }),
      m && m.cap_nanos ? h('button', { type: 'button', class: 'ghost', text: 'Clear', onclick: () => save(null) }) : null), err);
    return section('Monthly cap', ...kids);
  }

  // --- signed adjustments (credits, refunds, fees), in the currency in effect on their date ------------------------

  function adjustSection(pool, detail) {
    const kids = [], list = detail.adjustments;
    if (list.length) {
      const trail = h('ul', { class: 'sp-trail' });
      for (const a of list.slice(0, 12)) {
        trail.append(h('li', { class: 'muted', text: `${day(a.effective_at)}: ${signed(a.amount_text, a.amount_nanos)} · ${a.reason}` }));
      }
      kids.push(trail);
    } else {
      kids.push(h('p', { class: 'muted', text: 'No adjustments. They add to month spend and caps, signed.' }));
    }
    const err = h('p', { class: 'error', role: 'alert' });
    const hint = h('p', { class: 'muted sp-note' });
    const at = () => { const d = f.elements.date.value; return d && d < day(Date.now() / 1000) ? utc(d) : null; };
    const sync = () => { hint.textContent = `In ${currencyAt(detail, at() || Date.now() / 1000)}, the pool currency on that date.`; };
    const f = h('form', { class: 'sp-form', hidden: true },
      field('Amount (negative for a credit)', h('input', { name: 'amount', required: true, inputmode: 'decimal', autocomplete: 'off' })),
      field('Date (UTC, empty for now)', h('input', { name: 'date', type: 'date', max: day(Date.now() / 1000), onchange: sync })),
      field('Reason', h('input', { name: 'reason', required: true, maxlength: '200' })),
      hint,
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', class: 'ctl-face', text: 'Save adjustment' }),
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
      err);
    sync();
    const key = 'adj-' + Math.random().toString(36).slice(2, 12);
    f.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const when0 = at();
      const body = { pool_id: pool.id, currency: currencyAt(detail, when0 || Date.now() / 1000), amount: f.elements.amount.value.trim(),
        reason: f.elements.reason.value.trim(), idempotency_key: key };
      if (when0) body.effective_at = when0;
      err.textContent = '';
      try {
        await api('POST', '/api/v1/billing/adjustments', body);
        changed('Adjustment saved');
      } catch (e) { err.textContent = errText(e); }
    });
    const toggle = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Add adjustment…',
      onclick: () => { f.hidden = false; toggle.hidden = true; f.elements.amount.focus(); } });
    kids.push(h('div', {}, h('div', { class: 'sp-actions' }, toggle), f));
    return section('Adjustments', ...kids);
  }

  // --- reconciliation (in the currency of its period; a bill that spans a switch is split) -----------------------------

  const official = (r) => r.official_text != null ? r.official_text : `${tok(r.official_tokens)} tok`;
  const ledger = (r) => r.official_text != null ? '~' + r.ledger_text : `${tok(r.ledger_tokens)} tok`;
  const delta = (r) => r.official_text != null ? signed(r.delta_text, r.delta_nanos)
    : r.delta_tokens == null ? '\u2014' : (r.delta_tokens >= 0 ? '+' : '\u2212') + tok(Math.abs(r.delta_tokens)) + ' tok';

  // What the ledger side of a bill could not count: unpriced turns and turns without usage.
  // Unpriced turns leave the ledger's money out, never its tokens: a token-only bill counts them (Bojack #17014).
  const ledgerGaps = (r) => warnings({ unpriced_turns: r.official_text != null ? r.ledger_unpriced_turns : 0,
    unpriced_tokens: r.ledger_unpriced_tokens,
    missing_turns: r.ledger_missing_turns });

  function reconLine(r) {
    const gaps = ledgerGaps(r);
    return `${day(r.period_start)} to ${day(r.period_end)}, ${r.currency}: official ${official(r)} vs ledger ${ledger(r)} (${delta(r)})` +
      (gaps.length ? ` · ledger leaves out ${gaps.join(', ')}` : '') +
      (r.note ? ` · ${r.note}` : '') + (r.superseded_by ? ' · corrected later' : '');
  }

  function reconSection(pool, recon, history, detail) {
    const kids = [];
    if (recon) {
      const gaps = ledgerGaps(recon);
      kids.push(h('div', { class: 'sp-tiles' }, tile('Official bill', official(recon)),
        tile('Ledger', ledger(recon), gaps.length ? '+ ' + gaps.join(', ') : null, gaps.length > 0),
        tile('Difference', delta(recon), gaps.length ? 'includes what the ledger leaves out' : null, gaps.length > 0)));
      const notes = [];
      if (recon.late_rows) {
        notes.push(`${plural(recon.late_rows, 'late row')} (${recon.late_text}) finished inside this period but arrived after the entry. ` +
          'They are shown here, not folded in.');
      }
      if (recon.not_comparable_rows) notes.push(`${plural(recon.not_comparable_rows, 'row')} in another currency ${recon.not_comparable_rows === 1 ? 'is' : 'are'} not compared.`);
      // A money comparison can overstate overspend; a token-only one just counts fewer tokens (Bojack #17033).
      if (gaps.length) notes.push(`The ledger leaves out ${gaps.join(' and ')} in this period, ` +
        (recon.official_text != null ? 'so the difference is not all overspend.' : 'so its token count is incomplete.'));
      for (const n of notes) kids.push(h('p', { class: 'sp-note warn-text', text: n }));
    } else {
      kids.push(h('p', { class: 'muted', text: 'No official bill entered yet.' }));
    }
    const older = (history || []).filter((r) => !recon || r.id !== recon.id);
    if (older.length) {
      const list = h('ul', { class: 'sp-trail' });
      for (const r of older.slice(0, 8)) list.append(h('li', { class: 'muted', text: reconLine(r) }));
      kids.push(h('details', { class: 'sp-more' }, h('summary', { text: `Earlier entries (${older.length})` }), list));
    }
    kids.push(reconForm(pool, history, detail));
    return h('section', { class: 'sp-sec' }, h('h3', {}, 'Reconciliation',
      recon ? h('span', { class: 'pill ok', text: 'Reconciled to ' + day(recon.period_end) }) : null), ...kids);
  }

  // A bill is entered in the currency of its period. When the chosen days cross a switch, the form offers the exact
  // UTC parts between switches, from the pool's currency history, so either side of a midday switch can be billed.
  function reconForm(pool, history, detail) {
    const now = Date.now() / 1000;
    const err = h('p', { class: 'error', role: 'alert' });
    const monthStart = day(Date.UTC(new Date().getUTCFullYear(), new Date().getUTCMonth(), 1) / 1000);
    const label = h('span');
    const partBox = h('div', { class: 'sp-parts', role: 'radiogroup', 'aria-label': 'Part of the period', hidden: true });
    let parts = [];
    const range = () => {
      const a = utc(f.elements.start.value), b = utc(f.elements.end.value, true);
      return a == null || b == null || isNaN(a) || isNaN(b) ? null : [a, Math.min(b + 1, Math.floor(Date.now() / 1000))];
    };
    const chosen = () => {
      const r = range();
      if (!r) return null;
      if (!parts.length) return { start: r[0], end: r[1], currency: currencyAt(detail, r[0]) };
      const pick = partBox.querySelector('input:checked');
      return pick ? parts[+pick.value] : null;
    };
    // Corrections supersede an active bill of the same pool and currency; offer exactly those.
    const active = (history || []).filter((r) => !r.superseded_by);
    const fix = h('select', { name: 'supersede', 'aria-label': 'Corrects an earlier bill' });
    const fixBox = h('label', { class: 'sp-field sp-fix', hidden: !active.length }, h('span', { text: 'Corrects an earlier bill' }), fix);
    const relabel = () => {
      const c = chosen();
      label.textContent = `Official bill (${c ? c.currency : 'choose a part below'})`;
      const keep = fix.value, same = active.filter((r) => !c || r.currency === c.currency);
      fix.replaceChildren(h('option', { value: '', text: 'No, a new bill' }),
        ...same.map((r) => h('option', { value: String(r.id), selected: String(r.id) === keep,
          text: `${day(r.period_start)} to ${day(r.period_end)}, ${r.currency}: official ${official(r)}` })));
      fixBox.hidden = !same.length;
    };
    const sync = () => {
      const r = range();
      const cuts = r && detail ? detail.history.map((e) => e.effective_from).filter((t) => t > r[0] && t < r[1]) : [];
      const edges = cuts.length ? [r[0], ...cuts, r[1]] : [];
      parts = edges.slice(1).map((b, i) => ({ start: edges[i], end: b, currency: currencyAt(detail, edges[i]) }));
      clear(partBox);
      if (parts.length) {
        partBox.append(h('span', { class: 'muted', text: 'These days cross a currency switch. The bill covers:' }),
          ...parts.map((x, i) => h('label', { class: 'sp-check' }, h('input', { type: 'radio', name: 'part', value: String(i), onchange: relabel }),
            ` ${x.currency} · ${when(x.start)} to ${when(x.end)}`)));
      }
      partBox.hidden = !parts.length;
      relabel();
    };
    const f = h('form', { class: 'sp-form', hidden: true },
      field('From (UTC)', h('input', { name: 'start', type: 'date', required: true, value: monthStart, onchange: sync })),
      field('To (UTC, inclusive)', h('input', { name: 'end', type: 'date', required: true, value: day(now - 86400), onchange: sync })),
      partBox,
      h('label', { class: 'sp-field' }, label, num('official')), field('Official tokens (optional)', num('tokens', { step: '1' })),
      field('Note', h('input', { name: 'note', maxlength: '200', placeholder: 'Invoice or console export' })),
      fixBox,
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', class: 'ctl-face', text: 'Save reconciliation' }),
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
      err);
    sync();
    const key = 'rc-' + Math.random().toString(36).slice(2, 12);
    f.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const v = (k) => f.elements[k] ? f.elements[k].value.trim() : '';
      const period = chosen();
      err.textContent = '';
      if (!period) { err.textContent = 'Choose which part of the period this bill covers.'; return; }
      const body = { pool_id: pool.id, currency: period.currency, period_start: period.start, period_end: period.end,
        idempotency_key: key + '-' + period.start + '-' + period.end };
      if (v('official')) body.official_amount = v('official');
      if (v('tokens')) body.official_tokens = Number(v('tokens'));
      if (v('note')) body.note = v('note');
      if (fix.value) body.supersedes_id = Number(fix.value);
      try {
        await api('POST', '/api/v1/billing/reconciliations', body);
        changed('Reconciliation saved');
      } catch (e) { err.textContent = errText(e); }
    });
    const toggle = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Reconcile bill…',
      onclick: () => { f.hidden = false; toggle.hidden = true; f.elements.official.focus(); } });
    return h('div', {}, h('div', { class: 'sp-actions' }, toggle), f);
  }

  // --- the board time zone (what "Today" means) --------------------------------------------------------------------

  function tzSection(settings) {
    const zones = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : [];
    const names = zones.includes(settings.timezone) ? zones : [settings.timezone, ...zones];
    const select = h('select', { name: 'tz', 'aria-label': 'Board time zone' },
      ...(names.includes('UTC') ? names : ['UTC', ...names]).map((z) => h('option', { value: z, selected: z === settings.timezone, text: z })));
    const err = h('p', { class: 'error', role: 'alert' });
    const form = h('form', { class: 'sp-task', onsubmit: async (ev) => {
      ev.preventDefault();
      err.textContent = '';
      try {
        await api('PUT', '/api/v1/billing/settings', { timezone: select.value });
        changed('Board time zone saved');
      } catch (e) { err.textContent = errText(e); }
    } }, select, h('button', { type: 'submit', class: 'ghost ctl-face', text: 'Save' }));
    return section('Board time zone', h('p', { class: 'muted', text: '"Today" starts at midnight here. Months are always UTC.' }), form, err,
      settings.ingest ? null : h('p', { class: 'error', text: 'Usage ingest is switched off on this server (LYRA_BILLING_INGEST=0).' }));
  }

  // --- Senate: Connectors and API spend ----------------------------------------------------------------------------

  function senateSection(id, title, lede, beforeTitleId) {
    let sec = document.getElementById(id);
    if (!sec) {
      sec = h('section', { id, class: 'admin-section', 'aria-labelledby': id + '-title' },
        h('h2', { id: id + '-title', class: 'pane-title', text: title }), h('p', { class: 'muted lede', text: lede }),
        h('div', { class: 'sp-sen-body' }));
      const anchor = (beforeTitleId && document.getElementById(beforeTitleId)?.closest('section'))
        || document.getElementById('pools-title')?.closest('section');
      if (anchor) anchor.before(sec); else return null;
    }
    return sec.querySelector('.sp-sen-body');
  }

  const STATE_PILL = {
    current: ['ok', 'Current'], behind: ['warn', 'Update available'], unreported: ['warn', 'Update available'],
    unknown: ['', 'Unpublished build'], floor: ['bad', 'Update required'],
  };
  const CFG_DIALOG_ID = 'connector-config-dialog';
  const CFG_MIN_W = 360;
  const CFG_MAX_W = 780;
  const CFG_DEFAULT_W = 520;
  const CFG_RATIO = 0.92;
  const CFG_DESKTOP_MIN = 600;
  const CFG_WIDTH_KEY = 'conn-cfg-width';
  const CFG_STATE_PILL = {
    current: ['ok', 'Config current'],
    stale: ['warn', 'Restart needed'],
    offline: ['', 'Offline (last known)'],
    unreported: ['', 'Not reported'],
    invalid: ['bad', 'Config invalid'],
  };
  const INVALID_REASON_TEXT = {
    oversized: 'Snapshot exceeded the 4,096-byte cap.',
    bad_format: 'Snapshot was not valid JSON or contained unsupported values.',
    bad_version: 'Snapshot format version is not supported by this server.',
    bad_schema: 'Snapshot did not match the allowlisted configuration schema.',
    bad_fingerprint: 'Snapshot fingerprint was missing, malformed, or mismatched.',
  };
  const PERM_TONE = { deny_all: '', read_only: 'info', workspace_write: 'ok', allow_all: 'warn', full_access: 'bad' };
  const SOURCE_TONE = { session: 'info', host: 'ok', provider: 'hold', default: '' };
  const POLICY_DEFS = [
    ['permission_policy', 'Permission policy', false],
    ['teammate_policy', 'Teammate policy', false],
    ['guest_policy', 'Guest policy', true],
    ['allow_bypass', 'Allow bypass', false],
    ['teammate_unrestricted', 'Teammate unrestricted', false],
    ['shell_tool', 'Shell tool', false],
    ['full_access_senders', 'Full-access senders', false],
  ];
  const CFG = {
    dlg: null, handle: null, shell: null, headTitle: null, headSub: null,
    refreshBtn: null, closeBtn: null, live: null, toasts: null, body: null,
    sessionId: null, hostKey: null, trigger: null, focusKey: null,
    width: null, dragging: null, suppressUntil: 0, winWired: false,
    openSeq: 0, announceTimer: null, copyTimers: {}, copyTokens: {}, skipFocusOnClose: false,
  };

  function clearCfgTransient() {
    if (CFG.announceTimer != null) { clearTimeout(CFG.announceTimer); CFG.announceTimer = null; }
    if (CFG.live) CFG.live.textContent = '';
    for (const id of Object.values(CFG.copyTimers)) clearTimeout(id);
    CFG.copyTimers = {};
    CFG.copyTokens = {};
    if (CFG.toasts) clear(CFG.toasts);
  }

  function fmtSeconds(sec) {
    if (sec == null) return '\u2014';
    const n = Number(sec);
    if (!Number.isFinite(n)) return String(sec);
    if (n >= 86400 && n % 86400 === 0) return `${n} s (${n / 86400}d)`;
    if (n >= 3600 && n % 3600 === 0) return `${n} s (${n / 3600}h)`;
    if (n >= 60 && n % 60 === 0) return `${n} s (${n / 60}m)`;
    return `${n} s`;
  }
  const fmtBool = (val) => (val === true ? 'Yes' : val === false ? 'No' : '\u2014');
  const fmtVal = (val) => (val === null || val === undefined || val === '' ? '\u2014' : String(val));
  const fmtTime = (ts) => (ts == null ? '\u2014' : when(ts));
  const fmtPolicyValue = (val) => (Array.isArray(val) ? (val.length ? val.join(', ') : 'None') : val === null || val === undefined ? '\u2014' : String(val));

  function policySnippet(key, entry, sess) {
    if (!entry || (key !== 'guest_policy' && entry.value === null)) return null;
    if (key === 'guest_policy' || entry.source === 'host' || !sess || !sess.handle) {
      const obj = {};
      obj[key] = entry.value;
      return { scope: 'host', scopeLabel: 'host-level', json: JSON.stringify(obj, null, 2) };
    }
    const row = { handle: sess.handle };
    row[key] = entry.value;
    return { scope: 'session', scopeLabel: 'session override', json: JSON.stringify({ sessions: [row] }, null, 2) };
  }

  function cfgScale() {
    const sc = typeof viewportScale === 'function' ? Number(viewportScale()) : 1;
    return sc >= 1 ? sc : 1;
  }
  function cfgMaxWidth() {
    const vw = Number(window.innerWidth) || 1024;
    return Math.max(CFG_MIN_W, Math.min(CFG_MAX_W, Math.floor(vw * CFG_RATIO)));
  }
  function cfgClampWidth(px) {
    const n = Math.round(Number(px));
    if (!Number.isFinite(n)) return null;
    return Math.max(CFG_MIN_W, Math.min(cfgMaxWidth(), n));
  }
  function readCfgWidth() {
    try {
      const raw = window.localStorage.getItem(CFG_WIDTH_KEY);
      if (raw == null || raw === '') return null;
      const n = Math.round(Number(raw));
      return Number.isFinite(n) && n >= CFG_MIN_W ? n : null;
    } catch (_e) { return null; }
  }
  function saveCfgWidth(px) {
    try { window.localStorage.setItem(CFG_WIDTH_KEY, String(Math.round(px))); } catch (_e) { /* ignore */ }
  }
  function syncCfgResizeAria() {
    if (!CFG.handle) return;
    const hi = cfgMaxWidth();
    const cur = CFG.width != null ? cfgClampWidth(CFG.width) : cfgClampWidth(CFG_DEFAULT_W);
    CFG.handle.setAttribute('aria-valuemin', String(CFG_MIN_W));
    CFG.handle.setAttribute('aria-valuemax', String(hi));
    CFG.handle.setAttribute('aria-valuenow', String(cur));
  }
  function applyCfgWidth(rawPx, persist) {
    const next = cfgClampWidth(rawPx == null ? CFG_DEFAULT_W : rawPx);
    if (next == null) return;
    CFG.width = next;
    if (CFG.dlg) CFG.dlg.style.setProperty('--cfg-drawer-w', next + 'px');
    syncCfgResizeAria();
    if (persist) saveCfgWidth(next);
  }
  function endCfgDrag(ev) {
    if (!CFG.dragging || (ev && ev.pointerId != null && ev.pointerId !== CFG.dragging.pointerId)) return;
    const d = CFG.dragging;
    CFG.dragging = null;
    if (CFG.dlg) CFG.dlg.classList.remove('is-resizing');
    document.documentElement.classList.remove('is-drawer-resizing');
    try { if (CFG.handle && CFG.handle.releasePointerCapture) CFG.handle.releasePointerCapture(d.pointerId); } catch (_e) { /* ignore */ }
    window.removeEventListener('pointermove', onCfgDragMove);
    window.removeEventListener('pointerup', endCfgDrag);
    window.removeEventListener('pointercancel', endCfgDrag);
    window.removeEventListener('blur', onCfgDragBlur);
    CFG.suppressUntil = Date.now() + 300;
    if (d.moved && CFG.width != null && ev && ev.type === 'pointerup') saveCfgWidth(CFG.width);
    syncCfgResizeAria();
  }
  function onCfgDragMove(ev) {
    if (!CFG.dragging || ev.pointerId !== CFG.dragging.pointerId) return;
    CFG.dragging.moved = true;
    const sc = cfgScale();
    const raw = CFG.dragging.startW + (CFG.dragging.startX - ev.clientX) / sc;
    applyCfgWidth(raw, false);
  }
  function onCfgDragBlur() {
    endCfgDrag(null);
  }

  function announceCfg(text, openSeq, senSeq) {
    if (!CFG.live) return;
    if (CFG.announceTimer != null) { clearTimeout(CFG.announceTimer); CFG.announceTimer = null; }
    CFG.live.textContent = '';
    CFG.announceTimer = setTimeout(() => {
      CFG.announceTimer = null;
      if (!CFG.live || !CFG.dlg || !CFG.dlg.open || openSeq !== CFG.openSeq || senSeq !== SEN.seq) return;
      CFG.live.textContent = text;
    }, 10);
  }

  function flashCopyBtn(key, label, openSeq, senSeq, btn) {
    const target = btn && btn.isConnected ? btn : CFG.body && CFG.body.querySelector(`.cfg-copy-btn[data-copy-key="${CSS.escape(key)}"]`);
    if (target) target.textContent = label;
    if (CFG.copyTimers[key] != null) clearTimeout(CFG.copyTimers[key]);
    const tok = (CFG.copyTokens[key] || 0) + 1;
    CFG.copyTokens[key] = tok;
    CFG.copyTimers[key] = setTimeout(() => {
      delete CFG.copyTimers[key];
      if (openSeq !== CFG.openSeq || senSeq !== SEN.seq || CFG.copyTokens[key] !== tok) return;
      const liveBtn = target && target.isConnected ? target : CFG.body && CFG.body.querySelector(`.cfg-copy-btn[data-copy-key="${CSS.escape(key)}"]`);
      if (liveBtn) liveBtn.textContent = 'Copy';
    }, 1600);
  }

  function syncRefreshButtons() {
    const label = SEN.busy ? 'Refreshing\u2026' : 'Refresh';
    const busyStr = String(SEN.busy);
    const btn = document.querySelector('#connectors .conn-refresh');
    if (btn) {
      btn.setAttribute('aria-disabled', busyStr);
      btn.classList.toggle('is-busy', SEN.busy);
      btn.textContent = label;
    }
    if (CFG.refreshBtn) {
      CFG.refreshBtn.setAttribute('aria-disabled', busyStr);
      CFG.refreshBtn.classList.toggle('is-busy', SEN.busy);
      CFG.refreshBtn.textContent = label;
    }
  }

  function syncConfigTriggers() {
    const activeId = CFG.dlg && CFG.dlg.open && CFG.sessionId != null ? String(CFG.sessionId) : null;
    document.querySelectorAll('#senate-control .conn-cfg-btn').forEach((btn) => {
      btn.setAttribute('aria-expanded', String(activeId !== null && btn.dataset.sessionId === activeId));
    });
  }

  function findConnectorSession(sessionId) {
    const hosts = (SEN.conn && Array.isArray(SEN.conn.hosts)) ? SEN.conn.hosts : [];
    for (const host of hosts) {
      for (const sess of (host.sessions || [])) {
        if (sess.id === sessionId) return { host, sess };
      }
    }
    return null;
  }

  function cfgKv(items) {
    const dl = h('dl', { class: 'kv cfg-kv' });
    for (const [k, v, cls] of items) {
      dl.append(h('dt', { text: k }), h('dd', cls ? { class: cls } : {}, v));
    }
    return dl;
  }

  function cfgSection(title, ...kids) {
    return h('section', { class: 'cfg-sec' }, h('h3', { text: title }), ...kids);
  }

  function hostLabel(host) {
    return (host && (host.display_name || (host.host ? hostName(host.host) : 'Unknown host'))) || 'Unknown host';
  }

  function ensureConfigDialog() {
    if (CFG.dlg) return CFG.dlg;
    CFG.handle = h('div', {
      class: 'cfg-resize-handle',
      role: 'separator',
      'aria-orientation': 'vertical',
      'aria-label': 'Resize configuration drawer',
      tabindex: '0',
    });
    CFG.handle.addEventListener('click', (ev) => ev.stopPropagation());
    CFG.handle.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 || (Number(window.innerWidth) || 0) < CFG_DESKTOP_MIN) return;
      ev.preventDefault();
      ev.stopPropagation();
      const rect = CFG.dlg.getBoundingClientRect();
      const startW = Math.round(rect.width / cfgScale()) || CFG.width || CFG_DEFAULT_W;
      CFG.dragging = { pointerId: ev.pointerId, startX: ev.clientX, startW, moved: false };
      CFG.dlg.classList.add('is-resizing');
      document.documentElement.classList.add('is-drawer-resizing');
      try { if (CFG.handle.setPointerCapture) CFG.handle.setPointerCapture(ev.pointerId); } catch (_e) { /* ignore */ }
      window.addEventListener('pointermove', onCfgDragMove);
      window.addEventListener('pointerup', endCfgDrag);
      window.addEventListener('pointercancel', endCfgDrag);
      window.addEventListener('blur', onCfgDragBlur);
    });
    CFG.handle.addEventListener('dblclick', (ev) => {
      if ((Number(window.innerWidth) || 0) < CFG_DESKTOP_MIN) return;
      ev.preventDefault();
      ev.stopPropagation();
      CFG.suppressUntil = Date.now() + 300;
      applyCfgWidth(CFG_DEFAULT_W, true);
    });
    CFG.handle.addEventListener('keydown', (ev) => {
      if ((Number(window.innerWidth) || 0) < CFG_DESKTOP_MIN) return;
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      const step = ev.shiftKey ? 64 : 24;
      const cur = CFG.width != null ? cfgClampWidth(CFG.width) : cfgClampWidth(CFG_DEFAULT_W);
      if (ev.key === 'ArrowLeft') { ev.preventDefault(); ev.stopPropagation(); applyCfgWidth(cur + step, true); }
      else if (ev.key === 'ArrowRight') { ev.preventDefault(); ev.stopPropagation(); applyCfgWidth(cur - step, true); }
      else if (ev.key === 'Home') { ev.preventDefault(); ev.stopPropagation(); applyCfgWidth(CFG_MIN_W, true); }
      else if (ev.key === 'End') { ev.preventDefault(); ev.stopPropagation(); applyCfgWidth(cfgMaxWidth(), true); }
      else if (ev.key === '0') { ev.preventDefault(); ev.stopPropagation(); applyCfgWidth(CFG_DEFAULT_W, true); }
    });

    CFG.headTitle = h('h2', { id: 'cfg-drawer-title', class: 'pane-title', text: 'Configuration' });
    CFG.headSub = h('span', { class: 'muted cfg-sub', text: '' });
    CFG.refreshBtn = h('button', {
      type: 'button',
      class: 'ghost ctl-face cfg-refresh' + (SEN.busy ? ' is-busy' : ''),
      'data-cfg-focus': 'refresh',
      'aria-disabled': String(SEN.busy),
      text: SEN.busy ? 'Refreshing\u2026' : 'Refresh',
      onclick: () => { if (!SEN.busy) refreshSenate(true); },
    });
    CFG.closeBtn = h('button', {
      type: 'button',
      class: 'icon-btn ctl-face is-icon cfg-close',
      'data-cfg-focus': 'close',
      'aria-label': 'Close configuration drawer',
      text: '\u00d7',
      onclick: () => closeConfigDrawer(),
    });
    const head = h('header', { class: 'cfg-head' },
      h('div', { class: 'cfg-head-text' }, CFG.headTitle, CFG.headSub),
      h('div', { class: 'cfg-head-actions' }, CFG.refreshBtn, CFG.closeBtn));
    const notice = h('div', { id: 'cfg-readonly-notice', class: 'cfg-readonly-notice', role: 'note' },
      h('span', { text: 'Reported by the connector (read-only). Edit host.json on the host and restart Legatus to change settings.' }));
    CFG.live = h('div', { id: 'cfg-live-status', class: 'sr-only', role: 'status', 'aria-live': 'polite', 'aria-atomic': 'true' });
    CFG.toasts = h('div', { class: 'toasts cfg-toasts' });
    CFG.body = h('div', { class: 'cfg-body' });
    CFG.shell = h('div', { class: 'cfg-shell' }, head, notice, CFG.live, CFG.body);
    CFG.dlg = h('dialog', {
      id: CFG_DIALOG_ID,
      class: 'cfg-drawer',
      'aria-labelledby': 'cfg-drawer-title',
      'aria-describedby': 'cfg-readonly-notice',
    }, CFG.shell, CFG.handle, CFG.toasts);

    CFG.dlg.addEventListener('click', (ev) => {
      if (ev.target !== CFG.dlg) return;
      if (CFG.dragging || Date.now() < CFG.suppressUntil) return;
      const r = CFG.dlg.getBoundingClientRect();
      if (ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom) return;
      closeConfigDrawer();
    }, true);
    CFG.dlg.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      closeConfigDrawer();
    });
    CFG.dlg.addEventListener('close', () => {
      if (CFG.dlg.open) return;
      if (CFG.sessionId === null && !CFG.trigger && !CFG.focusKey) return;
      finalizeConfigClose(false);
    });
    if (!CFG.winWired) {
      CFG.winWired = true;
      window.addEventListener('resize', () => {
        if (!CFG.dlg) return;
        applyCfgWidth(CFG.width != null ? CFG.width : readCfgWidth(), false);
      });
    }
    document.body.append(CFG.dlg);
    applyCfgWidth(readCfgWidth(), false);
    return CFG.dlg;
  }

  function finalizeConfigClose(skipFocus) {
    CFG.openSeq++;
    endCfgDrag(null);
    CFG.suppressUntil = 0;
    clearCfgTransient();
    const shouldSkip = Boolean(skipFocus || CFG.skipFocusOnClose);
    const t = CFG.trigger;
    const fk = CFG.focusKey;
    CFG.skipFocusOnClose = false;
    CFG.sessionId = null;
    CFG.hostKey = null;
    CFG.trigger = null;
    CFG.focusKey = null;
    syncConfigTriggers();
    if (shouldSkip) return;
    const back = (t && t.isConnected)
      ? t
      : (fk ? document.querySelector(`[data-focus="${CSS.escape(fk)}"]`) : null)
        || document.querySelector('#senate-control .conn-cfg-btn')
        || document.getElementById('ac-search')
        || document.getElementById('control-title')
        || document.querySelector('#connectors .conn-refresh');
    if (back) back.focus({ preventScroll: true });
  }

  function closeConfigDrawer(opts) {
    const skipFocus = Boolean(opts && opts.skipFocus);
    if (skipFocus) CFG.skipFocusOnClose = true;
    if (CFG.dlg && CFG.dlg.open) CFG.dlg.close();
    finalizeConfigClose(skipFocus);
  }

  function copyPolicySnippet(key, snippet, btn) {
    const openSeq = CFG.openSeq;
    const senSeq = SEN.seq;
    copyText(snippet.json).then((ok) => {
      if (openSeq !== CFG.openSeq || senSeq !== SEN.seq || !CFG.dlg || !CFG.dlg.open) return;
      if (ok) {
        const msg = `Copied ${snippet.scopeLabel} JSON snippet for ${key}`;
        announceCfg(msg, openSeq, senSeq);
        toast(msg, 'ok', null, CFG.toasts);
        flashCopyBtn(key, 'Copied', openSeq, senSeq, btn);
      } else {
        announceCfg(`Could not copy snippet for ${key}`, openSeq, senSeq);
        toast('Could not copy', 'bad', null, CFG.toasts);
        flashCopyBtn(key, 'Failed', openSeq, senSeq, btn);
      }
    }, () => {
      if (openSeq !== CFG.openSeq || senSeq !== SEN.seq || !CFG.dlg || !CFG.dlg.open) return;
      announceCfg(`Could not copy snippet for ${key}`, openSeq, senSeq);
      toast('Could not copy', 'bad', null, CFG.toasts);
      flashCopyBtn(key, 'Failed', openSeq, senSeq, btn);
    });
  }

  function paintConfigDrawer(host, sess) {
    if (!CFG.dlg || !CFG.body) return;
    const prevFocus = CFG.body.contains(document.activeElement) ? document.activeElement.dataset.cfgFocus : null;
    clear(CFG.body);
    syncRefreshButtons();

    if (!sess) {
      CFG.headTitle.textContent = 'Configuration unavailable';
      CFG.headSub.textContent = '';
      const msg = SEN.conn && SEN.conn.error
        ? `Could not refresh connector configuration: ${SEN.conn.error}`
        : 'This session is no longer listed in the latest connector check-in data.';
      CFG.body.append(h('div', { class: 'cfg-callout is-warn', role: 'alert', text: msg }));
      if (!CFG.dlg.contains(document.activeElement)) CFG.closeBtn.focus();
      return;
    }

    const hc = sess.host_config || { state: 'unreported' };
    const [stTone, stLabel] = CFG_STATE_PILL[hc.state] || CFG_STATE_PILL.unreported;
    CFG.headTitle.textContent = sess.display_name || sess.handle || 'Session configuration';
    CFG.headSub.textContent = [
      sess.handle ? '@' + sess.handle : null,
      hostLabel(host),
      sess.online ? 'Online' : 'Offline',
    ].filter(Boolean).join(' \u00b7 ');

    const chips = h('div', { class: 'cfg-chips' },
      h('span', { class: 'pill ' + stTone, text: stLabel }),
      host && host.config_disagreement ? h('span', { class: 'pill warn', text: 'Host config mismatch' }) : null);
    const metaKids = [chips];
    if (hc.changed_since_load) {
      metaKids.push(h('div', { class: 'cfg-callout is-warn', role: 'note',
        text: 'host.json changed on disk since this session loaded it. Restart Legatus on the host to apply changes.' }));
    }
    if (hc.state === 'unreported') {
      metaKids.push(h('div', { class: 'cfg-callout', role: 'note',
        text: 'No host.json snapshot has been reported by this connector instance yet.' }));
    } else if (hc.state === 'invalid') {
      const reason = hc.invalid_reason || 'bad_format';
      const detail = INVALID_REASON_TEXT[reason] || INVALID_REASON_TEXT.bad_format;
      metaKids.push(h('div', { class: 'cfg-callout is-bad', role: 'alert',
        text: `Invalid configuration snapshot (${reason}). ${detail}` }));
    }
    metaKids.push(cfgKv([
      ['Loaded at', h('span', { class: 'tnum', text: fmtTime(hc.loaded_at) })],
      ['Reported at', h('span', { class: 'tnum', text: fmtTime(hc.reported_at) })],
      ['Changed since load', h('span', { text: fmtBool(Boolean(hc.changed_since_load)) })],
      ['Snapshot fingerprint', h('code', { class: 'tnum', text: hc.fingerprint || '\u2014' })],
      ['Host fingerprint', h('code', { class: 'tnum', text: hc.host_fingerprint || '\u2014' })],
      ...(hc.snapshot ? [['Format version', h('span', { class: 'tnum', text: fmtVal(hc.snapshot.format_version) })]] : []),
    ]));
    CFG.body.append(cfgSection('Status & metadata', ...metaKids));

    const snap = hc.snapshot;
    if (snap) {
      const eff = snap.effective_permissions || {};
      const effGrid = h('div', { class: 'cfg-eff-grid' });
      for (const [key, label] of [['owner', 'Owner'], ['agent', 'Agent'], ['system', 'System'], ['guest', 'Guest']]) {
        const val = eff[key] || 'unknown';
        effGrid.append(h('div', { class: 'cfg-eff-card' },
          h('span', { class: 'muted cfg-eff-label', text: label }),
          h('span', { class: 'pill ' + (PERM_TONE[val] || ''), text: val })));
      }
      CFG.body.append(cfgSection('Effective permissions', effGrid));

      const pols = snap.policies || {};
      const polList = h('div', { class: 'cfg-policy-list' });
      for (const [key, label, hostOnly] of POLICY_DEFS) {
        const entry = pols[key] || { value: null, source: 'default' };
        const snippet = policySnippet(key, entry, sess);
        const srcTone = SOURCE_TONE[entry.source] || '';
        polList.append(h('div', { class: 'cfg-policy-row', 'data-policy-key': key },
          h('div', { class: 'cfg-policy-info' },
            h('div', { class: 'cfg-policy-head' },
              h('b', { text: label }),
              h('code', { class: 'cfg-policy-key', text: key }),
              hostOnly ? h('span', { class: 'pill info', text: 'Host-level only' }) : null),
            h('div', { class: 'cfg-policy-meta' },
              h('span', { class: 'cfg-policy-val tnum', text: fmtPolicyValue(entry.value) }),
              h('span', { class: 'pill ' + srcTone, text: 'Source: ' + (entry.source || 'default') }))),
          snippet ? h('button', {
            type: 'button',
            class: 'ghost ctl-face cfg-copy-btn',
            'data-copy-key': key,
            'data-copy-scope': snippet.scope,
            'data-cfg-focus': 'copy-' + key,
            'aria-label': `Copy ${snippet.scopeLabel} JSON for ${key}`,
            text: 'Copy',
            onclick: (ev) => copyPolicySnippet(key, snippet, ev.currentTarget),
          }) : null));
      }
      CFG.body.append(cfgSection('Configured policies & provenance',
        h('p', { class: 'muted cfg-note',
          text: 'Copy produces a local host.json snippet matching each key\u2019s hierarchy. guest_policy is host-level only.' }),
        polList));

      const gi = snap.guest_isolation || {};
      const giKids = [];
      if (gi.guest_quarantined) {
        giKids.push(h('div', { class: 'cfg-callout is-bad', role: 'alert',
          text: 'Guest lane quarantined on this session after a tool or policy violation check. Reconnect after verifying isolation.' }));
      }
      giKids.push(cfgKv([
        ['Guest turns', h('span', { text: fmtBool(gi.guest_turns) })],
        ['Guest tool mode', h('code', { text: fmtVal(gi.guest_tool_mode) })],
        ['Guest backend', h('code', { text: fmtVal(gi.guest_backend) })],
        ['Guest widget actions', h('span', { text: fmtBool(gi.guest_widget_actions) })],
        ['Guest quarantined', h('span', { class: 'pill ' + (gi.guest_quarantined ? 'bad' : 'ok'),
          text: gi.guest_quarantined ? 'Quarantined' : 'Clear' })],
        ['Enforces read permission', h('span', { text: fmtBool(gi.enforces_read_permission) })],
      ]));
      CFG.body.append(cfgSection('Guest isolation', ...giKids));

      const rt = snap.runtime || {};
      const op = snap.operations || {};
      CFG.body.append(cfgSection('Runtime & operations', cfgKv([
        ['Provider', h('code', { text: fmtVal(rt.provider) })],
        ['Provider kind', h('code', { text: fmtVal(rt.provider_kind) })],
        ['Command basename', h('code', { text: fmtVal(rt.command_basename) })],
        ['CLI version', h('code', { class: 'tnum', text: fmtVal(rt.cli_version) })],
        ['Model', h('code', { text: fmtVal(rt.model) })],
        ['Effort', h('span', { text: fmtVal(rt.effort) })],
        ['Attached', h('span', { text: fmtBool(rt.attached) })],
        ['Auto-upgrade enabled', h('span', { text: fmtBool(op.auto_upgrade_enabled) })],
        ['Restart mode', h('code', { text: fmtVal(op.restart_mode) })],
        ['Max turn seconds', h('span', { class: 'tnum', text: fmtSeconds(op.max_turn_seconds) })],
        ['Request timeout', h('span', { class: 'tnum', text: fmtSeconds(op.request_timeout_seconds) })],
        ['Auto-compact %', h('span', { class: 'tnum', text: op.auto_compact_pct == null ? '\u2014' : op.auto_compact_pct + '%' })],
        ['Guardrails enabled', h('span', { text: fmtBool(op.guardrail_enabled) })],
      ])));

      const ws = snap.workspace || {};
      CFG.body.append(cfgSection('Workspace guardrails',
        h('p', { class: 'muted cfg-note',
          text: 'Only booleans and directory counts are reported; workspace paths, secrets, env, and argv stay on the host.' }),
        cfgKv([
          ['Configured', h('span', { text: fmtBool(ws.configured) })],
          ['Shared workspace', h('span', { text: fmtBool(ws.shared) })],
          ['Protected dirs count', h('span', { class: 'tnum', text: fmtVal(ws.protected_dirs_count) })],
          ['Allowed read roots count', h('span', { class: 'tnum', text: fmtVal(ws.allowed_read_roots_count) })],
        ])));
    }

    if (prevFocus) {
      const target = CFG.body.querySelector(`[data-cfg-focus="${CSS.escape(prevFocus)}"]`);
      if (target) { target.focus({ preventScroll: true }); return; }
    }
    if (!CFG.dlg.contains(document.activeElement)) CFG.closeBtn.focus();
  }

  function syncOpenConfigDrawer() {
    if (!CFG.dlg || !CFG.dlg.open || CFG.sessionId == null) return;
    const found = findConnectorSession(CFG.sessionId);
    paintConfigDrawer(found ? found.host : null, found ? found.sess : null);
    syncConfigTriggers();
  }

  function openConfigDrawer(host, sess, trigger) {
    if (isGuest() || !sess) return;
    const dlg = ensureConfigDialog();
    CFG.openSeq++;
    endCfgDrag(null);
    CFG.suppressUntil = 0;
    CFG.skipFocusOnClose = false;
    clearCfgTransient();
    CFG.sessionId = sess.id;
    CFG.hostKey = (host && host.host) || '';
    CFG.trigger = trigger || null;
    CFG.focusKey = (trigger && trigger.dataset.focus) || ('conn-cfg-' + sess.id);
    if (!dlg.open) dlg.showModal();
    applyCfgWidth(CFG.width != null ? CFG.width : readCfgWidth(), false);
    paintConfigDrawer(host, sess);
    syncConfigTriggers();
    CFG.closeBtn.focus({ preventScroll: true });
  }

  function hostSummary(host) {
    if (host && host.host_summary) return host.host_summary;
    const sessions = (host && host.sessions) || [];
    const online = sessions.filter((s) => s.online);
    const byState = (st) => sessions.filter((s) => (s.host_config || { state: 'unreported' }).state === st).length;
    const cur = byState('current'), stale = byState('stale'), off = byState('offline'), inv = byState('invalid'), unrep = byState('unreported');
    const relCounts = {};
    for (const s of sessions) {
      const tag = (s.release && (s.release.tag || (s.release.legatus_tree || '').slice(0, 8))) || 'unreported';
      relCounts[tag] = (relCounts[tag] || 0) + 1;
    }
    const fps = [...new Set(online.filter((s) => s.host_config && (s.host_config.state === 'current' || s.host_config.state === 'stale') && s.host_config.host_fingerprint)
      .map((s) => s.host_config.host_fingerprint))];
    const checkins = sessions.map((s) => s.last_checkin_at).filter((v) => v != null);
    const reps = sessions.map((s) => s.host_config && s.host_config.reported_at).filter((v) => v != null);
    return {
      agents_total: sessions.length,
      agents_online: online.length,
      reporting_count: cur + stale + off,
      current_count: cur,
      stale_count: stale,
      invalid_count: inv,
      unreported_count: unrep,
      offline_count: off,
      override_count: sessions.filter((s) => s.host_config && s.host_config.snapshot &&
        Object.values(s.host_config.snapshot.policies || {}).some((e) => e && e.source === 'session')).length,
      quarantine_count: sessions.filter((s) => s.host_config && s.host_config.snapshot &&
        s.host_config.snapshot.guest_isolation && s.host_config.snapshot.guest_isolation.guest_quarantined === true).length,
      capable_count: sessions.filter((s) => s.host_config_capable === true).length,
      needs_attention: Boolean(host && (host.state === 'floor' || host.state === 'behind' || host.state === 'unreported' ||
        host.config_disagreement || stale > 0 || inv > 0 || unrep > 0 || online.length < sessions.length)),
      release_counts: relCounts,
      missing_required: [...new Set(sessions.flatMap((s) => s.missing_required || []))],
      missing_recommended: [...new Set(sessions.flatMap((s) => s.missing_recommended || []))],
      latest_checkin_at: checkins.length ? Math.max(...checkins) : null,
      latest_reported_at: reps.length ? Math.max(...reps) : null,
      host_fingerprint: !host.config_disagreement && fps.length === 1 ? fps[0] : null,
      config_disagreement: Boolean(host && host.config_disagreement),
      shared: null,
    };
  }

  function hostKeyOf(host) {
    return (host && host.host) || '';
  }

  function hasLegacyUnreported(host) {
    return (host.sessions || []).some((s) => {
      const st = (s.host_config || { state: 'unreported' }).state;
      return st === 'unreported' && s.host_config_capable !== true;
    });
  }

  function hasCapableUnreported(host) {
    return (host.sessions || []).some((s) => {
      const st = (s.host_config || { state: 'unreported' }).state;
      return st === 'unreported' && s.host_config_capable === true;
    });
  }

  function buildSharedStrip(host, hs) {
    if (host.config_disagreement || hs.config_disagreement) {
      const fps = [...new Set((host.sessions || [])
        .filter((s) => s.online && s.host_config && (s.host_config.state === 'current' || s.host_config.state === 'stale') && s.host_config.host_fingerprint)
        .map((s) => s.host_config.host_fingerprint))];
      const detail = fps.length ? ` (${fps.join(', ')})` : '';
      return h('div', { class: 'conn-shared-notice is-mismatch', role: 'note' },
        h('span', { text: `Host config mismatch across ${fps.length || 'multiple'} online fingerprints${detail} \u2014 shared host settings suppressed.` }));
    }
    if (!hs.shared) {
      let msg;
      if (hs.agents_online === 0 && hs.offline_count > 0) {
        msg = 'All sessions offline \u2014 shared host settings pause until an online session checks in. Last known snapshots remain viewable in Agent control.';
      } else if (hs.invalid_count > 0 && hs.reporting_count === 0) {
        msg = `Invalid configuration snapshot reported (${plural(hs.invalid_count, 'session')}). Inspect individual sessions in Agent control.`;
      } else if (hasLegacyUnreported(host) && hs.reporting_count === 0) {
        msg = 'Runs an older Legatus release predating host_config_v1 reporting. Upgrade and restart Legatus to inspect shared host settings.';
      } else if (hasCapableUnreported(host)) {
        msg = 'Reporting-capable Legatus (host_config_v1) has not sent a configuration snapshot yet.';
      } else {
        msg = 'No online session has reported host configuration yet.';
      }
      return h('div', { class: 'conn-shared-notice', role: 'note' }, h('span', { text: msg }));
    }
    const sh = hs.shared;
    const cell = (label, value, kind) => {
      let valNode;
      if (kind === 'fp') {
        valNode = value ? h('code', { class: 'conn-kv-val conn-kv-mono tnum', text: value })
          : h('span', { class: 'conn-kv-val is-unavail', text: '\u2014' });
      } else if (value === null || value === undefined) {
        valNode = h('span', { class: 'conn-kv-val is-unavail', text: 'Host default unavailable' });
      } else if (kind === 'bool') {
        valNode = h('span', { class: 'conn-kv-val', text: value ? 'Enabled' : 'Disabled' });
      } else {
        valNode = h('span', { class: 'conn-kv-val', text: String(value) });
      }
      return h('div', { class: 'conn-kv-cell' }, h('span', { class: 'conn-kv-k', text: label }), valNode);
    };
    return h('div', { class: 'conn-kv-strip' },
      cell('Permission', sh.permission_policy, 'text'),
      cell('Teammate', sh.teammate_policy, 'text'),
      cell('Guest', sh.guest_policy, 'text'),
      cell('Auto-upgrade', sh.auto_upgrade_enabled, 'bool'),
      cell('Restart', sh.restart_mode, 'text'),
      cell('Host config', hs.host_fingerprint, 'fp'));
  }

  function buildExceptionPills(host, hs) {
    const strip = h('div', { class: 'conn-exc-strip' });
    if (host.config_disagreement || hs.config_disagreement) {
      strip.append(h('span', { class: 'pill bad conn-mismatch', text: 'Host config mismatch' }));
    }
    if (hs.unreported_count > 0) {
      if (hasLegacyUnreported(host) && hs.reporting_count === 0 && !hasCapableUnreported(host)) {
        strip.append(h('span', { class: 'pill', text: 'Pre-reporting release' }));
      } else if (hasCapableUnreported(host)) {
        strip.append(h('span', { class: 'pill warn tnum', text: `${hs.unreported_count} awaiting snapshot` }));
      } else {
        strip.append(h('span', { class: 'pill tnum', text: `${hs.unreported_count} unreported` }));
      }
    }
    if (hs.override_count > 0) {
      strip.append(h('span', { class: 'pill info tnum', text: plural(hs.override_count, 'override') }));
    }
    if (hs.stale_count > 0) {
      strip.append(h('span', { class: 'pill warn tnum', text: `${hs.stale_count} needs restart` }));
    }
    if (hs.invalid_count > 0) {
      strip.append(h('span', { class: 'pill bad tnum', text: `${hs.invalid_count} invalid` }));
    }
    if (hs.quarantine_count > 0) {
      strip.append(h('span', { class: 'pill bad tnum', text: `${hs.quarantine_count} guest quarantine` }));
    }
    const offSessions = hs.agents_total - hs.agents_online;
    if (offSessions > 0) {
      strip.append(h('span', { class: 'pill tnum', text: `${offSessions} offline` }));
    }
    if (!strip.childNodes.length) {
      strip.append(h('span', { class: 'pill ok', text: 'All sessions aligned' }));
    }
    return strip;
  }

  function buildServiceDetails(host, hs, d) {
    const relEntries = Object.entries(hs.release_counts || {});
    const relText = relEntries.length
      ? relEntries.map(([tag, n]) => `${tag === 'unreported' ? 'version not reported' : tag} (\u00d7${n})`).join(', ')
      : '\u2014';
    const missing = [...new Set([...(hs.missing_required || []), ...(hs.missing_recommended || [])])];
    const capText = `host_config_v1: ${hs.capable_count}/${hs.agents_total}` +
      (missing.length ? ` \u00b7 missing: ${missing.join(', ')}` : '');
    const items = [
      ['Releases', h('span', { class: 'tnum', text: relText })],
      ['Capabilities', h('span', { class: 'tnum', text: capText })],
      ['Latest check-in', h('span', { class: 'tnum', text: fmtTime(hs.latest_checkin_at) })],
      ['Latest snapshot', h('span', { class: 'tnum', text: fmtTime(hs.latest_reported_at) })],
      ['Session overrides', h('span', { class: 'tnum', text: hs.override_count ? `${hs.override_count} of ${hs.reporting_count} reporting` : 'None' })],
    ];
    if (hs.shared) {
      const sh = hs.shared;
      if (sh.max_turn_seconds != null) items.push(['Max turn', h('span', { class: 'tnum', text: fmtSeconds(sh.max_turn_seconds) })]);
      if (sh.guardrail_enabled != null) items.push(['Guardrails', h('span', { text: fmtBool(sh.guardrail_enabled) })]);
      if (sh.full_access_senders != null) items.push(['Full-access senders', h('span', { text: fmtPolicyValue(sh.full_access_senders) })]);
      if (sh.watchdog_silence != null) items.push(['Silence watchdog', h('span', { text: fmtBool(sh.watchdog_silence) })]);
      if (sh.workspaces_count != null) items.push(['Workspaces', h('span', { class: 'tnum', text: String(sh.workspaces_count) })]);
    }
    const kids = [cfgKv(items)];
    if (d && d.update_command && host.state !== 'current' && host.state !== 'unknown') {
      kids.push(h('div', { class: 'conn-svc-actions' },
        h('button', {
          type: 'button',
          class: 'ghost ctl-face conn-svc-copy',
          text: 'Copy update command',
          onclick: () => copyText(d.update_command).then(() => toast('Update command copied'), () => toast('Could not copy', 'bad')),
        })));
    }
    return h('div', { class: 'conn-svc-details' }, ...kids);
  }

  function paintConnectors(box) {
    const drawerOpen = Boolean(CFG.dlg && CFG.dlg.open);
    const activeEl = document.activeElement;
    const hadFocusInBox = !drawerOpen && Boolean(activeEl && box.contains(activeEl));
    const activeFocusKey = hadFocusInBox && activeEl.dataset ? activeEl.dataset.focus : null;
    const activePagerDir = hadFocusInBox && activeEl.dataset ? activeEl.dataset.pagerDir : null;
    const finish = () => {
      syncOpenConfigDrawer();
      syncConfigTriggers();
      if (hadFocusInBox && !(CFG.dlg && CFG.dlg.open)) {
        if (activePagerDir) {
          focusListPager(box.querySelector('#connectors-pager'), activePagerDir, liveControl(box));
        } else {
          const target = (activeFocusKey ? box.querySelector(`[data-focus="${CSS.escape(activeFocusKey)}"]`) : null)
            || box.querySelector('[data-focus="conn-refresh"]');
          if (target) target.focus({ preventScroll: true });
        }
      }
    };
    clear(box);
    const d = SEN.conn;
    const refreshBtn = h('button', {
      type: 'button',
      class: 'ghost ctl-face conn-refresh' + (SEN.busy ? ' is-busy' : ''),
      'data-focus': 'conn-refresh',
      'aria-disabled': String(SEN.busy),
      text: SEN.busy ? 'Refreshing\u2026' : 'Refresh',
      onclick: () => { if (!SEN.busy) refreshSenate(true); },
    });
    const m = d && !d.error ? d.manifest : null;
    const topText = !d ? 'Loading connectors\u2026'
      : d.error ? d.error
      : `Approved release: ${m.target_tag} (protocol ${m.min_protocol}). ` +
        (m.recommended_capabilities.length ? `Recommended: ${m.recommended_capabilities.join(', ')}.` : '');

    const summaries = (d && !d.error && Array.isArray(d.hosts)) ? d.hosts.map((host) => [host, hostSummary(host)]) : [];
    const attentionCount = summaries.filter(([, hs]) => hs.needs_attention).length;
    const attBtn = summaries.length ? h('button', {
      type: 'button',
      class: 'ghost ctl-face conn-att-toggle' + (SEN.connAttention ? ' is-active' : ''),
      'data-focus': 'conn-att-toggle',
      'aria-pressed': String(SEN.connAttention),
      text: attentionCount ? `Needs attention (${attentionCount})` : 'Needs attention',
      onclick: () => { SEN.connAttention = !SEN.connAttention; SEN.connPage = 1; paintConnectors(box); },
    }) : null;

    box.append(h('div', { class: 'conn-toolbar' },
      h('p', { class: (d && d.error ? 'error' : 'muted') + ' sp-note', text: topText }),
      h('div', { class: 'conn-toolbar-actions' }, attBtn, refreshBtn)));
    if (!d || d.error) { finish(); return; }
    if (!d.hosts.length) {
      box.append(h('p', { class: 'muted', text: 'No Legatus host has checked in yet.' }));
      finish();
      return;
    }

    // Fleet KPI strip across all hosts
    const totAgents = summaries.reduce((n, [, hs]) => n + hs.agents_total, 0);
    const totOnline = summaries.reduce((n, [, hs]) => n + hs.agents_online, 0);
    const totReporting = summaries.reduce((n, [, hs]) => n + hs.reporting_count, 0);
    const totOverrides = summaries.reduce((n, [, hs]) => n + hs.override_count, 0);
    const kpi = (label, val, cls) => h('span', { class: 'conn-kpi' },
      h('span', { class: 'muted', text: label }),
      h('b', { class: 'tnum' + (cls ? ' ' + cls : ''), text: val }));
    box.append(h('div', { class: 'conn-kpi-strip', role: 'region', 'aria-label': 'Fleet summary' },
      kpi('Hosts', String(d.hosts.length)),
      kpi('Online', `${totOnline}/${totAgents}`),
      kpi('Reporting config', String(totReporting)),
      kpi('Overrides', String(totOverrides)),
      kpi('Needs attention', String(attentionCount), attentionCount ? 'warn-text' : '')));

    // Single concise pre-reporting / release-upgrade banner (replaces walls of unreported rows)
    const preUpgradeHosts = summaries.filter(([host]) => hasLegacyUnreported(host));
    const needUpdateHosts = summaries.filter(([host]) => host.state !== 'current' && host.state !== 'unknown');
    if (preUpgradeHosts.length || needUpdateHosts.length) {
      let banText;
      if (preUpgradeHosts.length === d.hosts.length && totReporting === 0) {
        banText = `All ${plural(d.hosts.length, 'host')} predate host_config_v1 configuration reporting. Upgrade and restart Legatus from a repository checkout (replace <checkout> with that path) to populate shared host policies.`;
      } else if (preUpgradeHosts.length) {
        banText = `${preUpgradeHosts.length} of ${plural(d.hosts.length, 'host')} include sessions predating host_config_v1 configuration reporting. Upgrade and restart Legatus from a repository checkout (replace <checkout> with that path).`;
      } else {
        banText = `${plural(needUpdateHosts.length, 'host')} can update to ${m.target_tag}. Run from a checkout of this server\u2019s repository; replace <checkout> with that path.`;
      }
      box.append(h('div', { class: 'code-card conn-cmd conn-pre-banner', role: 'note' },
        h('span', { class: 'muted', text: banText }),
        h('div', { class: 'conn-cmd-row' },
          h('code', { text: d.update_command }),
          h('button', {
            type: 'button',
            class: 'ghost ctl-face conn-cmd-copy',
            'data-focus': 'conn-cmd-copy',
            text: 'Copy update cmd',
            onclick: () => copyText(d.update_command).then(() => toast('Update command copied'), () => toast('Could not copy', 'bad')),
          }))));
    }

    const filtered = SEN.connAttention ? summaries.filter(([, hs]) => hs.needs_attention) : summaries;
    if (!filtered.length) {
      SEN.connPage = 1;
      box.append(h('div', { class: 'conn-empty' },
        h('span', { class: 'muted', text: 'No hosts currently need attention.' }),
        h('button', {
          type: 'button',
          class: 'ghost ctl-face',
          'data-focus': 'conn-show-all',
          text: 'Show all hosts',
          onclick: () => { SEN.connAttention = false; SEN.connPage = 1; paintConnectors(box); },
        })));
      finish();
      return;
    }

    const paged = B.paginate(filtered, SEN.connPage || 1, B.LIST_PAGE_SIZE);
    SEN.connPage = paged.page;

    const grid = h('div', { class: 'conn-cards-grid' });
    for (const [host, hs] of paged.items) {
      const hKey = hostKeyOf(host);
      const [tone, label] = STATE_PILL[host.state] || STATE_PILL.unknown;
      const relKeys = Object.keys(hs.release_counts || {});
      const relSummary = relKeys.length > 1
        ? `Mixed \u00b7 ${relKeys.length} releases`
        : (relKeys[0] === 'unreported' ? 'version not reported' : (relKeys[0] || 'version not reported'));
      const relTip = relKeys.length > 1
        ? Object.entries(hs.release_counts).map(([k, n]) => `${k === 'unreported' ? 'version not reported' : k} (\u00d7${n})`).join(', ')
        : null;
      const notes = [];
      if (host.sessions.some((s) => s.state === 'unreported')) notes.push(`Version not reported: a release before ${m.target_tag}, or a source checkout`);
      const missing = host.state === 'floor' ? hs.missing_required : hs.missing_recommended;
      if (missing.length && host.state !== 'current') notes.push(`Missing ${missing.join(', ')}` + (missing.includes('usage_ledger') ? ': API spend is not reported' : ''));
      const sevCls = (host.config_disagreement || hs.invalid_count > 0 || host.state === 'floor') ? ' has-bad'
        : (host.state === 'behind' || host.state === 'unreported' || hs.stale_count > 0 || hs.quarantine_count > 0) ? ' has-warn' : '';
      const dotCls = (host.config_disagreement || hs.invalid_count > 0 || host.state === 'floor') ? 'bad'
        : (host.state === 'behind' || host.state === 'unreported' || hs.stale_count > 0 || hs.quarantine_count > 0) ? 'warn'
        : hs.agents_online > 0 ? 'ok' : '';
      const expanded = SEN.expandedHosts.has(hKey);

      const card = h('article', { class: 'conn-host conn-card' + sevCls, 'data-host': hKey },
        h('div', { class: 'conn-row conn-card-top', 'data-state': host.state },
          h('div', { class: 'conn-card-id' },
            h('div', { class: 'conn-card-name-row' },
              h('span', { class: 'conn-sdot ' + dotCls, 'aria-hidden': 'true' }),
              h('b', { class: 'conn-card-name clip', text: hostLabel(host) }),
              h('span', { class: 'pill ' + tone, text: label })),
            h('span', { class: 'tnum muted conn-tag', text: relSummary, 'data-tip': relTip })),
          h('div', { class: 'conn-card-meta tnum' },
            h('b', { text: `${hs.agents_online}/${hs.agents_total} online \u00b7 ${hs.reporting_count} reporting` }),
            h('span', { class: 'muted', text: hs.latest_checkin_at != null ? `Check-in ${fmtTime(hs.latest_checkin_at)}` : 'No check-in' })),
          notes.length ? h('span', { class: 'muted conn-note', text: notes.join(' \u00b7 ') }) : null),
        buildSharedStrip(host, hs),
        buildExceptionPills(host, hs),
        expanded ? buildServiceDetails(host, hs, d) : null,
        h('div', { class: 'conn-card-foot' },
          h('button', {
            type: 'button',
            class: 'ghost ctl-face conn-details-btn',
            'data-focus': 'conn-det-' + hKey,
            'aria-expanded': String(expanded),
            text: (expanded ? '\u25be ' : '\u25b8 ') + 'Service details',
            onclick: () => {
              if (SEN.expandedHosts.has(hKey)) SEN.expandedHosts.delete(hKey);
              else SEN.expandedHosts.add(hKey);
              paintConnectors(box);
            },
          }),
          h('button', {
            type: 'button',
            class: 'primary ctl-face conn-view-btn',
            'data-view-host': hKey,
            'data-focus': 'conn-view-' + hKey,
            text: `View ${plural(hs.agents_total, 'agent')} \u2192`,
            onclick: () => {
              root.LyraSenate?.filterControlByHost?.(hKey ? 'host:' + hKey : 'type:unknown', hostLabel(host), SEN.connPage);
            },
          })));
      grid.append(card);
    }
    box.append(grid);

    const pagerSlot = h('div', { id: 'connectors-pager', class: 'section-pager', hidden: paged.pages <= 1 });
    if (paged.pages > 1) {
      pagerSlot.append(listPagerFor(paged.page, paged.pages, filtered.length, B.LIST_PAGE_SIZE, 'Connector host pages',
        (p, dir) => {
          SEN.connPage = p;
          paintConnectors(box);
          focusListPager(box.querySelector('#connectors-pager'), dir, liveControl(box));
        }));
    }
    box.append(pagerSlot);
    finish();
  }

  function poolStatus(pool, month) {
    const m = month || pool.month;
    if (m && m.cap_nanos && m.over_cap) return ['bad', 'Over cap'];
    if (m && m.cap_nanos && m.warning) return ['warn', 'Near cap'];
    const t = SEN.spend && SEN.spend.month && SEN.spend.month.get(pool.id);
    if (t && t.reconciliation && !t.reconciliation.superseded_by) return ['ok', 'Reconciled to ' + day(t.reconciliation.period_end)];
    if (t && t.unpriced_turns) return ['warn', 'Unpriced model'];
    if (t && t.missing_turns) return ['warn', 'Usage missing'];
    return null;
  }

  function paintSpend(box) {
    const drawerOpen = Boolean((SP.dlg && SP.dlg.open) || (CFG.dlg && CFG.dlg.open));
    const ae = document.activeElement;
    let focusToken = null;
    if (!drawerOpen && ae && box.contains(ae)) {
      if (ae.dataset && ae.dataset.pagerDir) {
        focusToken = { kind: 'pager', dir: ae.dataset.pagerDir };
      } else {
        const row = ae.closest('.spend-row');
        const pid = row && row.dataset ? row.dataset.poolId : null;
        if (pid) {
          if (ae.classList.contains('spend-seats-chip') || ae.tagName === 'SUMMARY') {
            focusToken = { kind: 'pool', poolId: pid, actionKind: 'seats' };
          } else if (ae.tagName === 'BUTTON') {
            focusToken = { kind: 'pool', poolId: pid, actionKind: 'sheet' };
          }
        }
      }
    }
    const restoreSpendFocus = () => {
      if (!focusToken || (SP.dlg && SP.dlg.open) || (CFG.dlg && CFG.dlg.open)) return;
      if (focusToken.kind === 'pager') {
        focusListPager(box.querySelector('#api-spend-pager'), focusToken.dir, liveControl(box) || $('api-spend-title'));
        return;
      }
      const row = box.querySelector(`.spend-row[data-pool-id="${CSS.escape(focusToken.poolId)}"]`);
      let target = null;
      if (row) {
        target = focusToken.actionKind === 'seats'
          ? row.querySelector('summary.spend-seats-chip')
          : row.querySelector(':scope > button');
      }
      const finalTarget = (target && target.isConnected && !target.disabled)
        ? target : (liveControl(box) || $('api-spend-title'));
      if (finalTarget) finalTarget.focus({ preventScroll: true });
    };
    // Snapshot live details.open before clear(box) so synchronous clicks/Enter presses
    // whose async Chromium toggle task has not fired yet are never reverted on repaint.
    for (const det of box.querySelectorAll('.spend-row[data-pool-id] details.spend-seats-pop')) {
      const row = det.closest('.spend-row');
      const pid = row && row.dataset ? row.dataset.poolId : null;
      if (!pid) continue;
      if (det.open) SEN.expandedSpendPools.add(pid);
      else SEN.expandedSpendPools.delete(pid);
    }
    clear(box);
    const pools = apiPools();
    if (!pools.length) {
      SEN.spendPage = 1;
      box.append(h('p', { class: 'muted', text: 'No seat is billed by API key yet. A Legatus seat with billing_mode: api joins its key’s pool.' }));
      restoreSpendFocus();
      return;
    }
    const d = SEN.spend;
    if (d && d.error) box.append(h('p', { class: 'error', text: d.error }));
    const paged = B.paginate(pools, SEN.spendPage || 1, B.LIST_PAGE_SIZE);
    SEN.spendPage = paged.page;
    const list = h('div', { class: 'list' });
    for (const pool of paged.items) {
      const cell = (period, label) => {
        const e = d && d[period] && d[period].get(pool.id);
        const gaps = e ? [e.missing_turns && `${e.missing_turns} missing`, e.unpriced_turns && `${e.unpriced_turns} unpriced`].filter(Boolean) : [];
        const text = !d ? ['…'] : !d[period] ? ['\u2014'] : e ? amounts(e, pool.currency) : [zero(pool.currency || 'USD')];
        return h('span', { class: 'spend-cell' }, lines(text),
          h('small', { class: 'muted', text: label }),
          gaps.length ? h('small', { class: 'warn-text spend-gap', 'data-tip': warnings(e).join(' · '), text: gaps.join(' · ') }) : null);
      };
      const st = poolStatus(pool, d && d.month && d.month.get(pool.id) && d.month.get(pool.id).month);
      const seats = (S.board.agents || []).filter((a) => a.pool && a.pool.id === pool.id).map((a) => a.display_name);
      const pidKey = String(pool.id);
      let seatsNode;
      if (seats.length) {
        const det = h('details', { class: 'spend-seats-pop', open: SEN.expandedSpendPools.has(pidKey) },
          h('summary', {
            class: 'spend-seats-chip ctl-face is-compact tnum',
            'data-tip': seats.join(', '),
            'aria-label': `${plural(seats.length, 'seat')}: ${seats.join(', ')}`,
            text: plural(seats.length, 'seat'),
          }),
          h('div', { class: 'spend-seats-list muted', text: seats.join(', ') }));
        det.addEventListener('toggle', () => {
          if (!det.isConnected || !box.contains(det)) return;
          if (det.open) SEN.expandedSpendPools.add(pidKey);
          else SEN.expandedSpendPools.delete(pidKey);
        });
        seatsNode = det;
      } else {
        SEN.expandedSpendPools.delete(pidKey);
        seatsNode = h('span', { class: 'spend-seats-chip is-empty tnum', text: '0 seats' });
      }
      list.append(h('div', { class: 'list-row spend-row', 'data-pool-id': pool.id },
        h('span', { class: 'grow spend-who' },
          h('span', { class: 'spend-title' }, prov(pool.provider, 16), ' ', h('b', { text: pool.name || pool.label })),
          ' ', seatsNode),
        cell('today', 'Today'), cell('7d', '7 days'), cell('30d', '30 days'), cell('month', 'Month'),
        st ? h('span', { class: 'pill ' + st[0], text: st[1] }) : null,
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Spend sheet', 'aria-label': `Open the ${pool.name || pool.label} spend sheet`,
          'data-focus': 'spend-pool-' + pool.id,
          onclick: (ev) => open({ pool: pool.id }, ev.currentTarget) })));
    }
    box.append(list);
    const pagerSlot = h('div', { id: 'api-spend-pager', class: 'section-pager', hidden: paged.pages <= 1 });
    if (paged.pages > 1) {
      pagerSlot.append(listPagerFor(paged.page, paged.pages, pools.length, B.LIST_PAGE_SIZE, 'API spend pool pages',
        (p, dir) => {
          SEN.spendPage = p;
          paintSpend(box);
          focusListPager(box.querySelector('#api-spend-pager'), dir, liveControl(box));
        }));
    }
    box.append(pagerSlot);
    // Every currency apart: there is no exchange rate, so nothing adds up across them. What a total cannot count
    // (turns without usage, unpriced turns) stays next to it. Every API-key pool, on any page; no subscription seats.
    const foot = d && d.monthAll ? (d.monthAll.api_totals || d.monthAll) : null;
    const all = foot ? groups(foot).filter((g) => g.priced_rows).map((g) => g.amount_text) : [];
    const gaps = foot ? warnings(foot) : [];
    if (all.length || gaps.length) {
      box.append(h('p', { class: 'muted spend-foot' }, `This month, all API usage: ${all.join(' · ') || 'nothing priced'}.`,
        gaps.length ? h('span', { class: 'warn-text', text: ` Not counted: ${gaps.join(', ')}.` }) : null,
        all.length > 1 ? ' Each currency is kept apart; nothing is converted.' : null));
    }
    restoreSpendFocus();
  }

  async function refreshSenate(force) {
    if (SEN.busy) return;
    const now = Date.now();
    const wantConn = force || now - SEN.connAt > TTL, wantSpend = (force || now - SEN.spendAt > TTL) && apiPools().length;
    if (!wantConn && !wantSpend) return;
    const seq = SEN.seq;
    let updated = false;
    let connUpdated = false;
    SEN.busy = true;
    syncRefreshButtons();
    try {
      await Promise.all([
        wantConn && api('GET', '/api/v1/admin/connectors').then((d) => {
          if (seq !== SEN.seq) return;
          SEN.conn = d;
          SEN.connAt = Date.now();
          updated = true;
          connUpdated = true;
        }, (err) => {
          if (seq !== SEN.seq || (err && err.name === 'AbortError')) return;
          SEN.conn = { error: errText(err) };
          SEN.connAt = Date.now();
          updated = true;
          connUpdated = true;
        }),
        wantSpend && Promise.all([...['today', '7d', '30d', 'month'].map((p) => api('GET', '/api/v1/billing/usage?period=' + p)
          .catch((err) => (err && err.name === 'AbortError' ? Promise.reject(err) : null))),
          // Prices only supply minor units for empty periods: a failure there never hides the usage.
          Object.keys(CUR).length ? null : api('GET', '/api/v1/billing/prices').then(learn, () => null)])
          .then((all) => {
            if (seq !== SEN.seq) return;
            SEN.spend = { monthAll: all[3] };
            const lost = [];
            all.slice(0, 4).forEach((d, i) => {
              const k = ['today', '7d', '30d', 'month'][i];
              if (d) SEN.spend[k] = new Map(d.pools.map((p) => [p.pool_id, p]));
              else lost.push(['Today', '7 days', '30 days', 'Month'][i]);
            });
            if (lost.length) SEN.spend.error = `Could not load ${lost.join(', ')}; ${lost.length === 1 ? 'that column shows' : 'those columns show'} \u2014.`;
            SEN.spendAt = Date.now();
            updated = true;
          }, (err) => {
            if (seq !== SEN.seq || (err && err.name === 'AbortError')) return;
            SEN.spend = { error: errText(err) };
            SEN.spendAt = Date.now();
            updated = true;
          }),
      ]);
    } finally {
      if (seq === SEN.seq) {
        SEN.busy = false;
        syncRefreshButtons();
      }
    }
    if (seq !== SEN.seq || !updated) return;
    renderSenate(true);
    // Targeted Agent control repaint reusing the 60s SEN.conn cache (no second fetch, no full Senate loop).
    if (connUpdated) root.LyraSenate?.renderControl?.();
  }

  // Called by senate.js renderBody() before it rebuilds the section index, so both sections join it.
  function renderSenate(fromFetch) {
    if (isGuest() || !S.board) return;
    const conn = senateSection('connectors', 'Connectors',
      'Service-level Legatus health and shared host configuration reported by each host. Inspect individual agent configurations in Agent control.',
      'storage-title');
    const spend = senateSection('api-spend', 'API spend',
      'Seats billed by API key, grouped by key, each in its own currency. ~ marks an estimate: runtime-reported cost, else a rate card, ' +
        'else the bundled USD catalog.',
      'pools-title');
    if (conn) paintConnectors(conn);
    if (spend) paintSpend(spend);
    if (!fromFetch) refreshSenate(false);
  }

  function reset() {
    SP.seq++;
    SEN.seq++;
    SEN.busy = false;
    SEN.connPage = 1;
    SEN.connAttention = false;
    SEN.expandedHosts.clear();
    SEN.spendPage = 1;
    SEN.expandedSpendPools.clear();
    if (SP.dlg && SP.dlg.open) SP.dlg.close();
    closeConfigDrawer({ skipFocus: true });
    CFG.sessionId = null;
    CFG.hostKey = null;
    CFG.trigger = null;
    CFG.focusKey = null;
    if (CFG.body) clear(CFG.body);
    if (CFG.headTitle) CFG.headTitle.textContent = '';
    if (CFG.headSub) CFG.headSub.textContent = '';
    clearCfgTransient();
    SP.period = 'today'; SP.task = ''; SP.q = null;
    SEN.conn = SEN.spend = null; SEN.connAt = SEN.spendAt = 0;
    for (const id of ['connectors', 'api-spend']) document.getElementById(id)?.remove();
  }

  root.LyraSpend = {
    open,
    renderSenate,
    refreshSenate,
    reset,
    openConfigDrawer,
    syncConfigTriggers,
    getConnectorsData: () => SEN.conn,
    getConnectorSession: (id) => findConnectorSession(id),
    getConnectorsPage: () => SEN.connPage,
    setConnectorsPage: (p) => {
      SEN.connPage = Math.max(1, Number(p) || 1);
      const body = document.querySelector('#connectors .sp-sen-body');
      if (body) paintConnectors(body);
    },
  };
})(window);
