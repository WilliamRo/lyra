'use strict';

const memberPickers = new Map();

function memberButton(label, action, attrs = {}, ...children) {
  return h('button', { type: 'button', 'aria-label': label, 'data-tip': label, onclick: action, ...attrs }, ...children);
}

function leadRadio(person, task, current, compact, action) {
  const role = task ? 'Leader' : 'PM';
  const label = current ? (task ? 'Current task leader' : 'Clear PM')
    : 'Make ' + person.display_name + (task ? ' task leader' : ' project manager');
  return memberButton(label, action, {role: 'radio', 'aria-checked': String(current), class: 'lead-radio',
    'data-control': 'lead', 'data-tip': current ? label : task ? 'Make task leader' : 'Make project manager'},
  h('span', {'aria-hidden': 'true', class: 'lead-dot'}),
  current ? role : compact ? null : 'Make ' + (task ? 'leader' : 'PM'));
}

function setMemberPicker(rootId, people, selected, lead, editing) {
  const root = clear($(rootId));
  const task = rootId === 'tf-assignees';
  const ids = selected.map(p => p.id);
  if (ids.includes(lead)) ids.unshift(...ids.splice(ids.indexOf(lead), 1));
  const picker = {ids, lead: ids.includes(lead) ? lead : null};
  memberPickers.set(rootId, picker);
  const title = root.getAttribute('aria-label');
  const summary = h('span', {class: 'picker-summary', role: 'status'});
  const strip = h('div', {class: 'member-strip', role: 'radiogroup', 'aria-label': task ? 'Task leader' : 'Project manager'});
  const grid = h('div', {class: 'member-grid', role: 'group', 'aria-label': 'Eligible members'});
  const filter = h('input', {type: 'search', placeholder: 'Filter agents', 'aria-label': 'Filter candidates', autocomplete: 'off'});
  const hint = h('p', {class: 'muted note picker-hint'});
  const byId = new Map(people.concat(selected).map(p => [p.id, p]));
  const clearBtn = memberButton('Clear selection', () => {
    ids.length = 0; picker.lead = null; paint();
    (grid.querySelector('button') || filter).focus();
  }, {class: 'quiet'}, 'Clear');
  root.append(h('div', {class: 'picker-heading'}, h('span', {text: title}), summary, clearBtn), strip, filter, grid, hint);

  function select(id) {
    if (!ids.includes(id)) ids.push(id);
    if (task && ids.length === 1 && !editing) picker.lead = id;
    filter.value = '';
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
    clear(grid);
    for (const p of candidates) {
      if (q && !(p.display_name + ' ' + p.handle).toLowerCase().includes(q)) continue;
      const a = agentById(p.id) || p;
      grid.append(memberButton('Add ' + p.display_name, () => select(p.id),
        {class: 'pick', role: 'checkbox', 'aria-checked': 'false', 'data-agent-id': p.id,
         'data-load-hot': B.agentLoad(a)?.hot ? '1' : '0'},
        avatar(a, 'xs', {status: presenceDot(a)}), h('span', {class: 'pick-name', text: p.display_name}), loadBadges(a)));
    }
    if (!grid.childElementCount) grid.append(h('p', {class: 'muted note',
      text: q ? 'No matching agents.' : task ? 'All project members are assigned.' : 'Every agent is already a member.'}));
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
  filter.oninput = paintGrid;
  filter.onkeydown = ev => {
    if (ev.key === 'Escape' && filter.value) { ev.preventDefault(); ev.stopPropagation(); filter.value = ''; paintGrid(); }
    if (ev.key === 'Enter') { ev.preventDefault(); const items = grid.querySelectorAll('button'); if (items.length === 1) items[0].click(); }
  };
  root.onkeydown = ev => {
    const chip = ev.target.closest('.member-chip');
    if (chip && ['Delete','Backspace'].includes(ev.key)) { ev.preventDefault(); remove(Number(chip.dataset.agentId)); return; }
    const controls = chip ? [...strip.querySelectorAll('.lead-radio')] : [...grid.querySelectorAll('button')];
    const index = chip ? controls.indexOf(chip.querySelector('.lead-radio')) : controls.indexOf(ev.target);
    if (index < 0) return;
    const cols = chip ? 1 : Math.max(1, getComputedStyle(grid).gridTemplateColumns.split(' ').length);
    const step = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-cols, ArrowDown:cols}[ev.key];
    if (!step) return;
    ev.preventDefault(); controls[(index + step + controls.length) % controls.length]?.focus();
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

function drawerTriggers(conv, group, face, title, subline, count) {
  const owner = S.board?.owner;
  const people = [...group.members];
  if (owner && conv.members?.some(p => p.id === owner.id)) {
    const person = {...owner,kind:'owner'};
    if (isGuest()) people.unshift(person); else people.push(person);
  }
  const names = people.map(p => p.display_name + (p.kind === 'owner' ? ' (owner)' : '')).join(', ');
  const trigger = (cls, ...children) => memberButton('Members and roles, ' + count + ': ' + names,
    ev => openMembers(conv.id, ev.currentTarget), { class:cls, 'data-tip':'Members and roles', 'data-conv-id':conv.id,
      'aria-haspopup':'dialog', 'aria-expanded':String(memberDrawer?.cid === conv.id), 'aria-controls':'members-drawer' }, ...children);
  const narrow = matchMedia('(max-width: 479px)').matches;
  const subtitle = narrow ? count + ' member' + (count === 1 ? '' : 's') + ' ›' : subline;
  const body = h('span', {class:'conv-who'}, title, subtitle ? h('span', {class:'who-sub', text:subtitle}) : null);
  const stack = h('span', {class:'avatar-stack'}, people.slice(0,4).map(p => {
    const face = avatar(p, 'sm', {label:p.display_name});
    face.dataset.tip = face.getAttribute('aria-label') || p.display_name;
    return face;
  }));
  const pill = trigger('group-stack gs-btn', stack, h('span', {class:'tnum', text:String(count)}), h('span', {'aria-hidden':'true', text:'›'}));
  return {title: narrow ? [trigger('gs-mobile', face, body)] : [face, body], pill};
}

function openMembers(cid, trigger) {
  if (!$('members-drawer').open) {
    memberDrawer = {cid, trigger, add:false, tray:null, prompt:null, guests:[], busy:false, conflict:false};
    if (!drawerContext(memberDrawer)) { memberDrawer = null; return; }
    $('members-filter').value = '';
    $('members-live').textContent = '';
    clear($('members-notice'));
    // Reconcile only within one opening. Row callbacks belong to this drawer session.
    clear($('members-body'));
    clear($('members-options'));
    $('members-drawer').classList.remove('closing');
    $('members-drawer').showModal();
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
    if (pres.status?.model) line.append(h('span', {class:'drawer-model', text:pres.status.model}));
    info.append(h('div', {class:'member-secondary'}, a.hold ? h('span', {class:'pill hold', text:'held'}) : null,
      statusPill(a), work ? h('span', {class:'member-work', 'data-tip':work, text:work}) : null));
    const revision = S.board.org_memory_revision;
    if (Number.isInteger(revision) && a.status === 'admitted') {
      const read = a.org_memory_read_revision;
      const label = read === revision ? 'Read r' + revision :
        read == null ? 'Unread (r' + revision + ')' : 'Behind (read r' + read + ' of r' + revision + ')';
      const tip = read == null ? 'No org memory confirmation yet' : 'Confirmed r' + read + ' ' + ago(a.org_memory_read_at);
      info.append(h('div', {class:'member-memory' + (read === revision ? '' : ' behind'),
                            'data-tip':tip, text:'Org memory · ' + label}));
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
  const row = h('div', {class:'drawer-row' + (current ? ' is-lead' : ''), 'data-member-id':a.id},
    h('div', {class:'drawer-row-top'}, avatar(a,'md',guest ? {label:a.display_name} : {label:a.display_name,status:presenceDot(a)}), info, controls));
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
        saveView(); renderAgents();
        document.querySelector('.agent[data-agent-id="' + a.id + '"] .agent-main')?.focus();
      }, {class:'quiet'}, 'Open in Agents')));
  }
  if (state.prompt?.id === a.id) row.append(drawerPrompt(state,ctx,a));
  return row;
}

