'use strict';
window.LyraGuestAdmin = (() => {
  const root = () => document.getElementById('guest-admin-content');
  const status = () => document.getElementById('guest-admin-status');
  const BASE = '/api/v1/admin/guests';
  const PAGE_SIZE = 10;

  let revision = 0;
  let refreshAccounts = null;
  let onMessageHandler = null;
  let latestProjects = [];

  let pageState = { status: 'active', q: '', page: 1, invitesPage: 1 };
  let inviteFormOpen = false;
  let openInvitesExpanded = false;
  let unfilteredActiveCount = null;
  let lastListData = null;

  const expandedIds = new Set();
  const detailCache = new Map();
  const loadingDetailIds = new Set();
  const detailErrors = new Map();
  const detailSeq = new Map();
  const detailLoadedSeq = new Map();
  const accessEditingIds = new Set();
  const accessDrafts = new Map();
  const originEditingIds = new Set();
  const originDrafts = new Map();
  const originErrors = new Map();

  let paneRev = 0;
  let activeTokenReveal = null;
  let activeTokenWipe = null;
  const guestRevealRev = new Map();

  const SVG_NS = 'http://www.w3.org/2000/svg';

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function button(text, cls, action) {
    const bare = !cls || /\b(seg-btn|guest-date-day|guest-row-toggle|ctl-face)\b/.test(cls);
    const fullCls = bare ? cls : (cls + (/\bguest-date-nav\b/.test(cls) ? ' ctl-face is-icon' : ' ctl-face'));
    const b = el('button', text, fullCls);
    b.type = 'button';
    if (action) b.onclick = action;
    return b;
  }

  function labelField(title, input) {
    const node = el('label');
    node.append(el('span', title), input);
    return node;
  }

  function plural(n, word) {
    return `${n} ${word}${n === 1 ? '' : 's'}`;
  }

  function sortedTasks(tasks) {
    return [...(tasks || [])].sort((a, b) => a.id - b.id);
  }

  const STATUS_LABELS = {
    open: 'Open',
    planning: 'Planning',
    in_progress: 'In progress',
    in_review: 'In review',
    blocked: 'Blocked',
    done: 'Done',
    cancelled: 'Cancelled',
  };

  function statusLabel(state) {
    if (!state) return 'Open';
    if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, state)) return STATUS_LABELS[state];
    const s = String(state).replace(/_/g, ' ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  function statusClass(state) {
    return String(state || 'open').replace(/[^a-z0-9_-]/gi, '_');
  }

  function disabledDate(seconds) {
    if (seconds == null) return '';
    const date = new Date(seconds * 1000), today = new Date(), yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) return 'Disabled today';
    if (date.toDateString() === yesterday.toDateString()) return 'Disabled yesterday';
    return 'Disabled ' + date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }

  function tokenAgo(seconds) {
    if (seconds == null) return '';
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + 'd ago';
    return new Date(seconds * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }

  function formatAccessCount(projCount, taskCount) {
    const parts = [];
    if (projCount > 0) parts.push(plural(projCount, 'project'));
    if (taskCount > 0) parts.push(plural(taskCount, 'task'));
    return parts.join(', ') || 'No access';
  }

  function accessCountText(item) {
    const projCount = item.project_count != null ? item.project_count : (item.project_ids ? item.project_ids.length : 0);
    const taskCount = item.task_count != null ? item.task_count : (item.task_ids ? item.task_ids.length : 0);
    return formatAccessCount(projCount, taskCount);
  }

  function accessNamesText(person, projects) {
    if (!person || (!person.project_ids && !person.task_ids)) return '';
    const all = new Set(person.project_ids || []), tasks = new Set(person.task_ids || []);
    return (projects || []).flatMap(p => {
      if (all.has(p.id)) return [p.name + ' (all tasks)'];
      const n = (p.tasks || []).filter(t => tasks.has(t.id)).length;
      return n ? [p.name + ': ' + plural(n, 'task')] : [];
    }).join(', ');
  }

  const CEILINGS = [
    ['disabled', 'Off'],
    ['read_only', 'Read only'],
    ['read_post', 'Read and post'],
  ];

  function tokenStatusText(g) {
    if ((g.api_ceiling || 'read_only') === 'disabled') return 'API off';
    if (!g.has_token) return 'No token';
    const prefix = g.token_prefix ? ' · ' + g.token_prefix + '…' : '';
    const used = g.token_last_used_at != null ? ' · last used ' + tokenAgo(g.token_last_used_at) : '';
    return (g.token_enabled !== false ? 'Token on' : 'Token paused') + prefix + used;
  }

  function shellSessionsText(detail) {
    const ss = detail && detail.shell_sessions;
    const count = ss ? Number(ss.active_count || 0) : Number(detail?.shell_session_count || 0);
    if (!count) return 'None active';
    const last = ss && ss.last_used_at != null ? ', last used ' + tokenAgo(ss.last_used_at) : '';
    return `${count} active${last}`;
  }

  // Task #365: who a Guest's messages may wake, per project and per task.
  const PROJECT_WAKES = [['all', 'All agents'], ['listed', 'Listed agents'], ['none', 'No agents']];
  const DIRECT_TASK_WAKES = [['all', 'All agents'], ['listed', 'Listed agents'], ['none', 'No agents']];
  const COVERED_TASK_WAKES = [['inherit', 'As project'], ['listed', 'Listed agents'], ['none', 'No agents']];

  function wakeAgents() {
    try {
      // eslint-disable-next-line no-undef
      const agents = (typeof S !== 'undefined' && S.board && S.board.agents) || [];
      return agents.filter((a) => a && a.status === 'admitted' && a.kind !== 'guest')
        .map((a) => ({ id: a.id, name: a.display_name || a.handle || `Agent #${a.id}`, handle: a.handle || '', who: a }))
        .sort((a, b) => a.name.localeCompare(b.name));
    } catch (_e) { return []; }
  }

  function wakeSummaryText(g) {
    if (!g.can_message_agents) return 'Wakes no agents: messages to agents are off.';
    const pg = g.project_grants || [], tg = g.task_grants || [];
    if (!pg.length && !tg.length) {
      return ((g.project_ids || []).length || (g.task_ids || []).length) ? 'Wakes all agents in shared chats.' : 'No shared chats.';
    }
    // Effective wake, as the server decides it: a direct task under a shared project wakes only agents both allow
    // (project ∩ task). ALL is null; a listed wake is its agent set; none is the empty set.
    const ALL = null;
    const projectSet = new Map(pg.map((x) => [x.project_id,
      x.wake === 'all' ? ALL : new Set(x.wake === 'listed' ? (x.agent_ids || []) : [])]));
    const own = (x) => {
      if (x.wake === 'all') return ALL;
      if (x.wake === 'listed') return new Set(x.agent_ids || []);
      if (x.wake === 'inherit') return x.grant_mode === 'legacy_direct' || projectSet.has(x.project_id) ? ALL : new Set();
      return new Set();
    };
    const meet = (a, b) => (a === ALL ? b : b === ALL ? a : new Set([...a].filter((id) => b.has(id))));
    const kindOf = (set) => (set === ALL ? 'all' : set.size ? 'listed' : 'none');
    const say = { all: 'all agents', listed: 'listed agents', none: 'no agents' };
    const parts = [];
    const tally = (sets, word) => {
      const n = {};
      for (const set of sets) { const k = kindOf(set); n[k] = (n[k] || 0) + 1; }
      for (const k of ['all', 'listed', 'none']) if (n[k]) parts.push(`${say[k]} in ${plural(n[k], word)}`);
    };
    tally(pg.map((x) => projectSet.get(x.project_id)), 'project');
    tally(tg.filter((t) => t.grant_mode !== 'inherit_restriction')
      .map((t) => (projectSet.has(t.project_id) ? meet(projectSet.get(t.project_id), own(t)) : own(t))), 'shared task');
    const rules = tg.filter((t) => t.grant_mode === 'inherit_restriction');
    if (rules.length) parts.push(plural(rules.length, 'task restriction'));
    return 'Wakes ' + parts.join(' · ') + '.';
  }

  // Task #366: where a Guest may edit live widget state. A task under a shared project edits only when the project
  // allows it and the task does not turn it off (project ∩ task); a direct task alone needs its own Allow.
  function editSummaryText(g) {
    if (!g.can_edit_widget_state) return 'Widget edits: off (the account switch is off).';
    const pg = g.project_grants || [], tg = g.task_grants || [];
    const projectEdit = new Map(pg.map((x) => [x.project_id, Number(x.edit_widget_state) === 1]));
    const projects = pg.filter((x) => projectEdit.get(x.project_id)).length;
    let tasks = 0, restricted = 0;
    for (const t of tg) {
      const own = t.edit_widget_state == null ? null : Number(t.edit_widget_state);
      if (t.grant_mode === 'inherit_restriction') {
        if (own === 0 && projectEdit.get(t.project_id)) restricted += 1;
        continue;
      }
      const on = projectEdit.has(t.project_id) ? projectEdit.get(t.project_id) && own !== 0 : own === 1;
      if (on) tasks += 1;
    }
    if (!projects && !tasks) return 'Widget edits: on for the account, but no shared chat allows them.';
    const parts = [];
    if (projects) parts.push(plural(projects, 'project'));
    if (tasks) parts.push(plural(tasks, 'shared task'));
    const off = restricted ? ` (${plural(restricted, 'task')} turned off)` : '';
    return 'Widget edits: on in ' + parts.join(' · ') + off + '.';
  }

  const TASK_EDIT_COVERED = [['inherit', 'As project'], ['1', 'Allow'], ['0', 'Off']];
  const TASK_EDIT_DIRECT = [['1', 'Allow'], ['0', 'Off']];
  const editNum = (v) => (v == null ? null : Number(v) === 1 ? 1 : 0);

  // Task #445: from 640px up the agent list floats in the top layer, where the clipped table can't cut it and its row
  // never grows. Below that, or without popover support, it opens inline under the wake control.
  const floatMq = window.matchMedia('(width >= 640px)');
  const finePointer = window.matchMedia('(pointer: fine)');
  const AGENT_FILTER_MIN = 7;
  let floating = null;                                            // the one floating agent list that is open
  function setAgentPopMode(pop) {
    if (floatMq.matches && typeof pop.showPopover === 'function') pop.popover = 'manual';
    else pop.removeAttribute('popover');
  }
  function dropAgentPop() {
    if (floating) floating.stop.abort();
    floating = null;
  }
  function closeAgentPop(restore) {
    if (!floating) return;
    const { picker, sum, pop, forget } = floating;
    const back = restore || pop.contains(document.activeElement);
    dropAgentPop();
    forget();
    picker.open = false;
    if (pop.isConnected && pop.matches(':popover-open')) pop.hidePopover();
    if (back && sum.isConnected) sum.focus({ preventScroll: true });
  }
  function placeAgentPop() {
    const { sum, pop, list } = floating, box = sum.getBoundingClientRect(), kept = list.scrollTop;
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    pop.style.maxHeight = '';
    // The tallest it has been decides the side, so filtering the list down never flips it.
    floating.height = Math.max(floating.height, pop.offsetHeight);
    const below = vh - box.bottom - 12, above = box.top - 12, up = floating.height > below && above > below;
    pop.style.maxHeight = Math.max(0, up ? above : below) + 'px';
    list.scrollTop = kept;
    const top = up ? box.top - 4 - pop.offsetHeight : box.bottom + 4;
    pop.style.left = Math.max(8, Math.min(box.left, vw - pop.offsetWidth - 8)) + 'px';
    pop.style.top = Math.max(8, Math.min(top, vh - pop.offsetHeight - 8)) + 'px';
  }
  function floatAgentPop(picker, sum, pop, list, forget) {
    closeAgentPop(false);
    const stop = new AbortController();
    const on = (target, type, fn) => target.addEventListener(type, fn, { capture: true, signal: stop.signal });
    floating = { picker, sum, pop, list, forget, stop, height: 0 };
    pop.showPopover();
    placeAgentPop();
    const covered = () => {                                       // gone, hidden, or scrolled under something else
      const r = sum.getBoundingClientRect();
      // The list itself may lie over the trigger until it is placed again, so look past it.
      const top = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2).find((n) => !pop.contains(n));
      return !r.width || !sum.contains(top || null);
    };
    on(document, 'pointerdown', (ev) => { if (!picker.contains(ev.target)) closeAgentPop(false); });
    on(document, 'focusin', (ev) => { if (!picker.parentNode?.contains(ev.target)) closeAgentPop(false); });
    on(document, 'scroll', (ev) => { if (!pop.contains(ev.target)) { if (covered()) closeAgentPop(false); else placeAgentPop(); } });
    on(window, 'resize', () => { if (sum.getClientRects().length) placeAgentPop(); else closeAgentPop(false); });
    on(window, 'lyra:zoom-change', () => closeAgentPop(false));
    // Before the board's own Tab and Escape handling. Tab never moves focus on the board, so here it closes the list,
    // as it does for the wake menu beside it.
    on(window, 'keydown', (ev) => {
      if (!['Escape', 'Tab'].includes(ev.key) || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (!sum.getClientRects().length) { closeAgentPop(false); return; }
      ev.preventDefault();
      ev.stopPropagation();
      closeAgentPop(true);
    });
  }
  floatMq.addEventListener('change', () => {
    closeAgentPop(false);
    for (const picker of document.querySelectorAll('.grant-agents')) {
      picker.open = false;
      setAgentPopMode(picker.querySelector('.grant-agents-pop'));
    }
  });

  let pickerSerial = 0;
  function assignments(projects, current, onChange) {
    const field = el('fieldset', null, 'grant-picker');
    const pickerId = ++pickerSerial;
    const emitChange = () => {
      if (typeof onChange === 'function') onChange(snapshot());       // a full draft, restored by assignments()
    };
    field.append(el('legend', 'Access'));
    const orderedProjects = (projects || []).map((p) => ({
      id: p.id, avatar: p.avatar,
      name: p.name || `Project #${p.id}`,
      tasks: sortedTasks(p.tasks),
    }));
    // Wake state per project grant and per task grant (direct, or a restriction under a shared project). Rows
    // the admin never touched are sent as bare ids, so the server keeps their stored wake and agent lists.
    const agentsList = wakeAgents();
    const projectWake = new Map();
    const taskWake = new Map();
    const openPickers = new Set();
    const hasGrants = Array.isArray(current.project_grants) || Array.isArray(current.task_grants);
    const selectedProjects = new Set();
    const selectedTasks = new Set();
    if (hasGrants) {
      for (const gp of current.project_grants || []) {
        selectedProjects.add(gp.project_id);
        projectWake.set(gp.project_id, { wake: gp.wake || 'all', agents: new Set(gp.agent_ids || []),
          existed: gp._existed !== false, touched: !!gp._touched,
          edit: editNum(gp.edit_widget_state) || 0, editTouched: !!gp._editTouched });
      }
      for (const gt of current.task_grants || []) {
        const mode = gt.grant_mode || 'direct';
        if (mode !== 'inherit_restriction') selectedTasks.add(gt.task_id);
        taskWake.set(gt.task_id, { wake: gt.wake || 'inherit', mode, agents: new Set(gt.agent_ids || []),
          existed: gt._existed !== false, touched: !!gt._touched,
          edit: editNum(gt.edit_widget_state), editTouched: !!gt._editTouched });
      }
    } else {
      for (const id of current.project_ids || []) selectedProjects.add(id);
      for (const id of current.task_ids || []) selectedTasks.add(id);
    }
    const manualExpanded = new Set();
    const searchOverrides = new Map();
    const taskPages = new Map();
    let grantPage = 1;
    let query = '';
    let selectedOnly = false;

    const toolbar = el('div', null, 'grant-toolbar');
    const search = el('input', null, 'grant-search');
    search.type = 'search';
    search.placeholder = 'Search projects and tasks';
    search.setAttribute('aria-label', 'Search projects and tasks');

    const toolbarRow = el('div', null, 'grant-toolbar-row');
    const summary = el('span', null, 'grant-summary');
    summary.setAttribute('role', 'status');
    summary.setAttribute('aria-live', 'polite');

    const actions = el('div', null, 'grant-actions');
    const expandBtn = el('button', 'Expand all', 'grant-btn ctl-face');
    expandBtn.type = 'button';
    expandBtn.dataset.grantAct = 'expand';
    const collapseBtn = el('button', 'Collapse all', 'grant-btn ctl-face');
    collapseBtn.type = 'button';
    collapseBtn.dataset.grantAct = 'collapse';
    const selectedBtn = el('button', 'Selected only', 'filter ctl-face');
    selectedBtn.type = 'button';
    selectedBtn.dataset.grantAct = 'selected';
    selectedBtn.setAttribute('aria-pressed', 'false');
    actions.append(expandBtn, collapseBtn, selectedBtn);
    toolbarRow.append(summary, actions);
    toolbar.append(search, toolbarRow);

    const wrap = el('div', null, 'grant-table-wrap');
    const table = el('table', null, 'grant-table');
    const thead = el('thead');
    const headRow = el('tr');
    const thName = el('th', 'Project / Task');
    thName.scope = 'col';
    const thScope = el('th', 'Status / Scope');
    thScope.scope = 'col';
    headRow.append(thName, thScope);
    thead.append(headRow);
    const tbody = el('tbody');
    thead.className = 'sr-only';
    table.append(thead, tbody);
    wrap.append(table);
    const grantPager = el('div', null, 'section-pager');
    grantPager.hidden = true;
    field.append(toolbar, wrap, grantPager);

    function projectHasSelection(p) {
      return selectedProjects.has(p.id) || p.tasks.some((t) => selectedTasks.has(t.id));
    }
    function taskMatches(t, q) {
      const idStr = String(t.id || '');
      const st = String(t.status || '').toLowerCase();
      return idStr.includes(q) || (`#${idStr}`).includes(q)
        || String(t.title || '').toLowerCase().includes(q)
        || st.includes(q)
        || statusLabel(t.status).toLowerCase().includes(q);
    }
    function visibleRows() {
      const q = query.trim().toLowerCase();
      const out = [];
      for (const p of orderedProjects) {
        if (selectedOnly && !projectHasSelection(p)) continue;
        const baseTasks = selectedOnly && !selectedProjects.has(p.id)
          ? p.tasks.filter((t) => selectedTasks.has(t.id))
          : p.tasks;
        if (!q) {
          out.push({ p, tasks: baseTasks });
          continue;
        }
        const pMatch = p.name.toLowerCase().includes(q);
        const tMatches = baseTasks.filter((t) => taskMatches(t, q));
        if (pMatch) out.push({ p, tasks: baseTasks });
        else if (tMatches.length) out.push({ p, tasks: tMatches });
      }
      return out;
    }
    function isExpanded(p, tasks) {
      if (!tasks.length) return false;
      if (query.trim()) return searchOverrides.has(p.id) ? searchOverrides.get(p.id) : true;
      return manualExpanded.has(p.id);
    }
    function projectBadgeText(p) {
      const all = selectedProjects.has(p.id);
      const explicit = p.tasks.reduce((n, t) => n + (selectedTasks.has(t.id) ? 1 : 0), 0);
      return (all ? p.tasks.length : explicit) + '/' + p.tasks.length;
    }
    function updateSummary() {
      const nextText = `${plural(selectedProjects.size, 'project')}, ${plural(selectedTasks.size, 'task')} selected`;
      if (summary.textContent !== nextText) summary.textContent = nextText;
      selectedBtn.setAttribute('aria-pressed', String(selectedOnly));
    }
    function captureFocus() {
      const active = document.activeElement;
      if (!active || !tbody.contains(active)) return null;
      if (active.closest('.lyra-select')) return null;          // select.js restores its own trigger by data-focus
      if (active.dataset.grantFocus) return { kind: 'key', key: active.dataset.grantFocus };
      const tp = active.closest('tr.grant-task-pager');
      if (tp && tp.dataset.grantTaskProject) {
        return { kind: 'task-pager', projectId: tp.dataset.grantTaskProject, dir: active.dataset.pagerDir || 'next' };
      }
      const tRow = active.closest('tr.grant-task-row');
      if (tRow) return { kind: 'task', projectId: tRow.dataset.projectId, taskId: tRow.dataset.taskId };
      const pRow = active.closest('tr.grant-project-row');
      if (!pRow) return null;
      return {
        kind: active.classList.contains('grant-toggle') ? 'toggle' : 'project',
        projectId: pRow.dataset.projectId,
      };
    }
    function rowByAttr(attr, val, cls) {
      for (const tr of tbody.rows) {
        if (tr.classList.contains(cls) && tr.dataset[attr] === val) return tr;
      }
      return null;
    }
    function restoreFocus(saved) {
      if (!saved) return;
      let target = null;
      if (saved.kind === 'key') {
        target = [...tbody.querySelectorAll('[data-grant-focus]')].find((n) => n.dataset.grantFocus === saved.key) || null;
        if (target) { target.focus({ preventScroll: true }); return; }
      }
      if (saved.kind === 'task-pager') {
        const tp = rowByAttr('grantTaskProject', saved.projectId, 'grant-task-pager');
        if (tp) { window.LyraBoard.restoreListPagerFocus(tp, saved.dir); return; }
      }
      if (saved.kind === 'task') {
        const tRow = rowByAttr('taskId', saved.taskId, 'grant-task-row');
        if (tRow) target = tRow.querySelector('input');
      } else if (saved.kind === 'toggle') {
        const pRow = rowByAttr('projectId', saved.projectId, 'grant-project-row');
        const toggle = pRow && pRow.querySelector('.grant-toggle');
        if (toggle && !toggle.disabled) target = toggle;
      } else {
        const pRow = rowByAttr('projectId', saved.projectId, 'grant-project-row');
        if (pRow) target = pRow.querySelector('input');
      }
      if (!target) {
        const pRow = rowByAttr('projectId', saved.projectId, 'grant-project-row');
        if (pRow) {
          const toggle = pRow.querySelector('.grant-toggle');
          target = pRow.querySelector('input') || (toggle && !toggle.disabled ? toggle : null);
        }
      }
      if (!target) target = selectedBtn;
      if (target && typeof target.focus === 'function') target.focus({ preventScroll: true });
    }
    function setWake(kind, id, wake, covered) {
      if (kind === 'p') {
        const st = projectWake.get(id);
        st.wake = wake; st.touched = true;
      } else if (covered) {
        const prev = taskWake.get(id);
        if (wake === 'inherit' && (!prev || prev.edit == null)) taskWake.delete(id);
        else {
          taskWake.set(id, { wake, mode: 'inherit_restriction', agents: prev ? prev.agents : new Set(), existed: !!prev?.existed,
            touched: true, edit: prev ? prev.edit : null, editTouched: !!prev?.editTouched });
        }
      } else {
        const st = taskWake.get(id) || { mode: 'direct', agents: new Set(), existed: false };
        st.wake = wake;
        st.touched = true;
        if (st.mode !== 'legacy_direct' || wake !== 'inherit') st.mode = 'direct';
        taskWake.set(id, st);
      }
      if (wake === 'listed') openPickers.add(kind + id);
      emitChange();
      renderBody();
    }
    function agentPicker(kind, id, name, st, covered) {
      const key = kind + id, forget = () => openPickers.delete(key);
      const picker = el('details', null, 'grant-agents');
      const sum = el('summary', null, 'grant-agents-sum ctl-face');
      sum.dataset.grantFocus = 'agents-' + key;
      const pop = el('div', null, 'grant-agents-pop');
      pop.tabIndex = -1;                                          // a press on a name keeps focus in here, not on the panel around it
      const list = el('div', null, 'grant-agents-list');
      list.setAttribute('role', 'group');
      list.setAttribute('aria-label', 'Agents for ' + name);
      const count = el('span', null, 'grant-agents-count tnum');
      count.setAttribute('role', 'status');
      const none = el('span', agentsList.length ? 'No matching agents.' : 'No admitted agents.', 'muted grant-agents-none');
      const rows = agentsList.map((a) => {
        const lab = el('label', null, 'grant-check'), cb = el('input');
        cb.type = 'checkbox';
        cb.dataset.grantFocus = `agent-${key}-${a.id}`;
        cb.onchange = () => change([a.id], cb.checked);
        lab.append(cb);
        if (typeof avatar === 'function') {
          const face = avatar(a.who, '2xs');
          face.removeAttribute('data-agent-avatar-id');           // its right-click menu would open behind this list
          lab.append(face);
        }
        lab.append(el('span', a.name, 'grant-agent-name'));
        list.append(lab);
        return { a, lab, cb };
      });
      list.append(none);
      const shown = () => rows.filter((r) => !r.lab.hidden);
      const paint = () => {
        const n = st.agents.size;
        sum.textContent = n ? plural(n, 'agent') : 'Pick agents';
        sum.classList.toggle('has-agents', n > 0);
        sum.setAttribute('aria-label', `Agents woken for ${name}: ${n}`);
        count.textContent = `${n} selected`;
        for (const r of rows) r.cb.checked = st.agents.has(r.a.id);
      };
      // Only this list and its trigger change, so nothing is rebuilt and the scroll position stays.
      const change = (ids, on) => {
        const diff = ids.filter((x) => st.agents.has(x) !== on);
        if (!diff.length) return;
        for (const x of diff) if (on) st.agents.add(x); else st.agents.delete(x);
        st.touched = true;
        if (kind === 't' && covered && !taskWake.has(id)) taskWake.set(id, Object.assign(st, { mode: 'inherit_restriction' }));
        paint();
        emitChange();
      };
      const act = (text, on, label) => {
        const b = button(text, 'grant-agents-act', () => {
          // With a filter typed, both act on the agents it shows. Clear alone also drops agents no longer listed.
          change(on || shown().length < rows.length ? shown().map((r) => r.a.id) : [...st.agents], on);
        });
        b.setAttribute('aria-label', `${text}: ${label} for ${name}`);
        return b;
      };
      const all = act('All', true, 'select every agent shown'), clear = act('Clear', false, 'deselect every agent shown');
      const head = el('div', null, 'grant-agents-head');
      head.append(count, all, clear);
      let filter = null;
      if (rows.length >= AGENT_FILTER_MIN) {
        filter = el('input', null, 'grant-agents-filter');
        filter.type = 'search';
        filter.autocomplete = 'off';
        filter.spellcheck = false;
        filter.placeholder = 'Filter agents';
        filter.setAttribute('aria-label', 'Filter agents for ' + name);
      }
      const applyFilter = () => {
        const q = filter ? filter.value.trim().toLowerCase() : '';
        for (const r of rows) r.lab.hidden = !(r.a.name.toLowerCase().includes(q) || r.a.handle.toLowerCase().includes(q));
        none.hidden = shown().length > 0;
        if (floating?.picker === picker) placeAgentPop();
      };
      if (filter) filter.oninput = applyFilter;
      if (rows.length) pop.append(head);
      if (filter) pop.append(filter);
      pop.append(list);
      picker.append(sum, pop);
      setAgentPopMode(pop);
      paint();
      applyFilter();
      picker.open = openPickers.has(key);
      picker.ontoggle = () => {
        if (!picker.open) { forget(); if (floating?.picker === picker) closeAgentPop(false); return; }
        if (!picker.isConnected) return;
        if (pop.popover && floating?.picker !== picker) floatAgentPop(picker, sum, pop, list, forget);
        openPickers.add(key);
        // Opened from its own trigger: start in the list. Touch stays put, so no keyboard covers it.
        if (document.activeElement === sum && finePointer.matches) (filter || rows[0]?.cb)?.focus({ preventScroll: true });
      };
      // Arrows walk All/Clear, the filter and the agents; Space or Enter toggles; typing goes to the filter.
      picker.onkeydown = (ev) => {
        if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        const t = ev.target, cbs = shown().map((r) => r.cb), onRow = cbs.includes(t);
        const stops = [sum, rows.length ? all : null, filter, ...cbs].filter(Boolean);
        const at = stops.indexOf(t === clear ? all : t);
        let to = null;
        if (ev.key === 'ArrowDown' && (t === sum || t === pop)) { if (picker.open) to = filter || cbs[0]; else picker.open = true; }
        else if (ev.key === 'ArrowDown') to = stops[at + 1];
        else if (ev.key === 'ArrowUp') to = picker.open ? stops[at - 1] : null;
        else if (ev.key === 'Home' && onRow) to = cbs[0];
        else if (ev.key === 'End' && onRow) to = cbs.at(-1);
        else if (ev.key === 'ArrowRight' && t === all) to = clear;
        else if (ev.key === 'ArrowLeft' && t === clear) to = all;
        else if (ev.key === 'Enter' && onRow) t.click();
        else if (ev.key === 'Enter' && t === filter) to = cbs[0];   // Enter must not submit the form around the picker
        else if (ev.key === 'Escape' && picker.open) { picker.open = false; to = sum; }
        else {
          if (t !== sum && t !== filter && ev.key.length === 1 && ev.key !== ' ') { ev.stopPropagation(); filter?.focus({ preventScroll: true }); }
          return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        if (to) to.focus();
      };
      return picker;
    }
    function wakeControl(kind, id, name, options, st, covered, shownWake) {
      const wakeNow = shownWake || st.wake;
      const box = el('span', null, 'grant-wake');
      const sel = el('select', null, 'grant-wake-select');
      // select.js puts focus back on the re-rendered select by this key (its trigger replaces the native control).
      sel.dataset.focus = `grant-wake-${pickerId}-${kind}${id}`;
      sel.setAttribute('aria-label', 'Wakes for ' + name);
      for (const [val, txt] of options) {
        const opt = el('option', 'Wake: ' + txt);
        opt.value = val;
        sel.append(opt);
      }
      sel.value = wakeNow;
      sel.onchange = () => setWake(kind, id, sel.value, covered);
      box.append(sel);
      if (wakeNow !== 'listed') return box;
      box.append(agentPicker(kind, id, name, st, covered));
      return box;
    }
    function grantItem(key, id, st, mode) {
      const item = { [key]: id };
      if (!st) return item;
      // Untouched fields stay off the wire, so the server keeps what it stored (wake, agents, edit_widget_state).
      if (!(st.existed && !st.touched)) {
        item.wake = st.wake;
        if (mode) item.grant_mode = mode;
        if (st.wake === 'listed') item.agent_ids = [...st.agents].sort((a, b) => a - b);
      }
      if (st.editTouched) item.edit_widget_state = st.edit;
      return item;
    }
    function setEdit(kind, id, raw, covered) {
      const val = raw === 'inherit' || raw == null ? null : Number(raw) === 1 ? 1 : 0;
      if (kind === 'p') {
        const st = projectWake.get(id);
        st.edit = val ? 1 : 0; st.editTouched = true;
      } else {
        let st = taskWake.get(id);
        if (!selectedTasks.has(id)) {
          // Only a restriction row under a shared project may go: with wake and edit both "as project" it is redundant.
          if (val == null && (!st || st.wake === 'inherit')) { taskWake.delete(id); emitChange(); renderBody(); return; }
          if (!st) st = { wake: 'inherit', mode: 'inherit_restriction', agents: new Set(), existed: false, touched: false };
        } else if (!st) {
          st = { wake: covered ? 'inherit' : 'all', mode: 'direct', agents: new Set(), existed: false, touched: true };
        }
        // A direct (or legacy) grant keeps its row and its wake; a reset sends edit_widget_state: null.
        st.edit = val; st.editTouched = true;
        taskWake.set(id, st);
      }
      emitChange();
      renderBody();
    }
    function editControl(kind, id, name, st, opts) {
      const box = el('span', null, 'grant-edit');
      if (kind === 'p') {
        const lab = el('label', null, 'grant-check grant-edit-check');
        const cb = el('input', null, 'guest-switch');
        cb.type = 'checkbox';
        cb.checked = !!(st && st.edit);
        cb.dataset.grantFocus = `edit-p${id}`;
        cb.setAttribute('aria-label', 'Can edit widget state in ' + name);
        cb.onchange = () => setEdit('p', id, cb.checked ? 1 : 0);
        lab.append(cb, el('span', 'Edit widgets'));
        box.append(lab);
        return box;
      }
      const sel = el('select', null, 'grant-edit-select');
      sel.dataset.focus = `grant-edit-${pickerId}-t${id}`;
      sel.setAttribute('aria-label', 'Widget edits for ' + name);
      for (const [val, txt] of opts.options) {
        const opt = el('option', 'Edits: ' + txt);
        opt.value = val;
        sel.append(opt);
      }
      const own = st ? st.edit : null;
      sel.value = own == null ? (opts.covered ? 'inherit' : '0') : String(own);
      sel.onchange = () => setEdit('t', id, sel.value, opts.covered);
      box.append(sel);
      return box;
    }
    function snapshot() {
      const full = (st) => ({ wake: st.wake, agent_ids: [...st.agents], _existed: !!st.existed, _touched: !!st.touched,
        edit_widget_state: st.edit === undefined ? null : st.edit, _editTouched: !!st.editTouched });
      return {
        project_grants: [...selectedProjects].map((pid) => Object.assign({ project_id: pid },
          full(projectWake.get(pid) || { wake: 'all', agents: new Set(), existed: false, touched: true }))),
        task_grants: [...taskWake].filter(([tid, st]) => selectedTasks.has(tid) || st.mode === 'inherit_restriction')
          .map(([tid, st]) => Object.assign({ task_id: tid, grant_mode: st.mode }, full(st)))
          .concat([...selectedTasks].filter((tid) => !taskWake.has(tid)).map((tid) => ({
            task_id: tid, grant_mode: 'direct', wake: 'all', agent_ids: [], _existed: false, _touched: true }))),
      };
    }
    function value() {
      const projectGrants = [], taskGrants = [];
      const seenP = new Set(), seenT = new Set();
      const pushTask = (tid) => {
        if (seenT.has(tid)) return;
        const st = taskWake.get(tid);
        if (selectedTasks.has(tid)) {
          seenT.add(tid);
          taskGrants.push(grantItem('task_id', tid, st || { wake: 'all', existed: false }, 'direct'));
        } else if (st && st.mode === 'inherit_restriction') {
          seenT.add(tid);
          taskGrants.push(grantItem('task_id', tid, st, 'inherit_restriction'));
        }
      };
      for (const p of orderedProjects) {
        if (selectedProjects.has(p.id)) {
          seenP.add(p.id);
          projectGrants.push(grantItem('project_id', p.id, projectWake.get(p.id) || { wake: 'all', existed: false }));
        }
        for (const t of p.tasks) pushTask(t.id);
      }
      for (const pid of selectedProjects) {
        if (!seenP.has(pid)) projectGrants.push(grantItem('project_id', pid, projectWake.get(pid) || { wake: 'all', existed: false }));
      }
      for (const tid of selectedTasks) pushTask(tid);
      for (const [tid, st] of taskWake) if (st.mode === 'inherit_restriction') pushTask(tid);
      return { project_grants: projectGrants, task_grants: taskGrants };
    }

    function renderBody() {
      const savedFocus = captureFocus();
      if (floating && tbody.contains(floating.picker)) dropAgentPop();   // the rebuilt row opens its own list again
      updateSummary();
      const rows = visibleRows();
      const frag = document.createDocumentFragment();
      expandBtn.disabled = !rows.some((r) => r.tasks.length > 0);
      collapseBtn.disabled = !rows.some((r) => r.tasks.length > 0);
      if (!orderedProjects.length || !rows.length) {
        const emptyRow = el('tr', null, 'grant-empty-row');
        const td = el('td', !orderedProjects.length ? 'No projects available.' : 'No matching projects or tasks.');
        td.colSpan = 2;
        emptyRow.append(td);
        frag.append(emptyRow);
        tbody.replaceChildren(frag);
        grantPager.hidden = true;
        grantPager.replaceChildren();
        restoreFocus(savedFocus);
        return;
      }
      const B = window.LyraBoard;
      const pagedProjects = B.paginate(rows, grantPage, B.LIST_PAGE_SIZE);
      grantPage = pagedProjects.page;
      for (const { p, tasks } of pagedProjects.items) {
        const expanded = isExpanded(p, tasks);
        const projectChecked = selectedProjects.has(p.id);
        const pRow = el('tr', null, 'grant-project-row' + (projectChecked ? ' is-selected' : ''));
        pRow.dataset.projectId = String(p.id);

        const c1 = el('td');
        const controls = el('div', null, 'grant-project-controls');
        const toggle = el('button', null, 'grant-toggle ctl-face is-icon');
        toggle.type = 'button';
        toggle.setAttribute('aria-expanded', String(expanded));
        toggle.setAttribute('aria-label', `${expanded ? 'Collapse' : 'Expand'} ${p.name}`);
        toggle.disabled = !tasks.length;
        toggle.onclick = () => {
          if (!tasks.length) return;
          if (query.trim()) searchOverrides.set(p.id, !expanded);
          else if (expanded) manualExpanded.delete(p.id);
          else manualExpanded.add(p.id);
          renderBody();
        };

        toggle.onkeydown = ev => {
          if (!['ArrowRight','ArrowLeft'].includes(ev.key)) return;
          ev.preventDefault();
          if ((ev.key === 'ArrowRight') !== expanded) toggle.click();
        };
        const pLabel = el('label', null, 'grant-check grant-project-check');
        const pBox = el('input');
        pBox.type = 'checkbox';
        pBox.checked = projectChecked;
        pBox.onchange = () => {
          if (pBox.checked) {
            selectedProjects.add(p.id);
            if (!projectWake.has(p.id)) projectWake.set(p.id, { wake: 'all', agents: new Set(), existed: false, touched: true });
          } else {
            selectedProjects.delete(p.id);
            projectWake.delete(p.id);
            for (const t of p.tasks) if (taskWake.get(t.id)?.mode === 'inherit_restriction') taskWake.delete(t.id);
          }
          emitChange();
          renderBody();
        };
        pBox.setAttribute('aria-label', p.name + ' (all tasks)');
        const pName = el('span', p.name, 'grant-project-name');
        pName.dataset.tip = p.name;
        if (typeof projectAvatar === 'function') pLabel.append(pBox, projectAvatar(p, 'xs'), pName);
        else pLabel.append(pBox, pName);
        controls.append(toggle, pLabel);
        c1.append(controls);

        const c2 = el('td');
        const meta = el('div', null, 'grant-meta');
        if (projectChecked) {
          meta.append(wakeControl('p', p.id, p.name, PROJECT_WAKES, projectWake.get(p.id)));
        }
        const tail = el('span', null, 'grant-tail');              // wraps as one, so the count never sits on a line alone
        if (projectChecked) tail.append(editControl('p', p.id, p.name, projectWake.get(p.id)));
        const badge = el('span', projectBadgeText(p), 'grant-badge' + (projectChecked ? ' is-all' : ''));
        badge.dataset.tip = badge.textContent + ' tasks shared';
        tail.append(badge);
        meta.append(tail);
        c2.append(meta);
        pRow.append(c1, c2);
        frag.append(pRow);

        if (!expanded) continue;
        const pagedTasks = B.paginate(tasks, taskPages.get(p.id) || 1, B.LIST_PAGE_SIZE);
        taskPages.set(p.id, pagedTasks.page);
        for (const t of pagedTasks.items) {
          const tChecked = selectedTasks.has(t.id);
          const tRow = el('tr', null,
            'grant-task-row' + (t.status === 'done' ? ' is-done' : '') + (projectChecked ? ' is-covered' : ''));
          tRow.dataset.projectId = String(p.id);
          tRow.dataset.taskId = String(t.id);

          const tc1 = el('td', null, 'grant-task-cell');
          const tLabel = el('label', null, 'grant-check grant-task-check');
          const tBox = el('input');
          tBox.type = 'checkbox';
          tBox.checked = projectChecked || tChecked;
          tBox.disabled = projectChecked;
          tBox.onchange = () => {
            if (tBox.checked) {
              selectedTasks.add(t.id);
              taskWake.set(t.id, { wake: 'all', mode: 'direct', agents: new Set(), existed: taskWake.has(t.id), touched: true });
            } else {
              selectedTasks.delete(t.id);
              taskWake.delete(t.id);
            }
            emitChange();
            renderBody();
          };
          const tId = el('span', `#${t.id}`, 'grant-task-id tnum');
          const tTitle = el('span', t.title, 'grant-task-title');
          tTitle.dataset.tip = t.title;
          tLabel.append(tBox, tId, tTitle);
          tc1.append(tLabel);

          const tc2 = el('td');
          const tMeta = el('div', null, 'grant-meta');
          if (tChecked) {
            // A direct grant keeps its own wake even under a shared project (the server applies it within the project's).
            if (!taskWake.has(t.id)) taskWake.set(t.id, { wake: 'all', mode: 'direct', agents: new Set(), existed: false, touched: true });
            const st = taskWake.get(t.id);
            // 'inherit' on a direct row: a pre-v50 grant woke everyone (legacy_direct); otherwise it follows a shared
            // project (the same as all) or, alone, wakes no one.
            const shownWake = st.wake !== 'inherit' ? st.wake : (st.mode === 'legacy_direct' || projectChecked ? 'all' : 'none');
            tMeta.append(wakeControl('t', t.id, `#${t.id} ${t.title}`, DIRECT_TASK_WAKES, st, false, shownWake));
            // Under a shared project a direct task may follow the project (null); alone it needs its own Allow.
            tMeta.append(editControl('t', t.id, `#${t.id} ${t.title}`, st,
              { options: projectChecked ? TASK_EDIT_COVERED : TASK_EDIT_DIRECT, covered: projectChecked }));
          } else if (projectChecked) {
            const rule = taskWake.get(t.id);
            const shown = rule && rule.mode === 'inherit_restriction' ? rule : { wake: 'inherit', agents: new Set() };
            tMeta.append(wakeControl('t', t.id, `#${t.id} ${t.title}`, COVERED_TASK_WAKES, shown, true));
            tMeta.append(editControl('t', t.id, `#${t.id} ${t.title}`, rule && rule.mode === 'inherit_restriction' ? rule : null,
              { options: TASK_EDIT_COVERED, covered: true }));
          }
          const tTail = el('span', null, 'grant-tail');
          if (projectChecked) {
            const cov = el('span', 'Via project', 'grant-covered');
            cov.dataset.tip = 'Covered by project all-tasks grant';
            tTail.append(cov);
          }
          const stPill = el('span', statusLabel(t.status), 'grant-status is-' + statusClass(t.status));
          tTail.append(stPill);
          tMeta.append(tTail);
          tc2.append(tMeta);
          tRow.append(tc1, tc2);
          frag.append(tRow);
        }
        if (pagedTasks.pages > 1) {
          const tpRow = el('tr', null, 'grant-task-pager');
          tpRow.dataset.grantTaskProject = String(p.id);
          const tpCell = el('td');
          tpCell.colSpan = 2;
          tpCell.append(B.buildListPager(document, {
            page: pagedTasks.page,
            pages: pagedTasks.pages,
            total: tasks.length,
            pageSize: B.LIST_PAGE_SIZE,
            label: p.name + ' task pages',
            compact: true,
            onPage: (nextPage, dir) => {
              taskPages.set(p.id, nextPage);
              renderBody();
              const targetRow = Array.from(tbody.rows).find((r) => r.classList.contains('grant-task-pager')
                && r.dataset.grantTaskProject === String(p.id));
              B.restoreListPagerFocus(targetRow || tbody, dir);
            },
          }));
          tpRow.append(tpCell);
          frag.append(tpRow);
        }
      }
      tbody.replaceChildren(frag);
      B.syncListPager(grantPager, document, {
        page: pagedProjects.page,
        pages: pagedProjects.pages,
        total: rows.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Grant project pages',
        compact: true,
        fallback: search,
        onPage: (nextPage, dir) => {
          grantPage = nextPage;
          renderBody();
          B.restoreListPagerFocus(grantPager, dir, search);
        },
      });
      restoreFocus(savedFocus);
    }

    search.oninput = () => {
      query = search.value;
      searchOverrides.clear();
      grantPage = 1;
      taskPages.clear();
      renderBody();
    };
    search.onkeydown = (ev) => {
      if (ev.key === 'Enter') ev.preventDefault();
    };
    expandBtn.onclick = () => {
      const q = query.trim();
      for (const { p, tasks } of visibleRows()) {
        if (!tasks.length) continue;
        if (q) searchOverrides.set(p.id, true);
        else manualExpanded.add(p.id);
      }
      renderBody();
    };
    collapseBtn.onclick = () => {
      const q = query.trim();
      if (q) {
        for (const { p, tasks } of visibleRows()) {
          if (tasks.length) searchOverrides.set(p.id, false);
        }
      } else {
        manualExpanded.clear();
      }
      renderBody();
    };
    selectedBtn.onclick = () => {
      selectedOnly = !selectedOnly;
      grantPage = 1;
      taskPages.clear();
      renderBody();
    };

    renderBody();
    return {
      field,
      reset() {
        selectedProjects.clear();
        selectedTasks.clear();
        projectWake.clear();
        taskWake.clear();
        openPickers.clear();
        manualExpanded.clear();
        searchOverrides.clear();
        taskPages.clear();
        grantPage = 1;
        query = '';
        search.value = '';
        selectedOnly = false;
        renderBody();
      },
      value,
    };
  }

  function expiryPicker() {
    const field = el('div', null, 'guest-expiry');
    const label = el('span', 'Expires (optional)');
    label.id = 'guest-expiry-label';
    const trigger = button('', 'guest-date-trigger', show);
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', 'guest-expiry-calendar');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.setAttribute('aria-labelledby', label.id + ' guest-expiry-value');
    const value = el('span', 'Select date');
    value.id = 'guest-expiry-value';
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', '16');
    svg.setAttribute('height', '16');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', 'M4 5h16v15H4zM8 3v4m8-4v4M4 10h16');
    svg.append(path);
    trigger.append(svg, value);

    const dialog = el('dialog', null, 'guest-date-dialog');
    dialog.id = 'guest-expiry-calendar';
    dialog.setAttribute('aria-label', 'Select invite expiry date');
    const hint = el('p', 'Use the arrow keys to move between dates, month controls, and actions.', 'sr-only');
    hint.id = 'guest-expiry-hint';
    dialog.setAttribute('aria-describedby', hint.id);
    const head = el('div', null, 'guest-date-head');
    const month = el('span', null, 'tnum');
    month.id = 'guest-expiry-month';
    month.setAttribute('aria-live', 'polite');
    const prev = button('\u2039', 'ghost guest-date-nav', () => moveMonth(-1));
    const next = button('\u203A', 'ghost guest-date-nav', () => moveMonth(1));
    prev.setAttribute('aria-label', 'Previous month');
    next.setAttribute('aria-label', 'Next month');
    head.append(prev, month, next);

    const grid = el('div', null, 'guest-date-grid');
    grid.setAttribute('role', 'grid');
    grid.setAttribute('aria-labelledby', month.id);
    const weekdays = el('div', null, 'guest-date-weekdays');
    weekdays.setAttribute('role', 'row');
    for (const name of ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']) {
      const day = el('span', name.slice(0, 2));
      day.setAttribute('role', 'columnheader');
      day.setAttribute('aria-label', name);
      weekdays.append(day);
    }
    const foot = el('div', null, 'guest-date-foot');
    const clearValue = button('Clear', 'ghost', () => select(null));
    const close = button('Close', 'ghost', () => dialog.close());
    foot.append(clearValue, close);
    dialog.append(hint, head, grid, foot);
    field.append(label, trigger, dialog);

    const dateFormat = new Intl.DateTimeFormat('en-GB', { dateStyle: 'full', timeZone: 'UTC' });
    const shortDate = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeZone: 'UTC' });
    const monthFormat = new Intl.DateTimeFormat('en-GB', { month: 'long', year: 'numeric', timeZone: 'UTC' });
    const iso = date => date.toISOString().slice(0, 10);
    const dayAt = (date, amount) => new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate() + amount));
    let picked = null, cursor, view, today, firstVisible, lastVisible;
    function select(date) {
      picked = date;
      value.textContent = date ? shortDate.format(date) : 'Select date';
      trigger.classList.toggle('is-selected', !!date);
      if (dialog.open) dialog.close();
    }
    function show() {
      const now = new Date();
      today = new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()));
      cursor = picked || today;
      view = cursor;
      clearValue.disabled = !picked;
      const focused = render();
      trigger.focus({ preventScroll: true });
      dialog.showModal();
      trigger.setAttribute('aria-expanded', 'true');
      focused.focus({ preventScroll: true });
    }
    dialog.addEventListener('close', () => {
      trigger.setAttribute('aria-expanded', 'false');
    });
    function render() {
      month.textContent = monthFormat.format(view);
      const year = view.getUTCFullYear(), m = view.getUTCMonth();
      const first = new Date(Date.UTC(year, m, 1));
      firstVisible = dayAt(first, -first.getUTCDay());
      lastVisible = dayAt(firstVisible, 41);
      let date = firstVisible, focused;
      grid.replaceChildren(weekdays);
      for (let week = 0; week < 6; week++) {
        const row = el('div', null, 'guest-date-week');
        row.setAttribute('role', 'row');
        for (let weekday = 0; weekday < 7; weekday++, date = dayAt(date, 1)) {
          const cell = el('div');
          cell.setAttribute('role', 'gridcell');
          const dayValue = date;
          const selected = !!picked && iso(dayValue) === iso(picked);
          const active = iso(dayValue) === iso(cursor);
          const outside = dayValue.getUTCMonth() !== m;
          const btn = button(String(dayValue.getUTCDate()), 'guest-date-day' + (outside ? ' is-outside' : ''), () => select(dayValue));
          btn.tabIndex = active ? 0 : -1;
          btn.setAttribute('aria-label', dateFormat.format(dayValue));
          if (iso(dayValue) === iso(today)) btn.setAttribute('aria-current', 'date');
          cell.setAttribute('aria-selected', String(selected));
          if (btn.tabIndex === 0) focused = btn;
          cell.append(btn);
          row.append(cell);
        }
        grid.append(row);
      }
      return focused;
    }
    function moveMonth(amount) {
      const year = view.getUTCFullYear(), m = view.getUTCMonth() + amount;
      const last = new Date(Date.UTC(year, m + 1, 0)).getUTCDate();
      cursor = new Date(Date.UTC(year, m, Math.min(cursor.getUTCDate(), last)));
      view = cursor;
      return render();
    }
    dialog.addEventListener('keydown', ev => {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const target = ev.target;
      const week = target.closest('.guest-date-week');
      let control;
      if (week) {
        if (ev.key === 'ArrowUp' && week === weekdays.nextElementSibling) control = prev;
        if (ev.key === 'ArrowDown' && week === grid.lastElementChild) control = clearValue.disabled ? close : clearValue;
      } else {
        const inHead = head.contains(target);
        if ((ev.key === 'ArrowDown' && inHead) || (ev.key === 'ArrowUp' && foot.contains(target))) {
          control = grid.querySelector('[tabindex="0"]');
        } else if (ev.key === 'ArrowLeft') {
          control = inHead ? prev : clearValue;
        } else if (ev.key === 'ArrowRight') {
          control = inHead ? next : close;
        }
      }
      if (control && !control.disabled) {
        ev.preventDefault();
        control.focus();
        return;
      }
      if (!week) return;
      const offset = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7,
        Home: -cursor.getUTCDay(), End: 6 - cursor.getUTCDay() }[ev.key];
      if (offset !== undefined) {
        ev.preventDefault();
        cursor = dayAt(cursor, offset);
        if (cursor < firstVisible || cursor > lastVisible) view = cursor;
        render().focus();
      } else if (ev.key === 'PageUp' || ev.key === 'PageDown') {
        ev.preventDefault();
        moveMonth((ev.key === 'PageUp' ? -1 : 1) * (ev.shiftKey ? 12 : 1)).focus();
      }
    });
    return {
      field,
      trigger,
      reset() { select(null); },
      expiry: () => picked ? new Date(iso(picked) + 'T23:59:59').getTime() / 1000 : null,
    };
  }

  function avatarPersonFor(guestId, username) {
    const face = S.board?.guest_faces?.find(p => p.id === guestId);
    return face || { id: guestId, handle: username, display_name: username, kind: 'guest' };
  }

  const avatarKeys = new WeakMap();
  function syncAvatar(toggleBtn, guestId, username) {
    if (!toggleBtn) return;
    const person = avatarPersonFor(guestId, username);
    const key = JSON.stringify([person.display_name, person.handle, person.avatar]);
    if (avatarKeys.get(toggleBtn) === key) return;
    const oldAv = toggleBtn.querySelector('.avatar');
    if (oldAv) oldAv.remove();
    const av = avatar(person, 'sm');
    const chev = toggleBtn.querySelector('.guest-row-chev');
    if (chev) chev.after(av);
    else toggleBtn.prepend(av);
    avatarKeys.set(toggleBtn, key);
  }

  function syncAvatars() {
    const r = root();
    if (!r) return;
    for (const card of r.querySelectorAll('.guest-card[data-guest-id]')) {
      const id = Number(card.dataset.guestId);
      const name = card.dataset.username || card.querySelector('.guest-row-name')?.textContent || '';
      syncAvatar(card.querySelector('.guest-row-toggle'), id, name);
    }
  }

  function getGuestRev(id) { return guestRevealRev.get(String(id)) || 0; }
  function bumpGuestRev(id) {
    const k = String(id);
    guestRevealRev.set(k, (guestRevealRev.get(k) || 0) + 1);
    if (activeTokenReveal && activeTokenReveal.guestId != null && String(activeTokenReveal.guestId) === k) {
      activeTokenReveal = null;
    }
  }
  function tokenRevealValid(item) {
    return !!(item && item.token && item.paneRev === paneRev
      && (item.guestId == null || item.guestRev === getGuestRev(item.guestId))
      && isVisible());
  }
  function isVisible() {
    const node = root();
    const pane = node && node.closest('.pane');
    return !!(node && node.isConnected && !node.closest('[hidden]') && (!pane || pane.classList.contains('active')));
  }
  function clearReveal(scope) {
    paneRev++;
    activeTokenReveal = null;
    if (activeTokenWipe) { activeTokenWipe(); activeTokenWipe = null; }
    for (const card of (scope || document).querySelectorAll('#guest-admin-content .guest-token-reveal')) {
      const code = card.querySelector('code');
      if (code) code.textContent = '';
      card.remove();
    }
  }
  function clearCodeBanner() {
    if (activeTokenWipe) { activeTokenWipe(); activeTokenWipe = null; }
    const banner = root()?.querySelector('#guest-code-banner');
    if (!banner) return;
    for (const code of banner.querySelectorAll('code')) code.textContent = '';
    banner.replaceChildren();
    banner.hidden = true;
  }

  function clear() {
    spy?.reset();
    clearReveal(root());
    clearCodeBanner();
    guestRevealRev.clear();
    revision++;
    refreshAccounts = null;
    onMessageHandler = null;
    latestProjects = [];
    pageState = { status: 'active', q: '', page: 1, invitesPage: 1 };
    inviteFormOpen = false;
    openInvitesExpanded = false;
    unfilteredActiveCount = null;
    lastListData = null;
    expandedIds.clear();
    detailCache.clear();
    loadingDetailIds.clear();
    detailErrors.clear();
    detailSeq.clear();
    detailLoadedSeq.clear();
    accessEditingIds.clear();
    accessDrafts.clear();
    originEditingIds.clear();
    originDrafts.clear();
    originErrors.clear();
    root()?.replaceChildren();
    status()?.replaceChildren();
  }

  function buildListUrl(st) {
    const params = new URLSearchParams();
    params.set('page', String(st.page));
    params.set('limit', String(PAGE_SIZE));
    params.set('status', st.status === 'disabled' ? 'disabled' : 'active');
    const q = st.q ? String(st.q).slice(0, 160) : '';
    if (q) params.set('q', q);
    return `${BASE}?${params.toString()}`;
  }

  async function open(api, projects, issued, opts) {
    guestSpy()?.sync();
    if (opts && Object.prototype.hasOwnProperty.call(opts, 'onMessage')) onMessageHandler = opts.onMessage;
    if (Array.isArray(projects)) latestProjects = projects;
    const rev = ++revision;
    const r = root();
    if (!r) return;

    const focusGuestId = opts && opts.focusGuestId != null ? Number(opts.focusGuestId) : null;
    let searchTimer = null;

    function hasFreshDetail(guestId) {
      const k = String(guestId);
      return detailCache.has(k)
        && detailLoadedSeq.get(k) === detailSeq.get(k)
        && !loadingDetailIds.has(k);
    }

    function latestSummary(guestId) {
      return (lastListData && Array.isArray(lastListData.guests))
        ? (lastListData.guests.find(item => item.guest_id === guestId) || null)
        : null;
    }

    async function fetchDetail(guestId) {
      const key = String(guestId);
      const mySeq = (detailSeq.get(key) || 0) + 1;
      detailSeq.set(key, mySeq);
      loadingDetailIds.add(key);
      detailErrors.delete(key);
      const isCurrent = () => rev === revision && detailSeq.get(key) === mySeq;
      try {
        const d = await api('GET', `${BASE}/${guestId}`);
        if (!isCurrent()) return null;
        detailCache.set(key, d);
        detailLoadedSeq.set(key, mySeq);
        return d;
      } catch (e) {
        if (isCurrent()) {
          detailLoadedSeq.delete(key);
          detailErrors.set(key, e.message);
        }
        return null;
      } finally {
        if (detailSeq.get(key) === mySeq || rev !== revision) {
          loadingDetailIds.delete(key);
        }
      }
    }

    async function locateFocusGuest(guestId) {
      const d = await fetchDetail(guestId);
      if (!d || rev !== revision) return false;
      pageState.status = d.status === 'disabled' ? 'disabled' : 'active';
      pageState.q = '';
      expandedIds.add(String(guestId));
      let scanPage = 1;
      while (rev === revision) {
        const chunk = await api('GET', `${BASE}?page=${scanPage}&limit=50&status=${pageState.status}`);
        if (rev !== revision) return false;
        const rows = chunk.guests || [];
        const idx = rows.findIndex(item => item.guest_id === guestId);
        if (idx >= 0) {
          const offset = (scanPage - 1) * 50 + idx;
          pageState.page = Math.floor(offset / PAGE_SIZE) + 1;
          return true;
        }
        if (scanPage * 50 >= (chunk.total || 0) || !rows.length) break;
        scanPage += 1;
      }
      pageState.page = 1;
      return true;
    }

    let listSeq = 0;
    let latestReload = null;

    async function fetchListSnapshot({ refreshOpenDetails = false, forceDetailIds = [], seq } = {}) {
      const mySeq = seq == null ? ++listSeq : seq;
      const stale = () => rev !== revision || mySeq !== listSeq;
      const cntPromise = pageState.q
        ? api('GET', `${BASE}?page=1&limit=1&status=active`).catch(() => null)
        : null;
      let data = await api('GET', buildListUrl(pageState));
      if (stale()) return null;
      const pages = Math.max(1, Math.ceil((data.total || 0) / PAGE_SIZE));
      if (pageState.page > pages) {
        pageState.page = pages;
        data = await api('GET', buildListUrl(pageState));
        if (stale()) return null;
      }
      if (!pageState.q) {
        unfilteredActiveCount = data.active_count;
      } else if (cntPromise) {
        const cntRes = await cntPromise;
        if (!stale() && cntRes && cntRes.active_count != null) {
          unfilteredActiveCount = cntRes.active_count;
        }
      }
      const detailIds = new Set((forceDetailIds || []).map(String));
      if (refreshOpenDetails) {
        for (const row of (data.guests || [])) {
          const gid = String(row.guest_id);
          if (expandedIds.has(gid)) detailIds.add(gid);
        }
      }
      if (detailIds.size) {
        await Promise.all([...detailIds].map(id => fetchDetail(id)));
        if (stale()) return null;
      }
      return data;
    }

    let focusedOk = false;
    try {
      if (focusGuestId != null && Number.isFinite(focusGuestId)) {
        focusedOk = await locateFocusGuest(focusGuestId);
        if (rev !== revision) return;
      }
      const data = await fetchListSnapshot({ refreshOpenDetails: expandedIds.size > 0 });
      if (!data || rev !== revision) return;
      lastListData = data;
    } catch (e) {
      if (rev === revision) {
        status().textContent = e.message;
        const errEl = el('p', e.message, 'error');
        errEl.setAttribute('role', 'alert');
        r.replaceChildren(errEl);
      }
      return;
    }

    // Mount page shell cleanly once per open().
    const accounts = el('section', null, 'admin-section guest-accounts');
    const pageHead = el('div', null, 'guest-page-head');
    const titleWrap = el('div', null, 'guest-page-title-wrap');
    titleWrap.append(el('h2', 'My guests', 'pane-title'));
    const activePill = el('span', '', 'pill ok guest-active-pill');
    titleWrap.append(activePill);
    const inviteToggle = button('+ Invite guest', 'primary guest-invite-toggle');
    inviteToggle.setAttribute('aria-controls', 'guest-invite-panel');
    inviteToggle.setAttribute('aria-expanded', String(inviteFormOpen));
    pageHead.append(titleWrap, inviteToggle);

    const invitePanel = el('div', null, 'guest-invite');
    invitePanel.id = 'guest-invite-panel';
    invitePanel.hidden = !inviteFormOpen;
    invitePanel.append(el('p',
      "Guests sign in at /guest and see only what you share here. They can post and react in those chats. Their messages don't wake agents unless you allow it on their account.",
      'muted lede'));
    const inviteForm = el('form');
    const fields = el('div', null, 'form-row guest-fields');
    const invName = el('input');
    invName.maxLength = 160;
    const expires = expiryPicker();
    invName.setAttribute('aria-keyshortcuts', 'ArrowDown');
    expires.trigger.setAttribute('aria-keyshortcuts', 'ArrowUp');
    fields.append(labelField('Label', invName), expires.field);
    // Task #365: live widgets are off unless the invite allows them.
    const permRow = (cls, title, hint) => {
      const row = el('label', null, 'guest-perm'), text = el('span', null, 'guest-perm-text');
      const name = el('span', title), help = el('small', hint), box = el('input');
      name.id = cls + '-name';
      help.id = cls + '-hint';
      box.type = 'checkbox';
      box.className = cls + ' guest-switch';
      box.setAttribute('aria-labelledby', name.id);
      box.setAttribute('aria-describedby', help.id);
      text.append(name, help);
      row.append(text, box);
      return [row, box];
    };
    const [liveRow, liveBox] = permRow('guest-invite-live', 'Can create live widgets', 'Post interactive widgets in the chats you share.');
    const [editRow, editBox] = permRow('guest-invite-edit', 'Can edit widget state', 'Only where Edit widgets is on below.');
    const permsLabel = el('span', 'Permissions', 'guest-form-label');
    permsLabel.id = 'guest-perms-label';
    const perms = el('div', null, 'guest-perms');
    perms.setAttribute('role', 'group');
    perms.setAttribute('aria-labelledby', permsLabel.id);
    perms.append(liveRow, editRow);
    const grant = assignments(latestProjects, {});
    const inviteSubmit = el('button', 'Create invite', 'primary ctl-face');
    inviteSubmit.type = 'submit';
    const inviteCancel = button('Cancel', 'quiet', () => {
      invName.value = '';
      expires.reset();
      grant.reset();
      liveBox.checked = false;
      editBox.checked = false;
      inviteErr.textContent = '';
      inviteErr.hidden = true;
      inviteFormOpen = false;
      syncInviteVisibility();
      inviteToggle.focus();
    });
    const inviteActs = el('div', null, 'guest-invite-actions');
    inviteActs.append(inviteSubmit, inviteCancel);
    const inviteErr = el('p', null, 'error guest-inline-error');
    inviteErr.setAttribute('role', 'alert');
    inviteErr.hidden = true;
    inviteForm.append(fields, permsLabel, perms, grant.field, inviteActs, inviteErr);
    // Tab never moves focus on the board, so the arrows walk the form down to the Access search and back.
    const stops = [invName, expires.trigger, liveBox, editBox, grant.field.querySelector('.grant-search')];
    inviteForm.addEventListener('keydown', ev => {
      if (ev.defaultPrevented || ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      const at = stops.indexOf(ev.target);
      const target = at < 0 ? null : ev.key === 'ArrowDown' ? stops[at + 1] : ev.key === 'ArrowUp' ? stops[at - 1] : null;
      if (!target) return;
      ev.preventDefault();
      target.focus();
    });
    invitePanel.append(inviteForm);

    function syncInviteVisibility() {
      invitePanel.hidden = !inviteFormOpen;
      inviteToggle.setAttribute('aria-expanded', String(inviteFormOpen));
    }
    inviteToggle.onclick = () => {
      inviteFormOpen = !inviteFormOpen;
      syncInviteVisibility();
      if (inviteFormOpen) invName.focus({ preventScroll: true });
    };

    const codeBanner = el('div', null, 'guest-code-banner');
    codeBanner.id = 'guest-code-banner';
    codeBanner.hidden = true;

    const openSec = el('div', null, 'guest-open');
    const openDisclosure = button('', 'guest-open-disclosure quiet-disclosure', () => {
      openInvitesExpanded = !openInvitesExpanded;
      renderOpenInvites();
    });
    const openChevron = el('span', null, 'guest-disclosure-chevron quiet-disclosure-chevron');
    openChevron.setAttribute('aria-hidden', 'true');
    openChevron.append(icon('chevron', 12));
    const openLabel = el('span', 'Open invites');
    const openCount = el('span', '', 'conv-group-count');
    openCount.setAttribute('aria-hidden', 'true');
    openDisclosure.append(openChevron, openLabel, openCount);
    const openWrap = el('div');
    openWrap.id = 'guest-open-invites-panel';
    openWrap.hidden = true;
    openDisclosure.setAttribute('aria-controls', openWrap.id);
    const openList = el('div');
    const openPager = el('div', null, 'section-pager');
    openPager.hidden = true;
    openWrap.append(openList, openPager);
    openSec.append(openDisclosure, openWrap);

    const toolbar = el('div', null, 'guest-toolbar');
    const searchInput = el('input', null, 'guest-search');
    searchInput.type = 'search';
    searchInput.maxLength = 160;
    searchInput.placeholder = 'Search guests';
    searchInput.autocomplete = 'off';
    searchInput.value = String(pageState.q || '').slice(0, 160);
    pageState.q = searchInput.value.trim();
    searchInput.setAttribute('aria-label', 'Search guests');

    const statusSeg = el('div', null, 'seg guest-status-seg ctl-seg');
    statusSeg.setAttribute('role', 'radiogroup');
    statusSeg.setAttribute('aria-label', 'Filter guest accounts by status');
    const segActive = button('', 'seg-btn');
    segActive.setAttribute('role', 'radio');
    segActive.dataset.guestStatus = 'active';
    const segDisabled = button('', 'seg-btn');
    segDisabled.setAttribute('role', 'radio');
    segDisabled.dataset.guestStatus = 'disabled';
    statusSeg.append(segActive, segDisabled);
    toolbar.append(searchInput, statusSeg);

    const filterErr = el('p', null, 'error guest-inline-error guest-filter-error');
    filterErr.setAttribute('role', 'alert');
    filterErr.hidden = true;
    const listEl = el('div', null, 'guest-list');
    const listPager = el('div', null, 'section-pager guest-accounts-pager');
    listPager.hidden = true;
    const emptyMsg = el('p', null, 'muted guest-empty');
    emptyMsg.hidden = true;
    const envOriginsEl = el('p', null, 'muted guest-env-origins');
    envOriginsEl.hidden = true;

    accounts.append(pageHead, invitePanel, codeBanner, openSec, toolbar, filterErr, listEl, listPager, emptyMsg);
    r.replaceChildren(accounts, envOriginsEl);
    status().replaceChildren();

    function showFilterError(msg) {
      filterErr.textContent = msg;
      filterErr.hidden = false;
      status().textContent = msg;
    }

    function clearFilterError() {
      filterErr.textContent = '';
      filterErr.hidden = true;
    }

    function syncSegmentedFilter() {
      const d = lastListData || { active_count: 0, disabled_count: 0 };
      const actCount = unfilteredActiveCount != null ? unfilteredActiveCount : d.active_count;
      activePill.textContent = `${actCount} active`;
      segActive.textContent = `Active (${d.active_count})`;
      segDisabled.textContent = `Disabled (${d.disabled_count})`;
      const isAct = pageState.status !== 'disabled';
      segActive.setAttribute('aria-checked', String(isAct));
      segActive.tabIndex = isAct ? 0 : -1;
      segDisabled.setAttribute('aria-checked', String(!isAct));
      segDisabled.tabIndex = isAct ? -1 : 0;
    }

    let committedFilter = {
      status: pageState.status,
      q: pageState.q,
      page: (lastListData && lastListData.page) || pageState.page,
    };

    function restoreCommittedFilter() {
      pageState.status = committedFilter.status;
      pageState.q = committedFilter.q;
      pageState.page = committedFilter.page;
      if (searchInput.value !== committedFilter.q) {
        searchInput.value = committedFilter.q;
      }
      syncSegmentedFilter();
    }

    async function setStatusFilter(nextStatus, { focusBtn = false } = {}) {
      const normalized = nextStatus === 'disabled' ? 'disabled' : 'active';
      if (normalized === pageState.status) {
        if (focusBtn) (normalized === 'disabled' ? segDisabled : segActive).focus({ preventScroll: true });
        return;
      }
      if (searchTimer) {
        clearTimeout(searchTimer);
        searchTimer = null;
      }
      pageState.status = normalized;
      pageState.page = 1;
      syncSegmentedFilter();
      if (focusBtn) (normalized === 'disabled' ? segDisabled : segActive).focus({ preventScroll: true });
      const res = await reloadView({ refreshOpenDetails: true, reportError: true });
      if (res && !res.ok && res.error && rev === revision) {
        restoreCommittedFilter();
        showFilterError(res.error.message || 'Could not load guest list.');
      }
    }
    segActive.onclick = () => setStatusFilter('active');
    segDisabled.onclick = () => setStatusFilter('disabled');
    statusSeg.addEventListener('keydown', ev => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
      const key = ev.key;
      if (key === 'ArrowLeft' || key === 'ArrowUp' || key === 'Home') {
        ev.preventDefault();
        setStatusFilter(key === 'Home' ? 'active' : (pageState.status === 'active' ? 'disabled' : 'active'), { focusBtn: true });
      } else if (key === 'ArrowRight' || key === 'ArrowDown' || key === 'End') {
        ev.preventDefault();
        setStatusFilter(key === 'End' ? 'disabled' : (pageState.status === 'active' ? 'disabled' : 'active'), { focusBtn: true });
      }
    });

    async function runSearchFilter() {
      if (searchTimer) {
        clearTimeout(searchTimer);
        searchTimer = null;
      }
      const raw = searchInput.value;
      if (raw.length > 160) searchInput.value = raw.slice(0, 160);
      const nextQ = searchInput.value.trim().slice(0, 160);
      pageState.q = nextQ;
      pageState.page = 1;
      const res = await reloadView({ refreshOpenDetails: true, reportError: true });
      if (res && !res.ok && res.error && rev === revision) {
        restoreCommittedFilter();
        showFilterError(res.error.message || 'Search failed.');
      }
    }

    searchInput.oninput = () => {
      if (searchInput.value.length > 160) searchInput.value = searchInput.value.slice(0, 160);
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        searchTimer = null;
        if (rev === revision) runSearchFilter();
      }, 160);
    };
    searchInput.onkeydown = ev => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        if (searchTimer) { clearTimeout(searchTimer); searchTimer = null; }
        runSearchFilter();
      } else if (ev.key === 'Escape' && searchInput.value) {
        ev.preventDefault();
        searchInput.value = '';
        if (searchTimer) { clearTimeout(searchTimer); searchTimer = null; }
        runSearchFilter();
      }
    };

    function showCode(item) {
      const rec = item || issued;
      if (!rec) return;
      if (activeTokenWipe) { activeTokenWipe(); activeTokenWipe = null; }
      activeTokenReveal = null;
      const area = el('div', null, 'code-card' + (rec.token ? ' guest-token-reveal' : ''));
      area.setAttribute('role', 'status');
      if (rec.token) {
        let secret = rec.token;
        if (rec.guestId != null) area.dataset.tokenGuestId = String(rec.guestId);
        const tokenEl = el('code', secret);
        activeTokenWipe = () => {
          secret = null;
          tokenEl.textContent = '';
        };
        const row = el('div', null, 'guest-code-line');
        const btnRow = el('div', null, 'guest-token-reveal-actions');
        const copy = button('Copy token', 'primary', async () => {
          if (!secret) return;
          if (await copyText(secret)) status().textContent = 'Token copied.';
          else {
            const range = document.createRange();
            range.selectNodeContents(tokenEl);
            const sel = getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
          }
        });
        const dismiss = button('Dismiss', 'quiet', () => {
          clearGuestReveal(rec.guestId, true);
          r.querySelector(`[data-guest-id="${rec.guestId}"] .guest-token-rotate`)?.focus({ preventScroll: true });
        });
        btnRow.append(copy, dismiss);
        row.append(tokenEl, btnRow);
        area.append(
          el('strong', 'API token for ' + rec.label),
          el('span', "Shown once. You won't see this again.", 'muted'),
          row
        );
        codeBanner.replaceChildren(area);
        codeBanner.hidden = false;
        copy.focus({ preventScroll: true });
        return;
      }
      const url = new URL('/guest', location.origin);
      if (rec.reset) url.hash = 'reset';
      else url.searchParams.set('invite', rec.code);
      const expText = new Date(rec.expires_at * 1000).toLocaleString();
      area.append(
        el('strong', (rec.reset ? 'Reset code for ' : 'Invite for ') + rec.label),
        el('span', 'Shown once. It works once and expires ' + expText + '.', 'muted')
      );
      if (rec.reset) area.append(el('code', rec.code));
      const line = el('div', null, 'guest-code-line');
      const link = el('code', url.href);
      const copy = button(rec.reset ? 'Copy reset details' : 'Copy link', 'primary', async () => {
        const details = rec.reset ? rec.code + '\n' + url.href : url.href;
        if (await copyText(details)) status().textContent = rec.reset ? 'Reset details copied.' : 'Link copied.';
        else {
          const range = document.createRange();
          range.selectNodeContents(link);
          const sel = getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
        }
      });
      const dismiss = button('Dismiss', 'quiet', () => {
        area.remove();
        if (!codeBanner.childElementCount) codeBanner.hidden = true;
      });
      const btnRow = el('div', null, 'guest-token-reveal-actions');
      btnRow.append(copy, dismiss);
      line.append(link, btnRow);
      area.append(line);
      codeBanner.replaceChildren(area);
      codeBanner.hidden = false;
      copy.focus({ preventScroll: true });
    }

    function clearGuestReveal(guestId, invalidate) {
      if (invalidate && guestId != null) bumpGuestRev(guestId);
      for (const card of r.querySelectorAll('.guest-token-reveal')) {
        if (guestId == null || card.dataset.tokenGuestId === String(guestId)) {
          if (activeTokenWipe) { activeTokenWipe(); activeTokenWipe = null; }
          const code = card.querySelector('code');
          if (code) code.textContent = '';
          card.remove();
        }
      }
      if (!codeBanner.childElementCount) codeBanner.hidden = true;
    }

    function pulseGuestRow(gid) {
      if (gid == null) return;
      const card = r.querySelector(`.guest-card[data-guest-id="${gid}"]`);
      if (!card) return;
      card.classList.remove('is-saved-pulse');
      void card.offsetWidth;
      card.classList.add('is-saved-pulse');
      card.addEventListener('animationend', () => card.classList.remove('is-saved-pulse'), { once: true });
    }

    function showPanelError(scopeEl, msg) {
      if (!scopeEl) return;
      let err = scopeEl.querySelector(':scope > .guest-inline-error');
      if (!err) {
        err = el('p', null, 'error guest-inline-error');
        err.setAttribute('role', 'alert');
        scopeEl.append(err);
      }
      err.textContent = msg;
      err.hidden = false;
    }

    function clearPanelErrors(scopeEl) {
      for (const err of (scopeEl || r).querySelectorAll('.guest-inline-error')) err.remove();
    }

    async function mutateGuest(btn, method, suffix, body, successMsg, optsMut) {
      const o = optsMut || {};
      btn.disabled = true;
      const errScope = o.errorScope || btn.closest('.guest-panel, .guest-invite, .admin-section');
      clearPanelErrors(errScope);
      const pRev = paneRev;
      let gRev = null;
      if (o.issuedFor && o.issuedFor.guestId != null) {
        bumpGuestRev(o.issuedFor.guestId);
        clearGuestReveal(o.issuedFor.guestId, false);
        gRev = getGuestRev(o.issuedFor.guestId);
      }
      try {
        const result = await api(method, BASE + suffix, body);
        if (rev !== revision) return false;
        if (o.onResult) await o.onResult(result);
        await reloadView({ refreshOpenDetails: true, forceDetailIds: o.guestId != null ? [o.guestId] : [] });
        if (rev !== revision) return false;
        if (successMsg) {
          status().textContent = successMsg;
          if (typeof toast === 'function') toast(successMsg);
        }
        if (result && result.token && o.issuedFor) {
          const cand = { token: result.token, guestId: o.issuedFor.guestId, label: o.issuedFor.label, paneRev: pRev, guestRev: gRev };
          activeTokenReveal = null;
          if (tokenRevealValid(cand)) showCode(cand);
        } else if (result && result.code && o.issuedFor) {
          showCode({ ...result, ...o.issuedFor });
        }
        if (o.after && isVisible()) o.after();
        return true;
      } catch (e) {
        const msg = o.conflictMessage && e.data?.error === 'handle_taken' ? o.conflictMessage : e.message;
        if (rev === revision) {
          status().textContent = msg;
          if (errScope) showPanelError(errScope, msg);
          if (typeof toast === 'function') toast(msg, 'bad');
        }
        return false;
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    }

    inviteForm.onsubmit = async ev => {
      ev.preventDefault();
      inviteSubmit.disabled = true;
      inviteErr.hidden = true;
      const labelText = invName.value;
      const body = { label: labelText, can_create_live_widget: liveBox.checked, can_edit_widget_state: editBox.checked, ...grant.value() };
      const exp = expires.expiry();
      if (exp !== null) body.expires_at = exp;
      try {
        const result = await api('POST', BASE + '/invites', body);
        if (rev !== revision) return;
        invName.value = '';
        expires.reset();
        grant.reset();
        liveBox.checked = false;
        editBox.checked = false;
        inviteFormOpen = false;
        syncInviteVisibility();
        if (result && result.code) showCode({ ...result, label: labelText || 'guest' });
        await reloadView({ refreshOpenDetails: true });
        if (rev === revision && !result?.code) {
          status().textContent = 'Invite created.';
          if (typeof toast === 'function') toast('Invite created.');
        }
      } catch (e) {
        if (rev === revision) {
          inviteErr.textContent = e.message;
          inviteErr.hidden = false;
          status().textContent = e.message;
          if (typeof toast === 'function') toast(e.message, 'bad');
        }
      } finally {
        if (inviteSubmit.isConnected) inviteSubmit.disabled = false;
      }
    };

    function renderOpenInvites() {
      const pending = (lastListData && lastListData.invites) || [];
      if (!pending.length) {
        openSec.hidden = true;
        openWrap.hidden = true;
        openList.replaceChildren();
        return;
      }
      openSec.hidden = false;
      openDisclosure.classList.toggle('is-open', openInvitesExpanded);
      openDisclosure.setAttribute('aria-expanded', String(openInvitesExpanded));
      openDisclosure.setAttribute('aria-label', `${openInvitesExpanded ? 'Hide' : 'Show'} open invites, ${pending.length}`);
      openCount.textContent = `(${pending.length})`;
      openWrap.hidden = !openInvitesExpanded;
      if (!openInvitesExpanded) return;

      const B = window.LyraBoard;
      const paged = B.paginate(pending, pageState.invitesPage, PAGE_SIZE);
      pageState.invitesPage = paged.page;
      const table = el('table', null, 'guest-invite-table'), head = el('tr'), body = el('tbody');
      table.append(el('caption', 'Open guest invites', 'sr-only'));
      for (const colName of ['Label', 'Access', 'Expires']) {
        const th = el('th', colName);
        th.scope = 'col';
        head.append(th);
      }
      const actTh = el('th');
      actTh.scope = 'col';
      actTh.append(el('span', 'Actions', 'sr-only'));
      head.append(actTh);
      const thead = el('thead');
      thead.append(head);
      table.append(thead, body);

      for (const item of paged.items) {
        const row = el('tr');
        row.dataset.inviteId = item.invite_id;
        const lbl = el('td', null, 'guest-invite-label');
        lbl.append(el('strong', item.label || 'Invitation'));
        const expDays = Math.max(1, Math.ceil((item.expires_at * 1000 - Date.now()) / 86400000));
        const expiry = el('td', 'in ' + plural(expDays, 'day'), 'num');
        expiry.dataset.tip = new Date(item.expires_at * 1000).toLocaleString();
        const cancel = button('Cancel', 'danger', async () => {
          if (await confirmDialog('cancel-invite', { id: item.invite_id, display_name: item.label })) {
            mutateGuest(cancel, 'DELETE', '/invites/' + item.invite_id, undefined, 'Invitation cancelled.', {
              errorScope: openWrap,
            });
          }
        });
        cancel.setAttribute('aria-label', 'Cancel the invite ' + (item.label || 'Invitation'));
        const act = el('td', null, 'act');
        act.append(cancel);
        row.append(lbl, el('td', accessCountText(item), 'muted'), expiry, act);
        body.append(row);
      }
      openList.replaceChildren(table);
      B.syncListPager(openPager, document, {
        page: paged.page,
        pages: paged.pages,
        total: pending.length,
        pageSize: PAGE_SIZE,
        label: 'Open guest invites pages',
        compact: true,
        fallback: openList.querySelector('button'),
        onPage: (nextPage, dir) => {
          pageState.invitesPage = nextPage;
          renderOpenInvites();
          B.restoreListPagerFocus(openPager, dir, openList.querySelector('button'));
        },
      });
    }

    function syncRowPills(pillsEl, active, canMsg, hasOrigin) {
      pillsEl.replaceChildren(
        el('span', active ? 'Active' : 'Disabled', active ? 'pill ok' : 'pill')
      );
      if (active && canMsg) pillsEl.append(el('span', 'Agents on', 'pill info guest-agents-pill'));
      if (active && hasOrigin) pillsEl.append(el('span', 'Origin set', 'pill guest-origin-pill'));
    }

    function buildExpandedPanel(summary, panel) {
      const id = summary.guest_id;
      const key = String(id);
      const detail = detailCache.get(key) || null;
      const isLoading = loadingDetailIds.has(key) && !detail;
      const errMsg = detailErrors.get(key) || '';
      const active = (detail ? detail.status : summary.status) === 'active';

      if (isLoading) {
        panel.replaceChildren(el('p', 'Loading guest details\u2026', 'muted'));
        return;
      }
      if (!detail && errMsg) {
        const retry = button('Retry', 'ghost', async () => {
          const p = fetchDetail(id);
          const reqSeq = detailSeq.get(key);
          buildExpandedPanel(latestSummary(id) || summary, panel);
          await p;
          if (rev === revision && panel.isConnected && detailSeq.get(key) === reqSeq) {
            buildExpandedPanel(latestSummary(id) || summary, panel);
          }
        });
        const err = el('p', errMsg, 'error');
        err.setAttribute('role', 'alert');
        panel.replaceChildren(err, retry);
        return;
      }
      const g = detail || summary;
      const freshDetail = hasFreshDetail(id);

      if (!active) {
        const row = el('div', null, 'guest-panel-row');
        row.append(
          el('span', 'Status', 'guest-panel-label'),
          el('span', disabledDate(g.disabled_at) || 'Disabled', 'guest-panel-val muted')
        );
        const enableBtn = button('Re-enable', 'ghost guest-enable', () => {
          mutateGuest(enableBtn, 'POST', `/${id}/enable`, {},
            `${g.username} re-enabled. They can sign in again.`, {
              guestId: id,
              errorScope: panel,
              conflictMessage: `${g.username} can't be re-enabled: the name ${g.username} is now in use.`,
              onResult: () => {
                expandedIds.delete(key);
                pageState.status = 'active';
                pageState.page = 1;
                unfilteredActiveCount = null;
                detailCache.delete(key);
                detailLoadedSeq.delete(key);
              },
              after: () => {
                r.querySelector(`.guest-card[data-guest-id="${id}"] .guest-row-toggle`)?.focus({ preventScroll: true });
              },
            });
        });
        enableBtn.setAttribute('aria-label', 'Re-enable ' + g.username);
        const ctrl = el('div', null, 'guest-panel-ctl');
        ctrl.append(enableBtn);
        row.append(ctrl);
        panel.replaceChildren(row);
        return;
      }

      const frag = document.createDocumentFragment();

      // 1. Access row
      const group = (title) => frag.append(el('h3', title, 'guest-panel-group'));
      group('Permissions');
      const accessRow = el('div', null, 'guest-panel-row guest-panel-row-access');
      const accessLabel = el('span', 'Access', 'guest-panel-label');
      const accessValWrap = el('div', null, 'guest-panel-val');
      const countLine = el('div', g.project_ids ? formatAccessCount(g.project_ids.length, (g.task_ids || []).length) : accessCountText(g));
      accessValWrap.append(countLine);
      const namesLine = accessNamesText(g, latestProjects);
      if (namesLine) accessValWrap.append(el('div', namesLine, 'muted guest-access-names'));
      const accessCtl = el('div', null, 'guest-panel-ctl');
      const editBtn = button(accessEditingIds.has(key) ? 'Close' : 'Edit', 'ghost guest-edit', async () => {
        if (accessEditingIds.has(key)) {
          accessEditingIds.delete(key);
          accessDrafts.delete(key);
          buildExpandedPanel(summary, panel);
          panel.querySelector('.guest-edit')?.focus({ preventScroll: true });
          return;
        }
        if (!hasFreshDetail(id)) await fetchDetail(id);
        if (rev !== revision) return;
        if (!hasFreshDetail(id)) {
          buildExpandedPanel(summary, panel);
          return;
        }
        accessEditingIds.add(key);
        buildExpandedPanel(summary, panel);
        panel.querySelector('.guest-access-editor input')?.focus({ preventScroll: true });
      });
      editBtn.setAttribute('aria-expanded', String(accessEditingIds.has(key)));
      editBtn.setAttribute('aria-label', 'Edit access for ' + g.username);
      accessCtl.append(editBtn);
      accessRow.append(accessLabel, accessValWrap, accessCtl);
      frag.append(accessRow);

      if (accessEditingIds.has(key)) {
        const editor = el('div', null, 'guest-access-editor');
        const draftSource = accessDrafts.get(key) || g;
        const picker = assignments(latestProjects, draftSource, val => accessDrafts.set(key, val));
        const edActs = el('div', null, 'guest-access-actions');
        const saveBtn = button('Save access', 'primary', () => {
          if (!hasFreshDetail(id)) return;
          mutateGuest(saveBtn, 'PATCH', `/${id}`, picker.value(), 'Access saved.', {
            guestId: id,
            errorScope: editor,
            onResult: () => {
              accessEditingIds.delete(key);
              accessDrafts.delete(key);
            },
            after: () => {
              pulseGuestRow(id);
              r.querySelector(`.guest-card[data-guest-id="${id}"] .guest-edit`)?.focus({ preventScroll: true });
            },
          });
        });
        saveBtn.disabled = !freshDetail;
        const cancelBtn = button('Cancel', 'quiet', () => {
          accessEditingIds.delete(key);
          accessDrafts.delete(key);
          buildExpandedPanel(summary, panel);
          panel.querySelector('.guest-edit')?.focus({ preventScroll: true });
        });
        edActs.append(saveBtn, cancelBtn);
        editor.append(picker.field);
        if (!freshDetail && errMsg) {
          const staleErr = el('p', errMsg, 'error guest-inline-error');
          staleErr.setAttribute('role', 'alert');
          const retryDet = button('Retry details', 'ghost', async () => {
            const p = fetchDetail(id);
            const reqSeq = detailSeq.get(key);
            buildExpandedPanel(latestSummary(id) || summary, panel);
            await p;
            if (rev === revision && panel.isConnected && detailSeq.get(key) === reqSeq) {
              buildExpandedPanel(latestSummary(id) || summary, panel);
            }
          });
          editor.append(staleErr, retryDet);
        }
        editor.append(edActs);
        frag.append(editor);
      }

      // 2. Agents row
      const agentsRow = el('div', null, 'guest-panel-row');
      agentsRow.append(el('span', 'Agents', 'guest-panel-label'), el('span', 'Messages can wake agents', 'guest-panel-val'));
      const agentsCtl = el('div', null, 'guest-panel-ctl');
      const agentSwitch = el('button', null, 'guest-agent-switch');
      agentSwitch.type = 'button';
      agentSwitch.setAttribute('role', 'switch');
      agentSwitch.setAttribute('aria-checked', g.can_message_agents ? 'true' : 'false');
      agentSwitch.setAttribute('aria-label', 'Messages can wake agents for ' + g.username);
      const swKnob = el('span', null, 'notify-switch');
      swKnob.setAttribute('aria-hidden', 'true');
      agentSwitch.append(swKnob);
      agentSwitch.onclick = async () => {
        if (agentSwitch.disabled || agentSwitch.getAttribute('aria-busy') === 'true') return;
        const prev = agentSwitch.getAttribute('aria-checked') === 'true';
        const next = !prev;
        agentSwitch.setAttribute('aria-checked', String(next));
        agentSwitch.setAttribute('aria-busy', 'true');
        agentSwitch.disabled = true;
        const card = panel.closest('.guest-card');
        if (card) {
          card.dataset.canMessageAgents = next ? '1' : '0';
          const pills = card.querySelector('.guest-row-pills');
          if (pills) syncRowPills(pills, true, next, card.dataset.hasOrigin === '1');
        }
        try {
          await api('PATCH', `${BASE}/${id}`, { can_message_agents: next });
          if (rev !== revision) return;
          if (detailCache.has(key)) detailCache.get(key).can_message_agents = next;
          if (lastListData && Array.isArray(lastListData.guests)) {
            const sumRow = lastListData.guests.find(item => item.guest_id === id);
            if (sumRow) sumRow.can_message_agents = next;
          }
          const msg = next ? `${g.username} can now message agents.` : `${g.username}'s messages no longer reach agents.`;
          status().textContent = msg;
          if (typeof toast === 'function') toast(msg);
        } catch (e) {
          if (rev === revision && agentSwitch.isConnected) {
            agentSwitch.setAttribute('aria-checked', String(prev));
            if (card) {
              card.dataset.canMessageAgents = prev ? '1' : '0';
              const pills = card.querySelector('.guest-row-pills');
              if (pills) syncRowPills(pills, true, prev, card.dataset.hasOrigin === '1');
            }
            status().textContent = e.message;
            if (typeof toast === 'function') toast(e.message, 'bad');
          }
        } finally {
          if (agentSwitch.isConnected) {
            agentSwitch.removeAttribute('aria-busy');
            agentSwitch.disabled = false;
          }
        }
      };
      agentsCtl.append(agentSwitch);
      agentsRow.append(agentsCtl);
      frag.append(agentsRow);

      // 2b. Live widgets (Task #365): the Guest-level switch, then the API token's, and the effective summary.
      const liveSwitch = (cls, label, on, disabledReason, body, okMsg) => {
        const sw = el('button', null, 'guest-agent-switch ' + cls);
        sw.type = 'button';
        sw.setAttribute('role', 'switch');
        sw.setAttribute('aria-checked', on ? 'true' : 'false');
        sw.setAttribute('aria-label', label);
        const knob = el('span', null, 'notify-switch');
        knob.setAttribute('aria-hidden', 'true');
        sw.append(knob);
        if (disabledReason) {
          sw.disabled = true;
          sw.dataset.tip = disabledReason;
        }
        sw.onclick = () => {
          if (sw.disabled) return;
          mutateGuest(sw, 'PATCH', `/${id}`, body(!on), okMsg(!on), {
            guestId: id,
            errorScope: panel,
            after: () => r.querySelector(`[data-guest-id="${id}"] .${cls}`)?.focus({ preventScroll: true }),
          });
        };
        return sw;
      };
      const liveRow = el('div', null, 'guest-panel-row');
      liveRow.append(el('span', 'Live widgets', 'guest-panel-label'),
        el('span', 'Can create live widgets in shared chats', 'guest-panel-val'));
      const liveCtl = el('div', null, 'guest-panel-ctl');
      liveCtl.append(liveSwitch('guest-live-switch', 'Can create live widgets for ' + g.username, !!g.can_create_live_widget, '',
        (v) => ({ can_create_live_widget: v }),
        (v) => v ? `${g.username} can now create live widgets.` : `${g.username} can no longer create live widgets.`));
      liveRow.append(liveCtl);
      frag.append(liveRow);
      // Task #366: may this guest edit live widget state (within the chats each grant allows)?
      const editRow = el('div', null, 'guest-panel-row');
      editRow.append(el('span', 'Widget edits', 'guest-panel-label'),
        el('span', 'Can edit widget state in shared chats', 'guest-panel-val'));
      const editCtl = el('div', null, 'guest-panel-ctl');
      editCtl.append(liveSwitch('guest-edit-switch', 'Can edit widget state for ' + g.username, !!g.can_edit_widget_state, '',
        (v) => ({ can_edit_widget_state: v }),
        (v) => v ? `${g.username} can now edit widget state.` : `${g.username} can no longer edit widget state.`));
      editRow.append(editCtl);
      frag.append(editRow);

      // 3. API access row
      group('API token');
      const apiRow = el('div', null, 'guest-panel-row is-wide');
      apiRow.append(el('span', 'API access', 'guest-panel-label'));
      const apiVal = el('span', tokenStatusText(g), 'guest-panel-val muted guest-token-meta');
      const apiCtl = el('div', null, 'guest-panel-ctl guest-api-actions');
      const ceilingSel = el('select', null, 'guest-api-select');
      ceilingSel.setAttribute('aria-label', 'API access for ' + g.username);
      for (const [val, txt] of CEILINGS) {
        const opt = el('option', txt);
        opt.value = val;
        ceilingSel.append(opt);
      }
      ceilingSel.value = g.api_ceiling || 'read_only';
      ceilingSel.dataset.prev = ceilingSel.value;
      ceilingSel.onchange = async () => {
        const prev = ceilingSel.dataset.prev || 'read_only';
        const nextVal = ceilingSel.value;
        if (nextVal === 'disabled') clearGuestReveal(id, true);
        const ok = await mutateGuest(ceilingSel, 'PATCH', `/${id}`, { api_ceiling: nextVal },
          `API access updated for ${g.username}.`, {
            guestId: id,
            errorScope: panel,
            after: () => {
              const sel = r.querySelector(`[data-guest-id="${id}"] .guest-api-select`);
              if (sel) { sel.dataset.prev = nextVal; sel.focus({ preventScroll: true }); }
            },
          });
        if (!ok && rev === revision && ceilingSel.isConnected) ceilingSel.value = prev;
      };
      const rotateBtn = button('Rotate', 'quiet guest-token-rotate', () => {
        mutateGuest(rotateBtn, 'POST', `/${id}/token/rotate`, {},
          `API token rotated for ${g.username}.`, {
            guestId: id,
            errorScope: panel,
            issuedFor: { guestId: id, label: g.username },
          });
      });
      rotateBtn.setAttribute('aria-label', 'Rotate API token for ' + g.username);
      rotateBtn.disabled = ceilingSel.value === 'disabled';
      const revokeBtn = button('Revoke', 'quiet guest-token-revoke', () => {
        clearGuestReveal(id, true);
        mutateGuest(revokeBtn, 'POST', `/${id}/token/revoke`, {},
          `API token revoked for ${g.username}.`, {
            guestId: id,
            errorScope: panel,
            after: () => {
              r.querySelector(`[data-guest-id="${id}"] .guest-token-rotate`)?.focus({ preventScroll: true });
            },
          });
      });
      revokeBtn.setAttribute('aria-label', 'Revoke API token for ' + g.username);
      revokeBtn.disabled = !g.has_token;
      apiCtl.append(ceilingSel, rotateBtn, revokeBtn);
      apiRow.append(apiVal, apiCtl);
      frag.append(apiRow);

      // 3b. The API token's own live-widget switch: only meaningful with the Guest switch on and Read and post.
      const ceiling = g.api_ceiling || 'read_only';
      const tokenReason = !g.can_create_live_widget ? 'Turn on Live widgets for this guest first.'
        : ceiling === 'disabled' ? 'API access is off.'
        : ceiling !== 'read_post' ? 'API access must be Read and post.' : '';
      const tokRow = el('div', null, 'guest-panel-row');
      const tokVal = el('div', null, 'guest-panel-val');
      tokVal.append(el('span', 'API token can create live widgets'));
      if (tokenReason) {
        const why = el('span', tokenReason, 'muted guest-live-reason');
        why.id = `guest-live-reason-${id}`;
        tokVal.append(el('br'), why);
      }
      const tokCtl = el('div', null, 'guest-panel-ctl');
      const tokSw = liveSwitch('guest-token-live-switch', 'API token can create live widgets for ' + g.username,
        !!g.token_can_create_live_widget, tokenReason,
        (v) => ({ token_can_create_live_widget: v }),
        (v) => v ? `${g.username}'s API token can now create live widgets.` : `${g.username}'s API token can no longer create live widgets.`);
      if (tokenReason) tokSw.setAttribute('aria-describedby', `guest-live-reason-${id}`);
      tokCtl.append(tokSw);
      tokRow.append(el('span', 'API live widgets', 'guest-panel-label'), tokVal, tokCtl);
      frag.append(tokRow);

      // 3b'. Task #366: the token's own widget-edit switch, with the same preconditions.
      const editTokReason = !g.can_edit_widget_state ? 'Turn on Widget edits for this guest first.'
        : ceiling === 'disabled' ? 'API access is off.'
        : ceiling !== 'read_post' ? 'API access must be Read and post.' : '';
      const etRow = el('div', null, 'guest-panel-row');
      const etVal = el('div', null, 'guest-panel-val');
      etVal.append(el('span', 'API token can edit widget state'));
      if (editTokReason) {
        const why = el('span', editTokReason, 'muted guest-live-reason');
        why.id = `guest-edit-reason-${id}`;
        etVal.append(el('br'), why);
      }
      const etCtl = el('div', null, 'guest-panel-ctl');
      const etSw = liveSwitch('guest-token-edit-switch', 'API token can edit widget state for ' + g.username,
        !!g.token_can_edit_widget_state, editTokReason,
        (v) => ({ token_can_edit_widget_state: v }),
        (v) => v ? `${g.username}'s API token can now edit widget state.` : `${g.username}'s API token can no longer edit widget state.`);
      if (editTokReason) etSw.setAttribute('aria-describedby', `guest-edit-reason-${id}`);
      etCtl.append(etSw);
      etRow.append(el('span', 'API widget edits', 'guest-panel-label'), etVal, etCtl);
      frag.append(etRow);

      // 3c. What this guest can actually do, in one place.
      const effRow = el('div', null, 'guest-panel-row guest-effective');
      const effVal = el('ul', null, 'guest-panel-val guest-effective-list');
      const effLive = g.can_create_live_widget ? 'Live widgets: on in the browser and Guest Shell.' : 'Live widgets: off.';
      const effTok = g.effective_token_can_create_live_widget ? 'API token live widgets: on.'
        : 'API token live widgets: off' + (tokenReason ? ` (${tokenReason.replace(/\.$/, '').toLowerCase()}).` : '.');
      const effEditTok = g.effective_token_can_edit_widget_state ? 'API token widget edits: on.'
        : 'API token widget edits: off' + (editTokReason ? ` (${editTokReason.replace(/\.$/, '').toLowerCase()}).` : '.');
      for (const line of [wakeSummaryText(g), effLive, effTok, editSummaryText(g), effEditTok]) effVal.append(el('li', line));
      effRow.append(el('span', 'Effective', 'guest-panel-label'), effVal);
      frag.append(effRow);

      // 4. Trusted Lyra origin row
      group('Sign-in and sessions');
      const origRow = el('div', null, 'guest-panel-row is-wide');
      origRow.append(el('span', 'Trusted Lyra origin', 'guest-panel-label'));
      const origVal = el('div', null, 'guest-panel-val guest-origin-val');
      if (g.trusted_origin) {
        origVal.append(el('code', g.trusted_origin));
      } else {
        origVal.append(el('span', 'Not set', 'muted'));
      }
      const origCtl = el('div', null, 'guest-panel-ctl guest-origin-actions');
      const isEditingOrigin = originEditingIds.has(key);
      const editOrigBtn = button(g.trusted_origin ? 'Change' : 'Set', 'ghost guest-origin-edit', () => {
        if (originEditingIds.has(key)) {
          originEditingIds.delete(key);
          originErrors.delete(key);
        } else {
          originEditingIds.add(key);
          originDrafts.set(key, g.trusted_origin || '');
          originErrors.delete(key);
        }
        buildExpandedPanel(summary, panel);
        if (originEditingIds.has(key)) panel.querySelector('.guest-origin-input')?.focus({ preventScroll: true });
      });
      editOrigBtn.hidden = isEditingOrigin;
      editOrigBtn.disabled = isEditingOrigin;
      editOrigBtn.setAttribute('aria-expanded', String(isEditingOrigin));
      editOrigBtn.setAttribute('aria-label', (g.trusted_origin ? 'Change' : 'Set') + ' trusted origin for ' + g.username);
      const clearOrigBtn = button('Clear', 'quiet guest-origin-clear', () => {
        mutateGuest(clearOrigBtn, 'PATCH', `/${id}`, { trusted_origin: null },
          `Cleared trusted origin for ${g.username}.`, {
            guestId: id,
            errorScope: panel,
            onResult: () => {
              originEditingIds.delete(key);
              originDrafts.delete(key);
              originErrors.delete(key);
            },
            after: () => {
              r.querySelector(`[data-guest-id="${id}"] .guest-origin-edit`)?.focus({ preventScroll: true });
            },
          });
      });
      clearOrigBtn.disabled = !g.has_trusted_origin;
      clearOrigBtn.setAttribute('aria-label', 'Clear trusted origin for ' + g.username);
      origCtl.append(editOrigBtn, clearOrigBtn);
      origRow.append(origVal, origCtl);
      frag.append(origRow);

      if (originEditingIds.has(key)) {
        const inlineBox = el('form', null, 'guest-origin-inline');
        inlineBox.noValidate = true;
        const origIn = el('input', null, 'guest-origin-input');
        origIn.type = 'url';
        origIn.placeholder = 'https://\u2026';
        origIn.autocomplete = 'off';
        origIn.spellcheck = false;
        origIn.setAttribute('aria-label', 'Trusted HTTPS origin for ' + g.username);
        origIn.value = originDrafts.has(key) ? originDrafts.get(key) : (g.trusted_origin || '');
        origIn.oninput = () => {
          originDrafts.set(key, origIn.value);
        };
        const origErr = el('p', originErrors.get(key) || '', 'error guest-inline-error');
        origErr.setAttribute('role', 'alert');
        origErr.hidden = !originErrors.get(key);
        const saveOrigBtn = button('Save', 'primary guest-origin-save');
        saveOrigBtn.type = 'submit';
        const cancelOrigBtn = button('Cancel', 'quiet guest-origin-cancel', () => {
          originEditingIds.delete(key);
          originDrafts.delete(key);
          originErrors.delete(key);
          buildExpandedPanel(summary, panel);
          panel.querySelector('.guest-origin-edit')?.focus({ preventScroll: true });
        });
        const origFormRow = el('div', null, 'guest-origin-inline-row');
        origFormRow.append(origIn, saveOrigBtn, cancelOrigBtn);
        inlineBox.append(origFormRow, origErr);
        inlineBox.addEventListener('keydown', ev => {
          if (ev.key === 'Escape') {
            ev.preventDefault();
            cancelOrigBtn.click();
          }
        });
        inlineBox.onsubmit = async ev => {
          ev.preventDefault();
          const trimmed = origIn.value.trim();
          saveOrigBtn.disabled = true;
          originErrors.delete(key);
          origErr.hidden = true;
          try {
            await api('PATCH', `${BASE}/${id}`, { trusted_origin: trimmed });
            if (rev !== revision) return;
            originEditingIds.delete(key);
            originDrafts.delete(key);
            await reloadView({ refreshOpenDetails: true, forceDetailIds: [id] });
            if (rev !== revision) return;
            const msg = `Saved trusted origin for ${g.username}.`;
            status().textContent = msg;
            if (typeof toast === 'function') toast(msg);
            r.querySelector(`[data-guest-id="${id}"] .guest-origin-edit`)?.focus({ preventScroll: true });
          } catch (e) {
            if (rev === revision) {
              const rawMsg = String((e && e.message) || '');
              const msg = ((e && (e.code === 'bad_origin' || e.status === 422 || e.status === 400)) || /origin|https/i.test(rawMsg))
                ? 'Use an HTTPS origin, for example https://lyra.example'
                : (rawMsg || 'Could not save trusted origin.');
              originErrors.set(key, msg);
              origErr.textContent = msg;
              origErr.hidden = false;
              status().textContent = msg;
              origIn.focus({ preventScroll: true });
            }
          } finally {
            if (saveOrigBtn.isConnected) saveOrigBtn.disabled = false;
          }
        };
        frag.append(inlineBox);
      }

      // 5. Shell sessions row
      const ssRow = el('div', null, 'guest-panel-row');
      ssRow.append(el('span', 'Shell sessions', 'guest-panel-label'));
      const ssVal = el('span', shellSessionsText(g), 'guest-panel-val muted guest-shell-val');
      const ssCtl = el('div', null, 'guest-panel-ctl');
      const ssCount = g.shell_sessions ? Number(g.shell_sessions.active_count || 0) : Number(g.shell_session_count || 0);
      const signoutAllBtn = button('Sign out all', 'ghost guest-shell-revoke', () => {
        mutateGuest(signoutAllBtn, 'POST', `/${id}/shell-sessions/revoke`, {},
          `Signed out shell sessions for ${g.username}.`, {
            guestId: id,
            errorScope: panel,
          });
      });
      signoutAllBtn.disabled = ssCount <= 0;
      signoutAllBtn.setAttribute('aria-label', 'Sign out all shell sessions for ' + g.username);
      ssCtl.append(signoutAllBtn);
      ssRow.append(ssVal, ssCtl);
      frag.append(ssRow);

      // 6. Sign-in code row
      const codeRow = el('div', null, 'guest-panel-row');
      codeRow.append(el('span', 'Sign-in code', 'guest-panel-label'), el('span', 'One-time reset link', 'guest-panel-val muted'));
      const codeCtl = el('div', null, 'guest-panel-ctl');
      const resetBtn = button('Reset code', 'ghost guest-reset', () => {
        mutateGuest(resetBtn, 'POST', `/${id}/reset`, {}, '', {
          guestId: id,
          errorScope: panel,
          issuedFor: { reset: true, label: g.username },
        });
      });
      resetBtn.setAttribute('aria-label', 'Reset code for ' + g.username);
      codeCtl.append(resetBtn);
      codeRow.append(codeCtl);
      frag.append(codeRow);

      // Footer: Message left, Disable guest right
      const foot = el('div', null, 'guest-panel-foot');
      if (typeof onMessageHandler === 'function') {
        const msgBtn = button('Message', 'ghost guest-message', () => onMessageHandler(g));
        msgBtn.setAttribute('aria-label', 'Message ' + g.username);
        msgBtn.dataset.act = 'message-guest';
        foot.append(msgBtn);
      }
      const disableBtn = button('Disable guest', 'danger guest-disable', async () => {
        if (await confirmDialog('disable-guest', g.username)) {
          clearGuestReveal(id, true);
          mutateGuest(disableBtn, 'DELETE', `/${id}`, undefined,
            `${g.username} disabled. Switch to Disabled to view or re-enable.`, {
              guestId: id,
              errorScope: panel,
              onResult: () => {
                expandedIds.delete(key);
                accessEditingIds.delete(key);
                accessDrafts.delete(key);
                originEditingIds.delete(key);
                originDrafts.delete(key);
                originErrors.delete(key);
                unfilteredActiveCount = null;
                detailCache.delete(key);
                detailLoadedSeq.delete(key);
              },
              after: () => {
                segDisabled.focus({ preventScroll: true });
              },
            });
        }
      });
      disableBtn.setAttribute('aria-label', 'Disable ' + g.username);
      foot.append(disableBtn);
      frag.append(foot);

      panel.replaceChildren(frag);
    }

    function buildGuestCard(g) {
      const id = g.guest_id;
      const key = String(id);
      const active = g.status === 'active';
      const isExp = expandedIds.has(key);

      const card = el('div', null, 'guest-card' + (active ? '' : ' is-disabled') + (isExp ? ' is-expanded' : ''));
      card.dataset.guestId = key;
      card.dataset.username = g.username;
      card.dataset.status = g.status;
      card.dataset.hasToken = g.has_token ? '1' : '0';
      card.dataset.ceiling = g.api_ceiling || 'read_only';
      card.dataset.canMessageAgents = g.can_message_agents ? '1' : '0';
      card.dataset.hasOrigin = g.has_trusted_origin ? '1' : '0';

      const toggleBtn = button('', 'guest-row-toggle');
      toggleBtn.setAttribute('aria-expanded', String(isExp));
      toggleBtn.setAttribute('aria-controls', `guest-panel-${id}`);

      const chev = el('span', null, 'guest-row-chev');
      chev.setAttribute('aria-hidden', 'true');
      chev.append(icon('chevron', 12));

      const main = el('span', null, 'guest-row-main');
      main.append(el('span', g.username, 'guest-row-name'));
      const sumText = active ? accessCountText(g) : (disabledDate(g.disabled_at) || 'Disabled');
      main.append(el('span', sumText, 'muted guest-row-summary'));

      const pills = el('span', null, 'guest-row-pills');
      syncRowPills(pills, active, !!g.can_message_agents, !!g.has_trusted_origin);

      toggleBtn.append(chev, main, pills);
      syncAvatar(toggleBtn, id, g.username);

      const panel = el('div', null, 'guest-panel');
      panel.id = `guest-panel-${id}`;
      panel.tabIndex = -1;
      panel.hidden = !isExp;

      toggleBtn.onclick = async () => {
        const opening = !expandedIds.has(key);
        if (opening) {
          expandedIds.add(key);
          card.classList.add('is-expanded');
          toggleBtn.setAttribute('aria-expanded', 'true');
          panel.hidden = false;
          const detailReq = fetchDetail(id);
          const reqSeq = detailSeq.get(key);
          buildExpandedPanel(latestSummary(id) || g, panel);
          await detailReq;
          if (rev === revision && panel.isConnected && expandedIds.has(key) && detailSeq.get(key) === reqSeq) {
            buildExpandedPanel(latestSummary(id) || g, panel);
          }
        } else {
          expandedIds.delete(key);
          accessEditingIds.delete(key);
          accessDrafts.delete(key);
          originEditingIds.delete(key);
          originDrafts.delete(key);
          originErrors.delete(key);
          detailCache.delete(key);
          detailErrors.delete(key);
          detailLoadedSeq.delete(key);
          loadingDetailIds.delete(key);
          detailSeq.set(key, (detailSeq.get(key) || 0) + 1);
          card.classList.remove('is-expanded');
          toggleBtn.setAttribute('aria-expanded', 'false');
          panel.hidden = true;
        }
      };

      if (isExp) buildExpandedPanel(g, panel);
      card.append(toggleBtn, panel);
      return card;
    }

    function updateExistingCard(card, g) {
      const id = g.guest_id;
      const key = String(id);
      const active = g.status === 'active';
      const isExp = expandedIds.has(key);
      const hadToken = card.dataset.hasToken === '1';
      const prevCeiling = card.dataset.ceiling || 'read_only';
      const curCeiling = g.api_ceiling || 'read_only';

      card.classList.toggle('is-disabled', !active);
      card.classList.toggle('is-expanded', isExp);
      card.dataset.username = g.username;
      card.dataset.status = g.status;
      card.dataset.hasToken = g.has_token ? '1' : '0';
      card.dataset.ceiling = curCeiling;
      card.dataset.canMessageAgents = g.can_message_agents ? '1' : '0';
      card.dataset.hasOrigin = g.has_trusted_origin ? '1' : '0';

      const toggleBtn = card.querySelector('.guest-row-toggle');
      if (toggleBtn) {
        toggleBtn.setAttribute('aria-expanded', String(isExp));
        toggleBtn.querySelector('.guest-row-name').textContent = g.username;
        toggleBtn.querySelector('.guest-row-summary').textContent = active
          ? accessCountText(g) : (disabledDate(g.disabled_at) || 'Disabled');
        const pills = toggleBtn.querySelector('.guest-row-pills');
        if (pills) syncRowPills(pills, active, !!g.can_message_agents, !!g.has_trusted_origin);
        syncAvatar(toggleBtn, id, g.username);
      }

      if (!g.has_token || curCeiling === 'disabled') {
        clearGuestReveal(id, (hadToken && !g.has_token) || (prevCeiling !== 'disabled' && curCeiling === 'disabled'));
      }

      const panel = card.querySelector('.guest-panel');
      if (panel) {
        panel.hidden = !isExp;
        if (isExp) {
          const editingOrigin = originEditingIds.has(key) && !!panel.querySelector('.guest-origin-inline')?.contains(document.activeElement);
          const editingAccess = accessEditingIds.has(key) && !!panel.querySelector('.guest-access-editor')?.contains(document.activeElement);
          if (!editingOrigin && !editingAccess) {
            buildExpandedPanel(g, panel);
          }
        }
      }
    }

    function renderList() {
      const B = window.LyraBoard;
      syncSegmentedFilter();
      renderOpenInvites();

      const d = lastListData || { guests: [], page: 1, limit: PAGE_SIZE, total: 0, active_count: 0, disabled_count: 0, env_trusted_origins: [] };
      const items = d.guests || [];
      const existing = new Map(Array.from(listEl.children, node => [node.dataset.guestId, node]));
      const present = new Set(items.map(g => String(g.guest_id)));
      for (const [gid, card] of existing) {
        if (!present.has(gid)) card.remove();
      }
      items.forEach((g, idx) => {
        const key = String(g.guest_id);
        let card = existing.get(key);
        if (!card) card = buildGuestCard(g);
        else updateExistingCard(card, g);
        if (listEl.children[idx] !== card) listEl.insertBefore(card, listEl.children[idx] || null);
      });

      const pages = Math.max(1, Math.ceil((d.total || 0) / PAGE_SIZE));
      B.syncListPager(listPager, document, {
        page: d.page || 1,
        pages,
        total: d.total || 0,
        pageSize: PAGE_SIZE,
        label: 'Guest account pages',
        compact: true,
        fallback: searchInput,
        onPage: async (nextPage, dir) => {
          if (searchTimer) {
            clearTimeout(searchTimer);
            searchTimer = null;
          }
          pageState.page = nextPage;
          const res = await reloadView({ refreshOpenDetails: true, reportError: true });
          if (res && !res.ok && res.error && rev === revision) {
            restoreCommittedFilter();
            showFilterError(res.error.message || 'Could not load guest page.');
            return;
          }
          B.restoreListPagerFocus(listPager, dir, searchInput);
        },
      });

      if (!items.length) {
        emptyMsg.hidden = false;
        if (pageState.q) emptyMsg.textContent = 'No matching guests.';
        else if (pageState.status === 'disabled') emptyMsg.textContent = 'No disabled guest accounts.';
        else emptyMsg.textContent = d.disabled_count ? 'No active guest accounts.' : 'No guest accounts yet.';
      } else {
        emptyMsg.hidden = true;
      }

      const envOrigins = d.env_trusted_origins || [];
      if (envOrigins.length) {
        envOriginsEl.replaceChildren(document.createTextNode('Environment trusted origins: '));
        envOrigins.forEach((orig, i) => {
          if (i > 0) envOriginsEl.append(document.createTextNode(', '));
          envOriginsEl.append(el('code', orig));
        });
        envOriginsEl.hidden = false;
      } else {
        envOriginsEl.hidden = true;
        envOriginsEl.replaceChildren();
      }
    }

    async function reloadView({ refreshOpenDetails = false, forceDetailIds = [], reportError = false } = {}) {
      const seq = ++listSeq;
      let outcome = { ok: false, stale: true };
      const run = (async () => {
        try {
          const data = await fetchListSnapshot({ refreshOpenDetails, forceDetailIds, seq });
          if (!data || rev !== revision || seq !== listSeq) return;
          lastListData = data;
          committedFilter = { status: pageState.status, q: pageState.q, page: data.page || pageState.page };
          pageState.page = committedFilter.page;
          if (!searchTimer && document.activeElement !== searchInput && searchInput.value !== committedFilter.q) {
            searchInput.value = committedFilter.q;
          }
          clearFilterError();
          window.LyraBoard.preserveScroll(r, renderList);
          outcome = { ok: true };
        } catch (e) {
          if (rev === revision && seq === listSeq) {
            if (reportError || pageState.status !== committedFilter.status || pageState.q !== committedFilter.q || pageState.page !== committedFilter.page) {
              if (searchTimer) {
                clearTimeout(searchTimer);
                searchTimer = null;
              }
              restoreCommittedFilter();
            }
            outcome = { ok: false, error: e };
            if (!reportError) { /* Keep current view until next refresh. */ }
          }
        }
      })();
      latestReload = run;
      await run;
      while (latestReload && latestReload !== run && rev === revision) {
        const next = latestReload;
        await next;
        if (latestReload === next) break;
      }
      return outcome;
    }

    refreshAccounts = async (newProjects) => {
      if (Array.isArray(newProjects)) latestProjects = newProjects;
      unfilteredActiveCount = null;
      await reloadView({ refreshOpenDetails: true });
    };

    renderList();

    if (focusedOk && focusGuestId != null) {
      const targetPanel = r.querySelector(`#guest-panel-${focusGuestId}`);
      const targetCard = targetPanel?.closest('.guest-card');
      const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (targetCard) targetCard.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
      if (targetPanel && !targetPanel.hidden) targetPanel.focus({ preventScroll: true });
    }

    const pendingReveal = (issued && issued.token) ? issued : activeTokenReveal;
    if (issued && issued.code) {
      showCode(issued);
    } else if (pendingReveal && tokenRevealValid(pendingReveal)) {
      activeTokenReveal = null;
      showCode(pendingReveal);
    } else if (activeTokenReveal && !tokenRevealValid(activeTokenReveal)) {
      activeTokenReveal = null;
    }
  }

  // Task #323: Guests is one stacked page, My guests above Joined orgs. The rail's two links (index.html) follow the
  // scroll through the shared scroll-spy (scroll-spy.js, loaded ahead of this file); app.js decides where to land.
  let spy = null;
  function guestSpy() {
    const pane = document.getElementById('pane-guests'), nav = document.getElementById('guests-nav');
    if (!pane || !nav || !window.LyraScrollSpy) return null;
    if (!spy) spy = window.LyraScrollSpy.create(pane, pane.querySelector('.guests-body'), nav);
    if (!spy.links.length) {
      spy.set([...nav.querySelectorAll('.gov-link')].map((a) => ({ a, sec: document.getElementById(a.getAttribute('href').slice(1)) })));
    }
    return spy;
  }

  // Scroll to My guests ('mine') or Joined orgs ('orgs'); focus moves to that section's link when asked.
  function goTo(tab, opts) {
    const s = guestSpy();
    const o = typeof opts === 'object' && opts ? opts : { focus: !!opts };
    if (s) s.go(s.links[tab === 'orgs' ? 1 : 0], o);
  }

  return {
    open,
    goTo,
    clear,
    clearReveal,
    syncAvatars,
    refresh(projects) {
      if (refreshAccounts) return refreshAccounts(projects);
    },
  };
})();
