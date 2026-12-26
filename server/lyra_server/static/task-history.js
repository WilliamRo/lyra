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

const ciTab = h('button', { type: 'button', id: 'th-ci-tab', class: 'tg-tab', role: 'tab',
  'data-th-view': 'ci', 'aria-controls': 'th-ci', text: 'CI', hidden: true });
const ciPane = h('section', { id: 'th-ci', class: 'th-ci', tabindex: '0', role: 'tabpanel',
  'aria-labelledby': ciTab.id, hidden: true });
$('th-view-bar').querySelector('[role="tablist"]').append(ciTab);
$('th-list').after(ciPane);
let historyCI;

function resetHistoryCI() {
  historyCI?.abort?.abort();
  clearTimeout(historyCI?.timer);
  historyCI = null;
  clear(ciPane);
  ciPane.hidden = true;
}

function prepareHistoryCI(task, fromChat) {
  resetHistoryCI();
  if (!isGuest()) historyCI = { task, selected: fromChat && !!task.ci };
}

function historyPane() {
  return TH.view === 'ci' ? ciPane : $('th-list');
}

function historyCIKey() {
  if (!historyCI || isGuest()) return null;
  const summary = (historyTask() || historyCI.task).ci;
  return summary ? summary.id + ':' + summary.updated_at + ':' + (summary.prior_failures || 0) : null;
}

async function readHistoryCI(key) {
  const state = historyCI;
  state.abort?.abort();
  const ctl = new AbortController();
  Object.assign(state, { key, abort: ctl, error: '' });
  try {
    const result = await api('GET', '/api/v1/ci/runs?task_id=' + state.task.id, undefined, {}, { signal: ctl.signal });
    if (state !== historyCI || ctl.signal.aborted || !$('task-history-dialog').open) return;
    state.result = result;
    state.emptyKey = !result.latest.length && !result.runs.length ? key : null;
  } catch (e) {
    if (state !== historyCI || ctl.signal.aborted || !$('task-history-dialog').open) return;
    state.error = e.status === 403 ? 'CI results are unavailable for this task.' : 'Could not load CI results.';
  }
  state.abort = null;
  if (state.emptyKey) renderTaskHistory();
  else if (TH.view === 'ci') renderHistoryCI();
}

const CI_TONE = { Passed: 'ok', Failed: 'bad', Error: 'bad', Flaky: 'warn', 'Timed out': 'warn' };
const CI_PRIOR_INLINE_LIMIT = 5;
function ciBadge(label) {
  return h('span', { class: 'pill th-verdict-pill is-' + (CI_TONE[label] || 'muted'), text: label });
}

function isEarlierCIRun(a, b) {
  return a.updated_at < b.updated_at || (a.updated_at === b.updated_at && a.id < b.id);
}

function priorStatusOf(run) {
  const [st] = ciStatus(run);
  return st === 'Queued' || st === 'Running' ? 'Timed out' : st;
}

function priorFailLabel(count, lastStatus) {
  if (count === 1) {
    if (lastStatus === 'Timed out') return 'After 1 timed out';
    if (lastStatus === 'Error') return 'After 1 error';
    return 'After 1 failed';
  }
  return 'After ' + count + ' failed';
}

function renderPriorFailedRun(prior, currentBranch) {
  const status = priorStatusOf(prior);
  const { counts = { total: 0, passed: 0, failed: 0 }, checks = [] } = prior;
  const ms = prior.finished_at != null && prior.started_at != null ? (prior.finished_at - prior.started_at) * 1000 : null;
  const duration = ms == null ? '' : MOD.timeline.formatDuration(ms / 1000);
  const at = prior.finished_at || prior.updated_at;
  const failedChecks = checks.filter(c => c.state === 'failed' || c.state === 'error');
  const shownChecks = failedChecks.length ? failedChecks
    : status === 'Timed out' ? checks.filter(c => c.state === 'running' || c.state === 'queued') : [];
  const first = failedChecks.find(c => c.excerpt) || checks.find(c => c.excerpt);
  return h('article', { class: 'ci-prior-item', 'data-run-id': String(prior.id) },
    h('div', { class: 'ci-prior-head' },
      ciBadge(status),
      h('span', { class: 'ci-prior-id tnum', text: '#' + prior.id }),
      prior.branch && prior.branch !== currentBranch ? h('code', { class: 'ci-prior-branch', text: prior.branch }) : null,
      counts.total ? h('span', { class: 'muted', text: counts.passed + '/' + counts.total + ' passed'
        + (counts.failed ? ' · ' + counts.failed + ' failed' : '') }) : null,
      h('span', { class: 'muted' }, duration, at ? agoNode(at, duration ? ' · ' : '') : null)),
    shownChecks.length ? h('div', { class: 'ci-checks ci-prior-checks' },
      h('ul', {}, shownChecks.map(check => h('li', {},
        h('span', { text: check.name }), ciBadge(ciStatus(check)[0]),
        h('span', { class: 'muted tnum', text: check.duration_ms == null ? '—'
          : check.duration_ms < 1000 ? check.duration_ms + ' ms' : MOD.timeline.formatDuration(check.duration_ms / 1000) }))))) : null,
    first ? h('div', { class: 'ci-excerpt' },
      h('h4', { text: first.name + ' · First failure' }), h('pre', { text: first.excerpt })) : null);
}

