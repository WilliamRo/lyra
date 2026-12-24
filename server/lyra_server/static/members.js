'use strict';

const memberPickers = new Map();

function memberButton(label, action, attrs = {}, ...children) {
  const cls = String(attrs.class || '');
  const add = /\b(ctl-face|gs-mobile|gs-btn|drawer-option)\b/.test(cls) ? '' : (/\b(icon-btn|chip-remove)\b/.test(cls) ? ' ctl-face is-icon' : ' ctl-face');
  return h('button', { type: 'button', 'aria-label': label, 'data-tip': label, onclick: action, ...attrs, class: (cls + add).trim() }, ...children);
}

function leadRadio(person, task, current, compact, action) {
  const role = task ? 'Leader' : 'PM';
  const label = current ? (task ? 'Current task leader' : 'Clear PM')
    : 'Make ' + person.display_name + (task ? ' task leader' : ' project manager');
  const text = current ? role : compact ? null : 'Make ' + (task ? 'leader' : 'PM');
  return memberButton(label, action, {role: 'radio', 'aria-checked': String(current), class: 'lead-radio',
    'data-control': 'lead', 'data-tip': current ? label : task ? 'Make task leader' : 'Make project manager'},
  h('span', {'aria-hidden': 'true', class: 'lead-dot'}),
  !compact && mqPhone.matches ? h('span', {class:'lead-text', text}) : text);
}

function setMemberPicker(rootId, people, selected, lead, editing) {
  const root = clear($(rootId));
  const B = window.LyraBoard;
  const task = rootId === 'tf-assignees';
  const ids = selected.map(p => p.id);
  if (ids.includes(lead)) ids.unshift(...ids.splice(ids.indexOf(lead), 1));
  const picker = {ids, lead: ids.includes(lead) ? lead : null};
  memberPickers.set(rootId, picker);
  let gridPage = 1;
  const title = root.getAttribute('aria-label');
  const summary = h('span', {class: 'picker-summary', role: 'status'});
  const strip = h('div', {class: 'member-strip', role: 'radiogroup', 'aria-label': task ? 'Task leader' : 'Project manager'});
  const grid = h('div', {class: 'member-grid', role: 'group', 'aria-label': 'Eligible members'});
  const gridPager = h('div', {class: 'picker-pager', hidden: true});
  const filter = h('input', {type: 'search', placeholder: 'Filter agents', 'aria-label': 'Filter candidates', autocomplete: 'off'});
  const hint = h('p', {class: 'muted note picker-hint'});
  const byId = new Map(people.concat(selected).map(p => [p.id, p]));
  const clearBtn = memberButton('Clear selection', () => {
    ids.length = 0; picker.lead = null; gridPage = 1; paint();
    (grid.querySelector('button') || filter).focus();
  }, {class: 'quiet'}, 'Clear');
  root.append(h('div', {class: 'picker-heading'}, h('span', {text: title}), summary, clearBtn), strip, filter, grid, gridPager, hint);

  function select(id) {
    if (!ids.includes(id)) ids.push(id);
    if (task && ids.length === 1 && !editing) picker.lead = id;
    filter.value = '';
    gridPage = 1;
    paint();
    strip.querySelector('[data-agent-id="' + id + '"] .lead-radio')?.focus({preventScroll:true});
  }
  function remove(id) {
    const index = ids.indexOf(id);
    if (index < 0) return;
    ids.splice(index, 1);
    if (picker.lead === id) picker.lead = task && !editing ? ids[0] ?? null : null;
    paint();
    const buttons = strip.querySelectorAll('.lead-radio');
    (buttons[Math.min(index, buttons.length - 1)] || grid.querySelector('button'))?.focus({preventScroll:true});
  }
  function paintGrid() {
    const q = filter.value.trim().toLowerCase();
    const candidates = B.sortByLoad(people.filter(p => p.id !== S.board.owner?.id && !ids.includes(p.id)), p => agentById(p.id) || p);
    filter.hidden = candidates.length <= 6 && !filter.value;
    const filtered = q ? candidates.filter(p => (p.display_name + ' ' + p.handle).toLowerCase().includes(q)) : candidates;
    const paged = B.paginate(filtered, gridPage, B.LIST_PAGE_SIZE);
    gridPage = paged.page;
    clear(grid);
    for (const p of paged.items) {
      const a = agentById(p.id) || p;
      const badges = loadBadges(a);
      const load = B.agentLoad(a);
      const extra = badges ? [...badges.children].slice(1).map((c) => c.textContent).filter(Boolean) : [];
      const tip = 'Add ' + p.display_name + (p.handle ? ' (@' + p.handle + ')' : '')
        + (extra.length ? ' — ' + extra.join(' · ') : '');
      grid.append(memberButton('Add ' + p.display_name, () => select(p.id),
        {class: 'pick', role: 'checkbox', 'aria-checked': 'false', 'data-agent-id': p.id,
         'data-tip': tip, 'data-load-hot': load?.hot ? '1' : '0'},
        avatar(a, 'xs', {status: presenceDot(a)}), h('span', {class: 'pick-name', text: p.display_name}), badges));
    }
    if (!grid.childElementCount) grid.append(h('p', {class: 'muted note',
      text: q ? 'No matching agents.' : task ? 'All project members are assigned.' : 'Every agent is already a member.'}));
    const fallbackEl = grid.querySelector('button') || filter;
    B.syncListPager(gridPager, document, {
      page: paged.page,
      pages: paged.pages,
      total: filtered.length,
      pageSize: B.LIST_PAGE_SIZE,
      label: 'Eligible member pages',
      compact: true,
      fallback: fallbackEl,
      onPage: (nextPage, dir) => {
        gridPage = nextPage;
        paintGrid();
        B.restoreListPagerFocus(gridPager, dir, fallbackEl);
      },
    });
  }
  function paint() {
    clear(strip);
    for (const id of ids) {
      const p = byId.get(id);
      const a = agentById(id) || p;
      const current = picker.lead === id;
      const radio = leadRadio(p, task, current, true, () => {
        picker.lead = !task && current ? null : id; paint();
        strip.querySelector('[data-agent-id="' + id + '"] .lead-radio').focus({preventScroll:true});
      });
      strip.append(h('span', {class: 'member-chip' + (current ? ' is-lead' : ''), 'data-agent-id': id},
        avatar(a, 'xs', {status:presenceDot(a)}), h('span', {class:'pick-name', text:p.display_name}), radio,
        memberButton('Remove ' + p.display_name, () => remove(id), {class: 'chip-remove'}, '×')));
    }
    const leader = byId.get(picker.lead);
    summary.textContent = ids.length + ' selected' + (leader ? (task ? ', led by ' : ', PM: ') + leader.display_name : '');
    clearBtn.disabled = !ids.length;
    const needsLead = task && editing && ids.length > 0 && picker.lead == null;
    hint.classList.toggle('needs-lead', needsLead);
    hint.textContent = needsLead ? 'Choose a new leader' : 'Click someone to add them. Click the circle on a selected person to make them ' +
      (task ? 'leader.' : 'project manager.');
    if (task) $('tf-submit').disabled = !ids.length || picker.lead == null;
    paintGrid();
  }
  filter.oninput = () => { gridPage = 1; paintGrid(); };
  const stripLead = () => strip.querySelector('.lead-radio[aria-checked="true"]') || strip.querySelector('.lead-radio');
  const visibleFilter = () => (!filter.hidden && filter.getClientRects().length ? filter : null);
  const gridFirst = () => grid.querySelector('button:not(:disabled)');
  const stepTo = (ev, target) => {
    if (!target) return false;
    ev.preventDefault(); ev.stopPropagation(); target.focus(); return true;
  };
  filter.onkeydown = ev => {
    if (ev.key === 'Escape' && filter.value) { ev.preventDefault(); ev.stopPropagation(); filter.value = ''; paintGrid(); }
    if (ev.key === 'Enter' && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      ev.preventDefault(); const items = grid.querySelectorAll('button'); if (items.length === 1) items[0].click();
    }
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
    if (ev.key === 'ArrowUp') stepTo(ev, stripLead());
    else if (ev.key === 'ArrowDown') stepTo(ev, gridFirst());
  };
  root.onkeydown = ev => {
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
    const chip = ev.target.closest('.member-chip');
    if (chip && ['Delete','Backspace'].includes(ev.key)) { ev.preventDefault(); remove(Number(chip.dataset.agentId)); return; }
    if (ev.shiftKey) return;
    if (ev.target === clearBtn) {
      if (ev.key === 'ArrowDown') stepTo(ev, stripLead() || visibleFilter() || gridFirst());
      return;
    }
    if (chip) {
      const controls = [...strip.querySelectorAll('.lead-radio')];
      const index = controls.indexOf(chip.querySelector('.lead-radio'));
      if (index < 0) return;
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
        ev.preventDefault(); ev.stopPropagation();
        controls[index + (ev.key === 'ArrowRight' ? 1 : -1)]?.focus();
      } else if (ev.key === 'ArrowDown') {
        stepTo(ev, visibleFilter() || gridFirst());
      }
      return;
    }
    if (!ev.target.closest('.member-grid')) return;
    const controls = [...grid.querySelectorAll('button:not(:disabled)')];
    const index = controls.indexOf(ev.target);
    if (index < 0) return;
    const cols = Math.max(1, getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length);
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      ev.preventDefault(); ev.stopPropagation();
      controls[index + (ev.key === 'ArrowRight' ? 1 : -1)]?.focus();
    } else if (ev.key === 'ArrowUp') {
      stepTo(ev, index >= cols ? controls[index - cols] : visibleFilter() || stripLead());
    } else if (ev.key === 'ArrowDown') {
      const row = Math.floor(index / cols), lastRow = Math.floor((controls.length - 1) / cols);
      if (row < lastRow) stepTo(ev, controls[Math.min(index + cols, controls.length - 1)]);
    }
  };
  paint();
}

async function freshMemberProject(id) {
  const snapshot = await api('GET', '/api/v1/projects');
  const project = snapshot.projects.find(p => p.id === id);
  if (!project) throw new Error('This project is no longer available.');
  return project;
}

