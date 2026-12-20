/* Shared by the owner board and the scoped guest workspace. */
'use strict';
window.LyraFavorites = function mountFavorites(options) {
  const byId = id => document.getElementById(id);
  const opener = byId('fav-open'), dialog = byId('fav-dialog'), list = byId('fav-list');
  const B = window.LyraBoard;
  const key = B.favoriteKey;
  const filters = ['all', 'project', 'task', 'message'];
  const empty = {all:'Nothing starred yet.', project:'No starred projects yet. Star one from its card.',
    task:'No starred tasks yet. Star one from its row.', message:'No starred messages yet. Star one from its actions row.'};
  let active = new Set(), items = new Map(), pending = new Map(), undo = new Set();
  let filter = 'all', page = 1, reads = 0, session = 0;
  const element = (tag, cls, text) => {
    const node = document.createElement(tag); node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  function glyph() {
    const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('width','16'); svg.setAttribute('height','16');
    svg.setAttribute('aria-hidden','true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d','m12 2.8 2.85 5.77 6.37.93-4.61 4.49 1.09 6.34-5.7-3-5.7 3 1.09-6.34L2.78 9.5l6.37-.93Z');
    svg.append(path); return svg;
  }
  const badge = element('span','fav-count'); badge.hidden = true; opener.append(glyph(), badge);
  function isOn(k) { return pending.has(k) ? pending.get(k).desired : active.has(k); }
  function paintButton(btn) {
    const on = isOn(btn.dataset.favKey);
    btn.classList.toggle('on', on); btn.setAttribute('aria-pressed', String(on));
    const hint = (on ? 'Unstar ' : 'Star ') + btn.dataset.favTitle;
    btn.dataset.tip = hint; btn.setAttribute('aria-label', hint);
  }
  function button(type, id, title, bare) {
    const btn = element('button','icon-btn fav-btn' + (bare ? '' : ' ctl-face is-icon')); btn.type = 'button';
    btn.dataset.favKey = key(type,id); btn.dataset.favTitle = title || type;
    btn.append(glyph()); paintButton(btn);
    btn.onclick = ev => { ev.stopPropagation(); toggle(type, id); };
    return btn;
  }
  function foot(id) {
    const node = element('span','fav-foot'); node.dataset.favFoot = key('message', id);
    node.append(glyph(), 'Starred'); node.hidden = !isOn(node.dataset.favFoot); return node;
  }
  function paintQuestionBadge(badgeEl, count) {
    const n = Number(count) || 0;
    badgeEl.hidden = !n;
    badgeEl.textContent = '';
    if (!n) { badgeEl.removeAttribute('aria-label'); badgeEl.removeAttribute('data-tip'); return; }
    const label = window.LyraBoard.questionBadgeLabel(n);
    badgeEl.setAttribute('aria-label', label);
    badgeEl.dataset.tip = label;
    badgeEl.append(element('span', '', window.LyraBoard.questionBadgeText(n)));
    badgeEl.firstChild.setAttribute('aria-hidden', 'true');
  }
  function paint() {
    const displayed = new Set(active);
    pending.forEach((write,k) => write.desired ? displayed.add(k) : displayed.delete(k));
    badge.textContent = String(displayed.size); badge.hidden = !displayed.size;
    opener.setAttribute('aria-label', displayed.size ? 'Favorites (' + displayed.size + ')' : 'Favorites');
    document.querySelectorAll('.fav-btn').forEach(paintButton);
    document.querySelectorAll('[data-fav-foot]').forEach(n => { n.hidden = !isOn(n.dataset.favFoot); });
    if (options.openQuestions) {
      for (const row of list.children) {
        const qb = row.querySelector('[data-fav-q]');
        const entry = items.get(row.dataset.favRow);
        if (qb && entry) paintQuestionBadge(qb, options.openQuestions(entry));
      }
    }
  }
  function report(err) {
    options.error((err.status === 404 ? '404 · ' : '') + (err.message || 'Favorites unavailable.'));
  }
  async function toggle(type, id) {
    const k = key(type,id), epoch = session;
    const queued = pending.get(k);
    if (queued) { queued.desired = !queued.desired; paint(); return; }
    const write = {desired: !active.has(k)};
    pending.set(k,write);
    if (!write.desired && dialog.open && items.has(k)) undo.add(k);
    ++reads; paint();
    try {
      let add;
      do {
        add = write.desired;
        const result = await options.api(add ? 'POST' : 'DELETE', add ? '/favorites' : '/favorites/'+type+'/'+id,
          add ? {item_type:type,item_id:id} : undefined);
        if (session !== epoch) return;
        if (add) { active.add(k); items.set(k,result.favorite); undo.delete(k); }
        else { active.delete(k); if (dialog.open && items.has(k)) undo.add(k); }
        if (options.changed) options.changed(type,id,add ? result.favorite : null);
      } while (add !== write.desired);
    } catch (err) {
      if (session !== epoch) return;
      if (err.status === 404) { active.delete(k); undo.delete(k); items.delete(k); }
      report(err);
    } finally {
      if (session === epoch) {
        ++reads; pending.delete(k); paint();
        if (dialog.open) render();
        refresh();
      }
    }
  }
  function snapshot(rows) {
    active = new Set((rows || []).map(f => key(f.item_type, f.item_id)));
    paint();
    if (dialog.open) refresh();
  }
  async function refresh() {
    const seq = ++reads;
    try {
      const data = await options.api('GET','/favorites');
      if (seq !== reads) return;
      const next = new Map(data.favorites.map(f => [key(f.item_type,f.item_id),f]));
      active = new Set(next.keys());
      if (options.synced) options.synced(data.favorites);
      undo.forEach(k => {
        const retained = items.get(k);
        if (!next.has(k) && retained && (!options.visible || options.visible(retained))) next.set(k,retained);
      });
      items = next; paint();
      if (dialog.open) render();
    } catch (err) { if (seq === reads) report(err); }
  }
  function rowFor(f) {
    const i = f.item, type = f.item_type, id = f.item_id;
    const title = type === 'message' ? i.excerpt || 'Message #' + id : i.title;
    const status = String(i.status || '').replaceAll('_',' ');
    const sub = type === 'project' ? 'Project, ' + status : type === 'task' ? i.project_title + ', ' + status :
      [(options.conversationTitle ? options.conversationTitle(i) : i.conversation_title) || 'Conversation',
        window.LyraBoard.shortTime(i.created_at)].join(', ');
    const row = element('div','fav-row'), main = element('button','fav-main'); main.type = 'button';
    row.dataset.favRow = key(type,id); row.dataset.type = type;
    const tile = options.tile && options.tile(type,i);
    const copy = element('span','fav-copy');
    copy.append(element('strong','fav-name',title),element('span','fav-sub',sub));
    main.append(tile || element('span','fav-tile',type === 'task' ? '#' : (type === 'project' ? title : i.sender.display_name).slice(0,1)),copy);
    main.onclick = async () => {
      try { dialog.close(); await options.jump(f); requestAnimationFrame(() => opener.focus({preventScroll:true})); }
      catch (err) { report(err); }
    };
    const qb = element('span', 'count-badge is-needs question-badge');
    qb.setAttribute('role', 'img');
    qb.dataset.favQ = key(type, id);
    paintQuestionBadge(qb, options.openQuestions ? options.openQuestions(f) : 0);
    row.append(main, qb, button(type,id,title));
    return row;
  }
  function render() {
    const rows = B.favoriteRows([...items.values()], filter);
    const paged = B.paginate(rows, page, B.LIST_PAGE_SIZE);
    page = paged.page;
    const shown = paged.items;
    const keep = new Set(shown.map(f => key(f.item_type, f.item_id)));
    for (const n of [...list.children]) if (!keep.has(n.dataset.favRow)) n.remove();
    shown.forEach((f, position) => {
      const k = key(f.item_type, f.item_id);
      let node = [...list.children].find(n => n.dataset.favRow === k);
      // Preserve the focused row and scroll on repeated SSE snapshots.
      if (!node) node = rowFor(f);
      if (list.children[position] !== node) list.insertBefore(node, list.children[position] || null);
    });
    const pagerHost = byId('fav-pager');
    const fallbackEl = list.querySelector('button') || byId('fav-close');
    B.syncListPager(pagerHost, document, {
      page: paged.page,
      pages: paged.pages,
      total: rows.length,
      pageSize: B.LIST_PAGE_SIZE,
      label: 'Favorites pages',
      fallback: fallbackEl,
      onPage: (nextPage, dir) => {
        page = nextPage;
        render();
        B.restoreListPagerFocus(pagerHost, dir, fallbackEl);
      },
    });
    const hint = byId('fav-empty'); hint.textContent = empty[filter]; hint.hidden = !!rows.length;
    for (const b of byId('fav-filters').children) {
      const current = filter === b.dataset.filter;
      b.setAttribute('aria-checked', String(current)); b.tabIndex = current ? 0 : -1;
    }
    paint();
  }
  filters.forEach((type,index) => {
    const radio = element('button','seg-btn',['All','Projects','Tasks','Messages'][index]);
    radio.type = 'button'; radio.dataset.filter = type; radio.setAttribute('role','radio');
    radio.onclick = () => { filter = type; page = 1; render(); };
    radio.onkeydown = ev => {
      const offsets = {ArrowLeft:-1, ArrowUp:-1, ArrowRight:1, ArrowDown:1};
      if (!(ev.key in offsets) && ev.key !== 'Home' && ev.key !== 'End') return;
      ev.preventDefault();
      const j = ev.key === 'Home' ? 0 : ev.key === 'End' ? 3 : (index + offsets[ev.key] + 4) % 4;
      const next = byId('fav-filters').children[j]; next.click(); next.focus();
    };
    byId('fav-filters').append(radio);
  });
  opener.onclick = () => { filter = 'all'; page = 1; undo.clear(); items.clear(); list.replaceChildren(); dialog.showModal();
    render(); byId('fav-empty').textContent = 'Loading…'; refresh(); };
  byId('fav-close').onclick = () => dialog.close();
  dialog.addEventListener('click', ev => {
    if (ev.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return; // A queued close event can arrive after the sheet reopens.
    ++reads; undo.clear(); items.clear(); list.replaceChildren(); opener.focus({preventScroll:true});
  });
  function reset() {
    ++session; ++reads; filter = 'all'; page = 1;
    active.clear(); pending.clear(); undo.clear(); items.clear();
    if (dialog.open) dialog.close();
    list.replaceChildren();
    const pagerHost = byId('fav-pager');
    if (pagerHost) { pagerHost.replaceChildren(); pagerHost.hidden = true; }
    const hint = byId('fav-empty');
    if (hint) { hint.textContent = ''; hint.hidden = true; }
    paint();
  }
  return {button,foot,snapshot,refresh,paint,toggle,reset,has:(type,id) => isOn(key(type,id))};
};
