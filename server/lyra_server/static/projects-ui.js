// Projects pane, local project/task editors and timeline controller.
'use strict';

async function ensureTaskTimeline() {
  if (MOD.lazy) await MOD.lazy.load('task-timeline');
  MOD.timeline = window.LyraTaskTimeline || null;
  return MOD.timeline;
}

async function ensureTaskGanttAssets() {
  if (MOD.lazy) await MOD.lazy.load('task-gantt');
  MOD.gantt = window.LyraTaskGantt || null;
  return MOD.gantt;
}

function resetProjectDialog(signOut = false) {
  if (signOut) projectDetails = null;
  projectDialogSeq += 1;
  editingProject = null;
  if (typeof memberPickers !== 'undefined') memberPickers.delete('pf-members');
}

function resetTaskDialog() {
  taskDialogSeq += 1;
  taskDialogOpenSeq = null;
  editingTask = null;
  editingTaskVersion = null;
  taskProject = null;
  conflictTask = null;
  taskSavingSeq = null;
  if (typeof stopTaskAssignment === 'function') stopTaskAssignment();
  if (typeof memberPickers !== 'undefined') memberPickers.delete('tf-assignees');
}

function projMax() {
  const available = projectsGrid.clientWidth - (parseFloat(getComputedStyle(projectsGrid).columnGap) || 0) - 460;
  return projectsGrid.clientWidth && mqWide.matches
    ? Math.max(PROJ_LIST.min, Math.min(PROJ_LIST.max, Math.floor(available))) : PROJ_LIST.max;
}

function applyProjWidth() {
  const max = projMax();
  const width = Math.min(S.view.projectListWidth, max);
  projectsGrid.style.setProperty('--proj-w', width + 'px');
  const r = $('proj-resizer');
  if (r) {
    r.setAttribute('aria-valuemax', String(max));
    r.setAttribute('aria-valuenow', String(width));
  }
}

function setProjWidth(width, persist) {
  S.view.projectListWidth = Math.max(PROJ_LIST.min, Math.min(projMax(), Math.round(width)));
  applyProjWidth();
  if (persist) store?.view.patch({ projectListWidth: S.view.projectListWidth });
}

new ResizeObserver(() => { if (S.view) applyProjWidth(); }).observe(projectsGrid);

// Projects, with the task in view: clears a status filter that would hide it, then a calm pulse.
function revealTask(projectId, taskId) {
  const p = (S.board && S.board.projects || []).find((x) => x.id === projectId);
  if (!p) { toast('This project is no longer on the board.', 'bad'); return; }
  const t = (p.tasks || []).find((x) => x.id === taskId);
  if (t && S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && S.view.taskStatusFilter !== t.status) {
    S.view.taskStatusFilter = 'all';
  }
  if (t) {
    const index = projectTaskList(p, S.view.taskStatusFilter).indexOf(t);
    S.view.taskPage = { project: p.id, filter: S.view.taskStatusFilter, page: Math.floor(index / TASK_PAGE_SIZE) + 1 };
  }
  const jump = { id: taskId, at: performance.now() };
  S.taskJump = jump;
  openProjectTab(p);
  setTimeout(() => {
    if (S.taskJump !== jump) return;
    S.taskJump = null;
    $('projects').querySelector('.task.is-jump-target')?.classList.remove('is-jump-target');
  }, TASK_JUMP_MS);
  requestAnimationFrame(() => {
    if (S.taskJump && S.taskJump !== jump) return;
    const row = document.querySelector(`.task[data-task-id="${taskId}"]`);
    if (!row) { toast(`Task #${taskId} is not in this project any more.`, 'bad'); return; }
    row.scrollIntoView({ block: 'center' });
    row.setAttribute('tabindex', '-1');
    row.focus({ preventScroll: true });
  });
}

function projectPill(status) {
  if (!status) return null;
  const cls = { active: 'ok', paused: 'warn', completed: 'info' }[status] || '';
  return h('span', { class: 'pill ' + cls, text: stateLabel(PROJECT_STATES, status) });
}

function projectManager(pm, avFn = avatar) {
  if (!pm) return h('span', { class: 'person muted', text: 'No manager' });
  return h('span', { class: 'person' }, avFn(pm, 'xs'),
    h('span', { class: 'person-name', 'data-tip': pm.display_name, text: pm.display_name }));
}

function avatarRowStack(people, limit, opts) {
  const list = (people || []).filter(Boolean);
  if (!list.length) return null;
  const o = opts || {}, avFn = o.avatarFn || avatar, dec = !!o.decorative;
  // A final face fits in the space a +1 badge would take.
  const shown = list.length === limit + 1 ? list : list.slice(0, limit);
  const rest = list.slice(shown.length);
  const hiddenNames = rest.map(p => p.display_name || p.handle || '').filter(Boolean).join(', ');
  const moreLbl = `${rest.length} ${o.moreLabel || 'more members'}${hiddenNames ? ': ' + hiddenNames : ''}`;
  return h('span', { class: 'avatar-row', 'aria-hidden': dec ? 'true' : null }, shown.map(p => {
    const face = avFn(p, 'xs', dec ? o.avatarOpts : { ...o.avatarOpts, label: p.display_name });
    if (!dec && !face.dataset.tip) face.dataset.tip = face.getAttribute('aria-label') || p.display_name;
    return face;
  }), rest.length ? h('span', { class: 'members-more', text: '+' + rest.length,
    role: dec ? null : 'img', 'data-tip': dec ? null : hiddenNames, 'aria-label': dec ? null : moreLbl }) : null);
}

function projectMemberRow(project, limit, avFn = avatar) {
  const members = (project.members || []).filter(p => p.id !== project.pm?.id);
  return avatarRowStack(members, limit, { avatarFn: avFn, moreLabel: 'more members' });
}

function taskCounts(p) {
  if (p.task_counts) return p.task_counts;
  const c = { total: p.tasks.length };
  TASK_STATES.forEach(([k]) => { c[k] = p.tasks.filter((t) => t.status === k).length; });
  return c;
}

function countBar(counts) {
  const bar = h('span', { class: 'count-bar', role: 'img', 'aria-label':
    TASK_STATES.filter(([k]) => counts[k]).map(([k, l]) => `${counts[k]} ${l.toLowerCase()}`).join(', ') || 'No tasks' });
  if (!counts.total) return bar;
  for (const k of ['done', 'in_review', 'in_progress', 'planning', 'blocked', 'cancelled']) {
    if (!counts[k]) continue;
    const seg = h('span', { class: 'cb-' + k, 'data-tip': `${counts[k]} ${stateLabel(TASK_STATES, k).toLowerCase()}` });
    seg.style.width = (100 * counts[k] / counts.total) + '%';
    bar.append(seg);
  }
  return bar;
}

let projMemoryLoading = false;
function lazyProjectMemorySection(p) {
  if (typeof projectMemorySection === 'function' && window.LyraMemoryNotebook) return projectMemorySection(p);
  const ph = h('section', { class: 'proj-memory memory-section', 'data-project-id': String(p.id) },
    h('p', { class: 'muted', text: 'Loading project memory\u2026' }));
  if (!projMemoryLoading) {
    projMemoryLoading = true;
    ensureMemoryNotebook().then(() => {
      projMemoryLoading = false;
      const box = ph.isConnected ? ph : $('projects')?.querySelector('.proj-detail > section.memory-section[data-project-id]');
      const cur = activeProject();
      if (box && cur && String(cur.id) === box.dataset.projectId && typeof projectMemorySection === 'function') {
        box.replaceWith(projectMemorySection(cur));
        syncProjectMemory();
      }
    }, (err) => {
      projMemoryLoading = false;
      const box = ph.isConnected ? ph : $('projects')?.querySelector('.proj-detail > section.memory-section[data-project-id]');
      if (box) renderLazyError(box, () => {
        const cur = activeProject();
        if (cur && box.isConnected) box.replaceWith(lazyProjectMemorySection(cur));
      }, err);
    });
  }
  return ph;
}

// A refresh (an SSE board reload, a saved task) rebuilds the pane: the keyboard stays on the same control of
// the same task (its History, Edit or status select) or the same project card.
function projectsFocusMark(root) {
  const ae = document.activeElement;
  if (!ae || ae === document.body || !root.contains(ae)) return null;
  const task = ae.closest('.task[data-task-id]');
  const card = ae.closest('.proj-card[data-project-id]');
  const projPager = ae.closest('[data-pager-scope="projects-list"]') ? ae.dataset.pagerDir : null;
  const fedMark = fedProjectsState()?.focusMark?.(ae);
  return { key: ae.dataset.focus, task: task ? task.dataset.taskId : null, row: ae === task,
    card: card ? card.dataset.projectId : null, org: card?.dataset.orgId || null, fedMark,
    pager: ae.closest('[data-task-page-control]')?.dataset.taskPageControl, projPager, filter: ae.dataset.taskFilter,
    act: ae.dataset.act || null, tag: ae.tagName, cls: ae.className, label: ae.textContent };
}

