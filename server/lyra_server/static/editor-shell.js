// Lyra editor-shell.js: the shell of the task and project editors: opening, the two tabs, the fields that need no picker,
// the keyboard, and the wait for projects-ui.js and members.js. Lazy since Task #478. The bundles with projects-ui.js or
// members.js list this file first, because both use its functions. app.js keeps openTaskDialog(), openProjectDialog() and
// cancelPendingEditor(). A pending open belongs to one dialog, session and navigation origin.
'use strict';

function taskLeaderId(t) {
  if (t.leader_principal_id != null) return t.leader_principal_id;
  return t.leader ? t.leader.id : null;
}

function resetEditorShell(task) {
  const prefix = task ? 'tf' : 'pf';
  const form = $(task ? 'task-form' : 'project-form');
  form.reset();
  form.querySelector('.chat-notification')?.remove();
  form._notification = form._opener = null;
  const slot = $(prefix + '-watchdog');
  slot._seq = (slot._seq || 0) + 1;
  slot._wd = null;
  clear(slot).hidden = true;
  const picker = clear($(task ? 'tf-assignees' : 'pf-members'));
  picker.inert = false;
  picker.removeAttribute('aria-busy');
  $(prefix + '-submit').disabled = true;
  $(prefix + '-error').textContent = '';
  delete $(prefix + '-error').dataset.why;
  _zapText([prefix + '-agent-count', prefix + '-agent-sr']);
  form.querySelectorAll('.tf-err').forEach((e) => e.remove());
  showEditorTab(prefix, false);
  if (task) {
    _zapVal(['tf-title', 'tf-desc', 'tf-blocked']);
    if ($('tf-kind')) $('tf-kind').value = 'task';
    if ($('tf-priority-wrap')) $('tf-priority-wrap').hidden = false;
    _zapClear(['tf-status', 'tf-priority', 'tf-conflict-fields', 'tf-convert-note']);
    _zapHide(['tf-blocked-wrap', 'tf-conflict', 'tf-convert-note']);
    _zapText(['tf-project']);
    delete $('tf-project').dataset.tip;
    setTaskDescription('');
  } else {
    _zapVal(['pf-name', 'pf-desc']);
    _zapClear(['pf-status', 'pf-avatar-face']);
    _zapHide(['pf-avatar-row']);
    $('pf-avatar').removeAttribute('aria-label');
  }
}

function setTaskDescription(value, loading = false) {
  const desc = $('tf-desc');
  desc.value = value || '';
  desc.disabled = loading;
  desc.placeholder = loading ? 'Loading description…' : '';
  if (loading) desc.setAttribute('aria-busy', 'true');
  else desc.removeAttribute('aria-busy');
}

function syncBlockedField() {
  $('tf-blocked-wrap').hidden = $('tf-kind')?.value === 'thread' || $('tf-status').value !== 'blocked';
}
$('tf-status').addEventListener('change', syncBlockedField);
$('tf-kind').addEventListener('change', () => {
  if (pendingEditor?.dialog === $('task-dialog')) syncTaskKindShell($('tf-kind').value, pendingEditor.task);
});

