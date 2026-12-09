// Lyra task-history.js: the task execution-timeline dialog (log list, people chips, Gantt view switch,
// copy and download actions, resize and keyboard handling). Loaded with task-timeline.js in the lazy
// "task-timeline" bundle (Task #246 moved it out of the cold app.js). Classic script: it shares app.js
// globals (TH, $, h, S, MOD, ...), and app.js calls renderTaskHistory() only while the dialog is open.
'use strict';

async function copyFromTimeline(text, okMessage) {
  if (!text) return;
  const ok = await copyText(text);
  toast(ok ? (okMessage || 'Copied to clipboard') : 'Could not copy automatically', ok ? 'ok' : 'bad');
}

async function jumpFromTimeline(mid, convId) {
  if (mid == null) return;
  const cid = convId != null ? Number(convId) : null;
  if (cid != null && !S.convs.some((c) => c.id === cid)) {
    toast(`Message #${mid} is in a conversation that is not on your list.`, 'bad');
    return;
  }
  TH.jumping = true;
  if ($('task-history-dialog').open) $('task-history-dialog').close();
  if (cid != null) {
    await openConv(cid, { user: true, around: Number(mid) });
  } else {
    if (currentTab() !== 'chats') setTab('chats');
    await jumpToMessage(mid);
  }
}

function personRetired(p) { return MOD.av ? MOD.av.isRetired(p) : !!(p && p.status === 'revoked'); }

function historyPeopleState() {
  const entryList = [];
  for (const e of TH.entries) {
    const ppl = B.entryPeople(e);
    entryList.push(...ppl.workers);
    if (ppl.poster) entryList.push(ppl.poster);
    if (e.handoff && e.handoff.from) entryList.push(e.handoff.from);
    if (e.handoff && e.handoff.to) entryList.push(e.handoff.to);
  }
  return B.mergeHistoryPeople((S.board && S.board.agents) || [], S.board && S.board.owner, TH.people, entryList);
}

function inlinePersonChip(p, text) {
  const retired = personRetired(p);
  const who = personLabel(p) || text;
  return h('span', { class: 'th-inline-person' + (retired ? ' is-retired' : ''),
    'data-tip': retired ? `${who} (Retired)` : null },
  avatar(p, '2xs', { inline: true, retired }),
  h('span', { class: 'th-inline-name', text }));
}

function renderHistoryText(text, peopleList) {
  const parts = B.historyTextParts(text, peopleList);
  if (!parts.length) return [String(text || '')];
  return parts.map((part) => (part.type === 'person' ? inlinePersonChip(part.person, part.text) : part.text));
}

function renderHandoffNodes(ho, fresh) {
  const end = (p) => {
    if (!p) return 'nobody';
    const cur = fresh(p);
    return inlinePersonChip(cur, personLabel(cur) || 'Someone');
  };
  return ['Handoff: ', end(ho.from), ' \u2192 ', end(ho.to)];
}

function renderWorkerNames(workers) {
  const names = workers.map((w) => ({ text: personLabel(w), retired: personRetired(w) })).filter((x) => x.text);
  const out = [];
  names.forEach((n, i) => {
    if (i > 0) out.push(i === names.length - 1 ? ' and ' : ', ');
    out.push(n.retired
      ? h('span', { class: 'is-retired', 'data-tip': `${n.text} (Retired)`, 'aria-label': `${n.text}, Retired`, text: n.text })
      : n.text);
  });
  return out;
}