let memberDrawer = null;
let memberProjectRevision = 0;

function drawerContext(state) {
  const conv = S.convs.find(c => c.id === state.cid);
  if (!conv || !B.isGroup(conv)) return null;
  const {project, task} = B.groupContext(conv, S.board?.projects || []);
  if (!project || (conv.kind === 'task' && !task)) return null;
  return {conv, project, task, people: task ? task.assignees : project.members,
    lead: task ? taskLeaderId(task) : project.pm?.id ?? project.pm_principal_id};
}

function drawerTriggers(conv, group, face, title, subtitles, count) {
  const owner = S.board?.owner;
  const people = [...group.members];
  if (owner && conv.members?.some(p => p.id === owner.id)) {
    const person = {...owner,kind:'owner'};
    if (isGuest()) people.unshift(person); else people.push(person);
  }
  const names = people.map(p => p.display_name + (p.kind === 'owner' ? ' (owner)' : '')).join(', ');
  const showMembers = ev => {
    const selection = window.getSelection();
    // Releasing a drag over the phone subtitle also fires a click. Keep the selected text available to copy.
    if (ev.detail && !selection.isCollapsed && ev.currentTarget.querySelector('.who-sub')?.contains(selection.anchorNode)) return;
    openMembers(conv.id, ev.currentTarget);
  };
  const phoneStatus = mqPhone.matches && !isGuest() && group.task ? taskStatusLabel(group.task) : '';
  const trigger = (cls, ...children) => memberButton('Members and roles, ' + count + ': ' + names + (phoneStatus ? ', ' + phoneStatus : ''),
    showMembers, { class:cls, 'data-tip':'Members and roles', 'data-conv-id':conv.id,
      'aria-haspopup':'dialog', 'aria-expanded':String(memberDrawer?.cid === conv.id), 'aria-controls':'members-drawer' }, ...children);
  const subtitle = mqPhone.matches ? subtitles.phone : subtitles.desktop;
  const dot = phoneStatus && !isThread(group.task) ? h('span', {class:'hdr-status-dot', 'data-status':taskStatusCls(group.task.status)},
    h('span', {class:'sr-only', text:phoneStatus + ', '})) : null;
  const body = h('span', {class:'conv-who'}, title, subtitle ? h('span', {class:'who-sub'}, dot, subtitle) : null);
  const stack = h('span', {class:'avatar-stack'}, people.slice(0,4).map(p => {
    const face = avatar(p, 'sm', {label:p.display_name});
    face.dataset.tip = face.getAttribute('aria-label') || p.display_name;
    return face;
  }));
  const pill = trigger('group-stack gs-btn', stack, h('span', {class:'tnum', text:String(count)}), h('span', {'aria-hidden':'true', text:'›'}));
  const interactiveFace = face && face.tagName === 'BUTTON';
  return {title: mqPhone.matches ? (interactiveFace ? [face, trigger('gs-mobile', body)] : [trigger('gs-mobile', face, body)]) : [face, body], pill};
}

function openMembers(cid, trigger) {
  if (!$('members-drawer').open) {
    memberDrawer = {cid, trigger, add:false, tray:null, prompt:null, guests:[], busy:false, conflict:false,
      membersPage: 1, guestsPage: 1, addPage: 1};
    if (!drawerContext(memberDrawer)) { memberDrawer = null; return; }
    $('members-filter').value = '';
    $('members-live').textContent = '';
    clear($('members-notice'));
    // Reconcile only within one opening. Row callbacks belong to this drawer session.
    clear($('members-body'));
    clear($('members-options'));
    $('members-add-tray')?.querySelector('.drawer-add-pager')?.remove();
    clearMemberSettings();
    $('members-drawer').classList.remove('closing');
    $('members-drawer').showModal();
    const pkDlg = $('project-memory-dialog');
    if (pkDlg?.open) pkDlg.close();
    renderMembers();
    $('members-close').focus({preventScroll:true});
    $('conv-header').querySelectorAll('[aria-controls="members-drawer"]').forEach(el => el.setAttribute('aria-expanded','true'));
    refreshDrawerGuests();
  }
}

async function refreshDrawerGuests() {
  const state = memberDrawer;
  if (!state || isGuest()) return;
  const generation = state.guestRequest = (state.guestRequest || 0) + 1;
  try {
    const data = await api('GET', '/api/v1/admin/guests');
    if (memberDrawer !== state || generation !== state.guestRequest) return;
    state.guests = data.guests.filter(g => g.status === 'active');
    renderMembers();
  } catch (e) {
    if (memberDrawer === state && e.name !== 'AbortError') $('members-live').textContent = 'Guest access could not be loaded.';
  }
}

function drawerPerson(state, ctx, person) {
  const guest = S.role !== 'owner';
  const a = guest ? person : agentById(person.id) || person;
  const task = !!ctx.task, current = a.id === ctx.lead;
  const controls = h('div', {class:'member-controls'});
  const name = h('strong', {class:'member-name', text:a.display_name, 'data-tip':a.display_name});
  const info = h('div', {class:'member-info'});
  const line = h('div', {class:'member-line'}, name);
  info.append(line);
  if (guest) {
    if (current) line.append(h('span', {class:'pill info', text:task ? 'Leader' : 'PM'}));
    info.append(h('div', {class:'member-secondary', text:a.handle ? '@' + a.handle : ''}));
  } else {
    const pres = a.presence || {};
    const work = workText(a) || (a.waiting ? a.waiting + ' waiting' : '');
    if (pres.provider) line.append(prov(pres.provider, 14, providerName(pres.provider)));
    if (pres.status?.context_pct != null) line.append(ctxRing(pres.status.context_pct));
    const model = pres.status?.model;            // Task #279: by its Model-menu label, as on the Agents row
    if (model) line.append(h('span', {class:'drawer-model', text:B.findModel(B.modelCatalog(a), model)?.label || model}));
    info.append(h('div', {class:'member-secondary'}, a.hold ? h('span', {class:'pill hold', text:'held'}) : null,
      statusPill(a), work ? h('span', {class:'member-work', 'data-tip':work, text:work}) : null));
    const revision = S.board.org_memory_revision;
    if (Number.isInteger(revision) && a.status === 'admitted') {
      const read = a.org_memory_read_revision;
      const label = read === revision ? 'Read r' + revision :
        read == null ? 'Unread (r' + revision + ')' : 'Behind (read r' + read + ' of r' + revision + ')';
      const tip = read == null ? 'No SPQR memory confirmation yet' : 'Confirmed r' + read + ' ' + ago(a.org_memory_read_at);
      if (mqPhone.matches && read !== revision) {
        const description = 'SPQR memory ' + label.toLowerCase();
        line.append(h('span', {class:'mem-dot', role:'img', 'aria-label':description, 'data-tip':description}));
      }
      info.append(h('button', {type:'button', onclick:() => (typeof lazyOpenOrgMemory === 'function' ? lazyOpenOrgMemory() : openOrgMemory()), class:'member-memory' + (read === revision ? '' : ' behind'),
                            'data-tip':tip, text:'SPQR memory · ' + label}));
    }
    const radio = leadRadio(a, task, current, false, () => {
      if (!(task && current)) changeDrawer('lead', a.id, current ? null : a.id);
    });
    const sole = task && ctx.people.length === 1;
    controls.append(radio,
      memberButton('Status and actions for ' + a.display_name, () => {
        state.tray = state.tray === a.id ? null : a.id; renderMembers();
      }, {class:'icon-btn', 'data-control':'tray', 'aria-expanded':String(state.tray === a.id)}, state.tray === a.id ? '⌄' : '›'),
      memberButton('Remove ' + a.display_name, () => beginMemberRemoval(state,drawerContext(state),a),
        {class:'icon-btn', 'data-control':'remove', disabled:sole,
         'data-tip':sole ? 'A task must keep at least one assignee' : 'Remove ' + a.display_name}, '×'));
    if (state.busy || state.conflict) for (const b of controls.querySelectorAll('button')) b.disabled = true;
  }
  if (activeRoutingTask(ctx)) {
    const cues = taskLoadCues(agentById(person.id) || person);
    if (cues.length) info.querySelector('.member-secondary').after(h('div', {class:'member-cues',
      role:'group', 'aria-label':'Load warnings for ' + person.display_name}, cues.map(cue =>
      h('span', {class:'load-pill ' + (cue.hot ? 'is-hot' : 'is-warn'), 'data-tip':cue.tip, text:cue.label}))));
  }
  const row = h('div', {class:'drawer-row' + (current ? ' is-lead' : ''), 'data-member-id':a.id},
    h('div', {class:'drawer-row-top'}, avatar(a,mqPhone.matches ? 'sm' : 'md',guest ? {label:a.display_name} : {label:a.display_name,status:presenceDot(a)}), info, controls));
  if (!guest && state.tray === a.id) {
    row.append(h('div', {class:'drawer-actions'},
      memberButton('Message ' + a.display_name, () => { state.navigating = true; $('members-drawer').close(); openWith(a); }, {class:'ghost'}, 'Message'),
      wakeButton(a, 'ghost'),
      memberButton(a.hold ? 'Resume delivery' : 'Hold', () => setHold(a,!a.hold), {class:'ghost'}, a.hold ? 'Resume delivery' : 'Hold'),
      memberButton('Open in Agents', () => {
        state.navigating = true; $('members-drawer').close();
        if (mqDesktop.matches && S.view.sidebarCollapsed) toggleSidebar();
        setTab('agents');
        if (!S.view.expandedAgentIds.includes(a.id)) S.view.expandedAgentIds.push(a.id);
        if (typeof ensureAgentPageVisible === 'function') ensureAgentPageVisible(a.id);
        saveView(); renderAgents();
        document.querySelector('.agent[data-agent-id="' + a.id + '"] .agent-main')?.focus();
      }, {class:'quiet'}, 'Open in Agents')));
  }
  if (state.prompt?.id === a.id) row.append(drawerPrompt(state,ctx,a));
  return row;
}