// Task #345: Type is a pair of toggle buttons (Enter or Space; arrows only move, so moving never converts) over the
// hidden #tf-kind both editors read. The two tabs are eager too: this shell owns the dialog while the picker loads.
$('tf-type').onclick = (ev) => {
  const b = ev.target.closest('[data-kind]');
  if (!b || $('tf-kind').value === b.dataset.kind) return;
  $('tf-kind').value = b.dataset.kind;
  $('tf-kind').dispatchEvent(new Event('change'));
};
// The task (tf) and project (pf, Task #349) editors share their two tabs, Details and Agents.
function showEditorTab(prefix, agents, focus) {
  for (const [tab, on] of [['details', !agents], ['agents', !!agents]]) {
    $(prefix + '-tab-' + tab).setAttribute('aria-selected', String(on));
    $(prefix + '-tab-' + tab).tabIndex = on ? 0 : -1;
    $(prefix + '-panel-' + tab).inert = !on;
  }
  $(prefix === 'tf' ? 'task-dialog' : 'project-dialog').scrollTop = 0;   // a tab starts at its top, never under the sticky head
  if (focus) $(prefix + (agents ? '-tab-agents' : '-tab-details')).focus();
}
const showTaskTab = (agents, focus) => showEditorTab('tf', agents, focus);
for (const prefix of ['tf', 'pf']) {
  const tabs = $(prefix + '-tab-details').parentNode, agentsOpen = () => !$(prefix + '-panel-agents').inert;
  tabs.onclick = (ev) => { const t = ev.target.closest('[role="tab"]'); if (t) showEditorTab(prefix, t.id.endsWith('agents'), true); };
  tabs.onkeydown = (ev) => {
    const k = ev.key;
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(k)) return;
    ev.preventDefault();
    showEditorTab(prefix, k === 'End' || (k !== 'Home' && !agentsOpen()), true);
  };
  // Rows reach the tabs on the selected one.
  tabs.addEventListener('focusin', (ev) => { if (ev.target.tabIndex < 0) $(prefix + (agentsOpen() ? '-tab-agents' : '-tab-details')).focus(); });
}
// A problem on a tab the reader may not be looking at: a red dot that says so. It keeps what it marks (load, title,
// convert, picker, name, members) and goes only when each is resolved (a failed load: on the next attempt).
function markEditorTab(prefix, agents, why) {
  const tab = $(prefix + (agents ? '-tab-agents' : '-tab-details'));
  const dot = tab.querySelector('.tf-err') || tab.appendChild(h('span', { class: 'tf-err' }, h('span', { class: 'sr-only', text: ', has a problem' })));
  dot.dataset.why = [...new Set((dot.dataset.why || '').split(' ').concat(why).filter(Boolean))].join(' ');
}
const markTaskTab = (agents, why) => markEditorTab('tf', agents, why);
// Where the keyboard waits while Save or the picker is replaced: the first field, or the Agents tab when it is open.
const editorHome = (prefix) => ($(prefix + '-panel-agents').inert ? $(prefix === 'tf' ? 'tf-title' : 'pf-name') : $(prefix + '-tab-agents'));
const taskEditorHome = () => editorHome('tf');
// The rows of an editor form: the head, the open tab's rows, then the rest (Task #345).
function editorRowEls(form) {
  return [...form.children].flatMap((c) => (c.classList.contains('tf-panels') ? [...c.querySelector(':scope > :not([inert])').children]
    : c.classList.contains('tf-foot') ? [...c.children] : [c]));
}

function editorPriority(value) {
  // The API also accepts priorities outside the four UI presets. Keep the exact saved value.
  const choices = PRIORITIES.some(([key]) => key === value) ? PRIORITIES : [...PRIORITIES, [value, String(value)]];
  editorOptions('tf-priority', choices, value);
}

function syncTaskKindShell(kind, t, preset) {
  const thread = kind === 'thread';
  if ($('tf-kind')) $('tf-kind').value = thread ? 'thread' : 'task';
  const noun = thread ? 'thread' : 'task';
  $('task-dialog-title').textContent = (t ? 'Edit ' : 'New ') + noun;
  $('tf-submit').textContent = (t ? 'Save ' : 'Create ') + noun;
  const rp = t && isThread(t) ? t.restore_preview : null;
  const status = thread
    ? (preset?.status || (t ? (isThread(t) ? (t.status === 'closed' ? 'closed' : 'open') : defaultThreadStatusFor(t)) : 'open'))
    : (preset?.status || (t ? (isThread(t) ? (rp?.status || 'open') : t.status) : 'open'));
  editorOptions('tf-status', thread ? THREAD_STATES : TASK_STATES, status);
  if ($('tf-priority-wrap')) $('tf-priority-wrap').hidden = thread;
  for (const b of $('tf-type').children) b.setAttribute('aria-pressed', String(b.dataset.kind === (thread ? 'thread' : 'task')));
  const prio = !thread && t ? (isThread(t) ? (rp?.priority ?? 1) : (t.priority ?? 1)) : 1;
  editorPriority(prio);
  if (!thread) {
    $('tf-blocked').value = t ? (isThread(t) ? (rp?.blocked_reason || '') : (t.blocked_reason || '')) : '';
  }
  syncBlockedField();
}

function editorOptions(id, choices, value) {
  const sel = clear($(id));
  for (const [k, label] of choices) sel.append(h('option', { value: k, selected: k === value, text: label }));
}

async function readTask(id, signal) {
  const {task} = await api('GET', `/api/v1/tasks/${id}`, undefined, {}, {signal});
  if (task?.id !== id || !('description' in task)) throw new Error('Incomplete task details.');
  return task;
}

// Move focus before replacing a Retry button or disabling Save. Respect any subsequent navigation.
function retainEditorFocus(field, ...replaced) {
  const active = document.activeElement;
  const restore = active === document.body || replaced.some(el => el.contains(active));
  if (restore) field.focus({preventScroll: true});
  return (target = field) => {
    if (document.activeElement === document.body || (restore && document.activeElement === field)) target.focus();
  };
}