function projectsFocusRestore(root, mark) {
  if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
  if (mark.fedMark) { fedProjectsState()?.restoreFocus?.(root, mark.fedMark); return; }
  if (mark.key?.startsWith('edit-')) {
    const opener = root.querySelector('[data-focus="' + mark.key + '"]');
    if (opener) { opener.focus({preventScroll:true}); return; }
  }
  if (mark.projPager) { focusListPager(root.querySelector('[data-pager-scope="projects-list"]'), mark.projPager, root.querySelector('.proj-card-main')); return; }
  if (mark.pager) { focusTaskPager(root, mark.pager); return; }
  if (mark.filter) { root.querySelector(`[data-task-filter="${CSS.escape(mark.filter)}"]`)?.focus({ preventScroll: true }); return; }
  const host = mark.task ? root.querySelector(`.task[data-task-id="${CSS.escape(mark.task)}"]`)
    : mark.card ? root.querySelector(`.proj-card${mark.org ? `[data-org-id="${CSS.escape(mark.org)}"]` : ''}[data-project-id="${CSS.escape(mark.card)}"]`) : null;
  if (!host) { if (mark.task) focusTaskPager(root); return; }
  if (mark.row) { host.tabIndex = -1; host.focus({ preventScroll: true }); return; }
  const all = Array.from(host.querySelectorAll('button, select, a[href]'));
  const el = (mark.act && host.querySelector(`[data-act="${CSS.escape(mark.act)}"]`))
    || all.find((x) => x.tagName === mark.tag && x.className === mark.cls && x.textContent === mark.label)
    || all.find((x) => x.tagName === mark.tag && x.className === mark.cls);
  if (el) el.focus({ preventScroll: true });
}

// Header create buttons (William's choice E): a "+" square, the label in the tooltip and the accessible name.
// A disabled one says why in its tooltip.
function addButton(label, onclick, disabledWhy) {
  if (isGuest()) return null;
  return h('button', { type: 'button', class: 'add-btn', 'aria-label': label, 'data-tip': disabledWhy || label,
    disabled: !!disabledWhy, onclick }, icon('plus', 18));
}

const TASK_PAGE_SIZE = 10;

function projectTaskList(project, filter, convs = S.convs) {
  return project.tasks.filter(task => filter === 'all' || task.status === filter).sort((a, b) => byTaskActivity(a, b, convs));
}

function taskPagerControls(root) {
  return Array.from(root.querySelectorAll('.task-pager button, .task-pager select')).filter(el =>
    !el.disabled && el.getAttribute('aria-hidden') !== 'true' && el.getClientRects().length);
}

function focusTaskPager(root, key) {
  const controls = taskPagerControls(root);
  const target = controls.find(el => el.closest('[data-task-page-control]').dataset.taskPageControl === key)
    || controls.find(el => el.hasAttribute('aria-current') || el.closest('.task-pager-pick'))
    || root.querySelector('[data-task-filter][aria-pressed="true"]');
  target?.focus({ preventScroll: true });
}