// Keep unchanged drawer controls and group-header text mounted across background snapshots.
function reconcileMemberNodes(parent, nodes) {
  for (let i = 0; i < nodes.length; i++) {
    const node = nodes[i], old = parent.children[i];
    if (!old) { parent.append(node); continue; }
    if (old === node || old.isEqualNode(node)) continue;
    if (old.dataset.memberId && old.dataset.memberId === node.dataset.memberId) {
      old.className = node.className;
      reconcileMemberNodes(old, [...node.children]);
    } else if (old.classList.contains('gs-mobile') && node.classList.contains('gs-mobile')) {
      old.setAttribute('aria-label', node.getAttribute('aria-label'));
      old.setAttribute('aria-expanded', node.getAttribute('aria-expanded'));
      reconcileMemberNodes(old, [...node.children]);
    } else if ((old.matches('.task-badge-btn') && node.matches('.task-badge-btn') && old.dataset.taskId === node.dataset.taskId)
      || (old.matches('.conv-face-btn') && node.matches('.conv-face-btn') && old.dataset.convId === node.dataset.convId)
      || (old.matches('.task-badge-static') && node.matches('.task-badge-static'))) {
      old.className = node.className;
      if (old.hasAttribute('aria-label') || node.hasAttribute('aria-label')) old.setAttribute('aria-label', node.getAttribute('aria-label') || '');
      if (old.hasAttribute('aria-controls') || node.hasAttribute('aria-controls')) old.setAttribute('aria-controls', node.getAttribute('aria-controls') || '');
      if (old.hasAttribute('aria-expanded') || node.hasAttribute('aria-expanded')) old.setAttribute('aria-expanded', node.getAttribute('aria-expanded') || 'false');
      if (node.hasAttribute('data-tip-full')) old.setAttribute('data-tip-full', '');
      else old.removeAttribute('data-tip-full');
      old.dataset.tip = node.dataset.tip || '';
      reconcileMemberNodes(old, [...node.children]);
    } else if (old.matches('.task-badge.is-thread') && node.matches('.task-badge.is-thread')) {
      old.className = node.className;
      old.dataset.status = node.dataset.status || '';
      if (node.dataset.tip) old.dataset.tip = node.dataset.tip; else delete old.dataset.tip;
      const num = old.querySelector('.tb-num'), newNum = node.querySelector('.tb-num');
      if (num && newNum && num.textContent !== newNum.textContent) num.textContent = newNum.textContent;
    } else if (old.matches('.conv-mem-btn[aria-controls="project-memory-dialog"]') && node.matches('.conv-mem-btn[aria-controls="project-memory-dialog"]')) {
      old.disabled = node.disabled;
      old.dataset.projectId = node.dataset.projectId || '';
      old.setAttribute('aria-expanded', node.getAttribute('aria-expanded') || 'false');
      old.setAttribute('aria-label', node.getAttribute('aria-label') || '');
      old.dataset.tip = node.dataset.tip || '';
    } else if (old.matches('.drawer-row-top, .conv-who') && old.className === node.className) {
      reconcileMemberNodes(old, [...node.children]);
    } else if (old.matches('.who-sub') && node.matches('.who-sub')) {
      // A roster update changes the suffix. Editing just that part keeps the native range over the ID.
      const oldDot = old.firstElementChild, dot = node.firstElementChild;
      if (oldDot && dot && !oldDot.isEqualNode(dot)) oldDot.replaceWith(dot);
      else if (oldDot && !dot) oldDot.remove();
      else if (dot && !oldDot) old.prepend(dot);
      const text = old.lastChild, next = node.lastChild?.data;
      if (text && text.nodeType === 3 && typeof next === 'string') {
        let start = 0;
        while (start < text.length && text.data[start] === next[start]) start++;
        text.replaceData(start, text.length - start, next.slice(start));
      } else {
        old.replaceWith(node);
      }
    } else old.replaceWith(node);
  }
  while (parent.children.length > nodes.length) parent.lastElementChild.remove();
}

function clearMemberSettings() {
  const band = $('members-settings');
  band.replaceChildren();
  band.hidden = true;
}

function chatSettings(c, group, existing, { full = false } = {}) {
  const box = existing || h('div', { class: 'hdr-ctl' });
  if (!isGuest()) {
    const label = group?.task && isThread(group.task) ? 'Edit thread' : c.kind === 'task' ? 'Edit task' : 'Edit project';
    if (!existing) box.append(h('button', { type: 'button', class: 'icon-btn chat-edit ctl-face is-icon',
      'aria-label': label, 'data-tip': label, 'data-focus': (full ? 'drawer-edit-' : 'chat-edit-') + c.id,
      onclick: ev => {
        ev.stopPropagation();
        const { project, task } = B.groupContext(c, S.board.projects);
        if (!project || (c.kind === 'task' && !task)) return;
        if (ev.currentTarget.getClientRects().length) ev.currentTarget.focus({preventScroll:true});
        if (task) openTaskDialog(project, task); else openProjectDialog(project);
      } }, icon('edit', 16)));
    const btn = box.firstChild;
    btn.setAttribute('aria-label', label);
    btn.dataset.tip = label;
    btn.disabled = !group.project || (c.kind === 'task' && !group.task);
    return box;
  }
  let toggle = box.querySelector('button');
  if (!toggle) {
    toggle = h('button', { type: 'button', id: full ? 'drawer-notify-toggle' : 'chat-notify-toggle', role: 'switch',
      onclick: () => updateGroupSetting(c) }, notificationTrack());
    box.append(h('label', { class: 'hdr-field', for: toggle.id }, h('span', { class: 'hdr-cap', text: 'Notification' }), toggle));
  }
  toggle.className = 'mode-toggle';
  toggle.setAttribute('aria-checked', String(!B.groupMentionsOnly(c, S.view)));
  toggle.dataset.tip = notificationLabel(c);
  toggle.setAttribute('aria-label', toggle.dataset.tip);
  return box;
}

