// Lyra board, Wave 2 (UI_DESIGN_V2.md, schema v6). Every node is built with createElement /
// createTextNode; no HTML string is ever parsed. Modules loaded first: LyraBrand (head),
// LyraMarkdown, LyraImgPop, LyraStore, LyraAvatar, LyraLifecycle, LyraBoard, LyraWorldMap.
'use strict';

// Owner-only controls share event wiring but never enter a signed-in guest's workspace.
const ownerControls = document.createDocumentFragment();
const $ = (id) => document.getElementById(id) || ownerControls.getElementById(id);
const MOD = {
  lazy: window.LyraLazy || null,
  md: window.LyraMarkdown || null, pop: window.LyraImgPop || null, store: window.LyraStore || null,
  av: window.LyraAvatar || null, life: window.LyraLifecycle || null, brand: window.LyraBrand || null,
  map: window.LyraWorldMap || null, rx: window.LyraReactions || null, recent: window.LyraRecentViews || null,
  comments: window.LyraComments || null, timeline: window.LyraTaskTimeline || null, gantt: window.LyraTaskGantt || null, pins: window.LyraPins || null,
  senate: window.LyraSenate || null,
};
let commentsUI = null;
function initCommentsUI() {
  if (commentsUI) return commentsUI;
  MOD.comments = window.LyraComments || null;
  if (!MOD.comments) return null;
  commentsUI = MOD.comments.create({
    api: (...args) => api(...args),
    passiveRead: (path, passive) => passiveRead(path, passive),
    threadReadable: () => threadReadable(),
    getConv: () => S.conv,
    getConvMeta: (cid) => (S.convs || []).find((c) => c.id === cid) || null,
    getProjects: () => S.board?.projects || [],
    getViewer: () => viewer(),
    getMsg: (mid) => currentMsg(mid),
    getMsgNode: (mid) => msgNode(mid),
    isGuest: () => isGuest(),
    isGroup: (c) => B.isGroup(c),
    isPhoneViewport: () => isPhoneViewport(),
    hasModalOpen: () => anyDialogOpen() || !!(commentsUI && commentsUI.isSheetOpen()),
    formatTime: (ts) => shortTime(ts),
    mentionQuery: (val, pos) => B.mentionQuery(val, pos),
    mentionCandidates: (q) => inGroup()
      ? B.mentionCandidates(groupInfo().members, q, null, { agentById, humans: groupHumans(S.conv), selfId: viewer().id })
      : [],
    renderMarkdown: (text, cm) => renderBody(text, {
      mentions: cm && cm.mentions && inGroup() ? memberHandles().filter((h) => cm.mentions.includes(h)) : null,
      onJumpMessage: (id, ev) => handleMessageRefClick(id, ev),
      onJumpTask: openTaskChatById,
      onMiddleJumpTask: jumpToTaskId,
      taskTip: taskChipInfo,
      canJumpProject,
      onJumpProject: openProjectById,
      onMiddleJumpProject: openProjectChatById,
      projectTip: projectChipInfo,
      canJumpMemory: S.role === 'owner' ? safeCanJumpMemory : null,
      onJumpMemory: safeJumpToMemory,
      onOpenAttachment: openAttachmentCitation,
      attachmentInfo: resolveAttachmentMeta,
    }),
    renderDeliveries: (cm) => renderCommentDeliveries(cm),
    growTextarea: (el, maxPx, minPx) => B.growTextarea(el, maxPx, minPx),
    resolveSender: (sender) => resolveCommentSender(sender),
    renderAvatar: (sender) => sender ? avatar(sender, 'xs', { status: null }) : null,
    senderSignature: (sender) => commentSenderSignature(sender),
    updateParentThread: (parentMid, thread) => {
      const pm = currentMsg(parentMid);
      if (pm && MOD.comments) {
        pm.comment_threads = MOD.comments.patchThreadList(pm.comment_threads, thread);
      }
    },
    markConvRead: (cid, through) => {
      const c = (S.convs || []).find((x) => x.id === cid);
      if (c && through > (c.last_read_message_id || 0)) {
        applyReadCursor(c, through);
        c.unread_comment_count = 0;
        c.unread_comment_mention_count = 0;
        c.first_unread_comment_thread_id = null;
        c.first_unread_comment_parent_id = null;
        renderConvList();
        renderTitle();
        api('POST', `/api/v1/conversations/${cid}/read`, { last_read_message_id: through })
          .finally(() => schedule({ convs: true, activity: !isGuest() }));
      }
    },
    scheduleRefresh: (flags) => invalidate({
      convs: !!flags?.convs,
      activity: !isGuest() && !!(flags?.activity || flags?.board),
      conv: !!flags?.conv,
    }),
    toast: (...args) => toast(...args),
  });
  return commentsUI;
}
initCommentsUI();

function showBuildSkewBanner() {
  const b = $('build-skew-banner');
  if (b) b.hidden = false;
}
$('build-skew-reload')?.addEventListener('click', () => location.reload());
if (MOD.lazy) MOD.lazy.onSkew(showBuildSkewBanner);

function renderLazyError(container, onRetry, err) {
  if (!container) return;
  const skew = err && err.code === 'version_skew';
  if (skew) showBuildSkewBanner();
  clear(container);
  container.append(h('div', { class: 'lazy-error', role: 'alert' },
    h('span', { text: skew ? 'Lyra was updated. Reload to continue.' : "Couldn't load this panel." }),
    h('button', { type: 'button', class: 'ghost', onclick: skew ? () => location.reload() : onRetry },
      skew ? 'Reload' : 'Retry')));
}

function keepMessagesAtEnd(fn) {
  const box = $('messages');
  const pin = !!(box && !S.win?.hasAfter && S.conv?.mentionReadLimit == null && nearBottom(box));
  const beforeH = box ? box.scrollHeight : 0;
  const beforeC = box ? box.clientHeight : 0;
  fn();
  if (pin && (box.scrollHeight !== beforeH || box.clientHeight !== beforeC)) {
    box.scrollTop = box.scrollHeight;
  }
  return pin;
}

let mathUpgradeQueued = false;
function scheduleMathUpgrade() {
  const run = () => {
    const cid = S.conv?.id ?? null;
    const pinned = keepMessagesAtEnd(() => {
      if (MOD.md && MOD.md.upgradeMath) MOD.md.upgradeMath(document);
    });
    if (pinned && document.fonts && document.fonts.ready) {
      const box = $('messages');
      const h0 = box ? box.scrollHeight : 0;
      document.fonts.ready.then(() => {
        if ((S.conv?.id ?? null) === cid && box && !S.win?.hasAfter && S.conv?.mentionReadLimit == null && box.scrollHeight > h0) {
          box.scrollTop = box.scrollHeight;
        }
      });
    }
  };
  if (typeof window.katex !== 'undefined') { run(); return; }
  if (mathUpgradeQueued || !MOD.lazy) return;
  mathUpgradeQueued = true;
  MOD.lazy.load('katex').then(() => {
    mathUpgradeQueued = false;
    run();
  }, () => {
    mathUpgradeQueued = false;
  });
}

let membersInited = false;
async function ensureMembers() {
  if (MOD.lazy) await MOD.lazy.load('members');
  if (!membersInited && typeof initMemberDrawer === 'function') {
    initMemberDrawer();
    membersInited = true;
  }
}

let membersOpenSeq = 0;
async function lazyOpenMembers(cid, trigger) {
  const seq = ++membersOpenSeq;
  if (typeof openMembers === 'function' && typeof activeRoutingTask === 'function') {
    ensureDrawerResize().catch(() => {});
    openMembers(cid, trigger);
    return;
  }
  try {
    await Promise.all([ensureMembers(), ensureDrawerResize()]);
  } catch (err) {
    if (seq !== membersOpenSeq || $('main')?.hidden) return;
    const dlg = $('members-drawer'), body = $('members-body');
    if (dlg) {
      $('members-heading').textContent = 'Members and roles';
      $('members-subtitle').textContent = '';
      if (body) renderLazyError(body, () => lazyOpenMembers(cid, trigger), err);
      if (!dlg.open) dlg.showModal();
    }
    return;
  }
  if (seq !== membersOpenSeq || $('main')?.hidden) return;
  if (typeof openMembers === 'function') openMembers(cid, trigger);
}

function fallbackDrawerTriggers(conv, group, face, title, subtitles, count) {
  const owner = S.board?.owner;
  const people = [...group.members];
  if (owner && conv.members?.some((p) => p.id === owner.id)) {
    const person = { ...owner, kind: 'owner' };
    if (isGuest()) people.unshift(person); else people.push(person);
  }
  const names = people.map((p) => p.display_name + (p.kind === 'owner' ? ' (owner)' : '')).join(', ');
  const showMembers = (ev) => {
    const selection = window.getSelection();
    if (ev.detail && !selection.isCollapsed && ev.currentTarget.querySelector('.who-sub')?.contains(selection.anchorNode)) return;
    lazyOpenMembers(conv.id, ev.currentTarget);
  };
  const phoneStatus = mqPhone.matches && !isGuest() && group.task ? stateLabel(TASK_STATES, group.task.status) : '';
  const trigger = (cls, ...children) => h('button', {
    type: 'button', class: cls, 'data-tip': 'Members and roles', 'data-conv-id': conv.id,
    'aria-label': 'Members and roles, ' + count + ': ' + names + (phoneStatus ? ', ' + phoneStatus : ''),
    'aria-haspopup': 'dialog', 'aria-expanded': 'false', 'aria-controls': 'members-drawer',
    onclick: showMembers,
  }, ...children);
  const subtitle = mqPhone.matches ? subtitles.phone : subtitles.desktop;
  const dot = phoneStatus ? h('span', { class: 'hdr-status-dot', 'data-status': taskStatusCls(group.task.status) },
    h('span', { class: 'sr-only', text: phoneStatus + ', ' })) : null;
  const body = h('span', { class: 'conv-who' }, title, subtitle ? h('span', { class: 'who-sub' }, dot, subtitle) : null);
  const stack = h('span', { class: 'avatar-stack' }, people.slice(0, 4).map((p) => {
    const f = avatar(p, 'sm', { label: p.display_name });
    f.dataset.tip = f.getAttribute('aria-label') || p.display_name;
    return f;
  }));
  const pill = trigger('group-stack gs-btn', stack, h('span', { class: 'tnum', text: String(count) }), h('span', { 'aria-hidden': 'true', text: '›' }));
  const interactiveFace = face && face.tagName === 'BUTTON';
  return { title: mqPhone.matches ? (interactiveFace ? [face, trigger('gs-mobile', body)] : [trigger('gs-mobile', face, body)]) : [face, body], pill };
}

const IMGPOP_THUMBS_SEL = '.image-strip img, .staged-image img, img[data-imgpop]';
let popBound = false;
async function ensureImgPop() {
  if (MOD.lazy) await MOD.lazy.load('imgpop');
  MOD.pop = window.LyraImgPop || null;
  if (MOD.pop && !popBound) {
    MOD.pop.bind(document.body);
    popBound = true;
    document.querySelectorAll(IMGPOP_THUMBS_SEL).forEach((img) => MOD.pop.enhance(img));
  }
  return MOD.pop;
}

async function ensureComments() {
  if (commentsUI) return commentsUI;
  if (MOD.lazy) await MOD.lazy.load('comments');
  const ui = initCommentsUI();
  if (ui && S.conv && S.msgsConvId === S.conv.id) {
    keepMessagesAtEnd(() => {
      for (const m of (S.msgs || [])) {
        if (!m.local && m.id != null) {
          const node = msgNode(m.id);
          if (node) ui.syncMessageEl(node, m);
        }
      }
      ui.syncVisibleThreads();
      ui.updateMobilePill();
    });
  }
  return ui;
}

let citationsLoaded = false;
async function ensureMemoryCitations() {
  if (MOD.lazy) await MOD.lazy.load('memory-citations');
  if (!citationsLoaded && typeof loadMemoryCitations === 'function') {
    citationsLoaded = true;
    if (S.role === 'owner') loadMemoryCitations();
  }
}

async function ensureMemoryNotebook() {
  if (MOD.lazy) await Promise.all([MOD.lazy.load('memory-notebook'), ensureMemoryCitations()]);
}

async function ensureWorldMap() {
  if (MOD.lazy) await MOD.lazy.load('worldmap');
  MOD.map = window.LyraWorldMap || null;
  return MOD.map;
}

let senateInited = false;
async function ensureSenate() {
  if (MOD.lazy && !window.LyraSenate) await MOD.lazy.load('senate');
  MOD.senate = window.LyraSenate || null;
  if (MOD.senate && !senateInited) {
    MOD.senate.init();
    senateInited = true;
  }
  return MOD.senate;
}

async function ensureConnectPrompt() {
  if (MOD.lazy) await MOD.lazy.load('connect-prompt');
  return window.LyraConnectPrompt || null;
}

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

async function ensureTaskLoad() {
  await ensureMembers();
}

let orgMemoryOpenSeq = 0;
async function lazyOpenOrgMemory(id) {
  const seq = ++orgMemoryOpenSeq;
  if (typeof openOrgMemory === 'function' && window.LyraMemoryNotebook) { openOrgMemory(id); return; }
  try {
    await Promise.all([ensureMemoryNotebook(), ensureDrawerResize()]);
  } catch (err) {
    if (seq !== orgMemoryOpenSeq || $('main')?.hidden) return;
    const dialog = $('org-memory-dialog'), host = $('org-memory-host');
    if (dialog) {
      if (host) renderLazyError(host, () => lazyOpenOrgMemory(id), err);
      if (!dialog.open) dialog.showModal();
    }
    return;
  }
  if (seq !== orgMemoryOpenSeq || $('main')?.hidden) return;
  if (typeof openOrgMemory === 'function') openOrgMemory(id);
}

function safeRefreshMemoryCitations() {
  if (typeof refreshMemoryCitations === 'function') refreshMemoryCitations();
}
function safeResetMemoryCitations() {
  if (typeof resetMemoryCitations === 'function') resetMemoryCitations();
}
function safeCanJumpMemory(id) {
  if (typeof canJumpMemory === 'function') return canJumpMemory(id);
  if (S.role === 'owner') ensureMemoryCitations().catch(() => {});
  return false;
}
function safeJumpToMemory(id) {
  if (typeof jumpToMemory === 'function') { jumpToMemory(id); return; }
  ensureMemoryCitations().then(() => { if (typeof jumpToMemory === 'function') jumpToMemory(id); }).catch(() => {});
}
function getMemoryCitationsState() {
  return typeof memoryCitations !== 'undefined' ? memoryCitations : null;
}

function scheduleIdlePrefetch() {
  if (!MOD.lazy || MOD.lazy.isSkewed() || MOD.lazy.isSaveData()) return;
  const run = () => {
    if (MOD.lazy.isSkewed() || MOD.lazy.isSaveData()) return;
    ensureMembers().catch(() => {});
    ensureImgPop().catch(() => {});
    ensureComments().catch(() => {});
    ensurePins().catch(() => {});
    if (!isGuest()) ensureMemoryCitations().catch(() => {});
  };
  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(run, { timeout: 2500 });
  } else {
    setTimeout(run, 1200);
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('selectionchange', () => {
    if (commentsUI) { commentsUI.updateMobilePill(); return; }
    const sel = window.getSelection && window.getSelection();
    const box = $('messages');
    if (sel && !sel.isCollapsed && box && box.contains(sel.anchorNode)) {
      ensureComments().catch(() => {});
    }
  });
  document.addEventListener('keydown', (ev) => {
    if ($('main').hidden || anyDialogOpen()) return;
    if (ev.key !== 'ContextMenu' && !(ev.shiftKey && ev.key === 'F10')) return;
    if (ev.target && ev.target.closest && ev.target.closest('.msg[data-msg-id]')) return;
    if (!commentsUI) {
      const sel0 = window.getSelection && window.getSelection();
      if (sel0 && !sel0.isCollapsed && $('messages')?.contains(sel0.anchorNode)) ensureComments().catch(() => {});
      return;
    }
    const sel = window.getSelection && window.getSelection();
    const selCtx = MOD.comments ? MOD.comments.resolveSelectionContext(sel, $('messages'), null) : null;
    if (selCtx) {
      openMsgSelectionMenu(ev, currentMsg(selCtx.messageId) || { id: selCtx.messageId }, selCtx);
    }
  });
  // Before imgpop idle-prefetches, clicking a thumbnail loads imgpop on demand and opens it.
  document.body.addEventListener('click', (ev) => {
    if (popBound) return;
    if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    const img = ev.target && ev.target.closest && ev.target.closest(IMGPOP_THUMBS_SEL);
    if (!img) return;
    ev.preventDefault();
    const link = img.closest('a');
    const src = img.dataset.fullSrc || img.currentSrc || img.src;
    const href = link ? link.href : (img.dataset.fullSrc || img.src);
    ensureImgPop().then((pop) => {
      if (pop && pop.open) {
        pop.enhance(img);
        pop.open(src, { alt: img.alt, href, trigger: img });
      }
    }).catch(() => {});
  }, true);
}
const B = window.LyraBoard;          // pure board rules (board.js)
let pinsUI = null;
function initPinsUI() {
  if (pinsUI) return pinsUI;
  MOD.pins = window.LyraPins || null;
  if (!MOD.pins) return null;
  pinsUI = MOD.pins.create({
    bar: $('pinned-bar'),
    popover: $('pinned-popover'),
    backdrop: $('pinned-backdrop'),
    board: B,
    icon: (name, size) => icon(name, size),
    avatar: (person, size) => avatar(person, size, { status: null }),
    shortTime: (ts) => shortTime(ts),
    fullTime: (ts) => fullTime(ts),
    plainExcerpt: (t) => B.plainExcerpt(t),
    buildListPager: (doc, o) => B.buildListPager(doc, o),
    paginate: (list, page, per) => B.paginate(list, page, per),
    pager: (p, pages, label, go) => pager(p, pages, label, go),
    isPhone: () => window.matchMedia('(max-width: 640px)').matches,
    onBeforeOpen: () => { closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false); },
    onJump: (mid) => { if (S.conv && S.conv.id != null) jumpToMessage(mid, { convId: S.conv.id }); },
    onUnpin: (mid) => { if (S.conv && S.conv.id != null) setMessagePinned(S.conv.id, mid, false); },
    onBarArrow: (dir) => {
      if (dir < 0) {
        const target = $('task-strip').getClientRects().length ? $('task-strip') : $('conv-header').querySelector('#chat-notify-toggle');
        if (target) { target.focus(); return true; }
        return false;
      }
      const first = threadRows()[0];
      if (first) focusRow(first); else focusComposer();
      return true;
    },
    onEmptyFocus: () => {
      const first = threadRows()[0];
      if (first) focusRow(first); else focusComposer();
    },
  });
  return pinsUI;
}
initPinsUI();

async function ensurePins() {
  if (pinsUI) return pinsUI;
  if (MOD.lazy) await MOD.lazy.load('pins');
  const ui = initPinsUI();
  if (ui && S.conv && S.conv.id != null) {
    const cached = S.pinsCache.get(S.conv.id);
    if (cached) {
      keepMessagesAtEnd(() => ui.setPins(cached.pins, { limit: cached.limit, canPin: cached.canPin }));
    }
  }
  return ui;
}

function ensureLongPress() {
  return MOD.lazy ? MOD.lazy.load('longpress') : Promise.resolve();
}

let rosterReorderUI = null;
let rosterReorderLoad = null;
function ensureRosterReorder() {
  if (rosterReorderUI || window.LyraRosterReorder) return Promise.resolve(rosterReorderUI || (rosterReorderUI = window.LyraRosterReorder.create({ board: B, rosterGroups: $('roster-groups'), getRoster: () => $('roster'), getStore: () => store, getScale: viewportScale })));
  return MOD.lazy ? (rosterReorderLoad ||= MOD.lazy.load('roster-reorder').then(() => ensureRosterReorder()).finally(() => { rosterReorderLoad = null; })) : Promise.resolve(null);
}

function viewportScale() { return S.zoomScale || 1; }

function closeTransientMenusForZoom() {
  closeAgentMenu(false);
  closeHostMenu(false);
  closeConvMenu(false);
  closeMsgMenu(false);
  closeNotifyMenu(false);
  if ($('unread-menu') && !$('unread-menu').hidden) closeUnreadMenu(false);
  closeRefChoiceMenu(false);
  closeTaskPriorityMenu(false);
  const hm = $('hash-menu');
  if (hm && !hm.hidden) hm.hidden = true;
  const mm = $('memory-menu');
  if (mm && !mm.hidden) { try { mm.hidePopover?.(); } catch (_e) {} mm.hidden = true; }
  if (pinsUI && pinsUI.isOpen && pinsUI.isOpen()) pinsUI.closePopover(false);
  closeWorkPop();
}
const closeWorkPop = () => window.LyraWorkPop?.close(document, false);

let viewportZoomUI = null;
let viewportZoomLoad = null;
function ensureViewportZoom() {
  if (viewportZoomUI || window.LyraViewportZoom) {
    if (!viewportZoomUI) {
      viewportZoomUI = window.LyraViewportZoom.create({
        target: $('main'),
        hud: $('zoom-hud'),
        pctEl: $('zoom-hud-pct'),
        resetBtn: $('zoom-hud-reset'),
        statusEl: $('zoom-hud-status'),
        isEnabled: () => mqViewportZoom.matches,
        isBlocked: () => $('main').hidden || anyDialogOpen(),
        onScaleChange: (s) => { S.zoomScale = s; },
        onInteractionStart: closeTransientMenusForZoom,
      });
      teardownColdViewportZoom();
    }
    return Promise.resolve(viewportZoomUI);
  }
  return MOD.lazy ? (viewportZoomLoad ||= MOD.lazy.load('viewport-zoom').then(() => ensureViewportZoom()).finally(() => { viewportZoomLoad = null; })) : Promise.resolve(null);
}

function pinnedInfoFor(mid) {
  if (pinsUI) return pinsUI.byMessageId(mid);
  const c = S.conv && S.conv.id != null ? S.pinsCache.get(S.conv.id) : null;
  return (c && Array.isArray(c.pins) && c.pins.find((p) => Number(p.message_id) === Number(mid))) || null;
}
const ownerStore = MOD.store ? MOD.store.create() : null;
let store = ownerStore;
const ownerRecent = MOD.recent ? MOD.recent.create() : null;
let recentViews = ownerRecent;
const ownerChatTabs = MOD.recent && MOD.recent.createChatTabs ? MOD.recent.createChatTabs(null, { maxTabs: 8 }) : null;
let chatTabs = ownerChatTabs;
const convScrollPos = new Map();
const CONV_SCROLL_MAX = 20;
const jumplist = MOD.recent && MOD.recent.createJumplist ? MOD.recent.createJumplist({ maxItems: 50 }) : null;
let jumplistRestoring = false;
let activeChatTabKey = null;
let lastScrolledChatTabKey = null;
let chatTabDrag = null;
let chatTabsRenderPending = false;
let suppressChatTabClickUntil = 0;
const mqDesktop = window.matchMedia('(min-width: 960px)');
const mqTouchReorder = window.matchMedia('(max-width: 959px), (hover: none), (pointer: coarse)');
const mqWide = window.matchMedia('(min-width: 1200px)');
const mqChatTabs = window.matchMedia('(min-width: 960px) and (hover: hover)');
const mqViewportZoom = window.matchMedia('(min-width: 960px) and (hover: hover) and (pointer: fine)');
const mqDark = window.matchMedia('(prefers-color-scheme: dark)');
function canUseChatTabs() {
  return mqChatTabs.matches && document.documentElement.dataset.kbFit !== 'minimal';
}
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
if (/^win/i.test(navigator.userAgentData?.platform || navigator.platform || '')) {
  document.documentElement.classList.add('os-win');
}
const isMacViewport = IS_MAC || /mac|iphone|ipad|ipod/i.test(navigator.userAgentData?.platform || '');
const pendingZoomWheels = [];
let coldAltZoomed = false;
function onColdZoomWheel(ev) {
  if (viewportZoomUI || !mqViewportZoom.matches || $('main').hidden || anyDialogOpen()) return;
  if (ev.ctrlKey || ev.shiftKey || !ev.deltaY) return;
  const modOk = isMacViewport ? ((ev.metaKey && !ev.altKey) || (ev.altKey && !ev.metaKey)) : (ev.altKey && !ev.metaKey);
  if (!modOk) return;
  if (ev.target && ev.target.closest && ev.target.closest('#imgpop-dialog, #th-gantt, .tg-root, .work-pop')) return;
  ev.preventDefault();
  if (ev.altKey) coldAltZoomed = true;
  pendingZoomWheels.push({ deltaY: ev.deltaY, deltaMode: ev.deltaMode, clientX: ev.clientX, clientY: ev.clientY, altKey: ev.altKey });
  ensureViewportZoom().then((u) => {
    if (!u) return;
    const q = pendingZoomWheels.splice(0);
    for (const w of q) u.adoptWheel(w);
  }).catch(() => { pendingZoomWheels.length = 0; });
}
function onColdZoomKeyUp(ev) {
  if (coldAltZoomed && ev.key === 'Alt') { coldAltZoomed = false; ev.preventDefault(); }
}
function teardownColdViewportZoom() {
  window.removeEventListener('wheel', onColdZoomWheel, true);
  window.removeEventListener('keyup', onColdZoomKeyUp, true);
  coldAltZoomed = false;
}
window.addEventListener('wheel', onColdZoomWheel, { passive: false, capture: true });
window.addEventListener('keyup', onColdZoomKeyUp, true);
mqViewportZoom.addEventListener('change', () => {
  if (!mqViewportZoom.matches) viewportZoomUI?.reset({ silent: true });
});
const TASK_STATES = [['open', 'Open'], ['planning', 'Planning'], ['in_progress', 'In progress'], ['in_review', 'In review'],
  ['blocked', 'Blocked'], ['done', 'Done'], ['cancelled', 'Cancelled']];
const PROJECT_STATES = [['active', 'Active'], ['paused', 'Paused'], ['completed', 'Completed'], ['archived', 'Archived']];
const PRIORITIES = [[0, 'Low'], [1, 'Normal'], [2, 'High'], [3, 'Urgent']];
const CONV_LIST = MOD.store?.CONV_LIST || { min: 240, max: 440, initial: 290 };
const PROJ_LIST = MOD.store?.PROJ_LIST || { min: 240, max: 440, initial: 300 };
const SIDEBAR = MOD.store ? MOD.store.SIDEBAR : { min: 280, max: 560, initial: 360 };
const WATCHDOG_MS = 30000;          // the server sends `event: tick` every 15 s
const FAILED_WINDOW = 86400;        // "recent" failed deliveries for Needs you

// Honest presence chips (schema v5 effective_status). rank orders rows by attention.
const STATUS = {
  needs_input: { label: 'needs input', cls: 'info', rank: 0, title: 'Waiting for your input' },
  stalled: { label: 'stalled', cls: 'bad', rank: 1, title: 'Busy, but no activity for a long time' },
  stale: { label: 'working', cls: 'info', rank: 2, title: 'Working, no progress update for a while' },
  detached: { label: 'detached', cls: 'detached', rank: 3,
    title: 'Checking in, but no consumer is taking its messages (session stream detached)' },
  working: { label: 'working', cls: 'info', rank: 4 },
  unknown: { label: 'unknown', cls: '', rank: 5, title: 'Online, activity not reported' },
  idle: { label: 'idle', cls: 'ok', rank: 6 },
  'on-demand': { label: 'on-demand', cls: 'on-demand', rank: 6.5, title: 'Pull-only remote MCP client; responds when invoked' },
  offline: { label: 'offline', cls: '', rank: 7 },
};

// Stage 4B control plane: how an agent can be woken (agent_controls.wake_kind).
const WAKE_KINDS = { none: 'None', claim_wait: 'Claim wait', tmux: 'tmux', desktop_thread: 'Desktop thread',
  command: 'Command', webhook: 'Webhook' };
const SERVER_STATUS_LABEL = { active: 'Active', maintenance: 'Maintenance', offline: 'Offline', retired: 'Retired' };
const SERVER_KIND_LABEL = { server: 'Server', pc: 'PC', bastion: 'Bastion', proxy: 'Proxy' };

function freshConvArchive() {
  return {
    recent_days: 14, total: 0, loaded: 0, archived_count: 0,
    by_group: { dm: 0, group: 0, team: 0 }, loadedGroups: new Set(), loadingGroups: new Set(),
  };
}

const S = {
  role: null, me: null, board: null, people: [], convs: [], conv: null, msgs: [], msgsConvId: null, replyTo: null, view: null,
  convArchive: freshConvArchive(), convFetches: new Map(),
  es: null, lastEventId: null, convsEventId: null,
  conn: { up: false, attempt: 0, timer: null, tick: null, retryAt: 0, wasDown: false, downSince: null, lastBeat: 0, replayEnds: 0 },
  sending: false, staged: [], navigation: 0, composeFocusTimer: null, optimistic: [], readInFlight: {}, composeMode: 'queue', composeModes: ['queue'],
  cache: new Map(),
  memoryCollapsed: new Map(),
  modelDraft: {}, modelNote: {}, modelBusy: {},
  compactBusy: {}, compactError: {},
  poolNotices: new Map(),
  agentDiagOpen: new Set(),
  pending: { dirty: emptyDirty(), timer: null }, receiptNodes: new Map(),
  qs: { items: [], all: [], sel: 0, page: 1 }, needs: [], needsKeys: null, needsKey: null, failed: new Map(), notifyConvs: new Map(),
  noticeWatermarks: new Map(), noticeEpoch: 0, noticeSeeded: false, noticeDrain: Promise.resolve(),
  questions: [], questionKeys: null, questionsExpanded: false, currentQuestionKey: null,
  questionFetch: { seq: 0, committed: 0, timer: null, pendingOpens: new Set(), noticeKeys: null },
  questionMessages: new Map(), questionNotices: new Map(),
  audio: null, menuHost: null, seenEventId: null, session: new AbortController(), pendingUploads: new Map(),
  resync: { pending: false, inflight: false, again: false, attempt: 0, timer: null, replayTimer: null, mode: null, latest: null, dirty: null },
  // Snapshot versions: a read takes a number when it starts and commits only if no newer read of
  // the same resource has committed, so a late, older response can never overwrite newer state.
  snap: { board: { started: 0, committed: 0 }, people: { started: 0, committed: 0 }, convs: { started: 0, committed: 0 }, msgs: { started: 0, committed: 0 } },
  // Question cards: per "messageId:blockIndex", the owner's answers and submit state survive re-renders.
  qcards: new Map(),
  // @mention autocomplete in group chats.
  mention: { open: false, items: [], sel: 0, q: null },
  dmPage: 1, pinnedPage: 1, teamPage: 1, groupPage: 1, taskPages: {}, controlPage: 1, projectsPage: 1, needsPage: 1,
  poolsPage: 1, poolsLoosePage: 1, poolMemberPages: {}, pendingProjectPageId: null, revokedAdminPage: 1, agentPages: { hosts: 1, groups: {}, pools: {}, revoked: 1 },
  rosterDrag: { active: false }, rosterRenderPending: false, rosterReorderMode: false, rosterOrderSaving: 0, rosterOrderPending: null, rosterOrderGen: 0, rosterOrderConfirmed: null, pendingRosterFocusKey: null,
  zoomScale: 1,
  // Senate Servers tab (GET /api/v1/servers; hidden on 403).
  servers: { list: [], loaded: false, forbidden: false, seq: 0, text: '', status: 'all', page: 1, selectedId: null, hoverId: null,
    error: '', timer: null },
  // Stage 4F: the open thread holds one contiguous window of its history (see freshWindow).
  win: null,
  // The message (and optional question card) a jump landed on: highlighted briefly, even across a re-render.
  jump: { id: null, cardIndex: null, at: 0, seq: 0 },
  taskJump: null,
  // In-thread search ("Search chat").
  ts: { open: false, q: '', results: [], sel: 0, page: 1, seq: 0, timer: null, loading: false, error: '', shown: false, abort: null },
  // Reactions state per message id: writes, latest read, shown reads, in-flight read counts, and tapped id.
  rx: { writes: new Map(), probe: new Map(), shown: new Map(), inflight: new Map(), keepMs: 120000, tapped: null },
  pinsCache: new Map(),
  pinsSeq: 0,
  msgMenu: null,
  lastEditable: null,
  taskPrioMenu: null,
  composeErrorKind: null,
  unreadMenu: null,       // Task #26: { back } while the Unread quick list is open
  unreadNoteTimer: null,
  unreadRefocus: null,    // the outside click still waiting to give focus back ({ cancel })
};

// gen changes whenever the window is replaced (another chat, a jump, Back to latest): page loads and
// refreshes that started for an older window are dropped. quietUntil ignores the scroll events our
// own scrolling causes, so only the reader's scrolling loads more history.
// replacing: a window read is in flight; event refreshes wait for it (reloadAfter) instead of
// reading the old window and committing first.
function freshWindow(gen) {
  return { gen: gen || 0, hasBefore: false, hasAfter: false, total: null, loadingBefore: false, loadingAfter: false,
    earlierLoaded: false, error: '', quietUntil: 0, replacing: false, reloadAfter: false, cached: false, loadError: false,
    view: null };            // { anchorId, offset, atBottom }: where the reader is, kept for the cache
}
S.win = freshWindow(0);
const JUMP_MS = 1800;                 // the highlight pulse on a message reached by a jump
const TASK_JUMP_MS = 2000;

// =============================================================================
// DOM helpers
// =============================================================================

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on')) { if (typeof v === 'function') el.addEventListener(k.slice(2), v); }
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

const SVG_NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  bundle: 'M4 7.5l8-4 8 4v9l-8 4-8-4zM4 7.5l8 4 8-4M12 11.5v9',
  patch: 'M6.5 3.5h7.5l4 4v13h-11.5zM14 3.5v4h4M9.5 12h5M12 9.5v5M9.5 17.5h5',
  txt: 'M6.5 3.5h7.5l4 4v13h-11.5zM14 3.5v4h4M9.5 11.5h5M9.5 14.5h5M9.5 17.5h3',
  download: 'M12 4v11M7 10.5l5 5 5-5M5 19.5h14',
  copy: 'M9 9h10.5v10.5H9zM5 15V4.5h10.5',
  close: 'M5 5l14 14M19 5L5 19',
  plus: 'M12 5.5v13M5.5 12h13',
  pin: 'M9 4h6l-1 5 3 3H7l3-3-1-5zM12 15v5',
  back: 'M15 6l-6 6 6 6',
  chevron: 'M9 6l6 6-6 6',
  bell: 'M6 16V11a6 6 0 0112 0v5l1.5 2h-15L6 16zM10 20.5a2.2 2.2 0 004 0',
  chat: 'M5 5.5h14v10H10.5L5 19.5z',
  people: 'M9 11a3 3 0 100-6 3 3 0 000 6zM3.5 19c.6-3 2.8-4.5 5.5-4.5s4.9 1.5 5.5 4.5M16 11a2.5 2.5 0 100-5M17.5 14.6c1.7.5 2.8 2 3 4.4',
  project: 'M3.5 7h6.5l2 2h8.5v9.5h-17z',
  task: 'M5 5h14v14H5zM8.5 12l2.5 2.5 4.5-5',
  wake: 'M13 3L5 13.5h6L10 21l9-11h-6z',
  search: 'M11 18a7 7 0 100-14 7 7 0 000 14zM20 20l-4.2-4.2',
  up: 'M12 19V5M6 11l6-6 6 6',
  more: 'M6 12h.01M12 12h.01M18 12h.01',
  archive: 'M4 5.5h16v4H4zM5.5 9.5V19h13V9.5M10 13h4',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  edit: 'M4 20h4l10.5-10.5-4-4L4 16v4zM13.5 6.5l4 4',
  newTab: 'M14 4h6v6M10 14L20 4M18 14v5a1 1 0 01-1 1H5a1 1 0 01-1-1V7a1 1 0 011-1h5',
  reply: 'M9 14L4 9l5-5M4 9h10.5a5.5 5.5 0 010 11H12',
  star: 'M12 3.5l2.6 5.3 5.9.8-4.2 4.1 1 5.8L12 16.7 6.7 19.5l1-5.8-4.2-4.1 5.9-.8z',
  at: 'M16 12a4 4 0 11-8 0 4 4 0 018 0zm0 0v1.5a2.5 2.5 0 005 0V12a9 9 0 10-4.5 7.8',
  hash: 'M5 9h14M5 15h14M10 4L8 20M16 4l-2 16',
  comment: 'M5 5.5h14v10H10.5L5 19.5zM8.5 9.5h7M8.5 12.5h4.5',
  react: 'M12 21a9 9 0 100-18 9 9 0 000 18zM8.5 14s1.5 2 3.5 2 3.5-2 3.5-2M9 9.5h.01M15 9.5h.01',
  activity: 'M3 12h4l2.5-6 4 12 2.5-6H21',
  eye: 'M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12zM12 14.5a2.5 2.5 0 100-5 2.5 2.5 0 000 5z',
  eyeOff: 'M3 3l18 18M10.6 10.6a2.5 2.5 0 003.5 3.5M6.7 6.8C4.3 8.4 2.5 12 2.5 12s3.5 6.5 9.5 6.5c1.9 0 3.6-.6 5-1.5M9.9 5.7A9.7 9.7 0 0112 5.5c6 0 9.5 6.5 9.5 6.5a16.5 16.5 0 01-2.4 3.2',
  list: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  quote: 'M6.5 3.5h7.5l4 4v13h-11.5zM14 3.5v4h4M9.5 12h5M9.5 15.5h5',
  rotateCcw: 'M4 10a8 8 0 112 5.3M4 4v6h6',
  info: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 16v-4.5M12 8.5h.01',
  image: 'M4 5.5h16a1.5 1.5 0 011.5 1.5v10a1.5 1.5 0 01-1.5 1.5H4A1.5 1.5 0 012.5 17V7A1.5 1.5 0 014 5.5zM8.5 10a1.25 1.25 0 100-2.5 1.25 1.25 0 000 2.5zM3 16l4.8-4.5 3.6 3.3 3-2.6L21 17',
  expand: 'M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7',
  insert: 'M10 4h4M12 4v16M10 20h4',
  grip: 'M9 5h.01M15 5h.01M9 12h.01M15 12h.01M9 19h.01M15 19h.01',
};
function icon(name, size) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', String(size || 16));
  svg.setAttribute('height', String(size || 16));
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const p = document.createElementNS(SVG_NS, 'path');
  p.setAttribute('d', ICONS[name]);
  p.setAttribute('fill', 'none');
  p.setAttribute('stroke', 'currentColor');
  p.setAttribute('stroke-width', '2');
  p.setAttribute('stroke-linecap', 'round');
  p.setAttribute('stroke-linejoin', 'round');
  svg.append(p);
  return svg;
}
function rosterGrip() {
  return h('span', { class: 'roster-grip', 'aria-hidden': 'true' }, icon('grip', 12));
}

function ctxIcon(name, opts) {
  const svg = icon(name, 15);
  if (opts && opts.filled && svg.firstChild) svg.firstChild.setAttribute('fill', 'currentColor');
  return h('span', { class: 'ctx-ico' + (opts && opts.active ? ' is-active' : ''), 'aria-hidden': 'true' }, svg);
}

function prov(name, size, title) {
  if (!MOD.brand) return null;
  return MOD.brand.provider(name, size || 14, { title: title === undefined ? null : title });
}

function providerName(p) { return MOD.brand ? MOD.brand.providerName(p) : String(p || 'Other'); }

function now() { return Date.now() / 1000; }

function ago(ts) {
  if (!ts) return 'never';
  const s = Math.max(0, Math.round(now() - ts));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

function span(ts) {
  const s = Math.max(0, Math.round(now() - ts));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} d`;
}

// Text node that the 15-second tick updates in place (spec 3.2 rule 5).
function agoNode(ts, prefix) {
  return h('span', { class: 'ago', 'data-ago': ts || 0, 'data-prefix': prefix || '' }, (prefix || '') + ago(ts));
}

const shortTime = B.shortTime;

function fullTime(ts) {
  return ts ? new Intl.DateTimeFormat([], { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(ts * 1000)) : '';
}

function preciseTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const t = new Intl.DateTimeFormat([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(d);
  return `${t}.${String(d.getMilliseconds()).padStart(3, '0')}`;
}

function fmtNum(n, digits) {
  return new Intl.NumberFormat([], { maximumFractionDigits: digits == null ? 0 : digits }).format(n);
}

// 22.5 / 32 GB, 492 / 1858 GB: no digit grouping, one decimal under 100.
function fmtGB(n) {
  return new Intl.NumberFormat([], { maximumFractionDigits: n < 100 ? 1 : 0, useGrouping: false }).format(n);
}

function fmtBytes(n) {
  if (n == null) return 'unknown';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = Number(n); let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${fmtNum(v, v < 10 && i ? 1 : 0)} ${units[i]}`;
}

function fmtMs(ms) {
  if (ms == null) return 'n/a';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${fmtNum(s, 1)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

function isTyping(el) {
  return !!el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName));
}

function anyDialogOpen() { return !!document.querySelector('dialog[open]'); }

// Body text: Markdown + KaTeX through markdown.js. If that module failed to load, fall back to
// plain text with https links only, so a conversation is still readable.
// opts: { mentions: [handles] to highlight, questions: fn(spec, index) for lyra-questions cards }.
function renderBody(text, opts) {
  if (MOD.md) {
    const out = MOD.md.render(text, opts || {});
    if (out && out.querySelector && out.querySelector('.md-math-fallback[data-tex]')) {
      scheduleMathUpgrade();
    }
    if (S.role === 'owner' && !citationsLoaded && /\bM\d+\b/.test(String(text || ''))) {
      ensureMemoryCitations().catch(() => {});
    }
    return out;
  }
  const frag = document.createDocumentFragment();
  const rx = /(https:\/\/[^\s<>"')\]]+)/g;
  let last = 0; let m;
  const src = String(text || '');
  while ((m = rx.exec(src)) !== null) {
    if (m.index > last) frag.append(document.createTextNode(src.slice(last, m.index)));
    frag.append(h('a', { href: m[1], target: '_blank', rel: 'noopener noreferrer', text: m[1] }));
    last = rx.lastIndex;
  }
  if (last < src.length) frag.append(document.createTextNode(src.slice(last)));
  return frag;
}

// An agent's avatar anywhere on the board opens its agent menu on right-click (William's request, Task #32).
// Project people carry no kind, so tag every non-owner principal (an integer id); the right-click resolves it
// against admitted agents. Project faces ('project-<id>', square) are never tagged: their rows keep their own menu.
function tagAgentAvatar(el, p) {
  if (!isGuest() && p && p.kind !== 'owner' && p.kind !== 'guest' && Number.isInteger(p.id) && el && el.setAttribute) el.setAttribute('data-agent-avatar-id', String(p.id));
  return el;
}

// Task #242: bronze coin for read-own MCP seats
let readOwnSet = null, readOwnSrc = null;
function readsOwnOnly(p) {
  const ids = S.board && S.board.read_own_ids;
  if (!ids || !p || p.id == null) return false;
  if (readOwnSrc !== ids) { readOwnSrc = ids; readOwnSet = new Set(ids); }
  return readOwnSet.has(p.id);
}

function avatar(p, size, opts) {
  if (!(opts && 'bronze' in opts) && readsOwnOnly(p)) opts = Object.assign({}, opts, { bronze: true });
  const square = !!(opts && opts.shape === 'square');
  const el = MOD.av ? MOD.av.el(p, size, opts || {})
    : h('span', { class: 'avatar avatar-' + (size || 'md') + (square ? ' is-square' : ''),
      'aria-hidden': 'true' }, (p && (p.display_name || p.handle) || '?').slice(0, 1).toUpperCase());
  return square ? el : tagAgentAvatar(el, p);
}

// LyraAvatar.stack() draws the first two people in order; tag each, so either one opens its own agent menu.
function avatarStack(people, size) {
  const wrap = MOD.av.stack(people, size, { optsFor: p => (readsOwnOnly(p) ? { bronze: true } : null) });
  Array.from(wrap.children).forEach((c, i) => tagAgentAvatar(c, (people || [])[i]));
  return wrap;
}

// Task #27: an agent's role ("Consul", later "Senator") is the mark on its avatar wherever the avatar shows
// (avatar.js reads principal.role); as text it stays in the agent's drawer and on the Senate page.
function roleName(p) {
  if (MOD.av) return MOD.av.roleLabel(p && p.role);
  const t = B.roleTag(p && p.role);
  return t ? t.text : '';
}

// Task #24: a project's avatar is a rounded square (people stay round). Until the owner picks one it shows
// the project's initials on a color keyed to its id, so renaming never changes the color.
function projectFace(p) {
  return { id: 'project-' + (p && p.id), display_name: (p && p.name) || 'Project', avatar: (p && p.avatar) || null };
}

function projectAvatar(p, size, opts) {
  return avatar(projectFace(p), size, Object.assign({}, opts || {}, { shape: 'square' }));
}

// A task's latest activity: its own last change (status, fields), its newest timeline line, or the newest message in
// its task chat, whichever is latest. The board has all three, so no server change is needed (Task #33). A new
// message's SSE event refreshes the board and the conversations together, so Projects re-sorts on its own.
function taskActivity(t) {
  const c = t.conversation_id != null ? (S.convs || []).find((x) => x.id === t.conversation_id) : null;
  return Math.max(t.updated_at || 0, (t.current_work && t.current_work.created_at) || 0,
    (c && c.last && c.last.created_at) || 0, t.created_at || 0);
}

function byTaskActivity(a, b) { return taskActivity(b) - taskActivity(a) || b.id - a.id; }

function projectById(id) {
  return ((S.board && S.board.projects) || []).find((p) => p.id === id) || null;
}

// The project a project chat belongs to (board data; before the board loads, the chat's own title).
function convProject(c) {
  return projectById(c.project_id) || { id: c.project_id, name: c.title || 'Project', avatar: null };
}

function onDemand(p) { return p?.connector === 'mcp' || p?.effective_status === 'on-demand'; }
function mcpLabel(p) { return p.runtime?.trim() || 'Remote MCP'; }

function presenceDot(a) {
  if (!a || (a.status && a.status !== 'admitted')) return null;
  const p = a.presence || {};
  if (onDemand(p)) return 'on-demand';
  if (p.effective_status === 'detached') return 'detached';
  return p.online ? 'on' : 'off';
}

// --- toasts: short confirmations and errors that float above everything else -------------
document.addEventListener('lyra-select-option-removed', () => toast('The selected option is no longer available.'));
function toast(text, kind, action, box = $('toasts')) {
  const t = h('div', { class: 'toast' + (kind ? ' is-' + kind : ''), role: kind === 'bad' ? 'alert' : action ? 'status' : null },
    h('span', { class: 'toast-text', text }),
    action ? h('button', { type: 'button', class: 'toast-action', onclick: () => {
      t.remove(); action.run();
    } }, action.label) : null,
    h('button', { type: 'button', class: 'toast-close', 'aria-label': 'Dismiss', onclick: () => t.remove() }, '×'));
  box.append(t);
  while (box.children.length > 3) box.firstChild.remove();
  setTimeout(() => { t.classList.add('is-leaving'); setTimeout(() => t.remove(), 200); }, kind === 'bad' || action ? 6000 : 3200);
  return t;
}

// =============================================================================
// API and session
// =============================================================================

// extra: { signal } to cancel, or { timeoutMs } to bound a request that might stall.
function anySignal(signals) {
  if (AbortSignal.any) return AbortSignal.any(signals);
  const ac = new AbortController();
  for (const s of signals) {
    if (s.aborted) { ac.abort(); break; }
    s.addEventListener('abort', () => ac.abort(), { once: true });
  }
  return ac.signal;
}

async function api(method, path, body, headers = {}, extra = {}) {
  const opts = { method, credentials: 'same-origin', headers };
  if (body instanceof File) opts.body = body;
  else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  // Every request belongs to the current session: signing out aborts whatever is still running.
  let timer = null;
  const session = S.session;
  const signals = [session.signal];
  if (extra.signal) signals.push(extra.signal);
  if (extra.timeoutMs) {
    const ac = new AbortController();
    signals.push(ac.signal);
    timer = setTimeout(() => ac.abort(), extra.timeoutMs);
  }
  opts.signal = signals.length === 1 ? signals[0] : anySignal(signals);
  let res;
  try { res = await fetch(path, opts); } finally { clearTimeout(timer); }
  if (MOD.lazy && res && res.headers) {
    const build = res.headers.get('X-Lyra-Build');
    if (build) MOD.lazy.observeBuild(build);
  }
  let data = {};
  try { data = await res.json(); } catch (e) { if (e.name === 'AbortError') throw e; }
  // Body decoding can finish after sign-out. That response belongs to the old session.
  if (session !== S.session) throw new DOMException('Session ended.', 'AbortError');
  if (res.status === 401 && S.me && !path.startsWith('/api/v1/auth/')) showLogin(isGuest());
  if (!res.ok) {
    const err = new Error(data.message || data.error || `HTTP ${res.status}`);
    err.status = res.status; err.data = data;
    throw err;
  }
  return data;
}

function isGuest() { return S.role === 'guest'; }

const _zapClear = (ids, hide) => ids.forEach((id) => { const el = $(id); if (el) { clear(el); if (hide) el.hidden = true; } });
const _zapVal = (ids) => ids.forEach((id) => { if ($(id)) $(id).value = ''; });
const _zapText = (ids, hide) => ids.forEach((id) => { const el = $(id); if (el) { el.textContent = ''; if (hide) el.hidden = true; } });
const _zapHide = (ids) => ids.forEach((id) => { if ($(id)) $(id).hidden = true; });

function resetProjectDialog() {
  if (typeof projectDialogSeq !== 'undefined') projectDialogSeq += 1;
  if (typeof editingProject !== 'undefined') editingProject = null;
  $('project-form')?.reset();
  _zapVal(['pf-name', 'pf-desc']);
  _zapClear(['pf-status', 'pf-members', 'pf-avatar-face']);
  if (typeof memberPickers !== 'undefined') memberPickers.delete('pf-members');
  _zapHide(['pf-avatar-row']);
  $('pf-avatar')?.removeAttribute('aria-label');
  _zapText(['pf-error']);
}

function resetTaskDialog() {
  if (typeof taskDialogSeq !== 'undefined') taskDialogSeq += 1;
  if (typeof taskDialogOpenSeq !== 'undefined') taskDialogOpenSeq = null;
  if (typeof pendingTaskEdit !== 'undefined') pendingTaskEdit = null;
  if (typeof editingTask !== 'undefined') editingTask = null;
  if (typeof editingTaskVersion !== 'undefined') editingTaskVersion = null;
  if (typeof taskProject !== 'undefined') taskProject = null;
  if (typeof conflictTask !== 'undefined') conflictTask = null;
  if (typeof taskSavingSeq !== 'undefined') taskSavingSeq = null;
  if (typeof stopTaskAssignment === 'function') stopTaskAssignment();
  $('task-form')?.reset();
  _zapVal(['tf-title', 'tf-desc', 'tf-blocked']);
  _zapClear(['tf-status', 'tf-priority', 'tf-assignees', 'tf-conflict-fields']);
  if (typeof memberPickers !== 'undefined') memberPickers.delete('tf-assignees');
  _zapHide(['tf-blocked-wrap', 'tf-conflict']);
  _zapText(['tf-project', 'tf-error']);
}

let previousPrincipal = null, signingOut = null;
function showLogin(ended = false) {
  const guest = isGuest();
  const guestAccessEnded = guest && ended && signingOut !== S.session;
  signingOut = null;
  if (S.me) previousPrincipal = S.me.principal_id;
  if (guest) history.replaceState(null, '', '/guest');
  workInspector?.reset?.();
  window.LyraImgPop?.reset?.();
  for (const d of document.querySelectorAll('dialog[open]')) d.close();
  closeWorkPop();
  document.querySelectorAll('select').forEach((sel) => sel.dispatchEvent(new Event('lyra-select-dismiss', { bubbles: true })));
  resetProjectDialog();
  resetTaskDialog();
  closeThreadSearch(false, true);
  cancelDetails();
  if (typeof clearMemberSettings === 'function') clearMemberSettings();
  if (typeof memberDrawer !== 'undefined') memberDrawer = null;
  if (S.me) clearQuestionDrafts();
  S.role = null; S.me = null; delete document.body.dataset.role;
  S.lastEventId = S.seenEventId = S.convsEventId = null; S.board = S.conv = S.msgsConvId = S.replyTo = null;
  S.conn.downSince = null; S.conn.replayEnds = 0;
  S.msgs = []; S.convs = []; S.people = []; S.staged = []; S.optimistic = []; S.needs = []; S.needsKeys = null; S.needsKey = null;
  S.convArchive = freshConvArchive(); S.convFetches.clear();
  S.readInFlight = {};
  S.questions = []; S.questionKeys = null; S.questionFetch.noticeKeys = null; S.questionsExpanded = false; S.currentQuestionKey = null;
  closeResolvedQuestionNotices(new Set());
  cancelComposerFocus(); S.navigation++; S.win = freshWindow(S.win.gen + 1); S.qcards.clear(); resetNoticeStream(); S.noticeWatermarks.clear();
  _zapClear(['messages', 'conv-list', 'projects', 'roster-groups', 'conv-header', 'guest-identity']);
  renderTaskStrip(null);
  _zapVal(['compose-body', 'compose-files', 'qs-input', 'members-filter', 'av-name', 'av-file']);
  setComposeError('');
  _zapText(['compose-fit', 'compose-route', 'compose-image-note'], true);
  if ($('compose-route')) { delete $('compose-route').dataset.tip; delete $('compose-route').dataset.route; }
  // Drafts and view state stay in localStorage (namespaced per account), so the same account restores cleanly.
  // The ended session's work stops: no resync retries, no requests still in flight.
  stopEvents();
  closeTransientMenusForZoom();
  _zapClear(['compose-attachments', 'conv-menu', 'agent-menu', 'msg-menu', 'ref-choice-menu', 'task-prio-menu', 'unread-menu', 'toasts', 'org-memory-host', 'sv-kind', 'sv-status', 'lifecycle-body', 'members-heading', 'members-subtitle', 'members-options', 'members-notice', 'members-body', 'av-preview-face']);
  _zapClear(['reply-to', 'guest-needs', 'needs', 'pinned-bar', 'pinned-popover', 'qs-pager', 'qs-list', 'av-mcp'], true);
  if ($('qs-list')) $('qs-list').hidden = false;
  _zapHide(['pinned-backdrop', 'members-add-tray']);
  $('hash-menu')?.querySelectorAll('.hash-menu-header span, .hash-menu-header code').forEach((n) => { n.textContent = ''; });
  _zapText(['unread-note', 'sv-error', 'host-dialog-host', 'host-error', 'pool-dialog-detected', 'pool-dialog-error', 'av-preview-name', 'av-preview-handle', 'av-error']);
  if (window.LyraGuestAdmin && document.getElementById('guest-admin-content')) window.LyraGuestAdmin.clear();
  favorites.reset();
  S.focusedAgentId = null;
  S.lastEditable = null;
  rosterReorderUI?.cancelDrag();
  viewportZoomUI?.reset({ silent: true }); S.zoomScale = 1;
  Object.assign(S, { rosterDrag: { active: false }, rosterRenderPending: false, rosterReorderMode: false, rosterOrderSaving: 0, rosterOrderPending: null, rosterOrderGen: (S.rosterOrderGen || 0) + 1, rosterOrderConfirmed: null, pendingRosterFocusKey: null });
  $('pane-agents')?.classList.remove('is-reorder-mode');
  S.dmPage = 1; S.pinnedPage = 1; S.teamPage = 1; S.groupPage = 1; S.taskPages = {};
  S.controlPage = 1; S.projectsPage = 1; S.needsPage = 1;
  S.poolsPage = 1; S.poolsLoosePage = 1; S.poolMemberPages = {}; S.pendingProjectPageId = null; S.revokedAdminPage = 1;
  S.agentPages = { hosts: 1, groups: {}, pools: {}, revoked: 1 };
  S.qs.page = 1; S.qs.sel = 0;
  S.qs.msgSeq = (S.qs.msgSeq || 0) + 1;
  clearTimeout(S.qs.msgTimer);
  if (S.qs.msgAbort) { S.qs.msgAbort.abort(); S.qs.msgAbort = null; }
  S.qs.msgs = []; S.qs.msgQ = '';
  S.servers.page = 1; S.servers.loaded = S.servers.loading = false; S.servers.seq += 1;
  senateLoadSeq += 1;
  senateLoading = false;
  senateCharterSeq += 1;
  showCodeSeq += 1;
  orgMemoryOpenSeq += 1;
  if (MOD.senate) MOD.senate.resetSession();
  else {
    _zapClear(['invite-code'], true);
    if ($('senate-status')) {
      clear($('senate-status'));
      delete $('senate-status').dataset.shape;
      $('senate-status').classList.remove('has-consul');
    }
    _zapClear(['invites', 'storage', 'servers-list', 'servers-detail']);
    _zapText(['invites-count', 'servers-error']);
  }
  paneRenderKeys.delete($('pane-senate'));
  if (typeof TH !== 'undefined') { TH.page = null; }
  if (recentViews) recentViews.seed(null);
  if (jumplist) jumplist.clear();
  if (chatTabs) chatTabs.clear();
  cancelChatTabDrag(false);
  activeChatTabKey = null;
  convScrollPos.clear();
  lastScrolledChatTabKey = null;
  renderChatTabs();
  clearProjectMemory();
  projectDetails = null;
  storageSnapshot = null;
  clearSenateNotebooks();
  safeResetMemoryCitations();
  const omToasts = $('org-memory-dialog')?.querySelector('.toasts');
  if (omToasts) clear(omToasts);
  window.LyraMemoryNotebook?.clearAllDrafts();
  resetRefTipCaches();
  closeRefChoiceMenu(false);
  hashChips.reset();
  if (commentsUI) commentsUI.resetConv();
  if (pinsUI) pinsUI.reset();
  S.pinsCache.clear();
  S.pinsSeq += 1;
  S.cache.clear();                            // transcripts never outlive the session
  S.rx.writes.clear(); S.rx.probe.clear(); S.rx.shown.clear(); S.rx.inflight.clear(); S.rx.tapped = null;
  const r = S.resync;
  clearTimeout(r.timer);
  clearTimeout(r.replayTimer);
  r.pending = false; r.inflight = false; r.again = false; r.attempt = 0; r.initial = false; r.mode = null; r.replayTimer = null; r.dirty = null;
  clearTimeout(S.pending.timer);
  S.pending.dirty = emptyDirty();
  S.session.abort();
  S.pendingUploads.clear();
  S.session = new AbortController();
  editingServer = editingHost = null;
  $('server-form')?.reset();
  $('host-form')?.reset();
  $('pool-rename-form')?.reset();
  $('avatar-form')?.reset();
  if ($('lifecycle-body')) delete $('lifecycle-body').dataset.messageId;
  if ($('avatar-dialog')?.open) $('avatar-dialog').close();
  if ($('pool-dialog') && $('pool-dialog').open) $('pool-dialog').close();
  if (typeof AV_PENDING !== 'undefined') AV_PENDING.clear();
  if (typeof AV_CONFIRMED !== 'undefined') AV_CONFIRMED.clear();
  if (agentMemoryDrawer) agentMemoryDrawer.reset();
  S.agentDiagOpen.clear();
  AV.session += 1;
  AV.target = AV.draft = null;
  endTaskHistory();                           // never left open over the sign-in card (it sits in the top layer)
  $('main').hidden = true;
  $('login').hidden = false;
  showLoginState(loginFromUrl(), true);
  if (guestAccessEnded) {
    $('login-error').textContent = 'Your guest access ended. Ask the owner for a new invite code.';
    $('login-error').hidden = false;
  }
}

function renderIdentityChip() {
  const chip = $('guest-identity');
  const face = viewer();
  const hint = face.display_name + ', ' + face.kind + (mqPhone.matches ? '. Open account.' : '. Change your avatar.');
  chip.hidden = false;
  chip.disabled = !S.board && !mqPhone.matches;
  chip.setAttribute('aria-label', hint);
  chip.dataset.tip = hint;
  chip.replaceChildren(avatar(face, 'sm'), h('span', {class: 'me-name', text: face.display_name}));
  if ($('avatar-dialog').open && $('avatar-dialog').dataset.view === 'account') {
    if (!AV.target && S.board) {
      AV.target = face;
      $('av-name-field').hidden = $('av-name').disabled = isGuest();
      syncAvatarLayout();
    } else renderAccountProfile();
  }
}
$('guest-identity').addEventListener('click', () => startAvatarDialog('self', S.board ? viewer() : null));

async function boot(fromSignin = false) {
  const seq = loginAttempt;
  let snapshot;
  try {
    const savedConv = location.pathname === '/guest' ? null : ownerStore?.view.load().selectedConvId;
    const savedTabIds = location.pathname === '/guest' || !ownerChatTabs ? []
      : ownerChatTabs.list()
          .filter((t) => t && t.type === 'conv' && t.id != null && (savedConv == null || Number(t.id) !== Number(savedConv)))
          .map((t) => t.id).slice(0, 8);
    const readStartedAt = performance.now();
    let identity;
    try {
      let query = savedConv == null ? '' : '&conv_id=' + encodeURIComponent(savedConv);
      if (savedTabIds.length) query += '&tab_ids=' + encodeURIComponent(savedTabIds.join(','));
      snapshot = await api('GET', '/api/v1/bootstrap?compact=1' + query);
      identity = snapshot.user;
      snapshot.readStartedAt = readStartedAt;
    } catch (e) {
      if (e.status === 401 || e.name === 'AbortError') throw e;
    }
    // A transient bootstrap failure can still use the ordinary refresh paths.
    if (!identity) {
      snapshot = null;
      identity = (await api('GET', '/api/v1/auth/me')).user;
    }
    if (seq !== loginAttempt) return;
    S.me = identity;
    S.role = S.me.role === 'guest' ? 'guest' : 'owner';
    document.body.dataset.role = S.role;
    store = isGuest() && MOD.store ? MOD.store.create(null, { namespace: 'guest-' + S.me.principal_id }) : ownerStore;
    recentViews = isGuest() && MOD.recent ? MOD.recent.create(null, { namespace: 'guest-' + S.me.principal_id }) : ownerRecent;
    chatTabs = isGuest() && MOD.recent && MOD.recent.createChatTabs
      ? MOD.recent.createChatTabs(null, { namespace: 'guest-' + S.me.principal_id, maxTabs: 8 }) : ownerChatTabs;
    $('qs-input').placeholder = isGuest() ? 'Jump to a chat, section or message…' : 'Jump to an agent, chat, section or message…';
    $('qs-input').setAttribute('aria-label', isGuest() ? 'Search conversations, sections and messages' : 'Search agents, conversations, sections and messages');
    renderIdentityChip();
    if (isGuest()) {
      const selectors = ['.tab-agents', '#tab-questions', '.tab[data-tab=senate]', '.tab[data-tab=guests]', '#pane-agents',
        '#pane-senate', '#pane-guests', '#sidebar-toggle', '#agent-menu',
        '#work-drawer', '#agent-memory-dialog', '#pool-dialog', '#host-menu', '#compose-mode', '#compose-mode-static'];
      for (const node of document.querySelectorAll(selectors.join(','))) ownerControls.append(node);
    }
  } catch (e) {
    if (seq !== loginAttempt) return;
    showLogin();
    if (fromSignin) showSigninError(e);
    return;
  }
  $('login').hidden = true;
  $('main').hidden = false;
  try {
    await refreshAll(true, snapshot);
    if (seq !== loginAttempt) return;
    if (currentTab() === 'guests') openGuestAdmin();
    scheduleIdlePrefetch();
  } catch (e) {
    if (seq !== loginAttempt || e.status === 401) return;
    // No snapshot yet: retry with backoff, and restore the open conversation once it loads.
    startResync(null, { initial: true, failedOnce: true });
  }
  connectEvents();
}

// --- sign-in page: the open-source self-host prompt -----------------------------------------------

// Copy to the clipboard; without the async Clipboard API (plain HTTP on a LAN), a hidden textarea. The
// textarea takes focus to be selected, so focus goes back to where it was (a menu item, a button) after.
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch (_e) { /* fall back below */ }
  const back = document.activeElement;
  const ta = h('textarea', { class: 'copy-buffer', readonly: true, 'aria-hidden': 'true' });
  ta.value = text;
  (document.activeElement?.closest('dialog[open]') || document.body).append(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (_e) { ok = false; }
  ta.remove();
  if (back && back !== document.body && back.isConnected && typeof back.focus === 'function') back.focus({ preventScroll: true });
  return ok;
}

$('selfhost-copy').addEventListener('click', async () => {
  const status = $('selfhost-status');
  clearTimeout(S.copyTimer);
  const ok = await copyText($('selfhost-prompt').textContent);
  status.textContent = ok ? 'Copied' : 'Select the prompt and copy it';
  status.classList.toggle('is-ok', ok);
  if (!ok) {
    const range = document.createRange();
    range.selectNodeContents($('selfhost-prompt'));
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
  S.copyTimer = setTimeout(() => { status.textContent = ''; status.classList.remove('is-ok'); }, 2400);
});

const loginStates = {
  owner: ['Sign in to the board.', 'Sign in'],
  login: ['Sign in to the projects shared with you.', 'Sign in'],
  invite: ['Create your guest account with the invite code from the owner.', 'Create account and sign in'],
  reset: ['Set a new password with the reset code from the owner.', 'Set new password'],
};
let loginState = 'owner';
let loginAttempt = 0;
function loginFromUrl() {
  const url = new URL(location.href);
  if (url.pathname !== '/guest') return 'owner';
  if (url.searchParams.has('invite') || url.hash === '#invite') return 'invite';
  return url.hash === '#reset' ? 'reset' : 'login';
}
function showLoginState(state, fromAddress = false, push = false) {
  loginState = state;
  ++loginAttempt;
  const owner = state === 'owner', invite = state === 'invite', reset = state === 'reset', code = invite || reset;
  if (!fromAddress) {
    const url = owner ? '/' : '/guest' + (code ? '#' + state : '');
    if (push) history.pushState(null, '', url);
    else history.replaceState(null, '', url);
  }
  $('login-sub').textContent = loginStates[state][0];
  $('login-submit').textContent = loginStates[state][1];
  $('login-submit').disabled = false;
  $('login-error').hidden = $('login-notice').hidden = true;
  $('login-error').textContent = $('login-notice').textContent = '';
  for (const b of document.querySelectorAll('[data-login-role]')) {
    const selected = b.dataset.loginRole === (owner ? 'owner' : 'guest');
    b.setAttribute('aria-checked', String(selected));
    b.tabIndex = selected ? 0 : -1;
  }
  $('login-links').hidden = owner;
  for (const b of $('login-links').children) b.hidden = (b.dataset.loginState === 'login') !== code;
  $('login-code-field').hidden = $('login-code').disabled = !code;
  $('login-code').required = code;
  $('login-code-field').firstElementChild.textContent = reset ? 'Reset code' : 'Invite code';
  $('login-code').value = invite && fromAddress ? new URL(location.href).searchParams.get('invite') || '' : '';
  $('login-user-field').hidden = $('login-user').disabled = reset;
  $('login-user-field').firstElementChild.textContent = invite ? 'Choose a username' : 'Username';
  $('login-pass-label').textContent = invite ? 'Choose a password' : reset ? 'New password' : 'Password';
  $('login-pass').value = '';
  $('login-pass').autocomplete = code ? 'new-password' : 'current-password';
  $('login-pass').minLength = code ? 10 : 0;
  $('login-pass-hint').hidden = !code;
  $('login-remember-field').hidden = reset;
  const first = [$('login-code'), $('login-user'), $('login-pass')].find(x => !x.disabled && !x.value);
  first.focus();
}
for (const b of document.querySelectorAll('[data-login-role]')) {
  b.addEventListener('click', () => showLoginState(b.dataset.loginRole === 'owner' ? 'owner' : 'login'));
  b.addEventListener('keydown', ev => {
    if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
    ev.preventDefault();
    showLoginState(b.dataset.loginRole === 'owner' ? 'login' : 'owner');
    document.querySelector('.login-as [aria-checked=true]').focus();
  });
}
for (const b of $('login-links').children) b.addEventListener('click', () => showLoginState(b.dataset.loginState, false, true));
window.addEventListener('popstate', () => { if (!$('login').hidden) showLoginState(loginFromUrl(), true); });
window.addEventListener('hashchange', () => {
  if (!$('login').hidden && loginFromUrl() !== loginState) showLoginState(loginFromUrl(), true);
});
function showSigninError(e) {
  const code = e.data && e.data.error;
  const messages = { bad_credentials: 'Username or password is incorrect.',
    invalid_code: loginState === 'reset' ? 'That reset code has expired or was already used. Ask the owner for a new code.'
      : 'That code has expired or was already used. Ask the owner for a new invite.' };
  $('login-error').textContent = messages[code] || (e.name === 'AbortError'
    ? 'Sign-in was interrupted. Please try again.' : e.message || 'Sign-in failed. Please try again.');
  $('login-error').hidden = false;
  $('login-pass').value = '';
  const user = $('login-user');
  if (code === 'invalid_code') $('login-code').focus();
  else if (code === 'bad_username' || (!user.disabled && !user.value)) user.focus();
  else $('login-pass').focus();
}

$('login-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if ($('login-submit').disabled) return;
  const state = loginState, seq = ++loginAttempt;
  $('login-error').hidden = $('login-notice').hidden = true;
  $('login-submit').disabled = true;
  try {
    const path = state === 'owner' ? '/api/v1/auth/login' : '/api/v1/auth/guest/' + (state === 'invite' ? 'signup' : state);
    const data = { password: $('login-pass').value };
    if (state !== 'reset') Object.assign(data, { username: $('login-user').value, remember: $('login-remember').checked });
    if (state === 'invite' || state === 'reset') data.code = $('login-code').value;
    const result = await api('POST', path, data);
    if (seq !== loginAttempt) return;
    $('login-pass').value = $('login-code').value = '';
    if (state === 'reset') {
      showLoginState('login');
      $('login-notice').textContent = 'Password changed. Sign in with your new password.';
      $('login-notice').hidden = false;
      return;
    }
    const entry = state === 'owner' ? '/' : '/guest';
    if (location.pathname !== entry || location.hash || new URL(location.href).searchParams.has('invite'))
      history.replaceState(null, '', entry);
    // Another account starts with a fresh document, including its event handlers and controls.
    if (previousPrincipal != null && previousPrincipal !== result.user.principal_id) {
      history.replaceState({ lyraSigninReload: true, previousState: history.state }, '');
      location.reload();
    } else await boot(true);
  } catch (e) {
    if (seq === loginAttempt) showSigninError(e);
  } finally { if (seq === loginAttempt) $('login-submit').disabled = false; }
});

async function signOut() {
  const session = S.session;
  if (signingOut === session) return;
  signingOut = session;
  try { await api('POST', '/api/v1/auth/logout', {}); } catch (_e) { /* ignore */ }
  // A guest's stream or a 401 can already have shown the form before this POST returns.
  if (session === S.session) showLogin();
}
$('logout').addEventListener('click', signOut);
$('av-signout').addEventListener('click', () => {
  $('avatar-dialog').close();
  signOut();
});

// =============================================================================
// View state, theme, tabs and sidebar
// =============================================================================

function viewCtx() {
  const b = S.board || {};
  return {
    desktop: mqDesktop.matches,
    convIds: S.board ? S.convs.map((c) => c.id) : null,
    hasArchivedConvs: !!S.convArchive?.archived_count,
    agentIds: S.board ? (b.agents || []).map((a) => a.id) : null,
    humanIds: S.board && S.snap.people.committed > 0 ? (S.people || []).map((p) => p.id) : null,
    machineIds: S.board ? (b.hosts || []).map((x) => x.host).concat(['__unknown__']) : null,
    providerIds: null,
    poolIds: S.board ? (b.pools || []).map((p) => p.id) : null,
    projectIds: S.board ? (b.projects || []).map((p) => p.id) : null,
  };
}

let guestAdminSeq = 0;
async function openGuestAdmin() {
  if (isGuest()) return;
  const seq = ++guestAdminSeq;
  const openNow = () => window.LyraGuestAdmin.open(api, S.board?.projects || [], null, {
    onMessage: (g) => {
      const p = personById(g.guest_id) || {
        id: g.guest_id,
        handle: g.username,
        display_name: S.board?.guest_faces?.find((x) => x.id === g.guest_id)?.display_name || g.username,
        kind: 'guest',
        avatar: S.board?.guest_faces?.find((x) => x.id === g.guest_id)?.avatar || null,
        shared: [],
      };
      openWithHuman(p);
    },
  });
  if (window.LyraGuestAdmin) { openNow(); return; }
  const host = $('guest-admin-content');
  if (host) { clear(host); host.append(h('p', { class: 'muted', text: 'Loading guest admin\u2026' })); }
  try {
    if (MOD.lazy) await MOD.lazy.load('guest-admin');
  } catch (err) {
    if (seq === guestAdminSeq && currentTab() === 'guests') renderLazyError(host, () => openGuestAdmin(), err);
    return;
  }
  if (seq !== guestAdminSeq || isGuest() || currentTab() !== 'guests' || !window.LyraGuestAdmin) return;
  openNow();
}

function loadView() {
  S.view = store ? store.view.load(viewCtx()) : {
    activeTab: 'chats', agentGroupMode: 'machine', expandedAgentIds: [], expandedMachineIds: [],
    expandedProviderIds: [], expandedPoolIds: [], selectedConvId: null, pendingAgentId: null, pendingHumanId: null,
    activeProjectId: null, projectStatusFilter: 'all', taskStatusFilter: 'all', mobileChatView: 'list',
    projectView: 'list', convTab: 'dm', theme: null, sidebarCollapsed: false, sidebarWidth: SIDEBAR.initial, convListWidth: CONV_LIST.initial, projectListWidth: PROJ_LIST.initial, revokedExpanded: false, notify: false,
    quotaAlertDismissed: [], quotaAlertReportTimes: {}, mutedAgentIds: [], groupMentionsOnly: true, groupNotificationOverrides: {} };
}

function saveView() {
  if (!store || !S.view) return;
  // These preferences have independent writers. A navigation save in an older tab must leave them alone.
  const { notify, groupMentionsOnly, groupNotificationOverrides, quotaAlertDismissed, quotaAlertReportTimes,
    sidebarCollapsed, sidebarWidth, convListWidth, projectListWidth, revokedExpanded, rosterOrder, ...changes } = S.view;
  store.view.patch(changes);
}

function toggleIn(list, id) {
  const i = list.indexOf(id);
  if (i === -1) list.push(id); else list.splice(i, 1);
  saveView();
}

// --- theme -----------------------------------------------------------------

function effectiveTheme() {
  return S.view && S.view.theme ? S.view.theme : (mqDark.matches ? 'dark' : 'light');
}

function applyTheme() {
  if (MOD.brand) MOD.brand.applyTheme(S.view.theme);
  const dark = effectiveTheme() === 'dark';
  const t = $('themeToggle');
  t.setAttribute('aria-checked', String(dark));
  t.dataset.tip = dark ? 'Dark theme (switch to light)' : 'Light theme (switch to dark)';
  t.querySelector('.sr-only').textContent = 'Dark theme';
  if (S.board && MOD.senate) MOD.senate.renderRoleBadges();
}

$('themeToggle').addEventListener('click', () => {
  S.view.theme = effectiveTheme() === 'dark' ? 'light' : 'dark';
  saveView();
  applyTheme();
});
mqDark.addEventListener('change', () => { if (!S.view.theme) applyTheme(); });

// --- tabs ------------------------------------------------------------------

function currentTab() {
  const t = S.view.activeTab;
  if (isGuest() && t !== 'projects') return 'chats';
  return t === 'agents' && mqDesktop.matches ? 'chats' : t;
}

function setTab(tab, readThread = false) {
  if (isGuest() && !['chats','projects'].includes(tab)) return;
  if (tab !== 'chats' && pinsUI) pinsUI.closePopover(false);
  if (tab !== 'chats') closeWorkPop();
  if (!mqDesktop.matches && tab !== 'agents' && S.rosterReorderMode) setRosterReorderMode(false);
  S.view.activeTab = tab;
  saveView();
  renderTabs();
  trackRecentView();
  if (tab === 'agents' && !isGuest() && !MOD.lazy?.isSaveData?.()) ensureRosterReorder().catch(() => {});
  if (tab === 'guests') openGuestAdmin();
  if (tab === 'projects') renderProjects(true);
  if (tab === 'chats') {
    if (readThread) allowDisplayedThreadRead();
    maybeMarkRead();
    autoGrow();                                    // the pane is visible again: measure the draft
    if (commentsUI) commentsUI.growVisibleInputs();
    requestAnimationFrame(() => { autoGrow(); if (commentsUI) commentsUI.growVisibleInputs(); });
  }
}

function renderTabs() {
  const tab = currentTab();
  if (pendingTaskEdit && pendingTaskEdit.origin !== taskEditOrigin()) pendingTaskEdit = null;
  if (tab !== 'chats' || (!mqWide.matches && S.view.mobileChatView !== 'thread')) cancelComposerFocus();
  document.querySelectorAll('.tab').forEach((b) => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  syncChatsTabPopup();
  document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.dataset.pane === tab));
  $('pane-chats').querySelector('.chats').dataset.view = S.view.mobileChatView === 'thread' && S.conv ? 'thread' : 'list';
  applySidebar();
  $('projects').dataset.view = S.view.projectView === 'detail' && activeProject() ? 'detail' : 'list';
  if (tab === 'senate') {
    if (!S.servers.loaded && !S.servers.loading) loadServers().catch(() => {});
    loadStorageSnapshot();
    if (S.board) renderSenate(true);
  }
  syncProjectMemory();
  syncSenateNotebooks();
}

// Task #26: a click (or tap, or Enter) on the Chats tab while already on Chats opens the Unread quick list;
// from another tab it still just switches to Chats.
document.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => {
  if (b.dataset.tab === 'chats' && currentTab() === 'chats') {
    if (S.unreadMenu) closeUnreadMenu(true);
    else openUnreadMenu({ back: b });
    return;
  }
  setTab(b.dataset.tab, true);
}));
mqDesktop.addEventListener('change', () => {
  renderTabs();
  autoGrow();
  if (commentsUI) commentsUI.growVisibleInputs();
});
mqTouchReorder.addEventListener('change', () => {
  if (!mqTouchReorder.matches && S.rosterReorderMode) setRosterReorderMode(false);
});
mqWide.addEventListener('change', () => { renderTabs(); maybeMarkRead(); });

// --- collapsible and resizable sidebar ---------------------------------------

// The sidebar never takes more than 42% of the window (CSS clamps with min(var, 42vw) as well).
function sidebarMax() {
  let max = Math.min(SIDEBAR.max, Math.floor(window.innerWidth * 0.42));
  const layout = $('layout');
  const tab = currentTab();
  if (mqWide.matches && (tab === 'chats' || tab === 'projects') && layout.clientWidth) {
    const style = getComputedStyle(layout);
    const grid = tab === 'projects' ? projectsGrid : chatsGrid;
    const minList = tab === 'projects' ? PROJ_LIST.min : CONV_LIST.min;
    const free = layout.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
      - parseFloat(style.columnGap) - (parseFloat(getComputedStyle(grid).columnGap) || 0);
    max = Math.min(max, Math.floor(free - minList - 460));
  }
  return Math.max(SIDEBAR.min, max);
}

function applySidebar() {
  const collapsed = isGuest() || !!S.view.sidebarCollapsed;
  $('layout').classList.toggle('sidebar-collapsed', collapsed);
  document.documentElement.style.setProperty('--sidebar-w', Math.min(S.view.sidebarWidth, sidebarMax()) + 'px');
  const t = $('sidebar-toggle');
  t.setAttribute('aria-expanded', String(!collapsed));
  t.dataset.tip = collapsed ? 'Show agents sidebar (H)' : 'Hide agents sidebar (H)';
  const r = $('sidebar-resizer');
  r.setAttribute('aria-valuemax', String(sidebarMax()));
  r.setAttribute('aria-valuenow', String(Math.min(S.view.sidebarWidth, sidebarMax())));
  applyConvWidth();
  applyProjWidth();
}

function toggleSidebar() {
  if (isGuest()) return;
  if (!mqDesktop.matches) { setTab(currentTab() === 'agents' ? 'chats' : 'agents'); return; }
  const collapsing = !S.view.sidebarCollapsed;
  if (collapsing && $('pane-agents').contains(document.activeElement)) $('sidebar-toggle').focus();
  S.view.sidebarCollapsed = collapsing;
  store?.view.patch({ sidebarCollapsed: collapsing });
  applySidebar();
}

function setSidebarWidth(w, persist) {
  S.view.sidebarWidth = Math.max(SIDEBAR.min, Math.min(sidebarMax(), Math.round(w)));
  applySidebar();
  if (persist) store?.view.patch({ sidebarWidth: S.view.sidebarWidth });
}

window.addEventListener('resize', () => { if (S.view) applySidebar(); });

$('sidebar-toggle').addEventListener('click', toggleSidebar);
const chatsGrid = document.querySelector('.chats');
const projectsGrid = $('projects');
function convMax() {
  const available = chatsGrid.clientWidth - (parseFloat(getComputedStyle(chatsGrid).columnGap) || 0) - 460;
  return chatsGrid.clientWidth && mqWide.matches
    ? Math.max(CONV_LIST.min, Math.min(CONV_LIST.max, Math.floor(available))) : CONV_LIST.max;
}

function applyConvWidth() {
  const max = convMax();
  const width = Math.min(S.view.convListWidth, max);
  chatsGrid.style.setProperty('--conv-w', width + 'px');
  $('conv-resizer').setAttribute('aria-valuemax', String(max));
  $('conv-resizer').setAttribute('aria-valuenow', String(width));
}

function setConvWidth(width, persist) {
  S.view.convListWidth = Math.max(CONV_LIST.min, Math.min(convMax(), Math.round(width)));
  applyConvWidth();
  if (persist) store?.view.patch({ convListWidth: S.view.convListWidth });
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

function wireResizer(r, { current, set, initial }) {
  let startX = 0; let startW = 0;
  const move = (ev) => set(startW + (ev.clientX - startX) / viewportScale(), false);
  const up = (ev) => {
    try { r.releasePointerCapture(ev.pointerId); } catch (_e) { /* ignore */ }
    r.classList.remove('is-dragging');
    document.body.classList.remove('is-resizing');
    r.removeEventListener('pointermove', move);
    r.removeEventListener('pointerup', up);
    r.removeEventListener('pointercancel', up);
    if (current() !== startW) set(current(), true);
  };
  r.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    startX = ev.clientX;
    startW = current();
    try { r.setPointerCapture(ev.pointerId); } catch (_e) { /* ignore */ }
    r.classList.add('is-dragging');
    document.body.classList.add('is-resizing');
    r.addEventListener('pointermove', move);
    r.addEventListener('pointerup', up);
    r.addEventListener('pointercancel', up);
  });
  r.addEventListener('dblclick', () => set(initial, true));
  r.addEventListener('keydown', (ev) => {
    const step = ev.shiftKey ? 48 : 16;
    const keys = { ArrowLeft: -step, ArrowRight: step };
    if (keys[ev.key]) { ev.preventDefault(); set(current() + keys[ev.key], true); }
    else if (ev.key === 'Home') { ev.preventDefault(); set(Number(r.getAttribute('aria-valuemin')), true); }
    else if (ev.key === 'End') { ev.preventDefault(); set(Number(r.getAttribute('aria-valuemax')), true); }
  });
}

wireResizer($('sidebar-resizer'), { current: () => Math.min(S.view.sidebarWidth, sidebarMax()),
  set: setSidebarWidth, initial: SIDEBAR.initial });
wireResizer($('conv-resizer'), { current: () => Math.min(S.view.convListWidth, convMax()),
  set: setConvWidth, initial: CONV_LIST.initial });
new ResizeObserver(() => { if (S.view) applyConvWidth(); }).observe(chatsGrid);
new ResizeObserver(() => { if (S.view) applyProjWidth(); }).observe(projectsGrid);

// =============================================================================
// Loading and live refresh
// =============================================================================

// Versioned snapshot loaders: every path (refreshAll, runRefresh, reloadConv, send, task conflicts)
// commits through these, so the newest started read always wins. They return true when committed.
// Background refreshes must not extend a guest session's idle deadline.
function passiveRead(path, passive = true) {
  return isGuest() && passive ? path + (path.includes('?') ? '&' : '?') + 'passive=1' : path;
}
function syncConvOpenQuestions() {
  const counts = new Map();
  for (const q of S.questions) counts.set(q.conversation_id, (counts.get(q.conversation_id) || 0) + 1);
  for (const c of S.convs) c.open_questions = counts.get(c.id) || 0;
}

function commitQuestions(seq, list, updateBaseline) {
  if (seq <= S.questionFetch.committed) return false;
  S.questionFetch.committed = seq;
  const next = Array.isArray(list) ? list : [];
  const nextKeys = new Set(next.map(B.questionKey));
  closeResolvedQuestionNotices(nextKeys);
  S.questions = next;
  if (S.questionMessages.size) {
    for (const q of next) {
      const message = S.questionMessages.get(q.message_id);
      if (message && seq > message.after) message.visible = true;
    }
  }
  if (S.board) S.board.questions_open = next;
  // Forms follow every snapshot. Notifications keep their own baseline when a board read races an open event.
  const previous = S.questionKeys;
  S.questionKeys = nextKeys;
  if (updateBaseline || !S.questionFetch.noticeKeys) S.questionFetch.noticeKeys = nextKeys;
  if (S.win?.hasAfter && S.msgs.some(m => Object.keys(m.question_states || {}).some(index => {
    const key = B.questionKey({ message_id: m.id, card_index: index });
    return !!previous?.has(key) !== nextKeys.has(key);
  }))) renderMessages({});
  if (S.currentQuestionKey && !nextKeys.has(S.currentQuestionKey)) S.currentQuestionKey = null;
  syncConvOpenQuestions();
  return true;
}

function hydrateConvs(rows, principals) {
  if (!principals) return rows;
  const people = (ids) => ids.map(id => principals[id]).filter(Boolean);
  return rows.map((c) => ({
    ...c, members: people(c.member_ids),
    ...('guest_ids' in c ? { guests: people(c.guest_ids) } : {}),
    ...('default_lead_id' in c ? { default_lead: principals[c.default_lead_id] || null } : {}),
  }));
}

function hydratePresence(p, catalogs) {
  return p?.model_catalog_id ? { ...p,
    model_catalog: { ...(catalogs?.[p.model_catalog_id] || {}), updated_at: p.model_catalog_updated_at },
  } : p;
}

function hydrateBoard(board, principals, catalogs) {
  if (!principals) return board;
  const person = (id) => principals[id] || null;
  const people = (ids) => ids.map(person).filter(Boolean);
  const agents = board.agents.map((a) => {
    const p = a.presence;
    return p?.model_catalog_id ? { ...a, presence: hydratePresence(p, catalogs) } : a;
  });
  const byId = new Map(agents.map((a) => [a.id, a]));
  const role = (ids) => (ids || []).map(id => byId.get(id)).filter(Boolean);
  const consuls = role(board.consul_ids);
  const projects = board.projects.map((p) => ({
    ...p, members: people(p.member_ids), pm: person(p.pm_id),
    tasks: p.tasks.map((t) => ({
      ...t, assignees: people(t.assignee_ids), leader: person(t.leader_id),
      leader_principal_id: t.leader_id, active_worker: person(t.active_worker_id),
      active_worker_principal_id: t.active_worker_id,
      blocked_update: t.blocked_update && { ...t.blocked_update, actor: person(t.blocked_update.actor_id) },
      now: t.now.map(w => ({ ...w, agent: person(w.agent_id) })),
      current_work: t.work_preview ? { ...t.work_preview, actor: person(t.work_preview.actor_id) } : null,
    })),
  }));
  return { ...board, agents, projects, consuls, consul: consuls[0] || null, senators: role(board.senator_ids),
    people: board.contacts.map(c => ({ ...person(c.id), shared: c.shared })) };
}

async function loadBoard(passive = false) {
  const seq = ++S.snap.board.started;
  const questionSeq = ++S.questionFetch.seq;
  const dismissedBeforeRead = !isGuest() && quotaPreferences();
  const data = await api('GET', passiveRead('/api/v1/board?compact=1', passive));
  const board = hydrateBoard(data, data.principals, data.model_catalogs);
  if (!Array.isArray(board.people)) {
    // Older servers do not include contacts in the guest board.
    board.people = (await api('GET', passiveRead('/api/v1/people', passive))).people || [];
  }
  return commitBoard(board, seq, questionSeq, dismissedBeforeRead);
}

function commitBoard(board, seq, questionSeq, dismissedBeforeRead) {
  const v = S.snap.board;
  if (seq <= v.committed) return false;
  v.committed = seq;
  const prevProjectIds = new Set((S.board?.projects || []).map(p => p.id));
  S.board = board;
  if (!isGuest() && board.roster_order && !S.rosterOrderSaving && !S.rosterOrderPending) applyRosterOrder(board.roster_order, { render: false });
  if (!isGuest() && !MOD.lazy?.isSaveData?.() && (mqDesktop.matches || currentTab() === 'agents')) ensureRosterReorder().catch(() => {});
  if (!MOD.lazy?.isSaveData?.() && mqViewportZoom.matches) ensureViewportZoom().catch(() => {});
  commitPeople(board.people, seq);
  const nextProjects = board.projects || [];
  const projectsChanged = prevProjectIds.size !== nextProjects.length
    || nextProjects.some(p => !prevProjectIds.has(p.id));
  if (typeof refreshTaskAssignment === 'function') refreshTaskAssignment();
  renderIdentityChip();
  if (Array.isArray(board.questions_open)) {
    if (!commitQuestions(questionSeq, board.questions_open, S.resync.pending)) board.questions_open = S.questions;
  }
  if (dismissedBeforeRead) reconcileQuotaDismissals(board, dismissedBeforeRead);
  favorites.snapshot(board.favorites);
  if (MOD.av && MOD.av.setRoleBadges) MOD.av.setRoleBadges(board.role_badges);
  if (typeof renderMembers === 'function') renderMembers();
  if (projectsChanged && S.conv && S.msgsConvId === S.conv.id
      && S.msgs.some(m => m.body && (/(?:projects?|\u9879\u76ee)[^\S\r\n\v\f\u2028\u2029]*#/i.test(m.body)))) {
    renderMessages({ keep: true });
  } else if (commentsUI && S.conv && S.msgsConvId === S.conv.id) {
    commentsUI.syncVisibleThreads();
  }
  if (S.lastEventId == null && board.last_event_id != null) S.lastEventId = String(board.last_event_id);
  pruneChatTabs();
  return true;
}

function commitPeople(people, seq) {
  S.snap.people.committed = seq;
  S.people = people || [];
  if (S.conv && S.conv.kind === 'human_dm' && S.conv.id == null && S.conv.pendingTo && !S.conv.read_only) {
    if (!S.people.some((p) => p.id === S.conv.pendingTo.id)) {
      S.conv.read_only = true;
      S.conv.read_only_reason = 'no_shared_scope';
      saveDraft();
      renderThreadHeader();
      renderComposer();
    }
  }
  if (S.mention && S.mention.open) updateMention();
}

function applyConvArchiveMeta(meta, { replace = false } = {}) {
  const a = S.convArchive || (S.convArchive = freshConvArchive());
  if (!meta) {
    if (replace) {
      a.archived_count = 0;
      a.by_group = { dm: 0, group: 0, team: 0 };
      a.total = S.convs.length;
      a.loaded = S.convs.length;
    }
    return;
  }
  a.recent_days = Number(meta.recent_days) || 14;
  const bg = meta.by_group || {};
  a.by_group = {
    dm: a.loadedGroups.has('dm') ? 0 : (Number(bg.dm) || 0),
    group: a.loadedGroups.has('group') ? 0 : (Number(bg.group) || 0),
    team: a.loadedGroups.has('team') ? 0 : (Number(bg.team) || 0),
  };
  a.archived_count = a.by_group.dm + a.by_group.group + a.by_group.team;
  a.total = meta.total != null ? (Number(meta.total) || 0) : (S.convs.length + a.archived_count);
  a.loaded = meta.loaded != null ? (Number(meta.loaded) || 0) : S.convs.length;
}

function convArchiveGroup(c) {
  if (!c) return 'group';
  if (c.kind === 'owner_agent' || c.kind === 'human_dm') return 'dm';
  if (c.kind === 'agent_agent') return 'team';
  return 'group';
}

function convIncludeIds() {
  const keep = [];
  if (S.conv && S.conv.id != null) keep.push(S.conv.id);
  if (chatTabs) {
    for (const t of chatTabs.list()) {
      if (t && t.type === 'conv' && t.id != null && !keep.includes(t.id)) keep.push(t.id);
    }
  }
  return keep.slice(0, 16);
}

function sortConvs(list) {
  return list.sort((a, b) => {
    const ap = a.pinned ? 0 : 1, bp = b.pinned ? 0 : 1;
    if (ap !== bp) return ap - bp;
    const at = a.pinned ? (a.pinned_at || 0) : (a.last?.created_at || 0);
    const bt = b.pinned ? (b.pinned_at || 0) : (b.last?.created_at || 0);
    if (at !== bt) return bt - at;
    return b.id - a.id;
  });
}

async function loadBoardSlice(kind = 'activity', passive = true) {
  if (!S.board) return loadBoard(passive);
  const sliceKind = isGuest() ? 'activity' : (kind === 'presence' ? 'presence' : 'activity');
  const seq = ++S.snap.board.started;
  const dismissedBeforeRead = !isGuest() && sliceKind === 'presence' && quotaPreferences();
  const data = await api('GET', passiveRead(`/api/v1/board?slice=${sliceKind}&compact=1`, passive));
  if (seq <= S.snap.board.committed || !S.board) return false;
  if (data.agents) {
    const existingIds = new Set((S.board.agents || []).map((a) => String(a.id)));
    for (const id of Object.keys(data.agents)) {
      if (!existingIds.has(id)) return loadBoard(passive);
    }
  }
  S.snap.board.committed = seq;
  if (data.agents) {
    for (const a of S.board.agents || []) {
      const patch = data.agents[String(a.id)];
      if (!patch) continue;
      if ('waiting' in patch) a.waiting = patch.waiting;
      if ('unconfirmed' in patch) a.unconfirmed = patch.unconfirmed;
      if ('active_tasks' in patch) a.active_tasks = patch.active_tasks;
      if ('current_work' in patch) a.current_work = patch.current_work;
      if (sliceKind === 'presence') {
        if ('pool' in patch) a.pool = patch.pool;
        if ('presence' in patch) a.presence = hydratePresence(patch.presence, data.model_catalogs);
      } else if (patch.presence) {
        a.presence = { ...(a.presence || {}), ...patch.presence };
      }
    }
  }
  const tw = data.task_work || {};
  const principals = data.principals || {};
  const fallback = new Map();
  for (const a of (S.board.agents || [])) fallback.set(a.id, a);
  for (const p of (S.people || [])) if (!fallback.has(p.id)) fallback.set(p.id, p);
  const person = (id) => principals[id] || fallback.get(id) || null;
  for (const proj of (S.board.projects || [])) {
    for (const t of (proj.tasks || [])) {
      const entry = tw[String(t.id)];
      t.now = entry ? (entry.now || []).map((w) => ({ ...w, agent: person(w.agent_id) })) : [];
    }
  }
  if (Array.isArray(data.needs_you)) S.board.needs_you = data.needs_you;
  if (Array.isArray(data.comment_needs)) S.board.comment_needs = data.comment_needs;
  if (sliceKind === 'presence') {
    if (Array.isArray(data.hosts)) S.board.hosts = data.hosts;
    if (Array.isArray(data.pools)) S.board.pools = data.pools;
    if (dismissedBeforeRead) reconcileQuotaDismissals(S.board, dismissedBeforeRead);
  }
  if (data.last_event_id != null) {
    S.board.last_event_id = data.last_event_id;
    if (S.lastEventId == null) S.lastEventId = String(data.last_event_id);
  }
  if (typeof refreshTaskAssignment === 'function') refreshTaskAssignment();
  return true;
}

function mergeConvRows(incoming) {
  if (!incoming || !incoming.length) return;
  const prevIds = new Set(S.convs.map((c) => c.id));
  const byId = new Map(S.convs.map((c) => [c.id, c]));
  for (const c of incoming) {
    if (!c || c.id == null) continue;
    const pending = S.readInFlight[c.id];
    if (pending != null) {
      if (c.last_read_message_id >= pending) delete S.readInFlight[c.id];
      else if ((c.last?.id || 0) <= pending) applyReadCursor(c, pending);
    }
    byId.set(c.id, c);
  }
  const merged = Array.from(byId.values());
  merged.sort((x, y) => {
    const px = x.pinned ? 0 : 1, py = y.pinned ? 0 : 1;
    if (px !== py) return px - py;
    const tx = x.pinned ? (x.pinned_at || 0) : (x.last ? (x.last.created_at || 0) : 0);
    const ty = y.pinned ? (y.pinned_at || 0) : (y.last ? (y.last.created_at || 0) : 0);
    return ty - tx || y.id - x.id;
  });
  S.convs = merged;
  const allowed = new Set(S.convs.map((c) => c.id));
  if (typeof renderMembers === 'function') renderMembers();
  if (S.questionKeys != null) syncConvOpenQuestions();
  syncRefTipMsgVisibility(prevIds, allowed);
}

function fetchConvById(id, { passive = false } = {}) {
  const numId = Number(id);
  if (!Number.isInteger(numId) || numId <= 0) return Promise.resolve(null);
  const existing = S.convFetches.get(numId);
  if (existing) return existing;
  const p = api('GET', passiveRead(`/api/v1/conversations/${numId}?compact=1`, passive))
    .then((r) => {
      const row = r && r.conversation ? hydrateConvs([r.conversation], r.principals)[0] : null;
      if (row) mergeConvRows([row]);
      return row;
    })
    .catch((e) => {
      if (e.name === 'AbortError') throw e;
      return null;
    })
    .finally(() => { S.convFetches.delete(numId); });
  S.convFetches.set(numId, p);
  return p;
}

async function loadArchivedGroup(group) {
  const a = S.convArchive;
  if (!a || !['dm', 'group', 'team'].includes(group)) return;
  if (a.loadedGroups.has(group) || a.loadingGroups.has(group)) return;
  a.loadingGroups.add(group);
  renderConvList();
  try {
    const r = await api('GET', `/api/v1/conversations?compact=1&scope=archived&group=${encodeURIComponent(group)}`);
    const rows = hydrateConvs(r.conversations || [], r.principals);
    a.loadedGroups.add(group);
    mergeConvRows(rows);
    applyConvArchiveMeta(r.conversations_archive);
    a.by_group[group] = 0;
    a.archived_count = a.by_group.dm + a.by_group.group + a.by_group.team;
  } catch (e) {
    if (e.name !== 'AbortError') toast('Could not load older chats. Try again.', 'bad');
  } finally {
    a.loadingGroups.delete(group);
    renderConvList();
  }
}

async function fetchScopedConvsAndExpanded(useRecent, basePromise, passive) {
  const a = S.convArchive;
  const expanded = useRecent && a ? [...a.loadedGroups] : [];
  if (!expanded.length) {
    const r = await basePromise;
    return { base: r, rows: hydrateConvs(r.conversations || [], r.principals) };
  }
  const [r, ...groupRes] = await Promise.all([
    basePromise,
    ...expanded.map((g) => api('GET', passiveRead(`/api/v1/conversations?compact=1&scope=archived&group=${encodeURIComponent(g)}`, passive))),
  ]);
  const byId = new Map();
  for (const res of [r, ...groupRes]) {
    for (const c of hydrateConvs(res.conversations || [], res.principals)) byId.set(c.id, c);
  }
  return { base: r, rows: sortConvs([...byId.values()]) };
}

async function loadConvs(passive = false) {
  const seq = ++S.snap.convs.started;
  const rawFloor = S.seenEventId != null ? Number(S.seenEventId) : (S.board?.last_event_id ?? S.convsEventId);
  const floor = rawFloor != null && Number.isFinite(Number(rawFloor)) ? Number(rawFloor) : null;
  const a = S.convArchive;
  const useRecent = !(a && a.loadedGroups.size >= 3);
  let url = '/api/v1/conversations?compact=1';
  if (useRecent) {
    url += '&scope=recent';
    const keep = convIncludeIds();
    if (keep.length) url += '&include_ids=' + encodeURIComponent(keep.join(','));
  }
  const { base: r, rows } = await fetchScopedConvsAndExpanded(useRecent, api('GET', passiveRead(url, passive)), passive);
  const committed = commitConvs(rows, seq);
  if (committed) {
    applyConvArchiveMeta(useRecent ? r.conversations_archive : null, { replace: !useRecent });
    if (floor != null) S.convsEventId = S.convsEventId == null ? floor : Math.max(S.convsEventId, floor);
  }
  return committed;
}

async function loadConvsDelta(passive = true) {
  if (S.convsEventId == null || !Array.isArray(S.convs)) return loadConvs(passive);
  const seq = ++S.snap.convs.started;
  const since = S.convsEventId;
  const a = S.convArchive;
  const useRecent = !(a && a.loadedGroups.size >= 3);
  let url = `/api/v1/conversations?compact=1&since_event=${encodeURIComponent(since)}`;
  if (useRecent) {
    url += '&scope=recent';
    const keep = convIncludeIds();
    if (keep.length) url += '&include_ids=' + encodeURIComponent(keep.join(','));
  }
  const r = await api('GET', passiveRead(url, passive));
  if (seq <= S.snap.convs.committed) return false;
  if (r.full) {
    const { rows } = await fetchScopedConvsAndExpanded(useRecent, Promise.resolve(r), passive);
    if (seq <= S.snap.convs.committed) return false;
    const committed = commitConvs(rows, seq);
    if (committed) {
      applyConvArchiveMeta(useRecent ? r.conversations_archive : null, { replace: !useRecent });
      if (r.last_event_id != null) S.convsEventId = r.last_event_id;
    }
    return committed;
  }
  const updates = hydrateConvs(r.conversations || [], r.principals);
  const removed = new Set(r.removed_ids || []);
  const byId = new Map(S.convs.map((c) => [c.id, c]));
  let changed = false;
  for (const id of removed) {
    S.cache.delete(id);
    convScrollPos.delete(id);
    if (byId.delete(id)) changed = true;
  }
  for (const item of updates) {
    const { boot_eligible: bootEligible, ...c } = item;
    const inConvs = byId.has(c.id);
    const groupLoaded = !!(a && a.loadedGroups.has(convArchiveGroup(c)));
    if (inConvs || groupLoaded || bootEligible !== false) {
      byId.set(c.id, c);
      changed = true;
    }
  }
  const archKey = () => a ? `${a.archived_count}:${a.by_group.dm},${a.by_group.group},${a.by_group.team}` : '';
  const archBefore = archKey();
  if (!changed) {
    S.snap.convs.committed = seq;
    if (r.conversations_archive) applyConvArchiveMeta(r.conversations_archive);
    if (r.last_event_id != null) S.convsEventId = r.last_event_id;
    return archKey() !== archBefore;
  }
  const committed = commitConvs(sortConvs([...byId.values()]), seq);
  if (committed) {
    if (r.conversations_archive) applyConvArchiveMeta(r.conversations_archive);
    if (r.last_event_id != null) S.convsEventId = r.last_event_id;
  }
  return committed;
}

function commitConvs(conversations, seq) {
  const v = S.snap.convs;
  if (seq <= v.committed) return false;
  v.committed = seq;
  const prevIds = new Set(S.convs.map(c => c.id));
  S.convs = conversations;
  // A snapshot taken before our receipt committed can still arrive after the optimistic update.
  for (const c of S.convs) {
    const pending = S.readInFlight[c.id];
    if (pending == null) continue;
    if (c.last_read_message_id >= pending) delete S.readInFlight[c.id];
    else if ((c.last?.id || 0) <= pending) applyReadCursor(c, pending);
  }
  const allowed = new Set(S.convs.map(c => c.id));
  if (typeof renderMembers === 'function') renderMembers();
  if (S.questionKeys != null) syncConvOpenQuestions();
  syncRefTipMsgVisibility(prevIds, allowed);
  if (isGuest()) {
    for (const id of S.cache.keys()) if (!allowed.has(id)) S.cache.delete(id);
    for (const id of S.pinsCache.keys()) if (!allowed.has(id)) S.pinsCache.delete(id);
    for (const id of convScrollPos.keys()) if (!allowed.has(id)) convScrollPos.delete(id);
    if (S.conv && S.conv.id != null && !allowed.has(S.conv.id)) closeUnsharedChat();
  }
  pruneChatTabs();
  return true;
}

async function loadQuestions(opts) {
  const o = opts || {};
  const seq = ++S.questionFetch.seq;
  const r = await api('GET', passiveRead('/api/v1/questions/open', o.passive !== false));
  const committed = commitQuestions(seq, r.questions || [], true);
  if (o.openKeys && o.epoch === S.noticeEpoch && !S.resync.pending) {
    // A newer board read may already have committed. Resolve this batch against the newest list.
    const eligible = new Set(o.openKeys.filter(key => S.questionFetch.pendingOpens.delete(key)));
    const opened = S.questions.filter(q => eligible.has(B.questionKey(q)));
    if (opened.length) notifyOpenQuestions(opened);
    if (!committed) S.questionFetch.noticeKeys = S.questionKeys;
  }
  if (!committed) return false;
    if (!o.quiet) {
      renderNeeds();
      renderTitle();
      renderConvList();
      if ($('fav-dialog').open) favorites.paint();
    }
  return true;
}

function flushPendingQuestionNotices(epoch) {
  if (epoch !== S.noticeEpoch || S.resync.pending) return;
  const pending = S.questionFetch.pendingOpens;
  if (!pending.size) return;
  const eligible = new Set(Array.from(pending).filter(key => pending.delete(key)));
  const opened = S.questions.filter(q => eligible.has(B.questionKey(q)));
  if (opened.length) notifyOpenQuestions(opened);
  S.questionFetch.noticeKeys = S.questionKeys;
}

function scheduleQuestions(event) {
  const pending = S.questionFetch.pendingOpens;
  if (event && Number.isSafeInteger(event.message_id) && Number.isSafeInteger(event.card_index)) {
    const key = B.questionKey(event);
    if (event.op === 'closed') pending.delete(key);
    if (event.op === 'open' && S.questionFetch.noticeKeys && !S.questionFetch.noticeKeys.has(key)) pending.add(key);
  }
  const r = S.resync;
  if (r.pending) {
    const d = r.dirty || (r.dirty = emptyDirty());
    d.questions = true;
    return;
  }
  clearTimeout(S.questionFetch.timer);
  S.questionFetch.timer = setTimeout(() => {
    loadQuestions({ openKeys: Array.from(pending), epoch: S.noticeEpoch, passive: true }).catch(() => {});
  }, 250);
}

async function refreshAll(initial, snapshot = null) {
  const epoch = S.noticeEpoch;
  if (snapshot) {
    const board = hydrateBoard(snapshot.board, snapshot.principals, snapshot.model_catalogs);
    board.last_event_id = snapshot.last_event_id;
    commitBoard(board, ++S.snap.board.started, ++S.questionFetch.seq, !isGuest() && quotaPreferences());
    if (snapshot.last_event_id != null) S.convsEventId = snapshot.last_event_id;
    applyConvArchiveMeta(snapshot.conversations_archive, { replace: true });
    if (isGuest() && chatTabs && S.convArchive.archived_count > 0) {
      const bootIds = new Set((snapshot.conversations || []).map((c) => c.id));
      const missingTabs = chatTabs.list().filter((t) => t && t.type === 'conv' && t.id != null && !bootIds.has(t.id));
      const hydrated = hydrateConvs(snapshot.conversations, snapshot.principals);
      commitConvs(hydrated, ++S.snap.convs.started);
      if (missingTabs.length) {
        await Promise.all(missingTabs.slice(0, 8).map((t) => fetchConvById(t.id, { passive: true })));
        pruneChatTabs();
      }
    } else {
      commitConvs(hydrateConvs(snapshot.conversations, snapshot.principals), ++S.snap.convs.started);
    }
  } else {
    // A fallback or resync reads the board cursor before the separately fetched conversations.
    await loadBoard(!initial);
    if (S.board?.last_event_id != null) S.convsEventId = S.board.last_event_id;
    await loadConvs(!initial);
  }
  const cutoff = S.convs.map(c => [c.id, c.last?.id || 0]);
  if (!initial) {
    await loadQuestions({ passive: true, quiet: true });
    await favorites.refresh();
  }
  if (initial || !S.view) {
    loadView();
    if (isGuest() && initial) {
      S.view.activeTab = 'chats'; S.view.mobileChatView = 'list'; S.view.selectedConvId = S.view.pendingAgentId = S.view.pendingHumanId = null;
    }
    applyTheme(); applySidebar(); renderNotifyToggle();
  }
  renderTabs();
  renderAgents();
  if (isGuest()) renderNeeds();
  renderConvList();
  renderProjects(!initial);
  renderSenate(!initial);
  renderTitle();
  if (initial) {
    if (S.view.selectedConvId != null) {
      const active = snapshot?.active_messages;
      const read = active?.conversation_id === S.view.selectedConvId
        ? { r: active, at: snapshot.readStartedAt } : null;
      await openConv(S.view.selectedConvId, { restore: true, propagate: true, initialRead: read });
    }
    else if (S.view.pendingAgentId != null) {
      const a = agentById(S.view.pendingAgentId);
      if (a) openWith(a, { restore: true }); else renderThread();
    } else if (S.view.pendingHumanId != null) {
      const hp = (S.people || []).find((p) => p.id === S.view.pendingHumanId);
      if (hp) openWithHuman(hp, { restore: true }); else renderThread();
    } else {
      renderThread();
      if (isGuest()) {
        const list = $('conv-list');
        list.tabIndex = -1;
        (list.querySelector('.conv-group-toggle') || list).focus({preventScroll: true});
      }
    }
    seedRecentView();
  } else if (S.conv && S.conv.id) {
    await reloadConv({ propagate: true, passive: true });      // a failed transcript reload fails the resync too
  } else {
    renderThread();
  }
  // After a reconnect or reset, lines may have been added while no event could arrive: re-read an open
  // timeline too (only its list is redrawn; the draft, kind, focus and caret stay).
  if (!initial && TH.taskId != null && $('task-history-dialog').open) await loadTaskHistory(true);
  if (!initial && !isGuest()) {
    if (S.servers.loaded || currentTab() === 'senate') loadServers();
    if (currentTab() === 'guests' && window.LyraGuestAdmin) window.LyraGuestAdmin.refresh();
    if (typeof refreshDrawerGuests === 'function') refreshDrawerGuests();
  }
  if (!S.noticeSeeded && S.noticeEpoch === epoch) {
    for (const [id, last] of cutoff) S.noticeWatermarks.set(id, Math.max(last, S.noticeWatermarks.get(id) || 0));
    S.noticeSeeded = true;
  }
}

function emptyDirty() {
  return {
    board: false, presence: false, activity: false,
    convs: false, convsFull: false, people: false,
    conv: false, convAppend: false, convDirtyIds: new Set(), rxIds: new Set(),
    questions: false, favorites: false, pins: false, taskHistory: false, servers: false,
  };
}

function mergeDirty(dst, src) {
  if (!dst || !src) return dst;
  for (const k of ['board', 'presence', 'activity', 'convs', 'convsFull', 'people',
    'conv', 'convAppend', 'questions', 'favorites', 'pins', 'taskHistory', 'servers']) {
    if (src[k]) dst[k] = true;
  }
  if (src.convDirtyId != null) dst.convDirtyIds.add(src.convDirtyId);
  if (src.convDirtyIds) for (const id of src.convDirtyIds) dst.convDirtyIds.add(id);
  if (src.rxId != null) dst.rxIds.add(src.rxId);
  if (src.rxIds) for (const id of src.rxIds) dst.rxIds.add(id);
  return dst;
}

function hasDirty(d) {
  if (!d) return false;
  return !!(d.board || d.presence || d.activity || d.convs || d.convsFull || d.people ||
    d.conv || d.convAppend || d.convDirtyIds?.size || d.rxIds?.size ||
    d.questions || d.favorites || d.pins || d.taskHistory || d.servers);
}

function schedule(flags) {
  mergeDirty(S.pending.dirty, flags);
  clearTimeout(S.pending.timer);
  S.pending.timer = setTimeout(runRefresh, 200);
}

async function runRefresh() {
  const want = S.pending.dirty;
  S.pending.dirty = emptyDirty();
  try { await refreshWanted(want, false); } catch (_e) { /* the next event or reconnect retries */ }
}

// Refresh what events invalidated. Both snapshots commit before any view repaints (agent rows read
// conversation unread counts). propagate: rethrow failures (a resync retries them).
// The open conversation follows the refreshed list: members joining or leaving a project or task chat
// (and its title) show at once in the header, the routing hint and @mention, without reopening it.
function syncOpenConv() {
  if (!S.conv || S.conv.id == null) return false;
  const meta = S.convs.find((c) => c.id === S.conv.id);
  if (!meta) return false;
  const key = (c) => JSON.stringify([
    (c.members || []).map((m) => [m.id, m.handle, m.display_name, m.kind]),
    (c.guests || []).map((m) => [m.id, m.handle, m.display_name]),
    c.title || null,
    !!c.read_only,
    c.read_only_reason || null,
  ]);
  const before = key(S.conv);
  if (meta.members) S.conv.members = meta.members;
  if (meta.guests !== undefined) S.conv.guests = meta.guests;
  if (meta.title) S.conv.title = meta.title;
  if (meta.read_only !== undefined) S.conv.read_only = meta.read_only;
  if (meta.read_only_reason !== undefined) S.conv.read_only_reason = meta.read_only_reason;
  if (meta.shared !== undefined) S.conv.shared = meta.shared;
  if (meta.audit_notice !== undefined) S.conv.audit_notice = meta.audit_notice;
  return key(S.conv) !== before;
}

function projectChatListKey() {
  return JSON.stringify((S.board?.projects || []).map(p => [p.id, p.name, p.avatar, p.status, p.access, p.conversation_id,
    (p.tasks || []).map(t => [t.id, t.conversation_id, t.status, t.priority])]));
}

async function refreshWanted(want, propagate) {
  const wantFullBoard = !!(want.board || want.people);
  const wantPresence = !wantFullBoard && !!want.presence && !isGuest();
  const wantActivity = !wantFullBoard && !wantPresence && !!want.activity;
  const wantAnyBoard = wantFullBoard || wantPresence || wantActivity;
  const wantConvsFull = !!want.convsFull;
  const wantConvsDelta = !wantConvsFull && !!want.convs;
  const hasDirtyIds = !!(want.convDirtyIds && want.convDirtyIds.size);
  const willReloadConv = !!(S.conv && S.conv.id != null &&
    (want.conv || want.convAppend || hasDirtyIds || wantFullBoard));
  const rxIds = want.rxIds && want.rxIds.size && S.conv && S.conv.id != null ? [...want.rxIds] : [];
  const needRxProbe = rxIds.length > 0 && !wantFullBoard && !want.conv;

  const projectRows = wantFullBoard && projectChatListKey();
  const typingBefore = typingStateKey();
  const previousQuestions = S.questions;

  const boardPromise = wantFullBoard ? loadBoard(true)
    : wantPresence ? loadBoardSlice('presence', true)
      : wantActivity ? loadBoardSlice('activity', true)
        : Promise.resolve(false);
  const convsPromise = wantConvsFull ? loadConvs(true)
    : wantConvsDelta ? loadConvsDelta(true)
      : Promise.resolve(false);

  const [gotBoard, gotConvs, gotQuestions] = await Promise.all([
    boardPromise,
    convsPromise,
    want.questions ? loadQuestions({ passive: true, quiet: true }) : Promise.resolve(false),
    want.pins && S.conv && S.conv.id != null ? refreshConvPins(S.conv.id) : Promise.resolve(),
    needRxProbe ? Promise.all(rxIds.map((mid) => probeReactions(S.conv.id, mid))) : Promise.resolve(),
    want.servers && (S.servers.loaded || currentTab() === 'senate') ? loadServers() : Promise.resolve(),
  ]);
  if (want.favorites || (wantFullBoard && $('fav-dialog').open)) await favorites.refresh();

  if (gotBoard || gotConvs || gotQuestions) syncConvOpenQuestions();
  if (wantFullBoard ? (gotBoard || gotConvs) : ((wantPresence || wantActivity || gotConvs) && currentTab() === 'projects')) {
    renderProjects(true);
  }
  if (gotBoard && (wantFullBoard || ((wantPresence || wantActivity) && currentTab() === 'senate'))) {
    renderSenate(true);
  }
  if (wantFullBoard && gotBoard) paintProjectAvatarRow();
  // A board-only refresh can change the tree, task summaries, or the question badges.
  const questionsChanged = gotBoard && wantFullBoard && (previousQuestions.length !== S.questions.length ||
    previousQuestions.some((q, i) => B.questionKey(q) !== B.questionKey(S.questions[i])));
  if (gotConvs || gotQuestions || questionsChanged || (wantAnyBoard && typingStateKey() !== typingBefore)
      || (gotBoard && wantFullBoard && projectChatListKey() !== projectRows)) renderConvList();
  else if (gotBoard) refreshTaskRowTips();
  if (gotConvs && !S.resync.pending) await notifyNewMessages();
  if (wantFullBoard && (gotBoard || gotConvs)) applyPrincipals();
  if (gotConvs && syncOpenConv()) {
    renderThreadHeader();
    renderComposer();
    if (S.mention.open) updateMention();
  }
  if (S.board && (gotBoard || gotConvs || gotQuestions)) renderAgents();
  if (isGuest() && (gotBoard || gotConvs || gotQuestions)) renderNeeds();
  if (gotBoard || gotConvs || gotQuestions) renderTitle();
  if ((gotQuestions || questionsChanged) && $('fav-dialog').open) favorites.paint();
  if (willReloadConv) {
    await reloadConv({
      propagate,
      passive: true,
      appendOnly: !wantFullBoard && !want.conv && !!want.convAppend && !hasDirtyIds,
      dirtyIds: !wantFullBoard && hasDirtyIds ? want.convDirtyIds : null,
    });
  } else if (gotBoard && S.conv) {
    renderThreadHeader();
    renderComposer();
  }
  if (want.taskHistory && TH.taskId != null && $('task-history-dialog').open) await loadTaskHistory(true);
}

// SSE invalidations: during a resync or replay they are kept and applied before live status returns.
function invalidate(flags) {
  const r = S.resync;
  if (r.pending) {
    const d = r.dirty || (r.dirty = emptyDirty());
    mergeDirty(d, flags);
    return;
  }
  schedule(flags);
}

// --- SSE: snapshot cursor, reset reloads, tick watchdog, reconnect banner -----------------

const EVENT_TYPES = ['favorite', 'presence', 'principal', 'guest_scope', 'invite', 'pool', 'host', 'roster_order', 'project', 'message', 'message_state',
  'message_progress', 'queue_reordered', 'reaction', 'question', 'comment', 'pin', 'conversation', 'server', 'role_badge', 'memory', 'memory_read',
  'diary', 'consul_wake', 'task_work', 'replay_end', 'reset', 'tick'];

function stopEvents() {
  if (S.es) { S.es.close(); S.es = null; }
  clearTimeout(S.conn.timer);
  clearInterval(S.conn.tick);
  clearTimeout(S.resync.replayTimer);
  S.resync.replayTimer = null;
}

function connectEvents() {
  stopEvents();
  const params = ['resume=2'];
  if (S.lastEventId) params.push('last=' + encodeURIComponent(S.lastEventId));
  const url = '/api/v1/events?' + params.join('&');
  const es = new EventSource(passiveRead(url));
  S.es = es;
  S.conn.lastBeat = Date.now();
  es.onopen = () => {
    if (es !== S.es) return;
    const recovered = S.conn.wasDown;
    S.conn.attempt = 0;
    S.conn.wasDown = false;
    S.conn.lastBeat = Date.now();
    setConn(true);
    if (recovered) {
      if (!S.resync.pending) showBanner('Back online. Refreshing…', true);
      const stale = S.conn.downSince != null && Date.now() - S.conn.downSince > 30 * 60 * 1000;
      if (S.lastEventId == null || !S.board || stale || S.resync.inflight || (S.resync.pending && S.resync.mode === 'full')) {
        startResync(null);
      } else {
        startReplayResume();
      }
    } else if (!S.resync.pending) {
      $('conn-banner').hidden = true;        // never hides a pending resync's error banner
    }
  };
  es.onerror = () => dropConnection(es);      // also covers failures before the stream ever opened
  es.addEventListener('signed-out', () => { if (es === S.es) showLogin(isGuest()); });
  if (isGuest()) {
    es.addEventListener('workspace', (ev) => {
      if (es !== S.es) return;
      S.conn.lastBeat = Date.now();
      clearTimeout(S.resync.replayTimer);
      S.resync.replayTimer = null;
      startResync(ev.lastEventId || null);
    });
    es.addEventListener('task_history', ev => { if (es === S.es) onEvent('project', ev); });
  }
  for (const t of EVENT_TYPES) es.addEventListener(t, (ev) => { if (es === S.es) onEvent(t, ev); });
}

function dropConnection(es) {
  if (!es || es !== S.es) return;
  es.close();
  S.es = null;
  resetNoticeStream();
  S.conn.wasDown = true;
  if (S.conn.downSince == null) S.conn.downSince = Date.now();
  clearTimeout(S.resync.replayTimer);
  S.resync.replayTimer = null;
  if (S.resync.mode === 'replay') {
    S.resync.pending = false;
    S.resync.mode = null;
    S.resync.dirty = null;
  }
  setConn(false);
  planReconnect();          // the banner shows now and the retry is scheduled no matter what follows
  // Only the session that started this check can be expired by its response.
  const session = S.session;
  api('GET', passiveRead('/api/v1/auth/me'), undefined, {}, { timeoutMs: 5000 }).catch(e => {
    if (e.status === 401 && session === S.session) showLogin(isGuest());
  });
}

function finishSyncBanner() {
  if (!S.conn.up) return;
  showBanner('Back online.', true);
  setTimeout(() => { if (S.conn.up && !S.resync.pending) $('conn-banner').hidden = true; }, 1500);
}

function startReplayResume() {
  const r = S.resync;
  clearTimeout(r.replayTimer);
  r.pending = true;
  r.mode = 'replay';
  r.dirty = emptyDirty();
  setConn(S.conn.up);
  r.replayTimer = setTimeout(() => {
    r.replayTimer = null;
    if (r.mode === 'replay') startResync(null);
  }, 5000);
}

async function finishReplayResume(latestId) {
  const r = S.resync;
  clearTimeout(r.replayTimer);
  r.replayTimer = null;
  if (r.mode !== 'replay') return;
  if (latestId != null) r.latest = String(latestId);
  if (isGuest()) {
    const projects = S.board?.projects || [];
    const hasTasks = projects.some((p) => (p.tasks || []).length > 0);
    const hasLiveNow = projects.some((p) => (p.tasks || []).some((t) => (t.now || []).length > 0));
    if (hasTasks && (hasLiveNow || latestId == null || String(latestId) !== String(S.lastEventId))) {
      mergeDirty(r.dirty || (r.dirty = emptyDirty()), { activity: true });
    }
  }
  r.mode = 'flushing';
  if (r.inflight) { r.again = true; return; }
  r.inflight = true;
  const session = S.session;
  const noticeEpoch = S.noticeEpoch;
  try {
    while (hasDirty(r.dirty) && !r.again && r.mode === 'flushing') {
      const flags = r.dirty;
      r.dirty = emptyDirty();
      await refreshWanted(flags, true);
      if (session !== S.session) return;
    }
    r.inflight = false;
    if (r.mode !== 'flushing') {
      r.again = false;
      if (r.mode === 'full') startResync(null);
      return;
    }
    if (r.again) { r.again = false; startResync(null); return; }
    r.pending = false;
    r.mode = null;
    r.dirty = null;
    if (S.conn.up) {
      flushPendingQuestionNotices(noticeEpoch);
      await notifyNewMessages();
    }
    r.attempt = 0;
    if (S.conn.up) S.conn.downSince = null;
    S.lastEventId = S.seenEventId || r.latest || S.lastEventId;
    setConn(S.conn.up);
    finishSyncBanner();
  } catch (e) {
    if (session !== S.session) return;
    r.inflight = false;
    r.again = false;
    if (r.mode === 'full') { startResync(null); return; }
    r.mode = null;
    if (e.status === 401 || e.name === 'AbortError') { r.pending = false; return; }
    startResync(null, { failedOnce: true });
  }
}

// Reload the board after a reset or a reconnect. The cursor only moves once the reload worked;
// failures retry with backoff behind the banner.
async function startResync(latest, opts) {
  const r = S.resync;
  const o = opts || {};
  clearTimeout(r.replayTimer);
  r.replayTimer = null;
  if (latest != null) r.latest = String(latest);
  if (o.initial) r.initial = true;          // the first snapshot never loaded: restore the view on success
  r.pending = true;
  r.mode = 'full';
  S.cache.clear();                          // events may have been missed: no cached tail is trusted
  S.pinsCache.clear();
  invalidateProjectMemory();
  if (!isGuest()) {
    invalidateOrgNotebooks();
    invalidateCharterNotebooks();
  }
  safeRefreshMemoryCitations();
  setConn(S.conn.up);
  if (o.failedOnce) { retryResync(); return; }
  if (r.inflight) { r.again = true; return; }
  clearTimeout(r.timer);
  r.inflight = true;
  const session = S.session;
  const noticeEpoch = S.noticeEpoch;
  try {
    r.dirty = null;                         // the full reload below covers everything seen so far
    await refreshAll(r.initial);
    if (session !== S.session) return;      // signed out meanwhile
    r.initial = false;                      // the view is restored; later loops are plain reloads
    // Events that arrived during the reload: apply them (and any that arrive meanwhile) before the
    // board counts as current. Only then does the cursor move and the badge read "live".
    while (hasDirty(r.dirty) && !r.again) {
      const flags = r.dirty;
      r.dirty = null;
      if (S.conv && S.conv.id != null) flags.conv = true;
      await refreshWanted(flags, true);
      if (session !== S.session) return;
    }
    r.inflight = false;
    if (r.again) { r.again = false; startResync(null); return; }
    r.pending = false;
    r.mode = null;
    if (S.conn.up) {
      flushPendingQuestionNotices(noticeEpoch);
      await notifyNewMessages();
    }
    r.attempt = 0;
    if (S.conn.up) S.conn.downSince = null;
    S.lastEventId = S.seenEventId || r.latest || S.lastEventId;
    setConn(S.conn.up);
    finishSyncBanner();
  } catch (e) {
    if (session !== S.session) return;
    r.inflight = false;
    r.again = false;
    if (e.status === 401 || e.name === 'AbortError') { r.pending = false; r.mode = null; return; }   // sign-in card, no retries
    retryResync();
  }
}

function retryResync() {
  const r = S.resync;
  clearTimeout(r.timer);
  r.attempt += 1;
  const delay = Math.min(30, Math.pow(2, r.attempt)) * (0.5 + Math.random() * 0.5);
  showBanner(`Could not ${S.board ? 'reload' : 'load'} the board. Resyncing in ${Math.max(1, Math.round(delay))} s…`, false);
  r.timer = setTimeout(() => startResync(null), delay * 1000);
}

// Health watchdog: a silent stream (no tick or event for 30 s) is treated as dead. lastBeat starts
// when the EventSource is created, so a connect whose response never arrives is caught too.
setInterval(() => {
  if (S.es && Date.now() - S.conn.lastBeat > WATCHDOG_MS) dropConnection(S.es);
}, 5000);

function onEvent(type, ev) {
  S.conn.lastBeat = Date.now();
  if (ev.lastEventId) {
    S.seenEventId = ev.lastEventId;
    // Held back while a reload is pending, and never taken from a reset frame (it names the server's
    // newest event, which is only ours once the reload has succeeded).
    if (!S.resync.pending && type !== 'reset') S.lastEventId = ev.lastEventId;
  }
  if (type === 'tick') return;
  let d = {};
  try { d = JSON.parse(ev.data); } catch (_e) { d = {}; }
  if (type === 'replay_end') {
    S.conn.replayEnds += 1;
    finishReplayResume(d.latest_id ?? (ev.lastEventId || null));
    return;
  }
  if (type === 'reset') {           // our cursor is outside the server's window: reload everything
    clearTimeout(S.resync.replayTimer);
    S.resync.replayTimer = null;
    resetNoticeStream();
    startResync(d.latest_id);
    return;
  }
  if (workInspector && ['message_progress', 'message', 'message_state', 'presence', 'principal', 'queue_reordered'].includes(type)) {
    workInspector.onEvent(type, d);
  }
  const syncing = S.resync.pending;
  const inReplay = syncing && S.resync.mode === 'replay';
  const inConv = S.conv && S.conv.id != null && d.conversation_id === S.conv.id;
  switch (type) {
    case 'message':
      queueMessageNotice(d);
      if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      invalidate({ convs: true, activity: !isGuest(), convAppend: inConv });
      historyActivityEvent(d);
      break;
    case 'message_state':
      if (d.state === 'failed') noteFailed(d.conversation_id);
      if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      if (inConv && d.state === 'cancelled' && d.id != null && pinnedInfoFor(d.id)) {
        S.pinsCache.delete(d.conversation_id);
        if (syncing) invalidate({ pins: true });
        else refreshConvPins(d.conversation_id);
      }
      if (d.comment_thread_id != null) {
        if (commentsUI) commentsUI.onEvent('message_state', d);
        invalidate({ activity: !isGuest() });
        break;
      }
      invalidate({ activity: !isGuest(), convDirtyId: inConv ? d.id : null, conv: inConv && d.id == null });
      historyActivityEvent(d);
      break;
    case 'message_progress':
      if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      if (d.comment_thread_id != null) {
        if (commentsUI) commentsUI.onEvent('message_progress', d);
        invalidate({ activity: !isGuest() });
        break;
      }
      invalidate({ activity: !isGuest(), convDirtyId: inConv ? d.id : null, conv: inConv && d.id == null });
      break;
    case 'queue_reordered':
      invalidate({ activity: !isGuest() });
      break;
    case 'task_work':
      invalidate({ activity: true });
      break;
    case 'presence':
    case 'pool':
    case 'host':
      invalidate({ presence: !isGuest() });
      break;
    case 'roster_order':
      if (!isGuest() && d.roster_order) applyRosterOrder(d.roster_order, { render: true, confirm: true });
      break;
    case 'comment':
      if (isGuest() && (d.op === 'thread_created' || d.op === 'message')) {
        queueMessageNotice({ ...d, id: d.message_id });
      }
      if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      if (commentsUI) commentsUI.onEvent('comment', d);
      else ensureComments().then((ui) => { if (ui && !syncing) ui.onEvent('comment', d); }).catch(() => {});
      invalidate({ convs: true, activity: !isGuest(), convDirtyId: inConv ? d.parent_message_id : null, conv: inConv && d.parent_message_id == null });
      break;
    case 'favorite':
      if (syncing) {
        invalidate({ favorites: true, convs: !!(S.convArchive && S.convArchive.archived_count > 0) });
      } else {
        favorites.refresh();
        if (S.convArchive && S.convArchive.archived_count > 0) invalidate({ convs: true });
      }
      break;
    case 'memory':
      if (d.scope === 'agent') {
        if (agentMemoryDrawer) agentMemoryDrawer.onMemoryEvent(d);
        break;
      }
      safeRefreshMemoryCitations();
      if (d.scope === 'project') invalidateProjectMemory(d.scope_id);
      if (d.scope === 'org') invalidateOrgNotebooks();
      if (d.scope === 'charter') invalidateCharterNotebooks(d.tier);
      if ((d.scope === 'org' || d.scope === 'charter') && Number.isInteger(d.revision)) invalidate({ board: true });
      break;
    case 'diary':
      if (agentMemoryDrawer) agentMemoryDrawer.onDiaryEvent(d);
      break;
    case 'consul_wake':
      break;
    case 'invite':
    case 'role_badge':
    case 'memory_read':
      invalidate({ board: true });
      break;
    case 'question':
      if (!d.op && d.message_id && !isGuest()) invalidate({ activity: true });
      if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      if (inConv && d.op === 'closed' && d.reason === 'withdrawn') showWithdrawnCard(d.message_id, d.card_index);
      if (inConv && d.op === 'open' && Number.isSafeInteger(d.message_id) && Number.isSafeInteger(d.card_index)) {
        reopenQuestionCard(d.message_id, d.card_index);
      }
      // Link the two SSE frames by message ID. The next scoped snapshot determines card visibility.
      if (d.op === 'open' && Number.isSafeInteger(d.message_id) && !S.questionMessages.has(d.message_id)) {
        S.questionMessages.set(d.message_id, { after: S.questionFetch.seq, visible: false });
      }
      scheduleQuestions(d);
      break;
    case 'reaction':
      if (syncing) {
        if (inConv && d.message_id != null) invalidate({ rxId: d.message_id });
        else if (!inConv && d.conversation_id != null) S.cache.delete(d.conversation_id);
      } else {
        onReactionEvent(d);
      }
      break;
    case 'pin':
      if (d.conversation_id != null) S.pinsCache.delete(d.conversation_id);
      if (inConv) {
        if (S.msgMenu && d.message_id != null && S.msgMenu.id === d.message_id) closeMsgMenu(true);
        if (syncing) invalidate({ pins: true });
        else refreshConvPins(d.conversation_id);
      }
      break;
    case 'project': {
      if (typeof memberProjectRevision !== 'undefined') memberProjectRevision++;
      const thMatch = TH.taskId != null && $('task-history-dialog').open && d.task_id === TH.taskId;
      invalidate({ board: true, taskHistory: syncing && thMatch });
      if (!syncing) historyEvent(d);
      break;
    }
    case 'conversation': invalidate({ convs: true }); break;
    case 'guest_scope':
      if (typeof refreshDrawerGuests === 'function') refreshDrawerGuests();
      invalidate({ convsFull: true, people: true });
      pruneChatTabs();
      if (!isGuest() && currentTab() === 'guests' && window.LyraGuestAdmin) window.LyraGuestAdmin.refresh();
      break;
    case 'principal': {
      invalidateProjectMemory();
      invalidateOrgNotebooks();
      invalidateCharterNotebooks();
      safeRefreshMemoryCitations();
      S.cache.clear();
      const hasPins = Boolean(S.conv && S.conv.id != null && (pinsUI ? pinsUI.count() : (S.pinsCache.get(S.conv.id)?.pins?.length || 0)));
      const thOpen = TH.taskId != null && $('task-history-dialog').open;
      invalidate({ board: true, convsFull: true, people: true, pins: syncing && hasPins, taskHistory: syncing && thOpen });
      if (!syncing) {
        if (hasPins) refreshConvPins(S.conv.id);
        if (thOpen) {
          clearTimeout(TH.timer);
          TH.timer = setTimeout(() => loadTaskHistory(true), 260);
        }
      }
      break;
    }
    case 'server':
      if (syncing) invalidate({ servers: true });
      else scheduleServers();
      break;
    default:
      if (inReplay) {
        clearTimeout(S.resync.replayTimer);
        S.resync.replayTimer = null;
        startResync(null);
      } else {
        invalidate({ board: true });
      }
  }
}

function setConn(up, text) {
  S.conn.up = up;
  const live = $('live');
  const syncing = up && S.resync.pending;    // connected, but the board is not current yet
  live.querySelector('.live-text').textContent = !up ? 'offline' : syncing ? 'syncing' : 'live';
  live.classList.toggle('on', up && !syncing);
  live.classList.toggle('off', !up || syncing);
  document.querySelector('.topbar .brand').dataset.live = up && !syncing ? 'on' : 'off';
  if (text) showBanner(text, false);
}

function showBanner(text, ok) {
  const b = $('conn-banner');
  b.hidden = false;
  b.classList.toggle('is-ok', !!ok);
  $('conn-text').textContent = text;
  $('conn-retry').hidden = !!ok;
}

function planReconnect() {
  clearTimeout(S.conn.timer);
  clearInterval(S.conn.tick);
  const base = Math.min(30, Math.pow(2, S.conn.attempt));
  const delay = base * (0.5 + Math.random() * 0.5);
  S.conn.attempt += 1;
  S.conn.retryAt = Date.now() + delay * 1000;
  const paint = () => {
    const s = Math.max(0, Math.ceil((S.conn.retryAt - Date.now()) / 1000));
    showBanner(`Connection lost. Reconnecting… (retry in ${s} s)`, false);
  };
  paint();
  S.conn.tick = setInterval(paint, 1000);
  S.conn.timer = setTimeout(() => { clearInterval(S.conn.tick); connectEvents(); }, delay * 1000);
}

$('conn-retry').addEventListener('click', () => {
  if (S.resync.pending && S.conn.up) { S.resync.attempt = 0; startResync(null); return; }
  S.conn.attempt = 0;
  connectEvents();
});

// =============================================================================
// Notifications: hidden-tab desktop notices, a soft chime, per-agent mute
// =============================================================================

function notifySupported() { return 'Notification' in window; }

function mentionsModeLabel() { return isGuest() ? 'mentions only' : '@owner only'; }

function notificationLabel(c) {
  const mode = B.groupMentionsOnly(c, S.view) ? mentionsModeLabel() : 'all messages';
  return 'Notifications for this chat: ' + mode + (S.view.groupNotificationOverrides[c.id] ? '' : ' (default)');
}

function repaintGroupSettings() {
  renderNotifyToggle();
  if (!S.board) return;
  renderConvList();
  renderProjects();
  renderTitle();
  if (B.isGroup(S.conv)) renderThreadHeader();
  if (mqPhone.matches && typeof renderMembers === 'function') renderMembers();
  const item = $('conv-menu').querySelector('.ctx-toggle');
  if (S.convMenu && item) {
    const allMsgs = !B.groupMentionsOnly(S.convMenu.conv, S.view);
    item.setAttribute('aria-checked', String(allMsgs));
    item.querySelector('.ctx-ico')?.classList.toggle('is-active', allMsgs);
  }
}

function updateGroupSetting(c) {
  const saved = store ? store.view.load() : S.view;
  const overrides = { ...saved.groupNotificationOverrides };
  let mentions = saved.groupMentionsOnly;
  if (c) {
    const mentionsOnly = !B.groupMentionsOnly(c, saved);
    if (mentionsOnly === mentions) delete overrides[c.id];
    else overrides[c.id] = mentionsOnly ? 'mentions' : 'all';
  } else mentions = !mentions;
  const prefs = { groupNotificationOverrides: overrides, groupMentionsOnly: mentions };
  Object.assign(S.view, prefs);
  if (store) store.view.patch(prefs);
  repaintGroupSettings();
  $('notify-status').textContent = c ? notificationLabel(c) + '.'
    : 'Group chats: mentions only, ' + (mentions ? 'on.' : 'off.');
}

window.addEventListener('storage', ev => {
  if (!store || !S.view || (ev.key !== store.view.key && ev.key !== null)) return;
  const next = store.view.load();
  if (S.view.notify !== next.notify) {
    S.view.notify = next.notify;
    renderNotifyToggle();
  }
  if (!isGuest()) S.view.quotaAlertReportTimes = next.quotaAlertReportTimes;
  if (!isGuest() && JSON.stringify(next.quotaAlertDismissed) !== JSON.stringify(S.view.quotaAlertDismissed)) {
    S.view.quotaAlertDismissed = next.quotaAlertDismissed;
    if (S.board) renderQuotaAlert();
  }
  if (!isGuest() && next.rosterOrder && !S.rosterOrderSaving && !S.rosterOrderPending && !B.isSameRosterOrder(next.rosterOrder, S.view.rosterOrder)) {
    applyRosterOrder(next.rosterOrder, { render: true, fromStorage: true });
  }
  if (next.groupMentionsOnly === S.view.groupMentionsOnly &&
      JSON.stringify(next.groupNotificationOverrides) === JSON.stringify(S.view.groupNotificationOverrides)) return;
  S.view.groupMentionsOnly = next.groupMentionsOnly;
  S.view.groupNotificationOverrides = next.groupNotificationOverrides;
  repaintGroupSettings();
});

function notificationTrack() {
  return h('span', { class: 'tt-track', 'aria-hidden': 'true' },
    h('span', { class: 'tt-knob' }), h('span', { class: 'mode-at', text: '@' }),
    h('span', { class: 'mode-bell' }, icon('bell', 14)));
}

// Reuse the mounted switch and enhanced select so a live snapshot preserves focus and an open listbox.
function chatSettings(c, group, existing, { full = false } = {}) {
  const box = existing || h('div', { class: 'hdr-ctl', role: 'group', 'aria-label': 'Chat settings' });
  let toggle = box.querySelector('#chat-notify-toggle');
  if (!toggle) {
    toggle = h('button', { type: 'button', id: 'chat-notify-toggle', role: 'switch',
      onclick: () => updateGroupSetting(c) }, notificationTrack());
    box.append(h('label', { class: 'hdr-field', for: toggle.id }, h('span', { class: 'hdr-cap', text: 'Notification' }), toggle));
  }
  toggle.className = 'mode-toggle' + (!full && mqGroupIcon.matches ? ' is-sm' : '');
  toggle.setAttribute('aria-checked', String(!B.groupMentionsOnly(c, S.view)));
  toggle.dataset.tip = notificationLabel(c);
  toggle.setAttribute('aria-label', toggle.dataset.tip);
  const task = !isGuest() && group.task;
  let status = box.querySelector('select');
  if (task) {
    if (!status) {
      status = taskStatusSelect(group.project, task, { id: 'chat-task-status', 'data-focus': (full ? 'sheet-task-status-' : 'chat-task-status-') + task.id, 'data-size': 'compact' });
      box.append(h('label', { class: 'hdr-field', for: status.id }, h('span', { class: 'hdr-cap', text: 'Status' }), status));
    }
    const name = 'Status of ' + task.title;
    if (status.getAttribute('aria-label') !== name) status.setAttribute('aria-label', name);
    if (status.value !== task.status) status.value = task.status;
    status.closest('.hdr-field').dataset.status = taskStatusCls(task.status);
    status.onchange = () => changeTaskStatus(group.project, task, status);
  } else status?.closest('.hdr-field').remove();
  return box;
}

const mqPhone = matchMedia('(width < 640px)');
const mqCompactComposer = matchMedia('(max-width: 640px)');
mqCompactComposer.addEventListener('change', renderModeToggle);
const mqHideKbdHints = matchMedia('(max-width: 640px), (hover: none) and (pointer: coarse)');
function composerPlaceholder(group, humanDm) {
  if (humanDm) {
    const peer = convHumanPeer(S.conv);
    const name = peer ? (peer.display_name || peer.handle || 'person') : 'person';
    return mqHideKbdHints.matches ? `Message ${name}` : `Message ${name} (Ctrl+Enter to send)`;
  }
  if (mqHideKbdHints.matches) return group ? 'Message the chat, @ to mention' : 'Write a message';
  return group ? 'Message the chat, @ to mention (Ctrl+Enter to send)' : 'Write a message (Ctrl+Enter to send)';
}
function syncComposerPlaceholder() {
  const el = $('compose-body');
  if (el) el.placeholder = composerPlaceholder(inGroup(), S.conv?.kind === 'human_dm');
}
syncComposerPlaceholder();
mqHideKbdHints.addEventListener('change', syncComposerPlaceholder);
const wordmark = document.querySelector('.topbar .wordmark');
const phoneWordmark = [...wordmark.childNodes];
function renderWordmark() {
  // One text run preserves the desktop font's original glyph spacing.
  if (mqPhone.matches) wordmark.replaceChildren(...phoneWordmark);
  else wordmark.textContent = 'Lyra';
}
renderWordmark();
mqPhone.addEventListener('change', () => {
  renderWordmark();
  const focusAccount = mqPhone.matches && $('notify-menu').contains(document.activeElement);
  closeNotifyMenu(false);
  if (S.me) renderIdentityChip();
  if (focusAccount) $('guest-identity').focus({ preventScroll: true });
  if ($('avatar-dialog').open && !mqPhone.matches && !AV.target) {
    $('avatar-dialog').close();
    (S.board ? $('guest-identity') : $('logout')).focus({ preventScroll: true });
  } else if ($('avatar-dialog').open) {
    const wasPhoneSelf = !!$('avatar-dialog').dataset.view;
    const phoneFieldFocused = document.activeElement === $('avatar-dialog-title') || $('av-account').contains(document.activeElement);
    syncAvatarLayout();
    if ($('avatar-dialog').dataset.view) focusPhoneAvatar();
    else if (!mqPhone.matches && (phoneFieldFocused || wasPhoneSelf)) focusAvatarField(avatarFields()[0]);
  }
  if (!S.view) return;
  if (!mqPhone.matches && typeof clearMemberSettings === 'function') clearMemberSettings();
  renderThreadHeader();
  if (typeof renderMembers === 'function') renderMembers();
});
const mqGroupIcon = matchMedia('(max-width: 959px)');
mqGroupIcon.addEventListener('change', () => { if (S.view && B.isGroup(S.conv)) renderThreadHeader(); });

function renderNotifyToggle() {
  const b = $('notifyToggle');
  const perm = notifySupported() ? Notification.permission : 'unsupported';
  const on = S.view.notify && perm === 'granted';
  b.dataset.on = String(on);
  b.dataset.tip = 'Notifications: desktop ' + (on ? 'on' : 'off') + ', group chats ' + (S.view.groupMentionsOnly ? mentionsModeLabel() : 'all messages');
  b.setAttribute('aria-label', b.dataset.tip);
  $('av-desktop-notify').disabled = $('av-group-mentions').disabled = false;
  const unavailable = perm === 'denied' || perm === 'unsupported';
  const hint = perm === 'denied' ? "Blocked in this browser's site settings."
    : perm === 'unsupported' ? 'Unavailable in this browser.' : 'Alerts and a sound while Lyra is in the background.';
  for (const button of [$('desktopNotify'), $('av-desktop-notify')]) {
    button.setAttribute('aria-disabled', String(unavailable));
    button.setAttribute('aria-checked', String(on));
    button.querySelector('small').textContent = hint;
  }
  for (const button of [$('groupMentionToggle'), $('av-group-mentions')])
    button.setAttribute('aria-checked', String(S.view.groupMentionsOnly));
  const state = $('av-notify-state');
  if (state) {
    const toggle = $('av-desktop-notify');
    if (unavailable && document.activeElement === toggle) $('av-group-mentions').focus({preventScroll:true});
    toggle.hidden = unavailable;
    if (unavailable) toggle.removeAttribute('role');
    else toggle.setAttribute('role', 'switch');
    state.hidden = !unavailable;
    state.querySelector('small').textContent = perm === 'denied' ? hint : 'Not available in this browser.';
  }
}

function closeNotifyMenu(restore) {
  const menu = $('notify-menu');
  if (menu.hidden) return;
  menu.hidden = true;
  $('notifyToggle').setAttribute('aria-expanded', 'false');
  if (restore) $('notifyToggle').focus({ preventScroll: true });
}

function positionNotifyMenu() {
  const menu = $('notify-menu');
  if (menu.hidden) return;
  const r = $('notifyToggle').getBoundingClientRect();
  menu.style.left = Math.max(8, Math.min(r.right, innerWidth - 8) - menu.offsetWidth) + 'px';
  menu.style.top = Math.max(8, Math.min(r.bottom + 5, innerHeight - menu.offsetHeight - 8)) + 'px';
}

$('notifyToggle').addEventListener('click', () => {
  if (!$('notify-menu').hidden) { closeNotifyMenu(true); return; }
  closeConvMenu(false); closeMsgMenu(false); closeUnreadMenu(false); closeAgentMenu(false); closeHostMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
  renderNotifyToggle();
  $('notify-menu').hidden = false;
  $('notifyToggle').setAttribute('aria-expanded', 'true');
  positionNotifyMenu();
  $('desktopNotify').focus();
});
window.addEventListener('resize', positionNotifyMenu);
document.addEventListener('pointerdown', ev => {
  if (!ev.target.closest('#notify-menu,#notifyToggle')) closeNotifyMenu(true);
});
$('notify-menu').addEventListener('keydown', ev => {
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeNotifyMenu(true); }
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    ev.preventDefault(); ev.stopPropagation();
    (ev.target === $('desktopNotify') ? $('groupMentionToggle') : $('desktopNotify')).focus();
  }
});
$('groupMentionToggle').addEventListener('click', () => updateGroupSetting(null));
$('av-group-mentions').addEventListener('click', () => updateGroupSetting(null));
async function toggleDesktopNotify() {
  if (!notifySupported() || Notification.permission === 'denied') return;
  const session = S.session;
  primeAudio();
  let perm = Notification.permission;
  if (!S.view.notify && perm === 'default') {
    try { perm = await Notification.requestPermission(); } catch (_e) { perm = 'denied'; }
  }
  if (session !== S.session) return;
  S.view.notify = !S.view.notify && perm === 'granted';
  if (store) store.view.patch({ notify: S.view.notify });
  renderNotifyToggle();
}
$('desktopNotify').addEventListener('click', toggleDesktopNotify);
$('av-desktop-notify').addEventListener('click', toggleDesktopNotify);

function primeAudio() {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  if (!S.audio) { try { S.audio = new Ctx(); } catch (_e) { S.audio = null; } }
  if (S.audio && S.audio.state === 'suspended') S.audio.resume().catch(() => {});
  return S.audio;
}

// Two short sine tones, quiet and soft-edged.
function chime() {
  const ctx = primeAudio();
  if (!ctx) return;
  const t0 = ctx.currentTime + 0.01;
  [[880, 0], [1318.5, 0.11]].forEach(([freq, at]) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t0 + at);
    gain.gain.exponentialRampToValueAtTime(0.06, t0 + at + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.22);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t0 + at);
    osc.stop(t0 + at + 0.25);
  });
}

function isMuted(agentId) { return S.view.mutedAgentIds.includes(agentId); }

function notify(title, body, tag, onOpen, opts) {
  if (!S.view.notify || !document.hidden || !notifySupported() || Notification.permission !== 'granted') return false;
  try {
    const n = new Notification(title, { body, tag, icon: '/static/favicon.svg', silent: true });
    const key = opts?.questionKey;
    if (key != null) {
      S.questionNotices.set(key, n);
      n.onclose = () => { if (S.questionNotices.get(key) === n) S.questionNotices.delete(key); };
    }
    n.onclick = () => { window.focus(); if (key == null) n.close(); if (onOpen) onOpen(); };
  } catch (_e) { return false; }
  if (!opts || opts.chime !== false) chime();
  return true;
}

function closeResolvedQuestionNotices(openKeys) {
  for (const [key, notice] of S.questionNotices) {
    if (openKeys.has(key)) continue;
    S.questionNotices.delete(key);
    notice.close();
  }
}

function notifyOpenQuestions(items) {
  if (!S.view || !S.view.notify || !document.hidden || !notifySupported() || Notification.permission !== 'granted') return;
  let chimed = false;
  for (const q of (items || [])) {
    if (!isGuest() && q.asker && isMuted(q.asker.id)) continue;
    if (isGuest() && (q.asker?.id === viewer().id || (!q.mentions_me &&
        B.groupMentionsOnly({ id: q.conversation_id, kind: q.conversation_kind }, S.view)))) continue;
    const msg = B.questionNotifyContent(q);
    if (notify(msg.title, msg.body, msg.tag, () => jumpToQuestion(q), { chime: !chimed, questionKey: B.questionKey(q) })) chimed = true;
  }
}

function resetNoticeStream() {
  clearTimeout(S.questionFetch.timer);
  S.questionFetch.pendingOpens.clear();
  S.questionFetch.committed = ++S.questionFetch.seq;
  S.questionMessages.clear();
  S.noticeEpoch++;
  S.noticeSeeded = false;
  S.notifyConvs.clear();
}

function queueMessageNotice(event) {
  if (!Number.isSafeInteger(event.id) || !Number.isSafeInteger(event.conversation_id)) return;
  if (!S.notifyConvs.has(event.conversation_id)) S.notifyConvs.set(event.conversation_id, new Map());
  S.notifyConvs.get(event.conversation_id).set(event.id, event);
}

async function noticeMessage(c, event) {
  const last = c.last?.id === event.id ? c.last : null;
  const group = B.isGroup(c);
  let sender = event.sender_id ?? last?.sender_id;
  let mention = isGuest() ? (event.mentions_me ?? last?.mentions_me) : (event.mentions_owner ?? last?.mentions_owner);
  let preview = last?.excerpt;
  if (sender == null || (group && typeof mention !== 'boolean')) {
    try {
      const res = await api('GET', passiveRead('/api/v1/conversations/' + c.id + '/messages?' + B.aroundQuery(event.id)));
      const exact = res.messages.find(m => m.id === event.id && m.conversation_id === c.id);
      if (!exact) return null;
      sender = exact.sender?.id;
      const myHandle = isGuest() ? (viewer().handle || '').toLowerCase() : 'owner';
      mention = myHandle ? (exact.mentions || []).includes(myHandle) : false;
      preview = exact.body;
    } catch (_error) { return null; }
  }
  if (sender == null || sender === viewer().id || isMuted(sender)) return null;
  if (!group) {
    if (c.kind === 'human_dm') return { id: event.id, sender, mention: false, preview: preview && B.plainExcerpt(preview) };
    if (c.kind !== 'owner_agent' || event.state !== 'delivered') return null;
  }
  return { id: event.id, sender, mention, preview: preview && B.plainExcerpt(preview) };
}

async function notifyBurst(c, events, epoch) {
  const floor = S.noticeWatermarks.get(c.id) || 0;
  let high = floor;
  const candidates = [];
  for (const event of events.values()) {
    if (event.id <= Math.max(floor, c.last_read_message_id || 0)) continue;
    high = Math.max(high, event.id);
    const candidate = await noticeMessage(c, event);
    if (epoch !== S.noticeEpoch) return;
    if (candidate) candidates.push(candidate);
  }
  S.noticeWatermarks.set(c.id, high);
  const current = S.convs.find(x => x.id === c.id);
  if (!current) return;
  const only = B.groupMentionsOnly(current, S.view);
  const target = candidates.filter(x => x.id > (current.last_read_message_id || 0) &&
    !isMuted(x.sender) && (!only || x.mention)).sort((a, b) => b.id - a.id)[0];
  if (!target) return;
  const sender = current.members?.find(m => m.id === target.sender) || current.guests?.find(m => m.id === target.sender);
  const text = target.preview || (target.mention ? 'You were mentioned' : 'New message');
  const body = B.isGroup(current) && sender && target.preview ? sender.display_name + ': ' + text : text;
  const open = { user: true };
  const threadId = events.get(target.id)?.thread_id;
  if (threadId != null) Object.assign(open, { around: target.id, commentThreadId: threadId, commentMessageId: target.id });
  else if (target.mention) Object.assign(open, { around: target.id, mentionId: target.id });
  notify(convTitle(current), body, 'lyra-conv-' + c.id, () => openConv(c.id, open));
}

function notifyNewMessages() {
  const burst = S.notifyConvs, epoch = S.noticeEpoch;
  S.notifyConvs = new Map();
  const drain = async () => {
    if (epoch !== S.noticeEpoch) return;
    const cards = [];
    for (const events of burst.values()) {
      for (const id of events.keys()) {
        const card = S.questionMessages.get(id);
        if (card) cards.push({ events, id, card });
      }
    }
    // Usually the message-triggered /board read has already classified these. An older, in-flight
    // conversation read can reach the drain first. Give those cards a post-event snapshot as well.
    if (cards.some(({ card }) => card.after >= S.questionFetch.committed)) {
      try { await loadQuestions({ passive: true }); } catch (_e) { /* the queued question read can still notify */ }
      if (epoch !== S.noticeEpoch) return;
    }
    for (const { events, id, card } of cards) {
      if (card.visible || card.after >= S.questionFetch.committed) events.delete(id);
      S.questionMessages.delete(id);
    }
    await Promise.all(Array.from(burst, ([id, events]) => {
      const c = S.convs.find(x => x.id === id);
      if (c && (B.isGroup(c) || c.kind === 'owner_agent' || c.kind === 'human_dm')) return notifyBurst(c, events, epoch);
    }));
  };
  S.noticeDrain = S.noticeDrain.then(drain, drain);
  return S.noticeDrain;
}

function notifyNeeds(items) {
  const keys = new Set(items.flatMap((n) => n.kinds.map((k) => `${n.agent.id}:${k}`)));
  if (S.needsKeys && !S.resync.pending) {
    for (const n of items) {
      const k = `${n.agent.id}:${n.kind}`;
      if (n.kinds.every((x) => S.needsKeys.has(`${n.agent.id}:${x}`)) || isMuted(n.agent.id)) continue;
      notify(`${n.agent.display_name} needs you`, n.why, `lyra-needs-${k}`, () => openWith(n.agent));
    }
  }
  S.needsKeys = keys;
}

// =============================================================================
// Agents sidebar: Needs you, summary-first rows, By machine / By provider
// =============================================================================

function agentById(id) { return ((S.board && S.board.agents) || []).find((a) => a.id === id) || null; }

function activity(a) {
  if (a.status !== 'admitted') return { key: 'revoked', label: 'revoked', cls: 'bad', rank: 9 };
  const p = a.presence || {};
  const key = onDemand(p) ? 'on-demand' : STATUS[p.effective_status] ? p.effective_status : (p.online ? 'unknown' : 'offline');
  const meta = STATUS[key];
  const since = p.effective_since ? ` for ${span(p.effective_since)}` : '';
  // A turn spent answering a direct message reads "replying" (Task #22); task and project work reads "working".
  const replying = (key === 'working' || key === 'stale') && a.current_work && a.current_work.kind === 'reply';
  const label = replying ? 'replying' : meta.label;
  return { key, label, cls: meta.cls, rank: meta.rank,
    title: (meta.title ? meta.title + ', ' : '') + (p.effective_since ? `${label}${since}` : label) };
}

// Task #22: what a working agent is on, from the owner board's current_work. Short text for the row,
// a link for the details: the task (in Projects), the project chat, or the message being answered.
function workText(a) {
  const w = a.current_work;
  if (!w) return '';
  if (w.kind === 'task' && w.task) return `#${w.task.id} ${w.task.title}`;
  if (w.kind === 'project') return `in ${w.project ? w.project.name : 'the project'} chat`;
  return w.from ? `to ${w.from.display_name}` : '';
}

function goToWork(w) {
  if (w.kind === 'task' && w.task) jumpToTask(w.project && w.project.id, w.task.id);
  else if (w.kind === 'project') openGroupChat(w.conversation_id);
  else jumpToMessage(w.message_id, { convId: w.conversation_id });
}

function workHint(w) {
  return w.kind === 'task' && w.task ? 'Open this task in Projects' : w.kind === 'project' ? 'Open the project chat'
    : `Open message #${w.message_id}`;
}

function workLink(a) {
  const w = a.current_work;
  if (!w) return null;
  if (w.kind === 'task' && w.task) {
    return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(w) },
    w.project ? h('span', { class: 'muted', text: w.project.name + ' › ' }) : null,
    h('span', { text: `#${w.task.id} ${w.task.title}` }));
  }
  if (w.kind === 'project') {
    return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(w) },
      `${w.project ? w.project.name : 'Project'} chat`);
  }
  return h('button', { type: 'button', class: 'work-link', 'data-tip': workHint(w), onclick: () => goToWork(w) },
  `Replying to ${w.from ? w.from.display_name : 'a message'}`, h('span', { class: 'muted tnum', text: ` #${w.message_id}` }));
}

// "Task #12" in a message (Task #28 / #141): tooltip shows the full task title; left-click opens the
// task chat (falling back to Projects if unavailable), and middle-click opens the task in Projects.
function taskChipInfo(taskId) {
  const found = findTaskWithProject(taskId);
  if (!found || !found.task) {
    return { tip: `Task #${taskId}`, ariaLabel: `Task #${taskId}`, fullTip: false };
  }
  const t = found.task;
  const title = `Task #${t.id}: ${t.title}`;
  const hasChat = t.conversation_id != null && (S.convs.some((c) => c.id === t.conversation_id) || S.convArchive.archived_count > 0);
  const hint = hasChat ? 'Click: task chat · Middle-click: Projects' : 'Click: Projects';
  return { tip: `${title}\n${hint}`, ariaLabel: title, fullTip: true };
}

function syncTaskChipTip(chip) {
  if (!chip || !chip.dataset) return;
  const id = Number(chip.dataset.taskId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const info = taskChipInfo(id);
  chip.dataset.tip = info.tip;
  chip.setAttribute('aria-label', info.ariaLabel);
  if (info.fullTip) chip.setAttribute('data-tip-full', '');
  else chip.removeAttribute('data-tip-full');
}

function openTaskChatById(taskId) {
  const found = findTaskWithProject(taskId);
  if (!found) { toast(`Task #${taskId} is not on the board.`, 'bad'); return; }
  const { project: p, task: t } = found;
  if (t.conversation_id != null && (S.convs.some((c) => c.id === t.conversation_id) || S.convArchive.archived_count > 0)) {
    openConv(t.conversation_id, {
      user: true,
      onOpenFailed: () => {
        const fresh = findTaskWithProject(t.id);
        if (fresh) jumpToTask(fresh.project.id, fresh.task.id);
      },
    });
    return;
  }
  jumpToTask(p.id, t.id);
}

function jumpToTaskId(taskId) {
  const p = (S.board && S.board.projects || []).find((x) => (x.tasks || []).some((t) => t.id === taskId));
  if (!p) { toast(`Task #${taskId} is not on the board.`, 'bad'); return; }
  jumpToTask(p.id, taskId);
}

// "Project #1" in a message (Task #167): gated strictly on the viewer's board projects so
// unauthorized/unknown IDs stay plain text (zero existence oracle). Left-click opens the
// project in Projects; middle-click opens the project group chat (falling back to Projects).
function findProjectById(projectId) {
  return (S.board && S.board.projects || []).find((p) => p.id === projectId) || null;
}

function canJumpProject(projectId) {
  return !!findProjectById(projectId);
}

function projectChipInfo(projectId) {
  const p = findProjectById(projectId);
  if (!p) {
    return { tip: `Project #${projectId}`, ariaLabel: `Project #${projectId}`, fullTip: false };
  }
  const status = stateLabel(PROJECT_STATES, p.status || 'active');
  const open = (p.tasks || []).filter((t) => t.status !== 'done' && t.status !== 'cancelled').length;
  const members = (p.members || []).length;
  const hasChat = p.conversation_id != null && S.convs.some((c) => c.id === p.conversation_id);
  const head = `Project #${p.id} · ${p.name} (${status})`;
  const stats = `${open} open ${open === 1 ? 'task' : 'tasks'} · ${members} ${members === 1 ? 'member' : 'members'}`;
  const hint = hasChat ? 'Left-click: Projects · Middle-click: chat' : 'Click: Projects';
  return { tip: `${head}\n${stats}\n${hint}`, ariaLabel: `Project #${p.id}: ${p.name} (${status})`, fullTip: true };
}

function syncProjectChipTip(chip) {
  if (!chip || !chip.dataset) return;
  const id = Number(chip.dataset.projectId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const info = projectChipInfo(id);
  chip.dataset.tip = info.tip;
  chip.setAttribute('aria-label', info.ariaLabel);
  if (info.fullTip) chip.setAttribute('data-tip-full', '');
  else chip.removeAttribute('data-tip-full');
}

function openProjectById(projectId) {
  const p = findProjectById(projectId);
  if (!p) { toast(`Project #${projectId} is not available.`, 'bad'); return; }
  openProjectTab(p);
}

function openProjectChatById(projectId) {
  const p = findProjectById(projectId);
  if (!p) { toast(`Project #${projectId} is not available.`, 'bad'); return; }
  if (p.conversation_id != null && S.convs.some((c) => c.id === p.conversation_id)) {
    openConv(p.conversation_id, {
      user: true,
      onOpenFailed: () => {
        const fresh = findProjectById(p.id);
        if (fresh) openProjectTab(fresh);
      },
    });
    return;
  }
  openProjectTab(p);
}

// Refresh inline Task #N, memory M#N, and message #N chip tooltips on hover/focus (Task #141).
// Uses in-memory board/message/memory caches synchronously when available, and lazy-fetches + caches
// once on desktop hover/focus for unloaded messages or project memory notes (with stale-hover abort).
const REF_TIP_CACHE_MAX = 200;
const refTip = {
  msgCache: new Map(), memCache: new Map(),
  msgVersion: 0, memVersion: 0,
  timer: null, inFlight: null, chip: null,
};

function abortRefTipFetch(prefix) {
  if (!prefix || (refTip.chip && (
    (prefix === 'mem:' && refTip.chip.matches('.md-memory-ref')) ||
    (prefix === 'msg:' && refTip.chip.matches('.md-msg-ref:not(.md-task-ref):not(.md-project-ref):not(.md-memory-ref)'))
  ))) {
    clearTimeout(refTip.timer);
    refTip.timer = null;
    refTip.chip = null;
  }
  if (refTip.inFlight && (!prefix || refTip.inFlight.key.startsWith(prefix))) {
    refTip.inFlight.abort.abort();
    refTip.inFlight = null;
  }
}

function clearRefTipMemoryCache(scopeId) {
  refTip.memVersion += 1;
  if (scopeId == null) refTip.memCache.clear();
  else refTip.memCache.delete(scopeId);
  abortRefTipFetch('mem:');
}

function refreshMountedMessageChips() {
  for (const chip of document.querySelectorAll('.md-msg-ref[data-msg-id]')) {
    syncMessageChipTip(chip, false);
  }
}

function pruneRefTipMsgConv(convId) {
  refTip.msgVersion += 1;
  let removed = false;
  for (const [mid, entry] of refTip.msgCache.entries()) {
    if (entry && entry.convId === convId) {
      refTip.msgCache.delete(mid);
      removed = true;
    }
  }
  abortRefTipFetch('msg:');
  if (removed) refreshMountedMessageChips();
}

function syncRefTipMsgVisibility(prevIds, allowedIds) {
  let removed = false;
  let added = false;
  for (const id of prevIds) { if (!allowedIds.has(id)) { removed = true; break; } }
  for (const id of allowedIds) { if (!prevIds.has(id)) { added = true; break; } }
  for (const [mid, entry] of refTip.msgCache.entries()) {
    if (!entry) { refTip.msgCache.delete(mid); continue; }
    if (entry.convId != null && !allowedIds.has(entry.convId)) {
      refTip.msgCache.delete(mid);
      removed = true;
    } else if (added && entry.denied) {
      refTip.msgCache.delete(mid);
    }
  }
  if (removed || added) {
    refTip.msgVersion += 1;
    abortRefTipFetch('msg:');
    refreshMountedMessageChips();
  }
}

function resetRefTipCaches() {
  refTip.msgVersion += 1;
  refTip.memVersion += 1;
  abortRefTipFetch();
  refTip.msgCache.clear();
  refTip.memCache.clear();
}

function trimTipText(raw, maxLen) {
  const clean = String(raw || '').replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  const chars = Array.from(clean);
  return chars.length > maxLen ? chars.slice(0, maxLen).join('').trimEnd() + '…' : clean;
}

function setMsgTipCache(id, info) {
  if (refTip.msgCache.has(id)) refTip.msgCache.delete(id);
  refTip.msgCache.set(id, info);
  while (refTip.msgCache.size > REF_TIP_CACHE_MAX) {
    const oldest = refTip.msgCache.keys().next().value;
    refTip.msgCache.delete(oldest);
  }
}

function applyChipTip(chip, info) {
  if (!chip || !chip.isConnected || !info) return;
  if (info.fullTip) chip.setAttribute('data-tip-full', '');
  else chip.removeAttribute('data-tip-full');
  chip.dataset.tip = info.tip;
}

function formatMemoryTip(entry, scopeId) {
  if (!entry) return null;
  const scope = scopeId === 'org'
    ? 'SPQR memory'
    : String(scopeId).startsWith('charter:')
      ? 'Senator memory'
      : (projectById(scopeId)?.name || `Project #${scopeId}`);
  const status = entry.status === 'proposed' ? ' (proposed)' : '';
  const body = trimTipText(B.plainExcerpt ? B.plainExcerpt(entry.body || '') : entry.body, 200);
  const head = `M${entry.id} · ${scope}${status}`;
  return { tip: body ? `${head}\n${body}` : head, fullTip: true };
}

function findMemoryEntryNow(id, scopeId) {
  const mc = getMemoryCitationsState();
  if (scopeId === 'org') return (mc?.org || []).find((e) => e.id === id) || null;
  if (String(scopeId).startsWith('charter:')) return (mc?.charter || []).find((e) => e.id === id) || null;
  const cached = projectMemory.cache.get(scopeId);
  if (cached && !cached.dirty && cached.data && Array.isArray(cached.data.entries)) {
    const hit = cached.data.entries.find((e) => e.id === id);
    if (hit) return hit;
  }
  const lazy = refTip.memCache.get(scopeId);
  return Array.isArray(lazy) ? (lazy.find((e) => e.id === id) || null) : null;
}

function syncMemoryChipTip(chip, allowFetch) {
  if (!chip || !chip.dataset) return;
  const id = Number(chip.dataset.memoryId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const fallback = { tip: `Memory M${id}`, fullTip: false };
  const mc = getMemoryCitationsState();
  if (S.role !== 'owner' || !mc || !mc.index || !mc.index.has(id)) {
    applyChipTip(chip, fallback);
    return;
  }
  const scopeId = mc.index.get(id);
  const hit = findMemoryEntryNow(id, scopeId);
  if (hit) {
    applyChipTip(chip, formatMemoryTip(hit, scopeId));
    return;
  }
  applyChipTip(chip, fallback);
  if (!allowFetch || scopeId === 'org' || !Number.isSafeInteger(Number(scopeId))) return;
  const key = `mem:${scopeId}:${id}`;
  if (refTip.inFlight && refTip.inFlight.key === key) return;
  abortRefTipFetch();
  const ver = refTip.memVersion;
  refTip.chip = chip;
  refTip.timer = setTimeout(async () => {
    refTip.timer = null;
    if (ver !== refTip.memVersion || !chip.isConnected || S.role !== 'owner') return;
    const abort = new AbortController();
    refTip.inFlight = { key, abort };
    try {
      const data = await api('GET', '/api/v1/memory?scope=project&id=' + encodeURIComponent(scopeId),
        undefined, {}, { signal: abort.signal });
      if (ver !== refTip.memVersion || abort.signal.aborted || S.role !== 'owner') return;
      const entries = Array.isArray(data?.entries) ? data.entries : [];
      refTip.memCache.set(scopeId, entries);
      const entry = entries.find((e) => e.id === id && (e.status === 'active' || e.status === 'proposed'));
      if (entry && chip.isConnected) applyChipTip(chip, formatMemoryTip(entry, scopeId));
    } catch (_e) {
      // Keep clean fallback on abort/error.
    } finally {
      if (refTip.inFlight && refTip.inFlight.abort === abort) refTip.inFlight = null;
    }
  }, 80);
}

function tipSenderLabel(sender) {
  if (!sender) return '';
  const myId = viewer().id;
  if (myId != null && sender.id === myId) return 'You';
  if (!isGuest() && (sender.kind === 'owner' || (ownerId() != null && sender.id === ownerId()))) return 'You';
  return sender.display_name || sender.handle || (sender.kind === 'owner' ? 'Owner' : 'Unknown');
}

function convLastSenderLabel(c) {
  const sid = c?.last?.sender_id;
  if (sid == null) return c?.last?.sender_name || '';
  const myId = viewer().id;
  if (myId != null && sid === myId) return 'You';
  const member = (c.members || []).find((m) => m.id === sid);
  if (member) return tipSenderLabel(member);
  const agent = agentById(sid);
  if (agent) return agent.display_name || agent.handle || '';
  if (S.board?.owner && S.board.owner.id === sid) return tipSenderLabel(S.board.owner);
  return c.last.sender_name || '';
}

function formatMessageTip(m, convId) {
  if (!m) return null;
  const who = tipSenderLabel(m.sender) || 'Unknown';
  const conv = convId != null ? S.convs.find((c) => c.id === convId) : null;
  const where = conv ? convTitle(conv) : '';
  const loc = where && where !== who ? `${who} in ${where}` : who;
  let body = trimTipText(B.plainExcerpt ? B.plainExcerpt(m.body || '') : m.body, 180);
  if (!body && Array.isArray(m.attachments) && m.attachments.length) {
    body = m.attachments.length === 1
      ? `[Attachment: ${m.attachments[0].filename || 'file'}]`
      : `[${m.attachments.length} attachments]`;
  }
  const head = `#${m.id} · ${loc}`;
  return { tip: body ? `${head}\n${body}` : head, fullTip: true, convId: convId != null ? Number(convId) : null, denied: false };
}

function findMessageTipNow(id) {
  if (S.conv && S.msgsConvId === S.conv.id) {
    const cur = S.msgs.find((m) => m.id === id);
    if (cur) return formatMessageTip(cur, S.conv.id);
  }
  for (const [cid, entry] of S.cache.entries()) {
    if (!S.convs.some((c) => c.id === cid)) continue;
    const hit = (entry?.msgs || []).find((m) => m.id === id);
    if (hit) return formatMessageTip(hit, cid);
  }
  for (const c of S.convs) {
    if (c.last && c.last.id === id) {
      const who = convLastSenderLabel(c);
      if (!who && B.isGroup(c)) break;
      const where = convTitle(c);
      const loc = who && where && where !== who ? `${who} in ${where}` : (who || where);
      const body = trimTipText(B.plainExcerpt ? B.plainExcerpt(c.last.excerpt || '') : c.last.excerpt, 180);
      const head = loc ? `#${id} · ${loc}` : `#${id}`;
      return { tip: body ? `${head}\n${body}` : head, fullTip: true, convId: c.id, denied: false };
    }
  }
  const cached = refTip.msgCache.get(id) || null;
  if (cached && cached.convId != null && !S.convs.some((c) => c.id === cached.convId)) {
    refTip.msgCache.delete(id);
    return null;
  }
  return cached;
}

function syncMessageChipTip(chip, allowFetch) {
  if (!chip || !chip.dataset) return;
  const id = Number(chip.dataset.msgId);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const cached = findMessageTipNow(id);
  if (cached) {
    applyChipTip(chip, cached);
    return;
  }
  const fallback = { tip: `Message #${id}`, fullTip: false, convId: null, denied: false };
  applyChipTip(chip, fallback);
  if (!allowFetch || !S.board) return;
  const key = `msg:${id}`;
  if (refTip.inFlight && refTip.inFlight.key === key) return;
  abortRefTipFetch();
  const ver = refTip.msgVersion;
  refTip.chip = chip;
  refTip.timer = setTimeout(async () => {
    refTip.timer = null;
    if (ver !== refTip.msgVersion || !chip.isConnected || !S.board) return;
    const abort = new AbortController();
    refTip.inFlight = { key, abort };
    try {
      const loc = await api('GET', `/api/v1/messages/${id}/location`, undefined, {}, { signal: abort.signal });
      if (ver !== refTip.msgVersion || abort.signal.aborted) return;
      const cid = loc && loc.conversation_id != null ? Number(loc.conversation_id) : null;
      if (cid == null || !S.convs.some((c) => c.id === cid)) {
        setMsgTipCache(id, { tip: `Message #${id}`, fullTip: false, convId: null, denied: true });
        return;
      }
      const win = await api('GET', `/api/v1/conversations/${cid}/messages?around=${id}&limit=1`,
        undefined, {}, { signal: abort.signal });
      if (ver !== refTip.msgVersion || abort.signal.aborted || !S.convs.some((c) => c.id === cid)) return;
      const msg = (win?.messages || []).find((m) => m.id === id);
      const info = msg
        ? formatMessageTip(msg, cid)
        : { tip: `Message #${id}`, fullTip: false, convId: cid, denied: true };
      setMsgTipCache(id, info);
      if (chip.isConnected) applyChipTip(chip, info);
    } catch (e) {
      if (ver !== refTip.msgVersion || abort.signal.aborted) return;
      if (e && (e.status === 403 || e.status === 404)) {
        setMsgTipCache(id, { tip: `Message #${id}`, fullTip: false, convId: null, denied: true });
      }
    } finally {
      if (refTip.inFlight && refTip.inFlight.abort === abort) refTip.inFlight = null;
    }
  }, 80);
}

for (const evName of ['pointerover', 'focusin']) {
  document.addEventListener(evName, (ev) => {
    const isTouch = evName === 'pointerover' && ev.pointerType === 'touch';
    const allowFetch = !isTouch && !mqNoHover.matches;
    const t = ev.target && ev.target.closest ? ev.target : null;
    if (!t) return;
    const taskChip = t.closest('.md-task-ref[data-task-id]');
    if (taskChip) { syncTaskChipTip(taskChip); return; }
    const projectChip = t.closest('.md-project-ref[data-project-id]');
    if (projectChip) { syncProjectChipTip(projectChip); return; }
    const memChip = t.closest('.md-memory-ref[data-memory-id]');
    if (memChip) { syncMemoryChipTip(memChip, allowFetch); return; }
    const msgChip = t.closest('.md-msg-ref[data-msg-id]');
    if (msgChip) { syncMessageChipTip(msgChip, allowFetch); }
  }, true);
}

for (const evName of ['pointerout', 'focusout']) {
  document.addEventListener(evName, (ev) => {
    if (!refTip.chip) return;
    if (refTip.chip.contains(ev.relatedTarget)) return;
    if (ev.target && refTip.chip.contains(ev.target)) abortRefTipFetch();
  }, true);
}

// Projects, with the task in view: clears a status filter that would hide it, then a calm pulse.
function jumpToTask(projectId, taskId) {
  const p = (S.board && S.board.projects || []).find((x) => x.id === projectId);
  if (!p) { toast('This project is no longer on the board.', 'bad'); return; }
  const t = (p.tasks || []).find((x) => x.id === taskId);
  if (t && S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && S.view.taskStatusFilter !== t.status) {
    S.view.taskStatusFilter = 'all';
  }
  if (t) {
    const index = projectTaskList(p, S.view.taskStatusFilter).indexOf(t);
    S.view.taskPage = { project: p.id, filter: S.view.taskStatusFilter, page: Math.floor(index / TASK_PAGE_SIZE) + 1 };
  }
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

function statusPill(a) {
  const act = activity(a);
  return h('span', { class: 'pill ' + act.cls, 'data-tip': act.title, 'data-status': act.key, text: act.label });
}

function applyRosterOrder(raw, opts) {
  const order = B.sanitizeRosterOrder(raw);
  const o = opts || {};
  const prevDisplayed = currentRosterOrder();
  S.rosterOrderConfirmed = order;
  if (o.confirm && (S.rosterOrderSaving || S.rosterOrderPending)) return;
  if (S.view) S.view.rosterOrder = order;
  if (S.board) S.board.roster_order = order;
  if (!o.fromStorage && store) store.view.patch({ rosterOrder: order });
  if (o.render && S.board && !B.isSameRosterOrder(prevDisplayed, order)) {
    renderAgents();
    if (MOD.senate?.renderControl && currentTab() === 'senate') MOD.senate.renderControl();
  }
}

function providerKey(raw) {
  return MOD.brand ? MOD.brand.key(raw) : String(raw || 'other').toLowerCase();
}

function currentRosterOrder() {
  return B.sanitizeRosterOrder((S.view && S.view.rosterOrder) || (S.board && S.board.roster_order) || null);
}

function stableAgents(list, def) {
  return B.sortWithOrder(list || [], def ? null : currentRosterOrder().agents, (a) => a.id, B.compareAgentFallback);
}
function stableHosts(list) {
  return B.sortWithOrder(list || [], currentRosterOrder().hosts, (x) => x.host, B.compareHostFallback);
}
function stablePools(provKey, pools) {
  const m = new Map((S.board?.pools || []).map((p, i) => [p.id, i]));
  const order = currentRosterOrder().pools?.[provKey];
  return B.sortWithOrder(pools || [], Array.isArray(order) ? order : [], (p) => p.id, (a, b) => B.comparePoolFallback(a, b, m));
}

function setRosterReorderMode(on) {
  const next = !!on && !isGuest() && mqTouchReorder.matches;
  if (rosterReorderUI) rosterReorderUI.cancelDrag();
  S.rosterReorderMode = next;
  if (next) ensureRosterReorder().catch(() => {});
  if (S.board) renderAgents();
}

function convWithAgent(id) {
  return S.convs.find((c) => c.kind === 'owner_agent' && c.members.some((m) => m.id === id)) || null;
}

function supportsImages(agent) { return !!(agent && agent.presence && agent.presence.capabilities &&
  agent.presence.capabilities.images === true); }

function pct(n) { return Math.max(0, Math.min(100, Number(n) || 0)); }

function fillClass(usedPct) { return usedPct >= 90 ? 'bad' : usedPct >= 70 ? 'warn' : ''; }

// Context window bands: under 30% calm, 30 to 60% normal, 60 to 80% warning, 80% and up critical.
function ctxBand(p) { return p >= 80 ? 'bad' : p >= 60 ? 'warn' : p >= 30 ? '' : 'ok'; }

// A 14 px ring for the context window, colored by band; the exact value is in the label.
function ctxRing(p) {
  const v = pct(p);
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('width', '14');
  svg.setAttribute('height', '14');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const circ = 2 * Math.PI * 6;
  [['ring-track', circ], ['ring-fill', circ * v / 100]].forEach(([cls, len]) => {
    const c = document.createElementNS(SVG_NS, 'circle');
    c.setAttribute('class', cls);
    c.setAttribute('cx', '8'); c.setAttribute('cy', '8'); c.setAttribute('r', '6');
    c.setAttribute('fill', 'none'); c.setAttribute('stroke', 'currentColor'); c.setAttribute('stroke-width', '2.6');
    c.setAttribute('stroke-dasharray', `${len.toFixed(2)} ${circ.toFixed(2)}`);
    c.setAttribute('transform', 'rotate(-90 8 8)');
    if (cls === 'ring-fill') c.setAttribute('stroke-linecap', v > 0 ? 'round' : 'butt');
    svg.append(c);
  });
  return h('span', { class: 'ctx-ring ' + (ctxBand(v) || 'mid'), role: 'img', 'data-tip': `Context window ${Math.round(v)}% used`,
    'aria-label': `Context window ${Math.round(v)}% used`, 'data-pct': Math.round(v) }, svg);
}

// A bar filled to `used` percent. opts: cls (band class), name, ariaLabel (what a screen reader hears,
// e.g. "Week 93% left" for quota windows, whose bars show what remains).
function meter(label, used, valueText, opts) {
  const fill = h('span', { class: 'fill ' + ((opts && opts.cls != null) ? opts.cls : fillClass(used)) });
  fill.style.width = pct(used) + '%';
  const name = label || (opts && opts.name) || '';
  const aria = (opts && opts.ariaLabel) || `${name} ${Math.round(pct(used))}%`.trim();
  return h(opts?.inline ? 'span' : 'div',
    { class: 'meter' + (label ? '' : ' no-label') + (opts && opts.stacked ? ' stacked' : '') + (opts && opts.sub ? ' is-sub' : '') },
    label ? h('span', { class: 'muted', text: label }) : null,
    h('span', { class: 'track', role: 'img', 'aria-label': aria }, fill),
    h('span', Object.assign({ class: 'val', text: valueText }, opts && opts.valAttrs)));
}

function miniMeter(label, used, gb, opts) {
  const fill = h('span', { class: 'fill ' + fillClass(used) });
  fill.style.width = pct(used) + '%';
  const attrs = { class: 'mini-meter' + (opts?.cls ? ' ' + opts.cls : '') };
  if (opts?.tip) attrs['data-tip'] = opts.tip;
  return h('span', attrs,
    h('span', { class: 'mm-top' }, h('span', { text: label }), h('span', { class: 'tnum', text: `${Math.round(pct(used))}%` })),
    h('span', { class: 'track', role: 'img', 'aria-label': opts?.ariaLabel || `${label} ${Math.round(pct(used))}% used` }, fill),
    gb ? h('span', { class: 'rail-gb', text: gb }) : null);
}

// Stage 5H: the civic pill beside a name. The Consul keeps its gold (and shows only "Consul"); a
// Senator gets the neutral one. tag: the compact form used inside message heads, rows and pickers.
// The role as a text pill, kept only where the role is the point (the Senate's Senators list); elsewhere the avatar's
// role coin carries it (Task #27).
function roleBadge(role) {
  const t = B.roleTag(role);
  return t ? h('span', { class: `pill ${t.cls}`, text: t.text }) : null;
}

function agentRow(a) {
  const p = a.presence || {};
  const st = p.status || {};
  const consul = a.role === 'consul';
  const expanded = S.view.expandedAgentIds.includes(a.id);
  const detailsId = 'agent-details-' + a.id;
  const conv = convWithAgent(a.id);
  const extras = [];
  const work = workText(a);
  const model = st.model ? st.model + (st.effort ? ` (${st.effort})` : '') : '';
  if (a.waiting) extras.push(`${a.waiting} waiting`);
  if (a.unconfirmed) extras.push(`${a.unconfirmed} unconfirmed`);
  const unread = B.ownerUnread(conv, S.view);
  if (unread) extras.push(`${unread} unread`);
  if (isMuted(a.id)) extras.push('muted');
  if (a.status === 'admitted' && onDemand(p)) {
    extras.push(p.last_activity_at ? 'last call ' + ago(p.last_activity_at) : 'on-demand');
  } else if (!extras.length && !work) {
    extras.push(p.effective_status === 'detached' ? 'not taking messages'
      : p.online ? 'online' : `last seen ${ago(p.last_checkin_at)}`);
  }
  const ctx = typeof st.context_pct === 'number' ? ctxRing(st.context_pct) : null;

  const admitted = a.status === 'admitted';
  // Task #22: the expand button lies under the row (it takes every click, middle-click and context menu);
  // the visible face sits on top and lets clicks through, except the work label, which is its own link.
  const role = roleName(a);
  const main = h('button', { type: 'button', class: 'agent-main', 'aria-expanded': String(expanded),
    'aria-controls': detailsId, 'data-focus': admitted ? 'agent-' + a.id : null,
    'aria-label': `${a.display_name}${role ? ', ' + role : ''}, details`,
    'data-tip': admitted ? 'Click for details · Middle-click to chat' : 'Click for details',
    onclick: () => {
      toggleIn(S.view.expandedAgentIds, a.id);
      if (admitted) {
        const nowExpanded = S.view.expandedAgentIds.includes(a.id);
        S.focusedAgentId = nowExpanded ? a.id : (S.view.expandedAgentIds[S.view.expandedAgentIds.length - 1] || null);
      }
      renderAgents();
      trackRecentView();
    },
    oncontextmenu: admitted ? (ev) => openAgentMenu(ev, a) : null,
    onkeydown: admitted ? (ev) => { if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openAgentMenu(ev, a); } : null },
    h('span', { class: 'agent-chev', 'aria-hidden': 'true' }, icon('chevron', 14)));
  // The work label opens the work; its secondary gestures match the row's: the context menu (right-click,
  // Shift+F10, the menu key) and middle-click to chat (Sama's review).
  const workBtn = work ? h('button', { type: 'button', class: 'agent-work', 'data-tip': `${work}: ${workHint(a.current_work)}`,
    onclick: () => goToWork(a.current_work),
    oncontextmenu: admitted ? (ev) => openAgentMenu(ev, a) : null,
    onkeydown: admitted ? (ev) => { if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openAgentMenu(ev, a); } : null },
  work) : null;
  if (workBtn && admitted) B.bindMiddleClick(workBtn, () => openWith(a));
  const face = h('div', { class: 'agent-face' },
    avatar(a, 'md', { status: presenceDot(a) }),
    h('span', { class: 'agent-text' },
      h('span', { class: 'agent-line1' },
        h('span', { class: 'agent-name', text: a.display_name }),
        p.provider ? prov(p.provider, 13, null) : null,
        ctx,
        model ? h('span', { class: 'agent-model', 'data-tip': model, text: model }) : null,
        B.modelPending(a) ? h('span', { class: 'model-pending', 'data-tip': 'Model change pending',
          'aria-label': 'Model change pending' }, h('span', { class: 'model-pending-dot', 'aria-hidden': 'true' })) : null),
      h('span', { class: 'agent-line2' },
        a.hold ? h('span', { class: 'pill hold', 'data-tip': `Held${a.hold.reason ? ': ' + a.hold.reason : ''}`, text: 'held' }) : null,
        statusPill(a),
        workBtn,
        extras.length ? h('span', { class: 'agent-extra', 'data-tip': extras.join(', '), text: extras.join(', ') }) : null)));

  // Chat is a gesture, not chrome: middle-click the row (the drawer keeps "Message" for keyboard and touch).
  if (admitted) B.bindMiddleClick(main, () => openWith(a));
  const grip = admitted ? rosterGrip() : null;
  if (grip) grip.oncontextmenu = (ev) => openAgentMenu(ev, a, main);
  const row = h('div', { class: 'agent-row' + (expanded ? ' is-open' : '') }, grip, main, face);
  const wrap = h('div', { class: 'agent' + (consul ? ' is-consul' : '') + (a.hold ? ' is-held' : ''),
    'data-agent-id': a.id,
    'data-reorder-scope': admitted ? 'agent' : null,
    'data-reorder-key': admitted ? String(a.id) : null }, row);
  if (expanded) wrap.append(agentDetails(a, detailsId));
  return wrap;
}

function rowAdder(dl) {
  return (k, v, cls) => dl.append(h('dt', { class: cls || null, text: k }), h('dd', { class: cls || null }, v));
}

function agentDetails(a, id) {
  const p = a.presence || {};
  const mcp = p.connector === 'mcp';
  const st = p.status || {};
  const kv = h('dl', { class: 'kv' });
  const add = rowAdder(kv);
  const role = roleName(a);
  if (role) add('Role', role);
  const away = !p.online || p.effective_status === 'offline' || p.effective_status === 'stale';
  if (mcp) add('Status', [statusPill(a), h('span', { class: 'muted' }, p.last_activity_at
    ? [' · Last MCP call ', agoNode(p.last_activity_at)] : ' · No MCP calls yet')]);
  else add('Status', [statusPill(a), p.effective_since ? h('span', { class: 'muted' }, ' since ', agoNode(p.effective_since)) : null,
    away && p.last_checkin_at ? h('span', { class: 'muted' }, ' · last check-in ', agoNode(p.last_checkin_at)) : null]);
  const link = workLink(a);
  if (link) add(a.current_work.kind === 'reply' ? 'Replying' : 'Working on', link);
  if (p.effective_status === 'stale') {
    const quiet = p.effective_since && S.board && S.board.settings ? p.effective_since - S.board.settings.progress_stale_sec : null;
    add('Progress', h('span', { class: 'muted' }, quiet ? ['no progress update since ', agoNode(quiet)] : 'no recent progress update'));
  }
  // Problems only: a detached stream promotes its plumbing rows, in the warning tone.
  const detached = p.effective_status === 'detached' || st.attached === false;
  if (!mcp && detached) {
    add('Stream', 'not attached', 'is-warn');
    add('Consumer', consumerNode(a), 'is-warn');
    add('Wake', wakeNode(a.control), 'is-warn');
  }
  add(mcp ? 'Client' : 'Host', [mcp ? mcpLabel(p) : p.host ? hostName(p.host) : 'unknown',
    h('span', { class: 'muted', text: ' · @' + a.handle })]);
  const pl = a.pool ? (S.board.pools || []).find((x) => x.id === a.pool.id) : null;
  if (!mcp && pl && isLocalPool(pl)) {
    const li = pl.local_info || {};
    const lm = [localModelText(li), [li.engine, formatContextTokens(li.context_tokens)].filter(Boolean).join(' · ')].filter(Boolean).join(' · ');
    if (lm) add('Local model', lm);
    const spd = localSpeedNode(li);
    const hw = localHardwareText(li);
    if (spd || hw) {
      add('Speed', [
        ...(Array.isArray(spd) ? spd : spd ? [spd] : []),
        spd && hw ? ' · ' : null,
        hw ? h('span', { class: 'tnum', text: hw }) : null,
      ]);
    }
  }
  if (!mcp) add('Pool', a.pool
    ? (pl && isLocalPool(pl) ? `${poolDisplayName(pl)} (Local · Unlimited)`
      : `${pl ? poolDisplayName(pl) : a.pool.label}${a.pool.is_reporter ? ' (usage reporter)' : ''}`)
    : 'Not in a pool');

  const links = h('div', { class: 'agent-links' },
    mcp ? null : h('button', { type: 'button', class: 'work-link', 'data-act': 'work-inspector', 'data-tip': 'Inspect live work and waiting queue',
      onclick: (ev) => openWorkInspector(a.id, ev.currentTarget) },
    'Queue', h('span', { class: 'muted', text: ` · ${a.waiting || 0} waiting${a.unconfirmed ? `, ${a.unconfirmed} unconfirmed` : ''}` })),
    h('button', { type: 'button', class: 'work-link', 'data-act': 'agent-memory', 'data-tip': 'Inspect agent memory and private diary',
      onclick: (ev) => openAgentMemoryDrawer(a.id, ev.currentTarget) }, 'Memory & diary'));

  const supportsCompact = a.status === 'admitted' && p.capabilities?.compact === true;
  const showContext = supportsCompact || typeof st.context_pct === 'number';
  const dk = h('dl', { class: 'kv' });
  const addD = rowAdder(dk);
  if (mcp) {
    addD('Protocol', 'Remote MCP');
    addD('Provider', providerName(p.provider));
    addD('Client', mcpLabel(p));
  } else {
    if (!showContext) addD('Context', 'unknown');
    addD('Runtime', [p.provider ? prov(p.provider, 14) : null, ' ',
      [providerName(p.provider), p.runtime, p.connector].filter(Boolean).join(' · ') || 'unknown']);
  }
  addD('Delivery', (p.modes || ['queue']).map(modeLabel).join(', '));
  addD('Images', supportsImages(a) ? 'accepted' : 'text only');
  if (!mcp && !detached) {
    addD('Stream', st.attached === false ? 'not attached' : st.attached ? 'attached' : 'unknown');
    addD('Consumer', consumerNode(a));
    addD('Wake', wakeNode(a.control));
  }
  addD('Address', a.address || 'unknown');
  const diag = h('details', { class: 'agent-diag' },
    h('summary', { 'data-focus': 'diag-' + a.id }, h('span', { text: 'Connection details' }),
      h('span', { class: 'muted agent-diag-sub', text: [p.runtime, p.connector].filter(Boolean).join(' · ') })), dk);
  if (S.agentDiagOpen.has(a.id)) diag.open = true;
  diag.addEventListener('toggle', () => { if (diag.open) S.agentDiagOpen.add(a.id); else S.agentDiagOpen.delete(a.id); });

  return h('div', { class: 'agent-details', id }, kv, links, diag, mcp ? null : modelSection(a),
    !mcp && showContext ? compactSection(a, { supportsCompact }) : null, controlSection(a));
}

function controlSection(a) {
  const muted = isMuted(a.id);
  const box = h('section', { class: 'model-ctl control-ctl', 'aria-label': `Control for ${a.display_name}` });
  const badge = a.status !== 'admitted' ? h('span', { class: 'pill bad model-state', role: 'status', text: 'Revoked' })
    : a.hold ? h('span', { class: 'pill hold model-state', role: 'status', text: 'Held' }) : null;
  if (badge) box.append(h('div', { class: 'model-ctl-head' }, h('span', { class: 'model-ctl-title', text: 'Control' }), badge));
  if (a.status !== 'admitted') {
    box.append(h('div', { class: 'model-ctl-actions control-actions' },
      h('button', { type: 'button', class: 'ghost', onclick: () => readmit(a) }, 'Re-admit')));
    return box;
  }
  const holdNote = a.hold ? ['Held ', agoNode(a.hold.since), a.hold.reason ? ` · ${a.hold.reason}` : '', '. Messages wait on the server.'] : null;
  box.append(
    h('div', { class: 'model-ctl-actions control-actions' },
      h('button', { type: 'button', class: 'primary', onclick: () => openWith(a) }, 'Message'),
      h('button', { type: 'button', class: 'ghost', 'data-act': 'edit-avatar', 'aria-label': 'Edit name & avatar',
        'data-tip': 'Edit name & avatar', onclick: () => openAvatarDialog(a) }, 'Edit profile'),
      wakeButton(a)),
    h('div', { class: 'control-switches', role: 'group', 'aria-label': `Delivery and alert controls for ${a.display_name}` },
      h('button', { type: 'button', role: 'switch', class: 'control-switch-row is-hold', 'aria-checked': String(!!a.hold),
        'data-focus': 'hold-' + a.id, 'data-act': 'hold', 'data-tip': 'Stop handing it new messages without revoking access',
        onclick: () => setHold(a, !a.hold) },
      h('span', { class: 'control-switch-text' }, h('span', { text: 'Hold delivery' }),
        holdNote ? h('small', { class: 'hold-inline-note' }, holdNote) : null),
      h('span', { class: 'notify-switch', 'aria-hidden': 'true' })),
      h('button', { type: 'button', role: 'switch', class: 'control-switch-row', 'aria-checked': String(muted),
        'data-focus': 'mute-' + a.id, 'data-act': 'mute', onclick: () => { toggleIn(S.view.mutedAgentIds, a.id); renderAgents(); } },
      h('span', { class: 'control-switch-text' }, h('span', { text: 'Mute notifications' })),
      h('span', { class: 'notify-switch', 'aria-hidden': 'true' }))),
    h('div', { class: 'control-danger' }, h('button', { type: 'button', class: 'danger', onclick: () => revoke(a) }, 'Revoke')));
  return box;
}

function compactSection(a, opts) {
  const supportsCompact = opts ? opts.supportsCompact !== false : (a.status === 'admitted' && a.presence?.capabilities?.compact === true);
  const st = (a.presence && a.presence.status) || {};
  const row = a.compact;
  const state = row?.status;
  const pending = state === 'queued' || state === 'pending_turn_end';
  const busy = !!S.compactBusy[a.id];
  const at = row ? (row.acked_at || row.updated_at) : 0;
  const fresh = state === 'applied' && at && Date.now() / 1000 - at < 600;
  const labels = { queued: 'Queued', pending_turn_end: 'After this turn', applying: 'Compacting…', applied: 'Compacted', failed: 'Failed' };
  const showPill = supportsCompact && labels[state] && (state !== 'applied' || fresh);
  const tone = state === 'failed' ? 'bad' : state === 'applied' ? 'ok' : 'info';
  const box = h('section', { class: 'model-ctl context-ctl', 'aria-label': 'Context for ' + a.display_name });
  const head = h('div', { class: 'model-ctl-head' }, h('span', { class: 'model-ctl-title', text: 'Context' }),
    showPill ? h('span', { class: 'pill model-state ' + tone, role: 'status', text: labels[state] }) : null);
  if (supportsCompact) {
    const acts = h('div', { class: 'model-ctl-actions' },
      h('button', { type: 'button', class: 'ghost', 'data-focus': 'compact-' + a.id, 'data-act': 'compact',
        disabled: busy || pending || state === 'applying', onclick: () => changeCompact(a) }, 'Compact now'));
    if (pending) acts.append(h('button', { type: 'button', class: 'ghost', 'data-focus': 'compact-cancel-' + a.id,
      'data-act': 'compact-cancel', disabled: busy, onclick: () => changeCompact(a, row.request_id) }, 'Cancel'));
    head.append(acts);
  }
  box.append(head);
  if (typeof st.context_pct === 'number') {
    box.append(meter('', st.context_pct, Math.round(st.context_pct) + '%', { name: 'Context used', cls: ctxBand(st.context_pct) }));
  }
  if (!supportsCompact) {
    box.append(h('p', { class: 'model-ctl-desc muted', text: (typeof st.context_pct === 'number' ? '' : 'Usage unknown. ') + 'Compaction unavailable on this runtime.' }));
    return box;
  }
  const auto = st.auto_compact_paused ? 'Auto paused: the last one freed too little'
    : Number.isInteger(st.auto_compact_pct) ? `Auto at ${st.auto_compact_pct}%` : 'Auto off';
  const parts = [typeof st.context_pct === 'number' ? null : 'Usage unknown', auto];
  let last = null;
  if (state === 'applied') {
    const b = row.before_pct == null ? null : Math.round(row.before_pct) + '%';
    const f = row.after_pct == null ? null : Math.round(row.after_pct) + '%';
    const figs = b && f ? `${b} → ${f}, ` : b ? `from ${b}, ` : f ? `to ${f}, ` : '';
    const prefix = row.origin === 'auto' ? 'last auto ' : 'last ';
    last = h('span', {}, prefix, figs, agoNode(at));
  }
  box.append(h('p', { class: 'model-ctl-foot' }, parts.filter(Boolean).join(' · '), last ? ' · ' : null, last));
  if (state === 'failed' || S.compactError[a.id]) {
    box.append(h('p', { class: 'error model-ctl-error', role: 'alert', text: S.compactError[a.id] || row.error || 'Compaction failed.' }));
  }
  return box;
}

async function changeCompact(a, cancelId) {
  if (S.compactBusy[a.id]) return;
  if (!cancelId && !window.confirm('Compact ' + a.display_name +
      "'s context? After the current turn, the conversation so far is replaced by a summary. This can't be undone.")) return;
  const url = '/api/v1/admin/principals/' + a.id + '/compact';
  S.compactBusy[a.id] = true;
  delete S.compactError[a.id];
  renderAgents();
  try {
    const result = cancelId ? await api('DELETE', url + '?expected_request_id=' + encodeURIComponent(cancelId))
      : await api('POST', url, {});
    const live = agentById(a.id);
    if (live) live.compact = result.compact;
  } catch (e) {
    S.compactError[a.id] = e.message;
  } finally {
    delete S.compactBusy[a.id];
    renderAgents();
  }
}

// --- Stage 5D: model and effort, strictly from the agent's reported model_catalog -------------------
// S.modelDraft keeps the owner's unsaved choice per agent across re-renders (board refreshes, events);
// S.modelNote holds a short per-agent message (an error, "Refresh requested").

function modelSection(a) {
  const ctl = B.modelControl(a);
  const cat = ctl.catalog;
  const sel = B.modelSelection(a, S.modelDraft[a.id]);
  const status = B.modelStatus(a.model_config, cat, a.presence?.status);
  const note = S.modelNote[a.id];
  const busy = S.modelBusy[a.id];
  const locked = !ctl.ready || !!busy;
  const model = cat ? cat.models.find((m) => m.id === sel.model) : null;
  const changed = B.modelChanged(a, S.modelDraft[a.id]);
  const box = h('section', { class: 'model-ctl', 'aria-label': `Model and effort for ${a.display_name}`, 'data-agent-id': a.id });
  box.append(h('div', { class: 'model-ctl-head' },
    h('span', { class: 'model-ctl-title', text: 'Model' }),
    status ? h('span', { class: `pill model-state ${status.tone}`.trim(), 'data-status': status.status, role: 'status',
      'data-tip': status.detail || null, text: status.status === 'failed' || !status.pending ? status.label : `${status.label}: ${status.detail}` }) : null,
    h('button', { type: 'button', class: 'quiet model-refresh', 'data-act': 'model-refresh', 'data-focus': `model-refresh-${a.id}`,
      'aria-label': 'Refresh model list', disabled: !ctl.canRefresh || !!busy,
      'data-tip': ctl.canRefresh ? 'Refresh model list' : 'The agent must be online', onclick: () => refreshCatalog(a) }, icon('rotateCcw', 15))));
  if (cat && cat.models.length) {
    const modelSel = h('select', { 'data-focus': `model-${a.id}`, 'aria-label': `Model for ${a.display_name}`, disabled: locked,
      onchange: (ev) => {
        const m = cat.models.find((x) => x.id === ev.target.value);
        const prev = S.modelDraft[a.id] || sel;
        const nextEffort = B.pickEffort(m, prev.effort);
        const keptExplicit = !!(S.modelDraft[a.id] && S.modelDraft[a.id].effortExplicit
          && nextEffort && prev.effort && nextEffort.toLowerCase() === prev.effort.toLowerCase());
        S.modelDraft[a.id] = { model: m.id, effort: nextEffort, effortExplicit: keptExplicit };
        renderAgents();
      } },
    ...cat.models.map((m) => h('option', { value: m.id, selected: m.id === sel.model, text: m.label })));
    const row = h('div', { class: 'model-ctl-row' }, h('label', {}, 'Model', modelSel));
    if (model && model.efforts.length) {
      row.append(h('label', {}, 'Effort', h('select', { 'data-focus': `effort-${a.id}`, 'aria-label': `Effort for ${a.display_name}`,
        disabled: locked, onchange: (ev) => { S.modelDraft[a.id] = { model: sel.model, effort: ev.target.value, effortExplicit: true }; renderAgents(); } },
      ...model.efforts.map((e) => h('option', { value: e, selected: e === sel.effort, text: e })))));
    } else {
      row.append(h('p', { class: 'model-ctl-noeffort muted', text: 'No effort options for this model' }));
    }
    box.append(row);
    if (model && model.description) box.append(h('p', { class: 'model-ctl-desc muted is-clamped', 'data-tip': model.description, text: model.description }));
  }
  if (!ctl.ready) box.append(h('p', { class: 'model-ctl-note', 'data-reason': ctl.reason, text: ctl.note }));
  if (status && status.status === 'failed') box.append(h('p', { class: 'error model-ctl-error', role: 'alert', text: status.detail }));
  if (note) box.append(h('p', { class: (note.bad ? 'error ' : 'muted ') + 'model-ctl-msg', role: note.bad ? 'alert' : 'status', text: note.text }));
  if ((changed && !locked) || busy === 'apply' || (status && status.cancellable)) {
    const actions = h('div', { class: 'model-ctl-actions' });
    if ((changed && !locked) || busy === 'apply') {
      actions.append(h('button', { type: 'button', class: 'primary', 'data-act': 'model-apply',
        'data-focus': `model-apply-${a.id}`, disabled: locked, onclick: () => applyModel(a, sel) },
      busy === 'apply' ? 'Applying…' : 'Apply'));
    }
    if (status && status.cancellable) {
      actions.append(h('button', { type: 'button', class: 'ghost', 'data-act': 'model-cancel', 'data-focus': `model-cancel-${a.id}`,
        disabled: !!busy, onclick: () => cancelModel(a) }, 'Cancel'));
    }
    box.append(actions);
  }
  return box;
}

async function modelCall(a, kind, run) {
  S.modelBusy[a.id] = kind;
  delete S.modelNote[a.id];
  renderAgents();
  try { await run(); }
  catch (e) { S.modelNote[a.id] = { bad: true, text: `Could not ${kind === 'apply' ? 'apply' : kind === 'cancel' ? 'cancel' : 'refresh'}: ${e.message}` }; }
  finally { delete S.modelBusy[a.id]; renderAgents(); }
}

function applyModel(a, sel) {
  return modelCall(a, 'apply', async () => {
    const base = B.modelSelection(a, null);
    const draft = S.modelDraft[a.id];
    const modelOnly = !!(draft && !draft.effortExplicit && sel.model && sel.model !== base.model);
    const r = await api('PUT', `/api/v1/admin/principals/${a.id}/model-config`, B.modelRequest(sel, { modelOnly }));
    const live = agentById(a.id);
    if (live && r && r.model_config) live.model_config = r.model_config;   // the principal event confirms it
    delete S.modelDraft[a.id];
  });
}

function cancelModel(a) {
  return modelCall(a, 'cancel', async () => {
    const r = await api('DELETE', `/api/v1/admin/principals/${a.id}/model-config`);
    const live = agentById(a.id);
    if (live && live.model_config) live.model_config = (r && r.model_config) || Object.assign({}, live.model_config, { status: 'cancelled' });
  });
}

function refreshCatalog(a) {
  return modelCall(a, 'refresh', async () => {
    await api('POST', `/api/v1/admin/principals/${a.id}/model-catalog/refresh`, {});
    S.modelNote[a.id] = { bad: false, text: 'Refresh requested. The list updates when the connector answers.' };
  });
}

// --- Stage 4B control plane: consumer liveness and Consul wake ---------------------------

function wakeLabel(ctrl) {
  const k = (ctrl && ctrl.wake_kind) || 'none';
  return WAKE_KINDS[k] || k;
}

// Is a connector currently claiming (or recently claimed) this agent's messages?
function consumerNode(a) {
  const p = (a && a.presence) || {};
  const on = !!p.consumer_active;
  return h('span', { class: 'consumer ' + (on ? 'is-on' : 'is-off'),
    'data-tip': on ? 'A connector is taking this agent\'s messages' : 'No connector is taking this agent\'s messages right now' },
  h('span', { class: 'consumer-dot', 'aria-hidden': 'true' }), h('span', { text: on ? 'active' : 'inactive' }),
  !on && p.last_claim_at ? h('span', { class: 'consumer-sub muted' }, agoNode(p.last_claim_at, 'last claim ')) : null);
}

function wakeNode(ctrl) {
  const c = ctrl || {};
  return h('span', { class: 'wake-info' }, h('span', { class: 'wake-kind', text: wakeLabel(c) }),
    c.wake_target ? h('code', { class: 'wake-target', 'data-tip': c.wake_target, text: c.wake_target }) : null);
}

function wakeButton(a, cls) {
  const ctrl = a.control || {};
  const b = h('button', { type: 'button', class: (cls || 'ghost') + ' wake-btn', 'data-wake': a.id,
    'data-tip': ctrl.wake_kind && ctrl.wake_kind !== 'none' ? `Wake ${a.display_name} through ${wakeLabel(ctrl)}`
      : `Signal ${a.display_name}'s waiting connector (no wake method registered)`,
    onclick: () => wakeAgent(a, b) }, icon('wake', 14), h('span', { text: 'Wake' }));
  return b;
}

async function wakeAgent(a, btn) {
  const label = btn ? btn.querySelector('span') : null;
  const hadFocus = !!btn && document.activeElement === btn;
  const controlRowId = btn?.closest?.('#senate-control .control-row')?.dataset?.agentId || null;
  if (btn) { btn.disabled = true; if (label) label.textContent = 'Waking…'; }
  try {
    const r = await api('POST', `/api/v1/consul/agents/${a.id}/wake`, { reason: 'woken by the owner from the board' });
    const via = r.control && r.control.wake_kind && r.control.wake_kind !== 'none' ? ` through ${wakeLabel(r.control)}` : '';
    toast(`Wake signal sent to ${a.display_name}${via}.`, 'ok');
    schedule({ board: true });
  } catch (e) {
    if (e.name !== 'AbortError') toast(`Could not wake ${a.display_name}: ${e.message}`, 'bad');
  } finally {
    if (btn) {
      btn.disabled = false;
      if (label) label.textContent = 'Wake';
      // Disabling a focused button clears activeElement to <body> (HTML focus-fixup); restore it for keyboard continuity.
      if (hadFocus && (!document.activeElement || document.activeElement === document.body)) {
        if (btn.isConnected) btn.focus({ preventScroll: true });
        else if (controlRowId) {
          const nextBtn = $('senate-control')?.querySelector(`.control-row[data-agent-id="${CSS.escape(controlRowId)}"] .wake-btn`);
          if (nextBtn) nextBtn.focus({ preventScroll: true });
        }
      }
    }
  }
}

// Compact chevron for machine and pool cards, the same as agent rows (rotates when expanded).
function railChev(expanded) {
  return h('span', { class: 'rail-chev' }, icon('chevron', 14),
    h('span', { class: 'sr-only', text: expanded ? 'Hide details' : 'Show details' }));
}

function hostRow(host) { return ((S.board && S.board.hosts) || []).find((x) => x.host === host) || null; }
function hostName(host) { const r = hostRow(host); return (r && r.display_name) || host.replace(/\.local$/, ''); }

function railGroup(card, agents, details, offline, pageOpts) {
  let shown = agents;
  let pagerEl = null;
  if (pageOpts) {
    const per = pageOpts.pageSize || B.LIST_PAGE_SIZE;
    const paged = B.paginate(agents, pageOpts.page || 1, per);
    if (typeof pageOpts.sync === 'function') pageOpts.sync(paged.page);
    shown = paged.items;
    pagerEl = paged.pages > 1
      ? listPagerFor(paged.page, paged.pages, agents.length, per, pageOpts.label || 'Agent pages',
          pageOpts.onPage, { compact: true })
      : null;
  }
  const listAttrs = { class: 'rail-agents' };
  if (pageOpts && pageOpts.scope) listAttrs['data-pager-scope'] = pageOpts.scope;
  const listChildren = shown.length ? shown.map(agentRow) : [h('p', { class: 'list-empty', text: 'No agents' })];
  if (pagerEl) listChildren.push(pagerEl);
  const g = h('div', { class: 'rail-group' + (offline ? ' is-offline' : '') }, card,
    h('div', listAttrs, ...listChildren));
  if (details) g.append(details);
  return g;
}

function hostMem(m) {
  const total = m.mem_total_gb;
  const used = m.mem_used_gb != null ? m.mem_used_gb : (total != null && m.mem_free_gb != null ? total - m.mem_free_gb : null);
  const p = typeof m.mem_used_pct === 'number' ? m.mem_used_pct : (total && used != null ? 100 * used / total : null);
  return { p, gb: used != null && total ? `${fmtGB(used)} / ${fmtGB(total)} GB` : null };
}

function hostDisk(m) {
  const total = m.disk_total_gb;
  const used = total != null && m.disk_free_gb != null ? Math.max(0, total - m.disk_free_gb) : null;
  const p = typeof m.disk_used_pct === 'number' ? m.disk_used_pct : (total && used != null ? 100 * used / total : null);
  const rawVols = Array.isArray(m.disk_volumes) ? m.disk_volumes : [];
  const vols = rawVols
    .filter((v) => v && typeof v.label === 'string' && typeof v.total_gb === 'number' && v.total_gb > 0)
    .map((v) => {
      const vUsed = typeof v.free_gb === 'number' ? Math.max(0, v.total_gb - v.free_gb) : null;
      const vPct = typeof v.used_pct === 'number' ? v.used_pct : (vUsed != null ? 100 * vUsed / v.total_gb : null);
      return {
        label: v.label,
        p: vPct,
        gb: vUsed != null ? `${fmtGB(vUsed)} / ${fmtGB(v.total_gb)} GB` : `${fmtGB(v.total_gb)} GB`,
      };
    });
  return {
    p,
    gb: used != null && total ? `${fmtGB(used)} / ${fmtGB(total)} GB` : null,
    vols,
    label: vols.length > 1 ? `Disk (${vols.length})` : 'Disk',
  };
}

function hostGpu(m) {
  const raw = Array.isArray(m.gpus) ? m.gpus : [];
  const gpus = raw
    .filter((g) => g && typeof g.name === 'string' && g.name.trim())
    .map((g) => {
      const name = g.name.trim();
      const util = typeof g.util_pct === 'number' ? g.util_pct : null;
      const vTotal = typeof g.vram_total_gb === 'number' && g.vram_total_gb > 0 ? g.vram_total_gb : null;
      const vUsed = typeof g.vram_used_gb === 'number' ? Math.max(0, g.vram_used_gb) : null;
      const vPct = typeof g.vram_used_pct === 'number' ? g.vram_used_pct : (vTotal && vUsed != null ? 100 * vUsed / vTotal : null);
      const vText = vUsed != null && vTotal ? `${fmtGB(vUsed)} / ${fmtGB(vTotal)} GB` : (vPct != null ? `${Math.round(pct(vPct))}%` : null);
      return { name, util, vTotal, vUsed, vPct, vText };
    });
  if (!gpus.length) return null;
  const withVramPair = gpus.filter((g) => g.vTotal != null && g.vUsed != null);
  const vramTotal = withVramPair.reduce((s, g) => s + g.vTotal, 0);
  const vramUsed = withVramPair.reduce((s, g) => s + g.vUsed, 0);
  const vramPcts = gpus.map((g) => g.vPct).filter((v) => v != null);
  const utils = gpus.map((g) => g.util).filter((v) => v != null);
  const maxUtil = utils.length ? Math.max(...utils) : null;

  let p = null;
  let metricKind = null;
  let sub = null;
  if (vramTotal > 0) {
    p = 100 * vramUsed / vramTotal;
    metricKind = 'VRAM';
    sub = `${fmtGB(vramUsed)} / ${fmtGB(vramTotal)} GB` + (maxUtil != null ? ` · ${Math.round(pct(maxUtil))}%` : '');
  } else if (vramPcts.length) {
    p = Math.max(...vramPcts);
    metricKind = 'VRAM';
    sub = (gpus.length === 1 ? gpus[0].name : `${gpus.length} GPUs`) + (maxUtil != null ? ` · ${Math.round(pct(maxUtil))}%` : '');
  } else if (maxUtil != null) {
    p = maxUtil;
    metricKind = 'compute';
    sub = gpus.length === 1 ? gpus[0].name : `${gpus.length} GPUs`;
  } else {
    sub = gpus.length === 1 ? gpus[0].name : `${gpus.length} GPUs`;
  }
  const label = gpus.length > 1 ? `GPU (${gpus.length})` : 'GPU';
  const tipParts = [gpus.length === 1 ? gpus[0].name : `${gpus.length} GPUs (${gpus.map((g) => g.name).join(', ')})`];
  if (vramTotal > 0) tipParts.push(`VRAM ${fmtGB(vramUsed)} / ${fmtGB(vramTotal)} GB (${Math.round(pct(p))}%)`);
  else if (vramPcts.length) tipParts.push(`VRAM ${Math.round(pct(p))}%`);
  if (maxUtil != null) tipParts.push(`compute ${Math.round(pct(maxUtil))}%`);
  return { gpus, p, label, sub, metricKind, tip: tipParts.join(' · ') };
}

function machineRosterItems(admitted) {
  const hosts = stableHosts(S.board.hosts || []);
  const placed = new Set();
  const entries = hosts.map((host) => {
    const agents = stableAgents(host.agent_ids.map(agentById).filter((a) => a && a.status === 'admitted'));
    agents.forEach((a) => placed.add(a.id));
    return { host, agents, scope: 'host:' + host.host };
  });
  const unknown = stableAgents(admitted.filter((a) => !placed.has(a.id)));
  const remote = unknown.filter(a => onDemand(a.presence));
  const plain = unknown.filter(a => !onDemand(a.presence));
  if (remote.length) entries.push({ agents: remote, scope: 'mcp:hosts', name: 'Remote MCP', sub: 'External client · On-demand' });
  if (plain.length) entries.push({ agents: plain, scope: 'host:__unknown__', name: 'Unknown host', sub: 'No telemetry',
    dim: !plain.some(a => a.presence.online) });
  return entries;
}

function unpooledRail({ name, sub, agents, scope, dim }) {
  const card = h('div', { class: 'rail-card' }, h('span', { class: 'rail-name', text: name }),
    h('span', { class: 'rail-sub', text: sub }));
  return railGroup(card, agents, null, dim, {
    page: S.agentPages.groups[scope] || 1, scope, label: name + ' agent pages',
    sync: p => { S.agentPages.groups[scope] = p; },
    onPage: (p, dir) => {
      S.agentPages.groups[scope] = p;
      renderAgents();
      focusListPager($('roster-groups')?.querySelector(`[data-pager-scope="${CSS.escape(scope)}"]`), dir, liveControl($('roster-groups')));
    },
  });
}

function renderByMachine(root, admitted) {
  const entries = machineRosterItems(admitted);
  const pagedHosts = B.paginate(entries, S.agentPages.hosts || 1, B.LIST_PAGE_SIZE);
  S.agentPages.hosts = pagedHosts.page;
  for (const entry of pagedHosts.items) {
    if (!entry.host) {
      root.append(unpooledRail(entry));
      continue;
    }
    const host = entry.host;
    const agents = entry.agents;
    const m = host.metrics || {};
    const mem = hostMem(m);
    const disk = hostDisk(m);
    const gpu = hostGpu(m);
    const expanded = S.view.expandedMachineIds.includes(host.host);
    const name = host.display_name || host.host;
    const aliased = name !== host.host;
    const detailsId = 'host-details-' + host.host.replace(/[^a-zA-Z0-9_-]/g, '_');
    const card = h('button', { type: 'button', class: 'rail-card', 'aria-expanded': String(expanded),
      'aria-controls': detailsId, 'data-host': host.host, 'data-focus': 'host:' + host.host, 'aria-haspopup': 'menu',
      'data-tip': aliased ? `${name} (${host.host}). Right-click to rename.` : `${host.host}. Right-click to rename.`,
      onclick: () => { toggleIn(S.view.expandedMachineIds, host.host); renderAgents(); },
      oncontextmenu: (ev) => openHostMenu(ev, host),
      onkeydown: (ev) => {
        if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openHostMenu(ev, host);
      } },
      h('span', { class: 'rail-title' }, rosterGrip(), h('span', { class: 'rail-name', text: aliased ? name : name.replace(/\.local$/, '') }),
        railChev(expanded)),
      h('span', { class: 'rail-sub', text: `${host.online_count} of ${agents.length} online` }),
      m.os ? h('span', { class: 'rail-sub', text: [m.os, m.arch].filter(Boolean).join(' ') }) : null,
      mem.p != null ? miniMeter('RAM', mem.p, mem.gb) : null,
      disk.p != null ? miniMeter(disk.label, disk.p, disk.gb) : null,
      gpu ? (gpu.p != null
        ? miniMeter(gpu.label, gpu.p, gpu.sub, {
            cls: 'is-gpu', tip: gpu.tip,
            ariaLabel: `${gpu.label} ${gpu.metricKind} ${Math.round(pct(gpu.p))}% used`,
          })
        : h('span', { class: 'rail-sub rail-gpu-only', 'data-tip': gpu.tip, text: `${gpu.label}: ${gpu.sub}` })) : null);
    let details = null;
    if (expanded) {
      details = h('div', { class: 'rail-details', id: detailsId });
      if (mem.p != null) details.append(meter('RAM', mem.p, mem.gb || `${Math.round(mem.p)}%`));
      if (disk.p != null) details.append(meter(disk.label, disk.p, disk.gb || `${Math.round(disk.p)}% used`));
      if (disk.vols.length > 1) {
        const volList = h('div', { class: 'rail-submeters', 'aria-label': 'Disk volumes' });
        for (const v of disk.vols) {
          if (v.p != null) volList.append(meter(v.label, v.p, v.gb, { sub: true }));
        }
        if (volList.childElementCount) details.append(volList);
      }
      if (gpu) {
        const gpuList = h('div', { class: 'rail-gpu-list', 'aria-label': 'GPUs' });
        gpu.gpus.forEach((g, idx) => {
          const title = gpu.gpus.length > 1 ? `GPU ${idx + 1} · ${g.name}` : g.name;
          const item = h('div', { class: 'rail-gpu-item' },
            h('div', { class: 'rail-gpu-head' },
              h('span', { class: 'rail-gpu-name', text: title }),
              g.util != null ? h('span', { class: 'rail-gpu-util', text: `Util ${Math.round(pct(g.util))}%` }) : null));
          if (g.vPct != null) {
            item.append(meter('VRAM', g.vPct, g.vText, { sub: true, ariaLabel: `${title} VRAM ${Math.round(pct(g.vPct))}% used` }));
          } else if (g.util != null) {
            item.append(meter('Compute', g.util, `${Math.round(pct(g.util))}%`, { sub: true, ariaLabel: `${title} compute ${Math.round(pct(g.util))}%` }));
          } else {
            item.append(h('span', { class: 'rail-sub', text: 'GPU telemetry unavailable' }));
          }
          gpuList.append(item);
        });
        details.append(gpuList);
      }
      const kv = h('dl', { class: 'kv' });
      const add = (k, v) => { if (v != null && v !== '') kv.append(h('dt', { text: k }), h('dd', {}, v)); };
      add('Host name', host.host);
      add('System', [m.os, m.arch].filter(Boolean).join(', '));
      add('CPU cores', m.cpu_count != null ? String(m.cpu_count) : null);
      add('Address', m.ip);
      add('Uptime', m.uptime_sec != null ? uptime(m.uptime_sec) : null);
      add('Reported', agoNode(host.last_seen_at));
      details.append(kv);
      if (host.last_seen_at && now() - host.last_seen_at > 600) {
        details.append(h('span', { class: 'stale-note', text: 'Telemetry is stale (no check-in for over 10 minutes).' }));
      }
      if (!Object.keys(m).length) details.append(h('p', { class: 'muted', text: 'No telemetry reported for this host yet.' }));
      details.append(h('div', { class: 'rail-actions' },
        h('button', { type: 'button', class: 'ghost', onclick: () => openHostDialog(host) }, 'Rename machine'),
        aliased ? h('button', { type: 'button', class: 'quiet', onclick: () => saveHostAlias(host.host, null) }, 'Use the host name') : null));
    }
    const hScope = 'host:' + host.host;
    const hShort = aliased ? name : name.replace(/\.local$/, '');
    const hGroup = railGroup(card, agents, details, host.online_count === 0, {
      page: S.agentPages.groups[hScope] || 1,
      scope: hScope,
      label: `${hShort} agent pages`,
      sync: (p) => { S.agentPages.groups[hScope] = p; },
      onPage: (p, dir) => {
        S.agentPages.groups[hScope] = p;
        renderAgents();
        focusListPager($('roster-groups')?.querySelector(`[data-pager-scope="${CSS.escape(hScope)}"]`), dir, liveControl($('roster-groups')));
      },
    });
    hGroup.setAttribute('data-reorder-scope', 'host');
    hGroup.setAttribute('data-reorder-key', host.host);
    root.append(hGroup);
  }
  if (pagedHosts.pages > 1) {
    root.append(h('div', { 'data-pager-scope': 'hosts' },
      listPagerFor(pagedHosts.page, pagedHosts.pages, entries.length, B.LIST_PAGE_SIZE, 'Machine pages',
        (p, dir) => {
          S.agentPages.hosts = p;
          renderAgents();
          focusListPager($('roster-groups')?.querySelector('[data-pager-scope="hosts"]'), dir, liveControl($('roster-groups')));
        }, { compact: true })));
  }
}

function uptime(sec) {
  if (sec < 60) return 'under a minute';
  if (sec < 3600) return `${Math.floor(sec / 60)} min`;
  const d = Math.floor(sec / 86400);
  const hrs = Math.floor((sec % 86400) / 3600);
  return d ? `${d} d ${hrs} h` : `${hrs} h ${Math.floor((sec % 3600) / 60)} min`;
}

function remClass(rem) { return rem == null ? '' : rem < 10 ? 'bad' : rem < 30 ? 'warn' : 'ok'; }

// A reported reset time (epoch seconds, as a number or a string, or an ISO date) in epoch seconds, else null.
function resetAt(v) {
  if (v == null || v === '') return null;
  const n = Number(v);
  const ts = Number.isFinite(n) ? n : Date.parse(v) / 1000;
  return Number.isFinite(ts) && ts > 0 ? ts : null;
}

// "resets 12:50 (in 1 h 34 min)": the reset time and how long until it. A time already passed (a stale
// report) keeps the time alone. The 15-second tick repaints elements marked with data-reset-at.
function resetText(v) {
  const ts = resetAt(v);
  if (ts == null) return '';
  const sec = Math.floor(ts - now());
  return `resets ${shortTime(ts)}${sec > 0 ? ` (in ${uptime(sec)})` : ''}`;
}

function quotaText(prefix, resetsAt) {
  const when = resetText(resetsAt);
  return prefix + (when ? ', ' + when : '');
}

function resetAttrs(prefix, resetsAt) {
  const ts = resetAt(resetsAt);
  return ts == null ? {} : { 'data-reset-at': ts, 'data-reset-prefix': prefix };
}

function paintResetCountdowns() {
  document.querySelectorAll('[data-reset-at]').forEach((el) => {
    const text = quotaText(el.getAttribute('data-reset-prefix') || '', Number(el.getAttribute('data-reset-at')));
    if (el.classList.contains('qbar')) {
      el.dataset.tip = text;
      const track = el.querySelector('.track');
      if (track) track.setAttribute('aria-label', text + (el.classList.contains('is-low') ? ', low' : ''));
    } else {
      el.textContent = text;
      const row = el.closest('.meter.is-low');
      if (row) row.querySelector('.track').setAttribute('aria-label', row.querySelector('.muted').textContent + ': ' + text + ', low');
    }
  });
}

const LOGIN_PROVIDERS = ['anthropic', 'openai', 'google', 'meta', 'moonshot', 'deepseek'];
const POOL_PROVIDER_ORDER = [...LOGIN_PROVIDERS, 'xai', 'qwen'];

function poolProviderRank(provider) {
  const i = POOL_PROVIDER_ORDER.indexOf(String(provider || '').toLowerCase());
  return i < 0 ? POOL_PROVIDER_ORDER.length : i;
}

function orderedPools(pools) {
  return (pools || []).slice().sort((a, b) =>
    poolProviderRank(a.provider) - poolProviderRank(b.provider)
    || String(a.provider || '').localeCompare(String(b.provider || ''))
    || String(a.label || '').localeCompare(String(b.label || ''))
    || (a.created_at || 0) - (b.created_at || 0)
    || a.id - b.id);
}

function poolDisplayNames(pools) {
  const list = (pools || []).slice().sort((a, b) =>
    (a.created_at || 0) - (b.created_at || 0) || a.id - b.id);
  const seen = new Map();
  const names = new Map();
  for (const p of list) {
    const base = String(p.name || p.label || '').trim() || providerName(p.provider);
    const k = norm(base);
    const n = (seen.get(k) || 0) + 1;
    seen.set(k, n);
    names.set(p.id, n > 1 ? `${base} ${n}` : base);
  }
  return names;
}

function poolDisplayName(pool) {
  if (!pool) return '';
  return poolDisplayNames((S.board && S.board.pools) || []).get(pool.id) || pool.label || '';
}

function poolDayText(ts) {
  return new Date(ts * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}

function possessive(name) {
  return name + (/s$/i.test(name) ? "'" : "'s");
}

function poolMeterRows(pool, { withPoolName = '' } = {}) {
  const metrics = (pool && pool.usage && pool.usage.metrics) || [];
  const byGroup = new Map();
  for (const metric of metrics) {
    const group = String(metric.group || '').trim();
    if (!byGroup.has(group)) byGroup.set(group, []);
    byGroup.get(group).push(metric);
  }
  const grouped = [...byGroup.keys()].filter(Boolean).length > 1;
  const ordered = grouped ? [...byGroup.values()].flat() : metrics;
  const rows = [];
  for (const m of ordered) {
    const remain = typeof m.remaining_pct === 'number' ? m.remaining_pct : typeof m.used_pct === 'number' ? 100 - m.used_pct : null;
    if (remain == null) continue;
    const left = `${Math.round(remain)}% left`;
    const group = String(m.group || '').trim();
    const label = grouped && group ? group + ', ' + m.name : m.name;
    const displayLabel = label.replace(/(\d)-(?=hour\b)/gi, '$1\u2011');
    const ariaLabel = withPoolName
      ? `${withPoolName}, ${label}: ${quotaText(left, m.resets_at)}${remain < 10 ? ', low' : ''}`
      : (remain < 10 ? quotaText(label + ': ' + left, m.resets_at) + ', low' : label + ' ' + left);
    const row = meter(displayLabel, remain, quotaText(left, m.resets_at),
      { cls: remClass(remain), ariaLabel, valAttrs: resetAttrs(left, m.resets_at), stacked: true });
    row.classList.toggle('is-low', remain < 10);
    rows.push(row);
  }
  return rows;
}

function providerRosterItems(key, pools, unpooled, admitted) {
  const items = stablePools(key, pools).map(pool => ({ pool, scope: 'pool:' + pool.id,
    agents: stableAgents(admitted.filter(a => a.pool?.id === pool.id)) }));
  const clients = new Map(), plain = [];
  for (const agent of stableAgents(unpooled)) {
    if (!onDemand(agent.presence)) { plain.push(agent); continue; }
    const name = mcpLabel(agent.presence);
    if (!clients.has(name)) clients.set(name, []);
    clients.get(name).push(agent);
  }
  for (const [name, agents] of clients) items.push({ name, agents, scope: `mcp:${key}:${name}`, sub: 'Remote MCP · On-demand' });
  if (plain.length) items.push({ name: 'Not in a pool', sub: 'No subscription account detected', scope: 'unpooled:' + key, agents: plain });
  return items;
}

function renderByProvider(root, admitted) {
  const pools = S.board.pools || [];
  const byProvider = new Map();
  const ensure = (key) => {
    const k = providerKey(key);
    if (!byProvider.has(k)) byProvider.set(k, { pools: [], unpooled: [] });
    return byProvider.get(k);
  };
  pools.forEach((p) => ensure(p.provider).pools.push(p));
  admitted.filter((a) => !a.pool).forEach((a) => ensure(a.presence && a.presence.provider).unpooled.push(a));
  const collapsed = S.view.expandedProviderIds;   // stores collapsed provider keys
  for (const [key, group] of B.sortWithOrder(Array.from(byProvider.entries()), currentRosterOrder().providers,
    (e) => e[0], (x, y) => x[0].localeCompare(y[0]))) {
    const isCollapsed = collapsed.includes(key);
    const mcpCount = group.unpooled.filter(a => onDemand(a.presence)).length;
    const activeCount = admitted.filter((a) => (a.pool ? group.pools.some((p) => p.id === a.pool.id) : group.unpooled.includes(a))
      && a.presence.online && !onDemand(a.presence)).length;
    const section = h('section', { class: 'provider-section', 'data-provider': key,
      'data-reorder-scope': 'provider', 'data-reorder-key': key },
      h('button', { type: 'button', class: 'provider-head quiet', 'data-focus': 'provider:' + key, 'aria-expanded': String(!isCollapsed),
        onclick: () => { toggleIn(S.view.expandedProviderIds, key); renderAgents(); } },
        h('span', { class: 'ph-name' }, rosterGrip(), prov(key, 18), providerName(key)),
        isCollapsed && group.pools.some(p => B.quotaLowInfo(p)?.remaining < 10)
          ? h('span', { class: 'pill bad', text: 'Quota low' }) : null,
        h('span', { class: 'muted tnum', text: B.providerPoolCountText(group.pools, activeCount, mcpCount) })));
    if (!isCollapsed) {
      const poolItems = providerRosterItems(key, group.pools, group.unpooled, admitted);
      const pagedPools = B.paginate(poolItems, S.agentPages.pools[key] || 1, B.LIST_PAGE_SIZE);
      S.agentPages.pools[key] = pagedPools.page;
      for (const item of pagedPools.items) {
        section.append(item.pool ? poolGroup(item.pool, item.agents) : unpooledRail(item));
      }
      if (pagedPools.pages > 1) {
        const pScope = 'pools:' + key;
        section.append(h('div', { 'data-pager-scope': pScope },
          listPagerFor(pagedPools.page, pagedPools.pages, poolItems.length, B.LIST_PAGE_SIZE, `${providerName(key)} pool pages`,
            (p, dir) => {
              S.agentPages.pools[key] = p;
              renderAgents();
              focusListPager($('roster-groups')?.querySelector(`[data-pager-scope="${CSS.escape(pScope)}"]`), dir, liveControl($('roster-groups')));
            }, { compact: true })));
      }
    }
    root.append(section);
  }
  if (!byProvider.size) root.append(h('p', { class: 'list-empty', text: 'No account pools yet.' }));
}

function norm(v) { return String(v || '').trim().toLowerCase().replace(/\s+/g, ' '); }

function isLocalPool(pool) { return Boolean(pool && pool.pool_kind === 'local'); }

function formatCompactRate(n) {
  if (typeof n !== 'number' || !Number.isFinite(n)) return null;
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return n >= 100 ? n.toFixed(1).replace(/\.0$/, '') : n.toFixed(1);
}

function formatContextTokens(n) {
  if (typeof n !== 'number' || !Number.isFinite(n) || n <= 0) return null;
  if (n >= 1048576) {
    const m = n / 1048576;
    return `${Number.isInteger(m) ? m : m.toFixed(1).replace(/\.0$/, '')}M ctx`;
  }
  if (n >= 1024) return `${Math.round(n / 1024)}K ctx`;
  return `${Math.round(n)} ctx`;
}

function localModelText(info) {
  if (!info) return null;
  return [info.model, info.quant].filter(Boolean).join(' · ') || null;
}

function localSpeedText(info) {
  if (!info) return null;
  const parts = [];
  if (typeof info.decode_tps === 'number' && Number.isFinite(info.decode_tps) && info.decode_tps > 0) {
    parts.push(`${info.decode_tps.toFixed(1)} tok/s`);
  }
  if (typeof info.prefill_tps === 'number' && Number.isFinite(info.prefill_tps) && info.prefill_tps > 0) {
    parts.push(`${formatCompactRate(info.prefill_tps)} prefill`);
  }
  return parts.join(' · ') || null;
}

function localSpeedNode(info) {
  if (!info) return null;
  const spd = localSpeedText(info);
  const src = info.tps_source;
  if (spd) {
    if (src === 'measured' || src === 'configured') {
      return [h('span', { class: 'tnum', text: spd }), h('span', { class: 'local-meta-tag', text: src })];
    }
    return h('span', { class: 'tnum', text: spd });
  }
  if (src === 'unavailable' || info.runtime_status === 'ready') {
    return h('span', { class: 'muted', text: 'Unavailable' });
  }
  return null;
}

function localSlotsText(info) {
  if (!info || typeof info.slots_total !== 'number') return null;
  if (typeof info.slots_busy === 'number') return `${info.slots_busy} / ${info.slots_total} active`;
  return `${info.slots_total} total · occupancy unknown`;
}

function localVramText(info) {
  if (!info) return null;
  const used = typeof info.vram_used_gb === 'number' && Number.isFinite(info.vram_used_gb) ? info.vram_used_gb : null;
  const total = typeof info.vram_total_gb === 'number' && Number.isFinite(info.vram_total_gb) && info.vram_total_gb > 0
    ? info.vram_total_gb : null;
  if (used != null && total != null) return `${used.toFixed(1)} / ${total.toFixed(1)} GiB`;
  if (total != null) return `${total.toFixed(1)} GiB VRAM`;
  if (used != null) return `${used.toFixed(1)} GiB used`;
  return null;
}

function localVramPct(info) {
  if (!info) return null;
  if (typeof info.vram_used_gb !== 'number' || typeof info.vram_total_gb !== 'number' || info.vram_total_gb <= 0) return null;
  return Math.max(0, Math.min(100, (info.vram_used_gb / info.vram_total_gb) * 100));
}

function localHardwareText(info) {
  if (!info) return null;
  return [info.gpu, localVramText(info)].filter(Boolean).join(' · ') || null;
}

function localRailSummary(info) {
  if (!info) return null;
  const parts = [];
  if (typeof info.decode_tps === 'number' && info.decode_tps > 0) parts.push(`${info.decode_tps.toFixed(1)} tok/s`);
  const vram = localVramText(info);
  if (vram) parts.push(vram);
  else if (info.gpu) parts.push(info.gpu);
  const ctx = formatContextTokens(info.context_tokens);
  if (ctx) parts.push(ctx);
  if (!parts.length) {
    const model = localModelText(info);
    if (model) parts.push(model);
  }
  return parts.join(' · ') || null;
}

function localVramBar(info) {
  const pctVal = localVramPct(info);
  const vramText = localVramText(info);
  if (!info || (!info.gpu && !vramText)) return null;
  const label = info.gpu || 'VRAM';
  const fill = pctVal != null ? h('span', { class: 'fill local' }) : null;
  if (fill) fill.style.width = pct(pctVal) + '%';
  const aria = [label, vramText, pctVal != null ? `${Math.round(pctVal)}% used` : null].filter(Boolean).join(', ');
  return h('div', { class: 'local-vram' },
    h('div', { class: 'local-vram-head' },
      h('span', { class: 'local-vram-gpu clip', text: label }),
      vramText ? h('span', { class: 'local-vram-val tnum', text: vramText }) : null),
    fill ? h('div', { class: 'track', role: 'img', 'aria-label': aria }, fill) : null);
}

// Remaining quota at a glance: the primary (weekly) window and, when reported, the 5 h or session window,
// grouped when a pool reports multiple named model groups.
function quotaBars(pool) {
  const bars = B.quotaBars(pool);
  if (!bars.length) return h('span', { class: 'rail-sub', text: 'quota unknown' });
  const grouped = bars.some((b) => b.group);
  const children = [];
  let lastGroup = null;
  for (const b of bars) {
    if (grouped && b.group && b.group !== lastGroup) {
      lastGroup = b.group;
      const low = B.quotaLevels(pool).some(level => level.group === b.group && level.remaining < 10);
      children.push(h('span', { class: 'qbar-group' + (low ? ' is-low' : ''), text: b.group }));
    }
    const fill = h('span', { class: 'fill ' + b.cls });
    fill.style.width = pct(b.remaining) + '%';
    const prefix = `${b.name}: ${Math.round(b.remaining)}% left`;
    const text = quotaText(prefix, b.resets_at);
    const attrs = Object.assign(
      { class: 'qbar' + (b.short ? ' is-short' : '') + (b.cls === 'bad' ? ' is-low' : ''), 'data-tip': text, 'data-window': b.label },
      resetAttrs(prefix, b.resets_at));
    if (b.group) attrs['data-group'] = b.group;
    children.push(h('span', attrs,
      h('span', { class: 'qbar-label', text: b.label }),
      h('span', { class: 'track', role: 'img', 'aria-label': text + (b.cls === 'bad' ? ', low' : '') }, fill),
      h('span', { class: 'qbar-val tnum', text: `${Math.round(b.remaining)}%` })));
  }
  return h('span', { class: 'quota-bars' + (grouped ? ' is-grouped' : '') }, children);
}

const RUNTIME_LABELS = {
  antigravity: 'Antigravity CLI',
  codex: 'Codex CLI',
  'claude-code': 'Claude Code',
  claude: 'Claude Code',
  grok: 'Grok CLI',
  kimi: 'Kimi CLI',
};

function runtimeLabel(rt) {
  const k = String(rt || '').trim().toLowerCase();
  if (!k) return null;
  return RUNTIME_LABELS[k] || String(rt).trim();
}

function poolRuntimeSummary(agents) {
  const out = [];
  for (const a of (agents || [])) {
    const label = runtimeLabel(a && a.presence && a.presence.runtime);
    if (label && !out.includes(label)) out.push(label);
  }
  return out.join(', ');
}

function poolGroup(pool, agents) {
  const expanded = S.view.expandedPoolIds.includes(pool.id);
  const detailsId = 'pool-details-' + pool.id;
  const displayName = poolDisplayName(pool);
  const local = isLocalPool(pool);
  const li = local ? (pool.local_info || {}) : null;
  // Show CLI/runtime instead of raw account_label (which may hold email addresses) in the sidebar.
  const seen = [norm(pool.label), norm(displayName)];
  const phrase = (hay, needle) => (' ' + hay + ' ').includes(' ' + needle + ' ');
  const distinct = (v) => {
    const k = norm(v);
    if (!k || seen.some((x) => x === k || phrase(x, k))) return null;   // also "Ultra" inside "Google AI Ultra"
    seen.push(k);
    return v;
  };
  const runtimeSummary = poolRuntimeSummary(agents);
  const runtimeSub = local ? distinct(localModelText(li) || runtimeSummary) : distinct(runtimeSummary);
  const plan = local ? null : distinct(pool.subscription);
  const low = !local && B.quotaLowInfo(pool)?.remaining < 10;
  const localSummary = local ? localRailSummary(li) : null;
  const tipParts = local
    ? [displayName, 'Local · Unlimited', localModelText(li), li.engine, localHardwareText(li), localSpeedText(li)]
    : [displayName, runtimeSummary, pool.subscription].concat(low ? ['Quota low'] : []);
  const card = h('button', { type: 'button', class: 'rail-card pool-card' + (low ? ' is-low' : '') + (local ? ' is-local' : ''),
    'aria-expanded': String(expanded), 'aria-controls': detailsId,
    'data-pool-id': pool.id, 'data-focus': 'pool-' + pool.id, 'data-tip': tipParts.filter(Boolean)
      .filter((v, i, arr) => arr.findIndex((x) => norm(x) === norm(v)) === i).join(', '),
    onclick: () => { toggleIn(S.view.expandedPoolIds, pool.id); renderAgents(); } },
    h('span', { class: 'rail-title' }, rosterGrip(), h('span', { class: 'rail-name', text: displayName }),
      railChev(expanded)),
    runtimeSub ? h('span', { class: 'rail-sub', text: runtimeSub }) : null,
    local ? h('span', { class: 'pill ok local-badge', text: 'Local · Unlimited' })
      : (plan ? h('span', { class: 'pill info', text: plan }) : null),
    local ? (localSummary ? h('span', { class: 'rail-sub local-summary tnum', text: localSummary }) : null)
      : quotaBars(pool));
  let details = null;
  if (expanded) {
    details = h('div', { class: 'rail-details', id: detailsId });
    if (local) {
      const vramBar = localVramBar(li);
      if (vramBar) details.append(vramBar);
      const kv = h('dl', { class: 'kv' });
      const add = (k, v) => { if (v) kv.append(h('dt', { text: k }), h('dd', {}, v)); };
      add('Provider', [prov(pool.provider, 14), ' ', providerName(pool.provider)]);
      add('Model', localModelText(li));
      add('Engine', li.engine);
      const spd = localSpeedNode(li);
      if (spd) add('Speed', spd);
      add('Context', formatContextTokens(li.context_tokens));
      const slotsTxt = localSlotsText(li);
      if (slotsTxt) add('Slots', slotsTxt);
      add('Updated', pool.reported_at ? agoNode(pool.reported_at) : 'waiting');
      details.append(kv);
    } else {
      const rows = poolMeterRows(pool);
      if (rows.length) rows.forEach((row) => details.append(row));
      else details.append(h('p', { class: 'muted', text: 'No usage reported yet.' }));
      const kv = h('dl', { class: 'kv' });
      const add = (k, v) => { if (v) kv.append(h('dt', { text: k }), h('dd', {}, v)); };
      add('Provider', [prov(pool.provider, 14), ' ', providerName(pool.provider)]);
      add('Runtime', runtimeSummary);
      add('Subscription', pool.subscription);
      add('Reporter', pool.reporter ? pool.reporter.display_name : 'none assigned');
      add('Reported', pool.reported_at ? agoNode(pool.reported_at) : 'never');
      add('Notes', pool.notes);
      details.append(kv);
      if (pool.reporter && pool.stale) details.append(h('span', { class: 'stale-note', text: 'Stale: reporter offline or no recent report.' }));
    }
  }
  const pScope = 'pool:' + pool.id;
  const rail = railGroup(card, agents, details, !agents.some((a) => a.presence.online), {
    page: S.agentPages.groups[pScope] || 1,
    scope: pScope,
    label: `${displayName} agent pages`,
    sync: (p) => { S.agentPages.groups[pScope] = p; },
    onPage: (p, dir) => {
      S.agentPages.groups[pScope] = p;
      renderAgents();
      focusListPager($('roster-groups')?.querySelector(`[data-pager-scope="${CSS.escape(pScope)}"]`), dir, liveControl($('roster-groups')));
    },
  });
  rail.setAttribute('data-reorder-scope', 'pool');
  rail.setAttribute('data-reorder-provider', providerKey(pool.provider));
  rail.setAttribute('data-reorder-key', String(pool.id));
  if (S.poolJump && S.poolJump.id === pool.id && Date.now() < S.poolJump.started + JUMP_MS) {
    rail.classList.add('is-jump-target');
    rail.style.animationDelay = (S.poolJump.started - Date.now()) + 'ms';
  }
  return rail;
}

function quotaPreferences() {
  return store ? store.view.load() : S.view;
}

function saveQuotaDismissals(keys, reportTimes) {
  const times = {};
  for (const key of keys) if (reportTimes[key] > 0) times[key] = reportTimes[key];
  const changes = { quotaAlertDismissed: keys, quotaAlertReportTimes: times };
  if (S.view) Object.assign(S.view, changes);
  if (store) store.view.patch(changes);
}

// Only a committed board read can establish recovery. A tab repainting an older board
// must never clear another tab's dismissal, even while the tabs' event streams differ.
function reconcileQuotaDismissals(board, beforeRead) {
  if (!beforeRead.quotaAlertDismissed.length) return;
  const current = quotaPreferences();
  const pools = new Map((board.pools || []).map(pool => [String(pool.id), pool]));
  const keep = current.quotaAlertDismissed.filter(key => {
    const cutoff = current.quotaAlertReportTimes[key];
    if (!beforeRead.quotaAlertDismissed.includes(key) || cutoff !== beforeRead.quotaAlertReportTimes[key]) return true;
    const separator = key.indexOf(':');
    const pool = pools.get(key.slice(0, separator));
    if (!pool) return false;
    if (cutoff && !(pool.reported_at > cutoff)) return true;
    const group = key.slice(separator + 1);
    const level = B.quotaLevels(pool, Boolean(group)).find(value => (value.group || '') === group);
    return !level || level.remaining < 10;
  });
  if (keep.length !== current.quotaAlertDismissed.length) saveQuotaDismissals(keep, current.quotaAlertReportTimes);
}

function focusQuotaControl() {
  const next = document.querySelector('#quota-alert:not([hidden]) .quota-hide')
    || document.querySelector('.seg-btn[data-group][aria-checked="true"]');
  if (next) next.focus({ preventScroll: true });
}

function showQuotaPool(pool) {
  const jump = { id: pool.id, started: Date.now() };
  S.poolJump = jump;
  S.view.agentGroupMode = 'provider';
  if (!S.view.expandedPoolIds.includes(pool.id)) S.view.expandedPoolIds.push(pool.id);
  const key = providerKey(pool.provider);
  S.view.expandedProviderIds = S.view.expandedProviderIds.filter(k => k !== key);
  const provPools = stablePools(key, (S.board?.pools || []).filter((p) => providerKey(p.provider) === key));
  const poolIdx = provPools.findIndex((p) => p.id === pool.id);
  if (poolIdx >= 0) S.agentPages.pools[key] = B.pageForIndex(poolIdx, B.LIST_PAGE_SIZE);
  saveView(); renderAgents();
  if (!mqDesktop.matches) setTab('agents');
  const card = document.querySelector('.pool-card[data-pool-id="' + pool.id + '"]');
  if (!card) return;
  const group = card.closest('.rail-group');
  group.scrollIntoView({ block: 'nearest' });
  setTimeout(() => {
    if (S.poolJump !== jump) return;
    S.poolJump = null;
    const current = document.querySelector('.pool-card[data-pool-id="' + pool.id + '"]');
    if (current) current.closest('.rail-group').classList.remove('is-jump-target');
  }, JUMP_MS);
  card.focus({ preventScroll: true });
}

function renderQuotaAlert() {
  const box = $('quota-alert');
  const focused = box.contains(document.activeElement) ? document.activeElement.className : null;
  const pools = S.board.pools || [];
  const dismissed = S.view.quotaAlertDismissed;
  const alerts = [];
  const groupedPools = new Set(dismissed.filter(key => key.indexOf(':') < key.length - 1).map(key => key.slice(0, key.indexOf(':'))));
  for (const pool of pools) {
    const poolName = poolDisplayName(pool);
    // A partial report must not turn a dismissed named group into a new pool-wide alert.
    for (const { group, remaining } of B.quotaLevels(pool, groupedPools.has(String(pool.id)))) {
      const key = pool.id + ':' + (group || '');
      if (remaining < 10) {
        const label = !group ? poolName : poolName.endsWith(')') ? poolName + ', ' + group : poolName + ' (' + group + ')';
        alerts.push({ key, pool, label, remaining });
      }
    }
  }
  alerts.sort((a, b) => a.remaining - b.remaining || a.label.localeCompare(b.label) || a.pool.id - b.pool.id);
  const first = alerts.find(a => !dismissed.includes(a.key));
  clear(box);
  box.hidden = !first;
  if (first) {
    const { key, pool, label, remaining } = first;
    const hide = () => {
      const prefs = quotaPreferences();
      saveQuotaDismissals([...new Set([...prefs.quotaAlertDismissed, key])],
        { ...prefs.quotaAlertReportTimes, [key]: pool.reported_at });
      renderQuotaAlert(); focusQuotaControl();
      toast('Quota alert hidden until ' + label + ' is back above 10%.', null, { label: 'Undo', run: () => {
        const current = quotaPreferences();
        saveQuotaDismissals(current.quotaAlertDismissed.filter(k => k !== key), current.quotaAlertReportTimes);
        renderQuotaAlert(); focusQuotaControl();
      } });
    };
    box.append(h('span', { class: 'quota-copy' }, 'Quota low: ' + label + ' has ' + Math.round(remaining) + '% left. ',
      h('button', { type: 'button', class: 'quota-show', onclick: () => showQuotaPool(pool) }, 'Show pool')),
      h('button', { type: 'button', class: 'quota-hide', 'data-tip': 'Hide until ' + label + ' is back above 10%',
        'aria-label': 'Hide quota alert for ' + label, onclick: hide }, icon('close', 14)));
  }
  if (focused) {
    const same = first && box.querySelector(focused === 'quota-show' ? '.quota-show' : '.quota-hide');
    if (same) same.focus({ preventScroll: true }); else focusQuotaControl();
  }
}

// --- Needs you ----------------------------------------------------------------

function noteFailed(convId) {
  const c = S.convs.find((x) => x.id === convId);
  const a = c && c.kind === 'owner_agent' ? convAgents(c)[0] : null;
  if (a) S.failed.set(a.id, { at: now(), convId });
}

function computeNeeds() {
  const out = [];
  const t = now();
  for (const [id, f] of S.failed) if (t - f.at > FAILED_WINDOW) S.failed.delete(id);
  for (const a of ((S.board && S.board.agents) || []).filter((x) => x.status === 'admitted')) {
    const p = a.presence || {};
    const since = p.effective_since || p.last_checkin_at || null;
    if (p.effective_status === 'needs_input') out.push({ agent: a, kind: 'input', rank: 0, why: 'Waiting for your input', since });
    else if (p.effective_status === 'stalled') out.push({ agent: a, kind: 'stalled', rank: 1, why: 'Stalled: busy with no activity', since });
    if (!onDemand(p) && !p.online && (a.waiting || a.unconfirmed)) {
      const n = a.waiting || a.unconfirmed;
      const detached = p.effective_status === 'detached';
      out.push({ agent: a, kind: detached ? 'detached' : 'offline', rank: 2,
        why: `${detached ? 'Detached' : 'Offline'} with ${n} message${n === 1 ? '' : 's'} waiting`,
        since: detached ? since : p.last_checkin_at });
    } else if (a.unconfirmed) {
      out.push({ agent: a, kind: 'unconfirmed', rank: 2, why: 'Delivery unconfirmed: check and retry', since });
    }
    const f = S.failed.get(a.id);
    if (f) out.push({ agent: a, kind: 'failed', rank: 3, why: 'A message to it failed', since: f.at });
  }
  // One entry per agent: the most urgent reason leads, the others follow.
  const byAgent = new Map();
  for (const n of out.sort((x, y) => x.rank - y.rank || (x.since || 0) - (y.since || 0))) {
    const e = byAgent.get(n.agent.id);
    if (!e) byAgent.set(n.agent.id, Object.assign({}, n, { kinds: [n.kind] }));
    else { e.kinds.push(n.kind); e.why += `; ${n.why.charAt(0).toLowerCase()}${n.why.slice(1)}`; }
  }
  return Array.from(byAgent.values());
}

function mentionNeeds() {
  return (S.convs || []).filter((c) => B.isGroup(c) && (c.unread_mention_count || 0) > 0)
    .sort((a, b) => B.byActivity(a, b));
}

function policyWaits() {
  if (!['admin', 'owner'].includes(S.me?.role)) return [];
  return (S.board?.needs_you || []).map(c => ({ kind: 'wait', key: 'w:' + c.message_id, c }));
}

function openPolicyWait(entry) {
  S.needsKey = entry.key;
  S.currentQuestionKey = null;
  return openConv(entry.c.conversation_id, { user: true, around: entry.c.message_id });
}

async function dismissPolicyWait(id) {
  try {
    await api('POST', `/api/v1/hooks/needs-you/${id}/dismiss`, {});
  } catch (err) {
    if (err.name === 'AbortError') return;
    if (err.status !== 404) { toast(err.message, 'bad'); return; }
  }
  invalidate({ activity: true });
}

function renderNeeds() {
  const guest = isGuest();
  if (!guest && S.rosterDrag && S.rosterDrag.active) {
    S.rosterRenderPending = true;
    return;
  }
  const box = $(guest ? 'guest-needs' : 'needs');
  if (!box) return;
  const ae = document.activeElement;
  const hadFocus = !!(ae && box.contains(ae));
  const prevKey = hadFocus && ae.dataset ? ae.dataset.needsKey : null;
  const wasMore = !!(hadFocus && ae.classList && ae.classList.contains('needs-more'));
  const prevPagerDir = hadFocus && ae.closest('.list-pager') ? ae.dataset.pagerDir : null;
  const prevIdx = prevKey ? Array.from(box.querySelectorAll('.needs-item')).indexOf(ae) : -1;
  const qItems = guest ? [] : (S.questions || []);
  const mItems = guest ? mentionNeeds() : [];
  const cItems = guest ? [] : (S.board?.comment_needs || []);
  const aItems = guest ? [] : (S.needs || []);
  const waits = policyWaits();
  const total = qItems.length + mItems.length + cItems.length + aItems.length + waits.length;
  if (!guest && qItems.length <= 3) S.questionsExpanded = false;
  B.preserveScroll($(guest ? 'conv-list' : 'roster'), () => {
    box.hidden = !total;
    if (!total) {
      S.needsPage = 1;
      box.replaceChildren();
      return;
    }
    const frag = document.createDocumentFragment();
    frag.append(h('div', { class: 'needs-head' },
      h('h3', { id: guest ? 'guest-needs-title' : 'needs-title', tabindex: '-1' }, `Needs you (${total})`),
      !guest ? h('span', { class: 'muted note kbd-hint', text: 'N to step through' }) : null));
    const shownQ = S.questionsExpanded || qItems.length <= 3 ? qItems : qItems.slice(0, 3);
    const hiddenQ = qItems.length - shownQ.length;
    const rows = [];
    shownQ.forEach((q, idx) => rows.push({ kind: 'question', q, lastShownQ: idx === shownQ.length - 1 }));
    for (const c of mItems) rows.push({ kind: 'mention', c });
    for (const c of cItems) rows.push({ kind: 'comment', c });
    rows.push(...waits);
    for (const n of aItems) rows.push({ kind: 'agent', n });
    const paged = B.paginate(rows, S.needsPage || 1, B.LIST_PAGE_SIZE);
    S.needsPage = paged.page;
    const t = now();
    for (const entry of paged.items) {
      if (entry.kind === 'question') {
        const q = entry.q;
        const key = B.questionKey(q);
        const label = B.questionRowLabel(q, t);
        const current = S.currentQuestionKey === key;
        frag.append(h('button', { type: 'button', class: 'needs-item needs-question',
          'data-needs-key': key, 'data-message-id': q.message_id, 'data-card-index': q.card_index,
          'aria-current': current ? 'true' : null, 'aria-label': label, 'data-tip': label,
          onclick: () => jumpToQuestion(q) },
          h('span', { class: 'needs-q-disc', 'aria-hidden': 'true', text: '?' }),
          h('span', { class: 'needs-text' },
            h('span', { class: 'needs-name', text: q.title || 'Questions' }),
            h('span', { class: 'needs-why', text: B.questionSubline(q) })),
          q.created_at ? agoNode(q.created_at) : null));
        if (entry.lastShownQ && hiddenQ > 0) {
          frag.append(h('button', { type: 'button', class: 'needs-more',
            onclick: () => {
              S.questionsExpanded = true;
              renderNeeds();
              const fourth = $('needs').querySelectorAll('.needs-question')[3];
              if (fourth) fourth.focus({ preventScroll: true });
            } }, `Show ${hiddenQ} more question${hiddenQ === 1 ? '' : 's'}`));
        }
      } else if (entry.kind === 'mention') {
        const c = entry.c;
        const key = `m:${c.id}`;
        const cnt = c.unread_mention_count || 1;
        const why = cnt === 1 ? 'Mentioned you' : `${cnt} mentions of you`;
        const title = convTitle(c);
        frag.append(h('button', { type: 'button', class: 'needs-item needs-mention',
          'data-needs-key': key, 'data-conv-id': c.id,
          'data-tip': `${title}: ${why}`, 'aria-label': `${title}: ${why}`,
          onclick: () => {
            S.needsKey = key;
            S.currentQuestionKey = null;
            renderNeeds();
            openConv(c.id, { user: true, around: c.first_unread_mention_id, mentionId: c.first_unread_mention_id });
          } },
          h('span', { class: 'needs-m-disc', 'aria-hidden': 'true', text: '@' }),
          h('span', { class: 'needs-text' },
            h('span', { class: 'needs-name', text: title }),
            h('span', { class: 'needs-why', text: why })),
          c.last?.created_at ? agoNode(c.last.created_at) : null));
      } else if (entry.kind === 'wait') {
        const id = entry.c.message_id, conv = S.convs.find(c => c.id === entry.c.conversation_id);
        const agent = conv?.kind === 'owner_agent' && convAgents(conv)[0];
        frag.append(h('div', { class: 'hook-wait' },
          h('button', { type: 'button', class: 'needs-item', 'data-needs-key': entry.key,
            onclick: () => openPolicyWait(entry) }, agent ? avatar(agent, 'sm') : null, h('span', { class: 'needs-text' },
            h('span', { class: 'needs-name', text: conv ? convTitle(conv) : 'Message #' + id }),
            h('span', { class: 'needs-why', text: 'May need your reply · #' + id }))),
          h('button', { type: 'button', class: 'quiet', 'aria-label': 'Dismiss reminder for #' + id,
            onclick: () => dismissPolicyWait(id) }, 'Dismiss')));
      } else if (entry.kind === 'comment') {
        const c = entry.c;
        const key = `c:${c.thread_id}`;
        const meta = (S.convs || []).find((x) => x.id === c.conversation_id);
        const title = c.conversation_title || (meta ? convTitle(meta) : (c.project_name || c.task_title || 'Comment'));
        const quote = MOD.comments ? MOD.comments.clipQuoteText(c.quote_text, 40) : (c.quote_text || '');
        const who = c.sender?.display_name || 'Reply';
        const why = `${who} on "${quote}"`;
        frag.append(h('button', { type: 'button', class: 'needs-item needs-comment',
          'data-needs-key': key, 'data-thread-id': c.thread_id, 'data-conv-id': c.conversation_id,
          'data-tip': `${title}: ${why}`, 'aria-label': `${title}: ${why}`,
          onclick: () => {
            S.needsKey = key;
            S.currentQuestionKey = null;
            renderNeeds();
            openConv(c.conversation_id, { user: true, around: c.message_id,
              commentThreadId: c.thread_id, commentMessageId: c.message_id });
          } },
          h('span', { class: 'needs-c-disc', 'aria-hidden': 'true', text: 'C' }),
          h('span', { class: 'needs-text' },
            h('span', { class: 'needs-name', text: title }),
            h('span', { class: 'needs-why', text: why })),
          c.created_at ? agoNode(c.created_at) : null));
      } else {
        const n = entry.n;
        const key = `a:${n.agent.id}`;
        frag.append(h('button', { type: 'button', class: 'needs-item',
          'data-needs-key': key, 'data-agent-id': n.agent.id, 'data-kind': n.kind,
          'data-kinds': n.kinds.join(' '), 'data-tip': `${n.agent.display_name}: ${n.why}`,
          onclick: () => { S.needsKey = key; S.currentQuestionKey = null; renderNeeds(); openWith(n.agent); } },
          avatar(n.agent, 'sm'),
          h('span', { class: 'needs-text' }, h('span', { class: 'needs-name', text: n.agent.display_name }),
            h('span', { class: 'needs-why', text: n.why })),
          n.since ? agoNode(n.since) : null));
      }
    }
    if (paged.pages > 1) {
      frag.append(listPagerFor(paged.page, paged.pages, rows.length, B.LIST_PAGE_SIZE, 'Needs you pages',
        (p, dir) => {
          S.needsPage = p;
          renderNeeds();
          focusListPager(box.querySelector('.list-pager'), dir, box.querySelector('.needs-item'));
        }, { compact: true }));
    }
    box.replaceChildren(frag);
  });
  if (hadFocus) {
    if (!total) {
      const head = $(guest ? 'conv-list' : 'agents-title');
      if (head) { head.tabIndex = -1; head.focus({ preventScroll: true }); }
    } else if (prevPagerDir) {
      focusListPager(box.querySelector('.list-pager'), prevPagerDir, box.querySelector('.needs-item'));
    } else if (prevKey) {
      const same = box.querySelector(`.needs-item[data-needs-key="${CSS.escape(prevKey)}"]`);
      if (same) same.focus({ preventScroll: true });
      else {
        const rows = box.querySelectorAll('.needs-item');
        const next = prevIdx >= 0 && prevIdx < rows.length ? rows[prevIdx] : $(guest ? 'guest-needs-title' : 'needs-title');
        if (next) next.focus({ preventScroll: true });
      }
    } else if (wasMore) {
      (box.querySelector('.needs-more') || $('needs-title')).focus({ preventScroll: true });
    }
  }
}

function renderAgents() {
  if (isGuest()) return;
  if (!S.board) return;
  if (S.rosterDrag && S.rosterDrag.active) {
    S.rosterRenderPending = true;
    return;
  }
  S.rosterRenderPending = false;
  const agents = S.board.agents || [];
  const admitted = agents.filter((a) => a.status === 'admitted');
  const connected = admitted.filter(a => !onDemand(a.presence));
  const pull = admitted.length - connected.length;
  $('agents-count').textContent = [connected.length || !pull ? `${connected.filter(a => a.presence?.online).length}/${connected.length} online` : '',
    pull ? `${pull} on-demand` : ''].filter(Boolean).join(' · ');
  const resetHidden = !B.hasCustomRosterOrder(currentRosterOrder());
  if ($('roster-reset-order').hidden !== resetHidden) $('roster-reset-order').hidden = resetHidden;
  if (!admitted.length && S.rosterReorderMode) S.rosterReorderMode = false;
  const rb = $('roster-reorder-toggle');
  const rbHidden = !admitted.length;
  if (rb.hidden !== rbHidden) rb.hidden = rbHidden;
  const rbPressed = String(!!S.rosterReorderMode);
  if (rb.getAttribute('aria-pressed') !== rbPressed) rb.setAttribute('aria-pressed', rbPressed);
  const rbLabel = S.rosterReorderMode ? 'Done' : 'Reorder';
  if (rb.textContent !== rbLabel) rb.textContent = rbLabel;
  $('pane-agents').classList.toggle('is-reorder-mode', !!S.rosterReorderMode && admitted.length > 0 && mqTouchReorder.matches);
  document.querySelectorAll('.seg-btn[data-group]').forEach((b) => {     // the grouping control only
    const on = b.dataset.group === S.view.agentGroupMode;
    b.setAttribute('aria-checked', String(on));
    b.tabIndex = on ? 0 : -1;                       // roving tabindex: one stop for the group
  });
  renderQuotaAlert();
  S.needs = computeNeeds();
  notifyNeeds(S.needs);
  const roster = $('roster');
  let focusKey = S.pendingRosterFocusKey || null;
  S.pendingRosterFocusKey = null;
  let pagerScope = null;
  let pagerDir = null;
  B.preserveScroll(roster, () => {
    renderNeeds();
    // A re-render (an event, a refresh) keeps keyboard focus on the same control (data-focus key).
    if (!focusKey) {
      const ae = document.activeElement;
      focusKey = ae && roster.contains(ae) && ae.dataset ? ae.dataset.focus : null;
      if (!focusKey && ae && roster.contains(ae)) {
        pagerScope = ae.closest('[data-pager-scope]')?.dataset.pagerScope || null;
        pagerDir = pagerScope ? ae.dataset.pagerDir : null;
      }
    }
    const frag = document.createDocumentFragment();
    if (!agents.length) {
      frag.append(h('p', { class: 'list-empty', text: 'No agents yet. Create an invite in Senate.' }));
    } else {
      if (S.view.agentGroupMode === 'provider') renderByProvider(frag, admitted);
      else renderByMachine(frag, admitted);
      const revoked = stableAgents(agents.filter((a) => a.status !== 'admitted'), true);
      if (revoked.length) {
        const open = S.view.revokedExpanded;
        const pagedRev = B.paginate(revoked, S.agentPages.revoked || 1, B.LIST_PAGE_SIZE);
        S.agentPages.revoked = pagedRev.page;
        frag.append(h('button', { type: 'button', class: 'quiet-disclosure', 'data-focus': 'revoked-disclosure',
          'aria-expanded': String(open), 'aria-controls': 'revoked-agents', onclick: () => {
            S.view.revokedExpanded = !S.view.revokedExpanded;
            store?.view.patch({ revokedExpanded: S.view.revokedExpanded });
            renderAgents();
          } }, h('span', { class: 'quiet-disclosure-chevron', 'aria-hidden': 'true' }, icon('chevron', 12)),
          open ? 'Hide revoked agents' : 'Show revoked agents', h('span', { class: 'tnum', text: String(revoked.length) })),
          h('div', { id: 'revoked-agents', class: 'rail-group single', hidden: !open },
            open ? h('div', { class: 'rail-agents', 'data-pager-scope': 'revoked' },
              ...pagedRev.items.map(agentRow),
              pagedRev.pages > 1 ? listPagerFor(pagedRev.page, pagedRev.pages, revoked.length, B.LIST_PAGE_SIZE, 'Revoked agent pages',
                (p, dir) => {
                  S.agentPages.revoked = p;
                  renderAgents();
                  focusListPager($('roster-groups')?.querySelector('[data-pager-scope="revoked"]'), dir, liveControl($('roster-groups')));
                }, { compact: true }) : null) : null));
      }
    }
    $('roster-groups').replaceChildren(frag);
  });
  if (focusKey) {
    const back = roster.querySelector(`[data-focus="${CSS.escape(focusKey)}"]`);
    if (back && !back.disabled) back.focus({ preventScroll: true });
  } else if (pagerScope && pagerDir) {
    focusListPager(roster.querySelector(`[data-pager-scope="${CSS.escape(pagerScope)}"]`), pagerDir, liveControl(roster));
  }
  renderChatTabs();
}

document.querySelectorAll('.seg-btn[data-group]').forEach((b) => b.addEventListener('click', () => {
  if (rosterReorderUI) rosterReorderUI.cancelDrag();
  S.view.agentGroupMode = b.dataset.group;
  saveView();
  renderAgents();
}));
document.querySelector('.seg-btn[data-group]').parentElement.addEventListener('keydown', (ev) => {
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(ev.key)) return;
  ev.preventDefault();
  if (rosterReorderUI) rosterReorderUI.cancelDrag();
  S.view.agentGroupMode = S.view.agentGroupMode === 'machine' ? 'provider' : 'machine';
  saveView();
  renderAgents();
  document.querySelector(`.seg-btn[data-group="${S.view.agentGroupMode}"]`).focus();
});
{
  const rbt = $('roster-reorder-toggle');
  let rtTap = null, rtTouchAt = 0;
  rbt.addEventListener('pointerdown', (ev) => {
    if (ev.pointerType !== 'mouse' && ev.isPrimary !== false) rtTap = { id: ev.pointerId, x: ev.clientX, y: ev.clientY };
  });
  rbt.addEventListener('pointercancel', () => { rtTap = null; });
  rbt.addEventListener('pointerup', (ev) => {
    if (!rtTap || ev.pointerId !== rtTap.id) return;
    const ok = Math.hypot(ev.clientX - rtTap.x, ev.clientY - rtTap.y) < 12;
    rtTap = null;
    if (ok) { rtTouchAt = Date.now(); setRosterReorderMode(!S.rosterReorderMode); }
  });
  rbt.onclick = (ev) => {
    if (ev.detail !== 0 && Date.now() - rtTouchAt < 400) return;
    setRosterReorderMode(!S.rosterReorderMode);
  };
}
$('roster-reset-order').onclick = () => ensureRosterReorder().then((u) => u?.resetOrder()).catch(() => {});
{
  let ac = null;
  const rg = $('roster-groups'), rb = $('roster');
  const onClick = (ev) => {
    if (rosterReorderUI) { rg.removeEventListener('click', onClick, true); return; }
    if (ev.target?.closest?.('.roster-grip')) { ev.preventDefault(); ev.stopPropagation(); return; }
    if (S.rosterReorderMode && !ev.target?.closest?.('.list-pager, .quiet-disclosure') &&
        ev.target?.closest?.('.agent-main, .agent-work, .rail-card[data-host], .rail-card.pool-card, .provider-head')) {
      ev.preventDefault(); ev.stopPropagation();
    }
  };
  const onCtx = (ev) => {
    if (rosterReorderUI) { rg.removeEventListener('contextmenu', onCtx, true); return; }
    if (S.rosterReorderMode) { ev.preventDefault(); ev.stopPropagation(); }
  };
  rg?.addEventListener('click', onClick, true);
  rg?.addEventListener('contextmenu', onCtx, true);
  const onDown = (ev) => {
    if (rosterReorderUI) { rg.removeEventListener('pointerdown', onDown, true); return; }
    if (isGuest() || (ev.pointerType === 'mouse' && ev.button !== 0) || ev.isPrimary === false) return;
    const g = ev.target?.closest?.('.roster-grip');
    if ((ev.pointerType && ev.pointerType !== 'mouse') ? !g : !ev.target?.closest?.('[data-reorder-scope]')) return;
    if (g && ev.pointerType !== 'mouse') try { g.setPointerCapture(ev.pointerId); } catch (_e) {}
    if (ac) ac.abort();
    const cur = ac = new AbortController(), opt = { capture: true, signal: cur.signal };
    const buf = { pointerId: ev.pointerId, pointerType: ev.pointerType || 'mouse', target: ev.target, startY: ev.clientY, lastY: ev.clientY };
    const mv = (e) => { if (e.pointerId === buf.pointerId) buf.lastY = e.clientY; };
    const up = (e) => { if (e.pointerId === buf.pointerId) { buf.lastY = e.clientY; buf.released = true; cur.abort(); } };
    const cn = (e) => { if (!e.pointerId || e.pointerId === buf.pointerId) { buf.cancelled = true; cur.abort(); } };
    window.addEventListener('pointermove', mv, opt); window.addEventListener('pointerup', up, opt);
    window.addEventListener('pointercancel', cn, opt); window.addEventListener('blur', cn, opt);
    document.addEventListener('touchstart', (e) => { if (e.touches?.length > 1) { buf.cancelled = true; cur.abort(); } }, { capture: true, passive: true, signal: cur.signal });
    ensureRosterReorder().then((u) => {
      cur.abort(); if (ac === cur) ac = null;
      if (u) { rg.removeEventListener('pointerdown', onDown, true); if (!buf.cancelled) u.adoptPointer(buf); }
    }).catch(() => { buf.cancelled = true; cur.abort(); if (ac === cur) ac = null; });
  };
  const onKey = (ev) => {
    if (rosterReorderUI) { rb.removeEventListener('keydown', onKey, true); return; }
    if (!isGuest() && ev.altKey && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && (ev.key === 'ArrowUp' || ev.key === 'ArrowDown')) {
      const fk = ev.target?.dataset?.focus || ev.target?.closest?.('[data-reorder-scope]')?.querySelector('[data-focus]')?.dataset?.focus;
      if (!fk) return;
      ev.preventDefault(); ev.stopPropagation();
      ensureRosterReorder().then((u) => { if (u) { rb.removeEventListener('keydown', onKey, true); u.keyboardReorder(ev.key, fk); } }).catch(() => {});
    }
  };
  rg?.addEventListener('pointerdown', onDown, true);
  rb?.addEventListener('keydown', onKey, true);
}

async function revoke(a) {
  if (!window.confirm(`Revoke ${a.display_name}? Its waiting messages will fail.`)) return;
  try { await api('POST', `/api/v1/admin/principals/${a.id}/revoke`, {}); schedule({ board: true, convs: true }); }
  catch (e) { window.alert(e.message); }
}

async function readmit(a) {
  try {
    const r = await api('POST', '/api/v1/admin/invites', { target_principal_id: a.id });
    setTab('senate');
    showCode(r.code, a.display_name, a.handle);
    schedule({ board: true });
  } catch (e) { window.alert(e.message); }
}

async function setHold(a, hold) {
  try {
    if (hold) await api('POST', `/api/v1/admin/principals/${a.id}/hold`, { reason: 'paused by the owner' });
    else await api('DELETE', `/api/v1/admin/principals/${a.id}/hold`);
    schedule({ board: true });
  } catch (e) { window.alert(e.message); }
}

// --- machine aliases: right-click menu and rename dialog -------------------------

// --- Stage 5C: edit an agent's name and avatar --------------------------------------------------

function openAgentMenu(ev, a, anchor) {
  if (isGuest()) return;
  ev.preventDefault();
  closeHostMenu(false);
  const r = (anchor || ev.currentTarget).getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || !ev.clientX;
  const menu = clear($('agent-menu'));
  // From inside a read-only dialog (Task history, the quick switcher) the menu joins that dialog's top layer, and
  // either action closes the dialog first. Form dialogs never get here (see the contextmenu handler below).
  const host = anchor && anchor.closest('dialog[open]');
  if (host) { host.append(menu); host.addEventListener('close', () => closeAgentMenu(false), { once: true }); }
  const leave = () => { closeAgentMenu(false); if (host && host.open) host.close(); };
  const inSameDm = !host && currentTab() === 'chats' && (mqWide.matches || S.view.mobileChatView === 'thread') &&
    S.conv?.kind === 'owner_agent' && (
      S.conv.pendingTo?.id === a.id || (S.conv.members || []).some((m) => m.id === a.id)
    );
  const items = [
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'agent-memory',
      onclick: () => { const trigger = S.agentMenu?.back; leave(); openAgentMemoryDrawer(a.id, { trigger }); } },
    ctxIcon('txt'), h('span', { class: 'ctx-label', text: 'Memory & diary\u2026' })),
    h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'edit-avatar',
      onclick: () => { leave(); openAvatarDialog(a); } },
    ctxIcon('edit'), h('span', { class: 'ctx-label', text: 'Edit name & avatar…' })),
  ];
  if (agentById(a.id)?.presence?.connector !== 'mcp') {
    items.unshift(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'work-inspector',
      onclick: () => { const trigger = S.agentMenu?.back; leave(); openWorkInspector(a.id, trigger); } },
    ctxIcon('activity'), h('span', { class: 'ctx-label', text: 'Work and queue…' })));
  }
  if (!inSameDm) {
    items.push(
      h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message',
        onclick: () => { leave(); openWith(a); } },
      ctxIcon('chat'), h('span', { class: 'ctx-label', text: `Message ${a.display_name}` })));
    if (canUseChatTabs()) {
      items.push(
        h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message-new-tab',
          onclick: () => { leave(); openAgentInNewTab(a); } },
        ctxIcon('newTab'), h('span', { class: 'ctx-label', text: `Message ${a.display_name} in new tab` })));
    }
  }
  menu.append(...items);
  // Escape returns focus to what opened the menu: its nearest focusable (a message row, a project card), else its
  // header region (a chat or project header, focusable by script only). The agent's card is the last fallback.
  let back = anchor?.closest('.drawer-row')?.querySelector('.lead-radio') ||
    anchor?.closest('button, a[href], input, select, textarea, [tabindex]');
  // The group pill now wraps the avatars. Escape from an avatar's menu still returns to the
  // stable chat header when a live update has already rebuilt its children.
  if (back?.matches('#conv-header [aria-controls="members-drawer"]')) back = null;
  if (anchor && !back) {
    back = anchor.closest('#conv-header, .proj-head, dialog');
    if (back && !back.hasAttribute('tabindex')) back.setAttribute('tabindex', '-1');
  }
  S.agentMenu = { agent: a, back: back || null };
  menu.hidden = false;
  const x = fromKeys ? r.left + 24 : ev.clientX;
  const y = fromKeys ? r.top + 24 : ev.clientY;
  const left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8));
  const top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8));
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
  // Inside a dialog, position: fixed may resolve against the dialog box: correct by what actually landed.
  const got = menu.getBoundingClientRect();
  if (Math.abs(got.left - left) > 0.5 || Math.abs(got.top - top) > 0.5) {
    menu.style.left = (2 * left - got.left) + 'px';
    menu.style.top = (2 * top - got.top) + 'px';
  }
  menu.querySelector('[role="menuitem"]').focus();
}

function closeAgentMenu(restoreFocus) {
  const menu = $('agent-menu');
  if (menu.hidden) return;
  menu.hidden = true;
  if (menu.parentElement !== document.body) document.body.append(menu);   // back from a dialog's top layer
  const a = S.agentMenu && S.agentMenu.agent;
  const back = S.agentMenu && S.agentMenu.back;
  S.agentMenu = null;
  if (restoreFocus && back && back.isConnected) { back.focus({ preventScroll: true }); return; }
  if (restoreFocus && a) {
    const row = Array.from(document.querySelectorAll('.agent-main')).find((b) => b.closest('[data-agent-id]')
      && b.closest('[data-agent-id]').dataset.agentId === String(a.id));
    if (row) row.focus();
  }
}

$('agent-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('agent-menu').querySelectorAll('[role="menuitem"]'));
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeAgentMenu(true); }   // not the dialog too
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
});
document.addEventListener('pointerdown', (ev) => { if (!ev.target.closest('#agent-menu')) closeAgentMenu(false); });
// Right-click on an admitted non-form agent avatar opens its agent menu (excluding row/picker/form dialogs).
document.addEventListener('contextmenu', (ev) => {
  const el = ev.target.closest && ev.target.closest('[data-agent-avatar-id]');
  if (!el || el.closest('.agent-row, .proj-mem-row, dialog.form-sheet')) return;
  const a = (S.board && S.board.agents || []).find((x) => String(x.id) === el.getAttribute('data-agent-avatar-id'));
  if (!a) return;                                      // not an agent (the owner, say): the row's own handlers apply
  ev.stopPropagation();
  if (a.status !== 'admitted') return;                 // revoked: the browser's menu, never the row's message menu
  closeMsgMenu(false);
  openAgentMenu(ev, a, el);
}, true);

// Shared agent/project avatar editor draft; AV_PENDING serializes in-flight uploads/saves per target.
const AV = { kind: 'agent', target: null, draft: null, session: 0, mobileView: 'account' };
const AV_PENDING = new Map();
// Server-confirmed avatar baseline per target key (survives board refreshes across uploads).
const AV_CONFIRMED = new Map();

function avatarConfirmed(key, fallback) { return AV_CONFIRMED.get(key) || fallback; }

function confirmAvatar(key, fields) { AV_CONFIRMED.set(key, Object.assign({}, AV_CONFIRMED.get(key), fields)); }
const AV_NOTE = 'PNG, JPEG or WebP, up to 512 KB. Applies right away.';

function avatarKey(kind, id) { return kind + ':' + id; }

// The writes in flight for `key`, or for the target the editor is open for.
function avatarPending(key) {
  return AV_PENDING.get(key || (AV.target ? avatarKey(AV.kind, AV.target.id) : '')) || null;
}

function avatarSaving() { const p = avatarPending(); return !!(p && p.save); }

function setAvatarPending(key, field, value) {
  const p = Object.assign({ upload: false, save: null }, AV_PENDING.get(key), { [field]: value });
  if (p.upload || p.save) AV_PENDING.set(key, p);
  else AV_PENDING.delete(key);
}

function avatarNote(p) { return p && p.save ? 'Saving…' : p && p.upload ? 'Uploading…' : AV_NOTE; }

// The draft an opening starts from, or starts again from once a Save of the same target settles.
function setAvatarDraft(name, av, mcp) {
  AV.draft = Object.assign({ name }, avatarParts(av));
  AV.custom = { icon: AV.draft.icon, color: AV.draft.color };     // a current value outside the presets
  $('av-name').value = AV.kind === 'project' ? '' : (name || '');
  const fields = clear($('av-mcp'));
  fields.hidden = !mcp;
  if (mcp) {
    const providers = new Set(['mcp', ...POOL_PROVIDER_ORDER, mcp.provider]);
    const select = h('select', { id: 'av-provider' }, ...[...providers].map(key =>
      h('option', { value: key, text: providerName(key) })));
    select.value = mcp.provider;
    fields.append(h('label', {}, 'Provider ', select), h('label', {}, 'Client label ',
      h('input', { id: 'av-client', maxlength: '64', value: mcp.runtime || '' })));
    if (mcp.eligible) {
      const note = h('p', { id: 'av-readall-note', class: 'av-readall-note', hidden: !mcp.read_all },
        'This seat can then read every chat it is not in, including guest-shared chats and attachment details, '
        + 'and what it reads leaves the board for its cloud provider. Person-to-person DMs stay private.');
      const sw = h('button', { type: 'button', role: 'switch', id: 'av-readall', class: 'control-switch-row av-readall',
        'aria-checked': String(!!mcp.read_all), 'aria-describedby': 'av-readall-note',
        onclick: () => { const on = sw.getAttribute('aria-checked') !== 'true'; sw.setAttribute('aria-checked', String(on)); note.hidden = !on; renderAvatarDialog(); } },
      h('span', { class: 'control-switch-text' }, h('span', { text: 'Read all chats' }),
        h('small', { text: 'Senator and Consul seats only. Applies on Save.' })),
      h('span', { class: 'notify-switch', 'aria-hidden': 'true' }));
      fields.append(sw, note);
    }
  }
}

function avatarParts(av) {
  const a = typeof av === 'string' ? { icon: av } : av && typeof av === 'object' ? av : {};
  return { icon: a.icon || 'initials', color: a.color || null, image: a.image || null };
}

function draftAvatar(d) {
  const out = {};
  if (d.icon && d.icon !== 'initials') out.icon = d.icon;
  if (d.color) out.color = d.color;
  if (d.image) out.image = d.image;
  return Object.keys(out).length ? out : null;
}

function openAvatarDialog(a) {
  startAvatarDialog('agent', agentById(a.id) || a);
}

function openProjectAvatarDialog(p) {
  startAvatarDialog('project', projectById(p.id) || p);
}

const [accountContent, editHeader] = $('av-phone-layout').content.children;

// Move the existing controls while the phone sheet is mounted. Their listeners and
// the original desktop editor survive the breakpoint, including an unsaved draft.
function mountPhoneAvatar(phone) {
  const form = $('avatar-form'), account = $('av-account');
  if (phone === (account.parentElement === $('avatar-dialog'))) return;
  const desktop = $('av-desktop-notify'), group = $('av-group-mentions'), exit = $('av-signout');
  if (phone) {
    accountContent.querySelector('#av-notify-rows').prepend(group, desktop);
    accountContent.querySelector('#av-exit-group').append(exit);
    account.append(accountContent);
    form.before(account, editHeader);
  } else {
    if (accountContent.contains(desktop)) {
      desktop.hidden = group.hidden = false;
      desktop.setAttribute('role', 'switch');
      account.append(desktop, group);
    }
    account.append(exit);
    accountContent.remove();
    editHeader.remove();
    form.querySelector('.av-preview').after(account);
  }
}

function renderAccountProfile() {
  if (!AV.target || !$('av-profile')) return;
  const face = viewer();
  $('av-profile-face').replaceChildren(avatar(face, 'md'));
  $('av-profile-name').textContent = face.display_name;
  $('av-profile-sub').textContent = isGuest() ? 'Guest · Edit avatar' : 'Owner · Edit name & avatar';
}

function focusPhoneAvatar(returning = false) {
  const edit = $('avatar-dialog').dataset.view === 'edit';
  (edit ? $('av-back') : returning && AV.target ? $('av-profile') : $('av-account-title')).focus({preventScroll:true});
}

function syncAvatarLayout() {
  const dialog = $('avatar-dialog'), form = $('avatar-form');
  const phoneSelf = mqPhone.matches && AV.kind === 'self';
  mountPhoneAvatar(phoneSelf);
  const title = $('avatar-dialog-title');
  if (mqPhone.matches) title.tabIndex = -1;
  else title.removeAttribute('tabindex');
  title.toggleAttribute('autofocus', mqPhone.matches && !phoneSelf);
  const overview = phoneSelf && AV.mobileView === 'account';
  // Account can cover an active desktop edit. Reuse that draft when Profile opens again.
  if (!overview && AV.target && !AV.draft) {
    if (AV.kind === 'self') AV.target = viewer();
    prepareAvatarDraft();
  }
  form.hidden = overview;
  $('av-account').hidden = !overview;
  dialog.setAttribute('aria-labelledby', phoneSelf ? (overview ? 'av-account-title' : 'av-edit-title') : title.id);
  if (!phoneSelf) { delete dialog.dataset.view; return; }
  dialog.dataset.view = AV.mobileView;
  editHeader.hidden = overview;
  $('av-edit-title').textContent = isGuest() ? 'Edit avatar' : 'Your avatar';
  $('av-profile').hidden = !AV.target;
  $('av-notifications').hidden = !AV.target;
  renderAccountProfile();
  if (S.view) renderNotifyToggle();
}

function prepareAvatarDraft() {
  const target = AV.target, project = AV.kind === 'project';
  const key = avatarKey(AV.kind, target.id), pending = avatarPending(key);
  const confirmed = { name: project ? target.name : target.display_name, avatar: target.avatar };
  if (AV.kind === 'agent' && target.presence?.connector === 'mcp') {
    confirmed.mcp = { provider: target.presence.provider || 'mcp', runtime: target.presence.runtime || null,
      read_all: !!target.mcp_read_all, eligible: target.role === 'senator' || target.role === 'consul' };
  }
  AV_CONFIRMED.set(key, confirmed);
  const from = pending?.save || confirmed;
  setAvatarDraft(from.name, from.avatar, from.mcp);
  $('av-image-note').textContent = avatarNote(pending);
  $('av-preview-handle').textContent = AV.kind === 'self'
    ? (target.kind === 'guest' ? 'Guest, seen by the owner and people in your shared chats' : 'Owner')
    : project ? 'Project' : '@' + target.handle;
  $('av-error').textContent = '';
  $('av-file').value = '';
  renderAvatarDialog();
}

function switchPhoneAvatar(view) {
  if (!AV.target || !$('avatar-dialog').open || !$('avatar-dialog').dataset.view) return;
  if (view === 'account') {
    AV.session++;
    AV.draft = null;
  }
  AV.mobileView = view;
  syncAvatarLayout();
  $('avatar-form').scrollTop = 0;
  focusPhoneAvatar(view === 'account');
}

function finishAvatarEdit() {
  if ($('avatar-dialog').dataset.view) switchPhoneAvatar('account');
  else $('avatar-dialog').close();
}

accountContent.querySelector('#av-profile').addEventListener('click', () => switchPhoneAvatar('edit'));
editHeader.querySelector('#av-back').addEventListener('click', () => switchPhoneAvatar('account'));
for (const close of [accountContent.querySelector('#av-account-close'), editHeader.querySelector('#av-edit-close')])
  close.addEventListener('click', () => $('avatar-dialog').close());
$('avatar-dialog').addEventListener('click', ev => {
  const dialog = ev.currentTarget;
  if (ev.target !== dialog || !dialog.dataset.view) return;
  const r = dialog.getBoundingClientRect();
  if (ev.clientX < r.left || ev.clientX >= r.right || ev.clientY < r.top || ev.clientY >= r.bottom) dialog.close();
});
$('avatar-dialog').addEventListener('close', () => {
  const dialog = $('avatar-dialog');
  if (dialog.open || !dialog.dataset.view) return;
  mountPhoneAvatar(false);
  delete dialog.dataset.view;
  $('avatar-form').hidden = false;
  $('av-account').hidden = true;
  dialog.setAttribute('aria-labelledby', 'avatar-dialog-title');
  AV.draft = null;
});

function startAvatarDialog(kind, target) {
  const project = kind === 'project';
  const self = kind === 'self';
  // Before the first snapshot, the phone account dialog offers sign-out without creating an avatar draft.
  const accountOnly = self && !target;
  AV.session += 1;
  AV.kind = kind;
  AV.target = target;
  AV.mobileView = 'account';
  const hideName = accountOnly || project || (self && target.kind === 'guest');
  $('avatar-dialog-title').textContent = self ? 'Your avatar' : project ? 'Project avatar' : 'Edit name & avatar';
  $('avatar-dialog').classList.toggle('is-project', project);
  $('av-name-field').hidden = hideName;
  $('av-name').disabled = hideName;
  AV.draft = null;
  syncAvatarLayout();
  $('avatar-dialog').showModal();
  if ($('avatar-dialog').dataset.view) focusPhoneAvatar();
  else if (mqPhone.matches) $('avatar-dialog-title').focus({preventScroll:true});
  else if (hideName) focusAvatarField($('av-icons'));
  else { $('av-name').focus(); $('av-name').select(); }
}

// The face the dialog previews: the agent with the draft name, or the project (its name is edited in
// Edit project), both with the draft avatar.
function avatarDraftFace() {
  const t = AV.target;
  const d = AV.draft;
  return AV.kind === 'project' ? projectFace({ id: t.id, name: t.name, avatar: draftAvatar(d) })
    : { id: t.id, kind: t.kind, handle: t.handle, role: t.role, display_name: d.name || t.display_name, avatar: draftAvatar(d) };
}

// The swatches stay in the page while the draft changes: only their checked state, tab stop and face
// update, so Space, Enter or a click on one keeps the keyboard on it (a rebuild dropped focus to the page,
// Sama's review). They are rebuilt only when the choices themselves change (a custom value of another
// opening), and then the keyboard moves to the checked one. Handlers read AV.draft when they run, so a
// swatch kept from an earlier opening edits the current draft.
function syncSwatches(group, choices, build, update) {
  const had = group.contains(document.activeElement);
  const keys = choices.map((c) => c.key).join('\n');
  const rebuilt = Array.from(group.children).map((el) => el.dataset.key).join('\n') !== keys;
  if (rebuilt) clear(group).append(...choices.map(build));
  Array.from(group.children).forEach((el, i) => {
    const on = update(el, choices[i]);
    el.setAttribute('aria-checked', String(on));
    el.tabIndex = on ? 0 : -1;
  });
  // Whatever the value, each group keeps exactly one swatch in the keyboard route.
  if (!group.querySelector('[tabindex="0"]') && group.firstElementChild) group.firstElementChild.tabIndex = 0;
  if (rebuilt && had) focusAvatarField(group);
}

function renderAvatarDialog() {
  const a = AV.target;
  const d = AV.draft;
  if (!a || !d) return;
  const draft = avatarDraftFace();
  const shape = AV.kind === 'project' ? { shape: 'square' } : {};
  const ra = $('av-readall');
  if (ra) shape.bronze = ra.getAttribute('aria-checked') !== 'true';
  clear($('av-preview-face')).append(avatar(draft, 'lg', shape));
  $('av-preview-name').textContent = draft.display_name;
  const L = MOD.av;
  const presetIcons = ['initials'].concat(Object.keys((L && L.ICONS) || {}));
  // A current icon or color outside the presets stays a choice of its own ("Custom"), so it is never
  // lost on Save and each group always has one checked, focusable swatch.
  const customIcon = AV.custom && AV.custom.icon && !presetIcons.includes(AV.custom.icon) ? AV.custom.icon : null;
  const icons = presetIcons.concat(customIcon ? [customIcon] : []).map((k) => ({ key: k, custom: k === customIcon,
    label: k === 'initials' ? 'Initials' : k === customIcon ? 'Custom icon' : k }));
  syncSwatches($('av-icons'), icons,
    (c) => h('button', { type: 'button', role: 'radio', class: 'av-swatch av-icon' + (c.custom ? ' is-custom' : ''),
      'data-key': c.key, 'data-icon': c.key, 'data-tip': c.label, 'aria-label': c.label,
      onclick: () => { if (AV.draft && !avatarSaving()) { AV.draft.icon = c.key; renderAvatarDialog(); } } }, h('span', { 'aria-hidden': 'true' })),
    (el, c) => {
      el.firstElementChild.textContent = c.key === 'initials' ? ((L && L.initials(draft.display_name, draft.handle)) || '?')
        : c.custom ? (L.spec(Object.assign({}, draft, { avatar: { icon: c.key } })).text || '?') : L.ICONS[c.key];
      return d.icon === c.key;
    });
  const palette = (L && L.PALETTE) || [];
  const customColor = AV.custom && AV.custom.color && !palette.some((c) => c.name === AV.custom.color)
    ? { name: AV.custom.color, bg: L.color(AV.custom.color), custom: true } : null;
  const colors = [{ name: 'auto', bg: null }].concat(palette, customColor && customColor.bg ? [customColor] : [])
    .map((c) => Object.assign({ key: (c.custom ? 'custom:' : '') + c.name,
      label: c.custom ? `Custom color ${c.name}` : c.bg ? c.name : 'Automatic' }, c));
  syncSwatches($('av-colors'), colors,
    (c) => {
      const b = h('button', { type: 'button', role: 'radio', class: 'av-swatch av-color' + (c.bg ? '' : ' is-auto') + (c.custom ? ' is-custom' : ''),
        'data-key': c.key, 'data-color': c.custom ? 'custom' : c.name, 'data-tip': c.label, 'aria-label': c.label,
        onclick: () => { if (AV.draft && !avatarSaving()) { AV.draft.color = c.bg ? c.name : null; renderAvatarDialog(); } } });
      if (c.bg) b.style.backgroundColor = c.bg;          // CSSOM, never a style attribute in markup
      return b;
    },
    (el, c) => (d.color || 'auto') === c.name);
  const pending = !!avatarPending();
  const saving = avatarSaving();                        // read only until the Save settles
  $('av-remove').hidden = !d.image;
  $('av-remove').disabled = pending;
  $('av-icons').classList.toggle('is-muted', !!d.image);
  for (const g of [$('av-icons'), $('av-colors')]) g.setAttribute('aria-disabled', String(saving));
  $('av-name').readOnly = saving;
  if ($('av-provider')) { $('av-provider').disabled = saving; $('av-client').readOnly = saving; }
  if ($('av-readall')) $('av-readall').disabled = saving;
  $('av-upload').disabled = pending;
  $('av-save').disabled = pending;
}

// Keyboard route (Tab never moves focus on this board): Up and Down step through the dialog's fields
// (phone title and account controls, Name, Icon, Color, picture buttons, Cancel and Save). Left and Right step inside a
// swatch group (the choice follows focus) or move between Cancel and Save.
function avatarFields() {
  const view = $('avatar-dialog').dataset.view;
  if (view === 'account') return [$('av-account-title'), ...$('av-account').querySelectorAll('button')]
    .filter(el => !el.closest('[hidden]') && !el.disabled);
  const phone = view === 'edit' ? [$('av-back'), $('av-edit-close')] : mqPhone.matches ? [$('avatar-dialog-title')] : [];
  return [...phone, $('av-name'), ...$('av-mcp').querySelectorAll('select:not([aria-hidden="true"]),.select-trigger:not([aria-hidden="true"]),input,#av-readall'),
    $('av-icons'), $('av-colors'), $('av-upload'), $('av-remove'),
    $('avatar-form').querySelector('[data-close]'), $('av-save')].filter((el) => !el.closest('[hidden]') && !el.disabled);
}

function focusAvatarField(el) {
  const target = el.getAttribute('role') === 'radiogroup' ? el.querySelector('[tabindex="0"]') : el;
  if (target) target.focus();
}

$('avatar-dialog').addEventListener('keydown', (ev) => {
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
  const fields = avatarFields();
  const group = ev.target.closest('[role="radiogroup"]');
  const here = group || ev.target;
  const at = fields.indexOf(here);
  if (at === -1) return;
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    const next = fields[at + (ev.key === 'ArrowDown' ? 1 : -1)];
    ev.preventDefault();
    if (next) focusAvatarField(next);
  } else if (group && (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {
    ev.preventDefault();
    const items = Array.from(group.querySelectorAll('[role="radio"]'));
    const i = Math.max(0, items.indexOf(ev.target));
    items[(i + (ev.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length].click();
    const now = group.querySelector('[aria-checked="true"]');
    if (now) now.focus();
  } else if (!group && ev.target.tagName === 'BUTTON' && (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {
    const next = fields[at + (ev.key === 'ArrowRight' ? 1 : -1)];
    if (next && next.tagName === 'BUTTON') { ev.preventDefault(); next.focus(); }
  }
});

$('av-name').addEventListener('input', () => { if (AV.draft) { AV.draft.name = $('av-name').value; renderAvatarDialog(); } });
$('av-upload').addEventListener('click', () => $('av-file').click());
$('av-remove').addEventListener('click', () => { if (AV.draft) { AV.draft.image = null; renderAvatarDialog(); } });

$('av-file').addEventListener('change', async () => {
  const file = $('av-file').files && $('av-file').files[0];
  $('av-file').value = '';
  if (!file || !AV.target || avatarPending()) return;
  const problem = B.avatarFileProblem(file);
  $('av-error').textContent = problem;
  if (problem) return;                                  // nothing is sent
  const a = AV.target;
  const project = AV.kind === 'project';
  const key = avatarKey(AV.kind, a.id);
  const session = AV.session;
  const mine = () => session === AV.session;            // still the opening this upload started from
  const here = () => !!AV.target && avatarKey(AV.kind, AV.target.id) === key;   // this opening or a later one for the same target
  // The keyboard came from Upload image (the file chooser hands focus back to it); it is disabled until
  // the upload settles, which drops focus to the page, so it gets it back then.
  const back = document.activeElement === $('av-upload');
  setAvatarPending(key, 'upload', true);                // Save waits for it (see AV_PENDING)
  $('av-image-note').textContent = 'Uploading…';
  renderAvatarDialog();
  try {
    const url = AV.kind === 'self' ? '/api/v1/me/avatar' : `/api/v1/admin/${project ? 'projects' : 'principals'}/${a.id}/avatar`;
    const r = await api('POST', url, file,
      { 'Content-Type': file.type });
    const av = r.avatar && typeof r.avatar === 'object' ? r.avatar
      : Object.assign({}, draftAvatar(avatarParts(avatarConfirmed(key, a).avatar)) || {}, { image: r.url });
    setAvatarPending(key, 'upload', false);
    confirmAvatar(key, { avatar: av });                 // the server set the picture: the new baseline
    // Live now; the principal or project event confirms it.
    if (project) applyProjectUpdate(a.id, { avatar: av });
    else applyPersonUpdate(a.id, { avatar: av });
    if (here() && AV.draft) {                           // only the picture: the icon and color stay the draft's
      AV.draft.image = avatarParts(av).image;
      $('av-image-note').textContent = 'Picture updated.';
    }
  } catch (e) {
    setAvatarPending(key, 'upload', false);
    const why = e.status === 413 ? 'That image is too large for the server.' : `Upload failed: ${e.message}`;
    if (here() && $('avatar-dialog').open && $('avatar-dialog').dataset.view !== 'account') {
      $('av-error').textContent = why;
      $('av-image-note').textContent = AV_NOTE;
    } else toast(why, 'bad');                            // closed meanwhile: still said
  } finally {
    setAvatarPending(key, 'upload', false);
    if (here()) renderAvatarDialog();
    const ae = document.activeElement;
    if (mine() && back && (!ae || ae === document.body || ae === $('avatar-dialog'))) $('av-upload').focus();
  }
});

$('avatar-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const a = AV.target;
  const d = AV.draft;
  const project = AV.kind === 'project';
  // Enter in the name field submits too: never while a picture uploads (its draft lacks it) or a Save of
  // the same target is still in flight (see AV_PENDING).
  if (!a || !d || avatarPending()) return;
  const name = project ? a.name : (d.name || '').trim();
  if (!name) { $('av-error').textContent = 'Give the agent a name.'; $('av-name').focus(); return; }
  const key = avatarKey(AV.kind, a.id);
  // Compared with what the server last confirmed (AV_CONFIRMED), not with the object captured at open time.
  const base = avatarConfirmed(key, { name: project ? a.name : a.display_name, avatar: a.avatar });
  const body = {};
  if (!project && !(AV.kind === 'self' && a.kind === 'guest') && name !== base.name) body.display_name = name;
  const next = draftAvatar(d);
  if (JSON.stringify(next) !== JSON.stringify(draftAvatar(avatarParts(base.avatar)))) body.avatar = next;
  const ra = $('av-readall');
  const mcp = base.mcp && { provider: $('av-provider').value, runtime: $('av-client').value.trim() || null,
    read_all: ra ? ra.getAttribute('aria-checked') === 'true' : !!base.mcp.read_all, eligible: !!base.mcp.eligible };
  if (mcp) {
    for (const key of ['provider', 'runtime']) if (mcp[key] !== base.mcp[key]) body[key] = mcp[key];
    if (mcp.read_all !== !!base.mcp.read_all) body.mcp_read_all = mcp.read_all;
  }
  if (!Object.keys(body).length) { finishAvatarEdit(); return; }
  const session = AV.session;
  const mine = () => session === AV.session;            // a later opening (another agent) is left alone
  const later = () => !mine() && !!AV.target && avatarKey(AV.kind, AV.target.id) === key;   // reopened meanwhile
  const saving = { name, avatar: 'avatar' in body ? next : base.avatar, mcp };
  setAvatarPending(key, 'save', saving);
  $('av-image-note').textContent = 'Saving…';
  renderAvatarDialog();
  try {
    let saved = saving.avatar;
    if (project) {
      const r = await api('PATCH', `/api/v1/projects/${a.id}`, body);    // the avatar only: owner-only on the server
      if (r && r.project) saved = r.project.avatar;
      setAvatarPending(key, 'save', null);
      confirmAvatar(key, { avatar: saved });
      applyProjectUpdate(a.id, { avatar: saved });
      toast(`Saved the ${name} avatar.`);
    } else {
      if (AV.kind === 'self') {
        const patch = {};
        if ('display_name' in body) patch.display_name = name;
        const before = avatarParts(base.avatar);
        for (const field of ['icon', 'color']) {
          if (before[field] !== d[field]) patch[field] = next?.[field] ?? null;
        }
        if (before.image && !d.image) patch.image = null;
        const result = await api('PATCH', '/api/v1/me/avatar', patch);
        saved = result.avatar;
      } else await api('PATCH', `/api/v1/admin/principals/${a.id}`, body);
      setAvatarPending(key, 'save', null);
      confirmAvatar(key, { name, avatar: saved, mcp });
      if (mcp) {
        const presence = agentById(a.id)?.presence;
        if (presence) for (const key of ['provider', 'runtime']) if (key in body) presence[key] = body[key];
        if ('mcp_read_all' in body && agentById(a.id)) {
          agentById(a.id).mcp_read_all = body.mcp_read_all;
          const own = new Set(S.board?.read_own_ids || []);
          if (body.mcp_read_all) own.delete(a.id); else own.add(a.id);
          if (S.board) S.board.read_own_ids = [...own];
        }
        schedule({ board: true });
      }
      applyPersonUpdate(a.id, Object.assign({}, body.display_name ? { display_name: name } : {}, 'avatar' in body ? { avatar: saved } : {}));
      toast(`Saved ${name}.`);
    }
    if (mine()) finishAvatarEdit();
    else if (later() && AV.draft) {                     // the reopened editor starts from what was saved
      setAvatarDraft(name, saved, mcp);
      $('av-image-note').textContent = AV_NOTE;
    }
  } catch (e) {
    setAvatarPending(key, 'save', null);
    if (later() && AV.draft) {                          // it never saved: back to the avatar before it
      const was = avatarConfirmed(key, base);
      setAvatarDraft(was.name, was.avatar, was.mcp);
    }
    if ((mine() || later()) && $('avatar-dialog').open && $('avatar-dialog').dataset.view !== 'account') {
      $('av-error').textContent = `Could not save: ${e.message}`;
      $('av-image-note').textContent = AV_NOTE;
    } else toast(`Could not save ${name}: ${e.message}`, 'bad');      // closed meanwhile: still said
  } finally {
    setAvatarPending(key, 'save', null);
    if (mine() || later()) renderAvatarDialog();
  }
});

// A project's avatar changed here (Task #24): Projects, the Conversations list, an open project chat's header
// and an open Edit project dialog follow at once; the project event's board reload confirms it.
function applyProjectUpdate(id, fields) {
  const p = projectById(id);
  if (p) Object.assign(p, fields);
  if (editingProject && editingProject.id === id && editingProject !== p) Object.assign(editingProject, fields);
  renderProjects();
  renderConvList();
  if (S.conv && B.isGroup(S.conv)) renderThreadHeader();
  paintProjectAvatarRow();
}

// One person changed (a save here, or a principal event): every place that shows them follows at once:
// the sidebar card, conversation rows, the open thread's header, and messages already on screen.
function applyPersonUpdate(id, fields) {
  if (id === S.me?.principal_id) {
    const profile = isGuest() ? S.board?.viewer : S.board?.owner;
    if (profile) Object.assign(profile, fields);
    Object.assign(S.me, fields);
    renderIdentityChip();
  }
  const guestFace = S.board?.guest_faces?.find(p => p.id === id);
  if (guestFace) Object.assign(guestFace, fields);
  const a = agentById(id);
  if (a) Object.assign(a, fields);
  const hp = TH.people.find((p) => p && p.id === id);
  if (hp) Object.assign(hp, fields);
  const listed = (S.people || []).find((p) => p && p.id === id);
  if (listed) Object.assign(listed, fields);
  applyPrincipals(true);
}

// all: also redraw the sidebar and the list (a refresh has just drawn them itself).
function applyPrincipals(all) {
  const faces = [...(S.board?.agents || []), ...(S.board?.guest_faces || [])];
  if (S.board?.owner) faces.push(S.board.owner);
  const people = new Map(faces.map(p => [p.id, p]));
  let n = B.refreshPeople(S.msgs, people) + B.refreshPeople(S.optimistic, people);
  for (const c of S.convs) n += B.refreshPeople(c.members, people);
  if (S.conv) n += B.refreshPeople(S.conv.members, people);
  for (const entry of S.cache.values()) B.refreshPeople(entry.msgs, people);
  if (all) { renderAgents(); renderConvList(); syncOpenHistory(); }
  else if (n) renderConvList();
  if (S.conv && (all || n || isGuest())) { renderThreadHeader(); renderComposer(); }
  if (n && S.conv && S.msgsConvId === S.conv.id) renderMessages({ keep: true });
  else if (commentsUI && S.conv && S.msgsConvId === S.conv.id) commentsUI.syncVisibleThreads();
  return n;
}

function openHostMenu(ev, host) {
  ev.preventDefault();
  const menu = $('host-menu');
  S.menuHost = host;
  menu.querySelector('[data-act="clear"]').hidden = !(host.display_name && host.display_name !== host.host);
  menu.hidden = false;
  const r = ev.currentTarget.getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || !ev.clientX;     // keyboard: anchor to the card, not the pointer
  const x = fromKeys ? r.left + 12 : ev.clientX;
  const y = fromKeys ? r.top + 24 : ev.clientY;
  const w = menu.offsetWidth; const hgt = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - hgt - 8)) + 'px';
  menu.querySelector('button:not([hidden])').focus();
}

function closeHostMenu(restoreFocus) {
  const menu = $('host-menu');
  if (menu.hidden) return;
  menu.hidden = true;
  if (restoreFocus && S.menuHost) {
    const card = document.querySelector(`.rail-card[data-host="${CSS.escape(S.menuHost.host)}"]`);
    if (card) card.focus();
  }
}

$('host-menu').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-act]');
  if (!b || !S.menuHost) return;
  const host = S.menuHost;
  closeHostMenu(false);
  if (b.dataset.act === 'rename') openHostDialog(host);
  else if (b.dataset.act === 'clear') saveHostAlias(host.host, null);
  else if (b.dataset.act === 'details') {
    if (!S.view.expandedMachineIds.includes(host.host)) toggleIn(S.view.expandedMachineIds, host.host);
    renderAgents();
  }
});
$('host-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('host-menu').querySelectorAll('button:not([hidden])'));
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); closeHostMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'Tab') closeHostMenu(false);
});
document.addEventListener('pointerdown', (ev) => { if (!ev.target.closest('#host-menu')) closeHostMenu(false); });
window.addEventListener('resize', () => closeHostMenu(false));
$('roster').addEventListener('scroll', () => closeHostMenu(false), { passive: true });

let editingHost = null;
function openHostDialog(host) {
  editingHost = host;
  $('host-dialog-host').textContent = `Host name: ${host.host}`;
  $('host-alias').value = host.display_name && host.display_name !== host.host ? host.display_name : '';
  $('host-error').textContent = '';
  $('host-dialog').showModal();
  $('host-alias').focus();
}

async function saveHostAlias(host, name) {
  try {
    await api('PUT', `/api/v1/admin/hosts/${encodeURIComponent(host)}`, { display_name: name && name.trim() ? name.trim() : null });
    schedule({ board: true });
    return true;
  } catch (e) {
    if ($('host-dialog').open) $('host-error').textContent = e.message; else window.alert(e.message);
    return false;
  }
}

$('host-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (!editingHost) return;
  if (await saveHostAlias(editingHost.host, $('host-alias').value)) $('host-dialog').close();
});

// =============================================================================
// Conversations: pins, unread badges, read receipts
// =============================================================================

function ownerId() { return S.board?.owner?.id ?? (isGuest() ? null : S.me?.principal_id); }

function personById(id) {
  if (id == null) return null;
  const fromList = (S.people || []).find((p) => p.id === id);
  if (fromList) return fromList;
  const own = S.board?.owner;
  if (own && own.id === id) return { ...own, handle: own.handle || 'owner', kind: 'owner', shared: [] };
  const face = (S.board?.guest_faces || []).find((g) => g.id === id);
  if (face) return { ...face, kind: 'guest', shared: [] };
  return null;
}
function convHumanPeer(c) { return B.humanDmPeer(c, viewer().id); }
function convWithHuman(id) {
  return (S.convs || []).find((c) => c.kind === 'human_dm' && (c.members || []).some((m) => m.id === id));
}
function canMessagePerson(p) {
  return !!(p && p.id != null && p.id !== viewer().id && (S.people || []).some((x) => x.id === p.id));
}
function groupHumans(c) {
  if (!c || !B.isGroup(c)) return [];
  const selfId = viewer().id;
  const out = [];
  const seen = new Set();
  const add = (p) => {
    if (!p || p.id == null || p.id === selfId || seen.has(p.id)) return;
    seen.add(p.id);
    out.push(p);
  };
  if (isGuest() && S.board?.owner) {
    add({ id: S.board.owner.id, handle: S.board.owner.handle || 'owner',
      display_name: S.board.owner.display_name, kind: 'owner', avatar: S.board.owner.avatar });
  }
  for (const g of (c.guests || [])) add(g);
  return out;
}
function humanRolePill(person) {
  if (!person || (person.kind !== 'owner' && person.kind !== 'guest')) return null;
  return h('span', { class: 'pill dm-role-pill', text: person.kind === 'owner' ? 'Owner' : 'Guest' });
}
function humanSharedText(conv, peer) {
  if (!peer) return 'Direct message';
  if (peer.kind === 'owner') return 'Owner · Direct message';
  const refs = (conv?.shared && conv.shared.length ? conv.shared : personById(peer.id)?.shared) || [];
  if (!refs.length) return 'Guest · Direct message';
  const labels = refs.slice(0, 2).map((s) => (s.kind === 'project' ? `Project #${s.id}` : `Task #${s.id}`));
  const extra = refs.length > 2 ? ` +${refs.length - 2}` : '';
  return `Guest · shares ${labels.join(', ')}${extra}`;
}

function convAgents(c) { return (c.members || []).filter((m) => m.kind === 'agent'); }

function convTitle(c) {
  if (B.isGroup(c)) return c.title || (c.kind === 'task' ? 'Task chat' : 'Project chat');
  if (c.kind === 'human_dm') return convHumanPeer(c)?.display_name || 'Direct message';
  const names = convAgents(c).map((m) => m.display_name);
  return c.kind === 'agent_agent' ? names.join(' and ') : (names[0] || 'Conversation');
}

// A square glyph tile for task chats (a checkbox; project chats show their project's avatar, Task #24, and
// people get round avatars).
function groupTile(kind, size) {
  return h('span', { class: 'group-tile is-' + kind + (size ? ' is-' + size : ''), 'aria-hidden': 'true' },
    icon(kind === 'task' ? 'task' : 'project', size === 'sm' ? 14 : 16));
}

function groupKindLabel(kind) { return kind === 'task' ? 'Task' : 'Project'; }

function groupMembersCount(c) { return (c.members || []).length; }

function mentionLabel(count) { return `${count} unread mention${count === 1 ? '' : 's'} of you`; }

function setMentionBadge(el, count) {
  el.hidden = !count;
  el.textContent = count === 1 ? '@' : '@' + (count > 99 ? '99+' : count);
  el.dataset.tip = mentionLabel(count);
  el.setAttribute('aria-label', el.dataset.tip);
  return el;
}

function setQuestionBadge(el, count) {
  if (!el) return el;
  el.hidden = !count;
  const label = count ? B.questionBadgeLabel(count) : '';
  el.dataset.tip = label;
  el.setAttribute('aria-label', label);
  el.setAttribute('role', 'img');
  clear(el);
  if (count) el.append(h('span', { 'aria-hidden': 'true', text: B.questionBadgeText(count) }));
  return el;
}

function renderTitle() {
  const unread = S.convs.reduce((n, c) => n + B.ownerUnread(c, S.view), 0);     // agent-to-agent never counts
  const openQ = isGuest() ? 0 : (S.questions || []).length;
  const needs = isGuest() ? 0 : (S.needs.length + openQ);
  const badge = $('tab-unread');
  badge.hidden = !unread;
  badge.textContent = unread > 99 ? '99+' : String(unread);
  badge.setAttribute('aria-label', `${unread} unread`);
  setMentionBadge($('tab-mentions'), S.convs.reduce((n, c) => n + (c.unread_mention_count || 0), 0));
  setQuestionBadge($('tab-questions'), openQ);
  const nb = $('tab-needs');
  nb.hidden = !needs;
  nb.textContent = String(needs);
  nb.setAttribute('aria-label', `${needs} need you`);
  const total = unread + needs;      // everything waiting on the viewer
  document.title = total ? `(${total > 99 ? '99+' : total}) Lyra` : 'Lyra';
}

// Group rows: name the sender of the last message, since several members talk there.
function convExcerpt(c) {
  if (!c.last) return 'No messages yet';
  const text = B.plainExcerpt(c.last.excerpt);
  if (c.last.sender_id === S.me?.principal_id) return 'You: ' + text;
  if (B.isGroup(c)) {
    const who = (c.members || []).concat(c.guests || []).find((m) => m.id === c.last.sender_id);
    return (who ? who.display_name + ': ' : '') + text;
  }
  return text;
}

// Route arrows around the board controls without taking Tab away from Unread.
function stepBoardControl(event, root, selector, keys) {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !(event.key in keys)) return;
  const items = [...root.querySelectorAll(selector)].filter(el => !el.disabled && el.getClientRects().length);
  const at = items.indexOf(event.target);
  const next = at >= 0 && items[at + keys[event.key]];
  if (next) { event.preventDefault(); next.focus(); }
}

const convPanel = document.querySelector('.conv-list-wrap');
convPanel.addEventListener('keydown', ev => {
  const keys = { ArrowUp: -1, ArrowDown: 1 };
  if (ev.target.closest('.conv-kids-foot')) Object.assign(keys, { ArrowLeft: -1, ArrowRight: 1 });
  stepBoardControl(ev, convPanel, '.conv-seg .seg-btn[tabindex="0"], .conv-group-toggle, .conv-main, .conv-kids-foot button, #conv-resizer', keys);
  if (ev.target.id === 'conv-resizer' && ev.key === 'ArrowDown' && !ev.altKey && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey) {
    const next = $('conv-header').querySelector('#chat-notify-toggle, .conv-work-btn') || $('conv-header').querySelector('.conv-search-btn');
    if (next) { ev.preventDefault(); next.focus(); }
  }
});
$('roster').addEventListener('keydown', ev =>
  stepBoardControl(ev, $('roster'), '.provider-head, button.rail-card, .agent-main, [data-focus="revoked-disclosure"]', { ArrowUp: -1, ArrowDown: 1 }));
$('conv-header').addEventListener('keydown', ev => {
  if (mqPhone.matches) {
    stepBoardControl(ev, ev.currentTarget, 'button', { ArrowLeft: -1, ArrowRight: 1 });
    return;
  }
  if ($('conv-header').querySelector('.hdr-ctl, .conv-work-btn')) {
    if (ev.target.id === 'chat-notify-toggle' && ev.key === 'ArrowDown' && !ev.altKey && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey) {
      ev.preventDefault();
      if ($('task-strip').getClientRects().length) $('task-strip').focus();
      else if (threadRows().length) focusRow(threadRows()[0]); else focusComposer();
      return;
    }
    stepBoardControl(ev, $('conv-header'), 'button, select:not(.sr-only)', { ArrowLeft: -1, ArrowRight: 1 });
  }
});

function taskStatusIcon(status) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 12 12');
  svg.setAttribute('width', '9');
  svg.setAttribute('height', '9');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const el = (tag, attrs) => {
    const n = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    return n;
  };
  if (status === 'planning') {
    svg.append(el('circle', { cx: 6, cy: 6, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'stroke-dasharray': '2.2 1.8' }));
  } else if (status === 'in_progress') {
    svg.append(
      el('circle', { cx: 6, cy: 6, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5 }),
      el('path', { d: 'M6 1.9 A4.1 4.1 0 0 1 6 10.1 Z', fill: 'currentColor' }));
  } else if (status === 'in_review') {
    svg.append(
      el('circle', { cx: 6, cy: 6, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5 }),
      el('circle', { cx: 6, cy: 6, r: 2, fill: 'currentColor' }));
  } else if (status === 'blocked') {
    svg.append(
      el('path', { d: 'M6 2.7v4.1', stroke: 'currentColor', 'stroke-width': 1.9, 'stroke-linecap': 'round' }),
      el('circle', { cx: 6, cy: 9.2, r: 1, fill: 'currentColor' }));
  } else if (status === 'done') {
    svg.append(el('path', { d: 'M3.1 6.2l2 2.1 3.8-4.2', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
  } else if (status === 'cancelled') {
    svg.append(el('path', { d: 'M3.7 3.7l4.6 4.6M8.3 3.7L3.7 8.3', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round' }));
  } else {
    svg.append(el('circle', { cx: 6, cy: 6, r: 4.1, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6 }));
  }
  return svg;
}

function taskBadge(task, opts) {
  const prio = task.priority ?? 1;
  const status = task.status || 'open';
  const lg = opts && opts.size === 'lg';
  return h('span', { class: `task-badge p${prio} st-${status}${lg ? ' is-lg' : ''}`,
    'data-priority': String(prio), 'data-status': status, 'aria-hidden': 'true' },
    h('span', { class: 'tb-prio' }),
    h('span', { class: 'tb-num tnum' + (Number(task.id) >= 1000 ? ' long' : ''), text: '#' + task.id }),
    h('span', { class: 'tb-status st-' + status }, taskStatusIcon(status)));
}

// Item (1): Conversations typing indicator from live board agents and active open-thread progress.
function typingAgentsForConv(c) {
  if (!c || c.kind === 'agent_agent') return null;
  const liveProgressOnMsg = (m, agentStatus) => {
    if (!m || !MOD.life) return null;
    const info = MOD.life.live(m, {
      replied: MOD.life.replied(m, S.msgs),
      agentStatus,
      staleSec: S.board?.settings?.progress_stale_sec,
    });
    return info && !info.stale && (info.phase === 'thinking' || info.phase === 'working') ? info : null;
  };
  if (isGuest()) {
    if (c.kind !== 'task') return null;
    const task = B.groupContext(c, S.board?.projects).task;
    let active = !!(task && Array.isArray(task.now) && task.now.length);
    if (!active && S.conv?.id === c.id && S.msgsConvId === c.id) {
      active = S.msgs.slice(-15).some((m) => !!liveProgressOnMsg(m, undefined));
    }
    return active ? { active: true, names: [], tip: 'Replying…' } : null;
  }
  const namesById = new Map();
  for (const a of (S.board?.agents || [])) {
    if (a.status === 'admitted' && a.presence?.effective_status === 'working'
        && a.current_work && a.current_work.conversation_id === c.id) {
      namesById.set(a.id, a.display_name || a.handle);
    }
  }
  if (S.conv?.id === c.id && S.msgsConvId === c.id) {
    for (const m of S.msgs.slice(-15)) {
      if (m.local || m.state !== 'delivered' || !m.progress
          || (m.progress.phase !== 'thinking' && m.progress.phase !== 'working') || m.progress.stale) continue;
      if (Array.isArray(m.deliveries) && m.deliveries.length) {
        for (const d of m.deliveries) {
          if (d.state !== 'delivered') continue;
          const ag = agentById(d.recipient_id);
          if (ag && ag.presence?.effective_status === 'idle') continue;
          const repliedLater = S.msgs.some((x) => !x.local && x.id > m.id && x.sender?.id === d.recipient_id);
          if (!repliedLater) namesById.set(d.recipient_id, ag?.display_name || d.display_name || d.handle);
        }
      } else if (m.recipient?.kind === 'agent') {
        const ag = agentById(m.recipient.id);
        if (liveProgressOnMsg(m, ag?.presence?.effective_status)) {
          namesById.set(m.recipient.id, ag?.display_name || m.recipient.display_name || m.recipient.handle);
        }
      }
    }
  }
  if (!namesById.size) return null;
  const names = Array.from(namesById.values()).filter(Boolean);
  const tip = names.length === 1 ? `${names[0]} is replying`
    : names.length > 1 ? `${names.length} replying: ${names.join(', ')}` : 'Replying…';
  return { active: true, names, tip };
}

function typingStateKey() {
  if (!S.board || !S.convs.length) return '';
  return JSON.stringify(S.convs.map((c) => {
    const t = typingAgentsForConv(c);
    return t ? [c.id, t.tip] : null;
  }).filter(Boolean));
}

function taskRowTip(task, members) {
  const priority = task.priority ?? 1;
  const status = stateLabel(TASK_STATES, task.status);
  const lead = personLabel(task.leader || agentById(task.leader_principal_id));
  const workers = (task.now || []).map(w => personLabel(w.agent)).filter(Boolean).join(', ');
  const blocked = task.status === 'blocked';
  const work = blocked ? task.blocked_reason : B.currentWork(task)?.summary;
  return [`Task #${task.id}: ${status}` + (priority === 1 ? '' : ', ' + stateLabel(PRIORITIES, priority) + ' priority'),
    lead && 'Lead: ' + lead, workers && 'Working now: ' + workers,
    work && (blocked ? 'Blocked: ' : 'Now: ') + (work.length > 120 ? work.slice(0, 119) + '…' : work),
    `${members} member${members === 1 ? '' : 's'}`].filter(Boolean).join('\n');
}

// Preserve the hovered or focused row while its live work, blocked reason or lead changes.
function refreshTaskRowTips() {
  const byId = new Map(S.convs.map(c => [String(c.id), c]));
  for (const row of $('conv-list').querySelectorAll('.conv-row[data-kind="task"]')) {
    const c = byId.get(row.dataset.convId);
    const task = c && B.groupContext(c, S.board.projects).task;
    if (!task) continue;
    const main = row.querySelector('.conv-main');
    const tip = taskRowTip(task, groupMembersCount(c));
    if (main.dataset.tip !== tip) main.dataset.tip = tip;
  }
}

// opts.node: a project row's tree node (adds the expand toggle); opts.child: a task chat under its project.
function convRow(c, opts) {
  const o = opts || {};
  const node = o.node && o.node.project && o.node.total ? o.node : null;
  const agents = convAgents(c);
  const group = B.isGroup(c);
  const humanDm = c.kind === 'human_dm';
  const humanPeer = humanDm ? convHumanPeer(c) : null;
  const consul = c.kind === 'owner_agent' && agents.some((m) => m.role === 'consul');
  const active = S.conv && S.conv.id === c.id;
  const unread = B.ownerUnread(c, S.view);
  const commentCount = isGuest() && B.groupMentionsOnly(c, S.view) ? c.unread_comment_mention_count : c.unread_comment_count;
  const commentUnread = c.kind === 'agent_agent' ? 0 : commentCount || 0;
  const qCount = B.ownerOpenQuestions(c) + (node && !projectExpanded(node) ? (node.taskQuestions || 0) : 0);
  const task = c.kind === 'task' && B.groupContext(c, S.board?.projects).task;
  const typing = humanDm ? null : typingAgentsForConv(c);
  const lead = c.kind === 'project' ? projectAvatar(convProject(c), 'md')
    : task ? taskBadge(task) : group ? groupTile(c.kind, o.child ? 'sm' : null)
      : humanDm ? avatar(humanPeer || {}, 'md', { status: null })
      : c.kind === 'agent_agent' && MOD.av ? avatarStack(agents, 'xs')
      : avatar(agents[0] || {}, 'md', { status: null });
  const mode = group && S.view.groupNotificationOverrides[c.id];
  const modeLabel = mode && 'Notifications: ' + (mode === 'all' ? 'all messages' : mentionsModeLabel()) + ' (set for this chat)';
  const quiet = !isGuest() && group && c.unread_count > 0 && !unread;
  const quietLabel = quiet && c.unread_count + (c.unread_count === 1 ? ' new message' : ' new messages') + ', none mention you';
  const dm = c.kind === 'owner_agent' || humanDm;
  const menu = group || (!isGuest() && (dm || (c.kind === 'agent_agent' && canUseChatTabs())));
  const members = groupMembersCount(c);
  const main = h('button', { type: 'button', class: 'conv-main', 'aria-current': active ? 'true' : null,
    'aria-haspopup': menu ? 'menu' : null,
    onclick: (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && !ev.shiftKey && canUseChatTabs()) {
        ev.preventDefault();
        openConvInNewTab(c.id, { background: true });
        return;
      }
      openConv(c.id, { user: true });
    },
    oncontextmenu: menu ? (ev) => openConvMenu(ev, c) : null,
    onkeydown: (ev) => {
      if (menu && (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10'))) openConvMenu(ev, c);
      else if (node && (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft')) {   // tree keys open and close a project
        ev.preventDefault();
        toggleProject(node.project.id, ev.key === 'ArrowRight');
        const back = document.querySelector(`.conv-row[data-conv-id="${c.id}"] .conv-main`);
        if (back) back.focus();
      }
    } },
    lead,
    h('span', { class: 'conv-text' },
      h('span', { class: 'conv-title' }, h('span', { text: convTitle(c) }),
        humanDm && humanPeer ? humanRolePill(humanPeer) : null,
        c.kind === 'project' && c.project_id != null ? h('span', { class: 'conv-proj-id tnum', 'aria-hidden': 'true', text: '#' + c.project_id }) : null,
        typing ? h('span', { class: 'thinking-dots conv-typing', role: 'img', 'data-tip': typing.tip, 'aria-label': typing.tip },
          h('span'), h('span'), h('span')) : null,
        mode ? h('span', { class: 'group-override', role: 'img', 'data-tip': modeLabel, 'aria-label': modeLabel },
          mode === 'mentions' ? '@' : icon('bell', 12)) : null,
        group ? h('span', { class: 'sr-only', text: `, ${groupKindLabel(c.kind).toLowerCase()} chat` + (task ? ', ' + stateLabel(TASK_STATES, task.status) : '') }) : null),
      h('span', { class: 'conv-excerpt', text: convExcerpt(c) })),
    h('span', { class: 'conv-meta' },
      h('span', { text: c.last ? shortTime(c.last.created_at) : '' }),
      quiet && !qCount ? h('span', { class: 'quiet-unread-dot', role: 'img', 'data-tip': quietLabel, 'aria-label': quietLabel }) : null,
      group && !unread && !quiet && !qCount && !commentUnread ? h('span', { class: 'conv-members', 'data-tip': `${members} member${members === 1 ? '' : 's'}`,
        'aria-label': `${members} member${members === 1 ? '' : 's'}` }, icon('people', 12), h('span', { class: 'tnum', text: String(members) })) : null,
      unread || qCount || commentUnread ? h('span', { class: 'conv-counts' },
        qCount ? setQuestionBadge(h('span', { class: 'count-badge is-needs question-badge' }), qCount) : null,
        commentUnread ? h('span', { class: 'count-badge comment-badge tnum',
          'aria-label': `${commentUnread} unread comment${commentUnread === 1 ? '' : 's'}`,
          'data-tip': `${commentUnread} unread comment${commentUnread === 1 ? '' : 's'}`,
          text: 'C' + (commentUnread > 99 ? '99+' : String(commentUnread)) }) : null,
        unread ? h('span', { class: 'count-badge', 'aria-label': `${unread} unread`, text: unread > 99 ? '99+' : String(unread) }) : null,
        unread && c.unread_mention_count ? setMentionBadge(h('span', { class: 'count-badge mention-badge', role: 'img' }), c.unread_mention_count) : null) : null));
  if (task) {
    main.dataset.tipFull = '';
    main.dataset.tip = taskRowTip(task, members);
  } else if (c.kind === 'project') {
    main.dataset.tip = (c.project_id != null ? `Project #${c.project_id}` : 'Project chat')
      + ` · ${members} member${members === 1 ? '' : 's'}`;
  } else if (group) main.dataset.tip = `${groupKindLabel(c.kind)} chat, ${members} member${members === 1 ? '' : 's'}`;
  const pin = isGuest() ? null : h('button', { type: 'button', class: 'conv-pin quiet', 'aria-pressed': String(!!c.pinned),
    'aria-label': (c.pinned ? 'Unpin ' : 'Pin ') + convTitle(c), 'data-tip': c.pinned ? 'Unpin conversation' : 'Pin conversation',
    onclick: (ev) => { ev.stopPropagation(); togglePin(c); } }, icon('pin', 16));
  B.bindMiddleClick(main, () => {
    if (canUseChatTabs()) openConvInNewTab(c.id, { background: true });
    else if (node) toggleProject(node.project.id);
  });
  return h('div', { class: 'conv-row' + (active ? ' active' : '') + (unread ? ' unread' : '') + (consul ? ' is-consul' : '')
    + (group ? ' is-group' : '') + (quiet ? ' quiet-unread' : '') + (o.child ? ' is-child' : '') + (node ? ' has-kids' : ''),
    'data-conv-id': c.id, 'data-kind': c.kind }, main, node ? expandToggle(node) : null, pin);
}

function convGroupsNow(extra) {
  return B.convGroups(S.convs, Object.assign({ hiddenIds: S.view.hiddenConvIds, view: S.view, page: S.teamPage || 1,
    dmPage: S.dmPage || 1, pinnedPage: S.pinnedPage || 1,
    groupPage: S.groupPage || 1, taskPages: S.taskPages, projects: (S.board && S.board.projects) || null,
    activeId: S.conv ? S.conv.id : null }, extra || {}));
}

function projectExpanded(node) {
  return !!(node && node.project && node.total && S.view.expandedProjectIds.includes(node.project.id));
}

// A row and, when its project is expanded, its task chats: the order the list shows them in.
function withTasks(c, node) {
  if (node?.taskOnly) return node.tasks;
  return projectExpanded(node) ? [c].concat(node.tasks) : [c];
}

// flat: the rows on screen, in order (j / k step through these). all: flat plus every other chat the
// list can reach (collapsed task chats, chats of paused projects and finished tasks) for the switcher
// and for x (next unread), so nothing unread is out of reach.
function activeConvTab() {
  return S.view?.convTab === 'group' ? 'group' : 'dm';
}

function setConvTab(tab, opts) {
  const next = tab === 'group' ? 'group' : 'dm';
  if (S.view.convTab === next) return;
  S.view.convTab = next;
  saveView();
  renderConvList();
  if (opts?.focus) document.querySelector(`.conv-seg .seg-btn[data-conv-tab="${next}"]`)?.focus();
}

function convTabStats(g) {
  const dm = { unread: 0, questions: 0, quiet: 0 };
  for (const c of (g.dmAll || g.dm)) {
    dm.unread += B.ownerUnread(c, S.view);
    dm.questions += B.ownerOpenQuestions(c);
  }
  const seen = new Set();
  const groupConvs = [];
  for (const n of g.groupTree) {
    if (!n.taskOnly && n.conv && !seen.has(n.conv.id)) { seen.add(n.conv.id); groupConvs.push(n.conv); }
    for (const t of (n.tasksAll || n.tasks || [])) {
      if (!seen.has(t.id)) { seen.add(t.id); groupConvs.push(t); }
    }
  }
  const group = { unread: 0, questions: 0, quiet: 0 };
  for (const c of groupConvs) {
    const u = B.ownerUnread(c, S.view);
    group.unread += u;
    group.questions += B.ownerOpenQuestions(c);
    if (!u && (c.unread_count || 0) > 0) group.quiet += c.unread_count;
  }
  return { dm, group };
}

function orderedConvs() {
  const g = convGroupsNow();
  const pinnedAll = g.pinnedAll || g.pinned;
  const dmAll = g.dmAll || g.dm;
  const pinned = [].concat(...g.pinned.map((c) => withTasks(c, g.pinnedTasks[c.id])));
  const pinnedAllChats = [].concat(...pinnedAll.map((c) => withTasks(c, g.pinnedTasks[c.id])));
  const groups = [].concat(...g.groupTree.map((n) => withTasks(n.conv, n)));
  const listed = pinnedAllChats.concat(dmAll, groups, g.teamAll);
  const groupRows = g.groupNodes.flatMap((n) => withTasks(n.conv, n));
  const collapsed = (id) => S.view.collapsedConvGroups.includes(id);
  let flat = [];
  if (!collapsed('pinned')) flat = flat.concat(pinned);
  if (isGuest()) {
    if (!collapsed('dm')) flat = flat.concat(g.dm);
    if (!collapsed('group')) flat = flat.concat(groupRows);
  } else if (activeConvTab() === 'dm') {
    flat = flat.concat(g.dm, !collapsed('team') ? g.team : []);
  } else {
    flat = flat.concat(groupRows);
  }
  const seen = new Set(listed.map((c) => c.id));
  const hidden = new Set(S.view.hiddenConvIds.map(String));
  const gone = new Set((g.suppressedIds || []).map(String));      // task chats of a hidden project
  const rest = S.convs.filter((c) => B.isGroup(c) && !seen.has(c.id) && !hidden.has(String(c.id))
    && !gone.has(String(c.id))).sort((a, b) =>
    ((b.last && b.last.created_at) || 0) - ((a.last && a.last.created_at) || 0) || b.id - a.id);
  return { pinned: pinnedAll, own: dmAll, groups: g.groupAll, team: g.teamAll, flat, all: listed.concat(rest) };
}

function toggleProject(projectId, open) {
  const on = S.view.expandedProjectIds.includes(projectId);
  const want = open == null ? !on : !!open;
  if (want === on) return;
  toggleIn(S.view.expandedProjectIds, projectId);
  saveView();
  renderConvList();
}

function expandToggle(node) {
  const open = projectExpanded(node);
  const name = convTitle(node.conv);
  const n = node.total;
  const unread = !open && node.unread;
  const mentions = !open && node.mentions;
  const questions = !open && (node.taskQuestions || 0);
  return h('button', { type: 'button', class: 'conv-expand quiet' + (unread ? ' has-unread' : ''),
    'aria-expanded': String(open), 'aria-controls': `conv-kids-${node.conv.id}`,
    'aria-label': `${open ? 'Hide' : 'Show'} ${n} task chat${n === 1 ? '' : 's'} in ${name}`
      + (questions ? `, ${B.questionBadgeLabel(questions)}` : '')
      + (unread ? `, ${node.unread} unread` : '')
      + (mentions ? ', ' + mentionLabel(mentions) : ''),
    'data-tip': open ? 'Hide task chats (middle-click the project)' : 'Show task chats (middle-click the project)',
    onclick: (ev) => { ev.stopPropagation(); toggleProject(node.project.id); focusExpand(node.conv.id); } },
    h('span', { class: 'conv-expand-chev', 'aria-hidden': 'true' }, icon('chevron', 12)),
    h('span', { class: 'conv-expand-n tnum', 'aria-hidden': 'true', text: String(n) }),
    mentions ? h('span', { 'aria-hidden': 'true', text: '@' }) : null);
}

function focusExpand(convId) {
  const b = document.querySelector(`.conv-row[data-conv-id="${convId}"] .conv-expand`);
  if (b) b.focus();
}

// An expanded project shows one page of its task chats.
function projectBranch(node) {
  const project = node.project;
  const row = node.taskOnly
    ? h('div', { class: 'conv-title shared-project-title' }, projectAvatar(project, 'sm'), project.name)
    : convRow(node.conv, { node });
  if (!node.taskOnly && !projectExpanded(node)) return [row];
  const name = node.taskOnly ? project.name : convTitle(node.conv);
  const kids = h('div', { class: 'conv-kids', id: node.taskOnly ? `shared-kids-${project.id}` : `conv-kids-${node.conv.id}`,
    'data-task-project': project.id, role: 'group', 'aria-label': node.taskOnly ? name : `Task chats in ${name}` },
    node.tasks.map(t => convRow(t, { child: true })));
  if (node.taskPages > 1) {
    const go = page => {
      S.taskPages[project.id] = page;
      renderConvList({ project: project.id, direction: page > node.taskPage ? 1 : 0 });
    };
    kids.append(h('div', { class: 'conv-kids-foot' },
      h('button', { type: 'button', class: 'conv-more quiet', text: 'All in Projects', onclick: () => openProjectTab(project) }),
      pager(node.taskPage, node.taskPages, `Task chats in ${name} pages`, go)));
  }
  return [row, kids];
}

function syncActiveProjectPage(projectId) {
  if (!projectId || !S.board) return;
  const filter = S.view.projectStatusFilter || 'all';
  let shown = (S.board.projects || []).filter((p) => filter === 'all' || p.status === filter);
  let idx = shown.findIndex((p) => p.id === projectId);
  if (idx < 0 && filter !== 'all') {
    S.view.projectStatusFilter = 'all';
    saveView();
    shown = S.board.projects || [];
    idx = shown.findIndex((p) => p.id === projectId);
  }
  if (idx >= 0) S.projectsPage = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
}

function openProjectTab(p) {
  if (!p) { setTab('projects'); return; }
  S.view.activeProjectId = p.id;
  S.view.projectView = 'detail';
  saveView();
  syncActiveProjectPage(p.id);
  setTab('projects');
  renderProjects();
}

const CONV_GROUPS = [['pinned', 'Pinned'], ['dm', 'Direct Message'], ['group', 'Project & task chats'],
  ['team', 'DM Between Agents']];

function toggleConvGroup(id) {
  toggleIn(S.view.collapsedConvGroups, id);
  const expanded = !S.view.collapsedConvGroups.includes(id);
  if (expanded && (S.convArchive?.by_group?.[id] || 0) > 0) {
    loadArchivedGroup(id);
  } else {
    renderConvList();
  }
  const t = document.querySelector(`.conv-group-toggle[data-group="${id}"]`);
  if (t) t.focus();
}

function pager(page, pages, label, go) {
  return h('span', { class: 'pager', role: 'group', 'aria-label': label },
    h('button', { type: 'button', class: 'pager-btn', 'aria-label': 'Previous page', disabled: page <= 1,
      onclick: (ev) => { ev.stopPropagation(); go(page - 1); } }, icon('back', 14)),
    h('span', { class: 'pager-pos tnum', 'aria-live': 'polite', text: `${page}/${pages}` }),
    h('button', { type: 'button', class: 'pager-btn', 'aria-label': 'Next page', disabled: page >= pages,
      onclick: (ev) => { ev.stopPropagation(); go(page + 1); } }, icon('chevron', 14)));
}

function listPagerFor(page, pages, total, pageSize, label, go, opts) {
  if (!pages || pages <= 1) return null;
  return B.buildListPager(document, Object.assign({
    page, pages, total, pageSize: pageSize || B.LIST_PAGE_SIZE, label, icon, onPage: go,
  }, opts || {}));
}

function renderPagerSlot(slotId, page, pages, total, pageSize, label, go, opts) {
  const slot = $(slotId);
  if (!slot) return null;
  const node = listPagerFor(page, pages, total, pageSize, label, go, opts);
  slot.replaceChildren(...(node ? [node] : []));
  slot.hidden = !node;
  return node;
}

function focusListPager(container, dir, fallback) {
  B.restoreListPagerFocus(container, dir, fallback);
}

function renderConvList(pagerFocus) {
  const focused = document.activeElement;
  const project = focused?.closest('#conv-list [data-task-project]')?.dataset.taskProject;
  const convGroup = !project ? focused?.closest('#conv-list .conv-group[data-group]')?.dataset.group : null;
  if (!pagerFocus && focused?.matches('.pager-btn')) {
    if (project) pagerFocus = { project, direction: focused.matches(':last-child') ? 1 : 0 };
    else if (convGroup) pagerFocus = { group: convGroup, dir: focused.dataset.pagerDir || (focused.matches(':last-child') ? 'next' : 'prev') };
  }
  const root = clear($('conv-list'));
  if (isGuest() && !S.convs.length && !(S.convArchive && S.convArchive.archived_count > 0)) {
    root.append(h('p',{class:'list-empty',text:'No chats are shared with you yet. The owner can add you to a project or task.'}));
    return;
  }
  const g = convGroupsNow();
  S.teamPage = g.page;
  S.groupPage = g.groupPage;
  S.dmPage = g.dmPage || 1;
  S.pinnedPage = g.pinnedPage || 1;
  const pinnedTotal = (g.pinnedAll || g.pinned).length;
  const dmTotal = (g.dmAll || g.dm).length;
  const archByGroup = S.convArchive?.by_group || { dm: 0, group: 0, team: 0 };
  const archCount = (id) => archByGroup[id] || 0;
  const lists = { pinned: g.pinned, dm: g.dm, group: g.group, team: g.team };
  const totals = {
    pinned: pinnedTotal,
    dm: dmTotal + archCount('dm'),
    group: g.groupAll.length + archCount('group'),
    team: g.teamAll.length + archCount('team'),
  };
  const onLastPage = {
    pinned: S.pinnedPage >= (g.pinnedPages || 1),
    dm: S.dmPage >= (g.dmPages || 1),
    group: g.groupPage >= (g.groupPages || 1),
    team: g.page >= (g.pages || 1),
  };
  const paging = {
    pinned: g.pinnedPages > 1 ? listPagerFor(S.pinnedPage, g.pinnedPages, pinnedTotal, B.LIST_PAGE_SIZE, 'Pinned pages',
      (p, dir) => { S.pinnedPage = p; renderConvList({ group: 'pinned', dir }); }, { compact: true }) : null,
    dm: g.dmPages > 1 ? listPagerFor(S.dmPage, g.dmPages, dmTotal, B.DM_PAGE_SIZE, 'Direct message pages',
      (p, dir) => { S.dmPage = p; renderConvList({ group: 'dm', dir }); }, { compact: true }) : null,
    group: g.groupPages > 1 ? pager(g.groupPage, g.groupPages, 'Project and task chat pages', (p) => { S.groupPage = p; renderConvList(); }) : null,
    team: g.pages > 1 ? pager(g.page, g.pages, 'DM Between Agents pages', (p) => { S.teamPage = p; renderConvList(); }) : null,
  };
  const groupRowsFor = () => {
    const rows = [].concat(...g.groupNodes.map(projectBranch));
    if (g.elsewhere && g.groupPage >= g.groupPages) {
      // One quiet row at the end of the group, aligned with the chat rows: it opens Projects, where the
      // chats of paused or finished work live. The full sentence is its accessible name and tooltip.
      const what = `${g.elsewhere} chat${g.elsewhere === 1 ? '' : 's'} of paused or finished work`;
      rows.push(h('button', { type: 'button', class: 'conv-elsewhere', 'data-tip': `${what}. Open Projects`,
        'aria-label': `${what}. Open Projects`, onclick: () => openProjectTab(null) },
        h('span', { class: 'conv-elsewhere-icon', 'aria-hidden': 'true' }, icon('archive', 16)),
        h('span', { class: 'conv-elsewhere-label', text: 'Paused or finished work' }),
        h('span', { class: 'conv-elsewhere-n tnum', 'aria-hidden': 'true', text: String(g.elsewhere) }),
        h('span', { class: 'conv-elsewhere-go', 'aria-hidden': 'true' }, icon('chevron', 12))));
    }
    return rows;
  };
  const appendGroupSection = (id, title, { collapsible = true } = {}) => {
    const collapsed = collapsible && S.view.collapsedConvGroups.includes(id);
    const bodyId = 'conv-group-' + id;
    const head = collapsible
      ? h('div', { class: 'conv-group-head' },
          h('button', { type: 'button', class: 'conv-group-toggle', 'data-group': id, 'aria-expanded': String(!collapsed),
            'aria-controls': bodyId, onclick: () => toggleConvGroup(id) },
            h('span', { class: 'conv-group-chev', 'aria-hidden': 'true' }, icon('chevron', 12)),
            h('span', { class: 'conv-group-title', text: title }),
            h('span', { class: 'conv-group-count tnum', text: String(totals[id]) })),
          !collapsed ? paging[id] || null : null)
      : (paging[id] ? h('div', { class: 'conv-group-head is-pager-only' }, paging[id]) : null);
    const rows = id === 'group' ? groupRowsFor()
      : id === 'pinned' ? [].concat(...lists.pinned.map((c) => g.pinnedTasks[c.id] ? projectBranch(g.pinnedTasks[c.id]) : [convRow(c)]))
      : lists[id].map((c) => convRow(c));
    const nArch = archCount(id);
    if (!collapsed && nArch > 0 && onLastPage[id]) {
      const loadingArch = !!(S.convArchive && S.convArchive.loadingGroups.has(id));
      const label = loadingArch ? 'Loading older chats…' : `Load ${nArch} older ${nArch === 1 ? 'chat' : 'chats'}`;
      rows.push(h('button', { type: 'button', class: 'conv-elsewhere conv-load-archived',
        'data-archive-group': id, disabled: loadingArch, 'aria-label': label,
        onclick: () => loadArchivedGroup(id) },
        h('span', { class: 'conv-elsewhere-icon', 'aria-hidden': 'true' }, icon('archive', 16)),
        h('span', { class: 'conv-elsewhere-label', text: label }),
        h('span', { class: 'conv-elsewhere-n tnum', 'aria-hidden': 'true', text: String(nArch) })));
    }
    const body = h('div', { class: 'conv-group-body', id: bodyId, role: 'group', 'aria-label': title, hidden: collapsed }, rows);
    root.append(h('section', { class: 'conv-group', 'data-group': id }, head, body));
  };

  if (isGuest()) {
    if (totals.dm) appendGroupSection('dm', 'Direct');
    if (totals.group || g.elsewhere) appendGroupSection('group', 'Project & task chats');
  } else {
    if (totals.pinned) appendGroupSection('pinned', 'Pinned');
    if (S.convs.length || (S.convArchive && S.convArchive.archived_count > 0)) {
      const tab = activeConvTab();
      const stats = convTabStats(g);
      const seg = h('div', { class: 'seg conv-seg', role: 'radiogroup', 'aria-label': 'Conversation filter',
        onkeydown: (ev) => {
          if (!['ArrowLeft', 'ArrowRight'].includes(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
          ev.preventDefault();
          ev.stopPropagation();
          setConvTab(tab === 'dm' ? 'group' : 'dm', { focus: true });
        } });
      for (const [id, label] of [['dm', 'Direct'], ['group', 'Projects']]) {
        const on = id === tab;
        const st = stats[id];
        const parts = [label];
        if (!on && st.questions) parts.push(B.questionBadgeLabel(st.questions));
        if (!on && st.unread) parts.push(`${st.unread} unread`);
        else if (!on && !st.questions && st.quiet) parts.push(`${st.quiet} new`);
        const infoText = parts.length > 1 ? parts.join(', ') : null;
        seg.append(h('button', { type: 'button', role: 'radio', class: 'seg-btn', 'data-conv-tab': id,
          'aria-checked': String(on), tabindex: on ? 0 : -1,
          'aria-label': infoText, 'data-tip': infoText,
          onclick: () => setConvTab(id) },
          h('span', { class: 'seg-label', text: label }),
          !on && st.questions ? setQuestionBadge(h('span', { class: 'count-badge is-needs question-badge' }), st.questions) : null,
          !on && st.unread ? h('span', { class: 'count-badge tnum', text: st.unread > 99 ? '99+' : String(st.unread) }) : null,
          !on && !st.unread && !st.questions && st.quiet ? h('span', { class: 'quiet-unread-dot', 'aria-hidden': 'true' }) : null));
      }
      root.append(seg);
      if (tab === 'dm') {
        if (totals.dm) appendGroupSection('dm', 'Direct Message', { collapsible: false });
        if (totals.team) appendGroupSection('team', 'DM Between Agents');
        if (!totals.dm && !totals.team) {
          root.append(h('p', { class: 'conv-empty', text: 'No direct messages yet.' }));
        }
      } else {
        if (totals.group || g.elsewhere) appendGroupSection('group', 'Project & task chats', { collapsible: false });
        else root.append(h('p', { class: 'conv-empty', text: 'No active project chats.' }));
      }
    }
  }
  if (!S.convs.length && !(S.convArchive && S.convArchive.archived_count > 0)) {
    root.append(h('p', { class: 'conv-empty', text: 'No conversations yet. Middle-click an agent, or open it and choose Message.' }));
  }
  if (pagerFocus?.project != null) {
    const kids = root.querySelector(`[data-task-project="${CSS.escape(String(pagerFocus.project))}"]`);
    const preferred = kids?.querySelectorAll('.pager-btn')[pagerFocus.direction];
    // At a page boundary use the other arrow. If only one page remains, focus its first chat.
    const target = preferred && !preferred.disabled ? preferred : kids?.querySelector('.pager-btn:enabled') || kids?.querySelector('.conv-main');
    target?.focus({ preventScroll: true });
  } else if (pagerFocus?.group) {
    const grp = root.querySelector(`.conv-group[data-group="${CSS.escape(String(pagerFocus.group))}"]`);
    focusListPager(grp, pagerFocus.dir, grp?.querySelector('.conv-main'));
  }
  if (S.unreadMenu) renderUnreadMenu();             // the open Unread quick list follows new and read messages
  renderChatTabs();
}

// --- right-click menu on Direct Message rows ----------------------------------------------

function openConvMenu(ev, c) {
  if ((isGuest() && !B.isGroup(c)) || (c.kind === 'agent_agent' && !canUseChatTabs())) return;
  closeNotifyMenu(false);
  closeTaskPriorityMenu(false);
  ev.preventDefault();
  const r = ev.currentTarget.getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || !ev.clientX;
  S.convMenu = { conv: c, page: 1, x: fromKeys ? r.left + 24 : ev.clientX, y: fromKeys ? r.top + 24 : ev.clientY };
  renderConvMenu();
  const first = $('conv-menu').querySelector('button:not([aria-disabled="true"])');
  if (first) first.focus();
}

function renderConvMenu(focusSel) {
  const m = S.convMenu;
  if (!m) return;
  const c = S.convs.find((x) => x.id === m.conv.id) || m.conv;
  m.conv = c;
  const menu = clear($('conv-menu'));
  if (isGuest()) appendChatNotificationItem(menu, c);
  if (!isGuest() && canUseChatTabs()) {
    menu.append(h('button', {
      type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'open-new-tab',
      onclick: () => { closeConvMenu(false); openConvInNewTab(c.id, { background: false }); },
    }, ctxIcon('newTab'), h('span', { class: 'ctx-label', text: 'Open in new tab' })));
  }
  if (!isGuest() && c.kind !== 'agent_agent') {
    if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
    if (c.kind === 'owner_agent') renderAgentDmSection(menu, m, c);
    else if (B.isGroup(c)) renderGroupSection(menu, c);
    const pinned = !!c.pinned;
    if (menu.lastChild && !menu.lastChild.classList.contains('ctx-sep')) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'hide', 'aria-disabled': String(pinned),
        'data-tip': pinned ? 'Pinned cannot be hidden' : null, onclick: () => hideConv(c) },
        ctxIcon('eyeOff'),
        h('span', { class: 'ctx-label', text: 'Hide conversation' }),
        pinned ? h('span', { class: 'ctx-note', text: 'Pinned cannot be hidden' }) : null));
  }
  menu.hidden = false;
  const w = menu.offsetWidth; const hgt = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(m.x, window.innerWidth - w - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(m.y, window.innerHeight - hgt - 8)) + 'px';
  if (focusSel) {
    const f = menu.querySelector(focusSel + ':not([disabled])') || menu.querySelector('[role="menuitem"]');
    if (f) f.focus();
  }
}

// Project and task rows: what the chat belongs to, and a way to the project (expand for projects).
function renderGroupSection(menu, c) {
  const projects = (S.board && S.board.projects) || [];
  const ctx = B.groupContext(c, projects);
  const p = ctx.project;
  const g = c.kind === 'project' ? convGroupsNow() : null;
  const node = g ? g.groupTree.concat(Object.values(g.pinnedTasks)).find((n) => n.conv.id === c.id && n.project && n.total) : null;
  const items = [];
  if (p && B.isGroup(c)) items.push(h('button', { type:'button', role:'menuitem', class:'ctx-item', 'data-act':'members',
    onclick:() => { closeConvMenu(false); lazyOpenMembers(c.id, document.querySelector('.conv-row[data-conv-id="' + c.id + '"] .conv-main')); } },
    ctxIcon('people'), h('span', {class:'ctx-label', text:'Members and roles…'})));
  if (node) {
    const open = projectExpanded(node);
    items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'expand',
      onclick: () => { closeConvMenu(false); toggleProject(node.project.id); focusExpand(c.id); } },
      ctxIcon('list'), h('span', { class: 'ctx-label', text: open ? 'Hide task chats' : `Show task chats (${node.total})` })));
  }
  if (p) {
    items.push(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'project',
      onclick: () => { closeConvMenu(false); openProjectTab(p); } },
      ctxIcon('project'), h('span', { class: 'ctx-label', text: 'Open in Projects' })));
  }
  if (items.length) menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': convTitle(c) }, items));
  appendChatNotificationItem(menu, c);
}

function appendChatNotificationItem(menu, c) {
  const allMsgs = !B.groupMentionsOnly(c, S.view);
  menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': 'Notifications' },
    h('div', { class: 'ctx-head', text: 'Notifications' }),
    h('button', { type: 'button', role: 'menuitemcheckbox', class: 'ctx-item ctx-toggle',
      'aria-checked': String(allMsgs), onclick: () => updateGroupSetting(c) },
      ctxIcon('bell', { active: allMsgs }), h('span', { class: 'ctx-label', text: 'All messages' }),
      h('span', { class: 'mode-toggle is-sm', 'aria-hidden': 'true' }, notificationTrack()))));
}

function renderAgentDmSection(menu, m, c) {
  const agent = convAgents(c)[0] || {};
  const all = B.teamDmsWith(S.convs, agent.id);
  const paged = B.paginate(all, m.page, B.TEAM_PAGE_SIZE);
  m.page = paged.page;
  const other = (x) => convAgents(x).find((a) => a.id !== agent.id) || convAgents(x)[0] || {};
  menu.append(h('div', { class: 'ctx-section', role: 'group', 'aria-label': `Agent DMs with ${agent.display_name || 'this agent'}` },
    h('div', { class: 'ctx-head' }, h('span', { text: 'Agent DMs' }),
      paged.pages > 1 ? pager(paged.page, paged.pages, 'Agent DM pages', (p) => {
        m.page = p; renderConvMenu(p > paged.page ? '.pager-btn:last-of-type' : '.pager-btn:first-of-type'); }) : null),
    paged.items.length ? paged.items.map((x) => h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-conv-id': x.id,
      'data-tip': x.last ? B.plainExcerpt(x.last.excerpt) : '', onclick: () => { closeConvMenu(false); openConv(x.id, { user: true }); } },
      avatar(other(x), 'xs'), h('span', { class: 'clip ctx-label', text: other(x).display_name || convTitle(x) }),
      h('span', { class: 'ctx-time tnum', text: x.last ? shortTime(x.last.created_at) : '' })))
      : h('p', { class: 'ctx-empty', text: `${agent.display_name || 'This agent'} has no DMs with other agents yet.` })));
}

function closeConvMenu(restoreFocus) {
  const menu = $('conv-menu');
  if (menu.hidden) return;
  menu.hidden = true;
  const c = S.convMenu && S.convMenu.conv;
  S.convMenu = null;
  if (restoreFocus && c) {
    const row = document.querySelector(`.conv-row[data-conv-id="${c.id}"] .conv-main`);
    if (row) row.focus();
  }
}

function hideConv(c) {
  if (c.pinned) return;                             // pinned conversations stay visible
  if (!S.view.hiddenConvIds.includes(c.id)) S.view.hiddenConvIds.push(c.id);
  saveView();
  closeConvMenu(false);
  renderConvList();
}

// Opening a hidden conversation again (agent row, drawer, quick switcher) brings its card back.
function unhideConv(id) {
  const i = S.view.hiddenConvIds.indexOf(id);
  if (i === -1) return;
  S.view.hiddenConvIds.splice(i, 1);
  saveView();
}

$('conv-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('conv-menu').querySelectorAll('button:not([disabled])'));
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); closeConvMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'Tab') closeConvMenu(false);
});
document.addEventListener('pointerdown', (ev) => { if (!ev.target.closest('#conv-menu')) closeConvMenu(false); });

// --- Unread quick list (Task #26) -----------------------------------------------------------
// Tab (not typing, no open dialog/menu) or clicking active Chats opens the unread menu under Chats.

function chatsTab() { return document.querySelector('.tab[data-tab="chats"]'); }

// Only the current Chats tab opens the list, so only it says so (aria-haspopup, aria-expanded); from another
// tab, Tab still opens the list under Chats, but the inactive tab gets neither attribute (QA, Dennis #1356).
function syncChatsTabPopup() {
  const tab = chatsTab();
  if (!tab) return;
  const on = currentTab() === 'chats';
  if (on) { tab.setAttribute('aria-haspopup', 'menu'); tab.setAttribute('aria-expanded', String(!!S.unreadMenu)); }
  else { tab.removeAttribute('aria-haspopup'); tab.removeAttribute('aria-expanded'); }
  tab.dataset.tip = on ? 'Chats. Click again, or press Tab, for unread chats' : '';
}

function unreadLead(c) {
  if (c.kind === 'project') return projectAvatar(convProject(c), 'sm');     // Task #24: a rounded square, like its row
  if (B.isGroup(c)) return groupTile(c.kind, null);
  const agents = convAgents(c);
  return avatar(agents[0] || {}, 'sm', { status: null, consul: agents.some((m) => m.role === 'consul') });
}

function openUnreadMenu(opts) {
  closeNotifyMenu(false);
  closeTaskPriorityMenu(false);
  const o = opts || {};
  cancelOutsideRefocus();
  closeConvMenu(false);
  closeMsgMenu(false);
  if (!B.unreadQuickList(S.convs, S.view).length) { closeUnreadMenu(false); showUnreadNote(); return; }
  const back = o.back && o.back !== document.body && !o.back.closest('#unread-menu') ? o.back : null;
  S.unreadMenu = { back, page: 1 };
  renderUnreadMenu({ focusFirst: true });
}

function renderUnreadMenu(opts) {
  const o = opts || {};
  const m = S.unreadMenu;
  if (!m) return;
  const menu = $('unread-menu');
  const list = B.unreadQuickList(S.convs, S.view);
  if (!list.length) { closeUnreadMenu(true); showUnreadNote(); return; }   // everything was read meanwhile
  const ae = document.activeElement;
  const keep = !o.focusFirst && !o.focusLast && ae && menu.contains(ae) ? ae.dataset.convId : null;
  if (keep) {
    const at = list.findIndex((c) => String(c.id) === String(keep));
    if (at >= 0) m.page = B.pageForIndex(at, B.LIST_PAGE_SIZE);
  }
  const paged = B.paginate(list, m.page || 1, B.LIST_PAGE_SIZE);
  m.page = paged.page;
  clear(menu);
  menu.append(h('div', { class: 'um-head' },
    h('span', { 'aria-hidden': 'true', text: 'Unread' }),
    paged.pages > 1
      ? listPagerFor(paged.page, paged.pages, list.length, B.LIST_PAGE_SIZE, 'Unread menu pages',
          (p) => { m.page = p; renderUnreadMenu({ focusFirst: true }); }, { compact: true, keepFocus: true })
      : h('span', { class: 'um-hint kbd-hint', 'aria-hidden': 'true', text: 'Enter to open, Esc to close' })));
  for (const c of paged.items) {
    const unread = B.ownerUnread(c, S.view);
    const mentions = c.unread_mention_count || 0;
    const questions = B.ownerOpenQuestions(c);
    const title = convTitle(c);
    const excerpt = convExcerpt(c);
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item um-row' + (mentions ? ' has-mention' : ''),
      'data-conv-id': c.id, 'aria-label': B.unreadRowLabel(title, unread, mentions, questions), 'data-tip': excerpt,
      onclick: () => openFromUnreadMenu(c.id) },
    h('span', { class: 'um-lead' }, unreadLead(c)),
    h('span', { class: 'um-text' }, h('span', { class: 'um-title clip', text: title }), h('span', { class: 'um-excerpt clip', text: excerpt })),
    h('span', { class: 'um-counts', 'aria-hidden': 'true' },                // the list's order: ?, unread, then "@"
      questions ? h('span', { class: 'count-badge is-needs question-badge', text: B.questionBadgeText(questions) }) : null,
      h('span', { class: 'count-badge tnum', text: unread > 99 ? '99+' : String(unread) }),
      mentions ? setMentionBadge(h('span', { class: 'count-badge mention-badge' }), mentions) : null)));
  }
  menu.hidden = false;
  syncChatsTabPopup();
  const tab = chatsTab();
  const r = tab.getBoundingClientRect();
  menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(r.bottom + 6, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  const rows = Array.from(menu.querySelectorAll('[role="menuitem"]'));
  // Opening focuses the first row; a live re-render keeps keyboard focus on the same chat (or the first row
  // when that one was read), and never takes focus from elsewhere.
  const target = o.focusFirst ? rows[0] : o.focusLast ? rows[rows.length - 1]
    : keep ? rows.find((b) => b.dataset.convId === keep) || rows[0] : null;
  if (target) target.focus({ preventScroll: true });
}

function closeUnreadMenu(restoreFocus) {
  const menu = $('unread-menu');
  const m = S.unreadMenu;
  S.unreadMenu = null;
  const tab = chatsTab();
  syncChatsTabPopup();
  if (menu.hidden) return;
  const hadFocus = menu.contains(document.activeElement);
  menu.hidden = true;
  if (!restoreFocus) return;
  const back = m && m.back && m.back.isConnected && m.back.getClientRects().length ? m.back : tab;
  if (hadFocus || document.activeElement === document.body) back.focus({ preventScroll: true });
}

function openFromUnreadMenu(id) {
  const menu = $('unread-menu');
  const inMenu = menu.contains(document.activeElement);
  closeUnreadMenu(false);
  // Focus must not stay on a hidden row: from the body, the chat's jump (#20) focuses the first unread mention.
  if (inMenu && document.activeElement && document.activeElement.blur) document.activeElement.blur();
  openConv(id, { user: true });
}

function showUnreadNote() {
  const note = $('unread-note');
  clearTimeout(S.unreadNoteTimer);
  note.classList.remove('is-shown');
  note.textContent = '';
  const r = chatsTab().getBoundingClientRect();
  note.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 200)) + 'px';
  note.style.top = (r.bottom + 6) + 'px';
  // A fresh text in the live region each time, so it is announced again.
  requestAnimationFrame(() => {
    note.textContent = 'No unread chats';
    note.classList.add('is-shown');
    S.unreadNoteTimer = setTimeout(() => {
      note.classList.remove('is-shown');
      S.unreadNoteTimer = setTimeout(() => { note.textContent = ''; }, 400);
    }, 1800);
  });
}

$('unread-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('unread-menu').querySelectorAll('[role="menuitem"]'));
  if (!items.length) return;
  const i = items.indexOf(document.activeElement);
  const m = S.unreadMenu;
  const list = B.unreadQuickList(S.convs, S.view);
  const pages = Math.max(1, Math.ceil(list.length / B.LIST_PAGE_SIZE));
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeUnreadMenu(true); }
  else if (ev.key === 'ArrowDown') {
    ev.preventDefault();
    if (i < items.length - 1 || pages <= 1 || !m) items[(i + 1) % items.length].focus();
    else { m.page = m.page >= pages ? 1 : m.page + 1; renderUnreadMenu({ focusFirst: true }); }
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault();
    if (i > 0 || pages <= 1 || !m) items[(i - 1 + items.length) % items.length].focus();
    else { m.page = m.page <= 1 ? pages : m.page - 1; renderUnreadMenu({ focusLast: true }); }
  } else if (ev.key === 'PageDown' && pages > 1 && m) {
    ev.preventDefault();
    m.page = m.page >= pages ? 1 : m.page + 1;
    renderUnreadMenu({ focusFirst: true });
  } else if (ev.key === 'PageUp' && pages > 1 && m) {
    ev.preventDefault();
    m.page = m.page <= 1 ? pages : m.page - 1;
    renderUnreadMenu({ focusFirst: true });
  } else if (ev.key === 'Home') { ev.preventDefault(); items[0].focus(); }
  else if (ev.key === 'End') { ev.preventDefault(); items[items.length - 1].focus(); }
  // Enter and Space activate the row (a button); Tab is inert here, like in the other menus.
});
// A click outside closes it (the Chats tab toggles it itself); programmatic clicks count too.
document.addEventListener('pointerdown', (ev) => {
  if (!S.unreadMenu || ev.target.closest('#unread-menu') || ev.target.closest('.tab[data-tab="chats"]')) return;
  const m = S.unreadMenu;
  const hadFocus = $('unread-menu').contains(document.activeElement);
  closeUnreadMenu(false);
  if (hadFocus) refocusAfterOutsideClick(m.back || chatsTab(), ev.pointerId);
});

// Defer outside-click refocus until pointerup/compatibility mousedown completes (canceling prior pending refocus).
function cancelOutsideRefocus() {
  if (S.unreadRefocus) S.unreadRefocus.cancel();
  S.unreadRefocus = null;
}

function refocusAfterOutsideClick(back, pointerId, isLost = (ae) => $('unread-menu').contains(ae)) {
  cancelOutsideRefocus();
  let done = false;
  let after = null;
  const heard = [];
  const listen = (type, fn) => { document.addEventListener(type, fn, true); heard.push([type, fn]); };
  const mine = (e) => pointerId == null || e.pointerId === pointerId;
  const stop = () => {
    done = true;
    heard.forEach(([type, fn]) => document.removeEventListener(type, fn, true));
    clearTimeout(after);
    if (S.unreadRefocus === entry) S.unreadRefocus = null;
  };
  const settle = () => {
    if (done) return;
    stop();
    const ae = document.activeElement;
    const lost = !ae || ae === document.body || isLost(ae);    // still on the hidden row (or plain content), or nowhere
    if (lost && back && back.isConnected && back.getClientRects().length) back.focus({ preventScroll: true });
  };
  const later = (ms) => { clearTimeout(after); after = setTimeout(settle, ms); };
  listen('click', () => later(0));                                   // after the click's own focus change
  listen('pointerup', (e) => { if (mine(e)) later(400); });          // touch: its mouse events and click follow
  listen('pointercancel', (e) => { if (mine(e)) later(0); });
  const entry = { cancel: () => { if (!done) stop(); } };
  S.unreadRefocus = entry;
}
document.addEventListener('click', (ev) => {
  if (S.unreadMenu && !ev.target.closest('#unread-menu') && !ev.target.closest('.tab[data-tab="chats"]')) closeUnreadMenu(false);
}, true);
window.addEventListener('resize', () => { if (S.unreadMenu) closeUnreadMenu(false); });
window.addEventListener('resize', () => closeConvMenu(false));
document.querySelector('.conv-list-scroll').addEventListener('scroll', () => closeConvMenu(false), { passive: true });

// Message menu keys, and the ways it closes.
$('msg-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('msg-menu').querySelectorAll('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'));
  if (ev.key === 'Escape') { ev.preventDefault(); closeMsgMenu(true); return; }
  if (!items.length) return;
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  // Tab never moves focus on this board (it is blocked before this runs), so it leaves the menu open too:
  // closing it would strand focus on a hidden item.
});
document.addEventListener('focusin', (ev) => {
  const t = ev.target;
  if (t && t.matches && t.matches('#compose-body, .comment-reply-input, .comment-draft-input')) S.lastEditable = t;
});
$('messages').addEventListener('contextmenu', (ev) => {
  const chip = ev.target && ev.target.closest ? ev.target.closest('.md-att-ref') : null;
  if (!chip) return;
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed) return;
  openAttachMenuFromChip(ev, chip);
}, true);
$('messages').addEventListener('keydown', (ev) => {
  const chip = ev.target && ev.target.closest ? ev.target.closest('.md-att-ref') : null;
  if (!chip || !(ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10'))) return;
  openAttachMenuFromChip(ev, chip);
}, true);
document.addEventListener('pointerdown', (ev) => {
  if (!ev.target.closest('#msg-menu') && !ev.target.closest('.msg-more')) closeMsgMenu(false);
});
window.addEventListener('resize', () => closeMsgMenu(false));
$('messages').addEventListener('scroll', (ev) => {
  const menu = S.msgMenu;
  const box = ev.currentTarget;
  // The browser can deliver a scroll from before this menu opened.
  if (menu && (box.scrollTop !== menu.scrollTop || box.scrollLeft !== menu.scrollLeft)) closeMsgMenu(false);
}, { passive: true });

// Touch screens have no hover: a tap on a bubble (not on a link, button or field) shows its actions,
// and a tap elsewhere hides them again.
const mqNoHover = window.matchMedia('(hover: none), (pointer: coarse)');
$('messages').addEventListener('click', (ev) => {
  if (!mqNoHover.matches) return;
  const node = ev.target.closest('.msg[data-msg-id]');
  const interactive = ev.target.closest('a, button, input, textarea, select, summary, img, [role="button"]');
  for (const open of $('messages').querySelectorAll('.msg.is-tools')) if (open !== node) open.classList.remove('is-tools');
  S.rx.tapped = node && node.classList.contains('is-tools') ? node.dataset.msgId : null;
  if (!node || interactive || !node.querySelector('.msg-tools')) return;
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed) return;
  // Kept in S.rx.tapped so a thread re-render (a new message, a refresh) leaves the actions open.
  S.rx.tapped = node.classList.toggle('is-tools') ? node.dataset.msgId : null;
});

async function togglePin(c) {
  const was = !!c.pinned;
  c.pinned = !was;                    // optimistic
  c.pinned_at = was ? null : now();
  renderConvList();
  try { await api(was ? 'DELETE' : 'POST', `/api/v1/conversations/${c.id}/pin`, was ? undefined : {}); }
  catch (e) { c.pinned = was; renderConvList(); window.alert(e.message); }
  schedule({ convs: true });
}

function threadVisible() {
  if (!S.conv || S.conv.id == null) return false;
  if (currentTab() !== 'chats') return false;
  return mqWide.matches || S.view.mobileChatView === 'thread';
}

function threadReadable() {
  if (!threadVisible() || $('main').hidden || document.visibilityState !== 'visible' || !document.hasFocus()) return false;
  if (S.unreadMenu || document.querySelector('dialog[open], #lightbox:not([hidden])')) return false;
  const box = $('messages');
  return box.clientWidth > 0 && box.clientHeight > 0;
}

// Owner input authorizes a particular transcript, so a focused device left at
// the live tail cannot acknowledge messages that arrive after the interaction.
function allowDisplayedThreadRead(through = lastMsgId()) {
  if (!isGuest() && threadReadable() && S.msgsConvId === S.conv.id && !S.win.cached && !S.win.replacing) {
    S.conv.readThrough = Math.max(S.conv.readThrough || 0, through);
  }
}

// Automatic message refreshes do not count as activity for the guest idle timeout.
let guestReadGesture = -Infinity;
for (const name of ['pointerdown', 'keydown', 'wheel', 'touchmove', 'input']) {
  document.addEventListener(name, ev => {
    if (!ev.isTrusted) return;
    if (isGuest()) {
      if (name === 'pointerdown' || name === 'keydown' || name === 'wheel') guestReadGesture = performance.now();
      return;
    }
    if (!ev.target.closest?.('#messages, #composer') || ev.ctrlKey || ev.metaKey || ev.altKey ||
        ev.key === 'Tab' || ev.key === 'Escape') return;
    allowDisplayedThreadRead();
    maybeMarkRead();
  }, { capture: true, passive: true });
}

function applyReadCursor(c, through) {
  // Keep the counts when the list already knows about a message past the cursor.
  if ((c.last?.id || 0) <= through) {
    c.unread_count = 0;
    c.unread_mention_count = 0;
    c.first_unread_mention_id = null;
  }
  c.last_read_message_id = through;
}

function maybeMarkRead() {
  if (isGuest() && performance.now() - guestReadGesture > 2000) return;
  const c = S.conv && S.conv.id != null ? S.convs.find((x) => x.id === S.conv.id) : null;
  if (!c || !threadReadable()) return;
  if (S.msgsConvId !== c.id || S.win.cached || S.win.replacing) return;
  const box = $('messages');
  // A mention jump reads through its target, even if the entire thread fits on screen.
  const limit = S.conv.mentionReadLimit;
  const last = lastMsgId();
  const allowed = isGuest() ? last : S.conv.readThrough || 0;
  const through = limit ?? Math.min(last, allowed);
  if (through > allowed) return;
  if (!through || through <= Math.max(c.last_read_message_id || 0, S.readInFlight[c.id] || 0)) return;
  if (limit == null && (S.win.hasAfter || box.scrollHeight - box.scrollTop - box.clientHeight > 48)) return;
  if (limit != null || through < last) {
    const node = msgNode(through);
    if (!node) return;
    const target = node.getBoundingClientRect(), view = box.getBoundingClientRect();
    if (target.bottom <= view.top || target.top >= view.bottom) return;
  }
  S.readInFlight[c.id] = through;
  applyReadCursor(c, through);
  renderConvList(); renderTitle(); renderAgents();
  const session = S.session;
  api('POST', `/api/v1/conversations/${c.id}/read`, { last_read_message_id: through })
    .catch(() => {
      if (S.session === session && S.readInFlight[c.id] === through) delete S.readInFlight[c.id];
    })
    .finally(() => { if (S.session === session) schedule({ convs: true }); });
}

function resumeThreadReads() {
  if (S.conv && S.conv.mentionReadLimit != null && !S.win.replacing) {
    S.conv.mentionReadLimit = null;
    maybeMarkRead();
  }
}

document.addEventListener('visibilitychange', maybeMarkRead);
window.addEventListener('focus', maybeMarkRead);

// =============================================================================
// Thread: bubbles, compact receipts, the live agent-side bubble
// =============================================================================

function draftKey() {
  if (!store || !S.conv) return null;
  if (S.conv.id != null) return store.drafts.key({ convId: S.conv.id });
  if (S.conv.kind === 'human_dm' && S.conv.pendingTo) return store.drafts.key({ humanId: S.conv.pendingTo.id });
  if (S.conv.pendingTo) return store.drafts.key({ agentId: S.conv.pendingTo.id });
  return null;
}

// The live tail of the conversation being left goes to the transcript cache, so opening it again
// paints at once and then revalidates.
function cacheTail() {
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id) return;
  noteView();
  B.lruPut(S.cache, S.conv.id, B.cacheEntry(S.msgs, S.win, S.win.view), B.CACHE.size);
}

// Where the reader is: the top visible message, its offset from the top of the thread, and whether
// they are at the bottom. Read only while the thread is on screen (a phone's list view hides it), so
// the last reading survives until the conversation is left.
function noteView() {
  const box = $('messages');
  if (!S.conv || S.msgsConvId !== S.conv.id || !box.clientHeight) return;
  const top = box.getBoundingClientRect().top;
  const node = Array.from(box.querySelectorAll('.msg[data-msg-id]'))
    .find((n) => n.dataset.msgId && n.getBoundingClientRect().bottom > top + 1);
  S.win.view = { atBottom: !S.win.hasAfter && nearBottom(box), anchorId: node ? Number(node.dataset.msgId) : null,
    offset: node ? Math.round(node.getBoundingClientRect().top - top) : 0 };
}

// Back where the reader left: the anchor message at the same offset (a warm open that was scrolled up).
function restoreAnchor(r) {
  const box = $('messages');
  const node = r && msgNode(r.id);
  if (!node || !box.clientHeight) return;
  S.win.quietUntil = Math.max(S.win.quietUntil, Date.now() + 300);     // our own scrolling: no page loads
  box.scrollTop += node.getBoundingClientRect().top - box.getBoundingClientRect().top - r.offset;
  noteView();
}

function cancelComposerFocus() {
  if (S.composeFocusTimer != null) {
    clearTimeout(S.composeFocusTimer);
    S.composeFocusTimer = null;
  }
}

function leaveConv() {
  cancelComposerFocus();
  closeRefChoiceMenu(false);
  closeTaskPriorityMenu(false);
  closeWorkPop();
  $('conv-header').querySelector('#chat-task-status')?.dispatchEvent(new Event('lyra-select-dismiss', { bubbles: true }));
  cacheTail();
  saveConvScroll();
  S.navigation++;
  S.composeMode = 'queue';                  // Jump queue and Break in are never carried over
  S.draftMode = null;
  S.staged = [];
  S.replyTo = null;
  S.msgsConvId = null;
  S.win = freshWindow(S.win.gen + 1);
  S.jump.id = null;
  S.receiptNodes.clear();
  if (commentsUI) commentsUI.resetConv();
  if (pinsUI) pinsUI.reset();
  $('compose-files').value = '';
  setComposeError('');
  $('new-pill').hidden = true;
  $('latest-pill').hidden = true;
  closeThreadSearch(false, true);
}

// opts.around: open the conversation on a window centred on that message (a jump), not the newest 25.
async function openConv(id, opts) {
  const o = opts || {};
  if (o.user && o.cardIndex == null && S.currentQuestionKey) {
    S.currentQuestionKey = null;
    if (!isGuest()) renderNeeds();
  }
  let meta = S.convs.find((c) => c.id === id);
  if (!meta) {
    const navBefore = S.navigation;
    try { meta = await fetchConvById(id, { passive: !!o.passive }); } catch (e) {
      if (e.name === 'AbortError') return;
      meta = null;
    }
    if (S.navigation !== navBefore) return;
    if (!meta && !o.restore) {
      if (typeof o.onOpenFailed === 'function') o.onOpenFailed();
      return;
    }
    if (meta) renderConvList();
  }
  const mention = o.mentionId ?? (o.user && o.around == null && meta ? meta.first_unread_mention_id : null);
  const around = o.around != null ? o.around : mention;
  if (o.user) {
    unhideConv(id);
    // A task chat comes back with its project, and its project opens to show it.
    const projects = (S.board && S.board.projects) || null;
    const parent = B.projectOfTaskConv(id, projects);
    // A pinned task chat opened from Pinned, x or the switcher leaves a hidden project hidden; opening it
    // from Projects (reveal), or an unpinned one, brings the project back and opens it to the task.
    if (parent && (o.reveal || !(meta && meta.pinned))) {
      if (parent.conversation_id != null) unhideConv(parent.conversation_id);
      if (!S.view.expandedProjectIds.includes(parent.id)) { S.view.expandedProjectIds.push(parent.id); saveView(); }
    }
  }
  if ((o.user || o.restore) && !isGuest() && meta && !meta.pinned && S.view) {
    const wantTab = B.isGroup(meta) ? 'group' : 'dm';
    if (S.view.convTab !== wantTab) {
      S.view.convTab = wantTab;
      saveView();
    }
  }
  if (o.user || o.restore) {
    const projects = S.board?.projects;
    // An agent DM or a group chat opened from elsewhere (menu, switcher, X, a task): page the list to it.
    const all = B.convGroups(S.convs, { hiddenIds: S.view.hiddenConvIds, projects, activeId: id, view: S.view });
    const pat = (all.pinnedAll || all.pinned).findIndex((c) => c.id === id || (all.pinnedTasks[c.id]?.tasksAll || []).some((t) => t.id === id));
    if (pat !== -1) S.pinnedPage = B.pageForIndex(pat, B.LIST_PAGE_SIZE);
    const dat = (all.dmAll || all.dm).findIndex((c) => c.id === id);
    if (dat !== -1) S.dmPage = B.pageForIndex(dat, B.DM_PAGE_SIZE);
    const at = all.teamAll.findIndex((c) => c.id === id);
    if (at !== -1) S.teamPage = Math.floor(at / B.TEAM_PAGE_SIZE) + 1;
    const hasChat = n => n.conv.id === id || (n.tasksAll || n.tasks).some(t => t.id === id);
    const gat = all.groupTree.findIndex(hasChat);
    const node = all.groupTree[gat] || Object.values(all.pinnedTasks).find(hasChat);
    const child = node?.tasksAll?.findIndex(t => t.id === id) ?? -1;
    if (child >= 0) S.taskPages[node.project.id] = Math.floor(child / B.TASKS_SHOWN) + 1;
    if (gat !== -1) S.groupPage = Math.floor(gat / B.GROUP_PAGE_SIZE) + 1;
  }
  const same = !!(S.conv && S.conv.id === id);
  let restore = null;
  if (!same) {
    leaveConv();
    if (!meta && !o.restore) return;
    S.conv = { id, kind: meta ? meta.kind : 'owner_agent', read_only: meta ? meta.read_only : false,
      read_only_reason: meta ? meta.read_only_reason : null,
      shared: meta ? meta.shared : [], audit_notice: meta ? meta.audit_notice : null,
      guests: meta ? (meta.guests || []) : [],
      members: meta ? meta.members : [], title: meta ? meta.title : null,
      project_id: meta ? meta.project_id : null, task_id: meta ? meta.task_id : null };
    S.msgs = [];
    const cachedPins = S.pinsCache.get(id);
    if (cachedPins) {
      S.conv.can_pin = cachedPins.canPin;
      if (pinsUI) pinsUI.setPins(cachedPins.pins, { limit: cachedPins.limit, canPin: cachedPins.canPin });
      else if (cachedPins.pins.length) ensurePins().catch(() => {});
    } else if (pinsUI) {
      pinsUI.reset();
    }
    const hit = around == null ? B.lruGet(S.cache, id) : null;   // a jump opens on its own window
    if (hit) {                                  // warm open: the cached window now, revalidated below
      S.msgs = B.reconcileReactions(hit.msgs.slice(), S.rx.shown, -Infinity, { record: false });   // newest records win
      S.msgsConvId = id;
      Object.assign(S.win, { hasBefore: hit.hasBefore, hasAfter: hit.hasAfter, total: hit.total, cached: true });
      restore = hit.atBottom ? null : { id: hit.anchorId, offset: hit.offset };
    }
    S.view.selectedConvId = id;
    S.view.pendingAgentId = null;
    S.view.pendingHumanId = null;
    if (o.user || !mqWide.matches) S.view.mobileChatView = o.restore ? S.view.mobileChatView : 'thread';
    saveView();
    restoreDraft();
  }
  // Tapping the same conversation again after going back must reopen it on phones.
  if (o.user && !mqWide.matches && S.view.mobileChatView !== 'thread') { S.view.mobileChatView = 'thread'; saveView(); }
  // Start the jump before showing the tab: a cached or previously visible tail cannot clear the mention.
  if (o.user) S.conv.mentionReadLimit = mention;
  const read = { markRead: !!o.user, propagate: !!o.propagate, onOpenFailed: o.onOpenFailed };
  const jump = around != null ? loadWindow(B.aroundQuery(around), {
    ...read, jumpTo: around, cardIndex: o.cardIndex,
    commentThreadId: o.commentThreadId, commentMessageId: o.commentMessageId,
  }) : null;
  if (o.user) setTab('chats');
  if (!o.restore) trackRecentView();
  renderTabs();
  renderConvList();
  renderThread();
  if (restore) restoreAnchor(restore);
  else if (around == null) restoreConvScroll(id);
  if (jump) {
    if (await jump && mention != null && S.conv && S.conv.id === id && threadVisible()
      && document.visibilityState === 'visible' && document.hasFocus()) {
      const node = msgNode(mention);
      if (node && (document.activeElement === document.body || document.activeElement.closest('.conv-main'))) {
        node.focus({ preventScroll: true });   // the bubble is already a programmatic focus target
      }
    }
  }
  else if (!same && S.win.cached) await reloadConv(read);   // stays put if the reader scrolled
  else if (!same) {
    const savedPos = around == null ? convScrollPos.get(id) : null;
    await loadWindow(B.latestQuery(), { ...read, toBottom: !(savedPos && !savedPos.atBottom),
      passive: o.passive, initialRead: o.initialRead });
    if (savedPos && !savedPos.atBottom && S.conv && S.conv.id === id) restoreConvScroll(id);
  }
  else if (o.user && S.win.hasAfter) await showLatest(read); // opening it again returns to the live tail
  else await reloadConv({ ...read, toBottom: true });
}

// Conversation facts from a transcript read; the list keeps the member roster.
function canPinInConv() {
  return !isGuest() && !!S.conv && S.conv.id != null && S.conv.kind !== 'agent_agent'
    && !S.conv.read_only && S.conv.can_pin !== false;
}

function applyConvPins(convId, pins, limit, canPin) {
  const list = Array.isArray(pins) ? pins : [];
  const cap = Number(limit) > 0 ? Number(limit) : (MOD.pins ? MOD.pins.CAP_LIMIT : 20);
  const allowed = typeof canPin === 'boolean'
    ? canPin
    : (!isGuest() && !!S.conv && S.conv.id === convId && S.conv.kind !== 'agent_agent' && !S.conv.read_only);
  S.pinsCache.set(convId, { pins: list, limit: cap, canPin: allowed });
  if (S.conv && S.conv.id === convId) {
    S.conv.can_pin = allowed;
    if (pinsUI) pinsUI.setPins(list, { limit: cap, canPin: allowed });
    else if (list.length) ensurePins().catch(() => {});
  }
}

async function refreshConvPins(convId) {
  if (!convId || !S.conv || S.conv.id !== convId) return;
  const seq = ++S.pinsSeq;
  const nav = S.navigation;
  try {
    const r = await api('GET', `/api/v1/conversations/${convId}/pins`);
    if (seq !== S.pinsSeq || nav !== S.navigation || !S.conv || S.conv.id !== convId) return;
    applyConvPins(convId, r.pins, r.limit, r.can_pin);
    if (S.msgsConvId === convId) renderMessages({ keep: true });
  } catch (_e) { /* reconciled on next window load */ }
}

async function setMessagePinned(convId, mid, pinning) {
  if (!convId || !mid) return;
  if (!pinsUI) await ensurePins().catch(() => {});
  const seq = ++S.pinsSeq;
  try {
    const res = pinning
      ? await api('PUT', `/api/v1/conversations/${convId}/pins/${mid}`, {})
      : await api('DELETE', `/api/v1/conversations/${convId}/pins/${mid}`);
    if (S.conv && S.conv.id === convId) {
      if (seq === S.pinsSeq) {
        applyConvPins(convId, res.pins, res.limit, true);
        if (S.msgsConvId === convId) renderMessages({ keep: true });
      }
    } else if (Array.isArray(res.pins)) {
      S.pinsCache.set(convId, { pins: res.pins, limit: res.limit || (MOD.pins ? MOD.pins.CAP_LIMIT : 20), canPin: true });
    }
    toast(pinning ? 'Message pinned.' : 'Message unpinned.');
  } catch (e) {
    if (e.name !== 'AbortError') toast(e.message || 'Could not update pin.', 'bad');
    if (S.conv && S.conv.id === convId) refreshConvPins(convId);
  }
}

function applyConvMeta(r, id) {
  const meta = S.convs.find((c) => c.id === id) || {};
  S.conv.kind = r.kind;
  S.conv.read_only = r.read_only;
  S.conv.read_only_reason = r.read_only ? (r.read_only_reason ?? meta.read_only_reason ?? null) : null;
  S.conv.shared = r.shared ?? meta.shared ?? S.conv.shared ?? [];
  S.conv.audit_notice = r.audit_notice ?? meta.audit_notice ?? S.conv.audit_notice ?? null;
  S.conv.guests = meta.guests || r.guests || S.conv.guests || [];
  S.conv.members = meta.members || S.conv.members;
  S.conv.title = r.title || meta.title || null;
  S.conv.project_id = r.project_id != null ? r.project_id : meta.project_id;
  S.conv.task_id = r.task_id != null ? r.task_id : meta.task_id;
  S.conv.can_pin = typeof r.can_pin === 'boolean' ? r.can_pin : (!isGuest() && r.kind !== 'agent_agent' && !r.read_only);
  if (Array.isArray(r.pins)) applyConvPins(id, r.pins, r.pin_limit, S.conv.can_pin);
}

function noteLoaded(list, id) {
  S.optimistic = S.optimistic.filter((o) => !list.some((m) => m.client_msg_id && m.client_msg_id === o.client_msg_id));
  for (const m of list) {
    if (m.state === 'failed' && m.recipient && m.recipient.kind === 'agent' && m.failed_at && now() - m.failed_at < FAILED_WINDOW
      && !S.failed.has(m.recipient.id)) S.failed.set(m.recipient.id, { at: m.failed_at, convId: id });
  }
}

function lastMsgId() { return S.msgs.length ? S.msgs[S.msgs.length - 1].id : 0; }

function clearSelectedThread() {
  $('conv-header').querySelector('#chat-task-status')?.dispatchEvent(new Event('lyra-select-dismiss', { bubbles: true }));
  ++S.navigation;
  S.win = freshWindow(S.win.gen + 1);
  S.composeMode = 'queue';
  S.draftMode = null;
  S.conv = S.replyTo = S.msgsConvId = null;
  S.msgs = [];
  S.staged = [];
  S.jump.id = null;
  S.receiptNodes.clear();
  S.view.selectedConvId = null;
  S.view.pendingAgentId = null;
  S.view.pendingHumanId = null;
  S.view.mobileChatView = 'list';
  saveView();
  $('compose-files').value = '';
  setComposeError('');
  $('new-pill').hidden = true;
  $('latest-pill').hidden = true;
  closeThreadSearch(false, true);
  closeMsgMenu(false);
  closeRefChoiceMenu(false);
  closeTaskPriorityMenu(false);
  closeWorkPop();
  if (pinsUI) pinsUI.reset();
  renderConvList();
  renderThread();
  renderTabs();
}

// A 404 or 403 on the transcript itself means the conversation is gone for us: close it.
function closeUnsharedChat() {
  if (!S.conv) return;
  const goneId = S.conv.id;
  S.cache.delete(goneId);
  pruneRefTipMsgConv(goneId);
  clearSelectedThread();
  seedRecentView();
  toast('This chat is no longer shared with you.');
}
function transcriptGone(e) {
  if (e.status !== 404 && e.status !== 403) return false;
  if (isGuest()) { closeUnsharedChat(); return true; }
  S.conv = null; S.view.selectedConvId = null; saveView(); renderThread();
  return true;
}

// Replace the window: the newest 25 (open, Back to latest) or 30 around one message (a jump).
// Versioned like every transcript read, and it starts a new window generation.
async function loadWindow(query, opts) {
  if (!S.conv || S.conv.id == null) return false;
  const o = opts || {};
  const navigation = S.navigation;
  const id = S.conv.id;
  const v = S.snap.msgs;
  const seq = ++v.started;
  const gen = S.win.gen + 1;
  S.win.gen = gen;                       // page loads and refreshes for the old window are dropped
  S.win.replacing = true;
  let committed = false;
  try {
    const { r, at: startedAt } = o.initialRead
      || await readMessages(`/api/v1/conversations/${id}/messages?${query}`, o.passive);
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return false;
    v.committed = seq;
    committed = true;
    applyConvMeta(r, id);
    const w = B.windowFrom(r);
    const again = S.win.reloadAfter;
    S.win = Object.assign(freshWindow(gen), { hasBefore: w.hasBefore, hasAfter: w.hasAfter, total: w.total,
      quietUntil: S.win.quietUntil });
    const typingBefore = typingStateKey();
    S.msgs = freshReactions(r.messages || [], startedAt);
    S.msgsConvId = id;
    noteLoaded(S.msgs, id);
    const focusTid = o.commentThreadId ?? r.focus_comment_thread_id;
    const focusMid = o.commentMessageId ?? r.focus_comment_message_id;
    const focusParent = focusTid != null
      ? (S.msgs || []).find((m) => (m.comment_threads || []).some((t) => t.id === focusTid))
      : null;
    const jumpTarget = focusParent ? focusParent.id : o.jumpTo;
    if (jumpTarget != null) markJump(jumpTarget, o.cardIndex);
    renderThreadHeader();
    if (typingStateKey() !== typingBefore) renderConvList();
    if (o.markRead) allowDisplayedThreadRead();
    renderMessages(jumpTarget != null ? { jumpTo: jumpTarget } : { toBottom: !!o.toBottom });
    renderComposer();
    if (focusTid != null && focusParent) {
      if (commentsUI) commentsUI.openThreadById(focusParent.id, focusTid, { focusMsgId: focusMid });
      else ensureComments().then((ui) => { if (ui && S.conv?.id === id) ui.openThreadById(focusParent.id, focusTid, { focusMsgId: focusMid }); }).catch(() => {});
    }
    if (again) reloadConv({ passive: true });               // events arrived while the window was loading
    return true;
  } catch (e) {
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return false;
    if (e.status === 404 || e.status === 403) { S.cache.delete(id); pruneRefTipMsgConv(id); }
    if (o.onOpenFailed && currentTab() === 'chats' && (mqWide.matches || S.view.mobileChatView === 'thread')) {
      clearSelectedThread();
      o.onOpenFailed(e);
      return false;
    }
    if (gen === S.win.gen) {
      S.win.loadingBefore = S.win.loadingAfter = false;
      renderHistoryEdge();
      renderLatestPill();
      if (S.msgsConvId !== id && e.status !== 404 && e.status !== 403) {   // a cold open failed: say so
        S.win.loadError = true;
        renderMessages();
      }
    }
    if (o.jumpTo != null && e.status === 404) { toast(`Message #${o.jumpTo} is no longer in this conversation.`, 'bad'); return false; }
    if (transcriptGone(e)) return false;
    if (o.propagate) throw e;
    return false;
  } finally {
    if (!committed && gen === S.win.gen && navigation === S.navigation) {
      S.win.replacing = false;
      if (S.win.reloadAfter) { S.win.reloadAfter = false; reloadConv({ passive: true }); }
    }
  }
}

function showLatest(opts) {
  return loadWindow(B.latestQuery(), { ...opts, toBottom: true });
}

function refreshAfterSend(thread, readLimit) {
  // While the send was in flight the owner may have opened another chat or the next mention.
  if (!thread || S.conv !== thread || thread.mentionReadLimit !== readLimit) return;
  thread.mentionReadLimit = null;
  return reloadConv({ toBottom: true, latest: true });
}

// Refresh after events, sends and resyncs. At the live tail it re-reads the newest loaded messages
// and anything newer, then merges, so pages the reader scrolled back through are kept. In an older
// window it refreshes exactly the loaded messages.
// opts.propagate: rethrow failures other than 404/403 (resync callers retry); others swallow them.
// opts.latest: an older window returns to the live tail first (after a send).
async function reloadConv(opts) {
  if (!S.conv || S.conv.id == null) return;
  const o = opts || {};
  if (S.win.replacing) { S.win.reloadAfter = true; return; }   // the window read in flight covers it
  if (S.msgsConvId !== S.conv.id || (o.latest && S.win.hasAfter)) {
    await showLatest(o);
    return;
  }
  const navigation = S.navigation;
  const id = S.conv.id;
  const v = S.snap.msgs;
  const seq = ++v.started;
  const gen = S.win.gen;
  const tail = !S.win.hasAfter;
  // A cached tail re-reads everything it shows (states, reactions, progress may have moved on).
  let query;
  if (!tail) {
    query = B.windowQuery(S.msgs);
  } else if (S.win.cached) {
    query = B.tailQuery(S.msgs, { keep: S.msgs.length });
  } else if (o.appendOnly && !(o.dirtyIds && o.dirtyIds.size) && lastMsgId() > 0) {
    query = 'after=' + lastMsgId() + '&limit=200';
  } else if (o.dirtyIds && o.dirtyIds.size) {
    const ids = S.msgs.map((m) => m && m.id).filter((id) => id != null);
    const minTail = ids.length > B.WINDOW.keep ? ids[ids.length - B.WINDOW.keep] : (ids[0] ?? 0);
    const older = [...o.dirtyIds].filter((id) => id < minTail && ids.includes(id));
    if (older.length) {
      const minOlder = Math.min(...older);
      const idx = ids.indexOf(minOlder);
      const anchor = idx > 0 ? ids[idx - 1] : minOlder - 1;
      query = 'after=' + anchor + '&limit=' + Math.min(500, Math.max(B.WINDOW.tail, ids.length - idx + 25));
    } else {
      query = B.tailQuery(S.msgs);
    }
  } else {
    query = B.tailQuery(S.msgs);
  }
  try {
    const { r, at: startedAt } = await readMessages(`/api/v1/conversations/${id}/messages?${query}`, o.passive);   // reads ordered (section 17.3)
    // Another conversation or window is open now, or a newer read of this transcript already committed.
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return;
    v.committed = seq;
    if (tail && r.has_more_after) {               // far more new messages than one read: start from the newest
      await showLatest(o);
      return;
    }
    applyConvMeta(r, id);
    const before = lastMsgId();
    const typingBefore = typingStateKey();
    S.msgs = B.mergeMessages(S.msgs, freshReactions(r.messages || [], startedAt));   // fresh copies win
    S.win.cached = false;                         // revalidated: read receipts may now go out
    if (typeof r.total_count === 'number') S.win.total = r.total_count;
    noteLoaded(r.messages || [], id);
    renderThreadHeader();
    if (typingStateKey() !== typingBefore) renderConvList();
    if (o.markRead) allowDisplayedThreadRead(r.messages?.at(-1)?.id || 0);
    renderMessages({ toBottom: o.toBottom, grew: lastMsgId() > before });
    renderComposer();
  } catch (e) {
    if (navigation !== S.navigation || seq <= v.committed || gen !== S.win.gen) return;
    if (e.status === 404 || e.status === 403) { S.cache.delete(id); pruneRefTipMsgConv(id); }
    if (o.onOpenFailed && currentTab() === 'chats' && (mqWide.matches || S.view.mobileChatView === 'thread')) {
      clearSelectedThread();
      o.onOpenFailed(e);
      return;
    }
    if (!transcriptGone(e) && o.propagate) throw e;
  }
}

// --- lazy history: older pages near the top, newer pages near the bottom of an older window --------

async function loadEarlier() {
  const w = S.win;
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id || !w.hasBefore || w.loadingBefore) return;
  const first = S.msgs.find((m) => m.id != null);
  if (!first) return;
  const gen = w.gen;
  const navigation = S.navigation;
  const id = S.conv.id;
  w.loadingBefore = true;
  w.error = '';
  renderHistoryEdge();
  try {
    const { r, at: startedAt } = await readMessages(`/api/v1/conversations/${id}/messages?${B.earlierQuery(first.id)}`);
    if (gen !== S.win.gen || navigation !== S.navigation) return;
    const box = $('messages');
    const beforeTop = box.scrollTop;
    const beforeHeight = box.scrollHeight;
    // Only the rows this page installs are reconciled: copies already loaded win the merge and keep theirs.
    const had = new Set(S.msgs.map((x) => x && x.id));
    S.msgs = B.mergeMessages(freshReactions((r.messages || []).filter((x) => x && !had.has(x.id)), startedAt), S.msgs);
    w.hasBefore = !!r.has_more_before;
    w.earlierLoaded = true;
    w.loadingBefore = false;
    noteLoaded(r.messages || [], id);
    renderMessages({ keepTop: { beforeTop, beforeHeight } });
    setTimeout(checkEdges, 260);                // still at the top (short page): keep filling
  } catch (e) {
    if (gen !== S.win.gen || navigation !== S.navigation) return;
    w.loadingBefore = false;
    w.error = e.name === 'AbortError' ? '' : 'Could not load earlier messages.';
    renderHistoryEdge();
  }
}

async function loadLater() {
  const w = S.win;
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id || !w.hasAfter || w.loadingAfter) return;
  const newest = lastMsgId();
  if (!newest) return;
  const gen = w.gen;
  const navigation = S.navigation;
  const id = S.conv.id;
  w.loadingAfter = true;
  renderLatestPill();
  try {
    const { r, at: startedAt } = await readMessages(`/api/v1/conversations/${id}/messages?${B.laterQuery(newest)}`);
    if (gen !== S.win.gen || navigation !== S.navigation) return;
    const had = new Set(S.msgs.map((x) => x && x.id));     // as above: only the rows this page installs
    S.msgs = B.mergeMessages(freshReactions((r.messages || []).filter((x) => x && !had.has(x.id)), startedAt), S.msgs);
    w.hasAfter = !!r.has_more_after;
    w.loadingAfter = false;
    noteLoaded(r.messages || [], id);
    renderMessages({ keep: true });             // content grows below the reader; nothing moves
    setTimeout(checkEdges, 260);
  } catch (_e) {
    if (gen === S.win.gen) { w.loadingAfter = false; renderLatestPill(); }
  }
}

// One check per frame while scrolling; each direction is single-flight (loadingBefore/After).
let edgeFrame = 0;
function scheduleEdgeCheck() {
  if (edgeFrame) return;
  edgeFrame = requestAnimationFrame(() => { edgeFrame = 0; checkEdges(); });
}

// A check that falls inside our own scrolling (quietUntil) runs again once it is over, so a reader
// who stops at the top right after a background refresh still gets the older page.
let edgeRetry = 0;
function checkEdges() {
  const box = $('messages');
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id) return;
  const wait = S.win.quietUntil - Date.now();
  if (wait > 0) {
    clearTimeout(edgeRetry);
    edgeRetry = setTimeout(checkEdges, wait + 20);
    return;
  }
  if (!box.offsetParent) return;                // hidden (another tab, or the list view on a phone)
  if (S.win.hasBefore && B.atTop(box)) loadEarlier();
  else if (S.win.hasAfter && B.atBottom(box)) loadLater();
}

// --- jumps: #id chips, reply quotes, search results ------------------------------------------

function reducedMotion() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }

function msgNode(id) {
  return $('messages').querySelector(`.msg[data-msg-id="${CSS.escape(String(id))}"]`);
}

function markJump(id, cardIndex) {
  $('messages').querySelectorAll('.is-jump-target').forEach((el) => {
    el.classList.remove('is-jump-target');
    el.style.removeProperty('--jump-delay');
  });
  S.jump.id = Number(id);
  S.jump.cardIndex = cardIndex != null ? Number(cardIndex) : null;
  S.jump.at = Date.now();
}

// The pulse survives a re-render: a rebuilt node continues the same animation (negative delay).
function applyJumpMark(node, m) {
  if (S.jump.id == null || m.id !== S.jump.id) return;
  const elapsed = Date.now() - S.jump.at;
  if (elapsed >= JUMP_MS) { S.jump.id = null; S.jump.cardIndex = null; return; }
  node.classList.add('is-jump-target');
  node.style.setProperty('--jump-delay', `-${elapsed}ms`);
  const card = S.jump.cardIndex != null
    ? node.querySelector(`.md-q[data-q-index="${CSS.escape(String(S.jump.cardIndex))}"]`)
    : null;
  if (card) {
    card.classList.add('is-jump-target');
    card.style.setProperty('--jump-delay', `-${elapsed}ms`);
  }
  setTimeout(() => {
    node.classList.remove('is-jump-target');
    node.style.removeProperty('--jump-delay');
    if (card) {
      card.classList.remove('is-jump-target');
      card.style.removeProperty('--jump-delay');
    }
  }, JUMP_MS - elapsed);
}

// Centre a loaded message in the thread (top-aligned when it is taller than the view). Our own
// scrolling never triggers history loads (quietUntil).
function scrollToTarget(el, opts) {
  const box = $('messages');
  if (!el) return false;
  const smooth = !!(opts && opts.smooth) && !reducedMotion();
  const offset = el.getBoundingClientRect().top - box.getBoundingClientRect().top;
  const top = box.scrollTop + offset - Math.max(12, (box.clientHeight - el.offsetHeight) / 2);
  S.win.quietUntil = Date.now() + (smooth ? 900 : 250);
  box.scrollTo({ top: Math.max(0, top), behavior: smooth ? 'smooth' : 'auto' });
  return true;
}

function scrollToMessage(id, opts) {
  return scrollToTarget(msgNode(id), opts);
}

function focusQuestionCard(msgId, cardIndex, opts) {
  const node = msgNode(msgId);
  if (!node) return;
  const card = cardIndex != null
    ? node.querySelector(`.md-q[data-q-index="${CSS.escape(String(cardIndex))}"]`)
    : null;
  if (card) {
    scrollToTarget(card, opts);
    card.focus({ preventScroll: true });
    return;
  }
  scrollToTarget(node, opts);
  node.focus({ preventScroll: true });
}

async function jumpToQuestion(q) {
  if (!q) return;
  const key = B.questionKey(q);
  S.needsKey = key;
  S.currentQuestionKey = key;
  if (!isGuest()) renderNeeds();
  setTab('chats');
  if (!mqWide.matches && S.view.mobileChatView !== 'thread') { S.view.mobileChatView = 'thread'; saveView(); renderTabs(); }
  await jumpToMessage(q.message_id, { convId: q.conversation_id, cardIndex: q.card_index });
}

// targetId: a message id. opts.convId: where it lives when known (search results); otherwise a
// message that is not loaded is located first (GET /messages/{id}/location).
async function jumpToMessage(targetId, opts) {
  const id = Number(targetId);
  if (!Number.isInteger(id) || id <= 0) return;
  const o = opts || {};
  closeRefChoiceMenu(false);
  const seq = ++S.jump.seq;
  const here = () => (S.conv && S.conv.id != null && S.msgsConvId === S.conv.id ? S.conv.id : null);
  const ids = () => (here() != null ? S.msgs.map((m) => m.id) : []);
  let known = o.convId != null ? Number(o.convId) : null;
  let plan = B.jumpPlan(id, ids(), here(), known);
  if (plan === 'locate') {
    try {
      known = (await api('GET', `/api/v1/messages/${id}/location`)).conversation_id;
    } catch (e) {
      if (seq === S.jump.seq && e.name !== 'AbortError') {
        toast(e.status === 403 ? `Message #${id} is in a conversation you are not part of.`
          : e.status === 404 ? `Message #${id} does not exist.` : `Could not find message #${id}.`, 'bad');
      }
      return;
    }
    if (seq !== S.jump.seq) return;
    plan = B.jumpPlan(id, ids(), here(), known);
  }
  if (plan === 'scroll') {
    markJump(id, o.cardIndex);
    const node = msgNode(id);
    if (node) applyJumpMark(node, { id });
    if (o.cardIndex != null) focusQuestionCard(id, o.cardIndex, { smooth: true });
    else scrollToMessage(id, { smooth: true });
  } else if (plan === 'around') {
    await loadWindow(B.aroundQuery(id), { jumpTo: id, cardIndex: o.cardIndex });
    if (o.cardIndex != null && seq === S.jump.seq) focusQuestionCard(id, o.cardIndex);
  } else if (known != null) {
    let hasConv = S.convs.some((c) => c.id === known);
    if (!hasConv) {
      try { hasConv = !!(await fetchConvById(known)); } catch (e) { if (e.name === 'AbortError') return; hasConv = false; }
      if (seq !== S.jump.seq) return;
    }
    if (hasConv) {
      await openConv(known, { user: true, around: id, cardIndex: o.cardIndex });
      if (o.cardIndex != null && seq === S.jump.seq) focusQuestionCard(id, o.cardIndex);
    } else {
      toast(`Message #${id} is in a conversation that is not on your list.`, 'bad');
    }
  } else {
    toast(`Message #${id} is in a conversation that is not on your list.`, 'bad');
  }
}

// Task #142: cross-conversation bare "#N" disambiguation popover when a visible Task #N also exists.
// Shares S.jump.seq with jumpToMessage so newer clicks or dismissals always cancel slower lookups.
const refChoice = { pending: false, abort: null, anchor: null, wasVisibleAtClick: false, scrollTop: 0, scrollLeft: 0, suppressAnchor: null };

function closeRefChoiceMenu(restoreFocus) {
  const menu = $('ref-choice-menu');
  const wasOpen = !!(menu && !menu.hidden);
  const wasPending = refChoice.pending;
  if (wasOpen || wasPending) S.jump.seq += 1;
  refChoice.pending = false;
  refChoice.wasVisibleAtClick = false;
  if (refChoice.abort) {
    refChoice.abort.abort();
    refChoice.abort = null;
  }
  const prior = refChoice.anchor;
  refChoice.anchor = null;
  if (menu) {
    menu.hidden = true;
    clear(menu);
  }
  if (restoreFocus && prior && prior.isConnected) prior.focus({ preventScroll: true });
}

function isAnchorVisibleInThread(anchor) {
  if (!anchor || !anchor.isConnected) return false;
  const r = anchor.getBoundingClientRect();
  if (!r.width && !r.height) return false;
  const box = $('messages');
  if (box && box.contains(anchor)) {
    const br = box.getBoundingClientRect();
    if (r.bottom <= br.top || r.top >= br.bottom || r.right <= br.left || r.left >= br.right) return false;
  }
  return r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
}

function positionRefChoiceMenu(anchor) {
  const menu = $('ref-choice-menu');
  if (!menu || menu.hidden || !anchor || !anchor.isConnected) return;
  const r = anchor.getBoundingClientRect();
  const w = menu.offsetWidth;
  const h = menu.offsetHeight;
  const left = Math.max(8, Math.min(r.left, innerWidth - w - 8));
  let top = r.bottom + 6;
  if (top + h > innerHeight - 8 && r.top - h - 6 >= 8) top = r.top - h - 6;
  top = Math.max(8, Math.min(top, innerHeight - h - 8));
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
}

function messageChoiceSubtitle(id) {
  const cached = findMessageTipNow(id);
  if (!cached || !cached.fullTip || !cached.tip) return '';
  const parts = String(cached.tip).split('\n');
  const head = (parts[0] || '').replace(/^#\d+\s*·\s*/, '').trim();
  const body = (parts.slice(1).join(' ') || '').trim();
  if (head && body) return `${head}: ${body}`;
  return body || head;
}

function openRefChoiceMenu(id, foundTask, anchor, knownConvId) {
  const menu = $('ref-choice-menu');
  if (!menu || !anchor || !anchor.isConnected) return;
  closeMsgMenu(false);
  const openSeq = ++S.jump.seq;
  clear(menu);
  refChoice.anchor = anchor;
  const taskTitle = String(foundTask.task.title || '').replace(/\s+/g, ' ').trim() || `Task #${id}`;
  const projectName = trimTipText(foundTask.project?.name, 80);
  const taskBtn = h('button', {
    type: 'button', role: 'menuitem', class: 'ref-choice-item', 'data-act': 'task',
    'data-task-id': String(id),
    onclick: () => { closeRefChoiceMenu(false); openTaskChatById(id); },
  },
    ctxIcon('task'),
    h('span', { class: 'ref-choice-body' },
      h('span', { class: 'ref-choice-title', text: `Open Task #${id}: ${taskTitle}` }),
      projectName ? h('span', { class: 'ref-choice-sub', text: `${projectName} · Left-click: chat · Middle-click: Projects` }) : null));
  taskBtn.addEventListener('mousedown', (ev) => {
    if (ev.button === 1) { ev.preventDefault(); ev.stopPropagation(); }
  });
  taskBtn.addEventListener('auxclick', (ev) => {
    if (ev.button !== 1) return;
    ev.preventDefault();
    ev.stopPropagation();
    closeRefChoiceMenu(false);
    jumpToTaskId(id);
  });

  const subText = messageChoiceSubtitle(id);
  const msgSub = h('span', { class: 'ref-choice-sub', text: subText });
  if (!subText) msgSub.hidden = true;
  const msgBtn = h('button', {
    type: 'button', role: 'menuitem', class: 'ref-choice-item', 'data-act': 'message',
    'data-msg-id': String(id),
    onclick: () => {
      closeRefChoiceMenu(false);
      jumpToMessage(id, knownConvId != null ? { convId: knownConvId } : undefined);
    },
  },
    ctxIcon('chat'),
    h('span', { class: 'ref-choice-body' },
      h('span', { class: 'ref-choice-title', text: `Jump to Message #${id}` }),
      msgSub));

  menu.append(taskBtn, msgBtn);
  menu.hidden = false;
  positionRefChoiceMenu(anchor);
  const box = $('messages');
  refChoice.scrollTop = box ? box.scrollTop : 0;
  refChoice.scrollLeft = box ? box.scrollLeft : 0;
  taskBtn.focus({ preventScroll: true });

  if (!subText && knownConvId != null && S.board && S.convs.some((c) => c.id === knownConvId)) {
    const subAbort = new AbortController();
    refChoice.abort = subAbort;
    api('GET', `/api/v1/conversations/${knownConvId}/messages?around=${id}&limit=1`, undefined, {}, { signal: subAbort.signal }).then((win) => {
      if (S.jump.seq !== openSeq || subAbort.signal.aborted || menu.hidden || !msgSub.isConnected) return;
      if (!S.convs.some((c) => c.id === knownConvId)) return;
      const msg = (win?.messages || []).find((m) => m.id === id);
      if (!msg) return;
      setMsgTipCache(id, formatMessageTip(msg, knownConvId));
      const updated = messageChoiceSubtitle(id);
      if (!updated) return;
      msgSub.textContent = updated;
      msgSub.hidden = false;
      positionRefChoiceMenu(anchor);
    }).catch(() => {}).finally(() => {
      if (refChoice.abort === subAbort) refChoice.abort = null;
    });
  }
}

async function handleMessageRefClick(targetId, ev) {
  const id = Number(targetId);
  if (!Number.isInteger(id) || id <= 0) return;
  const anchor = ev && ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : null;
  if (anchor && refChoice.suppressAnchor === anchor) {
    refChoice.suppressAnchor = null;
    return;
  }
  refChoice.suppressAnchor = null;
  closeRefChoiceMenu(false);
  const currentConvId = S.conv && S.conv.id != null ? S.conv.id : null;

  // 1. Already in the current conversation: jump immediately.
  if (currentConvId != null && S.msgsConvId === currentConvId && S.msgs.some((m) => m.id === id)) {
    jumpToMessage(id);
    return;
  }
  // 2. No visible Task #N (including guests without task access): jump immediately.
  const foundTask = findTaskWithProject(id);
  if (!foundTask) {
    jumpToMessage(id);
    return;
  }
  // 3. Locate message #N authoritatively using the shared S.jump.seq cancellation sequence.
  const seq = ++S.jump.seq;
  const navigation = S.navigation;
  const hostRow = anchor && anchor.closest ? anchor.closest('.msg[data-msg-id]') : null;
  const hostMsgId = hostRow ? hostRow.dataset.msgId : null;
  const chipIdx = hostRow && anchor
    ? Array.from(hostRow.querySelectorAll(`.md-msg-ref[data-msg-id="${id}"]`)).indexOf(anchor)
    : -1;
  const box = $('messages');
  refChoice.scrollTop = box ? box.scrollTop : 0;
  refChoice.scrollLeft = box ? box.scrollLeft : 0;
  const wasVisibleAtClick = isAnchorVisibleInThread(anchor);
  const abort = new AbortController();
  refChoice.pending = true;
  refChoice.anchor = anchor;
  refChoice.wasVisibleAtClick = wasVisibleAtClick;
  refChoice.abort = abort;
  let locatedConvId = null;
  try {
    const loc = await api('GET', `/api/v1/messages/${id}/location`, undefined, {}, { signal: abort.signal });
    if (seq !== S.jump.seq || navigation !== S.navigation || abort.signal.aborted) return;
    locatedConvId = loc && loc.conversation_id != null ? Number(loc.conversation_id) : null;
  } catch (e) {
    if (seq !== S.jump.seq || navigation !== S.navigation || abort.signal.aborted || (e && e.name === 'AbortError')) return;
    toast(e.status === 403 ? `Message #${id} is in a conversation you are not part of.`
      : e.status === 404 ? `Message #${id} does not exist.` : `Could not find message #${id}.`, 'bad');
    return;
  } finally {
    if (refChoice.abort === abort) {
      refChoice.pending = false;
      refChoice.abort = null;
    }
  }
  if (locatedConvId == null) {
    toast(`Could not find message #${id}.`, 'bad');
    return;
  }
  if (locatedConvId === currentConvId) {
    jumpToMessage(id, { convId: locatedConvId });
    return;
  }
  const freshTask = findTaskWithProject(id);
  if (!freshTask) {
    jumpToMessage(id, { convId: locatedConvId });
    return;
  }
  let targetAnchor = anchor;
  if (!targetAnchor || !targetAnchor.isConnected) {
    targetAnchor = null;
    if (hostMsgId != null) {
      const row = document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(hostMsgId)}"]`);
      const chips = row ? Array.from(row.querySelectorAll(`.md-msg-ref[data-msg-id="${id}"]`)) : [];
      targetAnchor = (chipIdx >= 0 && chips[chipIdx]) || chips[0] || null;
    }
  }
  if (!targetAnchor || !targetAnchor.isConnected) return;
  if (wasVisibleAtClick && !isAnchorVisibleInThread(targetAnchor)) return;
  openRefChoiceMenu(id, freshTask, targetAnchor, locatedConvId);
}

$('ref-choice-menu').addEventListener('keydown', (ev) => {
  const menu = $('ref-choice-menu');
  if (!menu || menu.hidden) return;
  const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
  if (!items.length) return;
  if (ev.key === 'Escape') {
    ev.preventDefault();
    ev.stopPropagation();
    closeRefChoiceMenu(true);
  } else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    ev.preventDefault();
    ev.stopPropagation();
    const cur = items.indexOf(document.activeElement);
    const step = ev.key === 'ArrowDown' ? 1 : -1;
    const next = cur < 0 ? 0 : (cur + step + items.length) % items.length;
    items[next].focus({ preventScroll: true });
  } else if (ev.key === 'Home' || ev.key === 'End') {
    ev.preventDefault();
    ev.stopPropagation();
    (ev.key === 'Home' ? items[0] : items[items.length - 1]).focus({ preventScroll: true });
  } else if (ev.key === 'Tab') {
    closeRefChoiceMenu(false);
  }
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && refChoice.pending) {
    ev.preventDefault();
    closeRefChoiceMenu(false);
  }
});
document.addEventListener('pointerdown', (ev) => {
  const menu = $('ref-choice-menu');
  const open = !!(menu && !menu.hidden);
  if (!open && !refChoice.pending) return;
  if (open && menu.contains(ev.target)) return;
  const clickedAnchor = open && refChoice.anchor && refChoice.anchor.contains(ev.target) ? refChoice.anchor : null;
  closeRefChoiceMenu(false);
  refChoice.suppressAnchor = clickedAnchor;
  if (clickedAnchor) setTimeout(() => { if (refChoice.suppressAnchor === clickedAnchor) refChoice.suppressAnchor = null; }, 400);
});
window.addEventListener('resize', () => {
  const menu = $('ref-choice-menu');
  if ((menu && !menu.hidden) || refChoice.pending) closeRefChoiceMenu(false);
});
$('messages').addEventListener('scroll', () => {
  const menu = $('ref-choice-menu');
  const box = $('messages');
  if (!box) return;
  if (menu && !menu.hidden && (box.scrollTop !== refChoice.scrollTop || box.scrollLeft !== refChoice.scrollLeft)) {
    closeRefChoiceMenu(false);
    return;
  }
  if (refChoice.pending && refChoice.wasVisibleAtClick && refChoice.anchor && refChoice.anchor.isConnected && !isAnchorVisibleInThread(refChoice.anchor)) {
    closeRefChoiceMenu(false);
  }
});

function openWith(agent, opts) {
  if (isGuest()) return;
  const c = convWithAgent(agent.id);
  if (c) {
    if (!(opts && opts.restore)) unhideConv(c.id);   // middle-click or "Message" restores a hidden card
    openConv(c.id, { user: !(opts && opts.restore) });
    return;
  }
  const focusComposer = !(opts && opts.focusComposer === false) && !jumplistRestoring
    && (!(opts && opts.restore) || currentTab() === 'chats');
  leaveConv();
  const focusNav = S.navigation;
  S.conv = { id: null, kind: 'owner_agent', pendingTo: agent, members: [] };
  S.msgs = [];
  S.view.selectedConvId = null;
  S.view.pendingAgentId = agent.id;
  S.view.pendingHumanId = null;
  S.view.mobileChatView = 'thread';
  saveView();
  if (!(opts && opts.restore)) { setTab('chats'); trackRecentView(); }
  restoreDraft();
  renderTabs();
  renderConvList();
  renderThread();
  if (focusComposer) {
    cancelComposerFocus();
    S.composeFocusTimer = setTimeout(() => {
      S.composeFocusTimer = null;
      if (S.navigation !== focusNav || jumplistRestoring) return;
      if ($('main').hidden || currentTab() !== 'chats' || (!mqWide.matches && S.view.mobileChatView !== 'thread')) return;
      if (!S.conv || !S.conv.pendingTo || S.conv.kind === 'human_dm' || S.conv.pendingTo.id !== agent.id) return;
      if ($('composer').hidden || hasFloatingOverlayOpen()) return;
      $('compose-body').focus();
    }, 0);
  }
}

function openWithHuman(person, opts) {
  if (!person || person.id == null || person.id === viewer().id) return;
  if (!(opts && opts.restore) && !canMessagePerson(person)) {
    const known = personById(person.id);
    if (!known && !convWithHuman(person.id)) return;
  }
  const c = convWithHuman(person.id);
  if (c) {
    if (!(opts && opts.restore)) unhideConv(c.id);
    openConv(c.id, { user: !(opts && opts.restore) });
    return;
  }
  const focusComposer = !(opts && opts.focusComposer === false) && !jumplistRestoring
    && (!(opts && opts.restore) || currentTab() === 'chats');
  leaveConv();
  const focusNav = S.navigation;
  const full = personById(person.id) || person;
  S.conv = { id: null, kind: 'human_dm', pendingTo: full, members: [full],
    shared: full.shared || [],
    audit_notice: false };
  S.msgs = [];
  S.view.selectedConvId = null;
  S.view.pendingAgentId = null;
  S.view.pendingHumanId = full.id;
  S.view.mobileChatView = 'thread';
  saveView();
  if (!(opts && opts.restore)) { setTab('chats'); trackRecentView(); }
  restoreDraft();
  renderTabs();
  renderConvList();
  renderThread();
  if (focusComposer) {
    cancelComposerFocus();
    S.composeFocusTimer = setTimeout(() => {
      S.composeFocusTimer = null;
      if (S.navigation !== focusNav || jumplistRestoring) return;
      if ($('main').hidden || currentTab() !== 'chats' || (!mqWide.matches && S.view.mobileChatView !== 'thread')) return;
      if (!S.conv || S.conv.kind !== 'human_dm' || !S.conv.pendingTo || S.conv.pendingTo.id !== full.id) return;
      if ($('composer').hidden || hasFloatingOverlayOpen()) return;
      $('compose-body').focus();
    }, 0);
  }
}

function recipientAgent() {
  if (!S.conv || !S.board) return null;
  if (S.conv.kind === 'human_dm') return null;
  if (S.conv.pendingTo) return agentById(S.conv.pendingTo.id) || S.conv.pendingTo;
  if (B.isGroup(S.conv)) return null;                   // groups route by @mention or to the leader
  const m = (S.conv.members || []).find((x) => x.kind === 'agent');
  return m ? agentById(m.id) : null;
}

function inGroup() { return !!(S.conv && S.conv.id != null && B.isGroup(S.conv)); }

// The open group chat: admitted agent members (board data where known), its project or task,
// and the leader that receives messages without an @mention.
function groupInfo() {
  const conv = S.conv;
  const ctx = B.groupContext(conv, (S.board && S.board.projects) || []);
  const members = convAgents(conv).map((m) => Object.assign({}, m, agentById(m.id) || {}, { kind: 'agent' }))
    .filter((m) => !m.status || m.status === 'admitted');
  const leaderId = conv.default_lead?.id ?? ctx.leaderId;
  return { members, project: ctx.project, task: ctx.task, leaderId,
    leader: members.find((m) => m.id === leaderId) || null };
}

function memberHandles() {
  const handles = (S.conv?.members || []).filter(m => m.kind === 'owner' || (m.kind === 'agent' && m.handle))
    .map(m => m.kind === 'owner' ? 'owner' : m.handle.toLowerCase());
  for (const g of (S.conv?.guests || [])) {
    if (g && g.handle && !handles.includes(g.handle.toLowerCase())) handles.push(g.handle.toLowerCase());
  }
  return handles;
}

function goBackToList() {
  if (pinsUI) pinsUI.closePopover(false);
  closeWorkPop();
  S.view.mobileChatView = 'list';
  saveView();
  renderTabs();
  trackRecentView();
}

// The composer first: its height (draft, reply bar, mode toggle) decides where the bottom of the
// messages is, so a thread painted at once (from the cache) lands at its end.
function renderThread() {
  renderThreadHeader();
  renderComposer();
  renderMessages({ toBottom: true });
}

// The thread header's one extra control: Search chat (also F). Kept out of the way on the right.
function searchToggle() {
  if (!S.conv || S.conv.id == null) return null;
  return h('button', { type: 'button', class: 'icon-btn conv-search-btn', 'aria-label': 'Search chat', 'data-tip': 'Search chat (F)',
    'aria-controls': 'thread-search', 'aria-expanded': String(S.ts.open), 'aria-keyshortcuts': 'F',
    onclick: () => (S.ts.open ? closeThreadSearch(true) : openThreadSearch()) }, icon('search', 17));
}

function closeTaskPriorityMenu(restoreFocus) {
  const menu = $('task-prio-menu');
  const m = S.taskPrioMenu;
  S.taskPrioMenu = null;
  if (m && m.anchor) m.anchor.setAttribute('aria-expanded', 'false');
  if (menu && !menu.hidden) {
    menu.hidden = true;
    clear(menu);
  }
  if (restoreFocus && m && m.anchor && m.anchor.isConnected) {
    m.anchor.focus({ preventScroll: true });
  }
}

function openTaskPriorityMenu(task, anchor) {
  if (isGuest() || !task || !anchor || !anchor.getBoundingClientRect) return;
  closeNotifyMenu(false); closeConvMenu(false); closeMsgMenu(false);
  closeUnreadMenu(false); closeAgentMenu(false); closeHostMenu(false); closeRefChoiceMenu(false);
  const menu = $('task-prio-menu');
  if (!menu) return;
  clear(menu);
  const current = task.priority ?? 1;
  S.taskPrioMenu = { taskId: task.id, anchor };
  anchor.setAttribute('aria-expanded', 'true');
  for (const [val, label] of PRIORITIES.slice().reverse()) {
    const selected = current === val;
    menu.append(h('button', { type: 'button', role: 'menuitemradio', class: `ctx-item prio-item p${val}`,
      'data-priority': String(val), 'aria-checked': String(selected),
      onclick: () => setTaskPriority(task.id, val) },
      h('span', { class: `prio-swatch p${val}`, 'aria-hidden': 'true' }),
      h('span', { class: 'ctx-label', text: label }),
      h('span', { class: 'prio-check', 'aria-hidden': 'true', text: selected ? '✓' : '' })));
  }
  menu.hidden = false;
  const r = anchor.getBoundingClientRect();
  const w = menu.offsetWidth;
  const hgt = menu.offsetHeight;
  const left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8));
  let top = r.bottom + 6;
  if (top + hgt > window.innerHeight - 8 && r.top - hgt - 6 >= 8) top = r.top - hgt - 6;
  top = Math.max(8, Math.min(top, window.innerHeight - hgt - 8));
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
  const focusTarget = menu.querySelector('[aria-checked="true"]') || menu.querySelector('[role="menuitemradio"]');
  if (focusTarget) focusTarget.focus({ preventScroll: true });
}

async function setTaskPriority(taskId, priority) {
  closeTaskPriorityMenu(true);
  const found = findTaskWithProject(taskId);
  const current = found?.task?.priority ?? 1;
  if (priority === current) return;
  try {
    const res = await api('PATCH', '/api/v1/tasks/' + taskId, { priority });
    const live = findTaskWithProject(taskId)?.task;
    if (live) live.priority = res?.task?.priority ?? priority;
    renderThreadHeader();
    renderConvList();
    if (currentTab() === 'projects') renderProjects(true);
    schedule({ board: true });
  } catch (e) {
    toast(e.message, 'bad');
  }
}

$('task-prio-menu').addEventListener('keydown', (ev) => {
  const items = Array.from($('task-prio-menu').querySelectorAll('button:not([disabled])'));
  if (!items.length) return;
  const i = items.indexOf(document.activeElement);
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeTaskPriorityMenu(true); }
  else if (ev.key === 'ArrowDown') { ev.preventDefault(); items[(i + 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
  else if (ev.key === 'Home') { ev.preventDefault(); items[0].focus(); }
  else if (ev.key === 'End') { ev.preventDefault(); items[items.length - 1].focus(); }
  else if (ev.key === 'Tab') closeTaskPriorityMenu(false);
});
document.addEventListener('pointerdown', (ev) => {
  if (S.taskPrioMenu && !ev.target.closest('#task-prio-menu, .task-badge-btn')) closeTaskPriorityMenu(false);
});
window.addEventListener('resize', () => closeTaskPriorityMenu(false));

function renderThreadHeader() {
  const focusedGroup = document.activeElement?.closest('#conv-header [aria-controls="members-drawer"]')?.dataset.convId;
  const focusedWork = document.activeElement?.closest('#conv-header [aria-controls="work-drawer"]')?.dataset.agentId;
  const head = $('conv-header');
  const group = B.isGroup(S.conv) ? groupInfo() : null;
  if (!group || head.querySelector('.gs-btn')?.dataset.convId !== String(S.conv.id)) clear(head);
  head.className = group ? 'conv-header is-group' : 'conv-header';
  renderTaskStrip(group?.task);
  const back = h('button', { type: 'button', class: 'conv-back quiet', 'aria-label': 'Back to conversations',
    onclick: goBackToList }, icon('back', 18), h('span', { class: 'sr-only', text: 'Conversations' }));
  if (!S.conv) {
    head.append(h('span', { class: 'muted', text: 'Select a conversation.' }));
    return;
  }
  if (!group) head.append(back);
  if (S.conv.kind === 'agent_agent') {
    const agents = convAgents(S.conv);
    head.append(MOD.av ? avatarStack(agents, 'sm') : null,
      h('div', { class: 'conv-who' },
        h('div', { class: 'who-name' }, h('span', { text: agents.map((a) => a.display_name).join(' and ') })),
        h('div', { class: 'who-sub', text: 'DM between agents, read only' })), searchToggle());
    return;
  }
  if (S.conv.kind === 'human_dm') {
    const peer = convHumanPeer(S.conv);
    if (!peer) { head.append(h('span', { class: 'muted conv-who', text: 'Direct message' }), searchToggle()); return; }
    const subParts = [peer.handle ? '@' + peer.handle : null, humanSharedText(S.conv, peer)].filter(Boolean);
    head.append(avatar(peer, 'md', { status: null }),
      h('div', { class: 'conv-who' },
        h('div', { class: 'who-name' }, h('span', { text: peer.display_name }), humanRolePill(peer)),
        h('div', { class: 'who-sub', text: subParts.join(' · ') })),
      searchToggle());
    return;
  }
  if (group) {
    const g = group;
    const kind = S.conv.kind;
    // Guest rosters already contain only admitted people and omit their status.
    const roster = (S.conv.members || []).filter(person => person.status == null || person.status === 'admitted');
    const n = roster.length;
    const pmId = g.leaderId ?? g.project?.pm?.id;
    const pm = roster.find(person => person.id === pmId);
    const manager = pm ? `managed by ${pm.display_name}` : 'no manager';
    const members = `${n} ${n === 1 ? 'member' : 'members'}`;
    const project = S.conv.project_id == null ? '' : `Project #${S.conv.project_id}`;
    const subtitles = {
      desktop: kind === 'project' ? [project, manager, members].filter(Boolean).join(', ') : '',
      phone: kind === 'project' ? [project, members].filter(Boolean).join(', ') + ' ›' : `${members} ›`,
    };
    const title = h('span', { class: 'who-name' }, h('span', { text: convTitle(S.conv) }),
      h('span', { class: 'tag-group is-' + kind, text: groupKindLabel(kind) }),
      isGuest() && g.task ? h('span', { class: 'pill ' + taskStatusCls(g.task.status), text: stateLabel(TASK_STATES, g.task.status) }) : null);
    let face;
    if (kind === 'project') {
      face = projectAvatar(g.project || convProject(S.conv), 'md');
    } else if (g.task) {
      const projPart = g.project ? `Project #${g.project.id} (${g.project.name})` : project;
      const prioLabel = stateLabel(PRIORITIES, g.task.priority ?? 1);
      const statusLabel = stateLabel(TASK_STATES, g.task.status);
      const tip = [`Task #${g.task.id}` + (projPart ? ` · ${projPart}` : ''),
        `Status: ${statusLabel} · Priority: ${prioLabel}`,
        !isGuest() ? 'Click to change priority' : null].filter(Boolean).join('\n');
      const badge = taskBadge(g.task, { size: 'lg' });
      face = isGuest()
        ? h('span', { class: 'task-badge-static', 'data-tip': tip, 'data-tip-full': '' }, badge)
        : h('button', { type: 'button', class: 'task-badge-btn', 'data-task-id': g.task.id,
            'aria-haspopup': 'menu', 'aria-controls': 'task-prio-menu',
            'aria-expanded': String(S.taskPrioMenu?.taskId === g.task.id),
            'aria-label': `Task #${g.task.id}, ${statusLabel}, ${prioLabel} priority. Change priority`,
            'data-tip': tip, 'data-tip-full': '',
            onclick: (ev) => {
              ev.stopPropagation();
              if (S.taskPrioMenu?.taskId === g.task.id) closeTaskPriorityMenu(true);
              else openTaskPriorityMenu(g.task, ev.currentTarget);
            } }, badge);
    } else {
      face = groupTile(kind);
    }
    if (typeof drawerTriggers === 'function' && typeof reconcileMemberNodes === 'function') {
      const triggers = drawerTriggers(S.conv, g, face, title, subtitles, n);
      reconcileMemberNodes(head, [back, ...triggers.title, ...(!mqPhone.matches ? [chatSettings(S.conv, g, head.querySelector('.hdr-ctl'))] : []),
        triggers.pill, searchToggle()]);
    } else {
      const triggers = fallbackDrawerTriggers(S.conv, g, face, title, subtitles, n);
      head.replaceChildren(back, ...triggers.title, ...(!mqPhone.matches ? [chatSettings(S.conv, g, head.querySelector('.hdr-ctl'))] : []),
        triggers.pill, searchToggle());
      ensureMembers().catch(() => {});
    }
    if (focusedGroup === String(S.conv.id)) {
      const visible = [...head.querySelectorAll('[aria-controls="members-drawer"]')].find(el=>el.getClientRects().length);
      if (visible && visible !== document.activeElement) visible.focus({preventScroll:true});
    }
    return;
  }
  const a = recipientAgent();
  if (!a) { head.append(h('span', { class: 'muted conv-who', text: 'Conversation' }), searchToggle()); return; }
  if (a.role === 'consul') head.classList.add('is-consul');
  const p = a.presence || {};
  const workBtn = workInspectorTrigger(a);
  head.append(avatar(a, 'md', { status: presenceDot(a) }),
    h('div', { class: 'conv-who' },
      h('div', { class: 'who-name' }, h('span', { text: a.display_name }),
        a.hold ? h('span', { class: 'pill hold', text: 'held' }) : null,
        statusPill(a)),
      h('div', { class: 'who-sub', text: [`@${a.handle}`, p.provider ? providerName(p.provider) : null,
        a.status === 'admitted' && onDemand(p) ? 'on-demand: messages wait until invoked in client'
          : p.effective_status === 'detached' ? 'detached: messages wait until a consumer attaches'
          : p.online ? modeListLabel(p.modes)
            : 'offline: messages wait until it reconnects'].filter(Boolean).join(', ') })),
    ...(workBtn ? [workBtn] : []), searchToggle());
  if (workBtn && focusedWork === String(a.id) && workBtn !== document.activeElement) {
    workBtn.focus({ preventScroll: true });
  }
}

function nearBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight <= 48; }

function receiptHandlers(m) {
  if (m.local === 'send_failed') return { onRetrySend: retrySend, onDiscard: discardSend };
  return { onCancel: cancelMessage, onRetryDelivery: retryDelivery, onDetails: showDetails };
}

function isMine(m) { return !!m?.sender && m.sender.id === viewer().id; }

// --- question cards (```lyra-questions) ------------------------------------------------

// The server applies the same permission when a structured answer is sent.
function questionPermissionNote(spec, allowed) {
  const policy = spec.can_answer;
  if (policy === 'owner') return isGuest() ? 'The owner answers this card.' : '';
  if (policy === 'guests') return isGuest() ? '' : 'Guests can answer this card too.';
  if (isGuest() && allowed) return 'You can answer this card.';
  const people = [viewer(), ...(S.conv?.members || []), ...S.msgs.map(m => m.sender).filter(Boolean)];
  const names = policy.map(handle => people.find(p => p.handle?.toLowerCase() === handle)?.display_name || handle);
  const listed = new Intl.ListFormat('en', {type: isGuest() ? 'disjunction' : 'conjunction'}).format(names);
  return isGuest() ? listed + ' answers this card.' : listed + ' can answer this card too.';
}

function answeredLabel(author) {
  if (author.kind === 'owner' || author.id === ownerId()) return isGuest() ? 'Answered by the owner' : 'Answered';
  if (author.id === viewer().id) return 'Answered by you';
  return 'Answered by ' + (author.display_name || author.handle);
}

function showWithdrawnCard(mid, index) {
  const msg = S.msgs.find(item => item.id === mid);
  if (!msg || msg.question_states?.[index] === 'withdrawn') return;
  msg.question_states = { ...msg.question_states, [index]: 'withdrawn' };
  S.qcards.delete(`${mid}:${index}`);
  renderMessages({});
}

function reopenQuestionCard(mid, index) {
  const key = `${mid}:${index}`;
  const msg = S.msgs.find(item => item.id === mid);
  const hasReply = !!(msg?.question_replies && Object.prototype.hasOwnProperty.call(msg.question_replies, index));
  const wasClosed = !!msg && (msg.question_states?.[index] !== 'open' || hasReply);
  const hadSubmitted = S.qcards.get(key)?.state === 'submitted';
  if (!wasClosed && !hadSubmitted) return;
  S.qcards.delete(key);
  if (!msg) return;
  msg.question_states = { ...msg.question_states, [index]: 'open' };
  if (hasReply) {
    const nextReplies = { ...msg.question_replies };
    delete nextReplies[index];
    msg.question_replies = nextReplies;
  }
  renderMessages({});
}

async function withdrawCard(mid, index) {
  const draft = S.qcards.get(`${mid}:${index}`);
  if (draft) draft.busy = 'withdraw';
  try {
    await api('POST', `/api/v1/questions/${mid}/${index}/withdraw`, {});
  } catch (error) {
    if (draft) draft.busy = false;
    if (error.status === 409 && S.msgs.some(msg => msg.id === mid)) invalidate({ conv: true });
    throw error;
  }
  showWithdrawnCard(mid, index);
  try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
  invalidate({ convs: true });
}

function questionsFor(m) {
  if (!MOD.md || m.id == null || m.local) return null;
  return (spec, index) => {
    if (m.sender?.kind !== 'agent') return { state: 'readonly' };
    const state = m.question_states?.[index];
    if (state === 'withdrawn' || state === 'superseded' || state === 'replied') return { state, inert: true };
    const matched = B.firstQuestionReply(m, S.msgs, ownerId(), spec, MOD.md.readQuestionReply, index,
      S.board?.settings?.question_legacy_cutoff_id);
    if (matched?.shown.state === 'replied') return { state: 'replied', inert: true };
    if (matched) return matched.shown.state === 'deferred'
      ? { state: 'deferred', deferNote: matched.shown.note, inert: true }
      : { state: 'answered', shown: matched.shown.shown, stateLabel: answeredLabel(matched.reply.sender) };
    const allowed = B.canAnswerQuestions(spec, viewer(), ownerId());
    const note = questionPermissionNote(spec, allowed);
    if (!allowed) return { state: 'readonly', inert: true, note };
    const onWithdraw = state === 'open' && viewer().kind === 'owner' ? () => withdrawCard(m.id, index) : null;
    const key = `${m.id}:${index}`;
    let q = S.qcards.get(key);
    if (q && q.state === 'submitted' && q.replyId != null &&
        S.msgs.some(item => item.id === q.replyId && item.state === 'cancelled')) {
      S.qcards.delete(key);
      q = null;
    }
    if (q && q.state === 'submitted') return { state: 'submitted', answers: q.answers, shown: q.shown };
    // Replies may be offscreen. Only enable historical cards in the viewer's current open list.
    if (!S.conv || S.conv.read_only || S.conv.kind === 'agent_agent' ||
        (S.win.hasAfter && !S.questionKeys?.has(B.questionKey({ message_id: m.id, card_index: index })))) {
      return { state: 'readonly', note };
    }
    if (!q) {
      q = { state: 'active', answers: MOD.md.initialAnswers(spec), busy: false, error: '', shown: null, clientMsgId: null };
      S.qcards.set(key, q);
    }
    return { state: 'active', note, onWithdraw, answers: q.answers, busy: q.busy, error: q.error, draft: q.draft,
      onChange: () => { q.error = ''; },
      onDraft: (draft) => { q.draft = draft; q.error = ''; },
      onDefer: (summary) => sendQuestionReply(m, spec, q, summary, 'defer', index),
      onSubmit: (answers, summary) => sendQuestionReply(m, spec, q, summary, 'answer') };
  };
}

// Answers go back as a reply to the question message, so reply_to marks the card answered after a
// reload. In a group chat the reply @mentions the asking agent: replies route by mention there.
async function sendQuestionReply(m, spec, q, summary, action, index) {
  if (q.busy) return;
  allowDisplayedThreadRead();
  const thread = S.conv, readLimit = thread?.mentionReadLimit;
  const historyGen = S.win.hasAfter ? S.win.gen : null;
  const group = B.isGroup(S.conv);
  const asker = m.sender && m.sender.kind === 'agent' && m.sender.handle ? m.sender.handle : null;
  const body = (group || action === 'defer') && asker ? `@${asker} ${summary}` : summary;
  const agent = group ? null : recipientAgent();
  const modes = (agent && agent.presence && agent.presence.modes) || ['queue'];
  if (!q.clientMsgId || q.lastBody !== body) q.clientMsgId = clientId();
  q.lastBody = body;
  q.busy = action;
  q.error = '';
  let sent;
  try {
    sent = await api('POST', `/api/v1/messages/${m.id}/reply`, { body, mode: modes.includes('queue') ? 'queue' : modes[0],
      client_msg_id: q.clientMsgId, client_sent_at: now() });
  } catch (e) {
    q.busy = false;
    q.error = `Not sent: ${e.status ? e.message : 'network error'}. ${action === 'defer' ? 'Your note is kept.' : 'Your answers are kept.'}`;
    renderMessages({});
    throw e;
  }
  q.replyId = sent?.message?.id ?? null;
  q.clientMsgId = null;
  try {
    if (action === 'answer') {
      q.state = 'submitted';
      q.shown = {};
      spec.questions.forEach((x) => { q.shown[x.id] = MOD.md.answerText(x, q.answers[x.id]); });
    }
    try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
    try { if (await loadConvs()) renderConvList(); } catch (_e) { schedule({ convs: true }); }
    if (historyGen == null) await refreshAfterSend(thread, readLimit);
    else if (S.conv === thread && S.win.gen === historyGen) await reloadConv();
  } finally {
    q.busy = false;
    if (action === 'defer' && S.conv === thread && S.questionKeys?.has(B.questionKey({message_id: m.id, card_index: index}))) {
      q.error = 'Note sent. The card is still open; check that its title identifies only one card.';
      renderMessages({});
    }
  }
}

// --- group chats: per-recipient delivery ---------------------------------------------------

function makeDlvPillNode(b) {
  return h('span', { class: 'dlv' + (b.cls ? ' is-' + b.cls : ''), role: 'listitem',
    'data-tip': b.title, 'data-state': b.state, 'data-handle': b.handle },
  h('span', { class: 'dlv-dot', 'aria-hidden': 'true' }),
  b.handle ? h('span', { class: 'dlv-who', text: '@' + b.handle }) : null,
  h('span', { class: 'dlv-state', text: b.label }));
}

function deliveryRow(m) {
  return h('span', { class: 'dlv-row', role: 'list', 'aria-label': 'Delivery to each agent' },
    B.deliveryBadges(m.deliveries).map(makeDlvPillNode));
}

function singleDeliveryPill(m) {
  const rec = m && m.recipient;
  const badge = B.deliveryBadges([{
    recipient_id: rec && rec.id != null ? rec.id : '',
    handle: (rec && rec.handle) || '',
    display_name: (rec && (rec.display_name || rec.handle)) || 'agent',
    state: m.state,
    state_reason: m.state_reason,
    attempts: m.attempts || 0,
  }])[0];
  return h('span', { class: 'dlv-row', role: 'list', 'aria-label': 'Delivery status' }, makeDlvPillNode(badge));
}

function appendHookWarning(row, m) {
  if (!B.canManageHooks(S.me?.role) || !m.hook_warnings?.length) return;
  row.append(h('details', { class: 'hook-warning' }, h('summary', {}, 'Hook warning'),
    m.hook_warnings.map(w => h('div', {}, h('strong', {}, w.rule_name), ' · ', w.hint))));
}

function renderCommentDeliveries(cm) {
  if (!cm) return null;
  const row = h('div', { class: 'comment-msg-status' });
  appendHookWarning(row, cm);
  const active = !!(cm.progress && cm.progress.phase && cm.progress.phase !== 'done');
  if (active) {
    const isWarn = cm.progress.phase === 'input_required';
    const phaseLabel = isWarn ? 'needs input' : cm.progress.phase;
    const activeRecipient = (cm.recipient && cm.recipient.handle)
      || ((cm.deliveries || []).length === 1 && cm.deliveries[0].handle) || '';
    row.append(h('span', { class: 'dlv-row', role: 'list', 'aria-label': 'Active progress' },
      makeDlvPillNode({
        handle: activeRecipient,
        state: cm.progress.phase,
        label: phaseLabel,
        cls: isWarn ? 'warn' : 'info',
        title: cm.progress.summary || phaseLabel,
      })));
  }
  const hasDelivs = Array.isArray(cm.deliveries) && cm.deliveries.length > 0;
  if (hasDelivs) {
    if (cm.deliveries.some((d) => d.state !== 'delivered')) {
      row.append(deliveryRow(cm));
    }
  } else if (cm.state && cm.state !== 'delivered') {
    row.append(singleDeliveryPill(cm));
  }
  if (!row.firstChild) return null;
  const mine = cm.sender && Number(cm.sender.id) === Number(viewer().id);
  const hasUnconfirmed = hasDelivs ? cm.deliveries.some((d) => d.state === 'unconfirmed') : cm.state === 'unconfirmed';
  const hasWaiting = hasDelivs ? cm.deliveries.some((d) => d.state === 'waiting') : cm.state === 'waiting';
  if (S.role === 'owner' && hasUnconfirmed) {
    row.append(h('button', { type: 'button', class: 'quiet', onclick: () => retryDelivery(cm) }, 'Retry'));
  }
  if ((mine || S.role === 'owner') && hasWaiting) {
    row.append(h('button', { type: 'button', class: 'quiet', onclick: () => cancelMessage(cm) }, 'Cancel'));
  }
  return row;
}

function localState(m) {
  if (m.local === 'sending') return h('span', { class: 'msg-state', text: 'Sending…' });
  return h('span', { class: 'msg-state failed' }, `Not sent: ${m.local_error || 'error'} `,
    h('button', { type: 'button', class: 'quiet', onclick: () => retrySend(m) }, 'Retry'),
    h('button', { type: 'button', class: 'quiet', onclick: () => discardSend(m) }, 'Discard'));
}

function questionDraftPrefix() {
  return 'lyra.card:' + viewer().id + ':';
}

function clearQuestionDrafts() {
  try {
    const prefix = questionDraftPrefix();
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(prefix)) sessionStorage.removeItem(key);
  } catch (_) {}
}

function draftCardConfig(message, spec, index, config) {
  const key = message.id + ':' + index;
  const storedKey = questionDraftPrefix() + key;
  const card = S.qcards.get(key);
  if (!card || config.state !== 'active') {
    if (config.state !== 'readonly') {
      try { sessionStorage.removeItem(storedKey); } catch (_) {}
    }
    return config;
  }
  if (!card.draftLoaded) {
    card.draftLoaded = true;
    try {
      const stored = JSON.parse(sessionStorage.getItem(storedKey) || 'null');
      for (const question of spec.questions) {
        const entry = stored?.answers?.[question.id];
        if (!entry || typeof entry.text !== 'string' || typeof entry.other !== 'string' || !Array.isArray(entry.picks)) continue;
        const answer = card.answers[question.id];
        answer.text = entry.text.slice(0, 500);
        answer.other = MOD.md.limitOtherAnswer(entry.other);
        answer.otherOn = !!entry.otherOn;
        answer.picks = entry.picks.flatMap(pick => {
          // Older tabs saved only the first 120 UTF-16 units of each option.
          if (stored.version == null && typeof pick === 'string' && pick.length === 120) {
            const matches = question.options.filter(option => option.startsWith(pick));
            return matches.length === 1 ? matches : [];
          }
          return question.options.includes(pick) ? [pick] : [];
        });
      }
      if (typeof stored?.draft === 'string') card.draft = config.draft = stored.draft.slice(0, 500);
    } catch (_) {}
  }
  for (const name of ['onChange', 'onDraft']) {
    const change = config[name];
    if (change) config[name] = (...args) => {
      change(...args);
      try { sessionStorage.setItem(storedKey, JSON.stringify({ version: 2, answers: card.answers, draft: card.draft })); } catch (_) {}
    };
  }
  return config;
}

function messageNode(m, ctx, questions) {
  const mine = isMine(m);
  const team = S.conv.kind === 'agent_agent';
  const group = B.isGroup(S.conv);
  const humanSender = !mine && !m.local && m.sender && (m.sender.kind === 'owner' || m.sender.kind === 'guest');
  const canDmSender = humanSender && canMessagePerson(m.sender);
  const canMentionSender = humanSender && group && !S.conv.read_only && m.sender.handle
    && groupHumans(S.conv).some((p) => p.id === m.sender.id);
  const interactiveSender = canDmSender || canMentionSender;
  const senderLabel = mine ? 'You' : m.sender.display_name;
  const pinInfo = (!m.local && m.id != null) ? pinnedInfoFor(m.id) : null;
  const pinnedBy = pinInfo && pinInfo.pinned_by ? (pinInfo.pinned_by.display_name || pinInfo.pinned_by.handle || 'Unknown') : '';
  const steerQueued = m.mode === 'steer' && (m.steer_interrupted === false || m.steer_status === 'fallback_queued');
  const head = h('div', { class: 'msg-head' },
    interactiveSender
      ? h('button', { type: 'button', class: 'msg-sender-btn', 'aria-haspopup': 'menu',
          'aria-label': `${senderLabel} actions`,
          onclick: (ev) => openMsgMenu(ev, m) }, h('strong', { text: senderLabel }))
      : h('strong', { text: senderLabel }),
    m.sender.kind === 'guest' ? h('span', { class: 'pill', text: 'Guest' }) : null,
    team ? h('span', { text: `to ${m.recipient.display_name}` }) : null,
    h('time', { datetime: new Date((m.created_at || now()) * 1000).toISOString(), 'data-tip': fullTime(m.created_at),
      text: shortTime(m.created_at) }),
    pinInfo ? h('span', { class: 'msg-pin-badge', role: 'img', 'aria-label': `Pinned by ${pinnedBy}`,
      'data-tip': `Pinned by ${pinnedBy}` }, icon('pin', 12)) : null,
    !isGuest() && m.mode === 'steer'
      ? h('span', { class: steerQueued ? 'pill info' : 'pill warn',
          'data-tip': steerQueued
            ? 'Queued next (did not interrupt active turn)'
            : 'Break in (interrupts active turn)',
          text: steerQueued ? 'Queued next' : 'Break in' })
      : !isGuest() && m.mode === 'jump' ? h('span', { class: 'pill info', text: 'Jump queue' }) : null,
    !isGuest() && m.retry ? h('span', { class: 'pill', text: 'retried' }) : null);
  const quoted = m.reply_to ? `${m.reply_to.sender_name}: ${B.plainExcerpt(m.reply_to.excerpt)}` : '';
  const mentions = group ? (m.mentions || B.extractMentions(m.body)) : [];
  const bubble = h('div', { class: 'bubble' }, head,
    m.reply_to ? h('button', { type: 'button', class: 'quote', 'data-reply-to': m.reply_to.id,
      'data-tip': 'Jump to the message this replies to', 'aria-label': `Jump to the replied message. ${quoted}`,
      onclick: () => jumpToMessage(m.reply_to.id) }, h('span', { class: 'quote-text', text: quoted })) : null,
    m.body ? h('div', { class: 'msg-body' }, renderBody(m.body, {
      mentions: mentions.length ? memberHandles().filter(handle => mentions.includes(handle)) : null,
      questions, renderHash: (value, index) => hashChips.chip(m.id, index, value),
      onJumpMessage: (id, ev) => handleMessageRefClick(id, ev), onJumpTask: openTaskChatById,
      onMiddleJumpTask: jumpToTaskId, taskTip: taskChipInfo,
      canJumpProject, onJumpProject: openProjectById, onMiddleJumpProject: openProjectChatById,
      projectTip: projectChipInfo,
      canJumpMemory: S.role === 'owner' ? safeCanJumpMemory : null, onJumpMemory: safeJumpToMemory,
      onOpenAttachment: openAttachmentCitation, attachmentInfo: resolveAttachmentMeta })) : null,
    h('div', { class: 'file-list' }, (m.attachments || []).filter(isFileAttachment).map((f) => fileChip(f))),
    h('div', { class: 'image-strip' }, (m.attachments || []).filter((a) => !isFileAttachment(a)).map(postedThumb)));
  const foot = h('div', { class: 'msg-foot' });
  appendHookWarning(foot, m);
  if (group) {
    if (m.local) foot.append(localState(m));
    else if (!isGuest() && (m.deliveries || []).length) {
      foot.append(deliveryRow(m));
      if (mine) {
        if (m.deliveries.some((d) => d.state === 'unconfirmed')) {
          foot.append(h('button', { type: 'button', class: 'quiet', onclick: () => retryDelivery(m) }, 'Retry'));
        }
        if (m.deliveries.some((d) => d.state === 'waiting')) {
          foot.append(h('button', { type: 'button', class: 'quiet', onclick: () => cancelMessage(m) }, 'Cancel'));
        }
      }
    } else if (mine && !isGuest()) foot.append(h('span', { class: 'msg-state', 'data-tip': 'No @mention and no leader: no agent was notified',
      text: 'Posted, no agent notified' }));
  } else if (mine && m.recipient && m.recipient.kind === 'agent' && MOD.life) {
    const handlers = receiptHandlers(m);
    const rc = MOD.life.renderReceipt(m, { replied: MOD.life.replied(m, ctx.msgs), isMcp: ctx.isMcp }, handlers);
    if (m.id != null) S.receiptNodes.set(m.id, { el: rc, handlers });
    foot.append(rc);
  } else if (team && m.state && m.state !== 'delivered') {
    foot.append(singleDeliveryPill(m));
  } else if (S.conv.kind === 'human_dm' && m.local) {
    foot.append(localState(m));
  }
  if (canReply(m)) {
    foot.append(h('button', { type: 'button', class: 'quiet', onclick: () => startReply(m) }, 'Reply'));
  }
  const rx = reactionRow(m);
  if (rx) bubble.append(rx);
  if (m.id && !m.local) foot.append(favorites.foot(m.id));
  bubble.append(foot);
  const tools = msgTools(m);
  if (tools) bubble.append(tools);
  const tapped = tools && m.id != null && S.rx.tapped === String(m.id);
  const node = h('div', { class: 'msg' + (mine ? ' mine' : '') + (m.local ? ' local' : '') + (tapped ? ' is-tools' : ''),
    'data-msg-id': m.id || '',
    // A row is focusable by script only (the board never moves focus on Tab): see onMsgKey.
    tabindex: m.id != null && !m.local ? '-1' : null,
    oncontextmenu: (ev) => onMsgContextMenu(ev, m),
    onkeydown: (ev) => onMsgKey(ev, m) });
  if (!mine) {
    const av = avatar(m.sender, 'sm');
    node.append(interactiveSender
      ? h('button', { type: 'button', class: 'msg-avatar-btn', 'aria-haspopup': 'menu',
          'aria-label': `${m.sender.display_name} actions`,
          onclick: (ev) => openMsgMenu(ev, m) }, av)
      : av);
  }
  node.append(bubble);
  if (!m.local && m.id != null) {
    if (commentsUI) commentsUI.syncMessageEl(node, m);
    else if (m.comment_threads && m.comment_threads.length) ensureComments().catch(() => {});
  }
  applyJumpMark(node, m);
  return node;
}

function canReply(m) {
  return !isMine(m) && !!S.conv && !S.conv.read_only && S.conv.kind !== 'agent_agent' && m.id != null && !m.local;
}

function startReply(m) {
  S.replyTo = m; saveDraft(); renderComposer();
  $('compose-body').focus();
}

// --- Stage 5E: reactions -------------------------------------------------------------------
// Only reactions that exist are drawn (no empty emoji bar). The viewer's own toggles show at once (the
// wishes in S.rx.writes over m.reactions). Writes are serialized per (message, emoji) and coalesced to
// the latest wish; a write's answer is never committed as such: once a key settles, one authoritative
// re-read of that message (the same one an SSE "reaction" event triggers) replaces m.reactions in the
// open thread and in the transcript cache, so a late answer can never undo newer state.

function viewer() {
  const me = S.me || {};
  const profile = isGuest() ? S.board?.viewer : S.board?.owner;
  return { id: me.principal_id ?? profile?.id, role: S.role, kind: isGuest() ? 'guest' : 'owner',
    handle: me.handle || profile?.handle || me.username,
    display_name: profile?.display_name || me.display_name || me.username, avatar: profile?.avatar };
}

function resolveCommentSender(sender) {
  if (!sender || sender.id == null) return sender || null;
  const id = Number(sender.id);
  if (!Number.isFinite(id)) return sender;
  const me = viewer();
  const fromMsgs = (S.msgs || []).find((m) => m && m.sender && Number(m.sender.id) === id)?.sender || null;
  const fromGuests = (S.conv?.guests || []).find((p) => p && Number(p.id) === id) || null;
  const fromMembers = (S.conv?.members || []).find((p) => p && Number(p.id) === id) || null;
  const fromPeople = (S.people || []).find((p) => p && Number(p.id) === id) || null;
  const fromGuestFaces = (S.board?.guest_faces || []).find((p) => p && Number(p.id) === id) || null;
  const fromOwner = S.board?.owner && Number(S.board.owner.id) === id ? S.board.owner : null;
  const fromAgent = agentById(id) || null;
  const fromMe = me && me.id != null && Number(me.id) === id ? me : null;
  const merged = Object.assign({}, sender);
  for (const src of [fromMsgs, fromGuests, fromMembers, fromPeople, fromGuestFaces, fromOwner, fromAgent, fromMe]) {
    if (!src) continue;
    for (const [k, v] of Object.entries(src)) {
      if (v !== undefined) merged[k] = v;
    }
  }
  return merged;
}

function commentSenderSignature(resolved) {
  if (!resolved) return null;
  return [
    resolved.id,
    resolved.display_name || '',
    resolved.handle || '',
    resolved.kind || '',
    resolved.role || '',
    resolved.status || '',
    resolved.avatar || null,
    S.board?.role_badges || null,
    readsOwnOnly(resolved),
  ];
}

function wishes(mid) {
  const per = S.rx.writes.get(mid);
  if (!per || !per.size) return null;
  const out = new Map();
  per.forEach((w, emoji) => out.set(emoji, w.desired));
  return out;
}

function shownReactions(m) {
  return B.overlayReactions(m.reactions, m.id != null ? wishes(m.id) : null, viewer());
}

function reactionRow(m) {
  if (!MOD.rx) return null;
  return MOD.rx.row(shownReactions(m), { viewerId: viewer().id, canReact: B.canReact(S.conv, m),
    onToggle: (emoji) => toggleReaction(m, emoji) });
}

// Hover (and focus) actions: the quick thumbs up and the message menu. Absent where reacting is refused.
function msgTools(m) {
  if (!MOD.rx) return null;
  const tools = MOD.rx.tools({ canReact: B.canReact(S.conv, m), menu: !!B.messageRef(m), emoji: B.QUICK_EMOJI,
    mine: B.hasReacted(shownReactions(m), viewer().id, B.QUICK_EMOJI),
    onQuick: () => toggleReaction(m, B.QUICK_EMOJI), onMore: (ev) => openMsgMenu(ev, m), moreIcon: icon('more', 16) });
  if (tools && m.id && !m.local) tools.insertBefore(favorites.button('message', m.id, 'message'), tools.querySelector('.msg-more'));
  return tools;
}

function currentMsg(id) { return S.msgs.find((x) => x && x.id === id) || null; }

function toggleReaction(m0, emoji) {
  if (!S.conv || !B.canReact(S.conv, m0)) return;
  const convId = S.conv.id;
  const mid = m0.id;
  const m = currentMsg(mid) || m0;
  const desired = !B.hasReacted(shownReactions(m), viewer().id, emoji);
  let per = S.rx.writes.get(mid);
  if (!per) { per = new Map(); S.rx.writes.set(mid, per); }
  const step = B.rxWant(per.get(emoji), desired);
  per.set(emoji, Object.assign(step.entry, { settled: false }));
  paintReactions(mid);
  if (step.send !== null) runReactionWrite(convId, mid, emoji, step.send);
}

// One PUT or DELETE; then either the follow-up the user asked for meanwhile, or settle and re-read.
async function runReactionWrite(convId, mid, emoji, add) {
  let failed = null;
  try { await api(add ? 'PUT' : 'DELETE', B.reactionPath(mid, emoji)); } catch (e) { failed = e; }
  const per = S.rx.writes.get(mid);
  const w = per && per.get(emoji);
  if (!w) return;                                        // signed out meanwhile
  const next = B.rxDone(w);
  Object.assign(w, next.entry);
  if (next.send !== null) { runReactionWrite(convId, mid, emoji, next.send); return; }
  if (failed) {
    per.delete(emoji);                                   // back to what the server last said
    if (!per.size) S.rx.writes.delete(mid);
    paintReactions(mid);
    if (failed.name !== 'AbortError') toast(`Reaction not saved: ${failed.status ? failed.message : 'network error'}`, 'bad');
  } else {
    w.settled = true;                                    // shown until the re-read below confirms it
  }
  probeReactions(convId, mid);
}

// An authoritative list for one message (from a re-read that started at `at`), written to the open
// thread (if it shows it) and to the cache; settled wishes are now part of it and stop overlaying.
function commitReactions(convId, mid, reactions, at) {
  // A transcript or reconnect read of this message that started later has landed: this one is stale.
  if (B.staleRead(S.rx.shown, mid, at)) return false;
  B.pruneShown(S.rx.shown, S.rx.inflight, performance.now(), S.rx.keepMs);
  S.rx.shown.set(mid, { at, reactions: reactions.slice() });
  const per = S.rx.writes.get(mid);
  if (per) {
    per.forEach((w, emoji) => { if (w.settled) per.delete(emoji); });
    if (!per.size) S.rx.writes.delete(mid);
  }
  if (S.conv && S.conv.id === convId && S.msgsConvId === convId) S.msgs = B.patchReactions(S.msgs, mid, reactions);
  paintReactions(mid);
  const entry = S.cache.get(convId);                     // get, not lruGet: an update is not a visit
  if (entry) entry.msgs = B.patchReactions(entry.msgs, mid, reactions);
  return true;
}

// The rows a transcript read installs (never rows it did not return): each keeps a newer shown list,
// or becomes the newest record, so an older read still out (from before a reconnect, a held page)
// can no longer commit over it.
function freshReactions(rows, startedAt) {
  B.pruneShown(S.rx.shown, S.rx.inflight, performance.now(), S.rx.keepMs);
  return B.reconcileReactions(rows, S.rx.shown, startedAt);
}

// A messages read that may install reactions. Its start stays in S.rx.inflight until just after the
// caller's own synchronous commit (a timer runs after the await's continuation), so no ordering record
// it is compared against can be pruned while it is out.
async function readMessages(path, passive = false) {
  const at = performance.now();
  const fl = S.rx.inflight;
  fl.set(at, (fl.get(at) || 0) + 1);
  const end = () => setTimeout(() => { const n = (fl.get(at) || 1) - 1; if (n > 0) fl.set(at, n); else fl.delete(at); }, 0);
  try {
    const r = await api('GET', passiveRead(path, passive));
    end();
    return { r, at };
  } catch (e) { end(); throw e; }
}

// Re-read a reaction for a visible or cached message, or one that may be in the incoming window.
// Its newer read takes precedence over a window snapshot already in flight.
function onReactionEvent(d) {
  const cid = d.conversation_id;
  const mid = d.message_id;
  if (cid == null || mid == null) return;
  const open = S.conv?.id === cid && (S.win.replacing || (S.msgsConvId === cid && !!currentMsg(mid)));
  const entry = S.cache.get(cid);
  const cached = !!(entry && entry.msgs.some((x) => x && x.id === mid));
  if (open || cached) probeReactions(cid, mid);
}

async function probeReactions(cid, mid) {
  const seq = (S.rx.probe.get(mid) || 0) + 1;
  S.rx.probe.set(mid, seq);
  try {
    const { r, at } = await readMessages(`/api/v1/conversations/${cid}/messages?${B.reactionProbeQuery(mid)}`);
    if (S.rx.probe.get(mid) !== seq) return;             // a newer re-read of this message owns it
    const m = (r.messages || []).find((x) => x && x.id === mid);
    if (m && !commitReactions(cid, mid, m.reactions || [], at)) {
      // Stale: what is shown came from a newer read. Settled wishes are part of that read too.
      const per = S.rx.writes.get(mid);
      if (per) { per.forEach((w, emoji) => { if (w.settled) per.delete(emoji); }); if (!per.size) S.rx.writes.delete(mid); }
      paintReactions(mid);
    }
  } catch (_e) {
    if (S.rx.probe.get(mid) !== seq) return;
    // No confirmation: stop overlaying settled wishes (the next event or revalidation re-reads it).
    const per = S.rx.writes.get(mid);
    if (per) { per.forEach((w, emoji) => { if (w.settled) per.delete(emoji); }); if (!per.size) S.rx.writes.delete(mid); }
    paintReactions(mid);
  }
}

// Redraw one message's pills and quick button in place: no full re-render, focus and scroll kept.
function paintReactions(mid) {
  const m = currentMsg(mid);
  const node = m && MOD.rx && document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(String(mid))}"]`);
  if (!node) return;
  const box = $('messages');
  const stick = B.atBottom(box, 4);
  MOD.rx.paint(node.querySelector(':scope > .bubble'), reactionRow(m), msgTools(m));
  if (stick) box.scrollTop = box.scrollHeight;
}

// --- keyboard route through the thread (no Tab, section 8) ------------------------------------
// From the start of the composer, Up enters the staged attachments, then the newest message.
// Up and Down (Home, End) move between messages;
// Enter, Space, Shift+F10 or the ContextMenu key open the message menu; Right steps into the message's
// controls (pills, Reply, quick actions), Left steps back; Escape goes from a control to its message
// and from a message to the composer.

function threadRows() {
  return Array.from($('messages').querySelectorAll('.msg[data-msg-id]:not(.live)')).filter((r) => r.dataset.msgId);
}

function rowControls(row) {
  return Array.from(row.querySelectorAll(':scope > .bubble button, :scope > .bubble a[href]'))
    .filter((el) => !el.disabled && !el.closest('.md-q') && el.getClientRects().length > 0);
}

function focusRow(row) {
  if (!row) return;
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: 'nearest' });
  if (S.conv?.mentionReadLimit != null && Number(row.dataset.msgId) > S.conv.mentionReadLimit) resumeThreadReads();
}

function focusComposer() {
  if (!$('composer').hidden) $('compose-body').focus();
}

function enterThread(ev) {
  const newest = threadRows().at(-1);
  if (newest) { ev.preventDefault(); focusRow(newest); }
  else if (!$('pinned-bar').hidden && $('pinned-bar').querySelector('.pinned-bar-jump')) {
    ev.preventDefault(); $('pinned-bar').querySelector('.pinned-bar-jump').focus();
  }
  else if ($('task-strip').getClientRects().length) { ev.preventDefault(); $('task-strip').focus(); }
  else if ($('conv-header').querySelector('#chat-notify-toggle')) { ev.preventDefault(); $('conv-header').querySelector('#chat-notify-toggle').focus(); }
}

function onMsgKey(ev, m) {
  const row = ev.currentTarget;
  if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) { onMsgContextMenu(ev, m); return; }
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
  if (ev.target === row) {
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      if (B.messageRef(m)) openMsgMenu(ev, m);         // every stored message has a menu (at least its ID)
      return;
    }
    if (ev.key === 'ArrowRight') {
      const c = rowControls(row);
      if (c.length) { ev.preventDefault(); c[0].focus(); }
      return;
    }
    const rows = threadRows();
    if (ev.key === 'ArrowUp' && row === rows[0]) {
      const pinJump = !$('pinned-bar').hidden ? $('pinned-bar').querySelector('.pinned-bar-jump') : null;
      const above = pinJump || ($('task-strip').getClientRects().length ? $('task-strip') : $('conv-header').querySelector('#chat-notify-toggle'));
      if (above) { ev.preventDefault(); above.focus(); return; }
    }
    const to = B.rowStep(rows.length, rows.indexOf(row), ev.key);
    if (to === null) return;
    ev.preventDefault();
    if (to === 'composer') focusComposer(); else focusRow(rows[to]);
    return;
  }
  const ctl = ev.target.closest('button, a[href]');
  if (!ctl || ctl.closest('.md-q')) return;           // question cards keep their own keys
  const c = rowControls(row);
  const to = B.controlStep(c.length, c.indexOf(ctl), ev.key);
  if (to === null) return;
  ev.preventDefault();
  if (to === 'row') focusRow(row); else c[to].focus();
}

// A thread re-render keeps the keyboard where it was: the same message, pill or quick action.
// Any control is found again by what it is: a pill by its emoji, a quick action by its act, anything
// else (Reply, a receipt, a quote, an #id chip) by its class and label, then by its place in the row.
function rowFocusMark(box) {
  const ae = document.activeElement;
  const row = ae && box.contains(ae) ? ae.closest('.msg[data-msg-id]') : null;
  if (!row || !row.dataset.msgId || ae.closest('.md-q')) return null;
  if (ae === row) return { mid: row.dataset.msgId };
  return { mid: row.dataset.msgId, hashKey: ae.dataset.hashKey, emoji: ae.dataset.emoji || null, act: ae.dataset.act || null,
    cls: ae.className, label: ae.textContent, index: rowControls(row).indexOf(ae) };
}

function rowFocusRestore(box, mark) {
  if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
  const row = box.querySelector(`.msg[data-msg-id="${CSS.escape(mark.mid)}"]`);
  if (!row) return;
  let el = null;
  if (mark.hashKey) el = row.querySelector(`.md-hash[data-hash-key="${CSS.escape(mark.hashKey)}"]`);
  else if (mark.emoji) el = row.querySelector(`.rx-pill[data-emoji="${CSS.escape(mark.emoji)}"]`);
  else if (mark.act) el = row.querySelector(`.msg-tools [data-act="${CSS.escape(mark.act)}"]`);
  else if (mark.cls !== undefined) {
    const c = rowControls(row);
    el = c.find((x) => x.className === mark.cls && x.textContent === mark.label)
      || (mark.index >= 0 && c[mark.index] && c[mark.index].className === mark.cls ? c[mark.index] : null);
  }
  (el || row).focus({ preventScroll: true });
}

// --- message menu: right-click, the keyboard menu keys, or the "..." hover action ----------------

function onMsgContextMenu(ev, m) {
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed) {
    const selCtx = MOD.comments ? MOD.comments.resolveSelectionContext(sel, $('messages'), m.id) : null;
    if (selCtx) {
      openMsgSelectionMenu(ev, m, selCtx);
    }
    // Multi-message selections, comment stacks, or links outside single-bubble text keep the browser's own menu.
    return;
  }
  if (ev.type === 'contextmenu' && (ev.target.closest && ev.target.closest('a, img, .md-att-ref'))) return;
  if (!B.messageRef(m)) return;                        // a message still sending has no menu yet
  openMsgMenu(ev, m);
}

function openMsgSelectionMenu(ev, m, selCtx) {
  ev.preventDefault();
  ev.stopPropagation();
  closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
  const menu = clear($('msg-menu'));
  const cur = currentMsg(m.id) || m;
  menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-selection',
    onclick: () => { closeMsgMenu(false); copyText(selCtx.quoteText); } },
    ctxIcon('copy'), h('span', { class: 'ctx-label', text: 'Copy' })));
  if (S.conv && !S.conv.read_only && S.conv.kind !== 'agent_agent' && commentsUI) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'comment-selection',
      onclick: () => { closeMsgMenu(false); commentsUI.openCreate(selCtx); } },
      ctxIcon('comment'), h('span', { class: 'ctx-label', text: 'Comment\u2026' })));
  }
  const fromKeys = ev.type === 'keydown' || !ev.clientX;
  const r = (selCtx.range && typeof selCtx.range.getBoundingClientRect === 'function'
    ? selCtx.range.getBoundingClientRect() : null);
  const rowRect = (ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : selCtx.msgEl).getBoundingClientRect();
  menu.hidden = false;
  const x = fromKeys ? (r && r.width ? r.left : rowRect.left + 24) : ev.clientX;
  const y = fromKeys ? (r && r.height ? r.bottom + 4 : rowRect.top + 24) : ev.clientY;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  menu.querySelector('[role="menuitem"]').focus();
  const box = $('messages');
  const fromRow = document.activeElement && document.activeElement.matches && document.activeElement.matches('.msg[data-msg-id]');
  S.msgMenu = { id: cur.id, fromRow, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
}

function openMsgMenu(ev, m) {
  ev.preventDefault();
  ev.stopPropagation();
  closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
  if (pinsUI) pinsUI.closePopover(false);
  const anchor = ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target;
  const r = anchor.getBoundingClientRect();
  const fromKeys = ev.type === 'keydown' || ev.type === 'click' || !ev.clientX;
  const menu = clear($('msg-menu'));
  const cur = currentMsg(m.id) || m;
  if (B.canReact(S.conv, cur)) {
    const mine = B.hasReacted(shownReactions(cur), viewer().id, B.QUICK_EMOJI);
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'react',
      onclick: () => { closeMsgMenu(true); toggleReaction(cur, B.QUICK_EMOJI); } },
    ctxIcon('react', { active: mine }),
    h('span', { class: 'ctx-label', text: mine ? `Remove your ${B.QUICK_EMOJI}` : `React with ${B.QUICK_EMOJI}` })));
  }
  if (canReply(cur)) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'reply',
      onclick: () => { closeMsgMenu(false); startReply(cur); } },
    ctxIcon('reply'), h('span', { class: 'ctx-label', text: 'Reply' })));
  }
  if (cur.id && !cur.local) {
    const starred = favorites.has('message', cur.id);
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'favorite',
      onclick: () => { closeMsgMenu(true); favorites.toggle('message', cur.id); } },
    ctxIcon('star', { filled: starred, active: starred }),
    h('span', { class: 'ctx-label', text: starred ? 'Unstar message' : 'Star message' })));
    if (canPinInConv() && cur.state !== 'cancelled') {
      const cached = S.pinsCache.get(S.conv.id);
      const pinned = pinsUI ? pinsUI.isPinned(cur.id) : !!pinnedInfoFor(cur.id);
      const pinCount = pinsUI ? pinsUI.count() : ((cached && Array.isArray(cached.pins)) ? cached.pins.length : 0);
      const pinLimit = pinsUI ? pinsUI.limit() : ((cached && cached.limit > 0) ? cached.limit : (MOD.pins ? MOD.pins.CAP_LIMIT : 20));
      const atCap = !pinned && pinCount >= pinLimit;
      if (atCap) {
        const tip = (MOD.pins && MOD.pins.CAP_TOOLTIP) || '20 messages are pinned here. Unpin one first.';
        menu.append(h('span', { class: 'ctx-disabled-tip', 'data-tip': tip },
          h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'pin',
            disabled: true, 'aria-disabled': 'true', 'aria-label': `Pin message. ${tip}` },
            ctxIcon('pin'), h('span', { class: 'ctx-label', text: 'Pin message' }))));
      } else {
        menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'pin',
          onclick: () => { closeMsgMenu(true); setMessagePinned(S.conv.id, cur.id, !pinned); } },
          ctxIcon('pin', { filled: pinned, active: pinned }),
          h('span', { class: 'ctx-label', text: pinned ? 'Unpin message' : 'Pin message' })));
      }
    }
  }
  const humanSender = !isMine(cur) && !cur.local && cur.sender && (cur.sender.kind === 'owner' || cur.sender.kind === 'guest');
  if (humanSender && canMessagePerson(cur.sender)) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'message-person',
      onclick: () => { closeMsgMenu(false); openWithHuman(cur.sender); } },
      ctxIcon('chat'), h('span', { class: 'ctx-label', text: `Message ${cur.sender.display_name}` })));
  }
  if (humanSender && inGroup() && !S.conv.read_only && cur.sender.handle
      && groupHumans(S.conv).some((p) => p.id === cur.sender.id)) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'mention-person',
      onclick: () => { closeMsgMenu(false); insertComposerMention(cur.sender.handle); } },
      ctxIcon('at'), h('span', { class: 'ctx-label', text: `@mention ${cur.sender.display_name}` })));
  }
  // Task #17: every stored message shows its ID ("#1033", tabular) as the last item; activating it copies
  // the ID and the item says "Copied" for a moment (the menu stays open; Escape or a click outside closes it).
  const ref = B.messageRef(cur);
  if (ref) {
    if (menu.firstChild) menu.append(h('div', { class: 'ctx-sep', role: 'separator' }));
    const label = h('span', { class: 'ctx-label', text: 'Copy ID' });
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'copy-id',
      'data-tip': `Copy ${ref}`, onclick: () => copyMessageRef(ref, label) },
    ctxIcon('hash'), label, h('span', { class: 'ctx-id tnum', text: ref })));
  }
  if (!menu.firstChild) return;
  const more = document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(String(m.id))}"] .msg-more`);
  if (more) more.setAttribute('aria-expanded', 'true');
  const fromRow = document.activeElement && document.activeElement.matches && document.activeElement.matches('.msg[data-msg-id]');
  const fromSenderBtn = anchor.classList && (anchor.classList.contains('msg-sender-btn') || anchor.classList.contains('msg-avatar-btn'));
  menu.hidden = false;
  const x = fromKeys ? (ev.type === 'click' ? (fromSenderBtn ? r.left : r.right - menu.offsetWidth) : r.left + 24) : ev.clientX;
  const y = fromKeys ? (ev.type === 'click' ? r.bottom + 4 : r.top + 24) : ev.clientY;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  menu.querySelector('[role="menuitem"]').focus();
  const box = $('messages');
  S.msgMenu = { id: m.id, fromRow, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
}

async function copyMessageRef(ref, label) {
  clearTimeout(S.copyIdTimer);
  const ok = await copyText(ref);
  // Keyboard users stay in the menu: arrows and Escape keep working after the copy (Task #17 QA).
  const item = label.closest('[role="menuitem"]');
  if (item && item.isConnected && !$('msg-menu').hidden && document.activeElement !== item) item.focus({ preventScroll: true });
  label.textContent = ok ? 'Copied' : 'Copy failed';
  $('msg-menu-status').textContent = ok ? `Copied ${ref}` : `Could not copy ${ref}`;
  S.copyIdTimer = setTimeout(() => { label.textContent = 'Copy ID'; $('msg-menu-status').textContent = ''; }, 1600);
}

function closeMsgMenu(restoreFocus) {
  const menu = $('msg-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  menu.classList.remove('is-attach-menu');
  menu.setAttribute('aria-label', 'Message actions');
  const id = S.msgMenu && S.msgMenu.id;
  const fromRow = !!(S.msgMenu && S.msgMenu.fromRow);
  const returnFocusEl = S.msgMenu && S.msgMenu.returnFocusEl;
  S.msgMenu = null;
  const node = id != null ? document.querySelector(`#messages .msg[data-msg-id="${CSS.escape(String(id))}"]`) : null;
  const more = node && node.querySelector('.msg-more');
  if (more) more.setAttribute('aria-expanded', 'false');
  if (restoreFocus && returnFocusEl && returnFocusEl.isConnected) {
    returnFocusEl.focus({ preventScroll: true });
  } else if (restoreFocus && node) {
    const back = fromRow ? node : (more || node.querySelector('.rx-pill, .msg-foot button') || node);
    back.focus({ preventScroll: true });
  }
}

// Placeholder response from the agent: avatar, animated status, steps and elapsed time.
function liveNode(m, ctx, previous) {
  if (!MOD.life) return null;
  const agent = agentById(m.recipient.id) || m.recipient;
  const lctx = { replied: MOD.life.replied(m, ctx.msgs), agentStatus: agent.presence && agent.presence.effective_status,
    staleSec: S.board && S.board.settings ? S.board.settings.progress_stale_sec : undefined };
  const info = MOD.life.live(m, lctx);
  const prevBody = previous && previous.dataset.liveAgent === String(agent.id) && previous.querySelector('.live-status');
  if (!info) { if (prevBody) MOD.life.syncPopovers?.(prevBody, { hidden: true }); return null; }
  const body = prevBody || MOD.life.renderLive(m, lctx);
  if (prevBody) MOD.life.updateLive(prevBody, m, lctx);
  const row = prevBody ? previous : h('div', { 'data-live-for': m.id, 'data-live-agent': agent.id },
    avatar(agent, 'sm'),
    h('div', { class: 'bubble', 'aria-label': `${agent.display_name} is responding` },
      h('div', { class: 'msg-head' }, h('strong', { text: agent.display_name }), h('span', { class: 'live-tag' })), body));
  row.className = `msg live is-${info.phase}${info.stale ? ' is-stale' : ''}`;
  row.querySelector('.live-tag').textContent = info.phase === 'input_required' ? 'waiting for you' : 'live';
  return row;
}

// An image in a posted message: click zooms; where this chat can be written to, a middle-click puts
// "[Attachment #id: name]" at the composer's caret, like a staged thumbnail.
const FILE_MIMES = { bundle: 'application/x-git-bundle', patch: 'text/x-patch', txt: 'text/plain' };
function isFileAttachment(a) {
  return !!a && (a.kind === 'file' || Object.values(FILE_MIMES).includes(a.mime_type));
}

function attachmentExcerpt(list) {
  const file = (list || []).find(isFileAttachment);
  return file ? '[File] ' + file.filename : list && list.length ? '[Image]' : '';
}

function showUploadProgress(bar, item) {
  const checking = item.progress === 100;
  bar.previousSibling.textContent = checking ? 'Checking…' : 'Uploading ' + item.progress + '%';
  bar.classList.toggle('is-checking', checking);
  bar.setAttribute('aria-label', (checking ? 'Checking ' : 'Uploading ') + item.name);
  if (checking) {
    bar.removeAttribute('aria-valuenow');
    bar.firstChild.style.removeProperty('width');
  } else {
    bar.setAttribute('aria-valuenow', item.progress);
    bar.firstChild.style.width = item.progress + '%';
  }
}

function fileChip(f, item, existing) {
  const name = f.filename;
  const dot = name.lastIndexOf('.');
  const base = dot < 0 ? name : name.slice(0, dot);
  const ext = dot < 0 ? '' : name.slice(dot);
  const kind = Object.hasOwn(FILE_MIMES, ext.slice(1).toLowerCase()) ? ext.slice(1).toLowerCase() : 'txt';
  const gone = f.available === false;
  const error = item && item.error;
  const busy = item && !item.image && !error;
  const meta = h('div', { class: 'file-meta' });
  const chip = existing || h('div', { 'data-upload': item && item.token },
    h('span', { class: 'file-ico' }), h('div', { class: 'file-main' }));
  chip.className = 'file-chip' + (gone ? ' is-gone' : error ? ' is-error' : '');
  chip.dataset.kind = kind;
  if (f.id != null) chip.dataset.attachmentId = f.id;
  chip.querySelector('.file-ico').replaceChildren(icon(kind, 20));
  chip.querySelector('.file-main').replaceChildren(h('div', { class: 'file-name', 'data-tip': name },
    h('span', { class: 'file-base', text: base }), h('span', { class: 'file-ext', text: ext })), meta);
  if (error) {
    meta.append(h('span', { text: error }));
    if (item.retry) meta.append(h('button', { type: 'button', class: 'ghost', text: 'Retry',
      onclick: () => startUpload(item) }));
  } else if (busy) {
    const bar = h('span', { class: 'file-progress', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('span'));
    meta.append(h('span'), bar);
    showUploadProgress(bar, item);
  } else if (gone) {
    meta.textContent = 'No longer available';
  } else {
    meta.append(h('span', { class: 'file-size', text: fmtBytes(f.size_bytes) }));
    if (f.sha256) {
      const shortHash = f.sha256.slice(0, 8) + '…' + f.sha256.slice(-6);
      meta.append(h('span', { class: 'file-hash', 'data-tip': f.sha256 },
        h('code', { text: shortHash, 'aria-label': 'SHA-256 ' + shortHash }),
        h('button', { type: 'button', class: 'file-copy', 'aria-label': 'Copy the SHA-256 of ' + name,
          'data-tip': 'Copy full SHA-256', onclick: async () => {
            if (await copyText(f.sha256)) toast('SHA-256 copied');
          } }, icon('copy', 14))));
    }
  }
  if (item) {
    if (!existing) chip.append(h('button', { type: 'button', class: 'file-remove',
      onclick: () => removeStaged(item) }, icon('close', 16)));
    chip.lastElementChild.setAttribute('aria-label', (busy ? 'Cancel uploading ' : 'Remove ') + name);
  } else {
    const attrs = gone ? { 'aria-disabled': 'true' } : {
      href: passiveRead('/api/v1/attachments/' + Number(f.id)), download: name,
      'aria-label': 'Download ' + name + ', ' + fmtBytes(f.size_bytes) };
    chip.append(h(gone ? 'span' : 'a', { class: 'file-dl', ...attrs },
      icon('download', 16), h('span', { class: 'file-dl-text', text: 'Download' })));
  }
  return chip;
}

function attachmentUrl(id) {
  return '/api/v1/attachments/' + Number(id) + (isGuest() ? '?passive=1' : '');
}

function attachmentThumbUrl(id) {
  return '/api/v1/attachments/' + Number(id) + (isGuest() ? '?thumb=1&passive=1' : '?thumb=1');
}

function findLoadedAttachment(id) {
  const numId = Number(id);
  if (!Number.isFinite(numId) || numId <= 0) return null;
  for (const item of S.staged || []) {
    if (item && item.image && Number(item.image.id) === numId) return item.image;
  }
  for (const m of S.msgs || []) {
    for (const a of (m && m.attachments) || []) {
      if (a && Number(a.id) === numId) return a;
    }
  }
  if (commentsUI && typeof commentsUI.findAttachment === 'function') {
    const found = commentsUI.findAttachment(numId);
    if (found) return found;
  }
  return null;
}

function findAttachmentThumbDimensions(id) {
  const numId = Number(id);
  if (!Number.isFinite(numId) || numId <= 0) return null;
  const sel = `.image-strip img[data-attachment-id="${numId}"], .staged-image img[data-attachment-id="${numId}"]`;
  const imgs = document.querySelectorAll(sel);
  for (const im of imgs) {
    if (im && im.complete && im.naturalWidth > 0 && im.naturalHeight > 0) {
      return { width: im.naturalWidth, height: im.naturalHeight };
    }
  }
  return null;
}

function resolveAttachmentMeta(id, fallbackName) {
  const numId = Number(id);
  const a = findLoadedAttachment(numId);
  const dims = findAttachmentThumbDimensions(numId);
  const isFile = a ? isFileAttachment(a) : false;
  const filename = (a && a.filename) || fallbackName || ('Attachment #' + numId);
  const metaParts = [];
  if (dims) metaParts.push(`${dims.width} \u00d7 ${dims.height}`);
  else if (a && typeof a.size_bytes === 'number' && a.size_bytes > 0) metaParts.push(fmtBytes(a.size_bytes));
  return {
    id: numId,
    attachment: a,
    filename,
    isFile,
    available: a ? a.available !== false : true,
    width: dims ? dims.width : 0,
    height: dims ? dims.height : 0,
    meta: metaParts.join(' \u00b7 '),
  };
}

function canInsertAttachmentRef() {
  return !!(S.conv && !S.conv.read_only && S.conv.kind !== 'agent_agent');
}

function openAttachmentCitation(id, name, triggerEl) {
  const info = resolveAttachmentMeta(id, name);
  if (!info.available) {
    toast('Attachment is no longer available', 'bad');
    return;
  }
  if (info.isFile) {
    const chip = document.querySelector(`.file-chip[data-attachment-id="${Number(id)}"]`);
    if (chip) {
      chip.scrollIntoView({ block: 'center' });
      chip.classList.remove('is-jump-target');
      void chip.offsetWidth;
      chip.classList.add('is-jump-target');
      return;
    }
    const a = h('a', { href: passiveRead('/api/v1/attachments/' + Number(id)), download: info.filename || '' });
    a.click();
    return;
  }
  const url = attachmentUrl(id);
  ensureImgPop().then((pop) => {
    if (pop && pop.open) {
      pop.open(url, { alt: info.filename || ('Attachment #' + id), href: url, trigger: triggerEl || null });
    }
  }).catch(() => {});
}

function openAttachMenuFromChip(ev, chip) {
  const id = Number(chip.dataset.attId);
  if (!Number.isFinite(id) || id <= 0) return;
  const name = chip.dataset.attName || ('Attachment #' + id);
  const raw = chip.dataset.attRaw || '';
  const loaded = findLoadedAttachment(id);
  const image = loaded || { id, filename: name, kind: chip.dataset.attKind === 'file' ? 'file' : 'image' };
  openAttachMenu(ev, { image, name, raw, anchorEl: chip });
}

function openAttachMenu(ev, opts) {
  if (ev.type === 'contextmenu' && ev.shiftKey) return;
  ev.preventDefault();
  ev.stopPropagation();
  closeMsgMenu(false); closeRefChoiceMenu(false); closeTaskPriorityMenu(false);
  if (pinsUI) pinsUI.closePopover(false);
  if (typeof hashChips !== 'undefined' && hashChips.close) hashChips.close(false);
  const menu = clear($('msg-menu'));
  menu.classList.add('is-attach-menu');
  menu.setAttribute('aria-label', 'Image actions');
  const o = opts || {};
  const stagedItem = o.stagedItem || null;
  const image = o.image || (stagedItem && stagedItem.image) || null;
  const uploading = !image || image.id == null;
  const id = uploading ? null : Number(image.id);
  const fallbackName = o.name || (stagedItem && stagedItem.name) || 'Image';
  const info = id != null ? resolveAttachmentMeta(id, (image && image.filename) || fallbackName)
    : { id: null, attachment: null, filename: fallbackName, isFile: false, available: false, meta: '' };
  const fname = info.filename;
  const rawRef = uploading ? '' : (o.raw || B.attachmentRef(image, fname));

  const preview = (!uploading && !info.isFile && info.available)
    ? h('img', { class: 'attach-menu-thumb', src: attachmentThumbUrl(id), alt: '' })
    : h('span', { class: 'attach-menu-thumb', 'aria-hidden': 'true' }, icon(info.isFile ? 'txt' : 'image', 16));
  let subText = 'Uploading\u2026';
  if (!uploading) {
    if (stagedItem) subText = `Attachment #${id} \u00b7 ${info.meta || 'ready'}`;
    else subText = `Attachment #${id}` + (info.meta ? ` \u00b7 ${info.meta}` : '');
  }
  menu.append(h('div', { class: 'attach-menu-header' },
    preview,
    h('div', { class: 'attach-menu-meta' },
      h('span', { class: 'attach-menu-name', text: fname }),
      h('span', { class: 'attach-menu-sub', text: subText }))));

  const disTip = uploading ? 'Uploading\u2026' : (!info.available ? 'No longer available' : null);
  menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-open',
    disabled: !!(uploading || !info.available),
    'aria-disabled': (uploading || !info.available) ? 'true' : null,
    'data-tip': disTip,
    onclick: () => {
      if (uploading || !info.available) return;
      closeMsgMenu(false);
      openAttachmentCitation(id, fname, o.anchorEl);
    } },
  h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('expand', 15)),
  h('span', { class: 'ctx-label', text: info.isFile ? 'Open file' : 'Open image' })));

  menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-copy',
    disabled: uploading,
    'aria-disabled': uploading ? 'true' : null,
    'data-tip': uploading ? 'Uploading\u2026' : null,
    onclick: async () => {
      if (uploading) return;
      closeMsgMenu(true);
      const ok = await copyText(rawRef);
      $('msg-menu-status').textContent = ok ? `Copied Attachment #${id}` : 'Copy failed';
      toast(ok ? `Copied Attachment #${id}` : 'Could not copy reference', ok ? 'ok' : 'bad');
    } },
  h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('copy', 15)),
  h('span', { class: 'ctx-label', text: 'Copy reference' })));

  if (canInsertAttachmentRef()) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-insert',
      disabled: uploading,
      'aria-disabled': uploading ? 'true' : null,
      'data-tip': uploading ? 'Uploading\u2026' : null,
      onclick: () => {
        if (uploading) return;
        closeMsgMenu(false);
        insertAttachmentRefIntoEditor(rawRef);
      } },
    h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('insert', 15)),
    h('span', { class: 'ctx-label', text: 'Insert reference' }),
    h('span', { class: 'ctx-note', text: 'Middle-click' })));
  }

  if (stagedItem) {
    menu.append(h('button', { type: 'button', role: 'menuitem', class: 'ctx-item', 'data-act': 'attach-remove',
      onclick: () => { closeMsgMenu(false); removeStaged(stagedItem); } },
    h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('close', 15)),
    h('span', { class: 'ctx-label', text: 'Remove from message' })));
  } else if (!uploading && info.available) {
    menu.append(h('a', { class: 'ctx-item', role: 'menuitem', 'data-act': 'attach-download',
      href: attachmentUrl(id), download: fname,
      onclick: () => closeMsgMenu(false) },
    h('span', { class: 'ctx-ico', 'aria-hidden': 'true' }, icon('download', 15)),
    h('span', { class: 'ctx-label', text: info.isFile ? 'Download file' : 'Download image' })));
  }

  const anchor = o.anchorEl || (ev.currentTarget && ev.currentTarget.getBoundingClientRect ? ev.currentTarget : ev.target);
  const r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: 16, bottom: 16 };
  const fromKeys = ev.type === 'keydown' || !ev.clientX;
  menu.hidden = false;
  const x = fromKeys ? r.left : ev.clientX;
  const y = fromKeys ? (r.bottom + 4) : ev.clientY;
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  const firstEnabled = menu.querySelector('[role="menuitem"]:not([disabled]):not([aria-disabled="true"])');
  if (firstEnabled) firstEnabled.focus({ preventScroll: true });
  const box = $('messages');
  S.msgMenu = { id: null, kind: 'attach', returnFocusEl: anchor, scrollTop: box.scrollTop, scrollLeft: box.scrollLeft };
}

function postedThumb(image) {
  const img = thumb(image);
  img.dataset.attachmentId = String(image.id);
  const openMenu = (ev) => openAttachMenu(ev, { image, name: image.filename || 'Image', anchorEl: img });
  img.addEventListener('contextmenu', openMenu);
  img.addEventListener('keydown', (ev) => {
    if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openMenu(ev);
  });
  const writable = canInsertAttachmentRef();
  img.dataset.tip = writable
    ? 'Click to zoom \u00b7 Right-click for actions \u00b7 Middle-click to insert'
    : 'Click to zoom \u00b7 Right-click for actions';
  if (writable) {
    B.bindMiddleClick(img, () => {
      insertAttachmentRef({ image, name: image.filename || 'Image' });
    });
  }
  return img;
}

function thumb(image, opts) {
  const full = attachmentUrl(image.id);
  const img = h('img', { alt: image.filename || 'Image', loading: 'lazy', width: 120, height: 72 });
  img.tabIndex = 0;
  img.dataset.fullSrc = full;
  if (opts && opts.onError) img.addEventListener('error', () => opts.onError(img), { once: true });
  img.src = attachmentThumbUrl(image.id);
  if (MOD.pop) MOD.pop.enhance(img);
  else ensureImgPop().catch(() => {});
  return img;
}

// A re-render (any refresh) must not steal focus from a question card or inline comment input.
function focusMark(box) {
  const ae = document.activeElement;
  if (!ae || !box.contains(ae)) return null;
  const host = ae.closest('.msg[data-msg-id]');
  if (!host) return null;
  if (ae.matches('.comment-reply-input')) {
    const tid = ae.closest('.comment-card[data-thread-id]')?.dataset.threadId;
    if (!tid) return null;
    return { mid: host.getAttribute('data-msg-id'), commentKind: 'reply', tid,
      start: typeof ae.selectionStart === 'number' ? ae.selectionStart : null, end: ae.selectionEnd, direction: ae.selectionDirection };
  }
  if (ae.matches('.comment-draft-input')) {
    return { mid: host.getAttribute('data-msg-id'), commentKind: 'draft',
      start: typeof ae.selectionStart === 'number' ? ae.selectionStart : null, end: ae.selectionEnd, direction: ae.selectionDirection };
  }
  const card = ae.closest('.md-q');
  if (!card) return null;
  if (ae === card) return { mid: host.getAttribute('data-msg-id'), qi: card.getAttribute('data-q-index'), card: true };
  if (!ae.dataset || !ae.dataset.focus) return null;
  return { mid: host.getAttribute('data-msg-id'), qi: card.getAttribute('data-q-index'), key: ae.dataset.focus,
    start: typeof ae.selectionStart === 'number' ? ae.selectionStart : null, end: ae.selectionEnd, direction: ae.selectionDirection };
}

function focusRestore(box, mark) {
  if (!mark) return;
  const msgSel = `.msg[data-msg-id="${CSS.escape(mark.mid)}"]`;
  let el = null;
  if (mark.commentKind === 'reply') {
    el = box.querySelector(`${msgSel} .comment-card[data-thread-id="${CSS.escape(String(mark.tid))}"] .comment-reply-input`);
  } else if (mark.commentKind === 'draft') {
    el = box.querySelector(`${msgSel} .comment-draft-input`);
  } else {
    const cardSel = `${msgSel} .md-q[data-q-index="${CSS.escape(String(mark.qi))}"]`;
    el = mark.card ? box.querySelector(cardSel) : box.querySelector(`${cardSel} [data-focus="${CSS.escape(mark.key)}"]`);
  }
  if (!el || el.disabled || el.hidden) return;
  el.focus({ preventScroll: true });
  if (mark.start != null && el.setSelectionRange) { try { el.setSelectionRange(mark.start, mark.end, mark.direction); } catch (_e) { /* ignore */ } }
}

// The top of the window: "Load earlier" while older history exists (scrolling near the top loads it
// too), "Start of conversation" once a long thread's window reaches its very first message.
function historyEdge() {
  const w = S.win;
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id) return null;
  if (w.hasBefore) {
    const busy = w.loadingBefore;
    return h('div', { class: 'history-edge' },
      h('button', { type: 'button', class: 'load-earlier', disabled: busy, 'aria-busy': busy ? 'true' : null,
        onclick: () => loadEarlier() }, icon('up', 14), busy ? 'Loading earlier…' : w.error ? 'Retry loading earlier' : 'Load earlier'),
      w.error ? h('span', { class: 'history-error', role: 'status', text: w.error }) : null);
  }
  // Short threads (one window or less) need no marker; a long one says where it begins.
  if (w.earlierLoaded || (w.total || 0) > B.WINDOW.initial) {
    return h('div', { class: 'history-edge' }, h('span', { class: 'history-start', text: 'Start of conversation' }));
  }
  return null;
}

// Update the edge in place (no full re-render while a page is loading).
function renderHistoryEdge() {
  const box = $('messages');
  const old = box.querySelector(':scope > .history-edge');
  const next = historyEdge();
  if (old && next) old.replaceWith(next);
  else if (old) old.remove();
  else if (next && S.msgs.length) box.prepend(next);
}

// "Back to latest" floats where "New messages" does, whenever the window is not the live tail.
function renderLatestPill() {
  const pill = $('latest-pill');
  const show = !!(S.conv && S.conv.id != null && S.msgsConvId === S.conv.id && S.win.hasAfter);
  pill.hidden = !show;
  if (show) $('new-pill').hidden = true;
}

// opts: toBottom; grew (new messages arrived); keepTop {beforeTop, beforeHeight} after a prepend;
// keep (exact scrollTop, content added below); jumpTo (centre that message).
// Placeholder rows while a conversation's first page loads (shapes only, no text).
function skeleton() {
  const row = (mine, a, b) => h('div', { class: 'msg-skel' + (mine ? ' mine' : '') },
    mine ? null : h('span', { class: 'skel-avatar' }),
    h('span', { class: 'skel-bubble' }, h('span', { class: 'skel-bar ' + a }), b ? h('span', { class: 'skel-bar ' + b }) : null));
  return h('div', { class: 'thread-skeleton', role: 'status' },
    h('span', { class: 'sr-only', text: 'Loading messages…' }),
    row(false, 'w-70', 'w-45'), row(true, 'w-55', null), row(false, 'w-85', 'w-60'), row(false, 'w-40', null));
}

const transcriptRows = new WeakMap();
// A row's memory citations (Task #98) depend on the citation index, which loads after the first render and reloads
// when notes change. Each index object gets its own number, so kept rows are rebuilt once when it arrives.
let memoryIndexSeen = null;
let memoryIndexTurn = 0;
function memoryIndexKey() {
  if (S.role !== 'owner') return null;
  const mc = getMemoryCitationsState();
  const idx = mc ? mc.index : null;
  if (idx !== memoryIndexSeen) { memoryIndexSeen = idx; memoryIndexTurn++; }
  return memoryIndexTurn;
}

const MEMORY_REF_RE = /(?:^|[^A-Za-z0-9_])M[1-9][0-9]{0,15}(?![A-Za-z0-9_])/;
function hasMemoryCitationRef(message, previous) {
  return Boolean((message && MEMORY_REF_RE.test(message.body || '')) || previous?.querySelector('.md-memory-ref'));
}

function refreshTranscriptMemoryCitations() {
  if (!S.conv || S.msgsConvId !== S.conv.id) return;
  const box = $('messages');
  const affected = (S.msgs || []).some(m => hasMemoryCitationRef(m)) || Boolean(box?.querySelector('.md-memory-ref'));
  if (!affected) return;
  renderMessages({ preserveEnd: true });
}

function transcriptRow(message, ctx, previous) {
  if (message.local || message.id == null) return messageNode(message, ctx, null);
  const old = previous && transcriptRows.get(previous);
  const resolve = questionsFor(message);
  const cardState = config => [config.state, config.stateLabel, config.note, config.deferNote, config.inert,
    config.shown, config.busy, config.error, !!config.onWithdraw];
  const sigMsg = Object.assign({}, message, { comment_threads: undefined });
  const pinInfo = pinnedInfoFor(message.id);
  const pinSig = pinInfo ? [pinInfo.pinned_at, pinInfo.pinned_by?.id, pinInfo.pinned_by?.display_name] : null;
  const memKey = hasMemoryCitationRef(message, previous) ? ctx.memoryKey : null;
  const signature = JSON.stringify([sigMsg, shownReactions(message),
    !!(S.conv.kind === 'owner_agent' && isMine(message) && MOD.life?.replied(message, ctx.msgs)),
    S.jump.id === message.id ? [S.jump.at, S.jump.cardIndex] : null, pinSig, memKey]);
  if (old && old.viewKey === ctx.viewKey && old.signature === signature && old.cards.every(({spec, index, state}) =>
    JSON.stringify(cardState(resolve(spec, index))) === state)) {
    if (commentsUI) commentsUI.syncMessageEl(previous, message);
    else if (message.comment_threads && message.comment_threads.length) ensureComments().catch(() => {});
    return previous;
  }
  const cards = [];
  S.receiptNodes.delete(message.id);
  const node = messageNode(message, ctx, resolve && ((spec, index) => {
    const config = draftCardConfig(message, spec, index, resolve(spec, index));
    cards.push({spec, index, state: JSON.stringify(cardState(config))});
    return config;
  }));
  transcriptRows.set(node, {signature, cards, viewKey: ctx.viewKey});
  return node;
}

function renderMessages(opts) {
  const box = $('messages');
  const o = opts || {};
  const wasNear = nearBottom(box);
  const top = box.scrollTop;
  const beforeScrollH = box.scrollHeight;
  const mark = focusMark(box);
  const rowMark = rowFocusMark(box);
  const focused = document.activeElement;
  const existing = new Map(Array.from(box.children, node => [node.dataset.msgId, node]));
  const existingLive = new Map(Array.from(box.children).filter(n => n.dataset.liveFor).map(n => [n.dataset.liveFor, n]));
  if (!S.conv) {
    clear(box);
    hashChips.syncMenu();
    S.receiptNodes.clear();
    box.append(h('div', { class: 'conv-empty-state' }, h('div', {},
      h('h2', { class: 'pane-title', text: 'No conversation selected' }),
      h('p', { text: isGuest() ? 'Pick a shared conversation.' : 'Pick a conversation, or choose Chat next to an agent.' }))));
    renderLatestPill();
    return;
  }
  const tail = !S.win.hasAfter;
  // Unsent messages belong at the live tail, never inside an older window.
  const local = tail ? S.optimistic.filter((x) => (S.conv.id != null ? x.conversation_id === S.conv.id
    : S.conv.pendingTo && x.agent_id === S.conv.pendingTo.id)) : [];
  const all = S.msgs.concat(local);
  // Cold open: the transcript is not here yet. A skeleton (after a short grace, in CSS), or the error;
  // "No messages yet." is only ever said about a thread that loaded empty.
  const loading = S.conv.id != null && S.msgsConvId !== S.conv.id;
  if (loading) box.setAttribute('aria-busy', 'true'); else box.removeAttribute('aria-busy');
  if (!all.length) clear(box);
  const visibleIds = new Set(all.map(message => message.id));
  for (const id of S.receiptNodes.keys()) if (!visibleIds.has(id)) S.receiptNodes.delete(id);
  if (!all.length && loading && S.win.loadError) {
    box.append(h('div', { class: 'conv-empty-state thread-error', role: 'alert' }, h('div', {},
      h('p', { text: 'Could not load messages.' }),
      h('button', { type: 'button', class: 'quiet', onclick: () => { S.win.loadError = false; renderMessages(); showLatest(); } },
        'Retry'))));
  } else if (!all.length && loading) {
    box.append(skeleton());
  } else if (!all.length) {
    box.append(h('div', { class: 'conv-empty-state' }, h('p', { text: S.conv.pendingTo
      ? `Start the conversation with ${S.conv.pendingTo.display_name}.` : 'No messages yet.' })));
  }
  const edge = all.length ? historyEdge() : null;
  const nodes = edge ? [edge] : [];
  const isMcp = recipientAgent()?.presence?.connector === 'mcp';
  const ctx = { msgs: S.msgs, isMcp, memoryKey: memoryIndexKey(), viewKey: JSON.stringify([S.conv.id, S.conv.kind, !!S.conv.read_only, viewer(), isMcp,
    B.isGroup(S.conv) ? memberHandles() : null, S.board?.role_badges, S.board?.read_own_ids]) };
  for (const m of all) nodes.push(transcriptRow(m, ctx, existing.get(String(m.id))));
  if (S.conv.kind === 'owner_agent' && tail) {
    for (const m of S.msgs) {
      if (m.recipient && m.recipient.kind === 'agent' && m.progress) {
        const n = liveNode(m, ctx, existingLive.get(String(m.id)));
        if (n) nodes.push(n);
      }
    }
  }
  if (all.length) {
    const keep = new Set(nodes);
    for (const node of Array.from(box.children)) {
      if (!keep.has(node)) {
        const lb = node.dataset?.liveFor && node.querySelector('.live-status');
        if (lb) MOD.life?.syncPopovers?.(lb, { hidden: true });
        node.remove();
      }
    }
    nodes.forEach((node, index) => {
      const current = box.children[index];
      if (node !== current) box.insertBefore(node, current || null);
    });
  }
  if (commentsUI) commentsUI.growVisibleInputs();
  hashChips.syncMenu();
  S.win.quietUntil = Math.max(S.win.quietUntil, Date.now() + 200);     // our own scrolling below
  if (o.keepTop) {
    box.scrollTop = B.prependScrollTop(o.keepTop.beforeTop, o.keepTop.beforeHeight, box.scrollHeight);
  } else if (o.jumpTo != null && msgNode(o.jumpTo)) {
    scrollToMessage(o.jumpTo, { smooth: false });
  } else if (o.preserveEnd) {
    if (tail && wasNear && S.conv.mentionReadLimit == null && box.scrollHeight !== beforeScrollH) {
      box.scrollTop = box.scrollHeight;
    }
  } else if (tail && !o.keep && (o.toBottom || (wasNear && S.conv.mentionReadLimit == null))) {
    box.scrollTop = box.scrollHeight;
    $('new-pill').hidden = true;
  } else {
    box.scrollTop = top;
    if (o.grew && tail) $('new-pill').hidden = false;
  }
  renderLatestPill();
  if (focused !== document.activeElement || !focused?.isConnected) {
    focusRestore(box, mark);
    rowFocusRestore(box, rowMark);
  }
  if (S.conv.scrollbarReadTop != null) S.conv.scrollbarReadTop = box.scrollTop;   // ignore this render's scroll
  maybeMarkRead();
}

$('messages').addEventListener('scroll', () => {
  const top = $('messages').scrollTop;
  if (S.conv?.scrollbarReadTop != null) {
    if (top > S.conv.scrollbarReadTop) resumeThreadReads();
    S.conv.scrollbarReadTop = S.conv.mentionReadLimit == null ? null : top;
  }
  if (!S.viewFrame) S.viewFrame = requestAnimationFrame(() => { S.viewFrame = 0; noteView(); });
  if (nearBottom($('messages'))) { $('new-pill').hidden = true; maybeMarkRead(); }
  scheduleEdgeCheck();
}, { passive: true });
// A wheel at the very top (or bottom) of a short window scrolls nothing, so it fires no scroll event.
$('messages').addEventListener('wheel', (ev) => {
  if (ev.deltaY > 0 && !ev.ctrlKey) resumeThreadReads();
  if (ev.deltaY) scheduleEdgeCheck();
}, { passive: true });
// A native scroll event also fires after rendering or focusing a message. Release the
// mention limit only on a reader's forward gesture, including one on a non-scrolling thread.
let touchStartY = null;
$('messages').addEventListener('touchstart', (ev) => {
  touchStartY = ev.touches.length === 1 ? ev.touches[0].clientY : null;
}, { passive: true });
$('messages').addEventListener('touchmove', (ev) => {
  if (touchStartY != null && ev.touches.length === 1 && touchStartY - ev.touches[0].clientY > 8) resumeThreadReads();
}, { passive: true });
$('messages').addEventListener('keydown', (ev) => {
  if (ev.defaultPrevented || isTyping(ev.target)) return;
  if (['ArrowDown', 'PageDown', 'End'].includes(ev.key) || (ev.key === ' ' && !ev.shiftKey && ev.target === $('messages'))) {
    resumeThreadReads();
  }
});
// Native scrollbar clicks can start moving after pointerup. Wait for downward movement.
$('messages').addEventListener('pointerdown', (ev) => {
  const box = $('messages');
  if (S.conv?.mentionReadLimit != null && ev.pointerType === 'mouse' && ev.button === 0
    && ev.target === box && ev.offsetX >= box.clientWidth) S.conv.scrollbarReadTop = box.scrollTop;
});
$('new-pill').addEventListener('click', () => {
  allowDisplayedThreadRead();
  resumeThreadReads();
  const box = $('messages');
  box.scrollTo({ top: box.scrollHeight, behavior: reducedMotion() ? 'auto' : 'smooth' });
  $('new-pill').hidden = true;
  setTimeout(maybeMarkRead, 300);
});
$('latest-pill').addEventListener('click', () => { resumeThreadReads(); showLatest({ markRead: true }); });

function refreshLiveTimers() {
  if (!MOD.life) return;
  const t = now();
  document.querySelectorAll('.live-timer[data-since]').forEach((el) => {
    el.textContent = MOD.life.clock(t - Number(el.getAttribute('data-since')));
  });
  // The calm note appears (and counts up) while the chat stays open, without waiting for a repaint.
  document.querySelectorAll('.live-note[data-updated]').forEach((el) => {
    const text = MOD.life.quietNote(Number(el.getAttribute('data-updated')), t, Number(el.getAttribute('data-stale-sec')));
    if (el.textContent !== text) el.textContent = text;
    el.hidden = !text;
  });
}

async function retryDelivery(m) {
  if (!window.confirm('Retry delivery? The agent may have received it already; it will be marked as a retry.')) return;
  try {
    await api('POST', `/api/v1/admin/messages/${m.id}/retry`, {});
    if (m.comment_thread_id != null && commentsUI && typeof commentsUI.reloadThread === 'function') {
      commentsUI.reloadThread(m.comment_thread_id);
    } else {
      await reloadConv();
    }
  } catch (e) { window.alert(e.message); }
}

async function cancelMessage(m) {
  setComposeError('');
  try {
    await api('POST', `/api/v1/messages/${m.id}/cancel`, { reason: 'cancelled by the owner' });
    if (m.reply_to && m.reply_to.id != null) {
      for (const idx of m.closed_card_indices || []) S.qcards.delete(`${m.reply_to.id}:${idx}`);
      const prefix = `${m.reply_to.id}:`;
      for (const [k, val] of Array.from(S.qcards.entries())) {
        if (k.startsWith(prefix) && (val.replyId === m.id || val.state === 'submitted')) S.qcards.delete(k);
      }
    }
  } catch (e) {
    setComposeError(e.data && e.data.error === 'message_claimed'
      ? 'Too late to cancel: the agent already picked up this message.' : `Could not cancel: ${e.message}`);
  }
  if (m.comment_thread_id != null && commentsUI && typeof commentsUI.reloadThread === 'function') {
    commentsUI.reloadThread(m.comment_thread_id);
  } else {
    await reloadConv();
  }
  try { await loadQuestions({ passive: false }); } catch (_e) { scheduleQuestions(); }
  schedule({ board: true, convs: true });
}

// --- Details: lifecycle timestamps and stage latency -----------------------------

const DURATIONS = [['client_to_server', 'Browser to server'], ['server_to_claim', 'Server to claim'],
  ['claim_to_agent_read', 'Claim to agent read'], ['agent_think_to_reply', 'Agent think to reply'],
  ['total_round_trip', 'Total round trip']];

// Only the newest request may render: closing the dialog or opening another message cancels the rest.
let detailsSeq = 0;
let detailsAbort = null;
function cancelDetails() {
  detailsSeq += 1;
  if (detailsAbort) { detailsAbort.abort(); detailsAbort = null; }
}
// The close event is queued: if another message reopened the dialog meanwhile, keep that request.
$('lifecycle-dialog').addEventListener('close', () => { if (!$('lifecycle-dialog').open) cancelDetails(); });

async function showDetails(m) {
  cancelDetails();
  const seq = detailsSeq;
  const ac = new AbortController();
  detailsAbort = ac;
  const body = clear($('lifecycle-body'));
  body.dataset.messageId = String(m.id);
  body.append(h('p', { class: 'muted', text: 'Loading…' }));
  $('lifecycle-title').textContent = 'Delivery details';
  if (!$('lifecycle-dialog').open) $('lifecycle-dialog').showModal();
  let r;
  try { r = await api('GET', `/api/v1/messages/${m.id}/lifecycle`, undefined, {}, { signal: ac.signal }); }
  catch (e) {
    if (seq !== detailsSeq || e.name === 'AbortError') return;
    clear(body).append(h('p', { class: 'error', text: e.message }));
    return;
  }
  if (seq !== detailsSeq || !$('lifecycle-dialog').open) return;
  detailsAbort = null;
  clear(body);
  const stateCls = { delivered: 'ok', failed: 'bad', cancelled: '', unconfirmed: 'warn', waiting: 'info' }[r.state] || '';
  body.append(h('div', { class: 'storage-head' },
    h('span', { class: 'muted', text: `Message #${r.message_id}${m.body ? ': ' + m.body.slice(0, 60) : ''}` }),
    h('span', { class: 'pill ' + stateCls, text: r.state })));
  const steps = [['Sent from this browser', r.client_sent_at], ['Received by the server', r.server_received_at],
    ['Claimed by the agent connector', r.first_claimed_at], ['Read by the agent', r.agent_read_at],
    [r.progress_phase ? `Progress: ${r.progress_phase.replace('_', ' ')}` : 'Progress', r.progress_updated_at]];
  if (r.replied_at || !r.reacted_at) steps.push(['Reply received', r.replied_at]);
  if (r.reacted_at) steps.push([r.reaction_emoji ? `Reacted ${r.reaction_emoji}` : 'Reacted', r.reacted_at]);
  if (r.cancelled_at) steps.push(['Cancelled', r.cancelled_at]);
  if (r.failed_at) steps.push(['Failed', r.failed_at]);
  body.append(h('ol', { class: 'lc-steps' }, steps.map(([label, ts]) => h('li', { class: ts ? '' : 'is-missing' },
    h('span', { text: label }),
    ts ? h('time', { datetime: new Date(ts * 1000).toISOString(), 'data-tip': fullTime(ts), text: preciseTime(ts) })
      : h('span', { class: 'muted', text: 'not yet' })))));
  const d = r.durations_ms || {};
  const max = Math.max(1, ...DURATIONS.map(([k]) => d[k] || 0));
  body.append(h('div', { class: 'dur', role: 'list', 'aria-label': 'Stage latency' },
    DURATIONS.map(([k, label]) => {
      const fill = h('span', { class: 'fill' + (k === 'total_round_trip' ? ' ok' : '') });
      fill.style.width = (d[k] != null ? Math.max(1.5, 100 * d[k] / max) : 0) + '%';
      return h('div', { class: 'dur-row' + (k === 'total_round_trip' ? ' is-total' : ''), role: 'listitem' },
        h('span', { text: label }), h('span', { class: 'track' }, fill), h('span', { class: 'val', text: fmtMs(d[k]) }));
    })));
  const attempts = r.attempts || [];
  body.append(h('h3', { text: `Delivery attempts (${attempts.length})` }));
  if (attempts.length) {
    body.append(h('table', { class: 'attempts' },
      h('thead', {}, h('tr', {}, ['#', 'Claimed', 'Lease until', 'Outcome'].map((t) => h('th', { scope: 'col', text: t })))),
      h('tbody', {}, attempts.map((a, i) => h('tr', {},
        h('td', { text: String(i + 1) }), h('td', { text: preciseTime(a.claimed_at) }),
        h('td', { text: preciseTime(a.lease_until) }),
        h('td', { text: a.outcome ? `${a.outcome}${a.outcome_at ? ' at ' + preciseTime(a.outcome_at) : ''}` : 'open' }))))));
  } else {
    body.append(h('p', { class: 'muted', text: 'Not claimed by the agent yet.' }));
  }
}

// =============================================================================
// Composer: drafts with images, auto-grow, modes, sending
// =============================================================================

function restoreDraft() {
  const key = draftKey();
  const d = key && store ? store.drafts.load(key) : null;
  $('compose-body').value = d ? d.text : '';
  S.replyTo = null;
  if (d && d.replyToId) S.replyTo = { id: d.replyToId, pending: true };
  S.draftMode = d ? d.mode : null;
  S.staged = d ? d.attachments.map((a) => ({ name: a.filename, image: a, restored: true, draftKey: key, token: clientId() })) : [];
  for (const item of S.staged) {
    if (isFileAttachment(item.image)) checkRestoredAttachment(item);
  }
  // Uploads still running for this draft come back as their own placeholders (Send stays disabled).
  for (const item of (S.pendingUploads.get(key) || [])) {
    if (!item.removed && !S.staged.includes(item)) S.staged.push(item);
  }
  $('draft-hint').textContent = d && (d.text || d.attachments.length) ? 'Draft restored' : '';
  autoGrow();
}

function attachmentMeta(img, name) {
  return { id: img.id, filename: img.filename || name, mime_type: img.mime_type, size_bytes: img.size_bytes,
    kind: img.kind, sha256: img.sha256 };
}

// An upload that finishes after the owner switched chats still lands in the draft it started in.
function addToStoredDraft(key, item) {
  if (!store || !key || item.removed) return;
  const d = store.drafts.load(key) || { text: '', replyToId: null, mode: 'queue', attachments: [] };
  if (!d.attachments.some((a) => a.id === item.image.id)) d.attachments.push(attachmentMeta(item.image, item.name));
  store.drafts.save(key, d);
  if (draftKey() === key && !S.staged.some((x) => x.image && x.image.id === item.image.id)) {
    S.staged.push(Object.assign(item, { restored: true }));      // back on that chat already
    renderImages();
  }
}

function removeFromStoredDraft(key, id) {
  if (!store || !key) return;
  const d = store.drafts.load(key);
  if (!d) return;
  d.attachments = d.attachments.filter((a) => a.id !== id);
  store.drafts.save(key, d);
}

function saveDraft() {
  const key = draftKey();
  if (!key || !store) return;
  const attachments = S.staged.filter((i) => i.image).map((i) => attachmentMeta(i.image, i.name));
  const persistedMode = composeMode() === 'steer' ? 'queue' : composeMode();
  store.drafts.save(key, { text: $('compose-body').value, replyToId: S.replyTo ? S.replyTo.id : null,
    mode: persistedMode, attachments });
  $('draft-hint').textContent = $('compose-body').value || attachments.length ? 'Draft saved' : '';
}

// Never measures a hidden composer: a hidden textarea reads 0 and would collapse a grown draft.
// Stage 5G keyboard state (see syncKeyboard below).
const KB = { open: false, frame: 0, coarse: window.matchMedia('(pointer: coarse)') };

function autoGrow() {
  const comp = $('composer');
  if (comp.hidden || comp.offsetParent === null || $('pane-chats').offsetParent === null) return;
  const el = $('compose-body');
  const vv = window.visualViewport;
  // With the soft keyboard open (Stage 5G) the textarea stays small, so the thread keeps its room.
  const short = KB.open && document.documentElement.dataset.kbFit;    // a short keyboard: one line, then scroll
  const cap = short ? 40 : KB.open && vv ? Math.min(120, vv.height * 0.28) : Math.min(220, window.innerHeight * 0.32);
  if (!B.growTextarea(el, cap, 40)) return;
  $('pane-chats').style.setProperty('--composer-h', comp.offsetHeight + 'px');
}

// Send keeps the message box focused, so on a phone the keyboard stays open between messages (no
// close-and-reopen relayout on every send); the click itself still submits.
$('compose-send').addEventListener('pointerdown', (ev) => {
  if (document.activeElement === $('compose-body')) ev.preventDefault();
});

// --- Stage 5G: the soft keyboard on iOS Safari --------------------------------------------------
// Follow shortened visual viewport on touch devices (--app-h/--app-top on <html>, data-kb="1") for fixed shell height.

function syncKeyboard() {
  KB.frame = 0;
  const vv = window.visualViewport;
  const root = document.documentElement;
  const box = $('messages');
  const ae = document.activeElement;
  const typing = !!(ae && ae.matches && ae.matches('input, textarea, [contenteditable="true"]'));
  // The current layout height is the reference (QA on Task #13): with an Android-style resize the layout
  // and the visual viewport shrink together, so that is never a keyboard. iOS keeps the layout tall.
  const layoutH = Math.max(window.innerHeight, root.clientHeight);
  const stick = box.clientHeight > 0 && nearBottom(box);      // keep the reader at the end if they were there
  const scrolled = (document.scrollingElement || root).scrollTop > 0;
  const read = () => B.viewportState({ touch: KB.coarse.matches, scale: vv && vv.scale, innerH: window.innerHeight,
    baseH: layoutH, vvH: vv && vv.height, vvTop: vv && vv.offsetTop, focused: typing });
  let state = vv ? read() : { kb: false };
  if (state.kb && scrolled) {                                 // undo the page scroll iOS adds on focus first,
    window.scrollTo(0, 0);                                    // then read the viewport again (no double offset)
    state = read();
  }
  if (state.kb) {
    root.style.setProperty('--app-h', state.appH + 'px');
    root.style.setProperty('--app-top', state.appTop + 'px');
    if (root.dataset.kb !== '1') root.dataset.kb = '1';
    const fit = B.keyboardFit(state.appH);
    if (fit === 'full') delete root.dataset.kbFit;
    else if (root.dataset.kbFit !== fit) root.dataset.kbFit = fit;
  } else if (KB.open) {
    delete root.dataset.kb;
    delete root.dataset.kbFit;
    root.style.removeProperty('--app-h');
    root.style.removeProperty('--app-top');
    if (scrolled) window.scrollTo(0, 0);                      // iOS can leave the page scrolled after closing
  }
  const changed = state.kb !== KB.open;
  KB.open = state.kb;
  if (changed || state.kb) {
    autoGrow();
    if (commentsUI) commentsUI.growVisibleInputs();
    if (stick) box.scrollTop = box.scrollHeight;
  }
}

function scheduleKeyboard() { if (!KB.frame) KB.frame = requestAnimationFrame(syncKeyboard); }

if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', scheduleKeyboard);
  window.visualViewport.addEventListener('scroll', scheduleKeyboard);
}
window.addEventListener('orientationchange', () => { scheduleKeyboard(); setTimeout(scheduleKeyboard, 320); });
// The keyboard animates in after focus and out after blur: check now and once it has settled.
for (const type of ['focusin', 'focusout']) {
  document.addEventListener(type, (ev) => {
    if (!ev.target.matches || !ev.target.matches('input, textarea, [contenteditable="true"]')) return;
    scheduleKeyboard();
    setTimeout(scheduleKeyboard, 320);
  });
}

// A draft's reply target may be older than the loaded window: it stays pending (and is still sent
// as reply_to) until it is loaded; it is dropped only when the whole history is loaded without it.
function resolveReply() {
  if (S.replyTo && S.replyTo.pending) {
    if (!S.conv || S.msgsConvId !== S.conv.id) return;
    const m = S.msgs.find((x) => x.id === S.replyTo.id);
    S.replyTo = m || (S.win.hasBefore || S.win.hasAfter ? S.replyTo : null);
  }
}

function modeLabel(m) { return m === 'steer' ? 'Break in' : m === 'jump' ? 'Jump queue' : 'Queue'; }

function modeListLabel(modes) {
  const list = (modes || ['queue']).map((m) => modeLabel(m).toLowerCase());
  if (list.length <= 1) return (list[0] || 'queue') + ' only';
  if (list.length === 2) return list.join(' and ');
  return list.slice(0, -1).join(', ') + ', and ' + list[list.length - 1];
}

function modeTip(m) {
  if (m === 'steer') return "Stops the agent's current turn now, then delivers this. Work in progress is cancelled, not resumed.";
  return m === 'jump' ? 'Deliver ahead of queued messages, once the agent is idle' : 'Deliver in order after earlier messages';
}

function syncSendBtn() {
  const sb = $('compose-send');
  if (!sb) return;
  const arm = composeMode() === 'steer';
  const label = arm ? 'Break in & send' : 'Send';
  sb.textContent = arm && mqCompactComposer.matches ? '⚡ Send' : label;
  sb.setAttribute('aria-label', label);
  sb.classList.toggle('is-steer-send', arm);
  sb.setAttribute('data-tip', label + ' (Ctrl+Enter)');
}

function renderModeToggle() {
  const seg = $('compose-mode');
  const modes = S.composeModes || ['queue'];
  const show = !inGroup() && S.conv?.kind !== 'human_dm' && modes.length >= 2;
  const hasSteer = show && modes.includes('steer');
  const compact = hasSteer && modes.length >= 3 && mqCompactComposer.matches;
  const buttonLabel = m => compact ? modeLabel(m).split(' ')[0] : modeLabel(m);
  seg.hidden = !show;
  seg.classList.toggle('has-steer', hasSteer);
  seg.closest('.composer-row')?.classList.toggle('has-steer', hasSteer);
  if (!show) { clear(seg); syncSendBtn(); return; }
  // Keep the focused radio across mode and viewport changes.
  const now = Array.from(seg.children).map((b) => b.dataset.mode);
  if (now.join() === modes.join()) {
    for (const b of seg.children) {
      const on = b.dataset.mode === S.composeMode;
      const label = buttonLabel(b.dataset.mode);
      if (b.lastElementChild.textContent !== label) b.lastElementChild.textContent = label;
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
    }
    syncSendBtn();
    return;
  }
  const hadFocus = seg.contains(document.activeElement);
  clear(seg);
  for (const m of modes) {
    const on = m === S.composeMode;
    const cls = 'seg-btn' + (m === 'jump' ? ' is-jump' : m === 'steer' ? ' is-steer' : '');
    seg.append(h('button', { type: 'button', role: 'radio', class: cls,
      'aria-label': modeLabel(m),
      'data-mode': m, 'aria-checked': String(on), tabindex: on ? '0' : '-1',
      'data-tip': modeTip(m),
      onclick: () => pickMode(m, false) }, m === 'steer' ? icon('wake', 13) : null, h('span', { text: buttonLabel(m) })));
  }
  if (hadFocus) { const b = seg.querySelector('[aria-checked="true"]'); if (b) b.focus(); }
  syncSendBtn();
}

function pickMode(m, focus) {
  if (!(S.composeModes || []).includes(m) || inGroup() || S.conv?.kind === 'human_dm') return;
  S.composeMode = m;
  S.draftMode = m === 'steer' ? null : m;
  saveDraft();
  renderModeToggle();
  if (focus) { const b = $('compose-mode').querySelector(`[data-mode="${m}"]`); if (b) b.focus(); }
}

// The mode a send from this composer uses: group chats and human DMs always queue.
function composeMode() { return (inGroup() || S.conv?.kind === 'human_dm') ? 'queue' : S.composeMode || 'queue'; }

function renderComposer() {
  const ro = !S.conv || S.conv.read_only || S.conv.kind === 'agent_agent';
  $('read-only').hidden = !(S.conv && ro);
  $('read-only').textContent = B.readOnlyNote(S.conv, viewer().id);
  $('composer').hidden = ro;
  if (ro) { closeMention(); return; }
  resolveReply();
  const group = inGroup();
  const humanDm = S.conv.kind === 'human_dm';
  const agent = recipientAgent();
  // Group chats send in the queue: several recipients may advertise different modes.
  const modes = (group || humanDm) ? ['queue'] : (agent && agent.presence && agent.presence.modes) || ['queue'];
  const prev = S.composeMode;
  S.composeModes = modes;
  S.composeMode = (group || humanDm) ? 'queue'
    : S.draftMode && modes.includes(S.draftMode) ? S.draftMode : (modes.includes(prev) ? prev : modes[0]);
  renderModeToggle();
  // Group chats and human DMs always queue and show no control; an agent DM with one mode shows it as a quiet chip.
  $('compose-mode-static').hidden = group || humanDm || modes.length >= 2;
  $('compose-mode-static').textContent = modeLabel(modes[0]);
  $('compose-body').placeholder = composerPlaceholder(group, humanDm);
  renderRoute();
  if (!group) closeMention();
  const rt = clear($('reply-to'));
  rt.hidden = !S.replyTo;
  if (S.replyTo) {
    const excerpt = S.replyTo.body ? B.plainExcerpt(S.replyTo.body).slice(0, 120) : attachmentExcerpt(S.replyTo.attachments);
    rt.append(h('span', { text: S.replyTo.pending ? `Replying to message #${S.replyTo.id}`
      : `Replying to ${S.replyTo.sender ? S.replyTo.sender.display_name : 'message'}: ${excerpt}` }),
      h('button', { type: 'button', class: 'quiet', 'aria-label': 'Cancel reply', onclick: () => {
        S.replyTo = null; saveDraft(); renderComposer(); } }, 'Cancel'));
  }
  renderImages();
  autoGrow();
  requestAnimationFrame(() => autoGrow());
}

// Above a short keyboard (data-kb-fit) the reply preview and the image strip give way to this one line
// (QA on Task #13: a staged image or a quote pushed Send under the keyboard). They return when it closes.
function renderFitChip() {
  const n = S.staged.length;
  const reply = S.replyTo ? (S.replyTo.pending ? `Replying to message #${S.replyTo.id}`
    : `Replying to ${S.replyTo.sender ? S.replyTo.sender.display_name : 'a message'}`) : '';
  const text = [reply, n ? `${n} image${n === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ');
  const chip = $('compose-fit');
  chip.textContent = text;
  chip.hidden = !text;
}

// --- group chats: routing hint and @mention autocomplete ------------------------------------

// "Default: @dario" (no mention: the leader gets it), "To: @alpha @beta", "Notifies @human · no agent woken", or no recipient at all.
function renderRoute() {
  const el = $('compose-route');
  if (S.conv && S.conv.kind === 'human_dm') {
    const peer = convHumanPeer(S.conv);
    const mentions = B.extractMentions($('compose-body').value);
    const knownHuman = new Set([peer?.handle?.toLowerCase(), viewer().handle?.toLowerCase()].filter(Boolean));
    const hasAgentAttempt = mentions.some((handle) => !knownHuman.has(handle));
    clear(el);
    if (hasAgentAttempt) {
      el.hidden = false;
      el.dataset.route = 'human_dm_no_agents';
      el.dataset.tip = "Agents are never members of direct messages between people";
      el.append(h('span', { class: 'route-label', text: "Agents can't see this chat" }));
    } else {
      el.hidden = true;
      delete el.dataset.route;
      delete el.dataset.tip;
    }
    return;
  }
  if (!inGroup()) { el.hidden = true; clear(el); return; }
  const g = groupInfo();
  const humans = groupHumans(S.conv);
  const replyHandle = S.replyTo && !S.replyTo.pending && S.replyTo.sender && S.replyTo.sender.kind === 'agent'
    ? S.replyTo.sender.handle : null;
  const r = B.groupRoute($('compose-body').value, g.members, g.leaderId, replyHandle, humans);
  const role = S.conv.kind === 'task' ? 'task leader' : 'project manager';
  clear(el);
  el.hidden = false;
  el.dataset.route = r.kind;
  if (r.kind === 'mentions') {
    el.append(h('span', { class: 'route-label', text: 'To:' }), ...r.targets.map((t) => h('span', { class: 'route-who', text: '@' + t.handle })));
    if (r.humanTargets.length) {
      el.append(h('span', { class: 'route-label', text: '· notifies' }),
        ...r.humanTargets.map((t) => h('span', { class: 'route-who', text: '@' + t.handle })));
    }
    el.dataset.tip = `Mentioned agents receive this message (${r.targets.map((t) => t.display_name).join(', ')})`
      + (r.humanTargets.length ? `; notifies ${r.humanTargets.map((t) => t.display_name).join(', ')}` : '');
  } else if (r.kind === 'human_mentions') {
    el.append(h('span', { class: 'route-label', text: 'Notifies' }),
      ...r.humanTargets.map((t) => h('span', { class: 'route-who', text: '@' + t.handle })),
      h('span', { class: 'route-label', text: '· no agent woken' }));
    el.dataset.tip = `Notifies ${r.humanTargets.map((t) => t.display_name).join(', ')}; no agent is woken`;
  } else if (r.kind === 'leader') {
    el.append(h('span', { class: 'route-label', text: 'Default:' }), h('span', { class: 'route-who', text: '@' + r.leader.handle }));
    el.dataset.tip = `Without an @mention, ${r.leader.display_name} (the ${role}) receives this message`;
  } else {
    el.append(h('span', { class: 'route-label', text: 'No recipient:' }), h('span', { text: '@mention an agent or person' }));
    el.dataset.tip = `No ${role} to fall back on: mention an agent or person, or the message is only posted`;
  }
  if (r.unknown.length) el.append(h('span', { class: 'route-unknown', text: r.unknown.map((x) => '@' + x).join(' ') + ' not in this chat' }));
}

function updateMention() {
  const ta = $('compose-body');
  if (!inGroup() || ta.selectionStart !== ta.selectionEnd) { closeMention(); return; }
  const q = B.mentionQuery(ta.value, ta.selectionStart);
  const items = q ? B.mentionCandidates(groupInfo().members, q.query, null,
    { agentById, humans: groupHumans(S.conv), selfId: viewer().id }) : [];
  if (!q || !items.length) { closeMention(); return; }
  const prev = S.mention.open && S.mention.items[S.mention.sel] ? S.mention.items[S.mention.sel].handle : null;
  S.mention = { open: true, items, q, sel: Math.max(0, items.findIndex((p) => p.handle === prev)) };
  renderMention();
}

function renderMention() {
  const top = $('mention-list').scrollTop;                // a rebuild keeps the list where it was
  const list = clear($('mention-list'));
  const ta = $('compose-body');
  const m = S.mention;
  list.hidden = !m.open;
  if (!m.open) {
    ta.removeAttribute('aria-activedescendant');
    ta.removeAttribute('aria-controls');
    $('mention-status').textContent = '';
    return;
  }
  const g = groupInfo();
  m.items.forEach((p, i) => {
    const isHuman = p.kind === 'owner' || p.kind === 'guest';
    const live = isHuman ? p : (agentById(p.id) || p);
    list.append(h('li', { id: 'mention-opt-' + i, role: 'option', class: 'mention-item', 'aria-selected': String(i === m.sel),
      'data-handle': p.handle,
      onpointerdown: (ev) => { ev.preventDefault(); pickMention(i); },
      onmousemove: () => { if (m.sel !== i) { m.sel = i; renderMention(); } } },
    avatar(p, 'xs', { status: isHuman ? null : presenceDot(live) }),
    h('span', { class: 'mention-name', text: p.display_name }),
    h('span', { class: 'mention-handle', text: '@' + p.handle }),
    isHuman ? h('span', { class: 'pill mention-role-pill', text: p.kind === 'owner' ? 'Owner' : 'Guest' }) : loadBadges(live),
    !isHuman && p.id === g.leaderId ? h('span', { class: 'mention-tag', text: S.conv.kind === 'task' ? 'leader' : 'manager' }) : null));
  });
  ta.setAttribute('aria-controls', 'mention-list');
  ta.setAttribute('aria-activedescendant', 'mention-opt-' + m.sel);
  list.scrollTop = top;
  // Keep the highlighted member in view (arrow keys wrap through a long list); only the list scrolls.
  const opt = list.children[m.sel];
  if (opt && opt.offsetTop < list.scrollTop) list.scrollTop = opt.offsetTop - 4;
  else if (opt && opt.offsetTop + opt.offsetHeight > list.scrollTop + list.clientHeight) {
    list.scrollTop = opt.offsetTop + opt.offsetHeight - list.clientHeight + 4;
  }
  const n = m.items.length;
  const hasHumans = m.items.some((p) => p.kind === 'owner' || p.kind === 'guest');
  const noun = hasHumans ? (n === 1 ? 'member' : 'members') : (n === 1 ? 'agent' : 'agents');
  const text = `${n} ${noun} to mention, ${m.items[m.sel].display_name} selected`;
  if ($('mention-status').textContent !== text) $('mention-status').textContent = text;
}

function insertComposerMention(handle) {
  if (!handle) return;
  const ta = $('compose-body');
  if ($('composer').hidden) return;
  const before = ta.value.slice(0, ta.selectionStart ?? ta.value.length);
  const prefix = before && !/\s$/.test(before) ? ' ' : '';
  B.insertAtSelection(ta, `${prefix}@${handle} `);
  closeMention();
  saveDraft();
  autoGrow();
  renderImages();
  renderRoute();
  ta.focus();
}

function pickMention(i) {
  const m = S.mention;
  const p = m.items[i];
  if (!p || !m.q) return;
  const ta = $('compose-body');
  const r = B.applyMention(ta.value, m.q, p.handle);
  ta.value = r.text;
  ta.focus();
  ta.setSelectionRange(r.caret, r.caret);
  closeMention();
  saveDraft();
  autoGrow();
  renderImages();
  renderRoute();
}

function closeMention() {
  if (!S.mention.open && $('mention-list').hidden) return;
  S.mention = { open: false, items: [], sel: 0, q: null };
  renderMention();
}

// Insert "[Attachment #id: name]" at the active editor caret (main composer or open inline comment).
function insertAttachmentRefIntoEditor(refText) {
  const compose = $('compose-body');
  const le = S.lastEditable;
  const useComment = !!(le && le !== compose && le.isConnected && le.offsetParent !== null && !le.disabled && !le.readOnly);
  const target = useComment ? le : compose;
  if (!target || target.disabled || target.readOnly) return;
  B.insertAtSelection(target, refText);
  if (target === compose) {
    autoGrow();
    saveDraft();
    renderImages();
  } else {
    target.dispatchEvent(new Event('input', { bubbles: true }));
  }
}

function insertAttachmentRef(item) {
  if (!item || !item.image) return;                          // still uploading
  insertAttachmentRefIntoEditor(item.raw || B.attachmentRef(item.image, item.name));
}

function setAttachTip(text) {
  $('compose-attach-tip').setAttribute('data-tip', text);
  $('compose-attach').setAttribute('aria-label', text);
}

function maxAttachments() {
  return (S.board && S.board.settings && S.board.settings.max_attachments_per_message) || 8;
}

function setComposeError(text, opts) {
  const msg = text ? String(text) : '';
  $('compose-error').textContent = msg;
  const wrap = $('compose-error-wrap');
  if (wrap) wrap.hidden = !msg;
  S.composeErrorKind = msg ? (opts?.kind || null) : null;
}

$('compose-error-dismiss')?.addEventListener('click', () => {
  setComposeError('');
  focusComposer();
});

// Check metadata only. A temporary network error must preserve the draft.
async function checkRestoredAttachment(item, img) {
  if ((img && !img.isConnected) || item.checking || item.removed) return;
  const signal = S.session.signal;
  item.checking = true;
  let status = 0;
  try {
    const url = '/api/v1/attachments/' + Number(item.image.id) + '?metadata=1';
    const response = await fetch(passiveRead(url), { credentials: 'same-origin', cache: 'no-store', signal });
    status = response.status;
  } catch (_e) { /* leave the staged attachment intact */ }
  item.checking = false;
  if (signal.aborted || item.removed || !S.staged.includes(item)) return;
  if (status === 401 && S.me) {
    showLogin(isGuest());
    return;
  }
  if (status === 404 || status === 410) {
    item.removed = true;
    S.staged.splice(S.staged.indexOf(item), 1);
    removeFromStoredDraft(item.draftKey, item.image.id);
    setComposeError(item.name + ' is no longer on the server and was removed from the draft.');
  } else if (img) {
    item.broken = true;
  }
  renderImages();
}

// Images: the DM agent must accept them; in a group chat every recipient of this message must.
function attachmentsAllowed(kind) {
  if (!S.conv || S.conv.read_only) return false;
  if (S.conv.kind === 'human_dm') return !isGuest() || S.conv.id != null;
  const accepts = (agent) => agent && agent.presence && agent.presence.capabilities && agent.presence.capabilities[kind] === true;
  // Guest snapshots omit agent capabilities. The shared upload route validates the chat grant.
  if (isGuest()) return inGroup() && !S.conv.read_only;
  if (!inGroup()) return accepts(recipientAgent());
  const g = groupInfo();
  const replyHandle = S.replyTo && !S.replyTo.pending && S.replyTo.sender && S.replyTo.sender.kind === 'agent'
    ? S.replyTo.sender.handle : null;
  const r = B.groupRoute($('compose-body').value, g.members, g.leaderId, replyHandle, groupHumans(S.conv));
  if (r.kind === 'human_mentions') return true;
  return r.targets.length > 0 && r.targets.every((t) => accepts(agentById(t.id)));
}

function stagedControls(root) {
  return Array.from(root.querySelectorAll('button:enabled, [role="button"]:not(button)'))
    .filter((control) => control.getClientRects().length);
}

$('compose-attachments').addEventListener('keydown', (ev) => {
  if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
  if (ev.key === 'ArrowUp') { enterThread(ev); return; }
  if (ev.key === 'ArrowDown' || ev.key === 'Escape') {
    ev.preventDefault(); ev.stopPropagation(); focusComposer(); return;
  }
  if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
  const controls = stagedControls(ev.currentTarget);
  const index = controls.indexOf(ev.target);
  if (index < 0) return;
  ev.preventDefault();
  controls[index + (ev.key === 'ArrowLeft' ? -1 : 1)]?.focus();
});

// When a control disappears, prefer another action on the same chip, then a neighbour.
function restoreStagedFocus(strip, oldChip, oldControl, oldIndex) {
  const chips = Array.from(strip.children);
  const sameChip = chips.find((node) => node.dataset.upload === oldChip.dataset.upload);
  if (sameChip) {
    const controls = stagedControls(sameChip);
    const target = controls.find((node) => node.className === oldControl.className) || controls.at(-1);
    if (target) { target.focus(); return; }
  }
  const next = chips.slice(oldIndex).flatMap(stagedControls)[0];
  const target = next || chips.slice(0, oldIndex).flatMap(stagedControls).at(-1);
  if (target) target.focus(); else focusComposer();
}

function stagedImageChip(item, existing) {
  const chip = existing || h('div', { class: 'staged-image', 'data-upload': item.token },
    h('button', { type: 'button', class: 'remove', onclick: () => removeStaged(item) }, '×'));
  let tile;
  if (!item.image) {
    tile = h('span', { class: 'staged-uploading', tabindex: '0',
      'data-tip': 'Uploading\u2026 \u00b7 Right-click for actions', text: 'Uploading…' });
    const openMenu = (ev) => openAttachMenu(ev, { image: null, name: item.name, stagedItem: item, anchorEl: tile });
    tile.addEventListener('contextmenu', openMenu);
    tile.addEventListener('keydown', (ev) => {
      if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openMenu(ev);
    });
  } else if (item.broken) {
    tile = h('button', { type: 'button', class: 'staged-uploading staged-retry', 'data-tip': `${item.name} could not be loaded`,
      onclick: () => { item.broken = false; renderImages(); } }, 'Could not load. Retry');
  } else {
    tile = thumb(item.image, { onError: item.restored ? (img) => checkRestoredAttachment(item, img) : null });
    tile.dataset.attachmentId = String(item.image.id);
    tile.dataset.tip = 'Click to zoom \u00b7 Right-click for actions \u00b7 Middle-click to insert';
    const openMenu = (ev) => openAttachMenu(ev, { image: item.image, name: item.name, stagedItem: item, anchorEl: tile });
    tile.addEventListener('contextmenu', openMenu);
    tile.addEventListener('keydown', (ev) => {
      if (ev.key === 'ContextMenu' || (ev.shiftKey && ev.key === 'F10')) openMenu(ev);
    });
    B.bindMiddleClick(tile, () => insertAttachmentRef(item));
  }
  if (existing) chip.firstElementChild.replaceWith(tile); else chip.prepend(tile);
  if (item.image) chip.dataset.attachmentId = item.image.id;
  chip.lastElementChild.setAttribute('aria-label', (item.image ? 'Remove ' : 'Cancel uploading ') + item.name);
  return chip;
}

// Keep live controls attached while a different upload changes. Both the image
// viewer and native Space activation refer to the original DOM node.
const stagedViews = new WeakMap();
function stagedChip(item) {
  let view = stagedViews.get(item);
  // Rebuild from current progress when an in-flight draft is reopened.
  if (view && !view.chip.isConnected) view = null;
  if (!view || view.image !== item.image || view.error !== item.error || view.broken !== item.broken
      || view.retry !== item.retry || view.restored !== item.restored) {
    const existing = view?.chip;
    const chip = item.fileKind || isFileAttachment(item.image)
      ? fileChip(item.image || { filename: item.name }, item, existing)
      : stagedImageChip(item, existing);
    view = { chip, image: item.image, error: item.error, broken: item.broken, retry: item.retry, restored: item.restored };
    stagedViews.set(item, view);
  }
  view.chip.lastElementChild.disabled = S.sending;
  return view.chip;
}

function renderImages() {
  const images = attachmentsAllowed('images');
  const files = attachmentsAllowed('files');
  const allowed = images || files;
  const blockedFile = !files && S.staged.some((item) => item.fileKind || isFileAttachment(item.image));
  const blockedImage = !images && S.staged.some((item) => !item.fileKind && !isFileAttachment(item.image));
  const limit = B.mbLabel(fileLimit());
  const group = inGroup();
  const humanDmPendingGuest = S.conv?.kind === 'human_dm' && !allowed && isGuest() && S.conv.id == null;
  const note = $('compose-image-note');
  const attach = $('compose-attach');
  // aria-disabled keeps the control focusable, so keyboard and touch users still get the tooltip.
  attach.setAttribute('aria-disabled', String(!allowed || S.sending));
  let tip = humanDmPendingGuest
    ? 'Send a first message before attaching images or files'
    : (group ? 'Text only: every recipient must accept images' : 'Text only: this agent does not accept images');
  if (files) tip = 'Attach ' + (images ? 'images or files' : 'files') + ' (.bundle, .patch, .txt, up to ' + limit + ')';
  else if (images) tip = 'Attach image (up to ' + B.mbLabel(B.attachmentLimit(S.board && S.board.settings)) + ')';
  setAttachTip(tip);
  note.hidden = !(S.conv && (blockedFile || blockedImage));
  const blockedKind = blockedFile ? 'files' : 'images';
  note.textContent = group
    ? 'A recipient of this message does not accept ' + blockedKind + '. Remove them or change the @mentions.'
    : 'This agent does not accept ' + blockedKind + ' right now. Remove them or send when it does.';
  const strip = $('compose-attachments');
  const oldControl = document.activeElement;
  const oldChip = strip.contains(oldControl) && oldControl.closest('[data-upload]');
  const oldIndex = oldChip ? Array.from(strip.children).indexOf(oldChip) : -1;
  const chips = S.staged.map(stagedChip);
  for (const child of Array.from(strip.children)) {
    if (!chips.includes(child)) child.remove();
  }
  chips.forEach((chip, i) => {
    const here = strip.children.item(i);
    if (chip !== here) strip.insertBefore(chip, here);
  });
  $('compose-send').disabled = S.sending || S.staged.some((item) => !item.image || (item.checking && isFileAttachment(item.image))) || (blockedFile || blockedImage)
    || !($('compose-body').value.trim() || S.staged.length);
  renderFitChip();
  if (oldChip && (!oldControl.isConnected || oldControl.disabled)) restoreStagedFocus(strip, oldChip, oldControl, oldIndex);
}

function removeStaged(item) {
  item.removed = true;
  item.upload?.abort();
  const index = S.staged.indexOf(item);
  if (index >= 0) S.staged.splice(index, 1);
  if (S.composeErrorKind === 'limit' && S.staged.length < maxAttachments()) setComposeError('');
  saveDraft();
  renderImages();
}

function fileLimit() {
  return (S.board && S.board.settings && S.board.settings.max_file_attachment_bytes) ?? 2097152;
}

function uploadFile(item, signal) {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    xhr.open('POST', item.path);
    xhr.responseType = 'json';
    xhr.timeout = 90000;
    xhr.setRequestHeader('X-Filename', encodeURIComponent(item.name));
    xhr.setRequestHeader('Content-Type', FILE_MIMES[item.ext]);
    const update = (percent) => {
      if (signal.aborted || item.removed) return;
      item.progress = percent;
      const chip = $('compose-attachments').querySelector('[data-upload="' + item.token + '"]');
      const bar = chip && chip.querySelector('.file-progress');
      if (bar) showUploadProgress(bar, item);
    };
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && e.total) update(Math.floor(100 * e.loaded / e.total));
    };
    xhr.upload.onload = () => update(100);
    xhr.onload = () => xhr.status === 200 && xhr.response && xhr.response.attachment
      ? resolve(xhr.response) : reject(Object.assign(new Error('Upload failed'), { status: xhr.status }));
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new Error('Upload failed'));
    signal.addEventListener('abort', abort, { once: true });
    xhr.onloadend = () => signal.removeEventListener('abort', abort);
    try {
      xhr.send(item.file);
    } catch (e) {
      signal.removeEventListener('abort', abort);
      reject(e);
    }
  });
}

async function startUpload(item) {
  const signal = S.session.signal;
  const upload = item.upload = new AbortController();
  item.progress = 0;
  item.error = '';
  item.retry = false;
  trackUpload(item);
  renderImages();
  try {
    const result = item.fileKind ? await uploadFile(item, anySignal([signal, upload.signal]))
      : await api('POST', item.path, item.file, { 'X-Filename': encodeURIComponent(item.name) }, { signal: upload.signal });
    if (signal.aborted || item.removed) return;
    item.image = result.attachment;
    if (S.composeErrorKind === 'limit') setComposeError('');
    if (draftKey() === item.draftKey) {
      if (!S.staged.includes(item)) S.staged.push(item);
      saveDraft();
    } else addToStoredDraft(item.draftKey, item);
  } catch (e) {
    if (signal.aborted || item.removed) return;
    if (item.fileKind) {
      item.error = e.status === 415 ? 'Only .bundle, .patch and .txt files'
        : e.status === 413 ? 'Larger than the ' + B.mbLabel(fileLimit()) + ' limit' : 'Upload failed';
      item.retry = item.error === 'Upload failed';
    } else if (S.staged.includes(item)) {
      S.staged.splice(S.staged.indexOf(item), 1);
      setComposeError(e.message);
    }
  } finally {
    item.upload = null;
    if (!signal.aborted) {
      untrackUpload(item);
      if (draftKey() === item.draftKey) renderImages();
    }
  }
}

function stageImages(files) {
  if (!S.conv || S.conv.read_only || S.sending) return;
  const settings = S.board.settings || {};
  const max = maxAttachments();
  setComposeError('');
  if (S.staged.length + files.length > max) {
    setComposeError('You can attach up to ' + max + ' attachments.', { kind: 'limit' });
    return;
  }
  const path = '/api/v1/attachments' + (isGuest() ? '?conversation_id=' + S.conv.id : '');
  for (const file of files) {
    const ext = file.name.includes('.') ? file.name.split('.').pop().toLowerCase() : '';
    const known = Object.hasOwn(FILE_MIMES, ext);
    const declaredImage = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'].includes(file.type);
    const fileKind = !declaredImage && (known || !(/^image\//.test(file.type) || /^(png|jpe?g|webp|gif)$/.test(ext)));
    if (!attachmentsAllowed(fileKind ? 'files' : 'images')) {
      setComposeError(fileKind ? 'This recipient does not accept files.' : 'Image sending is disabled for this recipient (text only).');
      continue;
    }
    const item = { name: file.name, token: clientId(), draftKey: draftKey(), file, ext, fileKind, path };
    if (fileKind) {
      if (!known) item.error = 'Only .bundle, .patch and .txt files';
      else if (file.size > fileLimit()) item.error = 'Larger than the ' + B.mbLabel(fileLimit()) + ' limit';
    } else {
      const limit = B.attachmentLimit(settings);
      if (!file.size) { setComposeError(file.name + ' is empty.'); continue; }
      if (file.size > limit) { setComposeError(file.name + ' exceeds the ' + B.mbLabel(limit) + ' attachment limit.'); continue; }
    }
    S.staged.push(item);
    if (item.error) renderImages();
    else startUpload(item);
  }
}

// In-flight uploads per draft key, so a placeholder survives switching chats and back.
function trackUpload(item) {
  if (!S.pendingUploads.has(item.draftKey)) S.pendingUploads.set(item.draftKey, new Set());
  S.pendingUploads.get(item.draftKey).add(item);
}

function untrackUpload(item) {
  const set = S.pendingUploads.get(item.draftKey);
  if (!set) return;
  set.delete(item);
  if (!set.size) S.pendingUploads.delete(item.draftKey);
}

$('compose-attach').addEventListener('click', () => {
  const attach = $('compose-attach');
  if (attach.getAttribute('aria-disabled') === 'true') {
    attach.focus();                       // shows the tooltip
    if (!attachmentsAllowed('images') && !attachmentsAllowed('files')) {
      const note = $('compose-image-note');   // touch screens have no hover: say it in the composer too
      note.textContent = (S.conv?.kind === 'human_dm' && isGuest() && S.conv.id == null)
        ? 'Send a first message before attaching images or files'
        : (inGroup() ? 'Text only: every recipient must accept images' : 'Text only: this agent does not accept images');
      note.hidden = false;
    }
    return;
  }
  $('compose-files').click();
});
$('compose-files').addEventListener('change', (ev) => { stageImages(Array.from(ev.target.files)); ev.target.value = ''; });
$('composer').addEventListener('paste', (ev) => {
  const files = Array.from(ev.clipboardData.files);
  if (files.length) { ev.preventDefault(); stageImages(files); }
});
$('composer').addEventListener('dragover', (ev) => { if (ev.dataTransfer.types.includes('Files')) ev.preventDefault(); });
$('composer').addEventListener('drop', (ev) => {
  const files = Array.from(ev.dataTransfer.files);
  if (files.length) { ev.preventDefault(); stageImages(files); }
});
$('compose-body').addEventListener('input', () => { saveDraft(); autoGrow(); renderImages(); renderRoute(); updateMention(); });
$('compose-body').addEventListener('click', updateMention);
$('compose-body').addEventListener('keyup', (ev) => {
  if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) updateMention();
});
$('compose-body').addEventListener('blur', () => setTimeout(() => {
  if (document.activeElement !== $('compose-body')) closeMention();
}, 120));
$('compose-mode').addEventListener('keydown', (ev) => {
  const seg = $('compose-mode');
  const modes = S.composeModes || [];
  if (modes.length < 2) return;
  const focused = seg.contains(document.activeElement) ? document.activeElement.closest('[data-mode]') : null;
  if (ev.key === 'Enter' || ev.key === ' ') {
    if (focused && modes.includes(focused.dataset.mode)) {
      ev.preventDefault();
      pickMode(focused.dataset.mode, true);
    }
    return;
  }
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(ev.key)) return;
  ev.preventDefault();
  const curMode = focused ? focused.dataset.mode : S.composeMode;
  const cur = modes.includes(curMode) ? modes.indexOf(curMode) : 0;
  const step = ev.key === 'ArrowLeft' || ev.key === 'ArrowUp' ? -1 : 1;
  const next = modes[Math.max(0, Math.min(modes.length - 1, cur + step))];
  if (next === 'steer') {
    seg.querySelector('[data-mode="steer"]')?.focus();
  } else {
    pickMode(next, true);
  }
});
window.addEventListener('resize', () => {
  autoGrow();
  if (commentsUI) commentsUI.growVisibleInputs();
});

$('compose-body').addEventListener('keydown', (ev) => {
  if (ev.isComposing || ev.keyCode === 229) return;
  // @mention list: arrows move, Tab or Enter picks, Escape closes (Ctrl+Enter still sends).
  if (S.mention.open && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
    const n = S.mention.items.length;
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      S.mention.sel = (S.mention.sel + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
      renderMention();
      return;
    }
    if ((ev.key === 'Enter' || ev.key === 'Tab') && !ev.shiftKey) { ev.preventDefault(); pickMention(S.mention.sel); return; }
    if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeMention(); return; }
  }
  // Task #161: plain Esc exits insert mode on desktop (after @mention closes and outside IME composition).
  if (ev.key === 'Escape' && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey && !isPhoneViewport()) {
    ev.preventDefault();
    ev.currentTarget.blur();
    return;
  }
  if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
    closeMention();
    ev.preventDefault();
    if (!$('compose-send').disabled) $('composer').requestSubmit();
    return;
  }
  const box = ev.currentTarget;
  if (ev.key === 'ArrowUp' && !ev.shiftKey && !ev.altKey && !ev.ctrlKey && !ev.metaKey
      && box.selectionStart === 0 && box.selectionEnd === 0) {
    const last = stagedControls($('compose-attachments')).at(-1);
    if (last) { ev.preventDefault(); last.focus(); }
    else enterThread(ev);
  }
});

function clientId() {
  return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2);
}

$('composer').addEventListener('submit', (ev) => {
  ev.preventDefault();
  if ($('compose-send').disabled || !S.conv || S.conv.read_only) return;
  closeMention();
  const group = inGroup();
  const humanDm = S.conv.kind === 'human_dm';
  const peer = humanDm ? convHumanPeer(S.conv) : null;
  const agent = (group || humanDm) ? null : recipientAgent();
  if (humanDm ? !peer : (!group && !agent)) return;
  // Sending the same text again after a failure retries that message (same client id).
  const failed = S.optimistic.find((x) => x.local === 'send_failed' && x.body === $('compose-body').value && !S.staged.length
    && (group ? x.group && x.conversation_id === S.conv.id : humanDm ? x.human_dm && x.human_id === peer.id : x.agent_id === agent.id));
  if (failed) { retrySend(failed); return; }
  // A group message routes by @mention/leader; a human DM targets its person; an agent DM names its agent.
  const entry = Object.assign(baseEntry(composeMode()), group
    ? { group: true, recipient: null, agent_id: null }
    : humanDm
      ? { human_dm: true, human_id: peer.id, recipient: { id: peer.id, kind: peer.kind, display_name: peer.display_name }, agent_id: null }
      : { recipient: { id: agent.id, kind: 'agent', display_name: agent.display_name }, agent_id: agent.id });
  S.optimistic.push(entry);
  if (S.win.hasAfter) showLatest();          // reading an older window: the sent message belongs at the tail
  sendEntry(entry);
  if (entry.mode === 'steer') {
    S.composeMode = 'queue';
    S.draftMode = null;
    renderModeToggle();
  }
});

// The fields every optimistic send shares.
function baseEntry(mode) {
  return {
    local: 'sending', id: null, client_msg_id: clientId(), client_sent_at: now(), body: $('compose-body').value,
    attachment_ids: S.staged.map((item) => item.image.id), attachments: S.staged.map((item) => item.image),
    mode, reply_to_id: S.replyTo ? S.replyTo.id : null,
    reply_to: S.replyTo ? { id: S.replyTo.id, sender_name: S.replyTo.sender ? S.replyTo.sender.display_name : '',
      excerpt: B.plainExcerpt(S.replyTo.body || attachmentExcerpt(S.replyTo.attachments)).slice(0, 160) } : null,
    created_at: now(), sender: { id: S.me.principal_id, kind: isGuest() ? 'guest' : 'owner', display_name: S.me.display_name || 'You' },
    conversation_id: S.conv.id, draftKey: draftKey(),
  };
}

async function sendEntry(entry) {
  allowDisplayedThreadRead();
  const thread = S.conv, readLimit = thread?.mentionReadLimit;
  entry.local = 'sending';
  S.sending = true;
  renderMessages({ toBottom: true });
  renderImages();
  const payload = { body: entry.body, mode: entry.mode, attachment_ids: entry.attachment_ids,
    client_msg_id: entry.client_msg_id, client_sent_at: entry.client_sent_at };
  try {
    // Group chats post to the conversation; existing human DMs post to conversation; new DMs post to recipient.
    const r = entry.reply_to_id
      ? await api('POST', `/api/v1/messages/${entry.reply_to_id}/reply`, payload)
      : entry.group ? await api('POST', `/api/v1/conversations/${entry.conversation_id}/messages`, payload)
        : entry.human_dm
          ? (entry.conversation_id != null
            ? await api('POST', `/api/v1/conversations/${entry.conversation_id}/messages`, payload)
            : await api('POST', '/api/v1/messages', Object.assign({ to: entry.human_id }, payload)))
          : await api('POST', '/api/v1/messages', Object.assign({ to: entry.agent_id }, payload));
    S.optimistic.splice(S.optimistic.indexOf(entry), 1);
    // Clear the composer and the draft only after the server accepted the message.
    if (store && entry.draftKey) {
      const convKey = store.drafts.key({ convId: r.message.conversation_id });
      store.drafts.migrate(entry.draftKey, convKey);
    }
    const targetId = entry.human_dm ? entry.human_id : entry.agent_id;
    const sameConv = S.conv && ((S.conv.id != null && S.conv.id === r.message.conversation_id)
      || (S.conv.pendingTo && S.conv.pendingTo.id === targetId));
    if (sameConv && $('compose-body').value === entry.body) {
      $('compose-body').value = '';
      $('draft-hint').textContent = '';
      S.staged = [];
      S.replyTo = null;
      if (S.composeErrorKind === 'limit') setComposeError('');
    }
    if (entry.mode === 'steer' && S.composeMode === 'steer') {
      S.composeMode = 'queue';
      S.draftMode = null;
      renderModeToggle();
    }
    S.sending = false;
    // The message is accepted; a failed list refresh must not turn it into "Not sent".
    try { if (await loadConvs()) renderConvList(); } catch (_e) { schedule({ convs: true }); }
    if (!entry.group && (entry.agent_id != null || entry.human_id != null) && r.message && r.message.conversation_id != null) {
      const from = entry.human_dm ? { type: 'human', id: entry.human_id } : { type: 'agent', id: entry.agent_id };
      const to = { type: 'conv', id: r.message.conversation_id };
      if (chatTabs) chatTabs.replace(from, to);
      if (jumplist) jumplist.replace(from, to);
      if (MOD.recent && activeChatTabKey === MOD.recent.viewKey(from)) activeChatTabKey = MOD.recent.viewKey(to);
    }
    if (sameConv && S.conv === thread && S.conv.id == null) {
      S.conv.id = r.message.conversation_id;
      S.conv.pendingTo = null;
      S.view.selectedConvId = S.conv.id;
      S.view.pendingAgentId = null;
      S.view.pendingHumanId = null;
      saveView();
      syncOpenConv();
    }
    renderChatTabs();
    if (sameConv) await refreshAfterSend(thread, readLimit);
  } catch (e) {
    const code = e.data && e.data.error;
    if (entry.human_dm && (code === 'no_shared_scope' || code === 'recipient_not_admitted' || code === 'no_recipient')) {
      const idx = S.optimistic.indexOf(entry);
      if (idx >= 0) S.optimistic.splice(idx, 1);
      S.sending = false;
      if (S.conv === thread) {
        S.conv.read_only = true;
        S.conv.read_only_reason = code === 'recipient_not_admitted' ? 'recipient_inactive' : 'no_shared_scope';
        renderThreadHeader();
      }
      saveDraft();
      setComposeError('');
      schedule({ convs: true, people: true });
      renderMessages({ toBottom: true });
      return;
    }
    entry.local = 'send_failed';
    entry.local_error = e.status ? e.message : 'network error';
    S.sending = false;
    setComposeError(`Not sent: ${entry.local_error}. Your text is still in the box.`);
    renderMessages({ toBottom: true });
  } finally {
    S.sending = false;
    renderComposer();
  }
}

function retrySend(entry) {
  setComposeError('');
  sendEntry(entry);
}

function discardSend(entry) {
  S.optimistic.splice(S.optimistic.indexOf(entry), 1);
  setComposeError('');
  renderMessages({});
}

// =============================================================================
// Projects and tasks
// =============================================================================

function activeProject() {
  const list = (S.board && S.board.projects) || [];
  return list.find((p) => p.id === (S.view && S.view.activeProjectId)) || null;
}

function findTask(id) {
  for (const p of (S.board.projects || [])) {
    const t = p.tasks.find((x) => x.id === id);
    if (t) return t;
  }
  return null;
}

function stateLabel(list, key) { const f = list.find((x) => x[0] === key); return f ? f[1] : key; }

function projectPill(status) {
  if (!status) return null;
  const cls = { active: 'ok', paused: 'warn', completed: 'info' }[status] || '';
  return h('span', { class: 'pill ' + cls, text: stateLabel(PROJECT_STATES, status) });
}

function taskStatusCls(status) {
  return { planning: 'plan', in_progress: 'info', in_review: 'info', blocked: 'bad', done: 'ok' }[status] || '';
}

// --- Stage 4C: project and task group chats --------------------------------------------------

async function openGroupChat(convId) {
  if (convId == null) {
    toast('This chat is not ready yet. Try again in a moment.', 'bad');
    schedule({ convs: true });
    return;
  }
  if (!S.convs.some((c) => c.id === convId)) {
    const navBefore = S.navigation;
    let fetched = null;
    try { fetched = await fetchConvById(convId); } catch (e) { if (e.name === 'AbortError') return; }
    if (S.navigation !== navBefore) return;
    if (!fetched) {
      toast('This chat is not ready yet. Try again in a moment.', 'bad');
      schedule({ convs: true });
      return;
    }
  }
  openConv(convId, { user: true, reveal: true });     // explicit, from Projects: a hidden project comes back
}

// A chat button for a project or task: the chat icon, an optional label and the unread count.
function chatButton(convId, name, opts) {
  if (isGuest() && !S.convs.some((c) => c.id === convId) && !(convId != null && S.convArchive.archived_count > 0)) return null;
  const o = opts || {};
  const c = convId != null ? S.convs.find((x) => x.id === convId) : null;
  const unread = c ? B.ownerUnread(c, S.view) : 0;
  const label = `Open the ${name} chat` + (unread ? `, ${unread} unread` : '');
  return h('button', { type: 'button', class: (o.cls || 'ghost') + ' chat-btn' + (unread ? ' has-unread' : ''),
    'aria-label': o.text ? null : label, 'data-tip': o.title || label, disabled: convId == null, 'data-conv-id': convId,
    onclick: (ev) => { ev.stopPropagation(); openGroupChat(convId); } },
  icon('chat', 16), o.text ? h('span', { text: o.text }) : null,
  unread ? h('span', { class: 'count-badge', 'aria-hidden': o.text ? null : 'true', text: unread > 99 ? '99+' : String(unread) }) : null);
}

function taskLeaderId(t) {
  if (t.leader_principal_id != null) return t.leader_principal_id;
  return t.leader ? t.leader.id : null;
}

function projectManager(pm) {
  if (!pm) return h('span', { class: 'person muted', text: 'No manager' });
  return h('span', { class: 'person' }, avatar(pm, 'xs'),
    h('span', { class: 'person-name', 'data-tip': pm.display_name, text: pm.display_name }));
}

function projectMemberRow(project, limit) {
  const members = project.members.filter(p => p.id !== project.pm?.id);
  if (!members.length) return null;
  // A final face fits in the space a +1 badge would take.
  const shown = members.length === limit + 1 ? members : members.slice(0, limit);
  const rest = members.slice(shown.length);
  const hiddenNames = rest.map(p => p.display_name).join(', ');
  return h('span', { class: 'avatar-row' }, shown.map(p => {
    const face = avatar(p, 'xs', { label: p.display_name });
    if (!face.dataset.tip) face.dataset.tip = face.getAttribute('aria-label') || p.display_name;
    return face;
  }), rest.length ? h('span', { class: 'members-more', text: '+' + rest.length,
    role: 'img', 'data-tip': hiddenNames, 'aria-label': rest.length + ' more members: ' + hiddenNames }) : null);
}

function taskCounts(p) {
  if (p.task_counts) return p.task_counts;
  const c = { total: p.tasks.length };
  TASK_STATES.forEach(([k]) => { c[k] = p.tasks.filter((t) => t.status === k).length; });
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

// Keep one mounted notebook. Only the visible project's request can commit to it.
const projectMemory = { cache: new Map(), panel: null, request: null, sequence: 0 };

function cancelMemoryRequest() {
  if (projectMemory.request) projectMemory.request.abort();
  projectMemory.request = null;
  projectMemory.sequence++;
}

function clearProjectMemory() {
  cancelMemoryRequest();
  projectMemory.cache.clear();
  clearRefTipMemoryCache();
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

let projMemoryLoading = false;
function projectMemorySection(p) {
  if (!window.LyraMemoryNotebook || typeof nbSharedAdapters !== 'function') {
    const placeholder = h('section', { class: 'memory-section', 'data-project-id': String(p.id) },
      h('p', { class: 'muted', text: 'Loading project memory\u2026' }));
    if (!projMemoryLoading) {
      projMemoryLoading = true;
      ensureMemoryNotebook().then(() => {
        projMemoryLoading = false;
        const ph = $('projects')?.querySelector('.proj-detail > section.memory-section[data-project-id]');
        const cur = activeProject();
        if (ph && cur && String(cur.id) === ph.dataset.projectId) {
          ph.replaceWith(projectMemorySection(cur));
          syncProjectMemory();
        }
      }, (err) => {
        projMemoryLoading = false;
        const ph = placeholder.isConnected ? placeholder : $('projects')?.querySelector('.proj-detail > section.memory-section[data-project-id]');
        if (ph) renderLazyError(ph, () => {
          const cur = activeProject();
          if (cur && ph.isConnected) ph.replaceWith(projectMemorySection(cur));
        }, err);
      });
    }
    return placeholder;
  }
  let panel = projectMemory.panel;
  if (panel?.id !== p.id) {
    cancelMemoryRequest();
    const mount = h('div');
    const nb = window.LyraMemoryNotebook.mountNotebook(mount, {
      ...nbSharedAdapters(),
      scope: 'project',
      scopeId: p.id,
      title: 'Memory',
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
  clearRefTipMemoryCache(id);
  for (const [pid, item] of projectMemory.cache) {
    if (id == null || id === pid) item.dirty = true;
  }
  if (id == null || id === projectMemory.panel?.id) {
    cancelMemoryRequest();
    syncProjectMemory();
  }
}

async function syncProjectMemory() {
  const mc = getMemoryCitationsState();
  const pending = mc ? mc.jump : null;
  if (pending && (currentTab() !== 'projects' || activeProject()?.id !== pending.project ||
      (!mqWide.matches && S.view.projectView !== 'detail'))) mc.jump = null;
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

// A refresh (an SSE board reload, a saved task) rebuilds the pane: the keyboard stays on the same control of
// the same task (its History, Edit or status select) or the same project card.
function projectsFocusMark(root) {
  const ae = document.activeElement;
  if (!ae || ae === document.body || !root.contains(ae)) return null;
  const task = ae.closest('.task[data-task-id]');
  const card = ae.closest('.proj-card[data-project-id]');
  const projPager = ae.closest('[data-pager-scope="projects-list"]') ? ae.dataset.pagerDir : null;
  return { task: task ? task.dataset.taskId : null, row: ae === task, card: card ? card.dataset.projectId : null,
    pager: ae.closest('[data-task-page-control]')?.dataset.taskPageControl, projPager, filter: ae.dataset.taskFilter,
    act: ae.dataset.act || null, tag: ae.tagName, cls: ae.className, label: ae.textContent };
}

function projectsFocusRestore(root, mark) {
  if (!mark || (document.activeElement && document.activeElement !== document.body)) return;
  if (mark.projPager) { focusListPager(root.querySelector('[data-pager-scope="projects-list"]'), mark.projPager, root.querySelector('.proj-card-main')); return; }
  if (mark.pager) { focusTaskPager(root, mark.pager); return; }
  if (mark.filter) { root.querySelector(`[data-task-filter="${CSS.escape(mark.filter)}"]`)?.focus({ preventScroll: true }); return; }
  const host = mark.task ? root.querySelector(`.task[data-task-id="${CSS.escape(mark.task)}"]`)
    : mark.card ? root.querySelector(`.proj-card[data-project-id="${CSS.escape(mark.card)}"]`) : null;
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
  return h('button', { type: 'button', class: 'add-btn', 'aria-label': label, 'data-tip': disabledWhy || label,
    disabled: !!disabledWhy, onclick }, icon('plus', 18));
}

const paneRenderKeys = new WeakMap();
const TASK_PAGE_SIZE = 10;

function projectTaskList(project, filter) {
  return project.tasks.filter(task => filter === 'all' || task.status === filter).sort(byTaskActivity);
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

function taskPager(project, filter, page, pages, total) {
  const first = (page - 1) * TASK_PAGE_SIZE + 1, last = Math.min(page * TASK_PAGE_SIZE, total);
  function change(next, control) {
    S.view.taskPage = { project: project.id, filter, page: next };
    saveView();
    renderProjects();
    const root = $('projects'), pane = root.querySelector('.proj-detail');
    const offset = pane.querySelector('.proj-toolbar .filters').getBoundingClientRect().top
      - pane.getBoundingClientRect().top - pane.clientTop;
    if (offset < 0) pane.scrollBy({ top: offset, behavior: 'instant' });
    focusTaskPager(root, control);
  }
  function step(next) {
    const forward = next > page, label = forward ? 'Next' : 'Previous', key = forward ? 'next' : 'prev';
    const arrow = icon(forward ? 'chevron' : 'back', 16);
    const words = h('span', { class: 'task-pager-step-text', text: label });
    return h('button', { type: 'button', class: 'filter task-pager-step',
      disabled: next < 1 || next > pages, 'aria-label': label + ' page', 'data-task-page-control': key,
      onclick: () => change(next, key) }, ...(forward ? [words, arrow] : [arrow, words]));
  }
  const numbers = B.pagerSlots(page, pages).map(n => n
    ? h('button', { type: 'button', class: 'filter task-pager-num', 'aria-label': 'Page ' + n,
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

function renderProjects(passive = false) {
  if (!S.board) return;
  const root = $('projects');
  const projects = S.board.projects || [];
  if (S.pendingProjectPageId != null && projects.some((p) => p.id === S.pendingProjectPageId)) {
    const syncId = S.pendingProjectPageId;
    S.pendingProjectPageId = null;
    syncActiveProjectPage(syncId);
  }
  const filter = S.view.projectStatusFilter;
  const p = activeProject();
  const taskDetails = projectDetailsFor(p);
  const signature = JSON.stringify([viewer(), projects, S.view.activeProjectId, filter, S.view.taskStatusFilter,
    taskDetails?.key, taskDetails?.tasks ? Array.from(taskDetails.tasks.keys()) : null, taskDetails?.error,
    S.view.projectView, S.board.favorites, S.board.role_badges, S.board.read_own_ids,
    S.convs.filter(B.isGroup).map(conv => [conv.id, B.ownerUnread(conv, S.view), conv.last?.created_at])]);
  const pageKey = () => signature + ':' + (S.view.taskPage?.page || 1) + ':' + (S.projectsPage || 1);
  if (passive && root.firstElementChild && paneRenderKeys.get(root) === pageKey()) {
    syncProjectMemory();
    syncOpenHistory();
    return;
  }
  const mark = projectsFocusMark(root);
  const oldPanel = projectMemory.panel;
  const memoryFocus = oldPanel && oldPanel.section.contains(document.activeElement) ? document.activeElement : null;
  const memoryScroll = oldPanel?.list.scrollTop;
  const list = document.createDocumentFragment();
  list.append(
    h('div', { class: 'proj-toolbar' }, h('h2', { class: 'pane-title', text: 'Projects' }),
      addButton('New project', () => openProjectDialog(null))),
    h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter projects by status' },
      [['all', 'All']].concat(PROJECT_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
        'aria-pressed': String(filter === k), onclick: () => { S.view.projectStatusFilter = k; S.projectsPage = 1; saveView(); renderProjects(); } }, label))));
  const shown = projects.filter((p) => filter === 'all' || p.status === filter);
  const pagedProjects = B.paginate(shown, S.projectsPage || 1, B.LIST_PAGE_SIZE);
  S.projectsPage = pagedProjects.page;
  if (!shown.length) list.append(h('p', { class: 'list-empty', text: projects.length ? 'No projects with this status.' : isGuest() ? 'No projects are shared with you yet.' : 'No projects yet.' }));
  for (const p of pagedProjects.items) {
    const counts = taskCounts(p);
    const active = S.view.activeProjectId === p.id;
    // The card opens the project (click, or Enter on its main button); the chat button and a
    // middle-click open the project chat.
    const card = h('div', { class: 'proj-card' + (active ? ' active' : ''), 'data-project-id': p.id,
      'data-tip': p.conversation_id != null ? 'Click for tasks · Middle-click for the project chat' : null,
      onclick: () => { S.view.activeProjectId = p.id; S.view.projectView = 'detail'; saveView(); renderProjects(); renderTabs(); trackRecentView(); } },
      h('button', { type: 'button', class: 'proj-card-main', 'aria-current': active ? 'true' : null },
        h('span', { class: 'proj-card-top' }, projectAvatar(p, 'sm'), h('span', { class: 'proj-card-name', 'data-tip': p.name, text: p.name }),
          projectPill(p.status)),
        guestTaskNote(p), countBar(counts),
        h('span', { class: 'proj-card-foot' },
          projectManager(p.pm), projectMemberRow(p, 4),
          h('span', { class: 'project-counts' },
            h('span', { class: 'tnum', text: `${counts.done || 0}/${counts.total - (counts.cancelled || 0)} done` }),
            counts.blocked ? h('span', { class: 'pill warn', text: counts.blocked + ' blocked' }) : null))),
      isGuest() && p.access === 'task' ? null : favorites.button('project', p.id, p.name),
      chatButton(p.conversation_id, `${p.name} project`, { cls: 'icon-btn proj-chat' }));
    if (p.conversation_id != null) B.bindMiddleClick(card, () => openGroupChat(p.conversation_id));
    list.append(card);
  }
  if (pagedProjects.pages > 1) {
    list.append(h('div', { 'data-pager-scope': 'projects-list' },
      listPagerFor(pagedProjects.page, pagedProjects.pages, shown.length, B.LIST_PAGE_SIZE, 'Project pages',
        (p, dir) => {
          S.projectsPage = p;
          renderProjects();
          focusListPager($('projects')?.querySelector('[data-pager-scope="projects-list"]'), dir, $('projects')?.querySelector('.proj-card-main'));
        })));
  }
  const detail = document.createDocumentFragment();
  if (!p) {
    detail.append(h('div', { class: 'conv-empty-state' }, h('div', {},
      h('h2', { class: 'pane-title', text: 'Projects and tasks' }),
      h('p', { text: isGuest() ? 'Choose a project to see its tasks.' : 'Choose a project to see its tasks, or create one.' }))));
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
  B.preserveScroll(root, () => {
    B.preserveScroll(listPane, () => listPane.replaceChildren(list));
    B.preserveScroll(detailPane, () => {
      if (p) detail.append(projectDetail(p, taskDetails));
      detailPane.replaceChildren(detail);
    });
    if (!listPane.parentNode) listWrap.append(listPane, projResizer);
    if (!listWrap.parentNode) root.append(listWrap, detailPane);
  });
  applyProjWidth();
  if (listPane.dataset.filter !== filter || listPane.dataset.projPage !== String(pagedProjects.page)) listPane.scrollTop = 0;
  listPane.dataset.filter = filter;
  listPane.dataset.projPage = String(pagedProjects.page);
  const detailKey = JSON.stringify([p?.id ?? null, S.view.taskStatusFilter]);
  if (detailPane.dataset.viewKey !== detailKey) detailPane.scrollTop = 0;
  detailPane.dataset.viewKey = detailKey;
  // Project rows are replaced on refresh. Continue the original pulse on the current row.
  if (S.taskJump) {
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
  root.dataset.view = S.view.projectView === 'detail' && p ? 'detail' : 'list';
  if (oldPanel?.section.isConnected) {
    oldPanel.list.scrollTop = memoryScroll;
    if (memoryFocus?.isConnected) memoryFocus.focus({ preventScroll: true });
  }
  syncProjectMemory();
  projectsFocusRestore(root, mark);
  paneRenderKeys.set(root, pageKey());
  syncOpenHistory();
}

function guestTaskNote(p) {
  return isGuest() && p.access === 'task' ? h('span', { class: 'muted', text: 'Only the tasks shared with you' }) : null;
}

function projectDetail(p, detail) {
  const tf = S.view.taskStatusFilter;
  const counts = taskCounts(p);
  const projConv = p.conversation_id != null ? S.convs.find((c) => c.id === p.conversation_id) : null;
  const projHumans = [];
  const seenProjHumans = new Set();
  const addProjHuman = (person) => {
    if (!person || person.id == null || person.id === viewer().id || seenProjHumans.has(person.id)) return;
    if (!canMessagePerson(person)) return;
    seenProjHumans.add(person.id);
    projHumans.push(person);
  };
  if (projConv) groupHumans(projConv).forEach(addProjHuman);
  const projTaskIds = new Set((p.tasks || []).map((t) => t.id));
  for (const person of (S.people || [])) {
    if (person.kind === 'owner' || (person.shared || []).some((s) =>
      (s.kind === 'project' && s.id === p.id) || (s.kind === 'task' && projTaskIds.has(s.id)))) {
      addProjHuman(person);
    }
  }
  const frag = document.createDocumentFragment();
  frag.append(h('div', { class: 'proj-head' },
    h('div', { class: 'proj-head-top' },
      h('button', { type: 'button', class: 'proj-back conv-back quiet', 'aria-label': 'Back to projects',
        onclick: () => { S.view.projectView = 'list'; saveView(); renderTabs(); trackRecentView(); } }, icon('back', 18)),
      projectAvatar(p, 'md'), h('h2', { class: 'pane-title', text: p.name }), projectPill(p.status),
      chatButton(p.conversation_id, `${p.name} project`, { cls: 'ghost', text: 'Project chat' }),
      isGuest() && p.access === 'task' ? null : favorites.button('project', p.id, p.name),
      isGuest() ? null : h('button', { type: 'button', class: 'ghost', onclick: () => openProjectDialog(p) }, 'Edit project')),
    guestTaskNote(p), p.description ? h('div', { class: 'msg-body' }, renderBody(p.description)) : null,
    h('div', { class: 'people' },
      h('span', { class: 'project-manager' }, p.pm ? 'Manager' : null, projectManager(p.pm)),
      h('span', { class: 'project-members' }, `Members (${p.members.length})`, projectMemberRow(p, 6)),
      projHumans.length ? h('span', { class: 'proj-humans' },
        ...projHumans.map((person) => h('button', { type: 'button', class: 'proj-human-chip',
          'aria-label': `Message ${person.display_name}`,
          onclick: () => openWithHuman(person) },
        avatar(person, 'xs', { status: null }),
        h('span', { text: person.display_name }),
        humanRolePill(person)))) : null),
    countBar(counts)));
  if (S.role === 'owner') frag.append(projectMemorySection(p));
  frag.append(h('div', { class: 'proj-toolbar' },
    h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter tasks by status' },
      [['all', 'All']].concat(TASK_STATES).map(([k, label]) => h('button', { type: 'button', class: 'filter',
        'aria-pressed': String(tf === k), 'data-task-filter': k,
        onclick: () => { S.view.taskStatusFilter = k; saveView(); renderProjects(); } },
        label + (k === 'all' ? '' : ` ${counts[k] || 0}`)))),
    addButton('New task', () => openTaskDialog(p, null),
      p.members.length ? null : 'Add members before creating tasks')));
  // Task #33 (William): the most recently active task first, whatever its status (the filter chips narrow it).
  const tasks = projectTaskList(p, tf), saved = S.view.taskPage;
  const sameList = saved?.project === p.id && saved.filter === tf;
  const { items, page, pages } = B.paginate(tasks, sameList ? saved.page : 1, TASK_PAGE_SIZE);
  if (!sameList || saved.page !== page) {
    S.view.taskPage = { project: p.id, filter: tf, page };
    saveView();
  }
  const list = h('div', { class: 'tasks' });
  if (detail?.error) list.append(h('p', { class: 'muted' }, detail.error + ' ',
    h('button', { type: 'button', class: 'quiet', onclick: () => {
      projectDetails = null;
      renderProjects();
    } }, 'Retry')));
  if (!tasks.length) list.append(h('p', { class: 'list-empty', text: p.tasks.length ? 'No tasks with this status.' : 'No tasks yet.' }));
  for (const stub of items) {
    const full = detail?.tasks?.get(detailTaskKey(stub));
    const t = full ? { ...stub, description: full.description, current_work: full.current_work } : stub;
    const statusSel = isGuest() ? h('span', { class: 'pill ' + taskStatusCls(t.status), text: stateLabel(TASK_STATES, t.status) }) : taskStatusSelect(p, t, { 'data-focus': `task-status-${t.id}` });
    const prio = Math.max(0, Math.min(3, t.priority));
    const leadId = taskLeaderId(t);
    // The leader comes first and carries a "Lead" tag; the others follow in their order.
    const people = t.assignees.slice().sort((x, y) => (y.id === leadId) - (x.id === leadId));
    const row = h('div', { class: 'task is-' + t.status, 'data-task-id': t.id,
      'data-tip': t.conversation_id != null ? 'Middle-click for the task chat' : null },
      h('span', { class: 'prio p' + prio, 'data-tip': 'Priority', text: stateLabel(PRIORITIES, prio) }),
      h('span', { class: 'task-num tnum', 'data-tip': `Task #${t.id}`, text: `#${t.id}` }),
      h('span', { class: 'task-title', text: t.title }),
      h('span', { class: 'task-side' }, favorites.button('task', t.id, t.title), chatButton(t.conversation_id, `${t.title} task`, { cls: 'icon-btn task-chat' }), statusSel,
        historyButton(p, t),
        isGuest() ? null : h('button', { type: 'button', class: 'quiet', onclick: () => openTaskDialog(p, t) }, 'Edit')),
      currentWorkLine(t),
      t.description || (t.status === 'blocked' && t.blocked_reason) ? h('span', { class: 'task-desc' },
        t.status === 'blocked' && t.blocked_reason ? h('span', { class: 'task-blocked', text: `Blocked: ${t.blocked_reason}` }) : null,
        t.description ? h('span', { text: t.description.slice(0, 180) }) : null) : null,
      h('span', { class: 'task-who' }, people.map((a) => {
        const lead = a.id === leadId;
        const label = lead ? `${a.display_name} leads this task. Chat with ${a.display_name}` : `Chat with ${a.display_name}`;
        return h('span', { class: 'task-person' + (lead ? ' is-lead' : '') },
          isGuest() ? avatar(a, 'xs', { label: a.display_name }) : h('button', { type: 'button', 'data-tip': label, 'aria-label': label,
            onclick: () => { const ag = agentById(a.id); if (ag) openWith(ag); } }, avatar(a, 'xs')),
          lead ? h('span', { class: 'lead-tag', 'aria-hidden': 'true', text: 'Lead' }) : null);
      })));
    if (t.conversation_id != null) B.bindMiddleClick(row, () => openGroupChat(t.conversation_id));
    list.append(row);
  }
  frag.append(list);
  if (pages > 1) frag.append(taskPager(p, tf, page, pages, tasks.length));
  return frag;
}

function taskStatusSelect(project, task, attrs) {
  const select = h('select', { ...attrs, 'aria-label': 'Status of ' + task.title },
    TASK_STATES.map(([value, text]) => h('option', { value, text, selected: value === task.status })));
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

function conflictMessage(e) {
  return e.data && e.data.error === 'version_conflict'
    ? 'Someone changed this task meanwhile. The latest version is loaded; apply your change again.' : e.message;
}

async function patchTask(t, data) {
  try { await api('PATCH', `/api/v1/tasks/${t.id}`, Object.assign({ expected_version: t.version }, data)); }
  catch (e) { window.alert(conflictMessage(e)); }
  schedule({ board: true });
}

function loadBadges(agent) {
  const info = B.agentLoad(agent);
  if (!info) return null;
  const statusCls = info.status === 'idle' ? 'is-idle'
    : (info.status === 'offline' || info.status === 'detached' || info.status === 'held' ? 'is-off' : 'is-busy');
  const chips = [h('span', { class: 'load-pill ' + statusCls, text: info.status })];
  if (info.waiting > 0) chips.push(h('span', { class: 'load-pill is-wait tnum', text: `${info.waiting} waiting` }));
  if (info.activeTasks > 0) chips.push(h('span', { class: 'load-pill tnum', text: `${info.activeTasks} task${info.activeTasks === 1 ? '' : 's'}` }));
  if (info.waiting >= 3) chips.push(h('span', { class: 'load-pill is-hot', text: 'Hot queue' }));
  else if (info.activeTasks >= 3) chips.push(h('span', { class: 'load-pill is-hot', text: 'Heavy load' }));
  return h('span', { class: 'load-badges' }, ...chips);
}

let editingProject = null;
let editingTask = null;
let editingTaskVersion = null;      // the version the owner opened; a newer one on the server is a conflict
let taskDialogSeq = 0;              // bumps on open and close: late responses for an older dialog are dropped
let taskDialogOpenSeq = null;       // tracks the seq that actually opened #task-dialog (guards queued close events)
let conflictTask = null;
let taskProject = null;
let taskSavingSeq = null;

let projectDialogSeq = 0;
async function openProjectDialog(p) {
  const seq = ++projectDialogSeq;
  editingProject = p;
  $('project-dialog-title').textContent = p ? 'Edit project' : 'New project';
  $('pf-submit').textContent = p ? 'Save project' : 'Create project';
  $('pf-name').value = p ? p.name : '';
  $('pf-desc').value = p ? (p.description || '') : '';
  const statusSel = clear($('pf-status'));
  PROJECT_STATES.forEach(([k, label]) => statusSel.append(h('option', { value: k, selected: (p ? p.status : 'active') === k, text: label })));
  statusSel.disabled = !p;
  const agents = (S.board.agents || []).filter((a) => a.status === 'admitted');
  paintProjectAvatarRow();
  $('pf-error').textContent = '';
  if (typeof setMemberPicker !== 'function') {
    try { await ensureMembers(); } catch (err) {
      if (seq !== projectDialogSeq || !S.me || $('main').hidden) return;
      const box = $('pf-members');
      if (box) renderLazyError(box, () => openProjectDialog(p), err);
      if (!$('project-dialog').open) $('project-dialog').showModal();
      return;
    }
    if (seq !== projectDialogSeq || !S.me || $('main').hidden) return;
  }
  setMemberPicker('pf-members', agents, p?.members || [], p?.pm_principal_id, false);
  if (!$('project-dialog').open) $('project-dialog').showModal();
  $('pf-name').focus();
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

// Back from the avatar editor to Edit project: its preview shows the saved avatar, focus on the button.
$('avatar-dialog').addEventListener('close', () => {
  if (AV.kind !== 'project' || $('avatar-dialog').open || !$('project-dialog').open) return;
  paintProjectAvatarRow();
  $('pf-avatar').focus();
});

$('project-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (typeof memberPickers === 'undefined' || !memberPickers.has('pf-members')) return;
  const { ids, lead } = memberPickers.get('pf-members');
  const body = { name: $('pf-name').value.trim(), description: $('pf-desc').value.trim() || null,
    pm_principal_id: lead, member_ids: ids.slice() };
  if (!body.name) { $('pf-error').textContent = 'Enter a project name.'; return; }
  try {
    let r;
    if (editingProject) {
      const latest = await freshMemberProject(editingProject.id);
      const before = editingProject.members.map(m => m.id);
      body.member_ids = latest.members.map(m => m.id).filter(id => !before.includes(id) || ids.includes(id));
      for (const id of ids) if (!before.includes(id) && !body.member_ids.includes(id)) body.member_ids.push(id);
      if (lead === editingProject.pm_principal_id && latest.pm_principal_id !== lead) {
        body.pm_principal_id = body.member_ids.includes(latest.pm_principal_id) ? latest.pm_principal_id : null;
      }
      r = await api('PATCH', `/api/v1/projects/${editingProject.id}`, Object.assign(body, { status: $('pf-status').value }));
    }
    else r = await api('POST', '/api/v1/projects', body);
    $('project-dialog').close();
    S.view.activeProjectId = r.project.id;
    S.pendingProjectPageId = r.project.id;
    S.view.projectView = 'detail';
    saveView();
    schedule({ board: true });
  } catch (e) {
    $('pf-error').textContent = e.data && e.data.error === 'member_has_sole_task'
      ? 'A member you removed is the only assignee of an unfinished task. Reassign that task first.' : e.message;
  }
});

function syncBlockedField() {
  const blocked = $('tf-status').value === 'blocked';
  $('tf-blocked-wrap').hidden = !blocked;
}

let pendingTaskEdit = null;

function taskEditOrigin() {
  const tab = currentTab();
  return tab === 'projects' ? `projects:${S.view.activeProjectId}:${S.view.projectView}` : `${tab}:${S.navigation}`;
}

async function openTaskDialog(p, t, preset) {
  const seq = ++taskDialogSeq;
  const request = { origin: taskEditOrigin() };
  pendingTaskEdit = request;
  const isCurrent = () => request === pendingTaskEdit && seq === taskDialogSeq
    && !!S.me && !$('main').hidden && request.origin === taskEditOrigin();
  try {
    if (t && !('description' in t)) {
      try {
        p = await readProject(p.id);
        if (!isCurrent()) return;
        t = p.tasks.find(full => full.id === t.id);
        if (!t) { toast('This task no longer exists.', 'bad'); return; }
      } catch (e) {
        if (e.name !== 'AbortError' && isCurrent()) toast('Could not load task details.', 'bad');
        return;
      }
    }
    taskProject = p;
    editingTask = t;
    editingTaskVersion = t ? t.version : null;
    conflictTask = null;
    $('tf-conflict').hidden = true;
    $('task-dialog-title').textContent = t ? 'Edit task' : 'New task';
    $('tf-submit').textContent = t ? 'Save task' : 'Create task';
    $('tf-project').textContent = `Project: ${p.name}`;
    $('tf-title').value = t ? t.title : '';
    $('tf-desc').value = t ? (t.description || '') : '';
    const status = (preset && preset.status) || (t ? t.status : 'open');
    const st = clear($('tf-status'));
    TASK_STATES.forEach(([k, label]) => st.append(h('option', { value: k, selected: status === k, text: label })));
    const pr = clear($('tf-priority'));
    PRIORITIES.forEach(([k, label]) => pr.append(h('option', { value: k, selected: (t ? t.priority : 1) === k, text: label })));
    $('tf-blocked').value = t && t.blocked_reason ? t.blocked_reason : '';
    syncBlockedField();
    // Assignees come strictly from the project's members (spec 8.3); the leader from the assignees.
    if (typeof stopTaskAssignment === 'function') stopTaskAssignment();
    $('tf-error').textContent = '';
    const needMembers = typeof setMemberPicker !== 'function';
    const needLoad = !t && typeof mountTaskAssignment !== 'function';
    if (needMembers || needLoad) {
      try {
        await Promise.all([needMembers ? ensureMembers() : Promise.resolve(), needLoad ? ensureTaskLoad() : Promise.resolve()]);
      } catch (err) {
        if (!isCurrent()) return;
        const box = $('tf-assignees');
        if (box) renderLazyError(box, () => openTaskDialog(p, t, preset), err);
        taskDialogOpenSeq = seq;
        if (!$('task-dialog').open) $('task-dialog').showModal();
        return;
      }
      if (!isCurrent()) return;
    }
    setMemberPicker('tf-assignees', p.members, t?.assignees || [], t ? taskLeaderId(t) : null, !!t);
    if (!t && typeof mountTaskAssignment === 'function') mountTaskAssignment(p);
    taskDialogOpenSeq = seq;
    if (!$('task-dialog').open) $('task-dialog').showModal();
    if (preset && preset.status === 'blocked') $('tf-blocked').focus(); else $('tf-title').focus();
  } finally {
    if (pendingTaskEdit === request) pendingTaskEdit = null;
  }
}

$('tf-status').addEventListener('change', syncBlockedField);

$('task-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (typeof memberPickers === 'undefined' || !memberPickers.has('tf-assignees')) return;
  const { ids, lead } = memberPickers.get('tf-assignees');
  if (taskSavingSeq === taskDialogSeq) return;
  const assignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
  const body = { title: $('tf-title').value.trim(), description: $('tf-desc').value.trim() || null,
    status: $('tf-status').value, priority: Number($('tf-priority').value) };
  if (assignment?.auto && !editingTask) {
    if (!assignment.ready || typeof canRouteTask !== 'function' || !canRouteTask(projectById(assignment.pid))) return;
    body.auto_assign = {count:assignment.count, ...intakeFilter(assignment)};
  } else {
    if (!ids.length) { $('tf-error').textContent = 'Select at least one project member.'; return; }
    if (lead == null || !ids.includes(lead)) { $('tf-error').textContent = 'Choose a new leader'; return; }
    Object.assign(body, {assignee_ids:ids, leader_principal_id:lead});
  }
  if (!body.title) { $('tf-error').textContent = 'Enter a task title.'; return; }
  if (body.status === 'blocked') body.blocked_reason = $('tf-blocked').value.trim() || null;
  const seq = taskDialogSeq;
  const task = editingTask;
  const project = taskProject;
  taskSavingSeq = seq;
  try {
    if (task) {
      await api('PATCH', `/api/v1/tasks/${task.id}`, Object.assign({ expected_version: editingTaskVersion }, body));
    } else {
      await api('POST', `/api/v1/projects/${project.id}/tasks`, body);
      if (seq === taskDialogSeq && S.view.activeProjectId === project.id) {
        if (S.view.taskStatusFilter !== body.status) S.view.taskStatusFilter = 'all';
        S.view.taskPage = { project: project.id, filter: S.view.taskStatusFilter, page: 1 };
        saveView();
      }
    }
    schedule({ board: true });
    if (seq === taskDialogSeq) $('task-dialog').close();     // never closes a dialog opened since
  } catch (e) {
    if (seq !== taskDialogSeq) return;
    const liveAssignment = typeof taskAssignment !== 'undefined' ? taskAssignment : null;
    if (e.data?.error === 'no_eligible_candidate' && assignment === liveAssignment && assignment?.auto && body.auto_assign &&
        JSON.stringify(body.auto_assign) === JSON.stringify({count:assignment.count, ...intakeFilter(assignment)})) {
      clearTimeout(assignment.timer);
      assignment.timer = null;
      assignment.generation++;
      showIntakeEmpty(assignment, e.data.matched, e.data.skip_reasons);
    } else if (e.data && e.data.error === 'version_conflict') await showTaskConflict(seq);
    else $('tf-error').textContent = e.message;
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

const TH = { taskId: null, projectId: null, projectName: '', title: '', timeline: null, entries: [], people: [], load: 0, abort: null,
  loading: false, error: '', lazyErr: null, timer: null, liveTimer: null, loadedOnce: false, fromChat: false, page: null, stageFilter: 'all', jumping: false,
  view: 'log', viewPref: null, resizeTimer: null, ganttRendered: null };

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

function historyButton(p, t) {
  const b = B.historyButton(t.history_count, t.title);
  return h('button', { type: 'button', class: 'quiet task-history', 'data-act': 'history', 'aria-label': b.label,
    'data-tip': b.label, onclick: () => openTaskHistory(p, t) },
  h('span', { text: 'History' }), b.count ? h('span', { class: 'count-badge is-muted tnum', 'aria-hidden': 'true', text: String(b.count) }) : null);
}

// The card's "now" line: who is working on the task right now (Task #21), then its current work. A task with
// neither (from before the timeline, nobody on it) has no line at all.
function currentWorkLine(t) {
  const cw = B.currentWork(t);
  const aw = B.activeWorker(t);
  const who = aw ? (agentById(aw.id) || aw) : null;
  if (!cw && !who) return null;
  const name = who ? (who.display_name || who.handle || '') : '';
  const face = who ? h('span', { class: 'task-now-who', 'data-tip': `Working now: ${name}` },
    avatar(who, 'xs', { label: `Working now: ${name}` })) : null;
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

function renderTaskStrip(task) {
  const strip = clear($('task-strip'));
  const note = B.currentWork(task);
  const workers = task?.now || [];
  const blocked = task?.status === 'blocked';
  strip.hidden = !blocked && !workers.length && !note;
  if (strip.hidden) {
    delete strip.dataset.tip;
    delete strip.dataset.taskId;
    strip.removeAttribute('aria-labelledby');
    return;
  }
  strip.dataset.taskId = task.id;
  const name = h('span', { id: 'task-strip-name', class: 'sr-only' });
  const tips = [];
  function line(label, body, full, author, at, tip = full) {
    const by = personLabel(author);
    const absolute = [by, at ? fullTime(at) : ''].filter(Boolean).join(' · ');
    tips.push(label + ': ' + tip + (absolute ? ' · ' + absolute : ''));
    name.append(label + ': ' + full, by ? ', ' + by : '', at ? agoNode(at, ', ') : '', '. ');
    strip.append(h('span', {class: 'strip-label' + (label === 'Blocked' ? ' is-blocked' : ''), text: label}),
      h('span', {class: 'strip-body'}, body),
      h('span', {class: 'strip-meta'}, by, by && at ? ' · ' : '', at ? agoNode(at) : null));
  }
  if (blocked) {
    const reason = task.blocked_reason || 'No reason recorded';
    line('Blocked', reason, reason, task.blocked_update?.actor, task.blocked_update?.at);
  } else if (workers.length) {
    const limit = matchMedia('(max-width: 479px)').matches ? 1 : 3;
    const parts = h('span', {class: 'strip-workers'});
    const summaries = [], timed = [];
    for (const [index, worker] of workers.entries()) {
      const who = personLabel(worker.agent);
      const sender = personLabel(worker.replying_to);
      const action = worker.summary || ('replying to ' + (sender || 'a message'));
      const words = who + ': ' + action;
      summaries.push(words);
      timed.push(words + (worker.since ? ' (' + fullTime(worker.since) + ')' : ''));
      if (index >= limit) continue;
      const face = MOD.av?.el(worker.agent, '2xs', {inline:true});
      const activity = !worker.summary && sender ? ['replying to ', h('b', {text:sender})] : action;
      parts.append(h('span', {class: 'strip-worker'}, face, h('b', {text:who}), h('span', {class:'strip-action'}, activity)));
    }
    if (workers.length > limit) parts.append(h('span', {class:'strip-more', text:'+' + (workers.length - limit) + ' more'}));
    line('Now', parts, summaries.join('; '), null, null, timed.join('\n'));
  }
  if (note) {
    const actor = task.current_work.actor;
    if (blocked || workers.length) {
      const who = personLabel(actor);
      line('Done', [who ? h('b', {text:who + ' '}) : null, note.summary],
        (who ? who + ', ' : '') + note.summary, null, note.at);
    } else {
      line(task.status === 'in_review' ? 'In review' : 'Waiting', note.summary, note.summary, actor, note.at);
    }
  }
  name.append('Open the task timeline.');
  strip.append(h('span', {class:'strip-chevron', 'aria-hidden':'true', text:'›'}), name);
  strip.setAttribute('aria-labelledby', name.id);
  strip.dataset.tip = tips.join('\n');
}

$('task-strip').addEventListener('click', () => {
  const {project, task} = groupInfo();
  if (project && task && String(task.id) === $('task-strip').dataset.taskId) openTaskHistory(project, task, true);
});
$('task-strip').addEventListener('keydown', ev => {
  if (ev.key === 'ArrowUp' && !ev.shiftKey && !ev.altKey && !ev.ctrlKey && !ev.metaKey && $('conv-header').querySelector('#chat-notify-toggle')) {
    ev.preventDefault(); $('conv-header').querySelector('#chat-notify-toggle').focus(); return;
  }
  if (ev.key !== 'ArrowDown' || ev.shiftKey || ev.altKey || ev.ctrlKey || ev.metaKey) return;
  ev.preventDefault();
  const pinJump = !$('pinned-bar').hidden ? $('pinned-bar').querySelector('.pinned-bar-jump') : null;
  if (pinJump) { pinJump.focus(); return; }
  const first = threadRows()[0];
  if (first) focusRow(first); else focusComposer();
});

function openTaskHistory(p, t, fromChat = false) {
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
  renderTaskHistory();
  $('task-history-dialog').showModal();
  trackRecentView();
  $('th-list').focus();                                  // the timeline itself: arrows and Page keys scroll it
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

async function copyFromTimeline(text, okMessage) {
  if (!text) return;
  const ok = await copyText(text);
  toast(ok ? (okMessage || 'Copied to clipboard') : 'Could not copy automatically', ok ? 'ok' : 'bad');
}

async function jumpFromTimeline(mid, convId) {
  if (mid == null) return;
  const cid = convId != null ? Number(convId) : null;
  if (cid != null && !S.convs.some((c) => c.id === cid)) {
    toast(`Message #${mid} is in a conversation that is not on your list.`, 'bad');
    return;
  }
  TH.jumping = true;
  if ($('task-history-dialog').open) $('task-history-dialog').close();
  if (cid != null) {
    await openConv(cid, { user: true, around: Number(mid) });
  } else {
    if (currentTab() !== 'chats') setTab('chats');
    await jumpToMessage(mid);
  }
}

function personRetired(p) { return MOD.av ? MOD.av.isRetired(p) : !!(p && p.status === 'revoked'); }

function personLabel(p) { return (p && (p.display_name || p.handle)) || ''; }

function historyPeopleState() {
  const entryList = [];
  for (const e of TH.entries) {
    const ppl = B.entryPeople(e);
    entryList.push(...ppl.workers);
    if (ppl.poster) entryList.push(ppl.poster);
    if (e.handoff && e.handoff.from) entryList.push(e.handoff.from);
    if (e.handoff && e.handoff.to) entryList.push(e.handoff.to);
  }
  return B.mergeHistoryPeople((S.board && S.board.agents) || [], S.board && S.board.owner, TH.people, entryList);
}

function inlinePersonChip(p, text) {
  const retired = personRetired(p);
  const who = personLabel(p) || text;
  return h('span', { class: 'th-inline-person' + (retired ? ' is-retired' : ''),
    'data-tip': retired ? `${who} (Retired)` : null },
  avatar(p, '2xs', { inline: true, retired }),
  h('span', { class: 'th-inline-name', text }));
}

function renderHistoryText(text, peopleList) {
  const parts = B.historyTextParts(text, peopleList);
  if (!parts.length) return [String(text || '')];
  return parts.map((part) => (part.type === 'person' ? inlinePersonChip(part.person, part.text) : part.text));
}

function renderHandoffNodes(ho, fresh) {
  const end = (p) => {
    if (!p) return 'nobody';
    const cur = fresh(p);
    return inlinePersonChip(cur, personLabel(cur) || 'Someone');
  };
  return ['Handoff: ', end(ho.from), ' \u2192 ', end(ho.to)];
}

function renderWorkerNames(workers) {
  const names = workers.map((w) => ({ text: personLabel(w), retired: personRetired(w) })).filter((x) => x.text);
  const out = [];
  names.forEach((n, i) => {
    if (i > 0) out.push(i === names.length - 1 ? ' and ' : ', ');
    out.push(n.retired
      ? h('span', { class: 'is-retired', 'data-tip': `${n.text} (Retired)`, 'aria-label': `${n.text}, Retired`, text: n.text })
      : n.text);
  });
  return out;
}

// Visual summary + paginated chronological rail OR Gantt view. Preserves focus and scroll position.
function renderTaskHistory() {
  const tl = MOD.timeline;
  const gm = MOD.gantt || window.LyraTaskGantt || null;
  const dlg = $('task-history-dialog');
  const hasGantt = !!(TH.timeline && TH.timeline.gantt);
  const prevView = TH.view;
  const nextView = hasGantt && gm ? gm.defaultViewMode(TH.timeline.gantt, TH.viewPref) : 'log';
  const isGantt = nextView === 'timeline';
  TH.view = nextView;

  dlg.classList.toggle('is-gantt', isGantt);
  const viewBar = $('th-view-bar');
  if (viewBar) {
    viewBar.hidden = !(hasGantt && gm);
    for (const tab of viewBar.querySelectorAll('[data-th-view]')) {
      const sel = tab.dataset.thView === nextView;
      tab.setAttribute('aria-selected', sel ? 'true' : 'false');
    }
  }

  const dlBtn = $('th-download-svg');
  const ganttHost = $('th-gantt');
  const sumBox = $('th-summary');
  const originHost = $('th-origin');
  const copyBtn = $('th-copy-m21');
  const box = $('th-list');
  const pagerBox = $('th-pager');

  if (isGantt && gm && ganttHost) {
    if (sumBox) sumBox.hidden = true;
    if (originHost) originHost.hidden = true;
    if (box) box.hidden = true;
    if (pagerBox) pagerBox.hidden = true;
    if (copyBtn) copyBtn.hidden = true;
    if (dlBtn) dlBtn.hidden = false;
    ganttHost.hidden = false;
    gm.updateDialogHeader(document, TH.timeline, 'timeline');

    const curW = ganttHost.clientWidth || 0;
    const isCompact = () => {
      const w = ganttHost.clientWidth || 0;
      return w > 0 ? w < 640 : window.innerWidth < 640;
    };
    const isPhone = isCompact();
    // A refresh that brought the same gantt data repaints nothing (quiet refresh; scroll and zoom stay put).
    const ganttSig = JSON.stringify([TH.timeline?.task?.id, TH.timeline?.task?.conversation_id, TH.timeline?.gantt]);
    const sameGantt = prevView === 'timeline' && TH.ganttRendered
      && (TH.ganttRendered.timeline === TH.timeline || TH.ganttRendered.sig === ganttSig)
      && TH.ganttRendered.phone === isPhone && Math.abs((TH.ganttRendered.width || 0) - curW) <= 1
      && ganttHost.childNodes.length > 0;
    if (sameGantt) {
      TH.ganttRendered.timeline = TH.timeline;
      $('th-status').textContent = TH.error || '';
      return;
    }

    const aeG = document.activeElement;
    let gFocus = null;
    if (aeG && ganttHost.contains(aeG)) {
      if (aeG.closest && aeG.closest('.tg-sheet')) {
        gFocus = { kind: 'sheet' };
      } else if (aeG.classList.contains('tg-bar')) {
        gFocus = { kind: 'bar', lane: aeG.getAttribute('data-lane'), span: aeG.getAttribute('data-span') };
      } else if (aeG.classList.contains('tg-lane-btn')) {
        const btns = [...ganttHost.querySelectorAll('.tg-lane-btn')];
        gFocus = { kind: 'lane', idx: btns.indexOf(aeG) };
      }
    }
    const openSheetLane = ganttHost.dataset.openSheetLane || null;
    const closeBtn = dlg.querySelector('.sheet-actions [data-close]') || dlg.querySelector('[data-close]');
    const tlTab = viewBar ? viewBar.querySelector('[data-th-view="timeline"]') : null;
    gm.renderGantt(document, ganttHost, TH.timeline, {
      onJump: jumpFromTimeline,
      onFocusClose: () => { if (closeBtn) closeBtn.focus(); },
      onFocusTabs: () => { const tb = $('th-view-bar')?.querySelector('[aria-selected="true"]'); if (tb) tb.focus(); },
      renderAvatar: (p) => avatar(p, 'xs', { status: null, inline: true }),
      renderProviderIcon: (provider, size) => prov(provider, size || 12, null),
      isPhone: isCompact,
      openSheetLane,
    });
    TH.ganttRendered = { timeline: TH.timeline, sig: ganttSig, phone: isPhone, width: ganttHost.clientWidth || 0 };
    $('th-status').textContent = TH.error || '';
    if (gFocus) {
      let nextG = null;
      if (gFocus.kind === 'sheet') {
        nextG = ganttHost.querySelector('.tg-sheet .tg-sheet-close') || ganttHost.querySelector('.tg-lane-btn');
      } else if (gFocus.kind === 'bar') {
        nextG = ganttHost.querySelector(`.tg-bar[data-lane="${gFocus.lane}"][data-span="${gFocus.span}"]`) || ganttHost.querySelector('.tg-bar');
      } else if (gFocus.kind === 'lane') {
        const btns = ganttHost.querySelectorAll('.tg-lane-btn');
        nextG = btns[gFocus.idx] || btns[0];
      }
      if (nextG && nextG.focus) nextG.focus({ preventScroll: true });
    } else if (prevView !== 'timeline' && (document.activeElement === box || document.activeElement === document.body)) {
      if (tlTab && tlTab.focus) tlTab.focus({ preventScroll: true });
    }
    return;
  }

  TH.ganttRendered = null;
  if (dlBtn) dlBtn.hidden = true;
  if (ganttHost) { delete ganttHost.dataset.openSheetLane; clear(ganttHost); ganttHost.hidden = true; }
  if (gm) gm.updateDialogHeader(document, TH.timeline, 'log');
  $('th-title').textContent = 'Execution timeline';
  $('th-task').hidden = false;
  if (TH.title) $('th-task').textContent = TH.projectName ? `${TH.title} · ${TH.projectName}` : TH.title;
  if (sumBox) sumBox.hidden = false;
  if (box) box.hidden = false;

  if (sumBox) {
    const aeSum = document.activeElement;
    let sumFocus = null;
    if (aeSum && sumBox.contains(aeSum)) {
      if (aeSum.classList.contains('tl-seg') && aeSum.dataset.stage) {
        sumFocus = { kind: 'seg', stage: aeSum.dataset.stage };
      } else if (aeSum.classList.contains('tl-leg-btn') && aeSum.dataset.stage) {
        sumFocus = { kind: 'leg', stage: aeSum.dataset.stage };
      } else if (aeSum.classList.contains('tl-leg-reset')) {
        sumFocus = { kind: 'reset' };
      }
    }
    clear(sumBox);
    if (tl && TH.timeline) {
      sumBox.append(tl.renderKpiStrip(document, TH.timeline));
      const bar = tl.renderPhaseBar(document, TH.timeline, TH.stageFilter, (stage) => {
        TH.stageFilter = stage || 'all';
        TH.page = null;
        renderTaskHistory();
      });
      if (bar.childNodes.length) sumBox.append(bar);
    }
    if (sumFocus) {
      let nextFocus = null;
      if (sumFocus.kind === 'seg') {
        nextFocus = sumBox.querySelector(`.tl-seg[data-stage="${CSS.escape(sumFocus.stage)}"]`);
      } else if (sumFocus.kind === 'leg') {
        nextFocus = sumBox.querySelector(`.tl-leg-btn[data-stage="${CSS.escape(sumFocus.stage)}"]`);
      } else if (sumFocus.kind === 'reset') {
        nextFocus = sumBox.querySelector('.tl-leg-reset') || sumBox.querySelector('.tl-leg-btn');
      }
      if (nextFocus) nextFocus.focus({ preventScroll: true });
    }
  }
  if (originHost) {
    clear(originHost);
    const originNode = tl && TH.timeline ? tl.renderOriginAnchor(document, TH.timeline, {
      onJumpMessage: jumpFromTimeline,
      formatTime: fullTime,
    }) : null;
    originHost.hidden = !originNode;
    if (originNode) originHost.append(originNode);
  }
  if (copyBtn) copyBtn.hidden = isGuest() || !TH.timeline || !TH.entries.length;

  const ae = document.activeElement;
  const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  const top = box.scrollTop;
  clear(box);
  const allItems = B.timeline(TH.entries);
  const items = TH.stageFilter && TH.stageFilter !== 'all'
    ? allItems.filter((it) => it.entry.stage === TH.stageFilter)
    : allItems;
  const totalPages = Math.max(1, Math.ceil(items.length / B.LIST_PAGE_SIZE));
  const wantPage = TH.page == null ? totalPages : Math.max(1, Math.min(TH.page, totalPages));
  const paged = B.paginate(items, wantPage, B.LIST_PAGE_SIZE);
  const merged = historyPeopleState();
  const fresh = (p) => (p && p.id != null && merged.byId.get(String(p.id))) || agentById(p && p.id) || p;
  box.setAttribute('aria-busy', TH.loading && !items.length ? 'true' : 'false');
  if (!items.length) {
    if (!TH.loading && TH.lazyErr) {
      const li = h('li', { class: 'th-empty' });
      renderLazyError(li, () => loadTaskHistory(false), TH.lazyErr);
      box.append(li);
    } else {
      box.append(h('li', { class: 'th-empty', text: TH.loading ? 'Loading the timeline…' : TH.error ? ''
        : TH.stageFilter !== 'all' ? 'No timeline events match this stage filter.'
        : 'No history yet. This task predates the timeline; changes and milestones from now on appear here.' }));
    }
  }
  for (const { entry: e, current } of paged.items) {
    const ppl = B.entryPeople(e);
    const workers = ppl.workers.map(fresh);
    const poster = ppl.poster ? fresh(ppl.poster) : null;
    const posterRetired = poster ? personRetired(poster) : false;
    const st = e.stage || 'note';
    const stagePill = tl ? h('span', { class: 'pill th-stage-pill is-' + st, text: tl.stageLabel(st) }) : null;
    const verdictPill = tl && e.verdict
      ? h('span', { class: 'pill th-verdict-pill is-' + tl.verdictTone(e.verdict), text: tl.verdictLabel(e.verdict) })
      : null;
    const showDelta = tl && e.delta_sec != null && (e.delta_sec > 0 || (TH.timeline && TH.timeline.origin));
    const deltaNode = showDelta
      ? h('span', { class: 'th-delta tnum', 'aria-label': `${tl.formatDurationAria(e.delta_sec)} after previous step`,
        text: tl.formatDelta(e.delta_sec) })
      : null;
    const detailText = e.detail ? String(e.detail) : '';
    const detailNode = detailText
      ? ((detailText.length > 280 || detailText.split('\n').length > 4)
        ? h('details', { class: 'th-detail-fold' },
          h('summary', { text: 'Details' }),
          h('p', { class: 'th-detail' }, ...renderHistoryText(detailText, merged.list)))
        : h('p', { class: 'th-detail' }, ...renderHistoryText(detailText, merged.list)))
      : null;
    const evidenceNode = tl ? tl.renderEvidenceChips(document, e, {
      guest: isGuest(),
      onJumpMessage: jumpFromTimeline,
      onCopyText: copyFromTimeline,
      enhanceImage: (img) => { if (MOD.pop) MOD.pop.enhance(img); },
    }) : null;
    box.append(h('li', { class: 'th-item is-' + e.kind + ' is-stage-' + st + (current ? ' is-current' : ''),
      'data-history-id': e.id, 'data-stage': st, 'aria-current': current ? 'step' : null },
    h('span', { class: 'th-who' + (workers.length > 1 ? ' is-many' : ''), 'aria-hidden': 'true' },
      workers.length ? workers.slice(0, 3).map((w) => avatar(w, 'sm', { retired: personRetired(w) })) : h('span', { class: 'th-dot' })),
    h('div', { class: 'th-body' },
      h('div', { class: 'th-meta' },
        current ? h('span', { class: 'pill info th-current', text: 'Current' }) : null,
        stagePill,
        verdictPill,
        h('span', { class: 'pill th-kind-pill', text: B.historyKindLabel(e.kind) }),
        e.status ? h('span', { class: 'th-status', text: stateLabel(TASK_STATES, e.status) }) : null,
        h('time', { datetime: new Date((e.created_at || 0) * 1000).toISOString(), 'data-tip': fullTime(e.created_at),
          text: fullTime(e.created_at) }),
        deltaNode),
      h('p', { class: 'th-summary' }, ...renderHistoryText(e.summary, merged.list)),
      B.handoffLine(e) ? h('p', { class: 'th-handoff' }, ...renderHandoffNodes(e.handoff, fresh)) : null,
      detailNode,
      evidenceNode,
      workers.length || (ppl.showPoster && poster) ? h('div', { class: 'th-byline' },
        workers.length ? h('span', { class: 'th-workers' }, ...renderWorkerNames(workers)) : null,
        ppl.showPoster && poster ? h('span', { class: 'th-posted' + (posterRetired ? ' is-retired' : ''),
          'data-tip': posterRetired ? `${personLabel(poster)} (Retired)` : null },
        h('span', { class: 'th-posted-label', text: 'Posted by' }),
        avatar(poster, 'xs', { retired: posterRetired }),
        h('span', { class: 'th-poster-name', text: personLabel(poster) })) : null)
        : null)));
  }
  renderPagerSlot('th-pager', paged.page, paged.pages, items.length, B.LIST_PAGE_SIZE, 'Timeline pages',
    (p, dir) => {
      TH.page = p === paged.pages ? null : p;
      renderTaskHistory();
      focusListPager($('th-pager'), dir, box);
    });
  if (pagerDir) focusListPager(pagerBox, pagerDir, box);
  $('th-status').textContent = TH.error || (TH.loading && items.length ? 'Refreshing…' : '');
  box.scrollTop = !TH.loadedOnce || atEnd ? box.scrollHeight : top;
  if (items.length) TH.loadedOnce = true;
}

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

$('th-view-bar')?.addEventListener('click', (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('[data-th-view]') : null;
  if (!btn) return;
  const next = btn.dataset.thView;
  if (next !== 'timeline' && next !== 'log') return;
  TH.viewPref = next;
  renderTaskHistory();
});

$('th-download-svg')?.addEventListener('click', () => {
  const gm = MOD.gantt || window.LyraTaskGantt || null;
  if (gm && TH.timeline) gm.downloadSvg(document, TH.timeline);
});

function scheduleGanttResize() {
  if (TH.taskId == null || !$('task-history-dialog').open || TH.view !== 'timeline') return;
  clearTimeout(TH.resizeTimer);
  TH.resizeTimer = setTimeout(() => { TH.resizeTimer = null; renderTaskHistory(); }, 120);
}

window.addEventListener('resize', scheduleGanttResize);
if (typeof ResizeObserver === 'function' && $('th-gantt')) {
  new ResizeObserver(() => {
    const host = $('th-gantt');
    if (!host || host.hidden || !TH.ganttRendered) return;
    const w = host.clientWidth || 0;
    if (w > 0 && Math.abs((TH.ganttRendered.width || 0) - w) > 1) scheduleGanttResize();
  }).observe($('th-gantt'));
}

$('th-copy-m21')?.addEventListener('click', () => {
  if (!MOD.timeline || !TH.timeline || isGuest()) return;
  const text = MOD.timeline.formatM21Timeline(TH.timeline, { guest: isGuest() });
  copyFromTimeline(text, 'Copied M21 timeline');
});

$('task-history-dialog').addEventListener('close', () => {
  // The close event is queued: when the dialog was already reopened (another task's History right after
  // Escape), this event belongs to the previous opening and must not touch the new one.
  if ($('task-history-dialog').open) return;
  const tid = TH.taskId;
  const jumping = TH.jumping;
  if (TH.abort) TH.abort.abort();
  TH.load += 1;
  clearTimeout(TH.timer);
  clearTimeout(TH.liveTimer);
  clearTimeout(TH.resizeTimer);
  $('task-history-dialog').classList.remove('is-gantt');
  const ganttHost = $('th-gantt');
  if (ganttHost) delete ganttHost.dataset.openSheetLane;
  Object.assign(TH, { taskId: null, projectId: null, projectName: '', timeline: null, abort: null, loading: false,
    lazyErr: null, liveTimer: null, resizeTimer: null, ganttRendered: null, loadedOnce: false, stageFilter: 'all', jumping: false });
  if (tid != null && S.board && !$('main').hidden) trackRecentView();
  // Back to the card's History button (unless closing to jump directly to a timeline evidence message).
  if (!jumping) {
    const back = TH.fromChat ? (tid != null && $('task-strip').dataset.taskId === String(tid) ? $('task-strip') : null)
      : tid != null ? document.querySelector(`.task[data-task-id="${tid}"] [data-act="history"]`) : null;
    if (back) back.focus();
  }
});

$('task-history-dialog').addEventListener('cancel', (ev) => {
  const sheetClose = $('th-gantt')?.querySelector('.tg-sheet .tg-sheet-close');
  if (sheetClose) {
    ev.preventDefault();
    sheetClose.click();
  }
});

// Keyboard route (Tab never moves focus on this board): in Log mode, arrows scroll #th-list and move
// between #th-list and Close; in Timeline mode, chart handles arrows/Enter and Close Up returns to chart.
$('task-history-dialog').addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') {
    const sheetClose = $('th-gantt')?.querySelector('.tg-sheet .tg-sheet-close');
    if (sheetClose) {
      ev.preventDefault();
      ev.stopPropagation();
      sheetClose.click();
    }
    return;
  }
  if (ev.key === 'Tab' && TH.view === 'timeline') {
    ev.preventDefault();
    return;
  }
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.isComposing) return;
  const tabBtn = ev.target && ev.target.closest ? ev.target.closest('#th-view-bar .tg-tab') : null;
  if (tabBtn) {
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
      ev.preventDefault();
      const next = tabBtn.dataset.thView === 'timeline' ? 'log' : 'timeline';
      TH.viewPref = next;
      renderTaskHistory();
      const sel = $('th-view-bar')?.querySelector(`[data-th-view="${next}"]`);
      if (sel) sel.focus();
      return;
    }
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (TH.view === 'timeline') {
        const firstTarget = $('th-gantt')?.querySelector('.tg-bar, .tg-lane-btn') || $('th-gantt');
        if (firstTarget) firstTarget.focus();
      } else {
        $('th-list').focus();
      }
      return;
    }
  }
  if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
  const dlg = $('task-history-dialog');
  const close = dlg.querySelector('.sheet-actions [data-close]') || dlg.querySelector('[data-close]');
  if (TH.view === 'timeline') {
    if (ev.target === close && ev.key === 'ArrowUp') {
      ev.preventDefault();
      const bars = $('th-gantt')?.querySelectorAll('.tg-bar, .tg-lane-btn');
      const last = bars && bars.length ? bars[bars.length - 1] : ($('th-view-bar')?.querySelector('[aria-selected="true"]') || $('th-gantt'));
      if (last) last.focus();
    }
    return;
  }
  const list = $('th-list');
  if (ev.target === list && ev.key === 'ArrowDown' && list.scrollHeight - list.scrollTop - list.clientHeight < 2) {
    ev.preventDefault();
    close.focus();
  } else if (ev.target === close && ev.key === 'ArrowUp') {
    ev.preventDefault();
    list.focus();
  }
});

// Someone else saved first: show their version next to the owner's unsaved edits. Saving again
// is then a deliberate overwrite of exactly that version.
async function showTaskConflict(seq) {
  $('tf-error').textContent = '';
  const taskId = editingTask.id;
  let latest;
  try {
    const p = await readProject(taskProject.id);
    latest = p.tasks.find(t => t.id === taskId);
    if (await loadBoard()) { renderAgents(); renderProjects(); renderSenate(); }
  } catch (e) {
    if (seq === taskDialogSeq) $('tf-error').textContent = `This task changed elsewhere and the latest version could not be loaded: ${e.message}`;
    return;
  }
  if (seq !== taskDialogSeq) return;          // the owner moved on to another task meanwhile
  if (!latest) { $('tf-error').textContent = 'This task no longer exists.'; return; }
  conflictTask = latest;
  editingTaskVersion = latest.version;
  const kv = clear($('tf-conflict-fields'));
  const add = (k, v) => kv.append(h('dt', { text: k }), h('dd', { text: v || 'none' }));
  add('Title', latest.title);
  add('Status', stateLabel(TASK_STATES, latest.status) + (latest.status === 'blocked' && latest.blocked_reason ? `: ${latest.blocked_reason}` : ''));
  add('Priority', stateLabel(PRIORITIES, Math.max(0, Math.min(3, latest.priority))));
  add('Assignees', latest.assignees.map((a) => a.display_name).join(', '));
  const lead = latest.assignees.find((a) => a.id === taskLeaderId(latest));
  add('Leader', lead ? lead.display_name : '');
  add('Description', (latest.description || '').slice(0, 200));
  $('tf-conflict').hidden = false;
  $('tf-submit').textContent = 'Save my version';
}

$('tf-use-latest').addEventListener('click', () => {
  const t = conflictTask;
  if (!t) return;
  $('tf-title').value = t.title;
  $('tf-desc').value = t.description || '';
  $('tf-status').value = t.status;
  $('tf-priority').value = String(Math.max(0, Math.min(3, t.priority)));
  $('tf-blocked').value = t.blocked_reason || '';
  syncBlockedField();
  taskProject = projectById(taskProject.id) || taskProject;
  setMemberPicker('tf-assignees', taskProject.members, t.assignees, taskLeaderId(t), true);
  $('tf-conflict').hidden = true;
  $('tf-submit').textContent = 'Save task';
  conflictTask = null;
});

document.querySelectorAll('dialog [data-close]').forEach((b) => b.addEventListener('click',
  b.closest('#avatar-form') ? finishAvatarEdit : () => b.closest('dialog').close()));

// =============================================================================
// Senate: Consul, invites, pools, server storage
// =============================================================================

let storageSnapshot = null;

function loadStorageSnapshot() {
  if (isGuest() || !S.board || currentTab() !== 'senate' || senateTab() === 'servers'
    || storageSnapshot?.loading || Date.now() - (storageSnapshot?.readAt || 0) < 30000) return;
  const snapshot = { data: storageSnapshot?.data, loading: true };
  storageSnapshot = snapshot;
  api('GET', '/api/v1/admin/storage').then(({ storage }) => {
    if (storageSnapshot !== snapshot) return;
    Object.assign(snapshot, { data: storage, loading: false, readAt: Date.now() });
    renderSenate(true);
  }).catch(() => {
    if (storageSnapshot === snapshot) Object.assign(snapshot, { loading: false, readAt: Date.now() });
  });
}

let senateLoadSeq = 0;
let senateLoading = false;
function renderSenate(passive = false) {
  if (isGuest() || !S.board) return;
  if (currentTab() !== 'senate') return;
  renderSenateTabs();
  loadStorageSnapshot();
  const pane = $('pane-senate');
  if (!MOD.senate) {
    if (window.LyraSenate) {
      MOD.senate = window.LyraSenate;
      if (!senateInited) { MOD.senate.init(); senateInited = true; }
    } else {
      const statusHost = $('senate-status');
      if (!senateLoading) {
        if (statusHost) {
          clear(statusHost);
          statusHost.append(h('p', { class: 'muted', text: 'Loading Senate\u2026' }));
        }
        const seq = ++senateLoadSeq;
        senateLoading = true;
        ensureSenate().then(() => {
          senateLoading = false;
          if (seq !== senateLoadSeq || isGuest() || !S.board || currentTab() !== 'senate') return;
          renderSenate(false);
        }, (err) => {
          senateLoading = false;
          if (seq !== senateLoadSeq || isGuest() || !S.board || currentTab() !== 'senate') return;
          if (statusHost) renderLazyError(statusHost, () => renderSenate(false), err);
        });
      }
      syncSenateNotebooks();
      return;
    }
  }
  const board = S.board;
  const storage = board.server_storage || storageSnapshot?.data || null;
  const signature = JSON.stringify([viewer(), board.owner, board.agents, board.consul, board.consuls, board.senators,
    board.senate_invites, board.role_badges, board.read_own_ids, board.charter_revisions, board.charter_counts,
    board.charter_migration_notice, board.invites, board.pools, currentRosterOrder(), storage,
    S.view.senateTab, Math.floor(now() / 60)]);
  if (passive && paneRenderKeys.get(pane) === signature) {
    syncSenateNotebooks();
    return;
  }
  B.preserveScroll(pane, () => {
    MOD.senate.renderBody(storage);
  });
  paneRenderKeys.set(pane, signature);
  syncSenateNotebooks();
}

const LAZY_SENATE_FORMS = new Set(['senate-form', 'role-badge-form', 'senator-form', 'pool-rename-form', 'invite-form']);
document.addEventListener('submit', (ev) => {
  if (!MOD.senate && LAZY_SENATE_FORMS.has(ev.target?.id)) { ev.preventDefault(); ensureSenate().catch(() => {}); }
}, true);

// --- Senate tabs: Governance and Servers (Servers hides when GET /servers answers 403) -----------

// The Servers tab appears only once /servers has answered (a 403 never flashes it on screen).
function serversAvailable() { return S.servers.loaded && !S.servers.forbidden; }

function senateTab() { return serversAvailable() ? (S.view.senateTab || 'governance') : 'governance'; }

// Board refreshes repaint the tabs only; the Servers view rebuilds when it opens or its data
// changes (force), so presence traffic never moves focus out of the node list.
function renderSenateTabs(force) {
  const tab = senateTab();
  const wasHidden = $('senate-servers').hidden;
  $('senate-tab-servers').hidden = !serversAvailable();
  document.querySelectorAll('.senate-tab').forEach((b) => {
    const on = b.dataset.senateTab === tab;
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;
  });
  $('senate-governance').hidden = tab !== 'governance';
  $('senate-servers').hidden = tab !== 'servers';
  if (tab === 'servers' && (wasHidden || force)) renderServers();
}

function openSenateSubtab(subtab) {
  if (isGuest()) return;
  S.view.activeTab = 'senate';
  S.view.senateTab = subtab;
  saveView();
  renderTabs();
  renderSenateTabs();
  trackRecentView();
  if (subtab === 'servers' && !S.servers.loaded) loadServers().catch(() => {});
}

function setSenateTab(tab, focus) {
  S.view.senateTab = tab;
  saveView();
  renderSenateTabs();
  loadStorageSnapshot();
  if (tab !== 'servers' && currentTab() === 'senate' && S.board) renderSenate(true);
  trackRecentView();
  if (tab === 'servers' && !S.servers.loaded) loadServers().catch(() => {});
  if (focus) document.querySelector(`.senate-tab[data-senate-tab="${tab}"]`).focus();
}

document.querySelectorAll('.senate-tab').forEach((b) => b.addEventListener('click', () => setSenateTab(b.dataset.senateTab)));

const mqReduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
document.querySelector('.senate-tabs').addEventListener('keydown', (ev) => {
  const tabs = Array.from(document.querySelectorAll('.senate-tab:not([hidden])'));
  const at = tabs.findIndex((t) => t.dataset.senateTab === senateTab());
  const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
  let next = null;
  if (keys[ev.key]) next = tabs[(at + keys[ev.key] + tabs.length) % tabs.length];
  else if (ev.key === 'Home') next = tabs[0];
  else if (ev.key === 'End') next = tabs[tabs.length - 1];
  if (!next) return;
  ev.preventDefault();
  setSenateTab(next.dataset.senateTab, true);
});


function boardConsuls() {
  if (Array.isArray(S.board.consuls)) return S.board.consuls;
  return S.board.consul ? [S.board.consul] : [];
}

// The control a keyboard user lands on (Jobs #4698). select.js shows the native select on coarse pointers and its
// own trigger otherwise, marking the other aria-hidden with tabindex -1, so take the first live control.
function liveControl(root) {
  if (!root) return null;
  return [...root.querySelectorAll('.select-trigger, select, input, textarea, button')].find((el) => !el.disabled
    && el.tabIndex >= 0 && !el.closest('[aria-hidden="true"]') && el.getClientRects().length > 0) || null;
}

// --- Task #175 / Task #184: Unified MemoryNotebook for Senate SPQR Memory and Senator Memory ----

const CHARTER_DISMISSED_KEY = 'lyra.charterMigrationDismissed';
const SENATE_NB = {
  org: null,
  orgDirty: true,
  orgData: null,
  charter: null,
  charterCache: new Map(),
  charterDirty: new Set(B.ROLE_TIERS),
  tier: 'senator',
  charterJump: null,
};

function clearSenateNotebooks() {
  if (SENATE_NB.org) { SENATE_NB.org.destroy(); SENATE_NB.org = null; }
  if (SENATE_NB.charter) { SENATE_NB.charter.destroy(); SENATE_NB.charter = null; }
  SENATE_NB.orgDirty = true;
  SENATE_NB.orgData = null;
  SENATE_NB.charterCache.clear();
  SENATE_NB.charterDirty = new Set(B.ROLE_TIERS);
  SENATE_NB.charterJump = null;
}

function ensureSenateOrgNotebook() {
  const host = $('senate-org-memory-host');
  if (!host || !window.LyraMemoryNotebook) return null;
  if (SENATE_NB.org && host.firstElementChild === SENATE_NB.org.el) return SENATE_NB.org;
  SENATE_NB.org = window.LyraMemoryNotebook.mountNotebook(host, {
    ...nbSharedAdapters(),
    scope: 'org',
    title: 'SPQR notes',
    mode: 'curate',
    emptyText: 'No SPQR notes yet.',
    loadingText: 'Loading SPQR memory\u2026',
    onData: (res) => {
      if (res) {
        SENATE_NB.orgData = res;
        SENATE_NB.orgDirty = false;
      }
    },
    onMutate: () => {
      safeRefreshMemoryCitations();
      if (typeof refreshOpenOrgDialog === 'function') refreshOpenOrgDialog();
      schedule({ board: true });
    },
  });
  if (SENATE_NB.orgData) SENATE_NB.org.setData(SENATE_NB.orgData);
  return SENATE_NB.org;
}

function renderSenateOrgMemory() {
  const sec = $('senate-org-memory-section');
  if (!sec) return;
  const visible = !isGuest() && !!S.board;
  sec.hidden = !visible;
  if (!visible) return;
  ensureSenateOrgNotebook();
}

function invalidateOrgNotebooks(opts) {
  SENATE_NB.orgDirty = true;
  if (SENATE_NB.org && currentTab() === 'senate' && senateTab() === 'governance' && !$('senate-governance')?.hidden) {
    SENATE_NB.orgDirty = false;
    SENATE_NB.org.refresh();
  }
  if (!opts?.skipDialog && typeof refreshOpenOrgDialog === 'function') refreshOpenOrgDialog();
}

function ensureCharterNotebook() {
  const host = $('role-charter-panel');
  if (!host || !window.LyraMemoryNotebook) return null;
  if (SENATE_NB.charter && host.firstElementChild === SENATE_NB.charter.el) return SENATE_NB.charter;
  const tier = 'senator';
  SENATE_NB.charter = window.LyraMemoryNotebook.mountNotebook(host, {
    ...nbSharedAdapters(),
    scope: 'charter',
    tier,
    title: 'Senator notes',
    mode: 'curate',
    emptyText: 'No Senator memory entries yet.',
    loadingText: 'Loading Senator memory\u2026',
    onData: (res) => {
      if (!res || !res.tier) return;
      SENATE_NB.charterCache.set(res.tier, res);
      SENATE_NB.charterDirty.delete(res.tier);
      if (S.board?.charter_counts?.[res.tier]) {
        const active = (res.entries || []).filter((e) => e.status === 'active').length;
        const proposed = (res.entries || []).filter((e) => e.status === 'proposed').length;
        S.board.charter_counts[res.tier] = { active, proposed };
      }
      finishCharterJump();
    },
    onMutate: () => {
      safeRefreshMemoryCitations();
      schedule({ board: true });
    },
  });
  const cached = SENATE_NB.charterCache.get(tier);
  if (cached) SENATE_NB.charter.setData(cached);
  return SENATE_NB.charter;
}

function invalidateCharterNotebooks(tier) {
  const target = tier || 'senator';
  if (!B.ROLE_TIERS.includes(target)) return;
  SENATE_NB.charterDirty.add(target);
  if (SENATE_NB.charter
      && currentTab() === 'senate' && senateTab() === 'governance' && !$('senate-governance')?.hidden) {
    SENATE_NB.charterDirty.delete(target);
    SENATE_NB.charter.refresh();
  }
}

let senateNbLoading = false;
function loadSenateNotebooksLazy() {
  if (window.LyraMemoryNotebook && typeof nbSharedAdapters === 'function') return;
  if (senateNbLoading) return;
  senateNbLoading = true;
  const orgHost = $('senate-org-memory-host');
  const chHost = $('role-charter-panel');
  if (orgHost && !orgHost.childElementCount) orgHost.append(h('p', { class: 'muted', text: 'Loading SPQR memory\u2026' }));
  if (chHost && !chHost.childElementCount) chHost.append(h('p', { class: 'muted', text: 'Loading Senator memory\u2026' }));
  ensureMemoryNotebook().then(() => {
    senateNbLoading = false;
    if (orgHost && !SENATE_NB.org) clear(orgHost);
    if (chHost && !SENATE_NB.charter) clear(chHost);
    renderSenateOrgMemory();
    renderRoles();
    syncSenateNotebooks();
  }, (err) => {
    senateNbLoading = false;
    if (orgHost) renderLazyError(orgHost, () => syncSenateNotebooks(), err);
    if (chHost) renderLazyError(chHost, () => syncSenateNotebooks(), err);
  });
}

function syncSenateNotebooks() {
  if (isGuest() || !S.board || currentTab() !== 'senate' || senateTab() !== 'governance' || $('senate-governance')?.hidden) return;
  if (!window.LyraMemoryNotebook || typeof nbSharedAdapters !== 'function') {
    loadSenateNotebooksLazy();
    return;
  }
  const orgNb = ensureSenateOrgNotebook();
  if (orgNb && SENATE_NB.orgDirty) {
    SENATE_NB.orgDirty = false;
    orgNb.refresh();
  }
  const chNb = ensureCharterNotebook();
  if (chNb && SENATE_NB.charterDirty.has('senator')) {
    SENATE_NB.charterDirty.delete('senator');
    chNb.refresh();
  }
}

function finishCharterJump() {
  const jump = SENATE_NB.charterJump;
  if (!jump || jump.tier !== 'senator' || !SENATE_NB.charter) return;
  if (SENATE_NB.charter.highlightRow(jump.id)) SENATE_NB.charterJump = null;
}

let senateCharterSeq = 0;
async function openSenateCharter(_tier, entryId) {
  if (S.role !== 'owner') return;
  const seq = ++senateCharterSeq;
  SENATE_NB.charterJump = entryId != null ? { tier: 'senator', id: entryId } : null;
  S.view.activeTab = 'senate';
  S.view.senateTab = 'governance';
  saveView();
  renderTabs();
  renderSenate();
  if (!MOD.senate) {
    try {
      await ensureSenate();
    } catch (_err) {
      return;
    }
    if (seq !== senateCharterSeq || isGuest() || currentTab() !== 'senate') return;
    renderSenate(false);
  }
  const sec = $('role-charters-section');
  if (sec) sec.scrollIntoView({ block: 'start', behavior: mqReduceMotion.matches ? 'auto' : 'smooth' });
  const chNb = ensureCharterNotebook();
  if (chNb && entryId != null) chNb.setJumpTarget(entryId);
}

function isMigrationDismissed() {
  try { return localStorage.getItem(CHARTER_DISMISSED_KEY) === '1'; } catch (_e) { return false; }
}

function renderCharterMigrationBanner() {
  const banner = $('charter-migration-banner');
  if (!banner) return;
  const notice = S.board?.charter_migration_notice;
  const show = S.role === 'owner' && !!(notice && notice.imported_count > 0) && !isMigrationDismissed();
  banner.hidden = !show;
  if (show) {
    const n = notice.imported_count;
    $('charter-migration-text').textContent =
      `Imported ${n} entr${n === 1 ? 'y' : 'ies'} from legacy Info and Charter texts: please review the entry split.`;
  }
}

$('charter-migration-dismiss')?.addEventListener('click', () => {
  try { localStorage.setItem(CHARTER_DISMISSED_KEY, '1'); } catch (_e) {}
  renderCharterMigrationBanner();
});

function renderRoles() {
  const sec = $('role-charters-section');
  const supported = !!(S.board && (S.board.charter_revisions || S.board.charter_counts));
  if (sec) sec.hidden = !supported;
  if (!supported) return;
  renderCharterMigrationBanner();
  ensureCharterNotebook();
}

window.addEventListener('beforeunload', (ev) => {
  if (window.LyraMemoryNotebook?.hasUnsavedDrafts()) { ev.preventDefault(); ev.returnValue = ''; }
});

let showCodeSeq = 0;
async function showCode(code, who, handle) {
  const seq = ++showCodeSeq;
  const box = clear($('invite-code'));
  box.hidden = false;
  if (!window.LyraConnectPrompt) {
    box.append(h('p', { class: 'muted', text: 'Loading connect prompt\u2026' }));
    try {
      await ensureConnectPrompt();
    } catch (err) {
      if (seq === showCodeSeq) renderLazyError(box, () => showCode(code, who, handle), err);
      return;
    }
    if (seq !== showCodeSeq || !S.me || $('main').hidden || !window.LyraConnectPrompt) return;
    clear(box);
  }
  if (seq !== showCodeSeq || !S.me || $('main').hidden) return;
  const CP = window.LyraConnectPrompt;
  let mode = CP.DEFAULT_MODE;
  let flashTimer = null;
  const status = h('span', { class: 'invite-status', role: 'status', 'aria-live': 'polite' });

  const promptText = (m) => CP.buildInviteConnectPrompt({ mode: m, code: code, handle: handle || '', displayName: who || '' });
  const pre = h('pre', { class: 'connect-prompt', tabindex: '0', 'aria-label': 'Connect prompt', text: promptText(mode) });
  const codeNode = h('code', { text: code });

  const modeEntries = [];
  const toggle = h('div', { class: 'seg invite-mode', role: 'radiogroup', 'aria-label': 'Connect prompt style' });
  CP.MODES.forEach((m) => {
    const on = m.id === mode;
    const btn = h('button', {
      type: 'button', class: 'seg-btn', role: 'radio', 'data-invite-mode': m.id,
      'aria-checked': String(on), tabindex: on ? '0' : '-1',
      onclick: () => setMode(m.id, false),
    }, m.label);
    modeEntries.push({ id: m.id, btn });
    toggle.append(btn);
  });
  function setMode(next, focus) {
    if (next !== mode) {
      mode = next;
      modeEntries.forEach((e) => {
        const on = e.id === mode;
        e.btn.setAttribute('aria-checked', String(on));
        e.btn.tabIndex = on ? 0 : -1;
      });
      pre.textContent = promptText(mode);
    }
    if (focus) {
      const active = modeEntries.find((e) => e.id === mode);
      if (active) active.btn.focus();
    }
  }
  toggle.addEventListener('keydown', (ev) => {
    if (ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    let idx = modeEntries.findIndex((e) => e.id === mode);
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') idx = (idx + 1) % modeEntries.length;
    else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowUp') idx = (idx - 1 + modeEntries.length) % modeEntries.length;
    else if (ev.key === 'Home') idx = 0;
    else if (ev.key === 'End') idx = modeEntries.length - 1;
    else return;
    ev.preventDefault();
    setMode(modeEntries[idx].id, true);
  });

  const say = (text, ok) => {
    clearTimeout(flashTimer);
    status.textContent = text;
    status.classList.toggle('is-ok', !!ok);
    flashTimer = setTimeout(() => { status.textContent = ''; status.classList.remove('is-ok'); }, 2400);
  };
  const copyOrFail = async (text, selectNode) => {
    // Use async Clipboard API when available, or hidden textarea fallback on plain-HTTP LANs.
    const ok = await copyText(text);
    say(ok ? 'Copied' : 'Select the text and copy it', ok);
    if (!ok && selectNode) {
      const range = document.createRange();
      range.selectNodeContents(selectNode);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    }
  };

  box.append(
    h('strong', { text: `One-time invite${who ? ` for ${who}` : ''} (shown once, expires in 24 hours)` }),
    codeNode,
    toggle, pre,
    h('div', { class: 'invite-actions' },
      h('button', { type: 'button', class: 'primary', onclick: () => copyOrFail(promptText(mode), pre) }, 'Copy connect prompt'),
      h('button', { type: 'button', class: 'ghost', onclick: () => copyOrFail(code, codeNode) }, 'Copy code'),
      status),
    h('span', { class: 'muted', text: 'Paste into an AI agent on the target host to connect via Legatus (recommended; see docs/QUICK_CONNECT.md). For an open Claude Code session, /lyra-link join also works.' }));
  box.scrollIntoView({ block: 'nearest' });
}

// --- Senate Servers: offline world map, filterable node list, add, edit and delete ---------

async function loadServers() {
  if (isGuest()) return;
  const sv = S.servers;
  const seq = ++sv.seq;
  sv.loading = true;
  try {
    const r = await api('GET', '/api/v1/servers');
    if (seq !== sv.seq) return;
    sv.list = r.servers || [];
    sv.loaded = true;
    sv.forbidden = false;
    sv.error = '';
    if (sv.selectedId != null && !sv.list.some((n) => n.id === sv.selectedId)) sv.selectedId = null;
  } catch (e) {
    if (seq !== sv.seq) return;
    if (e.status === 403) { sv.forbidden = true; sv.loaded = true; sv.list = []; sv.error = ''; }
    else if (e.status !== 401 && e.name !== 'AbortError') {
      sv.loaded = true;                       // the tab shows, with the error, and the next event retries
      sv.error = `Could not load the servers: ${e.message}`;
    }
  }
  if (seq === sv.seq) sv.loading = false;
  if (S.board && S.view) renderSenateTabs(true);
  if ($('qs-dialog')?.open) { S.qs.all = quickItems(); renderQuick(); }
}

function scheduleServers() {
  if (!S.servers.loaded && currentTab() !== 'senate') return;
  clearTimeout(S.servers.timer);
  S.servers.timer = setTimeout(() => loadServers().catch(() => {}), 200);
}

function fmtCoord(lat, lon) {
  if (lat == null || lon == null) return null;
  const f = (v, pos, neg) => `${fmtNum(Math.abs(v), 2)}° ${v >= 0 ? pos : neg}`;
  return `${f(lat, 'N', 'S')}, ${f(lon, 'E', 'W')}`;
}

function serverWhere(n) { return [n.city, n.region].filter(Boolean).join(', '); }

function serverPill(status) {
  const cls = { active: 'ok', maintenance: 'warn', offline: 'bad' }[status] || '';
  return h('span', { class: 'pill ' + cls, text: SERVER_STATUS_LABEL[status] || status });
}

function renderServers() {
  const sv = S.servers;
  const ae = document.activeElement;
  const pagerBox = $('servers-pager');
  const pagerDir = ae && pagerBox && pagerBox.contains(ae) ? ae.dataset.pagerDir : null;
  const counts = B.serverCounts(sv.list);
  $('servers-count').textContent = !sv.loaded ? 'Loading…'
    : `${counts.total} node${counts.total === 1 ? '' : 's'}, ${counts.active} active`;
  $('servers-error').textContent = sv.error;
  const chips = clear($('servers-status'));
  [['all', 'All', counts.total]].concat(B.SERVER_STATUSES.map((s) => [s, SERVER_STATUS_LABEL[s], counts[s]])).forEach(([k, label, n]) =>
    chips.append(h('button', { type: 'button', class: 'filter', 'aria-pressed': String(sv.status === k), 'data-status': k,
      onclick: () => { sv.status = k; sv.page = 1; renderServers(); } },
    k === 'all' ? null : h('span', { class: 'sv-dot is-' + k, 'aria-hidden': 'true' }), label,
    h('span', { class: 'filter-n tnum', text: String(n) }))));
  const shown = B.filterServers(sv.list, { text: sv.text, status: sv.status });
  const unplaced = MOD.map ? shown.filter((n) => !MOD.map.project(n.lat, n.lon)).length : 0;

  const mapBox = clear($('servers-map'));
  if (MOD.map) {
    mapBox.append(MOD.map.render(document, { nodes: shown, selectedId: sv.selectedId, hoverId: sv.hoverId,
      label: `Server locations, ${shown.length - unplaced} on the map`,
      onSelect: (n) => selectServer(n.id, { fromMap: true }), onHover: (n) => hoverServer(n ? n.id : null) }));
  } else if (sv.mapErr) {
    renderLazyError(mapBox, () => { sv.mapErr = null; renderServers(); }, sv.mapErr);
  } else {
    mapBox.append(h('p', { class: 'muted', text: 'Loading map\u2026' }));
    if (!sv.mapLoading) {
      sv.mapLoading = true;
      ensureWorldMap().then(() => {
        sv.mapLoading = false;
        sv.mapErr = null;
        renderServers();
      }, (err) => {
        sv.mapLoading = false;
        sv.mapErr = err;
        renderServers();
      });
    }
  }
  if (unplaced) {
    mapBox.append(h('p', { class: 'muted note servers-unplaced',
      text: `${unplaced} node${unplaced === 1 ? ' has' : 's have'} no coordinates and ${unplaced === 1 ? 'is' : 'are'} listed only.` }));
  }

  const paged = B.paginate(shown, sv.page || 1, B.LIST_PAGE_SIZE);
  sv.page = paged.page;
  const list = clear($('servers-list'));
  if (!shown.length) {
    list.append(h('p', { class: 'list-empty', text: !sv.loaded ? 'Loading servers…'
      : sv.list.length ? 'No servers match this filter.' : 'No servers yet. Add the first one.' }));
  }
  for (const n of paged.items) {
    const sel = n.id === sv.selectedId;
    const row = h('button', { type: 'button', class: 'server-row' + (sel ? ' is-selected' : '') + (n.id === sv.hoverId ? ' is-hover' : ''),
      'aria-pressed': String(sel), 'data-id': n.id,
      onclick: () => selectServer(n.id, {}),
      onpointerenter: () => hoverServer(n.id), onpointerleave: () => hoverServer(null) },
    h('span', { class: 'sv-dot is-' + n.status, 'aria-hidden': 'true' }),
    h('span', { class: 'sv-name' }, h('strong', { class: 'clip', text: n.name || n.slug }),
      h('span', { class: 'muted clip sv-slug', text: n.slug })),
    h('span', { class: 'sv-status', text: SERVER_STATUS_LABEL[n.status] || n.status }),
    h('span', { class: 'sv-where clip', text: serverWhere(n) || 'No location' }),
    h('span', { class: 'sv-addr clip', text: n.address || '' }));
    list.append(h('div', { role: 'listitem', class: 'server-item' }, row));
  }
  renderPagerSlot('servers-pager', paged.page, paged.pages, shown.length, B.LIST_PAGE_SIZE, 'Server pages',
    (p, dir) => {
      sv.page = p;
      renderServers();
      focusListPager($('servers-pager'), dir, list.querySelector('.server-row'));
    });
  if (pagerDir) focusListPager(pagerBox, pagerDir, list.querySelector('.server-row'));
  renderServerDetail();
}

function renderServerDetail() {
  const sv = S.servers;
  const box = clear($('servers-detail'));
  const n = sv.list.find((x) => x.id === sv.selectedId);
  if (!n) {
    box.append(h('p', { class: 'muted servers-hint', text: sv.list.length
      ? 'Select a server on the map or in the list to see its details.' : 'Servers you add appear on the map and here.' }));
    return;
  }
  const kv = h('dl', { class: 'kv' });
  const add = (k, v) => { if (v != null && v !== '') kv.append(h('dt', { text: k }), h('dd', {}, v)); };
  add('Slug', h('code', { class: 'sv-code', text: n.slug }));
  add('Kind', SERVER_KIND_LABEL[n.kind] || n.kind);
  add('Provider', n.provider);
  add('Location', serverWhere(n));
  add('Coordinates', fmtCoord(n.lat, n.lon) || 'not set');
  add('Address', n.address ? h('code', { class: 'sv-code', text: n.address }) : null);
  add('Lyra host', n.host_ref ? (hostRow(n.host_ref) ? `${hostName(n.host_ref)} (${n.host_ref})` : n.host_ref) : null);
  add('Purpose', n.purpose);
  add('Notes', n.notes);
  add('Updated', n.updated_at ? agoNode(n.updated_at) : null);
  box.append(h('div', { class: 'sv-detail-head' }, h('span', { class: 'sv-dot is-' + n.status, 'aria-hidden': 'true' }),
    h('h3', { class: 'sv-detail-name', text: n.name || n.slug }), serverPill(n.status)),
  kv,
  h('div', { class: 'rail-actions' },
    h('button', { type: 'button', class: 'ghost', onclick: () => openServerDialog(n) }, 'Edit server'),
    h('button', { type: 'button', class: 'danger', onclick: () => deleteServer(n) }, 'Delete')));
}

function selectServer(id, opts) {
  const sv = S.servers;
  sv.selectedId = sv.selectedId === id && !(opts && opts.fromMap) ? null : id;
  if (opts && opts.fromMap) {
    const shown = B.filterServers(sv.list, { text: sv.text, status: sv.status });
    const idx = shown.findIndex((x) => x.id === id);
    if (idx >= 0) {
      const wantPage = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
      if (wantPage !== (sv.page || 1)) {
        sv.page = wantPage;
        renderServers();
      }
    }
  }
  const map = document.querySelector('#servers-map .wmap');
  if (map && MOD.map) MOD.map.mark(map, { selectedId: sv.selectedId, hoverId: sv.hoverId });
  document.querySelectorAll('.server-row').forEach((r) => {
    const sel = sv.selectedId != null && r.dataset.id === String(sv.selectedId);
    r.classList.toggle('is-selected', sel);
    r.setAttribute('aria-pressed', String(sel));
  });
  renderServerDetail();
  const row = document.querySelector(`.server-row[data-id="${id}"]`);
  if (row && opts && opts.fromMap) row.scrollIntoView({ block: 'nearest' });
}

// Hover links a pin and its row without rebuilding either.
function hoverServer(id) {
  const sv = S.servers;
  if (sv.hoverId === id) return;
  sv.hoverId = id;
  const map = document.querySelector('#servers-map .wmap');
  if (map && MOD.map) MOD.map.mark(map, { selectedId: sv.selectedId, hoverId: id });
  document.querySelectorAll('.server-row').forEach((r) => r.classList.toggle('is-hover', id != null && r.dataset.id === String(id)));
}

$('servers-filter').addEventListener('input', (ev) => { S.servers.text = ev.target.value; S.servers.page = 1; renderServers(); });
$('server-add').addEventListener('click', () => openServerDialog(null));

const SERVER_FIELDS = { name: 'sv-name', slug: 'sv-slug', kind: 'sv-kind', status: 'sv-status', provider: 'sv-provider',
  city: 'sv-city', region: 'sv-region', lat: 'sv-lat', lon: 'sv-lon', address: 'sv-address', host_ref: 'sv-host',
  purpose: 'sv-purpose', notes: 'sv-notes' };
let editingServer = null;

function openServerDialog(n) {
  editingServer = n;
  $('server-dialog-title').textContent = n ? 'Edit server' : 'Add server';
  $('sv-submit').textContent = n ? 'Save server' : 'Add server';
  const kind = clear($('sv-kind'));
  B.SERVER_KINDS.forEach((k) => kind.append(h('option', { value: k, text: SERVER_KIND_LABEL[k] || k })));
  const status = clear($('sv-status'));
  B.SERVER_STATUSES.forEach((k) => status.append(h('option', { value: k, text: SERVER_STATUS_LABEL[k] || k })));
  for (const [key, id] of Object.entries(SERVER_FIELDS)) {
    const v = n ? n[key] : (key === 'kind' ? 'server' : key === 'status' ? 'active' : '');
    $(id).value = v == null ? '' : String(v);
    $(id).removeAttribute('aria-invalid');
  }
  $('sv-error').textContent = '';
  $('server-dialog').showModal();
  $('sv-name').focus();
}

function readServerForm() {
  const out = {};
  for (const [key, id] of Object.entries(SERVER_FIELDS)) out[key] = $(id).value.trim();
  out.slug = out.slug.toLowerCase();
  return out;
}

$('server-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const f = readServerForm();
  const errs = B.serverErrors(f);
  for (const [key, id] of Object.entries(SERVER_FIELDS)) {
    if (errs[key]) $(id).setAttribute('aria-invalid', 'true'); else $(id).removeAttribute('aria-invalid');
  }
  const keys = Object.keys(SERVER_FIELDS).filter((k) => errs[k]);
  if (keys.length) {
    $('sv-error').textContent = keys.map((k) => errs[k]).join(' ');
    $(SERVER_FIELDS[keys[0]]).focus();
    return;
  }
  const opt = (v) => (v === '' ? null : v);
  const body = { slug: f.slug, name: f.name, kind: f.kind || 'server', status: f.status || 'active',
    provider: opt(f.provider), city: opt(f.city), region: opt(f.region), address: opt(f.address), host_ref: opt(f.host_ref),
    purpose: opt(f.purpose), notes: opt(f.notes),
    lat: f.lat === '' ? null : Number(f.lat), lon: f.lon === '' ? null : Number(f.lon) };
  const was = editingServer;
  $('sv-submit').disabled = true;
  try {
    const r = was ? await api('PATCH', `/api/v1/servers/${was.id}`, body) : await api('POST', '/api/v1/servers', body);
    $('server-dialog').close();
    S.servers.selectedId = r.server.id;
    toast(`${was ? 'Saved' : 'Added'} ${r.server.name}.`, 'ok');
    await loadServers();
  } catch (e) {
    $('sv-error').textContent = e.data && e.data.error === 'server_exists'
      ? 'A server with this slug already exists. Choose another slug.' : e.message;
    if (e.data && e.data.error === 'server_exists') { $('sv-slug').setAttribute('aria-invalid', 'true'); $('sv-slug').focus(); }
  } finally {
    $('sv-submit').disabled = false;
  }
});

async function deleteServer(n) {
  if (!window.confirm(`Delete ${n.name}? It leaves the map and the list.`)) return;
  try {
    await api('DELETE', `/api/v1/servers/${n.id}`);
    if (S.servers.selectedId === n.id) S.servers.selectedId = null;
    toast(`Deleted ${n.name}.`, 'ok');
    await loadServers();
  } catch (e) {
    toast(`Could not delete ${n.name}: ${e.message}`, 'bad');
  }
}

// =============================================================================
// Message search: "Search chat" in the thread header, and messages in the quick switcher
// =============================================================================

// Snippet text with the query marked (built from text nodes and <mark>, never HTML). Callers pass
// server snippets through plainExcerpt first, so card JSON and Markdown markers never show.
function snippetNode(text, query, cls) {
  return h('span', { class: cls }, B.highlightParts(text, query).map((part) => (part.hit
    ? h('mark', { class: 'hit', text: part.text }) : part.text)));
}

function senderLabel(sender) {
  if (!sender) return 'Unknown';
  return sender.kind === 'owner' || sender.id === ownerId() ? 'You' : (sender.display_name || sender.handle || 'Agent');
}

function openThreadSearch() {
  if (!S.conv || S.conv.id == null) return;
  const t = S.ts;
  t.open = true;
  $('thread-search').hidden = false;
  renderThreadHeader();
  const input = $('ts-input');
  input.focus();
  input.select();
  t.shown = !!t.q;
  renderThreadSearch();
}

// forget (leaving the conversation) also clears the query, the results and any request in flight.
function closeThreadSearch(restoreFocus, forget) {
  const t = S.ts;
  const was = t.open;
  clearTimeout(t.timer);
  if (forget) {
    t.seq++;
    if (t.abort) { t.abort.abort(); t.abort = null; }
    t.q = ''; t.results = []; t.sel = 0; t.loading = false; t.error = '';
    $('ts-input').value = '';
  }
  t.open = false;
  t.shown = false;
  $('thread-search').hidden = true;
  renderThreadSearch();
  if (was && S.conv) renderThreadHeader();
  if (restoreFocus) { const b = $('conv-header').querySelector('.conv-search-btn'); if (b) b.focus(); }
}

function scheduleThreadSearch() {
  const t = S.ts;
  clearTimeout(t.timer);
  t.timer = setTimeout(runThreadSearch, 180);
}

async function runThreadSearch() {
  const t = S.ts;
  const q = $('ts-input').value.trim();
  const seq = ++t.seq;
  if (t.abort) { t.abort.abort(); t.abort = null; }
  if (!S.conv || S.conv.id == null || !B.searchable(q)) {
    t.q = ''; t.results = []; t.sel = 0; t.page = 1; t.loading = false; t.error = ''; t.shown = false;
    renderThreadSearch();
    return;
  }
  const convId = S.conv.id;
  const ac = new AbortController();
  t.abort = ac;
  t.loading = true;
  t.shown = true;
  renderThreadSearch();
  try {
    const r = await api('GET', B.searchPath(q, { convId, limit: 30 }), undefined, {}, { signal: ac.signal });
    if (seq !== t.seq || !S.conv || S.conv.id !== convId) return;
    t.q = q; t.results = r.results || []; t.sel = 0; t.page = 1; t.error = '';
  } catch (e) {
    if (seq !== t.seq || e.name === 'AbortError') return;
    t.q = q; t.results = []; t.sel = 0; t.page = 1; t.error = e.status ? `Search failed: ${e.message}` : 'Search failed: network error';
  }
  if (t.abort === ac) t.abort = null;
  t.loading = false;
  renderThreadSearch();
}

function renderThreadSearch() {
  const t = S.ts;
  const list = clear($('ts-results'));
  const input = $('ts-input');
  const count = $('ts-count');
  const typed = input.value.trim();
  count.textContent = !t.open || !typed ? '' : t.loading ? 'Searching…' : t.error ? ''
    : `${t.results.length}${t.results.length === 30 ? '+' : ''} match${t.results.length === 1 ? '' : 'es'}`;
  const show = t.open && t.shown && !!typed && !t.loading;
  list.hidden = !show;
  input.setAttribute('aria-expanded', String(show));
  if (!show || t.error || !t.results.length) {
    renderPagerSlot('ts-pager', 1, 1, 0, B.LIST_PAGE_SIZE, 'Search result pages', () => {});
  }
  if (!show) { input.removeAttribute('aria-activedescendant'); return; }
  if (t.error) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: t.error })); return; }
  if (!t.results.length) { list.append(h('li', { class: 'ts-empty', role: 'presentation', text: 'No messages match.' })); return; }
  const total = t.results.length;
  t.sel = Math.max(0, Math.min(t.sel, total - 1));
  const paged = B.paginate(t.results, t.page || 1, B.LIST_PAGE_SIZE);
  t.page = paged.page;
  const start = (paged.page - 1) * B.LIST_PAGE_SIZE;
  if (paged.items.length && (t.sel < start || t.sel >= start + paged.items.length)) {
    t.sel = start;
  }
  paged.items.forEach((r, offset) => {
    const i = start + offset;
    list.append(h('li', { id: 'ts-opt-' + i, role: 'option', class: 'ts-item', 'aria-selected': String(i === t.sel),
      'data-msg-id': r.id,
      onpointerdown: (ev) => ev.preventDefault(),        // keep focus in the field
      onclick: () => pickThreadResult(i),
      onmousemove: () => { if (t.sel !== i) { t.sel = i; renderThreadSearch(); } } },
    h('span', { class: 'ts-meta' }, h('strong', { text: senderLabel(r.sender) }),
      h('time', { datetime: new Date(r.created_at * 1000).toISOString(), 'data-tip': fullTime(r.created_at), text: shortTime(r.created_at) }),
      h('span', { class: 'ts-id', text: '#' + r.id })),
    snippetNode(B.plainExcerpt(r.snippet || r.excerpt || ''), t.q, 'ts-snippet')));
  });
  renderPagerSlot('ts-pager', paged.page, paged.pages, total, B.LIST_PAGE_SIZE, 'Search result pages',
    (p) => {
      t.page = p;
      t.sel = (p - 1) * B.LIST_PAGE_SIZE;
      renderThreadSearch();
      input.focus({ preventScroll: true });
    }, { compact: true, keepFocus: true });
  input.setAttribute('aria-activedescendant', 'ts-opt-' + t.sel);
  const active = $('ts-opt-' + t.sel);
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function pickThreadResult(i) {
  const r = S.ts.results[i];
  if (!r) return;
  S.ts.sel = i;
  S.ts.shown = false;                       // the list closes so the message is visible; typing reopens it
  renderThreadSearch();
  jumpToMessage(r.id, { convId: r.conversation_id });
}

$('ts-input').addEventListener('input', () => { S.ts.shown = true; S.ts.sel = 0; S.ts.page = 1; scheduleThreadSearch(); renderThreadSearch(); });
$('ts-input').addEventListener('focus', () => { if (S.ts.q && !S.ts.shown) { S.ts.shown = true; renderThreadSearch(); } });
$('ts-input').addEventListener('keydown', (ev) => {
  const t = S.ts;
  const n = t.results.length;
  if (ev.key === 'Escape') {
    ev.preventDefault();
    ev.stopPropagation();
    if (t.shown && n) { t.shown = false; renderThreadSearch(); } else closeThreadSearch(true);
  } else if ((ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && n) {
    ev.preventDefault();
    if (!t.shown) t.shown = true;
    else {
      t.sel = (t.sel + (ev.key === 'ArrowDown' ? 1 : -1) + n) % n;
      t.page = B.pageForIndex(t.sel, B.LIST_PAGE_SIZE);
    }
    renderThreadSearch();
  } else if ((ev.key === 'PageDown' || ev.key === 'PageUp') && n) {
    ev.preventDefault();
    t.shown = true;
    t.sel = ev.key === 'PageDown'
      ? Math.min(n - 1, t.sel + B.LIST_PAGE_SIZE)
      : Math.max(0, t.sel - B.LIST_PAGE_SIZE);
    t.page = B.pageForIndex(t.sel, B.LIST_PAGE_SIZE);
    renderThreadSearch();
  } else if (ev.key === 'Enter') {
    ev.preventDefault();
    clearTimeout(t.timer);
    if (n && t.q === $('ts-input').value.trim()) pickThreadResult(t.sel);
    else runThreadSearch();
  }
});
$('ts-close').addEventListener('click', () => closeThreadSearch(true));
document.addEventListener('pointerdown', (ev) => {
  if (S.ts.shown && !ev.target.closest('#thread-search')) { S.ts.shown = false; renderThreadSearch(); }
});

// Quick switcher: queries of two characters or more also search message text (newest first).
function quickConvLabel(r) {
  const c = S.convs.find((x) => x.id === r.conversation_id);
  if (c) return convTitle(c);
  return r.conversation_title || 'Conversation';
}

function scheduleQuickMessages() {
  const qs = S.qs;
  clearTimeout(qs.msgTimer);
  const q = $('qs-input').value.trim();
  if (!B.searchable(q, 2)) {
    qs.msgSeq = (qs.msgSeq || 0) + 1;
    if (qs.msgAbort) { qs.msgAbort.abort(); qs.msgAbort = null; }
    qs.msgs = []; qs.msgQ = '';
    return;
  }
  qs.msgTimer = setTimeout(() => runQuickMessages(q), 180);
}

async function runQuickMessages(q) {
  const qs = S.qs;
  const seq = qs.msgSeq = (qs.msgSeq || 0) + 1;
  if (qs.msgAbort) qs.msgAbort.abort();
  const ac = new AbortController();
  qs.msgAbort = ac;
  try {
    const r = await api('GET', B.searchPath(q, { limit: 8 }), undefined, {}, { signal: ac.signal });
    if (seq !== qs.msgSeq || !$('qs-dialog').open) return;
    qs.msgs = r.results || [];
    qs.msgQ = q;
  } catch (_e) {
    if (seq !== qs.msgSeq) return;
    qs.msgs = []; qs.msgQ = q;
  }
  if (qs.msgAbort === ac) qs.msgAbort = null;
  if ($('qs-input').value.trim() === q) renderQuick();
}

function quickMessageItems() {
  const qs = S.qs;
  const q = $('qs-input').value.trim();
  if (!qs.msgs || !qs.msgs.length || qs.msgQ !== q) return [];
  return qs.msgs.map((r) => {
    const who = senderLabel(r.sender);
    const where = quickConvLabel(r);
    return { kind: shortTime(r.created_at), message: r, query: q,
      label: who === where ? who : `${who} in ${where}`, sub: B.plainExcerpt(r.snippet || r.excerpt || ''),
      avatar: r.sender && r.sender.kind === 'agent' ? (agentById(r.sender.id) || r.sender) : null,
      run: () => jumpToMessage(r.id, { convId: r.conversation_id }) };
  });
}

// =============================================================================
// Power-user ergonomics: quick switcher, stepping, shortcuts
// =============================================================================

function fuzzy(query, text) {
  const q = query.toLowerCase().replace(/\s+/g, '');
  const t = text.toLowerCase();
  if (!q) return 1;
  if (t.startsWith(q)) return 100 - t.length / 100;
  const idx = t.indexOf(q);
  if (idx !== -1) return 60 - idx / 10;
  let ti = 0; let score = 0; let run = 0;
  for (const ch of q) {
    const at = t.indexOf(ch, ti);
    if (at === -1) return 0;
    run = at === ti ? run + 1 : 0;
    score += 1 + run + (at === 0 || /[\s@._-]/.test(t[at - 1]) ? 3 : 0);
    ti = at + 1;
  }
  return Math.min(50, score);
}

function findTaskWithProject(taskId) {
  for (const p of (S.board && S.board.projects) || []) {
    const t = (p.tasks || []).find((x) => x.id === taskId);
    if (t) return { project: p, task: t };
  }
  return null;
}

function openRecentTask(projectId, taskId) {
  const found = findTaskWithProject(taskId);
  const p = found ? found.project : null;
  const t = found ? found.task : null;
  if (!p || !t) { toast(`Task #${taskId} is not on the board.`, 'bad'); return; }
  S.view.activeProjectId = p.id;
  S.view.projectView = 'detail';
  if (S.view.taskStatusFilter && S.view.taskStatusFilter !== 'all' && S.view.taskStatusFilter !== t.status) {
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

function agentProviderKey(a) {
  const pool = a.pool && (S.board?.pools || []).find((p) => p.id === a.pool.id);
  const raw = (pool && pool.provider) || (a.pool && a.pool.provider) || (a.presence && a.presence.provider);
  return providerKey(raw);
}

function ensureAgentPageVisible(agentId) {
  if (!S.board) return;
  const agents = S.board.agents || [];
  const target = agentById(agentId);
  if (!target) return;
  const admitted = agents.filter((a) => a.status === 'admitted');
  if (target.status !== 'admitted') {
    const revoked = stableAgents(agents.filter((a) => a.status !== 'admitted'), true);
    const idx = revoked.findIndex((a) => a.id === target.id);
    if (idx >= 0) S.agentPages.revoked = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
    return;
  }
  const byProvider = S.view.agentGroupMode === 'provider';
  const provKey = agentProviderKey(target);
  let items;
  if (byProvider) {
    if (S.view.expandedProviderIds && S.view.expandedProviderIds.includes(provKey)) {
      S.view.expandedProviderIds = S.view.expandedProviderIds.filter((k) => k !== provKey);
    }
    items = providerRosterItems(provKey, (S.board.pools || []).filter(p => providerKey(p.provider) === provKey),
      admitted.filter(a => !a.pool && agentProviderKey(a) === provKey), admitted);
  } else items = machineRosterItems(admitted);
  for (const [index, item] of items.entries()) {
    const ai = item.agents.findIndex(a => a.id === agentId);
    if (ai >= 0) {
      const page = B.pageForIndex(index, B.LIST_PAGE_SIZE);
      if (byProvider) S.agentPages.pools[provKey] = page;
      else S.agentPages.hosts = page;
      S.agentPages.groups[item.scope] = B.pageForIndex(ai, B.LIST_PAGE_SIZE);
      break;
    }
  }
}

function openRosterAgent(agentId) {
  if (isGuest()) return;
  const a = agentById(agentId);
  if (!a || a.status !== 'admitted') return;
  if (!S.view.expandedAgentIds.includes(a.id)) S.view.expandedAgentIds.push(a.id);
  // In "By provider" mode, expandedProviderIds tracks collapsed providers: reveal only this agent's provider.
  const provKey = agentProviderKey(a);
  if (S.view.expandedProviderIds && S.view.expandedProviderIds.includes(provKey)) {
    S.view.expandedProviderIds = S.view.expandedProviderIds.filter((k) => k !== provKey);
  }
  ensureAgentPageVisible(a.id);
  S.focusedAgentId = a.id;
  if (!mqDesktop.matches) S.view.activeTab = 'agents';
  else if (S.view.sidebarCollapsed) { S.view.sidebarCollapsed = false; applySidebar(); }
  saveView();
  renderTabs();
  renderAgents();
  trackRecentView();
  requestAnimationFrame(() => {
    const row = Array.from(document.querySelectorAll(`.agent[data-agent-id="${a.id}"] .agent-main`))
      .find((el) => el.getClientRects().length);
    if (row) { row.scrollIntoView({ block: 'center' }); row.focus({ preventScroll: true }); }
  });
}

function openSectionFromQuick(section) {
  if (section === 'senate') { openSenateSubtab('governance'); return; }
  if (section === 'servers') { openSenateSubtab('servers'); return; }
  if (section === 'chats') {
    S.view.activeTab = 'chats';
    S.view.mobileChatView = 'list';
    saveView();
    renderTabs();
    trackRecentView();
    maybeMarkRead();
    return;
  }
  if (section === 'projects') {
    S.view.activeTab = 'projects';
    S.view.projectView = 'list';
    saveView();
    renderTabs();
    renderProjects();
    trackRecentView();
    return;
  }
  setTab(section);
}

function currentView() {
  if (!S.view || !S.board) return null;
  if (TH.taskId != null && $('task-history-dialog').open) {
    return { type: 'task', id: TH.taskId };
  }
  const tab = currentTab();
  if (tab === 'chats') {
    if (S.conv && S.conv.id != null && (mqWide.matches || S.view.mobileChatView === 'thread')) {
      return { type: 'conv', id: S.conv.id };
    }
    if (S.conv && S.conv.pendingTo && (mqWide.matches || S.view.mobileChatView === 'thread')) {
      return { type: S.conv.kind === 'human_dm' ? 'human' : 'agent', id: S.conv.pendingTo.id };
    }
    return { type: 'section', id: 'chats' };
  }
  if (tab === 'projects') {
    const p = activeProject();
    if (p && (mqWide.matches || S.view.projectView === 'detail')) {
      return { type: 'project', id: p.id };
    }
    return { type: 'section', id: 'projects' };
  }
  if (tab === 'agents') {
    const expanded = S.view.expandedAgentIds || [];
    const aid = S.focusedAgentId != null && expanded.includes(S.focusedAgentId)
      ? S.focusedAgentId
      : (expanded.length ? expanded[expanded.length - 1] : null);
    const a = aid != null ? agentById(aid) : null;
    if (a && a.status === 'admitted' && !isGuest()) return { type: 'roster', id: a.id };
    return { type: 'section', id: 'agents' };
  }
  if (tab === 'senate') {
    return { type: 'section', id: S.view.senateTab === 'servers' && !isGuest() && !S.servers.forbidden ? 'servers' : 'senate' };
  }
  return { type: 'section', id: tab };
}

function seedRecentView() {
  const v = currentView();
  if (recentViews) recentViews.seed(v);
  const jv = v && v.type !== 'task' ? v : null;
  if (jumplist && !jumplistRestoring) {
    if (!jumplist.current()) jumplist.seed(jv);
    else if (jv) jumplist.push(jv);
  }
  syncChatTabFromView((jv && (jv.type === 'conv' || jv.type === 'agent' || jv.type === 'human')) ? jv : activeChatView());
  renderChatTabs();
}

function trackRecentView() {
  const v = currentView();
  if (recentViews) recentViews.transition(v);
  if (jumplist && !jumplistRestoring && v && v.type !== 'task') jumplist.push(v);
  syncChatTabFromView(v);
  renderChatTabs();
}

function activeChatView() {
  if (!S.conv) return null;
  if (S.conv.id != null) return { type: 'conv', id: S.conv.id };
  if (S.conv.pendingTo) return { type: S.conv.kind === 'human_dm' ? 'human' : 'agent', id: S.conv.pendingTo.id };
  return null;
}

function saveConvScroll() {
  const box = $('messages');
  if (!S.conv || S.conv.id == null || S.msgsConvId !== S.conv.id || !box || !box.clientHeight) return;
  const id = S.conv.id;
  convScrollPos.delete(id);
  convScrollPos.set(id, { scrollTop: box.scrollTop, atBottom: !S.win.hasAfter && nearBottom(box) });
  while (convScrollPos.size > CONV_SCROLL_MAX) convScrollPos.delete(convScrollPos.keys().next().value);
}

function restoreConvScroll(convId) {
  const pos = convScrollPos.get(convId);
  const box = $('messages');
  if (!pos || pos.atBottom || !box || !box.clientHeight) return;
  S.win.quietUntil = Math.max(S.win.quietUntil, Date.now() + 300);
  box.scrollTop = pos.scrollTop;
  noteView();
}

function isValidChatTab(entry) {
  if (!entry || typeof entry !== 'object') return false;
  if (entry.type === 'conv') {
    if (S.snap.convs.committed === 0) return true;
    return S.convs.some((c) => c.id === entry.id);
  }
  if (entry.type === 'agent') {
    if (isGuest()) return false;
    if (!S.board) return true;
    return (S.board.agents || []).some((a) => a.id === entry.id && a.status === 'admitted');
  }
  if (entry.type === 'human') {
    if (!S.board || S.snap.people.committed === 0) return true;
    return (S.people || []).some((p) => p.id === entry.id);
  }
  return false;
}

function pruneChatTabs() {
  if (!chatTabs) return;
  if (S.snap.convs.committed > 0) {
    for (const t of chatTabs.list()) {
      if (t.type === 'agent' || t.type === 'human') {
        const dm = t.type === 'human' ? convWithHuman(t.id) : convWithAgent(t.id);
        if (dm) {
          const from = { type: t.type, id: t.id };
          const to = { type: 'conv', id: dm.id };
          chatTabs.replace(from, to);
          if (jumplist) jumplist.replace(from, to);
          if (MOD.recent && activeChatTabKey === MOD.recent.viewKey(from)) activeChatTabKey = MOD.recent.viewKey(to);
        }
      }
    }
  }
  chatTabs.prune(isValidChatTab);
  if (activeChatTabKey && !chatTabs.has(activeChatTabKey)) {
    const active = activeChatView();
    const ak = active && MOD.recent ? MOD.recent.viewKey(active) : null;
    activeChatTabKey = (ak && chatTabs.has(ak)) ? ak : null;
  }
  renderChatTabs();
}

function ensureActiveChatTabSeeded() {
  if (!chatTabs || !MOD.recent) return null;
  const active = activeChatView();
  const activeKey = active ? MOD.recent.viewKey(active) : null;
  if (active && isValidChatTab(active) && chatTabs.size() === 0) {
    chatTabs.open(active);
    activeChatTabKey = activeKey;
  }
  return (activeKey && chatTabs.has(activeKey)) ? activeKey : activeChatTabKey;
}

function syncChatTabFromView(v) {
  if (!chatTabs || !v || (v.type !== 'conv' && v.type !== 'agent' && v.type !== 'human')) return;
  if (!isValidChatTab(v)) return;
  const anchorKey = activeChatTabKey;
  chatTabs.activateOrReplace(v, anchorKey ? { activeKey: anchorKey } : undefined);
  activeChatTabKey = MOD.recent ? MOD.recent.viewKey(v) : null;
}

async function openConvInNewTab(id, opts) {
  const entry = { type: 'conv', id };
  const bg = !!(opts && opts.background);
  if (!S.convs.some((c) => c.id === id) && S.convArchive.archived_count > 0) {
    try { await fetchConvById(id); } catch (e) { if (e.name === 'AbortError') return; }
  }
  if (chatTabs && isValidChatTab(entry)) {
    const anchorKey = ensureActiveChatTabSeeded();
    chatTabs.open(entry, anchorKey ? { activeKey: anchorKey, afterKey: anchorKey } : undefined);
  }
  if (bg) renderChatTabs();
  else openConv(id, { user: true });
}

function openAgentInNewTab(a) {
  if (!a || isGuest()) return;
  const dm = convWithAgent(a.id);
  const entry = dm ? { type: 'conv', id: dm.id } : { type: 'agent', id: a.id };
  if (chatTabs && isValidChatTab(entry)) {
    const anchorKey = ensureActiveChatTabSeeded();
    chatTabs.open(entry, anchorKey ? { activeKey: anchorKey, afterKey: anchorKey } : undefined);
  }
  openWith(a);
}

function jumplistValidator() {
  const all = quickItems();
  const byKey = new Map();
  for (const it of all) if (it.key && !byKey.has(it.key)) byKey.set(it.key, it);
  const isValid = (entry) => {
    if (entry.type === 'section' && entry.id === 'servers') {
      return !isGuest() && !(S.servers.loaded && S.servers.forbidden);
    }
    return resolveRecentItem(entry, byKey) != null;
  };
  return { byKey, isValid };
}

function nearestPriorOpenTabKey(excludeKey) {
  if (!jumplist || !chatTabs || !MOD.recent) return null;
  const list = jumplist.entries();
  const curIdx = jumplist.index();
  for (let i = curIdx - 1; i >= 0; i--) {
    const e = list[i];
    if (!e || (e.type !== 'conv' && e.type !== 'agent' && e.type !== 'human')) continue;
    const k = MOD.recent.viewKey(e);
    if (k && k !== excludeKey && chatTabs.has(k) && isValidChatTab(e)) return k;
  }
  return null;
}

function openChatTabEntry(entry, opts) {
  if (!entry) return;
  if (entry.type === 'conv') {
    openConv(entry.id, { user: true });
  } else if (entry.type === 'agent') {
    const a = agentById(entry.id);
    if (a) openWith(a, opts || undefined);
  } else if (entry.type === 'human') {
    const p = (S.people || []).find((x) => x.id === entry.id);
    if (p) openWithHuman(p, opts || undefined);
  }
}

function closeChatTab(key, focusNeighbor = false) {
  if (!chatTabs || !MOD.recent) return;
  const cur = activeChatView();
  const curKey = cur ? MOD.recent.viewKey(cur) : null;
  const wasSingle = chatTabs.size() <= 1;
  if (wasSingle && key === curKey) return;
  const priorKey = key === curKey ? nearestPriorOpenTabKey(key) : null;
  const res = chatTabs.close(key, priorKey ? { priorKey } : undefined);
  if (!res.removed) return;
  if (key === curKey && res.next) {
    activeChatTabKey = MOD.recent.viewKey(res.next);
    openChatTabEntry(res.next, { focusComposer: false });
  } else {
    renderChatTabs();
  }
  if (focusNeighbor) {
    const targetKey = res.next ? MOD.recent.viewKey(res.next) : null;
    const list = $('chat-tabs-list');
    const btn = (targetKey && list.querySelector(`.chat-tab[data-tab-key="${CSS.escape(targetKey)}"] .chat-tab-open`))
      || list.querySelector('.chat-tab-open');
    if (btn) btn.focus({ preventScroll: true });
  }
}

function chatTabMeta(entry) {
  if (entry.type === 'conv') {
    const c = S.convs.find((x) => x.id === entry.id);
    if (!c) return null;
    const title = convTitle(c);
    const group = B.isGroup(c);
    let iconNode = null;
    let consul = false;
    let live = false;
    if (c.kind === 'task' && c.task_id != null) {
      iconNode = h('span', { class: 'chat-tab-pill tnum', text: '#' + c.task_id });
    } else if (c.kind === 'project') {
      iconNode = h('span', { class: 'chat-tab-pill is-project tnum', text: c.project_id != null ? 'P#' + c.project_id : 'P' });
    } else if (c.kind === 'human_dm') {
      const peer = convHumanPeer(c);
      if (peer) iconNode = h('span', { class: 'chat-tab-icon', 'aria-hidden': 'true' }, avatar(peer, 'xs', { status: null }));
    } else {
      const dmAgent = convAgents(c)[0];
      const fullAgent = dmAgent ? (agentById(dmAgent.id) || dmAgent) : null;
      if (fullAgent) {
        iconNode = h('span', { class: 'chat-tab-icon', 'aria-hidden': 'true' }, avatar(fullAgent, 'xs', { status: null }));
        consul = fullAgent.role === 'consul';
        const eff = fullAgent.presence?.effective_status;
        live = !!(fullAgent.presence?.online && ['working', 'stale', 'needs_input'].includes(eff));
      }
    }
    if (group && !live) {
      live = convAgents(c).some((m) => {
        const a = agentById(m.id);
        return a?.current_work && a.current_work.conversation_id === c.id;
      });
    }
    return {
      title, iconNode, consul, live,
      unread: Number(c.unread_count || 0),
      mentions: c.kind === 'human_dm' ? 0 : Number(c.unread_mention_count || 0),
    };
  }
  if (entry.type === 'agent') {
    const a = agentById(entry.id);
    if (!a || a.status !== 'admitted') return null;
    const eff = a.presence?.effective_status;
    return {
      title: a.display_name,
      iconNode: h('span', { class: 'chat-tab-icon', 'aria-hidden': 'true' }, avatar(a, 'xs', { status: null })),
      consul: a.role === 'consul',
      live: !!(a.presence?.online && ['working', 'stale', 'needs_input'].includes(eff)),
      unread: 0,
      mentions: 0,
    };
  }
  if (entry.type === 'human') {
    const p = (S.people || []).find((x) => x.id === entry.id);
    if (!p) return null;
    return {
      title: p.display_name,
      iconNode: h('span', { class: 'chat-tab-icon', 'aria-hidden': 'true' }, avatar(p, 'xs', { status: null })),
      consul: false,
      live: false,
      unread: 0,
      mentions: 0,
    };
  }
  return null;
}

function renderChatTabs() {
  if (chatTabDrag && chatTabDrag.active) {
    chatTabsRenderPending = true;
    return;
  }
  chatTabsRenderPending = false;
  const nav = $('chat-tabs');
  const listEl = $('chat-tabs-list');
  const backBtn = $('ct-back');
  const fwdBtn = $('ct-forward');
  if (!nav || !listEl || !backBtn || !fwdBtn) return;
  if (!S.board || $('main').hidden) {
    nav.hidden = true;
    clear(listEl);
    return;
  }
  const { isValid } = jumplistValidator();
  const canBack = !!(jumplist && jumplist.canBack(isValid));
  const canForward = !!(jumplist && jumplist.canForward(isValid));
  backBtn.disabled = !canBack;
  fwdBtn.disabled = !canForward;

  const rendered = [];
  if (chatTabs) {
    for (const t of chatTabs.list()) {
      if (!isValidChatTab(t)) continue;
      const meta = chatTabMeta(t);
      if (meta) rendered.push({ t, meta });
    }
  }
  if (rendered.length <= 1) {
    nav.hidden = true;
    clear(listEl);
    return;
  }
  nav.hidden = false;

  const focusedEl = nav.contains(document.activeElement) ? document.activeElement : null;
  const focusedKey = focusedEl?.closest('.chat-tab')?.dataset.tabKey || null;
  const focusedPart = focusedEl?.classList.contains('chat-tab-close') ? 'close'
    : focusedEl?.classList.contains('chat-tab-open') ? 'open' : null;

  const active = activeChatView();
  const activeKey = active && MOD.recent ? MOD.recent.viewKey(active) : null;
  if (activeKey && chatTabs && chatTabs.has(activeKey)) activeChatTabKey = activeKey;
  clear(listEl);

  let activeLi = null;
  for (const { t, meta } of rendered) {
    const key = MOD.recent.viewKey(t);
    const isActive = key === activeKey;
    const badge = meta.mentions > 0
      ? h('span', { class: 'count-badge is-mention tnum', text: '@' + meta.mentions })
      : meta.unread > 0 ? h('span', { class: 'count-badge tnum', text: String(meta.unread) }) : null;
    const openBtn = h('button', {
      type: 'button',
      class: 'chat-tab-open',
      'aria-current': isActive ? 'page' : null,
      'data-tip': meta.title,
      onclick: () => {
        if (Date.now() < suppressChatTabClickUntil) return;
        if (!isActive) openChatTabEntry(t);
      },
    },
    meta.iconNode,
    h('span', { class: 'chat-tab-title', text: meta.title }),
    meta.live ? h('span', { class: 'chat-tab-live', 'aria-hidden': 'true' }) : null,
    badge);

    const closeBtn = h('button', {
      type: 'button',
      class: 'chat-tab-close',
      'aria-label': `Close ${meta.title}`,
      'data-tip': `Close ${meta.title}`,
      onclick: () => closeChatTab(key),
    }, '×');

    const li = h('li', {
      class: 'chat-tab' + (isActive ? ' is-active' : '') + (meta.consul ? ' is-consul' : ''),
      'data-tab-key': key,
    }, openBtn, closeBtn);
    li.addEventListener('mousedown', (ev) => { if (ev.button === 1) ev.preventDefault(); });
    li.addEventListener('auxclick', (ev) => {
      if (ev.button !== 1) return;
      ev.preventDefault();
      closeChatTab(key);
    });
    if (isActive) activeLi = li;
    listEl.append(li);
  }

  if (activeLi && activeKey !== lastScrolledChatTabKey) {
    lastScrolledChatTabKey = activeKey;
    if (typeof activeLi.scrollIntoView === 'function') activeLi.scrollIntoView({ inline: 'nearest', block: 'nearest' });
  }
  if (focusedKey && focusedPart) {
    const restore = listEl.querySelector(`.chat-tab[data-tab-key="${CSS.escape(focusedKey)}"] .chat-tab-${focusedPart}`);
    if (restore) restore.focus({ preventScroll: true });
  }
}

function announceChatTabMove(title, index, total) {
  const st = $('chat-tabs-status');
  if (st) st.textContent = `${title} moved to position ${index + 1} of ${total}`;
}

function cleanupChatTabDrag(drag) {
  if (!drag) return;
  if (drag.rafId) cancelAnimationFrame(drag.rafId);
  window.removeEventListener('pointermove', onChatTabDragMove);
  window.removeEventListener('pointerup', onChatTabDragEnd);
  window.removeEventListener('pointercancel', onChatTabDragCancel);
  window.removeEventListener('keydown', onChatTabDragKey, true);
  window.removeEventListener('blur', onChatTabDragCancel);
  try { drag.li.releasePointerCapture?.(drag.pointerId); } catch (_e) { /* ignore */ }
  const listEl = $('chat-tabs-list');
  if (listEl) listEl.classList.remove('is-reordering');
  drag.li.classList.remove('is-dragging');
  for (const it of drag.items) it.el.style.transform = '';
}

function cancelChatTabDrag(rerender = true) {
  if (!chatTabDrag) return;
  const drag = chatTabDrag;
  const wasActive = drag.active;
  chatTabDrag = null;
  cleanupChatTabDrag(drag);
  if (wasActive) suppressChatTabClickUntil = Date.now() + 250;
  if (rerender && (wasActive || chatTabsRenderPending)) renderChatTabs();
}

function updateChatTabDragLayout(drag) {
  const listEl = $('chat-tabs-list');
  if (!listEl || !drag.active) return;
  const deltaX = (drag.lastX - drag.startX) / (drag.scale || viewportScale()) + (listEl.scrollLeft - drag.startScrollLeft);
  const clamped = Math.max(drag.minDelta, Math.min(drag.maxDelta, deltaX));
  drag.li.style.transform = `translate3d(${clamped}px, 0, 0)`;
  const dragLeft = drag.origLeft + clamped;
  const dragRight = dragLeft + drag.origWidth;
  let target = drag.origIdx;
  if (clamped > 0) {
    for (let i = drag.origIdx + 1; i < drag.items.length; i++) {
      if (dragRight > drag.items[i].left + drag.items[i].width / 2) target = i;
    }
  } else if (clamped < 0) {
    for (let i = drag.origIdx - 1; i >= 0; i--) {
      if (dragLeft < drag.items[i].left + drag.items[i].width / 2) target = i;
    }
  }
  drag.curIdx = target;
  for (let i = 0; i < drag.items.length; i++) {
    if (i === drag.origIdx) continue;
    let shift = 0;
    if (target > drag.origIdx && i > drag.origIdx && i <= target) shift = -drag.slotStride;
    else if (target < drag.origIdx && i >= target && i < drag.origIdx) shift = drag.slotStride;
    drag.items[i].el.style.transform = shift ? `translate3d(${shift}px, 0, 0)` : '';
  }
}

function tickChatTabAutoScroll() {
  const drag = chatTabDrag;
  if (!drag || !drag.active || !drag.autoScrollDir) {
    if (drag) drag.rafId = 0;
    return;
  }
  const listEl = $('chat-tabs-list');
  if (!listEl) { drag.rafId = 0; return; }
  const maxScroll = Math.max(0, listEl.scrollWidth - listEl.clientWidth);
  const next = Math.max(0, Math.min(maxScroll, listEl.scrollLeft + drag.autoScrollDir * 8));
  if (next === listEl.scrollLeft) {
    drag.autoScrollDir = 0;
    drag.rafId = 0;
    return;
  }
  listEl.scrollLeft = next;
  updateChatTabDragLayout(drag);
  drag.rafId = requestAnimationFrame(tickChatTabAutoScroll);
}

function updateChatTabAutoScroll(drag, clientX) {
  const listEl = $('chat-tabs-list');
  if (!listEl || listEl.scrollWidth <= listEl.clientWidth) {
    drag.autoScrollDir = 0;
    return;
  }
  const r = listEl.getBoundingClientRect();
  const edge = 36;
  const maxScroll = listEl.scrollWidth - listEl.clientWidth;
  if (clientX < r.left + edge && listEl.scrollLeft > 0) drag.autoScrollDir = -1;
  else if (clientX > r.right - edge && listEl.scrollLeft < maxScroll) drag.autoScrollDir = 1;
  else drag.autoScrollDir = 0;
  if (drag.autoScrollDir && !drag.rafId) drag.rafId = requestAnimationFrame(tickChatTabAutoScroll);
}

function onChatTabDragMove(ev) {
  const drag = chatTabDrag;
  if (!drag || ev.pointerId !== drag.pointerId) return;
  drag.lastX = ev.clientX;
  if (!drag.active) {
    if (Math.abs(ev.clientX - drag.startX) < 6) return;
    const listEl = $('chat-tabs-list');
    if (!listEl) { cancelChatTabDrag(false); return; }
    const nodes = Array.from(listEl.querySelectorAll('.chat-tab'));
    const origIdx = nodes.indexOf(drag.li);
    if (origIdx === -1 || nodes.length < 2) { cancelChatTabDrag(false); return; }
    const scrollLeft = listEl.scrollLeft;
    const sc = viewportScale();
    drag.scale = sc;
    drag.items = nodes.map((el) => {
      const r = el.getBoundingClientRect();
      return { el, key: el.dataset.tabKey, left: r.left / sc + scrollLeft, width: r.width / sc };
    });
    const gap = drag.items.length > 1 ? Math.max(0, drag.items[1].left - (drag.items[0].left + drag.items[0].width)) : 4;
    drag.origIdx = origIdx;
    drag.curIdx = origIdx;
    drag.origLeft = drag.items[origIdx].left;
    drag.origWidth = drag.items[origIdx].width;
    drag.slotStride = drag.origWidth + gap;
    drag.startScrollLeft = scrollLeft;
    const first = drag.items[0];
    const last = drag.items[drag.items.length - 1];
    drag.minDelta = first.left - drag.origLeft;
    drag.maxDelta = (last.left + last.width) - (drag.origLeft + drag.origWidth);
    drag.active = true;
    listEl.classList.add('is-reordering');
    drag.li.classList.add('is-dragging');
    try { drag.li.setPointerCapture?.(drag.pointerId); } catch (_e) { /* ignore */ }
  }
  ev.preventDefault();
  updateChatTabAutoScroll(drag, ev.clientX);
  updateChatTabDragLayout(drag);
}

function onChatTabDragEnd(ev) {
  const drag = chatTabDrag;
  if (!drag || ev.pointerId !== drag.pointerId) return;
  const wasActive = drag.active;
  const key = drag.key;
  const origIdx = drag.origIdx;
  const targetIdx = drag.curIdx;
  const targetKey = drag.items[targetIdx]?.key || null;
  chatTabDrag = null;
  cleanupChatTabDrag(drag);
  if (!wasActive) return;
  suppressChatTabClickUntil = Date.now() + 250;
  if (targetIdx !== origIdx && chatTabs && targetKey) {
    const dest = chatTabs.indexOf(targetKey);
    if (dest !== -1) chatTabs.move(key, dest);
  }
  renderChatTabs();
}

function onChatTabDragCancel() {
  cancelChatTabDrag(true);
}

function onChatTabDragKey(ev) {
  if (ev.key === 'Escape' && chatTabDrag) {
    if (chatTabDrag.active) {
      ev.preventDefault();
      ev.stopPropagation();
    }
    cancelChatTabDrag(true);
  }
}

$('chat-tabs-list').addEventListener('pointerdown', (ev) => {
  if (ev.button !== 0 || !canUseChatTabs() || !chatTabs || chatTabs.size() < 2) return;
  if (ev.target?.closest?.('.chat-tab-close, .ct-nav, .ct-nav-btn')) return;
  const li = ev.target?.closest?.('.chat-tab');
  if (!li || !li.dataset.tabKey) return;
  cancelChatTabDrag(false);
  chatTabDrag = {
    pointerId: ev.pointerId,
    key: li.dataset.tabKey,
    li,
    startX: ev.clientX,
    lastX: ev.clientX,
    active: false,
    origIdx: -1,
    curIdx: -1,
    origLeft: 0,
    origWidth: 0,
    slotStride: 0,
    minDelta: 0,
    maxDelta: 0,
    startScrollLeft: 0,
    items: [],
    rafId: 0,
    autoScrollDir: 0,
  };
  window.addEventListener('pointermove', onChatTabDragMove);
  window.addEventListener('pointerup', onChatTabDragEnd);
  window.addEventListener('pointercancel', onChatTabDragCancel);
  window.addEventListener('keydown', onChatTabDragKey, true);
  window.addEventListener('blur', onChatTabDragCancel);
});
mqChatTabs.addEventListener('change', () => {
  cancelChatTabDrag(false);
  if (S.board && !$('main').hidden) {
    renderConvList();
    renderChatTabs();
  }
});

$('ct-back').addEventListener('click', () => stepJumplist(-1));
$('ct-forward').addEventListener('click', () => stepJumplist(1));
$('chat-tabs-list').addEventListener('wheel', (ev) => {
  const el = $('chat-tabs-list');
  if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX) && el.scrollWidth > el.clientWidth) {
    ev.preventDefault();
    el.scrollLeft += ev.deltaY;
  }
}, { passive: false });
$('chat-tabs').addEventListener('keydown', (ev) => {
  const nav = $('chat-tabs');
  if (ev.altKey && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight')) {
    const tabEl = ev.target?.closest?.('.chat-tab');
    if (!tabEl || !chatTabs) return;
    const key = tabEl.dataset.tabKey;
    const listEl = $('chat-tabs-list');
    const renderedKeys = Array.from(listEl.querySelectorAll('.chat-tab')).map((el) => el.dataset.tabKey);
    const curIdx = renderedKeys.indexOf(key);
    const nextIdx = curIdx + (ev.key === 'ArrowRight' ? 1 : -1);
    ev.preventDefault();
    if (curIdx === -1 || nextIdx < 0 || nextIdx >= renderedKeys.length) return;
    const title = tabEl.querySelector('.chat-tab-title')?.textContent || '';
    const dest = chatTabs.indexOf(renderedKeys[nextIdx]);
    if (dest !== -1 && chatTabs.move(key, dest)) {
      renderChatTabs();
      announceChatTabMove(title, nextIdx, renderedKeys.length);
    }
    return;
  }
  if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
  const openBtn = ev.target?.closest?.('.chat-tab-open');
  if ((ev.key === 'Delete' || ev.key === 'Backspace') && openBtn) {
    const key = openBtn.closest('.chat-tab')?.dataset.tabKey;
    if (key) { ev.preventDefault(); closeChatTab(key, true); }
    return;
  }
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) return;
  const items = Array.from(nav.querySelectorAll('.ct-nav-btn:not(:disabled), .chat-tab-open'));
  if (!items.length) return;
  const i = items.indexOf(ev.target);
  if (i === -1) return;
  ev.preventDefault();
  if (ev.key === 'Home') items[0].focus();
  else if (ev.key === 'End') items[items.length - 1].focus();
  else items[(i + (ev.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length].focus();
});
window.addEventListener('storage', (ev) => {
  if (chatTabs && ev.key === chatTabs.key) {
    chatTabs.reload();
    pruneChatTabs();
  }
});

function isPhoneViewport() {
  return mqPhone.matches || window.innerWidth <= 640 || (mqNoHover.matches && window.innerWidth < 960);
}

function hasFloatingOverlayOpen() {
  if (anyDialogOpen() || !!(MOD.senate && MOD.senate.isPopoverOpen())) return true;
  for (const el of document.querySelectorAll('.ctx-menu:not([hidden]), [role="menu"]:not([hidden]), [role="listbox"]:not([hidden]), #lightbox:not([hidden])')) {
    if (el.getClientRects().length) return true;
  }
  return false;
}

function stepJumplist(dir) {
  if (!jumplist || !S.board || $('main').hidden) return false;
  const { byKey, isValid } = jumplistValidator();
  const target = dir < 0 ? jumplist.back(isValid) : jumplist.forward(isValid);
  if (!target) { renderChatTabs(); return false; }
  const item = resolveRecentItem(target, byKey);
  if (!item || typeof item.run !== 'function') { renderChatTabs(); return false; }
  cancelComposerFocus();
  jumplistRestoring = true;
  try {
    item.run();
  } finally {
    jumplistRestoring = false;
    renderChatTabs();
  }
  return true;
}

function quickItems() {
  const items = [];
  for (const c of orderedConvs().all) {
    const group = B.isGroup(c);
    const humanDm = c.kind === 'human_dm';
    const peer = humanDm ? convHumanPeer(c) : null;
    items.push({ key: 'conv:' + c.id,
      kind: group ? `${groupKindLabel(c.kind)} chat` : (humanDm ? 'Direct message' : 'Conversation'),
      label: peer ? `${peer.display_name}${peer.handle ? ' @' + peer.handle : ''}` : convTitle(c),
      sub: c.last ? B.plainExcerpt(c.last.excerpt) : '',
      avatar: group ? null : (humanDm ? peer : convAgents(c)[0]),
      run: () => openConv(c.id, { user: true }) });
  }
  for (const a of (S.board.agents || []).filter((x) => x.status === 'admitted')) {
    if (isGuest()) continue;
    items.push({ key: 'agent:' + a.id, kind: 'Agent', label: `${a.display_name} @${a.handle}`, sub: activity(a).label, avatar: a,
      run: () => openWith(a) });
  }
  for (const p of (S.people || [])) {
    if (!p || p.id == null || p.id === viewer().id) continue;
    items.push({ key: 'human:' + p.id, kind: 'Person',
      label: p.handle ? `${p.display_name} @${p.handle}` : p.display_name,
      sub: humanSharedText(null, p), avatar: p,
      run: () => openWithHuman(p) });
  }
  for (const p of (S.board.projects || [])) {
    items.push({ key: 'project:' + p.id, kind: 'Project', label: p.name, sub: stateLabel(PROJECT_STATES, p.status), run: () => openProjectTab(p) });
  }
  const sections = [['chats','Chats'], ['projects','Projects']];
  if (!isGuest()) sections.push(['senate','Senate'], ['guests','Guests'], ['agents','Agents']);
  sections.forEach(([k, label]) =>
    items.push({ key: 'section:' + k, kind: 'Section', label, sub: '', run: () => openSectionFromQuick(k) }));
  if (!isGuest() && serversAvailable()) {
    items.push({ key: 'section:servers', kind: 'Section', label: 'Servers', sub: 'Senate', run: () => openSectionFromQuick('servers') });
  }
  return items;
}

function resolveRecentItem(entry, byKey) {
  if (entry.type === 'task') {
    const found = findTaskWithProject(entry.id);
    if (!found) return null;
    const { project: p, task: t } = found;
    return { key: 'task:' + t.id, kind: 'Task', label: `#${t.id} ${t.title}`, sub: p.name, avatar: null,
      run: () => openRecentTask(p.id, t.id) };
  }
  if (entry.type === 'roster') {
    if (isGuest()) return null;
    const a = agentById(entry.id);
    if (!a || a.status !== 'admitted') return null;
    return { key: 'roster:' + a.id, kind: 'Agent details', label: `${a.display_name} @${a.handle}`,
      sub: activity(a).label, avatar: a, run: () => openRosterAgent(a.id) };
  }
  return byKey.get(entry.type + ':' + entry.id) || null;
}

function quickRecentItems(all) {
  if (!recentViews || !MOD.recent) return [];
  const byKey = new Map();
  for (const it of all) if (it.key && !byKey.has(it.key)) byKey.set(it.key, it);
  const activeKey = MOD.recent.viewKey(currentView());
  const entries = recentViews.list({
    excludeKey: activeKey,
    keep: (entry) => {
      if (entry.type === 'section' && entry.id === 'servers') {
        return !isGuest() && !(S.servers.loaded && S.servers.forbidden);
      }
      return resolveRecentItem(entry, byKey) != null;
    },
  });
  const out = [];
  for (const entry of entries) {
    const item = resolveRecentItem(entry, byKey);
    if (item) out.push(item);
  }
  return out;
}

function renderQuick() {
  const q = $('qs-input').value.trim();
  let recent = [];
  let local = [];
  if (!q) {
    recent = quickRecentItems(S.qs.all);
    const seen = new Set(recent.map((it) => it.key));
    const rest = S.qs.all.filter((it) => !seen.has(it.key));
    local = recent.concat(rest);
  } else {
    const scored = S.qs.all.map((it, i) => ({ it, s: fuzzy(q, it.label), i })).filter((x) => x.s > 0)
      .sort((a, b) => b.s - a.s || a.i - b.i);
    local = scored.map((x) => x.it);
  }
  const found = quickMessageItems();
  S.qs.items = local.concat(found);
  const total = S.qs.items.length;
  S.qs.sel = total ? Math.max(0, Math.min(S.qs.sel, total - 1)) : 0;
  const paged = B.paginate(S.qs.items, S.qs.page || 1, B.LIST_PAGE_SIZE);
  S.qs.page = paged.page;
  const start = (paged.page - 1) * B.LIST_PAGE_SIZE;
  if (paged.items.length && (S.qs.sel < start || S.qs.sel >= start + paged.items.length)) {
    S.qs.sel = start;
  }
  const list = clear($('qs-list'));
  let lastSec = null;
  paged.items.forEach((it, offset) => {
    const i = start + offset;
    const sec = it.message ? 'messages' : (!q && recent.length ? (i < recent.length ? 'recent' : 'all') : null);
    if (sec && sec !== lastSec) {
      list.append(h('li', { class: 'qs-section', role: 'presentation', id: 'qs-' + sec,
        text: sec === 'recent' ? 'Recent' : sec === 'all' ? 'All' : 'Messages' }));
      lastSec = sec;
    }
    const li = h('li', { class: 'qs-item' + (it.message ? ' is-message' : ''), role: 'option', id: 'qs-opt-' + i,
      'aria-selected': String(i === S.qs.sel), 'data-msg-id': it.message ? it.message.id : null,
      'data-qs-key': it.key || null,
      onclick: () => runQuick(i), onmousemove: () => { if (S.qs.sel !== i) { S.qs.sel = i; renderQuick(); } } },
      it.avatar ? avatar(it.avatar, 'sm') : h('span', { class: 'qs-icon', 'aria-hidden': 'true',
        text: it.message ? '#' : it.kind[0] }),
      h('span', { class: 'conv-text' }, h('span', { class: 'conv-title', text: it.label }),
        it.sub ? (it.message ? snippetNode(it.sub, it.query, 'conv-excerpt') : h('span', { class: 'conv-excerpt', text: it.sub })) : null),
      h('span', { class: 'qs-kind', text: it.kind }));
    list.append(li);
  });
  if (!total) list.append(h('li', { class: 'list-empty', text: 'No matches' }));
  renderPagerSlot('qs-pager', paged.page, paged.pages, total, B.LIST_PAGE_SIZE, 'Quick switcher pages',
    (p) => {
      S.qs.page = p;
      S.qs.sel = (p - 1) * B.LIST_PAGE_SIZE;
      renderQuick();
      $('qs-input').focus({ preventScroll: true });
    }, { compact: true, keepFocus: true });
  $('qs-input').setAttribute('aria-activedescendant', total ? 'qs-opt-' + S.qs.sel : '');
  const active = $('qs-opt-' + S.qs.sel);
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function openQuick() {
  if (!S.board || $('main').hidden) return;
  if (!isGuest() && !S.servers.loaded && !S.servers.loading) loadServers().catch(() => {});
  const d = $('qs-dialog');
  S.qs.all = quickItems();
  S.qs.sel = 0;
  S.qs.page = 1;
  $('qs-input').value = '';
  scheduleQuickMessages();
  renderQuick();
  if (!d.open) d.showModal();
  $('qs-input').focus({ preventScroll: true });
}

function runQuick(i) {
  const it = S.qs.items[i];
  $('qs-dialog').close();
  if (it) it.run();
}

$('qs-open').addEventListener('click', openQuick);
$('qs-dialog').addEventListener('click', (ev) => {
  const d = $('qs-dialog');
  if (ev.target !== d) return;
  const r = d.getBoundingClientRect();
  if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom
    || (ev.clientX === 0 && ev.clientY === 0)) {
    d.close();
  }
});
$('qs-input').addEventListener('input', () => { S.qs.sel = 0; S.qs.page = 1; scheduleQuickMessages(); renderQuick(); });
$('qs-input').addEventListener('keydown', (ev) => {
  const total = S.qs.items.length;
  if (ev.key === 'ArrowDown') {
    ev.preventDefault();
    if (total) { S.qs.sel = Math.min(total - 1, S.qs.sel + 1); S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE); }
    renderQuick();
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault();
    if (total) { S.qs.sel = Math.max(0, S.qs.sel - 1); S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE); }
    renderQuick();
  } else if (ev.key === 'PageDown' && total) {
    ev.preventDefault();
    S.qs.sel = Math.min(total - 1, S.qs.sel + B.LIST_PAGE_SIZE);
    S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE);
    renderQuick();
  } else if (ev.key === 'PageUp' && total) {
    ev.preventDefault();
    S.qs.sel = Math.max(0, S.qs.sel - B.LIST_PAGE_SIZE);
    S.qs.page = B.pageForIndex(S.qs.sel, B.LIST_PAGE_SIZE);
    renderQuick();
  } else if (ev.key === 'Enter') { ev.preventDefault(); runQuick(S.qs.sel); }
});
$('qs-kbd').textContent = IS_MAC ? '⌘ K' : 'Ctrl K';

function stepConversation(dir) {
  const flat = orderedConvs().flat;
  if (!flat.length) return;
  const at = S.conv && S.conv.id != null ? flat.findIndex((c) => c.id === S.conv.id) : -1;
  const next = flat[Math.max(0, Math.min(flat.length - 1, at === -1 ? 0 : at + dir))];
  if (next) openConv(next.id, { user: true });
}

// Step through Needs you in display order.
function stepNeeds(dir) {
  const items = isGuest()
    ? mentionNeeds().map((c) => ({ key: `m:${c.id}`, kind: 'mention', c }))
    : (S.questions || []).map((q) => ({ key: B.questionKey(q), kind: 'question', q }))
        .concat((S.board?.comment_needs || []).map((c) => ({ key: `c:${c.thread_id}`, kind: 'comment', c })))
        .concat(policyWaits())
        .concat(S.needs.map((n) => ({ key: `a:${n.agent.id}`, kind: 'agent', n })));
  const nextKey = B.nextNeedsKey(items.map((x) => x.key), S.needsKey, dir);
  if (!nextKey) return;
  const next = items.find((x) => x.key === nextKey);
  if (!next) return;
  const idx = items.findIndex((x) => x.key === nextKey);
  if (idx >= 0) {
    if (!isGuest()) {
      const qLen = (S.questions || []).length;
      if (next.kind === 'question' && idx >= 3 && !S.questionsExpanded) S.questionsExpanded = true;
      const hiddenCount = !S.questionsExpanded && qLen > 3 ? qLen - 3 : 0;
      const rowIdx = next.kind === 'question' ? idx : idx - hiddenCount;
      S.needsPage = B.pageForIndex(Math.max(0, rowIdx), B.LIST_PAGE_SIZE);
    } else {
      S.needsPage = B.pageForIndex(idx, B.LIST_PAGE_SIZE);
    }
  }
  S.needsKey = next.key;
  if (next.kind === 'mention') {
    renderNeeds();
    openConv(next.c.id, { user: true });
    return;
  }
  if (next.kind === 'wait') { openPolicyWait(next); return; }
  if (next.kind === 'comment') {
    renderNeeds();
    openConv(next.c.conversation_id, { user: true, around: next.c.message_id,
      commentThreadId: next.c.thread_id, commentMessageId: next.c.message_id });
    return;
  }
  if (next.kind === 'question') {
    jumpToQuestion(next.q);
    return;
  }
  S.currentQuestionKey = null;
  renderNeeds();
  openWith(next.n.agent);
}

// x: next unread conversation after the current one (wraps).
function nextUnread() {
  const flat = orderedConvs().all;
  const at = S.conv && S.conv.id != null ? flat.findIndex((c) => c.id === S.conv.id) : -1;
  for (let i = 1; i <= flat.length; i++) {
    const c = flat[(at + i + flat.length) % flat.length];
    if (B.ownerUnread(c, S.view)) { openConv(c.id, { user: true }); return; }
  }
}

// Tab never moves focus between controls; in-mention picks handle, plain idle Tab opens unread menu.
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Tab' || ev.isComposing) return;
  const t = ev.target && ev.target.closest ? ev.target : null;
  const action = B.tabAction({ mentionOpen: S.mention.open || !!(commentsUI && commentsUI.isMentionOpen()), inComposer: ev.target === $('compose-body'), shift: ev.shiftKey,
    typing: isTyping(ev.target), inMenu: !!(t && t.closest('[role="menu"], [role="listbox"]')),
    dialogOpen: anyDialogOpen() || !!(MOD.senate && MOD.senate.isPopoverOpen()) || !!(t && t.closest('#senator-form')) || !!(pinsUI && pinsUI.isOpen()),
    modifier: ev.ctrlKey || ev.metaKey || ev.altKey });
  if (action === 'mention') return;
  ev.preventDefault();
  if (action === 'unread' && !$('main').hidden && !ev.repeat) openUnreadMenu({ back: document.activeElement });
}, true);

document.addEventListener('keydown', (ev) => {
  if ($('main').hidden) return;
  const key = ev.key;
  if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && key.toLowerCase() === 'k') {
    ev.preventDefault();
    openQuick();
    return;
  }
  if (key === 'Escape' && !$('host-menu').hidden) { closeHostMenu(true); return; }
  if (key === 'Escape' && !$('agent-menu').hidden) { closeAgentMenu(true); return; }
  if (ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey && !ev.isComposing
    && (key.toLowerCase() === 'o' || key.toLowerCase() === 'i')) {
    if (!S.board || $('main').hidden || isTyping(ev.target) || hasFloatingOverlayOpen() || isPhoneViewport()) return;
    ev.preventDefault();
    stepJumplist(key.toLowerCase() === 'o' ? -1 : 1);
    return;
  }
  if (anyDialogOpen()) return;
  if (ev.altKey && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey && (key === 'ArrowUp' || key === 'ArrowDown')) {
    ev.preventDefault();
    stepConversation(key === 'ArrowUp' ? -1 : 1);
    return;
  }
  if (isTyping(ev.target) || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (['j', 'k'].includes(key) && currentTab() === 'chats' && !ev.target.closest('[role="menu"], [role="listbox"], [role="combobox"]')) {
    ev.preventDefault(); stepConversation(key === 'j' ? 1 : -1);
  } else if (key.toLowerCase() === 'm' && currentTab() === 'chats' && S.conv && B.isGroup(S.conv)) {
    ev.preventDefault(); lazyOpenMembers(S.conv.id, [...$('conv-header').querySelectorAll('[aria-controls="members-drawer"]')].find(b=>b.getClientRects().length));
  } else if (key === 'i' && !ev.shiftKey && !ev.isComposing && !isPhoneViewport() && currentTab() === 'chats'
      && !hasFloatingOverlayOpen() && !(ev.target && ev.target.closest && ev.target.closest('[role="menu"], [role="listbox"], [role="combobox"]'))) {
    if (!$('composer').hidden && !$('compose-body').disabled && !$('compose-body').readOnly && $('compose-body').getClientRects().length) {
      ev.preventDefault();
      $('compose-body').focus();
    }
  } else if (key === '/') {
    if (!$('composer').hidden) { ev.preventDefault(); setTab('chats'); $('compose-body').focus(); }
  } else if (key === '?') {
    ev.preventDefault();
    $('help-dialog').showModal();
  } else if (key === 'n' || key === 'N') {
    ev.preventDefault();
    stepNeeds(key === 'N' ? -1 : 1);
  } else if (key.toLowerCase() === 'x') {
    ev.preventDefault();
    nextUnread();
  } else if (key.toLowerCase() === 'h') {
    ev.preventDefault();
    toggleSidebar();
  } else if (key.toLowerCase() === 'f' && S.conv && S.conv.id != null) {
    ev.preventDefault();
    setTab('chats');
    if (!mqWide.matches && S.view.mobileChatView !== 'thread') { S.view.mobileChatView = 'thread'; saveView(); renderTabs(); }
    openThreadSearch();
  }
});

// =============================================================================
// Ticks and start
// =============================================================================

setInterval(() => {
  if ($('main').hidden) return;
  document.querySelectorAll('[data-ago]').forEach((el) => {
    const ts = Number(el.getAttribute('data-ago')) || 0;
    el.textContent = (el.getAttribute('data-prefix') || '') + ago(ts);
  });
  if (S.questions && S.questions.length) {
    const t = now();
    document.querySelectorAll('.needs-question[data-needs-key]').forEach((row) => {
      const q = S.questions.find((x) => B.questionKey(x) === row.dataset.needsKey);
      if (!q) return;
      const label = B.questionRowLabel(q, t);
      row.setAttribute('aria-label', label);
      row.dataset.tip = label;
    });
  }
  paintResetCountdowns();
}, 15000);
setInterval(() => { if (!$('main').hidden && !document.hidden) refreshLiveTimers(); }, 1000);

document.querySelectorAll('.logo-slot').forEach((slot) => {
  if (MOD.brand) slot.append(MOD.brand.logo(Number(slot.dataset.size) || 28));
});
(function bindLogoFullscreen() {
  const brand = document.querySelector('.topbar .brand');
  const root = document.documentElement;
  const mouse = matchMedia('(hover: hover) and (pointer: fine)');
  const standard = typeof root.requestFullscreen === 'function' && typeof document.exitFullscreen === 'function';
  if (!brand || (!standard && (!root.webkitRequestFullscreen || !document.webkitExitFullscreen))) return;
  const available = () => mouse.matches &&
    (standard ? document.fullscreenEnabled : document.webkitFullscreenEnabled) !== false;
  const active = () => standard ? document.fullscreenElement : document.webkitFullscreenElement;

  let lockAttempt = null, locked = false;
  let deadline = 0, hint = null, timer = 0;
  const layerEscapes = new WeakSet();

  function clearExitHint() {
    clearTimeout(timer);
    hint?.remove();
    hint = null;
    deadline = 0;
  }

  function updateHint() {
    if (available()) brand.dataset.tip = !active() ? 'Double-click for full screen'
      : locked ? 'Exit full screen (or press Esc twice)' : 'Exit full screen';
    else delete brand.dataset.tip;
  }

  function fullscreenChanged() {
    if (active() !== root) {
      lockAttempt?.keyboard.unlock?.();
      lockAttempt = null;
      locked = false;
      clearExitHint();
    }
    updateHint();
  }

  // Native dialogs close after keydown. Menus and tooltips can close during dispatch.
  // Remember which press belonged to a layer before its own Escape handler runs.
  window.addEventListener('keydown', event => {
    if (!locked || event.key !== 'Escape') return;
    const layers = '[role="menu"], [role="listbox"], [role="tooltip"], [role="dialog"], [popover]';
    if (anyDialogOpen() || [...document.querySelectorAll(layers)].some(el => el.getClientRects().length)) {
      layerEscapes.add(event);
      clearExitHint();
    }
  }, true);
  window.addEventListener('keydown', event => {
    if (!locked || active() !== root || event.key !== 'Escape' || layerEscapes.has(event) ||
        event.defaultPrevented || event.repeat || event.isComposing ||
        event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
    event.preventDefault();
    const time = performance.now();
    if (hint && time < deadline) {
      clearExitHint();
      document.exitFullscreen().catch(updateHint);
    } else {
      clearExitHint();
      deadline = time + 600;
      hint = toast('Press Esc again to exit full screen');
      timer = setTimeout(clearExitHint, 600);
    }
  });

  brand.addEventListener('dblclick', async event => {
    if (event.button !== 0 || !available() || event.sourceCapabilities?.firesTouchEvents) return;
    try {
      if (active()) await (standard ? document.exitFullscreen() : document.webkitExitFullscreen());
      else {
        await (standard ? root.requestFullscreen() : root.webkitRequestFullscreen());
        if (standard && active() === root && typeof navigator.keyboard?.lock === 'function') {
          const attempt = { keyboard: navigator.keyboard };
          lockAttempt = attempt;
          await attempt.keyboard.lock(['Escape']);
          if (lockAttempt === attempt && active() === root) locked = true;
          else if (!lockAttempt) attempt.keyboard.unlock?.();
        }
      }
    } catch {
      // A browser can grant full screen but decline the optional keyboard lock.
    }
    updateHint();
  });
  mouse.addEventListener('change', updateHint);
  document.addEventListener(standard ? 'fullscreenchange' : 'webkitfullscreenchange', fullscreenChanged);
  updateHint();
})();
if (MOD.brand) {
  const row = $('login-providers');
  LOGIN_PROVIDERS.forEach((p) => row.append(MOD.brand.provider(p, 18)));
}

if (typeof initMemberDrawer === 'function') { initMemberDrawer(); membersInited = true; }
loadView();
applyTheme();
applySidebar();
renderNotifyToggle();
if (MOD.pop) { MOD.pop.bind(document.body); popBound = true; }
const favorites = window.LyraFavorites({
  conversationTitle: item => {
    const c = S.convs.find(row => row.id === item.conversation_id);
    return c ? convTitle(c) : item.conversation_title;
  },
  synced: rows => {
    if (S.board) S.board.favorites = rows.map(({item_type,item_id,created_at}) => ({item_type,item_id,created_at}));
  },
  changed: (type,id,entry) => {
    if (!S.board) return;
    const rows = (S.board.favorites || []).filter(f => f.item_type !== type || f.item_id !== id);
    if (entry) rows.push({item_type:type,item_id:id,created_at:entry.created_at});
    S.board.favorites = B.favoriteRows(rows,'all');
  },
  visible: f => {
    if (!isGuest()) return true;
    const projects = S.board?.projects || [];
    if (f.item_type === 'project') return projects.some(p => p.id === f.item_id && p.conversation_id);
    const cid = f.item.conversation_id;
    return S.convs.some(c => c.id === cid) || projects.some(p => p.conversation_id === cid || p.tasks.some(t => t.conversation_id === cid));
  },
  api: (method,path,data) => api(method, passiveRead('/api/v1' + path, method === 'GET'), data),
  error: message => toast(message,'bad'),
  tile: (type,item) => type === 'project' ? projectAvatar({...item,name:item.title},'sm') :
    type === 'message' ? avatar(item.sender,'sm') : null,
  openQuestions: f => {
    if (f.item_type === 'project') return S.questions.filter(q => q.project_id === f.item_id).length;
    if (f.item_type === 'task') return S.questions.filter(q => q.task_id === f.item_id).length;
    if (f.item_type === 'message') return S.questions.filter(q => q.message_id === f.item_id).length;
    return 0;
  },
  jump: async f => {
    if (f.item_type === 'message') await jumpToMessage(f.item_id,{convId:f.item.conversation_id});
    else if (f.item_type === 'task') jumpToTaskId(f.item_id);
    else {
      const project = projectById(f.item_id);
      if (!project) throw new Error('Project unavailable.');
      S.view.projectStatusFilter = 'all'; openProjectTab(project);
    }
  }
});
let workInspector = null;
let agentMemoryDrawer = null;
let drawerResize = null;

function initDrawerResize() {
  if (!drawerResize && window.LyraDrawerResize) {
    drawerResize = window.LyraDrawerResize.attach([$('org-memory-dialog'), $('members-drawer'), $('work-drawer'), $('agent-memory-dialog')]);
  }
  return drawerResize;
}

function initWorkInspector() {
  if (workInspector) return workInspector;
  if (!window.LyraWorkInspector) return null;
  workInspector = window.LyraWorkInspector.create({
    dialog: $('work-drawer'),
    api: (method, path, body, opts) => api(method, path, body, {}, opts || {}),
    getAgent: (id) => agentById(id),
    isGuest: () => isGuest(),
    isHidden: () => $('main').hidden,
    anyDialogOpen: () => anyDialogOpen(),
    renderAvatar: (a) => {
      const wrapped = { ...a, status: a.status || agentById(a.id)?.status || 'admitted', presence: { online: a.online, effective_status: a.effective_status } };
      return avatar(wrapped, 'sm', { status: presenceDot(wrapped) });
    },
    renderStatusPill: (a) => statusPill({ ...a, status: a.status || agentById(a.id)?.status || 'admitted', presence: { online: a.online, effective_status: a.effective_status } }),
    jumpToMessage: (mid, opts) => jumpToMessage(mid, opts),
    staleSec: () => (S.board && S.board.settings && S.board.settings.progress_stale_sec) || 120,
    onStateChange: () => syncWorkDrawerTriggers(),
    onCloseFocusFallback: (aid, trigger) => {
      if (trigger && trigger.matches && trigger.matches('[aria-controls="work-drawer"]')) {
        const liveHeaderBtn = $('conv-header').querySelector(`[aria-controls="work-drawer"][data-agent-id="${CSS.escape(String(aid))}"]`);
        if (liveHeaderBtn && liveHeaderBtn.getClientRects().length) {
          liveHeaderBtn.focus({ preventScroll: true });
          return;
        }
      }
      const row = Array.from(document.querySelectorAll('.agent-main')).find((b) => {
        const card = b.closest('[data-agent-id]');
        return card && card.dataset.agentId === String(aid);
      });
      if (row && row.getClientRects().length) row.focus({ preventScroll: true });
    },
  });
  initDrawerResize();
  return workInspector;
}

function initAgentMemoryDrawer() {
  if (agentMemoryDrawer) return agentMemoryDrawer;
  if (!window.LyraAgentMemory) return null;
  agentMemoryDrawer = window.LyraAgentMemory.create({
    dialog: $('agent-memory-dialog'),
    api: (method, path, body, opts) => api(method, path, body, {}, opts || {}),
    getAgent: (id) => agentById(id),
    isGuest: () => isGuest(),
    isHidden: () => $('main').hidden,
    anyDialogOpen: () => anyDialogOpen(),
    nbAdapters: () => nbSharedAdapters(),
    renderAvatar: (a) => avatar(a, 'sm', { status: presenceDot(a) }),
    renderRoleTag: (role) => roleBadge(role),
    agoNode: (ts, prefix) => agoNode(ts, prefix),
    fullTime: (ts) => fullTime(ts),
    toast,
    jumpToTask: (tid) => jumpToTaskId(tid),
    jumpToMessage: (mid, opts) => jumpToMessage(mid, opts),
    onStateChange: () => { if (drawerResize) drawerResize.syncAria(); },
    onCloseFocusFallback: (aid) => {
      const row = Array.from(document.querySelectorAll('.agent-main')).find((b) => {
        const card = b.closest('[data-agent-id]');
        return card && card.dataset.agentId === String(aid);
      });
      if (row && row.getClientRects().length) row.focus({ preventScroll: true });
    },
  });
  initDrawerResize();
  return agentMemoryDrawer;
}

async function ensureDrawerResize() {
  if (drawerResize) return drawerResize;
  if (!window.LyraDrawerResize && MOD.lazy) await MOD.lazy.load('work-inspector');
  return initDrawerResize();
}

async function ensureWorkInspector() {
  if (workInspector) return workInspector;
  if (!window.LyraWorkInspector && MOD.lazy) await MOD.lazy.load('work-inspector');
  return initWorkInspector();
}

async function ensureAgentMemoryDrawer() {
  if (agentMemoryDrawer) return agentMemoryDrawer;
  if (MOD.lazy) {
    await Promise.all([
      MOD.lazy.load('agent-memory'),
      ensureMemoryNotebook(),
      ensureDrawerResize(),
    ]);
  }
  return initAgentMemoryDrawer();
}

initWorkInspector();
initAgentMemoryDrawer();
initDrawerResize();

// Ensure drawer close buttons remain responsive while a lazy module is loading or failed offline.
[
  ['members-close', 'members-drawer', () => membersInited],
  ['work-close', 'work-drawer', () => !!workInspector],
  ['agent-memory-close', 'agent-memory-dialog', () => !!agentMemoryDrawer],
  ['org-memory-close', 'org-memory-dialog', () => typeof openOrgMemory === 'function'],
].forEach(([btnId, dlgId, ready]) => {
  $(btnId)?.addEventListener('click', () => {
    if (!ready() && $(dlgId)?.open) $(dlgId).close();
  });
});

function workInspectorTrigger(a) {
  if (isGuest() || !a || a.presence?.connector === 'mcp') return null;
  const waiting = Number(a.waiting || 0);
  const open = !!(workInspector && workInspector.isOpen() && workInspector.currentAgentId() === a.id);
  return h('button', {
    type: 'button',
    class: 'conv-work-btn',
    'data-act': 'work-inspector',
    'data-agent-id': String(a.id),
    'aria-haspopup': 'dialog',
    'aria-controls': 'work-drawer',
    'aria-expanded': String(open),
    'aria-label': waiting > 0 ? `Work and queue, ${waiting} waiting` : 'Work and queue',
    'data-tip': 'Inspect live work and waiting queue',
    onclick: (ev) => openWorkInspector(a.id, ev.currentTarget),
  },
  h('span', { class: 'conv-work-label' }, 'Work', h('span', { class: 'conv-work-rest', text: ' and queue' })),
  waiting > 0 ? h('span', { class: 'count-badge tnum conv-work-badge', 'aria-hidden': 'true', text: String(waiting) }) : null);
}

function syncWorkDrawerTriggers() {
  const openId = workInspector && workInspector.isOpen() ? workInspector.currentAgentId() : null;
  document.querySelectorAll('#conv-header [aria-controls="work-drawer"]').forEach((el) => {
    el.setAttribute('aria-expanded', String(openId != null && el.dataset.agentId === String(openId)));
  });
  if (drawerResize) drawerResize.syncAria();
}

let workInspectorOpenSeq = 0;
async function openWorkInspector(agentId, trigger) {
  if (isGuest()) return;
  const seq = ++workInspectorOpenSeq;
  if (workInspector) { workInspector.open(agentId, trigger); return; }
  try {
    await ensureWorkInspector();
  } catch (err) {
    if (seq !== workInspectorOpenSeq || isGuest() || $('main')?.hidden) return;
    const dlg = $('work-drawer'), body = $('work-body');
    if (dlg) {
      if (body) renderLazyError(body, () => openWorkInspector(agentId, trigger), err);
      if (!dlg.open) dlg.showModal();
    }
    return;
  }
  if (seq !== workInspectorOpenSeq || isGuest() || $('main')?.hidden) return;
  if (workInspector) workInspector.open(agentId, trigger);
}

let agentMemoryOpenSeq = 0;
async function openAgentMemoryDrawer(agentId, optsOrTrigger) {
  if (isGuest()) return;
  const seq = ++agentMemoryOpenSeq;
  if (agentMemoryDrawer) { agentMemoryDrawer.open(agentId, optsOrTrigger); return; }
  try {
    await ensureAgentMemoryDrawer();
  } catch (err) {
    if (seq !== agentMemoryOpenSeq || isGuest() || $('main')?.hidden) return;
    const dlg = $('agent-memory-dialog'), body = $('am-panel-memory');
    if (dlg) {
      if (body) renderLazyError(body, () => openAgentMemoryDrawer(agentId, optsOrTrigger), err);
      if (!dlg.open) dlg.showModal();
    }
    return;
  }
  if (seq !== agentMemoryOpenSeq || isGuest() || $('main')?.hidden) return;
  if (agentMemoryDrawer) agentMemoryDrawer.open(agentId, optsOrTrigger);
}

if (MOD.lazy && (matchMedia('(pointer: coarse)').matches || (navigator.maxTouchPoints || 0) > 0)) {
  const loadTouch = () => { ensureLongPress().catch(() => {}); };
  if (document.readyState === 'complete') setTimeout(loadTouch, 0);
  else window.addEventListener('load', () => setTimeout(loadTouch, 0), { once: true });
}
if (typeof document !== 'undefined') {
  let pendingTouch = null;
  let clearPendingTouch = null;
  const onEarlyTouchDown = (ev) => {
    if (pendingTouch) {
      if (clearPendingTouch) clearPendingTouch();
      return;
    }
    if (window.LyraLongPress) {
      document.removeEventListener('pointerdown', onEarlyTouchDown, true);
      return;
    }
    if (ev.pointerType !== 'touch' || !ev.isPrimary) return;
    if (ev.target && ev.target.closest && ev.target.closest('.roster-grip, #pane-agents.is-reorder-mode')) return;
    const p = {
      pointerType: 'touch',
      isPrimary: true,
      pointerId: ev.pointerId,
      target: ev.target,
      msgId: ev.target?.closest?.('.msg[data-msg-id]')?.getAttribute('data-msg-id') || null,
      clientX: ev.clientX,
      clientY: ev.clientY,
      startedAt: Date.now(),
    };
    const onMove = (me) => {
      if (me.pointerId === p.pointerId && Math.hypot(me.clientX - p.clientX, me.clientY - p.clientY) > 10) cancel();
    };
    const onEnd = (ee) => {
      if (ee.pointerId == null || ee.pointerId === p.pointerId) cancel();
    };
    const onTouch = (te) => {
      if (te.touches && te.touches.length > 1) cancel();
    };
    const cancel = () => {
      if (pendingTouch !== p) return;
      pendingTouch = null;
      clearPendingTouch = null;
      document.removeEventListener('pointermove', onMove, true);
      document.removeEventListener('pointerup', onEnd, true);
      document.removeEventListener('pointercancel', onEnd, true);
      document.removeEventListener('touchstart', onTouch, true);
      document.removeEventListener('touchcancel', cancel, true);
      document.removeEventListener('scroll', cancel, true);
      document.removeEventListener('contextmenu', cancel, true);
      window.removeEventListener('blur', cancel);
      document.removeEventListener('visibilitychange', cancel);
    };
    pendingTouch = p;
    clearPendingTouch = cancel;
    document.addEventListener('pointermove', onMove, true);
    document.addEventListener('pointerup', onEnd, true);
    document.addEventListener('pointercancel', onEnd, true);
    document.addEventListener('touchstart', onTouch, { capture: true, passive: true });
    document.addEventListener('touchcancel', cancel, true);
    document.addEventListener('scroll', cancel, true);
    document.addEventListener('contextmenu', cancel, true);
    window.addEventListener('blur', cancel);
    document.addEventListener('visibilitychange', cancel);
    ensureLongPress().then(() => {
      if (pendingTouch === p) {
        cancel();
        window.LyraLongPress?.instance?.adopt?.(p);
      }
      if (window.LyraLongPress) document.removeEventListener('pointerdown', onEarlyTouchDown, true);
    }).catch(() => { cancel(); });
  };
  document.addEventListener('pointerdown', onEarlyTouchDown, true);
}
// Only the reload following an account switch is completing an interactive sign-in.
const signinReload = history.state?.lyraSigninReload === true;
if (signinReload) history.replaceState(history.state.previousState, '');
boot(signinReload);