function openEditor(kind, p, t, preset) {
  if (!S.board || !S.me || isGuest() || S.session === signingOut || $('main').hidden) return;
  const opening = t;
  cancelPendingEditor();
  panelSeq++;
  const task = kind === 'task', dialog = $(kind + '-dialog'), opener = document.activeElement;
  const picker = $(task ? 'tf-assignees' : 'pf-members'), submit = $(task ? 'tf-submit' : 'pf-submit');
  const session = S.session, origin = panelOrigin();
  if (task) window.resetTaskDialog?.();
  else window.resetProjectDialog?.();
  resetEditorShell(task);
  $(kind + '-form')._opener = opener;
  if (task) {
    const initialKind = preset?.kind || (isThread(t) ? 'thread' : 'task');
    $('tf-project').replaceChildren(projectAvatar(p, 'xs'), h('span', { class: 'sr-only', text: 'Project: ' }), h('b', { text: p.name }));
    $('tf-project').dataset.tip = `Project: ${p.name}`;
    $('tf-title').value = t?.title || preset?.title || '';
    setTaskDescription(t?.description, t && !('description' in t));
    syncTaskKindShell(initialKind, t, preset);
  } else {
    $('project-dialog-title').textContent = p ? 'Edit project' : 'New project';
    submit.textContent = p ? 'Save project' : 'Create project';
    $('pf-name').value = p?.name || '';
    $('pf-desc').value = p?.description || '';
    editorOptions('pf-status', PROJECT_STATES, p?.status || 'active');
    $('pf-status').disabled = !p;
  }

  async function load() {
    const request = pendingEditor = {dialog, origin, task: t, controller: new AbortController()};
    const current = () => {
      if (pendingEditor !== request) return false;
      if (dialog.open && session === S.session && session !== signingOut && origin === panelOrigin()) return true;
      cancelPendingEditor();
      return false;
    };
    const restoreFocus = dialog.open ? retainEditorFocus(editorHome(task ? 'tf' : 'pf'), picker) : null;
    picker.setAttribute('aria-busy', 'true');
    picker.textContent = task ? 'Loading assignees…' : 'Loading members…';
    $(task ? 'tf-tab-agents' : 'pf-tab-agents').querySelector('.tf-err')?.remove();
    if (!dialog.open) {
      dialog.showModal();
      // Focus once. Hydration must never steal the user's caret.
      $(task ? (preset?.status === 'blocked' ? 'tf-blocked' : 'tf-title') : 'pf-name').focus();
    }
    try {
      let detail;
      // Mutation responses include a description, but only Owner detail can distinguish
      // a direct Thread (null preview) from a converted one with saved settings.
      if (t && (!('description' in t) || (isThread(t) && !('restore_preview' in t)))) {
        if (!('description' in t)) setTaskDescription('', true);
        detail = readTask(t.id, request.controller.signal).then(full => {
          if (!current()) return;
          const openKind = isThread(opening) ? 'thread' : 'task';
          const fullKind = isThread(full) ? 'thread' : 'task';
          const wantKind = $('tf-kind')?.value || openKind;
          // Merge concurrent server changes only into fields still at the opening value.
          if ($('tf-title').value === opening.title) $('tf-title').value = full.title;
          if (!preset?.kind && fullKind !== openKind && wantKind === openKind) {
            syncTaskKindShell(fullKind, full, preset);
          } else {
            if (!preset?.status && wantKind === fullKind && $('tf-status').value === opening.status) {
              $('tf-status').value = full.status;
            }
            if (wantKind === 'task' && fullKind === 'task') {
              if ($('tf-priority').value === String(opening.priority ?? 1) && full.priority !== opening.priority) editorPriority(full.priority ?? 1);
              if ($('tf-blocked').value === (opening.blocked_reason || '')) $('tf-blocked').value = full.blocked_reason || '';
            } else if (wantKind === 'task' && fullKind === 'thread' && full.restore_preview) {
              const rp = full.restore_preview;
              if (!preset?.status && $('tf-status').value === 'open') $('tf-status').value = rp.status || 'open';
              if ($('tf-priority').value === '1') editorPriority(rp.priority ?? 1);
              if (!$('tf-blocked').value) $('tf-blocked').value = rp.blocked_reason || '';
            }
            syncBlockedField();
          }
          if ($('tf-desc').disabled || $('tf-desc').value === (opening.description || '')) setTaskDescription(full.description);
          request.task = t = full;
        });
      }
      await Promise.all([detail, MOD.lazy.load('projects-ui'), ensureMembers()]);
      if (!current()) return;
      picker.removeAttribute('aria-busy');
      if (task) {
        const openKind = isThread(opening) ? 'thread' : 'task';
        const fullKind = isThread(t) ? 'thread' : 'task';
        const openPrio = String(opening?.priority ?? 1);
        const fullPrio = String(t?.priority ?? 1);
        // Keep the opening version on overlap so PATCH surfaces the conflict, even after a retry.
        const overlap = !!(opening && t && t.version !== opening.version && (
          ($('tf-kind')?.value !== fullKind && fullKind !== openKind) ||
          ($('tf-title').value !== t.title && t.title !== opening.title) ||
          ('description' in opening && $('tf-desc').value !== (t.description || '') && t.description !== opening.description) ||
          ($('tf-status').value !== t.status && t.status !== opening.status) ||
          (fullKind === 'task' && $('tf-kind')?.value === 'task' && $('tf-priority').value !== fullPrio && fullPrio !== openPrio) ||
          (fullKind === 'task' && $('tf-kind')?.value === 'task' && $('tf-blocked').value !== (t.blocked_reason || '') && (t.blocked_reason || '') !== (opening.blocked_reason || ''))
        ));
        const expectedVersion = overlap ? opening.version : (t ? t.version : null);
        editTask(p, t, opener, expectedVersion);
      } else editProject(p, opener);
      pendingEditor = null;
      restoreFocus?.();
    } catch (err) {
      if (!current()) return;
      request.controller.abort();
      if (err.status === 404) {
        cancelPendingEditor();
        toast('This task no longer exists.', 'bad');
        return;
      }
      submit.disabled = true;
      picker.removeAttribute('aria-busy');
      if (task && $('tf-desc').disabled) {
        $('tf-desc').removeAttribute('aria-busy');
        $('tf-desc').placeholder = 'Description unavailable.';
      }
      renderLazyError(picker, () => { if (current()) load(); }, err);
      markEditorTab(task ? 'tf' : 'pf', true, 'load');
      restoreFocus?.(picker.querySelector('button'));
    }
  }
  return load();
}