function renderMembers() {
  const state = memberDrawer;
  if (!state || !$('members-drawer').open) return;
  const ctx = drawerContext(state);
  if (!ctx) { $('members-drawer').close(); return; }
  const task = !!ctx.task, guest = S.role !== 'owner';
  const focus = document.activeElement;
  const body = $('members-body'), top = body.scrollTop;
  if (mqPhone.matches || guest) {
    const band = $('members-settings');
    if (state.settingsCid !== ctx.conv.id) {
      clearMemberSettings();
      state.settingsCid = ctx.conv.id;
    }
    const controls = chatSettings(ctx.conv, ctx, band.firstElementChild, {full:true});
    if (!controls.parentElement) band.append(controls);
    band.hidden = false;
  } else {
    clearMemberSettings();
  }
  const mid = focus?.closest('[data-member-id]')?.dataset.memberId;
  const action = focus?.getAttribute('aria-label');
  const pagerWrap = focus?.closest?.('[data-member-pager]');
  const memberPagerKind = pagerWrap ? pagerWrap.dataset.memberPager : null;
  const memberPagerDir = memberPagerKind ? focus?.dataset?.pagerDir : null;
  body.setAttribute('role', guest ? 'group' : 'radiogroup');
  body.setAttribute('aria-label', task ? 'Task assignees and leader' : 'Project members and manager');
  const people = ctx.people.filter(p=>p.id !== S.board.owner?.id).sort((a,b)=>a.display_name.localeCompare(b.display_name) || a.id-b.id);
  const lead = ctx.people.find(p=>p.id === ctx.lead);
  const owner = S.board.owner;
  const count = task ? ctx.people.length : (ctx.conv.members || []).length;
  $('members-heading').replaceChildren(document.createTextNode(task ? 'Task assignees ' : 'Project members '),
    h('span', {class:'drawer-count', text:String(count)}));
  $('members-subtitle').textContent = (task ? ctx.task.title : ctx.project.name) + (lead ?
    (task ? ', led by ' : ', PM: ') + lead.display_name : task ? ', no leader' : ', no manager');
  $('members-add').hidden = guest;
  $('members-add').setAttribute('aria-expanded', String(state.add));
  $('members-add-tray').hidden = !state.add || guest;
  const filter = $('members-filter');
  filter.placeholder = task ? 'Filter project members' : 'Filter agents';
  filter.setAttribute('aria-label', filter.placeholder);
  if (state.add && !guest) {
    const q = filter.value.trim().toLowerCase();
    const pool = task ? ctx.project.members : S.board.agents.filter(a=>a.status === 'admitted');
    const available = pool.filter(p=>p.id !== S.board.owner?.id && !people.some(a=>a.id === p.id));
    const filteredAvail = B.sortByLoad(available, p=>agentById(p.id) || p)
      .filter(p => !q || (p.display_name + ' ' + p.handle).toLowerCase().includes(q));
    const pagedAvail = B.paginate(filteredAvail, state.addPage || 1, B.LIST_PAGE_SIZE);
    state.addPage = pagedAvail.page;
    const options = document.createDocumentFragment();
    for (const p of pagedAvail.items) {
      const a = agentById(p.id) || p;
      options.append(memberButton('Add ' + a.display_name, () => changeDrawer('add', a.id), {class:'drawer-option',disabled:state.busy || state.conflict},
        avatar(a,'xs',{status:presenceDot(a)}),h('span',{text:a.display_name}),statusPill(a),h('span',{'aria-hidden':'true',text:'+'})));
    }
    if (!options.childElementCount) options.append(h('p',{class:'muted note',text:available.length ? 'No matching agents.' :
      task ? 'All project members are assigned.' : 'Every agent is already a member.'}));
    reconcileMemberNodes($('members-options'), [...options.children]);
    const tray = $('members-add-tray');
    let addPager = tray.querySelector('.drawer-add-pager');
    if (!addPager && pagedAvail.pages > 1) {
      addPager = h('div', {class: 'drawer-add-pager'});
      tray.append(addPager);
    }
    if (addPager) {
      const addFallback = $('members-options')?.querySelector('button') || filter;
      B.syncListPager(addPager, document, {
        page: pagedAvail.page,
        pages: pagedAvail.pages,
        total: filteredAvail.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Add member pages',
        compact: true,
        fallback: addFallback,
        onPage: (nextPage, dir) => {
          state.addPage = nextPage;
          renderMembers();
          B.restoreListPagerFocus(addPager, dir, addFallback);
        },
      });
    }
  }
  const heading = text => h('h3', {class:'drawer-section', text});
  const sections = [];
  const revision = S.board.org_memory_revision;
  if (mqPhone.matches && !guest && Number.isInteger(revision)) {
    const admitted = people.map(p => agentById(p.id) || p).filter(a => a.status === 'admitted');
    const behind = admitted.filter(a => a.org_memory_read_revision !== revision).length;
    if (behind) sections.push(h('button', {type:'button', class:'drawer-memory-summary ctl-face', onclick:() => (typeof lazyOpenOrgMemory === 'function' ? lazyOpenOrgMemory() : openOrgMemory())},
      h('span', {text:`SPQR memory r${revision}: ${behind} of ${admitted.length} not confirmed`}), h('span', {text:'Open ›'})));
  }
  if (lead && lead.id !== owner?.id) sections.push(heading(task ? 'Leader' : 'Project manager'), drawerPerson(state,ctx,lead));
  const others = people.filter(p=>p.id !== ctx.lead);
  const pagedOthers = B.paginate(others, state.membersPage || 1, B.LIST_PAGE_SIZE);
  state.membersPage = pagedOthers.page;
  const hasOwner = !!owner && (ctx.conv.members || []).some(p => p.kind === 'owner' || p.id === owner.id);
  sections.push(heading((task ? 'Assignees' : 'Members') + ' (' + (others.length + (!task && hasOwner ? 1 : 0)) + ')'));
  sections.push(...pagedOthers.items.map(p=>drawerPerson(state,ctx,p)));
  if (pagedOthers.pages > 1) {
    const pagerEl = B.buildListPager(document, {
      page: pagedOthers.page,
      pages: pagedOthers.pages,
      total: others.length,
      pageSize: B.LIST_PAGE_SIZE,
      label: (task ? 'Assignees' : 'Members') + ' pages',
      compact: true,
      onPage: (nextPage, dir) => {
        state.membersPage = nextPage;
        renderMembers();
        const box = body.querySelector('[data-member-pager="members"]');
        B.restoreListPagerFocus(box, dir);
      },
    });
    pagerEl.dataset.memberPager = 'members';
    sections.push(pagerEl);
  }
  function humanDrawerRow(p, roleLabel, opts) {
    const o = opts || {};
    const person = { ...p, kind: roleLabel.toLowerCase(), handle: p.handle || (roleLabel === 'Owner' ? 'owner' : '') };
    const handleText = person.handle ? '@' + person.handle : '';
    const line = h('div', { class: 'member-line' },
      h('strong', { class: 'member-name', text: person.display_name, 'data-tip': person.display_name }),
      h('span', { class: 'pill dm-role-pill', text: roleLabel }),
      o.self ? h('span', { class: 'pill ok', text: 'You' }) : null);
    const secondary = [handleText, o.note].filter(Boolean).join(' · ');
    const info = h('div', { class: 'member-info' }, line,
      secondary ? h('div', { class: 'member-secondary', text: secondary }) : null);
    const controls = h('div', { class: 'member-controls' });
    const canMsg = !o.self && typeof openWithHuman === 'function';
    if (canMsg) {
      controls.append(memberButton('Message ' + person.display_name, () => {
        state.navigating = true;
        $('members-drawer').close();
        openWithHuman(person);
      }, { class: 'ghost member-msg-btn', 'data-act': 'message-human', 'data-human-id': person.id }, 'Message'));
    }
    const row = h('div', {
      class: 'drawer-row is-human' + (canMsg ? '' : ' passive'),
      'data-member-id': person.id,
      'data-human-id': person.id,
    }, h('div', { class: 'drawer-row-top' },
      avatar(person, mqPhone.matches ? 'sm' : 'md', { label: person.display_name }), info, controls));
    if (canMsg) {
      B.bindMiddleClick(row, () => {
        state.navigating = true;
        $('members-drawer').close();
        openWithHuman(person);
      });
    }
    return row;
  }
  if (hasOwner) {
    if (task) sections.push(heading('Also in this chat'));
    const ownerPerson = { ...owner, kind: 'owner', handle: owner.handle || 'owner' };
    sections.push(humanDrawerRow(ownerPerson, 'Owner', {
      self: !guest,
      note: guest ? '' : 'Sees every chat',
    }));
  }
  const convGuests = (ctx.conv.guests || []).filter(p => p && p.id != null);
  let guestFaces = convGuests;
  if (!guest && !guestFaces.length) {
    const fallback = state.guests.filter(g => g.project_ids?.includes(ctx.project.id) || (task && g.task_ids?.includes(ctx.task.id)));
    guestFaces = fallback.map(g => S.board.guest_faces?.find(p => p.id === g.guest_id) ||
      { id: g.guest_id, kind: 'guest', handle: g.username, display_name: g.username });
  }
  guestFaces = guestFaces.slice().sort((a, b) => (a.display_name || '').localeCompare(b.display_name || '') || a.id - b.id);
  if (guestFaces.length) {
    const pagedGuests = B.paginate(guestFaces, state.guestsPage || 1, B.LIST_PAGE_SIZE);
    state.guestsPage = pagedGuests.page;
    sections.push(heading('Guests with access (' + guestFaces.length + ')'),
      ...pagedGuests.items.map(p => humanDrawerRow(p, 'Guest', { self: p.id === S.me?.principal_id })));
    if (pagedGuests.pages > 1) {
      const gPager = B.buildListPager(document, {
        page: pagedGuests.page,
        pages: pagedGuests.pages,
        total: guestFaces.length,
        pageSize: B.LIST_PAGE_SIZE,
        label: 'Guest access pages',
        compact: true,
        onPage: (nextPage, dir) => {
          state.guestsPage = nextPage;
          renderMembers();
          const box = body.querySelector('[data-member-pager="guests"]');
          B.restoreListPagerFocus(box, dir);
        },
      });
      gPager.dataset.memberPager = 'guests';
      sections.push(gPager);
    }
  }
  if (!guest && guestFaces.length) {
    sections.push(h('div', { class: 'drawer-footer-link' },
      h('button', { type: 'button', class: 'quiet ctl-face', onclick: () => {
        state.navigating = true;
        $('members-drawer').close();
        setTab('guests');
      } }, 'Manage on Guests page ›')));
  }
  reconcileMemberNodes(body, sections);
  refreshReassignment(state, ctx);
  if (memberPagerKind && memberPagerDir && !focus.isConnected) {
    const pagerBox = body.querySelector('[data-member-pager="' + CSS.escape(memberPagerKind) + '"]');
    B.restoreListPagerFocus(pagerBox, memberPagerDir, body.querySelector('button:not(:disabled)') || $('members-close'));
  } else if (mid && action && !focus.isConnected) {
    const row = body.querySelector('[data-member-id="' + mid + '"]');
    const next = [...(row?.querySelectorAll('button') || [])].find(b=>b.getAttribute('aria-label') === action) ||
      row?.querySelector('button:not(:disabled)') || $('members-close');
    next.focus({preventScroll:true});
  }
  body.scrollTop = top;
}

function affectedTasks(project, id) {
  return project.tasks.filter(t => !['done','cancelled'].includes(t.status) && t.assignees.some(p=>p.id === id));
}

function removalImpact(project, id) {
  return JSON.stringify([project.pm_principal_id, ...affectedTasks(project,id).map(t =>
    [t.id, taskLeaderId(t), t.assignees.map(p=>p.id).sort((a,b)=>a-b)])]);
}

function beginMemberRemoval(state, ctx, person) {
  if (ctx.task && ctx.lead !== person.id) { changeDrawer('remove',person.id,ctx.lead); return; }
  if (!ctx.task && ctx.lead !== person.id && !affectedTasks(ctx.project,person.id).length) {
    changeDrawer('remove',person.id,ctx.lead,removalImpact(ctx.project,person.id)); return;
  }
  state.prompt = {id:person.id, version:ctx.task?.version};
  renderMembers();
  $('members-body').querySelector('.drawer-prompt button')?.focus({preventScroll:true});
}

function drawerPrompt(state,ctx,person) {
  const prompt = state.prompt;
  const box = h('div',{class:'drawer-prompt'});
  const cancel = memberButton('Cancel', () => {
    if (state.parent) { state.cid = state.parent.cid; state.parent = null; }
    state.prompt = null; renderMembers();
  }, {class:'quiet prompt-cancel'}, 'Cancel');
  const choices = (items,select) => items.forEach(p=>box.append(memberButton('Choose ' + p.display_name,()=>select(p.id),
    {class:'handoff-choice', disabled:state.busy},avatar(p,'xs'),p.display_name)));
  if (ctx.task) {
    box.append(h('p',{text:prompt.transfer ? 'Choose a new leader for ' + ctx.task.title + ':' :
      'Pick a new leader before removing ' + person.display_name + ':'}));
    choices(ctx.people.filter(p=>p.id !== person.id && p.id !== S.board.owner?.id), id=>changeDrawer(prompt.transfer ? 'lead' : 'remove',person.id,id));
  } else {
    const tasks = affectedTasks(ctx.project,person.id);
    const blockers = tasks.filter(t=>t.assignees.length === 1);
    const impact = removalImpact(ctx.project,person.id);
    box.dataset.impact = impact;
    if (tasks.length) box.append(h('p',{text:'Also removes ' + person.display_name + ' from ' + tasks.length +
      ' unfinished task' + (tasks.length === 1 ? ': ' : 's: ') + tasks.map(t=>'#'+t.id).join(', ') + '.'}));
    for (const t of tasks.filter(t=>taskLeaderId(t) === person.id)) {
      const next = t.assignees.filter(p=>p.id !== person.id).sort((a,b)=>a.id-b.id)[0];
      if (!next) continue;
      box.append(h('p',{text:person.display_name + ' leads #' + t.id + '. ' + next.display_name + ' will become its leader.'}),
        memberButton('Choose a new leader first for #' + t.id, () => {
          state.parent = {cid:state.cid, id:person.id}; state.cid = t.conversation_id;
          state.tray = null; state.add = false;
          state.prompt = {id:person.id,transfer:true,version:t.version}; renderMembers();
        }, {class:'quiet'}, 'Choose a new leader first'));
    }
    if (blockers.length) {
      box.append(h('p',{text:'Reassign the sole assignee of these tasks before removal.'}));
      for (const t of blockers) box.append(memberButton('Edit task #' + t.id, () => {
        state.navigating = true; $('members-drawer').close(); openTaskDialog(ctx.project,t);
      }, {class:'quiet'}, '#' + t.id + ' ' + t.title));
    } else if (person.id === ctx.lead) {
      box.append(h('p',{text:'Pick a new PM before removing ' + person.display_name + ':'}));
      choices(ctx.people.filter(p=>p.id !== person.id && p.id !== S.board.owner?.id),id=>changeDrawer('remove',person.id,id,impact));
      box.append(memberButton('Remove with no PM',()=>changeDrawer('remove',person.id,null,impact),{class:'quiet'},'Remove with no PM'));
    } else box.append(memberButton('Confirm removal',()=>changeDrawer('remove',person.id,ctx.lead,impact),{class:'quiet'},'Remove'));
  }
  box.append(cancel);
  if (state.busy || state.conflict) for (const b of box.querySelectorAll('button:not(.prompt-cancel)')) b.disabled = true;
  return box;
}

