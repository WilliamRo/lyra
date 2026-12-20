'use strict';

// The board only resolves citations while viewing an owner transcript or the org drawer.
// Its index includes active notes and proposals across org, project, and role charter notebooks.
const memoryCitations = { index: null, org: [], charter: [], request: null, error: false, retryAfter: 0, jump: null };
let orgDialogNb = null;
let projectDialogNb = null;
let projectDialogId = null;
let projectDialogTrigger = null;
let projectDialogTab = 'memory';
let projectDialogSuppressFocus = false;
let projectKnowledgeSeq = 0;

const projectMemory = { cache: new Map(), panel: null, request: null, sequence: 0 };

function cancelMemoryRequest() {
  if (projectMemory.request) projectMemory.request.abort();
  projectMemory.request = null;
  projectMemory.sequence++;
}

function clearProjectMemory() {
  cancelMemoryRequest();
  projectMemory.cache.clear();
  if (typeof clearRefTipMemoryCache === 'function') clearRefTipMemoryCache();
  S.memoryCollapsed.clear();
  projectMemory.panel = null;
}

function setMemoryOpen(panel) {
  const collapsed = S.memoryCollapsed.get(panel.id);
  const open = collapsed == null ? mqDesktop.matches && panel.hasRows : !collapsed;
  panel.nb.setCollapsed(!open);
}

function paintMemory(panel) {
  const item = projectMemory.cache.get(panel.id);
  const data = item?.data || null;
  const entries = data?.entries || [];
  const vid = S.me?.principal_id;
  panel.hasRows = entries.some(
    e => e.status === 'active' || (e.status === 'proposed' && (data?.can_curate || e.author?.id === vid)));
  panel.nb.setData(data, { error: !!item?.error, loading: !!projectMemory.request });
  setMemoryOpen(panel);
  if (typeof finishMemoryJump === 'function') finishMemoryJump(panel);
}

function projectMemorySection(p) {
  let panel = projectMemory.panel;
  if (panel?.id !== p.id) {
    cancelMemoryRequest();
    const mount = h('div');
    const nb = window.LyraMemoryNotebook.mountNotebook(mount, {
      ...nbSharedAdapters(),
      scope: 'project',
      scopeId: p.id,
      title: 'Knowledge',
      mode: 'read',
      collapsible: true,
      collapsed: true,
      bodyId: 'project-memory-' + p.id,
      emptyText: 'No notes yet.',
      loadingText: 'Loading project memory\u2026',
      projectPmName: p.pm ? p.pm.display_name : '',
      onToggle: (collapsed) => { S.memoryCollapsed.set(p.id, collapsed); },
      onRetry: () => { if (!projectMemory.request) invalidateProjectMemory(p.id); },
    });
    panel = {
      id: p.id, nb, section: nb.el, toggle: nb.toggle, count: nb.count, usage: nb.usage,
      status: nb.status, statusText: nb.statusText, retry: nb.retry,
      list: nb.list, empty: nb.empty, hint: nb.hint, body: nb.body, hasRows: false,
    };
    projectMemory.panel = panel;
    paintMemory(panel);
  } else {
    panel.nb.updateOptions({
      projectPmName: p.pm ? p.pm.display_name : '',
      editorHint: window.LyraMemoryNotebook.editorHintText('project', null, p.pm ? p.pm.display_name : ''),
    });
  }
  return panel.section;
}

function invalidateProjectMemory(id) {
  if (typeof clearRefTipMemoryCache === 'function') clearRefTipMemoryCache(id);
  for (const [pid, item] of projectMemory.cache) {
    if (id == null || id === pid) item.dirty = true;
  }
  if (id == null || id === projectMemory.panel?.id) {
    cancelMemoryRequest();
    syncProjectMemory();
  }
  refreshOpenProjectKnowledge(id);
}

