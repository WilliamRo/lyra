'use strict';

// Mirrors the create_task gate. Browser account roles and board principal roles are distinct.
function canRouteTask(project) {
  if (!project || !S.me || S.me.role === 'guest' || S.role === 'guest') return false;
  const id = S.me.principal_id;
  if (S.me.role === 'admin' || (id != null && S.board?.owner?.id === id)) return true;
  const actor = agentById(id);
  return actor?.status === 'admitted' &&
    (['senator', 'consul'].includes(actor.role) || project.pm_principal_id === id);
}

function taskLoadCues(person) {
  const settings = S.board.settings || {};
  const tasks = person.active_tasks || 0, waiting = person.waiting || 0;
  const activeCap = settings.wip_soft_active_tasks ?? 2, waitCap = settings.wip_soft_waiting ?? 3;
  const cues = [];
  if (tasks >= activeCap || waiting >= waitCap) {
    cues.push({label:'Overloaded', reason:tasks + ' active task' + (tasks === 1 ? '' : 's') + ', ' + waiting + ' waiting',
      tip:tasks + ' active tasks (soft cap ' + activeCap + '), ' + waiting + ' waiting (soft cap ' + waitCap + ')'});
  }
  const poolId = person.pool_id ?? person.pool?.id;
  const pool = S.board.pools?.find(p => p.id === poolId);
  if (!pool || pool.pool_kind === 'local' || pool.stale !== false) return cues;
  const metrics = (pool.usage?.metrics || []).filter(m => !m.stale);
  const peak = Math.max(...metrics.map(m => Number.isFinite(m.used_pct) ? m.used_pct :
    Number.isFinite(m.remaining_pct) ? 100 - m.remaining_pct : -Infinity));
  if (peak >= (settings.quota_spill_pct ?? 85)) {
    const hot = peak >= (settings.quota_hard_pct ?? 95), pct = Number(peak.toFixed(2)) + '%';
    cues.push({label:'Quota ' + pct, hot, reason:'pool at ' + pct + ' quota',
      tip:'Pool quota ' + pct + ' used' + (hot ? '; gets no new work' : '')});
  }
  return cues;
}

