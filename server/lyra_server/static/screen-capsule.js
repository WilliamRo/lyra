// The capsule beside the tabs (Task #561, layout B1). A request breathes there and waits to be pressed. A grant shows
// its time, Draw, Clear and Stop. It floats above everything, over a free stretch or a walking figure, so no control moves for it or
// is covered. In a full header the lines after the first get shorter for it, then it gets smaller itself, and only if
// that is not enough does the last line go while it is there.
'use strict';
window.LyraScreenCapsule = function ({ allow, decline, stop, draw: pen, clear, agents, top }) {
  const TIMES = [[15, '15m'], [30, '30m'], [60, '1h'], [120, '2h']], REST = 600;
  // All of it, the pencil without its word, no name and no Clear, no time, no word Stop, and the face with Stop's square.
  const SIZES = ['full', 'mid', 'short', 'small', 'slim', 'tiny'], SMALL = 3, LAST = 5, CONTROL = 'button, a, input, select, textarea, summary, img, svg, canvas, iframe';
  const TRAIL = ':scope > :is(.conv-work-btn, .conv-mem-btn, .conv-widgets-btn, .conv-overflow-btn, .conv-search-btn)', MIN_TITLE = 96;
  const SHEET = '#conv-ov-scrim, .rp-scrim:popover-open, .is-sheet:not([hidden]), .ctx-menu:not([hidden])';
  const box = h('div', { class: 'screen-capsule', id: 'screen-capsule', popover: 'manual', role: 'group', 'aria-label': 'Agent control' });
  const card = h('div', { class: 'screen-capsule screen-details', id: 'screen-details', popover: 'auto', role: 'dialog',
    tabindex: '-1', 'aria-labelledby': 'screen-details-title' });
  let view = {}, drawn = '', widths = null, open = null, closedAt = 0, holding = false, holdTimer = 0;
  const watchAttrs = new MutationObserver(() => { if (drawn && drawn[0] !== '/') { place(); if (open) settle(); } });
  const watchBody = new MutationObserver(() => { if (drawn && drawn[0] !== '/') { place(); if (open) settle(); } });
  const release = () => {
    clearTimeout(holdTimer);
    holdTimer = 0;
    if (!holding) return;
    holding = false;
    if (drawn && drawn[0] !== '/') { place(); if (open) settle(); }
  };
  // Keep the capsule stationary from pointerdown through synthesized click so outside sheet dismissal never shifts Stop under a finger.
  box.addEventListener('pointerdown', () => {
    clearTimeout(holdTimer);
    holdTimer = 0;
    holding = true;
  }, true);
  box.addEventListener('click', () => {
    if (!holding) return;
    clearTimeout(holdTimer);
    holdTimer = setTimeout(release, 0);
  }, true);
  addEventListener('pointercancel', release, true);
  addEventListener('pointerup', () => {
    if (!holding) return;
    clearTimeout(holdTimer);
    holdTimer = setTimeout(release, 400);
  }, true);

  const agent = a => ({ ...a, ...agentById(a.id) });
  const name = a => agent(a).display_name || a.handle || 'Agent';
  const face = (a, size) => avatar({ ...agent(a), kind: 'agent' }, size, { status: null });
  const role = a => h('span', { class: 'sc-role', text: (a.role || agent(a).role) === 'consul' ? 'Consul' : 'Senator' });
  const at = stamp => new Date(1000 * stamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const left = seconds => {
    const n = Math.max(1, Math.ceil(seconds / 60));
    return n < 60 ? n + 'm' : Math.floor(n / 60) + 'h' + (n % 60 ? ' ' + n % 60 + 'm' : '');
  };
  const button = (cls, label, onclick, ...kids) => h('button', { type: 'button', class: cls, onclick, 'aria-label': label,
    title: label }, ...kids);
  function glyph(d) {
    const svg = document.createElementNS(SVG_NS, 'svg'), line = document.createElementNS(SVG_NS, 'path');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    line.setAttribute('d', d);
    svg.append(line);
    return svg;
  }
  // Both are in the capsule and in its card: the small forms leave them out.
  const tools = () => [button('sc-pen', '', () => { hide(); pen(); }, glyph('M4 20l1.2-4.6L16.4 4.2a2.1 2.1 0 0 1 3 0l.4.4a2.1 2.1 0 0 1 0 3L8.6 18.8ZM14 6.6l3.4 3.4'),
    h('span', { text: 'Draw' })), button('sc-clear', 'Clear all chalk', () => { hide(); clear(); }, 'Clear')];
  function equip() {
    for (const el of [box, card]) {
      const [on, off] = ['.sc-pen', '.sc-clear'].map(s => el.querySelector(s));
      if (!on || !view.lease) continue;
      on.setAttribute('aria-pressed', String(!!view.pen));
      on.title = on.ariaLabel = view.pen ? 'Stop drawing' : 'Draw: circle something and ask ' + name(view.lease.agent) + ' about it';
      off.disabled = !view.chalk;                           // stays in its place, or Stop would move
    }
  }

  // ---- The capsule ----
  function paint(next) {
    view = next;
    const { ask, lease, elsewhere } = view, holder = lease || elsewhere, person = (holder || ask)?.agent;
    const state = lease ? 'live' : elsewhere ? 'elsewhere' : ask ? 'ask' : '';
    const time = lease ? left(view.left) : '';
    const stamp = [state, person?.id, person && name(person), time, holder && ask?.id].join('/');
    if (stamp !== drawn) {
      drawn = stamp;
      widths = null;
      if (state) {
        draw(state, person, time, holder && ask);
        watchAttrs.observe(document.documentElement, { attributes: true, subtree: true,
          attributeFilter: ['data-chat-thread', 'data-tab', 'data-kb', 'data-kb-fit', 'open', 'hidden'] });
        watchBody.observe(document.body, { childList: true });
      } else {
        watchAttrs.disconnect();
        watchBody.disconnect();
        clearTimeout(holdTimer);
        holdTimer = 0;
        holding = false;
        undock();
        box.remove();
        atriumUI?.on('keep', []);
        covered();
      }
    }
    equip();
    place();
    follow();
  }
  function draw(state, person, time, waiting) {
    const label = waiting ? name(waiting.agent) + ' asks to take over from ' + name(person)
      : state === 'ask' ? name(person) + ' asks to control this tab'
      : state === 'live' ? name(person) + ' controls this tab, ' + time + ' left' : name(person) + ' controls another tab';
    const focused = box.contains(document.activeElement) && document.activeElement.className;
    box.dataset.state = state;
    box.classList.toggle('is-asked', state === 'ask' || !!waiting);
    box.replaceChildren(
      h('button', { type: 'button', class: 'sc-who', 'aria-haspopup': 'dialog', 'aria-expanded': String(!!open), title: label,
        'aria-label': label + '. Show details', onclick: toggle },
        h('i', { class: 'sc-dot' }), face(waiting?.agent || person, 'xs'), h('b', { class: 'sc-name', text: name(waiting?.agent || person) }),
        time && h('time', { text: time }), state === 'elsewhere' && h('small', { text: 'other tab' })),
      ...(state === 'live' ? [h('i', { class: 'sc-line' }), ...tools()] : []),
      ...(state === 'ask' ? [] : [button('sc-stop', 'Stop (Ctrl+Shift+.)', () => { hide(); stop(); }, h('i', {}), h('span', { text: 'Stop' }))]));
    if (focused) box.querySelector('.' + focused)?.focus({ preventScroll: true });
  }

  function undock() {
    if (!box.classList.contains('is-docked')) return;
    box.classList.remove('is-docked');
    box.setAttribute('popover', 'manual');
  }
  // ---- Its place: beside the last tab, docked inline in a phone chat header, or over a free stretch ----
  // On a phone chat thread the capsule docks inline left of the trailing controls so the title flexes cleanly.
  // Elsewhere on a phone the header can be full; the bottom has room then, if need be above the buttons there.
  function place() {
    if (!drawn || drawn[0] === '/' || holding) return;
    const focused = box.contains(document.activeElement) ? document.activeElement : null;
    const dialog = top(), home = dialog || document.body;
    const bar = document.querySelector('#main > .topbar'), full = !dialog && document.querySelector('.lw-card.is-expanded > .lw-head');
    const head = $('conv-header'), narrow = matchMedia('(max-width: 640px)').matches;
    const [roof0, floor0] = edges(document.documentElement);
    const hr = head?.offsetHeight ? head.getBoundingClientRect() : null, hpad = hr ? getComputedStyle(head) : null;
    const hFrom = hr ? hr.top + parseFloat(hpad.paddingTop) : 0, hTo = hr ? hr.bottom - parseFloat(hpad.paddingBottom) : 0;
    const hAway = !hr || (hFrom + hTo) / 2 < roof0 + 18 || (hFrom + hTo) / 2 > floor0 - 18;
    const overlay = !!document.querySelector(SHEET);
    const canDock = narrow && !dialog && !full && !overlay && !bar.offsetHeight && !hAway && !!head.querySelector('.conv-who, .gs-mobile');
    if (canDock) {
      const trail = head.querySelector(TRAIL);
      if (box.matches(':popover-open')) box.hidePopover();
      if (box.hasAttribute('popover')) box.removeAttribute('popover');
      box.classList.add('is-docked');
      box.classList.remove('is-low');
      if (box.style.left) box.style.left = '';
      if (box.style.top) box.style.top = '';
      if (box.parentNode !== head || box.nextElementSibling !== trail) head.insertBefore(box, trail);
      if (widths?.narrow !== narrow || widths?.docked !== true) {
        widths = Object.assign(SIZES.map(size => { box.dataset.size = size; return box.offsetWidth; }), { narrow, docked: true });
      }
      const gap = parseFloat(hpad.columnGap || hpad.gap) || 0;
      let fixed = (parseFloat(hpad.paddingLeft) || 0) + (parseFloat(hpad.paddingRight) || 0), vis = 0;
      for (const el of head.children) {
        if (el === box || !el.offsetWidth) continue;
        vis++;
        if (!el.matches('.conv-who, .gs-mobile')) fixed += el.getBoundingClientRect().width;
      }
      const avail = Math.max(0, head.clientWidth - fixed - gap * vis);
      let size = LAST;
      for (let i = SMALL; i <= LAST; i++) {
        if (avail - widths[i] >= MIN_TITLE) { size = i; break; }
      }
      box.dataset.size = SIZES[size];
      atriumUI?.on('keep', []);
      covered();
      if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
      if (open) settle();
      return;
    }
    undock();
    if (box.parentNode !== home || !box.matches(':popover-open')) {  // A modal dialog shuts off all that is not inside it.
      home.append(box);
      box.showPopover();
    }
    const root = dialog || full || (bar.offsetHeight ? bar : head), brand = bar.querySelector('.brand');
    const last = [...bar.querySelectorAll('.tab')].filter(el => el.offsetWidth).at(-1)?.getBoundingClientRect();
    const [roof, floor] = edges(box), row = (root === bar ? brand : root).getBoundingClientRect(), pad = getComputedStyle(root);
    const from = row.top + (root === bar ? 0 : parseFloat(pad.paddingTop)), to = row.bottom - (root === bar ? 0 : parseFloat(pad.paddingBottom));
    // Under the board's magnifier the header can be out of sight. Stop never is: then it stays at the top of the screen.
    const away = !dialog && ((from + to) / 2 < roof + 18 || (from + to) / 2 > floor - 18);
    const beside = !away && last && last.top < brand.getBoundingClientRect().bottom && last.right + 10;  // On a phone the tabs have a row of their own.
    box.classList.toggle('is-low', !!full && to - from < 40);
    if (widths?.narrow !== narrow || widths?.docked !== false) widths = Object.assign(SIZES.map(size => { box.dataset.size = size; return box.offsetWidth; }), { narrow, docked: false });
    atriumUI?.on('keep', beside && root === bar ? widths.slice(1).map(w => w + 8) : []);  // the header's lines leave it this much beside the tabs
    const heights = [away ? roof + 28 : !dialog ? (from + to) / 2 : roof + (row.top > roof + 40 ? Math.min(28, (row.top - roof) / 2) : 28)];
    if (dialog && !beside) heights.push(floor - 26, floor - 70);
    const rows = heights.map((y, i) => contents(away ? full?.parentNode || $('main') : root, y, away || i > 0, away || heights.length > 1)), large = root === bar && !away ? Infinity : 88;
    let best = null;
    // Over nothing at all, then the small forms over words, then the smallest where it hides least of any control.
    for (const way of [row => fit(row, beside, true, large), row => fit(row, beside, false, large), row => least(row, beside)])
      rows.forEach((row, i) => { if (!best && (best = row && way(row))) best.y = heights[i]; });
    best ||= { size: LAST, x: beside || (innerWidth - widths[LAST]) / 2, y: heights.at(-1) };
    box.dataset.size = SIZES[best.size];
    box.style.left = Math.round(best.x) + 'px';
    box.style.top = Math.round(best.y) + 'px';
    covered(root === bar && best.x, best.x + widths[best.size]);
    // An expanded widget lies in the browser's top layer too. The last one in is on top, and Stop has to be.
    const end = (box.querySelector('.sc-stop') || box).getBoundingClientRect(), seen = document.elementFromPoint((end.left + end.right) / 2, best.y);
    if (seen && !box.contains(seen) && !card.contains(seen)) {
      box.hidePopover();
      box.showPopover();
    }
    if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
  }
  // The name beside the logo goes while the capsule lies on it, and a figure is dimmed that has little room left.
  function covered(from, to) {
    const over = (el, share) => {
      const r = from && el?.getClientRects()[0];
      return r && Math.min(to, r.right) - Math.max(from, r.left) > share * r.width;
    };
    const all = [over(document.querySelector('#main > .topbar .wordmark'), 0) && 'name', over($('atrium-runway'), .35) && 'figure'];
    const said = all.filter(Boolean).join(' '), root = document.documentElement;
    if ((root.dataset.capsule || '') !== said) said ? root.dataset.capsule = said : delete root.dataset.capsule;
  }
  // What can be seen and pressed of the screen: below the island, above the keyboard.
  function edges(el) {
    const style = getComputedStyle(el);
    return ['--sc-roof', '--sc-floor'].map(name => parseFloat(style.getPropertyValue(name)));
  }
  // The largest form that fits where it is wanted. A smaller one is better than one further away. Words can be covered by
  // the small ones only: the end of a long title. A large control may have it on top: at least half of that stays free
  // for a finger, which finds the capsule 44 px high and 14 px wider than it looks.
  function fit(row, wanted, words, large) {
    let best = null;
    widths.forEach((width, size) => {
      const want = wanted || (innerWidth - width) / 2;
      let at = 0;
      if (words || size >= SMALL) for (const [from, to, area] of [...row, [innerWidth, innerWidth, 1]]) {
        if (area ? area >= large * (width + 14) : !words) continue;
        const room = from - at - width;
        if (room >= 8) {
          const x = room < 24 ? at + room / 2 : Math.min(Math.max(want, at + 8), from - 8 - width), cost = Math.abs(x - want) + 60 * size;
          if (!best || cost < best.cost) best = { size, x, cost };
        }
        at = Math.max(at, to);
      }
    });
    return best;
  }
  function least(row, wanted) {
    const width = widths[LAST], want = wanted || (innerWidth - width) / 2;
    let best = null;
    for (let x = 4; x + width <= innerWidth - 4; x += 2) {
      const hidden = ([from, to, area]) => area > 0 ? Math.max(0, Math.min(to, x + width) - Math.max(from, x)) / (to - from) : 0;
      const cost = 1000 * Math.max(0, ...row.map(hidden)) + Math.abs(x - want);
      if (!best || cost < best.cost) best = { size: LAST, x, cost };
    }
    return best;
  }
  // What lies in one row, from left to right: its controls with their size (-1 for a picture inside one), and its words.
  // On a phone's page, what scrolls can be moved out from under the capsule at the bottom. At the top anything could come
  // up in it: no place to stay.
  function contents(root, y, low, page) {
    const found = [], range = document.createRange(), half = low ? 18 : 16;
    let moves = false;
    for (const r of $('zoom-hud')?.getClientRects() || []) if (r.top < y + 18 && r.bottom > y - 18) found.push([r.left, r.right, 1]);    // the magnifier's badge lies above all
    (function look(node, left, right, part) {
      const text = node.nodeType === 3;
      if (text ? !node.data.trim() : node.nodeType !== 1 || node === box || node === card || node.matches('.atrium-runway')) return;
      if (text) range.selectNodeContents(node);
      const rects = (text ? range : node).getClientRects(), control = !text && node.matches(CONTROL);
      const inside = (a, b) => node.childNodes.forEach(child => look(child, a, b, part || control));
      if (!text && !rects.length && getComputedStyle(node).display === 'contents') inside(left, right);
      for (const r of rects) {
        const a = Math.max(left, r.left), b = Math.min(right, r.right);
        if (b <= a || r.top >= y + half || r.bottom <= y - half) continue;
        if (page && !text && node.scrollHeight - node.clientHeight - (low ? node.scrollTop : 0) > 40 &&
            /auto|scroll/.test(getComputedStyle(node).overflowY)) {
          moves ||= !low;
          for (const foot of node.querySelectorAll('.sheet-actions')) look(foot, a, b);  // sticks to the bottom
          continue;
        }
        if (text || control || (b - a < 120 && r.height < 72 && node.textContent.trim())) found.push([a, b, control && (part ? -1 : (b - a) * r.height)]);
        if (!text) inside(a, b);
      }
    })(root, 0, innerWidth);
    return moves ? null : found.sort((p, q) => p[0] - q[0]);
  }
  // Also when the keyboard opens or goes, or an expanded widget opens/closes.
  for (const change of ['resize', 'lyra:kb']) addEventListener(change, () => { place(); if (open) settle(); });
  document.addEventListener('toggle', e => {
    if (drawn && drawn[0] !== '/' && e.target !== box && e.target !== card && e.target.matches?.('.lw-card')) {
      place();
      if (open) settle();
    }
  }, true);

  // ---- The details. They show what was asked when they opened, and never change into another request. ----
  function toggle() {
    if (open || Date.now() - closedAt < 200) return hide();
    const { ask, lease, elsewhere } = view;
    if (ask) show({ kind: 'ask', request: ask, agent: ask.agent, until: ask.until });
    else if (lease) show({ kind: 'live', agent: lease.agent });
    else if (elsewhere) show({ kind: 'elsewhere', agent: elsewhere.agent });
  }
  function choose(preferred) {
    const list = agents();
    if (!list.length) return toast('No Senator or Consul is available.');
    if (view.ask && (!preferred || view.ask.agent.id === preferred.id)) return show({ kind: 'ask', request: view.ask, agent: view.ask.agent });
    show({ kind: 'start', agent: list.find(a => a.id === preferred?.id) || list[0], list });
  }
  function show(what) {
    hide();
    open = { ...what, minutes: view.minutes, at: Date.now() };
    render();
    (top() || document.body).append(card);
    card.showPopover();
    settle();
    card.focus({ preventScroll: true });
    box.querySelector('.sc-who')?.setAttribute('aria-expanded', 'true');
    if (open.kind === 'ask' || open.kind === 'start') setTimeout(follow, REST + 10);
  }
  function hide() {
    if (card.matches(':popover-open')) card.hidePopover();
  }
  card.addEventListener('toggle', e => {
    if (e.newState === 'open') return;
    open = null;
    closedAt = Date.now();
    box.querySelector('.sc-who')?.setAttribute('aria-expanded', 'false');
    card.remove();
  });
  function render() {
    const { kind, agent: a } = open, live = kind === 'live', asks = kind === 'ask', start = kind === 'start';
    const kept = 'Ends after 15 min without you. A reload or restart keeps it.';
    const title = asks ? name(a) + ' asks to control this tab' : start ? 'Let an agent control this tab'
      : name(a) + (live ? ' controls this tab' : ' controls another tab');
    card.replaceChildren(h('div', { class: 'sc-body' },
      h('header', {}, face(a, 'sm'), h('div', {}, h('h2', { id: 'screen-details-title', text: title }),
        h('small', {}, start && name(a), role(a)))),
      ...(start && open.list.length > 1 ? [few('sc-agents', 'Agent', open.list.map(x => [x.id, face(x, 'xs'), name(x)]), a.id,
        id => { open.agent = open.list.find(x => x.id === id); })] : []),
      ...(asks && open.request.reason ? [h('blockquote', {}, h('small', { text: 'In ' + name(a) + '’s words' }),
        h('p', { text: open.request.reason }))] : []),
      ...(asks || start ? [
        h('p', { class: 'sc-scope' }, h('b', { text: 'Can ' }), 'see this window, also as a picture, move windows, interact with open widgets, mark with chalk, and draft replies or answers. ',
          h('b', { text: 'Cannot ' }), 'see private chats. In pictures they are grey, and so is what you type. ', h('b', { text: 'Only you can send. Only you can submit answers, defer or withdraw a card.' })),
        view.lease || view.elsewhere ? h('p', { class: 'sc-over', text: 'This ends the control of ' +
          name((view.lease || view.elsewhere).agent) + '.' }) : null,
        few('sc-times', 'For how long', TIMES, open.minutes, n => { open.minutes = n; }, h('span', { text: 'For (remembered)' })),
        h('footer', {}, h('small', { text: kept }),
          h('button', { type: 'button', class: 'sc-no', text: asks ? 'Decline' : 'Cancel', onclick: refuse }),
          h('button', { type: 'button', class: 'sc-yes', text: 'Allow', onclick: approve })),
        h('p', { class: 'sc-ended', role: 'status', hidden: true, text: 'This request has ended.' }),
      ] : [
        h('p', { class: 'sc-scope sc-now' }),
        live ? h('div', { class: 'sc-tools' }, tools()) : null,
        h('footer', {}, h('small', { class: 'sc-until' }),
          h('button', { type: 'button', class: 'sc-end', text: 'Stop', onclick: () => { hide(); stop(); } })),
      ]).filter(Boolean)));
    if (asks || start) open.interaction_version = view.interactionVersion === 1 ? 1 : 0;
    equip();
    follow();
  }
  // One of a few. The chosen button keeps the keyboard's place. (A dropdown would open its list outside, which shuts the card.)
  function few(cls, label, all, chosen, set, lead) {
    return h('div', { class: cls, role: 'radiogroup', 'aria-label': label }, lead, all.map(([value, ...inside]) =>
      h('button', { type: 'button', role: 'radio', 'aria-checked': String(value === chosen), 'data-value': value, onclick() {
        set(value);
        render();
        card.querySelector('.' + cls + ' [data-value="' + value + '"]').focus();
      } }, ...inside)));
  }
  // The open details follow the state: a request can end, time runs. They never take on a new request.
  function follow() {
    if (!open) return;
    if (open.kind === 'ask' || open.kind === 'start') {
      const over = open.kind === 'ask' && view.ask?.id !== open.request.id;
      const yes = card.querySelector('.sc-yes');
      yes.disabled = over || Date.now() - open.at < REST;
      card.querySelector('.sc-no').disabled = over;
      card.querySelector('.sc-ended').hidden = !over;
      return;
    }
    const holder = open.kind === 'live' ? view.lease : view.elsewhere;
    if (holder?.agent.id !== open.agent.id) return hide();
    card.querySelector('.sc-now').textContent = open.kind === 'live' ? view.note || 'Nothing opened yet'
      : 'You can stop it from here.';
    card.querySelector('.sc-until').textContent = open.kind === 'live'
      ? 'Until ' + at(holder.until) + ', or after 15 min without you' : 'Until ' + at(holder.until);
  }
  function settle() {
    const from = box.isConnected ? box.getBoundingClientRect() : null, [roof, floor] = edges(card);
    const bar = document.querySelector('#main > .topbar').getBoundingClientRect(), low = from?.top > (roof + floor) / 2;
    const x = Math.round(Math.max(8, Math.min(from ? from.left - 60 : innerWidth / 2 - 180, innerWidth - card.offsetWidth - 8)));
    card.style.top = Math.round(low ? Math.max(roof + 8, from.top - 12 - card.offsetHeight) : Math.max(roof, bar.bottom, from?.bottom || 0) + 12) + 'px';
    card.style.left = x + 'px';
    card.dataset.side = !from ? '' : low ? 'above' : 'below';                // a small arrow points at the capsule
    if (from) card.style.setProperty('--sc-arrow', Math.min(Math.max(from.left + Math.min(20, from.width / 2) - x, 22), card.offsetWidth - 22) + 'px');
  }
  // Allow takes a moment to wake up, so a press meant for something else cannot grant anything.
  function approve() {
    if (Date.now() - open.at < REST) return;
    const { kind, request, agent: a, minutes: n, interaction_version } = open;
    if (kind === 'ask' && view.ask?.id !== request.id) return;
    hide();
    allow({ request: kind === 'ask' ? request.id : null, agent: a.id, minutes: n, interaction_version });
  }
  function refuse() {
    const { kind, request } = open;
    hide();
    if (kind === 'ask') decline(request.id);
  }
  // Arrows move between the controls, Escape closes. Tab stays out of it, as everywhere on the board.
  card.addEventListener('keydown', e => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const stops = [...card.querySelectorAll('button:not(:disabled)')], i = stops.indexOf(document.activeElement);
    stops[(i < 0 ? (step > 0 ? 0 : stops.length - 1) : i + step + stops.length) % stops.length]?.focus();
  });

  function trigger(onclick) {
    return button('icon-btn ctl-face is-icon screen-trigger', 'Let this agent control the tab', onclick,
      glyph('M9 19H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v6M12 11l3.6 10 1.7-4 4-1.7Z'));
  }
  return { paint, place, choose, trigger };
};