function projectTaskPager(project, filter, page, pages, total, ctx) {
  const first = (page - 1) * TASK_PAGE_SIZE + 1, last = Math.min(page * TASK_PAGE_SIZE, total);
  function change(next, control) {
    if (ctx?.onTaskPage) {
      ctx.onTaskPage(project, filter, next);
    } else {
      S.view.taskPage = { project: project.id, filter, page: next };
      saveView();
      renderProjects();
    }
    const root = $('projects'), pane = root.querySelector('.proj-detail');
    const offset = pane.querySelector('.proj-toolbar .filters').getBoundingClientRect().top
      - pane.getBoundingClientRect().top - pane.clientTop;
    if (offset < 0) pane.scrollBy({ top: offset, behavior: 'instant' });
    if (!B._hoverPaging) focusTaskPager(root, control);
  }
  function step(next) {
    const forward = next > page, label = forward ? 'Next' : 'Previous', key = forward ? 'next' : 'prev';
    const arrow = icon(forward ? 'chevron' : 'back', 16);
    const words = h('span', { class: 'task-pager-step-text', text: label });
    return h('button', { type: 'button', class: 'filter task-pager-step',
      disabled: next < 1 || next > pages, 'aria-label': label + ' page', 'data-task-page-control': key,
      'data-pager-dir': key, 'data-tip': mqFineDesktop.matches ? label + ' page (' + (forward ? 'D' : 'A') + ')' : null,
      onclick: () => change(next, key) }, ...(forward ? [words, arrow] : [arrow, words]));
  }
  const numbers = B.pagerSlots(page, pages).map(n => n
    ? h('button', { type: 'button', class: 'filter task-pager-num', 'aria-label': 'Page ' + n,
        'aria-current': n === page ? 'page' : null, 'data-task-page-control': n, text: n, onclick: () => change(n, String(n)) })
    : h('span', { class: 'task-pager-gap', 'aria-hidden': 'true', text: '…' }));
  const pick = h('select', { 'aria-label': 'Page', onchange: ev => change(Number(ev.target.value), 'pick') },
    Array.from({ length: pages }, (_, i) => h('option', { value: i + 1, selected: i + 1 === page, text: `Page ${i + 1} of ${pages}` })));
  const nav = h('nav', { class: 'task-pager', 'aria-label': 'Task pages',
    'data-page-status': `Page ${page} of ${pages}, tasks ${first} to ${last}` },
    h('div', { class: 'task-pager-row' },
      h('p', { class: 'task-pager-range', text: `${first === last ? last : first + '–' + last} of ${total} tasks` }),
      h('div', { class: 'task-pager-controls' }, step(page - 1), h('span', { class: 'task-pager-pages' }, numbers),
        h('span', { class: 'task-pager-pick', 'data-task-page-control': 'pick' }, pick), step(page + 1))));
  nav.addEventListener('keydown', ev => {
    if ((ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') || ev.altKey || ev.ctrlKey || ev.metaKey) return;
    const controls = taskPagerControls(nav), i = controls.indexOf(ev.target);
    if (i < 0) return;
    ev.preventDefault();
    controls[i + (ev.key === 'ArrowRight' ? 1 : -1)]?.focus({ preventScroll: true });
  });
  return nav;
}

let projectDetails = null;

async function readProject(pid, passive = false) {
  return (await api('GET', passiveRead(`/api/v1/projects/${pid}`, passive))).project;
}

function detailTaskKey(task) {
  return [task.id, task.version, task.updated_at, task.current_work?.id, task.history_count].join(':');
}

function projectDetailsFor(project) {
  if (!project?.tasks.some(t => !('description' in t)) || currentTab() !== 'projects') return null;
  const key = JSON.stringify([project.id, project.access, project.tasks.map(detailTaskKey)]);
  if (projectDetails?.key === key) return projectDetails;
  const detail = { key, tasks: null, error: '' };
  projectDetails = detail;
  readProject(project.id, isGuest()).then((full) => {
    if (detail !== projectDetails) return;
    detail.tasks = new Map(full.tasks.map(t => [detailTaskKey(t), t]));
    renderProjects(true);
  }).catch((e) => {
    if (detail !== projectDetails || e.name === 'AbortError') return;
    detail.error = 'Could not load task details.';
    renderProjects(true);
  });
  return detail;
}

function positionProjectGuests() {
  const pop = $('project-guests-popover'), bd = $('project-guests-backdrop');
  if (!pgState || !pop) return;
  const phone = mqPhone.matches;
  if (bd) bd.hidden = !phone;
  pop.classList.toggle('is-sheet', phone);
  if (phone) { pop.style.left = pop.style.top = ''; return; }
  const r = pgState.anchor?.isConnected && pgState.anchor.getBoundingClientRect?.();
  if (!r) return;
  const w = pop.offsetWidth, hgt = pop.offsetHeight;
  const top = r.bottom + 6 + hgt > innerHeight - 8 && r.top - hgt - 6 >= 8 ? r.top - hgt - 6 : r.bottom + 6;
  pop.style.left = Math.round(Math.max(8, Math.min(r.left, innerWidth - w - 8))) + 'px';
  pop.style.top = Math.round(Math.max(8, Math.min(top, innerHeight - hgt - 8))) + 'px';
}

function stepPgFocus(ev, pop) {
  const k = ev.key, ae = document.activeElement, row = ae?.closest('.pg-row');
  if (!pop || ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing || (ev.shiftKey && k !== 'Tab')) return false;
  const btns = [...pop.querySelectorAll('button')], rows = [...pop.querySelectorAll('.pg-row')];
  const mv = (p, c, d) => { const i = p.indexOf(c); return p[i < 0 ? 0 : (i + d + p.length) % p.length]; };
  let next;
  if (k === 'Tab' || k === 'ArrowLeft' || k === 'ArrowRight') {
    next = mv(k !== 'Tab' && row ? [...row.querySelectorAll('button')] : btns, ae, k === 'ArrowLeft' || ev.shiftKey ? -1 : 1);
  } else if (k === 'Home' || k === 'End' || k === 'ArrowDown' || k === 'ArrowUp') {
    const r = k === 'Home' ? rows[0] : k === 'End' ? rows.at(-1) : mv([null, ...rows], row || null, k === 'ArrowUp' ? -1 : 1);
    next = r?.querySelector(`[data-act="${ae?.dataset.act || 'message'}"]`) || r?.querySelector('button') || btns[0];
  } else return false;
  ev.preventDefault();
  next?.focus();
  return true;
}

function openProjectGuests(project, guests, anchor, focus = true) {
  const pop = $('project-guests-popover');
  if (!pop || !guests.length) return;
  const ae = pop.contains(document.activeElement) ? document.activeElement : null;
  const gid = ae?.closest('.pg-row')?.dataset.guestId, act = ae?.dataset.act;
  const samePid = !focus && pgState?.pid === project.id;
  const prevListTop = samePid ? (pop.querySelector('.pg-list')?.scrollTop || 0) : 0;
  const prevPopTop = samePid ? (pop.scrollTop || 0) : 0;
  if (pgState?.anchor && pgState.anchor !== anchor && pgState.anchor.isConnected) pgState.anchor.setAttribute('aria-expanded', 'false');
  pgState = { pid: project.id, anchor: anchor || null };
  pgState.anchor?.setAttribute('aria-expanded', 'true');
  pop.replaceChildren(
    h('div', { class: 'pinned-pop-head' },
      h('h3', { id: 'project-guests-title', class: 'pinned-pop-title', text: 'Project guests' }),
      h('span', { class: 'pinned-pop-meta muted tnum', text: String(guests.length) }),
      h('button', { type: 'button', class: 'icon-btn pinned-pop-close', 'aria-label': 'Close',
        onclick: () => closeProjectGuests(true) }, icon('close', 15))),
    h('ul', { class: 'pg-list' }, guests.map(({ person, access }) => {
      const label = person.display_name || person.handle || 'Guest';
      return h('li', { class: 'pg-row', 'data-guest-id': String(person.id) },
        avatar(person, 'sm', { status: null }),
        h('span', { class: 'pg-meta' },
          h('span', { class: 'pg-name-row' },
            h('span', { class: 'person-name', text: label }),
            h('span', { class: 'pill pg-access', text: access })),
          person.handle ? h('span', { class: 'pg-handle muted', text: '@' + person.handle }) : null),
        h('span', { class: 'pg-actions' }, (() => {
          const act = (kind, text, fn) => h('button', { type: 'button', class: 'quiet', 'data-act': kind,
            'aria-label': `${text} ${label}`, onclick: fn }, text);
          return [
            act('message', 'Message', () => { closeProjectGuests(false); openWithHuman(person); }),
            S.role === 'owner' ? act('manage', 'Manage', () => {
              closeProjectGuests(false);
              const fn = window.openMyGuest || window.LyraGuestAdmin?.openMyGuest;
              if (typeof fn === 'function') fn(person.id);
              else { setGuestsTab('mine', { focus: false, openPanel: false }); setTab('guests'); }
            }) : null,
          ];
        })()));
    })));
  pop.hidden = false;
  positionProjectGuests();
  const list = pop.querySelector('.pg-list');
  if (samePid) {
    if (prevPopTop) pop.scrollTop = prevPopTop;
    if (list && prevListTop) list.scrollTop = prevListTop;
  }
  const r = !focus && gid ? pop.querySelector(`[data-guest-id="${CSS.escape(gid)}"]`) : null;
  const hit = focus || ae ? (r?.querySelector(`[data-act="${act}"]`) || r?.querySelector('button') || pop.querySelector('button')) : null;
  if (hit) {
    hit.focus({ preventScroll: true });
    if (samePid && r) r.scrollIntoView({ block: 'nearest' });
  }
}

function closeProjectGuests(restore = false) {
  const pop = $('project-guests-popover'), hadFocus = !!pop?.contains(document.activeElement);
  const prev = pgState;
  pgState = null;
  if (prev?.anchor?.isConnected) prev.anchor.setAttribute('aria-expanded', 'false');
  if (pop) { pop.hidden = true; pop.classList.remove('is-sheet'); pop.style.left = pop.style.top = ''; clear(pop); }
  if ($('project-guests-backdrop')) $('project-guests-backdrop').hidden = true;
  if (prev && (restore || hadFocus)) {
    const back = (prev.anchor?.isConnected && prev.anchor) || $('projects')?.querySelector('.project-guests-btn');
    if (back?.getClientRects().length) back.focus({ preventScroll: true });
  }
}

$('project-guests-backdrop')?.addEventListener('click', () => closeProjectGuests(true));
$('project-guests-popover')?.addEventListener('keydown', (ev) => stepPgFocus(ev, ev.currentTarget));
document.addEventListener('pointerdown', (ev) => { if (pgState && !ev.target.closest('#project-guests-popover, .project-guests-btn')) closeProjectGuests(false); });
window.addEventListener('resize', () => { if (pgState) positionProjectGuests(); });
mqPhone.addEventListener('change', () => { if (currentTab() === 'projects') renderProjects(); if (pgState) positionProjectGuests(); });

function projectHumansForDetail(p) {
  const projConv = p.conversation_id != null && S.convs.find((c) => c.id === p.conversation_id);
  const projTaskIds = new Set((p.tasks || []).map((t) => t.id));
  const projGuestSet = new Set((projConv?.guests || []).map((g) => g.id));
  const selfId = viewer().id;
  let owner = null;
  const guests = [];
  for (const person of (S.people || [])) {
    if (!person || person.id == null || person.id === selfId) continue;
    if (person.kind === 'owner') owner = person;
    else if (person.kind === 'guest') {
      const hasProj = projGuestSet.has(person.id) || (person.shared || []).some((s) => s.kind === 'project' && s.id === p.id);
      if (hasProj || (person.shared || []).some((s) => s.kind === 'task' && projTaskIds.has(s.id))) {
        guests.push({ person, access: hasProj ? 'Project' : 'Task' });
      }
    }
  }
  return { owner, guests };
}

function renderProjectCard(p, ctx) {
  ctx = asCtx(ctx);
  const joined = ctx?.mode === 'joined';
  const avFn = joined ? ctx.resolveAvatar : avatar;
  const projAv = joined ? ctx.resolveProjectAvatar(p, 'sm') : projectAvatar(p, 'sm');
  const counts = taskCounts(p);
  const active = ctx?.isActive ? ctx.isActive(p) : S.view.activeProjectId === p.id;
  const card = h('div', { class: 'proj-card' + (active ? ' active' : ''),
    'data-project-id': p.id, 'data-org-id': ctx?.orgId || null,
    'data-tip': p.conversation_id != null ? 'Click for tasks · Middle-click for the project chat' : null,
    onclick: () => {
      if (ctx?.onSelectProject) { ctx.onSelectProject(p); return; }
      S.view.activeProjectId = p.id; S.view.projectView = 'detail'; saveView(); renderProjects(); renderTabs(); trackRecentView();
    } },
    h('button', { type: 'button', class: 'proj-card-main', 'aria-current': active ? 'true' : null },
      h('span', { class: 'proj-card-top' }, projAv, h('span', { class: 'proj-card-name', 'data-tip': p.name, text: p.name }),
        projectPill(p.status)),
      guestTaskNote(p, joined), countBar(counts),
      h('span', { class: 'proj-card-foot' },
        projectManager(p.pm, avFn), projectMemberRow(p, 4, avFn),
        h('span', { class: 'project-counts' },
          h('span', { class: 'tnum', text: `${counts.done || 0}/${counts.total - (counts.cancelled || 0)} done` }),
          counts.blocked ? h('span', { class: 'pill warn', text: counts.blocked + ' blocked' }) : null))),
    joined || (isGuest() && p.access === 'task') ? null : favorites.button('project', p.id, p.name),
    chatButton(p.conversation_id, `${p.name} project`, joinedChatOpts(ctx, p.conversation_id, 'icon-btn proj-chat')));
  if (p.conversation_id != null) {
    B.bindMiddleClick(card, () => (joined ? ctx.onOpenConv(p.conversation_id) : openGroupChat(p.conversation_id)));
  }
  return card;
}

function paintProjects(passive = false) {
  if (!S.board) return;
  const root = $('projects');
  root.querySelector(':scope > .lazy-error')?.remove();
  const fed = fedProjectsState();
  const hasJoined = !!(fed && fed.hasJoinedProjects);
  const isJoined = !!(hasJoined && fed.scope === 'joined');
  const projects = S.board.projects || [];
  if (!isJoined && S.pendingProjectPageId != null && projects.some((p) => p.id === S.pendingProjectPageId)) {
    const syncId = S.pendingProjectPageId;
    S.pendingProjectPageId = null;
    syncActiveProjectPage(syncId);
  }
  const filter = S.view.projectStatusFilter;
  const p = isJoined ? null : activeProject();
  const taskDetails = isJoined ? null : projectDetailsFor(p);
  const signature = JSON.stringify([viewer(), projects, S.view.activeProjectId, filter, S.view.taskStatusFilter,
    taskDetails?.key, taskDetails?.tasks ? Array.from(taskDetails.tasks.keys()) : null, taskDetails?.error,
    S.view.projectView, S.board.favorites, S.board.role_badges, S.board.read_own_ids,
    S.convs.filter(B.isGroup).map(conv => [conv.id, B.ownerUnread(conv, S.view), conv.last?.created_at]),
    fed?.signature || null]);
  const pageKey = () => signature + ':' + (S.view.taskPage?.page || 1) + ':' + (S.projectsPage || 1) + ':' + Number(mqPhone.matches);
  if (passive && root.firstElementChild && paneRenderKeys.get(root) === pageKey()) {
    if (!isJoined && typeof syncProjectMemory === 'function') syncProjectMemory();
    syncOpenHistory();
    return;
  }
  const mark = projectsFocusMark(root);
  const oldPanel = typeof projectMemory !== 'undefined' ? projectMemory.panel : null;
  const memoryFocus = oldPanel && oldPanel.section.contains(document.activeElement) ? document.activeElement : null;
  const memoryScroll = oldPanel?.list.scrollTop;
  const list = document.createDocumentFragment();
  list.append(
    h('div', { class: 'proj-toolbar' }, h('h2', { class: 'pane-title', text: 'Projects' }),
      !isJoined ? addButton('New project', () => openProjectDialog(null)) : null));
  if (!isGuest() && hasJoined) list.append(fed.buildScopeSeg());

  let pagedPage = S.projectsPage || 1;
  let activeProj = p;
  let detailCtx = null;
  let detailObj = taskDetails;
  let activeFilter = filter;
  if (isJoined) {
    activeFilter = fed.projectStatusFilter || 'all';
    list.append(fed.buildJoinedList(PROJECT_STATES));
    activeProj = fed.active?.project || null;
    detailCtx = fed.active?.ctx || null;
    detailObj = null;
  } else {
    list.append(
      h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter projects by status' },
        [['all', 'All']].concat(PROJECT_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
          'aria-pressed': String(filter === k), onclick: () => { S.view.projectStatusFilter = k; S.projectsPage = 1; saveView(); renderProjects(); } }, label))));
    const shown = projects.filter((proj) => filter === 'all' || proj.status === filter);
    const pagedProjects = B.paginate(shown, S.projectsPage || 1, B.LIST_PAGE_SIZE);
    S.projectsPage = pagedPage = pagedProjects.page;
    if (!shown.length) list.append(h('p', { class: 'list-empty', text: projects.length ? 'No projects with this status.' : isGuest() ? 'No projects are shared with you yet.' : 'No projects yet.' }));
    for (const proj of pagedProjects.items) list.append(renderProjectCard(proj, null));
    if (pagedProjects.pages > 1) {
      list.append(h('div', { 'data-pager-scope': 'projects-list' },
        listPagerFor(pagedProjects.page, pagedProjects.pages, shown.length, B.LIST_PAGE_SIZE, 'Project pages',
          (pg, dir) => {
            S.projectsPage = pg;
            renderProjects();
            focusListPager($('projects')?.querySelector('[data-pager-scope="projects-list"]'), dir, $('projects')?.querySelector('.proj-card-main'));
          })));
    }
  }
  const detail = document.createDocumentFragment();
  if (!activeProj) {
    detail.append(h('div', { class: 'conv-empty-state' }, h('div', {},
      h('h2', { class: 'pane-title', text: 'Projects and tasks' }),
      h('p', { text: isGuest() || isJoined ? 'Choose a project to see its tasks.' : 'Choose a project to see its tasks, or create one.' }))));
  }
  const listWrap = root.querySelector('.proj-list-wrap') || h('div', { class: 'proj-list-wrap' });
  const listPane = listWrap.querySelector('.proj-list') || h('div', { class: 'proj-list' });
  let projResizer = listWrap.querySelector('#proj-resizer');
  if (!projResizer) {
    projResizer = h('div', {
      id: 'proj-resizer', class: 'resizer', role: 'separator', 'aria-orientation': 'vertical', tabindex: '0',
      'aria-label': 'Resize projects panel', 'aria-valuemin': String(PROJ_LIST.min),
      'aria-valuemax': String(PROJ_LIST.max), 'aria-valuenow': String(PROJ_LIST.initial),
      'data-tip': 'Drag to resize, double-click to reset',
    });
    wireResizer(projResizer, {
      current: () => Math.min(S.view.projectListWidth, projMax()),
      set: setProjWidth,
      initial: PROJ_LIST.initial,
    });
  }
  const detailPane = root.querySelector('.proj-detail') || h('div', { class: 'proj-detail' });
  let renderedGuests = [];
  B.preserveScroll(root, () => {
    B.preserveScroll(listPane, () => listPane.replaceChildren(list));
    B.preserveScroll(detailPane, () => {
      if (activeProj) {
        const res = renderProjectDetail(activeProj, detailObj, detailCtx);
        renderedGuests = res.guests || [];
        detail.append(res.frag);
      }
      detailPane.replaceChildren(detail);
    });
    if (!listPane.parentNode) listWrap.append(listPane, projResizer);
    if (!listWrap.parentNode) root.append(listWrap, detailPane);
  });
  if (pgState) {
    const newBtn = !isJoined && activeProj && pgState.pid === activeProj.id ? detailPane.querySelector('.project-guests-btn') : null;
    if (!newBtn || !renderedGuests.length) closeProjectGuests(false);
    else openProjectGuests(activeProj, renderedGuests, newBtn, false);
  }
  applyProjWidth();
  const curScope = isJoined ? 'joined' : 'mine';
  if (listPane.dataset.scope !== curScope || listPane.dataset.filter !== activeFilter || listPane.dataset.projPage !== String(pagedPage)) {
    listPane.scrollTop = 0;
  }
  listPane.dataset.scope = curScope;
  listPane.dataset.filter = activeFilter;
  listPane.dataset.projPage = String(pagedPage);
  const detailKey = isJoined
    ? JSON.stringify(['joined', detailCtx?.orgId ?? null, activeProj?.id ?? null, detailCtx?.taskStatusFilter ?? 'all'])
    : JSON.stringify([activeProj?.id ?? null, S.view.taskStatusFilter]);
  if (detailPane.dataset.viewKey !== detailKey) detailPane.scrollTop = 0;
  detailPane.dataset.viewKey = detailKey;
  // Project rows are replaced on refresh. Continue the original pulse on the current row.
  if (!isJoined && S.taskJump) {
    const elapsed = performance.now() - S.taskJump.at;
    const row = detailPane.querySelector(`.task[data-task-id="${CSS.escape(String(S.taskJump.id))}"]`);
    if (row && elapsed < TASK_JUMP_MS) {
      row.classList.add('is-jump-target');
      const pulse = row.getAnimations().find(a => a.animationName === 'lyra-jump-pulse');
      if (pulse) pulse.currentTime = elapsed;
    }
  }
  const pageStatus = $('task-page-status'), announcement = detailPane.querySelector('.task-pager')?.dataset.pageStatus || '';
  if (pageStatus.textContent !== announcement) pageStatus.textContent = announcement;
  root.dataset.view = projectViewMode(fed);
  if (!isJoined && oldPanel?.section.isConnected) {
    oldPanel.list.scrollTop = memoryScroll;
    if (memoryFocus?.isConnected) memoryFocus.focus({ preventScroll: true });
  }
  if (!isJoined && typeof syncProjectMemory === 'function') syncProjectMemory();
  projectsFocusRestore(root, mark);
  paneRenderKeys.set(root, pageKey());
  syncOpenHistory();
}

