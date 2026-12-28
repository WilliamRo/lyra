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

// === From app.js (Task #478): only the Projects pane uses these ===

function taskHasActiveWork(task, convId = task?.conversation_id) {
  const activeStatus = !!(task && ['in_progress', 'in_review', 'blocked'].includes(task.status));
  const handoff = !!(task && (task.active_worker || task.active_worker_principal_id));
  const c = convId != null ? { id: convId, kind: 'task' } : null;
  const liveReply = !!(task?.now?.length || (c && threadAnsweringForConv(c, null, task)));
  const wd = task?.watchdog;
  const watchdog = !!(wd && (wd.enabled || wd.state === 'nudged' || wd.state === 'tripped'));
  return { any: activeStatus || handoff || liveReply || watchdog, activeStatus,
    blocked: task?.status === 'blocked', handoff, liveReply, watchdog };
}

const TASK_JUMP_MS = 2000;

// A task's latest activity: its own last change (status, fields), its newest timeline line, or the newest message in
// its task chat, whichever is latest. The board has all three, so no server change is needed (Task #33). A new
// message's SSE event refreshes the board and the conversations together, so Projects re-sorts on its own.
function taskActivity(t, convs = S.convs) {
  const c = t.conversation_id != null ? (convs || []).find((x) => x.id === t.conversation_id) : null;
  return Math.max(t.updated_at || 0, (t.current_work && t.current_work.created_at) || 0,
    (c && c.last && c.last.created_at) || 0, t.created_at || 0);
}

function byTaskActivity(a, b, convs = S.convs) { return taskActivity(b, convs) - taskActivity(a, convs) || b.id - a.id; }

function joinedChatOpts(ctx, cid, cls, text) {
  const o = text ? { cls, text } : { cls };
  return ctx?.mode === 'joined' ? Object.assign(o, { joined: true, unread: ctx.unreadForConv?.(cid) || 0, onOpen: () => ctx.onOpenConv(cid) }) : o;
}

// A chat button for a project or task: the chat icon, an optional label and the unread count.
function chatButton(convId, name, opts) {
  const o = opts || {};
  if (o.joined && convId == null) return null;
  if (!o.joined && isGuest() && !S.convs.some((c) => c.id === convId) && !(convId != null && S.convArchive.archived_count > 0)) return null;
  const c = !o.joined && convId != null ? S.convs.find((x) => x.id === convId) : null;
  const unread = o.joined ? (Number(o.unread) || 0) : (c ? B.ownerUnread(c, S.view) : 0);
  const label = `Open the ${name} chat` + (unread ? `, ${unread} unread` : '');
  return h('button', { type: 'button', class: (o.cls || 'ghost') + ' chat-btn' + (o.text ? ' ctl-face' : ' ctl-face is-icon') + (unread ? ' has-unread' : ''),
    'aria-label': o.text ? null : label, 'data-tip': o.title || label, disabled: !o.joined && convId == null, 'data-conv-id': convId,
    onclick: (ev) => { ev.stopPropagation(); o.onOpen ? o.onOpen(convId) : openGroupChat(convId); } },
  icon('chat', 16), o.text ? h('span', { text: o.text }) : null,
  unread ? h('span', { class: 'count-badge', 'aria-hidden': o.text ? null : 'true', text: unread > 99 ? '99+' : String(unread) }) : null);
}

let activeConvertFlow = null;

function resetProjectDialog(signOut = false) {
  if (signOut) projectDetails = null;
  projectDialogSeq += 1;
  editingProject = null;
  if ($('task-convert-dialog')?.open) {
    convertReturnOpener = false;
    activeConvertFlow = null;
    $('task-convert-dialog').close();
  }
  if (typeof memberPickers !== 'undefined') memberPickers.delete('pf-members');
  projectRefusedIds = null;
}

let partialRestoreTask = null;

function resetTaskDialog() {
  taskDialogSeq += 1;
  taskDialogOpenSeq = null;
  editingTask = null;
  editingTaskVersion = null;
  taskProject = null;
  conflictTask = null;
  partialRestoreTask = null;
  taskSavingSeq = null;
  const note = $('tf-convert-note');
  if (note) { note.hidden = true; delete note.dataset.hasLiveReply; clear(note); }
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
function revealTask(projectId, taskId, { focus = true } = {}) {
  const p = (S.board && S.board.projects || []).find((x) => x.id === projectId);
  if (!p) { toast('This project is no longer on the board.', 'bad'); return; }
  const t = (p.tasks || []).find((x) => x.id === taskId);
  if (t && S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && (B.isThread(t) || S.view.taskStatusFilter !== t.status)) {
    S.view.taskStatusFilter = 'all';
  }
  if (t) {
    const index = projectTaskList(p, S.view.taskStatusFilter).indexOf(t);
    S.view.taskPage = { project: p.id, filter: S.view.taskStatusFilter, page: Math.floor(index / TASK_PAGE_SIZE) + 1 };
  }
  if (!focus) return openProjectTab(p);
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
  if (Array.isArray(p.tasks) && (p.tasks.length || !p.task_counts?.total)) {
    const tasks = p.tasks.filter((t) => !B.isThread(t));
    const c = { total: tasks.length };
    TASK_STATES.forEach(([k]) => { c[k] = tasks.filter((t) => t.status === k).length; });
    return c;
  }
  if (p.task_counts) return p.task_counts;
  const c = { total: 0 };
  TASK_STATES.forEach(([k]) => { c[k] = 0; });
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
    skelBars('Loading project memory\u2026', 3));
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
  return h('button', { type: 'button', class: 'add-btn ctl-face is-icon', 'aria-label': label, 'data-tip': disabledWhy || label,
    disabled: !!disabledWhy, onclick }, icon('plus', 18));
}

const TASK_PAGE_SIZE = 10;