// Visual summary + paginated chronological rail OR Gantt view. Preserves focus and scroll position.
function renderTaskHistory() {
  const tl = MOD.timeline;
  const gm = MOD.gantt;                // ensureTaskGanttAssets() is the only loader and always sets it
  const dlg = $('task-history-dialog');
  const hasGantt = !!(TH.timeline && TH.timeline.gantt);
  const prevView = TH.view;
  const nextView = hasGantt && gm ? gm.defaultViewMode(TH.timeline.gantt, TH.viewPref) : 'log';
  const isGantt = nextView === 'timeline';
  TH.view = nextView;

  dlg.classList.toggle('is-gantt', isGantt);
  const viewBar = $('th-view-bar');
  if (viewBar) {
    viewBar.hidden = !(hasGantt && gm);
    for (const tab of viewBar.querySelectorAll('[data-th-view]')) {
      const sel = tab.dataset.thView === nextView;
      tab.setAttribute('aria-selected', sel ? 'true' : 'false');
    }
  }

  const dlBtn = $('th-download-svg');
  const ganttHost = $('th-gantt');
  const sumBox = $('th-summary');
  const originHost = $('th-origin');
  const copyBtn = $('th-copy-m21');
  const box = $('th-list');
  const pagerBox = $('th-pager');

  if (isGantt && gm && ganttHost) {
    if (sumBox) sumBox.hidden = true;
    if (originHost) originHost.hidden = true;
    if (box) box.hidden = true;
    if (pagerBox) pagerBox.hidden = true;
    if (copyBtn) copyBtn.hidden = true;
    if (dlBtn) dlBtn.hidden = false;
    ganttHost.hidden = false;
    gm.updateDialogHeader(document, TH.timeline, 'timeline');

    const curW = ganttHost.clientWidth || 0;
    const isCompact = () => {
      const w = ganttHost.clientWidth || 0;
      return w > 0 ? w < 640 : window.innerWidth < 640;
    };
    const isPhone = isCompact();
    // A refresh that brought the same gantt data repaints nothing (quiet refresh; scroll and zoom stay put).
    const ganttSig = JSON.stringify([TH.timeline?.task?.id, TH.timeline?.task?.conversation_id, TH.timeline?.gantt]);
    const sameGantt = prevView === 'timeline' && TH.ganttRendered
      && (TH.ganttRendered.timeline === TH.timeline || TH.ganttRendered.sig === ganttSig)
      && TH.ganttRendered.phone === isPhone && Math.abs((TH.ganttRendered.width || 0) - curW) <= 1
      && ganttHost.childNodes.length > 0;
    if (sameGantt) {
      TH.ganttRendered.timeline = TH.timeline;
      $('th-status').textContent = TH.error || '';
      return;
    }

    const aeG = document.activeElement;
    let gFocus = null;
    if (aeG && ganttHost.contains(aeG)) {
      if (aeG.closest && aeG.closest('.tg-sheet')) {
        gFocus = { kind: 'sheet' };
      } else if (aeG.classList.contains('tg-bar')) {
        gFocus = { kind: 'bar', lane: aeG.getAttribute('data-lane'), span: aeG.getAttribute('data-span') };
      } else if (aeG.classList.contains('tg-lane-btn')) {
        const btns = [...ganttHost.querySelectorAll('.tg-lane-btn')];
        gFocus = { kind: 'lane', idx: btns.indexOf(aeG) };
      }
    }
    const openSheetLane = ganttHost.dataset.openSheetLane || null;
    const closeBtn = dlg.querySelector('.sheet-actions [data-close]') || dlg.querySelector('[data-close]');
    const tlTab = viewBar ? viewBar.querySelector('[data-th-view="timeline"]') : null;
    gm.renderGantt(document, ganttHost, TH.timeline, {
      onJump: jumpFromTimeline,
      onFocusClose: () => { if (closeBtn) closeBtn.focus(); },
      onFocusTabs: () => { const tb = $('th-view-bar')?.querySelector('[aria-selected="true"]'); if (tb) tb.focus(); },
      renderAvatar: (p) => avatar(p, 'xs', { status: null, inline: true }),
      renderProviderIcon: (provider, size) => prov(provider, size || 12, null),
      isPhone: isCompact,
      openSheetLane,
    });
    TH.ganttRendered = { timeline: TH.timeline, sig: ganttSig, phone: isPhone, width: ganttHost.clientWidth || 0 };
    $('th-status').textContent = TH.error || '';
    if (gFocus) {
      let nextG = null;
      if (gFocus.kind === 'sheet') {
        nextG = ganttHost.querySelector('.tg-sheet .tg-sheet-close') || ganttHost.querySelector('.tg-lane-btn');
      } else if (gFocus.kind === 'bar') {
        nextG = ganttHost.querySelector(`.tg-bar[data-lane="${gFocus.lane}"][data-span="${gFocus.span}"]`) || ganttHost.querySelector('.tg-bar');
      } else if (gFocus.kind === 'lane') {
        const btns = ganttHost.querySelectorAll('.tg-lane-btn');
        nextG = btns[gFocus.idx] || btns[0];
      }
      if (nextG && nextG.focus) nextG.focus({ preventScroll: true });
    } else if (prevView !== 'timeline' && (document.activeElement === box || document.activeElement === document.body)) {
      if (tlTab && tlTab.focus) tlTab.focus({ preventScroll: true });
    }
    return;
  }

  TH.ganttRendered = null;
  if (dlBtn) dlBtn.hidden = true;
  if (ganttHost) { delete ganttHost.dataset.openSheetLane; clear(ganttHost); ganttHost.hidden = true; }
  if (gm) gm.updateDialogHeader(document, TH.timeline, 'log');
  $('th-title').textContent = 'Execution timeline';
  $('th-task').hidden = false;
  if (TH.title) $('th-task').textContent = TH.projectName ? `${TH.title} · ${TH.projectName}` : TH.title;
  if (sumBox) sumBox.hidden = false;
  if (box) box.hidden = false;

  if (sumBox) {
    const aeSum = document.activeElement;
    let sumFocus = null;
    if (aeSum && sumBox.contains(aeSum)) {
      if (aeSum.classList.contains('tl-seg') && aeSum.dataset.stage) {
        sumFocus = { kind: 'seg', stage: aeSum.dataset.stage };
      } else if (aeSum.classList.contains('tl-leg-btn') && aeSum.dataset.stage) {
        sumFocus = { kind: 'leg', stage: aeSum.dataset.stage };
      } else if (aeSum.classList.contains('tl-leg-reset')) {
        sumFocus = { kind: 'reset' };
      }
    }
    clear(sumBox);
    if (tl && TH.timeline) {
      sumBox.append(tl.renderKpiStrip(document, TH.timeline));
      const bar = tl.renderPhaseBar(document, TH.timeline, TH.stageFilter, (stage) => {
        TH.stageFilter = stage || 'all';
        TH.page = null;
        renderTaskHistory();
      });
      if (bar.childNodes.length) sumBox.append(bar);
    }
    if (sumFocus) {
      let nextFocus = null;
      if (sumFocus.kind === 'seg') {
        nextFocus = sumBox.querySelector(`.tl-seg[data-stage="${CSS.escape(sumFocus.stage)}"]`);
      } else if (sumFocus.kind === 'leg') {
        nextFocus = sumBox.querySelector(`.tl-leg-btn[data-stage="${CSS.escape(sumFocus.stage)}"]`);
      } else if (sumFocus.kind === 'reset') {
        nextFocus = sumBox.querySelector('.tl-leg-reset') || sumBox.querySelector('.tl-leg-btn');
      }
      if (nextFocus) nextFocus.focus({ preventScroll: true });
    }
  }
  if (originHost) {
    clear(originHost);
    const originNode = tl && TH.timeline ? tl.renderOriginAnchor(document, TH.timeline, {
      onJumpMessage: jumpFromTimeline,
      formatTime: fullTime,
    }) : null;
    originHost.hidden = !originNode;
    if (originNode) originHost.append(originNode);
  }
  if (copyBtn) copyBtn.hidden = isGuest() || !TH.timeline || !TH.entries.length;

  const ae = document.activeElement;
  const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  const top = box.scrollTop;
  clear(box);
  const allItems = B.timeline(TH.entries);
  const items = TH.stageFilter && TH.stageFilter !== 'all'
    ? allItems.filter((it) => it.entry.stage === TH.stageFilter)
    : allItems;
  const totalPages = Math.max(1, Math.ceil(items.length / B.LIST_PAGE_SIZE));
  const wantPage = TH.page == null ? totalPages : Math.max(1, Math.min(TH.page, totalPages));
  const paged = B.paginate(items, wantPage, B.LIST_PAGE_SIZE);
  const merged = historyPeopleState();
  const fresh = (p) => (p && p.id != null && merged.byId.get(String(p.id))) || agentById(p && p.id) || p;
  box.setAttribute('aria-busy', TH.loading && !items.length ? 'true' : 'false');
  if (!items.length) {
    if (!TH.loading && TH.lazyErr) {
      const li = h('li', { class: 'th-empty' });
      renderLazyError(li, () => loadTaskHistory(false), TH.lazyErr);
      box.append(li);
    } else {
      box.append(h('li', { class: 'th-empty', text: TH.loading ? 'Loading the timeline…' : TH.error ? ''
        : TH.stageFilter !== 'all' ? 'No timeline events match this stage filter.'
        : 'No history yet. This task predates the timeline; changes and milestones from now on appear here.' }));
    }
  }
  for (const { entry: e, current } of paged.items) {
    const ppl = B.entryPeople(e);
    const workers = ppl.workers.map(fresh);
    const poster = ppl.poster ? fresh(ppl.poster) : null;
    const posterRetired = poster ? personRetired(poster) : false;
    const st = e.stage || 'note';
    const stagePill = tl ? h('span', { class: 'pill th-stage-pill is-' + st, text: tl.stageLabel(st) }) : null;
    const verdictPill = tl && e.verdict
      ? h('span', { class: 'pill th-verdict-pill is-' + tl.verdictTone(e.verdict), text: tl.verdictLabel(e.verdict) })
      : null;
    const showDelta = tl && e.delta_sec != null && (e.delta_sec > 0 || (TH.timeline && TH.timeline.origin));
    const deltaNode = showDelta
      ? h('span', { class: 'th-delta tnum', 'aria-label': `${tl.formatDurationAria(e.delta_sec)} after previous step`,
        text: tl.formatDelta(e.delta_sec) })
      : null;
    const detailText = e.detail ? String(e.detail) : '';
    const detailNode = detailText
      ? ((detailText.length > 280 || detailText.split('\n').length > 4)
        ? h('details', { class: 'th-detail-fold' },
          h('summary', { text: 'Details' }),
          h('p', { class: 'th-detail' }, ...renderHistoryText(detailText, merged.list)))
        : h('p', { class: 'th-detail' }, ...renderHistoryText(detailText, merged.list)))
      : null;
    const evidenceNode = tl ? tl.renderEvidenceChips(document, e, {
      guest: isGuest(),
      onJumpMessage: jumpFromTimeline,
      onCopyText: copyFromTimeline,
      enhanceImage: (img) => { if (MOD.pop) MOD.pop.enhance(img); },
    }) : null;
    box.append(h('li', { class: 'th-item is-' + e.kind + ' is-stage-' + st + (current ? ' is-current' : ''),
      'data-history-id': e.id, 'data-stage': st, 'aria-current': current ? 'step' : null },
    h('span', { class: 'th-who' + (workers.length > 1 ? ' is-many' : ''), 'aria-hidden': 'true' },
      workers.length ? workers.slice(0, 3).map((w) => avatar(w, 'sm', { retired: personRetired(w) })) : h('span', { class: 'th-dot' })),
    h('div', { class: 'th-body' },
      h('div', { class: 'th-meta' },
        current ? h('span', { class: 'pill info th-current', text: 'Current' }) : null,
        stagePill,
        verdictPill,
        h('span', { class: 'pill th-kind-pill', text: B.historyKindLabel(e.kind) }),
        e.status ? h('span', { class: 'th-status', text: stateLabel(TASK_STATES, e.status) }) : null,
        h('time', { datetime: new Date((e.created_at || 0) * 1000).toISOString(), 'data-tip': fullTime(e.created_at),
          text: fullTime(e.created_at) }),
        deltaNode),
      h('p', { class: 'th-summary' }, ...renderHistoryText(e.summary, merged.list)),
      B.handoffLine(e) ? h('p', { class: 'th-handoff' }, ...renderHandoffNodes(e.handoff, fresh)) : null,
      detailNode,
      evidenceNode,
      workers.length || (ppl.showPoster && poster) ? h('div', { class: 'th-byline' },
        workers.length ? h('span', { class: 'th-workers' }, ...renderWorkerNames(workers)) : null,
        ppl.showPoster && poster ? h('span', { class: 'th-posted' + (posterRetired ? ' is-retired' : ''),
          'data-tip': posterRetired ? `${personLabel(poster)} (Retired)` : null },
        h('span', { class: 'th-posted-label', text: 'Posted by' }),
        avatar(poster, 'xs', { retired: posterRetired }),
        h('span', { class: 'th-poster-name', text: personLabel(poster) })) : null)
        : null)));
  }
  renderPagerSlot('th-pager', paged.page, paged.pages, items.length, B.LIST_PAGE_SIZE, 'Timeline pages',
    (p, dir) => {
      TH.page = p === paged.pages ? null : p;
      renderTaskHistory();
      focusListPager($('th-pager'), dir, box);
    });
  if (pagerDir) focusListPager(pagerBox, pagerDir, box);
  $('th-status').textContent = TH.error || (TH.loading && items.length ? 'Refreshing…' : '');
  box.scrollTop = !TH.loadedOnce || atEnd ? box.scrollHeight : top;
  if (items.length) TH.loadedOnce = true;
}