// The same arrow and textarea rules apply before and after the picker bundle takes over.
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

function loadingEditorRows(form) {
  const rows = [];
  for (const child of editorRowEls(form)) {
    const items = [...child.querySelectorAll('input, textarea, select, button')].filter(el =>
      !el.matches(':disabled, [aria-hidden="true"]') && !el.closest('[hidden], [inert]') && el.getClientRects().length);
    if (items.length) rows.push({ kind: 'row', items });
  }
  return rows;
}

function routeEditorKey(ev, formRows = loadingEditorRows, focusRow = row => row.items[0].focus()) {
  if (ev.isComposing || ev.keyCode === 229) return;
  const form = ev.currentTarget.querySelector('form');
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
    if (entry.kind !== 'row' || entry.items.length < 2 || ev.target.tagName === 'TEXTAREA') return;
    // A text field keeps its caret keys; at its edge (Name next to Status, Task #349) the arrow moves on.
    const t = ev.target, end = ev.key === 'ArrowRight' ? t.value?.length : 0;
    if (t.tagName === 'INPUT' && !(t.selectionStart === t.selectionEnd && t.selectionStart === end)) return;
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
}

for (const dialog of [$('project-dialog'), $('task-dialog')]) {
  dialog.addEventListener('keydown', ev => {
    if (!dialog.dataset.formRouted) routeEditorKey(ev);
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    if (pendingEditor?.dialog === dialog) cancelPendingEditor();
    const form = dialog.querySelector('form');
    const key = form._opener?.dataset.focus;
    form._opener = form._notification = null;
    form.querySelector('.chat-notification')?.remove();
    // A live repaint can replace the opener even while members.js is still loading.
    if (key && (document.activeElement === document.body || dialog.contains(document.activeElement))) {
      let opener = document.querySelector('[data-focus="' + CSS.escape(key) + '"]');
      if ((!opener || !opener.getClientRects().length) && /^(chat-edit-|conv-overflow|conv-face-)/.test(key)) {
        opener = visHdrBtn('.chat-edit, .conv-overflow-btn, .conv-face-btn, .task-badge-btn, .conv-search-btn');
      }
      if (opener && !opener.closest('[hidden], [inert]') && opener.getClientRects().length)
        opener.focus({preventScroll:true});
    }
  });
  // Even programmatic submission during a cold load must not navigate or reuse an old picker.
  dialog.addEventListener('submit', ev => {
    if (!dialog.open || pendingEditor?.dialog === dialog) {
      ev.preventDefault();
      ev.stopPropagation();
    }
  }, true);
}