function segment(label, cls, options, selected, onSelect) {
  const group = h('div', {class:'seg ' + cls + ' ctl-seg', role:'radiogroup', 'aria-label':label});
  function choose(value) {
    for (const b of group.children) {
      const active = b.value === value;
      b.setAttribute('aria-checked', String(active));
      b.tabIndex = active ? 0 : -1;
    }
    onSelect(value);
  }
  for (const [value, name] of options) {
    group.append(h('button', {type:'button', role:'radio', value, 'aria-checked':String(value === selected),
      class:'seg-btn', tabindex:value === selected ? '0' : '-1', text:name, onclick:() => choose(value)}));
  }
  group.onkeydown = ev => {
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
    if (!['ArrowLeft', 'ArrowRight'].includes(ev.key)) return;
    ev.preventDefault(); ev.stopPropagation();
    const buttons = [...group.children], i = buttons.indexOf(ev.target);
    if (i < 0) return;
    const next = buttons[(i + (ev.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length];
    next.focus(); next.click();
  };
  return group;
}

const intakeReasons = {hold:'held', offline:'offline', detached:'detached', stalled:'stalled',
  needs_input:'waiting for input', quota_exhausted:'out of quota', stale:'not reporting', unknown:'not reporting'};
let taskAssignment = null;

function stopTaskAssignment() {
  if (taskAssignment) clearTimeout(taskAssignment.timer);
  taskAssignment = null;
}

// A Thread needs an explicit roster. Reuse the manual picker when changing type,
// including its selection, and detach any in-flight intake preview.
$('tf-kind')?.addEventListener('change', refreshTaskAssignment);

function mountTaskAssignment(project) {
  if ($('tf-kind')?.value === 'thread' || !canRouteTask(project)) return;
  const root = $('tf-assignees');
  const manual = h('div', {class:'assign-manual'}, [...root.children]);
  const from = h('select', {id:'tf-auto-from', 'aria-label':'From'});
  const preview = h('div', {class:'auto-preview', role:'status', 'aria-live':'polite'});
  const s = taskAssignment = {pid:project.id, manual, from, preview, count:1, auto:false, ready:false, generation:0};
  const counts = segment('How many','auto-count',[['1','1'],['2','2'],['3','3']],'1', value => {
    s.count = Number(value); queueIntake(s, true);
  });
  const panel = h('div', {class:'auto-panel', hidden:true},
    h('div', {class:'auto-controls'}, h('div', {}, h('label', {for:'tf-auto-from', text:'From'}), from),
      h('div', {}, h('span', {text:'How many'}), counts)), preview);
  const modes = segment('How to assign','assign-mode',[['manual','Choose members'],['auto','Auto-assign']],'manual', value => {
    s.auto = value === 'auto';
    manual.hidden = s.auto; panel.hidden = !s.auto;
    $('tf-error').textContent = '';
    if (s.auto) { syncIntakeFilters(s, projectById(s.pid)); queueIntake(s, true); }
    else {
      clearTimeout(s.timer); s.generation++; s.ready = false;
      const picker = memberPickers.get('tf-assignees');
      $('tf-submit').disabled = !picker.ids.includes(picker.lead);
    }
  });
  Object.assign(s, {panel, modes});
  root.replaceChildren(modes, manual, panel);
  from.addEventListener('change', () => queueIntake(s, true));
}

function syncIntakeFilters(s, project) {
  const ids = new Set((project?.members || []).map(member => {
    const person = agentById(member.id) || member;
    return person.pool_id ?? person.pool?.id;
  }));
  const pools = (S.board.pools || []).filter(pool => ids.has(pool.id));
  const providers = [...new Set(pools.map(p => p.provider).filter(Boolean))].sort();
  const options = [['','Any pool'], ...pools.map(p => ['pool_id:' + p.id, typeof poolDisplayName === 'function' ? poolDisplayName(p) : p.label]),
    ...providers.map(p => ['provider:' + p,'Any ' + providerName(p) + ' pool'])];
  const key = JSON.stringify(options);
  if (s.options === key) return false;
  const old = s.from.value;
  s.from.replaceChildren(...options.map(([value,name]) => h('option', {value, text:name})));
  s.from.value = options.some(([value]) => value === old) ? old : '';
  s.options = key;
  return old !== s.from.value;
}

function activeRoutingTask(ctx) {
  return !!ctx.task && !isThread(ctx.task) && !['done','cancelled'].includes(ctx.task.status) && canRouteTask(ctx.project);
}

function clearReassignment(state) {
  state.routing = null;
  const strip = $('members-notice').querySelector('.reassign-strip');
  if (strip?.contains(document.activeElement)) $('members-close').focus({preventScroll:true});
  strip?.remove();
}

function cancelReassignment(state) {
  const route = state.routing;
  if (!route) return;
  route.confirm = null; route.viewKey = null;
  renderMembers();
  $('members-notice').querySelector('.reassign-strip button')?.focus();
}

function paintReassignment(state, ctx, route, lead, cues) {
  const peer = route.peer;
  const notice = $('members-notice');
  if (!peer) {
    route.confirm = null; route.viewKey = null;
    const strip = notice.querySelector('.reassign-strip');
    if (strip?.contains(document.activeElement)) $('members-close').focus({preventScroll:true});
    strip?.remove(); return;
  }
  const reason = cues.map(c => c.reason).join('; ');
  const tasks = peer.active_tasks || 0;
  const peerState = peer.effective_status.replace(/_/g, ' ') + ', ' + (tasks ? tasks + (tasks === 1 ? ' task' : ' tasks') : 'no other tasks');
  const peerName = agentById(peer.id)?.display_name || peer.display_name, leadName = lead.display_name;
  const key = JSON.stringify([lead.id, leadName, peer.id, peerName, !!route.confirm,
    route.confirm ? null : [reason,peerState]]);
  if (key === route.viewKey) return;
  route.viewKey = key;
  const prev = notice.querySelector('.reassign-strip');
  const strip = h('div', {class:'reassign-strip' + (route.confirm ? ' is-confirm' : '')});
  if (route.confirm) {
    const plan = route.confirm;
    plan.leadName = leadName; plan.peerName = peerName;
    const wasConfirm = !!prev?.classList.contains('is-confirm');
    const focusTarget = !wasConfirm ? 'submit' :
      document.activeElement?.matches('.reassign-strip .keep input') ? 'keep' :
      document.activeElement?.matches('.reassign-strip .ghost') ? 'cancel' :
      document.activeElement?.matches('.reassign-strip .primary') ? 'submit' : null;
    const keep = h('input', {type:'checkbox', checked:!!plan.keep, onchange:() => { plan.keep = keep.checked; }});
    keep.checked = !!plan.keep;
    const cancel = memberButton('Cancel', () => cancelReassignment(state), {class:'ghost'}, 'Cancel');
    const submit = memberButton('Reassign', () => changeDrawer('reassign',lead.id,peer.id,null,plan), {class:'primary'}, 'Reassign');
    strip.append(h('p', {}, h('strong', {text:peerName + ' takes over as leader.'}), ' ' + leadName + ' leaves this task.'),
      h('label', {class:'keep'}, keep,'Keep ' + leadName + ' assigned'),
      h('div', {class:'reassign-actions'}, cancel, submit));
    notice.replaceChildren(strip);
    ({keep, cancel, submit}[focusTarget])?.focus({preventScroll:true});
  } else {
    const button = memberButton('Reassign the lead to ' + peerName, () => {
      const latest = drawerContext(state);
      if (!latest || state !== memberDrawer || state.routing !== route || !activeRoutingTask(latest) ||
          latest.lead !== lead.id || route.peer?.id !== peer.id) return;
      route.confirm = {taskId:latest.task.id, version:latest.task.version, ids:latest.people.map(p => p.id),
        leadName, peerName, keep:false};
      paintReassignment(state, latest, route, lead, cues);
    }, {class:'ghost'}, 'Reassign to ' + peerName);
    const restore = notice.contains(document.activeElement);
    strip.append(h('p', {}, h('strong', {text:leadName + ' is overloaded:'}), ' ' + reason + '. ' + peerName + ' is ' + peerState + '.'),button);
    notice.replaceChildren(strip);
    if (restore) button.focus({preventScroll:true});
  }
}

function refreshReassignment(state, ctx) {
  const notice = $('members-notice');
  // Errors and version conflicts own this slot until their existing recovery action clears it.
  if (!activeRoutingTask(ctx) || state.busy || state.conflict ||
      (notice.hasChildNodes() && !notice.querySelector('.reassign-strip'))) { clearReassignment(state); return; }
  const lead = agentById(ctx.lead);
  const cues = lead ? taskLoadCues(lead) : [];
  if (!cues.length) { clearReassignment(state); return; }
  let route = state.routing;
  if (!route || route.taskId !== ctx.task.id || route.leadId !== ctx.lead) {
    clearReassignment(state);
    route = state.routing = {taskId:ctx.task.id, leadId:ctx.lead};
  }
  if (route.peer) {
    const member = agentById(route.peer.id);
    if (!member || !ctx.project.members.some(p => p.id === member.id) || member.hold || !member.presence?.online ||
        !['idle','working'].includes(member.presence.effective_status) || taskLoadCues(member).length) route.peer = null;
  }
  paintReassignment(state, ctx, route, lead, cues);
  if (route.snapshot === S.board) return;
  const snapshot = route.snapshot = S.board;
  const current = () => state === memberDrawer && state.routing === route && route.snapshot === snapshot &&
    $('members-drawer').open && !state.conflict && !state.busy;
  api('GET','/api/v1/tasks/' + ctx.task.id + '/reassign-candidates?exclude_current=1').then(({candidates}) => {
    if (!current()) return;
    const peer = candidates.find(c => c.eligible && c.id !== ctx.lead && !taskLoadCues(c).length);
    if (route.peer?.id !== peer?.id) route.confirm = null;
    route.peer = peer;
    paintReassignment(state, ctx, route, lead, cues);
  }).catch(error => {
    if (!current()) return;
    clearReassignment(state);
    notice.replaceChildren(document.createTextNode(error.message + ' '), memberButton('Retry suggestion', () => {
      clear(notice); renderMembers();
    }, {class:'quiet'}, 'Retry'));
  });
}

function intakeFilter(s) {
  const value = s.from.value;
  if (!value) return {};
  if (value.startsWith('pool_id:')) return {pool_id:Number(value.slice(8))};
  return {provider:value.slice(9)};
}

function refreshTaskAssignment() {
  if (!$('task-dialog').open || pendingEditor || typeof taskProject === 'undefined' || !taskProject || editingTask) return;
  const project = projectById(taskProject?.id);
  const s = taskAssignment;
  if (!s) { mountTaskAssignment(project); return; }
  if ($('tf-kind')?.value === 'thread' || !canRouteTask(project)) {
    clearTimeout(s.timer);
    $('tf-assignees').replaceChildren(...s.manual.children);
    const picker = memberPickers.get('tf-assignees');
    $('tf-submit').disabled = !picker.ids.includes(picker.lead);
    stopTaskAssignment(); return;
  }
  if (s.auto) queueIntake(s, syncIntakeFilters(s, project));
}

function showIntakeEmpty(s, matched, reasons) {
  const counts = new Map();
  for (const [reason, n] of Object.entries(reasons || {})) {
    const word = intakeReasons[reason] || 'not available';
    counts.set(word, (counts.get(word) || 0) + n);
  }
  const details = matched ? 'Project members here: ' + [...counts].map(([word,n]) => n + ' ' + word).join(', ') + '.' :
    'No project member is in this pool.';
  const refocus = s.preview.contains(document.activeElement);
  s.ready = false; $('tf-submit').disabled = true;
  s.preview.replaceChildren(h('div', {class:'auto-empty'}, h('strong', {text:'No one can take this task right now'}),
    h('p', {text:details}), h('button', {type:'button', class:'ghost ctl-face', text:'Choose members instead', onclick:() => {
      const b = s.modes.querySelector('[value="manual"]'); b.click(); b.focus();
    }})));
  if (refocus) s.preview.querySelector('button').focus({preventScroll:true});
}

function queueIntake(s, reset) {
  // Coalesce board snapshots without starving a slow read. A filter/mode change supersedes it.
  if (!reset && s.timer) return;
  if (!reset && s.reading === s.generation) { s.refreshAgain = true; return; }
  clearTimeout(s.timer);
  s.refreshAgain = false;
  const generation = ++s.generation;
  if (reset) {
    s.ready = false; $('tf-submit').disabled = true;
    s.preview.textContent = 'Checking availability…';
  }
  const current = () => s === taskAssignment && s.auto && s.generation === generation &&
    $('task-dialog').open && canRouteTask(projectById(s.pid));
  s.timer = setTimeout(async () => {
    s.timer = null;
    if (!current()) return;
    s.reading = generation;
    const query = new URLSearchParams(intakeFilter(s)).toString();
    try {
      const {candidates} = await api('GET','/api/v1/projects/' + s.pid + '/intake-candidates' + (query ? '?' + query : ''));
      if (!current()) return;
      const chosen = candidates.filter(c => c.eligible).slice(0, s.count);
      if (!chosen.length) {
        const reasons = {};
        for (const c of candidates) reasons[c.reason] = (reasons[c.reason] || 0) + 1;
        showIntakeEmpty(s, candidates.length, reasons); return;
      }
      const rows = chosen.map((c, i) => {
        const person = {...agentById(c.id), ...c, online:true};
        return h('div', {class:'auto-row'}, avatar(person,'xs',{status:presenceDot(person)}),
          h('span', {class:'auto-name'}, h('strong', {text:c.display_name}), h('small', {text:'@' + c.handle})),
          h('span', {class:'auto-tail'}, loadBadges(person), i ? null : h('span', {class:'pill info', text:'Leader'})));
      });
      const busy = chosen.every(c => taskLoadCues(c).length > 0);
      const refocus = s.preview.contains(document.activeElement);
      s.preview.replaceChildren(h('div', {class:'auto-preview-head'}, h('strong', {text:'Will assign'}),
        h('small', {text:'least loaded first'})), ...rows,
        ...(chosen.length < s.count ? [h('p', {class:'auto-note', text:'Only ' + chosen.length + ' of ' + s.count + ' can take it now.'})] : []),
        h('p', {class:'auto-note', text:busy ? 'Everyone who can take it is busy; this is the lightest load. Picked when you create the task.' :
          'Picked when you create the task, from the load at that moment.'}));
      if (refocus) s.panel.querySelector('.auto-count [aria-checked="true"]').focus();
      s.ready = true; $('tf-submit').disabled = false;
    } catch (error) {
      if (current()) { s.ready = false; $('tf-submit').disabled = true; s.preview.textContent = error.message; }
    } finally {
      if (s.reading === generation) s.reading = null;
      if (current() && s.refreshAgain) queueIntake(s, false);
    }
  }, 400);
}
