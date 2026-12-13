'use strict';

const memberPickers = new Map();

function memberButton(label, action, attrs = {}, ...children) {
  return h('button', { type: 'button', 'aria-label': label, 'data-tip': label, onclick: action, ...attrs }, ...children);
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
  const phoneStatus = mqPhone.matches && !isGuest() && group.task ? stateLabel(TASK_STATES, group.task.status) : '';
  const trigger = (cls, ...children) => memberButton('Members and roles, ' + count + ': ' + names + (phoneStatus ? ', ' + phoneStatus : ''),
    showMembers, { class:cls, 'data-tip':'Members and roles', 'data-conv-id':conv.id,
      'aria-haspopup':'dialog', 'aria-expanded':String(memberDrawer?.cid === conv.id), 'aria-controls':'members-drawer' }, ...children);
  const subtitle = mqPhone.matches ? subtitles.phone : subtitles.desktop;
  const dot = phoneStatus ? h('span', {class:'hdr-status-dot', 'data-status':taskStatusCls(group.task.status)},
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
    } else if (old.matches('.task-badge-btn') && node.matches('.task-badge-btn') && old.dataset.taskId === node.dataset.taskId) {
      old.setAttribute('aria-label', node.getAttribute('aria-label') || '');
      old.setAttribute('aria-expanded', node.getAttribute('aria-expanded') || 'false');
      old.dataset.tip = node.dataset.tip || '';
      reconcileMemberNodes(old, [...node.children]);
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

function renderMembers() {
  const state = memberDrawer;
  if (!state || !$('members-drawer').open) return;
  const ctx = drawerContext(state);
  if (!ctx) { $('members-drawer').close(); return; }
  const task = !!ctx.task, guest = S.role !== 'owner';
  const focus = document.activeElement;
  const body = $('members-body'), top = body.scrollTop;
  if (mqPhone.matches) {
    const band = $('members-settings');
    if (state.settingsCid !== ctx.conv.id) {
      clearMemberSettings();
      state.settingsCid = ctx.conv.id;
    }
    const controls = chatSettings(ctx.conv, ctx, band.firstElementChild, {full:true});
    if (!controls.parentElement) band.append(controls);
    band.hidden = false;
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
    if (behind) sections.push(h('button', {type:'button', class:'drawer-memory-summary', onclick:() => (typeof lazyOpenOrgMemory === 'function' ? lazyOpenOrgMemory() : openOrgMemory())},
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
      h('button', { type: 'button', class: 'quiet', onclick: () => {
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

function textareaAtEdge(ta, dir) {
  if (ta.selectionStart !== ta.selectionEnd) return false;
  const pos = ta.selectionStart, val = ta.value;
  if (!val) return true;
  if (dir < 0 && pos === 0) return true;
  if (dir < 0 && val.lastIndexOf('\n', pos - 1) !== -1) return false;
  if (dir > 0 && pos === val.length) return true;
  if (dir > 0 && val.indexOf('\n', pos) !== -1) return false;
  const cs = getComputedStyle(ta);
  const mirror = document.createElement('div');
  const mark = () => h('span', { text: '\u200b' });
  const first = mark(), caret = mark(), last = mark();
  const s = mirror.style;
  s.position = 'fixed'; s.left = '-9999px'; s.top = '0'; s.visibility = 'hidden';
  s.boxSizing = 'content-box';
  s.width = Math.max(1, ta.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)) + 'px';
  s.font = cs.font; s.letterSpacing = cs.letterSpacing; s.wordSpacing = cs.wordSpacing;
  s.lineHeight = cs.lineHeight; s.tabSize = cs.tabSize;
  s.whiteSpace = 'pre-wrap'; s.overflowWrap = 'break-word'; s.wordBreak = cs.wordBreak;
  mirror.append(first, val.slice(0, pos), caret, val.slice(pos), last);
  document.body.append(mirror);
  try {
    const targetTop = caret.getBoundingClientRect().top;
    const edgeTop = (dir < 0 ? first : last).getBoundingClientRect().top;
    return Math.abs(targetTop - edgeTop) < 2;
  } finally {
    mirror.remove();
  }
}

// Task #100: shared keyboard route for .form-sheet dialogs (Up/Down step fields, Left/Right step rows,
// Ctrl/Cmd+Enter submits; Tab stays suppressed globally per owner rule).
function formRoute(dialog) {
  if (!dialog) return;
  const visible = el => !!el && !el.disabled && !el.hidden && !el.closest('[hidden]') && el.getClientRects().length > 0;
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
    for (const child of form.children) {
      if (!visible(child)) continue;
      if (child.matches('.member-picker')) {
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
      const gridButtons = grid ? [...grid.querySelectorAll('button:not(:disabled)')] : [];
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
  dialog.addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.keyCode === 229) return;
    const form = dialog.querySelector('form');
    if (!form) return;
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.key === 'Enter') {
      ev.preventDefault();
      const submit = form.querySelector('[type="submit"]');
      if (!submit || !submit.disabled) form.requestSubmit();
      return;
    }
    if (ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(ev.key)) return;
    if (ev.target.closest?.('[role="listbox"], [role="menu"]')) return;
    const rows = formRows(form);
    const rowIndex = rows.findIndex(r => r.items ? r.items.includes(ev.target)
      : r.el ? r.el.contains(ev.target) : r.root.contains(ev.target));
    if (rowIndex < 0) return;
    const entry = rows[rowIndex];
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      if (entry.kind !== 'row' || entry.items.length < 2 || ['INPUT', 'TEXTAREA'].includes(ev.target.tagName)) return;
      const col = entry.items.indexOf(ev.target);
      if (col < 0) return;
      ev.preventDefault();
      entry.items[col + (ev.key === 'ArrowRight' ? 1 : -1)]?.focus();
      return;
    }
    const dir = ev.key === 'ArrowDown' ? 1 : -1;
    if (ev.target.tagName === 'TEXTAREA' && !textareaAtEdge(ev.target, dir)) return;
    ev.preventDefault();
    if (rows[rowIndex + dir]) focusRow(rows[rowIndex + dir], dir);
  });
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
  const fields = task ? ['title','desc','priority','blocked'] : ['name','desc'];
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

for (const id of ['project-form', 'task-form']) {
  const form = $(id), dialog = form.closest('dialog');
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    const key = form._opener?.dataset.focus;
    form._opener = form._notification = null;
    form.querySelector('.chat-notification')?.remove();
    // A preference repaint can replace the Projects opener before native focus restoration.
    if (key && (document.activeElement === document.body || dialog.contains(document.activeElement)))
      document.querySelector('[data-focus="' + CSS.escape(key) + '"]')?.focus({preventScroll:true});
  });
}