async function syncProjectMemory() {
  const pending = memoryCitations.jump;
  if (pending && (currentTab() !== 'projects' || activeProject()?.id !== pending.project ||
      (!mqWide.matches && S.view.projectView !== 'detail'))) memoryCitations.jump = null;
  const panel = projectMemory.panel;
  if (!panel?.section.isConnected || S.role !== 'owner' || currentTab() !== 'projects' ||
      activeProject()?.id !== panel.id || (!mqWide.matches && S.view.projectView !== 'detail')) {
    if (projectMemory.request) cancelMemoryRequest();
    return;
  }
  setMemoryOpen(panel);
  let item = projectMemory.cache.get(panel.id);
  if (!item) {
    item = { data: null, dirty: true, error: false };
    projectMemory.cache.set(panel.id, item);
  }
  if (!item.dirty || projectMemory.request) return;
  const controller = new AbortController();
  const sequence = ++projectMemory.sequence;
  projectMemory.request = controller;
  if (!item.data || item.error) paintMemory(panel);
  try {
    const data = await api('GET', '/api/v1/memory?scope=project&id=' + panel.id, undefined, {}, { signal: controller.signal });
    if (sequence !== projectMemory.sequence) return;
    item.data = data;
    item.error = false;
  } catch (e) {
    if (sequence !== projectMemory.sequence || e.name === 'AbortError') return;
    item.error = true;
  } finally {
    if (sequence === projectMemory.sequence) projectMemory.request = null;
  }
  item.dirty = false;
  paintMemory(panel);
}

function nbSharedAdapters() {
  return {
    api: (method, path, body, opts) => api(method, path, body, {}, opts || {}),
    copyText,
    toast,
    viewerId: () => viewer().id,
    viewerIsOwner: () => S.role === 'owner',
    lookupPerson: (pid) => (S.board?.owner?.id === pid ? { ...S.board.owner, kind: 'owner' } : agentById(pid)),
    avatar: (person, size, opts) => avatar(person, size, opts),
    meter: (label, used, amount, opts) => meter(label, used, amount, opts),
    agoNode: (ts, prefix) => agoNode(ts, prefix),
    fullTime: (ts) => fullTime(ts),
    renderMarkdown: (text) => renderBody(text),
  };
}

function resetMemoryCitations() {
  memoryCitations.request?.abort();
  memoryCitations.request = null;
  memoryCitations.index = null;
  memoryCitations.org = [];
  memoryCitations.charter = [];
  memoryCitations.error = false;
  memoryCitations.jump = null;
  if (typeof clearRefTipMemoryCache === 'function') clearRefTipMemoryCache();
  closeMemoryMenu();
  const dialog = $('org-memory-dialog');
  if (dialog?.open) dialog.close();
  if (orgDialogNb) {
    orgDialogNb.destroy();
    orgDialogNb = null;
  }
  const pdlg = $('project-memory-dialog');
  projectKnowledgeSeq++;
  projectDialogTrigger = null;
  if (pdlg) {
    delete pdlg.dataset.projectId;
    const pHead = $('project-memory-heading');
    if (pHead) pHead.textContent = 'Project knowledge';
    if (pdlg.open) {
      projectDialogSuppressFocus = true;
      pdlg.close();
    }
    const pToasts = pdlg.querySelector('.toasts');
    if (pToasts) clear(pToasts);
  }
  if (projectDialogNb) {
    projectDialogNb.destroy();
    projectDialogNb = null;
  }
  projectDialogId = null;
  projectDialogTab = 'memory';
  syncProjectKnowledgeTriggers();
}

function refreshMemoryCitations() {
  if (typeof clearRefTipMemoryCache === 'function') clearRefTipMemoryCache();
  if (S.role !== 'owner' || !(memoryCitations.index || memoryCitations.request || memoryCitations.error || $('org-memory-dialog').open)) return;
  const hadRequest = Boolean(memoryCitations.request);
  memoryCitations.request?.abort();
  memoryCitations.request = null;
  memoryCitations.index = null;
  memoryCitations.error = false;
  if (typeof refreshTranscriptMemoryCitations === 'function') refreshTranscriptMemoryCitations();
  else if (S.conv && S.msgsConvId === S.conv.id) renderMessages({ keep: true });
  if (hadRequest || $('org-memory-dialog').open) loadMemoryCitations();
}

