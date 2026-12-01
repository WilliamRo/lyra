'use strict';
window.LyraGuestAdmin = (() => {
  const root = () => document.getElementById('guest-admin-content');
  const status = () => document.getElementById('guest-admin-status');
  const STATUS_LABELS = {
    open: 'Open',
    in_progress: 'In progress',
    in_review: 'In review',
    blocked: 'Blocked',
    done: 'Done',
    cancelled: 'Cancelled',
  };
  let revision = 0;
  let disabledExpanded = false;
  let refreshAccounts = null;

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
    field.append(toolbar, wrap);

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
        restoreFocus(savedFocus);
        return;
      }
      for (const { p, tasks } of rows) {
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
        for (const t of tasks) {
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
      }
      tbody.replaceChildren(frag);
      restoreFocus(savedFocus);
    }

    search.oninput = () => {
      query = search.value;
      searchOverrides.clear();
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

  function button(text, cls, action) {
    const b = el('button', text, cls);
    b.type = 'button'; b.onclick = action;
    return b;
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
  function clear() { revision++; refreshAccounts = null; disabledExpanded = false; root().replaceChildren(); status().replaceChildren(); }
  async function open(api, projects, issued) {
    const rev = ++revision, base = '/api/v1/admin/guests';
    let changedWhileLoading = false;
    refreshAccounts = () => { changedWhileLoading = true; };
    let data;
    try { data = await api('GET', base); }
    catch (e) { if (rev === revision) status().textContent = e.message; return; }
    if (rev !== revision) return;
    const invite = section('Invite a guest', "Guests sign in at /guest. They see only the projects and tasks you share, can post and react in those chats, and can’t edit anything.");
    const invites = section('Open invites');
    const accounts = section('Guest accounts');
    root().replaceChildren(invite, invites, accounts);
    status().replaceChildren();
    async function apply(b, method, suffix, body, success, issuedFor, after, conflictMessage) {
      b.disabled = true;
      try {
        const result = await api(method, base + suffix, body);
        if (revision !== rev) return;
        const next = rev + 1;
        await open(api, projects, result.code ? { ...result, ...issuedFor } : null);
        if (revision === next && !result.code) {
          status().textContent = success;
          if (after && !root().closest('[hidden]')) after();
        }
      } catch (e) {
        if (revision === rev) status().textContent = conflictMessage && e.data?.error === 'handle_taken' ? conflictMessage : e.message;
      }
      finally { b.disabled = false; }
    }
    function showCode(container) {
      const area = el('div', null, 'code-card');
      area.setAttribute('role', 'status');
      const url = new URL('/guest', location.origin);
      if (issued.reset) url.hash = 'reset'; else url.searchParams.set('invite', issued.code);
      const expires = new Date(issued.expires_at * 1000).toLocaleString();
      area.append(el('strong', (issued.reset ? 'Reset code for ' : 'Invite for ') + issued.label),
        el('span', 'Shown once. It works once and expires ' + expires + '.', 'muted'));
      if (issued.reset) area.append(el('code', issued.code));
      const line = el('div', null, 'guest-code-line');
      const copy = button(issued.reset ? 'Copy reset details' : 'Copy link', 'primary', async () => {
        const details = issued.reset ? issued.code + '\n' + url.href : url.href;
        if (await copyText(details)) status().textContent = issued.reset ? 'Reset details copied.' : 'Link copied.';
        else { const r = document.createRange(); r.selectNodeContents(link); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); }
      });
      const link = el('code', url.href);
      line.append(link, copy); area.append(line); container.append(area); copy.focus();
    }
    const form = el('form'), fields = el('div', null, 'form-row guest-fields');
    const name = el('input'); name.maxLength = 160;
    const expires = el('input'); expires.type = 'date';
    fields.append(label('Label', name), label('Expires', expires));
    const grant = assignments(projects, {}), submit = el('button', 'Create invite', 'primary');
    submit.type = 'submit'; form.append(fields, grant.field, submit);
    invite.append(form);
    form.onsubmit = ev => {
      ev.preventDefault();
      const body = { label: name.value, ...grant.value() };
      if (expires.value) body.expires_at = new Date(expires.value + 'T23:59:59').getTime() / 1000;
      apply(submit, 'POST', '/invites', body, '', { label: name.value || 'guest' });
    };
    const pending = data.invites.filter(i => !i.redeemed_at && !i.guest_id && i.expires_at * 1000 > Date.now());
    for (const item of pending) {
      const row = el('div', null, 'list-row'), details = el('div', null, 'grow');
      row.dataset.inviteId = item.invite_id;
      details.append(el('strong', item.label || 'Invitation'), el('div', accessSummary(item, projects), 'muted'));
      const expiry = el('span', 'Expires in ' + plural(Math.max(1, Math.ceil((item.expires_at * 1000 - Date.now()) / 86400000)), 'day'), 'muted');
      expiry.dataset.tip = new Date(item.expires_at * 1000).toLocaleString();
      const cancel = button('Cancel', 'danger', () => {
        if (window.confirm('Cancel this invite? The code will stop working.'))
          apply(cancel, 'DELETE', '/invites/' + item.invite_id, undefined, 'Invitation cancelled.');
      });
      row.append(details, expiry, cancel); invites.append(row);
    }
    if (!pending.length) invites.append(el('p', 'No open invites.', 'muted'));
    const activeList = el('div');
    const empty = el('p', null, 'muted');
    const group = el('div');
    group.id = 'guest-disabled-list';
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', 'Disabled accounts');
    let guests = data.guests;
    const toggle = button('', 'guest-disclosure', () => {
      disabledExpanded = !disabledExpanded;
      renderAccounts();
    });
    const chevron = el('span', null, 'guest-disclosure-chevron');
    chevron.setAttribute('aria-hidden', 'true');
    chevron.append(icon('chevron', 12));
    const toggleLabel = el('span'), count = el('span', null, 'conv-group-count');
    count.setAttribute('aria-hidden', 'true');
    toggle.setAttribute('aria-controls', group.id);
    toggle.append(chevron, toggleLabel, count);
    accounts.append(activeList, empty);

    function guestRow(g) {
      const active = g.status === 'active';
      const row = el('div', null, 'list-row' + (active ? '' : ' is-disabled')), details = el('div', null, 'grow');
      details.append(el('strong', g.username), el('div', accessSummary(g, projects), 'muted'));
      row.dataset.guestId = g.guest_id;
      row.append(avatar({ display_name:g.username }, 'sm'), details, el('span', active ? 'Active' : 'Disabled', active ? 'pill ok' : 'pill'));
      if (!active) {
        if (g.disabled_at != null) details.append(el('div', disabledDate(g.disabled_at), 'muted'));
        const enable = button('Re-enable', 'ghost', () => apply(enable, 'POST', '/' + g.guest_id + '/enable', {},
          g.username + ' re-enabled. They can sign in again.', null, () => {
            root().querySelector(`[data-guest-id="${g.guest_id}"] .guest-edit`)?.focus();
          }, g.username + " can't be re-enabled: the name " + g.username + " is now in use."));
        enable.setAttribute('aria-label', 'Re-enable ' + g.username);
        row.append(enable);
        return row;
      }
      const edit = button('Edit access', 'ghost guest-edit', () => {
        if (editor.childElementCount) { editor.replaceChildren(); edit.setAttribute('aria-expanded','false'); return; }
        const picker = assignments(projects, guests.find(person => person.guest_id === g.guest_id) || g);
        const cancel = button('Cancel', 'quiet', () => { editor.replaceChildren(); edit.setAttribute('aria-expanded','false'); edit.focus(); });
        const save = button('Save access', 'primary', () => apply(save,'PATCH','/' + g.guest_id,picker.value(),'Access saved.'));
        editor.append(picker.field, cancel, save); edit.setAttribute('aria-expanded','true'); picker.field.querySelector('input').focus();
      });
      edit.setAttribute('aria-expanded','false');
      const reset = button('Reset code', 'ghost', () => apply(reset,'POST','/' + g.guest_id + '/reset',{},'', {reset:true,label:g.username}));
      const disable = button('Disable', 'danger', () => {
        if (window.confirm('Disable ' + g.username + '? Their guest sessions will end.'))
          apply(disable, 'DELETE', '/' + g.guest_id, undefined,
            g.username + ' disabled. The account is under disabled accounts.', null, () => {
              const target = root().querySelector('.guest-disclosure');
              if (target) { target.focus(); target.classList.add('is-jump-target'); }
            });
      });
      const editor = el('div', null, 'guest-access-editor');
      row.append(edit, reset, disable, editor);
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
          row.querySelector('.grow .muted').textContent = accessSummary(g, projects);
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
      const active = guests.filter(g => g.status === 'active');
      const disabled = guests.filter(g => g.status === 'disabled')
        .sort((a, b) => (b.disabled_at ?? -Infinity) - (a.disabled_at ?? -Infinity));
      syncRows(activeList, active);
      empty.hidden = active.length > 0;
      empty.textContent = disabled.length ? 'No active guest accounts.' : 'No guest accounts yet.';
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
      syncRows(group, disabledExpanded ? disabled : []);
    }

    let read = 0;
    refreshAccounts = async () => {
      const seq = ++read;
      try {
        const latest = await api('GET', base);
        if (rev !== revision || seq !== read) return;
        guests = latest.guests;
        renderAccounts();
      } catch (_e) { /* Keep the current view until the next refresh. */ }
    };
    renderAccounts();
    if (changedWhileLoading) refreshAccounts();
    if (issued) showCode(issued.reset ? accounts : invite);
  }
  return { open, clear, refresh() { if (refreshAccounts) refreshAccounts(); } };
})();