function guestTaskNote(p, joined = false) {
  return (isGuest() || joined) && p.access === 'task' ? h('span', { class: 'muted', text: 'Only the tasks shared with you' }) : null;
}

function renderProjectDetail(p, detail, ctx) {
  ctx = asCtx(ctx);
  const joined = ctx?.mode === 'joined';
  const readOnly = joined || isGuest();
  const avFn = joined ? ctx.resolveAvatar : avatar;
  const projAv = joined ? ctx.resolveProjectAvatar(p, 'md') : projectAvatar(p, 'md');
  const tf = joined ? (ctx.taskStatusFilter || 'all') : S.view.taskStatusFilter;
  const counts = taskCounts(p);
  const humans = joined ? { owner: null, guests: [] } : projectHumansForDetail(p);
  const guestLimit = mqPhone.matches ? 3 : 4;
  const orgBadge = joined ? ctx.orgBadge?.() : null;
  const descNode = p.description
    ? h('div', { class: 'msg-body' }, joined ? ctx.renderDescription(p.description) : renderBody(p.description))
    : null;
  const frag = document.createDocumentFragment();
  frag.append(h('div', { class: 'proj-head' },
    h('div', { class: 'proj-head-top' },
      h('button', { type: 'button', class: 'proj-back conv-back quiet', 'aria-label': 'Back to projects',
        onclick: () => {
          if (ctx?.onBackToList) { ctx.onBackToList(); return; }
          S.view.projectView = 'list'; saveView(); renderTabs(); trackRecentView();
        } }, icon('back', 18)),
      projAv, h('h2', { class: 'pane-title', text: p.name }), orgBadge, projectPill(p.status),
      chatButton(p.conversation_id, `${p.name} project`, joinedChatOpts(ctx, p.conversation_id, 'ghost', 'Project chat')),
      joined || (isGuest() && p.access === 'task') ? null : favorites.button('project', p.id, p.name),
      readOnly ? null : h('button', { type: 'button', class: 'ghost', 'data-focus': 'edit-project-' + p.id, onclick: ev => { ev.currentTarget.focus(); openProjectDialog(p); } }, 'Edit project')),
    guestTaskNote(p, joined), descNode,
    h('div', { class: 'people' },
      h('span', { class: 'project-manager' }, p.pm ? 'Manager' : null, projectManager(p.pm, avFn)),
      h('span', { class: 'project-members' }, `Members (${(p.members || []).length})`, projectMemberRow(p, 6, avFn)),
      humans.owner ? h('span', { class: 'project-owner' }, 'Owner',
        h('button', { type: 'button', class: 'person person-btn',
          'aria-label': `Message ${humans.owner.display_name}`, 'data-tip': `Message ${humans.owner.display_name}`,
          onclick: () => openWithHuman(humans.owner) },
          avatar(humans.owner, 'xs', { status: null }),
          h('span', { class: 'person-name', text: humans.owner.display_name }))) : null,
      humans.guests.length ? h('button', {
        type: 'button', class: 'project-guests-btn',
        'aria-haspopup': 'dialog', 'aria-controls': 'project-guests-popover',
        'aria-expanded': String(!!(pgState && pgState.pid === p.id)),
        'data-project-id': String(p.id),
        'data-tip': humans.guests.map((g) => g.person.display_name || g.person.handle || 'Guest').join(', '),
        onclick: (ev) => {
          ev.stopPropagation();
          if (pgState && pgState.pid === p.id) closeProjectGuests(true);
          else openProjectGuests(p, humans.guests, ev.currentTarget);
        },
      },
        h('span', { class: 'project-guests-label', text: `Guests (${humans.guests.length})` }),
        avatarRowStack(humans.guests.map((g) => g.person), guestLimit, {
          decorative: true, avatarOpts: { status: null, role: null }, moreLabel: 'more guests',
        }),
        h('span', { class: 'project-guests-chev', 'aria-hidden': 'true' }, icon('chevron', 12))) : null),
    countBar(counts)));
  if (!joined && S.role === 'owner') frag.append(lazyProjectMemorySection(p));
  frag.append(h('div', { class: 'proj-toolbar' },
    h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter tasks by status' },
      [['all', 'All']].concat(TASK_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
        'aria-pressed': String(tf === k), 'data-task-filter': k,
        onclick: () => {
          if (ctx?.onTaskStatusFilter) { ctx.onTaskStatusFilter(k); return; }
          S.view.taskStatusFilter = k; saveView(); renderProjects();
        } },
        label + (k === 'all' ? '' : ` ${counts[k] || 0}`)))),
    readOnly ? null : addButton('New task', () => openTaskDialog(p, null),
      (p.members || []).length ? null : 'Add members before creating tasks')));
  // Task #33 (William): the most recently active task first, whatever its status (the filter chips narrow it).
  const tasks = projectTaskList(p, tf, joined ? ctx.convs : S.convs);
  const saved = joined ? ctx.taskPage : S.view.taskPage;
  const sameList = joined
    ? (saved?.orgId === ctx.orgId && saved?.projectId === p.id && saved.filter === tf)
    : (saved?.project === p.id && saved.filter === tf);
  const { items, page, pages } = B.paginate(tasks, sameList ? saved.page : 1, TASK_PAGE_SIZE);
  if (!joined && (!sameList || saved.page !== page)) {
    S.view.taskPage = { project: p.id, filter: tf, page };
    saveView();
  }
  const list = h('div', { class: 'tasks' });
  if (!joined && detail?.error) list.append(h('p', { class: 'muted' }, detail.error + ' ',
    h('button', { type: 'button', class: 'quiet', onclick: () => {
      projectDetails = null;
      renderProjects();
    } }, 'Retry')));
  if (!tasks.length) list.append(h('p', { class: 'list-empty', text: (p.tasks || []).length ? 'No tasks with this status.' : 'No tasks yet.' }));
  for (const stub of items) {
    const full = !joined ? detail?.tasks?.get(detailTaskKey(stub)) : null;
    const t = full ? { ...stub, description: full.description, current_work: full.current_work } : stub;
    const statusSel = readOnly ? h('span', { class: 'pill ' + taskStatusCls(t.status), text: stateLabel(TASK_STATES, t.status) }) : taskStatusSelect(p, t, { 'data-focus': `task-status-${t.id}` });
    const prio = Math.max(0, Math.min(3, t.priority));
    const leadId = taskLeaderId(t);
    // The leader comes first and carries a "Lead" tag; the others follow in their order.
    const people = (t.assignees || []).slice().sort((x, y) => (y.id === leadId) - (x.id === leadId));
    const row = h('div', { class: 'task is-' + t.status, 'data-task-id': t.id,
      'data-tip': t.conversation_id != null ? 'Middle-click for the task chat' : null },
      h('span', { class: 'prio p' + prio, 'data-tip': 'Priority', text: stateLabel(PRIORITIES, prio) }),
      h('span', { class: 'task-num tnum', 'data-tip': `Task #${t.id}`, text: `#${t.id}` }),
      h('span', { class: 'task-title', text: t.title }),
      h('span', { class: 'task-side' },
        joined ? null : favorites.button('task', t.id, t.title),
        chatButton(t.conversation_id, `${t.title} task`, joinedChatOpts(ctx, t.conversation_id, 'icon-btn task-chat')),
        statusSel,
        historyButton(p, t, ctx),
        readOnly ? null : h('button', { type: 'button', class: 'quiet', 'data-focus': 'edit-task-' + t.id, onclick: ev => { ev.currentTarget.focus(); openTaskDialog(p, t); } }, 'Edit')),
      currentWorkLine(t, ctx),
      t.description || (t.status === 'blocked' && t.blocked_reason) ? h('span', { class: 'task-desc' },
        t.status === 'blocked' && t.blocked_reason ? h('span', { class: 'task-blocked', text: `Blocked: ${t.blocked_reason}` }) : null,
        t.description ? h('span', { text: t.description.slice(0, 180) }) : null) : null,
      h('span', { class: 'task-who' }, people.map((a) => {
        const lead = a.id === leadId;
        const label = lead ? `${a.display_name} leads this task. Chat with ${a.display_name}` : `Chat with ${a.display_name}`;
        return h('span', { class: 'task-person' + (lead ? ' is-lead' : '') },
          readOnly ? avFn(a, 'xs', { label: a.display_name }) : h('button', { type: 'button', 'data-tip': label, 'aria-label': label,
            onclick: () => { const ag = agentById(a.id); if (ag) openWith(ag); } }, avatar(a, 'xs')),
          lead ? h('span', { class: 'lead-tag', 'aria-hidden': 'true', text: 'Lead' }) : null);
      })));
    if (t.conversation_id != null) {
      B.bindMiddleClick(row, () => (joined ? ctx.onOpenConv(t.conversation_id) : openGroupChat(t.conversation_id)));
    }
    list.append(row);
  }
  frag.append(list);
  if (pages > 1) frag.append(projectTaskPager(p, tf, page, pages, tasks.length, ctx));
  return { frag, guests: humans.guests };
}