$('th-view-bar')?.addEventListener('click', (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('[data-th-view]') : null;
  if (!btn) return;
  const next = btn.dataset.thView;
  if (next !== 'timeline' && next !== 'log') return;
  TH.viewPref = next;
  renderTaskHistory();
});

$('th-download-svg')?.addEventListener('click', () => {
  const gm = MOD.gantt;                // ensureTaskGanttAssets() is the only loader and always sets it
  if (gm && TH.timeline) gm.downloadSvg(document, TH.timeline);
});

function scheduleGanttResize() {
  if (TH.taskId == null || !$('task-history-dialog').open || TH.view !== 'timeline') return;
  clearTimeout(TH.resizeTimer);
  TH.resizeTimer = setTimeout(() => { TH.resizeTimer = null; renderTaskHistory(); }, 120);
}

window.addEventListener('resize', scheduleGanttResize);
if (typeof ResizeObserver === 'function' && $('th-gantt')) {
  new ResizeObserver(() => {
    const host = $('th-gantt');
    if (!host || host.hidden || !TH.ganttRendered) return;
    const w = host.clientWidth || 0;
    if (w > 0 && Math.abs((TH.ganttRendered.width || 0) - w) > 1) scheduleGanttResize();
  }).observe($('th-gantt'));
}

$('th-copy-m21')?.addEventListener('click', () => {
  if (!MOD.timeline || !TH.timeline || isGuest()) return;
  const text = MOD.timeline.formatM21Timeline(TH.timeline, { guest: isGuest() });
  copyFromTimeline(text, 'Copied M21 timeline');
});

