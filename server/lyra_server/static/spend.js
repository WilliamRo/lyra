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
  const SEN = { conn: null, connAt: 0, spend: null, spendAt: 0, busy: false };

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
      h('button', { type: 'button', class: 'icon-btn sp-close', 'aria-label': 'Close spend details', text: '×',
        onclick: () => SP.dlg.close() }));
  }

  function tabs() {
    const bar = h('div', { class: 'sp-periods', role: 'tablist', 'aria-label': 'Period' });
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
      input, h('button', { type: 'submit', class: 'ghost', text: 'Show' }));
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
    if (st.loading) body.append(h('p', { class: 'muted', text: 'Loading spend…' }));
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
    const submit = h('button', { type: 'submit', text: 'Review switch' });
    const reset = () => { confirm.hidden = true; submit.textContent = 'Review switch'; };
    const f = h('form', { class: 'sp-form', hidden: true },
      field('New currency', currencySelect('currency', '', 'New currency')),
      field('Starts (UTC, empty for now)', h('input', { name: 'from', type: 'datetime-local' })),
      field('Reason', h('input', { name: 'reason', maxlength: '200' })),
      h('p', { class: 'muted sp-note', text: 'Usage already recorded keeps its currency. The current cap stops at the switch; ' +
        'set a new cap in the new currency.' }),
      confirm,
      h('div', { class: 'sp-actions' }, submit,
        h('button', { type: 'button', class: 'ghost', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; reset(); } })),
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
    const toggle = h('button', { type: 'button', class: 'ghost', text: 'Change currency…',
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
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', text: 'Save rate' }),
        h('button', { type: 'button', class: 'ghost', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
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
    const toggle = h('button', { type: 'button', class: 'ghost', text: 'Add rate card…',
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
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', text: 'Save adjustment' }),
        h('button', { type: 'button', class: 'ghost', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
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
    const toggle = h('button', { type: 'button', class: 'ghost', text: 'Add adjustment…',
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
      h('div', { class: 'sp-actions' }, h('button', { type: 'submit', text: 'Save reconciliation' }),
        h('button', { type: 'button', class: 'ghost', text: 'Cancel', onclick: () => { f.hidden = true; toggle.hidden = false; } })),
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
    const toggle = h('button', { type: 'button', class: 'ghost', text: 'Reconcile bill…',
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
    } }, select, h('button', { type: 'submit', class: 'ghost', text: 'Save' }));
    return section('Board time zone', h('p', { class: 'muted', text: '"Today" starts at midnight here. Months are always UTC.' }), form, err,
      settings.ingest ? null : h('p', { class: 'error', text: 'Usage ingest is switched off on this server (LYRA_BILLING_INGEST=0).' }));
  }

  // --- Senate: Connectors and API spend ----------------------------------------------------------------------------

  function senateSection(id, title, lede) {
    let sec = document.getElementById(id);
    if (!sec) {
      sec = h('section', { id, class: 'admin-section', 'aria-labelledby': id + '-title' },
        h('h2', { id: id + '-title', class: 'pane-title', text: title }), h('p', { class: 'muted lede', text: lede }),
        h('div', { class: 'sp-sen-body' }));
      const pools = document.getElementById('pools-title')?.closest('section');
      if (pools) pools.before(sec); else return null;
    }
    return sec.querySelector('.sp-sen-body');
  }

  const STATE_PILL = {
    current: ['ok', 'Current'], behind: ['warn', 'Update available'], unreported: ['warn', 'Update available'],
    unknown: ['', 'Unpublished build'], floor: ['bad', 'Update required'],
  };

  function paintConnectors(box) {
    clear(box);
    const d = SEN.conn;
    if (!d) { box.append(h('p', { class: 'muted', text: 'Loading connectors…' })); return; }
    if (d.error) { box.append(h('p', { class: 'error', text: d.error })); return; }
    const m = d.manifest;
    box.append(h('p', { class: 'muted sp-note', text: `Approved release: ${m.target_tag} (protocol ${m.min_protocol}). ` +
      (m.recommended_capabilities.length ? `Recommended: ${m.recommended_capabilities.join(', ')}.` : '') }));
    if (!d.hosts.length) { box.append(h('p', { class: 'muted', text: 'No Legatus host has checked in yet.' })); return; }
    const list = h('div', { class: 'list' });
    for (const host of d.hosts) {
      const [tone, label] = STATE_PILL[host.state] || STATE_PILL.unknown;
      const tags = [...new Set(host.sessions.map((s) => s.release ? s.release.tag || (s.release.legatus_tree || '').slice(0, 8) : 'version not reported'))];
      const notes = [];
      if (host.sessions.some((s) => s.state === 'unreported')) notes.push(`Version not reported: a release before ${m.target_tag}, or a source checkout`);
      const missing = [...new Set(host.sessions.flatMap((s) => s.state === 'floor' ? s.missing_required : s.missing_recommended))];
      if (missing.length && host.state !== 'current') notes.push(`Missing ${missing.join(', ')}` + (missing.includes('usage_ledger') ? ': API spend is not reported' : ''));
      list.append(h('div', { class: 'list-row conn-row', 'data-state': host.state },
        h('span', { class: 'grow' }, h('b', { text: host.display_name || (host.host ? hostName(host.host) : 'Unknown host') }),
          h('span', { class: 'muted', text: ' · ' + host.sessions.map((s) => s.display_name).join(', ') })),
        h('span', { class: 'tnum muted conn-tag', text: tags.join(', ') }),
        h('span', { class: 'pill ' + tone, text: label }),
        notes.length ? h('span', { class: 'muted conn-note', text: notes.join(' · ') }) : null));
    }
    box.append(list);
    if (d.hosts.some((x) => x.state !== 'current' && x.state !== 'unknown')) {
      const code = h('code', { text: d.update_command });
      box.append(h('div', { class: 'code-card conn-cmd' },
        h('span', { class: 'muted', text: 'Update command. Run it on the host from a checkout of this server’s repository; ' +
          'replace <checkout> with that path.' }),
        h('div', { class: 'conn-cmd-row' }, code, h('button', { type: 'button', class: 'ghost', text: 'Copy',
          onclick: () => copyText(d.update_command).then(() => toast('Update command copied'), () => toast('Could not copy', 'bad')) }))));
    }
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
    clear(box);
    const pools = apiPools();
    if (!pools.length) {
      box.append(h('p', { class: 'muted', text: 'No seat is billed by API key yet. A Legatus seat with billing_mode: api joins its key’s pool.' }));
      return;
    }
    const d = SEN.spend;
    if (d && d.error) box.append(h('p', { class: 'error', text: d.error }));
    const list = h('div', { class: 'list' });
    for (const pool of pools) {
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
      list.append(h('div', { class: 'list-row spend-row', 'data-pool-id': pool.id },
        h('span', { class: 'grow' }, prov(pool.provider, 16), ' ', h('b', { text: pool.name || pool.label }),
          h('span', { class: 'muted', text: seats.length ? ' · ' + seats.join(', ') : ' · no seats' })),
        cell('today', 'Today'), cell('7d', '7 days'), cell('30d', '30 days'), cell('month', 'Month'),
        st ? h('span', { class: 'pill ' + st[0], text: st[1] }) : null,
        h('button', { type: 'button', class: 'ghost', text: 'Spend sheet', 'aria-label': `Open the ${pool.name || pool.label} spend sheet`,
          'data-focus': 'spend-pool-' + pool.id,
          onclick: (ev) => open({ pool: pool.id }, ev.currentTarget) })));
    }
    box.append(list);
    // Every currency apart: there is no exchange rate, so nothing adds up across them. What a total cannot count
    // (turns without usage, unpriced turns) stays next to it.
    const all = d && d.monthAll ? groups(d.monthAll).filter((g) => g.priced_rows).map((g) => g.amount_text) : [];
    const gaps = d && d.monthAll ? warnings(d.monthAll) : [];
    if (all.length || gaps.length) {
      box.append(h('p', { class: 'muted spend-foot' }, `This month, all API usage: ${all.join(' · ') || 'nothing priced'}.`,
        gaps.length ? h('span', { class: 'warn-text', text: ` Not counted: ${gaps.join(', ')}.` }) : null,
        all.length > 1 ? ' Each currency is kept apart; nothing is converted.' : null));
    }
  }

  async function refreshSenate(force) {
    if (SEN.busy) return;
    const now = Date.now();
    const wantConn = force || now - SEN.connAt > TTL, wantSpend = (force || now - SEN.spendAt > TTL) && apiPools().length;
    if (!wantConn && !wantSpend) return;
    SEN.busy = true;
    try {
      await Promise.all([
        wantConn && api('GET', '/api/v1/admin/connectors').then((d) => { SEN.conn = d; },
          (err) => { if (err.name !== 'AbortError') SEN.conn = { error: errText(err) }; }).finally(() => { SEN.connAt = Date.now(); }),
        wantSpend && Promise.all([...['today', '7d', '30d', 'month'].map((p) => api('GET', '/api/v1/billing/usage?period=' + p)
          .catch((err) => (err && err.name === 'AbortError' ? Promise.reject(err) : null))),
          // Prices only supply minor units for empty periods: a failure there never hides the usage.
          Object.keys(CUR).length ? null : api('GET', '/api/v1/billing/prices').then(learn, () => null)])
          .then((all) => {
            SEN.spend = { monthAll: all[3] };
            const lost = [];
            all.slice(0, 4).forEach((d, i) => {
              const k = ['today', '7d', '30d', 'month'][i];
              if (d) SEN.spend[k] = new Map(d.pools.map((p) => [p.pool_id, p]));
              else lost.push(['Today', '7 days', '30 days', 'Month'][i]);
            });
            if (lost.length) SEN.spend.error = `Could not load ${lost.join(', ')}; ${lost.length === 1 ? 'that column shows' : 'those columns show'} \u2014.`;
          }, (err) => { if (err.name !== 'AbortError') SEN.spend = { error: errText(err) }; })
          .finally(() => { SEN.spendAt = Date.now(); }),
      ]);
    } finally { SEN.busy = false; }
    renderSenate(true);
  }

  // Called by senate.js renderBody() before it rebuilds the section index, so both sections join it.
  function renderSenate(fromFetch) {
    if (isGuest() || !S.board) return;
    const conn = senateSection('connectors', 'Connectors',
      'The Legatus release each host runs, against the release this server approves. Read from check-ins; nothing is fetched from hosts.');
    const spend = senateSection('api-spend', 'API spend',
      'Seats billed by API key, grouped by key, each in its own currency. ~ marks an estimate: runtime-reported cost, else a rate card, ' +
        'else the bundled USD catalog.');
    if (conn) paintConnectors(conn);
    if (spend) paintSpend(spend);
    if (!fromFetch) refreshSenate(false);
  }

  function reset() {
    SP.seq++;
    if (SP.dlg && SP.dlg.open) SP.dlg.close();
    SP.period = 'today'; SP.task = ''; SP.q = null;
    SEN.conn = SEN.spend = null; SEN.connAt = SEN.spendAt = 0;
    for (const id of ['connectors', 'api-spend']) document.getElementById(id)?.remove();
  }

  root.LyraSpend = { open, renderSenate, refreshSenate, reset };
})(window);
