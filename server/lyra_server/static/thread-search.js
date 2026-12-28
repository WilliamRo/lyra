// Lyra thread-search.js: in-thread "Search chat" bar under the thread header (#thread-search).
// Lazy since Task #500: app.js opens and focuses #ts-input immediately, then hands typing and results here.
(function (root) {
  'use strict';

  function scheduleThreadSearch() {
    const t = S.ts;
    clearTimeout(t.timer);
    t.timer = setTimeout(runThreadSearch, 180);
  }

  async function runThreadSearch() {
    const t = S.ts;
    const q = $('ts-input').value.trim();
    const seq = ++t.seq;
    if (t.abort) { t.abort.abort(); t.abort = null; }
    if (!S.conv || S.conv.id == null || !B.searchable(q)) {
      t.q = ''; t.results = []; t.sel = 0; t.page = 1; t.loading = false; t.error = ''; t.shown = false;
      renderThreadSearch();
      return;
    }
    const convId = S.conv.id;
    const ac = new AbortController();
    t.abort = ac;
    t.loading = true;
    t.shown = true;
    renderThreadSearch();
    try {
      const r = await api('GET', B.searchPath(q, { convId, limit: 30 }), undefined, {}, { signal: ac.signal });
      if (seq !== t.seq || !S.conv || S.conv.id !== convId) return;
      t.q = q; t.results = r.results || []; t.page = 1; t.error = '';
      if (t.sel !== -1) t.sel = 0;
    } catch (e) {
      if (seq !== t.seq || e.name === 'AbortError') return;
      t.q = q; t.results = []; t.sel = 0; t.page = 1; t.error = e.status ? `Search failed: ${e.message}` : 'Search failed: network error';
    }
    if (t.abort === ac) t.abort = null;
    t.loading = false;
    renderThreadSearch();
  }

  function renderThreadSearch() {
    const t = S.ts;
    const list = clear($('ts-results'));
    const input = $('ts-input');
    const count = $('ts-count');
    const typed = input.value.trim();
    count.textContent = !t.open || !typed ? '' : t.loading ? 'Searching…' : t.error ? ''
      : `${t.results.length}${t.results.length === 30 ? '+' : ''} match${t.results.length === 1 ? '' : 'es'}`;
    const show = t.open && t.shown && !!typed && !t.loading;
    list.hidden = !show;
    input.setAttribute('aria-expanded', String(show));
    if (!show || t.error || !t.results.length) {
      renderPagerSlot('ts-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Search result pages', () => {});
    }
    if (!show) { input.removeAttribute('aria-activedescendant'); return; }
    if (t.error) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: t.error })); return; }
    if (!t.results.length) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: 'No messages match.' })); return; }
    const total = t.results.length;
    if (t.sel !== -1) t.sel = Math.max(0, Math.min(t.sel, total - 1));
    const paged = B.paginate(t.results, t.page || 1, B.LIST_PAGE_SIZE);
    t.page = paged.page;
    const start = (paged.page - 1) * B.LIST_PAGE_SIZE;
    if (t.sel !== -1 && paged.items.length && (t.sel < start || t.sel >= start + paged.items.length)) {
      t.sel = start;
    }
    paged.items.forEach((r, offset) => {
      const i = start + offset;
      list.append(h('li', { id: 'ts-opt-' + i, role: 'option', class: 'ts-item', 'aria-selected': String(i === t.sel),
        'data-msg-id': r.id,
        onpointerdown: (ev) => ev.preventDefault(),        // keep focus in the field
        onclick: () => pickThreadResult(i),
        onmousemove: () => { if (t.sel !== i) { t.sel = i; renderThreadSearch(); } } },
      h('span', { class: 'ts-meta' }, h('strong', { text: senderLabel(r.sender) }),
        h('time', { datetime: new Date(r.created_at * 1000).toISOString(), 'data-tip': fullTime(r.created_at), text: shortTime(r.created_at) }),
        h('span', { class: 'ts-id', text: '#' + r.id })),
      snippetNode(B.plainExcerpt(r.snippet || r.excerpt || ''), t.q, 'ts-snippet')));
    });
    renderPagerSlot('ts-pager', paged.page, paged.pages, total, B.LIST_PAGE_SIZE, 'Search result pages',
      (p) => {
        t.page = p;
        t.sel = (p - 1) * B.LIST_PAGE_SIZE;
        const keep = !!B._hoverPaging;
        renderThreadSearch();
        if (!keep) input.focus({ preventScroll: true });
      }, { compact: true, keepFocus: true });
    if (t.sel === -1) { input.removeAttribute('aria-activedescendant'); return; }
    input.setAttribute('aria-activedescendant', 'ts-opt-' + t.sel);
    const active = $('ts-opt-' + t.sel);
    if (active) active.scrollIntoView({ block: 'nearest' });
  }

  function pickThreadResult(i) {
    const r = S.ts.results[i];
    if (!r) return;
    S.ts.sel = i;
    S.ts.shown = false;                       // the list closes so the message is visible; typing reopens it
    renderThreadSearch();
    jumpToMessage(r.id, { convId: r.conversation_id });
  }

  function onOpen(flushPending) {
    const t = S.ts;
    const typed = $('ts-input').value.trim();
    if (flushPending && typed) {
      t.shown = true;
      if (t.pendingEnter) {
        t.pendingEnter = false;
        runThreadSearch();
      } else if (typed !== t.q) {
        scheduleThreadSearch();
        renderThreadSearch();
      } else {
        renderThreadSearch();
      }
      return;
    }
    t.pendingEnter = false;
    t.shown = !!t.q;
    renderThreadSearch();
  }

  $('ts-input').addEventListener('input', () => { S.ts.shown = true; S.ts.sel = 0; S.ts.page = 1; scheduleThreadSearch(); renderThreadSearch(); });
  $('ts-input').addEventListener('focus', () => { if (S.ts.q && !S.ts.shown) { S.ts.shown = true; renderThreadSearch(); } });
  $('ts-input').addEventListener('keydown', (ev) => {
    const t = S.ts;
    const n = t.results.length;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      if (t.shown && n) { t.shown = false; renderThreadSearch(); } else closeThreadSearch(true);
    } else if ((ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && n) {
      ev.preventDefault();
      if (!t.shown) t.shown = true;
      else {
        const at = t.sel === -1 && ev.key === 'ArrowUp' ? 0 : t.sel;
        t.sel = (at + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
        t.page = B.pageForIndex(t.sel, B.LIST_PAGE_SIZE);
      }
      renderThreadSearch();
    } else if ((ev.key === 'PageDown' || ev.key === 'PageUp') && n) {
      ev.preventDefault();
      t.shown = true;
      t.sel = ev.key === 'PageDown'
        ? Math.min(n - 1, t.sel + B.LIST_PAGE_SIZE)
        : Math.max(0, t.sel - B.LIST_PAGE_SIZE);
      t.page = B.pageForIndex(t.sel, B.LIST_PAGE_SIZE);
      renderThreadSearch();
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      clearTimeout(t.timer);
      if (n && t.q === $('ts-input').value.trim()) pickThreadResult(t.sel);
      else runThreadSearch();
    }
  });
  document.addEventListener('pointerdown', (ev) => {
    if (S.ts.shown && !ev.target.closest('#thread-search')) { S.ts.shown = false; renderThreadSearch(); }
  });

  root.LyraThreadSearch = {
    onOpen,
    render: renderThreadSearch,
    run: runThreadSearch,
  };
})(window);