function taskStatusSelect(project, task, attrs) {
  const select = h('select', { ...attrs, 'aria-label': 'Status of ' + task.title },
    TASK_STATES.map(([value, text]) => h('option', { value, text, selected: value === task.status })));
  select.onchange = () => changeTaskStatus(project, task, select);
  return select;
}

function changeTaskStatus(p, t, sel) {
  if (sel.value === 'blocked') {        // a blocked task needs a reason: ask in the task dialog
    const want = sel.value;
    sel.value = t.status;
    openTaskDialog(p, t, { status: want });
    return;
  }
  patchTask(t, { status: sel.value });
}

function taskConflictMessage(e) {
  return e.data && e.data.error === 'version_conflict'
    ? 'Someone changed this task meanwhile. The latest version is loaded; apply your change again.' : e.message;
}

async function patchTask(t, data) {
  try { await api('PATCH', `/api/v1/tasks/${t.id}`, Object.assign({ expected_version: t.version }, data)); }
  catch (e) { window.alert(taskConflictMessage(e)); }
  schedule({ board: true });
}

let editingProject = null;
let editingTask = null;
let editingTaskVersion = null;      // the version the owner opened; a newer one on the server is a conflict
let taskDialogSeq = 0;              // bumps on open and close: late responses for an older dialog are dropped
let taskDialogOpenSeq = null;       // tracks the seq that actually opened #task-dialog (guards queued close events)
let conflictTask = null;
let taskProject = null;
let taskSavingSeq = null;

