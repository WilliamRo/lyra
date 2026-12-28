// Search result labels are also used by quick-refs.js once the switcher opens.
'use strict';

function quickConvLabel(r) {
  const c = S.convs.find((x) => x.id === r.conversation_id);
  if (c) return convTitle(c);
  return r.conversation_title || 'Conversation';
}

window.LyraQuickSwitcher = (() => {
  function qsAuthSnap() {
    return { sess: widgetSession, acct: audioAccountGen, me: viewer()?.id ?? null };
  }
  function qsAuthSame(snap) {
    return snap.sess === widgetSession && snap.acct === audioAccountGen && snap.me === (viewer()?.id ?? null);
  }
  function normWidgetQuery(s) {
    return String(s || '').normalize('NFKC').toLowerCase().replace(/\u00df/g, 'ss')
      .replace(/\u03c2/g, '\u03c3').normalize('NFKC').trim().replace(/\s+/g, ' ');
  }
  function compactWidgetQuery(normalized) {
    return normalized.replace(/[\s._/\\\-\u2010-\u2015\u00b7]+/g, '');
  }

  const REMOTE_DEBOUNCE_MS = 90;

  function msgMatchesQuery(r, q) {
    const who = senderLabel(r.sender);
    const where = quickConvLabel(r);
    const label = who === where ? who : `${who} in ${where}`;
    const sub = B.plainExcerpt(r.snippet || r.excerpt || '');
    const hay = (label + ' ' + sub).toLowerCase();
    const terms = q.toLowerCase().split(/\s+/).filter(Boolean);
    return terms.length > 0 && terms.every((t) => hay.includes(t));
  }

  function widgetMatchesQuery(w, nq, exact = false) {
    const compact = compactWidgetQuery(nq);
    const matches = (text, query) => exact ? text === query : text.includes(query);
    // Match each searchable field separately, without crossing Guest redactions.
    return [w.custom_name, w.title].some((value) => {
      if (!value || !nq) return false;
      const parts = isGuest() ? value.split('<redacted>') : [value];
      if (exact && parts.length !== 1) return false;
      return parts.some((part) => {
        const text = normWidgetQuery(part);
        return matches(text, nq) || (compact && matches(compactWidgetQuery(text), compact));
      });
    });
  }

  // Quick switcher: debounce remote message (>= 2 chars) and widget (>= 1 char) searches together at 90 ms,
  // keeping filtered previous rows in place until the new responses settle into a single render.
  function scheduleQuickRemote() {
    const qs = S.qs;
    clearTimeout(qs.remoteTimer);
    qs.remoteTimer = null;
    clearTimeout(qs.msgTimer);
    clearTimeout(qs.widgetTimer);
    const q = $('qs-input').value.trim();
    const mode = quickMode(q);
    const wantMsg = mode !== 'cmd' && B.searchable(q, 2);
    const wantWidget = !mode && q.length >= 1;
    if (!wantMsg) {
      qs.msgSeq = (qs.msgSeq || 0) + 1;
      if (qs.msgAbort) { qs.msgAbort.abort(); qs.msgAbort = null; }
      qs.msgs = []; qs.msgQ = '';
    }
    if (!wantWidget) {
      qs.widgetSeq = (qs.widgetSeq || 0) + 1;
      if (qs.widgetAbort) { qs.widgetAbort.abort(); qs.widgetAbort = null; }
      qs.widgets = []; qs.widgetQ = '';
    }
    if (!wantMsg && !wantWidget) {
      qs.remoteSeq = (qs.remoteSeq || 0) + 1;
      return;
    }
    const runSeq = qs.remoteSeq = (qs.remoteSeq || 0) + 1;
    qs.remoteTimer = setTimeout(() => {
      qs.remoteTimer = null;
      runQuickRemote(q, wantMsg, wantWidget, runSeq);
    }, REMOTE_DEBOUNCE_MS);
  }

  async function fetchQuickMessages(q) {
    const qs = S.qs;
    const seq = qs.msgSeq = (qs.msgSeq || 0) + 1;
    const snap = qsAuthSnap();
    if (qs.msgAbort) qs.msgAbort.abort();
    const ac = new AbortController();
    qs.msgAbort = ac;
    let updated = false;
    try {
      const r = await api('GET', B.searchPath(q, { limit: 8 }), undefined, {}, { signal: ac.signal });
      if (seq !== qs.msgSeq || !$('qs-dialog').open || !qsAuthSame(snap)) return false;
      qs.msgs = r.results || [];
      qs.msgQ = q;
      updated = true;
    } catch (_e) {
      if (seq !== qs.msgSeq || !qsAuthSame(snap)) return false;
      qs.msgs = []; qs.msgQ = q;
      updated = true;
    }
    if (qs.msgAbort === ac) qs.msgAbort = null;
    return updated;
  }

  async function fetchQuickWidgets(q) {
    const qs = S.qs;
    const seq = qs.widgetSeq = (qs.widgetSeq || 0) + 1;
    const snap = qsAuthSnap();
    if (qs.widgetAbort) qs.widgetAbort.abort();
    const ac = new AbortController();
    qs.widgetAbort = ac;
    let updated = false;
    try {
      const path = `/api/v1/widgets/search?q=${encodeURIComponent(q)}&limit=10`;
      const r = await api('GET', path, undefined, {}, { signal: ac.signal });
      if (seq !== qs.widgetSeq || !$('qs-dialog').open || !qsAuthSame(snap)) return false;
      qs.widgets = Array.isArray(r && r.results) ? r.results : [];
      qs.widgetQ = q;
      updated = true;
    } catch (_e) {
      if (seq !== qs.widgetSeq || !qsAuthSame(snap)) return false;
      qs.widgets = []; qs.widgetQ = q;
      updated = true;
    }
    if (qs.widgetAbort === ac) qs.widgetAbort = null;
    return updated;
  }

  async function runQuickRemote(q, wantMsg, wantWidget, runSeq) {
    const tasks = [];
    if (wantMsg) tasks.push(fetchQuickMessages(q));
    if (wantWidget) tasks.push(fetchQuickWidgets(q));
    const settled = await Promise.all(tasks);
    if (runSeq !== S.qs.remoteSeq || !settled.some(Boolean)) return;
    if ($('qs-dialog').open && $('qs-input').value.trim() === q) renderQuick();
  }

  function quickWidgetItems() {
    const qs = S.qs;
    const q = $('qs-input').value.trim();
    if (!q || quickMode(q) || !qs.widgets || !qs.widgets.length) return [];
    const nq = normWidgetQuery(q);
    const rows = qs.widgetQ === q ? qs.widgets : qs.widgets.filter((w) => widgetMatchesQuery(w, nq));
    return rows.map((w) => {
      const label = String(w.display_name || w.custom_name || w.title || ('Widget #' + w.message_id)).trim();
      const where = quickConvLabel(w);
      const isStatic = w.mode === 'static';
      const isEnded = !isStatic && !!w.ended;
      const floatable = typeof w.floatable === 'boolean' ? w.floatable : !isEnded;
      const status = isEnded ? 'Ended' : (isStatic ? 'Static' : 'Live');
      const exact = widgetMatchesQuery(w, nq, true);
      return {
        key: 'widget:' + w.message_id,
        sec: 'widgets',
        widget: w,
        floatable,
        exact,
        exactName: exact && normWidgetQuery(w.custom_name) === nq,
        glyph: '⊞',
        kind: floatable ? 'Float' : (isEnded ? 'Ended' : 'Jump'),
        label,
        sub: `${where} · ${status}`,
        run: () => {
          if (floatable) {
            floatWidgetById(w.message_id, { convId: w.conversation_id, title: label, triggerEl: $('qs-open'), focus: true });
          } else {
            jumpToMessage(w.message_id, { convId: w.conversation_id });
          }
        },
        runSecondary: () => jumpToMessage(w.message_id, { convId: w.conversation_id }),
      };
    });
  }

  function resetQuick() {
    const qs = S.qs;
    clearTimeout(qs.remoteTimer);
    qs.remoteTimer = null;
    clearTimeout(qs.msgTimer);
    clearTimeout(qs.widgetTimer);
    qs.remoteSeq = (qs.remoteSeq || 0) + 1;
    qs.msgSeq = (qs.msgSeq || 0) + 1;
    qs.widgetSeq = (qs.widgetSeq || 0) + 1;
    if (qs.msgAbort) { qs.msgAbort.abort(); qs.msgAbort = null; }
    if (qs.widgetAbort) { qs.widgetAbort.abort(); qs.widgetAbort = null; }
    qs.msgs = []; qs.msgQ = '';
    qs.widgets = []; qs.widgetQ = '';
  }

  function refreshWidgets() {
    const d = $('qs-dialog');
    if (!d || !d.open) return;
    const q = $('qs-input').value.trim();
    if (quickMode(q) || q.length < 1) return;
    fetchQuickWidgets(q).then((updated) => {
      if (updated && $('qs-dialog').open && $('qs-input').value.trim() === q) renderQuick();
    });
  }

  function quickMessageItems() {
    const qs = S.qs;
    const q = $('qs-input').value.trim();
    const mode = quickMode(q);
    if (!qs.msgs || !qs.msgs.length || mode === 'cmd' || !B.searchable(q, 2)) return [];
    const rows = qs.msgQ === q ? qs.msgs : (mode ? [] : qs.msgs.filter((r) => msgMatchesQuery(r, q)));
    return rows.map((r) => {
      const who = senderLabel(r.sender);
      const where = quickConvLabel(r);
      return { key: 'msg:' + r.id, kind: shortTime(r.created_at), message: r, query: q,
        label: who === where ? who : `${who} in ${where}`, sub: B.plainExcerpt(r.snippet || r.excerpt || ''),
        avatar: r.sender && r.sender.kind === 'agent' ? (agentById(r.sender.id) || r.sender) : null,
        run: () => jumpToMessage(r.id, { convId: r.conversation_id }) };
    });
  }

  function fuzzy(query, text) {
    const q = query.toLowerCase().replace(/\s+/g, '');
    const t = text.toLowerCase();
    if (!q) return 1;
    if (t.startsWith(q)) return 100 - t.length / 100;
    const idx = t.indexOf(q);
    if (idx !== -1) return 60 - idx / 10;
    let ti = 0; let score = 0; let run = 0;
    for (const ch of q) {
      const at = t.indexOf(ch, ti);
      if (at === -1) return 0;
      run = at === ti ? run + 1 : 0;
      score += 1 + run + (at === 0 || /[\s@._-]/.test(t[at - 1]) ? 3 : 0);
      ti = at + 1;
    }
    return Math.min(50, score);
  }

  function quickItems() {
    return jumpTargets().map(({ key, run, conv: c, agent, project, person, label }) => {
      if (c) {
        const group = B.isGroup(c);
        const humanDm = c.kind === 'human_dm';
        const peer = humanDm ? convHumanPeer(c) : null;
        const groupTask = group && c.kind === 'task' ? B.groupContext(c, S.board?.projects).task : null;
        return { key, run,
          kind: group ? (isThread(groupTask) ? 'Thread' : `${groupKindLabel(c.kind, groupTask)} chat`)
            : (humanDm || (c.kind === 'agent_guest' && !B.isTeam(c))) ? 'Direct message' : 'Conversation',
          label: peer ? `${peer.display_name}${peer.handle ? ' @' + peer.handle : ''}` : convTitle(c),
          sub: c.last ? B.plainExcerpt(c.last.excerpt) : '', avatar: group ? null : (humanDm ? peer : convAgents(c)[0]) };
      }
      if (agent) return { key, run, kind: 'Agent', label: `${agent.display_name} @${agent.handle}`,
        sub: activity(agent).label, avatar: agent };
      if (person) return { key, run, kind: 'Person', label, sub: humanSharedText(null, person), avatar: person };
      if (project) return { key, run, kind: 'Project', label: project.name, sub: stateLabel(PROJECT_STATES, project.status) };
      return { key, run, kind: 'Section', label, sub: '' };
    });
  }

  function quickRecentItems(all) {
    if (!recentViews || !MOD.recent) return [];
    const byKey = new Map();
    for (const it of all) if (it.key && !byKey.has(it.key)) byKey.set(it.key, it);
    const activeKey = MOD.recent.viewKey(currentView());
    const entries = recentViews.list({
      excludeKey: activeKey,
      keep: (entry) => {
        if (entry.type === 'section' && entry.id === 'servers') return false;
        return resolveRecentItem(entry, byKey) != null;
      },
    });
    const out = [];
    for (const entry of entries) {
      const item = resolveRecentItem(entry, byKey);
      if (item) out.push(item);
    }
    return out;
  }

  // Task #258 R3: "#N" (exact IDs) and "/" (Senate commands, never for guests) come from the lazy quick-refs.js.
  // Until the user moves, the highlight stays on row 0 so a late Message #N becomes the Enter target; after arrows,
  // paging or a hover it follows its item.
  let quickRefs = null;

  function quickMode(q) {
    if (q.startsWith('/') && !isGuest()) return 'cmd';
    return /^#[0-9]*$/.test(q) ? 'id' : null;
  }

  function ensureQuickRefs() {
    quickRefs = quickRefs || window.LyraQuickRefs || null;
    if (quickRefs || !MOD.lazy) return Promise.resolve(quickRefs);
    return MOD.lazy.load('quick-refs').then(() => (quickRefs = window.LyraQuickRefs || null));
  }

  function renderQuick() {
    const q = $('qs-input').value.trim();
    const mode = quickMode(q);
    let recent = [];
    let local = [];
    let found = null;
    let strongLocal = [];
    let weakLocal = [];
    if (mode) {
      const ids = !quickRefs ? null : mode === 'cmd' ? { exact: quickRefs.commands(q), mentions: [] } : quickRefs.ids(q);
      if (!ids) ensureQuickRefs().then(() => { if ($('qs-dialog').open) renderQuick(); }, () => {});
      local = ids ? ids.exact : [];
      found = ids ? ids.mentions : [];
    } else if (!q) {
      recent = quickRecentItems(S.qs.all);
      const seen = new Set(recent.map((it) => it.key));
      const rest = S.qs.all.filter((it) => !seen.has(it.key));
      local = recent.concat(rest);
    } else {
      const scored = S.qs.all.map((it, i) => ({ it, s: fuzzy(q, it.label), i })).filter((x) => x.s > 0)
        .sort((a, b) => b.s - a.s || a.i - b.i);
      strongLocal = scored.filter((x) => x.s >= 80).map((x) => x.it);
      weakLocal = scored.filter((x) => x.s < 80).map((x) => x.it);
    }
    const wItems = !mode && q ? quickWidgetItems() : [];
    // Only exact custom names outrank chats. Titles and compact forms need not be unique.
    const named = wItems.filter((w) => w.exactName);
    const others = wItems.filter((w) => !w.exactName);
    S.qs.items = (!mode && q)
      ? named.concat(strongLocal, others, weakLocal, found || quickMessageItems())
      : local.concat(found || quickMessageItems());
    const total = S.qs.items.length;
    const kept = S.qs.userMoved && S.qs.selKey ? S.qs.items.findIndex((it) => it.key === S.qs.selKey) : -1;
    // A prefilled switcher remains unselected across asynchronous result updates.
    const unpicked = S.qs.sel === -1;
    if (!unpicked) {
      S.qs.sel = kept >= 0 ? kept : S.qs.userMoved ? S.qs.sel : 0;
      S.qs.sel = total ? Math.max(0, Math.min(S.qs.sel, total - 1)) : 0;
    }
    if (kept >= 0) S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE);
    const activeItem = total ? S.qs.items[S.qs.sel] : null;
    const defaultHint = unpicked ? 'Choose a result or use the arrow keys' : activeItem && activeItem.widget
      ? (activeItem.floatable
        ? 'Enter to float, Shift+Enter to jump to chat, arrows to move, Esc to close'
        : 'Enter to jump to widget, arrows to move, Esc to close')
      : 'Enter to open, arrows to move, Esc to close';
    $('qs-dialog').querySelector('.qs-hint').textContent = (mode && quickRefs?.hint[mode]) || defaultHint;
    const paged = B.paginate(S.qs.items, S.qs.page || 1, B.LIST_PAGE_SIZE);
    S.qs.page = paged.page;
    const start = (paged.page - 1) * B.LIST_PAGE_SIZE;
    if (!unpicked && paged.items.length && (S.qs.sel < start || S.qs.sel >= start + paged.items.length)) {
      S.qs.sel = start;
    }
    const list = clear($('qs-list'));
    let lastSec = null;
    paged.items.forEach((it, offset) => {
      const i = start + offset;
      const sec = it.sec || (it.message ? 'messages' : (!q && recent.length ? (i < recent.length ? 'recent' : 'all') : null));
      if (sec && sec !== lastSec) {
        list.append(h('li', { class: 'qs-section', role: 'presentation', id: 'qs-' + sec,
          text: { recent: 'Recent', all: 'All', exact: 'Exact ID', widgets: 'Widgets', mentions: `Messages mentioning ${q}`, commands: 'Senate' }[sec]
            || 'Messages' }));
        lastSec = sec;
      }
      const cls = 'qs-item' + (it.message ? ' is-message' : '') + (it.widget ? ' is-widget' : '');
      const ariaLabel = it.widget
        ? (it.floatable
          ? `${it.label}, ${it.sub}. Press Enter to float, Shift+Enter to jump to chat.`
          : `${it.label}, ${it.sub}. Press Enter to jump to chat.`)
        : null;
      const tail = it.widget && it.floatable
        ? [h('span', { class: 'qs-kind qs-jump-chip', 'data-qs-act': 'jump', title: 'Jump to chat (Shift+Enter)', text: 'Jump' }),
           h('span', { class: 'qs-kind is-cmd qs-float-chip', 'data-qs-act': 'float', title: 'Float widget (Enter)', text: 'Float' })]
        : [h('span', { class: it.code ? 'qs-kind is-cmd' : 'qs-kind', text: it.kind })];
      const li = h('li', { class: cls, role: 'option', id: 'qs-opt-' + i,
        'aria-selected': String(i === S.qs.sel),
        'aria-label': ariaLabel,
        'data-msg-id': it.message ? it.message.id : (it.widget ? it.widget.message_id : null),
        'data-qs-key': it.key || null,
        onclick: (ev) => runQuick(i, { secondary: !!(ev && ev.target && ev.target.closest && ev.target.closest('[data-qs-act="jump"]')) }),
        onmousemove: () => { if (S.qs.sel !== i) quickMoveTo(i); } },
        it.avatar ? avatar(it.avatar, 'sm') : h('span', { class: 'qs-icon', 'aria-hidden': 'true',
          text: it.glyph || (it.message ? '#' : it.kind[0]) }),
        h('span', { class: 'conv-text' }, h('span', { class: 'conv-title', text: it.label }),
          it.sub ? (it.message ? snippetNode(it.sub, it.query, 'conv-excerpt') : h('span', { class: 'conv-excerpt', text: it.sub })) : null),
        ...tail);
      list.append(li);
    });
    if (!total) {
      list.append(h('li', { class: 'list-empty',
        text: q === '#' ? 'Type a number after # to open that message, task, chat or project' : 'No matches' }));
    }
    renderPagerSlot('qs-pager', paged.page, paged.pages, total, B.LIST_PAGE_SIZE, 'Quick switcher pages',
      (p) => {
        S.qs.page = p;
        S.qs.sel = (p - 1) * B.LIST_PAGE_SIZE;
        S.qs.userMoved = true;
        S.qs.selKey = S.qs.items[S.qs.sel]?.key || null;
        const keep = !!B._hoverPaging;
        renderQuick();
        if (!keep) $('qs-input').focus({ preventScroll: true });
      }, { compact: true, keepFocus: true });
    S.qs.selKey = S.qs.items[S.qs.sel]?.key || null;
    $('qs-input').setAttribute('aria-activedescendant', total && !unpicked ? 'qs-opt-' + S.qs.sel : '');
    const active = $('qs-opt-' + S.qs.sel);
    if (active) active.scrollIntoView({ block: 'nearest' });
  }

  function openQuick(opts) {
    if (!S.board || $('main').hidden) return;
    if (!isGuest() && !S.servers.loaded && !S.servers.loading) loadServers().catch(() => {});
    const d = $('qs-dialog');
    delete d.dataset.qsLoading;
    if (!(opts && opts.preserveInput)) $('qs-input').value = '';
    S.qs.all = quickItems();
    S.qs.sel = opts?.selectFirst === false ? -1 : 0;
    S.qs.page = 1;
    S.qs.userMoved = false;
    ensureQuickRefs().catch(() => {});
    scheduleQuickRemote();
    renderQuick();
    if (!d.open) d.showModal();
    $('qs-input').focus({ preventScroll: true });
  }

  function runQuick(i, opts) {
    const it = S.qs.items[i];
    $('qs-dialog').close();
    if (!it) return;
    if (opts && opts.secondary && typeof it.runSecondary === 'function') it.runSecondary();
    else it.run();
  }

  $('qs-dialog').addEventListener('close', () => {
    clearTimeout(S.qs.remoteTimer);
    S.qs.remoteTimer = null;
    clearTimeout(S.qs.msgTimer);
    clearTimeout(S.qs.widgetTimer);
    S.qs.remoteSeq = (S.qs.remoteSeq || 0) + 1;
    S.qs.msgSeq = (S.qs.msgSeq || 0) + 1;
    S.qs.widgetSeq = (S.qs.widgetSeq || 0) + 1;
    if (S.qs.msgAbort) { S.qs.msgAbort.abort(); S.qs.msgAbort = null; }
    if (S.qs.widgetAbort) { S.qs.widgetAbort.abort(); S.qs.widgetAbort = null; }
  });
  $('qs-dialog').addEventListener('click', (ev) => {
    const d = $('qs-dialog');
    if (ev.target !== d) return;
    const r = d.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom
      || (ev.clientX === 0 && ev.clientY === 0)) {
      d.close();
    }
  });
  $('qs-input').addEventListener('input', () => {
    S.qs.sel = 0; S.qs.page = 1; S.qs.userMoved = false;
    scheduleQuickRemote();
    renderQuick();
  });
  // A user move: from now on the highlight follows this item when results change (Task #258 R3).
  function quickMoveTo(i) {
    const total = S.qs.items.length;
    if (total) {
      S.qs.sel = Math.max(0, Math.min(total - 1, i));
      S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE);
      S.qs.userMoved = true;
      S.qs.selKey = S.qs.items[S.qs.sel].key || null;
    }
    renderQuick();
  }

  $('qs-input').addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.keyCode === 229) return;
    if ($('qs-dialog').dataset.qsLoading === '1') {
      if (ev.key === 'Enter') ev.preventDefault();
      return;
    }
    const step = { ArrowDown: 1, ArrowUp: -1, PageDown: B.LIST_PAGE_SIZE, PageUp: -B.LIST_PAGE_SIZE }[ev.key];
    if (step) {
      if (!S.qs.items.length && ev.key.startsWith('Page')) return;
      ev.preventDefault();
      quickMoveTo(S.qs.sel + step);
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      if (S.qs.sel >= 0) runQuick(S.qs.sel, { secondary: ev.shiftKey });
    }
  });

  return { openQuick, renderQuick, quickItems, resetQuick, refreshWidgets };
})();