async function loadMemoryCitations() {
  if (S.role !== 'owner' || memoryCitations.request || memoryCitations.index || memoryCitations.error) return;
  const controller = new AbortController();
  memoryCitations.request = controller;
  try {
    const notes = await api('GET', '/api/v1/memory/citations', undefined, {}, { signal: controller.signal });
    if (controller.signal.aborted || S.role !== 'owner') return;
    const index = new Map((notes.project_entries || []).map(entry => [entry.id, entry.scope_id]));
    memoryCitations.org = notes.org_entries || [];
    for (const entry of memoryCitations.org) index.set(entry.id, 'org');
    memoryCitations.charter = notes.charter_entries || [];
    for (const entry of memoryCitations.charter) {
      if (entry.tier) index.set(entry.id, 'charter:' + entry.tier);
    }
    memoryCitations.index = index;
    if (typeof refreshTranscriptMemoryCitations === 'function') refreshTranscriptMemoryCitations();
    else if (S.conv && S.msgsConvId === S.conv.id) renderMessages({ keep: true });
  } catch (_e) {
    if (controller.signal.aborted) return;
    memoryCitations.error = true;
    memoryCitations.retryAfter = Date.now() + 3000;
  } finally {
    if (memoryCitations.request === controller) {
      memoryCitations.request = null;
      if ($('org-memory-dialog').open) paintOrgMemory();
    }
  }
}

function canJumpMemory(id) {
  if (S.role !== 'owner') return false;
  if (memoryCitations.error && Date.now() >= memoryCitations.retryAfter) memoryCitations.error = false;
  if (!memoryCitations.index) loadMemoryCitations();
  return memoryCitations.index?.has(id) || false;
}

function ensureOrgDialogNotebook() {
  const host = $('org-memory-host');
  if (!host || !window.LyraMemoryNotebook) return null;
  if (orgDialogNb && host.firstElementChild === orgDialogNb.el) return orgDialogNb;
  orgDialogNb = window.LyraMemoryNotebook.mountNotebook(host, {
    ...nbSharedAdapters(),
    scope: 'org',
    title: 'Entries',
    mode: 'curate',
    listId: 'org-memory-list',
    statusId: 'org-memory-status',
    emptyText: 'No SPQR notes yet.',
    loadingText: 'Loading SPQR memory\u2026',
    onData: (res) => {
      if (res && Array.isArray(res.entries)) memoryCitations.org = res.entries;
    },
    onMutate: () => {
      refreshMemoryCitations();
      if (typeof invalidateOrgNotebooks === 'function') invalidateOrgNotebooks({ skipDialog: true });
      schedule({ board: true });
    },
    onRetry: () => {
      memoryCitations.error = false;
      loadMemoryCitations();
      orgDialogNb?.refresh();
    },
  });
  return orgDialogNb;
}

function seedOrgNotebookFromIndex(nb) {
  if (!nb || !memoryCitations.index) return;
  const entries = memoryCitations.org || [];
  const used = entries.filter(e => e.status === 'active').reduce((sum, e) => sum + Array.from(e.body || '').length, 0);
  const cap = window.LyraMemoryNotebook?.CAPS?.org || 6000;
  nb.setData({
    scope: 'org',
    scope_id: null,
    tier: null,
    entries,
    used,
    cap,
    over_cap: used > cap,
    can_write: true,
    can_curate: true,
    revision: S.board?.org_memory_revision || 0,
  }, { error: memoryCitations.error });
}

function paintOrgMemory() {
  const nb = ensureOrgDialogNotebook();
  if (!nb) return;
  if (!nb.getData()) seedOrgNotebookFromIndex(nb);
  else if (memoryCitations.error) nb.setData(nb.getData(), { error: true });
  if ($('org-memory-dialog').open) nb.refresh();
}

function refreshOpenOrgDialog() {
  if ($('org-memory-dialog')?.open && orgDialogNb) orgDialogNb.refresh();
}