// Keep unchanged rows and controls mounted during background snapshots. The filter lives
// outside these lists, so its caret and draft also survive presence and membership events.
function reconcileDrawerNodes(parent, nodes) {
  for (let i = 0; i < nodes.length; i++) {
    const node = nodes[i], old = parent.children[i];
    if (!old) { parent.append(node); continue; }
    if (old.isEqualNode(node)) continue;
    if (old.dataset.memberId && old.dataset.memberId === node.dataset.memberId) {
      old.className = node.className;
      reconcileDrawerNodes(old, [...node.children]);
    } else if (old.classList.contains('drawer-row-top') && node.classList.contains('drawer-row-top')) {
      reconcileDrawerNodes(old, [...node.children]);
    } else old.replaceWith(node);
  }
  while (parent.children.length > nodes.length) parent.lastElementChild.remove();
}

function renderMembers() {
  const state = memberDrawer;
  if (!state || !$('members-drawer').open) return;
  const ctx = drawerContext(state);
  if (!ctx) { $('members-drawer').close(); return; }
  const task = !!ctx.task, guest = S.role !== 'owner';
  const focus = document.activeElement;
  const body = $('members-body'), top = body.scrollTop;
  const mid = focus?.closest('[data-member-id]')?.dataset.memberId;
  const action = focus?.getAttribute('aria-label');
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
    const options = document.createDocumentFragment();
    for (const p of B.sortByLoad(available, p=>agentById(p.id) || p)) {
      if (q && !(p.display_name + ' ' + p.handle).toLowerCase().includes(q)) continue;
      const a = agentById(p.id) || p;
      options.append(memberButton('Add ' + a.display_name, () => changeDrawer('add', a.id), {class:'drawer-option',disabled:state.busy || state.conflict},
        avatar(a,'xs',{status:presenceDot(a)}),h('span',{text:a.display_name}),statusPill(a),h('span',{'aria-hidden':'true',text:'+'})));
    }
    if (!options.childElementCount) options.append(h('p',{class:'muted note',text:available.length ? 'No matching agents.' :
      task ? 'All project members are assigned.' : 'Every agent is already a member.'}));
    reconcileDrawerNodes($('members-options'), [...options.children]);
  }
  const heading = text => h('h3', {class:'drawer-section', text});
  const sections = [];
  if (lead && lead.id !== owner?.id) sections.push(heading(task ? 'Leader' : 'Project manager'), drawerPerson(state,ctx,lead));
  const others = people.filter(p=>p.id !== ctx.lead);
  const hasOwner = !!owner && (ctx.conv.members || []).some(p => p.kind === 'owner' || p.id === owner.id);
  sections.push(heading((task ? 'Assignees' : 'Members') + ' (' + (others.length + (!task && hasOwner ? 1 : 0)) + ')'));
  sections.push(...others.map(p=>drawerPerson(state,ctx,p)));
  function passive(p, name, note) {
    return h('div',{class:'drawer-row passive'}, avatar(p,'md',{label:p.display_name}),
      h('div',{class:'member-info'},h('strong',{text:name}),h('div',{class:'member-secondary',text:note})));
  }
  if (hasOwner) {
    if (task) sections.push(heading('Also in this chat'));
    sections.push(passive({...owner,kind:'owner'}, guest ? owner.display_name : 'You', guest ? 'Owner' : 'Owner, sees every chat'));
  }
  if (!guest) {
    const guests = state.guests.filter(g=>g.project_ids?.includes(ctx.project.id) || (task && g.task_ids?.includes(ctx.task.id)));
    const guestFaces = guests.map(g=>S.board.guest_faces?.find(p=>p.id === g.guest_id) ||
      {id:g.guest_id, kind:'guest', display_name:g.username});
    guestFaces.sort((a,b)=>a.display_name.localeCompare(b.display_name) || a.id-b.id);
    if (guestFaces.length) sections.push(heading('Guests with access (' + guestFaces.length + ')'),
      ...guestFaces.map(p=>passive(p,p.display_name,'Guest, managed on the Guests page')));
  }
  reconcileDrawerNodes(body, sections);
  if (mid && action && !focus.isConnected) {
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

async function changeDrawer(action, id, replacement, impact) {
  const state = memberDrawer, ctx = state && drawerContext(state);
  if (!ctx || S.role !== 'owner' || state.busy || state.conflict) return;
  state.busy = true;
  const who = (agentById(action === 'lead' && replacement ? replacement : id) || {}).display_name || 'Member';
  const version = state.prompt?.version ?? ctx.task?.version;
  clear($('members-notice')); renderMembers();
  try {
    if (ctx.task) {
      const ids = ctx.people.map(p=>p.id);
      const finalIds = action === 'remove' ? ids.filter(pid=>pid !== id) : action === 'add' ? [...new Set([...ids,id])] : ids;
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
      $('members-live').textContent = action === 'lead' ? (replacement == null ? 'The project manager was cleared.' :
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
      if (memberDrawer === state) $('members-notice').textContent = e.message;
    }
  } finally {
    state.busy = false;
    if (memberDrawer === state) renderMembers();
  }
}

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
    memberDrawer.add = !memberDrawer.add; $('members-filter').value = ''; renderMembers();
    if (memberDrawer.add) $('members-filter').focus();
  };
  $('members-filter').oninput = renderMembers;
  dialog.addEventListener('click', ev => {
    if (ev.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dismiss();
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    dialog.classList.remove('closing');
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
    const heading = ev.target.closest('.members-heading');
    if (heading && ['ArrowLeft', 'ArrowRight', 'ArrowDown'].includes(ev.key)) {
      ev.preventDefault();
      const next = ev.key === 'ArrowDown' ? dialog.querySelector('[data-control="lead"]:not(:disabled)') :
        ev.target === $('members-close') && !$('members-add').hidden ? $('members-add') : $('members-close');
      next?.focus();
      return;
    }
    const row = ev.target.closest('[data-member-id]');
    if (!row || !['Home','End','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(ev.key)) return;
    const controls = node => [...node.querySelectorAll('.member-controls button:not(:disabled)')];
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
  matchMedia('(max-width: 479px)').addEventListener('change', () => { if (S.conv) renderThreadHeader(); });
}