$('task-history-dialog').addEventListener('close', () => {
  // The close event is queued: when the dialog was already reopened (another task's History right after
  // Escape), this event belongs to the previous opening and must not touch the new one.
  if ($('task-history-dialog').open) return;
  const tid = TH.taskId;
  const jumping = TH.jumping;
  if (TH.abort) TH.abort.abort();
  TH.load += 1;
  clearTimeout(TH.timer);
  clearTimeout(TH.liveTimer);
  clearTimeout(TH.resizeTimer);
  $('task-history-dialog').classList.remove('is-gantt');
  const ganttHost = $('th-gantt');
  if (ganttHost) delete ganttHost.dataset.openSheetLane;
  Object.assign(TH, { taskId: null, projectId: null, projectName: '', timeline: null, abort: null, loading: false,
    lazyErr: null, liveTimer: null, resizeTimer: null, ganttRendered: null, loadedOnce: false, stageFilter: 'all', jumping: false });
  if (tid != null && S.board && !$('main').hidden) trackRecentView();
  // Back to the card's History button (unless closing to jump directly to a timeline evidence message).
  if (!jumping) {
    const back = TH.fromChat ? (tid != null && $('task-strip').dataset.taskId === String(tid) ? $('task-strip') : null)
      : tid != null ? document.querySelector(`.task[data-task-id="${tid}"] [data-act="history"]`) : null;
    if (back) back.focus();
  }
});