async function changeDrawer(action, id, replacement, impact, handoff) {
  const state = memberDrawer, ctx = state && drawerContext(state);
  if (!ctx || state.busy || state.conflict) return;
  if (handoff ? !activeRoutingTask(ctx) || handoff.taskId !== ctx.task.id : S.role !== 'owner') return;
  state.busy = true;
  const who = (agentById(action === 'lead' && replacement ? replacement : id) || {}).display_name || 'Member';
  const version = handoff?.version ?? state.prompt?.version ?? ctx.task?.version;
  state.routing = null;
  clear($('members-notice')); renderMembers();
  try {
    if (ctx.task) {
      const ids = ctx.people.map(p=>p.id);
      const finalIds = handoff ? [...new Set([...handoff.ids.filter(pid => handoff.keep || pid !== id), replacement])] :
        action === 'remove' ? ids.filter(pid=>pid !== id) : action === 'add' ? [...new Set([...ids,id])] : ids;
      const leader = action === 'add' ? ctx.lead : replacement;
      if (!finalIds.includes(leader)) throw new Error('Choose a task leader before saving.');
      await api('PATCH','/api/v1/tasks/' + ctx.task.id, {assignee_ids:finalIds,leader_principal_id:leader,expected_version:version});
    } else {
      let project, revision;
      do {
        revision = memberProjectRevision; project = await freshMemberProject(ctx.project.id);
        if (memberDrawer !== state || S.role !== 'owner') return;
      } while (revision !== memberProjectRevision);
      if (action === 'remove' && impact !== removalImpact(project,id)) {
        await loadBoard();
        state.prompt = {id}; throw new Error('Project membership changed. Review the updated removal before continuing.');
      }
      const ids = project.members.map(p=>p.id);
      const finalIds = action === 'remove' ? ids.filter(pid=>pid !== id) : action === 'add' ? [...new Set([...ids,id])] : ids;
      const leader = action === 'lead' || (action === 'remove' && project.pm_principal_id === id) ? replacement : project.pm_principal_id;
      if (leader != null && !finalIds.includes(leader)) throw new Error('The selected manager is no longer a project member.');
      await api('PATCH','/api/v1/projects/' + project.id,{member_ids:finalIds,pm_principal_id:leader ?? null});
    }
    if (memberDrawer !== state) return;
    state.prompt = null; state.tray = null;
    if (state.parent) { state.cid = state.parent.cid; state.prompt = {id:state.parent.id}; state.parent = null; }
    await Promise.all([loadBoard(),loadConvs()]);
    schedule({board:true,convs:true});
    if (memberDrawer === state) {
      const group = ctx.task ? 'task' : 'project';
      $('members-live').textContent = handoff ? handoff.peerName + ' now leads this task.' +
        (handoff.keep ? '' : ' ' + handoff.leadName + ' left the task.') : action === 'lead' ? (replacement == null ? 'The project manager was cleared.' :
        who + ' is now the ' + (ctx.task ? 'task leader.' : 'project manager.')) :
        who + (action === 'remove' ? ' was removed from the ' : ' was added to the ') + group + '.';
      renderThreadHeader();
    }
  } catch (e) {
    if (memberDrawer !== state) return;
    if (e.data?.error === 'version_conflict') {
      state.conflict = true;
      $('members-notice').replaceChildren(document.createTextNode('Assignees changed elsewhere. '),
        memberButton('Reload assignees', async () => {
          try {
            await loadBoard();
            if (memberDrawer !== state) return;
            state.conflict = false; state.prompt = null; clear($('members-notice')); renderMembers();
          } catch (err) { $('members-live').textContent = err.message; }
        }, {class:'quiet'}, 'Reload'));
    } else {
      if (e.data?.error === 'member_has_sole_task') { await loadBoard(); state.prompt = {id}; }
      if (memberDrawer === state) {
        const notice = $('members-notice');
        notice.textContent = e.message;
        if (handoff) notice.append(' ', memberButton('Dismiss error', () => {
          clear(notice); renderMembers();
        }, {class:'quiet'}, 'Dismiss'));
      }
    }
  } finally {
    state.busy = false;
    if (memberDrawer === state) renderMembers();
  }
}

// Move through the drawer's personal switch or editor and its member controls.
window.addEventListener('keydown', ev => {
  if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
  const dialog = ev.target.closest?.('#members-drawer[open]');
  if (!dialog || !mqPhone.matches) return;
  const band = $('members-settings');
  const setting = band.querySelector('button');
  if (!setting) return;
  const summary = dialog.querySelector('.drawer-memory-summary');
  const firstRow = $('members-body').querySelector('.member-controls button:not(:disabled)');
  const close = $('members-close'), add = $('members-add');
  const target = ev.target;
  let next;
  if (target === close && ev.key === 'ArrowDown') next = add.hidden ? setting : add;
  else if (target === add && ev.key === 'ArrowDown') next = setting;
  else if (band.contains(target)) {
    if (ev.key === 'ArrowUp') next = close;
    if (ev.key === 'ArrowDown') next = summary || firstRow || target;
  } else if (target === summary) {
    if (ev.key === 'ArrowUp') next = setting;
    if (ev.key === 'ArrowDown') next = firstRow;
  } else if (target === firstRow && ev.key === 'ArrowUp') next = summary || setting;
  if (!next) return;
  ev.preventDefault();
  ev.stopImmediatePropagation();
  next.focus();
}, true);