let orgMemorySeq = 0;
async function openOrgMemory(id) {
  if (S.role !== 'owner') return;
  const seq = ++orgMemorySeq;
  const dialog = $('org-memory-dialog');
  if (!window.LyraMemoryNotebook && typeof ensureMemoryNotebook === 'function') {
    try {
      await Promise.all([ensureMemoryNotebook(), typeof ensureDrawerResize === 'function' ? ensureDrawerResize() : Promise.resolve()]);
    } catch (err) {
      if (seq !== orgMemorySeq || S.role !== 'owner') return;
      const host = $('org-memory-host');
      if (host && typeof renderLazyError === 'function') renderLazyError(host, () => openOrgMemory(id), err);
      if (dialog && !dialog.open) dialog.showModal();
      return;
    }
    if (seq !== orgMemorySeq || S.role !== 'owner' || $('main')?.hidden) return;
  } else if (typeof ensureDrawerResize === 'function') {
    ensureDrawerResize().catch(() => {});
  }
  const nb = ensureOrgDialogNotebook();
  if (nb && !nb.getData()) seedOrgNotebookFromIndex(nb);
  if (dialog && !dialog.open) dialog.showModal();
  if (nb) {
    if (id) nb.setJumpTarget(id);
    nb.refresh();
  }
  loadMemoryCitations();
}