$('task-history-dialog').addEventListener('cancel', (ev) => {
  const sheetClose = $('th-gantt')?.querySelector('.tg-sheet .tg-sheet-close');
  if (sheetClose) {
    ev.preventDefault();
    sheetClose.click();
  }
});

// Keyboard route (Tab never moves focus on this board): in Log mode, arrows scroll #th-list and move
// between #th-list and Close; in Timeline mode, chart handles arrows/Enter and Close Up returns to chart.
$('task-history-dialog').addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') {
    const sheetClose = $('th-gantt')?.querySelector('.tg-sheet .tg-sheet-close');
    if (sheetClose) {
      ev.preventDefault();
      ev.stopPropagation();
      sheetClose.click();
    }
    return;
  }
  if (ev.key === 'Tab' && TH.view === 'timeline') {
    ev.preventDefault();
    return;
  }
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
  const tabBtn = ev.target && ev.target.closest ? ev.target.closest('#th-view-bar .tg-tab') : null;
  if (tabBtn) {
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      ev.preventDefault();
      const next = tabBtn.dataset.thView === 'timeline' ? 'log' : 'timeline';
      TH.viewPref = next;
      renderTaskHistory();
      const sel = $('th-view-bar')?.querySelector(`[data-th-view="${next}"]`);
      if (sel) sel.focus();
      return;
    }
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (TH.view === 'timeline') {
        const firstTarget = $('th-gantt')?.querySelector('.tg-bar, .tg-lane-btn') || $('th-gantt');
        if (firstTarget) firstTarget.focus();
      } else {
        $('th-list').focus();
      }
      return;
    }
  }
  if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
  const dlg = $('task-history-dialog');
  const close = dlg.querySelector('.sheet-actions [data-close]') || dlg.querySelector('[data-close]');
  if (TH.view === 'timeline') {
    if (ev.target === close && ev.key === 'ArrowUp') {
      ev.preventDefault();
      const bars = $('th-gantt')?.querySelectorAll('.tg-bar, .tg-lane-btn');
      const last = bars && bars.length ? bars[bars.length - 1] : ($('th-view-bar')?.querySelector('[aria-selected="true"]') || $('th-gantt'));
      if (last) last.focus();
    }
    return;
  }
  const list = $('th-list');
  if (ev.target === list && ev.key === 'ArrowDown' && list.scrollHeight - list.scrollTop - list.clientHeight < 2) {
    ev.preventDefault();
    close.focus();
  } else if (ev.target === close && ev.key === 'ArrowUp') {
    ev.preventDefault();
    list.focus();
  }
});