function renderPriorPanel(run, priorInfo) {
  if (!priorInfo || !priorInfo.count) return null;
  const { count, lastStatus, inline, otherBranchLatest, alreadyShown, lastFailureSummary } = priorInfo;
  const warnOnly = count === 1 && lastStatus === 'Timed out';
  const expanded = inline.slice(0, CI_PRIOR_INLINE_LIMIT);
  const overflow = inline.slice(CI_PRIOR_INLINE_LIMIT);
  const items = [];
  for (const p of expanded) items.push(renderPriorFailedRun(p, run.branch));
  if (overflow.length) {
    items.push(h('ul', { class: 'ci-earlier ci-prior-overflow' },
      overflow.map(p => h('li', {}, ciBadge(priorStatusOf(p)), h('span', { class: 'tnum', text: '#' + p.id }),
        p.branch !== run.branch ? h('span', { text: p.branch }) : null, agoNode(p.finished_at || p.updated_at)))));
  }
  for (const p of otherBranchLatest) {
    items.push(h('p', { class: 'ci-prior-note' },
      ciBadge(priorStatusOf(p)), ' ',
      'Run #' + p.id + ' on ', h('code', { text: p.branch }), ' failed earlier on this commit (full details shown below).'));
  }
  if (!expanded.length && !otherBranchLatest.length && alreadyShown.length) {
    items.push(h('p', { class: 'ci-prior-note',
      text: 'Prior failed run' + (alreadyShown.length > 1 ? 's' : '') + ' on ' + run.commit_sha.slice(0, 7) + ' shown above.' }));
  }
  const accounted = inline.length + otherBranchLatest.length + alreadyShown.length;
  if (!items.length && lastFailureSummary) {
    items.push(renderPriorFailedRun(lastFailureSummary, run.branch));
  } else if (count > accounted && accounted > 0) {
    items.push(h('p', { class: 'ci-prior-note',
      text: 'Showing latest ' + accounted + ' of ' + count + ' prior failed runs on this commit.' }));
  }
  return h('div', { class: 'ci-prior-panel' + (warnOnly ? ' is-warn' : '') },
    h('h3', { class: 'ci-prior-heading' },
      count === 1 ? 'Prior failed run on ' : 'Prior failed runs on ',
      h('code', { text: run.commit_sha.slice(0, 7) }),
      count > 1 ? ' (' + count + ')' : ''),
    ...items);
}

