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
  };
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
        e => opts.shortcuts(e.currentTarget),
        icon('M4 7h5M13 7h7M4 17h10M18 17h2M13 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0', 18)
      );
      control.dataset.cal = 'shortcuts';
      return control;
    };
    const exit = btn('cal-exit', 'Close calendar', () => reset(), icon(I.x, 19));
    exit.dataset.cal = 'close';
    let first = T,
      lo = 8,
      span = 15,
      write = null,
      slip = null,
      panel = null,
      toast = null,
      railDay = T,
      mm = null,
      thaw = 0;

    // === 2. The page ===
    const title = el('h1'),
      month = btn(
        'cal-month',
        null,
        () => (hasRail() ? null : panel && panel.kind === 'month' ? closePanel() : openPanel('month')),
        title,
        icon(I.down, 15, 2)
      );
    const seg = el(
      'div',
      'cal-seg',
      [3, 7].map(n => {
        const b = btn('', null, () => setView(n), `${n} days`);
        b.dataset.n = n;
        return attr(b, { role: 'radio' });
      })
    );
    attr(seg, { role: 'radiogroup', 'aria-label': 'Days on the screen' });
    const bar = el(
      'header',
      'cal-bar',
      month,
      el(
        'span',
        'cal-step',
        btn('', 'Earlier', () => go(first - count(), true), icon(I.left, 18)),
        btn('td', null, () => go(T, true), 'Today'),
        btn('', 'Later', () => go(first + count(), true), icon(I.right, 18))
      ),
      el('span', 'cal-grow', preferences()),
      seg,
      btn('cal-new', 'Write', () => writeNext(), icon(I.plus, 18, 2)),
      exit
    );
    const corner = el('div', 'cal-corner'),
      hours = el('div', 'cal-hours'),
      grid = el('div', 'cal-grid', el('div', 'cal-axis', corner, hours)),
      rail = el('aside', 'cal-rail');
    const page = el('div', 'cal-page', bar, el('div', 'cal-body', grid, rail));
    page.dataset.view = opts.view === 7 ? 7 : 3;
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
    const near = d =>
      Math.abs(d - T) < 2 ? rel(d) : `${DAYS[date(d).w].slice(0, 3)} ${date(d).d} ${MONTHS[date(d).m].slice(0, 3)}`;
    const when = (d, a, z) => `${near(d)}, ${clock(a)}\u2013${clock(z)}`;

    // === 3. One day ===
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
    function paint(d) {
      const s = sections.get(d);
      if (!s) return;
      const items = store.items(d).filter(i => !(write && write.id === i.id && write.was.d === d)),
        left = store.errands(d).filter(e => !e.done).length,
        { d: n, m, w } = date(d),
        short = compact(),
        kids = [];
      s.classList.toggle('is-today', d === T);
      s.classList.toggle('is-past', d < T);
      s.head.replaceChildren(
        el('b', '', short && d !== T ? DAYS[w].slice(0, 3) : rel(d)),
        el(
          'span',
          'dt',
          short ? String(n) : Math.abs(d - T) < 2 ? `${DAYS[w].slice(0, 3)} ${n}` : `${n} ${MONTHS[m].slice(0, 3)}`
        ),
        ...(left ? [el('span', 'er', icon(I.box, 13, 2), String(left))] : [])
      );
      attr(s.head, {
        'aria-label': `${DAYS[w]} ${n} ${MONTHS[m]}. ${left ? `${left} errand${left > 1 ? 's' : ''}` : 'No errands'}`,
      });
      for (const [i, c, of] of share(items)) {
        const b = btn(
          `cal-b ${i.k}${of > 1 ? ' split' : ''}${d < T || (d === T && i.z <= now.h) ? ' past' : ''}`,
          null,
          null,
          el(
            'span',
            'in',
            el('span', 't', el('span', '', clock(i.a)), el('span', 'to', '\u2013'), el('span', 'e', clock(i.z))),
            el('span', 'x', i.x),
            i.moved
              ? el('span', 'by', opts.person(i.row.last_move_by).avatar)
              : i.lock !== (i.k === 'p')
                ? el('span', 'lk', icon(i.lock ? I.lock : I.open, 11, 2.4))
                : null
          )
        );
        attr(b, {
          'aria-label': `${clock(i.a)} to ${clock(i.z)}, ${i.x}${i.moved ? `, moved by ${i.moved.by}` : ''}`,
        });
        b.dataset.id = i.id;
        b.dataset.a = i.a;
        b.style.cssText = `--a:${i.a};--z:${i.z};--i:${c};--of:${of}`;
        kids.push([i.a, b]);
        if (i.moved) {
          const f = b.querySelector('.by');
          b.append(f);
        } // outside the clipped part: the dot may stand on the edge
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
    }
    const each = fn => {
      for (let d = FROM; d <= TO; d++) fn(d);
    };
    function build() {
      for (const s of sections.values()) s.remove();
      sections.clear();
      grid.append(...Array.from({ length: TO - FROM + 1 }, (_, i) => section(FROM + i)));
      each(paint);
      roving();
    }
    function refresh() {
      // Preserve an in-progress errand and the active control while SSE updates
      // the list. A timed draft owns its original row, even across refreshes.
      const active = document.activeElement;
      const dayActive = active?.closest('.cal-day')?.dataset.d;
      const dayFocus = dayActive && { id: active.dataset.id, a: active.dataset.a };
      const oldSlip = slip && { id: slip.b.dataset.id, day: slip.b.closest('.cal-day')?.dataset.d };
      const holder = panel?.kind === 'errands' ? panel.n : rail;
      const add = holder.querySelector('.cal-list .add');
      const inList = active?.closest('.cal-list') && holder.contains(active);
      const id = inList && active.closest('[data-id]')?.dataset.id;
      const focused = inList && add?.contains(active);
      const caret = focused && active.tagName === 'INPUT' && [active.selectionStart, active.selectionEnd];
      closeSlip();
      each(paint);
      settle();
      paintRail();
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
      if (oldSlip && !write && !panel) {
        const block = blockFor(oldSlip.id, Number(oldSlip.day));
        if (block) openSlip(block);
      }
      if (dayFocus && !write) {
        const s = sections.get(Number(dayActive));
        const b = dayFocus.id && blockFor(dayFocus.id, Number(dayActive));
        const gap = dayFocus.a && s?.lane.querySelector('[data-a="' + CSS.escape(dayFocus.a) + '"]');
        if (s) focusOn(b || gap || s.head);
      }
    }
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
    function go(d, smooth) {
      d = clamp(d, FROM, TO - count() + 1);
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
    function setView(n) {
      const keep = first;
      page.dataset.view = n;
      if (opts.onView) opts.onView(n);
      marks();
      each(paint);
      go(keep);
    }
    function marks() {
      for (const b of seg.children) attr(b, { 'aria-checked': String(b.dataset.n === page.dataset.view) });
    }
    function seen() {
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
      if (write) {
        a = Math.min(a, Math.floor(write.a));
        z = Math.max(z, Math.ceil(write.z));
      }
      if (a !== lo || z - a !== span) {
        lo = a;
        span = z - a;
        grid.style.setProperty('--h0', lo);
        grid.style.setProperty('--hn', span);
        for (let d = first - 7; d < first + 14; d++) paint(d);
        seen();
      }
      if (hasRail() || (panel && panel.kind === 'month')) paintMonth();
    }
    let frame = 0,
      rest = 0;
    grid.addEventListener(
      'scroll',
      () => {
        closeSlip();
        hint();
        if (!frame)
          frame = requestAnimationFrame(() => {
            frame = 0;
            const was = first;
            seen();
            if (was !== first) roving();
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
        each(paint);
        paintRail();
        go(keep);
        if (slip) closeSlip();
      }
      if (write) along();
      else melt();
    });
    sizing.observe(host);
    function tick() {
      if (stopped) return;
      const n = read();
      if (n.d !== T) {
        if (write) return;
        now = n;
        T = n.d;
        FROM = T - PAST;
        TO = T + AHEAD;
        first = T;
        railDay = T;
        mm = null;
        closeSlip();
        closePanel();
        build();
        go(T);
        paintRail();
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
    let draft = null,
      form = null,
      name = null,
      whenB = null,
      freeze = 0;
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
    function startWrite(w) {
      if (store.saving || store.loading) return;
      closeSlip();
      closePanel();
      dropToast();
      if (write) endWrite(true);
      write = { k: 'p', x: '', ...w };
      const old = !!write.id;
      // A local midnight can cut an event in two. Edit that event as a
      // whole in its source zone, never submit one drawing as its duration.
      if (write.split) {
        const r = write.row;
        write.full = { d: fromDate(r.day_date), a: r.start_minute / 60, z: r.end_minute / 60 };
      }
      if (!wide()) {
        freeze = grid.clientHeight;
        page.style.setProperty('--day-h', freeze + 'px');
      } // the keyboard takes room away: the hours keep their size
      name = el('input', 'name');
      attr(name, {
        placeholder: 'What is it?',
        'aria-label': 'What is it?',
        autocomplete: 'off',
        enterkeyhint: 'done',
        maxlength: 160,
      });
      name.value = write.x;
      const save = btn('cal-save', null, () => commit(), 'Save');
      save.disabled = !write.x;
      name.oninput = () => {
        write.x = name.value;
        save.disabled = !name.value.trim();
        place();
      };
      whenB = btn('cal-when num', null, () => exact());
      form = el(
        'div',
        'cal-write',
        el(
          'div',
          'w1',
          btn('ic', 'Close', () => endWrite(), icon(I.x, 20)),
          name,
          old
            ? btn(
                'ic',
                'Delete',
                () => {
                  const i = write;
                  act(i, `Deleted \u201c${i.x}\u201d`, () => store.remove(i));
                },
                icon(I.bin, 19, 1.6)
              )
            : null,
          save
        ),
        el(
          'div',
          'w2',
          whenB,
          who(write.k, k => {
            write.k = k;
          })
        )
      );
      attr(form, { role: 'dialog', 'aria-label': old ? 'Change' : 'New entry' });
      if (write.full) form.append(el('div', 'cal-zone', 'Full event · ' + write.row.timezone));
      form.onkeydown = e => {
        if (composing(e) || store.saving) return;
        if (e.key === 'Enter' && e.target.tagName === 'INPUT') {
          e.preventDefault();
          commit();
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          endWrite();
          return;
        }
        if (e.target !== name) {
          if (e.target.tagName === 'BUTTON')
            walk(e, form.querySelectorAll('.w1 > :not(:disabled)'), form.querySelectorAll('.w2 button'));
          return;
        }
        if (e.key === 'ArrowRight' && name.selectionStart === name.value.length && !e.shiftKey) {
          e.preventDefault();
          (name.nextElementSibling.disabled ? whenB || name : name.nextElementSibling).focus();
          return;
        }
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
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
      };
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
      page.append(form);
      if (old) paint(write.d);
      place();
      settle();
      along();
      name.focus({ preventScroll: true });
      name.setSelectionRange(name.value.length, name.value.length);
    }
    function place() {
      draft.style.cssText = `--col:${write.d - FROM};--a:${write.a};--z:${write.z}`;
      draft.querySelector('.a').textContent = clock(write.a);
      draft.querySelector('.e').textContent = clock(write.z);
      draft.querySelector('.x').textContent = write.x;
      const time = write.full || write;
      if (whenB) whenB.replaceChildren(el('span', '', when(time.d, time.a, time.z)));
    }
    // keep the draft in view, with room under it to pull its end down
    function show() {
      if (!draft) return;
      const top = draft.offsetTop,
        h = draft.offsetHeight,
        headH = corner.offsetHeight,
        view = grid.clientHeight,
        room = 14 + clamp(view - headH - h - 28, 0, 1.5 * hourPx());
      if (top + h + room > grid.scrollTop + view) grid.scrollTop = top + h + room - view;
      if (top - 14 < grid.scrollTop + headH) grid.scrollTop = Math.max(0, top - 14 - headH);
    }
    const along = () => {
      place();
      show();
      if (wide()) beside(form, draft);
    }; // the draft has moved: the card goes with it
    // the exact minute: the phone's own wheels, the computer's own fields
    function exact() {
      const time = write.full || write;
      const f = (type, value, label) => {
          const n = el('input');
          n.type = type;
          n.value = value;
          if (type === 'time') n.step = 60;
          return attr(n, { 'aria-label': label });
        },
        d = f('date', iso(time.d), 'Day'),
        a = f('time', clock(time.a), 'From'),
        z = f('time', clock(time.z % 24), 'To'),
        from = write.id ? FROM : T,
        num = n => {
          const [h, m] = n.value.split(':');
          return +h + m / 60;
        };
      const use = e => {
        if (!d.value || !a.value || !z.value) return;
        const len = time.z - time.a,
          [y, m, n] = d.value.split('-');
        const day = dayOf(+y, m - 1, +n);
        time.d = clamp(day, from, TO);
        if (time.d !== day) {
          d.value = iso(time.d);
          say(
            day < from
              ? `The first day you can choose is ${near(from)}.`
              : `The last day you can choose is ${near(TO)} ${date(TO).y}.`
          );
        }
        time.a = num(a);
        time.z = e.target === a ? Math.min(24, time.a + len) : num(z) || 24;
        if (time.z <= time.a) time.z = Math.min(24, time.a + 0.25);
        if (e.target === a) z.value = clock(time.z % 24);
        if (write.full) return;
        if (time.d < first || time.d >= first + count()) go(time.d);
        settle();
        along();
      };
      d.min = iso(from);
      d.max = iso(TO);
      for (const n of [d, a, z]) n.onchange = use;
      form.querySelector('.w2').replaceChildren(el('span', 'cal-exact num', d, a, '\u2013', z));
      whenB = null;
      a.focus({ preventScroll: true });
    }
    // the free time under a tap: the draft goes there and keeps its length
    function moveTo(g, y) {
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
          { a, z, d } = write,
          x0 = e.clientX,
          y0 = e.clientY,
          s0 = grid.scrollTop,
          box = n.getBoundingClientRect();
        let on = false,
          last = e,
          loop = 0;
        const follow = () => {
          const by = quarter((last.clientY - y0 + grid.scrollTop - s0) / px);
          if (kind === 'dn') write.z = clamp(z + by, a + 0.25, lo + span);
          else if (kind === 'up') write.a = clamp(a + by, lo, z - 0.25);
          else {
            write.a = clamp(a + by, lo, lo + span - (z - a));
            write.z = write.a + (z - a);
            write.d = clamp(d + Math.round((last.clientX - x0) / w), Math.max(T, first), first + count() - 1);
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
            was = grid.scrollTop;
          if (by) {
            grid.scrollTop += by;
            if (grid.scrollTop !== was) follow();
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
    async function commit() {
      if (!write || store.saving) return;
      const x = write.x.trim();
      if (!x) return;
      const i = { ...write, x, lock: write.k === 'p' };
      if (i.id && i.k === write.was.k) i.lock = write.was.lock;
      const editing = write;
      form.setAttribute('aria-busy', 'true');
      name.readOnly = true;
      const saved = await store.save(i);
      if (stopped || editing !== write) return;
      name.readOnly = false;
      form.removeAttribute('aria-busy');
      if (!saved) return;
      endWrite(true);
      refresh();
      melt();
      back(blockFor(saved.id, i.d));
    }
    function endWrite(quiet) {
      if (!write) return;
      endDrag?.();
      const w = write;
      write = null;
      form.remove();
      draft.remove();
      form = draft = name = whenB = null;
      if (w.was) paint(w.was.d);
      clearTimeout(thaw);
      thaw = setTimeout(() => melt(true), 700);
      if (!quiet) {
        settle();
        melt();
      }
    }
    function melt(now2) {
      if (!freeze || write) return;
      if (now2 || grid.clientHeight >= freeze - 1) {
        freeze = 0;
        page.style.removeProperty('--day-h');
        grid.scrollTop = 0;
        settle();
      }
    }
    function writeNext() {
      let d = T >= first && T < first + count() ? T : Math.max(T, first),
        from = d === T ? now.h : 9;
      for (let n = 0; n < 7; n++, d++, from = 9)
        for (const [a, z] of gaps(store.items(d), d)) {
          const s = Math.max(Math.ceil(a * 4 - 1e-6) / 4, Math.ceil(from * 2) / 2);
          if (z - s >= 1) {
            if (d >= first + count()) go(d);
            startWrite({ d, a: s, z: s + 1 });
            return;
          }
        }
    }

    // === 6. The slip of one entry ===
    function openSlip(b) {
      if (!b) return;
      const d = +b.closest('.cal-day').dataset.d,
        i = store.items(d).find(o => o.id === b.dataset.id);
      closeSlip();
      closePanel();
      if (!i) return;
      b.classList.add('sel');
      const m = i.moved;
      const from =
        m &&
        (m.d !== i.d ? near(m.d) + ', ' : '') +
          clock(m.a) +
          (i.row.last_move_from_timezone !== zone() ? ' ' + i.row.last_move_from_timezone : '');
      const linked = i.row.source_conversation_id || i.row.source_message_id;
      const jump = linked && btn('', null, () => store.message(i), opts.container ? 'Return to Lyra' : 'See the message');
      async function toggle() {
        const saved = await store.save({ ...i, lock: !i.lock });
        if (stopped || !saved) return;
        const reopen = slip?.b === b;
        closeSlip();
        paint(d);
        if (reopen) openSlip(blockFor(saved.id, d));
      }
      const n = el(
        'div',
        'cal-slip',
        el('h3', '', i.x),
        el('p', 'when', when(d, i.a, i.z)),
        btn('edit', 'Change', () => startWrite({ ...i, was: i }), icon(I.pen, 17, 1.7)),
        m
          ? [
              el(
                'p',
                'by2',
                el('b', '', m.by + ' moved this from ' + from),
                attr(el('span', '', movedAgo(m.at)), { title: new Date(m.at * 1000).toLocaleString() })
              ),
              el('p', '', m.why),
              el(
                'div',
                'acts',
                btn(
                  'back',
                  null,
                  () => act(i, 'Back at ' + from + '. ' + m.by + ' gets a note.', () => store.putBack(i), m.d),
                  'Put back'
                ),
                jump
              ),
            ]
          : i.by
            ? el('p', '', 'Written by ' + i.by)
            : null,
        m
          ? null
          : el(
              'div',
              'lock',
              icon(i.lock ? I.lock : I.open, 14, 2),
              i.lock ? 'Senators see only \u201cBusy\u201d' : 'Senators can read this',
              btn('', null, toggle, i.lock ? 'Unlock' : 'Lock')
            )
      );
      n.addEventListener('keydown', e => walk(e, n.querySelectorAll('button')));
      attr(n, { role: 'dialog', 'aria-label': i.x });
      page.append(n);
      beside(n, b);
      slip = { n, b };
    }
    function closeSlip() {
      if (!slip) return false;
      const { n, b } = slip;
      slip = null;
      const had = n.contains(document.activeElement);
      n.remove();
      b.classList.remove('sel');
      if (had) back(b);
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

    // === 7. Errands and month ===
    const openErrands = (d, key) => {
      if (write) return;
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
      if (panel) openPanel('errands', d, true);
      paintRail();
      const n = (panel ? panel.n : rail).querySelector(sel);
      if (n) n.focus({ preventScroll: true });
    }
    function errandsOf(d, closer) {
      const list = el(
        'ul',
        'cal-list',
        store.errands(d).map(e => {
          const n = btn(
            'er1',
            null,
            async () => {
              const turn = store.saveErrand({ ...e, done: !e.done });
              relist(d, `[data-id="${CSS.escape(e.id)}"]`); // the tick is there at once
              if (!(await turn) && !stopped) refresh();
            },
            el('span', 'bx', icon(I.tick, 13, 3)),
            el('span', 'tx', e.x, e.since ? el('small', '', e.since) : null)
          );
          n.dataset.id = e.id;
          return el('li', e.k, attr(n, { role: 'checkbox', 'aria-checked': String(!!e.done) }));
        })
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
          el('h2', '', Math.abs(d - T) < 2 ? `Errands ${rel(d).toLowerCase()}` : `Errands, ${near(d)}`),
          closer
        ),
        list,
      ];
    }
    function monthOf(closer) {
      if (!mm) {
        const t = date(first);
        mm = { y: t.y, m: t.m };
      }
      const { y, m } = mm,
        a = dayOf(y, m, 1),
        len = dayOf(y, m + 1, 1) - a,
        lead = (date(a).w + 6) % 7,
        g = el(
          'div',
          'cal-mm',
          ['M', 'T', 'W', 'T', 'F', 'S', 'S'].map(x => el('span', 'w', x)),
          Array.from({ length: lead }, () => el('span'))
        );
      for (let i = 0; i < len; i++) {
        const d = a + i,
          vis = d >= first && d < first + count(),
          b = btn(
            `${d === T ? 'td' : d < T ? 'pa' : ''}${vis ? ' vis' : ''}${vis && d === first ? ' s' : ''}${vis && d === first + count() - 1 ? ' e' : ''}`,
            `${i + 1} ${MONTHS[m]}`,
            () => {
              closePanel();
              go(d, true);
            },
            el('span', '', String(i + 1))
          );
        b.disabled = d < FROM || d > TO;
        g.append(b);
      }
      const step = n => () => {
        const t = date(dayOf(y, m + n, 1));
        mm = { y: t.y, m: t.m, held: true };
        if (panel) openPanel('month', null, true);
        paintRail();
      };
      return [
        el(
          'div',
          'cal-ph',
          el('h2', '', `${MONTHS[m]}${closer || y !== date(T).y ? ` ${y}` : ''}`),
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
        g,
      ];
    }
    function openPanel(kind, d, again) {
      if (write) return;
      if (!again) {
        closePanel();
        closeSlip();
        if (kind === 'month') mm = null;
      }
      const x = btn('x', 'Close', () => closePanel(), icon(I.x, 19)),
        n = el('div', 'cal-panel', kind === 'month' ? monthOf(x) : errandsOf(d, x));
      attr(n, { role: 'dialog', 'aria-label': kind === 'month' ? 'Month' : 'Errands' });
      n.addEventListener('keydown', lines);
      if (kind === 'month' && !wide()) {
        const options = preferences();
        options.append('Calendar shortcuts');
        n.append(options);
      }
      if (again && panel) {
        n.style.animation = 'none';
        panel.n.replaceWith(n);
        panel.n = n;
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
      rail.replaceChildren(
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
        ...monthOf()
      );
    }
    function paintMonth() {
      if (mm && mm.held) {
        mm.held = false;
      } else mm = null;
      if (panel && panel.kind === 'month') openPanel('month', null, true);
      else if (rail.childNodes.length) {
        const old = rail.querySelector('.cal-mm'),
          [h, g] = monthOf();
        if (old) {
          old.previousElementSibling.replaceWith(h);
          old.replaceWith(g);
        }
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
    function say(text, undo, label = 'Undo') {
      dropToast();
      if (!text) return;
      const n = attr(
        el(
          'div',
          'cal-toast',
          el('span', '', text),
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
      if (label === 'Review latest') n.querySelector('button').dataset.cal = 'latest';
      page.append(n);
      toast = { n, t: label === 'Retry' ? 0 : setTimeout(dropToast, undo ? 7000 : 5000) };
    }
    async function act(item, text, run, day) {
      const before = store.snapshot(item);
      const saved = await run();
      if (stopped || !saved) return;
      if (write && write.id === item.id) endWrite();
      closeSlip();
      refresh();
      if (day != null && (day < first || day >= first + count())) go(day, true);
      say(text, async () => {
        if ((await store.restore(before, saved)) && !stopped) refresh();
      });
    }

    // === 9. Hands and keys ===
    grid.addEventListener('mousedown', e => {
      if (write && !e.target.closest('input')) e.preventDefault();
    }); // the keyboard of the phone stays open
    grid.addEventListener('click', e => {
      const b = e.target.closest('.cal-b'),
        g = e.target.closest('.cal-gap');
      if (write) {
        if (g) moveTo(g, e.detail ? e.clientY : null);
        else if (b && !write.x.trim()) {
          endWrite();
          openSlip(grid.querySelector(`[data-id="${CSS.escape(b.dataset.id)}"]`));
        }
        return;
      }
      if (b) {
        const same = slip && slip.b === b;
        if (same) closeSlip();
        else {
          openSlip(b);
          if (!e.detail) slip.n.querySelector('button').focus();
        }
        return;
      }
      if (closeSlip() || !g) return;
      const [a, z] = slot(g, e.detail ? e.clientY : null);
      hint();
      startWrite({ d: +g.closest('.cal-day').dataset.d, a, z });
    });
    page.addEventListener('click', e => {
      if (slip && !e.target.closest('.cal-slip, .cal-grid')) closeSlip();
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
        gap0 = touch.size === 2 && !wide() && !write ? dist() : 0;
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
    function walk(e, ...rows) {
      const step = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[e.key];
      if (!step) return false;
      rows = rows.map(r => [...r].filter(n => n.getClientRects().length));
      const y = rows.findIndex(r => r.includes(e.target));
      if (y < 0) return false;
      e.preventDefault();
      const x = rows[y].indexOf(e.target),
        row = rows[y + step[0]],
        mid = n => {
          const r = n.getBoundingClientRect();
          return r.left + r.width / 2;
        },
        to = step[1]
          ? rows[y][x + step[1]]
          : row && row.length
            ? row.reduce((p, q) => (Math.abs(mid(q) - mid(e.target)) < Math.abs(mid(p) - mid(e.target)) ? q : p))
            : null;
      if (to) to.focus();
      return !!to;
    }
    bar.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        roving();
        const n = grid.querySelector('[tabindex="0"]');
        if (n) n.focus({ preventScroll: true });
      } else walk(e, bar.querySelectorAll('button'));
    });
    // in a list or a month: up and down line by line, Escape goes back to the day
    const lines = e => {
      const p = e.currentTarget;
      if (composing(e)) return;
      if (e.target.tagName === 'INPUT' && !/ArrowUp|ArrowDown/.test(e.key)) return;
      const cells = [...p.querySelectorAll('.cal-mm button:not(:disabled)')],
        rows = [...p.querySelectorAll('.cal-ph')].map(h => [...h.querySelectorAll('button')]);
      const list = [...p.querySelectorAll('.er1, .add input')].map(n => [n]);
      const weeks = [];
      for (const c of cells) {
        const t = c.offsetTop,
          w = weeks[weeks.length - 1];
        if (w && w.t === t) w.push(c);
        else {
          const r = [c];
          r.t = t;
          weeks.push(r);
        }
      }
      walk(
        e,
        ...(list.length ? [rows[0] || [], ...list, ...rows.slice(1), ...weeks] : [...rows, ...weeks]).filter(
          r => r.length
        ),
        p.querySelectorAll('.cal-prefs')
      );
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
      closeSlip();
      const s = n.closest('.cal-day'),
        d = +s.dataset.d;
      if (!move) {
        const all = [s.head, ...s.lane.querySelectorAll('button')],
          to = all[all.indexOf(n) + (e.key === 'ArrowDown' ? 1 : -1)];
        if (to) focusOn(to);
        else if (e.key === 'ArrowUp') month.focus();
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
      if (closeSlip() || closePanel()) {
        e.preventDefault();
        e.stopPropagation();
      } else if (rail.contains(e.target)) {
        e.preventDefault();
        focusOn(sections.get(railDay).head);
      }
    });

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
      }
    };
    document.addEventListener('visibilitychange', resume);
    return {
      say,
      sync: refresh,
      enter() {
        const s = sections.get(first);
        focusOn(s.lane.querySelector('button:not(.past)') || s.head);
      },
      stale(row) {
        const old = write;
        if (old && old.id === String(row.id)) {
          say(
            'Changed elsewhere. Your draft is still here.',
            () => {
              if (write !== old) return;
              endWrite();
              const updated = store.items(old.d).find(i => i.id === old.id && i.row.version >= row.version);
              const current = updated || project(row, opts)[0];
              if (current) {
                if (current.d < first || current.d >= first + count()) go(current.d);
                startWrite({ ...current, was: current });
              } else say('This event is no longer open.');
            },
            'Review latest'
          );
        } else say('Changed elsewhere. Review the latest entry and try again.');
      },
      destroy() {
        stopped = true;
        endDrag?.();
        sizing.disconnect();
        cancelAnimationFrame(frame);
        clearTimeout(rest);
        clearTimeout(thaw);
        clearInterval(clockTimer);
        dropToast();
        document.removeEventListener('visibilitychange', resume);
      },
    };
  }
  // The board keeps Calendar data in this dialog's memory only. One edit
  // always carries the version that the Owner actually saw.
  const path = '/api/v1/calendar';
  const entries = path + '/entries';
  const localDay = t => dayOf(t.getFullYear(), t.getMonth(), t.getDate());
  const fromDate = value => Date.parse(value + 'T00:00:00Z') / 864e5;
  const wallHour = t => t.getHours() + t.getMinutes() / 60;
  const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const movedAgo = at => {
    const mins = Math.max(0, Math.floor((Date.now() - at * 1000) / 60000));
    if (mins < 1) return 'Just now';
    if (mins < 60) return mins + ' min ago';
    if (mins < 1440) return Math.floor(mins / 60) + ' h ago';
    return new Date(at * 1000).toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    });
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
    if (row.kind === 'errand') {
      // An older errand stands in today's list, as the server has it. Ticked today
      // it stays there, so that a slip of the finger can be taken back.
      const done = row.status === 'done',
        day = fromDate(row.day_date),
        from = row.origin_day ? fromDate(row.origin_day) : day,
        d = Math.max(day, localDay(done ? new Date(row.done_at * 1000) : new Date())),
        t = date(from);
      const since = d - from < 7 ? DAYS[t.w] : t.d + ' ' + MONTHS[t.m].slice(0, 3);
      return [{ ...common, d, done, since: from < d ? 'since ' + since : '' }];
    }
    if (row.status !== 'open') return [];
    const by = row.created_by === host.ownerId ? '' : host.person(row.created_by).name;
    const moved = row.last_move_by && {
      by: host.person(row.last_move_by).name,
      d: fromDate(row.last_move_from_day),
      a: row.last_move_from_start / 60,
      z: row.last_move_from_end / 60,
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
      if (z > a) parts.push({ ...common, d, a, z, by, moved, split });
    }
    return parts;
  }

  function calendarStore(v) {
    const { host, dialog } = v;
    const days = new Map(),
      chores = new Map();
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
    function index(rows) {
      days.clear();
      chores.clear();
      for (const row of rows) {
        if (row.status === 'cancelled') continue;
        const table = row.kind === 'event' ? days : chores;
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
        const stamp = [data.timezone, data.today, ...data.entries.map(r => r.id + ':' + r.version)].join(',');
        if (stamp !== fingerprint) {
          index(data.entries);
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
    function invalidate() {
      if (!alive() || document.hidden) return;
      clearTimeout(timer);
      timer = setTimeout(load, 100);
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
        // Make the changed row available immediately. The next list refresh
        // applies carry-over and any concurrent edits from other clients.
        for (const table of [days, chores]) {
          for (const [d, rows] of table) {
            const keep = rows.filter(e => e.row.id !== saved.id);
            if (!keep.length) table.delete(d);
            else if (keep.length !== rows.length) table.set(d, keep);
          }
        }
        if (saved.status !== 'cancelled') {
          const table = saved.kind === 'event' ? days : chores;
          for (const entry of project(saved, host)) {
            if (!table.has(entry.d)) table.set(entry.d, []);
            const rows = table.get(entry.d),
              at = rows.findIndex(e => older(saved, e.row)); // the server's order: no row moves under a finger
            rows.splice(at < 0 ? rows.length : at, 0, entry);
          }
        }
        host.changed();
        if (result.conflicts.length && !restore) {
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

    function save(item) {
      const { row, was, x, k, lock, d, a, z } = item;
      const data = { title: x, scope: group(k), locked: Number(lock) };
      if (item.full) {
        const full = item.full;
        if (
          iso(full.d) !== row.day_date ||
          minutes(full.a) !== row.start_minute ||
          minutes(full.z) !== row.end_minute
        ) {
          Object.assign(data, { day_date: iso(full.d), start_minute: minutes(full.a), end_minute: minutes(full.z) });
        }
      } else if (!row || (was && (was.d !== d || was.a !== a || was.z !== z))) {
        Object.assign(data, { day_date: iso(d), start_minute: minutes(a), end_minute: minutes(z), timezone: zone() });
      }
      if (!row) data.kind = 'event';
      if (row && Object.keys(data).every(key => data[key] === row[key])) {
        if (row.last_move_by && was) return mutate(item, { action: 'confirm' });
        return row;
      }
      return mutate(item, data);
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
        days.clear();
        chores.clear();
      },
      items: day => days.get(day) || [],
      errands: day => chores.get(day) || [],
      save,
      saveErrand(item) {
        if (!item.row) {
          const data = { title: item.x, kind: 'errand', scope: group(item.k), day_date: iso(item.d), timezone: zone() };
          return mutate(item, data);
        }
        // A second tick waits for the first one, and is sent even if the calendar is closed by then.
        const now = () => [...chores.values()].flat().find(e => e.id === item.id) || item;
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
        if (!host.container) reset(); // on its own page the calendar stays: Lyra may open in another window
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
    AHEAD = 330; // the server reads up to 366 days at once
  let view = null;
  function reset() {
    if (!view) return;
    const old = view;
    view = null;
    document.removeEventListener('keydown', old.keys);
    old.store.destroy();
    old.ui.destroy();
    old.dialog.close();
    old.dialog.remove();
  }

  function open(host) {
    if (view && !view.dialog.open) reset();
    if (view) return view.store.invalidate();
    const dialog = attr(el('dialog', 'calendar'), { 'aria-label': 'Calendar', 'aria-busy': 'true' });
    const stage = el('div');
    dialog.append(stage);
    (host.container || document.body).append(dialog);
    if (host.container) dialog.show();
    else dialog.showModal();
    const v = (view = { host, dialog });
    v.store = calendarStore(v);
    v.ui = mount(stage, v.store, host);
    v.content = stage.querySelector('.cal-body');
    v.content.inert = true;
    dialog.addEventListener('close', () => {
      if (view === v) reset();
    });
    v.keys = e => {
      const at = document.activeElement;
      if (!/^Arrow/.test(e.key) || v.content.inert || (at !== dialog && at !== document.body)) return;
      e.preventDefault();
      v.ui.enter();
    };
    document.addEventListener('keydown', v.keys);
    v.store.load();
  }

  window.LyraCalendar = {
    open,
    reset,
    invalidate() {
      view?.store.invalidate();
    },
  };
})();