function initMemberDrawer() {
  const dialog = $('members-drawer');
  function dismiss() {
    if (!dialog.open || dialog.classList.contains('closing')) return;
    const state = memberDrawer;
    dialog.classList.add('closing');
    Promise.allSettled(dialog.getAnimations().map(animation => animation.finished)).then(() => {
      if (memberDrawer === state && dialog.open) dialog.close();
    });
  }
  $('members-close').onclick = dismiss;
  $('members-add').onclick = () => {
    memberDrawer.add = !memberDrawer.add; memberDrawer.addPage = 1; $('members-filter').value = ''; renderMembers();
    if (memberDrawer.add) $('members-filter').focus();
  };
  $('members-filter').oninput = () => { if (memberDrawer) memberDrawer.addPage = 1; renderMembers(); };
  dialog.addEventListener('click', ev => {
    if (ev.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dismiss();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    dialog.classList.remove('closing');
    clearMemberSettings();
    const state = memberDrawer; memberDrawer = null;
    const trigger = state?.trigger;
    $('conv-header').querySelectorAll('[aria-controls="members-drawer"]').forEach(el=>el.setAttribute('aria-expanded','false'));
    if ($('main').hidden || state?.navigating || anyDialogOpen()) return;
    const rowTrigger = trigger?.matches('.conv-main') &&
      document.querySelector('.conv-row[data-conv-id="' + state.cid + '"] .conv-main');
    const back = trigger?.isConnected && trigger.getClientRects().length ? trigger : rowTrigger ||
      [...$('conv-header').querySelectorAll('[aria-controls="members-drawer"]')].find(el=>el.getClientRects().length);
    back?.focus({preventScroll:true});
  });
  dialog.addEventListener('cancel', ev => {
    const state = memberDrawer;
    if (!state) return;
    ev.preventDefault();
    if (!$('agent-menu').hidden) closeAgentMenu(true);
    else if (state.routing?.confirm) cancelReassignment(state);
    else if (state.prompt) $('members-body').querySelector('.prompt-cancel')?.click();
    else if (state.add && $('members-filter').value) { $('members-filter').value = ''; renderMembers(); $('members-filter').focus(); }
    else if (state.add) { $('members-add').click(); $('members-add').focus(); }
    else dismiss();
  });
  dialog.addEventListener('keydown', ev => {
    if (ev.key.toLowerCase() === 'm' && !isTyping(ev.target) && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
      ev.preventDefault(); dismiss(); return;
    }
    if (ev.target.closest('[role="menu"]')) return;
    const strip = $('members-notice').querySelector('.reassign-strip');
    const stripControls = strip ? [...strip.querySelectorAll('button:not(:disabled), input:not(:disabled)')] : [];
    const heading = ev.target.closest('.members-heading');
    if (stripControls.length && ['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(ev.key)) {
      const firstRow = dialog.querySelector('[data-control="lead"]:not(:disabled)');
      const position = stripControls.indexOf(ev.target);
      let next;
      if (position >= 0) {
        const step = ['ArrowUp','ArrowLeft'].includes(ev.key) ? -1 : 1;
        next = stripControls[position + step] || (step < 0 ? $('members-close') : firstRow || $('members-close'));
      } else if (ev.target === $('members-close') && ev.key === 'ArrowUp' && !$('members-settings').hidden) next = stripControls.at(-1);
      else if (heading && ev.key === 'ArrowDown') next = stripControls[0];
      else if (ev.key === 'ArrowUp' && firstRow && ev.target.closest('[data-member-id]') === firstRow.closest('[data-member-id]'))
        next = stripControls.at(-1);
      if (next) { ev.preventDefault(); next.focus(); return; }
    }
    if (heading && ['ArrowLeft', 'ArrowRight', 'ArrowDown'].includes(ev.key)) {
      ev.preventDefault();
      const next = ev.key === 'ArrowDown' ? dialog.querySelector('[data-control="lead"]:not(:disabled)') :
        ev.target === $('members-close') && !$('members-add').hidden ? $('members-add') : $('members-close');
      next?.focus();
      return;
    }
    const row = ev.target.closest('[data-member-id]');
    if (!row || !['Home','End','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(ev.key)) return;
    const controls = node => [...node.querySelectorAll('.member-controls button:not(:disabled), button.member-memory')].filter(b => b.getClientRects().length);
    const rows = [...$('members-body').querySelectorAll('[data-member-id]')].filter(node=>controls(node).length);
    const list = controls(row);
    if (!list.includes(ev.target)) return;
    ev.preventDefault();
    const i = rows.indexOf(row), k = list.indexOf(ev.target);
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') list[(k + (ev.key === 'ArrowLeft' ? -1 : 1) + list.length) % list.length].focus();
    else {
      const j = ev.key === 'Home' ? 0 : ev.key === 'End' ? rows.length - 1 :
        (i + (ev.key === 'ArrowUp' ? -1 : 1) + rows.length) % rows.length;
      const target = controls(rows[j]); target[Math.min(k,target.length-1)].focus();
    }
  });
}

// Task #100: shared keyboard route for .form-sheet dialogs (Up/Down step fields, Left/Right step rows,
// Ctrl/Cmd+Enter submits; Tab stays suppressed globally per owner rule).
function formRoute(dialog) {
  if (!dialog) return;
  const visible = el => !!el && !el.disabled && !el.inert && !el.closest('[hidden], [inert]') &&
    el.getClientRects().length > 0;
  const controlFor = el => {
    if (el.classList.contains('lyra-select')) {
      const trigger = el.querySelector(':scope > .select-trigger:not([aria-hidden="true"])');
      if (visible(trigger)) return trigger;
      const native = el.querySelector(':scope > select');
      return visible(native) ? native : null;
    }
    return visible(el) ? el : null;
  };
  const rowControls = container => {
    const out = [], seen = new Set();
    for (const el of container.querySelectorAll('.lyra-select, input:not([type="hidden"]), textarea, select, button')) {
      if (!el.classList.contains('lyra-select') && el.closest('.lyra-select')) continue;
      const target = controlFor(el);
      if (target && !seen.has(target)) { seen.add(target); out.push(target); }
    }
    return out;
  };
  const formRows = form => {
    const rows = [];
    for (const child of editorRowEls(form)) {
      if (!visible(child)) continue;
      // A failed or pending picker is an ordinary row (Retry or no controls).
      if (child.matches('.member-picker') && child.querySelector('.member-strip, input[type="search"], .member-grid')) {
        const modeGroup = child.querySelector(':scope > .assign-mode');
        if (visible(modeGroup)) rows.push({ kind: 'radiogroup', el: modeGroup });
        const autoPanel = child.querySelector(':scope > .auto-panel');
        if (visible(autoPanel)) {
          const fromEl = autoPanel.querySelector(':scope > .auto-controls .lyra-select') || autoPanel.querySelector('#tf-auto-from');
          const fromCtrl = fromEl ? controlFor(fromEl) : null;
          if (fromCtrl) rows.push({ kind: 'row', items: [fromCtrl] });
          const counts = autoPanel.querySelector(':scope > .auto-controls .auto-count');
          if (visible(counts)) rows.push({ kind: 'radiogroup', el: counts });
          const emptyBtn = autoPanel.querySelector(':scope > .auto-preview .auto-empty button');
          if (visible(emptyBtn)) rows.push({ kind: 'row', items: [emptyBtn] });
        } else {
          rows.push({ kind: 'picker', root: child });
        }
        continue;
      }
      const items = rowControls(child);
      if (items.length) rows.push({ kind: 'row', items });
    }
    return rows;
  };
  const focusRow = (entry, dir) => {
    if (!entry) return;
    if (entry.kind === 'radiogroup') {
      (entry.el.querySelector('[aria-checked="true"]') || entry.el.querySelector('[role="radio"]'))?.focus();
    } else if (entry.kind === 'picker') {
      const root = entry.root;
      const strip = root.querySelector('.member-strip');
      const filter = root.querySelector('input[type="search"]');
      const grid = root.querySelector('.member-grid');
      const stripLead = () => strip?.querySelector('.lead-radio[aria-checked="true"]') || strip?.querySelector('.lead-radio');
      const gridButtons = grid ? [...grid.querySelectorAll('button')].filter(visible) : [];
      if (dir > 0) {
        (stripLead() || (visible(filter) ? filter : null) || gridButtons[0])?.focus();
      } else if (gridButtons.length) {
        const cols = Math.max(1, getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length);
        gridButtons[Math.floor((gridButtons.length - 1) / cols) * cols]?.focus();
      } else {
        ((visible(filter) ? filter : null) || stripLead())?.focus();
      }
    } else {
      entry.items[0]?.focus();
    }
  };
  dialog.addEventListener('keydown', ev => routeEditorKey(ev, formRows, focusRow));
  dialog.dataset.formRouted = 'true';
}

formRoute($('project-dialog'));
formRoute($('task-dialog'));

// The two editors already need the member picker. Keep their personal preference draft here too.
function mountChatNotification(prefix, record, opener) {
  const slot = $(prefix + '-watchdog');
  const form = slot.closest('form');
  form._opener = opener;
  form._notification = null;
  form.querySelector('.chat-notification')?.remove();
  if (isGuest() || !record) return;
  const task = prefix === 'tf';
  const c = task ? { id: record.conversation_id, kind: 'task' }
    : S.convs.find(chat => chat.kind === 'project' && chat.id === record.conversation_id);
  if (c?.id == null) return;
  const initial = B.groupMentionsOnly(c, S.view);
  let draft = initial;
  const mode = h('small', { class: 'muted' });
  const toggle = h('button', { type:'button', class:'mode-toggle', id:prefix + '-notify', role:'switch',
    onclick: () => { draft = !draft; paint(); } }, notificationTrack());
  function paint() {
    mode.textContent = draft ? 'Mentions only' : 'All messages';
    toggle.setAttribute('aria-checked', String(!draft));
  }
  paint();
  slot.after(h('label', { class:'chat-notification', for:toggle.id },
    h('span', {}, 'Notifications for this chat (only you)', mode), toggle));

  // Compare the editable values, ignoring transient controls such as the member filter.
  const fields = task ? ['kind','title','desc','priority','blocked'] : ['name','desc'];
  const snapshot = (status = $(prefix + '-status').value) => JSON.stringify([status,
    fields.map(key => $(prefix + '-' + key).value), memberPickers.get(form.querySelector('.member-picker').id),
    slot._wd?.fields() || {}]);
  // A preset such as Blocked is already an edit. Using their version resets only the record baseline.
  let original = snapshot(record.status);
  form._notification = {
    resetRecord() { original = snapshot(); },
    pending() {
      if (initial === draft) return null;
      const mode = draft;
      return { only: !(task && conflictTask) && snapshot() === original, apply: () => updateGroupSetting(c, mode) };
    },
  };
}

// --- Task #395: Group header actions menu, desktop hover submenu controller & mobile inline sheet ---
const groupWidgetCounts = new Map();
let groupOvState = null;
let groupOvBound = false;

window.invalidateGroupWidgetCount = function (cid, ev) {
  if (cid == null) groupWidgetCounts.clear();
  else groupWidgetCounts.delete(Number(cid));
  // Task #456: a static widget joined or left the list this open sheet shows.
  if (ev && 'quick_listed' in ev && groupOvState?.expanded && groupOvState.cid === Number(cid)) groupOvState.reload?.();
};

function knownWidgetCount(cid) {
  const id = Number(cid);
  const cached = groupWidgetCounts.get(id);
  if (cached && cached.sess === widgetSession && cached.acct === audioAccountGen) return cached.count;
  const seen = new Set();
  if (S.msgsConvId === id && Array.isArray(S.msgs)) {
    for (const m of S.msgs) {
      if (m?.widget && !m.widget.ended && (m.widget.mode === 'live' || m.widget.quick_listed)) seen.add(Number(m.id));
    }
  }
  const rts = widgetsUI?.getRuntimes?.();
  if (Array.isArray(rts)) {
    for (const rt of rts) {
      if (rt?.listed && Number(rt.convId) === id && !rt.ended) seen.add(Number(rt.mid));
    }
  }
  return seen.size;
}

function setWidgetCount(cid, count) {
  const id = Number(cid), n = Math.max(0, Number(count) || 0);
  groupWidgetCounts.set(id, { count: n, sess: widgetSession, acct: audioAccountGen });
  const pill = $('conv-overflow-menu')?.querySelector('[data-act="widgets"] .ctx-count');
  if (pill && S.convOverflowMenu?.convId === id) {
    pill.textContent = n > 0 ? String(n) : '';
    pill.hidden = n <= 0;
  }
}

function buildCompactWidgetTile(mid, label) {
  const pin = atriumUI?.getState?.().layout?.items?.find((x) => !x.hidden && Number(x.widget_message_id) === Number(mid));
  const LA = window.LyraAtrium;
  const fallback = () => h('span', { class: 'lw-sub-tile is-default', 'aria-hidden': 'true' }, icon('widget', 13));
  if (!pin || !LA || typeof LA.parseIconRef !== 'function') return fallback();
  const info = LA.parseIconRef(pin.icon_ref, mid, label, pin.icon_fit || null);
  if (info?.kind === 'custom' && typeof info.url === 'string') {
    const img = h('img', { src: info.url, alt: '', decoding: 'async', draggable: 'false' });
    const tile = h('span', { class: 'lw-sub-tile is-custom', 'aria-hidden': 'true' }, img);
    img.addEventListener('error', () => { tile.replaceWith(fallback()); }, { once: true });
    return tile;
  }
  const glyph = (LA.GLYPHS && LA.GLYPHS[info?.glyph]) || (LA.GLYPHS && LA.GLYPHS.spark);
  if (!glyph) return fallback();
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', '13');
  svg.setAttribute('height', '13');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2.2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of glyph) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  return h('span', { class: 'lw-sub-tile', 'data-tone': info?.tone || 'graphite', 'aria-hidden': 'true' }, svg);
}

function compactWidgetState(w) {
  const rt = widgetsUI?.getRuntime?.(w.message_id);
  if (w.ended) return { label: 'Ended', cls: 'ended' };
  if (rt && rt.minimized) return { label: 'Minimized', cls: 'min' };
  if (rt) return { label: 'Floating', cls: 'float' };
  return w.mode === 'static' ? { label: 'Static', cls: 'static' } : { label: 'Live', cls: 'live' };
}

function pointInTri(p, a, b, c) {
  const sign = (p1, p2, p3) => (p1.x - p3.x) * (p2.y - p3.y) - (p2.x - p3.x) * (p1.y - p3.y);
  const d1 = sign(p, a, b), d2 = sign(p, b, c), d3 = sign(p, c, a);
  const hasNeg = (d1 < 0) || (d2 < 0) || (d3 < 0);
  const hasPos = (d1 > 0) || (d2 > 0) || (d3 > 0);
  return !(hasNeg && hasPos);
}

function clearGroupOvTimers(st) {
  if (!st) return;
  if (st.openTimer) { clearTimeout(st.openTimer); st.openTimer = 0; }
  if (st.closeTimer) { clearTimeout(st.closeTimer); st.closeTimer = 0; }
  if (st.onMove) { document.removeEventListener('pointermove', st.onMove, true); st.onMove = null; }
}

window.cleanupGroupOverflowMenu = function () {
  const st = groupOvState;
  groupOvState = null;
  if (st) {
    if (st.subPending) { st.subPending = false; liveMenuReq++; }
    clearGroupOvTimers(st);
    if (st.abort) { try { st.abort.abort(); } catch (_e) {} st.abort = null; }
    if (st.scrim) { st.scrim.remove(); st.scrim = null; }
  }
  const menu = $('conv-overflow-menu');
  if (menu) {
    menu.classList.remove('conv-actions-menu', 'is-sheet');
    menu.style.left = '';
    menu.style.top = '';
    menu.setAttribute('aria-label', 'Chat actions');
  }
};

function bindGroupOvGlobalListeners() {
  if (groupOvBound) return;
  const menu = $('conv-overflow-menu');
  if (!menu) return;
  groupOvBound = true;
  menu.addEventListener('keydown', (ev) => {
    if (menu.hidden || !menu.classList.contains('conv-actions-menu') || menu.classList.contains('is-sheet')) return;
    const subOpen = !!(widgetsUI?.isLiveListSubmenu?.() || groupOvState?.subPending);
    if (!subOpen) return;
    if (ev.key === 'Escape' || (ev.key === 'ArrowLeft' && ev.target.closest?.('[data-act="widgets"]'))) {
      ev.preventDefault(); ev.stopPropagation();
      if (groupOvState) { clearGroupOvTimers(groupOvState); groupOvState.subPending = false; }
      liveMenuReq++;
      if (widgetsUI?.isLiveListSubmenu?.()) widgetsUI.closeLiveListMenu(false);
      menu.querySelector('[data-act="widgets"]')?.focus({ preventScroll: true });
    }
  }, true);
  menu.addEventListener('focusin', (ev) => {
    if (menu.hidden || !menu.classList.contains('conv-actions-menu') || menu.classList.contains('is-sheet')) return;
    if (!groupOvState || ev.target.closest?.('[data-act="widgets"]')) return;
    clearGroupOvTimers(groupOvState);
    if (groupOvState.subPending) { groupOvState.subPending = false; liveMenuReq++; }
    if (widgetsUI?.isLiveListSubmenu?.()) { liveMenuReq++; widgetsUI.closeLiveListMenu(false); }
  });
}

function openGroupOverflowMenu(anchor, opts) {
  const c = S.conv;
  if (!c || !B.isGroup(c) || !anchor?.getBoundingClientRect) return;
  const menu = $('conv-overflow-menu');
  if (!menu) return;
  bindGroupOvGlobalListeners();
  closeTransientMenusForZoom();
  const g = groupInfo() || { project: null, task: null };
  const kind = c.kind, thread = !!(g.task && isThread(g.task)), guest = isGuest();
  const sheet = isPhoneViewport();
  const count = knownWidgetCount(c.id);
  const idNum = thread || g.task ? g.task.id : (g.project?.id ?? c.project_id);
  const kindWord = thread ? 'Thread' : kind === 'task' ? 'Task' : 'Project';
  const headText = idNum != null ? `${convTitle(c)} · ${kindWord} #${idNum}` : `${convTitle(c)} · ${kindWord}`;

  clear(menu);
  menu.classList.add('conv-actions-menu');
  menu.classList.toggle('is-sheet', sheet);
  menu.setAttribute('aria-label', 'Chat options');
  const st = groupOvState = {
    cid: c.id, anchor, sheet, openTimer: 0, closeTimer: 0, onMove: null,
    leavePt: null, lastRowPt: null, abort: null, scrim: null, seq: 0, expanded: false, subPending: false,
    sess: widgetSession, acct: audioAccountGen,
  };
  S.convOverflowMenu = { convId: c.id, anchor, fromFace: !!opts?.fromFace, sheet };
  anchor.setAttribute('aria-expanded', 'true');
  if (anchor.classList.contains('task-badge-btn')) anchor.setAttribute('aria-controls', 'conv-overflow-menu');

  menu.append(h('div', { class: 'ctx-head', role: 'none', text: headText }));

  const mkRow = (act, icoName, label, attrs, extraKids) =>
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': act, ...attrs },
      h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon(icoName, 15)),
      h('span', { class: 'ctx-label', text: label }),
      ...(extraKids || []));

  if (!guest) {
    const editLabel = thread ? 'Edit thread…' : kind === 'task' ? 'Edit task…' : 'Edit project…';
    const editUnavailable = !g.project || (kind === 'task' && !g.task);
    menu.append(mkRow('edit', 'edit', editLabel, {
      'aria-disabled': editUnavailable ? 'true' : null,
      onclick: (ev) => {
        if (editUnavailable) { ev.preventDefault(); ev.stopPropagation(); return; }
        const a = S.convOverflowMenu?.anchor || anchor;
        const { project, task } = B.groupContext(c, S.board.projects);
        if (!project || (c.kind === 'task' && !task)) return;
        closeConvOverflowMenu(false);
        if (a?.isConnected && a.getClientRects().length) a.focus({ preventScroll: true });
        if (task) openTaskDialog(project, task); else openProjectDialog(project);
      },
    }));
    const pkUnavailable = !g.project;
    menu.append(mkRow('project-knowledge', 'book', 'Project knowledge', {
      'aria-disabled': pkUnavailable ? 'true' : null,
      onclick: (ev) => {
        if (pkUnavailable) { ev.preventDefault(); ev.stopPropagation(); return; }
        const a = S.convOverflowMenu?.anchor || anchor;
        const pid = g.project.id;
        closeConvOverflowMenu(false);
        lazyOpenProjectKnowledge(pid, a);
      },
    }));
  } else {
    const allMsgs = !B.groupMentionsOnly(c, S.view);
    menu.append(h('button', {
      type: 'button', role: 'menuitemcheckbox', 'aria-checked': String(allMsgs),
      class: 'ctx-item' + (allMsgs ? ' is-active' : ''), 'data-act': 'notifications',
      onclick: () => updateGroupSetting(c),
    }, ctxIcon('check', { active: allMsgs }), h('span', { class: 'ctx-label', text: 'Notifications' })));
  }

  const countPill = h('span', { class: 'ctx-count tnum', hidden: count <= 0, text: count > 0 ? String(count) : '' });
  const chev = h('span', { class: 'ctx-chev', 'aria-hidden': 'true', text: '▸' });
  const widgetsRow = mkRow('widgets', 'widget', 'Widgets', {
    'aria-haspopup': sheet ? null : 'menu',
    'aria-expanded': 'false',
    'aria-controls': sheet ? 'conv-ov-widgets-list' : 'lw-widgets-submenu',
    'aria-keyshortcuts': 'W',
  }, [countPill, chev]);
  menu.append(widgetsRow);

  if (sheet) {
    const inlineList = h('div', { id: 'conv-ov-widgets-list', class: 'conv-ov-inline-widgets', role: 'group', 'aria-label': 'Widgets in this chat', hidden: true });
    menu.append(inlineList);

    const loadInlineWidgets = async () => {
      if (groupOvState !== st) return;
      const seq = ++st.seq;
      if (st.abort) { try { st.abort.abort(); } catch (_e) {} }
      const ctl = new AbortController();
      st.abort = ctl;
      inlineList.setAttribute('aria-busy', 'true');
      inlineList.replaceChildren(
        h('button', { type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-loading', 'aria-disabled': 'true' },
          h('span', { class: 'lw-sub-spin', 'aria-hidden': 'true' }),
          h('span', { text: 'Loading widgets…' })));
      try {
        const res = await api('GET', `/api/v1/conversations/${c.id}/widgets?page=1&limit=5&mode=all&active=1&listed=1`, undefined, {}, { signal: ctl.signal });
        if (groupOvState !== st || seq !== st.seq || widgetSession !== st.sess || audioAccountGen !== st.acct) return;
        const list = res?.widgets || [], lives = list.filter((w) => w.mode === 'live').length;   // the live ones come first
        const total = Math.max(list.length, Number(res?.total_count) || 0);
        setWidgetCount(c.id, total);
        inlineList.removeAttribute('aria-busy');
        const kids = [];
        if (!list.length) {
          kids.push(h('div', { class: 'lw-sub-empty', role: 'menuitem', 'aria-disabled': 'true' },
            h('span', { class: 'lw-sub-empty-title', text: 'No widgets listed here yet' }),
            h('span', { class: 'lw-sub-empty-sub', text: guest || c.read_only ? 'Widgets listed in this chat will appear here.'
              : 'Live widgets are listed automatically. To list a static one, choose \u201cAdd to chat widgets\u201d in its menu.' })));
        } else {
          for (const [i, w] of list.entries()) {
            const label = String(w.display_name || w.custom_name || w.title || ('Widget #' + w.message_id)).trim();
            const wst = compactWidgetState(w);
            if (i && i === lives) kids.push(h('div', { class: 'ctx-sep', role: 'separator' }));
            kids.push(h('button', {
              type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-item', 'data-mid': String(w.message_id),
              onclick: () => {
                const a = S.convOverflowMenu?.anchor || anchor;
                closeConvOverflowMenu(false);
                if (w.ended) jumpToMessage(w.message_id, { convId: w.conversation_id || c.id });
                else floatWidgetById(w.message_id, { convId: w.conversation_id || c.id, title: label, triggerEl: a, focus: true });
              },
            }, buildCompactWidgetTile(w.message_id, label),
              h('span', { class: 'lw-sub-name', text: label }),
              h('span', { class: 'lw-sub-state is-' + wst.cls }, h('span', { text: wst.label }), h('span', { class: 'lw-sub-dot', 'aria-hidden': 'true' }))));
          }
        }
        kids.push(h('button', {
          type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-all is-sheet-all', 'data-act': 'all-widgets',
          onclick: () => {
            const a = S.convOverflowMenu?.anchor || anchor;
            closeConvOverflowMenu(false);
            openLiveWidgets(a, c.id, { triggerEl: a });
          },
        }, h('span', { text: total > 5 ? `All widgets (${total})…` : 'All widgets' })));
        inlineList.replaceChildren(...kids);
      } catch (err) {
        if (groupOvState !== st || seq !== st.seq || err?.name === 'AbortError') return;
        inlineList.removeAttribute('aria-busy');
        inlineList.replaceChildren(
          h('button', { type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-err-msg', 'aria-disabled': 'true', text: "Couldn't load widgets" }),
          h('button', {
            type: 'button', role: 'menuitem', class: 'ctx-item lw-sub-retry', 'data-act': 'retry',
            onclick: () => { loadInlineWidgets(); },
          }, h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('rotateCcw', 14)),
            h('span', { text: 'Retry loading widgets' })));
      } finally {
        if (st.abort === ctl) st.abort = null;
      }
    };

    st.reload = loadInlineWidgets;
    widgetsRow.onclick = (ev) => {
      ev.stopPropagation();
      st.expanded = !st.expanded;
      widgetsRow.setAttribute('aria-expanded', String(st.expanded));
      chev.textContent = st.expanded ? '▾' : '▸';
      inlineList.hidden = !st.expanded;
      if (st.expanded) loadInlineWidgets();
      else {
        st.seq++;
        if (st.abort) { try { st.abort.abort(); } catch (_e) {} st.abort = null; }
        inlineList.removeAttribute('aria-busy');
      }
    };

    const scrim = h('div', {
      id: 'conv-ov-scrim', class: 'conv-ov-scrim',
      onclick: (ev) => { ev.preventDefault(); ev.stopPropagation(); closeConvOverflowMenu(true); },
    });
    menu.before(scrim);
    st.scrim = scrim;
    menu.style.left = '';
    menu.style.top = '';
    menu.hidden = false;
  } else {
    const showSubmenu = (focusOnLoad) => {
      if (groupOvState !== st) return;
      clearGroupOvTimers(st);
      if (widgetsUI?.isLiveListSubmenu?.()) {
        st.subPending = false;
        if (focusOnLoad) widgetsUI.focusLiveListSubmenu?.();
        return;
      }
      st.subPending = true;
      openLiveWidgets(widgetsRow, c.id, {
        submenu: true, parentMenu: menu, parentAnchor: anchor, focusOnLoad: !!focusOnLoad,
        onCount: (n) => { if (groupOvState === st) st.subPending = false; setWidgetCount(c.id, n); },
        onReturnToParent: () => { if (widgetsRow.isConnected) widgetsRow.focus({ preventScroll: true }); },
        onCloseAll: (rf) => closeConvOverflowMenu(rf),
        onSubmenuEnter: () => {
          if (groupOvState !== st) return;
          st.subPending = false;
          if (st.closeTimer) { clearTimeout(st.closeTimer); st.closeTimer = 0; }
        },
        onSubmenuLeave: () => { if (groupOvState === st) scheduleCloseSub(); },
      });
    };

    const dismissSubmenu = () => {
      const sub = $('lw-widgets-submenu');
      const hadFocus = !!(sub && sub.contains(document.activeElement));
      if (st.subPending) { st.subPending = false; liveMenuReq++; }
      if (widgetsUI?.isLiveListSubmenu?.()) { liveMenuReq++; widgetsUI.closeLiveListMenu(false); }
      if (hadFocus && widgetsRow.isConnected && !menu.hidden) widgetsRow.focus({ preventScroll: true });
    };

    const scheduleCloseSub = () => {
      if (st.closeTimer) clearTimeout(st.closeTimer);
      st.closeTimer = setTimeout(() => {
        st.closeTimer = 0;
        if (groupOvState !== st) return;
        const sub = $('lw-widgets-submenu');
        if (sub && sub.matches(':hover')) return;
        if (widgetsRow.matches(':hover')) return;
        dismissSubmenu();
        if (st.onMove) { document.removeEventListener('pointermove', st.onMove, true); st.onMove = null; }
      }, 280);
    };

    const watchSafeTriangle = (leavePt) => {
      if (st.onMove) document.removeEventListener('pointermove', st.onMove, true);
      st.leavePt = leavePt;
      st.onMove = (me) => {
        if (groupOvState !== st) return;
        const sub = $('lw-widgets-submenu');
        if (!sub) { document.removeEventListener('pointermove', st.onMove, true); st.onMove = null; return; }
        const pt = { x: me.clientX, y: me.clientY };
        if (sub.contains(me.target) || widgetsRow.contains(me.target)) {
          if (st.closeTimer) { clearTimeout(st.closeTimer); st.closeTimer = 0; }
          return;
        }
        const sr = sub.getBoundingClientRect();
        const isLeft = sub.dataset.side === 'left';
        const c1 = { x: isLeft ? sr.right : sr.left, y: sr.top - 12 };
        const c2 = { x: isLeft ? sr.right : sr.left, y: sr.bottom + 12 };
        if (pointInTri(pt, st.leavePt, c1, c2)) {
          if (st.closeTimer) clearTimeout(st.closeTimer);
          st.closeTimer = setTimeout(() => {
            st.closeTimer = 0;
            if (groupOvState === st && !sub.matches(':hover') && !widgetsRow.matches(':hover')) {
              dismissSubmenu();
              if (st.onMove) { document.removeEventListener('pointermove', st.onMove, true); st.onMove = null; }
            }
          }, 280);
        } else if (!st.closeTimer) {
          scheduleCloseSub();
        }
      };
      document.addEventListener('pointermove', st.onMove, true);
    };

    widgetsRow.addEventListener('pointerenter', (ev) => {
      if (ev.pointerType === 'touch' || groupOvState !== st) return;
      if (st.closeTimer) { clearTimeout(st.closeTimer); st.closeTimer = 0; }
      if (st.onMove) { document.removeEventListener('pointermove', st.onMove, true); st.onMove = null; }
      if (widgetsUI?.isLiveListSubmenu?.()) return;
      if (st.openTimer) clearTimeout(st.openTimer);
      st.openTimer = setTimeout(() => { st.openTimer = 0; showSubmenu(false); }, 150);
    });
    widgetsRow.addEventListener('pointermove', (ev) => {
      if (ev.pointerType === 'touch' || groupOvState !== st) return;
      st.lastRowPt = { x: ev.clientX, y: ev.clientY };
    });
    widgetsRow.addEventListener('pointerleave', (ev) => {
      if (ev.pointerType === 'touch' || groupOvState !== st) return;
      if (st.openTimer) { clearTimeout(st.openTimer); st.openTimer = 0; }
      if (widgetsUI?.isLiveListSubmenu?.()) {
        watchSafeTriangle(st.lastRowPt || { x: ev.clientX, y: ev.clientY });
        scheduleCloseSub();
      } else if (st.subPending) {
        st.subPending = false;
        liveMenuReq++;
      }
    });
    for (const item of menu.querySelectorAll('.ctx-item')) {
      if (item === widgetsRow) continue;
      item.addEventListener('pointerenter', (ev) => {
        if (ev.pointerType === 'touch' || groupOvState !== st) return;
        const sub = $('lw-widgets-submenu');
        if (sub && st.leavePt) {
          const sr = sub.getBoundingClientRect();
          const isLeft = sub.dataset.side === 'left';
          const c1 = { x: isLeft ? sr.right : sr.left, y: sr.top - 12 };
          const c2 = { x: isLeft ? sr.right : sr.left, y: sr.bottom + 12 };
          if (pointInTri({ x: ev.clientX, y: ev.clientY }, st.leavePt, c1, c2)) return;
        }
        clearGroupOvTimers(st);
        dismissSubmenu();
      });
    }
    widgetsRow.onclick = (ev) => { ev.stopPropagation(); showSubmenu(true); };
    widgetsRow.addEventListener('keydown', (ev) => {
      if (ev.key === 'ArrowRight' || ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault(); ev.stopPropagation();
        showSubmenu(true);
      }
    });

    if (opts?.point && Number.isFinite(opts.point.x) && Number.isFinite(opts.point.y)) {
      menu.hidden = false;
      const w = menu.offsetWidth || 236, hgt = menu.offsetHeight || 120;
      menu.style.left = Math.max(8, Math.min(opts.point.x, window.innerWidth - w - 8)) + 'px';
      menu.style.top = Math.max(8, Math.min(opts.point.y, window.innerHeight - hgt - 8)) + 'px';
    } else {
      placeAnchoredMenu(menu, anchor, false, 6);
    }
  }
  const first = menu.querySelector('[role="menuitem"]:not([disabled]), [role="menuitemcheckbox"]:not([disabled])');
  if (first) first.focus({ preventScroll: true });
}