function renderCIRun(run, priorInfo) {
  const [status] = ciStatus(run);
  const { counts, checks = [] } = run;
  const ms = run.finished_at != null && run.started_at != null ? (run.finished_at - run.started_at) * 1000 : null;
  const duration = ms == null ? '' : MOD.timeline.formatDuration(ms / 1000);
  const pairs = [
    ['Branch', run.branch, true], ['Commit', run.commit_sha, true], ['Tree', run.tree_sha, true],
    ['Base main', run.base_main_sha, true],
    ['Tier 0', run.tier0_eligible == null ? '—' : run.tier0_eligible ? 'Eligible' : 'Ineligible'],
    ['Cold gzip', run.cold_gzip_bytes == null ? '—' : run.cold_gzip_bytes.toLocaleString() + ' B'],
    ['Audit findings', run.audit_findings ?? '—'],
  ];
  const pins = h('dl', { class: 'ci-pins' }, pairs.flatMap(([label, value, mono]) => [
    h('dt', { text: label }), h('dd', {}, mono ? h('code', { text: value }) : String(value)),
  ]));
  const first = checks.find(c => (c.state === 'failed' || c.state === 'error') && c.excerpt);
  const priorPill = priorInfo && priorInfo.count
    ? h('span', {
      class: 'pill th-verdict-pill is-' + (priorInfo.count === 1 && priorInfo.lastStatus === 'Timed out' ? 'warn' : 'bad') + ' ci-prior-pill',
      text: priorFailLabel(priorInfo.count, priorInfo.lastStatus),
    }) : null;
  return h('section', { class: 'ci-run' },
    h('div', { class: 'ci-run-head' }, ciBadge(status), priorPill,
      h('span', { class: 'muted', text: counts.total ? counts.passed + '/' + counts.total + ' passed'
        + (counts.failed ? ' · ' + counts.failed + ' failed' : '') : '' }),
      h('span', { class: 'muted' }, duration, run.finished_at ? agoNode(run.finished_at, duration ? ' · Finished ' : 'Finished ') : null)),
    pins,
    checks.length ? h('div', { class: 'ci-checks' },
      h('h3', { text: 'Checks' }),
      h('ul', {}, checks.map(check => h('li', {},
        h('span', { text: check.name }), ciBadge(ciStatus(check)[0]),
        h('span', { class: 'muted tnum', text: check.duration_ms == null ? '—'
          : check.duration_ms < 1000 ? check.duration_ms + ' ms' : MOD.timeline.formatDuration(check.duration_ms / 1000) }))))) : null,
    first ? h('div', { class: 'ci-excerpt' },
      h('h3', { text: first.name + ' · First failure' }), h('pre', { text: first.excerpt })) : null,
    renderPriorPanel(run, priorInfo));
}

function renderHistoryCI() {
  const state = historyCI;
  const key = historyCIKey();
  if (!key) return;
  if (state.key !== key) readHistoryCI(key);
  clearTimeout(state.timer);
  const top = ciPane.scrollTop;
  clear(ciPane);
  ciPane.setAttribute('aria-busy', state.abort ? 'true' : 'false');
  if (state.error) {
    ciPane.append(h('p', { class: 'muted', role: 'status', text: state.error }));
  }
  if (!state.result) {
    if (!state.error) ciPane.append(h('p', { class: 'muted', role: 'status', text: 'Loading CI results…' }));
    return;
  }
  const { latest, runs, prior_failed_runs: extraPriors = [] } = state.result;
  const reports = latest.length ? latest : runs.slice(0, 1);
  const detailMap = new Map();
  for (const run of [...runs, ...extraPriors]) {
    if (!detailMap.has(run.id)) detailMap.set(run.id, run);
  }
  const allRuns = [...detailMap.values()].sort((a, b) => (b.updated_at - a.updated_at) || (b.id - a.id));
  const extraPriorIds = new Set(extraPriors.map(r => r.id));
  const latestIds = new Set(reports.map(run => run.id));
  const surfacedIds = new Set();
  const reportNodes = reports.map(summary => {
    const run = detailMap.get(summary.id) || summary;
    let priorInfo = null;
    if (run.state === 'passed') {
      const lastFailId = summary.last_failure?.id;
      const matches = allRuns.filter(p => {
        if (p.id === run.id || p.commit_sha !== run.commit_sha) return false;
        const sameScope = run.task_id != null
          ? p.task_id === run.task_id
          : (p.task_id == null && p.project_id === run.project_id && p.branch === run.branch);
        if (!sameScope || !isEarlierCIRun(p, run)) return false;
        const [pst] = ciStatus(p);
        return pst === 'Failed' || pst === 'Error' || pst === 'Timed out' || extraPriorIds.has(p.id) || p.id === lastFailId;
      });
      const count = Math.max(summary.prior_failures || 0, matches.length);
      if (count > 0) {
        const inline = [], otherBranchLatest = [], alreadyShown = [];
        for (const p of matches) {
          if (latestIds.has(p.id)) otherBranchLatest.push(p);
          else if (surfacedIds.has(p.id)) alreadyShown.push(p);
          else { inline.push(p); surfacedIds.add(p.id); }
        }
        const lastStatus = summary.last_failure ? priorStatusOf(summary.last_failure)
          : (matches[0] ? priorStatusOf(matches[0]) : 'Failed');
        priorInfo = { count, lastStatus, inline, otherBranchLatest, alreadyShown,
          lastFailureSummary: summary.last_failure || null };
      }
    }
    return renderCIRun(run, priorInfo);
  });
  const earlier = runs.filter(run => !latestIds.has(run.id) && !surfacedIds.has(run.id));
  if (reports.length > 1) ciPane.append(h('h3', { text: 'Latest per branch' }));
  ciPane.append(...reportNodes);
  if (earlier.length) {
    ciPane.append(h('h3', { text: 'Earlier runs' }), h('ul', { class: 'ci-earlier' },
      earlier.map(run => h('li', {}, ciBadge(ciStatus(run)[0]), h('code', { text: run.commit_sha.slice(0, 7) }),
        h('span', { text: run.branch }), agoNode(run.updated_at)))));
  }
  ciPane.scrollTop = top;
  const next = Math.min(Infinity, ...[...reports, ...allRuns].map(run => ciStatus(run)[1]).filter(ms => ms > 0));
  if (Number.isFinite(next)) state.timer = setTimeout(() => {
    if (TH.view === 'ci' && $('task-history-dialog').open) renderHistoryCI();
  }, next + 1);
}

