// Lyra Senate UI (Governance scene, role badges, Co-Consuls, popovers, Senators,
// Agent control, Account pools, Invites, and Server Storage cleanup).
// Lazy-loaded on demand when the Senate tab opens.
(function (root) {
  'use strict';

  // The single-consul response predates the two-seat Senate.
  const CONSUL_SEATS = 2;

  function listRow(...kids) { return h('div', { class: 'list-row' }, ...kids); }

  // Task #323: the Senate Chamber, one section for the Co-Consuls and the Senators. Its frame (the role counts,
  // Chamber | List, Appoint Senator, the summary column and the seat chart's stage) is built ONCE per page load and
  // reused by every re-render. Nodes only (createElementNS); colours come from CSS classes.
  function svgEl(tag, attrs, ...kids) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, String(v));
    el.append(...kids.flat().filter((kid) => kid !== null && kid !== undefined && kid !== false));
    return el;
  }

  const CH = { built: false, view: 'chamber', key: '', plan: null, seats: [], hot: null, over: null, focus: null,
    pinId: null, pref: 'focus', px: NaN, py: NaN, ro: null, rRaf: 0 };
  // Seat fills follow the model family (4.5:1 or more under the initials in both themes, senate.css). A provider
  // outside the five named families takes one of three spare hues, in name order, so its wedge still reads as one.
  const FAMILIES = { anthropic: ['claude', 'Claude'], openai: ['gpt', 'GPT'], google: ['gemini', 'Gemini'],
    gemini: ['gemini', 'Gemini'], xai: ['grok', 'Grok'], moonshot: ['kimi', 'Kimi'] };
  const FAMILY_ORDER = ['claude', 'gpt', 'gemini', 'grok', 'kimi'];
  const SEAT_STATES = [['work', 'Working'], ['idle', 'Idle'], ['need', 'Needs you'], ['off', 'Offline']];
  const SPAN = 164;                                  // degrees of arc the benches cover
  const rad = (deg) => deg * Math.PI / 180;
  const fx = (n) => Math.round(n * 100) / 100;

  function buildChamber() {
    if (CH.built) return;
    CH.built = true;
    const title = $('senate-title');
    const sec = title.closest('section');
    const seg = h('div', { class: 'seg ctl-seg chamber-seg', role: 'radiogroup', 'aria-label': 'Senate Chamber view' },
      [['chamber', 'Chamber'], ['list', 'List']].map(([view, text]) => h('button', { type: 'button', role: 'radio',
        class: 'seg-btn', 'data-chamber-view': view, 'data-focus': 'view-' + view, text,
        onclick: () => setChamberView(view, true) })));
    seg.addEventListener('keydown', (ev) => {
      if (!/^Arrow(Left|Right|Up|Down)$/.test(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      ev.preventDefault();
      setChamberView(CH.view === 'chamber' ? 'list' : 'chamber', true);
    });
    const add = h('button', { type: 'button', id: 'senator-add', class: 'ghost ctl-face senator-add', 'data-focus': 'senator-add',
      'aria-expanded': 'false', 'aria-controls': 'senator-form', onclick: () => setSenatorForm(!SB.open, true) },
    h('span', { class: 'plus', 'aria-hidden': 'true' }, icon('plus', 14)), h('span', { text: 'Appoint Senator' }));
    title.after(h('div', { id: 'senate-counts', class: 'senate-counts' }), h('div', { class: 'chamber-tools' }, seg, add));
    const stage = h('div', { id: 'chamber-stage', class: 'chamber-stage' });
    // The card repeats, for sighted pointer and keyboard users, what each seat's own label already says.
    const card = h('div', { id: 'seat-card', class: 'seat-card', 'aria-hidden': 'true', hidden: true });
    $('senate-error').before(h('div', { class: 'chamber-grid' },
      h('div', { class: 'chamber-side' }, h('p', { id: 'chamber-quorum', class: 'chamber-quorum' }),
        h('h3', { id: 'chamber-cap', class: 'chamber-cap' }), $('senate-status')),
      h('div', { class: 'chamber-mid' }, stage, card),
      h('div', { id: 'chamber-legend', class: 'chamber-legend' }),
      h('div', { class: 'chamber-list' }, $('senators'), $('senators-pager'))));
    // A seat's card follows the pointer and keyboard; keyboard focus beats a parked pointer until the pointer moves.
    // On a phone or narrow stage, clicking a seat keeps its docked card shown until Escape or another selection.
    const scheduleCardSync = () => {
      if (CH.rRaf) return;
      CH.rRaf = requestAnimationFrame(() => { CH.rRaf = 0; syncSeatCard(); });
    };
    const onPointer = (ev, requireMove) => {
      if (ev.pointerType !== 'mouse') return;
      const moved = ev.clientX !== CH.px || ev.clientY !== CH.py;
      if (requireMove && !moved) return;
      if (!moved && CH.focus) return;
      CH.px = ev.clientX;
      CH.py = ev.clientY;
      CH.over = seatOf(ev.target);
      if (CH.over) CH.pref = 'over';
      syncSeatCard();
    };
    stage.addEventListener('pointerover', (ev) => onPointer(ev, false));
    stage.addEventListener('pointermove', (ev) => onPointer(ev, true));
    stage.addEventListener('pointerleave', () => {
      CH.over = null;
      CH.px = CH.py = NaN;
      if (CH.pref === 'over') CH.pref = 'focus';
      syncSeatCard();
    });
    stage.addEventListener('focusin', (ev) => {
      const seat = seatOf(ev.target);
      CH.focus = seat;
      if (seat) CH.pref = 'focus';
      syncSeatCard();
    });
    stage.addEventListener('focusout', (ev) => {
      if (stage.contains(ev.relatedTarget)) return;
      CH.focus = null;
      if (CH.pref === 'focus') CH.pref = 'over';
      syncSeatCard();
    });
    stage.addEventListener('click', (ev) => {
      const seat = seatOf(ev.target);
      if (!seat) return;
      CH.pinId = seat.a.id;
      CH.focus = seat;
      CH.pref = 'focus';
      syncSeatCard();
      seat.el.focus({ preventScroll: true });
      openAgentMenu(ev, seat.a, seat.el);
    });
    stage.addEventListener('keydown', (ev) => {
      const seat = seatOf(ev.target);
      if (!seat || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        CH.pinId = seat.a.id;
        CH.focus = seat;
        CH.pref = 'focus';
        syncSeatCard();
        openAgentMenu(ev, seat.a, seat.el);
        return;
      }
      if (ev.key === 'Escape' && (CH.hot || CH.pinId != null)) {
        ev.preventDefault();
        CH.over = CH.focus = CH.pinId = null;
        syncSeatCard();
        return;
      }
      const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1, Home: 'first', End: 'last' }[ev.key];
      if (step === undefined) return;
      const n = CH.seats.length, at = CH.seats.indexOf(seat);
      ev.preventDefault();
      CH.seats[step === 'first' ? 0 : step === 'last' ? n - 1 : (at + step + n) % n].el.focus();
    });
    mqPhone.addEventListener('change', () => { if (S.board && currentTab() === 'senate') renderChamber(); });
    if (typeof ResizeObserver === 'function') {
      CH.ro = new ResizeObserver(scheduleCardSync);
      CH.ro.observe(sec);
    }
    window.addEventListener('resize', scheduleCardSync);
    setChamberView(CH.view, false);
  }

  function setChamberView(view, focus) {
    CH.view = view === 'list' ? 'list' : 'chamber';
    const sec = $('senate-title').closest('section');
    sec.dataset.view = CH.view;
    for (const b of sec.querySelectorAll('.chamber-seg .seg-btn')) {
      const on = b.dataset.chamberView === CH.view;
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus({ preventScroll: true });
    }
    syncSeatCard();
  }

  function seatOf(node) {
    const el = node && node.closest ? node.closest('.hc-seat') : null;
    return el ? CH.seats.find((s) => s.el === el) || null : null;
  }

  function seatState(a) {
    const key = activity(a).key;
    return key === 'offline' ? 'off' : key === 'working' || key === 'stale' ? 'work'
      : key === 'needs_input' || key === 'stalled' ? 'need' : 'idle';
  }

  // Task #326: a seat shows the agent's own avatar (LyraAvatar.spec(): its picture, else its colour and glyph or
  // initials), the same face as in the roster and the chats. Without avatar.js the provider colour and initials stay.
  function seatFace(a) {
    const sp = MOD.av && MOD.av.spec ? MOD.av.spec(a) : null;
    if (sp) return sp;
    const two = Array.from(String(a.display_name || a.handle || '')).filter((ch) => /[\p{L}\p{N}]/u.test(ch)).slice(0, 2);
    return { bg: null, fg: null, text: two.length ? two[0].toUpperCase() + (two[1] || '').toLowerCase() : '?', image: null };
  }

  // The Senators without a Consul seat, grouped by provider: the named families first, then the others by name.
  function chamberMembers() {
    const consulIds = new Set(boardConsuls().map((c) => c.id));
    const members = (S.board.senators || []).filter((x) => x.role !== 'consul' && !consulIds.has(x.id)).map((sen) => {
      const a = Object.assign({ status: 'admitted' }, agentById(sen.id) || sen);
      const key = agentProviderKey(a);
      const fam = FAMILIES[key];
      return { a, state: seatState(a), group: fam ? fam[0] : key, label: fam ? fam[1] : providerName(key) };
    });
    const spare = [...new Set(members.filter((m) => !FAMILY_ORDER.includes(m.group)).map((m) => m.label))].sort();
    for (const m of members) {
      const at = FAMILY_ORDER.indexOf(m.group);
      m.rank = at >= 0 ? at : FAMILY_ORDER.length + spare.indexOf(m.label);
      m.hue = at >= 0 ? m.group : 'x' + (spare.indexOf(m.label) % 3 + 1);
    }
    return members.sort((p, q) => p.rank - q.rank
      || String(p.a.display_name).localeCompare(String(q.a.display_name)) || p.a.id - q.a.id);
  }

  // The chart's geometry for n seats. Up to three tiers keep the full-size seats (a small Senate just has fewer
  // tiers); a fourth and a fifth share the same outer radius with smaller seats. Every tier spreads its seats over
  // one common arc; sorted left to right and filled group by group, each provider sits together as a wedge.
  function chamberPlan(n, compact) {
    const g = compact ? { out: 157, dais: 33, gap0: 10, pitch: 40, inset: 4.5, pad: 14, top: 12, base: 18, coin: 11.5 }
      : { out: 274, dais: 70, gap0: 24, pitch: 62, inset: 7.5, pad: 50, top: 38, base: 14, coin: 22 };
    let p = null;
    for (let k = 1; k <= 5; k++) {
      const pitch = k <= 3 ? g.pitch : (g.out - g.dais - g.gap0 + 6) / k;
      const half = (pitch - 6) / 2;
      const sr = half - g.inset * (k <= 3 ? 1 : .6);
      const radii = Array.from({ length: k }, (_, i) => g.dais + g.gap0 + half + i * pitch);
      const caps = radii.map((r) => Math.floor(rad(SPAN) * r / (2.34 * sr)) + 1);
      p = { compact, k, half, sr, radii, caps, cap: caps.reduce((t, c) => t + c, 0), dais: g.dais, coin: g.coin };
      if (p.cap >= n) break;
    }
    const m = Math.min(n, p.cap);
    const sum = p.radii.reduce((t, r) => t + r, 0);
    const counts = p.radii.map((r, i) => Math.min(p.caps[i], Math.floor(m * r / sum)));
    // The remainder goes to the longest benches first.
    for (let left = m - counts.reduce((t, c) => t + c, 0), i = p.k - 1; left > 0; i = (i + p.k - 1) % p.k) {
      if (counts[i] < p.caps[i]) { counts[i]++; left--; }
    }
    p.out = p.radii[p.k - 1] + p.half;
    p.W = 2 * (p.out + g.pad);
    p.cx = p.W / 2;
    p.cy = g.top + p.out;
    p.H = p.cy + g.base;
    const span = Math.min(SPAN, (Math.max(1, ...counts) - 1) * 50);
    p.slots = [];
    counts.forEach((c, row) => {
      for (let j = 0; j < c; j++) {
        const ang = c === 1 ? 90 : 90 + span / 2 - j * span / (c - 1);
        p.slots.push({ row, ang, x: p.cx + p.radii[row] * Math.cos(rad(ang)), y: p.cy - p.radii[row] * Math.sin(rad(ang)) });
      }
    });
    p.slots.sort((a, b) => b.ang - a.ang || a.row - b.row);
    return p;
  }

  // The face (disc, glyph, picture) is drawn inside a ring: the provider's colour for a Senator, gold for a Consul,
  // a dashed muted ring with a dimmed grey face when offline (senate.css). A picture is clipped by the chart's shared
  // clip circle for its radius and shows once loaded; until then, and for good if it fails, the colour and glyph show.
  function seatNode(seat, r, fs, clipId) {
    const { a, state } = seat;
    const consul = seat.role === 'consul';
    const face = seatFace(a);
    const label = [a.display_name, consul ? 'Consul' : 'Senator', seat.label, activity(a).label].filter(Boolean).join(', ');
    const img = face.image ? svgEl('image', { class: 'hc-img', href: face.image, x: fx(-r), y: fx(-r), width: fx(2 * r), height: fx(2 * r),
      preserveAspectRatio: 'xMidYMid slice', 'clip-path': `url(#${clipId})` }) : null;
    const g = svgEl('g', { class: `hc-seat hue-${seat.hue} is-${state}` + (consul ? ' is-consul' : ''),
      role: 'button', tabindex: -1, 'aria-label': label, 'data-seat-id': a.id, 'data-focus': 'seat-' + a.id, 'data-agent-avatar-id': a.id,
      transform: `translate(${fx(seat.x)} ${fx(seat.y)})` },
    state === 'work' ? svgEl('circle', { class: 'hc-halo', r: fx(r + 4.2) }) : null,
    svgEl('g', { class: 'hc-face' },
      svgEl('circle', { class: 'hc-dot', r: fx(r) }),
      svgEl('text', { class: 'hc-ini', y: fx(fs * .36), 'font-size': fx(fs) }, face.text),
      img),
    svgEl('circle', { class: 'hc-sep', r: fx(r - Math.max(1.6, r * .11) - .5) }),
    svgEl('circle', { class: 'hc-edge', r: fx(r - Math.max(1.6, r * .11) / 2), 'stroke-width': fx(Math.max(1.6, r * .11)) }),
    state === 'need' ? svgEl('circle', { class: 'hc-flag', cx: fx(r * .74), cy: fx(-r * .74), r: fx(Math.max(2.4, r * .24)) }) : null,
    consul ? svgEl('path', { class: 'hc-crown', transform: `translate(0 ${fx(-r - 6 * r / 22)}) scale(${fx(r / 22)})`,
      d: 'M-6.5 3.2 L-6.5 -2.4 L-3.2 .8 L0 -4.4 L3.2 .8 L6.5 -2.4 L6.5 3.2 Z' }) : null,
    svgEl('circle', { class: 'hc-ring', r: fx(r + (state === 'work' ? 8.4 : 5)) }));
    // The avatar's own colours, through the CSSOM (never a style attribute string): .hc-dot and .hc-ini read them.
    if (face.bg) g.style.setProperty('--av-bg', face.bg);
    if (face.fg) g.style.setProperty('--av-fg', face.fg);
    if (img) {
      // The colour and glyph stay until the picture has arrived: a slow or failing request never shows a blank seat.
      img.addEventListener('load', () => { g.classList.add('has-image'); g.dataset.img = 'loaded'; }, { once: true });
      img.addEventListener('error', () => { img.remove(); g.dataset.img = 'failed'; }, { once: true });
    }
    seat.el = g;
    return g;
  }

  // Rebuilt only when a seat, a name, an avatar, a provider, a status or the stage width changes, so a quiet board refresh never
  // moves the keyboard or a hovered card (the roster's convention); focus returns to the same seat after a rebuild.
  function renderChamber() {
    if (!CH.built) return;
    const multi = Array.isArray(S.board.consuls);
    const consuls = boardConsuls().map((c) => Object.assign({ status: 'admitted' }, agentById(c.id) || c));
    const members = chamberMembers();
    const n = members.length;
    const present = members.filter((m) => m.state !== 'off').length;
    const count = (state) => members.filter((m) => m.state === state).length;
    $('chamber-cap').textContent = multi ? 'Co-Consuls on the rostrum' : 'Consul on the rostrum';
    clear($('chamber-quorum')).append(h('span', { class: 'q-n tnum', text: String(present) }),
      h('span', { class: 'q-t' }, n ? `of ${n} ${n === 1 ? 'Senator' : 'Senators'} present` : 'No Senators appointed',
        h('span', { class: 'muted', text: n ? `${count('work')} at work now` : 'Appoint one to fill the benches' })));
    const groups = [];
    for (const m of members) {
      const last = groups[groups.length - 1];
      if (last && last.hue === m.hue && last.label === m.label) last.n++;
      else groups.push({ hue: m.hue, label: m.label, n: 1 });
    }
    // An avatar edit is a new key too, so a new picture or colour shows on the next board update.
    const key = JSON.stringify([mqPhone.matches, multi, consuls.map((c) => [c.id, c.display_name, c.handle, c.avatar || null, seatState(c)]),
      members.map((m) => [m.a.id, m.a.display_name, m.a.handle, m.a.avatar || null, m.hue, m.label, m.state])]);
    if (key === CH.key) { if (CH.hot) fillSeatCard(CH.hot); return; }
    CH.key = key;
    const stage = $('chamber-stage');
    const restoreFocus = keepFocusIn(stage);
    const p = CH.plan = chamberPlan(n, mqPhone.matches);
    const band = (r) => { const a = r + p.half, b = r - p.half;
      return `M${fx(p.cx - a)} ${p.cy} A${fx(a)} ${fx(a)} 0 0 1 ${fx(p.cx + a)} ${p.cy} L${fx(p.cx + b)} ${p.cy} A${fx(b)} ${fx(b)} 0 0 0 ${fx(p.cx - b)} ${p.cy} Z`; };
    const svg = svgEl('svg', { class: 'hc', viewBox: `0 0 ${fx(p.W)} ${fx(p.H)}`, width: fx(p.W), height: fx(p.H), role: 'group',
      'aria-label': `Seat chart: ${consuls.length} ${consuls.length === 1 ? 'Consul' : 'Consuls'} and ${n} ${n === 1 ? 'Senator' : 'Senators'}` },
    p.radii.map((r) => svgEl('path', { class: 'hc-tier', d: band(r) })),
    svgEl('path', { class: 'hc-dais', d: `M${p.cx - p.dais} ${p.cy} A${p.dais} ${p.dais} 0 0 1 ${p.cx + p.dais} ${p.cy} Z` }),
    svgEl('path', { class: 'hc-floor', d: `M${fx(p.cx - p.out - 16)} ${p.cy + .5} H${fx(p.cx + p.out + 16)}` }),
    // One clip circle per seat radius, centred on the seat's own origin (each seat is translated into place).
    svgEl('defs', {}, [['hc-clip-s', p.sr], ['hc-clip-c', p.coin]].map(([id, r]) => svgEl('clipPath', { id, clipPathUnits: 'userSpaceOnUse' },
      svgEl('circle', { cx: 0, cy: 0, r: fx(r) })))));
    const fs = p.sr * (p.compact ? .74 : .7);
    CH.seats = members.slice(0, p.slots.length).map((m, i) => Object.assign(m, p.slots[i], { role: 'senator' }));
    for (const seat of CH.seats) svg.append(seatNode(seat, p.sr, fs, 'hc-clip-s'));
    // The rostrum: one place per Consul seat, a dashed ring while it is free.
    const places = multi ? CONSUL_SEATS : 1;
    for (let i = 0; i < places; i++) {
      const x = p.cx + (places === 1 ? 0 : (i ? 1 : -1) * p.coin * 1.32), y = p.cy - p.dais * .43;
      const c = consuls[i];
      if (!c) { svg.append(svgEl('circle', { class: 'hc-vacant', cx: fx(x), cy: fx(y), r: fx(p.coin - 1) })); continue; }
      const seat = { a: c, state: seatState(c), hue: 'consul', label: FAMILIES[agentProviderKey(c)]?.[1] || providerName(agentProviderKey(c)),
        role: 'consul', x, y, ang: i ? 89 : 91 };
      CH.seats.push(seat);
      svg.append(seatNode(seat, p.coin, p.coin * .66, 'hc-clip-c'));
    }
    if (CH.seats.length) CH.seats[0].el.setAttribute('tabindex', '0');
    // Each wedge is named along the rim where there is room; the legend beside the chart names them all.
    if (!p.compact) {
      let edge = 182;
      for (const grp of groups) {
        const mine = CH.seats.filter((s) => s.role === 'senator' && s.hue === grp.hue && s.label === grp.label);
        const outer = mine.filter((s) => s.row === Math.max(...mine.map((x) => x.row)));
        const pool = outer.length ? outer : mine;
        if (!pool.length) continue;
        const ang = pool.reduce((t, s) => t + s.ang, 0) / pool.length;
        const text = `${grp.label} ${grp.n}`;
        const r = p.out + 14, halfDeg = text.length * 3.3 / r * 180 / Math.PI;
        if (ang + halfDeg > edge || ang - halfDeg < -2) continue;
        edge = ang - halfDeg - 3;
        svg.append(svgEl('text', { class: `hc-rim hue-${grp.hue}`, 'aria-hidden': 'true',
          transform: `translate(${fx(p.cx + r * Math.cos(rad(ang)))} ${fx(p.cy - r * Math.sin(rad(ang)))}) rotate(${fx(90 - ang)})` }, text));
      }
    }
    clear(stage).append(svg);
    if (n > p.slots.length) stage.append(h('p', { class: 'chamber-more muted', text: `${n - p.slots.length} more in the List view` }));
    // The legend: seats by provider, then what a seat's look says about its Senator.
    const row = (sw, text, num) => h('li', {}, h('span', { class: 'sw ' + sw, 'aria-hidden': 'true' }), h('span', { text }), h('b', { class: 'tnum', text: String(num) }));
    const stack = h('div', { class: 'legend-stack', 'aria-hidden': 'true' });
    for (const grp of groups) { const bar = h('span', { class: 'hue-' + grp.hue }); bar.style.flexGrow = String(grp.n); stack.append(bar); }
    const legend = clear($('chamber-legend'));
    if (n) {
      legend.append(
        h('div', { class: 'legend-block' }, h('h3', { class: 'chamber-cap', text: 'Seats by provider' }), stack,
          h('ul', { class: 'legend-list' }, groups.map((grp) => row('hue-' + grp.hue, grp.label, grp.n)))),
        h('div', { class: 'legend-block' }, h('h3', { class: 'chamber-cap', text: 'Seat status' }),
          h('ul', { class: 'legend-list' }, SEAT_STATES.map(([state, text]) => row('is-' + state, text, count(state))))));
    }
    CH.over = CH.focus = CH.hot = null;
    if (CH.pinId != null && !CH.seats.some((s) => s.a.id === CH.pinId)) CH.pinId = null;
    restoreFocus(null);                              // the same seat again: its focusin brings the card back
    syncSeatCard();
  }

  // The preferred seat (keyboard focus or moved pointer, or tapped seat on a docked narrow card) shows its card: at
  // the chart's shoulder where no seat sits, or docked below the chart when no floating spot clears every seat circle.
  function syncSeatCard() {
    const card = $('seat-card');
    if (!card) return;
    card.classList.remove('is-docked');
    card.style.left = card.style.top = '';
    const narrow = getComputedStyle(card).position !== 'absolute';
    const pinned = narrow && CH.pinId != null ? CH.seats.find((s) => s.a.id === CH.pinId) || null : null;
    const picked = CH.pref === 'over' ? (CH.over || CH.focus) : (CH.focus || CH.over);
    const seat = CH.view === 'chamber' ? (picked || pinned) : null;
    if (CH.hot && CH.hot !== seat) CH.hot.el.classList.remove('is-hot');
    CH.hot = seat;
    if (!seat) {
      card.hidden = !narrow || !CH.seats.length;
      if (card.hidden) clear(card);
      else clear(card).append(h('p', { class: 'seat-card-hint muted', text: 'Tap a seat to see who sits there.' }));
      return;
    }
    seat.el.classList.add('is-hot');
    fillSeatCard(seat);
    card.hidden = false;
    placeSeatCard();
  }

  function fillSeatCard(seat) {
    const a = Object.assign({ status: 'admitted' }, agentById(seat.a.id) || seat.a);
    const act = activity(a);
    const said = (act.title || act.label).replace(/^./, (ch) => ch.toUpperCase());
    clear($('seat-card')).append(
      h('div', { class: 'seat-card-top' }, h('b', { class: 'seat-card-name clip', text: a.display_name }),
        h('span', { class: 'muted clip', text: '@' + a.handle }), statusPill(a)),
      h('p', { class: 'seat-card-sub', text: `${seat.role === 'consul' ? 'Consul' : 'Senator'}, ${seat.label}. ${[said, workText(a)].filter(Boolean).join(': ')}.` }),
      h('p', { class: 'seat-card-hint muted', text: 'Click or press Enter for actions.' }));
  }

  function placeSeatCard() {
    const card = $('seat-card'), stage = $('chamber-stage'), p = CH.plan, seat = CH.hot;
    if (!card || card.hidden || !seat || !p) return;
    card.classList.remove('is-docked');
    card.style.left = card.style.top = '';
    if (getComputedStyle(card).position !== 'absolute') return;
    const mid = card.parentNode, sec = mid.closest('section');
    const sc = stage.clientWidth / p.W || 1;                  // CSS px per chart unit
    const dy = Math.max(0, p.cy - (card.offsetHeight - 8) / sc);
    const dx = Math.sqrt(Math.max(0, (p.out + 10) ** 2 - dy ** 2));
    const minLeft = 8 - mid.offsetLeft, maxLeft = Math.max(minLeft, sec.clientWidth - 8 - card.offsetWidth - mid.offsetLeft);
    const clampLeft = (x) => Math.max(minLeft, Math.min(x, maxLeft));
    const leftShoulder = clampLeft(stage.offsetLeft + (p.cx - dx) * sc - card.offsetWidth);
    const rightShoulder = clampLeft(stage.offsetLeft + (p.cx + dx) * sc);
    const top0 = stage.offsetTop - 8;
    const midRect = mid.getBoundingClientRect();
    const scZoom = midRect.width / (mid.offsetWidth || 1);
    const cardW = card.offsetWidth, cardH = card.offsetHeight;
    const dots = [...stage.querySelectorAll('.hc-seat .hc-dot')].map((el) => el.getBoundingClientRect());
    const hitsAny = (left, top) => {
      const l = midRect.left + left * scZoom - 3, t = midRect.top + top * scZoom - 3;
      const r = l + cardW * scZoom + 6, b = t + cardH * scZoom + 6;
      return dots.some((d) => !(r < d.left || l > d.right || b < d.top || t > d.bottom));
    };
    const onLeft = seat.x < p.cx;
    const cands = onLeft ? [leftShoulder, minLeft, rightShoulder, maxLeft] : [rightShoulder, maxLeft, leftShoulder, minLeft];
    const picked = cands.find((x) => !hitsAny(x, top0));
    if (picked === undefined) { card.classList.add('is-docked'); return; }
    card.style.left = Math.round(picked) + 'px';
    card.style.top = Math.round(top0) + 'px';
    const actual = card.getBoundingClientRect();
    if (dots.some((d) => !(actual.right + 2 < d.left || actual.left - 2 > d.right || actual.bottom + 2 < d.top || actual.top - 2 > d.bottom))) {
      card.style.left = card.style.top = '';
      card.classList.add('is-docked');
    }
  }

  // Role badge edits stay in the preview until the owner saves them.
  // Task #77 §4a: short labels in the compact editor; the full names stay the accessible names and tooltips.
  const BADGE_FIELDS = { face: ['Face', 'Face color'], ink: ['Glyph', 'Glyph color'], rim: ['Edge', 'Edge color'] };
  function badgesEnabled() { return !!(S.board && S.board.role_badges && MOD.av && MOD.av.setRoleBadges); }
  const badgeDrafts = new Map();
  let badgeFormKey = '';
  let savingBadge = false;

  function renderRoleBadges() {
    const badges = S.board && S.board.role_badges;
    if (!badgesEnabled()) { if (POP.open === 'badge') closePop(false); return; }
    const role = $('badge-role').value;
    $('badge-pop-title').textContent = `${MOD.av.roleLabel(role)} badge`;
    const draft = badgeDrafts.get(role) || badges[role];
    const key = JSON.stringify([role, draft, badges[role], savingBadge, effectiveTheme()]);
    if (key === badgeFormKey) return;
    badgeFormKey = key;
    const glyph = $('badge-glyph');
    if (!glyph.options.length) {
      for (const value of MOD.av.badgeGlyphs) glyph.append(h('option', { value, text: value[0].toUpperCase() + value.slice(1) }));
      for (const [name, [short, full]] of Object.entries(BADGE_FIELDS)) {
        const input = h('input', { id: 'badge-' + name, type: 'color', 'data-color': name, 'aria-label': full });
        $('badge-colors').append(h('label', { class: 'badge-color', 'data-tip': full }, input, h('span', { 'aria-hidden': 'true', text: short })));
      }
    }
    glyph.value = draft.glyph;
    const preview = MOD.av.el({ display_name: MOD.av.roleLabel(role), role }, 'lg',
      { label: 'Badge preview', badgePreview: draft });
    $('badge-preview').replaceChildren(preview);
    const mark = preview.querySelector('.avatar-role');
    // Resolve the actual light/dark CSS defaults for colors the owner has not overridden.
    const sample = h('span', { 'aria-hidden': true });
    mark.append(sample);
    const ctx = document.createElement('canvas').getContext('2d');
    for (const name of Object.keys(BADGE_FIELDS)) {
      sample.style.color = 'var(--role-' + name + ')';
      ctx.fillStyle = getComputedStyle(sample).color;
      $('badge-' + name).value = draft[name] || ctx.fillStyle;
    }
    sample.remove();
    for (const field of $('role-badge-form').elements) field.disabled = savingBadge;
    $('badge-save').disabled = savingBadge || !badgeDrafts.has(role);
  }


  // Colour inputs send `input` while picking; select.js's glyph select reports a pick as `change` only (john #4673).
  // Both land here, and a repeat with the same value changes nothing.
  function onBadgeField(ev) {
    const field = ev.target;
    const name = field.id === 'badge-glyph' ? 'glyph' : field.dataset.color;
    if (!name || savingBadge) return;
    const role = $('badge-role').value;
    const saved = S.board.role_badges[role];
    const draft = { ...(badgeDrafts.get(role) || saved), [name]: field.value };
    if (Object.keys(saved).every((k) => saved[k] === draft[k])) badgeDrafts.delete(role);
    else badgeDrafts.set(role, draft);
    $('badge-feedback').textContent = '';
    renderRoleBadges();
  }

  async function saveRoleBadge(reset) {
    const role = $('badge-role').value;
    if (savingBadge || (!reset && !badgeDrafts.has(role))) return;
    savingBadge = true;
    renderRoleBadges();
    try {
      const path = '/api/v1/senate/role-badges/' + role;
      if (reset) await api('DELETE', path);
      else await api('PUT', path, badgeDrafts.get(role));
      badgeDrafts.delete(role);
      await loadBoard();
      $('badge-feedback').textContent = reset ? 'Default badge restored.' : 'Badge saved.';
    } catch (err) {
      $('badge-feedback').textContent = err.message || 'Could not save the badge.';
    } finally {
      savingBadge = false;
      renderRoleBadges();
    }
  }

  // --- Governance navigation (Task #323: icon rows over a scroll-spy) ---------------------------
  // The Owner (#1571, #18980): one stacked page. Every section stays in the flow, and the rail beside them (a sticky
  // chip bar below 960 px) is built from the sections' h2s, so a new section joins on its own. A link scrolls to
  // its section; the section at the landing line is current, with aria-current="location" (scroll-spy.js).
  const GOV = { links: [], key: '', spy: null };
  const GOV_GROUPS = [
    ['Agent', new Set(['senate-title', 'control-title', 'invite-title'])],
    ['Knowledge', new Set(['org-memory-title', 'roles-title'])],
    ['Infrastructure', new Set(['connectors-title', 'storage-title', 'external-store-title'])],
    ['Spend', new Set(['api-spend-title', 'pools-title'])],
    ['Rules', new Set(['policy-hooks-title'])],
  ];
  // 16 px glyphs: one stroked path each on a 16-unit grid (the Guests rail's two are in index.html).
  const GOV_ICONS = {
    'senate-title': 'M2 12a6 6 0 0 1 12 0M5.2 12a2.8 2.8 0 0 1 5.6 0M1.3 12h13.4',
    'control-title': 'M2.5 4.5h4.6M10 4.5h3.5M2.5 8h1.6M7 8h6.5M2.5 11.5h5.6M11 11.5h2.5M7.1 4.5a1.4 1.4 0 1 0 2.8 0 1.4 1.4 0 1 0-2.8 0M4.1 8a1.4 1.4 0 1 0 2.8 0 1.4 1.4 0 1 0-2.8 0M8.1 11.5a1.4 1.4 0 1 0 2.8 0 1.4 1.4 0 1 0-2.8 0',
    'invite-title': 'M2.8 10.6a2.6 2.6 0 1 0 5.2 0 2.6 2.6 0 1 0-5.2 0M7.3 8.7L13 3M10.6 5.4l1.9 1.9',
    'org-memory-title': 'M3 3.2h7.2a1.8 1.8 0 0 1 1.8 1.8v7.8H4.8A1.8 1.8 0 0 1 3 11zM3 11a1.8 1.8 0 0 1 1.8-1.8H12',
    'roles-title': 'M4.3 2.5h4.9l2.5 2.5v8.5H4.3zM9.2 2.5V5h2.5M6.4 8.2h3.4M6.4 10.6h3.4',
    'connectors-title': 'M6 2.5v3M10 2.5v3M4.5 5.5h7v2a3.5 3.5 0 0 1-7 0zM8 11v2.5',
    'api-spend-title': 'M2.4 8a5.6 5.6 0 1 0 11.2 0 5.6 5.6 0 1 0-11.2 0M9.7 6.4c-.3-.5-.9-.8-1.6-.8-1 0-1.7.5-1.7 1.2 0 1.8 3.4.9 3.4 2.8 0 .8-.7 1.3-1.7 1.3-.8 0-1.5-.3-1.8-.9M8 4.6v6.8',
    'pools-title': 'M2.5 5.6L8 3l5.5 2.6L8 8.2zM2.5 8.3L8 10.9l5.5-2.6M2.5 11L8 13.6l5.5-2.6',
    'storage-title': 'M3 4.4a5 2 0 1 0 10 0 5 2 0 1 0-10 0M3 4.4v7.2c0 1.1 2.2 2 5 2s5-.9 5-2V4.4M3 8c0 1.1 2.2 2 5 2s5-.9 5-2',
    'external-store-title': 'M2.5 4.2h11v4h-11zM2.5 9.8h11v4h-11zM5 6.2h.01M5 11.8h.01M8.5 6.2h2.5M8.5 11.8h2.5',
    'policy-hooks-title': 'M8 2.2l5 1.8v3.7c0 2.9-2.1 5.1-5 6.1-2.9-1-5-3.2-5-6.1V4zM5.8 8l1.6 1.6 3-3',
  };
  const GOV_ICON_OTHER = 'M3 4.5h10M3 8h10M3 11.5h6';

  function govGroupFor(id) {
    for (const [label, ids] of GOV_GROUPS) if (ids.has(id)) return label;
    return null;
  }

  // A section is out of the page only while its feature is unavailable (renderBody() and senate-panel.js flag those).
  function govSections() {
    const secs = Array.from(document.querySelectorAll('#senate-governance > .gov-body > section.admin-section'))
      .filter((sec) => sec.querySelector(':scope > h2'));
    for (const sec of secs) sec.hidden = sec.dataset.govUnavailable === '1';
    return secs.filter((sec) => !sec.hidden);
  }

  function syncGovNav() {
    if (!GOV.spy) GOV.spy = root.LyraScrollSpy.create($('pane-senate'), $('pane-senate').querySelector('.gov-body'), $('gov-nav'), { stickyNav: true });
    const secs = govSections();
    const key = secs.map((sec) => sec.querySelector(':scope > h2').id + '=' + sec.querySelector(':scope > h2').textContent.trim()).join('|');
    if (key === GOV.key && GOV.links.length) { GOV.spy.sync(); return; }
    GOV.key = key;
    const list = clear($('gov-nav-list'));
    let prevGroup = null;
    GOV.links = secs.map((sec, i) => {
      const h2 = sec.querySelector(':scope > h2');
      if (!h2.id) h2.id = 'gov-section-' + (i + 1);
      h2.setAttribute('tabindex', '-1');                    // goToSection()'s focus target
      const grp = govGroupFor(h2.id);
      if (grp && grp !== prevGroup) {
        prevGroup = grp;
        list.append(h('div', { class: 'gov-nav-group', role: 'presentation', 'aria-hidden': 'true', text: grp }));
      }
      const a = h('a', { class: 'gov-link', href: '#' + h2.id, 'data-section': h2.id,
        onclick: (ev) => { ev.preventDefault(); GOV.spy.go(entry); } },
      svgEl('svg', { viewBox: '0 0 16 16', width: 16, height: 16, 'aria-hidden': 'true', focusable: 'false' },
        svgEl('path', { d: GOV_ICONS[h2.id] || GOV_ICON_OTHER })),
      h('span', { text: h2.textContent.trim() }));
      const entry = { sec, h2, a, target: h2 };
      list.append(a);
      return entry;
    });
    GOV.spy.set(GOV.links);
  }

  // Ctrl+K "/" commands (Task #258 R3) and charter jumps: scroll to a Governance section by its heading id.
  function goToSection(id, opts) {
    syncGovNav();
    const entry = GOV.links.find((l) => l.h2.id === id);
    if (!entry) return false;
    entry.target = id === 'pools-title' ? (poolPickers()[0] || entry.h2) : entry.h2;
    GOV.spy.go(entry, { focus: opts?.focus !== false });
    return true;
  }

  // --- Agent control: wake method, consumer liveness, configuration state and filters ---------

  const CTRL_CFG_PILL = {
    current: ['ok', 'Current'],
    stale: ['warn', 'Stale'],
    offline: ['', 'Offline \u00b7 last known'],
    unreported: ['', 'Not reported'],
    invalid: ['bad', 'Invalid'],
  };
  const PHONE_MQ = root.matchMedia ? root.matchMedia('(width < 640px)') : null;
  const isPhoneView = () => Boolean(PHONE_MQ && PHONE_MQ.matches);
  const CTRL = {
    search: '',
    host: 'all',
    hostLabel: '',
    state: 'all',
    attention: false,
    drawerOpen: false,
    expandedWake: new Set(),
    lastFiltered: 0,
    lastTotal: 0,
    lastPhone: isPhoneView(),
    lastBarFocus: null,
    barFocusTracked: false,
    returnConnPage: null,
    hostSelKey: '',
    built: false,
  };
  function syncControlCount() {
    const countEl = $('control-count');
    if (!countEl) return;
    if (!CTRL.lastTotal) {
      countEl.textContent = '';
      countEl.removeAttribute('aria-label');
      return;
    }
    const full = `${CTRL.lastFiltered} of ${CTRL.lastTotal} agent${CTRL.lastTotal === 1 ? '' : 's'}`;
    if (isPhoneView()) {
      countEl.textContent = `${CTRL.lastFiltered}/${CTRL.lastTotal}`;
      countEl.setAttribute('aria-label', full);
    } else {
      countEl.textContent = full;
      countEl.removeAttribute('aria-label');
    }
  }
  function syncControlSelectFaces() {
    const drawer = $('ac-filters-drawer');
    if (!drawer) return;
    for (const trig of drawer.querySelectorAll('.select-trigger')) {
      trig.classList.add('ctl-face');
    }
  }
  function controlActiveFilterCount() {
    return (CTRL.host !== 'all' ? 1 : 0) + (CTRL.state !== 'all' ? 1 : 0) + (CTRL.attention ? 1 : 0);
  }
  function syncControlAria() {
    const box = $('senate-control');
    if (!box) return;
    const phone = isPhoneView();
    if (box.querySelector('.control-row')) {
      box.setAttribute('role', phone ? 'list' : 'table');
      for (const row of box.querySelectorAll('.control-row')) {
        const aid = row.dataset.agentId;
        row.setAttribute('role', phone ? 'listitem' : 'row');
        if (phone && aid) row.setAttribute('aria-labelledby', 'ac-name-' + aid);
        else row.removeAttribute('aria-labelledby');
        for (const kid of row.children) {
          if (phone) kid.removeAttribute('role');
          else kid.setAttribute('role', 'cell');
        }
      }
    } else {
      box.removeAttribute('role');
    }
  }
  function syncControlDrawer() {
    const drawer = $('ac-filters-drawer');
    const toggle = $('ac-filters-toggle');
    const lbl = $('ac-filters-label');
    const n = controlActiveFilterCount();
    if (lbl) lbl.textContent = n > 0 ? `Filters \u00b7 ${n}` : 'Filters';
    if (toggle) {
      toggle.setAttribute('aria-expanded', String(CTRL.drawerOpen));
      toggle.classList.toggle('is-active', n > 0);
    }
    if (drawer) drawer.classList.toggle('is-open', CTRL.drawerOpen);
    syncControlSelectFaces();
  }
  function syncControlResponsive() {
    if (!CTRL.built) return;
    const phone = isPhoneView();
    const drawer = $('ac-filters-drawer');
    const toggle = $('ac-filters-toggle');
    const s = $('ac-search');
    const ae = document.activeElement;
    const eff = (ae && ae !== document.body && ae !== document.documentElement) ? ae : CTRL.lastBarFocus;
    let transferTo = null;
    if (phone && !CTRL.drawerOpen && drawer && eff && drawer.contains(eff)) transferTo = toggle;
    else if (!phone && toggle && eff && (eff === toggle || toggle.contains(eff))) transferTo = s;
    if (s) s.placeholder = phone ? 'Search agents' : 'Search name or @handle\u2026';
    if (!phone && CTRL.drawerOpen) CTRL.drawerOpen = false;
    syncControlDrawer();
    syncControlCount();
    syncControlSelectFaces();
    const phoneChanged = CTRL.lastPhone !== phone;
    CTRL.lastPhone = phone;
    if (phoneChanged && S.board && $('senate-control')) renderControl();
    else syncControlAria();
    if (transferTo && transferTo.isConnected) {
      transferTo.focus({ preventScroll: true });
      CTRL.lastBarFocus = transferTo;
    }
  }
  if (PHONE_MQ) {
    if (typeof PHONE_MQ.addEventListener === 'function') PHONE_MQ.addEventListener('change', syncControlResponsive);
    else if (typeof PHONE_MQ.addListener === 'function') PHONE_MQ.addListener(syncControlResponsive);
  }

  function ensureControlTools() {
    if (CTRL.built && $('control-filters')) return;
    const box = $('senate-control');
    if (!box) return;
    CTRL.built = true;
    const ctx = h('div', { id: 'control-ctx', class: 'control-ctx', hidden: true });
    const search = h('input', {
      id: 'ac-search',
      type: 'search',
      class: 'control-search',
      placeholder: isPhoneView() ? 'Search agents' : 'Search name or @handle\u2026',
      autocomplete: 'off',
      spellcheck: 'false',
      'aria-label': 'Search agents',
      oninput: (ev) => { CTRL.search = ev.target.value; S.controlPage = 1; renderControl(); },
    });
    const filterToggle = h('button', {
      type: 'button',
      id: 'ac-filters-toggle',
      class: 'ghost ctl-face control-filters-toggle',
      'data-focus': 'ac-filters-toggle',
      'aria-expanded': 'false',
      'aria-controls': 'ac-filters-drawer',
      onclick: () => { CTRL.drawerOpen = !CTRL.drawerOpen; syncControlDrawer(); },
    },
    svgEl('svg', { viewBox: '0 0 16 16', width: 14, height: 14, 'aria-hidden': 'true', focusable: 'false' },
      svgEl('path', { d: 'M2.5 4h11M4.5 8h7M6.5 12h3', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.6', 'stroke-linecap': 'round' })),
    h('span', { id: 'ac-filters-label', text: 'Filters' }));
    const hostSel = h('select', {
      id: 'ac-host',
      class: 'control-select',
      'data-size': 'compact',
      'aria-label': 'Filter by host',
      onchange: (ev) => {
        const opt = ev.target.selectedOptions[0];
        CTRL.host = ev.target.value || 'all';
        CTRL.hostLabel = (opt && opt.dataset.hostLabel) || '';
        S.controlPage = 1;
        renderControl();
      },
    }, h('option', { value: 'all', text: 'All hosts' }));
    const stateSel = h('select', {
      id: 'ac-state',
      class: 'control-select',
      'data-size': 'compact',
      'aria-label': 'Filter by configuration state',
      onchange: (ev) => { CTRL.state = ev.target.value || 'all'; S.controlPage = 1; renderControl(); },
    }, ...[
      ['all', 'All config states'],
      ['current', 'Current'],
      ['stale', 'Stale'],
      ['offline', 'Offline \u00b7 last known'],
      ['unreported', 'Not reported'],
      ['invalid', 'Invalid'],
      ['guest_quarantined', 'Guest quarantined'],
      ['none', 'Non-Legatus (\u2014)'],
    ].map(([val, text]) => h('option', { value: val, text })));
    const attBtn = h('button', {
      type: 'button',
      id: 'ac-attention',
      class: 'ghost ctl-face control-att-btn',
      'aria-pressed': 'false',
      text: 'Needs attention',
      onclick: () => { CTRL.attention = !CTRL.attention; S.controlPage = 1; renderControl(); },
    });
    const drawer = h('div', { id: 'ac-filters-drawer', class: 'control-filters-drawer' }, hostSel, stateSel, attBtn);
    const count = h('span', { id: 'control-count', class: 'muted tnum control-count', 'aria-live': 'polite' });
    const bar = h('div', { id: 'control-filters', class: 'control-filters', role: 'search', 'aria-label': 'Filter agents' },
      search, filterToggle, drawer, count);
    bar.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape' || !isPhoneView() || !CTRL.drawerOpen) return;
      ev.preventDefault();
      ev.stopPropagation();
      CTRL.drawerOpen = false;
      syncControlDrawer();
      const t = $('ac-filters-toggle');
      if (t && t.isConnected) t.focus({ preventScroll: true });
    });
    if (!CTRL.barFocusTracked) {
      CTRL.barFocusTracked = true;
      document.addEventListener('focusin', (ev) => {
        const b = $('control-filters');
        CTRL.lastBarFocus = (b && b.contains(ev.target)) ? ev.target : null;
      });
      document.addEventListener('pointerdown', (ev) => {
        const b = $('control-filters');
        if (!b || !b.contains(ev.target)) CTRL.lastBarFocus = null;
      });
    }
    box.before(ctx, bar);
    queueMicrotask(syncControlSelectFaces);
  }

  function hostFilterKey(rawHost) {
    return rawHost ? 'host:' + rawHost : 'type:unknown';
  }

  function controlHostMeta(a, connEntry) {
    if (connEntry && connEntry.host) {
      const hk = connEntry.host.host || '';
      const lbl = connEntry.host.display_name || (hk ? hostName(hk) : 'Unknown host');
      return { key: hostFilterKey(hk), label: lbl, isMcp: false };
    }
    const pr = a.presence || {};
    if (pr.connector === 'mcp') return { key: 'type:mcp', label: 'Remote MCP', isMcp: true };
    if (pr.host) return { key: hostFilterKey(pr.host), label: hostName(pr.host), isMcp: false };
    if (pr.connector === 'legatus') return { key: 'type:unknown', label: 'Unknown host', isMcp: false };
    return { key: '', label: '', isMcp: false };
  }

  function filterControlByHost(hostKey, label, fromConnPage) {
    CTRL.host = hostKey || 'all';
    CTRL.hostLabel = label || '';
    CTRL.search = '';
    CTRL.state = 'all';
    CTRL.attention = false;
    CTRL.returnConnPage = fromConnPage != null ? fromConnPage : null;
    S.controlPage = 1;
    ensureControlTools();
    const searchEl = $('ac-search');
    if (searchEl) searchEl.value = '';
    const stateEl = $('ac-state');
    if (stateEl) stateEl.value = 'all';
    renderControl();
    goToSection('control-title');
  }

  function renderControl() {
    // Preserve keyboard focus across every refresh/exit (context actions, empty-state Clear, pager, and exact row cfg/wake).
    const box = $('senate-control');
    if (!box || !S.board) return;
    ensureControlTools();
    const ctx = $('control-ctx');
    const filtersBar = $('control-filters');
    const pagerBox = $('senate-control-pager');
    const ae = document.activeElement;
    let focusToken = null;
    if (ae && ae !== document.body) {
      if (ctx && ctx.contains(ae)) {
        if (ae.id === 'control-clear-host') focusToken = { kind: 'ctx-clear-host' };
        else if (ae.id === 'control-back-connectors') focusToken = { kind: 'ctx-back' };
      } else if (pagerBox && pagerBox.contains(ae) && ae.dataset && ae.dataset.pagerDir) {
        focusToken = { kind: 'pager', dir: ae.dataset.pagerDir };
      } else if (box.contains(ae)) {
        const keepRow = ae.closest('.control-row');
        if (keepRow && keepRow.dataset.agentId) {
          const actionKind = ae.classList.contains('conn-cfg-btn') ? 'cfg'
            : ae.classList.contains('wake-target-btn') ? 'wake-target'
            : ae.classList.contains('wake-btn') ? 'wake' : null;
          if (actionKind) focusToken = { kind: 'row', agentId: keepRow.dataset.agentId, actionKind };
        } else if (ae.closest('.control-empty') && ae.tagName === 'BUTTON') {
          focusToken = { kind: 'empty-clear' };
        }
      } else if (filtersBar && filtersBar.contains(ae)) {
        focusToken = { kind: 'filter', el: ae };
      }
    }
    const fallbackFocus = () => {
      const s = $('ac-search');
      if (s && s.isConnected && !s.closest('[hidden]') && s.getClientRects().length) return s;
      return $('control-title');
    };
    const restoreControlFocus = () => {
      if (!focusToken || document.getElementById('connector-config-dialog')?.open) return;
      if (focusToken.kind === 'filter') {
        const el = focusToken.el;
        if (el && el.isConnected && !el.closest('[hidden]') && el.getClientRects().length) return;
        const fb = fallbackFocus();
        if (fb) fb.focus({ preventScroll: true });
        return;
      }
      const cur = document.activeElement;
      if (cur && cur !== document.body && cur.isConnected
          && !box.contains(cur) && !(ctx && ctx.contains(cur)) && !(pagerBox && pagerBox.contains(cur))) {
        return;
      }
      if (focusToken.kind === 'pager') {
        focusListPager(pagerBox, focusToken.dir, liveControl(box) || fallbackFocus());
        return;
      }
      let target = null;
      if (focusToken.kind === 'ctx-clear-host') target = $('control-clear-host');
      else if (focusToken.kind === 'ctx-back') target = $('control-back-connectors');
      else if (focusToken.kind === 'empty-clear') target = box.querySelector('.control-empty button');
      else if (focusToken.kind === 'row') {
        const rowSel = `.control-row[data-agent-id="${CSS.escape(focusToken.agentId)}"]`;
        if (focusToken.actionKind === 'cfg') {
          target = box.querySelector(`${rowSel} .conn-cfg-btn`);
        } else if (focusToken.actionKind === 'wake-target') {
          target = box.querySelector(`${rowSel} .wake-target-btn`)
            || box.querySelector(`${rowSel} .wake-btn`);
        } else {
          target = box.querySelector(`${rowSel} .wake-btn`);
        }
      }
      const finalTarget = (target && target.isConnected && !target.disabled && !target.closest('[hidden]'))
        ? target : fallbackFocus();
      if (finalTarget) finalTarget.focus({ preventScroll: true });
    };

    const conn = root.LyraSpend?.getConnectorsData?.() || null;
    const connErr = Boolean(conn && conn.error);
    const connOk = Boolean(conn && !conn.error && Array.isArray(conn.hosts));
    const connMap = new Map();
    if (connOk) {
      for (const host of conn.hosts) {
        for (const sess of (host.sessions || [])) connMap.set(sess.id, { host, sess });
      }
    }
    box.classList.toggle('no-cfg', connErr);

    const allAgents = stableAgents((S.board.agents || []).filter((a) => a.status === 'admitted'));
    const hostOptions = new Map();
    let mcpCount = 0;
    const enriched = allAgents.map((a) => {
      const connEntry = connOk ? (connMap.get(a.id) || null) : null;
      const hm = controlHostMeta(a, connEntry);
      if (hm.key === 'type:mcp') mcpCount++;
      else if (hm.key) {
        const prev = hostOptions.get(hm.key);
        if (prev) prev.count++;
        else hostOptions.set(hm.key, { key: hm.key, label: hm.label, count: 1 });
      }
      const hc = connEntry ? (connEntry.sess.host_config || { state: 'unreported' }) : null;
      const cfgState = connEntry ? hc.state : (connOk ? 'none' : null);
      const quarantined = Boolean(hc && hc.snapshot && hc.snapshot.guest_isolation && hc.snapshot.guest_isolation.guest_quarantined === true);
      const actKey = activity(a).key;
      const needsAttention = Boolean(
        quarantined
        || cfgState === 'stale' || cfgState === 'invalid' || cfgState === 'offline' || cfgState === 'unreported'
        || actKey === 'offline' || actKey === 'stalled' || actKey === 'needs_input'
      );
      return { a, connEntry, hm, hc, cfgState, quarantined, needsAttention };
    });
    if (connOk) {
      for (const host of conn.hosts) {
        const hk = hostFilterKey(host.host || '');
        const lbl = host.display_name || (host.host ? hostName(host.host) : 'Unknown host');
        if (!hostOptions.has(hk)) hostOptions.set(hk, { key: hk, label: lbl, count: (host.sessions || []).length });
      }
    }

    // Sync filter toolbar controls without clobbering search focus.
    const hostList = [...hostOptions.values()].sort((x, y) => x.label.localeCompare(y.label));
    const hostOpts = [['all', 'All hosts', ''], ...hostList.map((o) => [o.key, `${o.label} (${o.count})`, o.label])];
    if (mcpCount > 0) hostOpts.push(['type:mcp', `Remote MCP (${mcpCount})`, 'Remote MCP']);
    if (CTRL.host !== 'all' && !hostOpts.some(([v]) => v === CTRL.host)) {
      hostOpts.push([CTRL.host, CTRL.hostLabel || CTRL.host, CTRL.hostLabel || CTRL.host]);
    }
    const hostKey = JSON.stringify(hostOpts);
    const hostSel = $('ac-host');
    if (hostSel) {
      if (hostKey !== CTRL.hostSelKey) {
        CTRL.hostSelKey = hostKey;
        clear(hostSel).append(...hostOpts.map(([val, text, lbl]) => h('option', { value: val, 'data-host-label': lbl, text })));
      }
      if (hostSel.value !== CTRL.host) hostSel.value = CTRL.host;
    }
    const stateSel = $('ac-state');
    if (stateSel) {
      const stateWrap = stateSel.closest('.lyra-select') || stateSel;
      stateWrap.hidden = connErr;
      if (stateSel.value !== CTRL.state) stateSel.value = CTRL.state;
    }
    const attBtn = $('ac-attention');
    if (attBtn) {
      attBtn.setAttribute('aria-pressed', String(CTRL.attention));
      attBtn.classList.toggle('is-active', CTRL.attention);
    }
    if (filtersBar) filtersBar.hidden = !allAgents.length;
    syncControlResponsive();

    // Cross-link context bar: removable Host chip + Back to Connectors (Page X)
    if (ctx) {
      const showCtx = CTRL.host !== 'all' || CTRL.returnConnPage != null;
      ctx.hidden = !showCtx;
      clear(ctx);
      if (showCtx) {
        const left = h('div', { class: 'control-ctx-left' });
        if (CTRL.host !== 'all') {
          const activeOpt = hostOpts.find(([v]) => v === CTRL.host);
          const chipLabel = (activeOpt && activeOpt[2]) || CTRL.hostLabel || CTRL.host;
          left.append(h('span', { class: 'control-filter-chip' },
            h('span', { text: 'Host: ' + chipLabel }),
            h('button', {
              type: 'button',
              id: 'control-clear-host',
              class: 'control-chip-x ctl-face is-icon',
              'aria-label': `Remove Host: ${chipLabel} filter`,
              text: '\u00d7',
              onclick: () => {
                CTRL.host = 'all';
                CTRL.hostLabel = '';
                S.controlPage = 1;
                renderControl();
                const hs = $('ac-host');
                const hsTarget = hs && (hs.tabIndex >= 0 ? hs : hs.closest('.lyra-select')?.querySelector('.select-trigger'));
                const target = (hsTarget && hsTarget.getClientRects().length ? hsTarget : null)
                  || (isPhoneView() ? $('ac-filters-toggle') : null)
                  || $('ac-search');
                if (target) target.focus({ preventScroll: true });
              },
            })));
        } else {
          left.append(h('span', { class: 'muted', text: 'Viewing all hosts' }));
        }
        ctx.append(left);
        if (CTRL.returnConnPage != null) {
          const retPage = CTRL.returnConnPage;
          ctx.append(h('button', {
            type: 'button',
            id: 'control-back-connectors',
            class: 'ghost ctl-face control-back-btn',
            text: `\u2190 Back to Connectors (Page ${retPage})`,
            onclick: () => {
              CTRL.returnConnPage = null;
              root.LyraSpend?.setConnectorsPage?.(retPage);
              renderControl();
              goToSection('connectors-title');
            },
          }));
        }
      }
    }

    const q = CTRL.search.trim().toLowerCase();
    const filtered = enriched.filter((item) => {
      if (q) {
        const name = String(item.a.display_name || '').toLowerCase();
        const handle = String(item.a.handle || '').toLowerCase();
        if (!name.includes(q) && !handle.includes(q) && !('@' + handle).includes(q)) return false;
      }
      if (CTRL.host !== 'all' && item.hm.key !== CTRL.host) return false;
      if (!connErr && CTRL.state !== 'all') {
        if (CTRL.state === 'guest_quarantined') { if (!item.quarantined) return false; }
        else if (item.cfgState !== CTRL.state) return false;
      }
      if (CTRL.attention && !item.needsAttention) return false;
      return true;
    });

    CTRL.lastFiltered = filtered.length;
    CTRL.lastTotal = allAgents.length;
    syncControlCount();

    clear(box);
    if (!allAgents.length) {
      S.controlPage = 1;
      renderPagerSlot('senate-control-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Agent control pages', () => {});
      box.append(h('p', { class: 'list-empty', text: 'No admitted agents.' }));
      restoreControlFocus();
      return;
    }
    if (!filtered.length) {
      S.controlPage = 1;
      renderPagerSlot('senate-control-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Agent control pages', () => {});
      box.append(h('div', { class: 'control-empty' },
        h('span', { class: 'muted', text: 'No agents match the active filters.' }),
        h('button', {
          type: 'button',
          class: 'ghost ctl-face',
          text: 'Clear filters',
          onclick: () => {
            CTRL.search = ''; CTRL.host = 'all'; CTRL.hostLabel = ''; CTRL.state = 'all'; CTRL.attention = false;
            S.controlPage = 1;
            const s = $('ac-search'); if (s) s.value = '';
            renderControl();
            if (s && s.isConnected) s.focus({ preventScroll: true });
          },
        })));
      syncControlAria();
      restoreControlFocus();
      return;
    }

    const paged = B.paginate(filtered, S.controlPage || 1, B.LIST_PAGE_SIZE);
    S.controlPage = paged.page;
    const phone = isPhoneView();
    const cellRole = phone ? null : 'cell';
    for (const item of paged.items) {
      const { a, connEntry, hm, hc, quarantined } = item;
      const ctrl = a.control || {};
      const subRow = h('span', { class: 'control-sub' },
        h('span', { class: 'muted clip', text: '@' + a.handle }),
        hm.label ? h('span', { class: 'control-host-chip' + (hm.isMcp ? ' is-mcp' : ''), text: hm.label }) : null);
      let cfgCell = null;
      if (!connErr) {
        const cfgKids = [h('span', { class: 'control-k control-cfg-k', 'aria-hidden': 'true', text: 'Config' })];
        if (connEntry) {
          const [cTone, cLabel] = CTRL_CFG_PILL[hc.state] || CTRL_CFG_PILL.unreported;
          const tip = hc.state === 'stale' ? 'host.json changed since load \u2014 restart needed'
            : hc.state === 'invalid' && hc.invalid_reason ? `Invalid snapshot (${hc.invalid_reason})` : null;
          cfgKids.push(h('button', {
            type: 'button',
            class: 'conn-cfg-btn ctl-face is-compact' + (cTone ? ' ' + cTone : ''),
            'data-session-id': String(a.id),
            'data-config-state': hc.state,
            'data-focus': 'conn-cfg-' + a.id,
            'data-tip': tip,
            'aria-controls': 'connector-config-dialog',
            'aria-expanded': 'false',
            'aria-label': `Configure ${a.display_name || a.handle}: ${cLabel}`,
            text: cLabel,
            onclick: (ev) => root.LyraSpend?.openConfigDrawer?.(connEntry.host, connEntry.sess, ev.currentTarget),
          }));
          if (quarantined) {
            cfgKids.push(h('span', { class: 'pill bad control-quarantine-pill', text: 'Guest quarantined' }));
          }
        } else if (connOk || hm.isMcp) {
          cfgKids.push(h('span', { class: 'control-cfg-dash muted', 'aria-label': 'No Legatus configuration', text: '\u2014' }));
        } else {
          cfgKids.push(h('span', { class: 'muted control-cfg-loading', text: '\u2026' }));
        }
        cfgCell = h('span', { class: 'control-cfg', role: cellRole }, ...cfgKids);
      }
      const wn = wakeNode(ctrl);
      const wakeKey = String(a.id);
      const wakeOpen = phone && !!ctrl.wake_target && CTRL.expandedWake.has(wakeKey);
      if (phone && ctrl.wake_target) {
        const wt = wn.querySelector('.wake-target');
        if (wt) {
          const wakeBtn = h('button', {
            type: 'button',
            class: 'wake-target-btn',
            'aria-expanded': String(wakeOpen),
            'aria-label': (wakeOpen ? 'Collapse wake target: ' : 'Show full wake target: ') + ctrl.wake_target,
            onclick: (ev) => {
              ev.stopPropagation();
              if (CTRL.expandedWake.has(wakeKey)) CTRL.expandedWake.delete(wakeKey);
              else CTRL.expandedWake.add(wakeKey);
              const open = CTRL.expandedWake.has(wakeKey);
              wakeBtn.setAttribute('aria-expanded', String(open));
              wakeBtn.setAttribute('aria-label', (open ? 'Collapse wake target: ' : 'Show full wake target: ') + ctrl.wake_target);
              wakeBtn.closest('.control-wake')?.classList.toggle('is-expanded', open);
            },
          }, wt);
          wn.append(wakeBtn);
        }
      }
      const wBtn = wakeButton(a, 'ghost ctl-face');
      wBtn.setAttribute('aria-label', `Wake ${a.display_name || a.handle}`);
      const nameId = 'ac-name-' + a.id;
      box.append(h('div', {
        class: 'control-row',
        role: phone ? 'listitem' : 'row',
        'aria-labelledby': phone ? nameId : null,
        'data-agent-id': a.id,
        'data-host': hm.key,
      },
        h('span', { class: 'control-who', role: cellRole }, avatar(a, 'sm', { status: presenceDot(a) }),
          h('span', { id: nameId, class: 'control-name' }, h('strong', { class: 'clip', text: a.display_name }), subRow)),
        h('span', { class: 'control-status', role: cellRole },
          h('span', { class: 'control-k', 'aria-hidden': 'true', text: 'Activity' }), statusPill(a)),
        h('span', { class: 'control-consumer', role: cellRole },
          h('span', { class: 'control-k', 'aria-hidden': 'true', text: 'Consumer' }), consumerNode(a)),
        h('span', { class: 'control-wake' + (wakeOpen ? ' is-expanded' : ''), role: cellRole, 'data-tip': ctrl.wake_target || wakeLabel(ctrl) },
          h('span', { class: 'control-k', 'aria-hidden': 'true', text: 'Wake' }), wn),
        cfgCell,
        h('span', { class: 'control-act', role: cellRole }, wBtn)));
    }
    syncControlAria();
    syncControlSelectFaces();
    root.LyraSpend?.syncConfigTriggers?.();
    renderPagerSlot('senate-control-pager', paged.page, paged.pages, filtered.length, B.LIST_PAGE_SIZE,
      'Agent control pages', (p, dir) => {
        S.controlPage = p;
        renderControl();
        focusListPager($('senate-control-pager'), dir, liveControl(box));
      });
    restoreControlFocus();
  }

  // Task #323: the Co-Consul cards stack in the chamber's side column, under the quorum line; a labelled "+" seat
  // control opens #seat-pop, which holds the existing #senate-form. §4a: the two count badges beside the title open the
  // badge editor (#badge-pop). A board refresh rebuilds the seats, the counts, the chart and the invite rows. Keyboard focus stays on the
  // same control by its data-focus key (the roster's convention), or moves to a fallback when that control is gone
  // (jobs #4849: focus used to drop to <body>).
  function keepFocusIn(box) {
    const ae = document.activeElement;
    const sel = ae && ae.closest && ae.closest('.lyra-select')
      ? ae.closest('.lyra-select').querySelector(':scope > select') : null;
    const key = ae && box.contains(ae)
      ? ((ae.dataset && ae.dataset.focus) || (sel && sel.dataset && sel.dataset.focus) || null) : null;
    return (fallback) => {
      if (!key) return;
      const now = document.activeElement;
      if (now && now !== document.body && now.isConnected) return;        // focus already moved somewhere real
      const back = box.querySelector(`[data-focus="${CSS.escape(key)}"]`);
      const to = back && !back.disabled && (back.getClientRects().length || back.closest('.lyra-select')) ? back : fallback;
      if (to) to.focus({ preventScroll: true });
    };
  }

  function renderConsul() {
    const restoreFocus = keepFocusIn($('senate-title').closest('section'));
    const box = $('senate-status');
    const consuls = boardConsuls();
    const multi = Array.isArray(S.board.consuls);
    const seats = multi ? CONSUL_SEATS : 1;
    const full = consuls.length >= seats;
    box.classList.toggle('has-consul', consuls.length > 0);
    $('senate-title').closest('section').dataset.seats = String(consuls.length);
    const plaque = (consul) => {
      const ca = agentById(consul.id) || consul;
      const dot = presenceDot(Object.assign({ status: 'admitted' }, ca));
      return h('div', { class: 'consul-seat', 'data-consul-id': consul.id },
        avatar(ca, 'lg', { role: 'consul', status: dot }),
        h('div', { class: 'consul-name', text: consul.display_name }),
        h('div', { class: 'consul-meta' }, h('span', { class: 'clip', text: '@' + consul.handle }), statusPill(ca)),
        h('button', { type: 'button', class: 'danger ctl-face consul-dismiss', 'data-focus': `dismiss-${consul.id}`, 'aria-label': `Dismiss ${consul.display_name} as Consul`,
          onclick: () => dismissConsul(consul, multi) }, 'Dismiss'));
    };
    const seatName = consuls.length ? 'Appoint a second Consul' : 'Appoint a Consul';
    const seatAdd = () => h('button', { type: 'button', id: 'seat-add', class: 'ghost ctl-face seat-add', 'data-focus': 'seat-add', 'aria-label': seatName,
      'aria-haspopup': 'dialog', 'aria-controls': 'seat-pop', 'aria-expanded': String(POP.open === 'seat'),
      onclick: (ev) => togglePop('seat', ev.currentTarget) }, h('span', { class: 'plus', 'aria-hidden': 'true' }, icon('plus', 14)), h('span', { text: seatName }));
    // With the same number of seats filled, a refresh replaces only the plaques: the "+" keeps its node, and with it any
    // focus or hover (chris #4854). A change in filled seats rebuilds the hall.
    const shape = `${consuls.length}/${seats}`;
    const old = [...box.querySelectorAll('.consul-seat')];
    if (box.dataset.shape === shape && old.length === consuls.length) old.forEach((el, i) => el.replaceWith(plaque(consuls[i])));
    else {
      clear(box);
      box.dataset.shape = shape;
      if (!consuls.length) box.append(h('p', { class: 'seat-empty-note', text: 'No Consul appointed' }), seatAdd());
      else if (!full) box.append(plaque(consuls[0]), seatAdd());
      else box.append(...consuls.map(plaque));
    }
    // The lede is visually hidden (§5) but keeps its copy for screen readers and tests.
    $('senate-lede').textContent = (multi
      ? 'Up to two admitted agents serve together as Co-Consuls. '
      : 'One admitted agent serves as Consul. ')
      + 'Only the Owner appoints or dismisses a Consul, and a dismissed Consul keeps Senator standing. '
      + 'Each Consul may issue one-time agent invites with a recorded reason.';
    if (full) dropSeatPop();
    else {
      ensureSeatPop();
      $('seat-pop-title').textContent = seatName;
      const seated = new Set(consuls.map((c) => c.id));
      const sel = $('senate-agent');
      const keep = sel.value;                                 // the Owner's choice survives board refreshes
      clear(sel);
      const admitted = (S.board.agents || []).filter((a) => a.status === 'admitted' && !seated.has(a.id));
      sel.append(h('option', { value: '', text: admitted.length ? 'Choose an agent' : 'No other admitted agents' }));
      admitted.forEach((a) => sel.append(h('option', { value: a.id, text: `${a.display_name} (@${a.handle})` })));
      sel.value = admitted.some((a) => String(a.id) === keep) ? keep : '';   // ineligible now: choose again
      sel.disabled = !admitted.length;
      $('senate-form').querySelector('button[type="submit"]').disabled = !admitted.length;
    }
    $('senate-seats').textContent = !full ? (multi ? `${consuls.length} of ${CONSUL_SEATS} Consul seats filled.` : '')
      : multi ? 'Both Consul seats are taken. Dismiss a Consul to appoint another.'
        : 'The Consul seat is taken. Dismiss the Consul to appoint another.';
    renderSenateCounts(consuls.length);
    // A refresh rebuilds the seats and counts: re-anchor an open popover (the seat one is gone once the seats are full).
    if (POP.open === 'seat') reanchorPop($('seat-add'));
    else if (POP.open === 'badge') reanchorPop(document.querySelector(`.senate-count.is-${POP.role}`));
    restoreFocus($('senate-status'));
  }

  // The two badges are updated in place, so a board refresh never moves the keyboard or flickers a hovered tooltip
  // (chris #4854, Jobs #4853, §15). One is rebuilt only when it changes kind (button or plain badge); its coin repaints
  // with setRoleBadges like any other.
  function renderSenateCounts(consulCount) {
    const box = $('senate-counts');
    const senators = (S.board.senators || []).filter((x) => x.role !== 'consul').length;
    const editable = badgesEnabled();
    for (const [role, n, one, many] of [['consul', consulCount, 'Consul', 'Consuls'], ['senator', senators, 'Senator', 'Senators']]) {
      let el = box.querySelector(`.senate-count.is-${role}`);
      if (!el || (el.tagName === 'BUTTON') !== editable) {
        const coin = MOD.av && MOD.av.roleMark ? MOD.av.roleMark(role) : null;
        if (coin) coin.removeAttribute('data-tip');
        const kids = [coin, h('span', { class: 'senate-count-n tnum' })];
        const fresh = editable
          ? h('button', { type: 'button', class: `senate-count is-${role}`, 'data-focus': `count-${role}`, 'data-tip': `Edit the ${one} badge`,
            'aria-haspopup': 'dialog', 'aria-controls': 'badge-pop', onclick: (ev) => openBadgeEditor(role, ev.currentTarget) }, ...kids)
          : h('span', { class: `senate-count is-${role}`, role: 'img' }, ...kids);
        if (el) el.replaceWith(fresh); else box.append(fresh);
        el = fresh;
      }
      const label = `${n} ${n === 1 ? one : many}`;
      el.querySelector('.senate-count-n').textContent = String(n);
      el.setAttribute('aria-label', editable ? `${label}. Edit the ${one} badge` : label);
      if (editable) el.setAttribute('aria-expanded', String(POP.open === 'badge' && POP.role === role));
    }
  }

  // --- Task #77: one Senate popover at a time (the seat form or the badge editor) ----------------------------------
  const POP = { open: null, anchor: null, role: null };
  function popEl(kind) { return $(kind === 'seat' ? 'seat-pop' : 'badge-pop'); }

  // §11 (john #4673): the seat popover and its Appoint form are owner-only controls, so they are built here, on the
  // owner render path and only while a seat is free, from an inert <template>; at full seats they are removed.
  function ensureSeatPop() {
    if ($('seat-pop')) return;
    const tpl = $('seat-pop-tpl');
    tpl.after(tpl.content.cloneNode(true));
    bindPopKeys($('seat-pop'), 'seat');
    $('senate-form').addEventListener('submit', submitConsul);
    bindPickToSubmit($('senate-form'));
  }
  function dropSeatPop() {
    const el = $('seat-pop');
    if (!el) return;
    const hadFocus = el.contains(document.activeElement);
    if (POP.open === 'seat') closePop(false);
    el.remove();
    if (hadFocus) $('senate-status').focus({ preventScroll: true });    // the "+" went with the last free seat
  }

  // §5, §7 keyboard route (chris #4714). Tab never moves focus on this board (William's rule), so choosing an agent
  // moves focus to the form's Appoint button, where Enter appoints and Arrow Up returns to the picker. select.js reports
  // every commit (the current value too); a native select on touch reports `change`.
  function bindPickToSubmit(form) {
    const sel = form.querySelector('select'), submit = form.querySelector('button[type="submit"]');
    const go = () => { if (sel.value && !submit.disabled) submit.focus(); };
    sel.addEventListener('change', go);
    sel.addEventListener('lyra-select-commit', go);
    submit.addEventListener('keydown', (ev) => {
      if (ev.key !== 'ArrowUp' || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      const picker = liveControl(form);
      if (picker && picker !== submit) { ev.preventDefault(); picker.focus(); }
    });
  }

  // §4a keyboard route (chris #4714): Arrow Up and Down step between the rows (glyph, colours, buttons) and Left and
  // Right move within one. The glyph picker keeps its own arrows (select.js opens its list), and committing a glyph
  // moves focus to Face.
  function badgeRows() {
    return [[liveControl($('badge-pop').querySelector('.badge-glyph'))], [...$('badge-colors').querySelectorAll('input')],
      [$('badge-reset'), $('badge-save')]].map((row) => row.filter((el) => el && !el.disabled));
  }

  function placePop() {
    if (!POP.open || !POP.anchor) return;
    const el = popEl(POP.open);
    const host = $('senate-title').closest('section');
    const sc = typeof viewportScale === 'function' ? viewportScale() : 1;
    const hr = host.getBoundingClientRect(), ar = POP.anchor.getBoundingClientRect();
    const hostW = hr.width / sc;
    const narrow = hostW < 560;
    el.style.right = narrow ? '8px' : '';                   // CSSOM, never a style attribute string (CSP)
    const width = el.offsetWidth;
    let left = narrow ? 8 : (ar.left - hr.left) / sc + (ar.width / sc) / 2 - width / 2;
    left = Math.max(8, Math.min(left, hostW - width - 8));
    el.style.left = `${Math.round(left)}px`;
    el.style.top = `${Math.round((ar.bottom - hr.top) / sc + 8)}px`;
  }

  function openPop(kind, anchor) {
    // A press on another opener (the other badge, the "+") closes this popover on pointerdown and reopens one on click:
    // the outside press's pending refocus is retired, or it would pull focus back to the old opener (jobs #4758).
    cancelOutsideRefocus();
    if (POP.open && (POP.open !== kind)) closePop(false);
    // Switching badges keeps the popover open: only the new trigger is expanded (john #4673, §4a).
    if (POP.anchor && POP.anchor !== anchor) POP.anchor.setAttribute('aria-expanded', 'false');
    POP.open = kind; POP.anchor = anchor;
    popEl(kind).hidden = false;
    anchor.setAttribute('aria-expanded', 'true');
    placePop();
  }

  function closePop(focus) {
    if (!POP.open) return;
    const anchor = POP.anchor;
    const el = popEl(POP.open);
    if (el) el.hidden = true;
    if (anchor) anchor.setAttribute('aria-expanded', 'false');
    POP.open = null; POP.anchor = null; POP.role = null;
    if (focus && anchor && anchor.isConnected) anchor.focus();
  }

  function reanchorPop(anchor) {
    if (!anchor) { closePop(false); return; }
    const hadFocus = POP.anchor && document.activeElement === POP.anchor;
    POP.anchor = anchor;
    anchor.setAttribute('aria-expanded', 'true');
    placePop();
    if (hadFocus) anchor.focus();
  }

  function focusIn(el) { const t = liveControl(el); if (t) t.focus(); }

  function togglePop(kind, anchor) {
    if (POP.open === kind) { closePop(true); return; }
    openPop(kind, anchor);
    focusIn(popEl(kind));
  }

  function openBadgeEditor(role, anchor) {
    if (POP.open === 'badge' && POP.role === role) { closePop(true); return; }
    const sel = $('badge-role');
    if (sel.value !== role) { sel.value = role; sel.dispatchEvent(new Event('change')); }
    openPop('badge', anchor);
    POP.role = role;
    const glyph = liveControl($('badge-pop').querySelector('.badge-glyph'));
    if (glyph) glyph.focus();
  }

  // An outside press closes the popover (§4a, §5; chris #4680). A press on a control keeps the focus it gives; on plain
  // content (the inscription, the hall), where focus would drop to <body>, focus goes back to the opener. The board's
  // outside-click settling (Dennis #1356) waits for the gesture's own focus change, on touch too.
  const POP_CONTROL = 'a[href], button, input, select, textarea, summary';
  // select.js removes an open list (which holds focus) on pointerdown in the document's capture phase, so who held focus
  // is noted first, in the window's capture phase (john #4775, chris #4779).
  let popHeldFocus = false;

  function bindPopKeys(el, kind) {
    el.addEventListener('keydown', (ev) => {
      // An open custom-select menu takes Escape first (select.js listens on window, after this handler).
      if (ev.key !== 'Escape' || POP.open !== kind || document.querySelector('.select-menu')) return;
      ev.preventDefault(); closePop(true);
    });
  }

  async function submitConsul(ev) {
    ev.preventDefault();
    $('senate-error').textContent = '';
    const pid = $('senate-agent').value;
    if (!pid) { $('senate-error').textContent = 'Select an admitted agent to appoint.'; return; }
    const path = Array.isArray(S.board.consuls) ? '/api/v1/senate/consuls' : '/api/v1/senate/consul';
    try { await api('POST', path, { principal_id: Number(pid) }); schedule({ board: true, convs: true }); }
    catch (e) { $('senate-error').textContent = senateError(e); }
  }

  async function dismissConsul(c, multi) {
    $('senate-error').textContent = '';
    if (!await confirmDialog('dismiss-consul', c)) return;
    try {
      await api('DELETE', multi ? `/api/v1/senate/consuls/${c.id}` : '/api/v1/senate/consul');
      $('senate-status').focus({ preventScroll: true });
      schedule({ board: true, convs: true });
    } catch (e) { $('senate-error').textContent = senateError(e); }
  }

  // --- Stage 5H: Senators ------------------------------------------------------------------------

  const SENATE_ERRORS = {
    consul_active: 'A Consul holds Senator standing. Dismiss them as Consul first.',
    consul_limit_reached: 'Both Consul seats are taken. Dismiss a Consul to appoint another.',
    consul_ambiguous: 'Two Consuls are seated. Dismiss one from its own row.',
    not_consul: 'That agent is no longer a Consul.',
    not_admitted: 'Only an admitted agent can hold Senator standing.',
    no_principal: 'That agent no longer exists.',
  };
  function senateError(e) { return (e && e.data && SENATE_ERRORS[e.data.error]) || (e && e.message) || 'Something went wrong.'; }

  // Task #323: the Senators fill the chamber's benches (renderChamber) and, in the List view, a paged list with Remove.
  // "Appoint Senator" sits in the chamber's header and opens #senator-form under it. The form keeps its node across
  // refreshes, so focus in it survives.
  const SB = { open: false, q: '', page: 1 };

  function renderSenators() {
    const supported = Array.isArray(S.board.senators);          // a server before schema v11 has no Senators
    const addBtn = $('senator-add');
    if (addBtn) addBtn.hidden = !supported;
    if (!supported) {
      clear($('senators'));
      if (SB.open) setSenatorForm(false, false);
      renderPagerSlot('senators-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Senator pages', () => {});
      renderChamber();
      return;
    }
    const ae = document.activeElement;
    const pagerBox = $('senators-pager');
    const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
    const box = $('senators');
    const form = $('senator-form');
    const restoreFocus = keepFocusIn(box);
    clear(box);
    const roster = B.senatorRoster(S.board.senators, boardConsuls().map((c) => c.id));
    renderSenatorFilter(roster.length);
    const q = SB.q.trim().toLowerCase();
    const shown = q ? roster.filter((x) => { const a = agentById(x.id) || x; return `${a.display_name} ${a.handle}`.toLowerCase().includes(q); })
      : roster;
    const paged = B.paginate(shown, SB.page || 1, B.LIST_PAGE_SIZE);
    SB.page = paged.page;
    const items = [];
    if (!roster.length) items.push(h('p', { class: 'list-empty', role: 'listitem', text: 'No Senators appointed.' }));
    else if (!shown.length) items.push(h('p', { class: 'list-empty', role: 'listitem', text: 'No Senators match.' }));
    for (const sen of paged.items) {
      const a = agentById(sen.id) || sen;
      const consul = sen.role === 'consul';
      items.push(h('div', { class: 'senator-row' + (consul ? ' is-consul' : ''), role: 'listitem', 'data-senator-id': sen.id,
        'data-tip': consul ? 'Holds Senator standing as Consul' : null },
        avatar(a, 'md', { status: presenceDot(Object.assign({ status: 'admitted' }, a)), consul }),
        h('span', { class: 'senator-who' },
          h('span', { class: 'senator-name' }, h('strong', { class: 'clip', text: a.display_name }), roleBadge(sen.role)),
          h('span', { class: 'muted senator-sub clip', text: '@' + a.handle })),
        consul ? null : h('button', { type: 'button', class: 'danger ctl-face senator-remove', 'data-focus': `senator-remove-${a.id}`, 'aria-label': `Remove Senator standing from ${a.display_name}`,
          onclick: () => removeSenator(a) }, 'Remove')));
    }
    box.append(...items);
    form.hidden = !SB.open;
    const keep = $('senator-agent').value;
    const sel = clear($('senator-agent'));
    const candidates = B.senatorCandidates(S.board.agents);
    if (!candidates.length) sel.append(h('option', { value: '', text: 'No admitted agents without a role' }));
    candidates.forEach((a) => sel.append(h('option', { value: a.id, selected: String(a.id) === keep, text: `${a.display_name} (@${a.handle})` })));
    sel.disabled = !candidates.length;
    form.querySelector('button[type="submit"]').disabled = !candidates.length;
    renderPagerSlot('senators-pager', paged.page, paged.pages, shown.length, B.LIST_PAGE_SIZE, 'Senator pages',
      (p, dir) => {
        SB.page = p;
        renderSenators();
        focusListPager($('senators-pager'), dir, $('senator-add'));
      });
    if (pagerDir) focusListPager(pagerBox, pagerDir, $('senator-add'));
    else restoreFocus($('senator-add'));
    renderChamber();
  }

  // A filter field appears only above 12 members (§7); no filter chips.
  function renderSenatorFilter(count) {
    const sec = $('senators').closest('section');
    let field = sec.querySelector('.senator-filter');
    if (count <= 12) { if (field) field.remove(); if (SB.q) { SB.q = ''; SB.page = 1; } return; }
    if (!field) {
      field = h('label', { class: 'senator-filter' }, h('span', { class: 'sr-only', text: 'Filter Senators' }),
        h('input', { type: 'search', placeholder: 'Filter Senators', autocomplete: 'off', spellcheck: 'false', value: SB.q,
          oninput: (ev) => { SB.q = ev.target.value; SB.page = 1; renderSenators(); } }));
      $('senators').before(field);
    } else {
      const inp = field.querySelector('input');
      if (inp && document.activeElement !== inp && inp.value !== SB.q) inp.value = SB.q;
    }
  }

  function setSenatorForm(open, focus) {
    SB.open = open;
    const form = $('senator-form');
    form.hidden = !open;
    const add = $('senator-add');
    if (add) { add.classList.toggle('is-open', open); add.setAttribute('aria-expanded', String(open)); }
    if (!focus) return;
    if (open) {
      const target = liveControl(form);
      if (target) target.focus();
    } else if (add) add.focus();
  }

  async function removeSenator(a) {
    $('senator-error').textContent = '';
    if (!await confirmDialog('remove-senator', a)) return;
    try { applySenators(await api('DELETE', `/api/v1/senate/senators/${a.id}`)); }
    catch (e) { $('senator-error').textContent = senateError(e); }
  }

  // POST and DELETE answer {senators}: the block updates at once; the board reload that follows
  // brings every badge (roster, chats, message heads) in line.
  function applySenators(r) {
    if (S.board && r && Array.isArray(r.senators)) {
      S.board.senators = r.senators;
      const roles = new Map(r.senators.map((x) => [x.id, x.role]));
      (S.board.agents || []).forEach((a) => { if (a.role !== 'consul') a.role = roles.get(a.id) || null; });
      renderSenators();
    }
    schedule({ board: true, convs: true });
  }

  function poolMemberChip(a, opts = {}) {
    const { isReporter = false, detected = true, held = !!a.hold } = opts;
    const tip = held ? "Held: it can't report usage until the hold ends" : null;
    return h('li', {
      class: 'pool-member'
        + (isReporter ? ' is-reporter' : '')
        + (detected ? '' : ' is-undetected')
        + (held ? ' is-held' : ''),
      'data-tip': tip,
      oncontextmenu: (ev) => openAgentMenu(ev, a, ev.currentTarget),
    },
    avatar(a, 'xs', { status: presenceDot(a) }),
    h('span', { class: 'clip', text: a.display_name }),
    isReporter ? h('span', { class: 'pool-tag', text: 'Reporter' }) : null,
    held ? h('span', { class: 'pool-tag is-held', text: 'Held' }) : null);
  }

  function poolUsageBlock(p, members, name) {
    const box = h('div', { class: 'pool-usage' });
    const rows = poolMeterRows(p, { withPoolName: name });
    const reporter = members.find((m) => m.id === p.reporter_principal_id);
    if (!rows.length) {
      box.append(h('p', { class: 'pool-wait muted', text: reporter
        ? `Waiting for ${possessive(reporter.name)} first usage report.` : 'No usage reported yet.' }));
      return box;
    }
    rows.forEach((row) => box.append(row));
    if (!p.stale && p.reported_at) {
      box.append(h('p', { class: 'pool-fresh muted' }, 'Reported ', agoNode(p.reported_at)));
    } else if (p.stale) {
      box.classList.add('is-stale');
      const why = reporter && !reporter.online ? `${reporter.name} is offline. ` : '';
      box.append(h('p', { class: 'pool-stale', role: 'note' },
        h('span', { text: `${why}Last report ` }), p.reported_at ? agoNode(p.reported_at) : 'unknown',
        h('span', { text: '. Pick an online member to refresh it.' })));
    }
    return box;
  }

  function poolReporterField(p, members, name) {
    const id = `pool-reporter-${p.id}`;
    const able = members.filter((m) => !m.held);
    const opts = able.length
      ? []
      : [h('option', { value: '', text: 'No member can report', selected: true })];
    let matched = false;
    for (const m of members) {
      const note = m.held ? ' (held)' : !m.online ? ' (offline)' : '';
      const isSel = !m.held && p.reporter_principal_id === m.id;
      if (isSel) matched = true;
      opts.push(h('option', { value: String(m.id), selected: isSel, disabled: m.held, text: m.name + note }));
    }
    if (able.length && !matched) {
      const first = opts.find((opt) => !opt.disabled && opt.value !== '');
      if (first) first.selected = true;
    }
    const sel = h('select', {
      id,
      'data-focus': `reporter-${p.id}`,
      'aria-label': `Usage reporter for ${name}`,
      disabled: able.length < 2,
      onchange: (ev) => setReporter(p, ev.target.value, ev.target, name),
    }, ...opts);
    const field = h('span', {
      class: 'tip pool-reporter-field',
      'data-tip': able.length === 1 ? 'The only member that can report' : null,
    }, sel);
    return h('div', { class: 'pool-reporter' }, h('label', { for: id, text: 'Usage reporter' }), field);
  }

  function localPoolTelemetryBlock(p) {
    const li = p.local_info || {};
    const box = h('div', { class: 'pool-local' });
    const specs = h('dl', { class: 'pool-local-specs' });
    const addSpec = (label, value, opts = {}) => {
      if (!value) return;
      const item = h('div', { class: 'local-spec' + (opts.wide ? ' is-wide' : '') },
        h('dt', { text: label }),
        h('dd', { class: opts.mono ? 'tnum' : '' }, value));
      specs.append(item);
    };
    const modelVal = li.model || li.quant
      ? [
        li.model ? h('span', { class: 'local-model-name', text: li.model }) : null,
        li.quant ? h('span', { class: 'local-quant-tag', text: li.quant }) : null,
      ].filter(Boolean)
      : null;
    addSpec('Model & quant', modelVal, { wide: true });
    addSpec('Engine', li.engine);
    addSpec('Context', formatContextTokens(li.context_tokens), { mono: true });
    const slotsTxt = localSlotsText(li);
    addSpec('Speed', localSpeedNode(li), { mono: true, wide: !slotsTxt });
    if (slotsTxt) {
      addSpec('Slots', slotsTxt, { mono: true });
    }
    if (specs.childNodes.length) box.append(specs);
    const vram = localVramBar(li);
    if (vram) box.append(vram);
    if (!specs.childNodes.length && !vram) {
      box.append(h('p', { class: 'pool-wait muted', text: 'Waiting for local runtime telemetry.' }));
    }
    if (p.reported_at) {
      box.append(h('p', { class: 'pool-fresh muted' }, p.stale ? 'Last seen ' : 'Updated ', agoNode(p.reported_at)));
    }
    return box;
  }

  const POOL_NOTICE_MS = 4000;
  const POOL_NOTICE_FADE_MS = 200;

  function poolNoticeNode(poolId) {
    const entry = S.poolNotices.get(poolId);
    if (!entry || entry.until <= Date.now()) return null;
    return h('p', {
      class: 'pool-notice' + (entry.kind ? ' is-' + entry.kind : '') + (entry.fading ? ' is-fading' : ''),
      role: 'status',
    }, icon('check', 14), h('span', { text: entry.text }));
  }

  function clearPoolNotice(poolId) {
    const entry = S.poolNotices.get(poolId);
    if (entry) {
      clearTimeout(entry.fadeTimer);
      clearTimeout(entry.timer);
      S.poolNotices.delete(poolId);
    }
    const tile = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"]`);
    tile?.querySelector('.pool-notice')?.remove();
  }

  function clearAllPoolNotices() {
    for (const entry of S.poolNotices.values()) {
      clearTimeout(entry.fadeTimer);
      clearTimeout(entry.timer);
    }
    S.poolNotices.clear();
  }

  function showPoolNotice(poolId, text, kind = 'ok') {
    clearPoolNotice(poolId);
    const statusEl = $('pool-status');
    if (statusEl) statusEl.textContent = text;
    const reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    const entry = { text, kind, until: Date.now() + POOL_NOTICE_MS, fading: false, fadeTimer: null, timer: null };
    if (!reduced) {
      entry.fadeTimer = setTimeout(() => {
        if (S.poolNotices.get(poolId) !== entry) return;
        entry.fading = true;
        const node = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"] .pool-notice`);
        if (node) node.classList.add('is-fading');
      }, Math.max(0, POOL_NOTICE_MS - POOL_NOTICE_FADE_MS));
    }
    entry.timer = setTimeout(() => {
      if (S.poolNotices.get(poolId) === entry) clearPoolNotice(poolId);
    }, POOL_NOTICE_MS);
    S.poolNotices.set(poolId, entry);
    const tile = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(poolId))}"]`);
    if (tile) {
      tile.querySelector('.pool-notice')?.remove();
      const node = poolNoticeNode(poolId);
      if (node) tile.append(node);
    }
  }

  let editingPool = null;
  function openPoolDialog(pool, displayName, trigger) {
    const detected = pool.detected_label || pool.label;
    editingPool = { id: pool.id, detected, trigger: trigger || null };
    $('pool-dialog-detected').textContent = `Detected as ${detected}`;
    const input = $('pool-name-input');
    input.value = pool.name || '';
    input.placeholder = detected;
    $('pool-dialog-error').textContent = '';
    $('pool-dialog').showModal();
    input.focus();
    input.select();
  }

  async function savePoolName(poolId, rawName) {
    const cleaned = rawName && rawName.trim() ? rawName.trim() : null;
    try {
      const res = await api('PATCH', `/api/v1/admin/pools/${poolId}`, { name: cleaned });
      const updated = res && res.pool;
      const live = (S.board?.pools || []).find((x) => x.id === poolId);
      if (live && updated) {
        live.name = updated.name;
        live.label = updated.label;
        live.detected_label = updated.detected_label;
        for (const a of (S.board?.agents || [])) {
          if (a.pool && a.pool.id === poolId) {
            a.pool.label = updated.label;
            a.pool.name = updated.name;
            a.pool.detected_label = updated.detected_label;
          }
        }
      }
      $('pool-error').textContent = '';
      showPoolNotice(poolId, 'Pool renamed.');
      root.renderPools();
      renderAgents();
      renderQuotaAlert();
      schedule({ board: true });
      return true;
    } catch (e) {
      if ($('pool-dialog').open) $('pool-dialog-error').textContent = e.message;
      else $('pool-error').textContent = e.message;
      return false;
    }
  }

  function renderPoolCard(p, name) {
    const local = isLocalPool(p);
    const bySince = (p.members || []).filter((m) => m.status === 'admitted').map((m) => {
      const a = agentById(m.id) || m;
      return {
        id: m.id,
        agent: a,
        name: a.display_name || m.display_name,
        online: !!(a.presence && a.presence.online),
        held: Boolean(m.held || a.hold),
        detected: m.detected !== false,
      };
    });
    const chipMembers = bySince.slice().sort((a, b) =>
      (b.id === p.reporter_principal_id) - (a.id === p.reporter_principal_id)
      || a.name.localeCompare(b.name));
    const nameId = `pool-name-${p.id}`;
    const detected = local || p.detected !== false;
    const plan = !local && p.subscription && !norm(p.label).includes(norm(p.subscription)) ? p.subscription : null;
    const low = !local && B.quotaLowInfo(p)?.remaining < 10;
    const pagedChips = B.paginate(chipMembers, S.poolMemberPages[p.id] || 1, B.LIST_PAGE_SIZE);
    S.poolMemberPages[p.id] = pagedChips.page;
    const chips = h('ul', { class: 'pool-members', 'aria-label': `Members of ${name}` },
      ...pagedChips.items.map((m) => poolMemberChip(m.agent, {
        isReporter: !local && m.id === p.reporter_principal_id,
        detected: m.detected,
        held: m.held,
      })));
    if (!chipMembers.length) chips.append(h('li', { class: 'muted', text: 'No members' }));
    const memberScope = 'pool-members-' + p.id;
    const chipsPager = pagedChips.pages > 1
      ? h('div', { class: 'pool-members-pager', 'data-pager-scope': memberScope },
          listPagerFor(pagedChips.page, pagedChips.pages, chipMembers.length, B.LIST_PAGE_SIZE, `${name} member pages`,
            (nextPage, dir) => {
              S.poolMemberPages[p.id] = nextPage;
              root.renderPools();
              focusListPager($('pools')?.querySelector(`[data-pager-scope="${CSS.escape(memberScope)}"]`), dir, liveControl($('pools')));
            }, { compact: true }))
      : null;
    const localOffline = local && p.local_info?.runtime_status === 'offline';
    const localSleeping = local && p.local_info?.runtime_status === 'sleeping';
    return h('article', {
      class: 'pool-tile' + (local ? ' is-local' : '') + (detected ? '' : ' is-legacy') + (low ? ' is-low' : ''),
      'data-pool-id': p.id,
      'data-pool-kind': local ? 'local' : 'cloud',
      'aria-labelledby': nameId,
    },
    h('div', { class: 'pool-head' },
      prov(p.provider, 18, providerName(p.provider)),
      h('h3', { id: nameId, class: 'pool-name', text: name }),
      local ? h('span', { class: 'pill ok local-badge', text: 'Local · Unlimited' }) : null,
      localSleeping ? h('span', { class: 'pill muted', text: 'Sleeping' }) : null,
      localOffline ? h('span', { class: 'pill muted', text: 'Engine offline' }) : null,
      plan ? h('span', { class: 'pill info', text: plan }) : null,
      low ? h('span', { class: 'pill bad', text: 'Quota low' }) : null,
      h('button', {
        type: 'button',
        class: 'icon-btn ctl-face is-icon pool-rename-btn',
        'data-focus': `rename-pool-${p.id}`,
        'aria-label': `Rename ${name}`,
        'data-tip': 'Rename pool',
        onclick: (ev) => openPoolDialog(p, name, ev.currentTarget),
      }, icon('edit', 14))),
    local ? localPoolTelemetryBlock(p) : poolUsageBlock(p, bySince, name),
    chips,
    chipsPager,
    local ? null : poolReporterField(p, bySince, name),
    poolNoticeNode(p.id));
  }

  function renderPools() {
    const boxEl = $('pools');
    const ae = document.activeElement;
    const innerEl = ae && boxEl.contains(ae) ? ae.closest('[data-pager-scope]') : null;
    const innerScope = innerEl?.dataset.pagerScope || null;
    const innerDir = innerScope ? ae.dataset.pagerDir : null;
    const poolsPagerBox = $('pools-pager');
    const poolsDir = ae && poolsPagerBox && poolsPagerBox.contains(ae) ? ae.dataset.pagerDir : null;
    const restoreFocus = keepFocusIn(boxEl);
    const box = clear(boxEl);
    box.className = 'pool-tiles';
    const pools = orderedPools((S.board.pools || []).filter((p) => (p.members || []).some((m) => m.status === 'admitted')));
    const names = poolDisplayNames(S.board.pools || []);
    if (!pools.length) {
      box.append(h('p', { class: 'list-empty pool-empty',
        text: 'No account pools yet. A pool appears when an agent signed in to a subscription checks in.' }));
    }
    const pagedPools = B.paginate(pools, S.poolsPage || 1, B.LIST_PAGE_SIZE);
    S.poolsPage = pagedPools.page;
    for (const p of pagedPools.items) box.append(renderPoolCard(p, names.get(p.id) || p.label));
    const loose = (S.board.agents || [])
      .filter((a) => a.status === 'admitted' && !a.pool)
      .slice()
      .sort((a, b) => a.display_name.localeCompare(b.display_name));
    if (loose.length) {
      const pagedLoose = B.paginate(loose, S.poolsLoosePage || 1, B.LIST_PAGE_SIZE);
      S.poolsLoosePage = pagedLoose.page;
      box.append(h('div', { class: 'pool-loose', 'data-pager-scope': 'pools-loose' },
        h('span', { class: 'pool-loose-head', text: 'Not in a pool' }),
        h('ul', { class: 'pool-members', 'aria-label': 'Agents not in a pool' },
          ...pagedLoose.items.map((a) => poolMemberChip(a))),
        pagedLoose.pages > 1 ? listPagerFor(pagedLoose.page, pagedLoose.pages, loose.length, B.LIST_PAGE_SIZE, 'Unpooled agent pages',
          (p, dir) => {
            S.poolsLoosePage = p;
            root.renderPools();
            focusListPager($('pools')?.querySelector('[data-pager-scope="pools-loose"]'), dir, liveControl($('pools')));
          }, { compact: true }) : null,
        h('p', { class: 'muted pool-loose-why',
          text: 'Their check\u2011ins report no subscription account: an API key, detection turned off, or an older connector.' })));
    } else {
      S.poolsLoosePage = 1;
    }
    renderPagerSlot('pools-pager', pagedPools.page, pagedPools.pages, pools.length, B.LIST_PAGE_SIZE, 'Account pool pages',
      (p, dir) => {
        S.poolsPage = p;
        root.renderPools();
        focusListPager($('pools-pager'), dir, liveControl($('pools')));
      });
    if (poolsDir) focusListPager(poolsPagerBox, poolsDir, liveControl(box));
    else if (innerScope && innerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(innerScope)}"]`), innerDir, liveControl(box));
    else restoreFocus(liveControl(box));
  }

  function poolPickers() {
    return [...$('pools').querySelectorAll('.pool-tile')]
      .map((t) => liveControl(t.querySelector('.pool-reporter')))
      .filter(Boolean);
  }

  function renderAdmin() {
    renderInviteTables();

    const revEl = $('revoked');
    const ae = document.activeElement;
    const revDir = ae && revEl.contains(ae) && ae.closest('[data-pager-scope="admin-revoked"]') ? ae.dataset.pagerDir : null;
    const rev = clear(revEl);
    const revoked = (S.board.agents || []).filter((a) => a.status !== 'admitted');
    const pagedRev = B.paginate(revoked, S.revokedAdminPage || 1, B.LIST_PAGE_SIZE);
    S.revokedAdminPage = pagedRev.page;
    if (!revoked.length) rev.append(h('p', { class: 'list-empty', text: 'No revoked agents.' }));
    for (const a of pagedRev.items) {
      rev.append(listRow(avatar(a, 'sm'), h('strong', { text: a.display_name }), h('span', { class: 'grow muted', text: '@' + a.handle }),
        h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => readmit(a) }, 'Re-admit')));
    }
    if (pagedRev.pages > 1) {
      rev.append(h('div', { 'data-pager-scope': 'admin-revoked' },
        listPagerFor(pagedRev.page, pagedRev.pages, revoked.length, B.LIST_PAGE_SIZE, 'Revoked agent pages',
          (p, dir) => {
            S.revokedAdminPage = p;
            renderAdmin();
            focusListPager($('revoked')?.querySelector('[data-pager-scope="admin-revoked"]'), dir, $('revoked')?.querySelector('button'));
          })));
    }
    if (revDir) focusListPager(rev.querySelector('[data-pager-scope="admin-revoked"]'), revDir, rev.querySelector('button'));

    root.renderPools();
  }

  // Task #77 §6: one Open invites table (the Owner's and the Consuls' open invites, newest first), then the closed
  // Consul invites behind a quiet disclosure (collapsed by default; its state survives refreshes for the session).
  const INV = { closedOpen: false, openPage: 1, closedPage: 1 };
  const INVITE_STATE = { redeemed: ['Redeemed', 'ok'], cancelled: ['Cancelled', ''], expired: ['Expired', ''] };

  function inviteIssuer(i) {
    const by = i.issued_by;
    if (by && by.kind === 'agent') {
      const a = agentById(by.id) || by;
      return h('span', { class: 'invite-by' }, avatar(a, 'xs'), h('span', { class: 'clip', text: '@' + (a.handle || by.handle) }));
    }
    const owner = S.board.owner;
    return h('span', { class: 'invite-by' }, owner ? avatar(Object.assign({ kind: 'owner' }, owner), 'xs') : null, h('span', { text: 'Owner' }));
  }

  function inviteReason(i) {
    if (i.reason) return h('span', { class: 'invite-why', 'data-tip': i.reason, text: i.reason });
    return h('span', { class: 'invite-why muted', text: 'No reason given' });
  }

  function inviteTable(items, open) {
    const cols = open ? ['Invitee', 'Issued by', 'Reason', 'Expires'] : ['Invitee', 'Issued by', 'Reason', 'Issued', 'State'];
    const head = h('tr', {}, ...cols.map((c) => h('th', { scope: 'col', text: c })),
      open ? h('th', { scope: 'col' }, h('span', { class: 'sr-only', text: 'Actions' })) : null);
    const rows = items.map((i) => {
      const name = i.display_name || i.handle || `invite ${i.id}`;
      const who = h('td', { class: 'invite-who' }, h('strong', { class: 'clip', text: name }),
        i.handle ? h('span', { class: 'muted clip', text: '@' + i.handle }) : null,
        i.target_principal_id ? h('span', { class: 'pill info', text: 're-admission' }) : null);
      const cells = [who, h('td', {}, inviteIssuer(i)), h('td', {}, inviteReason(i))];
      if (open) {
        cells.push(h('td', { class: 'num', 'data-tip': fullTime(i.expires_at), text: inviteExpiry(i.expires_at) }),
          h('td', { class: 'act' }, h('button', { type: 'button', class: 'danger ctl-face invite-cancel', 'data-focus': `invite-cancel-${i.id}-${name}`, 'aria-label': `Cancel the invite for ${name}`,
            onclick: () => cancelInvite(i) }, 'Cancel')));
      } else {
        const [label, cls] = INVITE_STATE[i.state] || [i.state, ''];
        cells.push(h('td', { class: 'num', 'data-tip': fullTime(i.created_at), text: shortTime(i.created_at) }),
          h('td', { class: 'state' }, h('span', { class: 'pill' + (cls ? ' ' + cls : ''), text: label })));
      }
      return h('tr', { 'data-invite-id': i.id }, ...cells);
    });
    return h('table', { class: 'invite-table' + (open ? '' : ' is-closed') },
      h('caption', { class: 'sr-only', text: open ? 'Open invites' : 'Closed invites' }), h('thead', {}, head), h('tbody', {}, ...rows));
  }

  function inviteExpiry(t) {
    const d = t - Date.now() / 1000;
    if (d <= 0) return 'expired';
    return d < 3600 ? `in ${Math.max(1, Math.round(d / 60))} min` : `in ${Math.round(d / 3600)} h`;
  }

  function renderInviteTables() {
    const boxEl = $('invites');
    const ae = document.activeElement;
    const pagerScope = ae && boxEl.contains(ae) ? ae.closest('[data-pager-scope]')?.dataset.pagerScope : null;
    const pagerDir = pagerScope ? ae.dataset.pagerDir : null;
    const restoreFocus = keepFocusIn(boxEl);
    const box = clear(boxEl);
    const open = (S.board.invites || []).slice().sort((a, b) => b.created_at - a.created_at || b.id - a.id);
    const closed = (S.board.senate_invites || []).filter((i) => i.state !== 'open').sort((a, b) => b.created_at - a.created_at || b.id - a.id);
    $('invites-count').textContent = String(open.length);
    const pagedOpen = B.paginate(open, INV.openPage || 1, B.LIST_PAGE_SIZE);
    INV.openPage = pagedOpen.page;
    box.append(open.length ? inviteTable(pagedOpen.items, true) : h('p', { class: 'list-empty', text: 'No open invites.' }));
    if (pagedOpen.pages > 1) {
      box.append(h('div', { 'data-pager-scope': 'open-invites' },
        listPagerFor(pagedOpen.page, pagedOpen.pages, open.length, B.LIST_PAGE_SIZE, 'Open invite pages',
          (p, dir) => {
            INV.openPage = p;
            renderInviteTables();
            focusListPager($('invites')?.querySelector('[data-pager-scope="open-invites"]'), dir, $('invites')?.querySelector('.invite-cancel, .invite-disclosure'));
          })));
    }
    const fallback = () => box.querySelector('.invite-cancel, .invite-disclosure');
    if (!closed.length) {
      if (pagerScope && pagerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(pagerScope)}"]`), pagerDir, fallback());
      else restoreFocus(fallback());
      return;
    }
    const label = (INV.closedOpen ? 'Hide' : 'Show') + ' closed invites';
    const toggle = h('button', { type: 'button', class: 'quiet-disclosure invite-disclosure', 'data-focus': 'invite-disclosure', 'aria-expanded': String(INV.closedOpen),
      'aria-controls': 'invites-closed', 'aria-label': `${label}, ${closed.length}`,
      onclick: () => { INV.closedOpen = !INV.closedOpen; renderInviteTables(); $('invites').querySelector('.invite-disclosure').focus(); } },
      h('span', { class: 'quiet-disclosure-chevron', 'aria-hidden': 'true' }, icon('chevron', 12)),
      h('span', { text: label }), h('span', { class: 'conv-group-count', 'aria-hidden': 'true', text: String(closed.length) }));
    const group = h('div', { id: 'invites-closed', class: 'invites-closed', role: 'group', 'aria-label': 'Closed invites' });
    if (INV.closedOpen) {
      const pagedClosed = B.paginate(closed, INV.closedPage || 1, B.LIST_PAGE_SIZE);
      INV.closedPage = pagedClosed.page;
      group.append(inviteTable(pagedClosed.items, false));
      if (pagedClosed.pages > 1) {
        group.append(h('div', { 'data-pager-scope': 'closed-invites' },
          listPagerFor(pagedClosed.page, pagedClosed.pages, closed.length, B.LIST_PAGE_SIZE, 'Closed invite pages',
            (p, dir) => {
              INV.closedPage = p;
              renderInviteTables();
              focusListPager($('invites')?.querySelector('[data-pager-scope="closed-invites"]'), dir, $('invites')?.querySelector('.invite-disclosure'));
            })));
      }
    } else group.hidden = true;
    box.append(toggle, group);
    if (pagerScope && pagerDir) focusListPager(box.querySelector(`[data-pager-scope="${CSS.escape(pagerScope)}"]`), pagerDir, fallback());
    else restoreFocus(fallback());
  }

  async function cancelInvite(i) {
    if (!await confirmDialog('cancel-invite', { id: i.id, display_name: i.display_name || i.handle })) return;
    try { await api('DELETE', `/api/v1/admin/invites/${i.id}`); schedule({ board: true }); }
    catch (e) { $('admin-error').textContent = e.message; }
  }

  async function setReporter(p, value, sel, poolName) {
    if (!value) return;
    $('pool-error').textContent = '';
    const chosenId = Number(value);
    const chosenName = (agentById(chosenId) && agentById(chosenId).display_name)
      || ((p.members || []).find((m) => m.id === chosenId)?.display_name)
      || 'Agent';
    const trigger = sel && sel.closest && sel.closest('.lyra-select')
      ? sel.closest('.lyra-select').querySelector('.select-trigger')
      : null;
    for (const el of [sel, trigger]) if (el) el.setAttribute('aria-busy', 'true');
    try {
      await api('PATCH', `/api/v1/admin/pools/${p.id}`, { reporter_principal_id: chosenId });
      p.reporter_principal_id = chosenId;
      showPoolNotice(p.id, `${chosenName} now reports usage.`);
      schedule({ board: true });
    } catch (e) {
      $('pool-error').textContent = e.message;
      if (sel) sel.value = p.reporter_principal_id != null ? String(p.reporter_principal_id) : '';
    } finally {
      for (const el of [sel, trigger]) if (el) el.removeAttribute('aria-busy');
    }
  }

  // --- Lyra Server Storage ------------------------------------------------------

  function renderStorage(st) {
    shownStorage = st || null;
    const box = clear($('storage'));
    if (!st) { box.append(h('p', { class: 'muted', text: 'Storage information is not available.' })); return; }
    const used = pct(st.used_pct);
    const fill = h('span', { class: 'fill ' + (used >= 90 ? 'bad' : used >= 70 ? 'warn' : 'ok') });
    fill.style.width = Math.max(used, used > 0 ? 0.6 : 0) + '%';
    const quota = `${fmtNum(st.quota_gb, 1)} GB`;
    box.append(h('div', { class: 'storage-head' },
      h('span', { class: 'storage-used' }, fmtBytes(st.total_bytes), h('small', { text: ` used of ${quota}` })),
      h('span', { class: 'muted tnum', text: `${fmtNum(st.used_pct, used < 1 ? 2 : 1)}% of quota, ${fmtBytes(st.free_bytes)} free` })),
      h('div', { class: 'storage-bar' }, h('span', { class: 'track', role: 'img', 'aria-label': `${fmtNum(st.used_pct, 1)}% of the storage quota used` }, fill)));
    const disk = st.host_disk || {};
    const stat = (label, value, sub) => h('div', { class: 'stat' }, h('dt', { text: label }), h('dd', {}, value,
      sub ? h('div', { class: 'stat-sub', text: sub }) : null));
    box.append(h('dl', { class: 'storage-grid' },
      stat('Database', fmtBytes(st.db_bytes), 'SQLite with WAL'),
      stat('Attachments', fmtBytes(st.attachments_bytes), `${fmtNum(st.attachments_count)} files`),
      stat('Orphaned uploads', `${fmtNum(st.orphan_attachments_count)}`, fmtBytes(st.orphan_attachments_bytes)),
      st.cache_bytes > 0 ? stat('Read cache', fmtBytes(st.cache_bytes), 'External storage blocks') : null,
      stat('Backups', fmtBytes(st.backups_bytes), `${fmtNum(st.backups_count)} files` + (st.backup_files_count
        ? `, with ${fmtNum(st.backup_files_count)} shared attachments` : '')),
      stat('Events', fmtNum(st.events_count), 'SSE replay log'),
      stat('Messages', fmtNum(st.messages_count)),
      stat('Host disk', disk.free_bytes != null ? `${fmtBytes(disk.free_bytes)} free` : 'unknown',
        disk.total_bytes != null ? `of ${fmtBytes(disk.total_bytes)}` : null),
      stat('Server uptime', st.uptime_sec != null ? uptime(st.uptime_sec) : 'unknown')));
    box.append(h('p', { class: 'muted note', 'data-tip': st.data_dir, text: `Data directory: ${st.data_dir}` }));
  }

  const CLEANUP_CONFIRM = ['prune_events', 'prune_backups', 'all'];

  // --- Task #258 R6: one cleanup card under the buttons, built from the storage shown before the run, r.storage and
  //     r.cleaned (no backend change). It stays until dismissed or the next run.
  let shownStorage = null;
  let cleanupSeq = 0;
  const CLEANUP_STEPS = { sweep_orphans: ['orphans'], prune_events: ['events'], prune_backups: ['backups'],
    vacuum_wal: ['wal'], all: ['backups', 'events', 'orphans', 'wal'] };
  const CLEANUP_RUNNING = {
    sweep_orphans: ['Cleaning orphaned uploads…', 'Removing uploads that no message uses.'],
    prune_events: ['Pruning old events…', 'Deleting server events older than 7 days.'],
    prune_backups: ['Pruning old backups…', 'Keeping the 5 newest backups.'],
    vacuum_wal: ['Compacting the WAL…', 'Folding the write-ahead log back into the database.'],
    all: ['Running full cleanup…', 'Removing orphaned uploads, pruning events and backups, then compacting the WAL.'],
  };
  const CLEANUP_DONE = { sweep_orphans: 'Orphan cleanup', prune_events: 'Event pruning', prune_backups: 'Backup pruning',
    vacuum_wal: 'WAL compaction', all: 'Full cleanup' };
  const CLEAN_NOTE = { orphans: 'no orphaned uploads', events: 'no events older than 7 days', backups: 'no backups beyond the newest 5' };
  const CARD_ICON = { ok: 'M12 21a9 9 0 100-18 9 9 0 000 18zM8.5 12.5l2.5 2.5 4.5-5',
    clean: 'M12 21a9 9 0 100-18 9 9 0 000 18zM8.5 12.5l2.5 2.5 4.5-5',
    bad: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 7.5v5.5M12 16.5h.01', spin: 'M12 3a9 9 0 109 9' };
  const plural = (n, one, many) => `${fmtNum(n)} ${n === 1 ? one : many}`;

  function cardIcon(kind) {
    const svg = icon('check', 18);
    svg.firstChild.setAttribute('d', CARD_ICON[kind]);
    svg.classList.add('cleanup-ico', 'is-' + kind);
    return svg;
  }

  // One row per step the run covered: { step, n (count, null for the WAL), label, bytes (floored at 0), head }.
  function cleanupRows(action, c, before, after) {
    const delta = (f) => (before && after ? Math.max(0, f(before) - f(after)) : 0);
    return CLEANUP_STEPS[action].map((step) => {
      if (step === 'backups') return { step, n: c.backups_removed || 0, label: c.backups_removed === 1 ? 'old backup removed' : 'old backups removed',
        bytes: delta((x) => x.backups_bytes || 0), head: (n) => `Removed ${plural(n, 'old backup', 'old backups')}` };
      if (step === 'events') return { step, n: c.events_deleted || 0, label: c.events_deleted === 1 ? 'old event deleted' : 'old events deleted',
        bytes: 0, head: (n) => `Deleted ${plural(n, 'old event', 'old events')}` };
      if (step === 'orphans') return { step, n: c.orphans_removed || 0, label: c.orphans_removed === 1 ? 'orphaned upload' : 'orphaned uploads',
        bytes: delta((x) => (x.attachments_bytes || 0) + (x.thumbs_bytes || 0)), head: (n) => `Removed ${plural(n, 'orphaned upload', 'orphaned uploads')}` };
      return { step, n: null, label: 'compacted', bytes: delta((x) => x.db_bytes || 0), head: () => 'Compacted the WAL' };
    });
  }

  function cleanupCard(kind, action, parts) {
    const card = h('div', { id: 'cleanup-card', class: 'cleanup-card is-' + kind, 'data-action': action,
      role: kind === 'bad' ? 'alert' : 'status', 'aria-busy': kind === 'run' ? 'true' : null }, ...parts);
    if (kind !== 'run') {
      card.append(h('button', { type: 'button', class: 'icon-btn ctl-face is-icon cleanup-x', 'aria-label': 'Dismiss cleanup result',
        'data-tip': 'Dismiss', onclick: () => dismissCleanupCard(action) }, icon('close', 14)));
    }
    return card;
  }

  function cardHead(kind, title, sub) {
    return [h('div', { class: 'cleanup-head' }, cardIcon(kind === 'run' ? 'spin' : kind), h('span', { class: 'cleanup-title', text: title })),
      sub ? h('p', { class: 'cleanup-sub', text: sub }) : null];
  }

  function showCleanupCard(card) {
    const slot = $('storage-result');
    const old = slot.querySelector('#cleanup-card');
    // Keep a status card in place while its content changes, so the polite live region is announced reliably.
    if (old && old.getAttribute('role') === 'status' && card.getAttribute('role') === 'status') {
      old.className = card.className;
      old.dataset.action = card.dataset.action;
      if (card.hasAttribute('aria-busy')) old.setAttribute('aria-busy', 'true'); else old.removeAttribute('aria-busy');
      old.replaceChildren(...card.childNodes);
      return old;
    }
    slot.replaceChildren(card);
    return card;
  }

  function dismissCleanupCard(action) {
    clear($('storage-result'));
    const back = document.querySelector(`[data-cleanup="${CSS.escape(action)}"]`);
    if (back && back.getClientRects().length) back.focus({ preventScroll: true });
  }

  function cleanupResultCard(action, r, before) {
    const c = r.cleaned || {};
    const after = r.storage || null;
    const rows = cleanupRows(action, c, before, after);
    const freed = before && after ? Math.max(0, (before.total_bytes || 0) - (after.total_bytes || 0)) : 0;
    const counted = rows.filter((x) => x.n > 0);
    if (!counted.length && freed <= 0) {
      const notes = ['orphans', 'events', 'backups'].filter((k) => CLEANUP_STEPS[action].includes(k)).map((k) => CLEAN_NOTE[k]);
      const list = notes.length > 1 ? `${notes.slice(0, -1).join(', ')} and ${notes[notes.length - 1]}` : notes[0];
      const sub = list ? `${list[0].toUpperCase()}${list.slice(1)}. Nothing was removed.` : 'The WAL had nothing to compact. Nothing was removed.';
      return cleanupCard('clean', action, cardHead('clean', 'Already clean', sub));
    }
    const single = action !== 'all';
    const title = !single && freed > 0 ? `Freed ${fmtBytes(freed)}` : (single ? rows[0] : counted[0] || rows[0]).head(single ? rows[0].n : (counted[0] || rows[0]).n);
    const went = before && after && freed > 0 ? ` Storage went from ${fmtBytes(before.total_bytes)} to ${fmtBytes(after.total_bytes)}.` : '';
    const sub = `${CLEANUP_DONE[action]} finished just now.${single && freed > 0 ? ` Freed ${fmtBytes(freed)}.` : ''}${went}`;
    const parts = cardHead('ok', title, sub);
    if (freed > 0) {
      const kept = Math.max(0, Math.min(100, 100 * (after.total_bytes || 0) / Math.max(1, before.total_bytes || 0)));
      const keptEl = h('span', { class: 'cleanup-kept' });
      const freedEl = h('span', { class: 'cleanup-freed' });
      keptEl.style.width = kept + '%';
      freedEl.style.width = (100 - kept) + '%';
      parts.push(h('div', { class: 'cleanup-bar', role: 'img',
        'aria-label': `Storage went from ${fmtBytes(before.total_bytes)} to ${fmtBytes(after.total_bytes)}` }, keptEl, freedEl));
    }
    parts.push(h('ul', { class: 'cleanup-steps' }, rows.map((x) => h('li', { class: x.n === 0 ? 'is-zero' : null, 'data-step': x.step },
      h('span', {}, x.n == null ? h('b', { text: 'WAL' }) : h('b', { class: 'tnum', text: fmtNum(x.n) }), ' ', x.label),
      x.bytes > 0 ? h('span', { class: 'cleanup-bytes tnum', text: fmtBytes(x.bytes) }) : null))));
    return cleanupCard('ok', action, parts);
  }

  async function runCleanup(action, trigger) {
    const seq = ++cleanupSeq;
    const before = shownStorage;
    const buttons = document.querySelectorAll('[data-cleanup]');
    buttons.forEach((x) => { x.disabled = true; });
    const [title, sub] = CLEANUP_RUNNING[action];
    showCleanupCard(cleanupCard('run', action, cardHead('run', title, sub)));
    let card = null;
    try {
      const r = await api('POST', '/api/v1/admin/cleanup', { action });
      if (seq !== cleanupSeq) return;
      card = cleanupResultCard(action, r, before);
      if (r.storage) {
        storageSnapshot = { data: r.storage, readAt: Date.now() };
        renderStorage(r.storage);
      }
      schedule({ board: true });
    } catch (e) {
      if (seq !== cleanupSeq) return;
      card = cleanupCard('bad', action, [...cardHead('bad', 'Cleanup stopped', e.message),
        h('button', { type: 'button', class: 'ghost ctl-face cleanup-retry', onclick: () => runCleanup(action, trigger) }, 'Try again')]);
    } finally {
      // The buttons stay disabled for the whole run, so no second run can overlap this one.
      buttons.forEach((x) => { x.disabled = false; });
    }
    if (!card) return;
    showCleanupCard(card);
    // Disabling the button dropped its focus; give it back so the keyboard user keeps their place.
    const ae = document.activeElement;
    if ((!ae || ae === document.body) && trigger && trigger.isConnected) trigger.focus({ preventScroll: true });
  }



  let initialized = false;
  function init() {
    if (initialized) return;
    initialized = true;
    $('manage-hooks').addEventListener('click', async () => {
      const session = S.session;
      try {
        await Promise.all([
          MOD.lazy.load('hooks-admin'),
          typeof ensureDrawerResize === 'function' ? ensureDrawerResize() : Promise.resolve(),
        ]);
        if (session === S.session && B.canManageHooks(S.me?.role)) root.LyraHooksAdmin.open();
      } catch (err) { if (session === S.session) toast(err.message, 'bad'); }
    });
    $('badge-role').addEventListener('change', () => {
      $('badge-feedback').textContent = '';
      renderRoleBadges();
    });
    $('role-badge-form').addEventListener('input', onBadgeField);
    $('role-badge-form').addEventListener('change', onBadgeField);
    $('role-badge-form').addEventListener('submit', (ev) => { ev.preventDefault(); saveRoleBadge(false); });
    $('badge-reset').addEventListener('click', () => saveRoleBadge(true));
    $('role-badge-form').addEventListener('keydown', (ev) => {
      if (!/^Arrow(Up|Down|Left|Right)$/.test(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      if (ev.target.closest('.badge-glyph')) return;
      const rows = badgeRows();
      const r = rows.findIndex((row) => row.includes(ev.target));
      if (r < 0) return;
      const c = rows[r].indexOf(ev.target);
      // A vertical key never moves sideways: with no row below (or above), focus stays put (john #4775, chris #4779).
      const next = ev.key === 'ArrowUp' || ev.key === 'ArrowDown' ? rows[r + (ev.key === 'ArrowDown' ? 1 : -1)] || [] : null;
      const target = next ? next[Math.min(c, next.length - 1)] : rows[r][c + (ev.key === 'ArrowRight' ? 1 : -1)];
      ev.preventDefault();
      if (target) target.focus();
    });
    for (const type of ['lyra-select-commit', 'change']) {
      $('badge-glyph').addEventListener(type, () => { const face = $('badge-face'); if (face && !face.disabled) face.focus(); });
    }
    window.addEventListener('pointerdown', () => {
      const pop = POP.open && popEl(POP.open), ae = document.activeElement;
      popHeldFocus = !!pop && !!ae && (pop.contains(ae) || ae === POP.anchor
        || (!!ae.closest('.select-menu') && !!pop.querySelector('.select-trigger[aria-expanded="true"]')));
    }, true);
    document.addEventListener('pointerdown', (ev) => {
      if (!POP.open) return;
      const t = ev.target, pop = popEl(POP.open), anchor = POP.anchor;
      if (pop.contains(t) || (anchor && anchor.contains(t)) || (t.closest && t.closest('.select-menu'))) return;
      const hadFocus = popHeldFocus;
      closePop(false);
      if (hadFocus && anchor) {
        refocusAfterOutsideClick(anchor, ev.pointerId, (ae) => (pop.hidden && pop.contains(ae)) || (ae.tabIndex < 0 && !ae.matches(POP_CONTROL)));
      }
    });
    bindPopKeys($('badge-pop'), 'badge');
    window.addEventListener('resize', () => placePop());
    bindPickToSubmit($('senator-form'));
    $('senator-form').addEventListener('keydown', (ev) => {
      // An open custom-select menu takes Escape first (select.js listens on window, after this handler).
      if (ev.key === 'Escape' && SB.open && !ev.defaultPrevented && !document.querySelector('.select-menu')) {
        ev.preventDefault(); setSenatorForm(false, true);
      }
    });

    $('senator-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      $('senator-error').textContent = '';
      const pid = $('senator-agent').value;
      if (!pid) { $('senator-error').textContent = 'Select an admitted agent to appoint.'; return; }
      try { applySenators(await api('POST', '/api/v1/senate/senators', { principal_id: Number(pid) })); setSenatorForm(false, true); }
      catch (e) { $('senator-error').textContent = senateError(e); }
    });
    $('pool-rename-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!editingPool) return;
      const btn = $('pool-rename-form').querySelector('button[type="submit"]');
      if (btn) btn.disabled = true;
      try {
        if (await savePoolName(editingPool.id, $('pool-name-input').value)) $('pool-dialog').close();
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $('pool-dialog').addEventListener('close', () => {
      const prev = editingPool;
      editingPool = null;
      if (!prev || $('main').hidden) return;
      const fresh = $('pools')?.querySelector(`.pool-tile[data-pool-id="${CSS.escape(String(prev.id))}"] .pool-rename-btn`);
      const back = (prev.trigger && prev.trigger.isConnected) ? prev.trigger : fresh;
      if (back && back.getClientRects().length) back.focus({ preventScroll: true });
    });
    $('pools').addEventListener('keydown', (ev) => {
      if (!/^Arrow(Left|Right)$/.test(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      if (!ev.target.classList || !ev.target.classList.contains('select-trigger')) return;
      const list = poolPickers();
      const i = list.indexOf(ev.target);
      if (i < 0) return;
      ev.preventDefault();
      const next = list[i + (ev.key === 'ArrowRight' ? 1 : -1)];
      if (next) next.focus({ preventScroll: true });
    });
    $('invite-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      $('admin-error').textContent = '';
      const who = $('inv-name').value;
      const handle = $('inv-handle').value;
      try {
        const r = await api('POST', '/api/v1/admin/invites', { display_name: who || null,
          handle: handle || null });
        showInviteCode(r.code, who, handle);
        $('inv-name').value = ''; $('inv-handle').value = '';
        schedule({ board: true });
      } catch (e) { $('admin-error').textContent = e.message; }
    });
    document.querySelectorAll('[data-cleanup]').forEach((b) => b.addEventListener('click', async () => {
      const action = b.dataset.cleanup;
      if (CLEANUP_CONFIRM.includes(action) && !await confirmDialog(action)) return;
      runCleanup(action, b);
    }));
  }

  // --- Task #465 step 2: External storage over WebDAV (Owner-only, lazy inside Senate bundle) --------------------

  const EXT = {
    data: null,
    loading: false,
    editing: false,
    summaryTest: null,            // Panel 3: passed test shown until Done/Pause
    test: null,                   // active setup test snapshot
    draft: null,                  // { url, username, password, moveOverMb, cacheGb }
    error: '',
    roomError: '',
    resumeMissing: null,          // { missing, checked } inline Claude Rule 1 confirmation on Resume
    notice: '',
    busy: false,
    pollTimer: 0,
    testTimer: 0,
    lastQKey: '',
    giveUpDlg: null,
  };

  function extStopTimers() {
    clearTimeout(EXT.pollTimer); EXT.pollTimer = 0;
    clearTimeout(EXT.testTimer); EXT.testTimer = 0;
  }

  function extEnsureSection() {
    let sec = $('external-store-section');
    const storageSec = $('storage')?.closest('section');
    if (!storageSec) return null;
    if (!sec) {
      sec = h('section', { id: 'external-store-section', class: 'admin-section ext-section', 'aria-labelledby': 'external-store-title' },
        h('h2', { id: 'external-store-title', class: 'ext-sr-title', text: 'External storage' }),
        h('div', { id: 'external-store-body', class: 'ext-body' }));
      storageSec.after(sec);
    }
    return sec;
  }

  function extClockHHMM(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }

  function extAgo(ts) {
    if (!ts) return 'recently';
    const sec = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (sec < 45) return 'just now';
    if (sec < 90) return '1 minute ago';
    if (sec < 3600) return `${Math.round(sec / 60)} minutes ago`;
    if (sec < 7200) return '1 hour ago';
    return `${Math.round(sec / 3600)} hours ago`;
  }

  function extMbit(bps) {
    if (!bps || bps <= 0) return '0';
    const mb = bps / 1e6;
    return mb >= 10 ? String(Math.round(mb)) : mb.toFixed(1);
  }

  function extMbLabel(bytes) {
    const mb = Math.round((bytes || 0) / (1024 * 1024));
    return `${fmtNum(mb)} MB`;
  }

  function extGbVal(bytes) {
    const gb = (bytes || 0) / (1024 * 1024 * 1024);
    return Number(gb.toFixed(gb >= 10 ? 1 : 2));
  }

  function extPill(status, mode) {
    if (status === 'connected') return h('span', { class: 'pill ok', text: 'Connected' });
    if (status === 'needs_you') return h('span', { class: 'pill bad', text: 'Needs you' });
    if (status === 'offline') return h('span', { class: 'pill warn', text: 'Offline' });
    if (status === 'returning') return h('span', { class: 'pill ext-pill-info', text: 'Bringing files back' });
    if (status === 'paused' || mode === 'restored') return h('span', { class: 'pill ext-pill-info', text: 'Paused' });
    return null;
  }

  function extDraftFrom(data) {
    const st = data?.store;
    const def = data?.defaults || { move_over_bytes: 10 * 1024 * 1024, cache_bytes: 5 * 1024 * 1024 * 1024 };
    return {
      url: st ? st.url : '',
      username: st ? st.username : '',
      password: '',
      moveOverMb: String(Math.round(((st ? st.move_over_bytes : def.move_over_bytes) || 0) / (1024 * 1024))),
      cacheGb: String(extGbVal(st ? st.cache_bytes : def.cache_bytes)),
    };
  }

  function extBoundChanged(draft, store) {
    if (!store || !draft) return '';
    const normUrl = (draft.url || '').trim().replace(/\/+$/, '') + '/';
    const savedUrl = (store.url || '').trim().replace(/\/+$/, '') + '/';
    if (normUrl !== savedUrl) return 'address';
    if ((draft.username || '').trim() !== store.username) return 'username';
    return '';
  }

  function extProblemCopy(problem, host) {
    const hName = host || 'The storage';
    switch (problem) {
      case 'password':
        return [`${hName} refused the password. Lyra has stopped trying, so it does not get locked out. New files stay on this server.`, 'Enter password', 'edit-pass'];
      case 'certificate':
        return [`${hName} shows a different certificate than the one you trusted. That happens after a renewal, or when someone is intercepting the connection. Lyra sends nothing until you decide.`, 'Compare', 'edit-pass'];
      case 'network':
        return [`${hName} now resolves to a different network or IP address than you confirmed. Lyra sends nothing until you decide.`, 'Review settings', 'edit'];
      case 'key':
        return [`The sealing key on this server is missing or changed. Enter the password again to reconnect ${hName}.`, 'Enter password', 'edit-pass'];
      case 'answers':
        return [`${hName} sent an unexpected answer (redirect, compression, or an invalid range). Lyra stopped until you check the settings.`, 'Review settings', 'edit'];
      case 'folder':
        return [`The folder on ${hName} belongs to another Lyra server. Lyra sends nothing until you check the settings.`, 'Review settings', 'edit'];
      case 'writer':
        return [`Another Lyra server is writing to this folder on ${hName}. Moving and deleting stopped; existing files can still be opened.`, 'Resume', 'resume'];
      case 'write_refused':
        return [`This account is not allowed to write to ${hName}. Moving and deleting stopped; existing files can still be opened.`, 'Review settings', 'edit'];
      case 'full':
        return [`${hName} is full. Moving stopped; reading and deleting continue.`, 'Resume', 'resume'];
      default:
        return [`${hName} needs your attention before Lyra can continue.`, 'Review settings', 'edit'];
    }
  }

  async function extLoad(opts) {
    if (S.role !== 'owner' || isGuest()) return;
    if (EXT.loading && !opts?.force) return;
    EXT.loading = true;
    try {
      const data = await api('GET', '/api/v1/admin/external-store');
      EXT.data = data;
      if (data.active_test && !EXT.test) {
        EXT.test = data.active_test;
        extPollTest(data.active_test.id);
      }
      if (!EXT.editing && !EXT.test && !EXT.summaryTest) renderExternalStore();
      else if (EXT.editing) extUpdateEditMeta();
      extSchedulePoll();
    } catch (e) {
      if (e.name !== 'AbortError' && !EXT.data) {
        EXT.error = e.message || 'Could not load external storage settings.';
        renderExternalStore();
      }
    } finally {
      EXT.loading = false;
    }
  }

  function extSchedulePoll() {
    clearTimeout(EXT.pollTimer);
    if (S.role !== 'owner' || isGuest() || currentTab() !== 'senate' || senateTab() !== 'governance') return;
    const d = EXT.data;
    if (!d || !d.configured) return;
    const active = d.status === 'returning' || d.status === 'offline'
      || (d.status === 'connected' && ((d.stats?.waiting_files || 0) > 0 || d.worker?.activity !== 'idle'));
    if (!active) return;
    EXT.pollTimer = setTimeout(() => extLoad(), 3000);
  }

  async function extPollTest(tid) {
    clearTimeout(EXT.testTimer);
    if (!tid || S.role !== 'owner' || isGuest()) return;
    try {
      const res = await api('GET', '/api/v1/admin/external-store/test/' + tid);
      const t = res.test;
      EXT.test = t;
      if (t.state === 'running') {
        renderExternalStore();
        EXT.testTimer = setTimeout(() => extPollTest(tid), 350);
        return;
      }
      if (t.state === 'question') {
        const qKey = t.id + ':' + (t.question?.kind || '') + ':' + (t.question?.sha256 || '');
        const isNew = qKey !== EXT.lastQKey;
        EXT.lastQKey = qKey;
        renderExternalStore({ focusQuestion: isNew });
        return;
      }
      EXT.lastQKey = '';
      if (t.state === 'passed') {
        EXT.summaryTest = t;
        EXT.test = null;
        EXT.editing = false;
        EXT.draft = null;
        EXT.error = '';
        EXT.roomError = '';
        await extLoad({ force: true });
        renderExternalStore();
        return;
      }
      // failed or cancelled
      EXT.error = t.error || (t.state === 'cancelled' ? '' : 'Storage test failed.');
      EXT.test = t.state === 'failed' ? t : null;
      renderExternalStore();
    } catch (e) {
      if (e.name !== 'AbortError') {
        EXT.error = e.message || 'Lost contact with storage test.';
        EXT.test = null;
        renderExternalStore();
      }
    }
  }

  async function extStartTestOrPatch() {
    if (EXT.busy || !EXT.draft) return;
    const d = EXT.draft;
    const store = EXT.data?.store;
    const moveOver = Math.max(0, Math.round((parseFloat(d.moveOverMb) || 0) * 1024 * 1024));
    const cacheBytes = Math.max(0, Math.round((parseFloat(d.cacheGb) || 0) * 1024 * 1024 * 1024));
    const changed = extBoundChanged(d, store);
    // Spec 8: PATCH updates move_over_bytes and cache_bytes only, without running the 64 MB test.
    if (store && !changed && !d.password && !EXT.data?.problem) {
      EXT.busy = true;
      EXT.error = '';
      renderExternalStore();
      try {
        EXT.data = await api('PATCH', '/api/v1/admin/external-store', { move_over_bytes: moveOver, cache_bytes: cacheBytes });
        EXT.editing = false;
        EXT.draft = null;
        EXT.notice = 'Saved limits.';
      } catch (e) {
        if (e.name !== 'AbortError') EXT.error = e.message || 'Could not save settings.';
      } finally {
        EXT.busy = false;
        renderExternalStore();
      }
      return;
    }
    if (store && changed && !d.password) {
      EXT.error = `You changed the ${changed}, so enter the password again.`;
      renderExternalStore();
      $('ext-pass')?.focus();
      return;
    }
    EXT.busy = true;
    EXT.error = '';
    EXT.roomError = '';
    EXT.notice = '';
    EXT.lastQKey = '';
    let startedId = '';
    try {
      const res = await api('POST', '/api/v1/admin/external-store/test', {
        url: (d.url || '').trim(),
        username: (d.username || '').trim(),
        password: d.password || '',
        move_over_bytes: moveOver,
        cache_bytes: cacheBytes,
      });
      EXT.test = res.test;
      startedId = res.test_id || '';
    } catch (e) {
      if (e.name !== 'AbortError') EXT.error = e.message || 'Could not start storage test.';
    } finally {
      EXT.busy = false;
      renderExternalStore();
      if (startedId) extPollTest(startedId);
    }
  }

  async function extAnswerQuestion(accept, passwordVal) {
    const t = EXT.test;
    if (!t || EXT.busy) return;
    EXT.busy = true;
    EXT.error = '';
    let pollId = '';
    try {
      const body = { accept: !!accept };
      if (accept && t.question?.need_password) body.password = passwordVal || '';
      const res = await api('POST', '/api/v1/admin/external-store/test/' + t.id, body);
      if (!accept) {
        EXT.test = null;
        EXT.lastQKey = '';
      } else {
        EXT.test = res.test;
        pollId = t.id;
      }
    } catch (e) {
      if (e.name !== 'AbortError') EXT.error = e.message || 'Could not submit answer.';
    } finally {
      EXT.busy = false;
      renderExternalStore();
      if (pollId) extPollTest(pollId);
    }
  }

  async function extRunAction(action, body) {
    if (EXT.busy) return;
    EXT.busy = true;
    EXT.error = '';
    EXT.roomError = '';
    EXT.resumeMissing = null;
    EXT.notice = '';
    renderExternalStore();
    let focusQ = false;
    let schedPoll = false;
    try {
      const res = await api('POST', '/api/v1/admin/external-store/' + action, body || {});
      EXT.data = res;
      if (action === 'return' || action === 'pause' || action === 'resume') {
        EXT.editing = false;
        EXT.summaryTest = null;
      }
      schedPoll = true;
    } catch (e) {
      if (e.name !== 'AbortError') {
        const d = e.data || {};
        if (action === 'return' && e.status === 507 && d.needed_bytes != null) {
          EXT.roomError = `Not enough room to bring the files back. ${fmtNum(d.files_count)} ${d.files_count === 1 ? 'file needs' : 'files need'} ${fmtBytes(d.needed_bytes)} here, because backups keep a copy too. ${fmtBytes(d.free_bytes)} is free.`;
        } else if (action === 'resume' && d.error === 'partial_files_missing') {
          EXT.resumeMissing = { missing: d.missing, checked: d.checked };
          focusQ = true;
        } else {
          EXT.error = e.message || `Could not complete ${action}.`;
        }
      }
    } finally {
      EXT.busy = false;
      renderExternalStore({ focusQuestion: focusQ });
      if (schedPoll) extSchedulePoll();
    }
  }

  async function extRemoveConnection() {
    if (EXT.busy) return;
    EXT.busy = true;
    EXT.error = '';
    renderExternalStore();
    try {
      const res = await api('DELETE', '/api/v1/admin/external-store');
      EXT.data = res.external_store;
      EXT.editing = false;
      EXT.draft = null;
      EXT.summaryTest = null;
      const n = res.remaining_objects_count || 0;
      EXT.notice = n > 0
        ? `External storage removed. ${fmtNum(n)} stored ${n === 1 ? 'object remains' : 'objects remain'} referenced by older backups and can be deleted by hand once those expire.`
        : 'External storage removed.';
    } catch (e) {
      if (e.name !== 'AbortError') EXT.error = e.message || 'Could not remove external storage.';
    } finally {
      EXT.busy = false;
      renderExternalStore();
    }
  }

  function extOpenGiveUpDialog() {
    const stats = EXT.data?.stats || {};
    const lostN = stats.give_up_lost_count ?? stats.stored_files ?? 0;
    const backupN = stats.restore_from_backup_count || 0;
    if (EXT.giveUpDlg) EXT.giveUpDlg.remove();
    const errNode = h('p', { class: 'error', role: 'alert' });
    const input = h('input', {
      id: 'ext-giveup-input', type: 'text', inputmode: 'numeric', autocomplete: 'off',
      'aria-label': `Type ${lostN} to confirm`,
    });
    const confirmBtn = h('button', {
      type: 'button', class: 'ext-giveup-btn ctl-face', disabled: true,
      onclick: async () => {
        if (input.value.trim() !== String(lostN)) return;
        confirmBtn.disabled = true;
        errNode.textContent = '';
        try {
          const res = await api('POST', '/api/v1/admin/external-store/give-up', { confirm_count: lostN });
          EXT.data = res;
          EXT.editing = false;
          EXT.draft = null;
          dlg.close();
          renderExternalStore();
        } catch (e) {
          if (e.name !== 'AbortError') {
            errNode.textContent = e.message || 'Could not mark files as lost.';
            confirmBtn.disabled = input.value.trim() !== String(lostN);
          }
        }
      },
    }, `Give up ${fmtNum(lostN)} ${lostN === 1 ? 'file' : 'files'}`);
    input.addEventListener('input', () => {
      confirmBtn.disabled = input.value.trim() !== String(lostN);
    });
    const dlg = h('dialog', { id: 'ext-giveup-dialog', class: 'ext-giveup-dlg', 'aria-labelledby': 'ext-giveup-heading' },
      h('h3', { id: 'ext-giveup-heading', text: `Give up ${fmtNum(lostN)} ${lostN === 1 ? 'file' : 'files'}?` }),
      h('p', { class: 'muted', text: 'Nobody can open them any more. Their messages stay, and the files are marked "No longer available".' }),
      backupN > 0 ? h('p', { class: 'muted', text: `${fmtNum(backupN)} more ${backupN === 1 ? 'file still has' : 'files still have'} a copy in the backups here. Lyra brings those back first.` }) : null,
      h('p', { class: 'muted', text: 'If the storage might come back, choose Cancel and leave it offline.' }),
      h('label', { class: 'ext-giveup-label', for: 'ext-giveup-input', text: `Type ${lostN} to confirm` }),
      input,
      errNode,
      h('div', { class: 'ext-actions' },
        confirmBtn,
        h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => dlg.close() }, 'Cancel')));
    dlg.addEventListener('close', () => { dlg.remove(); if (EXT.giveUpDlg === dlg) EXT.giveUpDlg = null; });
    document.body.append(dlg);
    EXT.giveUpDlg = dlg;
    dlg.showModal();
    input.focus();
  }

  function extRenderSteps(steps) {
    if (!steps || !steps.length) return null;
    const shown = steps.filter((s) => s.status !== 'pending');
    if (!shown.length) return null;
    return h('ul', { id: 'ext-steps', class: 'ext-steps' }, ...shown.map((s) => {
      const mark = s.status === 'done' ? '✓' : s.status === 'failed' ? '✕' : '…';
      return h('li', { class: 'ext-step is-' + s.status },
        h('span', { class: 'ext-step-mark', 'aria-hidden': 'true', text: mark }),
        h('span', { text: s.label }),
        s.detail && s.status === 'failed' ? h('span', { class: 'ext-step-detail', text: ' — ' + s.detail }) : null);
    }));
  }

  function extRenderQuestion(test) {
    const q = test?.question;
    if (!q) return null;
    let title = '', lines = [], acceptLabel = 'Continue';
    let fp = null;
    if (q.kind === 'private_network') {
      title = 'This address is on a private network';
      lines.push('Continue only if this is your own storage. Lyra will connect to it on a private network only. If the name ever points to a public address, Lyra stops and asks you.');
      if (q.plain_http) lines.push('The password and files cross your network unencrypted.');
      if (q.tailscale) lines.push('If this is a Tailscale address, Tailscale encrypts the connection.');
      acceptLabel = 'Continue';
    } else if (q.kind === 'certificate') {
      title = q.changed ? 'The server shows a different certificate' : 'No known authority has signed this certificate';
      lines.push('That is normal for a NAS at home. Compare the SHA-256 fingerprint with the one your NAS shows. Lyra will accept only this certificate.');
      fp = h('pre', { class: 'ext-fp', text: q.fingerprint || q.sha256 });
      acceptLabel = 'Trust this certificate';
    } else if (q.kind === 'existing_folder') {
      const n = q.count || 0;
      title = `This folder already has ${fmtNum(n)} ${n === 1 ? 'file' : 'files'} that this server is missing`;
      lines.push('They were stored by this server earlier, or by a copy of it. Use the folder only if no other Lyra server still works in it. Lyra then reads each file once, and it opens again as soon as it has been checked.');
      acceptLabel = 'Use this folder';
    } else if (q.kind === 'missing_files') {
      title = `${fmtNum(q.missing)} of ${fmtNum(q.checked)} checked files are missing`;
      lines.push('Continue only if you know why those files are gone from the storage.');
      acceptLabel = 'Continue';
    }
    let pwInput = null;
    if (q.need_password) {
      pwInput = h('input', {
        id: 'ext-q-pass', type: 'password', autocomplete: 'current-password',
        placeholder: 'Enter password to confirm', 'aria-label': 'Password',
      });
    }
    return h('div', { class: 'ext-question', role: 'status', 'aria-live': 'polite', tabindex: '-1' },
      h('strong', { class: 'ext-q-title', text: title }),
      ...lines.map((txt) => h('p', { class: 'ext-q-text', text: txt })),
      fp,
      pwInput,
      h('div', { class: 'ext-actions' },
        h('button', { type: 'button', class: 'primary ctl-face', disabled: EXT.busy,
          onclick: () => extAnswerQuestion(true, pwInput ? pwInput.value : undefined) }, acceptLabel),
        h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy,
          onclick: () => extAnswerQuestion(false) }, 'Cancel')));
  }

  function extUpdateEditMeta() {
    const hint = $('ext-pass-hint');
    const saveBtn = $('ext-save-btn');
    if (!hint || !EXT.draft || !EXT.data?.store) return;
    const ch = extBoundChanged(EXT.draft, EXT.data.store);
    if (ch && !EXT.draft.password) {
      hint.textContent = `You changed the ${ch}, so enter the password again.`;
      hint.className = 'ext-field-hint is-warn';
    } else {
      hint.textContent = 'Encrypted on this server and never shown again.';
      hint.className = 'ext-field-hint muted';
    }
    if (saveBtn) {
      saveBtn.textContent = (!ch && !EXT.draft.password && !EXT.data.problem) ? 'Save' : 'Test and save';
    }
  }

  function extRenderForm(box, data, opts) {
    const store = data?.store;
    const isEdit = !!store;
    if (!EXT.draft) EXT.draft = extDraftFrom(data);
    const d = EXT.draft;
    const test = EXT.test;
    const running = test && (test.state === 'running' || test.state === 'question');

    const head = h('div', { class: 'ext-head' },
      h('span', { class: 'ext-title', text: 'External storage' }),
      isEdit ? extPill(data.status, store.mode) : null);
    box.append(head);

    // Panel 2 / Panel 12 focused question view when already past resolve step
    if (test && test.state === 'question' && (test.question?.kind === 'certificate' || test.question?.kind === 'existing_folder')) {
      box.append(extRenderSteps(test.steps), extRenderQuestion(test));
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      if (opts?.focusQuestion) box.querySelector('.ext-question')?.focus();
      return;
    }

    const urlInput = h('input', {
      id: 'ext-url', type: 'url', value: d.url, placeholder: 'https://nas.example/dav',
      disabled: !!running, autocomplete: 'off',
      oninput: (ev) => { d.url = ev.target.value; extUpdateEditMeta(); },
    });
    const userInput = h('input', {
      id: 'ext-user', type: 'text', value: d.username, placeholder: 'lyra',
      disabled: !!running, autocomplete: 'username',
      oninput: (ev) => { d.username = ev.target.value; extUpdateEditMeta(); },
    });
    const passInput = h('input', {
      id: 'ext-pass', type: 'password', value: d.password,
      placeholder: isEdit ? 'Leave blank to keep saved password' : '',
      disabled: !!running, autocomplete: 'new-password',
      oninput: (ev) => { d.password = ev.target.value; extUpdateEditMeta(); },
    });
    const moveInput = h('input', {
      id: 'ext-move-over', type: 'number', min: '0', step: '1', value: d.moveOverMb,
      disabled: !!running,
      oninput: (ev) => { d.moveOverMb = ev.target.value; },
    });
    const cacheInput = h('input', {
      id: 'ext-cache', type: 'number', min: '0', step: '0.5', value: d.cacheGb,
      disabled: !!running,
      oninput: (ev) => { d.cacheGb = ev.target.value; },
    });

    const changed = extBoundChanged(d, store);
    const passHint = h('div', {
      id: 'ext-pass-hint',
      class: 'ext-field-hint ' + (isEdit && changed && !d.password ? 'is-warn' : 'muted'),
      text: isEdit && changed && !d.password
        ? `You changed the ${changed}, so enter the password again.`
        : 'Encrypted on this server and never shown again.',
    });

    const form = h('form', {
      class: 'ext-form',
      onsubmit: (ev) => { ev.preventDefault(); extStartTestOrPatch(); },
    },
      h('div', { class: 'ext-field' },
        h('label', { for: 'ext-url', text: 'Address (WebDAV)' }),
        urlInput,
        h('div', { class: 'ext-field-hint muted', text: 'A NAS, OpenList or AList, Nextcloud, or any other WebDAV server.' })),
      h('div', { class: 'ext-row2' },
        h('div', { class: 'ext-field' }, h('label', { for: 'ext-user', text: 'User' }), userInput),
        h('div', { class: 'ext-field' }, h('label', { for: 'ext-pass', text: 'Password' }), passInput, passHint)),
      h('div', { class: 'ext-row2' },
        h('div', { class: 'ext-field' },
          h('label', { for: 'ext-move-over', text: 'Move files over' }),
          h('div', { class: 'ext-unit-wrap' }, moveInput, h('span', { class: 'ext-unit muted', text: 'MB' }))),
        h('div', { class: 'ext-field' },
          h('label', { for: 'ext-cache', text: 'Read cache here' }),
          h('div', { class: 'ext-unit-wrap' }, cacheInput, h('span', { class: 'ext-unit muted', text: 'GB' })))),
      !running ? h('div', { class: 'ext-actions' },
        h('button', { id: 'ext-save-btn', type: 'submit', class: 'primary ctl-face', disabled: EXT.busy },
          isEdit && !changed && !d.password && !data.problem ? 'Save' : 'Test and save'),
        isEdit ? h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => {
          EXT.editing = false; EXT.draft = null; EXT.test = null; EXT.error = ''; renderExternalStore();
        } }, 'Cancel') : null) : null);

    box.append(form);
    if (test) box.append(extRenderSteps(test.steps));
    if (test && test.state === 'question') {
      box.append(extRenderQuestion(test));
      if (opts?.focusQuestion) box.querySelector('.ext-question')?.focus();
    }
    if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));

    // Panel 4 bottom: Going back controls
    if (isEdit && !running) {
      const storedCount = data.stats?.stored_files || 0;
      const hasActive = storedCount > 0 || (data.stats?.waiting_files || 0) > 0;
      const divider = h('div', { class: 'ext-foot' });
      if (storedCount > 0) {
        divider.append(
          h('p', { class: 'muted ext-foot-note', text: 'To stop using external storage, bring the files back first.' }),
          h('div', { class: 'ext-actions' },
            h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy,
              onclick: () => extRunAction('return') }, 'Bring files back'),
            h('button', { type: 'button', class: 'ext-danger-ghost ctl-face', disabled: EXT.busy,
              onclick: () => extOpenGiveUpDialog() }, 'The storage is lost')));
      } else {
        divider.append(
          h('p', { class: 'muted ext-foot-note', text: hasActive ? 'No files are stored only on external storage.' : 'Disconnect external storage from this server.' }),
          h('div', { class: 'ext-actions' },
            h('button', { type: 'button', class: 'ext-danger-ghost ctl-face', disabled: EXT.busy,
              onclick: () => extRemoveConnection() }, 'Remove connection')));
      }
      if (EXT.roomError) divider.append(h('p', { class: 'error', role: 'alert', text: EXT.roomError }));
      box.append(divider);
    }
  }

  function extRenderResumeMissing() {
    if (!EXT.resumeMissing) return null;
    return h('div', { class: 'ext-question', role: 'status', tabindex: '-1' },
      h('strong', { class: 'ext-q-title', text: `${fmtNum(EXT.resumeMissing.missing)} of ${fmtNum(EXT.resumeMissing.checked)} checked files are missing` }),
      h('p', { class: 'ext-q-text', text: 'Resume only if you know why those files are gone from the storage.' }),
      h('div', { class: 'ext-actions' },
        h('button', { type: 'button', class: 'primary ctl-face', disabled: EXT.busy,
          onclick: () => extRunAction('resume', { confirm_missing: true }) }, 'Resume anyway'),
        h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => { EXT.resumeMissing = null; renderExternalStore(); } }, 'Cancel')));
  }

  function renderExternalStore(opts) {
    const sec = extEnsureSection();
    if (!sec) return;
    const isOwner = S.role === 'owner' && !isGuest() && !!S.board;
    const wasUnavail = sec.dataset.govUnavailable === '1';
    sec.dataset.govUnavailable = isOwner ? '' : '1';
    if (!isOwner) {
      sec.hidden = true;
      extStopTimers();
      if (!wasUnavail) syncGovNav();
      return;
    }
    sec.hidden = false;
    if (wasUnavail) syncGovNav();

    const box = clear($('external-store-body'));
    if (!EXT.data) {
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      else box.append(h('p', { class: 'muted', text: 'Loading external storage…' }));
      if (!EXT.loading) extLoad();
      return;
    }

    const data = EXT.data;
    const st = data.store;
    const stats = data.stats || {};
    const worker = data.worker || {};

    // Panel 3: Tested and saved summary
    if (EXT.summaryTest && st) {
      const t = EXT.summaryTest;
      const upM = extMbit(t.speed_up_bps);
      const downM = extMbit(t.speed_down_bps);
      box.append(
        h('div', { class: 'ext-head' },
          h('span', { class: 'ext-title', text: 'External storage' }),
          extPill(data.status, st.mode)),
        extRenderSteps(t.steps),
        h('p', { class: 'ext-summary-line', text: `Speed: ${upM} Mbit/s to the storage, ${downM} Mbit/s back. A video from there loads at up to ${downM} Mbit/s.` }),
        t.recovered_count > 0 ? h('p', { class: 'ext-summary-line', text: `Recovered ${fmtNum(t.recovered_count)} existing ${t.recovered_count === 1 ? 'file' : 'files'} from this folder.` }) : null,
        h('p', { class: 'muted ext-summary-note', text: `Files over ${extMbLabel(st.move_over_bytes)} start moving now, and each one stays here for another day. Once older backups expire, ${st.host} has the only copy, so back it up too.` }),
        h('div', { class: 'ext-actions' },
          h('button', { type: 'button', class: 'primary ctl-face', onclick: () => { EXT.summaryTest = null; renderExternalStore(); } }, 'Done'),
          h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => extRunAction('pause') }, 'Pause')));
      return;
    }

    // Panel 1 (unconfigured) or Panel 4 (editing)
    if (!data.configured || EXT.editing) {
      extRenderForm(box, data, opts);
      if (EXT.notice) box.append(h('p', { class: 'muted ext-notice', role: 'status', text: EXT.notice }));
      return;
    }

    // Panel 6: Needs you (stopped on purpose)
    if (data.status === 'needs_you') {
      const [msg, btnLabel, act] = extProblemCopy(data.problem, st.host);
      box.append(
        h('div', { class: 'ext-head' },
          h('span', { class: 'ext-title', text: 'External storage' }),
          extPill('needs_you'),
          h('div', { class: 'ext-head-acts' },
            h('button', { type: 'button', class: 'primary ctl-face', disabled: EXT.busy,
              onclick: () => {
                if (act === 'resume') extRunAction('resume');
                else { EXT.editing = true; EXT.draft = extDraftFrom(data); renderExternalStore(); if (act === 'edit-pass') $('ext-pass')?.focus(); }
              } }, btnLabel))),
        h('p', { class: 'ext-problem-text', text: msg }),
        extRenderResumeMissing());
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      if (EXT.resumeMissing && opts?.focusQuestion) box.querySelector('.ext-question')?.focus();
      return;
    }

    // Panel 7: Bringing files back
    if (data.status === 'returning') {
      const doneN = worker.files_done || 0;
      const totalN = worker.files_total || Math.max(doneN + (stats.stored_files || 0), stats.stored_files || 0);
      const totalB = worker.bytes_total || Math.max((worker.bytes_done || 0) + (stats.stored_bytes || 0), stats.stored_bytes || 1);
      const doneB = Math.min(totalB, (worker.bytes_done || 0) + (worker.current_done_bytes || 0));
      const pctW = Math.max(4, Math.min(100, Math.round(100 * doneB / Math.max(1, totalB))));
      const bar = h('div', { class: 'ext-progress' }, h('span', { style: `width:${pctW}%` }));
      box.append(
        h('div', { class: 'ext-head' },
          h('span', { class: 'ext-title', text: 'External storage' }),
          extPill('returning'),
          h('div', { class: 'ext-head-acts' },
            h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy,
              onclick: () => extRunAction('stop-return') }, 'Stop'))),
        bar,
        h('p', { class: 'muted ext-sub', text: `${fmtNum(doneN)} of ${fmtNum(totalN)} files, ${fmtBytes(doneB)} of ${fmtBytes(totalB)}. A file leaves the storage only after its copy here has been checked.` }));
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      return;
    }

    // Panel 11: Restored from a backup (mode === 'restored')
    if (st.mode === 'restored') {
      box.append(
        h('div', { class: 'ext-head' },
          h('span', { class: 'ext-title', text: 'External storage' }),
          extPill('paused', 'restored')),
        extRenderResumeMissing()
        || h('div', { class: 'ext-question', role: 'status' },
          h('strong', { class: 'ext-q-title', text: 'This server was restored from a backup' }),
          h('p', { class: 'ext-q-text', text: `Files on ${st.host} can be opened. Lyra doesn't move or delete anything there yet. Resume only after the old server is switched off, or both would work in the same folder.` }),
          h('div', { class: 'ext-actions' },
            h('button', { type: 'button', class: 'primary ctl-face', disabled: EXT.busy,
              onclick: () => extRunAction('resume') }, 'Resume'),
            h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy,
              onclick: () => extRunAction('pause') }, 'Not now'))));
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      if (opts?.focusQuestion) box.querySelector('.ext-question')?.focus();
      return;
    }

    // Panel 10: Offline (Lyra carries on by itself)
    if (data.status === 'offline') {
      const reason = data.offline_reason;
      const is429 = reason === 'rate_limited';
      let msg;
      if (reason === 'marker_missing') {
        msg = `${st.host} answers, but Lyra's folder isn't there. Is a disk not mounted? Nothing is written or deleted until it is back. Lyra checks every minute and then carries on by itself.`;
      } else if (is429) {
        msg = `${st.host} is refusing sign-ins for a few minutes. Lyra tries again at ${extClockHHMM(data.retry_at)}. Trying earlier would make it take longer.`;
      } else if (reason === 'auth_retry') {
        msg = `${st.host} refused the password. Lyra tries once more at ${extClockHHMM(data.retry_at)} before stopping.`;
      } else {
        msg = `Can't reach ${st.host} right now. Lyra checks every minute and carries on when it is back.`;
      }
      box.append(
        h('div', { class: 'ext-head' },
          h('span', { class: 'ext-title', text: 'External storage' }),
          extPill('offline'),
          h('div', { class: 'ext-head-acts' },
            !is429 ? h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy,
              onclick: () => extRunAction('retry') }, 'Try now') : null,
            h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => {
              EXT.editing = true; EXT.draft = extDraftFrom(data); renderExternalStore();
            } }, 'Edit'))),
        h('p', { class: 'muted ext-sub', text: msg }));
      if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
      return;
    }

    // Panel 5: Connected (or Paused)
    const isPaused = data.status === 'paused';
    const tile = (label, val, sub) => h('div', { class: 'ext-stat' },
      h('dt', { text: label }),
      h('dd', {}, h('span', { class: 'ext-stat-val', text: val }), sub ? h('span', { class: 'ext-stat-sub', text: sub }) : null));
    box.append(
      h('div', { class: 'ext-head' },
        h('span', { class: 'ext-title', text: 'External storage' }),
        extPill(data.status, st.mode),
        h('div', { class: 'ext-head-acts' },
          isPaused
            ? h('button', { type: 'button', class: 'primary ctl-face', disabled: EXT.busy, onclick: () => extRunAction('resume') }, 'Resume')
            : h('button', { type: 'button', class: 'ghost ctl-face', disabled: EXT.busy, onclick: () => extRunAction('pause') }, 'Pause'),
          h('button', { type: 'button', class: 'ghost ctl-face', onclick: () => {
            EXT.editing = true; EXT.draft = extDraftFrom(data); renderExternalStore();
          } }, 'Edit'))),
      h('p', { class: 'muted ext-sub', text: isPaused
        ? `${st.host}, paused. Files already stored there can still be opened.`
        : `${st.host}, checked ${extAgo(data.last_checked_at)}. New files over ${extMbLabel(st.move_over_bytes)} move there after they are sent.` }));

    if (!isPaused && (worker.activity === 'moving' || (stats.waiting_files || 0) > 0)) {
      const doneB = worker.current_done_bytes || 0;
      const totB = worker.current_total_bytes || stats.waiting_bytes || 1;
      const pctW = Math.max(4, Math.min(100, Math.round(100 * doneB / Math.max(1, totB))));
      box.append(
        h('div', { class: 'ext-progress' }, h('span', { style: `width:${pctW}%` })),
        h('p', { class: 'muted ext-sub', text: `Moving 1 of ${fmtNum(Math.max(1, stats.waiting_files || 1))} ${stats.waiting_files === 1 ? 'file' : 'files'}, ${fmtBytes(doneB)} of ${fmtBytes(totB)}` }));
    }

    box.append(h('dl', { class: 'ext-stats' },
      tile('Stored there', fmtBytes(stats.stored_bytes || 0), `${fmtNum(stats.stored_files || 0)} ${stats.stored_files === 1 ? 'file' : 'files'}`),
      tile('Waiting to move', fmtBytes(stats.waiting_bytes || 0), `${fmtNum(stats.waiting_files || 0)} ${stats.waiting_files === 1 ? 'file' : 'files'}`),
      tile('Read cache here', fmtBytes(stats.cache_bytes || 0), `of ${fmtBytes(stats.cache_limit_bytes || 0)}`),
      tile('Leaves this server later', fmtBytes(stats.leaves_later_bytes || 0), 'when older backups expire')));

    if (stats.damaged_files > 0) {
      box.append(h('p', { class: 'ext-problem-text', text: `${fmtNum(stats.damaged_files)} ${stats.damaged_files === 1 ? 'file failed' : 'files failed'} the read-back check on ${st.host}.` }));
    }
    if (EXT.resumeMissing) {
      box.append(extRenderResumeMissing());
      if (opts?.focusQuestion) box.querySelector('.ext-question')?.focus();
    }
    if (EXT.roomError) box.append(h('p', { class: 'error', role: 'alert', text: EXT.roomError }));
    if (EXT.error) box.append(h('p', { class: 'error', role: 'alert', text: EXT.error }));
    if (EXT.notice) box.append(h('p', { class: 'muted ext-notice', role: 'status', text: EXT.notice }));
  }

  function renderBody(storage) {
    const hooksSec = $('manage-hooks').closest('section');
    const hooksAvail = B.canManageHooks(S.me?.role);
    hooksSec.dataset.govUnavailable = hooksAvail ? '' : '1';
    if (!hooksAvail) hooksSec.hidden = true;
    buildChamber();
    renderRoleBadges();
    root.LyraSpend?.renderSenate();                 // Task #264: Connectors and API spend join the section index
    root.renderConsul();
    renderSenators();
    renderSenateOrgMemory();
    renderRoles();
    renderExternalStore();
    syncGovNav();
    renderControl();
    renderAdmin();
    renderStorage(storage);
  }

  function resetSession() {
    cleanupSeq++;
    extStopTimers();
    if (EXT.giveUpDlg) { EXT.giveUpDlg.close(); EXT.giveUpDlg = null; }
    EXT.data = null; EXT.loading = false; EXT.editing = false; EXT.summaryTest = null;
    EXT.test = null; EXT.draft = null; EXT.error = ''; EXT.roomError = ''; EXT.resumeMissing = null; EXT.notice = '';
    EXT.busy = false; EXT.lastQKey = '';
    $('external-store-section')?.remove();
    root.LyraSpend?.reset();
    shownStorage = null;
    SB.page = 1;
    SB.q = '';
    SB.open = false;
    CTRL.search = '';
    CTRL.host = 'all';
    CTRL.hostLabel = '';
    CTRL.state = 'all';
    CTRL.attention = false;
    CTRL.drawerOpen = false;
    CTRL.expandedWake.clear();
    CTRL.lastFiltered = 0;
    CTRL.lastTotal = 0;
    CTRL.lastBarFocus = null;
    CTRL.returnConnPage = null;
    CTRL.hostSelKey = '';
    syncControlDrawer();
    syncControlCount();
    const acSearch = $('ac-search');
    if (acSearch) acSearch.value = '';
    const acHost = $('ac-host');
    if (acHost) {
      clear(acHost).append(h('option', { value: 'all', text: 'All hosts' }));
      acHost.value = 'all';
    }
    const acState = $('ac-state');
    if (acState) acState.value = 'all';
    const acAtt = $('ac-attention');
    if (acAtt) {
      acAtt.setAttribute('aria-pressed', 'false');
      acAtt.classList.remove('is-active');
    }
    const acCtx = $('control-ctx');
    if (acCtx) { clear(acCtx); acCtx.hidden = true; }
    const acCnt = $('control-count');
    if (acCnt) acCnt.textContent = '';
    INV.openPage = 1;
    INV.closedPage = 1;
    INV.closedOpen = false;
    GOV.links = [];
    GOV.key = '';
    GOV.spy?.reset();
    CH.key = '';
    CH.seats = [];
    CH.plan = CH.hot = CH.over = CH.focus = CH.pinId = null;
    CH.pref = 'focus';
    CH.px = CH.py = NaN;
    if ($('chamber-stage')) clear($('chamber-stage'));
    const seatCard = $('seat-card');
    if (seatCard) { clear(seatCard); seatCard.hidden = true; seatCard.classList.remove('is-docked'); seatCard.style.left = seatCard.style.top = ''; }
    if ($('senator-form')) setSenatorForm(false, false);
    const senFilter = $('senate-title')?.closest('section')?.querySelector('.senator-filter');
    if (senFilter) { const inp = senFilter.querySelector('input'); if (inp) inp.value = ''; senFilter.remove(); }
    if (CH.built) setChamberView('chamber', false);
    document.querySelectorAll('#senate-governance > .gov-body > section.admin-section').forEach((sec) => {
      delete sec.dataset.govUnavailable;
      sec.hidden = false;
    });
    const hooksReset = $('manage-hooks')?.closest('section');
    if (hooksReset) hooksReset.hidden = true;
    dropSeatPop();
    closePop(false);
    clearAllPoolNotices();
    editingPool = null;
    badgeDrafts.clear();
    badgeFormKey = '';
    savingBadge = false;
    const statusBox = $('senate-status');
    if (statusBox) {
      clear(statusBox);
      delete statusBox.dataset.shape;
      statusBox.classList.remove('has-consul');
    }
    const sens = $('senators');
    const senForm = $('senator-form');
    if (sens) {
      for (const kid of [...sens.children]) if (kid !== senForm) kid.remove();
    }
    if (senForm) senForm.hidden = true;
    for (const id of [
      'gov-nav-list', 'senate-counts', 'senators-pager', 'senator-agent', 'senate-control', 'senate-control-pager', 'chamber-cap', 'chamber-quorum', 'chamber-legend',
      'invites', 'revoked', 'pools', 'pools-pager', 'storage',
      'servers-map', 'servers-status', 'servers-list', 'servers-pager', 'servers-detail',
    ]) {
      const node = $(id);
      if (node) clear(node);
    }
    for (const id of [
      'senate-error', 'senator-error', 'senate-seats', 'invites-count', 'admin-error',
      'pool-status', 'pool-error', 'storage-result',
      'servers-count', 'servers-error', 'badge-feedback',
    ]) {
      const node = $(id);
      if (node) node.textContent = '';
    }
    $('invite-form')?.reset();
    const codeBox = $('invite-code');
    if (codeBox) { clear(codeBox); codeBox.hidden = true; }
    const sFilter = $('servers-filter');
    if (sFilter) sFilter.value = '';
  }

  function loadStorageSnapshot() {
    if (isGuest() || !S.board || currentTab() !== 'senate' || senateTab() === 'servers'
      || storageSnapshot?.loading || Date.now() - (storageSnapshot?.readAt || 0) < 30000) return;
    const snapshot = { data: storageSnapshot?.data, loading: true };
    storageSnapshot = snapshot;
    api('GET', '/api/v1/admin/storage').then(({ storage }) => {
      if (storageSnapshot !== snapshot) return;
      Object.assign(snapshot, { data: storage, loading: false, readAt: Date.now() });
      renderSenate(true);
    }).catch(() => {
      if (storageSnapshot === snapshot) Object.assign(snapshot, { loading: false, readAt: Date.now() });
    });
  }

  function renderPane(passive) {
    loadStorageSnapshot();
    const pane = $('pane-senate');
    const board = S.board;
    const storage = board.server_storage || storageSnapshot?.data || null;
    const signature = JSON.stringify([viewer(), board.owner, board.agents, board.consul, board.consuls, board.senators,
      board.senate_invites, board.role_badges, board.read_own_ids, board.charter_revisions, board.charter_counts,
      board.charter_migration_notice, board.invites, board.pools, currentRosterOrder(), storage,
      S.view.senateTab, Math.floor(now() / 60)]);
    if (passive && paneRenderKeys.get(pane) === signature) {
      window.syncSenateNotebooks?.();
      return;
    }
    B.preserveScroll(pane, () => {
      renderBody(storage);
    });
    paneRenderKeys.set(pane, signature);
    window.syncSenateNotebooks?.();
  }

  root.renderConsul = renderConsul;
  root.renderPools = renderPools;
  root.renderRoleBadges = renderRoleBadges;
  root.LyraSenate = {
    init,
    renderBody,
    renderPane,
    loadStorageSnapshot,
    renderControl,
    filterControlByHost,
    renderRoleBadges,
    isPopoverOpen: () => !!POP.open,
    goToSection,
    syncNav: syncGovNav,
    resetSession,
  };
})(window);