function projectTaskList(project, filter, convs = S.convs) {
  return project.tasks
    .filter((task) => filter === 'all' || (!B.isThread(task) && task.status === filter))
    .sort((a, b) => byTaskActivity(a, b, convs));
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
    return h('button', { type: 'button', class: 'filter task-pager-step ctl-face',
      disabled: next < 1 || next > pages, 'aria-label': label + ' page', 'data-task-page-control': key,
      'data-pager-dir': key, 'data-tip': mqFineDesktop.matches ? label + ' page (' + (forward ? 'D' : 'A') + ')' : null,
      onclick: () => change(next, key) }, ...(forward ? [words, arrow] : [arrow, words]));
  }
  const numbers = B.pagerSlots(page, pages).map(n => n
    ? h('button', { type: 'button', class: 'filter task-pager-num ctl-face', 'aria-label': 'Page ' + n,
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

// Task #353: a joined project's full read (made by federation.js from its org) in this detail shape, once per read.
const joinedDetailShapes = new WeakMap();
function joinedDetailObj(d) {
  if (!d) return null;
  let o = joinedDetailShapes.get(d);
  if (!o || o.loaded !== !!d.project || o.error !== d.error) {
    o = { key: d.key, tasks: d.project ? new Map((d.project.tasks || []).map(t => [detailTaskKey(t), t])) : null,
      error: d.error, loaded: !!d.project };
    joinedDetailShapes.set(d, o);
  }
  return o;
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
  const phone = isPhoneViewport();
  if (bd) bd.hidden = !phone;
  pop.classList.toggle('is-sheet', phone);
  if (phone) { pop.style.left = pop.style.top = ''; return; }
  const r = pgState.anchor?.isConnected && pgState.anchor.getBoundingClientRect?.();
  if (!r) return;
  const vv = window.visualViewport;
  const okVv = vv && Math.abs((vv.scale || 1) - 1) < 0.01;
  const vTop = okVv ? Math.max(0, Math.round(vv.offsetTop || 0)) : 0;
  const vLeft = okVv ? Math.max(0, Math.round(vv.offsetLeft || 0)) : 0;
  const vw = okVv ? Math.round(vv.width || innerWidth) : innerWidth;
  const vh = okVv ? Math.round(vv.height || innerHeight) : innerHeight;
  const w = pop.offsetWidth, hgt = pop.offsetHeight;
  const top = r.bottom + 6 + hgt > vTop + vh - 8 && r.top - hgt - 6 >= vTop + 8 ? r.top - hgt - 6 : r.bottom + 6;
  pop.style.left = Math.round(Math.max(vLeft + 8, Math.min(r.left, vLeft + vw - w - 8))) + 'px';
  pop.style.top = Math.round(Math.max(vTop + 8, Math.min(top, Math.max(vTop + 8, vTop + vh - hgt - 8)))) + 'px';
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
      h('button', { type: 'button', class: 'icon-btn pinned-pop-close ctl-face is-icon', 'aria-label': 'Close',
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
          const act = (kind, text, fn) => h('button', { type: 'button', class: 'quiet ctl-face', 'data-act': kind,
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
window.addEventListener('lyra:kb', () => { if (pgState) positionProjectGuests(); });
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

function restoreFiltersScroll(pane, prevScroll, ensureActive) {
  const bar = pane?.querySelector('.filters');
  if (!bar) return;
  if (prevScroll > 0) bar.scrollLeft = prevScroll;
  if (!ensureActive) return;
  const active = bar.querySelector('.filter[aria-pressed="true"]');
  if (!active || bar.scrollWidth <= bar.clientWidth + 1) return;
  const br = bar.getBoundingClientRect();
  const ar = active.getBoundingClientRect();
  if (!br.width || !ar.width) return;
  const pad = 4;
  if (ar.left < br.left + pad) {
    bar.scrollLeft = Math.max(0, bar.scrollLeft - (br.left + pad - ar.left));
  } else if (ar.right > br.right - pad) {
    bar.scrollLeft += (ar.right - (br.right - pad));
  }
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
    detailObj = joinedDetailObj(fed.active?.detail);
  } else {
    list.append(
      h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter projects by status' },
        [['all', 'All']].concat(PROJECT_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter ctl-face',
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
  const prevListBar = listPane.querySelector('.filters');
  const prevDetailBar = detailPane.querySelector('.filters');
  const prevListFilterScroll = prevListBar?.scrollLeft || 0;
  const prevDetailFilterScroll = prevDetailBar?.scrollLeft || 0;
  const prevListBarVisible = !!(prevListBar && prevListBar.getBoundingClientRect().width > 0);
  const prevDetailBarVisible = !!(prevDetailBar && prevDetailBar.getBoundingClientRect().width > 0);
  const prevScope = listPane.dataset.scope;
  const prevListFilter = listPane.dataset.filter;
  const prevDetailProj = detailPane.dataset.projKey;
  const prevDetailViewKey = detailPane.dataset.viewKey;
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
  const curProjKey = isJoined ? `joined:${detailCtx?.orgId ?? ''}:${activeProj?.id ?? ''}` : String(activeProj?.id ?? '');
  const sameListScope = prevScope === curScope;
  const sameDetailProj = prevDetailProj === curProjKey;
  restoreFiltersScroll(listPane, sameListScope ? prevListFilterScroll : 0,
    !sameListScope || prevListFilter !== activeFilter || !prevListBarVisible);
  restoreFiltersScroll(detailPane, sameDetailProj ? prevDetailFilterScroll : 0,
    !sameDetailProj || prevDetailViewKey !== detailKey || !prevDetailBarVisible);
  detailPane.dataset.projKey = curProjKey;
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
      h('button', { type: 'button', class: 'proj-back conv-back quiet ctl-face is-icon', 'aria-label': 'Back to projects',
        onclick: () => {
          if (ctx?.onBackToList) { ctx.onBackToList(); return; }
          S.view.projectView = 'list'; saveView(); renderTabs(); trackRecentView();
        } }, icon('back', 18)),
      projAv, h('h2', { class: 'pane-title', text: p.name }), orgBadge, projectPill(p.status),
      chatButton(p.conversation_id, `${p.name} project`, joinedChatOpts(ctx, p.conversation_id, 'ghost', 'Project chat')),
      joined || (isGuest() && p.access === 'task') ? null : favorites.button('project', p.id, p.name),
      readOnly ? null : h('button', { type: 'button', class: 'ghost ctl-face', 'data-focus': 'edit-project-' + p.id, onclick: ev => { ev.currentTarget.focus(); openProjectDialog(p); } }, 'Edit project')),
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
        type: 'button', class: 'project-guests-btn ctl-face',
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
      [['all', 'All']].concat(TASK_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter ctl-face',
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
  // A joined project's detail is read from its org (Task #353); Retry reads it again there.
  if (detail?.error) list.append(h('p', { class: 'muted' }, detail.error + ' ',
    h('button', { type: 'button', class: 'quiet ctl-face', onclick: () => {
      if (joined) ctx.onRetryDetail?.(); else projectDetails = null;
      renderProjects();
    } }, 'Retry')));
  if (!tasks.length) list.append(h('p', { class: 'list-empty', text: (p.tasks || []).length ? 'No tasks with this status.' : 'No tasks yet.' }));
  for (const stub of items) {
    const full = detail?.tasks?.get(detailTaskKey(stub)) || null;
    const t = full ? { ...stub, description: full.description, current_work: full.current_work } : stub;
    const thread = B.isThread(t);
    const statusSel = readOnly ? h('span', { class: 'pill ' + taskStatusCls(t.status), text: taskStatusLabel(t) }) : taskStatusSelect(p, t, { 'data-focus': `task-status-${t.id}` });
    const prio = thread ? 1 : Math.max(0, Math.min(3, t.priority ?? 1));
    const leadId = taskLeaderId(t);
    // The leader comes first and carries a "Lead" tag; the others follow in their order.
    const people = (t.assignees || []).slice().sort((x, y) => (y.id === leadId) - (x.id === leadId));
    const row = h('div', { class: 'task is-' + t.status, 'data-task-id': t.id,
      'data-tip': t.conversation_id != null ? `Middle-click for the ${thread ? 'thread' : 'task'} chat` : null },
      thread ? h('span', { class: 'prio is-thread', 'data-tip': 'Thread', text: '∞ Thread' })
        : h('span', { class: 'prio p' + prio, 'data-tip': 'Priority', text: stateLabel(PRIORITIES, prio) }),
      h('span', { class: 'task-num tnum', 'data-tip': `${thread ? 'Thread' : 'Task'} #${t.id}`, text: `#${t.id}` }),
      h('span', { class: 'task-title', text: t.title }),
      h('span', { class: 'task-side' },
        joined ? null : favorites.button('task', t.id, t.title),
        chatButton(t.conversation_id, `${t.title} ${thread ? 'thread' : 'task'}`, joinedChatOpts(ctx, t.conversation_id, 'icon-btn task-chat')),
        statusSel,
        historyButton(p, t, ctx),
        readOnly ? null : h('button', { type: 'button', class: 'quiet ctl-face', 'data-focus': 'edit-task-' + t.id, onclick: ev => { ev.currentTarget.focus(); openTaskDialog(p, t); } }, 'Edit')),
      currentWorkLine(t, ctx),
      t.description || (!thread && t.status === 'blocked' && t.blocked_reason) ? h('span', { class: 'task-desc' },
        !thread && t.status === 'blocked' && t.blocked_reason ? h('span', { class: 'task-blocked', text: `Blocked: ${t.blocked_reason}` }) : null,
        t.description ? h('span', { text: t.description.slice(0, 180) }) : null) : null,
      h('span', { class: 'task-who' }, people.map((a) => {
        const lead = a.id === leadId;
        const label = lead ? `${a.display_name} leads this ${thread ? 'thread' : 'task'}. Chat with ${a.display_name}` : `Chat with ${a.display_name}`;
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
    taskStatesFor(task).map(([value, text]) => h('option', { value, text, selected: value === task.status })));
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
  catch (e) { alertDialog('task', { message: taskConflictMessage(e) }, t.title); }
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
  projectRefusedIds = null;
  syncProjectTabs();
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
  // Save what is on screen now. The picker and Status stay editable while the save is out: read neither after an await.
  const picker = memberPickers.get('pf-members'), lead = picker.lead, submittedIds = picker.ids.slice();
  const status = $('pf-status').value;
  const body = { name: $('pf-name').value.trim(), description: $('pf-desc').value.trim() || null,
    pm_principal_id: lead, member_ids: submittedIds.slice() };
  if (!body.name) { editorError('pf', 'Enter a project name.', 'name'); flagEditorTab('pf', false, $('pf-name'), 'name'); return; }
  Object.assign(body, $('pf-watchdog')._wd?.fields());
  projectSavingSeq = seq;
  try {
    let r;
    if (editingProject) {
      const latest = await freshMemberProject(editingProject.id);
      if (seq !== projectDialogSeq || !$('project-dialog').open) return;
      const before = editingProject.members.map(m => m.id);
      body.member_ids = latest.members.map(m => m.id).filter(id => !before.includes(id) || submittedIds.includes(id));
      for (const id of submittedIds) if (!before.includes(id) && !body.member_ids.includes(id)) body.member_ids.push(id);
      if (lead === editingProject.pm_principal_id && latest.pm_principal_id !== lead) {
        body.pm_principal_id = body.member_ids.includes(latest.pm_principal_id) ? latest.pm_principal_id : null;
      }
      r = await api('PATCH', `/api/v1/projects/${editingProject.id}`, Object.assign(body, { status }));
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
    if (e.data && e.data.error === 'member_has_sole_task') {
      const msg = 'A member you removed is the only assignee of an unfinished task. Reassign that task first.';
      projectRefusedIds = submittedIds.join();
      // Refused for the members that were sent. Already changed meanwhile: say it, but leave the reader where they are.
      if (memberPickers.get('pf-members')?.ids.join() !== projectRefusedIds) editorError('pf', msg);
      else {
        editorError('pf', msg, 'members');
        flagEditorTab('pf', true, pickerFocus('pf'), 'members');
      }
    } else editorError('pf', e.message);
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

function mountTaskWatchdogForKind(kind, t, project) {
  if (kind === 'thread') { mountWatchdogSlot('tf-watchdog', 'mountTask', null); return; }
  const def = project && 'watchdog_default' in project && { enabled: project.watchdog_default };
  const cfg = t && isThread(t)
    ? (t.restore_preview ? { enabled: !!t.restore_preview.watchdog_enabled, idle_sec: t.restore_preview.watchdog_idle_sec } : def)
    : (t ? t.watchdog : def);
  mountWatchdogSlot('tf-watchdog', 'mountTask', cfg);
}

function taskWithLiveActivity(base) {
  if (!base) return base;
  const live = findTaskWithProject(base.id)?.task;
  if (!live) return base;
  return {
    ...base,
    now: live.now?.length ? live.now : base.now,
    conversation_id: base.conversation_id ?? live.conversation_id,
  };
}

function renderTaskConvertNote(taskOverride = null, opts = {}) {
  const note = $('tf-convert-note');
  if (!note) return;
  const prevChecked = !!$('tf-convert-confirm')?.checked;
  const prevHasLiveReply = note.dataset.hasLiveReply === '1';
  clear(note);
  const base = taskOverride || conflictTask || editingTask;
  if (!base) { note.hidden = true; delete note.dataset.hasLiveReply; return; }
  const wasThread = isThread(base);
  const wantKind = $('tf-kind')?.value === 'thread' ? 'thread' : 'task';
  if (wantKind === (wasThread ? 'thread' : 'task')) { note.hidden = true; delete note.dataset.hasLiveReply; return; }
  note.hidden = false;
  const checkTask = taskWithLiveActivity(base);
  const active = taskHasActiveWork(checkTask);
  const gainedLiveReply = !prevHasLiveReply && !!active.liveReply;
  const ackChecked = (opts?.resetAck || gainedLiveReply) ? false : prevChecked;
  note.dataset.hasLiveReply = active.liveReply ? '1' : '';
  const statusVal = $('tf-status').value;
  if (wantKind === 'thread') {
    const shift = B.isActiveTask(base) !== (statusVal === 'open');
    const items = [];
    if (active.activeStatus) items.push(`Current status (${taskStatusLabel(base)}) clears; Target Thread status: ${statusVal === 'closed' ? 'Closed' : 'Open'}.`);
    if (active.handoff) items.push('Active worker handoff detaches without interrupting replies in flight.');
    if (active.liveReply) items.push('A live reply is running and will finish uninterrupted.');
    if (active.watchdog) items.push('Idle reminders turn off while this is a Thread.');
    if (shift) items.push(statusVal === 'closed'
      ? 'Closing removes this item from active Chats (still available under Projects -> All).'
      : 'Opening places this Thread in active Chats.');
    note.append(...[
      h('h3', { text: 'Convert to Thread' }),
      h('p', { text: 'Priority, blocked reason, and idle reminders are saved for restore. Existing replies finish uninterrupted.' }),
      items.length ? h('ul', { class: 'tf-convert-list' }, items.map(t => h('li', { text: t }))) : null,
      active.any ? h('label', { class: 'tf-convert-ack' },
        h('input', { type: 'checkbox', id: 'tf-convert-confirm', checked: ackChecked }),
        ' I understand — convert to Thread') : null,
    ].filter(Boolean));
    return;
  }
  const rp = base.restore_preview;
  const shift = B.isActiveTask(base) !== B.isActiveTask({ kind: 'task', status: statusVal });
  const items = [];
  if (active.liveReply) items.push('A live reply is running and will finish uninterrupted.');
  if (shift) items.push(B.isActiveTask({ kind: 'task', status: statusVal })
    ? 'This restored Task returns to active Chats.'
    : 'Done or cancelled Task status keeps it out of active Chats (still under Projects).');
  if (rp) {
    const dl = h('dl', { class: 'conv-convert-preview' });
    const add = (k, v) => dl.append(h('dt', { text: k }), h('dd', { text: v }));
    add('Status', stateLabel(TASK_STATES, rp.status || 'open'));
    add('Priority', stateLabel(PRIORITIES, rp.priority ?? 1));
    if (rp.blocked_reason) add('Blocked reason', rp.blocked_reason);
    add('Idle reminders', rp.watchdog_enabled ? 'Enabled (starts fresh)' : 'Off');
    note.append(
      h('h3', { text: 'Restore Task settings' }),
      dl,
      h('p', { text: 'No stale worker handoff is re-attached. Existing replies finish uninterrupted.' }));
  } else {
    note.append(
      h('h3', { text: 'Convert Thread to Task' }),
      h('p', { text: 'Created directly as a Thread, so choose Task status, priority, and reminders above before saving. Existing replies finish uninterrupted.' }));
  }
  if (items.length) note.append(h('ul', { class: 'tf-convert-list' }, items.map(t => h('li', { text: t }))));
  if (active.any) {
    note.append(h('label', { class: 'tf-convert-ack' },
      h('input', { type: 'checkbox', id: 'tf-convert-confirm', checked: ackChecked }),
      ' I understand — convert to Task'));
  }
}

$('tf-kind')?.addEventListener('change', () => {
  if (pendingEditor) return; // The eager shell handles changes until the editor is ready.
  const kind = $('tf-kind').value === 'thread' ? 'thread' : 'task';
  partialRestoreTask = null;
  taskError('');
  syncTaskKindShell(kind, editingTask);
  mountTaskWatchdogForKind(kind, editingTask, taskProject || {});
  renderTaskConvertNote();
  syncTaskTabs();
});

// --- Task #345: the editor's tabs --------------------------------------------------------------------------------
const PICKER_ERRORS = ['Choose a new leader', 'Select at least one project member.'];
let taskPickerWasOk = false;
// The one writer of an editor's error line (#tf-error, #pf-error). A local check names its cause (title, convert,
// picker, name, members) so the message goes once that is resolved; server, network and Retry messages carry none.
function editorError(prefix, text, why) {
  const err = $(prefix + '-error');
  err.textContent = text;
  if (why) err.dataset.why = why;
  else delete err.dataset.why;
  return err;
}
const taskError = (text, why) => editorError('tf', text, why);
// Each tab's red dot, and a tagged error, go once what they mark is resolved.
function settleEditorMarks(prefix, resolved) {
  for (const dot of document.querySelectorAll(`#${prefix === 'tf' ? 'task' : 'project'}-form .tf-tabs .tf-err`)) {
    const left = (dot.dataset.why || '').split(' ').filter((w) => w && !resolved[w]);
    if (left.length) dot.dataset.why = left.join(' ');
    else dot.remove();
  }
  const err = $(prefix + '-error');
  if (err.dataset.why && resolved[err.dataset.why]) editorError(prefix, '');
  return err;
}
// The Agents tab counts who is on the task (Auto while auto-assign picks them) and names the leader to screen readers.
// Each tab's red dot goes only once what it marks is resolved. A picker the reader made invalid (no one, or no
// leader) keeps Agents marked and says why next to Save, so a disabled Save is never left unexplained.
function syncTaskTabs() {
  const picker = typeof memberPickers !== 'undefined' ? memberPickers.get('tf-assignees') : null;
  const assignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
  const auto = !editingTask && $('tf-kind').value !== 'thread' && assignment?.auto && assignment.modes?.isConnected;
  const lead = picker && picker.lead != null
    ? (taskProject?.members || []).find((m) => m.id === picker.lead) || agentById(picker.lead) : null;
  $('tf-agent-count').textContent = auto ? 'Auto' : picker ? String(picker.ids.length) : '';
  $('tf-agent-sr').textContent = auto ? ', auto-assign'
    : picker ? `, ${picker.ids.length} selected${lead ? ', led by ' + lead.display_name : ''}` : '';
  const pickerOk = !!(auto || (picker && picker.ids.length && picker.ids.includes(picker.lead)));
  const confirm = $('tf-convert-confirm');
  const resolved = {
    title: !!$('tf-title').value.trim(),
    convert: !confirm || confirm.checked || $('tf-convert-note').hidden,
    picker: pickerOk,
  };
  const err = settleEditorMarks('tf', resolved);
  if (picker && !pickerOk && taskPickerWasOk) {
    if (!err.textContent || err.dataset.why) taskError(PICKER_ERRORS[picker.ids.length ? 0 : 1], 'picker');
    markTaskTab(true, 'picker');
  }
  taskPickerWasOk = taskPickerWasOk || pickerOk;
}
// The auto-assign switch and the picker change on their own handlers; read them after those ran.
for (const ev of ['click', 'keydown']) $('tf-panel-agents').addEventListener(ev, () => syncTaskTabs());
for (const ev of ['input', 'change']) $('task-form').addEventListener(ev, () => syncTaskTabs());

// A problem on the other tab: open that tab at its top, mark it until the problem is resolved, focus the field.
function flagEditorTab(prefix, agents, field, why) {
  markEditorTab(prefix, agents, why);
  showEditorTab(prefix, agents);
  const el = typeof field === 'function' ? field() : field;   // chosen once its tab is open
  el?.focus();
  el?.scrollIntoView({ block: 'nearest' });
}
// The control to land on in a picker: the leader's radio, else the first one the keyboard can reach (a small
// project hides the search), else the Agents tab itself.
const pickerFocus = (prefix) => () => {
  const root = $(prefix === 'tf' ? 'tf-assignees' : 'pf-members');
  const ok = (el) => el && !el.disabled && !el.closest('[hidden], [inert]') && el.getClientRects().length > 0;
  const lead = root.querySelector('.lead-radio[aria-checked="true"]');
  return ok(lead) ? lead : [...root.querySelectorAll('button, input:not([type="hidden"])')].find(ok) || $(prefix + '-tab-agents');
};
const flagTaskTab = (agents, field, why) => flagEditorTab('tf', agents, field, why);
// A required field (the title, the project name) on the closed tab: the browser can only point at it once it is open.
for (const [prefix, why] of [['tf', 'title'], ['pf', 'name']]) {
  $(prefix === 'tf' ? 'task-form' : 'project-form').addEventListener('invalid', (ev) => {
    const panel = ev.target.closest('[role="tabpanel"]');
    if (!panel?.inert) return;
    const err = $(prefix + '-error');
    if (!err.textContent || err.dataset.why) {
      editorError(prefix, prefix === 'pf' ? 'Enter a project name.' : $('tf-kind').value === 'thread' ? 'Enter a thread title.' : 'Enter a task title.', why);
    }
    flagEditorTab(prefix, panel.id.endsWith('agents'), null, why);
  }, true);
}

// --- Task #349: the project editor's tabs -------------------------------------------------------------------------
// The Agents tab counts the members and names the project manager to screen readers. A save the server refused over
// the members ("only assignee of an unfinished task") keeps Agents marked until the member list changes.
let projectRefusedIds = null;
function syncProjectTabs() {
  const picker = typeof memberPickers !== 'undefined' ? memberPickers.get('pf-members') : null;
  const lead = picker ? picker.lead : null;
  // The project manager may be the Owner or another person, not only an agent.
  const pm = lead == null ? null : agentById(lead) || (editingProject?.members || []).find((m) => m.id === lead)
    || (S.board?.owner?.id === lead ? S.board.owner : null);
  $('pf-agent-count').textContent = picker ? String(picker.ids.length) : '';
  $('pf-agent-sr').textContent = picker ? `, ${picker.ids.length} selected${pm ? ', project manager ' + pm.display_name : ''}` : '';
  settleEditorMarks('pf', { name: !!$('pf-name').value.trim(), members: !picker || picker.ids.join() !== projectRefusedIds });
}
for (const ev of ['click', 'keydown']) $('pf-panel-agents').addEventListener(ev, () => syncProjectTabs());
for (const ev of ['input', 'change']) $('project-form').addEventListener(ev, () => syncProjectTabs());
$('tf-status')?.addEventListener('change', () => {
  if (editingTask && !$('tf-convert-note').hidden) renderTaskConvertNote();
});

function editTask(p, t, opener, expectedVersion) {
  taskDialogOpenSeq = ++taskDialogSeq;
  taskPickerWasOk = false;
  taskProject = projectById(p.id) || p;
  editingTask = t;
  editingTaskVersion = expectedVersion ?? (t ? t.version : null);
  conflictTask = null;
  partialRestoreTask = null;
  // The picker enables submit only when a valid leader is selected.
  setMemberPicker('tf-assignees', taskProject.members, t?.assignees || [], t ? taskLeaderId(t) : null, !!t);
  const wantKind = $('tf-kind')?.value === 'thread' ? 'thread' : ($('tf-kind')?.value || (isThread(t) ? 'thread' : 'task'));
  mountTaskWatchdogForKind(wantKind, t, taskProject);
  renderTaskConvertNote();
  mountChatNotification('tf', t, opener);
  if (!t) mountTaskAssignment(taskProject);
  syncTaskTabs();
}

function commitRestoredTaskInEditor(seq, nextTask) {
  const live = findTaskWithProject(nextTask.id)?.task;
  if (live) Object.assign(live, nextTask);
  renderThreadHeader();
  renderConvList();
  if (currentTab() === 'projects') renderProjects(true);
  schedule({ board: true });
  if (seq === taskDialogSeq) {
    editingTask = nextTask;
    editingTaskVersion = nextTask.version;
    conflictTask = null;
    $('tf-conflict').hidden = true;
    $('task-dialog-title').textContent = 'Edit task';
    $('tf-submit').textContent = 'Save task';
    renderTaskConvertNote();
  }
}

$('task-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if ($('tf-assignees').inert) return;
  if (typeof memberPickers === 'undefined' || !memberPickers.has('tf-assignees')) return;
  if (taskSavingSeq === taskDialogSeq) return;
  const wantKind = $('tf-kind')?.value === 'thread' ? 'thread' : 'task';
  const wasThread = isThread(editingTask);
  const serverTask = conflictTask || editingTask;
  const converting = !!(serverTask && (wantKind === 'thread') !== isThread(serverTask));
  if (converting) {
    const checkTask = taskWithLiveActivity(serverTask);
    const activeNow = taskHasActiveWork(checkTask);
    const note = $('tf-convert-note');
    const newLiveReply = !!(activeNow.liveReply && note?.dataset.hasLiveReply !== '1');
    let confirmBox = $('tf-convert-confirm');
    if ((activeNow.any && !confirmBox) || newLiveReply) {
      renderTaskConvertNote(checkTask, { resetAck: newLiveReply });
      confirmBox = $('tf-convert-confirm');
    }
    if (confirmBox && !confirmBox.checked) {
      taskError('Confirm the conversion before saving.', 'convert');
      flagTaskTab(false, confirmBox, 'convert');
      return;
    }
  }
  const notification = ev.currentTarget._notification?.pending();
  if (notification?.only && editingTask && !partialRestoreTask && editingTaskVersion === editingTask.version && !converting &&
      wantKind === (wasThread ? 'thread' : 'task') &&
      $('tf-title').value === editingTask.title &&
      $('tf-desc').value === (editingTask.description || '') &&
      $('tf-status').value === editingTask.status &&
      (wasThread || ($('tf-priority').value === String(editingTask.priority ?? 1) &&
        $('tf-blocked').value === (editingTask.blocked_reason || '')))) {
    notification.apply(); $('task-dialog').close(); return;
  }
  const { ids, lead } = memberPickers.get('tf-assignees');
  const assignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
  let body = { title: $('tf-title').value.trim(), description: $('tf-desc').value.trim() || null };
  if (wantKind === 'task' && assignment?.auto && !editingTask) {
    if (!assignment.ready || typeof canRouteTask !== 'function' || !canRouteTask(projectById(assignment.pid))) return;
    body.auto_assign = {count:assignment.count, ...intakeFilter(assignment)};
  } else {
    if (!ids.length) { taskError(PICKER_ERRORS[1], 'picker'); flagTaskTab(true, pickerFocus('tf'), 'picker'); return; }
    if (lead == null || !ids.includes(lead)) { taskError(PICKER_ERRORS[0], 'picker'); flagTaskTab(true, pickerFocus('tf'), 'picker'); return; }
    Object.assign(body, {assignee_ids:ids, leader_principal_id:lead});
  }
  if (!body.title) {
    taskError(wantKind === 'thread' ? 'Enter a thread title.' : 'Enter a task title.', 'title');
    flagTaskTab(false, $('tf-title'), 'title');
    return;
  }
  let restoreOverrides = null;
  if (wantKind === 'thread') {
    body.kind = 'thread';
    body.status = $('tf-status').value === 'closed' ? 'closed' : 'open';
  } else if (converting && wasThread && editingTask.restore_preview) {
    const rp = editingTask.restore_preview;
    body.kind = 'task';
    restoreOverrides = {};
    if ($('tf-status').value !== (rp.status || 'open')) restoreOverrides.status = $('tf-status').value;
    const prio = Number($('tf-priority').value);
    if (prio !== (rp.priority ?? 1)) restoreOverrides.priority = prio;
    if ($('tf-status').value === 'blocked') {
      const blk = $('tf-blocked').value.trim() || null;
      if (blk !== (rp.blocked_reason || null)) restoreOverrides.blocked_reason = blk;
    }
    const wd = $('tf-watchdog')._wd?.fields?.();
    if (wd && Object.keys(wd).length) Object.assign(restoreOverrides, wd);
    if (Object.keys(restoreOverrides).length) Object.assign(body, restoreOverrides);
    else restoreOverrides = null;
  } else {
    if (converting) body.kind = 'task';
    body.status = $('tf-status').value;
    body.priority = Number($('tf-priority').value);
    if (body.status === 'blocked') body.blocked_reason = $('tf-blocked').value.trim() || null;
    Object.assign(body, $('tf-watchdog')._wd?.fields());
  }
  if (partialRestoreTask && editingTask && !conflictTask && !converting && wantKind === 'task') {
    const diff = {};
    if (body.title !== (editingTask.title || '')) diff.title = body.title;
    if ((body.description || null) !== (editingTask.description || null)) diff.description = body.description;
    const curIds = (editingTask.assignees || []).map((a) => a.id).sort((a, b) => a - b);
    const newIds = ids.slice().sort((a, b) => a - b);
    if (curIds.length !== newIds.length || curIds.some((id, i) => id !== newIds[i]) || lead !== taskLeaderId(editingTask)) {
      diff.assignee_ids = ids;
      diff.leader_principal_id = lead;
    }
    if (body.status !== editingTask.status) diff.status = body.status;
    if (body.priority !== (editingTask.priority ?? 1)) diff.priority = body.priority;
    if (body.status === 'blocked' && (body.blocked_reason || null) !== (editingTask.blocked_reason || null)) {
      diff.blocked_reason = body.blocked_reason;
    }
    const wd = $('tf-watchdog')._wd?.fields?.() || {};
    if ('watchdog_enabled' in wd && wd.watchdog_enabled !== !!editingTask.watchdog?.enabled) diff.watchdog_enabled = wd.watchdog_enabled;
    if ('watchdog_idle_sec' in wd && wd.watchdog_idle_sec !== (editingTask.watchdog?.idle_sec || 900)) diff.watchdog_idle_sec = wd.watchdog_idle_sec;
    if (!Object.keys(diff).length) {
      partialRestoreTask = null;
      notification?.apply();
      $('task-dialog').close();
      return;
    }
    body = diff;
  }
  const seq = taskDialogSeq;
  const session = S.session;
  const task = editingTask;
  const project = taskProject;
  taskSavingSeq = seq;
  let partialRestoreAttempted = null;
  try {
    if (task) {
      let res = await api('PATCH', `/api/v1/tasks/${task.id}`, Object.assign({ expected_version: editingTaskVersion }, body));
      if (restoreOverrides && res?.task) {
        const nextTask = res.task;
        const pendingOverrides = {};
        if ('status' in restoreOverrides && nextTask.status !== restoreOverrides.status) pendingOverrides.status = restoreOverrides.status;
        if ('priority' in restoreOverrides && nextTask.priority !== restoreOverrides.priority) pendingOverrides.priority = restoreOverrides.priority;
        if ('blocked_reason' in restoreOverrides && (nextTask.blocked_reason || null) !== restoreOverrides.blocked_reason) {
          pendingOverrides.blocked_reason = restoreOverrides.blocked_reason;
        }
        if ('watchdog_enabled' in restoreOverrides && !!nextTask.watchdog?.enabled !== !!restoreOverrides.watchdog_enabled) {
          pendingOverrides.watchdog_enabled = restoreOverrides.watchdog_enabled;
        }
        if ('watchdog_idle_sec' in restoreOverrides && nextTask.watchdog?.idle_sec !== restoreOverrides.watchdog_idle_sec) {
          pendingOverrides.watchdog_idle_sec = restoreOverrides.watchdog_idle_sec;
        }
        if (Object.keys(pendingOverrides).length) {
          commitRestoredTaskInEditor(seq, nextTask);
          if (session !== S.session || session === signingOut) return;
          partialRestoreAttempted = nextTask;
          if (seq === taskDialogSeq) partialRestoreTask = nextTask;
          res = await api('PATCH', `/api/v1/tasks/${task.id}`, Object.assign({ expected_version: nextTask.version }, pendingOverrides));
        }
      }
      if (seq === taskDialogSeq) partialRestoreTask = null;
      const live = findTaskWithProject(task.id)?.task;
      if (live && res?.task) Object.assign(live, res.task);
      if (converting || body.kind === 'thread' || isThread(live)) {
        renderThreadHeader();
        renderConvList();
      }
    } else {
      await api('POST', `/api/v1/projects/${project.id}/tasks`, body);
      if (seq === taskDialogSeq && S.view.activeProjectId === project.id) {
        if (body.kind === 'thread' || S.view.taskStatusFilter !== body.status) S.view.taskStatusFilter = 'all';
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
    const wasPartial = !!(partialRestoreAttempted || partialRestoreTask);
    const liveAssignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
    if (e.data?.error === 'no_eligible_candidate' && assignment === liveAssignment && assignment?.auto && body.auto_assign &&
        JSON.stringify(body.auto_assign) === JSON.stringify({count:assignment.count, ...intakeFilter(assignment)})) {
      clearTimeout(assignment.timer);
      assignment.timer = null;
      assignment.generation++;
      showIntakeEmpty(assignment, e.data.matched, e.data.skip_reasons);
    } else if (e.data && e.data.error === 'version_conflict') {
      partialRestoreTask = null;
      await showTaskConflict(seq, wasPartial
        ? 'Converted to Task, but someone updated it before your custom edits were saved. Review the latest version below.'
        : '');
    } else if (wasPartial) {
      partialRestoreTask = editingTask;
      taskError(`Converted to Task (v${editingTask?.version ?? ''}), but your custom edits could not be saved: ${e.message}. Click Save task to retry your edits.`);
    } else {
      taskError(e.message);
    }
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
  return h('button', { type: 'button', class: 'quiet task-history ctl-face', 'data-act': 'history', 'aria-label': b.label,
    'data-tip': b.label, onclick: () => (ctx?.onOpenHistory ? ctx.onOpenHistory(p, t) : openTaskHistory(p, t)) },
  h('span', { text: 'History' }), b.count ? h('span', { class: 'count-badge is-muted tnum', 'aria-hidden': 'true', text: String(b.count) }) : null);
}

// The card's "now" line: who is working on the task right now (Task #21), then its current work. A task with
// neither (from before the timeline, nobody on it) has no line at all.
function currentWorkLine(t, ctx) {
  if (B.isThread(t)) return null;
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
async function showTaskConflict(seq, notice = '') {
  const restoreFocus = retainEditorFocus(taskEditorHome(), $('tf-error'), $('tf-submit'), $('tf-assignees'), $('tf-conflict'));
  taskError('Loading latest version…');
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
      const prefix = notice ? 'Converted to Task, and the latest version could not be loaded' : 'This task changed elsewhere and the latest version could not be loaded';
      taskError(`${prefix}: ${e.message} `);
      $('tf-error').append(h('button', { type: 'button', class: 'ghost ctl-face', text: 'Retry', onclick: () => {
        if (seq === taskDialogSeq && $('task-dialog').open) showTaskConflict(seq, notice);
      }}));
      restoreFocus($('tf-error').querySelector('button'));
    }
    return;
  }
  if (seq !== taskDialogSeq || !$('task-dialog').open) return;
  taskError(notice || '');
  $('tf-assignees').inert = false;
  $('tf-submit').disabled = false;
  schedule({ board: true });
  conflictTask = latest;
  editingTaskVersion = latest.version;
  // Keep the draft inputs, but saving them may now convert newly active work.
  // Require a fresh acknowledgement against the version being replaced.
  editingTask = latest;
  delete $('tf-convert-note').dataset.hasLiveReply;
  clear($('tf-convert-note'));
  renderTaskConvertNote();
  const kv = clear($('tf-conflict-fields'));
  const add = (k, v) => kv.append(h('dt', { text: k }), h('dd', { text: v || 'none' }));
  add('Type', isThread(latest) ? 'Thread' : 'Task');
  add('Title', latest.title);
  add('Status', taskStatusLabel(latest) + (!isThread(latest) && latest.status === 'blocked' && latest.blocked_reason ? `: ${latest.blocked_reason}` : ''));
  if (!isThread(latest)) add('Priority', stateLabel(PRIORITIES, Math.max(0, Math.min(3, latest.priority ?? 1))));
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
  partialRestoreTask = null;
  taskError('');
  const latestKind = isThread(t) ? 'thread' : 'task';
  $('tf-title').value = t.title;
  $('tf-desc').value = t.description || '';
  syncTaskKindShell(latestKind, t);
  taskProject = projectById(taskProject.id) || taskProject;
  setMemberPicker('tf-assignees', taskProject.members, t.assignees, taskLeaderId(t), true);
  syncTaskTabs();
  mountTaskWatchdogForKind(latestKind, t, taskProject);
  renderTaskConvertNote();
  $('task-form')._notification?.resetRecord();
  $('tf-conflict').hidden = true;
  $('tf-submit').textContent = latestKind === 'thread' ? 'Save thread' : 'Save task';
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
  if (S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && (B.isThread(t) || S.view.taskStatusFilter !== t.status)) {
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

let convertFlowSeq = 0;
let convertAbort = null;
let convertReturnOpener = true;

function ensureConvertDialog() {
  let dlg = $('task-convert-dialog');
  if (dlg) return dlg;
  dlg = h('dialog', { id: 'task-convert-dialog', class: 'sheet form-sheet', 'aria-labelledby': 'tcd-title' },
    h('form', { class: 'sheet-form', method: 'dialog' },
      h('h2', { id: 'tcd-title', class: 'pane-title', text: 'Convert' }),
      h('div', { id: 'tcd-body', class: 'conv-confirm-card' }),
      h('p', { id: 'tcd-error', class: 'error', role: 'alert' }),
      h('div', { id: 'tcd-actions', class: 'sheet-actions' })));
  document.body.append(dlg);
  dlg.addEventListener('close', () => {
    convertFlowSeq += 1;
    activeConvertFlow = null;
    if (convertAbort) { convertAbort.abort(); convertAbort = null; }
    const op = dlg._opener;
    const tid = dlg._taskId;
    const ret = convertReturnOpener;
    dlg._opener = null;
    dlg._taskId = null;
    convertReturnOpener = true;
    if (ret && S.me && !$('main').hidden) {
      const target = op?.isConnected ? op
        : (tid != null ? $('conv-header')?.querySelector(`.task-badge-btn[data-task-id="${CSS.escape(String(tid))}"]`) : null);
      if (target) target.focus({ preventScroll: true });
    }
  });
  return dlg;
}

function syncConvertDialogOnBoardUpdate() {
  if (activeConvertFlow && !activeConvertFlow.submitting && !activeConvertFlow.stoppedStale) {
    activeConvertFlow.onBoardUpdate();
  }
}

function runConvertTaskFlow(current, taskOrIntent, opener) {
  if (!taskOrIntent || !current() || isGuest()) return;
  const sourceId = taskOrIntent.id;
  const sourceProjectId = taskOrIntent.project_id ?? null;
  const sourceKind = taskOrIntent.sourceKind || (isThread(taskOrIntent) ? 'thread' : 'task');
  const targetKind = taskOrIntent.targetKind || (sourceKind === 'thread' ? 'task' : 'thread');
  const openingVersion = taskOrIntent.openingVersion ?? taskOrIntent.version ?? null;
  const seq = ++convertFlowSeq;
  let detailSeq = 0;
  if (convertAbort) convertAbort.abort();
  const dlg = ensureConvertDialog();
  dlg._opener = opener || document.activeElement;
  dlg._taskId = sourceId;
  convertReturnOpener = true;
  const isStopped = () => !activeConvertFlow || activeConvertFlow.seq !== seq || activeConvertFlow.stoppedStale;
  const stillLive = () => seq === convertFlowSeq && current() && dlg.open;
  const stillActive = () => stillLive() && !isStopped();
  const stillReading = (myLoadSeq, controller) =>
    stillActive() && myLoadSeq === detailSeq && convertAbort === controller && !controller.signal.aborted;

  function applyUpdatedTask(resTask) {
    const found = findTaskWithProject(sourceId);
    if (found?.task && resTask) Object.assign(found.task, resTask);
    renderThreadHeader();
    renderConvList();
    if (currentTab() === 'projects') renderProjects(true);
    schedule({ board: true });
  }

  function showStaleStopped(latest) {
    if (!stillLive()) return;
    detailSeq += 1;
    if (convertAbort) { convertAbort.abort(); convertAbort = null; }
    if (activeConvertFlow?.seq === seq) {
      activeConvertFlow.stoppedStale = true;
      activeConvertFlow.inFlight = false;
      activeConvertFlow.pendingVersion = null;
    }
    applyUpdatedTask(latest);
    $('tcd-title').textContent = sourceKind === 'thread' ? `Thread #${sourceId} already changed` : `Task #${sourceId} already changed`;
    $('tcd-error').textContent = '';
    const latestKind = isThread(latest) ? 'thread' : 'task';
    const msg = latestKind === 'task'
      ? `This item is already a Task (${taskStatusLabel(latest)}). Close to review the latest state before taking another action.`
      : `This item is already a Thread ∞ (${taskStatusLabel(latest)}). Close to review the latest state before taking another action.`;
    clear($('tcd-body')).append(h('p', { class: 'tf-convert-note', text: msg }));
    const closeBtn = h('button', { type: 'button', class: 'primary ctl-face', text: 'Close', onclick: () => dlg.close() });
    clear($('tcd-actions')).append(closeBtn);
    closeBtn.focus({ preventScroll: true });
  }

  function onBoardUpdate() {
    if (!stillActive()) return;
    const live = findTaskWithProject(sourceId)?.task;
    if (!live) return;
    const liveKind = isThread(live) ? 'thread' : 'task';
    if (liveKind !== sourceKind) {
      showStaleStopped(live);
      return;
    }
    if (live.version == null) return;
    if (activeConvertFlow.inFlight) {
      // Coalesce repeated same-version (or older) board refreshes while a detail read is in flight.
      if (activeConvertFlow.pendingVersion != null && live.version <= activeConvertFlow.pendingVersion) return;
      loadDetail('Someone updated this item meanwhile. Review the latest state before converting.', { targetVersion: live.version });
      return;
    }
    if (activeConvertFlow.displayedVersion != null && live.version !== activeConvertFlow.displayedVersion
        && live.version !== activeConvertFlow.failedVersion) {
      loadDetail('Someone updated this item meanwhile. Review the latest state before converting.', { targetVersion: live.version });
    }
  }

  activeConvertFlow = {
    seq, sourceId, sourceKind, targetKind, openingVersion,
    displayedVersion: null, pendingVersion: null, failedVersion: null,
    inFlight: false, stoppedStale: false, submitting: false, onBoardUpdate,
  };

  async function submitConvert(body, full, btn, shownLiveReply = false) {
    if (!stillActive()) return;
    const live = findTaskWithProject(sourceId)?.task;
    if (live) {
      const liveKind = isThread(live) ? 'thread' : 'task';
      if (liveKind !== sourceKind) {
        showStaleStopped(live);
        return;
      }
      if (live.version != null && full.version != null && live.version !== full.version) {
        loadDetail('Someone updated this item meanwhile. Review the latest state before converting.');
        return;
      }
    }
    const checkTask = taskWithLiveActivity(full);
    const activeNow = taskHasActiveWork(checkTask);
    if ((!btn && activeNow.any) || (!shownLiveReply && activeNow.liveReply)) {
      loadDetail('A live reply is now running in this conversation. Review and confirm before converting.');
      return;
    }
    const actions = $('tcd-actions');
    const btns = [...actions.querySelectorAll('button')];
    for (const b of btns) b.disabled = true;
    if (btn) btn.textContent = 'Converting…';
    $('tcd-error').textContent = '';
    if (activeConvertFlow?.seq === seq) activeConvertFlow.submitting = true;
    try {
      const res = await api('PATCH', `/api/v1/tasks/${full.id}`, body);
      if (!stillLive()) return;
      applyUpdatedTask(res?.task);
      dlg.close();
      toast(body.kind === 'thread' ? `Task #${full.id} converted to Thread ∞.` : `Thread #${full.id} converted to Task.`);
    } catch (e) {
      if (!stillLive()) return;
      if (e.data?.error === 'version_conflict') {
        loadDetail('Someone updated this item meanwhile. Review the latest state before converting.');
        return;
      }
      $('tcd-error').textContent = e.status === 403 ? 'You do not have permission to convert this item.' : e.message;
      if (!btn) {
        clear($('tcd-body')).append(h('p', { class: 'muted', text: 'Conversion did not complete.' }));
        const closeBtn = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Close', onclick: () => dlg.close() });
        const retryBtn = e.status !== 403 && e.status !== 404
          ? h('button', { type: 'button', class: 'primary ctl-face', text: 'Retry', onclick: () => loadDetail(null, { fromRetry: true }) })
          : null;
        clear($('tcd-actions')).append(...[retryBtn, closeBtn].filter(Boolean));
        (retryBtn || closeBtn).focus({ preventScroll: true });
      } else {
        for (const b of btns) b.disabled = false;
        btn.textContent = body.kind === 'thread' ? 'Convert to Thread ∞' : 'Convert to Task';
        if (btn.isConnected) btn.focus({ preventScroll: true });
      }
    } finally {
      if (activeConvertFlow?.seq === seq) activeConvertFlow.submitting = false;
    }
  }

  async function loadDetail(bannerMsg = null, opts = {}) {
    if (!current() || isStopped()) return;
    const myLoadSeq = ++detailSeq;
    const targetVer = opts?.targetVersion ?? findTaskWithProject(sourceId)?.task?.version ?? openingVersion;
    if (convertAbort) convertAbort.abort();
    const controller = convertAbort = new AbortController();
    if (activeConvertFlow?.seq === seq) {
      activeConvertFlow.inFlight = true;
      activeConvertFlow.pendingVersion = targetVer;
      activeConvertFlow.failedVersion = null;
    }
    $('tcd-title').textContent = sourceKind === 'thread' ? `Convert Thread #${sourceId} to Task` : `Convert Task #${sourceId} to Thread ∞`;
    $('tcd-error').textContent = '';
    clear($('tcd-body')).append(skelBars('Loading details…', 3));
    const cancelBtn = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => dlg.close() });
    clear($('tcd-actions')).append(cancelBtn);
    if (!dlg.open) dlg.showModal();
    cancelBtn.focus({ preventScroll: true });

    let full;
    try {
      full = await readTask(sourceId, controller.signal);
    } catch (e) {
      if (e.name === 'AbortError' || !stillReading(myLoadSeq, controller)) return;
      if (activeConvertFlow?.seq === seq) activeConvertFlow.failedVersion = targetVer;
      clear($('tcd-body'));
      $('tcd-error').textContent = e.status === 403
        ? 'You do not have permission to convert this item.'
        : `Could not load details: ${e.message}`;
      const closeBtn = h('button', { type: 'button', class: 'ghost ctl-face', text: 'Close', onclick: () => dlg.close() });
      const retryBtn = e.status !== 403 && e.status !== 404
        ? h('button', { type: 'button', class: 'primary ctl-face', text: 'Retry', onclick: () => loadDetail(bannerMsg, { fromRetry: true }) })
        : null;
      clear($('tcd-actions')).append(...[retryBtn, closeBtn].filter(Boolean));
      (retryBtn || closeBtn).focus({ preventScroll: true });
      return;
    } finally {
      if (convertAbort === controller) convertAbort = null;
      if (activeConvertFlow?.seq === seq && myLoadSeq === detailSeq) {
        activeConvertFlow.inFlight = false;
        activeConvertFlow.pendingVersion = null;
      }
    }
    if (!stillActive() || myLoadSeq !== detailSeq) return;

    const liveNow = findTaskWithProject(sourceId)?.task;
    if (liveNow) {
      const liveKind = isThread(liveNow) ? 'thread' : 'task';
      if (liveKind !== sourceKind) {
        showStaleStopped(liveNow);
        return;
      }
      if (liveNow.version != null && full.version != null && full.version < liveNow.version) {
        loadDetail('Someone updated this item meanwhile. Review the latest state before converting.', { targetVersion: liveNow.version });
        return;
      }
    }

    const fullKind = isThread(full) ? 'thread' : 'task';
    if (fullKind !== sourceKind) {
      showStaleStopped(full);
      return;
    }
    const versionChanged = openingVersion != null && full.version != null && full.version !== openingVersion;
    if (versionChanged) applyUpdatedTask(full);
    if (activeConvertFlow?.seq === seq) {
      activeConvertFlow.displayedVersion = full.version;
      activeConvertFlow.failedVersion = null;
    }
    const effectiveBanner = bannerMsg || (versionChanged ? 'Someone updated this item meanwhile. Review the latest state before converting.' : null);

    const checkTask = taskWithLiveActivity(full);
    const project = findTaskWithProject(full.id)?.project
      || (S.board?.projects || []).find((p) => p.id === (full.project_id ?? sourceProjectId));
    const bodyEl = clear($('tcd-body'));
    const actionsEl = clear($('tcd-actions'));
    if (effectiveBanner) bodyEl.append(h('p', { class: 'tf-convert-note', text: effectiveBanner }));

    if (sourceKind === 'task') {
      const nextStatus = defaultThreadStatusFor(full);
      const active = taskHasActiveWork(checkTask);
      const shift = B.isActiveTask(full) !== (nextStatus === 'open');
      if (!effectiveBanner && !active.any && !shift) {
        bodyEl.append(h('p', { class: 'muted', text: 'Converting to Thread ∞…' }));
        actionsEl.append(h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => dlg.close() }));
        await submitConvert({ kind: 'thread', status: nextStatus, expected_version: full.version }, full, null, false);
        return;
      }
      $('tcd-title').textContent = `Convert Task #${full.id} to Thread ∞`;
      const items = [];
      if (active.activeStatus) items.push(`Current status (${taskStatusLabel(full)}) clears; Thread starts ${nextStatus === 'open' ? 'Open' : 'Closed'}.`);
      if (active.handoff) items.push('Active worker handoff detaches without interrupting replies in flight.');
      if (active.liveReply) items.push('A live reply is running and will finish uninterrupted.');
      if (active.watchdog) items.push('Idle reminders turn off while this is a Thread.');
      if (shift) items.push(nextStatus === 'closed'
        ? 'Closing removes this item from active Chats (still available under Projects -> All).'
        : 'Opening keeps this Thread in active Chats.');
      bodyEl.append(...[
        h('p', { text: `Target status: ${nextStatus === 'open' ? 'Open' : 'Closed'}. Priority, blocked reason, and idle reminders are saved for restore. Existing replies finish uninterrupted.` }),
        items.length ? h('ul', { class: 'tf-convert-list' }, items.map((t) => h('li', { text: t }))) : null,
      ].filter(Boolean));
      const confirmBtn = h('button', { type: 'button', class: 'primary ctl-face', text: 'Convert to Thread ∞',
        onclick: (ev) => submitConvert({ kind: 'thread', status: nextStatus, expected_version: full.version }, full, ev.currentTarget, active.liveReply) });
      actionsEl.append(...[
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => dlg.close() }),
        project ? h('button', { type: 'button', class: 'ghost ctl-face', text: 'Edit first…', onclick: () => {
          dlg.close();
          openTaskDialog(project, full, { kind: 'thread' });
        } }) : null,
        confirmBtn,
      ].filter(Boolean));
      confirmBtn.focus({ preventScroll: true });
      return;
    }

    const rp = full.restore_preview;
    if (!rp) {
      if (!effectiveBanner) {
        dlg.close();
        if (project) openTaskDialog(project, full, { kind: 'task' });
        else toast('Project details unavailable.', 'bad');
        return;
      }
      $('tcd-title').textContent = `Convert Thread #${full.id} to Task`;
      bodyEl.append(h('p', { text: 'This Thread was created directly and has no saved Task settings. Use Edit first… to choose Task fields and save.' }));
      const editBtn = project ? h('button', { type: 'button', class: 'primary ctl-face', text: 'Edit first…', onclick: () => {
        dlg.close();
        openTaskDialog(project, full, { kind: 'task' });
      } }) : null;
      actionsEl.append(...[
        h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => dlg.close() }),
        editBtn,
      ].filter(Boolean));
      (editBtn || actionsEl.firstChild).focus({ preventScroll: true });
      return;
    }

    $('tcd-title').textContent = `Convert Thread #${full.id} to Task`;
    const dl = h('dl', { class: 'conv-convert-preview' });
    const add = (k, v) => dl.append(h('dt', { text: k }), h('dd', { text: v }));
    const restoredStatus = rp.status || 'open';
    add('Status', stateLabel(TASK_STATES, restoredStatus));
    add('Priority', stateLabel(PRIORITIES, rp.priority ?? 1));
    if (rp.blocked_reason) add('Blocked reason', rp.blocked_reason);
    add('Idle reminders', rp.watchdog_enabled ? 'Enabled (starts fresh)' : 'Off');
    const active = taskHasActiveWork(checkTask);
    const shift = (full.status === 'open') !== B.isActiveTask({ kind: 'task', status: restoredStatus });
    const items = [];
    if (active.liveReply) items.push('A live reply is running and will finish uninterrupted.');
    if (shift) items.push(B.isActiveTask({ kind: 'task', status: restoredStatus })
      ? 'This restored Task returns to active Chats.'
      : 'Done or cancelled Task status keeps it out of active Chats (still under Projects).');
    bodyEl.append(...[
      dl,
      h('p', { text: 'No stale worker handoff is re-attached. Existing replies finish uninterrupted.' }),
      items.length ? h('ul', { class: 'tf-convert-list' }, items.map((t) => h('li', { text: t }))) : null,
    ].filter(Boolean));
    const confirmBtn = h('button', { type: 'button', class: 'primary ctl-face', text: 'Convert to Task',
      onclick: (ev) => submitConvert({ kind: 'task', expected_version: full.version }, full, ev.currentTarget, active.liveReply) });
    actionsEl.append(...[
      h('button', { type: 'button', class: 'ghost ctl-face', text: 'Cancel', onclick: () => dlg.close() }),
      project ? h('button', { type: 'button', class: 'ghost ctl-face', text: 'Edit first…', onclick: () => {
        dlg.close();
        openTaskDialog(project, full, { kind: 'task' });
      } }) : null,
      confirmBtn,
    ].filter(Boolean));
    confirmBtn.focus({ preventScroll: true });
  }

  loadDetail();
}