// Visual summary + paginated chronological rail, Gantt, or CI report.
function renderTaskHistory() {
  const tl = MOD.timeline;
  const gm = MOD.gantt;                // ensureTaskGanttAssets() is the only loader and always sets it
  const dlg = $('task-history-dialog');
  const hasGantt = !!(TH.timeline && TH.timeline.gantt);
  const prevView = TH.view;
  const ciKey = historyCIKey();
  const hasCI = !!ciKey && historyCI.emptyKey !== ciKey;
  const isCI = hasCI && historyCI.selected;
  const nextView = isCI ? 'ci' : hasGantt && gm ? gm.defaultViewMode(TH.timeline.gantt, TH.viewPref) : 'log';
  const isGantt = nextView === 'timeline';
  TH.view = nextView;

  dlg.classList.toggle('is-gantt', isGantt);
  const viewBar = $('th-view-bar');
  if (viewBar) {
    viewBar.hidden = !hasCI && !(hasGantt && gm);
    ciTab.hidden = !hasCI;
    for (const tab of viewBar.querySelectorAll('[data-th-view]')) {
      if (tab.dataset.thView === 'timeline') tab.hidden = !(hasGantt && gm);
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
  ciPane.hidden = !isCI;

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
  if (isCI) {
    for (const node of [sumBox, originHost, box, pagerBox, copyBtn]) node.hidden = true;
    $('th-status').textContent = '';
    renderHistoryCI();
    return;
  }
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
        e.status ? h('span', { class: 'th-status', text: stateLabel(e.status === 'closed' ? THREAD_STATES : TASK_STATES, e.status) }) : null,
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

function selectHistoryView(next) {
  if (historyCI) historyCI.selected = next === 'ci';
  if (next !== 'ci') TH.viewPref = next;
  renderTaskHistory();
}

$('th-view-bar')?.addEventListener('click', (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('[data-th-view]') : null;
  if (!btn) return;
  selectHistoryView(btn.dataset.thView);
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
  resetHistoryCI();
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
      const tabs = [...$('th-view-bar').querySelectorAll('.tg-tab:not([hidden])')];
      const step = ev.key === 'ArrowRight' ? 1 : -1;
      const next = tabs[(tabs.indexOf(tabBtn) + step + tabs.length) % tabs.length];
      selectHistoryView(next.dataset.thView);
      next.focus();
      return;
    }
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (TH.view === 'timeline') {
        const firstTarget = $('th-gantt')?.querySelector('.tg-bar, .tg-lane-btn') || $('th-gantt');
        if (firstTarget) firstTarget.focus();
      } else {
        historyPane().focus();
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
  const list = historyPane();
  if (ev.target === list && ev.key === 'ArrowDown' && list.scrollHeight - list.scrollTop - list.clientHeight < 2) {
    ev.preventDefault();
    close.focus();
  } else if (ev.target === close && ev.key === 'ArrowUp') {
    ev.preventDefault();
    list.focus();
  } else if (TH.view === 'ci' && ev.target === list && ev.key === 'ArrowUp' && list.scrollTop < 2) {
    ev.preventDefault();
    ciTab.focus();
  }
});