let projectDialogSeq = 0, projectSavingSeq = null;
function editProject(p, opener) {
  projectDialogSeq++;
  editingProject = p;
  const agents = (S.board.agents || []).filter(a => a.status === 'admitted');
  paintProjectAvatarRow();
  setMemberPicker('pf-members', agents, p?.members || [], p?.pm_principal_id, false);
  mountWatchdogSlot('pf-watchdog', 'mountProject', p ? 'watchdog_default' in p && { enabled: p.watchdog_default } : !isGuest() && {});
  mountChatNotification('pf', p, opener);
  $('pf-submit').disabled = false;
}

// Task #24: Edit project shows the project's avatar and opens the shared avatar editor for it (saved on
// its own, owner only). A new project gets initials and a stable color; its avatar can be changed once
// it exists. Keyboard (Tab never moves focus): Down from Name reaches Change avatar, Up goes back, Down
// goes on to the description.
function paintProjectAvatarRow() {
  const row = $('pf-avatar-row');
  const p = editingProject ? (projectById(editingProject.id) || editingProject) : null;
  row.hidden = !p;
  if (!p) return;
  clear($('pf-avatar-face')).append(projectAvatar(p, 'lg'));
  $('pf-avatar').setAttribute('aria-label', `Change the avatar of ${p.name}`);
}

$('pf-avatar').addEventListener('click', () => {
  if (editingProject) openProjectAvatarDialog(projectById(editingProject.id) || editingProject);
});

// Back from the avatar editor to Edit project: its preview shows the saved avatar, focus on the button.
$('avatar-dialog').addEventListener('close', () => {
  if (!$('avatar-dialog').classList.contains('is-project') || $('avatar-dialog').open || !$('project-dialog').open) return;
  paintProjectAvatarRow();
  $('pf-avatar').focus();
});

$('project-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (typeof memberPickers === 'undefined' || !memberPickers.has('pf-members')) return;
  const seq = projectDialogSeq;
  if (projectSavingSeq === seq) return;
  const notification = ev.currentTarget._notification?.pending();
  // The notification baseline is taken after loading. Include edits made before it was mounted.
  if (notification?.only && $('pf-name').value === editingProject.name &&
      $('pf-desc').value === (editingProject.description || '')) {
    notification.apply(); $('project-dialog').close(); return;
  }
  const { ids, lead } = memberPickers.get('pf-members');
  const body = { name: $('pf-name').value.trim(), description: $('pf-desc').value.trim() || null,
    pm_principal_id: lead, member_ids: ids.slice() };
  if (!body.name) { $('pf-error').textContent = 'Enter a project name.'; return; }
  Object.assign(body, $('pf-watchdog')._wd?.fields());
  projectSavingSeq = seq;
  try {
    let r;
    if (editingProject) {
      const latest = await freshMemberProject(editingProject.id);
      if (seq !== projectDialogSeq || !$('project-dialog').open) return;
      const before = editingProject.members.map(m => m.id);
      body.member_ids = latest.members.map(m => m.id).filter(id => !before.includes(id) || ids.includes(id));
      for (const id of ids) if (!before.includes(id) && !body.member_ids.includes(id)) body.member_ids.push(id);
      if (lead === editingProject.pm_principal_id && latest.pm_principal_id !== lead) {
        body.pm_principal_id = body.member_ids.includes(latest.pm_principal_id) ? latest.pm_principal_id : null;
      }
      r = await api('PATCH', `/api/v1/projects/${editingProject.id}`, Object.assign(body, { status: $('pf-status').value }));
    }
    else r = await api('POST', '/api/v1/projects', body);
    if (seq !== projectDialogSeq || !$('project-dialog').open) { schedule({ board: true }); return; }
    notification?.apply();
    $('project-dialog').close();
    if (!editingProject || currentTab() === 'projects') {
      S.view.activeProjectId = r.project.id;
      S.pendingProjectPageId = r.project.id;
      S.view.projectView = 'detail';
      saveView();
    }
    schedule({ board: true });
  } catch (e) {
    if (seq !== projectDialogSeq) return;
    $('pf-error').textContent = e.data && e.data.error === 'member_has_sole_task'
      ? 'A member you removed is the only assignee of an unfinished task. Reassign that task first.' : e.message;
  } finally {
    if (projectSavingSeq === seq) projectSavingSeq = null;
  }
});

function mountWatchdogSlot(id, kind, st) {
  const slot = $(id), seq = slot._seq = (slot._seq || 0) + 1;
  slot._wd = null;
  slot.replaceChildren();
  slot.hidden = !st;
  if (st) MOD.lazy.load('task-watchdog').then(() => { if (seq === slot._seq) slot._wd = LyraTaskWatchdog[kind](slot, st); },
    (err) => { if (seq === slot._seq) renderLazyError(slot, () => mountWatchdogSlot(id, kind, st), err); });
}

function editTask(p, t, opener, expectedVersion) {
  taskDialogOpenSeq = ++taskDialogSeq;
  taskProject = projectById(p.id) || p;
  editingTask = t;
  editingTaskVersion = expectedVersion ?? (t ? t.version : null);
  conflictTask = null;
  // The picker enables submit only when a valid leader is selected.
  setMemberPicker('tf-assignees', taskProject.members, t?.assignees || [], t ? taskLeaderId(t) : null, !!t);
  mountWatchdogSlot('tf-watchdog', 'mountTask', t ? t.watchdog :
    'watchdog_default' in taskProject && { enabled: taskProject.watchdog_default });
  mountChatNotification('tf', t, opener);
  if (!t) mountTaskAssignment(taskProject);
}