function ensureProjectMemoryDialog() {
  const existing = $('project-memory-dialog');
  if (existing) return existing;
  const title = h('h2', { id: 'project-memory-heading', class: 'pane-title', text: 'Knowledge' });
  const closeBtn = h('button', {
    id: 'project-memory-close', type: 'button', class: 'icon-btn ctl-face is-icon',
    'aria-label': 'Close project knowledge', 'data-tip': 'Close', text: '×',
    onclick: () => dlg.close(),
  });
  const host = h('div', { id: 'project-memory-host' });
  const spqrBtn = h('button', {
    type: 'button', class: 'pk-spqr-link', text: 'Org-wide rules live in SPQR memory',
    onclick: () => {
      projectDialogSuppressFocus = true;
      projectDialogTrigger = null;
      openOrgMemory();
      if (dlg.open) dlg.close();
    },
  });
  const dlg = h('dialog', {
    id: 'project-memory-dialog', class: 'drawer-sheet',
    'aria-labelledby': 'project-memory-heading',
  },
  h('header', { class: 'members-heading' }, h('div', {}, title), closeBtn),
  host,
  h('footer', { class: 'pk-spqr-foot' }, spqrBtn),
  h('div', { class: 'toasts', 'aria-live': 'polite' }));
  dlg.addEventListener('click', ev => {
    if (ev.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dlg.close();
  });
  dlg.addEventListener('close', () => {
    if (dlg.contains($('memory-menu'))) closeMemoryMenu();
    const trigger = projectDialogTrigger;
    const suppress = projectDialogSuppressFocus;
    projectDialogTrigger = null;
    projectDialogSuppressFocus = false;
    syncProjectKnowledgeTriggers();
    if (suppress || $('main')?.hidden || anyDialogOpen()) return;
    const live = $('conv-header')?.querySelector('[aria-controls="project-memory-dialog"]');
    const target = trigger?.isConnected && trigger.getClientRects().length ? trigger
      : (live && live.getClientRects().length ? live : null);
    if (target && !target.disabled) target.focus({ preventScroll: true });
  });
  document.body.append(dlg);
  return dlg;
}

function refreshOpenProjectKnowledge(projectId) {
  const dlg = $('project-memory-dialog');
  if (dlg?.open && projectDialogNb && (projectId == null || Number(projectDialogId) === Number(projectId))) {
    projectDialogNb.refresh();
  }
}

function syncProjectKnowledgeTriggers() {
  const dlg = $('project-memory-dialog');
  const openId = dlg?.open ? dlg.dataset.projectId : null;
  document.querySelectorAll('#conv-header [aria-controls="project-memory-dialog"]').forEach((el) => {
    el.setAttribute('aria-expanded', String(openId != null && el.dataset.projectId === openId));
  });
  if (typeof drawerResize !== 'undefined' && drawerResize) drawerResize.syncAria();
}

async function openProjectKnowledge(projectId, trigger) {
  if (isGuest()) return;
  const seq = ++projectKnowledgeSeq;
  const project = typeof projectById === 'function' ? projectById(Number(projectId)) : null;
  if (!project) return;
  if (!window.LyraMemoryNotebook && typeof ensureMemoryNotebook === 'function') {
    try {
      await Promise.all([ensureMemoryNotebook(), typeof ensureDrawerResize === 'function' ? ensureDrawerResize() : Promise.resolve()]);
    } catch (err) {
      if (seq !== projectKnowledgeSeq || isGuest() || $('main')?.hidden) return;
      const dlg = ensureProjectMemoryDialog(), host = $('project-memory-host');
      if (host && typeof renderLazyError === 'function') renderLazyError(host, () => openProjectKnowledge(projectId, trigger), err);
      if (!dlg.open) dlg.showModal();
      return;
    }
    if (seq !== projectKnowledgeSeq || isGuest() || $('main')?.hidden) return;
  }
  const liveProject = (typeof projectById === 'function' ? projectById(Number(projectId)) : null) || project;
  const dlg = ensureProjectMemoryDialog();
  if (typeof ensureDrawerResize === 'function') await ensureDrawerResize(dlg);
  if (seq !== projectKnowledgeSeq || isGuest() || $('main')?.hidden) return;
  const host = $('project-memory-host');
  if (!host || !window.LyraMemoryNotebook) return;
  const prevTrigger = trigger || $('conv-header')?.querySelector('[aria-controls="project-memory-dialog"]');
  projectDialogTrigger = prevTrigger || null;
  projectDialogId = liveProject.id;
  dlg.dataset.projectId = String(liveProject.id);
  const heading = $('project-memory-heading');
  if (heading) heading.textContent = 'Knowledge \u00b7 ' + liveProject.name;
  const pmName = liveProject.pm ? liveProject.pm.display_name : '';
  const pid = liveProject.id;
  const onMutate = (_data, meta) => {
    refreshMemoryCitations();
    invalidateProjectMemory(meta?.scopeId ?? pid);
    schedule({ board: true });
  };
  const opts = {
    ...nbSharedAdapters(),
    scope: 'project',
    scopeId: liveProject.id,
    title: 'Knowledge',
    mode: 'curate',
    listId: 'project-memory-drawer-list',
    statusId: 'project-memory-drawer-status',
    emptyText: 'No project notes yet.',
    loadingText: 'Loading project memory\u2026',
    projectPmName: pmName,
    onLayerChange: (layer) => { projectDialogTab = layer; },
    onMutate,
    onRetry: () => { projectDialogNb?.refresh(); },
  };
  const wantTab = projectDialogTab;
  if (projectDialogNb && host.firstElementChild === projectDialogNb.el) {
    projectDialogNb.updateOptions({
      scope: 'project',
      scopeId: liveProject.id,
      projectPmName: pmName,
      onMutate,
    });
  } else {
    projectDialogNb = window.LyraMemoryNotebook.mountNotebook(host, opts);
  }
  if (projectDialogNb.getLayer() !== wantTab) {
    projectDialogNb.setLayer(wantTab);
  }
  projectDialogTab = wantTab;
  projectDialogSuppressFocus = false;
  dlg.classList.remove('closing');
  if (!dlg.open) dlg.showModal();
  const mDlg = $('members-drawer');
  if (mDlg?.open) mDlg.close();
  syncProjectKnowledgeTriggers();
  projectDialogNb.refresh();
  $('project-memory-close')?.focus({ preventScroll: true });
}

function highlightMemoryRow(list, id) {
  const row = list?.querySelector('[data-memory-id="' + id + '"]');
  if (!row) return false;
  row.scrollIntoView({ block: 'center' });
  row.focus({ preventScroll: true });
  row.classList.remove('is-jump-target');
  void row.offsetWidth;
  row.classList.add('is-jump-target');
  setTimeout(() => row.classList.remove('is-jump-target'), 2000);
  return true;
}

function finishMemoryJump(panel) {
  const pending = memoryCitations.jump;
  const item = projectMemory.cache.get(panel.id);
  if (!pending || pending.project !== panel.id || !panel.section.isConnected || item?.dirty || (!item?.data && !item?.error)) return;
  memoryCitations.jump = null;
  if (currentTab() !== 'projects' || activeProject()?.id !== panel.id) return;
  if (item.error || !(panel.nb ? panel.nb.highlightRow(pending.id) : highlightMemoryRow(panel.list, pending.id))) {
    toast('Could not open M' + pending.id + '.', 'bad');
  }
}

function jumpToMemory(id) {
  if (S.role !== 'owner') return;
  const targetScope = memoryCitations.index?.get(id);
  if (targetScope === 'org') { openOrgMemory(id); return; }
  if (typeof targetScope === 'string' && targetScope.startsWith('charter:')) {
    if (typeof openSenateCharter === 'function') openSenateCharter(targetScope.slice(8), id);
    return;
  }
  const target = S.board?.projects?.find(p => p.id === targetScope);
  if (!target) return;
  S.memoryCollapsed.set(targetScope, false);
  openProjectTab(target);
  memoryCitations.jump = { project: targetScope, id };
  if (projectMemory.panel) finishMemoryJump(projectMemory.panel);
}

let memoryMenuRow = null;
let memoryMenuHost = null;
const memoryMenuObserver = new MutationObserver(syncMemoryMenuRow);

function syncMemoryMenuRow() {
  if (!memoryMenuRow || memoryMenuRow.isConnected) return;
  // A refresh can redraw a row. Rebind to the same entry inside the same notebook host, or dismiss.
  const scope = memoryMenuHost?.isConnected ? memoryMenuHost : document;
  const id = memoryMenuRow.dataset.memoryId;
  memoryMenuRow = scope.querySelector('.proj-mem-row[data-memory-id="' + CSS.escape(id) + '"]');
  if (!memoryMenuRow) closeMemoryMenu();
}

function closeMemoryMenu(restore = false) {
  const menu = $('memory-menu');
  if (menu.hidden) return;
  const row = memoryMenuRow;
  memoryMenuObserver.disconnect();
  memoryMenuRow = null;
  memoryMenuHost = null;
  menu.hidePopover?.();
  menu.hidden = true;
  menu.replaceChildren();
  if (menu.parentElement !== document.body) document.body.append(menu);
  if (restore && row?.isConnected) row.focus({ preventScroll: true });
}

function openMemoryMenu(row, x, y) {
  if (S.role !== 'owner' || !row.isConnected) return;
  const id = 'M' + row.dataset.memoryId;
  const menu = $('memory-menu');
  const copy = async withText => {
    syncMemoryMenuRow();
    if (!memoryMenuRow) return;
    const current = memoryMenuRow;
    let text = id;
    if (withText) {
      const chars = Array.from(current.querySelector('.proj-mem-text').textContent);
      text += ': ' + chars.slice(0, 80).join('') + (chars.length > 80 ? '\u2026' : '');
    }
    const box = current.closest('dialog[open]')?.querySelector('.toasts') || $('toasts');
    const ok = await copyText(text);
    if (memoryMenuRow?.dataset.memoryId === current.dataset.memoryId) closeMemoryMenu(true);
    toast(ok ? 'Copied ' + id : 'Could not copy ' + id, ok ? 'ok' : 'bad', null, box);
  };
  memoryMenuRow = row;
  memoryMenuHost = row.closest('#org-memory-dialog, #project-memory-dialog, .proj-memory, #senate-org-memory-host, #role-charter-panel, .nb-root') || document.body;
  memoryMenuObserver.observe(document.body, { childList: true, subtree: true });
  (row.closest('dialog[open]') || document.body).append(menu);
  menu.replaceChildren(...['Copy citation', 'Copy citation with text'].map((label, i) =>
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', onclick: () => copy(i === 1) },
      ctxIcon(i === 1 ? 'quote' : 'copy'), h('span', { class: 'ctx-label', text: label }))));
  menu.hidden = false;
  menu.showPopover?.();
  const left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8));
  const top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8));
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
  if (!menu.showPopover && row.closest('dialog')) {
    const rect = menu.getBoundingClientRect();
    menu.style.left = (2 * left - rect.left) + 'px';
    menu.style.top = (2 * top - rect.top) + 'px';
  }
  menu.firstElementChild.focus({ preventScroll: true });
}

