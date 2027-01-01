/* Native Calendar, Columns. A day is an integer number of local calendar days
   since 1970-01-01. Times are fractional hours, so 19.5 represents 19:30.
   The REST adapter below projects UTC instants into this local grid. */
(() => {
  'use strict';
  // === 1. Helpers ===
  const el = (tag, cls, ...kids) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    for (const k of kids.flat(9)) if (k != null && k !== false) n.append(k);
    return n;
  };
  const attr = (n, a) => {
    for (const [k, v] of Object.entries(a)) {
      if (v == null || v === false) n.removeAttribute(k);
      else n.setAttribute(k, v);
    }
    return n;
  };
  const btn = (cls, label, run, ...kids) => {
    const n = el('button', cls, ...kids);
    n.type = 'button';
    if (label) n.setAttribute('aria-label', label);
    if (run) n.onclick = run;
    return n;
  };
  const composing = e => e.isComposing || e.keyCode === 229; // Chinese, Japanese: Enter, Escape and arrows belong to the word
  const NS = 'http://www.w3.org/2000/svg';
  const icon = (d, w = 16, sw = 1.8) => {
    const s = document.createElementNS(NS, 'svg'),
      p = document.createElementNS(NS, 'path');
    attr(s, { viewBox: '0 0 24 24', width: w, height: w, 'aria-hidden': 'true' });
    attr(p, {
      d,
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': sw,
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
    });
    s.append(p);
    return s;
  };
  const I = {
    box: 'M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z',
    lock: 'M7 11V8a5 5 0 0 1 10 0v3M6 11h12v9H6z',
    open: 'M7 11V8a5 5 0 0 1 9.6-2M6 11h12v9H6z',
    plus: 'M12 5v14M5 12h14',
    left: 'M15 5l-7 7 7 7',
    right: 'M9 5l7 7-7 7',
    down: 'M6 9l6 6 6-6',
    x: 'M6 6l12 12M18 6L6 18',
    pen: 'M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z',
    bin: 'M5 7h14M10 4h4M7 7l1 13h8l1-13M10.5 11v5.5M13.5 11v5.5',
    tick: 'M5 12.5l4.5 4.5L19 7.5',
    page: 'M5 6h14v14H5zM5 10h14M9 3.5V6M15 3.5V6',
    file: 'M7 3.5h7l4.5 4.5v12.5H7zM14 3.5V8h4.5',
    clip: 'M19 11.5l-7.2 7.2a4.4 4.4 0 0 1-6.2-6.2l7.6-7.6a2.9 2.9 0 0 1 4.1 4.1l-7.5 7.5a1.4 1.4 0 0 1-2-2l6.6-6.6',
    ring: 'M12 4.6a7.4 7.4 0 1 1 0 14.8 7.4 7.4 0 0 1 0-14.8z',
    pin: 'M12 21s-6.5-5.5-6.5-10.5a6.5 6.5 0 1 1 13 0C18.5 15.5 12 21 12 21zM12 10.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4z',
    video: 'M4 7.5h11a1.5 1.5 0 0 1 1.5 1.5v6a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 15V9A1.5 1.5 0 0 1 4 7.5zM16.5 10.5l5-2.5v8l-5-2.5',
    bell: 'M6 16v-4.5a6 6 0 0 1 12 0V16l1.5 2h-15L6 16zM10 20.5a2.1 2.1 0 0 0 4 0',
    clock: 'M12 4a8 8 0 1 1 0 16 8 8 0 0 1 0-16zM12 8v4.5l3 1.8',
    gear: 'M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3h.1a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9v.1a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z',
    copy: 'M9 9h10v10H9zM5 15H4V4h11v1',
  };
  const REMINDERS = [
    [null, 'No reminder'],
    [0, 'At time of event'],
    [5, '5 min before'],
    [10, '10 min before'],
    [15, '15 min before'],
    [30, '30 min before'],
    [60, '1 hour before'],
    [1440, '1 day before'],
    [10080, '1 week before'],
  ];
  const impOf = r => (r?.importance === 'critical' ? 'critical' : r?.importance === 'important' || r?.important ? 'important' : 'normal');
  const isHigh = r => impOf(r) !== 'normal';
  const isCrit = r => impOf(r) === 'critical';
  const impRank = r => (isCrit(r) ? 2 : isHigh(r) ? 1 : 0);
  const remText = m => {
    if (m == null) return 'No reminder';
    const hit = REMINDERS.find(([v]) => v === m);
    if (hit) return hit[1];
    if (m < 60) return `${m} min before`;
    if (m % 1440 === 0) return `${m / 1440} day${m === 1440 ? '' : 's'} before`;
    return `${Math.round(m / 60)} h before`;
  };
  const tmPill = (imp, extra, ...kids) =>
    el('span', `tm-pill${imp === 'critical' ? ' is-crit' : imp === 'important' ? ' is-imp' : ''}${extra ? ' ' + extra : ''}`, ...kids);
  function parseLocation(raw) {
    const text = (raw || '').trim();
    if (!text) return null;
    if (/^https?:\/\//i.test(text)) {
      try {
        const u = new URL(text);
        if ((u.protocol === 'http:' || u.protocol === 'https:') && !u.username && !u.password) {
          const hp = u.hostname + u.pathname;
          const display = u.hostname.replace(/^www\./i, '') + (u.pathname === '/' ? '' : u.pathname);
          if (/zoom\.us|(?:^|\.)meet\.|teams\.microsoft|vc\.feishu|meeting\.tencent|webex\.com|whereby\.com|\/j\/|\/meet\b|\/join\b/i.test(hp)) {
            return { kind: 'meeting', text, display, href: u.href, action: 'Join', short: 'online' };
          }
          if (/maps\.google|google\.[^/]+\/maps|maps\.apple|amap\.com|map\.baidu|openstreetmap\.org/i.test(hp)) {
            return { kind: 'map', text, display, href: u.href, action: 'Directions', short: display };
          }
          return { kind: 'url', text, display, href: u.href, action: 'Open', short: display };
        }
      } catch {}
      return { kind: 'text', text, display: text, href: null, action: null, short: text };
    }
    if (/^[a-z][a-z0-9+.-]*:/i.test(text)) return { kind: 'text', text, display: text, href: null, action: null, short: text };
    return { kind: 'place', text, display: text, href: null, action: null, short: text };
  }
  const holName = h => (h ? (h.name_en || h.name || h.name_zh || '').trim() : '');
  const holTag = h => (h?.type === 'off' ? '\u4f11' : h?.type === 'work' ? '\u73ed' : '');
  const editableEl = n => !!n && (n.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(n.tagName));
  const MONTHS = [
    'January',
    'February',
    'March',
    'April',
    'May',
    'June',
    'July',
    'August',
    'September',
    'October',
    'November',
    'December',
  ];
  const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const dayOf = (y, m, d) => Math.round(Date.UTC(y, m, d) / 864e5);
  const date = d => {
    const t = new Date(d * 864e5);
    return { y: t.getUTCFullYear(), m: t.getUTCMonth(), d: t.getUTCDate(), w: t.getUTCDay() };
  };
  const clock = h => {
    const m = Math.round(h * 60);
    return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
  };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v)),
    equal = (p, q) => Math.abs(p - q) < 1e-6, // two times
    quarter = h => Math.round(h * 4) / 4,
    iso = d => new Date(d * 864e5).toISOString().slice(0, 10);

  // Entries at the same time share the width of the day: [item, column, columns]
  function share(items) {
    const out = [];
    let group = [],
      end = -1;
    const close = () => {
      const cols = [];
      for (const g of group) {
        let c = cols.findIndex(z => z <= g.i.a + 1e-6);
        if (c < 0) c = cols.push(0) - 1;
        cols[c] = g.i.z;
        g.c = c;
      }
      for (const g of group) out.push([g.i, g.c, cols.length]);
      group = [];
    };
    for (const i of [...items].sort((p, q) => p.a - q.a || q.z - p.z)) {
      if (i.a >= end - 1e-6) close();
      group.push({ i });
      end = Math.max(end, i.z);
    }
    close();
    return out;
  }

  // A birthday is a candle, the same drawing everywhere.
  function candle(h) {
    const s = document.createElementNS(NS, 'svg'),
      path = a => s.append(attr(document.createElementNS(NS, 'path'), a));
    attr(s, { viewBox: '0 0 6 11', width: (h * 7) / 13, height: h, 'aria-hidden': 'true' });
    path({ class: 'flame', d: 'M3 0C4.7 1.7 5 2.6 5 3.3A2 2 0 0 1 1 3.3C1 2.6 1.3 1.7 3 0Z' });
    path({ d: 'M3 6v5', stroke: 'currentColor', 'stroke-width': 2.1 });
    return el('i', 'candle', s);
  }
  // The day heads have room for one name: "Ana's birthday" is Ana, "Dr. Ana Example" is Dr. Ana. The same words are
  // left out in Chinese.
  const nameIn = x =>
    /^(\S+\.\s+)*\S*/
      .exec(x.replace(/birthday|\u751f\u65e5|\bof\b/gi, ' ').trim())[0]
      .replace(/['\u2019]s?$|\u7684$/, '');

  // The text of an entry: headings, lists, times, bold words and links. It is made of nodes, so nothing in it can run.
  const MARKS =
    /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*\n]+)\*\*|https?:\/\/[^\s<>"\uff0c\u3002\uff1b\u3001\uff01\uff1f\uff08\uff09\u300a\u300b\u300c\u300d]+/gi;
  function words(node, text) {
    let at = 0;
    for (const m of text.matchAll(MARKS)) {
      let url = m[2],
        label = m[1];
      if (!url && !m[3]) {
        url = m[0].replace(/[.,!?;:'"*]+$/, '');
        if (url.endsWith(')') && !url.includes('(')) url = url.slice(0, -1);
        label = url.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/$/, '');
      }
      node.append(
        text.slice(at, m.index),
        url
          ? attr(el('a', '', label || url), { href: url, title: url, target: '_blank', rel: 'noopener noreferrer' })
          : el('b', '', m[3])
      );
      at = m.index + (m[1] || m[3] ? m[0] : url).length;
    }
    node.append(text.slice(at));
    return node;
  }
  function textView(text) {
    const view = el('div', 'cal-text');
    let list = null,
      was = '',
      gap = false;
    for (const raw of text.trim().split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) {
        gap = true;
        continue;
      }
      const head = /^#{1,6}\s+(.+)$/.exec(line),
        item = /^[-*\u2022]\s+(.+)$/.exec(line),
        time = /^(\d{1,2}[:.]\d\d(?:\s?[\u2013-]\s?\d{1,2}[:.]\d\d)?)\s+(\S.*)$/.exec(line),
        is = head ? 'head' : item ? 'list' : time ? 'times' : 'p';
      if (is !== was || gap) list = null;
      const start = n => {
        if (gap) n.classList.add('gap');
        view.append(n);
        return n;
      };
      if (head) words(start(el('h4')), head[1]);
      else if (item) {
        if (!list) list = start(el('ul'));
        list.append(words(el('li', /^(\t| {2,})/.test(raw) ? 'in' : ''), item[1]));
      } else if (time) {
        if (!list) list = start(el('div', 'times'));
        list.append(el('span', '', time[1]), words(el('div'), time[2]));
      } else words(start(el('p')), line);
      was = is;
      gap = false;
    }
    return view;
  }

  // The control that an arrow key reaches from here, by where things stand on the screen.
  function toward(e, root) {
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!step || e.altKey || e.ctrlKey || e.metaKey) return null;
    const [x, y] = step,
      r = e.target.getBoundingClientRect(),
      mid = (r.left + r.right) / 2,
      found = [];
    for (const n of root.querySelectorAll('button:not(:disabled), a[href], input, textarea')) {
      const q = n.getBoundingClientRect();
      if (n === e.target || !q.width || !q.height) continue;
      if (x) {
        const far = x > 0 ? q.left - r.right : r.left - q.right;
        if (far > -4 && q.top < r.bottom - 3 && q.bottom > r.top + 3) found.push([far, Math.abs(q.top - r.top), n]);
      } else {
        const far = y > 0 ? q.top - r.bottom : r.top - q.bottom;
        if (far > -Math.min(r.height, q.height) / 2) found.push([far, Math.max(0, q.left - mid, mid - q.right), n]);
      }
    }
    if (!found.length) return null;
    const near = Math.min(...found.map(f => f[0])) + (y ? 14 : 0);
    return found.filter(f => f[0] <= near).sort((p, q) => p[1] - q[1] || p[0] - q[0])[0][2];
  }
  function roam(e, root) {
    const to = toward(e, root);
    if (to) to.focus();
    if (/^Arrow/.test(e.key)) e.preventDefault();
    return !!to;
  }

  function mount(host, store, opts = {}) {
    const read =
      opts.now ||
      (() => {
        const t = new Date();
        return { d: dayOf(t.getFullYear(), t.getMonth(), t.getDate()), h: t.getHours() + t.getMinutes() / 60 };
      });
    let now = read(),
      T = now.d,
      FROM = T - PAST,
      TO = T + AHEAD;
    let stopped = false,
      endDrag = null;
    const preferences = () => {
      const control = btn(
        'cal-prefs',
        'Calendar shortcuts',
        e => opts.shortcuts?.(e.currentTarget),
        icon('M4 7h5M13 7h7M4 17h10M18 17h2M13 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0', 18)
      );
      control.dataset.cal = 'shortcuts';
      return control;
    };
    let setPop = null, setShade = null, miniHover = false;
    const settingsBtn = () => {
      const control = btn(
        'cal-settings',
        'Calendar settings',
        () => (setPop ? closeSettings() : openSettings()),
        icon(I.gear, 18, 1.7)
      );
      control.dataset.cal = 'settings';
      return control;
    };
    const exit = btn('cal-exit', 'Close calendar', () => leave(closeView), icon(I.x, 19));
    exit.dataset.cal = 'close';
    let first = T,
      lo = 8,
      span = 15,
      write = null,
      slip = null,
      panel = null,
      toast = null,
      railDay = T,
      selDay = T,
      mm = null,
      mvMonth = null,
      thaw = 0;

    // === 2. The page ===
    const title = el('h1'),
      month = btn(
        'cal-month',
        null,
        e => {
          if (hasRail()) return;
          if (panel?.kind === 'month') return void closePanel();
          openPanel('month');
          if (!e.detail) inPanel()?.focus({ preventScroll: true });
        },
        title,
        icon(I.down, 15, 2)
      );
    const seg = el(
      'div',
      'cal-seg',
      [
        ['1', ['Day']],
        ['3', ['3', el('span', 'cal-seg-u', ' days')]],
        ['7', ['7', el('span', 'cal-seg-u', ' days')]],
        ['month', ['Month']],
      ].map(([v, kids]) => {
        const b = btn('', null, () => setView(v), ...kids);
        b.dataset.n = v;
        return attr(b, { role: 'radio' });
      })
    );
    attr(seg, { role: 'radiogroup', 'aria-label': 'Calendar view' });
    const stepBy = dir => {
      if (page.dataset.view === 'month') {
        const cur = mvMonth || date(first), t = date(dayOf(cur.y, cur.m + dir, 1));
        mvMonth = { y: t.y, m: t.m };
        mm = { y: t.y, m: t.m, held: true };
        selDay = clamp(dayOf(t.y, t.m, 1), FROM, TO);
        paintMonthView();
        paintRail();
        return;
      }
      go(first + dir * count(), true);
    };
    const bar = el(
      'header',
      'cal-bar',
      month,
      el(
        'span',
        'cal-step',
        btn('', 'Earlier', () => stepBy(-1), icon(I.left, 18)),
        btn('td', null, () => {
          if (page.dataset.view === 'month') {
            const t = date(T);
            mvMonth = { y: t.y, m: t.m };
            mm = { y: t.y, m: t.m };
            selDay = T;
            paintMonthView();
            paintRail();
          } else go(T, true);
        }, 'Today'),
        btn('', 'Later', () => stepBy(1), icon(I.right, 18))
      ),
      el('span', 'cal-grow', settingsBtn(), preferences()),
      seg,
      btn('cal-new', 'Write', () => writeNext(), icon(I.plus, 18, 2)),
      exit
    );
    const corner = el('div', 'cal-corner'),
      hours = el('div', 'cal-hours'),
      grid = el('div', 'cal-grid', el('div', 'cal-axis', corner, hours)),
      mview = el('div', 'cal-mview'),
      rail = el('aside', 'cal-rail');
    const divider = attr(el('div', 'cal-divider'), {
      role: 'separator', tabindex: 0, 'aria-orientation': 'vertical', 'aria-label': 'Sidebar width',
    });
    const body = el('div', 'cal-body', grid, mview, divider, rail),
      holbar = el('div', 'cal-holbar'),
      reminder = el('div', 'cal-review'),
      foot = el('div', 'cal-foot');
    const page = el('div', 'cal-page', bar, reminder, holbar, body, foot);
    page.dataset.view = opts.view ? String(opts.view) : host.clientWidth >= 640 ? '7' : '3';
    host.classList.add('cal');
    host.replaceChildren(page);
    const sections = new Map();
    for (let h = 0; h < 24; h += 2) {
      const s = el('span', h === 12 || h === 18 ? 'main' : '', String(h).padStart(2, '0'));
      s.dataset.h = h;
      s.style.setProperty('--at', h);
      hours.append(s);
    }
    const nowMark = el('span', 'is-now');
    hours.append(nowMark);

    const wide = () => host.clientWidth >= 640,
      hasRail = () => getComputedStyle(rail).display !== 'none',
      count = () => +getComputedStyle(page).getPropertyValue('--n') || 3,
      compact = () => !wide() && page.dataset.view === '7';
    const back = n => {
      if (n && n.isConnected && !matchMedia('(hover: none)').matches) focusOn(n);
    }; // the focus returns for keys; on a touch screen nothing keeps a ring
    const rel = d => (d === T ? 'Today' : d === T + 1 ? 'Tomorrow' : d === T - 1 ? 'Yesterday' : DAYS[date(d).w]);
    const near = d => // inside a sentence
      Math.abs(d - T) < 2 ? rel(d).toLowerCase() : `${DAYS[date(d).w].slice(0, 3)} ${date(d).d} ${MONTHS[date(d).m].slice(0, 3)}`;

    const widthKey = 'lyra.calendar.sidebar';
    let preferred = 262, resizing = null;
    try { preferred = Number(localStorage.getItem(widthKey)) || preferred; } catch {}
    function setWidth(value, persist = false) {
      if (!hasRail()) return;
      const max = Math.min(460, host.clientWidth - 820),
        width = Math.round(clamp(value, 220, max));
      page.style.setProperty('--rail', width + 'px');
      attr(divider, { 'aria-valuemin': 220, 'aria-valuenow': width, 'aria-valuemax': max });
      if (persist) {
        preferred = width;
        try { localStorage.setItem(widthKey, String(width)); } catch {}
      }
    }
    divider.onpointerdown = e => {
      if (e.button || resizing) return;
      e.preventDefault();
      divider.setPointerCapture(e.pointerId);
      resizing = { id: e.pointerId, x: e.clientX, width: rail.offsetWidth, day: first };
      page.classList.add('cal-resizing');
    };
    divider.onpointermove = e => {
      if (resizing?.id !== e.pointerId) return;
      setWidth(resizing.width + resizing.x - e.clientX);
      go(resizing.day);
    };
    divider.onlostpointercapture = e => {
      if (resizing?.id !== e.pointerId) return;
      resizing = null;
      page.classList.remove('cal-resizing');
      setWidth(rail.offsetWidth, true);
    };
    const resizeTo = width => {
      const keep = first;
      setWidth(width, true);
      go(keep);
    };
    divider.ondblclick = () => resizeTo(262);
    divider.onkeydown = e => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      e.stopPropagation();
      resizeTo(e.key === 'Home' ? 220 : e.key === 'End' ? 460 : rail.offsetWidth + (e.key === 'ArrowLeft' ? 16 : -16));
    };
    setWidth(preferred);

    // === 3. One day ===
    // What a block is drawn with: pixels per hour, and the width of a day.
    let scale = { px: 36, w: 100 };
    function measure() {
      const s = getComputedStyle(page),
        size = k => parseFloat(s.getPropertyValue(k)) || 0,
        frame = size('--head') + size('--foot'),
        px = (Math.max(size('--day-h') || grid.clientHeight, frame + size('--hour-min') * span) - frame) / span,
        w = dayW() - size('--gap'),
        same = Math.abs(px - scale.px) < 0.1 && Math.abs(w - scale.w) < 1;
      scale = { px, w };
      return !same;
    }
    function section(d) {
      const head = btn('cal-head', null, e => openErrands(d, !e.detail)),
        lane = el('div', 'cal-lane'),
        s = el('section', 'cal-day', head, lane);
      s.dataset.d = d;
      s.head = head;
      s.lane = lane;
      head.tabIndex = -1;
      sections.set(d, s);
      return s;
    }
    function gaps(items, d) {
      const out = [];
      let a = d === T ? Math.max(lo, now.h) : lo;
      for (const i of [...items].sort((p, q) => p.a - q.a)) {
        if (i.a - a >= 0.25) out.push([a, i.a]);
        a = Math.max(a, i.z);
      }
      if (lo + span - a >= 0.25) out.push([a, lo + span]);
      return out;
    }
    const isOffDay = d => {
      const h = store.showHolidays() ? store.holiday(d) : null;
      if (h?.type === 'work') return false;
      if (h?.type === 'off') return true;
      const w = date(d).w;
      return w === 0 || w === 6;
    };
    const face = (i, sign, showLoc = false) => {
      const imp = impOf(i.row),
        loc = showLoc && i.row.location ? parseLocation(i.row.location) : null,
        clockSpan = [el('span', 'a', clock(i.a)), el('span', 'to', '\u2013'), el('span', 'e', clock(i.z))];
      return el(
        'span',
        'in',
        el('span', 't', imp === 'normal' ? clockSpan : tmPill(imp, '', ...clockSpan)),
        el('span', 'x', i.x),
        loc ? el('span', 'bl', loc.display) : null,
        sign
      );
    };
    // the lock is drawn only where it differs from the rule: Personal is locked, Lyra is open
    const lockSign = i => (i.lock !== (i.k === 'p') ? el('span', 'lk', icon(i.lock ? I.lock : I.open, 11, 2.4)) : null);
    // The parts of a meeting stand inside it, at their own times and a little darker, and the name of the meeting takes the
    // largest room beside them. Where that is too small for a name, or several parts would stand above it, the parts become a
    // list below the name, and lines at the edge show their times.
    function nest(b, i, parts, w) {
      const { px } = scale,
        h = (i.z - i.a) * px,
        desk = wide(),
        lh = desk ? 17 : 15,
        slim = compact(), // seven days on a phone: only times
        clash = parts.some((p, k) => k && p.a < parts[k - 1].z - 1e-6),
        narrow = !slim && !clash && w < 84, // no room for names of parts, their lines at the edge remain
        inn = b.firstChild,
        t = inn.querySelector('.t'),
        x = inn.querySelector('.x'),
        free = [];
      let at = i.a;
      for (const p of [...parts, { a: i.z, z: i.z }]) {
        free.push({ a: at, h: (p.a - at) * px });
        at = Math.max(at, p.z);
      }
      const big = free.reduce((p, q) => (q.h > p.h ? q : p)),
        lead = free[0].h,
        low = Math.min(...parts.map(p => (p.z - p.a) * px)), // the lowest part, too low for its own name below 11 px
        room = Math.floor((h - (desk ? 11 : 9) - lh - 3) / lh + 0.02), // lines below the time
        late = parts.length > 1 && lead < 4 + 2 * lh && room >= parts.length + 2, // several parts do not stand above the name
        list = clash || (!slim && (narrow || late || low < 11 || big.h < 2 * lh + 3 || (lead > 1 && lead < 11.4))),
        label = p => [el('b', '', clock(p.a)), slim ? null : [el('span', '', p.x), p.lock ? icon(I.lock, 10.5, 2.6) : null]];
      b.classList.add('nest', list ? 'list' : 'inset');
      b.classList.toggle('slim', slim);
      b.classList.toggle('narrow', narrow);
      b.style.setProperty('--lh', lh + 'px');
      for (const p of parts) {
        const high = (p.z - p.a) * px,
          n = el('span', 'cal-band', list || high < 11 ? null : label(p));
        n.dataset.part = p.id;
        n.classList.toggle('low', high < 15);
        n.style.top = (100 * (p.a - i.a)) / (i.z - i.a) + '%';
        n.style.height = (100 * (p.z - p.a)) / (i.z - i.a) + '%';
        inn.append(n);
      }
      if (narrow) return;
      if (slim && !list) {
        // the start stands above the first part and the end below the last one, where there is room for them
        const a = t.querySelector('.a'),
          e = t.querySelector('.e');
        if (a) a.hidden = lead < 11;
        if (e) e.hidden = free.at(-1).h < 13;
        if (a && lead < 17) {
          t.style.top = '0';
          a.style.cssText = `font-size:${Math.min(11, lead * 0.9)}px;line-height:${lead + 1}px`;
        }
        return;
      }
      if (list) {
        b.style.setProperty('--rows', 9);
        const need = Math.max(1, Math.round(x.scrollHeight / lh)),
          all = room - parts.length >= Math.min(need, 2);
        b.style.setProperty('--rows', Math.max(1, Math.min(need, room - (all ? parts.length : 1))));
        const lines = all ? parts : [];
        for (const p of lines) {
          const n = el('span', 'pt', label(p));
          n.dataset.part = p.id;
          inn.append(n);
        }
        if (!all && parts.length > 1 && room > 1) inn.append(el('span', 'pt', `${parts.length} parts`));
        return;
      }
      const from = f => (f.a - i.a) * px,
        whole = v => Math.max(0, Math.floor(v / lh + 0.02) * lh), // full lines only
        put = (n, top, high) => {
          n.style.top = top + 'px';
          if (high != null) n.style.maxHeight = high + 'px';
        };
      if (lead >= 34) {
        put(t, 4);
        put(x, 4 + lh, whole(lead - 4) - lh);
      } else if (lead >= 11.4 && big !== free[0]) {
        put(t, 0);
        t.style.fontSize = Math.min(desk ? 12 : 11.5, lead * 0.9) + 'px';
        t.style.lineHeight = lead + 1 + 'px';
        const top = big.h >= 4 * lh + 3 && whole(big.h - 3) === whole(big.h - 1) ? 3 : 1;
        put(x, from(big) + top, whole(big.h - top));
      } else {
        put(t, from(big) + 3);
        put(x, from(big) + 3 + lh, whole(big.h - 3) - lh);
        const lk = inn.querySelector('.lk');
        if (lk) lk.style.top = from(big) + 4 + 'px';
      }
    }
    const inside = (i, p) => p.a >= i.a - 1e-6 && p.z <= i.z + 1e-6;
    function paint(d) {
      const s = sections.get(d);
      if (!s) return;
      const items = store.items(d).filter(i => !(write && write.id === i.id && write.was.d === d)),
        openErrs = store.errands(d).filter(e => !e.done),
        left = openErrs.length,
        critDue = openErrs.some(e => isCrit(e.row)),
        cakes = store.birthdays(d),
        hol = store.showHolidays() ? store.holiday(d) : null,
        hLabel = holName(hol),
        prevHol = store.showHolidays() ? store.holiday(d - 1) : null,
        hShow = hLabel && hLabel !== holName(prevHol) ? hLabel : '',
        { d: n, m, w } = date(d),
        short = compact(),
        names = cakes.map(c => nameIn(c.x)).filter(Boolean).join(', '),
        nested = [],
        kids = [];
      s.classList.toggle('is-today', d === T);
      s.classList.toggle('is-past', d < T);
      s.classList.toggle('is-off', isOffDay(d));
      s.classList.toggle('is-work', !!(hol?.type === 'work'));
      s.head.classList.toggle('has-er', !!(left || critDue));
      s.head.replaceChildren(
        el('b', '', short && d !== T ? DAYS[w].slice(0, 3) : rel(d)),
        el(
          'span',
          'dt',
          short ? String(n) : Math.abs(d - T) < 2 ? `${DAYS[w].slice(0, 3)} ${n}` : `${n} ${MONTHS[m].slice(0, 3)}`,
          cakes.length ? standsFor(el('span', 'cake', candle(12), short ? null : el('span', 'nm', names)), cakes) : null,
          !short && !cakes.length && hShow ? el('span', 'hol', hShow) : null,
          !short && hol?.type === 'work' ? el('span', 'cal-wk', '\u73ed') : null
        ),
        ...(critDue && !short ? [standsFor(tmPill('critical', 'cal-due', 'due'), openErrs.filter(e => isCrit(e.row)))] : left ? [el('span', 'er', icon(I.box, 13, 2), String(left))] : [])
      );
      attr(s.head, {
        'aria-label': `${DAYS[w]} ${n} ${MONTHS[m]}.${hLabel ? ' ' + hLabel + '.' : ''} ${cakes.map(c => c.x + '. ').join('')}${left ? `${left} errand${left > 1 ? 's' : ''}` : 'No errands'}`,
      });
      for (const [i, c, of] of share(items)) {
        const parts = store.parts(d, i.row.id).filter(p => inside(i, p) && !(write && write.id === p.id)),
          b = btn(
            `cal-b cal-face ${i.k}${of > 1 ? ' split' : ''}${d < T || (d === T && i.z <= now.h) ? ' past' : ''}`,
            null,
            null,
            face(i, i.moved ? null : lockSign(i), !parts.length)
          );
        attr(b, {
          'aria-label': `${clock(i.a)} to ${clock(i.z)}, ${i.x}${i.moved ? `, moved by ${i.moved.by}` : ''}${parts.map(p => `. ${clock(p.a)} ${p.x}`).join('')}`,
        });
        b.dataset.id = i.id;
        b.dataset.a = i.a;
        b.style.cssText = `--a:${i.a};--z:${i.z};--i:${c};--of:${of}`;
        if (i.moved) b.append(el('span', 'by', opts.person(i.row.last_move_by).avatar)); // it may stand on the edge
        if (slip && slip.item.d === d && markOf(slip.item) === i.id) b.classList.add('sel');
        if (parts.length) nested.push([b, i, parts, scale.w / of - (of > 1 ? 1 : 0)]);
        kids.push([i.a, b]);
      }
      if (d >= T)
        for (const [a, z] of gaps(items, d)) {
          const g = btn('cal-gap', `Free from ${clock(a)} to ${clock(z)}`);
          g.dataset.a = a;
          g.dataset.z = z;
          g.style.cssText = `--a:${a};--z:${z}`;
          kids.push([a, g]);
        }
      kids.sort((p, q) => p[0] - q[0]);
      s.lane.replaceChildren(
        ...kids.map(([, n2]) => {
          n2.tabIndex = -1;
          return n2;
        }),
        ...(d === T && now.h > lo && now.h < lo + span ? [el('i', 'cal-now')] : [])
      );
      for (const one of nested) nest(...one); // in the page, because a list counts its lines
    }
    const each = fn => {
      for (let d = FROM; d <= TO; d++) fn(d);
    };
    function build() {
      for (const s of sections.values()) s.remove();
      sections.clear();
      grid.append(...Array.from({ length: TO - FROM + 1 }, (_, i) => section(FROM + i)));
      measure();
      each(paint);
      roving();
    }
    // A private part that stayed behind, because someone else moved or closed its meeting, is named above the days.
    function remind() {
      const ids = store.review().map(String),
        i = ids.length ? store.find(ids[0]) : null;
      reminder.replaceChildren(
        ...(ids.length
          ? [
              btn(
                '',
                null,
                e => showLeft(ids[0], !e.detail),
                ids.length > 1
                  ? `${ids.length} private parts stayed behind when their meetings changed`
                  : `${i ? `\u201c${i.x}\u201d` : 'A private part'} stayed behind when its meeting changed`,
                icon(I.right, 15, 2)
              ),
            ]
          : [])
      );
    }
    // A Chinese or Japanese word that is not finished yet would break apart when its line is drawn again. The list waits for it.
    let word = null,
      waiting = false;
    page.addEventListener('compositionstart', e => (word = e.target));
    function finishWord(e) {
      if (word !== e.target) return;
      word = null;
      if (waiting) setTimeout(() => !stopped && refresh());
    }
    page.addEventListener('compositionend', finishWord);
    page.addEventListener('input', e => e.isComposing === false && finishWord(e));
    function refresh() {
      const active = document.activeElement;
      waiting = !!word && word === active;
      if (waiting) return;
      // Preserve an in-progress errand and the active control while SSE updates
      // the list. A timed draft owns its original row, even across refreshes.
      const dayActive = active?.closest('.cal-day')?.dataset.d;
      const dayFocus = dayActive && { id: active.dataset.id, a: active.dataset.a };
      const holder = panel?.kind === 'errands' ? panel.n : rail;
      const add = holder.querySelector('.cal-list .add');
      const inList = active?.closest('.cal-list') && holder.contains(active);
      const id = inList && active.closest('[data-id]')?.dataset.id;
      const focused = inList && add?.contains(active);
      const caret = focused && active.tagName === 'INPUT' && [active.selectionStart, active.selectionEnd];
      measure();
      each(paint);
      settle();
      paintHolBar();
      if (page.dataset.view === 'month') paintMonthView();
      paintRail();
      remind();
      if (panel) openPanel(panel.kind, panel.d, true);
      const next = panel?.kind === 'errands' ? panel.n : rail;
      if (add && (focused || add.querySelector('input').value)) {
        next.querySelector('.cal-list .add')?.replaceWith(add);
        if (focused && add.isConnected) {
          active.focus({ preventScroll: true });
          if (caret) active.setSelectionRange(...caret);
        }
      } else if (id) {
        next.querySelector('[data-id="' + CSS.escape(id) + '"]')?.focus({ preventScroll: true });
      }
      roving();
      if (dayFocus && !write) {
        const s = sections.get(Number(dayActive));
        const b = dayFocus.id && blockFor(dayFocus.id, Number(dayActive));
        const gap = dayFocus.a && s?.lane.querySelector('[data-a="' + CSS.escape(dayFocus.a) + '"]');
        if (s) focusOn(b || gap || s.head);
      }
      if (slip) renew(slip);
    }
    // Resolve the exact occurrence from the current list, including the meeting
    // of a nested part. A detached slip or a missing parent is private.
    function sharedItem(id, d) {
      const i = store.find(id, d);
      if (!i || i.lock) return null;
      if (i.row.parent_id) {
        const parent = store.find(i.row.parent_id, d);
        if (!parent || parent.lock) return null;
      }
      return i;
    }
    const sharedDay = ({ row }) => row.kind === 'birthday' ? row.day_date : row.origin_day || row.day_date;
    function blockFor(id, d) {
      return sections.get(d)?.lane.querySelector('[data-id="' + CSS.escape(String(id)) + '"]');
    }

    // === 4. Scale, scrolling, title ===
    const dayW = () => sections.get(FROM).getBoundingClientRect().width,
      hourPx = () => sections.get(first).lane.offsetHeight / span;
    // only the days on the screen and their neighbours are drawn (class `on`): seven days appear three times faster on a slow phone
    let shown = [];
    function draw() {
      const next = [];
      for (let d = first - 1; d <= first + count(); d++) if (sections.has(d)) next.push(sections.get(d));
      for (const s of shown) if (!next.includes(s)) s.classList.remove('on');
      for (const s of next) s.classList.add('on');
      shown = next;
    }
    const onScreen = d => d >= first && d < first + count();
    function go(d, smooth) {
      d = clamp(d, FROM, TO - count() + 1);
      if (page.dataset.view === 'month' || !dayW()) {
        first = d;
        return;
      }
      const far = Math.abs(d - first) > 21;
      grid.scrollTo({
        left: (d - FROM) * dayW(),
        behavior: smooth && !far && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant',
      });
      if (!smooth || far) {
        seen();
        settle();
      }
    }
    function setView(n, transient = false) {
      const keep = page.dataset.view === 'month' ? selDay : first;
      page.dataset.view = String(n);
      page.toggleAttribute('data-guided', transient);
      if (!transient && opts.onView) opts.onView(n);
      marks();
      if (page.dataset.view === 'month') {
        closePanel();
        closeSlip();
        const t = date(keep);
        mvMonth = { y: t.y, m: t.m };
        selDay = clamp(keep, FROM, TO);
        paintMonthView();
        paintHolBar();
        paintFoot();
        return;
      }
      measure();
      each(paint);
      go(keep);
      paintHolBar();
    }
    function marks() {
      for (const b of seg.children) attr(b, { 'aria-checked': String(b.dataset.n === page.dataset.view) });
    }
    function paintHolBar() {
      if (page.dataset.view === 'month' || !store.showHolidays()) {
        holbar.replaceChildren();
        return;
      }
      const seenRun = new Set(), pills = [];
      for (let d = first; d < first + count(); d++) {
        const h = store.holiday(d);
        if (h?.type !== 'off') continue;
        let a = d, z = d;
        while (a > d - 14 && store.holiday(a - 1)?.type === 'off') a--;
        while (z < d + 14 && store.holiday(z + 1)?.type === 'off') z++;
        if (seenRun.has(a)) continue;
        seenRun.add(a);
        const daysOff = z - a + 1;
        let label = '';
        for (let k = a; k <= z; k++) {
          const nm = holName(store.holiday(k));
          if (nm && (!label || /festival|new year|national|labor|labour|mid-autumn|dragon|qingming/i.test(nm))) {
            label = nm;
            if (/spring festival(?! eve)|new year|national day/i.test(nm)) break;
          }
        }
        const sa = date(a), sz = date(z);
        const spanTxt = daysOff === 1
          ? `${sa.d} ${MONTHS[sa.m]}`
          : sa.m === sz.m
            ? `${sa.d} to ${sz.d} ${MONTHS[sa.m]}, ${daysOff} days off`
            : `${sa.d} ${MONTHS[sa.m]} to ${sz.d} ${MONTHS[sz.m]}, ${daysOff} days off`;
        pills.push(el('span', 'cal-holpill', el('span', 'cal-holtag off', '\u4f11'), `${label ? label + ', ' : ''}${spanTxt}`));
      }
      holbar.replaceChildren(...pills);
    }
    function paintMonthView() {
      if (page.dataset.view !== 'month') return;
      const cur = mvMonth || date(first);
      mvMonth = { y: cur.y, m: cur.m };
      const { y, m } = mvMonth;
      title.replaceChildren(MONTHS[m], el('span', '', ` ${y}`));
      attr(month, { 'aria-label': `${MONTHS[m]} ${y}` });
      const firstOf = dayOf(y, m, 1),
        len = dayOf(y, m + 1, 1) - firstOf,
        lead = (date(firstOf).w + 6) % 7,
        total = Math.ceil((lead + len) / 7) * 7,
        start = firstOf - lead;
      const dows = el('div', 'cal-mdows', ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(x => el('span', '', x)));
      const cells = [];
      const phoneGrid = el('div', 'cal-pm-grid', ['M', 'T', 'W', 'T', 'F', 'S', 'S'].map(x => el('span', 'cal-pm-dow', x)));
      const dayEntries = d => {
        const evs = store.items(d).map(i => ({ item: i, t: i.a, kind: 'event' }));
        const errs = store.errands(d).filter(e => !e.done && isHigh(e.row)).map(e => ({
          item: e, t: e.row.due_minute != null ? e.row.due_minute / 60 : -1, kind: 'errand',
        }));
        return [...errs, ...evs].sort((p, q) => p.t - q.t || impRank(q.item.row) - impRank(p.item.row));
      };
      for (let i = 0; i < total; i++) {
        const d = start + i,
          dt = date(d),
          inMo = dt.m === m && dt.y === y,
          hol = store.showHolidays() ? store.holiday(d) : null,
          tag = holTag(hol),
          hLbl = holName(hol),
          prevHLbl = store.showHolidays() ? holName(store.holiday(d - 1)) : '',
          hShow = hLbl && hLbl !== prevHLbl ? hLbl : '',
          cakes = store.birthdays(d),
          rows = dayEntries(d),
          allItems = store.items(d),
          maxImp = [...allItems, ...store.inner(d), ...store.errands(d).filter(e => !e.done), ...cakes]
            .reduce((acc, x) => Math.max(acc, impRank(x.row)), 0);
        const cls = `cal-mcell${inMo ? '' : ' is-out'}${d === T ? ' is-today' : ''}${d === selDay && d !== T ? ' is-sel' : ''}${isOffDay(d) ? ' is-off' : ''}${hol?.type === 'work' ? ' is-work' : ''}`;
        const hd = el(
          'div',
          'cal-mcell-hd',
          el('span', 'cal-mcell-d', String(dt.d)),
          dt.d === 1 ? el('span', 'cal-mcell-mo', MONTHS[dt.m].slice(0, 3)) : null,
          cakes.length ? standsFor(el('span', 'cal-mcell-cake', candle(11), nameIn(cakes[0].x)), cakes.slice(0, 1)) : null,
          !cakes.length && hShow ? el('span', 'cal-mcell-hol', hShow) : null,
          tag ? el('span', `cal-mcell-tag cal-holtag ${hol.type === 'off' ? 'off' : 'work'}`, tag) : null
        );
        const list = [];
        const MAX = 6;
        for (const entry of rows.slice(0, MAX)) {
          const it = entry.item, imp = impOf(it.row), isErr = entry.kind === 'errand';
          const tmTxt = isErr ? (it.row.due_minute != null ? clock(it.row.due_minute / 60) : 'due') : clock(it.a);
          const past = !isErr && (d < T || (d === T && it.z <= now.h));
          const rowBtn = btn(
            `cal-mo-ev ${it.k}${imp === 'critical' ? ' is-crit' : ''}${past ? ' past' : ''}`,
            null,
            e => {
              e.stopPropagation();
              show({ id: it.id, d: it.d, at: () => rowBtn, over: true, key: !e.detail });
            },
            el('span', 'cal-mo-bar'),
            tmPill(imp, '', tmTxt),
            el('span', 'cal-mo-nm', it.x)
          );
          rowBtn.dataset.id = it.id;
          list.push(rowBtn);
        }
        if (rows.length > MAX) {
          list.push(btn('cal-mo-more', null, e => {
            e.stopPropagation();
            selDay = first = clamp(d, FROM, TO);
            setView(1);
          }, `+${rows.length - MAX} more`));
        }
        const cell = el('div', cls, hd, ...list);
        cell.dataset.d = d;
        cell.onclick = e => {
          if (e.target.closest('button') || d < FROM || d > TO) return;
          selDay = d;
          if (d >= T) {
            const from = d === T ? now.h : 9;
            let a = 9, z = 10;
            for (const [ga, gz] of gaps(store.items(d), d)) {
              const s = Math.max(Math.ceil(ga * 4 - 1e-6) / 4, Math.ceil(from * 2) / 2);
              if (gz - s >= 1) { a = s; z = s + 1; break; }
            }
            startWrite({ d, a, z, more: true, at: () => mview.querySelector(`[data-d="${d}"]`) || cell });
          } else paintMonthView();
        };
        cells.push(cell);

        // Phone compact month cell
        const hasP = allItems.some(x => x.k === 'p'), hasL = allItems.some(x => x.k === 'l');
        const pCell = btn(
          `cal-pm-cell${inMo ? '' : ' is-out'}${d === T ? ' is-today' : ''}${d === selDay ? ' is-sel' : ''}${isOffDay(d) ? ' is-off' : ''}${hol?.type === 'work' ? ' is-work' : ''}${maxImp === 2 ? ' is-crit' : maxImp === 1 ? ' is-imp' : ''}`,
          `${dt.d} ${MONTHS[dt.m]}${hLbl ? ', ' + hLbl : ''}`,
          () => {
            selDay = d;
            paintMonthView();
          },
          cakes.length ? standsFor(el('span', 'cal-pm-cake', candle(10)), cakes) : null,
          tag ? el('span', `cal-pm-tag ${hol.type === 'off' ? 'off' : 'work'}`, tag) : null,
          standsFor(el('span', 'cal-pm-num', String(dt.d)), maxImp ? highOn(d) : []),
          hShow ? el('span', 'cal-pm-hol', hShow) : null,
          hasP || hasL ? el('span', 'cal-pm-dots', hasL ? el('i', 'l') : null, hasP ? el('i') : null) : null
        );
        pCell.dataset.d = d;
        pCell.disabled = d < FROM || d > TO;
        phoneGrid.append(pCell);
      }
      // Phone selected day agenda + Coming up
      const sdt = date(selDay);
      const agHead = selDay === T ? 'Today' : `${DAYS[sdt.w]} ${sdt.d} ${MONTHS[sdt.m].slice(0, 3)}`;
      const agRows = [
        ...store.birthdays(selDay).map(c => ({ item: c, kind: 'birthday', t: -2 })),
        ...store.errands(selDay).filter(e => !e.done).map(e => ({ item: e, kind: 'errand', t: e.row.due_minute != null ? e.row.due_minute / 60 : -1 })),
        ...store.items(selDay).map(i => ({ item: i, kind: 'event', t: i.a })),
      ].sort((p, q) => p.t - q.t || impRank(q.item.row) - impRank(p.item.row));
      const agItems = agRows.length
        ? agRows.map(({ item: it, kind }) => {
            const imp = impOf(it.row), loc = it.row.location ? parseLocation(it.row.location) : null;
            const past = kind === 'event' && (selDay < T || (selDay === T && it.z <= now.h));
            const tm = kind === 'birthday' ? candle(13) : tmPill(imp, '', kind === 'errand' ? (it.row.due_minute != null ? clock(it.row.due_minute / 60) : 'due') : clock(it.a));
            const rbtn = btn(
              `cal-pm-row ${it.k}${past ? ' past' : ''}`,
              null,
              e => show({ id: it.id, d: it.d, at: () => rbtn, over: true, key: !e.detail }),
              el('span', 'cal-mo-bar'),
              el('span', 'tm', tm),
              el('span', 'info', el('div', 'ttl', it.x), loc ? el('div', 'loc', loc.display) : null)
            );
            rbtn.dataset.up = it.id;
            return rbtn;
          })
        : [el('p', 'cal-pm-empty', 'No entries on this day.')];
      const phoneAgenda = el('div', 'cal-pm-agenda', el('h2', '', agHead), ...agItems, comingUp());
      mview.replaceChildren(dows, el('div', 'cal-mgrid', ...cells), phoneGrid, phoneAgenda);
    }
    function closeSettings() {
      if (!setPop) return false;
      setPop.remove();
      setShade?.remove();
      setPop = setShade = null;
      return true;
    }
    function openSettings() {
      closeSettings();
      closeSlip();
      const swRow = (titleTxt, subTxt, checked, onToggle, disabled = false) => {
        const b = btn(
          'cal-set-row',
          null,
          () => !b.disabled && onToggle(b),
          el('span', 'tx', el('b', '', titleTxt), el('small', '', subTxt)),
          el('span', 'cal-sw')
        );
        b.disabled = disabled;
        return attr(b, { role: 'switch', 'aria-checked': String(!!checked) });
      };
      const holRow = swRow(
        'Public holidays, China',
        '\u4f11 day off, \u73ed working weekend',
        store.showHolidays(),
        async b => {
          const next = b.getAttribute('aria-checked') !== 'true';
          attr(b, { 'aria-checked': String(next) });
          const ok = await store.setShowHolidays(next);
          if (!ok && b.isConnected) attr(b, { 'aria-checked': String(!next) });
        }
      );
      holRow.dataset.calSetting = 'holidays';
      const inAppRow = swRow(
        'Reminders in Lyra',
        'A banner at the top of any page',
        remPref('inapp', true),
        b => {
          const next = b.getAttribute('aria-checked') !== 'true';
          setRemPref('inapp', next);
          attr(b, { 'aria-checked': String(next) });
          if (next) syncReminders();
        }
      );
      inAppRow.dataset.calSetting = 'inapp';
      const notifSupported = typeof Notification !== 'undefined';
      const denied = notifSupported && Notification.permission === 'denied';
      const devOn = notifSupported && Notification.permission === 'granted' && remPref('browser', false);
      const devSub = !notifSupported
        ? 'Not supported in this browser'
        : denied
          ? 'Blocked in browser settings'
          : 'Also when Lyra is in the background (generic lock-screen text)';
      const devRow = swRow(
        'Reminders on this device',
        devSub,
        devOn,
        async b => {
          const want = b.getAttribute('aria-checked') !== 'true';
          if (!want) {
            setRemPref('browser', false);
            attr(b, { 'aria-checked': 'false' });
            return;
          }
          let perm = Notification.permission;
          if (perm === 'default') {
            try { perm = await Notification.requestPermission(); } catch { perm = 'denied'; }
          }
          const granted = perm === 'granted';
          setRemPref('browser', granted);
          attr(b, { 'aria-checked': String(granted) });
          if (granted) syncReminders();
          else {
            b.querySelector('small').textContent = 'Blocked in browser settings';
            b.disabled = true;
          }
        },
        !notifSupported || denied
      );
      devRow.dataset.calSetting = 'browser';
      setShade = el('div', 'cal-shade');
      setShade.onclick = () => closeSettings();
      setPop = attr(
        el(
          'div',
          'cal-set-pop',
          el('div', 'cal-set-hd', el('h2', '', 'Calendar settings'), btn('', 'Close settings', () => closeSettings(), icon(I.x, 17))),
          holRow,
          inAppRow,
          devRow
        ),
        { role: 'dialog', 'aria-label': 'Calendar settings' }
      );
      page.append(setShade, setPop);
    }
    function seen() {
      if (page.dataset.view === 'month' || !dayW()) return;
      first = clamp(FROM + Math.round(grid.scrollLeft / dayW()), FROM, TO);
      draw();
      const { y, m } = date(first),
        here = first <= T && T < first + count();
      title.replaceChildren(MONTHS[m], el('span', '', ` ${y}`));
      attr(month, { 'aria-label': `${MONTHS[m]} ${y}` });
      const back = corner.firstChild;
      if (here && back) back.remove();
      if (!here && !back)
        corner.append(
          btn('', 'Back to today', () => go(T, true), icon(I.page, 25, 1.5), el('b', '', String(date(T).d)))
        );
      nowMark.hidden = !here || now.h < lo || now.h > lo + span;
      nowMark.textContent = clock(now.h);
      nowMark.style.setProperty('--at', now.h);
      for (const s of hours.children)
        if (s !== nowMark) {
          const h = +s.dataset.h;
          s.hidden = h < lo || h >= lo + span || (!nowMark.hidden && Math.abs(h - now.h) < 0.45);
          s.classList.toggle('first', h === lo);
        }
      paintHolBar();
    }
    // 08 to 23 by default. Only while an earlier or later entry is on the screen does the scale grow.
    function settle() {
      let a = 8,
        z = 23;
      for (let d = first; d < first + count(); d++)
        for (const i of store.items(d)) {
          a = Math.min(a, Math.floor(i.a));
          z = Math.max(z, Math.ceil(i.z));
        }
      if (write && draft) {
        a = Math.min(a, Math.floor(write.a));
        z = Math.max(z, Math.ceil(write.z));
      }
      if (a !== lo || z - a !== span) {
        lo = a;
        span = z - a;
        grid.style.setProperty('--h0', lo);
        grid.style.setProperty('--hn', span);
        measure();
        for (let d = first - 7; d < first + 14; d++) paint(d);
        seen();
        setTimeout(() => slip?.n && placeSlip(slip), 260); // the block stands still again after the change of scale
      }
      paintFoot();
      if (hasRail() || (panel && panel.kind === 'month')) paintMonth();
    }
    // On a phone a sheet and the keyboard take room away. The hours keep the size and the place they had before.
    let hold = 0,
      holdTop = 0;
    function keepHours() {
      if (hold) return;
      hold = grid.clientHeight;
      holdTop = grid.scrollTop;
      page.style.setProperty('--day-h', hold + 'px');
    }
    function melt(now2) {
      if (!hold || write || (slip && slip.lifted)) return;
      if (now2 || grid.clientHeight >= hold - 1) {
        hold = 0;
        page.style.removeProperty('--day-h');
        grid.scrollTop = holdTop;
        settle();
      }
    }
    let frame = 0,
      rest = 0;
    grid.addEventListener(
      'scroll',
      () => {
        // a small slip belongs to the place where it was opened
        if (slip?.n && !slip.big && Math.hypot(grid.scrollLeft - slip.x, grid.scrollTop - slip.y) > 4) closeSlip();
        hint();
        if (!frame)
          frame = requestAnimationFrame(() => {
            frame = 0;
            const was = first;
            seen();
            if (was !== first) roving();
            if (slip?.n && slip.big && wide() && blockOf(slip)) {
              if (onScreen(slip.item.d)) placeSlip(slip);
              else closeSlip();
            }
          });
        clearTimeout(rest);
        rest = setTimeout(settle, 140);
      },
      { passive: true }
    );
    let lastW = 0;
    const sizing = new ResizeObserver(() => {
      if (stopped) return;
      const w = host.clientWidth;
      if (w && w !== lastW) {
        const keep = first;
        lastW = w;
        setWidth(preferred);
        if (slip && !slip.big) closeSlip();
        measure();
        each(paint);
        paintRail();
        go(keep);
      } else if (w && !write && measure()) store.nested().forEach(paint);
      if (write) along();
      else melt();
      if (slip?.n) placeSlip(slip);
    });
    sizing.observe(host);
    // The line under the days, or the one above them, takes room from the hours. The parts are fitted anew one frame later.
    const room = new ResizeObserver(() =>
      requestAnimationFrame(() => {
        if (!stopped && !write && grid.clientWidth && measure()) store.nested().forEach(paint);
      })
    );
    room.observe(grid);
    function tick() {
      if (stopped) return;
      const n = read();
      if (n.d !== T) {
        const at = document.activeElement,
          list = panel,
          line = (list ? list.n : rail).querySelector('.add input'),
          words = line?.value.trim() && line.value,
          day = words ? Math.max(n.d, list ? list.d : railDay) : n.d;
        if (write || (word && word === at)) return; // the new day waits for them
        now = n;
        T = n.d;
        FROM = T - PAST;
        TO = T + AHEAD;
        first = T;
        railDay = list ? T : day;
        mm = null;
        closeSlip();
        closePanel();
        build();
        go(T);
        paintRail();
        // an errand that is half written goes on in the same list, or in the one of the new day
        if (words && list) openPanel('errands', day);
        const next = words && (panel ? panel.n : rail).querySelector('.add input');
        if (next) {
          next.value = words;
          next.oninput();
          if (at === line) next.focus({ preventScroll: true });
        }
        store.invalidate();
      }
      now = n;
      grid.style.setProperty('--now', now.h);
      const here = sections.get(T);
      if (!slip && !here.contains(document.activeElement)) paint(T);
      seen();
      roving();
    }

    // === 5. Writing ===
    // One sheet writes everything. A new time in the grid needs only its name and stays two lines high. An entry that
    // exists, a part, an errand and a birthday (`more`) also have a text, files and the mark of an important date.
    let draft = null,
      form = null,
      name = null,
      whenB = null,
      text = null,
      asking = null,
      watch = null;
    const slot = (g, y) => {
      const r = g.getBoundingClientRect(),
        a0 = +g.dataset.a,
        z0 = +g.dataset.z,
        from = Math.ceil(a0 * 4 - 1e-6) / 4,
        h = y == null ? from : a0 + ((y - r.top) / r.height) * (z0 - a0);
      let a = Math.max(from, Math.floor(h * 2 + 1e-6) / 2);
      if (z0 - a < 0.25) a = Math.max(from, z0 - 0.5);
      return [a, Math.min(a + 1, z0)];
    };
    function who(k, set) {
      const b = [
        ['p', 'Personal', icon(I.lock, 12, 2.2)],
        ['l', 'Lyra'],
      ].map(([v, t, i]) => {
        const n = btn(
          '',
          v === 'p' ? 'Personal, Senators see only Busy' : 'Lyra, Senators can read it',
          () => {
            b.forEach(o => attr(o, { 'aria-checked': String(o === n) }));
            set(v);
          },
          i,
          t
        );
        n.dataset.k = v;
        n.onpointerdown = e => e.preventDefault();
        n.onmousedown = e => e.preventDefault();
        return attr(n, { role: 'radio', 'aria-checked': String(v === k) });
      });
      return attr(el('div', 'cal-who', b), { role: 'radiogroup', 'aria-label': 'Whose' });
    }
    const readers = (row, lock, long) =>
      !lock
        ? `Senators can read ${long ? 'and change ' : ''}this`
        : row.parent_id
          ? 'Senators do not see this part'
          : row.kind === 'event'
            ? 'Senators see only \u201cBusy\u201d'
            : 'Senators do not see this';

    // What can change in an entry. The sheet keeps the values it began with, so it always knows what is not saved yet.
    const values = w => {
      const t = w.full || w;
      return {
        name: w.x.trim(),
        text: w.notes,
        time: [t.d, minutes(t.a), minutes(t.z), w.due_minute ?? ''].join(),
        who: w.k + Number(w.lock),
        mark: w.importance || (w.important ? 'important' : 'normal'),
        loc: (w.location || '').trim(),
        rem: w.reminder_minutes == null ? '' : String(w.reminder_minutes),
        files: w.files.map(f => f.id ?? 'pending').join(),
      };
    };
    const differ = (a, b) => Object.keys(a).filter(k => a[k] !== b[k]);
    const dirty = () => !!write && !!write.more && differ(values(write), write.base).length > 0;
    // The parts of the meeting that is being written. They go along with it, and keep their times when only its start changes.
    function partsNow() {
      const { was, a, z, d, row, full } = write;
      if (!was || full || row.kind !== 'event' || row.parent_id) return [];
      const by = d === was.d && equal(z, was.z) ? 0 : a - was.a;
      return store.parts(was.d, row.id).map(p => ({ ...p, a: p.a + by, z: p.z + by }));
    }
    function misfit() {
      const p = partsNow().find(o => !inside(write, o));
      if (p) say(`\u201c${p.x}\u201d does not fit into the new time. Move or shorten it first.`);
      return !!p;
    }

    function startWrite(w) {
      if (store.saving || store.loading) return;
      if (write) return leave(() => startWrite(w));
      const list = panel && { kind: panel.kind, d: panel.d };
      closeSlip();
      closePanel();
      dropToast();
      write = {
        kind: 'event', k: 'p', x: '', notes: '', location: '', reminder_minutes: null, due_minute: null,
        files: [], importance: 'normal', important: false, list, ...w,
      };
      if (!w.importance && w.important) write.importance = 'important';
      write.important = write.importance !== 'normal';
      const { more, kind, row, parent } = write,
        old = !!write.id,
        timed = kind === 'event',
        shape = row || { kind, parent_id: parent && parent.row.id };
      write.lock ??= write.k === 'p';
      if (parent) write.lim = { d: parent.d, a: parent.a, z: parent.z };
      // A local midnight can cut an event in two, and a part lives in the time zone of its meeting. Such times are written
      // as a whole in their own zone, never as the one drawing on the screen.
      if (old && timed && (write.split || (row.parent_id && row.timezone !== zone())))
        write.full = { d: fromDate(row.day_date), a: row.start_minute / 60, z: row.end_minute / 60 };
      if (!wide()) {
        keepHours(); // the keyboard takes room away: the hours keep their size
        page.style.setProperty('--tall', Math.round(page.clientHeight * 0.6) + 'px');
      }
      page.classList.add('is-writing');

      const ask = kind === 'birthday' ? 'Whose birthday?' : 'What is it?';
      name = attr(el('input', 'name'), {
        placeholder: ask,
        'aria-label': ask,
        autocomplete: 'off',
        enterkeyhint: 'done',
        maxlength: 160,
      });
      name.value = write.x;
      const setImp = v => {
          write.importance = v;
          write.important = v !== 'normal';
          write.show();
        },
        save = btn('cal-save', null, () => commit(), 'Save'),
        people = who(write.k, k => {
          write.k = k;
          write.lock = write.was && write.was.k === k ? write.was.lock : k === 'p';
          write.show();
        }),
        impBtns = [
          ['normal', 'Normal', ''],
          ['important', 'Important', 'cal-mark'],
          ['critical', 'Critical', ''],
        ].map(([v, label, cls]) => {
          const b = btn(cls, null, () => setImp(v === 'important' && write.importance === 'important' ? 'normal' : v), label);
          b.dataset.imp = v;
          return b;
        }),
        impBar = el('span', 'cal-imp-edit', ...impBtns),
        said = el('span', 'cal-said'),
        chips = el('div', 'cal-files');
      let locIn = null, remIn = null;
      name.oninput = () => {
        write.x = name.value;
        write.ready();
        place();
      };
      whenB = btn('cal-when num', null, () => exact());
      write.ready = () => {
        save.disabled = !write.x.trim() || write.d == null || write.files.some(f => !f.id);
      };
      // everything in the sheet that is not a text field, drawn from `write`
      write.tell = () => {
        said.textContent = readers(store.leaves(write) ? { kind } : shape, write.lock, true);
      };
      write.show = () => {
        for (const b of people.children) attr(b, { 'aria-checked': String(b.dataset.k === write.k) });
        for (const b of impBtns) attr(b, { 'aria-pressed': String(b.dataset.imp === write.importance) });
        if (locIn && locIn.value !== write.location) locIn.value = write.location;
        if (remIn) remIn.value = write.reminder_minutes == null ? '' : String(write.reminder_minutes);
        chips.replaceChildren(...write.files.map(chip));
        write.ready();
        place();
      };
      const top = el(
        'div',
        'w1',
        btn('ic', 'Close', () => leave(), icon(I.x, 20)),
        name,
        old
          ? btn(
              'ic',
              'Delete',
              () => {
                const i = write;
                act(i, `Deleted \u201c${i.was.x}\u201d`, () => store.remove(i));
              },
              icon(I.bin, 19, 1.6)
            )
          : null,
        save
      );
      form = el('div', 'cal-write' + (more ? ' more' : ''), top);
      if (more) {
        const pick = attr(el('input'), { type: 'file', multiple: true, hidden: true });
        pick.onchange = () => {
          attach([...pick.files]);
          pick.value = '';
        };
        locIn = attr(el('input', 'cal-loc-in'), {
          placeholder: 'Place or meeting link',
          'aria-label': 'Location',
          autocomplete: 'off',
          maxlength: 512,
        });
        locIn.value = write.location;
        locIn.oninput = () => { write.location = locIn.value; };
        remIn = attr(el('select', 'cal-rem-in'), { 'aria-label': 'Reminder', 'data-size': 'compact' });
        for (const [v, lbl] of REMINDERS) {
          const opt = el('option', '', lbl);
          opt.value = v == null ? '' : String(v);
          remIn.append(opt);
        }
        remIn.value = write.reminder_minutes == null ? '' : String(write.reminder_minutes);
        remIn.onchange = () => {
          write.reminder_minutes = remIn.value === '' ? null : Number(remIn.value);
        };
        text = attr(el('textarea'), { 'aria-label': 'Text', placeholder: 'Write here', maxlength: 16384, rows: 1 });
        text.value = write.notes;
        text.oninput = () => {
          write.notes = text.value;
          grow();
        };
        form.append(
          el(
            'div',
            'cal-fields',
            el('div', 'w2', whenB),
            el('div', 'w2', impBar),
            el('div', 'w-extra', icon(I.pin, 15, 1.8), locIn),
            el('div', 'w-extra', icon(I.bell, 15, 1.8), remIn),
            el('div', 'w2 w3', people, said),
            ...(write.full ? [el('div', 'cal-zone', 'Times in ' + (row || parent.row).timezone)] : []),
            attr(el('div', 'cal-note'), { role: 'status', hidden: '' }),
            text,
            chips
          ),
          el(
            'div',
            'cal-tools',
            btn('', null, () => pick.click(), icon(I.clip, 18, 1.7), 'Add file'),
            old && timed && !row.parent_id && row.status === 'open'
              ? btn('', null, () => addPart(), icon(I.plus, 17, 2), 'Add part')
              : null,
            pick
          )
        );
        form.onpaste = e => {
          const { files, types } = e.clipboardData;
          if (!files.length || types.includes('text/plain')) return;
          e.preventDefault();
          attach([...files]);
        };
        form.ondragover = e => {
          if (e.dataTransfer.types.includes('Files')) e.preventDefault();
        };
        form.ondrop = e => {
          if (!e.dataTransfer.files.length) return;
          e.preventDefault();
          e.stopPropagation();
          attach([...e.dataTransfer.files]);
        };
      } else form.append(el('div', 'w2', whenB, people));
      attr(form, { role: 'dialog', 'aria-label': old ? 'Change' : 'New entry', tabindex: -1 });
      form.onkeydown = writingKeys;
      form.onpointerdown = e => {
        if (asking && !asking.n.contains(e.target)) asking.stay();
      };

      if (timed && page.dataset.view !== 'month') {
        draft = el(
          'div',
          'cal-draft',
          el('div', 'in', el('div', 't', el('span', 'a'), el('span', 'to', '\u2013'), el('span', 'e')), el('div', 'x')),
          write.full ? null : el('i', 'up'),
          write.full ? null : el('i', 'dn')
        );
        if (write.full) {
          draft.style.cursor = 'pointer';
          draft.onclick = () => whenB?.click();
        } else drag(draft);
        grid.append(draft);
      }
      page.append(form);
      if (old) paint(write.was.d);
      write.show();
      write.base = values(write);
      settle();
      if (more) {
        grow();
        watch = new ResizeObserver(() => write && along());
        watch.observe(form);
      }
      along();
      // On a touch screen the keyboard would cover half of an entry that is only opened to be moved. It comes with a tap.
      const at = write.here || (old && write.notes) ? text || name : name;
      if (old && more && !write.here && matchMedia('(hover: none)').matches) form.focus({ preventScroll: true });
      else {
        at.focus({ preventScroll: true });
        at.setSelectionRange(at.value.length, at.value.length);
      }
    }
    function writingKeys(e) {
      if (composing(e) || store.saving) return;
      const at = e.target;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        const { at: from } = write;
        if (asking) asking.stay();
        else leave();
        if (!write && !slip) back(from?.() || inPanel() || inDays());
        return;
      }
      if (asking) return void roam(e, asking.n);
      if (e.key === 'Enter' && (at.tagName === 'INPUT' || (at === text && (e.metaKey || e.ctrlKey)))) {
        e.preventDefault();
        commit();
        return;
      }
      if (/date|time/.test(at.type) || !/^Arrow/.test(e.key)) return; // the fields have their own arrows
      const field = at === name || at === text,
        { value, selectionStart: a, selectionEnd: z } = at;
      if (at === name && !write.more && /Up|Down/.test(e.key)) {
        e.preventDefault();
        if (write.full) return (whenB || form.querySelector('.cal-exact input')).focus();
        const s = e.key === 'ArrowDown' ? 0.5 : -0.5,
          len = write.z - write.a;
        if (e.shiftKey) write.z = clamp(write.z + s, write.a + 0.25, 24);
        else {
          write.a = clamp(write.a + s, 0, 24 - len);
          write.z = write.a + len;
        }
        settle();
        along();
        return;
      }
      // out of a text only from its first or last place
      if (field && (e.shiftKey || a !== z)) return;
      if (field && (/Left/.test(e.key) || (at === text && /Up/.test(e.key))) && a > 0) return;
      if (field && (/Right/.test(e.key) || (at === text && /Down/.test(e.key))) && z < value.length) return;
      roam(e, form);
    }
    function grow() {
      const at = text.scrollTop;
      text.style.height = '0';
      text.style.height = text.scrollHeight + 'px';
      text.scrollTop = at;
    }

    // "Wed (13) Jan": a ring marks Important, a solid red circle marks Critical
    const dateMark = (n, ring, cake) => {
      const crit = ring === 'critical' || ring === 2,
        on = !!ring && ring !== 'normal';
      return el('span', 'mk' + (on ? ' ring' : '') + (crit ? ' crit' : ''), el('span', '', String(n)), cake ? candle(13) : null);
    };
    // The entries a mark on a day stands for. An agent's picture shows it only if that agent may see each of them (screen-view.js).
    const standsFor = (n, rows) => {
      if (rows.length) n.dataset.entries = rows.map(x => x.id).join();
      return n;
    };
    const highOn = d => [...store.items(d), ...store.inner(d), ...store.errands(d), ...store.birthdays(d)].filter(x => isHigh(x.row));
    function dayText(d, ring) {
      const { w, d: n, m } = date(d),
        mark = ring && ring !== 'normal' ? dateMark(n, ring) : String(n);
      if (Math.abs(d - T) < 2) return ring && ring !== 'normal' ? [rel(d) + ' ', mark] : [rel(d)];
      return [DAYS[w].slice(0, 3) + ' ', mark, ' ' + MONTHS[m].slice(0, 3)];
    }
    function whenText(i) {
      const { row, d } = i,
        imp = impOf(row);
      if (row.kind === 'birthday') return [dateMark(date(d).d, imp), ` ${MONTHS[date(d).m]}, every year`];
      if (row.kind === 'errand') {
        const due = row.due_minute != null ? [' ', tmPill(imp, '', clock(row.due_minute / 60))] : [];
        if (!i.since) return [...dayText(d, imp), ...due];
        return imp !== 'normal' ? [...dayText(d, imp), ...due, ', ' + i.since] : [i.since[0].toUpperCase() + i.since.slice(1), ...due];
      }
      if (i.split) {
        const a = new Date(row.start_at * 1000),
          z = new Date(row.end_at * 1000);
        return [...dayText(localDay(a), imp), `, ${clock(wallHour(a))} \u2013 `, ...dayText(localDay(z)), `, ${clock(wallHour(z))}`];
      }
      const range = `${clock(i.a)}\u2013${clock(i.z)}`;
      return [...dayText(d, false), ', ', imp === 'normal' ? range : tmPill(imp, '', range)];
    }
    function place() {
      const t = write.full || write,
        imp = write.importance || 'normal';
      write.tell();
      if (whenB)
        whenB.replaceChildren(
          el(
            'span',
            '',
            write.d == null
              ? 'Which day?'
              : write.kind === 'event'
                ? [...dayText(t.d, imp), `, ${clock(t.a)}\u2013${clock(t.z)}`]
                : write.kind === 'birthday'
                  ? [dateMark(date(t.d).d, imp), ` ${MONTHS[date(t.d).m]}, every year`]
                  : [...dayText(t.d, imp), ...(write.due_minute != null ? [`, due ${clock(write.due_minute / 60)}`] : [])]
          )
        );
      if (!draft) return;
      draft.style.cssText = `--col:${write.d - FROM};--a:${write.a};--z:${write.z}`;
      if (!write.was) {
        draft.querySelector('.a').textContent = clock(write.a);
        draft.querySelector('.e').textContent = clock(write.z);
        draft.querySelector('.x').textContent = write.x;
        return;
      }
      // an entry that exists keeps its own face, with its parts, while it is moved
      const i = { ...write, row: { ...write.row, importance: write.importance, location: write.location }, x: write.x.trim() || write.was.x },
        parts = partsNow().filter(p => inside(i, p));
      draft.className = `cal-draft cal-face sel ${i.k}`;
      draft.firstChild.replaceWith(face(i, lockSign(i), !parts.length));
      if (parts.length) nest(draft, i, parts, scale.w);
    }
    // keep the draft in view, with room under it to pull its end down
    function bring() {
      if (!draft) return;
      const top = draft.offsetTop,
        h = draft.offsetHeight,
        headH = corner.offsetHeight,
        view = grid.clientHeight,
        room = 14 + clamp(view - headH - h - 28, 0, 1.5 * hourPx());
      if (view < headH + 20) return;
      if (top + h + room > grid.scrollTop + view) grid.scrollTop = top + h + room - view;
      if (top - 14 < grid.scrollTop + headH) grid.scrollTop = Math.max(0, top - 14 - headH);
    }
    const along = () => {
      place();
      if (wide()) {
        bring();
        beside(form, draft || write.at?.() || month);
        return;
      }
      // the hours begin where the sheet ends
      const over = write.more ? form.offsetHeight - bar.offsetHeight - reminder.offsetHeight - corner.offsetHeight : 0;
      body.style.marginTop = over > 0 ? over + 'px' : '';
      bring();
    }; // the draft has moved: the card goes with it
    // the exact minute: the phone's own wheels, the computer's own fields
    function exact() {
      const open = form.querySelector('.wx');
      if (open) {
        open.remove();
        along();
        whenB.focus({ preventScroll: true });
        return;
      }
      const time = write.full || write,
        timed = write.kind === 'event',
        lim = write.lim,
        parts = timed && write.was && !write.full ? store.parts(write.was.d, write.row.id) : [],
        f = (type, value, label) => {
          const n = el('input');
          n.type = type;
          n.value = value;
          if (type === 'time') n.step = 60;
          return attr(n, { 'aria-label': label });
        },
        d = lim ? null : f('date', time.d == null ? '' : iso(time.d), 'Day'),
        a = timed ? f('time', clock(time.a), 'From') : null,
        z = timed ? f('time', clock(time.z % 24), 'To') : null,
        due = write.kind === 'errand' ? f('time', write.due_minute != null ? clock(write.due_minute / 60) : '', 'Due time') : null,
        from = write.id || write.kind === 'birthday' ? FROM : T,
        num = n => {
          const [h, m] = n.value.split(':');
          return +h + m / 60;
        };
      const use = e => {
        if (due && e.target === due) {
          write.due_minute = due.value ? Math.round(num(due) * 60) : null;
          write.ready();
          return place();
        }
        if ([d, a, z].some(n => n && !n.value)) return;
        if (d) {
          const [y, m, n] = d.value.split('-'),
            day = dayOf(+y, m - 1, +n);
          time.d = clamp(day, from, TO);
          if (time.d !== day) {
            d.value = iso(time.d);
            say(
              day < from
                ? `The first day you can choose is ${near(from)}.`
                : `The last day you can choose is ${near(TO)} ${date(TO).y}.`
            );
          }
        }
        if (a) {
          const len = time.z - time.a;
          time.a = num(a);
          time.z = e.target === a ? Math.min(24, time.a + len) : num(z) || 24;
          if (time.z <= time.a) time.z = Math.min(24, time.a + 0.25);
          if (e.target === a) z.value = clock(time.z % 24);
          if (lim && !write.full) {
            const [a0, z0] = [time.a, time.z];
            time.a = clamp(a0, lim.a, lim.z - Math.min(len, 0.25));
            time.z = clamp(z0, time.a + 1 / 60, lim.z);
            if (time.a !== a0 || time.z !== z0) {
              a.value = clock(time.a);
              z.value = clock(time.z % 24);
              say(`A part stays inside its meeting, ${clock(lim.a)}\u2013${clock(lim.z)}.`);
            }
          } else if (parts.length) {
            const last = Math.max(...parts.map(p => p.z)) + time.a - write.was.a;
            if (time.z < last - 1e-6 && !(time.d === write.was.d && equal(time.z, write.was.z))) {
              time.z = Math.min(24, last);
              z.value = clock(time.z % 24);
              say('The last part ends then. Move or shorten it first.');
            } else misfit();
          }
        }
        write.ready();
        if (!timed || write.full) return place();
        if (!onScreen(time.d)) go(time.d);
        settle();
        along();
      };
      if (d) {
        d.min = iso(from);
        d.max = iso(TO);
      }
      for (const n of [d, a, z, due]) if (n) n.onchange = use;
      const clearDue = due
        ? btn('cal-dbtn', 'Clear due time', () => {
            due.value = '';
            write.due_minute = null;
            place();
          }, 'Clear')
        : null;
      const row = el('span', 'cal-exact num', d, a, a ? '\u2013' : null, z, due, clearDue);
      if (write.more) form.querySelector('.w2').after(el('div', 'w2 wx', row));
      else {
        form.querySelector('.w2').replaceChildren(row);
        whenB = null;
      }
      along(); // the sheet has grown
      (a || d).focus({ preventScroll: true });
    }
    // the free time under a tap: the draft goes there and keeps its length
    function moveTo(g, y) {
      if (!draft || write.lim) return;
      if (write.full) return whenB?.click();
      const [a] = slot(g, y),
        len = write.z - write.a;
      write.d = +g.closest('.cal-day').dataset.d;
      write.a = Math.min(a, 24 - len);
      write.z = write.a + len;
      along();
    }
    function drag(n) {
      n.onmousedown = e => e.preventDefault(); // the text cursor stays in the line
      n.onpointerdown = e => {
        if (e.button || endDrag || store.saving) return;
        e.preventDefault();
        const kind = e.target.className === 'up' ? 'up' : e.target.className === 'dn' ? 'dn' : 'all',
          px = hourPx(),
          w = dayW(),
          { a, z, d, was, lim } = write,
          least = Math.min(0.25, z - a),
          parts = was ? store.parts(was.d, write.row.id) : [],
          x0 = e.clientX,
          y0 = e.clientY,
          s0 = grid.scrollTop,
          box = n.getBoundingClientRect();
        let low = lim ? lim.a : lo,
          high = lim ? lim.z : lo + span,
          latest = z - least, // of the start
          earliest = a + least; // of the end
        if (parts.length) {
          const last = Math.max(...parts.map(p => p.z));
          earliest = Math.max(earliest, last + a - was.a);
          latest = Math.min(latest, equal(z, was.z) && d === was.d ? Math.min(...parts.map(p => p.a)) : z - last + was.a);
        }
        let on = false,
          last = e,
          loop = 0;
        const follow = () => {
          const by = quarter((last.clientY - y0 + grid.scrollTop - s0) / px);
          if (kind === 'dn') write.z = clamp(z + by, earliest, high);
          else if (kind === 'up') write.a = clamp(a + by, low, latest);
          else {
            write.a = clamp(a + by, low, high - (z - a));
            write.z = write.a + (z - a);
            if (!lim) write.d = clamp(d + Math.round((last.clientX - x0) / w), Math.max(T, first), first + count() - 1);
          }
          place();
        };
        const edge = () => {
          // at the edge the hours come along by themselves
          loop = requestAnimationFrame(edge);
          if (!on) return;
          const v = grid.getBoundingClientRect(),
            y = last.clientY,
            by = y > v.bottom - 26 && y > y0 + 6 ? 5 : y < v.top + corner.offsetHeight + 26 && y < y0 - 6 ? -5 : 0,
            was2 = grid.scrollTop;
          if (by) {
            grid.scrollTop += by;
            if (grid.scrollTop !== was2) follow();
          }
        };
        n.setPointerCapture(e.pointerId);
        n.style.cursor = 'grabbing';
        loop = requestAnimationFrame(edge);
        n.onpointermove = m => {
          last = m;
          on = on || Math.hypot(m.clientX - x0, m.clientY - y0) > 4;
          if (on) follow();
        };
        endDrag =
          n.onlostpointercapture =
          n.onpointerup =
          n.onpointercancel =
            u => {
              cancelAnimationFrame(loop);
              endDrag = n.onlostpointercapture = n.onpointermove = n.onpointerup = n.onpointercancel = null;
              n.style.cursor = '';
              if (!u || !write) return;
              if (!on && u.type === 'pointerup' && (y0 < box.top || y0 > box.bottom)) {
                n.style.pointerEvents = 'none';
                const g = document.elementFromPoint(x0, y0)?.closest('.cal-gap');
                n.style.pointerEvents = '';
                if (g) moveTo(g, y0);
              } else along();
            };
      };
    }

    // Files are sent at once, one after the other. The sheet can be saved when all of them have arrived.
    function attach(files) {
      const w = write,
        room = MOST - w.files.length;
      if (files.length > room) say(`An entry holds up to ${MOST} files.`);
      for (const file of files.slice(0, room)) {
        const f = { filename: file.name, mime_type: file.type || '', done: 0, stop: new AbortController() };
        w.files.push(f);
        w.queue = (w.queue || Promise.resolve()).then(async () => {
          if (write !== w || !w.files.includes(f)) return;
          try {
            Object.assign(
              f,
              await store.upload(
                file,
                part => {
                  f.done = part;
                  if (write === w) w.show();
                },
                f.stop.signal
              )
            );
          } catch (err) {
            if (write !== w || !w.files.includes(f)) return; // taken out, or the sheet is closed
            w.files.splice(w.files.indexOf(f), 1);
            const size = err.data?.max_bytes;
            say(
              !err.status
                ? err.told || `\u201c${file.name}\u201d was not sent, there is no connection.`
                : err.status === 413
                  ? `\u201c${file.name}\u201d is too large${size ? `, the limit is ${Math.floor(size / 1048576)} MB` : ''}.`
                  : err.message,
              err.status || err.told ? null : () => write === w && attach([file]),
              'Retry'
            );
          }
          if (write === w) w.show();
        });
      }
      w.show();
    }
    const isPicture = f => /^image\/(png|jpeg|gif|webp)$/.test(f.mime_type);
    const thumb = f => attr(el('img'), { src: f.url, alt: '', loading: 'lazy', decoding: 'async' });
    const chip = f =>
      el(
        'div',
        f.id ? 'cal-chip' : 'cal-chip wait',
        f.id && isPicture(f) ? thumb(f) : icon(I.file, 16, 1.6),
        el('span', '', f.filename),
        f.id ? null : el('small', 'num', Math.round(100 * f.done) + ' %'),
        btn(
          '',
          'Remove ' + f.filename,
          () => {
            write.files.splice(write.files.indexOf(f), 1);
            f.stop?.abort();
            write.show();
            text.focus({ preventScroll: true });
          },
          icon(I.x, 14, 2)
        )
      );

    // A part of the meeting in the sheet: what is written is saved first, then the first free place in it is offered.
    async function addPart() {
      const { was, row } = write;
      if (dirty() && !(await commit(true))) return;
      if (write) endWrite();
      const m = store.find(row.id, was.d) || store.find(row.id);
      if (m) writePart(m);
    }
    function writePart(m) {
      const { row } = m,
        far = m.split || row.timezone !== zone(), // then in the zone of the meeting
        from = far ? row.start_minute / 60 : m.a,
        to = far ? row.end_minute / 60 : m.z,
        by = from - m.a;
      let a = from;
      const parts = store.partsOf(row.id);
      for (const p of parts) {
        if (p.a + by - a >= 0.25) break;
        a = Math.max(a, p.z + by);
      }
      if (to - a < 0.25) a = from;
      const next = parts.find(p => p.a + by >= a + 0.25 - 1e-6),
        z = Math.min(a + 0.5, to, next ? next.a + by : 24),
        full = far ? { d: fromDate(row.day_date), a, z } : null;
      startWrite({ more: true, parent: m, d: m.d, a: a - by, z: z - by, full, from: () => show({ id: m.id, d: m.d }) });
    }
    function writeBirthday() {
      startWrite({ more: true, kind: 'birthday', d: null, at: () => (panel ? panel.n : rail).querySelector('.cal-plus') });
      exact();
      name.focus({ preventScroll: true });
    }

    // Every way out of the sheet comes here: words that are not saved are never dropped without a question. Only Escape and
    // the cross of a new time close it at once, because there a name is the only word.
    function leave(then, sure) {
      if (!write) return then?.();
      if (store.saving) return;
      if (!sure && (dirty() || (then && !write.more && write.x.trim()))) return question(then);
      const { from, list } = write;
      endWrite();
      if (then) return then();
      if (list) openPanel(list.kind, list.d);
      from?.();
    }
    function question(then) {
      if (asking) {
        asking.then = then;
        return asking.n.lastChild.focus({ preventScroll: true });
      }
      const at = document.activeElement,
        stay = () => {
          asking.n.remove();
          asking = null;
          (form.contains(at) ? at : name).focus({ preventScroll: true });
        },
        drop = () => leave(asking.then, true),
        n = el(
          'div',
          'cal-ask',
          el('span', '', write.id ? 'Discard your changes?' : 'Discard this entry?'),
          btn('drop', null, drop, 'Discard'),
          btn('keep', null, stay, 'Keep writing')
        );
      attr(n, { role: 'alertdialog', 'aria-label': n.firstChild.textContent });
      asking = { n, then, stay };
      form.append(n);
      n.lastChild.focus({ preventScroll: true });
    }
    async function commit(stay) {
      if (!write || store.saving || asking) return;
      const w = write,
        x = w.x.trim();
      if (!x) return void name.focus({ preventScroll: true });
      if (w.d == null || w.files.some(f => !f.id) || misfit()) return;
      form.setAttribute('aria-busy', 'true');
      for (const n of [name, text]) if (n) n.readOnly = true;
      const saved = await store.save({ ...w, x });
      if (stopped || w !== write) return;
      for (const n of [name, text]) if (n) n.readOnly = false;
      form.removeAttribute('aria-busy');
      if (!saved) return;
      endWrite(true);
      refresh();
      melt();
      if (stay) return saved;
      if (w.list) openPanel(w.list.kind, w.list.d);
      // What was written is there to read. A name and a time are read in the grid.
      const full = !!(w.notes.trim() || w.files.length || (w.was && store.partsOf(saved.id).length));
      if (w.parent && !(w.was && full)) show({ id: w.parent.id, d: w.parent.d });
      else if (w.more && full) show({ id: saved.id, d: w.full ? undefined : w.d, at: w.at, over: !!w.list });
      else back(w.at?.() || (w.kind === 'event' && blockFor(saved.id, w.d)));
      if (w.row?.parent_id && !saved.parent_id) say(`\u201c${x}\u201d is an entry of its own now.`);
      return saved;
    }
    function endWrite(quiet) {
      if (!write) return;
      endDrag?.();
      const w = write;
      write = asking = null;
      watch?.disconnect();
      for (const f of w.files) if (!f.id) f.stop.abort();
      form.remove();
      draft?.remove();
      form = draft = name = whenB = text = watch = null;
      page.classList.remove('is-writing');
      body.style.marginTop = '';
      if (w.was) paint(w.was.d);
      clearTimeout(thaw);
      thaw = setTimeout(() => melt(true), 700);
      if (!quiet) {
        settle();
        melt();
      }
    }
    function writeNext() {
      if (write) return leave(writeNext);
      const inMonth = page.dataset.view === 'month';
      let d = inMonth
          ? Math.max(T, selDay)
          : T >= first && T < first + count()
            ? T
            : Math.max(T, first),
        from = d === T ? now.h : 9;
      for (let n = 0; n < 7; n++, d++, from = 9)
        for (const [a, z] of gaps(store.items(d), d)) {
          const s = Math.max(Math.ceil(a * 4 - 1e-6) / 4, Math.ceil(from * 2) / 2);
          if (z - s >= 1) {
            if (!inMonth && d >= first + count()) go(d);
            const anchor = inMonth ? () => mview.querySelector(`[data-d="${d}"]`) || bar.querySelector('.cal-new') : null;
            startWrite({ d, a: s, z: s + 1, ...(inMonth ? { more: true, at: anchor } : {}) });
            return;
          }
        }
    }

    // Someone else has saved this entry in the meantime. What only they changed is taken over. Where both changed the same
    // thing the words in the sheet stay, and the line under the date says so before anything is saved.
    async function merge(row) {
      const w = write;
      let latest = row;
      try {
        latest = await store.detail(row.id);
      } catch {
        /* the refusal has everything but the files */
      }
      if (write !== w || stopped) return;
      const near2 = project({ ...latest, status: latest.kind === 'errand' ? latest.status : 'open' }, opts),
        i = near2.find(p => p.d === w.was.d) || near2[0];
      if (latest.kind === 'birthday') {
        // The saved year can be decades ago. Use the nearest valid occurrence in this 366-day window.
        const { m, d } = date(i.d);
        i.d = [date(FROM).y, date(TO).y]
          .map(y => dayOf(y, m, d))
          .filter(day => day >= FROM && day <= TO && date(day).m === m)
          .sort((a, b) => Math.abs(a - w.was.d) - Math.abs(b - w.was.d))[0] ?? i.d;
      }
      const them = {
          ...w,
          ...i,
          notes: latest.notes || '',
          location: latest.location || '',
          reminder_minutes: latest.reminder_minutes ?? null,
          due_minute: latest.due_minute ?? null,
          importance: impOf(latest),
          important: isHigh(latest),
          files: latest.attachments || w.files.filter(f => w.base.files.split(',').includes(String(f.id))),
          full: w.full && { d: fromDate(latest.day_date), a: latest.start_minute / 60, z: latest.end_minute / 60 },
        },
        theirs = values(them),
        mine = differ(values(w), w.base),
        news = differ(theirs, w.base),
        both = mine.filter(k => news.includes(k) && theirs[k] !== values(w)[k]);
      const take = keys => {
        for (const k of keys) {
          if (k === 'name') name.value = w.x = them.x;
          if (k === 'text' && text) text.value = w.notes = them.notes;
          if (k === 'who') Object.assign(w, { k: them.k, lock: them.lock });
          if (k === 'mark') Object.assign(w, { importance: them.importance, important: them.important });
          if (k === 'loc') w.location = them.location;
          if (k === 'rem') w.reminder_minutes = them.reminder_minutes;
          if (k === 'files') w.files = [...them.files];
          if (k === 'time' && w.full) Object.assign(w.full, them.full);
          else if (k === 'time') Object.assign(w, { d: them.d, a: them.a, z: them.z, due_minute: them.due_minute });
        }
        if (text) grow();
        const open = form.querySelector('.wx');
        if (open) open.remove();
        w.show();
        settle();
        along();
      };
      const day = w.was.d;
      w.was = i;
      w.row = latest;
      w.base = theirs;
      paint(day);
      paint(i.d);
      take(news.filter(k => !both.includes(k)));
      const person = personOf(latest.updated_by),
        said = {
          name: 'the name',
          text: 'the text',
          time: 'the time',
          who: 'the lock',
          mark: 'the importance',
          loc: 'the location',
          rem: 'the reminder',
          files: 'the files',
        },
        list = keys => keys.map(k => said[k]).join(', ').replace(/, ([^,]*)$/, ' and $1');
      if (latest.status === 'cancelled') {
        note(`${person} deleted this entry.`, 'Bring it back', async () => {
          const again = await store.mutate({ row: w.row }, { action: 'reopen' });
          if (again && write === w) {
            w.row = again;
            note();
          }
        });
      } else if (both.length)
        note(`${person} changed ${list(news)} meanwhile. Save keeps your ${list(both).replace(/\bthe /g, '')}.`, 'Take theirs', () => {
          take(both);
          note();
        });
      else note(`${person} changed ${list(news) || 'this entry'} meanwhile. Not saved yet.`);
    }
    function note(words2, label, run) {
      let n = form.querySelector('.cal-note');
      if (!n) form.append((n = attr(el('div', 'cal-note'), { role: 'status' })));
      n.hidden = !words2;
      const b = label && btn('', null, run, label);
      if (b && label === 'Take theirs') b.dataset.cal = 'latest';
      n.replaceChildren(...(words2 ? [el('span', '', words2), b].filter(Boolean) : []));
      along();
    }

    // === 6. Reading an entry ===
    // A short entry has a small slip beside its block. An entry with a text, files or parts opens at reading size at the
    // first tap: on a phone a sheet from below, for which the hours move up, on a computer a card beside the block.
    // Full text and file addresses stay with the one open entry and never go into the year's list.
    const rich = row => !!(row.has_notes || row.attachment_count || row.child_count || row.location);
    const personOf = id => (id === opts.ownerId ? 'You' : opts.person(id).name);
    const markOf = ({ row }) => String(row.parent_id && !row.parent_review ? row.parent_id : row.id); // a part is marked by its meeting
    const blockOf = s => (s.item.row.kind === 'event' ? blockFor(markOf(s.item), s.item.d) : null);
    const stampOf = i => [i.row.version, i.d, ...store.partsOf(i.row.id).map(p => p.id + ':' + p.row.version)].join();
    let clicks = 0; // the click that opens a slip must not close it again

    async function show(o) {
      const item = o.item || store.find(o.id, o.d);
      if (write || stopped || !item) return;
      const { row } = item;
      if (!o.same) {
        closeSlip();
        if (!o.over) closePanel();
        slip = { n: null, at: o.at, over: o.over };
      }
      const s = slip,
        big = !!(o.open || (o.same && s.big) || rich(row) || row.parent_id);
      Object.assign(s, { item, big, open: !!o.open, key: o.key, full: null, missing: false, click: clicks, stamp: stampOf(item) });
      choose();
      if (big) {
        // Long entry: wait up to 140 ms so text, creator & reminder arrive without flashing empty.
        await Promise.race([fill(s), new Promise(done => setTimeout(done, 140))]);
        if (slip !== s || s.item !== item) return;
        if (s.drawn !== item) drawSlip(s);
      } else {
        // Short slip: draw synchronously on tap, then enrich creator/reminder in place.
        drawSlip(s);
        fill(s);
      }
    }
    async function fill(s) {
      const { item } = s,
        { id, row } = item,
        ask = one => store.detail(one).catch(() => null), // the slip says that the rest is missing
        [full, meeting] = await Promise.all([ask(id), row.parent_review ? ask(row.parent_id) : null]);
      if (slip !== s || s.item.id !== id) return;
      s.full = full;
      s.home = meeting;
      s.place = full && meeting && placeIn(full, meeting);
      s.missing = !full;
      if (s.drawn === s.item || s.n) drawSlip(s);
    }
    function choose() {
      for (const b of grid.querySelectorAll('.cal-b.sel')) b.classList.remove('sel');
      if (slip) blockOf(slip)?.classList.add('sel');
    }
    function openSlip(b, part, key) {
      if (b) show({ id: part || b.dataset.id, d: +b.closest('.cal-day').dataset.d, key });
    }
    // from a list to an entry: its day comes on the screen first
    function reach(item, at, key) {
      if (write) return leave(() => reach(item, at, key));
      closePanel();
      if (!onScreen(item.d)) go(item.d);
      show({ id: item.id, d: item.d, at, key });
    }
    async function showLeft(id, key) {
      const i = store.find(id);
      if (i) return reach(i, null, key);
      try {
        const row = await store.detail(id),
          item = project(row, opts)[0];
        if (item && !write && !stopped) {
          if (!onScreen(item.d)) go(item.d);
          show({ item, at: () => reminder.firstChild, key });
        }
      } catch (err) {
        say(err.message || 'This part could not be loaded.', () => showLeft(id, key), 'Retry');
      }
    }

    // A file opens outside the calendar
    const fileLine = f =>
      f.removed || f.available === false
        ? el('p', 'cal-file gone', icon(I.file, 18, 1.6), el('span', '', f.filename), el('small', '', f.removed ? 'Removed' : 'No longer available'))
        : attr(el('a', 'cal-file', icon(I.file, 18, 1.6), el('span', '', f.filename)), {
            href: f.url,
            target: '_blank',
            rel: 'noopener noreferrer',
          });
    function changeText(h) {
      const { action, before: b, after: a } = h,
        plain = {
          create: 'wrote it',
          lock: 'locked it',
          unlock: 'unlocked it',
          cancel: 'deleted it',
          complete: 'ticked it off',
          reopen: 'brought it back',
        }[action];
      if (plain) return plain;
      const said = [];
      if (['day_date', 'start_minute', 'end_minute', 'timezone'].some(k => a[k] !== b[k])) {
        const at = r => clock(r.start_minute / 60),
          day = r => near(fromDate(r.day_date));
        const from = b.start_minute == null ? day(b) : a.day_date === b.day_date && at(a) !== at(b) ? at(b) : `${day(b)}, ${at(b)}\u2013${clock(b.end_minute / 60)}`;
        said.push(
          action === 'put_back'
            ? `put it back to ${a.start_minute == null ? day(a) : at(a)}`
            : a.day_date === b.day_date && b.start_minute != null && at(a) === at(b)
              ? `changed the end from ${clock(b.end_minute / 60)}`
              : `moved it from ${from}`
        );
      }
      const things = [
        a.title !== b.title && 'the name',
        a.notes !== b.notes && 'the text',
        (a.location || '') !== (b.location || '') && 'the location',
      ].filter(Boolean);
      if (things.length) said.push(`changed ${things.join(' and ')}`);
      if (impOf(a) !== impOf(b)) said.push(`marked it as ${impOf(a)}`);
      if ((a.reminder_minutes ?? null) !== (b.reminder_minutes ?? null)) {
        said.push(a.reminder_minutes == null ? 'turned off the reminder' : `set reminder to ${remText(a.reminder_minutes)}`);
      }
      if (a.scope !== b.scope) said.push(`made it ${a.scope === 'personal' ? 'Personal' : 'Lyra'}`);
      if (a.parent_id !== b.parent_id) said.push(a.parent_id ? 'made it a part of a meeting' : 'made it an entry of its own');
      const names = f => (f.length > 2 ? f.length + ' files' : f.join(' and '));
      if (h.files_added?.length) said.push('added ' + names(h.files_added));
      if (h.files_removed?.length) said.push('removed ' + names(h.files_removed));
      if (!said.length) said.push(b.last_move_by && !a.last_move_by ? 'kept the new time' : 'changed it');
      return said.join(', ');
    }
    // What happened to the entry, the last change first. Several saves of one person within two minutes are one change.
    function changeList(s) {
      const { row } = s.item,
        list = [];
      for (const h of s.full.history) {
        const p = list.at(-1);
        if (p && h.action === 'update' && p.action === 'update' && h.actor_id === p.actor_id && h.created_at - p.created_at < 120) {
          const added = [...(p.files_added || []), ...(h.files_added || [])],
            removed = [...(p.files_removed || []), ...(h.files_removed || [])];
          for (const f of [...added])
            if (removed.includes(f)) [added, removed].forEach(l => l.splice(l.indexOf(f), 1)); // added and taken away again
          list[list.length - 1] = {
            ...h,
            reason: h.reason || p.reason,
            before: { ...h.before, ...p.before },
            after: { ...p.after, ...h.after },
            files_added: added,
            files_removed: removed,
          };
        } else list.push(h);
      }
      let back2 = row.last_move_by && row.status === 'open'; // only the last word of a Senator can be taken back in one step
      return el(
        'div',
        'his',
        list.reverse().map(h => {
          const old = h.before?.notes,
            entry = el(
              'div',
              '',
              el('div', 'c1', el('span', '', `${personOf(h.actor_id)} ${changeText(h)}`), el('small', '', ago(h.created_at))),
              h.reason ? el('p', 'why', h.reason) : null
            );
          if (old?.trim() && old !== h.after.notes) {
            const shown = attr(el('div', 'old', textView(old)), { hidden: '' }),
              b = btn('c2', null, () => {
                shown.hidden = !shown.hidden;
                attr(b, { 'aria-expanded': String(!shown.hidden) });
                placeSlip(s);
              }, 'Earlier text');
            shown.append(btn('c2', null, () => change(s, true, old), 'Use this text'));
            entry.append(attr(b, { 'aria-expanded': 'false' }), shown);
          }
          if (back2 && h.action === 'move' && h.actor_id !== opts.ownerId) {
            back2 = false;
            entry.append(btn('c2 back', null, () => putBack(s.item), 'Back to ' + movedFrom(s.item)));
          }
          return entry;
        })
      );
    }
    const movedFrom = i => {
      const r = i.row,
        d = fromDate(r.last_move_from_day);
      if (r.last_move_from_start == null) return near(d);
      return (d !== i.d ? near(d) + ', ' : '') + clock(r.last_move_from_start / 60) +
        (r.last_move_from_timezone !== zone() ? ' ' + r.last_move_from_timezone : '');
    };
    const putBack = i =>
      act(
        i,
        `Back at ${movedFrom(i)}. ${opts.person(i.row.last_move_by).name} gets a note.`,
        () => store.putBack(i),
        fromDate(i.row.last_move_from_day)
      );
    function newsText(row) {
      if (row.updated_by === opts.ownerId) return '';
      const who2 = personOf(row.updated_by),
        moved = row.last_move_by && row.last_move_at === row.updated_at;
      return moved
        ? `${who2} moved this from ${row.start_minute == null ? near(fromDate(row.last_move_from_day)) : clock(row.last_move_from_start / 60)}, ${ago(row.updated_at)}`
        : `${who2} ${row.version === 1 ? 'wrote' : 'changed'} this ${ago(row.updated_at)}`;
    }
    // Where a part that stayed behind belongs now: as far from the start of its meeting as when it got its time.
    function placeIn(part, meeting) {
      const timed = h => !h.before || ['day_date', 'start_minute', 'end_minute'].some(k => h.after[k] !== h.before[k]),
        since = part.history.filter(timed).at(-1).created_at,
        then = meeting.history.filter(h => h.created_at <= since).at(-1);
      if (!then || meeting.status !== 'open' || meeting.timezone !== part.timezone) return null;
      const by = meeting.start_minute - then.after.start_minute,
        time = { day_date: meeting.day_date, start_minute: part.start_minute + by, end_minute: part.end_minute + by };
      return time.start_minute >= meeting.start_minute && time.end_minute <= meeting.end_minute ? time : null;
    }
    // It says why it stands there, and offers the two ways out.
    function leftBehind({ item: i, place: to, home }) {
      const m = store.find(i.row.parent_id) || (home?.status === 'open' && project(home, opts)[0]), // it may be a year away
        here = (day, h) => (day === i.row.day_date ? '' : near(fromDate(day)) + ', ') + clock(h),
        way = (label, patch, done2) =>
          btn('', null, async () => {
            const saved = await store.mutate(i, patch);
            if (!saved || stopped) return;
            closeSlip();
            refresh();
            say(done2);
          }, label),
        at = to && here(to.day_date, to.start_minute / 60);
      return el(
        'div',
        'left',
        el(
          'p',
          '',
          m
            ? `The meeting is now ${m.d === i.d ? 'at ' : near(m.d) + ', '}${clock(m.a)}. This part kept its time.`
            : `Its meeting ${home ? 'is closed' : 'has changed'}. This part is still here.`
        ),
        el(
          'div',
          'acts',
          at && way(`Move it to ${at}`, to, `\u201c${i.x}\u201d is in its meeting again, ${to.day_date === i.row.day_date ? 'at ' : ''}${at}.`),
          way('Keep it on its own', { parent_id: null }, `\u201c${i.x}\u201d is an entry of its own now.`)
        )
      );
    }

    function drawSlip(s) {
      const { item, big, full } = s,
        { row, d } = item,
        now2 = full || row,
        active = s.n?.contains(document.activeElement) ? document.activeElement : null,
        at = active && [...s.n.querySelectorAll('button, a')].indexOf(active),
        key = active?.dataset.f,
        scrolled = s.n?.querySelector('.mid')?.scrollTop || 0,
        same = s.drawn && s.drawn.id === item.id,
        tag = (n, f) => {
          n.dataset.f = f;
          return n;
        };
      s.drawn = item;
      const toggle = async () => {
        const saved = await store.mutate(item, { action: item.lock ? 'unlock' : 'lock' });
        if (stopped || !saved || slip !== s) return;
        s.item = store.find(item.id, d) || item;
        if (s.full) s.full = { ...s.full, ...saved };
        s.stamp = stampOf(s.item);
        paint(d);
        drawSlip(s);
      };
      const mutateField = async patch => {
        const saved = await store.mutate(item, patch);
        if (stopped || !saved || slip !== s) return;
        s.item = store.find(item.id, d) || item;
        s.full = s.full ? { ...s.full, ...saved } : saved;
        s.stamp = stampOf(s.item);
        refresh();
        if (slip === s) drawSlip(s);
      };
      const m = item.moved,
        meeting = row.parent_id ? store.find(row.parent_id, d) || store.find(row.parent_id) : null,
        shut = !!(meeting && meeting.lock && !row.parent_review),
        lock = el(
          'div',
          'lock',
          el('i', `cal-swatch${item.k === 'l' ? ' l' : ''}`),
          icon(item.lock || shut ? I.lock : I.open, 14, 2),
          el('span', '', shut ? 'The whole meeting is locked' : readers(row, item.lock, big)),
          shut ? null : tag(btn('', null, toggle, item.lock ? 'Unlock' : 'Lock'), 'lock')
        ),
        edit = tag(btn('edit', 'Change', () => change(s), icon(I.pen, big ? 18 : 17, big ? 1.8 : 1.7)), 'edit'),
        when2 = el('p', 'when', whenText(item)),
        linked = row.source_conversation_id || row.source_message_id,
        jump = linked && btn('go', null, () => store.message(item), opts.container ? 'Return to Lyra' : 'See the message'),
        news = newsText(now2) || (s.news ||= {})[item.id] || '', // a lock of one's own does not take the line away
        write2 = () => btn('wr', null, () => change(s, true), 'Write here'),
        kids = [];
      (s.news ||= {})[item.id] = news;
      if (row.kind === 'event' && d === T && item.a > now.h) {
        const mins = Math.round((item.a - now.h) * 60);
        when2.append(el('span', 'cal-cd', mins < 60 ? `in ${mins} min` : `in ${Math.floor(mins / 60)} h ${mins % 60 ? (mins % 60) + ' m' : ''}`.trim()));
      }
      if (row.kind === 'event' && !item.split && row.timezone !== zone())
        when2.append(
          el(
            'small',
            '',
            `${clock(row.start_minute / 60)}\u2013${clock(row.end_minute / 60)} in ${row.timezone.split('/').pop().replace(/_/g, ' ')}`
          )
        );
      // Concept A location row (separate from notes, safe URLs + Copy)
      const locInfo = parseLocation(now2.location);
      const locRow = locInfo
        ? el(
            'div',
            'cal-drow cal-loc-row',
            icon(locInfo.kind === 'meeting' ? I.video : I.pin, 15, 1.8),
            el('div', 'cal-dval', locInfo.kind === 'meeting' ? [el('b', '', 'Online'), el('span', 'cal-dsub', locInfo.display)] : locInfo.display),
            el(
              'span',
              'cal-dact',
              locInfo.href
                ? attr(el('a', 'cal-dlink', locInfo.action), { href: locInfo.href, target: '_blank', rel: 'noopener noreferrer' })
                : null,
              tag(
                btn('cal-dbtn', 'Copy location', async () => {
                  try {
                    if (opts.copyText) await opts.copyText(locInfo.text);
                    else await navigator.clipboard.writeText(locInfo.text);
                    say('Location copied.');
                  } catch {
                    say('Could not copy location.');
                  }
                }, 'Copy'),
                'copy-loc'
              )
            )
          )
        : null;
      // Concept A circled-time 3-level importance bar (one-click update)
      const curImp = impOf(now2),
        sampleTm = row.kind === 'event' ? clock(item.a) : row.kind === 'errand' ? (row.due_minute != null ? clock(row.due_minute / 60) : 'due') : String(date(d).d),
        impRow = attr(
          el(
            'div',
            'cal-imp-seg',
            [
              ['normal', 'Normal'],
              ['important', 'Important'],
              ['critical', 'Critical'],
            ].map(([lvl, lbl]) => {
              const b = btn('', `Importance: ${lbl}`, () => lvl !== curImp && mutateField({ importance: lvl }), tmPill(lvl, '', sampleTm), el('span', 'lbl', lbl));
              b.dataset.imp = lvl;
              return tag(attr(b, { role: 'radio', 'aria-checked': String(lvl === curImp) }), 'imp-' + lvl);
            })
          ),
          { role: 'radiogroup', 'aria-label': 'Importance' }
        );
      // Concept A single reminder selector (Owner-private)
      const curRem = now2.reminder_minutes ?? null;
      const remSel = attr(el('select', 'cal-rem-sel'), { 'aria-label': 'Reminder', 'data-size': 'compact' });
      for (const [v, lbl] of REMINDERS) {
        const opt = el('option', '', lbl);
        opt.value = v == null ? '' : String(v);
        remSel.append(opt);
      }
      if (curRem != null && !REMINDERS.some(([v]) => v === curRem)) {
        const opt = el('option', '', remText(curRem));
        opt.value = String(curRem);
        remSel.append(opt);
      }
      remSel.value = curRem == null ? '' : String(curRem);
      remSel.onchange = () => {
        const next = remSel.value === '' ? null : Number(remSel.value);
        if (next !== curRem) mutateField({ reminder_minutes: next });
      };
      const remRow = el('div', 'cal-drow cal-rem-row', icon(I.bell, 15, 1.8), el('div', 'cal-dval', remSel));
      // Concept A creator metadata row (separate from calendar scope & lock, omitted on busy_only)
      let creatorRow = null;
      if (!now2.busy_only && (now2.creator || now2.created_by != null)) {
        const cr = now2.creator;
        const isMe = cr ? cr.id === opts.ownerId : now2.created_by === opts.ownerId;
        const cname = isMe ? 'You' : cr?.name || personOf(now2.created_by);
        const avNode = opts.person && (cr?.id ?? now2.created_by) != null ? opts.person(cr?.id ?? now2.created_by).avatar : null;
        const createdDt = now2.created_at ? new Date(now2.created_at * 1000) : null;
        const onTxt = createdDt ? ` on ${createdDt.getDate()} ${MONTHS[createdDt.getMonth()].slice(0, 3)}` : '';
        creatorRow = el(
          'div',
          'cal-creator',
          el('span', 'cal-cav', avNode || cname.slice(0, 1).toUpperCase()),
          el('span', '', `${cname} wrote this${onTxt}`)
        );
      }
      const newsLine = open =>
        news
          ? tag(
              attr(
                btn(
                  'news',
                  null,
                  () => {
                    if (!s.big || !s.full) return show({ item, same: true, open: true });
                    s.open = !s.open;
                    drawSlip(s);
                  },
                  open ? 'Hide changes' : news
                ),
                { 'aria-expanded': String(!!open) }
              ),
              'news'
            )
          : null;
      if (!big) {
        kids.push(el('h3', '', item.x), when2, edit);
        if (m)
          kids.push(
            el(
              'p',
              'by2',
              el('b', '', m.by + ' moved this from ' + movedFrom(item)),
              attr(el('span', '', ago(m.at)), { title: new Date(m.at * 1000).toLocaleString() })
            ),
            el('p', '', m.why),
            el('div', 'acts', btn('back', null, () => putBack(item), 'Put back'), jump)
          );
        else kids.push(locRow, impRow, remRow, newsLine(), write2(), jump ? el('div', 'acts', jump) : null, creatorRow, lock);
      } else {
        const text2 = full ? full.notes : row.notes_preview || '',
          files = full?.attachments || [],
          pictures = files.filter(f => isPicture(f) && !f.removed),
          parts = store.partsOf(row.id),
          mid = el('div', 'mid');
        if (row.parent_review) mid.append(leftBehind(s));
        if (s.open && full) mid.append(changeList(s));
        if (locRow) mid.append(locRow);
        if (parts.length)
          mid.append(
            el(
              'div',
              'parts',
              parts.map(p => {
                const n = btn(
                  'part',
                  null,
                  e => show({ item: p, same: true, key: !e.detail }),
                  el('span', 'tm', clock(p.a)),
                  el('span', 'pn', p.x),
                  p.lock && !item.lock ? icon(I.lock, 14, 2) : null,
                  icon(I.right, 16, 2)
                );
                n.dataset.part = p.id;
                return tag(n, 'part' + p.id);
              })
            )
          );
        mid.append(impRow, remRow);
        if (text2.trim()) mid.append(textView(text2));
        if (pictures.length)
          mid.append(
            el(
              'div',
              'pics',
              pictures.map(f =>
                attr(el('a', '', thumb(f)), { href: f.url, target: '_blank', rel: 'noopener noreferrer', 'aria-label': f.filename, title: f.filename })
              )
            )
          );
        mid.append(...files.filter(f => !pictures.includes(f)).map(fileLine));
        if (s.missing)
          mid.append(
            el('p', 'gone', 'The rest could not be loaded. ', btn('c2', null, () => fill(s), 'Try again'))
          );
        else if (!text2.trim() && !files.length && !parts.length && (full || !rich(row))) mid.append(write2());
        if (jump) mid.append(jump);
        if (creatorRow) mid.append(creatorRow);
        const up =
          meeting &&
          tag(
            btn(
              'up1',
              'Back to ' + meeting.x,
              e => show({ item: meeting, same: true, key: !e.detail }),
              icon(I.left, 18, 2),
              el('span', '', meeting.x)
            ),
            'up'
          );
        kids.push(
          btn('grip', 'Close', () => closeSlip()),
          el(
            'div',
            'hd',
            el('div', 'top', up || el('h3', '', item.x), edit),
            up ? el('h3', 'alone', item.x) : null,
            when2,
            newsLine(s.open && full)
          ),
          mid,
          lock
        );
        mid.addEventListener('scroll', () => fade(s.n), { passive: true });
      }
      if (!s.n) {
        s.n = attr(el('div'), { role: 'dialog', tabindex: -1 });
        s.n.onkeydown = e => slipKeys(e, s);
        pull(s.n);
        page.append(s.n);
      }
      s.n.className = big ? 'cal-slip cal-read' : 'cal-slip';
      attr(s.n, { 'aria-label': item.x });
      s.n.replaceChildren(...kids.filter(Boolean));
      const mid2 = s.n.querySelector('.mid');
      if (mid2 && same) mid2.scrollTop = scrolled;
      placeSlip(s, true);
      if (s.key) {
        s.key = false;
        edit.focus({ preventScroll: true });
      } else if (active) {
        const all = [...s.n.querySelectorAll('button, a')];
        (all.find(n => key && n.dataset.f === key) || (same && all[at]) || edit).focus({ preventScroll: true });
      } else if (!page.contains(document.activeElement)) s.n.focus({ preventScroll: true }); // so that keys find it
    }
    const fade = n => {
      const mid = n.querySelector('.mid');
      n.classList.toggle('is-more', !!mid && mid.scrollHeight - mid.clientHeight - mid.scrollTop > 1);
    };
    // The list has changed under an open slip: it goes on with the new entry, or closes with the old one.
    function renew(s) {
      const i = store.find(s.item.id, s.item.d) || store.find(s.item.id);
      if (!i) {
        if (!s.item.row.parent_review || !store.review().includes(s.item.row.id)) closeSlip();
        return;
      }
      const stamp = stampOf(i);
      s.item = i;
      if (stamp === s.stamp) {
        if (s.drawn) s.drawn = i;
        choose();
        if (s.n) placeSlip(s);
        return;
      }
      s.stamp = stamp;
      choose();
      if (!s.n) return;
      s.big ||= rich(i.row);
      fill(s);
      if (!s.big) drawSlip(s);
    }
    function slipKeys(e, s) {
      const mid = s.n.querySelector('.mid'),
        by = { ArrowUp: -1, ArrowDown: 1 }[e.key];
      if (!/^Arrow/.test(e.key)) return;
      if (e.target === s.n && (!mid || e.key !== 'ArrowDown')) {
        e.preventDefault();
        s.n.querySelector('.edit').focus({ preventScroll: true });
        return;
      }
      // up and down read a long text first
      if (by && mid) {
        const to = toward(e, s.n),
          box = mid.getBoundingClientRect(),
          r = to && mid.contains(to) && to.getBoundingClientRect(),
          more = by > 0 ? mid.scrollHeight - mid.clientHeight - mid.scrollTop > 1 : mid.scrollTop > 1;
        if (more && !(r && r.top >= box.top - 1 && r.bottom <= box.bottom + 1)) {
          e.preventDefault();
          mid.scrollTop += by * 80;
          return;
        }
      }
      roam(e, s.n);
    }
    // the sheet of a phone follows the finger on its head, and closes when it is let go further down
    function pull(n) {
      let y0 = null,
        t0 = 0,
        by = 0;
      n.onpointerdown = e => {
        if (e.button || wide() || !e.target.closest('.grip, .hd')) return;
        y0 = e.clientY;
        t0 = e.timeStamp;
        by = 0;
      };
      n.onpointermove = e => {
        if (y0 == null) return;
        by = Math.max(0, e.clientY - y0);
        if (by > 6 && !n.hasPointerCapture(e.pointerId)) n.setPointerCapture(e.pointerId); // from here on it is no tap
        n.style.translate = by > 6 ? `0 ${by}px` : '';
      };
      n.onpointerup = n.onpointercancel = e => {
        if (y0 == null) return;
        y0 = null;
        n.style.translate = '';
        if (e.type === 'pointerup' && (by > 70 || (by > 24 && by / (e.timeStamp - t0) > 0.5))) closeSlip();
      };
    }
    function placeSlip(s, look) {
      if (!s.n) return;
      fade(s.n);
      s.x = grid.scrollLeft;
      s.y = grid.scrollTop;
      const b = blockOf(s);
      if (!s.big || wide()) return beside(s.n, b || s.at?.() || month);
      s.n.style.inset = '';
      if (!b) return;
      // The hours move up, as they do for the keyboard, and the block stays in sight above the sheet.
      keepHours();
      s.lifted = true;
      body.style.marginBottom = Math.max(0, s.n.offsetHeight - 16 - foot.offsetHeight) + 'px';
      if (!look) return;
      const r = b.getBoundingClientRect(),
        g = grid.getBoundingClientRect(),
        above = r.top - (g.top + corner.offsetHeight + 8),
        below = r.bottom + 30 - g.bottom;
      if (above < 0) grid.scrollTop += above;
      else if (below > 0) grid.scrollTop += Math.min(below, above);
    }
    // the pencil, or "Write here"
    async function change(s, here, words2) {
      const { item } = s;
      if (rich(item.row) && !s.full) {
        await fill(s);
        if (slip !== s) return;
        if (!s.full) return say('The text could not be loaded.', () => change(s, here, words2), 'Retry');
      }
      const row = s.full || item.row,
        i = (s.full && project(row, opts).find(p => p.d === item.d)) || item,
        // a part holds to the hours of its meeting, but not one that has stayed behind
        parent = row.parent_id && !row.parent_review ? store.find(row.parent_id, i.d) || store.find(row.parent_id) : null,
        { big, at, over } = s;
      startWrite({
        ...i,
        row,
        was: i,
        more: true,
        kind: row.kind,
        notes: row.notes || '',
        location: row.location || '',
        reminder_minutes: row.reminder_minutes ?? null,
        due_minute: row.due_minute ?? null,
        files: [...(row.attachments || [])],
        importance: impOf(row),
        important: isHigh(row),
        parent,
        here,
        at,
        from: big ? () => show({ id: item.id, d: item.d, at, over }) : null,
      });
      if (write && words2 != null) {
        text.value = write.notes = words2;
        grow();
        along();
      }
      if (!s.full && write) {
        const w = write;
        store.detail(item.id).then(det => {
          if (stopped || write !== w || !det || det.version !== w.row.version) return;
          w.row = { ...w.row, reminder_minutes: det.reminder_minutes };
          if (w.reminder_minutes == null && det.reminder_minutes != null && w.base?.rem === '') {
            w.reminder_minutes = det.reminder_minutes;
            w.base.rem = String(det.reminder_minutes);
            w.show();
          }
        }, () => {});
      }
    }
    function closeSlip() {
      if (!slip) return false;
      const s = slip,
        had = s.n?.contains(document.activeElement);
      slip = null;
      s.n?.remove();
      choose();
      if (s.lifted) {
        body.style.marginBottom = '';
        melt();
      }
      if (had) back(blockOf(s) || s.at?.() || month);
      return true;
    }
    function beside(n, b) {
      const r = b.getBoundingClientRect(),
        o = page.getBoundingClientRect(),
        w = n.offsetWidth,
        h = n.offsetHeight;
      let x, y;
      const right = r.right - o.left + 10,
        left = r.left - o.left - w - 10,
        side = wide() && (right + w <= o.width - 8 || left >= 8);
      if (side) {
        x = right + w <= o.width - 8 ? right : left;
        y = r.top - o.top - 29;
      } else {
        x = r.left - o.left + (r.width - w) / 2;
        y = r.bottom - o.top + (n === form ? 16 : 8);
        if (y + h > o.height - 8) y = r.top - o.top - h - (n === form ? 16 : 8);
      }
      n.style.inset = `${clamp(y, 8, Math.max(8, o.height - h - 8))}px auto auto ${clamp(x, 8, Math.max(8, o.width - w - 8))}px`;
    }

    // === 7. Errands, the month, coming up ===
    const openErrands = (d, key) => {
      if (write) return leave(() => openErrands(d, key));
      if (hasRail()) {
        railDay = d;
        paintRail();
      } else if (panel && panel.d === d) {
        closePanel();
        return;
      } else openPanel('errands', d);
      if (key) ((panel ? panel.n : rail).querySelector('.er1, .add input') || month).focus();
    };
    function relist(d, sel) {
      paint(d);
      if (panel) openPanel(panel.kind, panel.d, true);
      paintFoot();
      paintRail();
      (panel ? panel.n : rail).querySelector(sel)?.focus({ preventScroll: true });
    }
    // An entry that has no block in the days opens beside its line, over the list, and a second press closes it.
    const lineOf = (key, id) => () => (panel ? panel.n : rail).querySelector(`[data-${key}="${CSS.escape(id)}"]`);
    function openLine(i, key, e) {
      if (write) return leave(() => openLine(i, key, e));
      if (slip && slip.item.id === i.id && slip.item.d === i.d) return void closeSlip();
      show({ id: i.id, d: i.d, at: lineOf(key, i.id), over: true, key: !e.detail });
    }
    let unfolded = null; // the day whose errands are all shown at the side, where five open ones are enough to see the rest
    function errandsOf(d, closer) {
      const all = store.errands(d),
        more = all.filter(e => !e.done).slice(5),
        long = hasRail() && more.length > 0,
        list = el(
          'ul',
          'cal-list',
          store.birthdays(d).map(c => {
            const n = btn('er-open', null, e => openLine(c, 'id', e), candle(15), el('span', 'tx', c.x));
            n.dataset.id = c.id;
            return el('li', 'cake', n);
          }),
          all.filter(e => !long || unfolded === d || !more.includes(e)).map(e => {
            const n = btn(
              'er1',
              null,
              async () => {
                const turn = store.saveErrand({ ...e, done: !e.done });
                relist(d, `[data-id="${CSS.escape(e.id)}"]`); // the tick is there at once
                if (!(await turn) && !stopped) refresh();
              },
              el('span', 'bx', icon(I.tick, 13, 3))
            );
            n.dataset.id = e.id;
            return el(
              'li',
              e.k,
              attr(n, { role: 'checkbox', 'aria-label': e.x, 'aria-checked': String(!!e.done) }),
              btn(
                'er-open',
                null,
                ev => openLine(e, 'id', ev),
                el('span', 'tx', e.x),
                e.since || e.row.due_minute != null
                  ? el('small', '', [e.row.due_minute != null ? `due ${clock(e.row.due_minute / 60)}` : '', e.since].filter(Boolean).join(' \u00b7 '))
                  : null
              )
            );
          }),
          long
            ? el(
                'li',
                '',
                btn(
                  'more5',
                  'All errands',
                  () => {
                    unfolded = unfolded === d ? null : d;
                    paintRail();
                  },
                  unfolded === d ? 'Show fewer' : `${more.length} more`
                )
              )
            : null
        );
      if (d >= T) {
        let k = 'p';
        const inp = attr(el('input'), {
            placeholder: 'Write here',
            'aria-label': 'New errand',
            enterkeyhint: 'done',
            autocomplete: 'off',
            maxlength: 160,
          }),
          f = el(
            'div',
            'new',
            el('span', 'bx'),
            inp,
            who('p', v => {
              k = v;
              li.className = `add ${v}`;
            })
          ),
          li = el('li', 'add p', f);
        inp.oninput = () => f.classList.toggle('has', !!inp.value);
        inp.onkeydown = async e => {
          if (e.key !== 'Enter' || composing(e)) return;
          e.preventDefault();
          const x = inp.value.trim();
          if (!x || store.saving) return;
          inp.readOnly = true;
          const saved = await store.saveErrand({ d, k, x });
          inp.readOnly = false;
          if (!saved || stopped) return;
          if (inp.isConnected) relist(d, '.add input');
          else refresh();
        };
        list.append(li);
      }
      return [
        el(
          'div',
          'cal-ph',
          el('h2', '', `Errands${Math.abs(d - T) < 2 ? '' : ','} ${near(d)}`),
          closer
        ),
        list,
      ];
    }

    // The important/critical dates and birthdays from now on, strictly chronological by day and time.
    // Priority breaks equal-time ties only; future critical entries are never moved earlier.
    function ahead() {
      const out = [];
      for (let d = T; d <= TO; d++) {
        const cakes = store.birthdays(d),
          marked = [
            ...[...store.items(d), ...store.inner(d)]
              .filter(i => isHigh(i.row) && !(d === T && i.z <= now.h) && !(i.split && d !== localDay(new Date(i.row.start_at * 1000)))),
            ...store.errands(d).filter(e => isHigh(e.row) && !e.done),
            ...cakes.filter(c => isHigh(c.row)),
          ].sort((p, q) => {
            const tp = p.a != null ? p.a : p.row.due_minute != null ? p.row.due_minute / 60 : -1,
              tq = q.a != null ? q.a : q.row.due_minute != null ? q.row.due_minute / 60 : -1;
            return tp - tq || impRank(q.row) - impRank(p.row);
          }),
          rows = [...marked, ...cakes.filter(c => !isHigh(c.row))],
          maxImp = marked.reduce((acc, x) => Math.max(acc, impRank(x.row)), 0);
        if (rows.length) out.push({ d, marked, rows, cake: cakes.length > 0, maxImp });
      }
      return out;
    }
    function comingUp() {
      const kids = [],
        relSub = (i, d) => {
          if (!isCrit(i.row)) return null;
          const diff = d - T,
            whenLbl = diff === 0 ? 'today' : diff === 1 ? 'tomorrow' : `in ${diff} days`,
            loc = parseLocation(i.row.location);
          return el('span', 'sub', loc ? `${whenLbl}, ${loc.short}` : whenLbl);
        },
        line = (i, d) => {
          const errand = i.row.kind === 'errand',
            bday = i.row.kind === 'birthday',
            imp = impOf(i.row),
            sub = relSub(i, d),
            tmNode = bday
              ? el('span', 'tm', candle(13))
              : el('span', 'tm', tmPill(imp, '', errand ? (i.row.due_minute != null ? clock(i.row.due_minute / 60) : 'due') : clock(i.a)));
          const n = btn(
            'open',
            null,
            e => (i.row.kind === 'event' ? reach(i, null, !e.detail) : openLine(i, 'up', e)),
            errand ? null : tmNode,
            el('span', 'nm', i.x),
            sub
          );
          n.dataset.up = i.id;
          return el(
            'div',
            `one ${i.k}${errand ? ' tick' : ''}${imp === 'critical' ? ' is-crit' : ''}`,
            errand ? el('span', 'tm tm-due', tmPill(imp, '', i.row.due_minute != null ? clock(i.row.due_minute / 60) : 'due')) : null,
            errand ? attr(btn('tk', i.x, () => tickOff(i), el('span', 'bx', icon(I.tick, 13, 3))), { role: 'checkbox', 'aria-checked': 'false' }) : null,
            n
          );
        };
      let last = date(T).m;
      for (const g of ahead()) {
        const { m, d, w } = date(g.d);
        if (m !== last) kids.push(el('div', 'mo', MONTHS[m]));
        last = m;
        kids.push(
          el(
            'div',
            'row',
            el('div', 'cell', el('small', '', DAYS[w].slice(0, 3)), el('span', 'dayn', String(d))),
            el('div', 'what', g.rows.map(r => line(r, g.d)))
          )
        );
      }
      return el(
        'div',
        'cal-co',
        el('div', 'cal-ph', el('h2', '', 'Coming up'), btn('cal-plus', 'New birthday', () => writeBirthday(), icon(I.plus, 13, 2.2), 'Birthday')),
        kids.length ? kids : el('p', 'none', 'Dates you mark as important, and birthdays.')
      );
    }
    async function tickOff(e) {
      const turn = store.saveErrand({ ...e, done: true });
      refresh();
      if (!(await turn)) return stopped || refresh();
      if (stopped) return;
      refresh();
      say(`Done: \u201c${e.x}\u201d`, async () => {
        await store.saveErrand({ ...(store.find(e.id) || e), done: false });
        if (!stopped) refresh();
      });
    }
    // On a phone one line under the days names the next important date that is not on the screen. Its place stays while
    // there is any such date ahead, so the hours do not change their height from one day to the next.
    function paintFoot() {
      const marked = wide() || page.dataset.view === 'month' ? [] : ahead().filter(g => g.marked.length),
        g = marked.find(o => !onScreen(o.d)),
        i = g && g.marked[0],
        key = i ? [i.id, i.d, i.row.version, impOf(i.row), T].join() : '';
      foot.hidden = !marked.length;
      if (foot.dataset.key === key) return;
      foot.dataset.key = key;
      const imp = i ? impOf(i.row) : 'normal';
      const tmTxt = i ? (i.a != null ? clock(i.a) : i.row.kind === 'errand' ? (i.row.due_minute != null ? clock(i.row.due_minute / 60) : 'due') : '') : '';
      foot.replaceChildren(
        ...(i
          ? [
              btn(
                '',
                null,
                e => reach(i, () => foot.firstChild, !e.detail),
                el('span', 'dt2', dayText(i.d, false)),
                tmTxt ? tmPill(imp, 'tm', tmTxt) : null,
                el('span', 'x', i.x)
              ),
            ]
          : [])
      );
    }

    const setMiniHover = on => {
      miniHover = !!on;
      rail.querySelector('.cal-mm-box')?.classList.toggle('is-hover', miniHover);
    };
    const stepMiniMonth = delta => {
      const base = mm || date(first),
        t = date(dayOf(base.y, base.m + delta, 1));
      mm = { y: t.y, m: t.m, held: true };
      if (panel?.kind === 'month') openPanel('month', null, true);
      else paintRail();
    };
    function monthOf(closer) {
      if (!mm) {
        const t = date(page.dataset.view === 'month' && mvMonth ? dayOf(mvMonth.y, mvMonth.m, 1) : first);
        mm = { y: t.y, m: t.m };
      }
      const { y, m } = mm,
        a = dayOf(y, m, 1),
        len = dayOf(y, m + 1, 1) - a,
        lead = (date(a).w + 6) % 7,
        markedMap = new Map(ahead().filter(g => g.marked.length).map(g => [g.d, g.maxImp])),
        g = el(
          'div',
          'cal-mm',
          ['M', 'T', 'W', 'T', 'F', 'S', 'S'].map(x => el('span', 'w', x)),
          Array.from({ length: lead }, () => el('span'))
        );
      for (let i = 0; i < len; i++) {
        const d = a + i,
          vis = page.dataset.view !== 'month' && d >= first && d < first + count(),
          cakes = store.birthdays(d),
          busy = store.items(d).length > 0,
          hol = store.showHolidays() ? store.holiday(d) : null,
          prevHol = store.showHolidays() ? store.holiday(d - 1) : null,
          nextHol = store.showHolidays() ? store.holiday(d + 1) : null,
          holS = hol?.type === 'off' && (i === 0 || prevHol?.type !== 'off' || (lead + i) % 7 === 0),
          holE = hol?.type === 'off' && (i === len - 1 || nextHol?.type !== 'off' || (lead + i) % 7 === 6),
          showOffTag = holS,
          // a past date keeps its ring, to be found again
          pastRank = d <= T ? [...store.items(d), ...store.inner(d)].reduce((acc, e) => Math.max(acc, impRank(e.row)), 0) : 0,
          rank = Math.max(markedMap.get(d) || 0, pastRank),
          b = btn(
            `${d === T ? 'td' : d < T ? 'pa' : ''}${vis ? ' vis' : ''}${vis && d === first ? ' s' : ''}${vis && d === first + count() - 1 ? ' e' : ''}${busy && !rank ? ' busy' : ''}${hol?.type === 'off' ? ' hol-off' : ''}${holS ? ' hol-s' : ''}${holE ? ' hol-e' : ''}`,
            `${i + 1} ${MONTHS[m]}${rank === 2 ? ', critical' : rank === 1 ? ', important' : ''}${holName(hol) ? ', ' + holName(hol) : ''}${cakes.map(c => ', ' + c.x).join('')}${busy ? ', busy' : ''}`,
            () => {
              closePanel();
              if (page.dataset.view === 'month') {
                mvMonth = { y, m };
                selDay = d;
                paintMonthView();
              } else go(d, true);
            },
            dateMark(i + 1, rank, cakes.length),
            showOffTag ? el('span', 'hol-tag off', '\u4f11') : hol?.type === 'work' ? el('span', 'hol-tag work', '\u73ed') : null
          );
        b.disabled = d < FROM || d > TO;
        g.append(standsFor(b, rank || cakes.length ? [...highOn(d), ...cakes] : []));
      }
      const step = n => () => stepMiniMonth(n);
      const box = el(
        'div',
        `cal-mm-box${!closer && miniHover ? ' is-hover' : ''}`,
        el(
          'div',
          'cal-ph',
          el('h2', '', `${MONTHS[m]}${closer || y !== date(T).y ? ` ${y}` : ''}`),
          !closer ? attr(el('span', 'cal-mm-kbd', 'A / D'), { title: 'Hover mini-calendar and press A or D to change month' }) : null,
          closer
            ? btn(
                'txt',
                null,
                () => {
                  closePanel();
                  go(T, true);
                },
                'Today'
              )
            : null,
          btn('', 'Earlier month', step(-1), icon(I.left, 17)),
          btn('', 'Later month', step(1), icon(I.right, 17)),
          closer
        ),
        g
      );
      if (!closer) {
        box.addEventListener('pointerenter', () => setMiniHover(true));
        box.addEventListener('pointerleave', () => setMiniHover(false));
      }
      return [box];
    }
    // A list that is drawn again keeps its place and the focus.
    function redraw(run) {
      const at = document.activeElement,
        holder = at?.closest('.cal-rail, .cal-panel'),
        label = holder && at.getAttribute('aria-label'),
        up = holder && at.dataset.up;
      run();
      if (!holder || at.isConnected || !(label || up)) return;
      const root = panel ? panel.n : rail;
      [...root.querySelectorAll('button')]
        .find(n => (up ? n.dataset.up === up : n.getAttribute('aria-label') === label))
        ?.focus({ preventScroll: true });
    }
    function openPanel(kind, d, again) {
      if (write) return leave(() => openPanel(kind, d));
      if (!again) {
        closePanel();
        closeSlip();
        if (kind === 'month') mm = null;
      }
      const x = btn('x', 'Close', () => closePanel(), icon(I.x, 19)),
        n = el('div', 'cal-panel', kind === 'month' ? [monthOf(x), comingUp()] : errandsOf(d, x));
      attr(n, { role: 'dialog', 'aria-label': kind === 'month' ? 'Month' : 'Errands' });
      n.addEventListener('keydown', lines);
      if (kind === 'month' && !wide()) {
        const setRow = btn('cal-settings-row', null, () => { closePanel(); openSettings(); }, icon(I.gear, 18, 1.7), 'Calendar settings');
        setRow.dataset.cal = 'settings';
        n.append(setRow);
        if (opts.shortcuts) {
          const options = preferences();
          options.append('Calendar shortcuts');
          n.append(options);
        }
      }
      if (again && panel) {
        const at = panel.n.scrollTop;
        n.style.animation = 'none';
        redraw(() => {
          panel.n.replaceWith(n);
          panel.n = n;
        });
        n.scrollTop = at;
        return;
      }
      dropToast();
      const shade = el('div', 'cal-shade');
      shade.onclick = () => closePanel();
      page.append(shade, n);
      panel = { kind, d, n, shade };
      attr(month, { 'aria-expanded': String(kind === 'month') });
    }
    function closePanel() {
      if (!panel) return false;
      if (slip?.over) closeSlip();
      const had = panel.n.contains(document.activeElement),
        to = panel.kind === 'month' ? month : sections.get(panel.d).head;
      panel.n.remove();
      panel.shade.remove();
      panel = null;
      attr(month, { 'aria-expanded': 'false' });
      if (had) back(to);
      return true;
    }
    function paintRail() {
      if (!hasRail()) {
        rail.replaceChildren();
        return;
      }
      const at = rail.scrollTop;
      redraw(() =>
        rail.replaceChildren(
          ...monthOf(),
          ...errandsOf(
            railDay,
            railDay === T
              ? null
              : btn(
                  'txt',
                  null,
                  () => {
                    railDay = T;
                    paintRail();
                  },
                  'Today'
                )
          ),
          comingUp()
        )
      );
      rail.scrollTop = at;
    }
    function paintMonth() {
      if (mm && mm.held) mm.held = false;
      else mm = null;
      if (panel && panel.kind === 'month') openPanel('month', null, true);
      else if (rail.childNodes.length) {
        const old = rail.querySelector('.cal-mm-box'),
          [box] = monthOf();
        if (old) redraw(() => old.replaceWith(box));
      }
    }

    // === 8. Messages with Undo ===
    function dropToast() {
      if (toast) {
        clearTimeout(toast.t);
        toast.n.remove();
        toast = null;
      }
    }
    function say(words2, undo, label = 'Undo') {
      dropToast();
      if (!words2) return;
      const n = attr(
        el(
          'div',
          'cal-toast',
          el('span', '', words2),
          undo
            ? btn(
                '',
                null,
                () => {
                  dropToast();
                  undo();
                },
                label
              )
            : null
        ),
        { role: 'status' }
      );
      n.onclick = () => {
        if (toast?.n === n) dropToast();
      };
      page.append(n);
      toast = { n, t: label === 'Retry' ? 0 : setTimeout(dropToast, undo ? 7000 : 5000) };
    }
    async function act(item, words2, run, day) {
      const before = store.snapshot(item);
      const saved = await run();
      if (stopped || !saved) return;
      const list = write && write.id === item.id && write.list;
      if (write && write.id === item.id) endWrite();
      closeSlip();
      refresh();
      if (list) openPanel(list.kind, list.d);
      if (day != null && !onScreen(day)) go(day, true);
      say(words2, async () => {
        if ((await store.restore(before, saved)) && !stopped) refresh();
      });
    }

    // === 9. Hands and keys ===
    page.addEventListener('click', () => clicks++, true);
    grid.addEventListener('mousedown', e => {
      if (write && !e.target.closest('input')) e.preventDefault();
    }); // the keyboard of the phone stays open
    grid.addEventListener('click', e => {
      const b = e.target.closest('.cal-b'),
        g = e.target.closest('.cal-gap');
      if (write) {
        if (g) moveTo(g, e.detail ? e.clientY : null);
        else if (b) {
          const { id } = b.dataset,
            d = +b.closest('.cal-day').dataset.d;
          leave(() => show({ id, d }));
        }
        return;
      }
      if (b) {
        // on a computer a part can be hit by itself, a finger opens the meeting
        const part = wide() && e.target.closest('[data-part]')?.dataset.part,
          open = slip && blockOf(slip) === b;
        if (open && (!part || slip.item.id === part)) closeSlip();
        else openSlip(b, part, !e.detail);
        return;
      }
      if (closeSlip() || !g) return;
      const [a, z] = slot(g, e.detail ? e.clientY : null);
      hint();
      startWrite({ d: +g.closest('.cal-day').dataset.d, a, z });
    });
    page.addEventListener('click', e => {
      if (slip && slip.click !== clicks && !e.composedPath().includes(slip.n)) closeSlip();
    });
    let ghost = null;
    function hint(g, y) {
      if (!g) {
        if (ghost) ghost.remove();
        ghost = null;
        return;
      }
      const [a, z] = slot(g, y);
      if (!ghost) ghost = el('div', 'cal-hint');
      ghost.textContent = clock(a);
      ghost.style.cssText = `--a:${a};--z:${z}`;
      if (ghost.parentNode !== g.parentNode) g.parentNode.append(ghost);
    }
    grid.addEventListener('pointermove', e => {
      if (e.pointerType !== 'mouse' || write || slip) return;
      hint(e.target.closest('.cal-gap'), e.clientY);
    });
    grid.addEventListener('pointerleave', () => hint());
    // two fingers: together for 7 days, apart for 3
    const touch = new Map();
    let gap0 = 0;
    const dist = () => {
      const [p, q] = [...touch.values()];
      return Math.hypot(p[0] - q[0], p[1] - q[1]);
    };
    grid.addEventListener(
      'touchstart',
      e => {
        touch.clear();
        for (const t of e.touches) touch.set(t.identifier, [t.clientX, t.clientY]);
        gap0 = touch.size === 2 && !wide() && !write && !slip ? dist() : 0;
      },
      { passive: true }
    );
    grid.addEventListener(
      'touchmove',
      e => {
        if (!gap0 || e.touches.length !== 2) return;
        if (e.cancelable) e.preventDefault();
        for (const t of e.touches) touch.set(t.identifier, [t.clientX, t.clientY]);
        const r = dist() / gap0,
          n = r < 0.78 ? 7 : r > 1.28 ? 3 : 0;
        if (n) {
          gap0 = 0;
          if (String(n) !== page.dataset.view) setView(n);
        }
      },
      { passive: false }
    );
    // Keys follow the layout, as everywhere on the board: arrows walk, Enter opens or writes, Escape closes. Tab is not needed.
    const inDays = () => {
      roving();
      return grid.querySelector('[tabindex="0"]');
    };
    // While the errands or the month lie over the days, the arrows go in there and not to what is behind.
    const inPanel = () =>
      panel && (panel.n.querySelector('.er1, .add input, .cal-mm .td') || panel.n.querySelector('.cal-mm button:enabled, button'));
    bar.addEventListener('keydown', e => {
      const to = /^Arrow/.test(e.key) && inPanel();
      if (to || e.key === 'ArrowDown') {
        e.preventDefault();
        (to || reminder.firstChild || inDays())?.focus({ preventScroll: true });
      } else roam(e, bar);
    });
    reminder.addEventListener('keydown', e => {
      const to = { ArrowUp: month, ArrowDown: inDays() }[e.key];
      if (!to) return;
      e.preventDefault();
      to.focus({ preventScroll: true });
    });
    foot.addEventListener('keydown', e => {
      if (e.key !== 'ArrowUp') return;
      e.preventDefault();
      inDays()?.focus({ preventScroll: true });
    });
    // in a list or a month: by where things stand, Escape goes back to the day
    const lines = e => {
      if (composing(e) || (e.target.tagName === 'INPUT' && !/ArrowUp|ArrowDown/.test(e.key))) return;
      roam(e, e.currentTarget);
    };
    rail.addEventListener('keydown', lines);
    function roving(n) {
      const old = grid.querySelector('[tabindex="0"]');
      if (n && old && old !== n) old.tabIndex = -1;
      if (n) {
        n.tabIndex = 0;
        return;
      }
      if (old && +old.closest('.cal-day').dataset.d >= first && +old.closest('.cal-day').dataset.d < first + count())
        return;
      if (old) old.tabIndex = -1;
      const s = sections.get(first);
      if (s) (s.lane.querySelector('button') || s.head).tabIndex = 0;
    }
    function focusOn(n) {
      if (grid.contains(n)) roving(n);
      n.focus({ preventScroll: true });
    }
    grid.addEventListener('keydown', e => {
      const n = e.target.closest('.cal-b, .cal-gap, .cal-head'),
        move = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: 0, ArrowDown: 0 }[e.key];
      if (!n || move === undefined) return;
      e.preventDefault();
      if (panel) return inPanel().focus({ preventScroll: true });
      closeSlip();
      const s = n.closest('.cal-day'),
        d = +s.dataset.d;
      if (!move) {
        const all = [s.head, ...s.lane.querySelectorAll('button')],
          to = all[all.indexOf(n) + (e.key === 'ArrowDown' ? 1 : -1)];
        if (to) focusOn(to);
        else if (e.key === 'ArrowUp') (reminder.firstChild || month).focus();
        else if (foot.offsetHeight) foot.firstChild?.focus();
        return;
      }
      const t = sections.get(d + move);
      if (!t) return;
      const at = n === s.head ? null : +n.dataset.a,
        all = [...t.lane.querySelectorAll('button')],
        to = at == null || !all.length ? t.head : all.reduce((p, q) => (+q.dataset.a <= at + 1e-6 ? q : p), all[0]);
      if (d + move < first) go(first - 1, true);
      else if (d + move >= first + count()) go(first + 1, true);
      focusOn(to);
    });
    page.addEventListener('keydown', e => {
      if (e.key !== 'Escape' || write || composing(e)) return;
      if (closeSettings() || closeSlip() || closePanel()) {
        e.preventDefault();
        e.stopPropagation();
      } else if (rail.contains(e.target)) {
        e.preventDefault();
        focusOn(sections.get(railDay).head);
      }
    });
    // Desktop hover-scoped mini-calendar A / D month-turn shortcuts (Item #4)
    const onMiniKey = e => {
      if (!miniHover || stopped || !hasRail() || write || slip || asking || setPop || panel) return;
      if (e.defaultPrevented || composing(e) || e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;
      if (editableEl(e.target) || editableEl(document.activeElement)) return;
      if (document.querySelector('dialog[open]:not(.calendar), .select-menu, [role="alertdialog"]')) return;
      if (matchMedia('(hover: none)').matches) return;
      const k = e.key.toLowerCase();
      if (k !== 'a' && k !== 'd') return;
      e.preventDefault();
      e.stopPropagation();
      stepMiniMonth(k === 'a' ? -1 : 1);
    };
    const onWinBlur = () => setMiniHover(false);
    const onPageMove = e => {
      if (miniHover && !e.target.closest?.('.cal-mm-box')) setMiniHover(false);
    };
    page.addEventListener('pointermove', onPageMove);
    document.addEventListener('keydown', onMiniKey, true);
    addEventListener('blur', onWinBlur);

    // === 10. Start ===
    grid.style.setProperty('--now', now.h);
    build();
    marks();
    lastW = host.clientWidth;
    go(T);
    paintRail();
    if (grid.scrollHeight > grid.clientHeight + 40) grid.scrollTop = (now.h - lo - 1.5) * hourPx();
    const clockTimer = setInterval(tick, 20000);
    const resume = () => {
      if (!document.hidden) {
        tick();
        store.invalidate();
        syncReminders();
      }
    };
    document.addEventListener('visibilitychange', resume);
    const busy = () => dirty() || (!!write && !write.more && !!write.x.trim());
    const unsaved = e => {
      if (busy()) e.returnValue = e.preventDefault() || true;
    };
    addEventListener('beforeunload', unsaved);
    return {
      say,
      sync: refresh,
      refreshSlip() { if (slip) fill(slip); },
      writing: () => !!write,
      leave,
      // Escape with the focus outside the page: one step back, or false when only the days are left
      escape() {
        if (asking) asking.stay();
        else if (write) leave();
        else return closeSettings() || closeSlip() || closePanel();
        return true;
      },
      busy,
      setView,
      sidebar(open) {
        if (hasRail()) return rail;
        if (open && panel?.kind !== 'month') openPanel('month');
        if (!open && panel?.kind === 'month') closePanel();
        return panel?.n;
      },
      async goto({ day, entry, current = () => true, allowPrivate = false }) {
        let d = Date.parse(day) / 864e5;
        if (!Number.isInteger(d) || stopped || !current() || write || store.loading) return null;
        const resolve = (id, dd) => (allowPrivate ? store.find(id, dd) : sharedItem(id, dd));
        if (entry) {
          // The grid can draw a stored event in a different time zone, or an old errand today.
          const item = store.find(entry, d) || store.find(entry);
          if (!item || (!allowPrivate && sharedDay(item) !== day) || !resolve(entry, item.d)) return null;
          d = item.d;
        }
        if (d < FROM || d > TO) return null;
        closeSettings();
        closePanel();
        closeSlip();
        if (page.dataset.view === 'month') setView(wide() ? 7 : 3);
        go(d);
        // The grid scroll and resize observer can dismiss a slip opened too early.
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        if (stopped || !current() || write || store.loading) return null;
        if (!entry) return sections.get(d)?.head;
        const item = resolve(entry, d);
        if (!item || (!allowPrivate && sharedDay(item) !== day)) return null;
        if (item.row.kind === 'event') {
          // The part has its own slip, but the grid block belongs to its meeting.
          await show({ item });
        } else {
          if (item.row.kind === 'errand') unfolded = d;
          openErrands(d, false);
          if (panel && item.row.kind === 'errand') panel.shownErrand = item.id;
          const at = lineOf('id', item.id);
          if (!at()) return null;
          at().scrollIntoView({ block: 'nearest' });
          await show({ item, at, over: true });
        }
        if (stopped || !current() || slip?.item.id !== item.id || !resolve(entry, d)) return null;
        return blockOf(slip) || slip.at?.() || slip.n;
      },
      page() {
        if (write || store.loading || slip?.full?.locked) return { at: 'private' };
        if (!slip && (!panel || panel.kind === 'month')) return { at: 'calendar', day: iso(first) };
        const item = slip ? sharedItem(slip.item.id, slip.item.d)
          : panel.shownErrand && sharedItem(panel.shownErrand, panel.d);
        if (!item) return { at: 'private' };
        return { at: 'calendar', day: sharedDay(item), entry_id: Number(item.id) };
      },
      enter() {
        if (panel) return inPanel().focus({ preventScroll: true });
        const s = sections.get(first);
        focusOn(s.lane.querySelector('button:not(.past)') || s.head);
      },
      stale(row) {
        if (write && write.id === String(row.id)) return merge(row);
        say(`${personOf(row.updated_by)} changed this a moment ago. Look at it and try once more.`);
      },
      destroy() {
        stopped = true;
        endDrag?.();
        watch?.disconnect();
        for (const f of write?.files || []) f.stop?.abort();
        sizing.disconnect();
        room.disconnect();
        cancelAnimationFrame(frame);
        clearTimeout(rest);
        clearTimeout(thaw);
        clearInterval(clockTimer);
        closeSettings();
        dropToast();
        document.removeEventListener('keydown', onMiniKey, true);
        removeEventListener('blur', onWinBlur);
        document.removeEventListener('visibilitychange', resume);
        removeEventListener('beforeunload', unsaved);
      },
    };
  }
  // The board keeps Calendar data in this dialog's memory only. One edit
  // always carries the version that the Owner actually saw.
  const API = {
    list: '/api/v1/calendar',
    entries: '/api/v1/calendar/entries',
    prefs: '/api/v1/calendar/preferences',
    reminders: '/api/v1/calendar/reminders?passive=1',
    ack: id => `/api/v1/calendar/reminders/${encodeURIComponent(id)}/ack`,
  };
  const path = API.list;
  const entries = API.entries;
  const files = '/api/v1/attachments';
  const REM_PREF_PREFIX = 'lyra.cal.notify.';
  function remPref(key, fallback) {
    try {
      const v = localStorage.getItem(REM_PREF_PREFIX + key);
      return v == null ? fallback : v === '1';
    } catch {
      return fallback;
    }
  }
  function setRemPref(key, on) {
    try { localStorage.setItem(REM_PREF_PREFIX + key, on ? '1' : '0'); } catch {}
  }
  const localDay = t => dayOf(t.getFullYear(), t.getMonth(), t.getDate());
  const fromDate = value => Date.parse(value + 'T00:00:00Z') / 864e5;
  const wallHour = t => t.getHours() + t.getMinutes() / 60;
  const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const ago = at => {
    const then = new Date(at * 1000),
      mins = Math.max(0, Math.floor((Date.now() - then) / 60000)),
      back = localDay(new Date()) - localDay(then);
    if (mins < 1) return 'just now';
    if (mins < 60) return mins + ' min ago';
    if (!back || mins < 720) return Math.floor(mins / 60) + ' h ago';
    if (back === 1) return 'yesterday';
    const year = then.getFullYear();
    return `${then.getDate()} ${MONTHS[then.getMonth()].slice(0, 3)}${year === new Date().getFullYear() ? '' : ' ' + year}`;
  };
  const group = k => (k === 'p' ? 'personal' : 'lyra');
  const minutes = h => Math.round(h * 60);

  function project(row, host) {
    const common = {
      id: String(row.id),
      x: row.title,
      k: row.scope === 'personal' ? 'p' : 'l',
      lock: !!row.locked,
      row,
    };
    if (row.kind === 'birthday') return [{ ...common, d: fromDate(row.day_date) }];
    if (row.kind === 'errand') {
      // Date-only errands carry over to today. Errands with an explicit due_minute keep their own day.
      const done = row.status === 'done',
        day = fromDate(row.day_date),
        from = row.origin_day ? fromDate(row.origin_day) : day,
        d = row.due_minute != null ? day : Math.max(day, localDay(done ? new Date(row.done_at * 1000) : new Date())),
        t = date(from);
      const since = d - from < 7 ? DAYS[t.w] : t.d + ' ' + MONTHS[t.m].slice(0, 3);
      return [{ ...common, d, done, since: from < d ? 'since ' + since : '' }];
    }
    if (row.status !== 'open') return [];
    const moved = row.last_move_by && {
      by: host.person(row.last_move_by).name,
      why: row.last_move_reason,
      at: row.last_move_at,
    };
    // Split only the drawing at local midnight. The persisted entry keeps
    // its original calendar date and zone on a title or privacy edit.
    const start = new Date(row.start_at * 1000),
      finish = new Date(row.end_at * 1000);
    const firstDay = localDay(start),
      lastDay = localDay(finish),
      split = firstDay !== localDay(new Date(finish.getTime() - 1)),
      parts = [];
    for (let d = firstDay; d <= lastDay; d++) {
      const a = d === firstDay ? wallHour(start) : 0;
      const z = d === lastDay ? wallHour(finish) : 24;
      if (z > a) parts.push({ ...common, d, a, z, moved, split });
    }
    return parts;
  }

  function calendarStore(v) {
    const { host, dialog } = v;
    const days = new Map(),
      chores = new Map(),
      cakes = new Map(),
      nested = new Map(),
      holidays = new Map();
    const tables = [days, nested, chores, cakes];
    // A part stands inside its meeting. One that stayed behind when its meeting moved stands in the day by itself.
    const tableFor = row =>
      row.kind === 'birthday' ? cakes : row.kind !== 'event' ? chores : row.parent_id && !row.parent_review ? nested : days;
    let review = [],
      showCnHolidays = true;
    let read,
      saving = false,
      timer,
      revision = 0,
      fingerprint;
    const alive = () => view === v && dialog.open;
    const born = row => row.origin_day || row.day_date,
      older = (p, q) => born(p) < born(q) || (born(p) === born(q) && p.id < q.id);
    let ticking = Promise.resolve(),
      lost = false;
    function index(rows, hols) {
      tables.forEach(table => table.clear());
      holidays.clear();
      for (const h of hols || []) {
        if (h?.day_date) holidays.set(fromDate(h.day_date), h);
      }
      for (const row of rows) {
        if (row.status === 'cancelled') continue;
        const table = tableFor(row);
        for (const item of project(row, host)) {
          if (!table.has(item.d)) table.set(item.d, []);
          table.get(item.d).push(item);
        }
      }
    }
    async function load() {
      if (!alive() || saving) return;
      read?.abort();
      const request = (read = new AbortController());
      const day = localDay(new Date());
      const query = new URLSearchParams({ from: iso(day - PAST), to: iso(day + AHEAD), tz: zone() });
      try {
        const data = await host.api('GET', path + '?' + query, undefined, {}, { signal: request.signal });
        if (!alive() || request !== read || request.signal.aborted) return;
        review = data.review_parts || [];
        if (typeof data.show_cn_holidays === 'boolean') showCnHolidays = data.show_cn_holidays;
        const hols = data.holidays || [];
        const stamp = [
          data.timezone, data.today, Number(showCnHolidays),
          ...review,
          ...hols.map(h => h.day_date + ':' + h.type + ':' + (h.name_en || h.name || '')),
          ...data.entries.map(r => r.id + ':' + r.version),
        ].join(',');
        if (stamp !== fingerprint) {
          index(data.entries, hols);
          fingerprint = stamp;
          v.ui.sync();
        }
        dialog.removeAttribute('aria-busy');
        v.content.inert = false;
        if (lost) v.ui.say('');
        lost = false;
      } catch (err) {
        if (!alive() || request.signal.aborted || err.name === 'AbortError') return;
        lost = true;
        v.ui.say(v.content.inert ? 'Your calendar could not be loaded.' : 'Calendar could not refresh.', load, 'Retry');
      }
    }
    async function setShowHolidays(on) {
      const prev = showCnHolidays;
      showCnHolidays = !!on;
      v.ui.sync();
      try {
        await host.api('PATCH', API.prefs, { show_cn_holidays: showCnHolidays });
        fingerprint = null;
        return true;
      } catch (err) {
        if (!alive()) return false;
        showCnHolidays = prev;
        v.ui.sync();
        v.ui.say(err.message || 'Could not save holiday preference.');
        return false;
      }
    }
    function invalidate() {
      if (!alive() || document.hidden) return;
      clearTimeout(timer);
      timer = setTimeout(load, 100);
    }
    const every = table => [...table.values()].flat();
    function find(id, d) {
      id = String(id);
      for (const table of tables)
        for (const [day, rows] of table) {
          const item = (d == null || d === day) && rows.find(i => i.id === id);
          if (item) return item;
        }
      return null;
    }
    function drop(gone) {
      for (const table of tables)
        for (const [d, rows] of table) {
          const keep = rows.filter(i => !gone(i.row));
          if (!keep.length) table.delete(d);
          else if (keep.length !== rows.length) table.set(d, keep);
        }
    }
    function put(row) {
      const table = tableFor(row);
      for (const item of project(row, host)) {
        if (!table.has(item.d)) table.set(item.d, []);
        const rows = table.get(item.d),
          at = rows.findIndex(e => older(row, e.row)); // the server's order: no row moves under a finger
        rows.splice(at < 0 ? rows.length : at, 0, item);
      }
    }
    // Make the changed row available immediately. The next list refresh
    // applies carry-over and any concurrent edits from other clients.
    function take(saved, patch) {
      const before = find(saved.id)?.row,
        row = {
          child_count: 0,
          attachment_count: 0,
          ...before,
          ...saved,
          has_notes: !!saved.notes?.trim(),
          notes_preview: (saved.notes || '').slice(0, 120),
          ...(patch.attachment_ids ? { attachment_count: patch.attachment_ids.length } : {}),
        };
      delete row.origin_day;
      drop(r => r.id === saved.id);
      review = review.filter(id => id !== saved.id || (saved.parent_review && saved.status === 'open'));
      if (saved.status !== 'open' && saved.kind === 'event') drop(r => r.parent_id === saved.id && !r.parent_review);
      if (saved.status === 'cancelled') return;
      if (saved.kind !== 'birthday') put(row);
      else {
        // it stands in the list once for every year that is loaded
        const { m, d } = date(fromDate(saved.day_date)),
          today = localDay(new Date());
        for (let y = date(today - PAST).y; y <= date(today + AHEAD).y; y++) {
          const day = dayOf(y, m, d);
          if (date(day).m === m && day >= today - PAST && day <= today + AHEAD)
            put({ ...row, origin_day: saved.day_date, day_date: iso(day) });
        }
      }
      // The parts of a meeting go along with its start. Where only the start has changed, they keep their times.
      const by = before?.kind === 'event' && !saved.parent_id ? saved.start_at - before.start_at : 0;
      if (by && !(saved.end_at === before.end_at && saved.day_date === before.day_date)) {
        const along = new Map(every(nested).map(i => [i.id, i.row]).filter(([, r]) => r.parent_id === saved.id));
        drop(r => along.has(String(r.id)) && !r.parent_review);
        for (const r of along.values())
          put({
            ...r,
            day_date: saved.day_date,
            timezone: saved.timezone,
            start_minute: r.start_minute + saved.start_minute - before.start_minute,
            end_minute: r.end_minute + saved.start_minute - before.start_minute,
            start_at: r.start_at + by,
            end_at: r.end_at + by,
          });
      }
    }

    async function mutate(item, patch, restore = false, late = false) {
      if ((!alive() && !late) || saving) return;
      const row = item.row;
      const url = entries + (row ? '/' + row.id : '') + (restore ? '/put-back' : '');
      read?.abort();
      saving = true;
      let answered = true;
      dialog.setAttribute('aria-busy', 'true');
      try {
        const result = await host.api(
          row && !restore ? 'PATCH' : 'POST',
          url,
          row ? { ...patch, expected_version: row.version } : patch
        );
        const saved = result.entry;
        if (!alive()) return late && saved;
        revision++;
        fingerprint = null;
        take(saved, patch);
        host.changed();
        if (result.conflicts.length && !restore && (!row || 'start_minute' in patch)) {
          v.ui.say('Overlaps with ' + result.conflicts.map(c => c.title).join(', '));
        }
        return saved;
      } catch (err) {
        if (!alive() || err.name === 'AbortError') return;
        const current = err.data?.current;
        answered = !!err.status;
        if (err.status === 409 && current) {
          v.ui.stale(current);
        } else {
          v.ui.say(answered ? err.message || 'The change could not be saved.' : 'Not saved, there is no connection.');
        }
      } finally {
        saving = false;
        if (alive()) {
          dialog.removeAttribute('aria-busy');
          if (answered) invalidate();
        }
      }
    }

    // A part that stayed behind, or whose meeting is closed, becomes an entry of its own with a time outside of the meeting.
    function leaves({ row, was, full, d, a, z }) {
      if (!row?.parent_id) return false;
      if (!full) {
        const m = find(row.parent_id, d);
        return !(was.d === d && equal(was.a, a) && equal(was.z, z)) && !(m && a >= m.a - 1e-6 && z <= m.z + 1e-6);
      }
      const m = find(row.parent_id)?.row,
        time = [iso(full.d), minutes(full.a), minutes(full.z)];
      if (time.join() === [row.day_date, row.start_minute, row.end_minute].join()) return false;
      return !(m && m.timezone === row.timezone && time[0] === m.day_date && time[1] >= m.start_minute && time[2] <= m.end_minute);
    }

    // Only what has changed is sent. A birthday keeps its year, and an older errand keeps its day.
    function save(w) {
      const { row, was, full, kind } = w,
        ids = w.files.map(f => f.id),
        imp = w.importance || (w.important ? 'important' : 'normal'),
        loc = (w.location || '').trim(),
        rem = w.reminder_minutes ?? null,
        due = kind === 'errand' ? (w.due_minute ?? null) : null,
        data = {
          title: w.x,
          scope: group(w.k),
          locked: Number(w.lock),
          notes: w.notes,
          importance: imp,
          location: loc,
          reminder_minutes: rem,
        };
      if (kind === 'errand') data.due_minute = due;
      let day = iso(full ? full.d : w.d),
        time = null;
      if (kind === 'birthday' && row) {
        const { m, d } = date(w.d),
          same = dayOf(date(fromDate(born(row))).y, m, d);
        if (date(same).m === m) day = iso(same); // 29 February only exists in a leap year
      }
      if (kind === 'event')
        time = full
          ? { start_minute: minutes(full.a), end_minute: minutes(full.z) }
          : { start_minute: minutes(w.a), end_minute: minutes(w.z) };
      if (!row) {
        if (!data.notes) delete data.notes;
        if (data.importance === 'normal') delete data.importance;
        if (!data.location) delete data.location;
        if (data.reminder_minutes == null) delete data.reminder_minutes;
        if (data.due_minute == null) delete data.due_minute;
        Object.assign(data, { kind, day_date: day, timezone: w.parent ? w.parent.row.timezone : zone() }, time);
        if (w.parent) data.parent_id = w.parent.row.id;
        if (ids.length) data.attachment_ids = ids;
        return mutate({}, data);
      }
      const prev = {
        title: row.title,
        scope: row.scope,
        locked: Number(!!row.locked),
        notes: row.notes || '',
        importance: impOf(row),
        location: (row.location || '').trim(),
        reminder_minutes: row.reminder_minutes ?? null,
        due_minute: row.due_minute ?? null,
      };
      if (!('reminder_minutes' in row) && data.reminder_minutes == null) delete data.reminder_minutes;
      for (const k of Object.keys(data)) if (data[k] === prev[k]) delete data[k];
      if (w.base && ids.join() !== w.base.files) data.attachment_ids = ids;
      if (full) {
        const { day_date, start_minute, end_minute } = row;
        if (day !== day_date || time.start_minute !== start_minute || time.end_minute !== end_minute)
          Object.assign(data, { day_date: day }, time);
      } else if (was.d !== w.d || (time && !(equal(was.a, w.a) && equal(was.z, w.z)))) {
        // Where only the start changes, it is sent in the zone of the entry: the parts of a meeting keep their times.
        const own = row.start_minute + minutes(w.a) - minutes(was.a);
        if (time && row.timezone !== zone() && was.d === w.d && equal(was.z, w.z) && own >= 0 && own < row.end_minute) data.start_minute = own;
        else Object.assign(data, { day_date: day }, time && { ...time, timezone: zone() });
      }
      if (leaves(w)) data.parent_id = null;
      if (!Object.keys(data).length) return row.last_move_by ? mutate(w, { action: 'confirm' }) : row;
      return mutate(w, data);
    }

    // Pictures and plain text go in one piece. Everything else goes in parts, and after a lost connection it goes on from
    // what the server already has.
    async function upload(file, moved, signal) {
      const ext = /\.(txt|patch|bundle)$/i.exec(file.name)?.[1].toLowerCase(),
        plain = { txt: 'text/plain', patch: 'text/x-patch', bundle: 'application/x-git-bundle' }[ext],
        picture = /^image\/(png|jpeg|gif|webp)$/.test(file.type),
        ask = (method, url, body, headers = {}) => host.api(method, url, body, headers, { signal });
      if (!file.size) throw Object.assign(new Error('Empty file'), { told: `\u201c${file.name}\u201d is empty.` });
      if (plain || picture)
        try {
          const head = { 'X-Filename': encodeURIComponent(file.name), 'Content-Type': plain || file.type };
          return (await ask('POST', files, file, head)).attachment;
        } catch (err) {
          if (plain || err.status !== 413) throw err; // a very large picture goes in parts
        }
      let { upload: at } = await ask('POST', files + '/uploads', { filename: file.name, size_bytes: file.size }),
        tries = 0;
      const url = files + '/uploads/' + at.id;
      try {
        for (;;) {
          let got;
          try {
            const from = at.received_bytes,
              part = new File([file.slice(from, from + Math.min(at.part_bytes, 1048576))], 'part');
            got = await ask('PUT', url + '?offset=' + from, part, { 'Content-Type': 'application/octet-stream' });
            tries = 0;
          } catch (err) {
            if (signal.aborted || (err.status && err.status !== 409 && err.status < 500) || ++tries > 4) throw err;
            await new Promise(done => setTimeout(done, 400 * tries * tries));
            got = await ask('GET', url).catch(() => null);
          }
          if (got?.attachment) return got.attachment;
          if (got) at = got.upload;
          moved(at.received_bytes / file.size);
        }
      } catch (err) {
        if (signal.aborted) host.api('DELETE', url, undefined, {}).catch(() => {});
        throw err;
      }
    }

    return {
      load,
      invalidate,
      get loading() {
        return v.content.inert;
      },
      get saving() {
        return saving;
      },
      destroy() {
        clearTimeout(timer);
        read?.abort();
        tables.forEach(table => table.clear());
        holidays.clear();
      },
      find,
      holiday: day => holidays.get(day) || null,
      showHolidays: () => showCnHolidays,
      setShowHolidays,
      items: day => days.get(day) || [],
      inner: day => nested.get(day) || [],
      parts: (day, id) => (nested.get(day) || []).filter(i => i.row.parent_id === id).sort((p, q) => p.a - q.a || p.z - q.z),
      partsOf: id =>
        every(nested)
          .filter((i, n, all) => i.row.parent_id === id && all.findIndex(o => o.id === i.id) === n)
          .sort((p, q) => p.d - q.d || p.a - q.a),
      nested: () => [...nested.keys()],
      errands: day => chores.get(day) || [],
      birthdays: day => cakes.get(day) || [],
      review: () => review,
      detail: async id => (await host.api('GET', entries + '/' + id)).entry,
      upload,
      mutate,
      leaves,
      save,
      saveErrand(item) {
        if (!item.row) {
          const data = { title: item.x, kind: 'errand', scope: group(item.k), day_date: iso(item.d), timezone: zone() };
          return mutate(item, data);
        }
        // A second tick waits for the first one, and is sent even if the calendar is closed by then.
        const now = () => every(chores).find(e => e.id === item.id) || item;
        now().done = item.done;
        return (ticking = ticking.then(async () => {
          const saved = await mutate(now(), { action: item.done ? 'complete' : 'reopen' }, false, true);
          if (!saved) now().done = !item.done;
          return saved;
        }));
      },
      remove: item => mutate(item, { action: 'cancel' }),
      putBack: item => mutate(item, {}, true),
      message({ row }) {
        if (!host.container) closeView(); // on its own page the calendar stays; keep active reminder banners intact
        return host.jump(row.source_conversation_id, row.source_message_id);
      },
      // Undo is a compensating versioned write to exactly one entry. Never
      // put an entire old snapshot over a more recent list or retry a 409.
      snapshot: item => ({ before: item.row, revision }),
      restore({ before, revision: prior }, after) {
        if (prior + 1 !== revision) return v.ui.say('A later change has been saved.');
        const patch =
          after.status === 'cancelled'
            ? { action: 'reopen' }
            : {
                action: 'move',
                day_date: before.day_date,
                timezone: before.timezone,
                start_minute: before.start_minute,
                end_minute: before.end_minute,
              };
        return mutate({ row: after }, patch);
      },
    };
  }

  const PAST = 35,
    AHEAD = 330, // the server reads up to 366 days at once
    MOST = 8; // files in one entry, as in a message
  let view = null;
  // === Reminder Client: Atomic claim-before-display + in-app banner + generic OS notifications ===
  const REM_CH_NAME = 'lyra.calendar.reminders';
  const REM_LS_KEY = 'lyra.cal.rem.v1';
  const REM_NOTIF_KEY = 'lyra.cal.rem.notified';
  let remHost = null,
    remStack = null,
    remAbort = null,
    remCh = null,
    remRun = 0,
    remSyncRun = 0,
    remAgain = false;
  const remActive = new Map(), // delivery id -> { id, item, card, notif }
    remAcked = new Set(),
    remClaiming = new Set(),
    remNotified = new Set(),
    remLive = rec => !!rec && remActive.get(rec.id) === rec;
  function readNotified() {
    try {
      const savedNotif = JSON.parse(localStorage.getItem(REM_NOTIF_KEY) || '[]');
      if (Array.isArray(savedNotif)) for (const k of savedNotif) remNotified.add(String(k));
    } catch {}
  }
  readNotified();
  function markRemNotified(key) {
    remNotified.add(key);
    try { localStorage.setItem(REM_NOTIF_KEY, JSON.stringify([...remNotified].slice(-40))); } catch {}
  }
  function remHostFor(host) {
    if (host?.api) remHost = host;
    return remHost || view?.host || null;
  }
  function remBroadcast(msg) {
    const payload = { ...msg, at: Date.now() };
    try { remCh?.postMessage(payload); } catch {}
    try { localStorage.setItem(REM_LS_KEY, JSON.stringify(payload)); } catch {}
  }
  function handleRemSignal(msg) {
    if (!msg || !msg.id) return;
    const id = String(msg.id);
    if (msg.type === 'dismiss') {
      remAcked.add(id);
      dropRemCard(id);
    } else if (msg.type === 'notified') {
      markRemNotified(id);
    }
  }
  function ensureRemBus() {
    if (remCh) return;
    if (typeof BroadcastChannel === 'function') {
      try {
        remCh = new BroadcastChannel(REM_CH_NAME);
        remCh.onmessage = e => handleRemSignal(e.data);
      } catch { remCh = null; }
    }
  }
  addEventListener('storage', e => {
    if (e.key === 'lyra.auth.epoch' || e.key === null || e.key === 'lyra.audio.purge.v1') {
      reset();
      return;
    }
    if (e.key !== REM_LS_KEY || !e.newValue || (!remHost && !view)) return;
    try { handleRemSignal(JSON.parse(e.newValue)); } catch {}
  });
  function remMountParent() {
    return view?.dialog?.open ? view.dialog : document.body;
  }
  function ensureRemStack() {
    const parent = remMountParent();
    if (!remStack) {
      remStack = attr(el('div', 'cal-rem-stack'), { role: 'region', 'aria-label': 'Calendar reminders' });
    }
    if (remStack.parentNode !== parent) parent.append(remStack);
    return remStack;
  }
  function dropRemCard(id) {
    const rec = remActive.get(String(id));
    if (!rec) return;
    remActive.delete(String(id));
    rec.card?.remove();
    if (rec.notif) {
      try {
        rec.notif.onclick = null;
        rec.notif.close();
      } catch {}
    }
    if (remStack && !remActive.size) {
      remStack.remove();
      remStack = null;
    }
  }
  function clearReminders() {
    remRun += 1;
    remSyncRun = 0;
    remAbort?.abort();
    remAbort = null;
    remAgain = false;
    for (const id of [...remActive.keys()]) dropRemCard(id);
    remStack?.remove();
    remStack = null;
    remAcked.clear();
    remClaiming.clear();
    remNotified.clear();
    try { localStorage.removeItem(REM_NOTIF_KEY); } catch {}
    remHost = null;
    try { remCh?.close(); } catch {}
    remCh = null;
  }
  function dismissReminder(id, rec) {
    const key = String(id);
    if (rec && !remLive(rec)) return;
    remAcked.add(key);
    dropRemCard(key);
    remBroadcast({ type: 'dismiss', id: key });
  }
  function ensureRemCard(rec, host) {
    if (!remLive(rec)) return null;
    if (rec.card?.isConnected) {
      ensureRemStack();
      return rec;
    }
    const r = rec.item,
      id = rec.id,
      imp = impOf(r),
      leadMin = r.reminder_minutes != null
        ? r.reminder_minutes
        : r.occurrence_at != null && r.fire_at != null
          ? Math.max(0, Math.round((r.occurrence_at - r.fire_at) / 60))
          : null,
      occDate = r.occurrence_at != null ? new Date(r.occurrence_at * 1000) : null,
      tm = occDate
        ? `${iso(localDay(occDate))} \u00b7 ${clock(wallHour(occDate))}`
        : r.start_minute != null
          ? `${clock(r.start_minute / 60)}${r.end_minute != null ? '\u2013' + clock(r.end_minute / 60) : ''}`
          : r.due_minute != null
            ? `due ${clock(r.due_minute / 60)}`
            : r.day_date || '',
      loc = parseLocation(r.location),
      kicker = leadMin != null ? `Reminder \u00b7 ${remText(leadMin)}` : 'Calendar reminder',
      sub = [tm, loc?.display].filter(Boolean).join(' \u00b7 '),
      card = attr(
        el(
          'div',
          `cal-rem-card${imp === 'critical' ? ' is-crit' : ''}`,
          el('div', 'cal-rem-ic', icon(I.bell, 17, 1.8)),
          el(
            'div',
            'cal-rem-body',
            el('div', 'cal-rem-kicker', kicker),
            el('div', 'cal-rem-title', r.title || 'Calendar entry'),
            sub ? el('div', 'cal-rem-sub', sub) : null,
            el(
              'div',
              'cal-rem-acts',
              btn('cal-rem-open', null, () => openRemEntry(rec, host), 'Open'),
              btn('cal-rem-dismiss', null, () => dismissReminder(id, rec), 'Dismiss')
            )
          )
        ),
        { role: 'alert' }
      );
    card.dataset.reminderId = id;
    rec.card = card;
    ensureRemStack().append(card);
    return rec;
  }
  async function openRemEntry(rec, host) {
    if (!remLive(rec)) return;
    const r = rec.item;
    const h = remHost || view?.host || host || null;
    if (view?.ui.writing?.()) {
      ensureRemCard(rec, h);
      view.ui.leave(() => {
        if (remLive(rec)) openRemEntry(rec, h);
      });
      return;
    }
    if (!view && h?.open) {
      try { await h.open(); } catch {}
      if (!remLive(rec)) return;
    }
    if (!view || !r.entry_id) {
      ensureRemCard(rec, h);
      return;
    }
    const occDate = r.occurrence_at != null ? new Date(r.occurrence_at * 1000) : null;
    const day = occDate ? iso(localDay(occDate)) : r.day_date;
    if (!day) return;
    let landed = false;
    try {
      landed = !!(await view.ui.goto({ day, entry: String(r.entry_id), allowPrivate: true }));
    } catch {}
    if (!remLive(rec)) return;
    if (landed) dismissReminder(rec.id, rec);
    else ensureRemCard(rec, h);
  }
  function renderRemCard(r, host) {
    const id = String(r.id);
    if (remAcked.has(id) || remActive.has(id)) return;
    const rec = { id, item: r, card: null, notif: null };
    remActive.set(id, rec);
    if (remPref('inapp', true)) ensureRemCard(rec, host);
    const dedupKey = `${id}:${r.fire_at ?? r.occurrence_at ?? ''}`;
    readNotified();
    if (
      remPref('browser', false) &&
      !remNotified.has(dedupKey) &&
      typeof Notification !== 'undefined' &&
      Notification.permission === 'granted'
    ) {
      markRemNotified(dedupKey);
      remBroadcast({ type: 'notified', id: dedupKey });
      try {
        // Generic lock-screen-safe copy: never expose private titles/locations on OS lock screens.
        const notif = new Notification('Lyra Calendar', {
          body: 'You have an upcoming calendar reminder',
          tag: 'lyra-cal-rem-' + dedupKey,
          icon: '/static/favicon.svg',
        });
        notif.onclick = () => {
          window.focus();
          notif.close();
          if (remLive(rec)) openRemEntry(rec, host);
        };
        if (remLive(rec)) rec.notif = notif;
        else notif.close();
      } catch {}
    }
  }
  async function syncReminders(host) {
    const h = remHostFor(host);
    if (!h?.api) return;
    const canShow =
      remPref('inapp', true) ||
      (remPref('browser', false) && typeof Notification !== 'undefined' && Notification.permission === 'granted');
    if (!canShow) return;
    ensureRemBus();
    if (remSyncRun) {
      remAgain = true;
      return;
    }
    const run = (remSyncRun = ++remRun);
    try {
      // Drain full batches (up to 100 per page); claim each delivery atomically before displaying.
      for (let batch = 0; batch < 10; batch++) {
        const ctrl = (remAbort = new AbortController());
        const data = await h.api('GET', API.reminders, undefined, {}, { signal: ctrl.signal });
        if (run !== remRun || ctrl !== remAbort || ctrl.signal.aborted) return;
        const list = Array.isArray(data) ? data : data?.reminders || [];
        let claimedAny = false;
        for (const r of list) {
          if (run !== remRun || ctrl !== remAbort || ctrl.signal.aborted) return;
          if (r?.id == null) continue;
          const id = String(r.id);
          if (remAcked.has(id) || remActive.has(id) || remClaiming.has(id)) continue;
          remClaiming.add(id);
          try {
            const res = await h.api('POST', API.ack(id), {}, {}, { signal: ctrl.signal });
            if (run !== remRun || ctrl !== remAbort || ctrl.signal.aborted) return;
            if (res?.claimed) {
              claimedAny = true;
              renderRemCard(r, h);
            } else {
              remAcked.add(id);
            }
          } catch {
            if (run !== remRun || ctrl !== remAbort || ctrl.signal.aborted) return;
          }
          finally { if (run === remRun) remClaiming.delete(id); }
        }
        if (list.length < 100 || !claimedAny) break;
      }
    } catch {}
    finally {
      if (remSyncRun === run) {
        remSyncRun = 0;
        if (remAgain && remHost) {
          remAgain = false;
          syncReminders();
        }
      }
    }
  }

  function closeView() {
    if (!view) return;
    if (remStack && remActive.size) document.body.append(remStack);
    const old = view;
    view = null;
    document.removeEventListener('keydown', old.keys, true);
    old.store.destroy();
    old.ui.destroy();
    if (old.dialog.open) old.dialog.close();
    old.dialog.remove();
  }
  function reset() {
    clearReminders();
    closeView();
  }

  function open(host) {
    if (view && !view.dialog.open) closeView();
    if (view) return view.store.invalidate();
    remHost = host;
    const dialog = attr(el('dialog', 'calendar'), { 'aria-label': 'Calendar', 'aria-busy': 'true' });
    const stage = el('div');
    dialog.append(stage);
    (host.container || document.body).append(dialog);
    if (host.container) dialog.show();
    else dialog.showModal();
    if (remStack && remActive.size) dialog.append(remStack);
    const v = (view = { host, dialog });
    v.store = calendarStore(v);
    v.ui = mount(stage, v.store, host);
    v.content = stage.querySelector('.cal-body');
    v.content.inert = true;
    dialog.addEventListener('close', () => {
      if (view === v) closeView();
    });
    // the back gesture of a phone: what is not saved is asked for first
    dialog.addEventListener('cancel', e => {
      if (!v.ui.busy()) return;
      e.preventDefault();
      v.ui.leave(() => {
        if (view === v) v.dialog.close();
      });
    });
    v.keys = e => {
      const at = document.activeElement,
        out = at === dialog || at === document.body;
      if (e.key === 'Escape' && out && !composing(e) && v.ui.escape()) {
        e.preventDefault();
        e.stopPropagation();
      }
      if (!/^Arrow/.test(e.key) || v.content.inert || !out) return;
      e.preventDefault();
      v.ui.enter();
    };
    document.addEventListener('keydown', v.keys, true);
    syncReminders(host);
    return v.store.load();
  }

  window.LyraCalendar = {
    open,
    goto: target => view?.ui.goto(target),
    span: n => view?.ui.setView(n, true),
    sidebar: open => view?.ui.sidebar(open),
    page: () => view?.ui.page(),
    onReminder: (_ev, host) => syncReminders(host || _ev),
    syncReminders,
    reset,
    invalidate(prefs) {
      view?.store.invalidate();
      if (prefs) view?.ui.refreshSlip?.();
    },
  };
})();