$('task-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if ($('tf-assignees').inert) return;
  if (typeof memberPickers === 'undefined' || !memberPickers.has('tf-assignees')) return;
  if (taskSavingSeq === taskDialogSeq) return;
  const notification = ev.currentTarget._notification?.pending();
  if (notification?.only && editingTaskVersion === editingTask.version && $('tf-title').value === editingTask.title &&
      $('tf-desc').value === (editingTask.description || '') && $('tf-priority').value === String(editingTask.priority) &&
      $('tf-blocked').value === (editingTask.blocked_reason || '')) {
    notification.apply(); $('task-dialog').close(); return;
  }
  const { ids, lead } = memberPickers.get('tf-assignees');
  const assignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
  const body = { title: $('tf-title').value.trim(), description: $('tf-desc').value.trim() || null,
    status: $('tf-status').value, priority: Number($('tf-priority').value) };
  if (assignment?.auto && !editingTask) {
    if (!assignment.ready || typeof canRouteTask !== 'function' || !canRouteTask(projectById(assignment.pid))) return;
    body.auto_assign = {count:assignment.count, ...intakeFilter(assignment)};
  } else {
    if (!ids.length) { $('tf-error').textContent = 'Select at least one project member.'; return; }
    if (lead == null || !ids.includes(lead)) { $('tf-error').textContent = 'Choose a new leader'; return; }
    Object.assign(body, {assignee_ids:ids, leader_principal_id:lead});
  }
  if (!body.title) { $('tf-error').textContent = 'Enter a task title.'; return; }
  if (body.status === 'blocked') body.blocked_reason = $('tf-blocked').value.trim() || null;
  Object.assign(body, $('tf-watchdog')._wd?.fields());
  const seq = taskDialogSeq;
  const task = editingTask;
  const project = taskProject;
  taskSavingSeq = seq;
  try {
    if (task) {
      await api('PATCH', `/api/v1/tasks/${task.id}`, Object.assign({ expected_version: editingTaskVersion }, body));
    } else {
      await api('POST', `/api/v1/projects/${project.id}/tasks`, body);
      if (seq === taskDialogSeq && S.view.activeProjectId === project.id) {
        if (S.view.taskStatusFilter !== body.status) S.view.taskStatusFilter = 'all';
        S.view.taskPage = { project: project.id, filter: S.view.taskStatusFilter, page: 1 };
        saveView();
      }
    }
    schedule({ board: true });
    if (seq === taskDialogSeq && $('task-dialog').open) {
      notification?.apply();
      $('task-dialog').close();
    }
  } catch (e) {
    if (seq !== taskDialogSeq) return;
    const liveAssignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
    if (e.data?.error === 'no_eligible_candidate' && assignment === liveAssignment && assignment?.auto && body.auto_assign &&
        JSON.stringify(body.auto_assign) === JSON.stringify({count:assignment.count, ...intakeFilter(assignment)})) {
      clearTimeout(assignment.timer);
      assignment.timer = null;
      assignment.generation++;
      showIntakeEmpty(assignment, e.data.matched, e.data.skip_reasons);
    } else if (e.data && e.data.error === 'version_conflict') await showTaskConflict(seq);
    else $('tf-error').textContent = e.message;
  } finally {
    if (taskSavingSeq === seq) taskSavingSeq = null;
  }
});
$('task-dialog').addEventListener('close', () => {
  if (!$('task-dialog').open) {
    if (taskDialogOpenSeq === taskDialogSeq) {
      taskDialogSeq += 1;
      if (typeof stopTaskAssignment === 'function') stopTaskAssignment();
    }
    taskDialogOpenSeq = null;
  }
});

// --- Stage 5F: task timeline ---------------------------------------------------------------
// A task card shows its current work (the newest timeline row) and a History button; the History
// dialog reads the whole timeline (GET /tasks/<id>/history) and keeps it live through SSE "project"
// events for that task. It only reads: agents write the timeline (POST /tasks/<id>/history).

// The session ended: drop every trace of the open timeline and close it without returning focus to the card.
function endTaskHistory() {
  if (TH.abort) TH.abort.abort();
  clearTimeout(TH.timer);
  clearTimeout(TH.liveTimer);
  clearTimeout(TH.resizeTimer);
  TH.load += 1;
  Object.assign(TH, { taskId: null, projectId: null, projectName: '', title: '', timeline: null, entries: [], people: [], abort: null,
    loading: false, error: '', lazyErr: null, liveTimer: null, resizeTimer: null, ganttRendered: null, loadedOnce: false, page: null, stageFilter: 'all', jumping: false,
    view: 'log', viewPref: null });
  const dlg = $('task-history-dialog');
  dlg.classList.remove('is-gantt');
  const kicker = $('th-kicker');
  if (kicker) { kicker.textContent = ''; kicker.hidden = true; }
  $('th-title').textContent = 'Execution timeline';
  const meta = $('th-meta');
  if (meta) { clear(meta); meta.hidden = true; }
  const dlBtn = $('th-download-svg');
  if (dlBtn) dlBtn.hidden = true;
  const viewBar = $('th-view-bar');
  if (viewBar) viewBar.hidden = true;
  const ganttHost = $('th-gantt');
  if (ganttHost) { delete ganttHost.dataset.openSheetLane; clear(ganttHost); ganttHost.hidden = true; }
  $('th-task').hidden = false;
  clear($('th-summary'));
  const originEl = $('th-origin');
  if (originEl) { clear(originEl); originEl.hidden = true; }
  const copyBtn = $('th-copy-m21');
  if (copyBtn) copyBtn.hidden = true;
  clear($('th-list'));
  const thPager = $('th-pager');
  if (thPager) { clear(thPager); thPager.hidden = true; }
  $('th-task').textContent = '';
  $('th-status').textContent = '';
  if (dlg.open) dlg.close();
}

function historyButton(p, t, ctx) {
  ctx = asCtx(ctx);
  if (ctx?.onOpenHistory && t.conversation_id == null) return null;
  const b = B.historyButton(t.history_count, t.title);
  return h('button', { type: 'button', class: 'quiet task-history', 'data-act': 'history', 'aria-label': b.label,
    'data-tip': b.label, onclick: () => (ctx?.onOpenHistory ? ctx.onOpenHistory(p, t) : openTaskHistory(p, t)) },
  h('span', { text: 'History' }), b.count ? h('span', { class: 'count-badge is-muted tnum', 'aria-hidden': 'true', text: String(b.count) }) : null);
}

// The card's "now" line: who is working on the task right now (Task #21), then its current work. A task with
// neither (from before the timeline, nobody on it) has no line at all.
function currentWorkLine(t, ctx) {
  ctx = asCtx(ctx);
  const cw = B.currentWork(t);
  const aw = B.activeWorker(t);
  const who = aw ? (ctx ? aw : (agentById(aw.id) || aw)) : null;
  if (!cw && !who) return null;
  const avFn = ctx?.resolveAvatar || avatar;
  const name = who ? (who.display_name || who.handle || '') : '';
  const face = who ? h('span', { class: 'task-now-who', 'data-tip': `Working now: ${name}` },
    avFn(who, 'xs', { label: `Working now: ${name}` })) : null;
  if (!cw) {
    return h('span', { class: 'task-now', 'data-tip': `Working now: ${name}` }, face,
      h('span', { class: 'task-now-label', text: 'Working now' }), h('span', { class: 'task-now-text', text: name }));
  }
  return h('span', { class: 'task-now', 'data-tip': `Current work: ${cw.summary}` + (who ? ` · ${name} is working on it` : '') },
    face,
    h('span', { class: 'task-now-label', text: 'Current work' }),
    h('span', { class: 'task-now-text', text: cw.summary }),
    cw.at ? h('span', { class: 'task-now-when', 'data-tip': fullTime(cw.at) }, agoNode(cw.at)) : null);
}

function historyTask() {
  const p = ((S.board && S.board.projects) || []).find((x) => x.id === TH.projectId);
  return p ? (p.tasks || []).find((t) => t.id === TH.taskId) || null : null;
}

async function showTaskHistory(current, p, t, fromChat = false) {
  if (!window.renderTaskHistory) {                 // first opening: fetch the lazy bundle (later ones stay synchronous)
    try {
      await ensureTaskTimeline();
      if (!current()) return;
    } catch (e) {
      if (current()) toast(`Couldn't open the timeline: ${e.message || 'network error'}`, 'bad');
      return;
    }
  }
  if (TH.abort) TH.abort.abort();
  clearTimeout(TH.liveTimer);
  TH.load += 1;
  Object.assign(TH, { taskId: t.id, projectId: p.id, projectName: p.name || '', title: t.title, timeline: null, entries: [], people: [],
    loading: true, error: '', lazyErr: null, abort: null, liveTimer: null, ganttRendered: null, loadedOnce: false, fromChat, page: null, stageFilter: 'all', jumping: false, view: 'log' });
  const kicker = $('th-kicker');
  if (kicker) { kicker.textContent = ''; kicker.hidden = true; }
  $('th-title').textContent = 'Execution timeline';
  $('th-task').hidden = false;
  $('th-task').textContent = `${t.title} · ${p.name}`;
  prepareHistoryCI(t, fromChat);
  renderTaskHistory();
  $('task-history-dialog').showModal();
  trackRecentView();
  historyPane().focus();
  loadTaskHistory();
}