let memoryCitationsDomInited = false;
function initMemoryCitationsDom() {
  if (memoryCitationsDomInited) return;
  memoryCitationsDomInited = true;
  const dialog = $('org-memory-dialog');
  window.addEventListener('online', () => { if (memoryCitations.error) refreshMemoryCitations(); });
  $('org-memory-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { if (dialog.contains($('memory-menu'))) closeMemoryMenu(); });
  let press = null;
  function cancelPress() { if (press) clearTimeout(press.timer); press = null; }
  function hasSelection() {
    const sel = window.getSelection && window.getSelection();
    return !!(sel && !sel.isCollapsed);
  }
  function isExcluded(target) {
    const sel = (window.LyraLongPress && window.LyraLongPress.EXCLUDED_SELECTOR)
      || 'input, textarea, select, [contenteditable], [contenteditable="true"], a[href], img';
    return !!(target && target.closest && target.closest(sel));
  }
  const selector = '.proj-mem-row[data-memory-id]';
  function citationRow(target) {
    const row = target?.closest?.(selector);
    if (!row || row.closest('#agent-memory-dialog')) return null;
    return row;
  }
  document.addEventListener('contextmenu', ev => {
    const row = citationRow(ev.target);
    if (!row || hasSelection() || isExcluded(ev.target)) return;
    cancelPress();
    ev.preventDefault();
    openMemoryMenu(row, ev.clientX, ev.clientY);
  });
  document.addEventListener('keydown', ev => {
    if (ev.target.closest?.('textarea, input, select, form.nb-composer')) return;
    const row = citationRow(ev.target);
    if (!ev.altKey && !ev.ctrlKey && !ev.metaKey && (ev.key === 'ArrowUp' || ev.key === 'ArrowDown')) {
      const notebook = ev.target.closest?.('#org-memory-dialog, #project-memory-dialog, .proj-memory') || ev.target.closest?.('.nb-root');
      const header = notebook?.matches('#org-memory-dialog')
        ? notebook.querySelector('#org-memory-close')
        : notebook?.matches('#project-memory-dialog')
          ? notebook.querySelector('#project-memory-close')
          : notebook?.querySelector('.proj-mem-toggle, .nb-add-btn');
      const list = notebook?.querySelector('.proj-mem-list');
      if (list?.getClientRects().length && ((row && ev.target === row) || ev.target === header)) {
        const next = ev.key === 'ArrowDown' ? (row ? row.nextElementSibling : list.firstElementChild)
          : (row?.previousElementSibling || header);
        if (next) { ev.preventDefault(); next.focus(); }
      }
    }
    if (row && (ev.key === 'ContextMenu' || ev.shiftKey && ev.key === 'F10')) {
      ev.preventDefault();
      const rect = row.getBoundingClientRect();
      openMemoryMenu(row, rect.left + 12, rect.top + 12);
    }
  });
  const menu = $('memory-menu');
  menu.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' || ev.key === 'Tab') {
      closeMemoryMenu(true);
      if (ev.key === 'Tab') return;
    } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      (document.activeElement === menu.firstElementChild ? menu.lastElementChild : menu.firstElementChild).focus();
    } else return;
    ev.preventDefault();
    ev.stopPropagation();
  });

  document.addEventListener('pointerdown', ev => {
    cancelPress();
    if (menu.contains(ev.target)) return;
    closeMemoryMenu();
    const row = citationRow(ev.target);
    if (!row || ev.pointerType !== 'touch' || !ev.isPrimary || hasSelection() || isExcluded(ev.target)) return;
    const x = ev.clientX, y = ev.clientY;
    press = { x, y, timer: setTimeout(() => { press = null; if (!hasSelection()) openMemoryMenu(row, x, y); }, 550) };
  });
  document.addEventListener('pointermove', ev => {
    if (press && Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > 8) cancelPress();
  });
  for (const event of ['pointerup', 'pointercancel', 'scroll']) document.addEventListener(event, cancelPress, true);
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initMemoryCitationsDom, { once: true });
else initMemoryCitationsDom();
