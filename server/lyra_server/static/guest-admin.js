'use strict';
window.LyraGuestAdmin = (() => {
  const root = () => document.getElementById('guest-admin-content');
  const status = () => document.getElementById('guest-admin-status');
  const STATUS_LABELS = {
    open: 'Open',
    planning: 'Planning',
    in_progress: 'In progress',
    in_review: 'In review',
    blocked: 'Blocked',
    done: 'Done',
    cancelled: 'Cancelled',
  };
  let revision = 0;
  let disabledExpanded = false;
  let refreshAccounts = null;
  let pagerState = { invitesPage: 1, activePage: 1, disabledPage: 1 };

  function disabledDate(seconds) {
    if (seconds == null) return '';
    const date = new Date(seconds * 1000), today = new Date(), yesterday = new Date(today);
    yesterday.setDate(today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) return 'Disabled today';
    if (date.toDateString() === yesterday.toDateString()) return 'Disabled yesterday';
    return 'Disabled ' + date.toLocaleDateString('en-GB', {day: 'numeric', month: 'short'});
  }
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function label(title, input) {
    const node = el('label', title + ' '); node.append(input); return node;
  }
  function statusLabel(state) {
    if (!state) return 'Open';
    if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, state)) return STATUS_LABELS[state];
    const s = String(state).replace(/_/g, ' ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function statusClass(state) {
    return String(state || 'open').replace(/[^a-z0-9_-]/gi, '_');
  }
  function sortedTasks(tasks) {
    return [...(tasks || [])].sort((a, b) => a.id - b.id);
  }

  function plural(n, word) { return `${n} ${word}${n === 1 ? '' : 's'}`; }

  function assignments(projects, current) {
    const field = el('fieldset', null, 'grant-picker');
    field.append(el('legend', 'Access'));
    const orderedProjects = (projects || []).map((p) => ({
      id: p.id, avatar: p.avatar,
      name: p.name || `Project #${p.id}`,
      tasks: sortedTasks(p.tasks),
    }));
    const selectedProjects = new Set(current.project_ids || []);
    const selectedTasks = new Set(current.task_ids || []);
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
    const expandBtn = el('button', 'Expand all', 'grant-btn');
    expandBtn.type = 'button';
    expandBtn.dataset.grantAct = 'expand';
    const collapseBtn = el('button', 'Collapse all', 'grant-btn');
    collapseBtn.type = 'button';
    collapseBtn.dataset.grantAct = 'collapse';
    const selectedBtn = el('button', 'Selected only', 'filter');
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
    function renderBody() {
      const savedFocus = captureFocus();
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
        const toggle = el('button', null, 'grant-toggle');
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
          if (pBox.checked) selectedProjects.add(p.id);
          else selectedProjects.delete(p.id);
          renderBody();
        };
        pBox.setAttribute('aria-label', p.name + ' (all tasks)');
        const pName = el('span', p.name, 'grant-project-name');
        pName.dataset.tip = p.name;
        pLabel.append(pBox, projectAvatar(p, 'xs'), pName);
        controls.append(toggle, pLabel);
        c1.append(controls);

        const c2 = el('td');
        const meta = el('div', null, 'grant-meta');
        const badge = el('span', projectBadgeText(p), 'grant-badge' + (projectChecked ? ' is-all' : ''));
        badge.dataset.tip = badge.textContent + ' tasks shared';
        meta.append(badge);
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
            if (tBox.checked) selectedTasks.add(t.id);
            else selectedTasks.delete(t.id);
            renderBody();
          };
          const tId = el('span', `#${t.id}`, 'grant-task-id tnum');
          const tTitle = el('span', t.title, 'grant-task-title');
          tTitle.dataset.tip = t.title;
          tLabel.append(tBox, tId, tTitle);
          tc1.append(tLabel);

          const tc2 = el('td');
          const tMeta = el('div', null, 'grant-meta');
          const stPill = el('span', statusLabel(t.status), 'grant-status is-' + statusClass(t.status));
          tMeta.append(stPill);
          if (projectChecked) {
            const cov = el('span', 'Via project', 'grant-covered');
            cov.dataset.tip = 'Covered by project all-tasks grant';
            tMeta.append(cov);
          }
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
      value() {
        const projectIds = [];
        const taskIds = [];
        const seenP = new Set();
        const seenT = new Set();
        for (const p of orderedProjects) {
          if (selectedProjects.has(p.id)) {
            projectIds.push(p.id);
            seenP.add(p.id);
          }
          for (const t of p.tasks) {
            if (selectedTasks.has(t.id)) {
              taskIds.push(t.id);
              seenT.add(t.id);
            }
          }
        }
        for (const pid of selectedProjects) if (!seenP.has(pid)) projectIds.push(pid);
        for (const tid of selectedTasks) if (!seenT.has(tid)) taskIds.push(tid);
        return { project_ids: projectIds, task_ids: taskIds };
      },
    };
  }

  const CEILINGS = [
    ['disabled', 'Off'],
    ['read_only', 'Read only'],
    ['read_post', 'Read and post'],
  ];

  function tokenAgo(seconds) {
    if (seconds == null) return '';
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + 'd ago';
    return new Date(seconds * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }

  function tokenStatusText(g) {
    if ((g.api_ceiling || 'read_only') === 'disabled') return 'API off';
    if (!g.has_token) return 'No token';
    const prefix = g.token_prefix ? ' · ' + g.token_prefix + '…' : '';
    const used = g.token_last_used_at != null ? ' · last used ' + tokenAgo(g.token_last_used_at) : '';
    return (g.token_enabled ? 'Token on' : 'Token paused') + prefix + used;
  }

  function button(text, cls, action) {
    const b = el('button', text, cls);
    b.type = 'button'; b.onclick = action;
    return b;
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

    // UTC stores a calendar day. The form converts it to the administrator's local end of day.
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
      dialog.close();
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
        for (let day = 0; day < 7; day++, date = dayAt(date, 1)) {
          const cell = el('span');
          const selected = picked?.getTime() === date.getTime();
          cell.setAttribute('role', 'gridcell');
          cell.setAttribute('aria-selected', String(selected));
          const current = date;
          const btn = button(String(date.getUTCDate()), 'guest-date-day', () => select(current));
          btn.setAttribute('aria-label', dateFormat.format(date));
          if (date.getTime() === today.getTime()) btn.setAttribute('aria-current', 'date');
          if (date.getUTCMonth() !== m) btn.classList.add('is-outside');
          btn.tabIndex = date.getTime() === cursor.getTime() ? 0 : -1;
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
    return { field, trigger, expiry: () => picked ? new Date(iso(picked) + 'T23:59:59').getTime() / 1000 : null };
  }

  const avatarKeys = new WeakMap();
  function syncAvatar(row, username) {
    const id = Number(row.dataset.guestId);
    const face = S.board?.guest_faces?.find(p => p.id === id);
    const person = face || { id, handle: username, display_name: username, kind: 'guest' };
    const key = JSON.stringify([person.display_name, person.handle, person.avatar]);
    if (avatarKeys.get(row) === key) return;
    if (avatarKeys.has(row)) row.firstElementChild.remove();
    row.prepend(avatar(person, 'sm'));
    avatarKeys.set(row, key);
  }

  function syncAvatars() {
    for (const row of root().querySelectorAll('[data-guest-id]')) {
      syncAvatar(row, row.querySelector('.grow strong').textContent);
    }
  }

  function section(title, lede) {
    const node = el('section', null, 'admin-section');
    node.append(el('h2', title, 'pane-title'));
    if (lede) node.append(el('p', lede, 'muted lede'));
    return node;
  }
  function accessSummary(person, projects) {
    const all = new Set(person.project_ids || []), tasks = new Set(person.task_ids || []);
    return projects.flatMap(p => {
      if (all.has(p.id)) return [p.name + ' (all tasks)'];
      const n = (p.tasks || []).filter(t => tasks.has(t.id)).length;
      return n ? [p.name + ': ' + plural(n, 'task')] : [];
    }).join(', ') || 'No access';
  }
  let onMessageHandler = null;
  let paneRev = 0;
  let activeTokenReveal = null;
  const guestRevealRev = new Map();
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
    const el = root();
    const pane = el && el.closest('.pane');
    return !!(el && el.isConnected && !el.closest('[hidden]') && (!pane || pane.classList.contains('active')));
  }
  function clearReveal(scope) {
    paneRev++;
    activeTokenReveal = null;
    for (const card of (scope || document).querySelectorAll('#guest-admin-content .guest-token-reveal')) {
      const code = card.querySelector('code');
      if (code) code.textContent = '';
      card.remove();
    }
  }
  function clear() {
    clearReveal(root());
    guestRevealRev.clear();
    revision++; refreshAccounts = null; disabledExpanded = false; onMessageHandler = null;
    pagerState = { invitesPage: 1, activePage: 1, disabledPage: 1 };
    root().replaceChildren(); status().replaceChildren();
  }
  async function open(api, projects, issued, opts) {
    if (opts && Object.prototype.hasOwnProperty.call(opts, 'onMessage')) onMessageHandler = opts.onMessage;
    const rev = ++revision;
    const base = '/api/v1/admin/guests';
    let changedWhileLoading = false;
    refreshAccounts = () => { changedWhileLoading = true; };
    let data, originsData;
    try {
      [data, originsData] = await Promise.all([
        api('GET', base),
        api('GET', base + '/trusted-origins'),
      ]);
    } catch (e) {
      if (rev === revision) {
        status().textContent = e.message;
        const errEl = el('p', e.message, 'error');
        errEl.setAttribute('role', 'alert');
        root().replaceChildren(errEl);
      }
      return;
    }
    if (rev !== revision) return;
    const invite = section('Invite a guest', "Guests sign in at /guest. They see only the projects and tasks you share, can post and react in those chats, and can’t edit anything. Their messages don't wake agents unless you allow it on their account.");
    const invites = section('Open invites');
    const accounts = section('Guest accounts');
    const originsSec = section('Trusted Lyra origins',
      'HTTPS origins allowed to sign in to this Lyra server as a guest shell from another host.');
    invite.classList.add('guest-invite'); invites.classList.add('guest-open'); accounts.classList.add('guest-accounts');
    originsSec.classList.add('guest-origins');
    root().replaceChildren(invite, invites, accounts, originsSec);
    status().replaceChildren();
    function showInlineError(anchor, msg) {
      const box = anchor?.closest('.guest-access-editor, form, .admin-section') || root();
      let err = box.querySelector(':scope > .guest-inline-error');
      if (!err) {
        err = el('p', null, 'error guest-inline-error');
        err.setAttribute('role', 'alert');
        box.append(err);
      }
      err.textContent = msg;
      err.hidden = false;
    }
    function clearInlineErrors(scope) {
      for (const err of (scope || root()).querySelectorAll('.guest-inline-error')) err.remove();
    }
    function pulseGuestRow(gid) {
      if (gid == null) return;
      const row = root().querySelector(`[data-guest-id="${gid}"]`);
      if (!row) return;
      row.classList.remove('is-saved-pulse');
      void row.offsetWidth;
      row.classList.add('is-saved-pulse');
      row.addEventListener('animationend', () => row.classList.remove('is-saved-pulse'), { once: true });
    }
    async function apply(b, method, suffix, body, success, issuedFor, after, conflictMessage) {
      b.disabled = true;
      clearInlineErrors(b.closest('.guest-access-editor, form, .admin-section') || root());
      const isTokenRotate = !!(issuedFor && issuedFor.guestId != null);
      if (isTokenRotate) bumpGuestRev(issuedFor.guestId);
      const pRev = paneRev;
      const gRev = isTokenRotate ? getGuestRev(issuedFor.guestId) : 0;
      try {
        const result = await api(method, base + suffix, body);
        if (result.token) {
          const candidate = { token: result.token, guestId: issuedFor?.guestId, label: issuedFor?.label,
            paneRev: pRev, guestRev: gRev };
          if (!tokenRevealValid(candidate)) {
            if (revision !== rev) {
              if (refreshAccounts) refreshAccounts();
            } else {
              await open(api, projects, null);
            }
            return true;
          }
          activeTokenReveal = candidate;
          const next = revision + 1;
          await open(api, projects, candidate);
          if (revision === next) {
            status().textContent = success;
            if (success && typeof toast === 'function') toast(success);
            if (after && isVisible()) after();
          }
          return true;
        }
        if (revision !== rev) {
          if (refreshAccounts) refreshAccounts();
          return true;
        }
        const next = revision + 1;
        const reveal = result.code ? { ...result, ...issuedFor } : null;
        await open(api, projects, reveal);
        if (revision === next && !result.code) {
          status().textContent = success;
          if (success && typeof toast === 'function') toast(success);
          if (after && isVisible()) after();
        }
        return true;
      } catch (e) {
        const msg = conflictMessage && e.data?.error === 'handle_taken' ? conflictMessage : e.message;
        if (revision === rev) {
          status().textContent = msg;
          showInlineError(b, msg);
          if (typeof toast === 'function') toast(msg, 'bad');
        }
        return false;
      }
      finally {
        const wasFocused = document.activeElement === b || document.activeElement === document.body;
        b.disabled = false;
        if (wasFocused && b.isConnected && !b.disabled) b.focus({ preventScroll: true });
      }
    }
    function clearGuestReveal(guestId, invalidate) {
      if (invalidate && guestId != null) bumpGuestRev(guestId);
      for (const card of accounts.querySelectorAll('.guest-token-reveal')) {
        if (guestId == null || card.dataset.tokenGuestId === String(guestId)) {
          const code = card.querySelector('code');
          if (code) code.textContent = '';
          card.remove();
        }
      }
    }
    function showCode(container, item) {
      const rec = item || issued;
      const area = el('div', null, 'code-card' + (rec.token ? ' guest-token-reveal' : ''));
      area.setAttribute('role', 'status');
      if (rec.token) {
        let secret = rec.token;
        if (rec.guestId != null) area.dataset.tokenGuestId = String(rec.guestId);
        const tokenEl = el('code', secret);
        const row = el('div', null, 'guest-code-line');
        const btnRow = el('div', null, 'guest-token-reveal-actions');
        const copy = button('Copy token', 'primary', async () => {
          if (!secret) return;
          if (await copyText(secret)) status().textContent = 'Token copied.';
          else { const r = document.createRange(); r.selectNodeContents(tokenEl); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }
        });
        const dismiss = button('Dismiss', 'quiet', () => {
          secret = null;
          tokenEl.textContent = '';
          area.remove();
          root().querySelector(`[data-guest-id="${rec.guestId}"] .guest-token-rotate`)?.focus();
        });
        btnRow.append(copy, dismiss);
        row.append(tokenEl, btnRow);
        area.append(
          el('strong', 'API token for ' + rec.label),
          el('span', "Shown once. You won't see this again.", 'muted'),
          row
        );
        container.insertBefore(area, container.querySelector('.guest-toolbar')?.nextSibling || null);
        copy.focus();
        return;
      }
      const url = new URL('/guest', location.origin);
      if (rec.reset) url.hash = 'reset'; else url.searchParams.set('invite', rec.code);
      const expires = new Date(rec.expires_at * 1000).toLocaleString();
      area.append(el('strong', (rec.reset ? 'Reset code for ' : 'Invite for ') + rec.label),
        el('span', 'Shown once. It works once and expires ' + expires + '.', 'muted'));
      if (rec.reset) area.append(el('code', rec.code));
      const line = el('div', null, 'guest-code-line');
      const copy = button(rec.reset ? 'Copy reset details' : 'Copy link', 'primary', async () => {
        const details = rec.reset ? rec.code + '\n' + url.href : url.href;
        if (await copyText(details)) status().textContent = rec.reset ? 'Reset details copied.' : 'Link copied.';
        else { const r = document.createRange(); r.selectNodeContents(link); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }
      });
      const link = el('code', url.href);
      line.append(link, copy); area.append(line); container.append(area); copy.focus();
    }
    const form = el('form'), fields = el('div', null, 'form-row guest-fields');
    const name = el('input'); name.maxLength = 160;
    const expires = expiryPicker();
    name.setAttribute('aria-keyshortcuts', 'ArrowDown');
    expires.trigger.setAttribute('aria-keyshortcuts', 'ArrowUp');
    fields.append(label('Label', name), expires.field);
    fields.addEventListener('keydown', ev => {
      if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      let target;
      if (ev.target === name && ev.key === 'ArrowDown') target = expires.trigger;
      if (ev.target === expires.trigger && ev.key === 'ArrowUp') target = name;
      if (!target) return;
      ev.preventDefault();
      target.focus();
    });
    const grant = assignments(projects, {}), submit = el('button', 'Create invite', 'primary');
    submit.type = 'submit'; form.append(fields, grant.field, submit);
    invite.append(form);
    form.onsubmit = ev => {
      ev.preventDefault();
      const body = { label: name.value, ...grant.value() };
      const expiry = expires.expiry();
      if (expiry !== null) body.expires_at = expiry;
      apply(submit, 'POST', '/invites', body, '', { label: name.value || 'guest' });
    };
    const pending = data.invites.filter(i => !i.redeemed_at && !i.guest_id && i.expires_at * 1000 > Date.now());
    const pendingWrap = el('div');
    const pendingPager = el('div', null, 'section-pager');
    pendingPager.hidden = true;
    if (pending.length) {
      invites.append(pendingWrap, pendingPager);
    } else {
      invites.append(el('p', 'No open invites.', 'muted'));
    }
    function renderPendingInvites() {
      if (!pending.length) return;
      const B = window.LyraBoard;
      const paged = B.paginate(pending, pagerState.invitesPage, B.LIST_PAGE_SIZE);
      pagerState.invitesPage = paged.page;
      // Task #77 §9: a compact table of Label, Access, Expires and Cancel.
      const table = el('table', null, 'guest-invite-table'), head = el('tr'), body = el('tbody');
      table.append(el('caption', 'Open guest invites', 'sr-only'));
      for (const name of ['Label', 'Access', 'Expires']) { const th = el('th', name); th.scope = 'col'; head.append(th); }
      const actions = el('th'); actions.scope = 'col'; actions.append(el('span', 'Actions', 'sr-only')); head.append(actions);
      const thead = el('thead'); thead.append(head); table.append(thead, body);
      for (const item of paged.items) {
        const row = el('tr');
        row.dataset.inviteId = item.invite_id;
        const label = el('td', null, 'guest-invite-label'); label.append(el('strong', item.label || 'Invitation'));
        const expiry = el('td', 'in ' + plural(Math.max(1, Math.ceil((item.expires_at * 1000 - Date.now()) / 86400000)), 'day'), 'num');
        expiry.dataset.tip = new Date(item.expires_at * 1000).toLocaleString();
        const cancel = button('Cancel', 'danger', () => {
          if (window.confirm('Cancel this invite? The code will stop working.'))
            apply(cancel, 'DELETE', '/invites/' + item.invite_id, undefined, 'Invitation cancelled.');
        });
        cancel.setAttribute('aria-label', 'Cancel the invite ' + (item.label || 'Invitation'));
        const act = el('td', null, 'act'); act.append(cancel);
        row.append(label, el('td', accessSummary(item, projects), 'muted'), expiry, act); body.append(row);
      }
      pendingWrap.replaceChildren(table);
      B.syncListPager(pendingPager, document, {
        page: paged.page,
        pages: paged.pages,
        total: pending.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Open guest invites pages',
        compact: true,
        fallback: pendingWrap.querySelector('button'),
        onPage: (nextPage, dir) => {
          pagerState.invitesPage = nextPage;
          renderPendingInvites();
          B.restoreListPagerFocus(pendingPager, dir, pendingWrap.querySelector('button'));
        },
      });
    }
    renderPendingInvites();
    const activeList = el('div');
    const activePager = el('div', null, 'section-pager');
    activePager.hidden = true;
    const empty = el('p', null, 'muted');
    const group = el('div');
    const disabledList = el('div');
    const disabledPager = el('div', null, 'section-pager');
    disabledPager.hidden = true;
    group.id = 'guest-disabled-list';
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', 'Disabled accounts');
    group.append(disabledList, disabledPager);
    let guests = data.guests;
    const toggle = button('', 'guest-disclosure quiet-disclosure', () => {
      disabledExpanded = !disabledExpanded;
      renderAccounts();
    });
    const chevron = el('span', null, 'guest-disclosure-chevron quiet-disclosure-chevron');
    chevron.setAttribute('aria-hidden', 'true');
    chevron.append(icon('chevron', 12));
    const toggleLabel = el('span'), count = el('span', null, 'conv-group-count');
    count.setAttribute('aria-hidden', 'true');
    toggle.setAttribute('aria-controls', group.id);
    toggle.append(chevron, toggleLabel, count);
    const toolbar = el('div', null, 'guest-toolbar'), activePill = el('span', null, 'pill ok');
    let filterQ = '';
    const filter = el('input'); filter.type = 'search'; filter.placeholder = 'Filter guests'; filter.autocomplete = 'off';
    filter.setAttribute('aria-label', 'Filter guests by username or shared scope');
    filter.oninput = () => {
      filterQ = filter.value.trim().toLowerCase();
      pagerState.activePage = 1;
      pagerState.disabledPage = 1;
      renderAccounts();
    };
    toolbar.append(activePill);
    accounts.append(toolbar, activeList, activePager, empty);
    const matches = g => !filterQ || (g.username + ' ' + accessSummary(g, projects)).toLowerCase().includes(filterQ);

    function syncAgentsPill(pills, active, enabled) {
      let badge = pills.querySelector('.guest-agents-pill');
      if (active && enabled) {
        if (!badge) {
          badge = el('span', 'Agents on', 'pill info guest-agents-pill');
          pills.append(badge);
        }
      } else if (badge) {
        badge.remove();
      }
    }

    function guestRow(g) {
      const active = g.status === 'active';
      const row = el('div', null, 'list-row' + (active ? '' : ' is-disabled')), details = el('div', null, 'grow');
      details.append(el('strong', g.username), el('div', accessSummary(g, projects), 'muted'));
      row.dataset.guestId = g.guest_id;
      row.dataset.hasToken = g.has_token ? '1' : '0';
      row.dataset.ceiling = g.api_ceiling || 'read_only';
      row.dataset.canMessageAgents = g.can_message_agents ? '1' : '0';
      const pills = el('div', null, 'guest-row-pills');
      pills.append(el('span', active ? 'Active' : 'Disabled', active ? 'pill ok' : 'pill'));
      syncAgentsPill(pills, active, !!g.can_message_agents);
      row.append(details, pills);
      syncAvatar(row, g.username);
      if (!active) {
        if (g.disabled_at != null) details.append(el('div', disabledDate(g.disabled_at), 'muted'));
        const enable = button('Re-enable', 'ghost', () => apply(enable, 'POST', '/' + g.guest_id + '/enable', {},
          g.username + ' re-enabled. They can sign in again.', null, () => {
            root().querySelector(`[data-guest-id="${g.guest_id}"] .guest-edit`)?.focus();
          }, g.username + " can't be re-enabled: the name " + g.username + " is now in use."));
        enable.setAttribute('aria-label', 'Re-enable ' + g.username);
        const actions = el('div', null, 'guest-row-actions');
        actions.append(enable);
        row.append(actions);
        return row;
      }
      const edit = button('Edit access', 'ghost guest-edit', () => {
        if (editor.childElementCount) { editor.replaceChildren(); edit.setAttribute('aria-expanded','false'); return; }
        const picker = assignments(projects, guests.find(person => person.guest_id === g.guest_id) || g);
        const cancel = button('Cancel', 'quiet', () => { editor.replaceChildren(); edit.setAttribute('aria-expanded','false'); edit.focus(); });
        const save = button('Save access', 'primary', () => apply(save, 'PATCH', '/' + g.guest_id, picker.value(),
          'Access saved.', null, () => {
            pulseGuestRow(g.guest_id);
            root().querySelector(`[data-guest-id="${g.guest_id}"] .guest-edit`)?.focus();
          }));
        editor.append(picker.field, cancel, save); edit.setAttribute('aria-expanded','true'); picker.field.querySelector('input').focus();
      });
      edit.setAttribute('aria-expanded','false');
      const reset = button('Reset code', 'ghost', () => apply(reset,'POST','/' + g.guest_id + '/reset',{},'', {reset:true,label:g.username}));
      const disable = button('Disable', 'danger', () => {
        if (window.confirm('Disable ' + g.username + '? Their guest sessions will end.')) {
          clearGuestReveal(g.guest_id, true);
          apply(disable, 'DELETE', '/' + g.guest_id, undefined,
            g.username + ' disabled. The account is under disabled accounts.', null, () => {
              const target = root().querySelector('.guest-disclosure');
              if (target) { target.focus(); target.classList.add('is-jump-target'); }
            });
        }
      });
      const apiBar = el('div', null, 'guest-api-bar');
      const apiField = el('label', null, 'guest-api-field');
      apiField.append(el('span', 'API access'));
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
        if (nextVal === 'disabled') clearGuestReveal(g.guest_id, true);
        const ok = await apply(ceilingSel, 'PATCH', '/' + g.guest_id, { api_ceiling: nextVal },
          'API access updated for ' + g.username + '.', null, () => {
            const elSel = root().querySelector(`[data-guest-id="${g.guest_id}"] .guest-api-select`);
            if (elSel) { elSel.dataset.prev = nextVal; elSel.focus(); }
          });
        if (ok) ceilingSel.dataset.prev = nextVal;
        else if (revision === rev && ceilingSel.isConnected) ceilingSel.value = prev;
      };
      apiField.append(ceilingSel);
      const agentSwitch = el('button', null, 'guest-agent-switch');
      agentSwitch.type = 'button';
      agentSwitch.setAttribute('role', 'switch');
      agentSwitch.setAttribute('aria-checked', g.can_message_agents ? 'true' : 'false');
      agentSwitch.setAttribute('aria-label', 'Can message agents for ' + g.username);
      const swKnob = el('span', null, 'notify-switch');
      swKnob.setAttribute('aria-hidden', 'true');
      agentSwitch.append(el('span', 'Can message agents'), swKnob);
      agentSwitch.onclick = async () => {
        if (agentSwitch.disabled || agentSwitch.getAttribute('aria-busy') === 'true') return;
        const prev = agentSwitch.getAttribute('aria-checked') === 'true';
        const next = !prev;
        agentSwitch.setAttribute('aria-checked', String(next));
        agentSwitch.setAttribute('aria-busy', 'true');
        agentSwitch.disabled = true;
        row.dataset.canMessageAgents = next ? '1' : '0';
        syncAgentsPill(pills, true, next);
        try {
          await api('PATCH', base + '/' + g.guest_id, { can_message_agents: next });
          if (revision !== rev) {
            if (refreshAccounts) refreshAccounts();
            return;
          }
          const rec = guests.find(person => person.guest_id === g.guest_id);
          if (rec) rec.can_message_agents = next;
          guestSignature = JSON.stringify(guests);
          const msg = next
            ? g.username + ' can now message agents.'
            : g.username + "'s messages no longer reach agents.";
          status().textContent = msg;
          if (typeof toast === 'function') toast(msg);
        } catch (e) {
          if (revision === rev && row.isConnected) {
            agentSwitch.setAttribute('aria-checked', String(prev));
            row.dataset.canMessageAgents = prev ? '1' : '0';
            syncAgentsPill(pills, g.status === 'active', prev);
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
      const tokenMeta = el('span', tokenStatusText(g), 'muted guest-token-meta');
      const apiActs = el('div', null, 'guest-api-actions');
      const rotateBtn = button('Rotate token', 'ghost guest-token-rotate', () => {
        apply(rotateBtn, 'POST', '/' + g.guest_id + '/token/rotate', {},
          'API token rotated for ' + g.username + '.', { guestId: g.guest_id, label: g.username });
      });
      rotateBtn.setAttribute('aria-label', 'Rotate API token for ' + g.username);
      rotateBtn.disabled = ceilingSel.value === 'disabled';
      const revokeBtn = button('Revoke token', 'ghost guest-token-revoke', () => {
        clearGuestReveal(g.guest_id, true);
        apply(revokeBtn, 'POST', '/' + g.guest_id + '/token/revoke', {},
          'API token revoked for ' + g.username + '.', null, () => {
            root().querySelector(`[data-guest-id="${g.guest_id}"] .guest-token-rotate`)?.focus();
          });
      });
      revokeBtn.setAttribute('aria-label', 'Revoke API token for ' + g.username);
      revokeBtn.disabled = !g.has_token;
      apiActs.append(rotateBtn, revokeBtn);
      apiBar.append(apiField, agentSwitch, tokenMeta, apiActs);
      const editor = el('div', null, 'guest-access-editor');
      const actions = el('div', null, 'guest-row-actions');
      actions.append(edit);
      if (typeof onMessageHandler === 'function') {
        const msgBtn = button('Message', 'ghost guest-message', () => onMessageHandler(g));
        msgBtn.setAttribute('aria-label', 'Message ' + g.username);
        msgBtn.dataset.act = 'message-guest';
        actions.append(msgBtn);
      }
      actions.append(reset, disable);
      row.append(actions, apiBar, editor);
      return row;
    }

    function syncRows(list, items) {
      const rows = new Map(Array.from(list.children, node => [node.dataset.guestId, node]));
      const ids = new Set(items.map(g => String(g.guest_id)));
      for (const [id, row] of rows) {
        if (!ids.has(id)) row.remove();
      }
      items.forEach((g, index) => {
        let row = rows.get(String(g.guest_id));
        if (!row) row = guestRow(g);
        else {
          const hadToken = row.dataset.hasToken === '1';
          const prevCeiling = row.dataset.ceiling || 'read_only';
          const curCeiling = g.api_ceiling || 'read_only';
          row.dataset.hasToken = g.has_token ? '1' : '0';
          row.dataset.ceiling = curCeiling;
          row.dataset.canMessageAgents = g.can_message_agents ? '1' : '0';
          const pills = row.querySelector('.guest-row-pills');
          if (pills) syncAgentsPill(pills, g.status === 'active', !!g.can_message_agents);
          const sw = row.querySelector('.guest-agent-switch');
          if (sw && sw.getAttribute('aria-busy') !== 'true') {
            sw.setAttribute('aria-checked', g.can_message_agents ? 'true' : 'false');
          }
          row.querySelector('.grow .muted').textContent = accessSummary(g, projects);
          const sel = row.querySelector('.guest-api-select');
          if (sel) { sel.value = curCeiling; sel.dataset.prev = sel.value; }
          const meta = row.querySelector('.guest-token-meta');
          if (meta) meta.textContent = tokenStatusText(g);
          const rot = row.querySelector('.guest-token-rotate');
          if (rot) rot.disabled = curCeiling === 'disabled';
          const revBtn = row.querySelector('.guest-token-revoke');
          if (revBtn) revBtn.disabled = !g.has_token;
          if (!g.has_token || curCeiling === 'disabled') {
            clearGuestReveal(g.guest_id, (hadToken && !g.has_token) || (prevCeiling !== 'disabled' && curCeiling === 'disabled'));
          }
          if (g.status === 'disabled' && g.disabled_at != null) {
            const details = row.querySelector('.grow');
            if (details.children.length < 3) details.append(el('div', null, 'muted'));
            details.lastElementChild.textContent = disabledDate(g.disabled_at);
          }
        }
        if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
      });
    }

    function renderAccounts() {
      const B = window.LyraBoard;
      const allActive = guests.filter(g => g.status === 'active');
      activePill.textContent = allActive.length + ' active';
      if (guests.length > 8) { if (!filter.isConnected) toolbar.append(filter); }
      else if (filter.isConnected) { filter.remove(); filterQ = ''; filter.value = ''; }
      const active = allActive.filter(matches);
      const disabled = guests.filter(g => g.status === 'disabled' && matches(g))
        .sort((a, b) => (b.disabled_at ?? -Infinity) - (a.disabled_at ?? -Infinity));
      const pagedActive = B.paginate(active, pagerState.activePage, B.LIST_PAGE_SIZE);
      pagerState.activePage = pagedActive.page;
      syncRows(activeList, pagedActive.items);
      B.syncListPager(activePager, document, {
        page: pagedActive.page,
        pages: pagedActive.pages,
        total: active.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Active guest accounts pages',
        compact: true,
        fallback: activeList.querySelector('button') || toggle,
        onPage: (nextPage, dir) => {
          pagerState.activePage = nextPage;
          renderAccounts();
          B.restoreListPagerFocus(activePager, dir, activeList.querySelector('button') || toggle);
        },
      });
      empty.hidden = active.length > 0;
      empty.textContent = disabled.length ? 'No active guest accounts.' : 'No guest accounts yet.';
      const pagedDisabled = B.paginate(disabled, pagerState.disabledPage, B.LIST_PAGE_SIZE);
      pagerState.disabledPage = pagedDisabled.page;
      if (disabled.length) {
        if (!toggle.isConnected) accounts.append(toggle, group);
        toggleLabel.textContent = disabledExpanded ? 'Hide disabled accounts' : 'Show disabled accounts';
        count.textContent = disabled.length;
        toggle.setAttribute('aria-label', toggleLabel.textContent + ', ' + disabled.length);
        toggle.setAttribute('aria-expanded', String(disabledExpanded));
        group.hidden = !disabledExpanded;
      } else {
        disabledExpanded = false;
        toggle.remove();
        group.remove();
      }
      syncRows(disabledList, disabledExpanded ? pagedDisabled.items : []);
      B.syncListPager(disabledPager, document, {
        page: pagedDisabled.page,
        pages: disabledExpanded ? pagedDisabled.pages : 1,
        total: disabled.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Disabled guest accounts pages',
        compact: true,
        fallback: toggle,
        onPage: (nextPage, dir) => {
          pagerState.disabledPage = nextPage;
          renderAccounts();
          B.restoreListPagerFocus(disabledPager, dir, toggle);
        },
      });
    }

    let read = 0;
    let guestSignature = JSON.stringify(guests);
    refreshAccounts = async () => {
      const seq = ++read;
      try {
        const latest = await api('GET', base);
        if (rev !== revision || seq !== read) return;
        const signature = JSON.stringify(latest.guests);
        if (signature === guestSignature) return;
        guests = latest.guests;
        window.LyraBoard.preserveScroll(root(), renderAccounts);
        guestSignature = signature;
      } catch (_e) { /* Keep the current view until the next refresh. */ }
    };
    renderAccounts();
    const originForm = el('form', null, 'guest-origin-form');
    const originInput = el('input');
    originInput.type = 'url';
    originInput.id = 'guest-origin-input';
    originInput.placeholder = 'https://\u2026';
    originInput.autocomplete = 'off';
    originInput.spellcheck = false;
    originInput.setAttribute('aria-label', 'Trusted HTTPS origin');
    const originSubmit = button('Add origin', 'primary');
    originSubmit.type = 'submit';
    const originErr = el('p', null, 'error guest-inline-error');
    originErr.setAttribute('role', 'alert');
    originErr.hidden = true;
    originForm.append(originInput, originSubmit);
    const originsList = el('div', null, 'guest-origins-list');
    originsSec.append(originForm, originErr, originsList);

    function renderOrigins(view) {
      originsList.replaceChildren();
      const envSet = new Set(view.env_origins || []);
      const allOrigins = view.origins || [];
      if (!allOrigins.length) {
        originsList.append(el('p', 'No trusted cross-origin shells configured.', 'muted'));
        return;
      }
      for (const orig of allOrigins) {
        const row = el('div', null, 'guest-origin-row');
        row.dataset.origin = orig;
        row.append(el('code', orig, 'guest-origin-val'));
        if (envSet.has(orig)) {
          row.append(el('span', 'Environment', 'pill'));
        } else {
          const rm = button('Remove', 'danger guest-origin-remove', async () => {
            rm.disabled = true;
            originErr.hidden = true;
            try {
              const updated = await api('DELETE', base + '/trusted-origins', { origin: orig });
              if (rev !== revision) return;
              renderOrigins(updated);
              status().textContent = 'Trusted origin removed.';
              if (typeof toast === 'function') toast('Trusted origin removed.');
              originInput.focus();
            } catch (e) {
              if (rev === revision) {
                originErr.textContent = e.message;
                originErr.hidden = false;
                status().textContent = e.message;
                if (typeof toast === 'function') toast(e.message, 'bad');
                rm.disabled = false;
                rm.focus();
              }
            }
          });
          rm.setAttribute('aria-label', 'Remove trusted origin ' + orig);
          row.append(rm);
        }
        originsList.append(row);
      }
    }
    renderOrigins(originsData);
    originForm.onsubmit = async (ev) => {
      ev.preventDefault();
      originSubmit.disabled = true;
      originErr.hidden = true;
      try {
        const updated = await api('POST', base + '/trusted-origins', { origin: originInput.value.trim() });
        if (rev !== revision) return;
        originInput.value = '';
        renderOrigins(updated);
        status().textContent = 'Trusted origin added.';
        if (typeof toast === 'function') toast('Trusted origin added.');
        originInput.focus();
      } catch (e) {
        if (rev === revision) {
          originErr.textContent = e.message;
          originErr.hidden = false;
          status().textContent = e.message;
          if (typeof toast === 'function') toast(e.message, 'bad');
          originInput.focus();
        }
      } finally {
        originSubmit.disabled = false;
      }
    };
    if (changedWhileLoading) refreshAccounts();
    const pendingReveal = (issued && issued.token) ? issued : activeTokenReveal;
    if (issued && issued.code) {
      showCode(issued.reset ? accounts : invite, issued);
    } else if (pendingReveal && tokenRevealValid(pendingReveal)) {
      activeTokenReveal = null;
      showCode(accounts, pendingReveal);
    } else if (activeTokenReveal && !tokenRevealValid(activeTokenReveal)) {
      activeTokenReveal = null;
    }
  }
  return { open, clear, clearReveal, syncAvatars, refresh() { if (refreshAccounts) return refreshAccounts(); } };
})();