// Opening, closing or switching tasks bumps TH.load and aborts the read: a late answer never lands.
async function loadTaskHistory(passive = false) {
  const tid = TH.taskId;
  if (tid == null) return;
  if (TH.abort) TH.abort.abort();
  const seq = ++TH.load;
  const ctl = new AbortController();
  TH.abort = ctl;
  TH.loading = true;
  renderTaskHistory();
  try {
    const [r] = await Promise.all([
      api('GET', passiveRead(`/api/v1/tasks/${tid}/timeline`, passive), undefined, {}, { signal: ctl.signal }),
      ensureTaskTimeline(),
      ensureTaskGanttAssets(),
    ]);
    if (seq !== TH.load || tid !== TH.taskId || !$('task-history-dialog').open) return;
    TH.timeline = r;
    TH.entries = r.entries || [];
    TH.people = r.people || [];
    TH.error = '';
    TH.lazyErr = null;
  } catch (e) {
    if (e.name === 'AbortError' || seq !== TH.load || tid !== TH.taskId) return;
    if (isGuest() && (e.status === 403 || e.status === 404)) { endTaskHistory(); return; }
    if (e.code === 'load_failed' || e.code === 'version_skew') {
      TH.lazyErr = e;
      TH.error = e.code === 'version_skew' ? 'Lyra was updated. Reload to continue.' : "Couldn't load this panel.";
    } else {
      TH.lazyErr = null;
      TH.error = e.status === 404 ? 'This task no longer exists.' : `Could not load the timeline: ${e.message || 'network error'}`;
    }
  }
  TH.loading = false;
  TH.abort = null;
  renderTaskHistory();
  if (!TH.error) syncOpenHistory(false);                // the board moved on while this read was out
}

// The history list and Gantt rendering, its dialog listeners and the Gantt resize hook live in the
// lazy task-timeline bundle (task-history.js, Task #246). openTaskHistory loads it before the dialog opens,
// and every other renderTaskHistory() caller runs only while that dialog is open.

// The board shows a newer row (or more rows) for the open task than the dialog has, from any path (an
// event without a task id, a resync, a POST answer): re-read the timeline. It converges: a read brings
// the dialog level with the board, and a stale board never asks for one.
function historyBehind() {
  const t = historyTask();
  if (!t) return false;
  const top = TH.entries.reduce((m, e) => Math.max(m, Number(e.id) || 0), 0);
  return (!!t.current_work && (Number(t.current_work.id) || 0) > top) || (Number(t.history_count) || 0) > TH.entries.length;
}

function syncOpenHistory(rerender = true) {
  if (TH.taskId == null || !$('task-history-dialog').open) return;
  if (isGuest() && !historyTask()) { endTaskHistory(); seedRecentView(); return; }
  if (TH.loading) return;
  if (historyBehind()) loadTaskHistory(true);
  else if (rerender) renderTaskHistory();
}

// A task change for the open timeline (SSE "project" with its task_id): re-read it, a little later.
function historyEvent(d) {
  if (TH.taskId == null || !$('task-history-dialog').open || d.task_id !== TH.taskId) return;
  clearTimeout(TH.timer);
  TH.timer = setTimeout(() => loadTaskHistory(true), 120);
}

// A task-chat message or delivery state change while the dialog is open: debounced 1.5 s refetch.
function historyActivityEvent(d) {
  if (TH.taskId == null || !$('task-history-dialog').open || d.comment_thread_id != null) return;
  const cid = TH.timeline && TH.timeline.task ? TH.timeline.task.conversation_id : null;
  if (cid == null || d.conversation_id !== cid) return;
  clearTimeout(TH.liveTimer);
  TH.liveTimer = setTimeout(() => { TH.liveTimer = null; loadTaskHistory(true); }, 1500);
}

// Someone else saved first: show their version next to the owner's unsaved edits. Saving again
// is then a deliberate overwrite of exactly that version.
async function showTaskConflict(seq) {
  const restoreFocus = retainEditorFocus($('tf-title'), $('tf-error'), $('tf-submit'), $('tf-assignees'), $('tf-conflict'));
  $('tf-error').textContent = 'Loading latest version…';
  $('tf-conflict').hidden = true;
  $('tf-submit').disabled = true;
  $('tf-assignees').inert = true;
  const taskId = editingTask.id;
  let latest;
  try {
    latest = await readTask(taskId);
  } catch (e) {
    if (seq !== taskDialogSeq || !$('task-dialog').open) return;
    if (e.status === 404) {
      $('task-dialog').close();
      toast('This task no longer exists.', 'bad');
    } else {
      $('tf-error').textContent = `This task changed elsewhere and the latest version could not be loaded: ${e.message} `;
      $('tf-error').append(h('button', { type: 'button', class: 'ghost', text: 'Retry', onclick: () => {
        if (seq === taskDialogSeq && $('task-dialog').open) showTaskConflict(seq);
      }}));
      restoreFocus($('tf-error').querySelector('button'));
    }
    return;
  }
  if (seq !== taskDialogSeq || !$('task-dialog').open) return;
  $('tf-error').textContent = '';
  $('tf-assignees').inert = false;
  $('tf-submit').disabled = false;
  schedule({ board: true });
  conflictTask = latest;
  editingTaskVersion = latest.version;
  const kv = clear($('tf-conflict-fields'));
  const add = (k, v) => kv.append(h('dt', { text: k }), h('dd', { text: v || 'none' }));
  add('Title', latest.title);
  add('Status', stateLabel(TASK_STATES, latest.status) + (latest.status === 'blocked' && latest.blocked_reason ? `: ${latest.blocked_reason}` : ''));
  add('Priority', stateLabel(PRIORITIES, Math.max(0, Math.min(3, latest.priority))));
  add('Assignees', latest.assignees.map((a) => a.display_name).join(', '));
  const lead = latest.assignees.find((a) => a.id === taskLeaderId(latest));
  add('Leader', lead ? lead.display_name : '');
  add('Description', (latest.description || '').slice(0, 200));
  $('tf-conflict').hidden = false;
  $('tf-submit').textContent = 'Save my version';
  restoreFocus($('tf-use-latest'));
}

$('tf-use-latest').addEventListener('click', () => {
  const t = conflictTask;
  if (!t) return;
  editingTask = t;
  $('tf-title').value = t.title;
  $('tf-desc').value = t.description || '';
  $('tf-status').value = t.status;
  $('tf-priority').value = String(Math.max(0, Math.min(3, t.priority)));
  $('tf-blocked').value = t.blocked_reason || '';
  syncBlockedField();
  taskProject = projectById(taskProject.id) || taskProject;
  setMemberPicker('tf-assignees', taskProject.members, t.assignees, taskLeaderId(t), true);
  mountWatchdogSlot('tf-watchdog', 'mountTask', t.watchdog);
  $('task-form')._notification?.resetRecord();
  $('tf-conflict').hidden = true;
  $('tf-submit').textContent = 'Save task';
  conflictTask = null;
});


function refreshProjectAvatar(id, fields) {
  if (editingProject?.id === id) Object.assign(editingProject, fields);
  paintProjectAvatarRow();
}

function showRecentTask(projectId, taskId) {
  const found = findTaskWithProject(taskId);
  const p = found ? found.project : null;
  const t = found ? found.task : null;
  if (!p || !t) { toast(`Task #${taskId} is not on the board.`, 'bad'); return; }
  S.view.activeProjectId = p.id;
  S.view.projectView = 'detail';
  if (S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && S.view.taskStatusFilter !== t.status) {
    S.view.taskStatusFilter = 'all';
  }
  const index = projectTaskList(p, S.view.taskStatusFilter).indexOf(t);
  S.view.taskPage = { project: p.id, filter: S.view.taskStatusFilter, page: Math.floor(index / TASK_PAGE_SIZE) + 1 };
  S.view.activeTab = 'projects';
  saveView();
  syncActiveProjectPage(p.id);
  renderTabs();
  renderProjects();
  openTaskHistory(p, t);
}
